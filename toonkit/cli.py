"""toon 명령줄. python -m toonkit.cli <명령>"""
import argparse
import contextlib
import fcntl
import json
import os
import shutil
import sys

from PIL import Image

from . import bench, exporter, formats, lettering, plancmd, planning, prompts, qa as qa_mod, render, review, schema, stylecmd, xai
from .styles import PALETTES, TEMPLATE_BIBLE
from .project import Project
from .util import RATIO_MAX, RATIO_MIN, ToonError, find_root, norm_ep, norm_page, now, read_json, verify_image, write_json


def out(msg=""):
    print(msg)


def pages_arg(s, sb):
    allp = sorted(p["n"] for p in sb["pages"])
    if not s:
        return allp
    want = [norm_page(x) for x in s.split(",") if x.strip()]
    for n in want:
        if n not in allp:
            raise ToonError("storyboard 에 %d장이 없습니다." % n)
    return want


# ---------- init / character / episode ----------

SERIES_TEMPLATE = {
    "title": "",
    "style": {"preset": None, "bible": "", "palette": "bw", "references": [], "samples": [], "approved_sample": None},
    "style_bible": TEMPLATE_BIBLE,
    "negative": "브랜드 로고, 상표, 워터마크, 실존 인물 얼굴",
    "cover": {
        "title_lines": ["첫째 줄", "강조할 가운데 줄", "셋째 줄"],
        "accent_line": 2,
        "accent_color": "#E02020",
        "text_color": "#111111",
        "stroke_color": "#111111",
        "title_area": [0.05, 0.03, 0.95, 0.38],
        "label_template": "시리즈 이름 EP.{n}",
    },
    "ending": {
        "series_line": "시리즈 이름",
        "tagline": "다음 화에 또 만나요",
        "follow_text": "취향에 맞으면 팔로우",
        "area": [0.08, 0.68, 0.92, 0.96],
    },
    "canvas": [1080, 1350],
}


def cmd_init(a):
    d = os.path.abspath(a.dir)
    if os.path.exists(os.path.join(d, "series.json")):
        raise ToonError("이미 series.json 이 있습니다: %s" % d)
    os.makedirs(d, exist_ok=True)
    s = dict(SERIES_TEMPLATE)
    s["style"] = json.loads(json.dumps(SERIES_TEMPLATE["style"]))
    s["title"] = a.title
    s["plan"] = planning.empty_plan()
    if a.handle:
        s["handle"] = a.handle
    s["cover"] = dict(SERIES_TEMPLATE["cover"], label_template="%s EP.{n}" % a.title)
    s["ending"] = dict(SERIES_TEMPLATE["ending"], series_line=a.title)
    write_json(os.path.join(d, "series.json"), s)
    for sub in ("characters", "episodes", "style"):
        os.makedirs(os.path.join(d, sub), exist_ok=True)
    out("시리즈 폴더를 만들었습니다: %s" % d)
    out("다음: toon plan show 로 시리즈 기획(목적·독자·기둥)부터 정하고 toon plan approve 로 승인하세요. 그다음 toon style presets(그림체), toon character add <id> --name ... --role main")


def require_style(proj, no_style):
    """승인된 그림체 샘플이 없으면 거부한다. 옛 시리즈(style 없음 + 직접 쓴 style_bible + 승인 시트 있음)는 경고만."""
    if no_style or proj.approved_sample():
        return
    legacy = (not proj.series.get("style") and proj.style_bible() not in ("", TEMPLATE_BIBLE)
              and any(proj.approved_sheet(c) for c in proj.char_ids()))
    if legacy:
        out("경고: 승인된 그림체 샘플이 없습니다(옛 시리즈라 계속 진행). toon style 로 그림체 샘플을 승인해 두는 편이 좋습니다.")
        return
    raise ToonError("승인된 그림체 샘플이 없습니다. toon style ... 로 그림체부터 정하세요(toon style presets, toon style prompt, "
                    "toon style ingest, toon style approve). 건너뛰려면 --no-style.")


def require_plan(proj, no_plan):
    """승인된 기획이 없으면 거부한다. plan 객체가 없는 옛 시리즈(승인된 그림체나 캐릭터 시트가 있음)는 경고만."""
    if no_plan or planning.is_approved(proj.series):
        return
    legacy = (planning.get(proj.series) is None
              and (proj.approved_sample() or any(proj.approved_sheet(c) for c in proj.char_ids())))
    if legacy:
        out("경고: 시리즈 기획(plan)이 없습니다(옛 시리즈라 계속 진행). toon plan set/approve 로 기획을 남겨 두는 편이 좋습니다.")
        return
    raise ToonError("승인된 시리즈 기획이 없습니다. toon plan show/set/check/approve 로 기획부터 정하세요. 건너뛰려면 --no-plan.")


def sheet_job(proj, path):
    refs = prompts.sheet_refs(proj)
    out("image_gen 참조 이미지(referenced_image_paths): %s" % json.dumps([os.path.abspath(r) for r in refs], ensure_ascii=False))
    out("image_gen 프롬프트 파일: %s" % os.path.abspath(path))


def cmd_style(a):
    proj = Project.open(a.root)
    if a.sc in ("prompt", "ingest", "render"):
        require_plan(proj, a.no_plan)
    if a.sc == "render":
        refs = stylecmd.refs_abs(proj)
        jobs = [render.Job("그림체 샘플 %s" % (preset or "직접 작성"), "style_%s" % (preset or "custom"), path, refs,
                           lambda png, origin, preset=preset: stylecmd.ingest_sample(proj, png, preset, origin=origin))
                for preset, path in stylecmd.latest_sample_jobs(proj)]
        run_render(a, jobs)
        return
    stylecmd.run(proj, a)


def cmd_plan(a):
    proj = Project.open(a.root)
    plancmd.run(proj, a)


def cmd_character(a):
    proj = Project.open(a.root)
    if a.cc == "add":
        cd = proj.char_dir(a.id)
        if os.path.exists(os.path.join(cd, "character.json")):
            raise ToonError("이미 있는 캐릭터입니다: %s" % a.id)
        require_style(proj, a.no_style)
        os.makedirs(cd, exist_ok=True)
        proj.save_char(a.id, {"name": a.name or a.id, "role": a.role, "lock_prompt": "",
                              "check_attributes": [], "sheets": [], "approved_sheet": None})
        p, _ = prompts.write_versioned(cd, "sheet_prompt", "txt", prompts.sheet_prompt(proj, a.id))
        out("캐릭터 폴더: %s" % cd)
        out("lock_prompt 와 check_attributes 를 character.json 에 채운 뒤 'toon character prompt %s' 로 시트 프롬프트를 다시 만드세요." % a.id)
        out("시트 프롬프트 파일: %s" % p)
        sheet_job(proj, p)
    elif a.cc == "prompt":
        proj.load_char(a.id)
        require_style(proj, a.no_style)
        p, new = prompts.write_versioned(proj.char_dir(a.id), "sheet_prompt", "txt", prompts.sheet_prompt(proj, a.id))
        out("%s %s" % ("새 파일" if new else "변경 없음(기존 파일)", p))
        sheet_job(proj, p)
    elif a.cc == "ingest":
        ingest_sheet(proj, a.id, a.png)
    elif a.cc == "render":
        proj.load_char(a.id)
        require_style(proj, a.no_style)
        path = prompts.latest_version_file(proj.char_dir(a.id), "sheet_prompt", "txt")
        if not path:
            raise ToonError("시트 프롬프트가 없습니다. toon character prompt %s 를 먼저 실행하세요." % a.id)
        job = render.Job("%s 시트" % a.id, "sheet_%s" % a.id, path, prompts.sheet_refs(proj),
                         lambda png, origin: ingest_sheet(proj, a.id, png, origin=origin, source="grok"), crop=False)
        run_render(a, [job])
    elif a.cc == "approve":
        c = proj.load_char(a.id)
        if not c.get("sheets"):
            raise ToonError("등록된 시트가 없습니다.")
        v = a.version or max(s["version"] for s in c["sheets"])
        f = [s["file"] for s in c["sheets"] if s["version"] == v]
        if not f:
            raise ToonError("시트 v%s 가 없습니다." % v)
        c["approved_sheet"] = f[0]
        proj.save_char(a.id, c)
        out("%s 의 승인 시트: %s" % (a.id, f[0]))


def ingest_sheet(proj, cid, png, origin=None, source=None):
    """캐릭터 시트 PNG 를 새 버전으로 등록한다. 시트는 비율 제한이 없어 rejected 사유는 늘 None."""
    c = proj.load_char(cid)
    if not os.path.isfile(png):
        raise ToonError("파일이 없습니다: %s" % png)
    verify_image(png)
    v = max([s["version"] for s in c.get("sheets", [])] or [0]) + 1
    name = "sheet_v%d.png" % v
    shutil.copyfile(png, os.path.join(proj.char_dir(cid), name))
    ent = {"version": v, "file": name, "source": source or proj.store_path(png), "ts": now()}
    if origin:
        ent["origin"] = origin
    c.setdefault("sheets", []).append(ent)
    proj.save_char(cid, c)
    proj.log(ep=None, page=None, version=v, kind="sheet", character=cid, ok=True, **(origin or {}))
    out("시트 v%d 등록: %s (승인하려면 toon character approve %s)" % (v, name, cid))
    return None


def cmd_episode(a):
    proj = Project.open(a.root)
    base = os.path.join(proj.root, "episodes")
    os.makedirs(base, exist_ok=True)
    if a.n:
        n = a.n
    else:
        have = [int(d[2:]) for d in os.listdir(base) if d.startswith("ep") and d[2:].isdigit()]
        n = max(have or [0]) + 1
    d = proj.ep_dir(n)
    if os.path.exists(d):
        raise ToonError("이미 있는 에피소드입니다: ep%02d" % n)
    plan = planning.get(proj.series)
    fid = a.format
    mix = (plan or {}).get("format_mix") or []
    if fid is None:
        if planning.is_approved(proj.series) and mix:
            fid = mix[0]
            out("기획의 format_mix 첫 번째 포맷 %s 를 씁니다(다른 포맷은 --format)." % fid)
        else:
            fid = "ranking"
    fmt = formats.require(fid)
    if plan and mix and fmt["id"] not in mix:
        out("경고: 포맷 %s 는 기획의 format_mix(%s)에 없습니다." % (fmt["id"], ", ".join(mix)))
    if a.pillar:
        ids = [x.get("id") for x in (plan or {}).get("pillars") or []]
        if ids and a.pillar not in ids:
            raise ToonError("기획에 없는 기둥 '%s' 입니다. 사용 가능: %s" % (a.pillar, ", ".join(ids)))
    os.makedirs(d)
    epj = {"number": n, "format": fmt["id"], "topic_candidates": [], "chosen": "", "reason": "",
           "caption": "", "hashtags": [], "status": "draft"}
    if a.pillar:
        epj["pillar"] = a.pillar
    if fmt["sponsored"]:
        epj["sponsored"] = {"label": "광고", "cover_chip": True, "all_pages": False}
    write_json(os.path.join(d, "episode.json"), epj)
    sbp = os.path.join(d, "storyboard.json")
    if not os.path.exists(sbp):
        write_json(sbp, formats.storyboard_template(fmt))
    out("에피소드 폴더: %s" % d)
    out("포맷 %s(%s): 장별 역할을 scene 자리표시에 넣은 틀 %d장을 만들었습니다(권장 %d~%d장)." % (
        fmt["id"], fmt["name"], len(formats.expand_roles(fmt)), fmt["pages"][0], fmt["pages"][1]))
    if fmt["sponsored"]:
        out("협찬 포맷입니다. episode.json 의 sponsored.label 을 대가에 맞게(광고, 유료광고, 상품 협찬, 광고비 지급) 확인하세요.")


def cmd_formats(a):
    if a.id:
        out(formats.format_detail(formats.require(a.id)))
    else:
        out(formats.format_table())
        out("")
        out("자세한 장별 역할: toon formats <id>")


# ---------- prompt / ingest ----------

def validate_storyboard(proj, ep):
    sb, warns = proj.valid_storyboard(ep)
    for w in warns:
        out("경고: " + w)
    return sb


def cmd_prompt(a):
    proj = Project.open(a.root)
    ep = norm_ep(a.ep)
    sb = validate_storyboard(proj, ep)
    jobs = []
    stored = {}
    jp = os.path.join(proj.ep_dir(ep), "jobs.json")
    if os.path.isfile(jp):
        old = read_json(jp)
        if isinstance(old, list):
            stored = dict((j["page"], j) for j in old if isinstance(j, dict) and "page" in j)
    for n in pages_arg(a.pages, sb):
        page = lettering.sb_page(sb, n)
        refs = []
        for cid in page.get("cast") or []:
            sheet = proj.approved_sheet(cid)
            if not sheet:
                if a.no_sheets:
                    continue
                raise ToonError("캐릭터 '%s' 의 승인된 시트가 없습니다(toon character ingest/approve). 시트 없이 가려면 --no-sheets." % cid)
            refs.append(sheet)
        text = prompts.page_prompt(proj, page, with_sheets=bool(refs))
        path, new = prompts.write_versioned(proj.page_dir(ep, n), "prompt", "txt", text)
        stored[n] = {"page": n, "prompt_file": proj.store_path(path),
                     "referenced_image_paths": [proj.store_path(r) for r in refs]}
        jobs.append({"page": n, "prompt_file": os.path.abspath(path),
                     "referenced_image_paths": [os.path.abspath(r) for r in refs]})
    write_json(jp, [stored[k] for k in sorted(stored)])
    out(json.dumps(jobs, ensure_ascii=False, indent=2))


def cmd_ingest(a):
    proj = Project.open(a.root)
    ep, n = norm_ep(a.ep), norm_page(a.page)
    ingest_page(proj, ep, n, a.png, edit_of=a.edit_of)


def ingest_page(proj, ep, n, png, edit_of=None, origin=None, source=None):
    """생성 결과 PNG 를 n장의 새 버전으로 등록한다. (버전, rejected 사유 또는 None)

    origin 은 생성 출처 정보(provider, model 등)로, 버전 기록과 ledger 에 함께 남긴다.
    source 를 주면 원본 경로 대신 기록한다(render 의 임시 파일은 곧 지워지므로 "grok" 으로 남긴다).
    """
    sb = proj.load_storyboard(ep)
    lettering.sb_page(sb, n)
    if not os.path.isfile(png):
        raise ToonError("파일이 없습니다: %s" % png)
    verify_image(png)
    pj = proj.page_json(ep, n)
    v = max([x["v"] for x in pj["versions"]] or [0]) + 1
    kind = "edit" if edit_of else "new"
    pd = proj.page_dir(ep, n)
    os.makedirs(pd, exist_ok=True)
    name = "gen_v%d.png" % v
    dest = os.path.join(pd, name)
    shutil.copyfile(png, dest)
    with Image.open(dest) as im:
        w, h = im.size
    r = w / float(h)
    reason = None
    if not (RATIO_MIN <= r <= RATIO_MAX):
        reason = "비율 %.3f (%dx%d): 세로 4:5(%.2f~%.2f)가 아님" % (r, w, h, RATIO_MIN, RATIO_MAX)
    refs, pf = [], None
    jp = os.path.join(proj.ep_dir(ep), "jobs.json")
    if os.path.isfile(jp):
        for j in read_json(jp):
            if j.get("page") == n:
                refs = [proj.store_path(x) for x in j.get("referenced_image_paths", [])]
                pf = proj.store_path(j["prompt_file"]) if j.get("prompt_file") else None
    ent = {"v": v, "file": name, "source": source or proj.store_path(png), "refs": refs, "prompt_file": pf,
           "ts": now(), "kind": kind, "base": edit_of, "size": [w, h]}
    if origin:
        ent["origin"] = origin
    if reason:
        ent["rejected"] = True
        ent["reason"] = reason
    pj["versions"].append(ent)
    if not reason:
        pj["chosen"] = v
        pj["approved"] = False
        pj.pop("approved_at", None)
        pj["status"] = "generated"
    proj.save_page_json(ep, n, pj)
    proj.log(ep=ep, page=n, version=v, kind=kind, ok=not reason, reason=reason, **(origin or {}))
    if reason:
        out("경고: v%d 는 rejected 로 기록했습니다(파일은 보관). %s — 폐기하고 재생성하세요." % (v, reason))
    else:
        out("%d장 v%d 등록 (%dx%d). 채택 버전으로 지정했습니다." % (n, v, w, h))
    return v, reason


# ---------- grid / letter / qa / approve / export / status ----------

def grok_config(a):
    return xai.Config.from_env(image_model=getattr(a, "model", None))


def run_render(a, jobs):
    """--dry-run 이면 요청만 보여 주고, 아니면 Grok 으로 생성·등록한다. 실패가 있으면 종료코드 1."""
    config = grok_config(a)
    if a.dry_run:
        out(render.describe(jobs, config, a.resolution))
        return
    done, failed = render.run(jobs, xai.Client(config), resolution=a.resolution, retries=a.retries,
                              parallel=a.parallel, out=out)
    out("Grok 생성 완료 %d건, 실패 %d건" % (len(done), len(failed)))
    for label, reason in sorted(failed.items()):
        out("  실패 %s: %s" % (label, reason))
    if failed:
        sys.exit(1)


def cmd_render(a):
    proj = Project.open(a.root)
    ep = norm_ep(a.ep)
    jp = os.path.join(proj.ep_dir(ep), "jobs.json")
    if not os.path.isfile(jp):
        raise ToonError("jobs.json 이 없습니다. toon prompt %d 로 장별 프롬프트부터 만드세요." % ep)
    by_page = dict((j["page"], j) for j in read_json(jp))
    want = [norm_page(x) for x in a.pages.split(",") if x.strip()] if a.pages else sorted(by_page)
    if not a.pages and not a.force:
        # 채택한 정상 이미지가 있는 장은 건너뛴다(다시 만들면 비용이 들고 승인이 풀린다).
        have = [n for n in want if proj.chosen_file(ep, n)[1]]
        if have:
            out("이미 이미지가 있는 장은 건너뜁니다: %s (다시 만들려면 --pages 또는 --force)" % ", ".join(map(str, have)))
        want = [n for n in want if n not in have]
        if not want:
            out("새로 생성할 장이 없습니다.")
            return
    jobs = []
    for n in want:
        if n not in by_page:
            raise ToonError("%d장 프롬프트가 jobs.json 에 없습니다. toon prompt %d --pages %d 를 먼저 실행하세요." % (n, ep, n))
        j = by_page[n]
        jobs.append(render.Job("%d장" % n, "p%02d" % n, proj.resolve(j["prompt_file"]),
                               [proj.resolve(r) for r in j.get("referenced_image_paths", [])],
                               lambda path, origin, n=n: ingest_page(proj, ep, n, path, origin=origin, source="grok")[1]))
    run_render(a, jobs)


def cmd_review(a):
    proj = Project.open(a.root)
    ep = norm_ep(a.ep)
    sb, _ = proj.valid_storyboard(ep)
    config = xai.Config.from_env(vision_model=a.model)
    pages = pages_arg(a.pages, sb)
    if not a.pages:
        # 장을 지정하지 않으면 검수할 이미지가 있는 장만 본다.
        ready = []
        for n in pages:
            try:
                review.page_image(proj, ep, n, a.stage)
                ready.append(n)
            except ToonError:
                pass
        if len(ready) < len(pages):
            out("검수할 이미지가 없는 장은 건너뜁니다: %s" % ", ".join(str(n) for n in pages if n not in ready))
        if not ready:
            raise ToonError("검수할 이미지가 있는 장이 없습니다.")
        pages = ready
    results, failed = review.run(proj, ep, sb, pages, xai.Client(config), a.stage, parallel=a.parallel)
    errors = 0
    for r in results:
        mark = "ok" if not r["issues"] else "문제 %d" % len(r["issues"])
        out("[%s] %d장 v%s (%s)" % (mark, r["page"], r["version"], r["stage"]))
        for it in r["issues"]:
            errors += it["severity"] == "error"
            out("    %s %s: %s" % ("오류" if it["severity"] == "error" else "경고", it["type"], it["detail"]))
    out("Grok 검수(%s): %d장, 오류 %d. 결과: %s" % (config.vision_model, len(results), errors, review.review_path(proj, ep)))
    for n, reason in sorted(failed.items()):
        out("검수 실패 %d장: %s" % (n, reason))
    out("Grok 판정은 참고용입니다. 지적된 장은 view_image 로 직접 확인하세요.")
    if failed and not results:
        raise ToonError("모든 장의 검수가 실패했습니다. " + " / ".join("%d장: %s" % kv for kv in sorted(failed.items())))
    if errors or failed:
        sys.exit(1)


def cmd_bench(a):
    """연구용 실험: 반복 생성 측정(run), 검수 신뢰도 측정(probe), 보고(report), 사람 평가 시트(sheet), 목록(list)."""
    proj = Project.open(a.root)
    if a.bc == "list":
        out(bench.list_runs(proj))
        return
    if a.bc == "report":
        out(bench.report(proj, a.run_ids))
        return
    if a.bc == "sheet":
        sheet, key = bench.blind_sheet(proj, a.run_a, a.run_b, seed=a.seed)
        out("비교 시트: %s\n정답 키: %s (평가가 끝난 뒤에 여세요)" % (sheet, key))
        return
    ep = norm_ep(a.ep)
    sb, _ = proj.valid_storyboard(ep)
    pages = pages_arg(a.pages, sb)
    config = xai.Config.from_env(image_model=getattr(a, "model", None), vision_model=a.vision_model, attempts=a.attempts)
    if a.bc == "probe":
        if not a.pages:
            pages = [n for n in pages if proj.chosen_file(ep, n)[1]]
            if not pages:
                raise ToonError("채택된 이미지가 있는 장이 없습니다.")
        run_id = bench.probe(proj, ep, sb, pages, xai.Client(config), a.text, repeat=a.repeat, label=a.label,
                             parallel=a.parallel, out=out)
    else:
        if a.dry_run:
            bench.load_prompts(proj, ep, pages, a.prompt_dir, not a.no_refs)  # 프롬프트·참조 경로를 미리 검사한다
            out("실험 계획: %d장 x %d회 = 생성 %d건%s, 참조 이미지 %s, model=%s, resolution=%s, 시도 %d회"
                % (len(pages), a.runs, len(pages) * a.runs, " + 검수 같은 수" if a.review else "",
                   "끔" if a.no_refs else "씀", config.image_model, a.resolution, config.attempts))
            return
        run_id = bench.run(proj, ep, sb, pages, xai.Client(config), a.runs, a.resolution, a.review, label=a.label,
                           parallel=a.parallel, prompt_dir=a.prompt_dir, use_refs=not a.no_refs, out=out)
    out(bench.report(proj, [run_id]))


def cmd_grid(a):
    proj = Project.open(a.root)
    out(lettering.draw_grid(proj, norm_ep(a.ep), norm_page(a.page)))


def cmd_doctor(a):
    """실행 환경과 Grok 설정을 점검한다. --online 이면 API 에 모델 목록을 물어 연결까지 확인한다."""
    import PIL
    from .util import FONT_DIR
    problems = []
    out("Python %s, Pillow %s" % (sys.version.split()[0], PIL.__version__))
    fonts = sorted(f for f in os.listdir(FONT_DIR) if f.lower().endswith((".ttf", ".otf")))
    out("글꼴: %s" % (", ".join(fonts) or "없음"))
    if not fonts:
        problems.append("fonts/ 에 글꼴이 없습니다.")
    config = xai.Config.from_env()
    out("Grok 설정: %s" % json.dumps(config.describe(), ensure_ascii=False))
    if config.uses_default_host() and not config.api_key:
        out("Grok 미설정: toon render/review 를 쓰려면 XAI_API_KEY 를 설정하세요. Codex image_gen 흐름은 키 없이 쓸 수 있습니다.")
    elif a.online:
        models = xai.Client(config).list_models()
        out("API 연결 확인: 모델 %d개" % len(models))
        for want in (config.image_model, config.vision_model):
            if models and want not in models:
                out("경고: 모델 '%s' 이 /models 목록에 없습니다. 이름을 확인하세요(프록시는 이미지 모델을 목록에 넣지 않기도 합니다)." % want)
    for p in problems:
        out("문제: " + p)
    if problems:
        sys.exit(1)
    out("점검 끝: 문제 없음")


def cmd_letter(a):
    proj = Project.open(a.root)
    ep = norm_ep(a.ep)
    sb, _ = proj.valid_storyboard(ep)
    bad = 0
    for n in pages_arg(a.pages, sb):
        page = lettering.sb_page(sb, n)
        v, src = proj.chosen_file(ep, n)
        if not src:
            out("%d장: 이미지 없음 — 건너뜀. %s" % (n, proj.no_image_hint(ep, n)))
            continue
        proj.require_usable(ep, n)
        lp = os.path.join(proj.page_dir(ep, n), "letter.json")
        if page.get("lines") and not os.path.isfile(lp):
            out("경고: %d장에 대사가 있지만 letter.json 이 없습니다." % n)
        rep = lettering.render_page(proj, ep, n)
        flag = ""
        if rep["overflow"] or rep["issues"]:
            bad += 1
            flag = " 넘침=%s 문제=%s" % (rep["overflow"], rep["issues"])
        out("%d장: lettered.png (풍선 %d개)%s" % (n, rep["balloons"], flag))
        pj = proj.page_json(ep, n)
        if pj.get("approved"):
            out("%d장: 다시 식자해서 승인을 해제했습니다. 확인 후 toon approve 를 다시 실행하세요." % n)
        pj["approved"] = False
        pj.pop("approved_at", None)
        pj["status"] = "lettered"
        proj.save_page_json(ep, n, pj)
    if bad:
        sys.exit(1)


def cmd_qa(a):
    proj = Project.open(a.root)
    res = qa_mod.run(proj, norm_ep(a.ep))
    out(qa_mod.summary(res))
    if res["errors"]:
        sys.exit(1)


def _qa_errors(proj, ep, n):
    p = os.path.join(proj.ep_dir(ep), "qa.json")
    if not os.path.isfile(p):
        return []
    for r in read_json(p).get("pages") or []:
        if r.get("page") == n:
            return list(r.get("errors") or [])
    return []


def cmd_approve(a):
    proj = Project.open(a.root)
    ep, n = norm_ep(a.ep), norm_page(a.page)
    pj = proj.page_json(ep, n)
    if not pj["versions"]:
        raise ToonError("%d장에 등록된 버전이 없습니다." % n)
    if a.version:
        ent = [x for x in pj["versions"] if x["v"] == a.version]
        if not ent:
            raise ToonError("v%s 가 없습니다." % a.version)
        if ent[0].get("rejected"):
            raise ToonError("v%s 는 rejected 라 승인할 수 없습니다." % a.version)
        pj["chosen"] = a.version  # 검사를 모두 통과한 뒤에만 저장한다
    v, _ = proj.require_usable(ep, n, pj)
    problems = proj.stale_problems(ep, n, pj)
    if problems:
        raise ToonError("승인할 수 없습니다:\n  " + "\n  ".join(problems))
    if not a.force:
        errs = _qa_errors(proj, ep, n)
        if errs:
            raise ToonError("승인할 수 없습니다. 마지막 qa 결과에 %d장 오류가 있습니다(고친 뒤 toon qa 를 다시 실행하거나 --force):\n  " % n + "\n  ".join(errs))
    pj["chosen"] = v
    pj["approved"] = True
    pj["status"] = "approved"
    pj["approved_at"] = now()
    proj.save_page_json(ep, n, pj)
    out("%d장 v%s 승인" % (n, v))


def cmd_export(a):
    proj = Project.open(a.root)
    ep = norm_ep(a.ep)
    path, count = exporter.export(proj, ep, force=a.force)
    out("%d장 내보냄: %s" % (count, path))
    out("확인: %s/preview.jpg, caption.txt (게시는 직접 하세요)" % path)


def cmd_status(a):
    proj = Project.open(a.root)
    rows = proj.ledger()
    base = os.path.join(proj.root, "episodes")
    eps = [norm_ep(a.ep)] if a.ep else sorted(int(d[2:]) for d in os.listdir(base) if d.startswith("ep") and d[2:].isdigit()) if os.path.isdir(base) else []
    out(planning.status_line(proj.series))
    out("시리즈: %s" % proj.series.get("title"))
    out(stylecmd.status_line(proj))
    for c in proj.char_ids():
        out("캐릭터 %s: 승인 시트 %s" % (c, proj.load_char(c).get("approved_sheet") or "없음"))
    allep = sorted(int(d[2:]) for d in os.listdir(base) if d.startswith("ep") and d[2:].isdigit()) if os.path.isdir(base) else []
    epjs = []
    for e in allep:
        try:
            epjs.append(proj.load_episode(e))
        except (OSError, ToonError):
            pass
    dist = planning.pillar_distribution(proj.series, epjs)
    if dist:
        out(dist)
    for ep in eps:
        try:
            sb = proj.load_storyboard(ep)
        except ToonError:
            continue
        gens = [r for r in rows if r.get("ep") == ep and r.get("kind") in ("new", "edit")]
        pages_with = len(set(r["page"] for r in gens))
        rate = (len(gens) - pages_with) / float(len(gens)) if gens else 0.0
        grok_count = len([r for r in gens if r.get("provider") == "grok"])
        out("EP.%d: 생성 %d회(Grok %d회), 재생성률 %.0f%%" % (ep, len(gens), grok_count, rate * 100))
        for p in sorted(sb["pages"], key=lambda p: p["n"]):
            n = p["n"]
            pj = proj.page_json(ep, n)
            has_l = os.path.isfile(os.path.join(proj.page_dir(ep, n), "lettered.png"))
            out("  %d장 [%s] %s 버전 %d개, 채택 %s%s%s" % (n, p.get("kind"), pj.get("status"), len(pj["versions"]),
                "v%s" % pj["chosen"] if pj.get("chosen") else "-", ", 식자됨" if has_l else "", ", 승인" if pj.get("approved") else ""))
    allg = [r for r in rows if r.get("kind") in ("new", "edit")]
    out("전체 생성 %d회" % len(allg))


def build_parser():
    ap = argparse.ArgumentParser(prog="toon", description="연재 인스타툰 제작 도구")
    ap.add_argument("--root", default=None, help="시리즈 폴더(기본: 현재 위치에서 위로 series.json 탐색)")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--root", default=argparse.SUPPRESS)
    grok = argparse.ArgumentParser(add_help=False)
    grok.add_argument("--dry-run", action="store_true", help="보낼 요청만 보여 주고 API 는 호출하지 않음")
    grok.add_argument("--resolution", choices=xai.RESOLUTIONS, default="2k")
    grok.add_argument("--model", help="이미지 모델(기본 INSTATOON_GROK_IMAGE_MODEL 또는 %s)" % xai.DEFAULT_IMAGE_MODEL)
    grok.add_argument("--retries", type=count_arg(0), default=2, help="비율 불량(rejected) 결과를 다시 생성할 횟수(0 이상)")
    grok.add_argument("--parallel", type=count_arg(1), default=4, help="동시에 보낼 요청 수(1 이상)")
    sp = ap.add_subparsers(dest="cmd")
    sp.required = True

    s = sp.add_parser("init", parents=[common]); s.add_argument("dir"); s.add_argument("--title", required=True); s.add_argument("--handle"); s.set_defaults(fn=cmd_init)
    c = sp.add_parser("character", parents=[common]); cs = c.add_subparsers(dest="cc"); cs.required = True
    x = cs.add_parser("add", parents=[common]); x.add_argument("id"); x.add_argument("--name"); x.add_argument("--role", choices=["main", "support"], default="main"); x.add_argument("--no-style", action="store_true")
    x = cs.add_parser("prompt", parents=[common]); x.add_argument("id"); x.add_argument("--no-style", action="store_true")
    x = cs.add_parser("ingest", parents=[common]); x.add_argument("id"); x.add_argument("png")
    x = cs.add_parser("render", parents=[common, grok], help="최신 시트 프롬프트를 Grok 으로 생성해 바로 등록")
    x.add_argument("id"); x.add_argument("--no-style", action="store_true")
    x = cs.add_parser("approve", parents=[common]); x.add_argument("id"); x.add_argument("--version", type=int)
    c.set_defaults(fn=cmd_character)
    s = sp.add_parser("style", parents=[common]); ss = s.add_subparsers(dest="sc"); ss.required = True
    ss.add_parser("presets", parents=[common])
    x = ss.add_parser("set", parents=[common]); x.add_argument("--preset"); x.add_argument("--bible"); x.add_argument("--palette", choices=PALETTES)
    x = ss.add_parser("ref", parents=[common]); rs = x.add_subparsers(dest="rc"); rs.required = True
    y = rs.add_parser("add", parents=[common]); y.add_argument("images", nargs="+")
    rs.add_parser("list", parents=[common])
    x = ss.add_parser("prompt", parents=[common]); x.add_argument("--presets"); x.add_argument("--scene"); x.add_argument("--no-plan", action="store_true")
    x = ss.add_parser("ingest", parents=[common]); x.add_argument("png"); x.add_argument("--preset"); x.add_argument("--no-plan", action="store_true")
    x = ss.add_parser("render", parents=[common, grok], help="최근 toon style prompt 의 샘플 프롬프트를 Grok 으로 생성해 바로 등록")
    x.add_argument("--no-plan", action="store_true")
    x = ss.add_parser("approve", parents=[common]); x.add_argument("--version", type=int)
    s.set_defaults(fn=cmd_style)
    s = sp.add_parser("plan", parents=[common]); ps = s.add_subparsers(dest="pl"); ps.required = True
    ps.add_parser("show", parents=[common]); ps.add_parser("check", parents=[common]); ps.add_parser("recommend", parents=[common]); ps.add_parser("approve", parents=[common])
    x = ps.add_parser("set", parents=[common])
    for f in ("purpose", "premise", "tone", "cadence", "purpose-note", "kpi", "monetization", "format-mix", "who", "pain", "want", "file"):
        x.add_argument("--" + f)
    x.add_argument("--boundary", action="append"); x.add_argument("--reference", action="append")
    x = ps.add_parser("pillar", parents=[common]); pcs = x.add_subparsers(dest="pc"); pcs.required = True
    y = pcs.add_parser("add", parents=[common]); y.add_argument("name"); y.add_argument("--desc"); y.add_argument("--share", type=int, default=0)
    y = pcs.add_parser("rm", parents=[common]); y.add_argument("id")
    s.set_defaults(fn=cmd_plan)
    s = sp.add_parser("episode", parents=[common]); es = s.add_subparsers(dest="ec"); es.required = True
    x = es.add_parser("new", parents=[common]); x.add_argument("--n", type=int); x.add_argument("--format", default=None, help="기본: 승인된 기획의 format_mix 첫째, 없으면 ranking"); x.add_argument("--pillar", help="콘텐츠 기둥 id(기획의 pillars)")
    s.set_defaults(fn=cmd_episode)
    s = sp.add_parser("formats", parents=[common]); s.add_argument("id", nargs="?"); s.set_defaults(fn=cmd_formats)
    s = sp.add_parser("prompt", parents=[common]); s.add_argument("ep"); s.add_argument("--pages"); s.add_argument("--no-sheets", action="store_true"); s.set_defaults(fn=cmd_prompt)
    s = sp.add_parser("ingest", parents=[common]); s.add_argument("ep"); s.add_argument("page"); s.add_argument("png"); s.add_argument("--edit-of", type=int); s.set_defaults(fn=cmd_ingest)
    s = sp.add_parser("render", parents=[common, grok], help="jobs.json 의 장별 프롬프트를 Grok 으로 생성해 바로 등록")
    s.add_argument("ep"); s.add_argument("--pages", help="이 장들만 생성(이미지가 있어도 다시 생성)")
    s.add_argument("--force", action="store_true", help="이미지가 있는 장도 모두 다시 생성"); s.set_defaults(fn=cmd_render)
    s = sp.add_parser("grid", parents=[common]); s.add_argument("ep"); s.add_argument("page"); s.set_defaults(fn=cmd_grid)
    s = sp.add_parser("letter", parents=[common]); s.add_argument("ep"); s.add_argument("--pages"); s.set_defaults(fn=cmd_letter)
    s = sp.add_parser("qa", parents=[common]); s.add_argument("ep"); s.set_defaults(fn=cmd_qa)
    s = sp.add_parser("review", parents=[common], help="Grok 비전 모델로 그림 내용(글자·로고·캐릭터·풍선 가림)을 검수")
    s.add_argument("ep"); s.add_argument("--pages"); s.add_argument("--stage", choices=review.STAGES, default="gen")
    s.add_argument("--model", help="비전 모델(기본 INSTATOON_GROK_VISION_MODEL 또는 %s)" % xai.DEFAULT_VISION_MODEL)
    s.add_argument("--parallel", type=count_arg(1), default=4); s.set_defaults(fn=cmd_review)
    s = sp.add_parser("approve", parents=[common]); s.add_argument("ep"); s.add_argument("page"); s.add_argument("--version", type=int); s.add_argument("--force", action="store_true", help="마지막 qa 오류를 무시하고 승인"); s.set_defaults(fn=cmd_approve)
    s = sp.add_parser("export", parents=[common]); s.add_argument("ep"); s.add_argument("--force", action="store_true"); s.set_defaults(fn=cmd_export)
    s = sp.add_parser("status", parents=[common]); s.add_argument("ep", nargs="?"); s.set_defaults(fn=cmd_status)
    s = sp.add_parser("bench", parents=[common], help="연구용 실험: 반복 생성·검수 측정과 비교(에피소드 기록은 건드리지 않음)")
    bs = s.add_subparsers(dest="bc"); bs.required = True
    x = bs.add_parser("run", parents=[common], help="장별 프롬프트를 여러 번 생성(+검수)해 오류·비율·지연·검수 지적률을 잰다")
    x.add_argument("ep"); x.add_argument("--pages"); x.add_argument("--runs", type=count_arg(1), default=3)
    x.add_argument("--review", action="store_true", help="표본마다 Grok 비전 검수도 한다")
    x.add_argument("--resolution", choices=xai.RESOLUTIONS, default="2k"); x.add_argument("--model", help="이미지 모델")
    x.add_argument("--prompt-dir", help="pNN.txt 가 있으면 그 장의 프롬프트를 이것으로 바꿔 실험")
    x.add_argument("--no-refs", action="store_true", help="참조 이미지(캐릭터 시트) 없이 생성")
    x.add_argument("--dry-run", action="store_true")
    x = bs.add_parser("probe", parents=[common], help="원본과 글자를 넣은 사본을 검수해 Grok 검수의 재현율·오탐률·일치율을 잰다")
    x.add_argument("ep"); x.add_argument("--pages"); x.add_argument("--text", default="SALE 50% OFF")
    x.add_argument("--repeat", type=count_arg(1), default=1, help="같은 이미지를 몇 번 검수할지(판정 일치율)")
    for y in bs.choices["run"], x:
        y.add_argument("--label", help="실험 이름 꼬리표(영문·숫자·_·-)")
        y.add_argument("--vision-model", help="검수 모델")
        y.add_argument("--parallel", type=count_arg(1), default=4)
        y.add_argument("--attempts", type=count_arg(1), default=1, help="요청당 시도 횟수(기본 1: 첫 시도 성공률을 잼)")
    x = bs.add_parser("report", parents=[common], help="실험 1개 요약, 2개면 조건 차이와 지표 비교")
    x.add_argument("run_ids", nargs="+", metavar="run_id")
    x = bs.add_parser("sheet", parents=[common], help="두 실험의 그림을 좌우 무작위로 놓은 사람 평가용 시트와 정답 키")
    x.add_argument("run_a"); x.add_argument("run_b"); x.add_argument("--seed", type=int)
    bs.add_parser("list", parents=[common])
    s.set_defaults(fn=cmd_bench, no_lock=True)
    s = sp.add_parser("doctor", parents=[common], help="실행 환경과 Grok API 설정 점검")
    s.add_argument("--online", action="store_true", help="API 에 모델 목록을 물어 연결과 모델 이름까지 확인"); s.set_defaults(fn=cmd_doctor)
    return ap


def count_arg(minimum):
    """minimum 이상의 정수만 받는 argparse 타입."""
    def parse(text):
        try:
            value = int(text)
        except ValueError:
            raise argparse.ArgumentTypeError("정수가 아닙니다: %s" % text)
        if value < minimum:
            raise argparse.ArgumentTypeError("%d 이상이어야 합니다: %s" % (minimum, text))
        return value
    return parse


def main(argv=None):
    a = build_parser().parse_args(argv)
    try:
        # bench 는 에피소드 상태를 바꾸지 않고 오래 걸리므로 시리즈 잠금을 잡지 않는다.
        with (contextlib.nullcontext() if getattr(a, "no_lock", False) else series_lock(a)):
            a.fn(a)
    except ToonError as e:
        print("오류: %s" % e, file=sys.stderr)
        return 2
    return 0


@contextlib.contextmanager
def series_lock(a):
    """같은 시리즈에 대한 toon 명령을 한 번에 하나씩 실행한다.

    에이전트가 생성 결과를 병렬로 ingest 하면 같은 버전 번호를 받아 서로 덮어쓰므로,
    시리즈 루트의 .toon.lock 에 배타 잠금을 건다. 시리즈를 못 찾는 명령(init 등)은 잠그지 않는다.
    """
    try:
        root = find_root(getattr(a, "root", None), explicit=bool(getattr(a, "root", None)))
    except ToonError:
        yield
        return
    with open(os.path.join(root, ".toon.lock"), "a") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("다른 toon 명령(예: toon render)이 이 시리즈에서 실행 중입니다. 끝나기를 기다립니다...", file=sys.stderr)
            fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


if __name__ == "__main__":
    sys.exit(main())
