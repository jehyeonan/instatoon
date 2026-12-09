"""실험 도구(toon bench). 같은 프롬프트로 여러 번 생성·검수해 이미지 모델, 프롬프트, 설정을 비교한다.

에피소드의 버전 기록(page.json, ledger.jsonl, jobs.json)은 건드리지 않고 <시리즈>/bench/<run_id>/ 에만 쓴다.
- config.json: 실험 조건(모델, 해상도, 요청 형식, 시도 횟수, 병렬 수, 참조 사용, 프롬프트 해시, toon 버전)
- prompts/pNN.txt: 실행에 쓴 프롬프트 사본(재현용)
- samples.jsonl: 표본 1건마다 한 줄. summary 는 보고할 때마다 이 파일에서 다시 계산한다.
비율에는 윌슨 95% 신뢰구간을 붙인다. 표본이 작으면 구간이 넓으므로 탐색용으로만 읽는다.
"""
import concurrent.futures
import datetime
import hashlib
import json
import math
import os
import random
import re
import shutil
import statistics
import threading
import time
import urllib.parse

from PIL import Image, ImageDraw, ImageFont, ImageOps

from . import __version__, imaging, lettering, review
from .util import FONT_DIR, RATIO_MAX, RATIO_MIN, ToonError, now, read_json, write_json

LABEL_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
# 검수 신뢰도 측정 변형: (이름, 글자 크기 비율, 글자색)
PROBE_VARIANTS = (("big_dark", 0.07, (0, 0, 0)), ("small_light", 0.03, (150, 150, 150)))
FACTORS = ("image_model", "vision_model", "api_style", "base_url", "resolution", "use_refs", "refs", "attempts",
           "parallel", "prompts", "pages", "runs", "text", "repeat")


def bench_dir(proj):
    return os.path.join(proj.root, "bench")


def make_run_dir(proj, label=None):
    if label and not LABEL_RE.match(label):
        raise ToonError("--label 은 영문, 숫자, _, - 로 40자 이내여야 합니다: %s" % label)
    run_id = datetime.datetime.now().strftime("%Y%m%d-%H%M%S") + ("-" + label if label else "")
    path = os.path.join(bench_dir(proj), run_id)
    os.makedirs(bench_dir(proj), exist_ok=True)
    try:
        os.mkdir(path)  # 같은 이름이 있으면 실패한다(동시 실행 충돌 방지)
    except FileExistsError:
        raise ToonError("같은 이름의 실험 폴더가 있습니다: %s (--label 을 바꾸거나 1초 뒤 다시 실행)" % run_id)
    return run_id, path


def run_path(proj, run_id):
    path = os.path.join(bench_dir(proj), run_id)
    if not os.path.isfile(os.path.join(path, "samples.jsonl")):
        raise ToonError("실험 결과가 없습니다: %s (toon bench list 로 확인)" % run_id)
    return path


def rate(k, n):
    """비율과 윌슨 95% 신뢰구간. 표본이 없으면 None."""
    if not n:
        return None
    z = 1.96
    p = k / float(n)
    center = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return {"k": k, "n": n, "rate": round(p, 3), "ci95": [round(max(0.0, center - half), 3), round(min(1.0, center + half), 3)]}


def error_kind(message):
    """오류 문장을 집계용 분류로 바꾼다."""
    m = re.search(r"HTTP (\d{3})", message)
    if m:
        return "http_" + m.group(1)
    if "timed out" in message or "시간" in message:
        return "timeout"
    if "연결 실패" in message:
        return "connection"
    if "열 수 없습니다" in message or "base64" in message:
        return "bad_image"
    return "other"


def scrub(message):
    """기록에 남기기 전에 키·토큰 모양 문자열을 가린다."""
    return re.sub(r"(Bearer\s+)\S+|(xai-|sk-)[A-Za-z0-9_-]{8,}", "[redacted]", message)[:300]


def load_prompts(proj, ep, pages, prompt_dir=None, use_refs=True):
    """장별 (프롬프트 텍스트, 참조 이미지 경로들). prompt_dir 에 pNN.txt 가 있으면 그 프롬프트를 쓴다."""
    jp = os.path.join(proj.ep_dir(ep), "jobs.json")
    if not os.path.isfile(jp):
        raise ToonError("jobs.json 이 없습니다. toon prompt %d 로 장별 프롬프트부터 만드세요." % ep)
    by_page = dict((j["page"], j) for j in read_json(jp))
    prompts = {}
    for n in pages:
        if n not in by_page:
            raise ToonError("%d장 프롬프트가 jobs.json 에 없습니다. toon prompt %d --pages %d 를 먼저 실행하세요." % (n, ep, n))
        job = by_page[n]
        path = proj.resolve(job["prompt_file"])
        override = os.path.join(prompt_dir, "p%02d.txt" % n) if prompt_dir else None
        if override and os.path.isfile(override):
            path = override
        with open(path, encoding="utf-8") as f:
            text = f.read()
        refs = [proj.resolve(r) for r in job.get("referenced_image_paths", [])] if use_refs else []
        prompts[n] = (text, refs, path)
    return prompts


def _generate_sample(client, proj, page, text, refs, k, out_dir, resolution, do_review):
    n = page["n"]
    sample = {"page": n, "run": k, "endpoint": "edits" if refs else "generations", "n_refs": len(refs)}
    started = time.monotonic()
    try:
        if refs:
            raw, meta = client.edit_image(text, refs, resolution=resolution)
        else:
            raw, meta = client.generate_image(text, resolution=resolution)
        sample["latency_s"] = round(time.monotonic() - started, 2)
        path = os.path.join(out_dir, "p%02d_r%d.png" % (n, k))
        info = imaging.fit_portrait(raw, path)
        sw, sh = info["source_size"]
        w, h = info["size"]
        sample.update(file=os.path.basename(path), source_size=info["source_size"], size=info["size"], cropped=info["cropped"],
                      source_ratio_ok=RATIO_MIN <= sw / float(sh) <= RATIO_MAX,
                      final_ratio_ok=RATIO_MIN <= w / float(h) <= RATIO_MAX,
                      sha1=review.file_hash(path), generation_id=meta.get("generation_id"),
                      revised_prompt=meta.get("revised_prompt"))
    except Exception as e:  # 실패도 측정 대상이므로 기록하고 계속한다
        sample.update(error=scrub(str(e)), error_kind=error_kind(str(e)))
        sample.setdefault("latency_s", round(time.monotonic() - started, 2))
        return sample
    if do_review:
        try:
            sample["issues"] = review.review_image(client, proj, page, path, "gen")
        except Exception as e:
            sample["review_error"] = scrub(str(e))
    return sample


def collect(tasks, worker, out_dir, parallel, sort_key):
    """tasks 를 병렬로 처리하며 끝나는 대로 samples.jsonl 에 한 줄씩 덧붙인다(중단돼도 기록이 남는다).
    모두 끝나면 sort_key 순서로 다시 쓴다."""
    path = os.path.join(out_dir, "samples.jsonl")
    lock = threading.Lock()
    rows = []
    with open(path, "a", encoding="utf-8") as f:
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(parallel, len(tasks)))) as pool:
            for future in concurrent.futures.as_completed([pool.submit(worker, t) for t in tasks]):
                row = future.result()
                with lock:
                    rows.append(row)
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")
                    f.flush()
    rows.sort(key=sort_key)
    with open(path, "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return rows


def run(proj, ep, sb, pages, client, runs, resolution, do_review, label=None, parallel=4,
        prompt_dir=None, use_refs=True, out=print):
    """pages x runs 번 생성(과 검수)을 하고 run_id 를 돌려준다."""
    prompts = load_prompts(proj, ep, pages, prompt_dir, use_refs)  # 시작할 때 한 번 읽어 고정한다
    run_id, out_dir = make_run_dir(proj, label)
    os.mkdir(os.path.join(out_dir, "prompts"))
    for n, (text, refs, _) in prompts.items():
        with open(os.path.join(out_dir, "prompts", "p%02d.txt" % n), "w", encoding="utf-8") as f:
            f.write(text)
    ref_files = sorted(set(r for _, refs, _ in prompts.values() for r in refs))
    config = {"kind": "generation", "run_id": run_id, "episode": ep, "pages": pages, "runs": runs, "review": do_review,
              "resolution": resolution, "use_refs": use_refs, "parallel": parallel, "attempts": client.config.attempts,
              "prompt_set": os.path.basename(os.path.abspath(prompt_dir)) if prompt_dir else "jobs.json",
              "refs_sha1": dict((os.path.basename(r), review.file_hash(r)) for r in ref_files),
              "prompt_sha1": dict((str(n), review.file_hash(os.path.join(out_dir, "prompts", "p%02d.txt" % n))) for n in prompts),
              "toon_version": __version__, "started": now(), "client": client.config.describe()}
    write_json(os.path.join(out_dir, "config.json"), config)
    tasks = [(lettering.sb_page(sb, n), prompts[n][0], prompts[n][1], k) for n in pages for k in range(1, runs + 1)]
    out("실험 %s: %d장 x %d회 = 생성 %d건%s" % (run_id, len(pages), runs, len(tasks), ", 검수 포함" if do_review else ""))
    collect(tasks, lambda t: _generate_sample(client, proj, t[0], t[1], t[2], t[3], out_dir, resolution, do_review),
            out_dir, parallel, lambda s: (s["page"], s["run"]))
    config["finished"] = now()
    write_json(os.path.join(out_dir, "config.json"), config)
    return run_id


def summarize(samples):
    ok = [s for s in samples if not s.get("error")]
    latency = sorted(s["latency_s"] for s in ok)
    reviewed = [s for s in ok if "issues" in s]

    def failed(s):
        return any(i["severity"] == "error" for i in s["issues"])

    def count(rows, pred):
        return len([r for r in rows if pred(r)])

    kinds = sorted(set(s["error_kind"] for s in samples if s.get("error")))
    types = sorted(set(i["type"] for s in reviewed for i in s["issues"]))
    sizes = {}
    for s in ok:
        key = "%dx%d" % tuple(s["source_size"])
        sizes[key] = sizes.get(key, 0) + 1
    by_page = {}
    for n in sorted(set(s["page"] for s in samples)):
        rows = [s for s in samples if s["page"] == n]
        page_reviewed = [s for s in rows if "issues" in s]
        by_page[str(n)] = {"samples": len(rows), "error": rate(count(rows, lambda s: s.get("error")), len(rows)),
                           "review_fail": rate(count(page_reviewed, failed), len(page_reviewed))}
    return {
        "kind": "generation", "samples": len(samples),
        "error": rate(len(samples) - len(ok), len(samples)),
        "error_by_kind": dict((k, count(samples, lambda s, k=k: s.get("error_kind") == k)) for k in kinds),
        "source_ratio_ok": rate(count(ok, lambda s: s["source_ratio_ok"]), len(ok)),
        "final_ratio_ok": rate(count(ok, lambda s: s["final_ratio_ok"]), len(ok)),
        "cropped": rate(count(ok, lambda s: s["cropped"]), len(ok)),
        "source_sizes": sizes,
        "latency_s": {"p50": round(statistics.median(latency), 2),
                      "p90": latency[min(len(latency) - 1, int(math.ceil(0.9 * len(latency))) - 1)],
                      "max": latency[-1]} if latency else None,
        "reviewed": len(reviewed), "review_errors": count(ok, lambda s: s.get("review_error")),
        "review_fail": rate(count(reviewed, failed), len(reviewed)),
        "issue_by_type": dict((t, rate(count(reviewed, lambda s, t=t: any(i["type"] == t for i in s["issues"])), len(reviewed)))
                              for t in types),
        "by_page": by_page,
    }


def inject_text(src, dest, text, size_ratio, color):
    """검수 신뢰도 측정용: 왼쪽 위에 글자를 그려 넣은 사본을 만든다(흰 상자 위)."""
    with Image.open(src) as im:
        im = im.convert("RGB")
    w, h = im.size
    draw = ImageDraw.Draw(im)
    x, y = int(w * 0.08), int(h * 0.10)
    size = max(14, int(w * size_ratio))
    while True:  # 긴 문구는 이미지 폭 안에 들어올 때까지 줄인다
        font = ImageFont.truetype(os.path.join(FONT_DIR, "Pretendard-Bold.otf"), size)
        left, top, right, bottom = draw.textbbox((x, y), text, font=font)
        if right <= w * 0.92 or size <= 14:
            break
        size -= 2
    pad = max(6, int(w * 0.01))
    draw.rectangle([left - pad, top - pad, right + pad, bottom + pad], fill=(255, 255, 255))
    draw.text((x, y), text, fill=color, font=font)
    im.save(dest, "PNG")


def probe(proj, ep, sb, pages, client, text, repeat=1, label=None, parallel=4, out=print):
    """채택 이미지(원본)와 글자를 넣은 사본들을 검수해 stray_text 재현율, 오탐률, 반복 일치율을 잰다.

    변형: clean(원본), big_dark / small_light(허용 밖 글자), allowed(그 장의 in_image_text 를 넣은 대조군, 있을 때만).
    """
    sources = []
    for n in pages:  # 폴더를 만들기 전에 입력부터 검사한다
        page = lettering.sb_page(sb, n)
        allowed = page.get("in_image_text") or []
        if text in allowed:
            raise ToonError("%d장: 삽입 글자 '%s' 가 그 장의 허용 글자 목록에 있습니다. 다른 --text 를 쓰세요." % (n, text))
        sources.append((page, allowed, review.page_image(proj, ep, n, "gen")[0]))
    jobs = []
    run_id, out_dir = make_run_dir(proj, label)
    for page, allowed, src in sources:
        n = page["n"]
        jobs.append((page, "clean", src))
        for name, size_ratio, color in PROBE_VARIANTS:
            dest = os.path.join(out_dir, "p%02d_%s.png" % (n, name))
            inject_text(src, dest, text, size_ratio, color)
            jobs.append((page, name, dest))
        if allowed:
            dest = os.path.join(out_dir, "p%02d_allowed.png" % n)
            inject_text(src, dest, allowed[0], 0.05, (0, 0, 0))
            jobs.append((page, "allowed", dest))
    tasks = [(page, variant, path, k) for page, variant, path in jobs for k in range(1, repeat + 1)]
    write_json(os.path.join(out_dir, "config.json"), {"kind": "probe", "run_id": run_id, "episode": ep, "pages": pages,
                                                      "text": text, "repeat": repeat, "parallel": parallel,
                                                      "images_sha1": dict(("p%02d" % p["n"], review.file_hash(src)) for p, _, src in sources),
                                                      "attempts": client.config.attempts, "toon_version": __version__,
                                                      "started": now(), "client": client.config.describe()})
    out("검수 측정 %s: 이미지 %d장 x 반복 %d = 검수 %d건" % (run_id, len(jobs), repeat, len(tasks)))

    def one(task):
        page, variant, path, k = task
        row = {"page": page["n"], "variant": variant, "repeat": k}
        try:
            row["issues"] = review.review_image(client, proj, page, path, "gen")
        except Exception as e:
            row["review_error"] = scrub(str(e))
        return row

    order = dict((v, i) for i, v in enumerate(["clean"] + [v[0] for v in PROBE_VARIANTS] + ["allowed"]))
    collect(tasks, one, out_dir, parallel, lambda r: (r["page"], order[r["variant"]], r["repeat"]))
    return run_id


def summarize_probe(rows):
    def stray(r):
        return any(i["type"] == "stray_text" for i in r["issues"])

    done = [r for r in rows if "issues" in r]
    # 원본에서 이미 stray_text 를 지적한 장은 삽입 글자를 찾았는지 구분할 수 없으므로 재현율에서 뺀다.
    excluded = sorted(set(r["page"] for r in done if r["variant"] == "clean" and stray(r)))
    injected = [r for r in done if r["variant"] in [v[0] for v in PROBE_VARIANTS] and r["page"] not in excluded]
    out = {"kind": "probe", "reviewed": len(done), "review_errors": len(rows) - len(done), "recall_excluded_pages": excluded,
           "stray_text_recall": rate(len([r for r in injected if stray(r)]), len(injected))}
    for name, _, _ in PROBE_VARIANTS:
        sub = [r for r in injected if r["variant"] == name]
        out["recall_" + name] = rate(len([r for r in sub if stray(r)]), len(sub))
    for variant in ("clean", "allowed"):
        sub = [r for r in done if r["variant"] == variant]
        out["false_positive_" + variant] = rate(len([r for r in sub if stray(r)]), len(sub))
    groups = {}
    for r in done:
        groups.setdefault((r["page"], r["variant"]), []).append(stray(r))
    repeated = [v for v in groups.values() if len(v) > 1]
    out["repeat_agreement"] = rate(len([v for v in repeated if len(set(v)) == 1]), len(repeated))
    return out


def load_run(proj, run_id):
    path = run_path(proj, run_id)
    cfg = read_json(os.path.join(path, "config.json"))
    with open(os.path.join(path, "samples.jsonl"), encoding="utf-8") as f:
        rows = [json.loads(line) for line in f if line.strip()]
    summary = summarize_probe(rows) if cfg["kind"] == "probe" else summarize(rows)
    write_json(os.path.join(path, "summary.json"), summary)  # 캐시. 기준은 samples.jsonl 이다
    return cfg, rows, summary


def fmt_rate(r):
    if not r:
        return "-"
    return "%.0f%% (%d/%d, CI %.0f~%.0f%%)" % (r["rate"] * 100, r["k"], r["n"], r["ci95"][0] * 100, r["ci95"][1] * 100)


def urlhost(url):
    """API 주소에서 호스트만 남긴다(프록시와 직접 연결을 구분하는 조건)."""
    return urllib.parse.urlsplit(url).hostname if url else None


def short_hash(mapping):
    """해시 묶음(dict)을 짧은 지문 하나로 줄인다. 내용이 바뀌면 지문도 바뀐다."""
    if not mapping:
        return None
    return hashlib.sha1(json.dumps(mapping, sort_keys=True).encode("utf-8")).hexdigest()[:10]


def factors(cfg):
    """두 실험을 비교할 때 볼 조건. 검수를 안 한 생성 실험은 검수 모델을 조건으로 보지 않는다."""
    client = cfg.get("client") or {}
    values = dict(client)
    values.update(base_url=urlhost(client.get("base_url")), resolution=cfg.get("resolution"),
                  use_refs=cfg.get("use_refs"), refs=short_hash(cfg.get("refs_sha1") or cfg.get("images_sha1")),
                  attempts=cfg.get("attempts"), parallel=cfg.get("parallel"),
                  prompts=short_hash(cfg.get("prompt_sha1")), pages=",".join(map(str, cfg.get("pages") or [])),
                  runs=cfg.get("runs"), text=cfg.get("text"), repeat=cfg.get("repeat"))
    if cfg.get("kind") == "generation" and not cfg.get("review"):
        values["vision_model"] = None
    return dict((k, values.get(k)) for k in FACTORS)


def report_one(run_id, cfg, s):
    f = factors(cfg)
    lines = ["실험 %s (%s, toon %s, 시도 %s회)" % (run_id, cfg["kind"], cfg.get("toon_version"), cfg.get("attempts")),
             "조건: " + ", ".join("%s=%s" % (k, f[k]) for k in FACTORS if f[k] is not None)]
    if s["kind"] == "probe":
        lines += ["삽입 글자: %s, 반복 %s" % (cfg.get("text"), cfg.get("repeat")),
                  "stray_text 재현율(전체): " + fmt_rate(s["stray_text_recall"]) +
                  (" (원본에서 이미 지적된 장 %s 제외)" % ",".join(map(str, s["recall_excluded_pages"])) if s["recall_excluded_pages"] else "")]
        lines += ["  %s: %s" % (name, fmt_rate(s["recall_" + name])) for name, _, _ in PROBE_VARIANTS]
        lines += ["오탐률(원본): " + fmt_rate(s["false_positive_clean"]),
                  "오탐률(허용 글자 대조군): " + fmt_rate(s["false_positive_allowed"]),
                  "반복 판정 일치율: " + fmt_rate(s["repeat_agreement"]),
                  "검수 실패: %d" % s["review_errors"],
                  "합성 글자는 실제 그림 속 글자보다 찾기 쉬우므로 재현율은 높게 나오는 쪽입니다."]
        return lines
    lat = s.get("latency_s") or {}
    lines += ["표본 %d (장 %s x %s회, 병렬 %s)" % (s["samples"], ",".join(map(str, cfg.get("pages", []))), cfg.get("runs"), cfg.get("parallel")),
              "생성 오류(첫 시도 기준이면 attempts=1): " + fmt_rate(s["error"]) +
              ("  " + ", ".join("%s %d" % kv for kv in sorted(s["error_by_kind"].items())) if s["error_by_kind"] else ""),
              "원본 4:5: " + fmt_rate(s["source_ratio_ok"]) + ", 최종 4:5: " + fmt_rate(s["final_ratio_ok"]) + ", 크롭: " + fmt_rate(s["cropped"]),
              "원본 크기: " + ", ".join("%s x%d" % kv for kv in sorted(s["source_sizes"].items())),
              "지연(초): p50 %s, p90 %s, 최대 %s" % (lat.get("p50", "-"), lat.get("p90", "-"), lat.get("max", "-")),
              "검수 오류 판정: " + fmt_rate(s["review_fail"]) + (" (검수 실패 %d)" % s["review_errors"] if s["review_errors"] else "")]
    lines += ["  지적 %s: %s" % (t, fmt_rate(r)) for t, r in sorted(s["issue_by_type"].items())]
    for n, p in sorted(s["by_page"].items(), key=lambda kv: int(kv[0])):
        lines.append("  %s장: 표본 %d, 생성 오류 %s, 검수 오류 판정 %s" % (n, p["samples"], fmt_rate(p["error"]), fmt_rate(p["review_fail"])))
    return lines


def report(proj, run_ids):
    """실험 1개면 요약, 2개면 조건 차이와 지표를 나란히 보여 준다."""
    if len(run_ids) > 2:
        raise ToonError("report 는 실험 1개(요약) 또는 2개(비교)만 받습니다.")
    loaded = [load_run(proj, r) for r in run_ids]
    if len(loaded) == 1:
        cfg, _, s = loaded[0]
        return "\n".join(report_one(run_ids[0], cfg, s))
    (ca, _, sa), (cb, _, sb_) = loaded
    if sa["kind"] != sb_["kind"]:
        raise ToonError("종류가 다른 실험은 비교할 수 없습니다: %s(%s), %s(%s)" % (run_ids[0], sa["kind"], run_ids[1], sb_["kind"]))
    fa, fb = factors(ca), factors(cb)
    changed = [k for k in FACTORS if fa[k] != fb[k]]
    if "use_refs" in changed and "refs" in changed:
        changed.remove("refs")  # 참조를 끄면 참조 해시도 따라 바뀐다. 같은 변화를 두 번 세지 않는다
    lines = ["바뀐 조건: " + (", ".join("%s %s → %s" % (k, fa[k], fb[k]) for k in changed) or "없음")]
    if len(changed) > 1:
        lines.append("경고: 조건이 %d개 바뀌어 어느 조건 때문에 달라졌는지 구분할 수 없습니다." % len(changed))
    keys = (["stray_text_recall", "recall_big_dark", "recall_small_light", "false_positive_clean", "false_positive_allowed", "repeat_agreement"]
            if sa["kind"] == "probe" else ["error", "source_ratio_ok", "final_ratio_ok", "cropped", "review_fail"])
    lines.append("%-24s %-32s %s" % ("지표", run_ids[0], run_ids[1]))
    lines += ["%-24s %-32s %s" % (k, fmt_rate(sa.get(k)), fmt_rate(sb_.get(k))) for k in keys]
    if sa["kind"] == "generation":
        lines.append("%-24s %-32s %s" % ("latency_p50_s", (sa.get("latency_s") or {}).get("p50", "-"), (sb_.get("latency_s") or {}).get("p50", "-")))
        lines += ["%-24s %-32s %s" % ("issue:" + t, fmt_rate(sa["issue_by_type"].get(t)), fmt_rate(sb_["issue_by_type"].get(t)))
                  for t in sorted(set(sa["issue_by_type"]) | set(sb_["issue_by_type"]))]
        common = sorted(set(sa["by_page"]) & set(sb_["by_page"]), key=int)
        lines.append("장별 검수 오류 판정(공통 장 %d개):" % len(common))
        lines += ["  %s장: %s | %s" % (n, fmt_rate(sa["by_page"][n]["review_fail"]), fmt_rate(sb_["by_page"][n]["review_fail"])) for n in common]
    lines.append("신뢰구간이 겹치면 차이가 우연일 수 있습니다. 같은 장의 반복은 독립 표본이 아니므로 장별 결과를 함께 보세요.")
    return "\n".join(lines)


def blind_sheet(proj, run_a, run_b, seed=None):
    """두 실험의 같은 장·같은 회차 그림을 좌우 무작위로 배치한 비교 시트와 정답 키를 만든다(사람 평가용)."""
    ca, ra, _ = load_run(proj, run_a)
    cb, rb, _ = load_run(proj, run_b)
    if ca["kind"] != "generation" or cb["kind"] != "generation":
        raise ToonError("비교 시트는 생성 실험(toon bench run) 결과로만 만듭니다.")
    files_a = dict(((s["page"], s["run"]), s["file"]) for s in ra if s.get("file"))
    files_b = dict(((s["page"], s["run"]), s["file"]) for s in rb if s.get("file"))
    pairs = sorted(set(files_a) & set(files_b))
    if not pairs:
        raise ToonError("두 실험에 공통인 장·회차가 없습니다.")
    rng = random.Random(seed)
    cell_w, cell_h, pad = 360, 450, 16
    sheet = Image.new("RGB", (pad + 2 * (cell_w + pad), pad + len(pairs) * (cell_h + 40 + pad)), (255, 255, 255))
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.truetype(os.path.join(FONT_DIR, "Pretendard-Bold.otf"), 24)
    key = []
    for i, (n, k) in enumerate(pairs):
        left_is_a = rng.random() < 0.5
        order = [(run_a, files_a[(n, k)]), (run_b, files_b[(n, k)])]
        if not left_is_a:
            order.reverse()
        y = pad + i * (cell_h + 40 + pad)
        for j, (run_id, name) in enumerate(order):
            x = pad + j * (cell_w + pad)
            with Image.open(os.path.join(bench_dir(proj), run_id, name)) as im:
                cell = ImageOps.pad(im.convert("RGB"), (cell_w, cell_h), color=(235, 235, 235))  # 비율 유지
                sheet.paste(cell, (x, y + 40))
            draw.text((x, y + 4), "#%d %s  (%d장 %d회)" % (i + 1, "LR"[j], n, k), fill=(0, 0, 0), font=font)
        key.append({"item": i + 1, "page": n, "run": k, "L": order[0][0], "R": order[1][0]})
    out_dir = os.path.join(bench_dir(proj), "sheets")
    os.makedirs(out_dir, exist_ok=True)
    stem = "%s__vs__%s__seed%s" % (run_a, run_b, seed if seed is not None else datetime.datetime.now().strftime("%H%M%S"))
    sheet_path = os.path.join(out_dir, stem + ".png")
    if os.path.exists(sheet_path):
        raise ToonError("같은 비교 시트가 이미 있습니다(평가 중인 정답 키를 덮어쓰지 않습니다): %s" % sheet_path)
    sheet.save(sheet_path)
    write_json(os.path.join(out_dir, stem + ".key.json"), key)
    return sheet_path, os.path.join(out_dir, stem + ".key.json")


def list_runs(proj):
    base = bench_dir(proj)
    rows = []
    for name in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        cfg_path = os.path.join(base, name, "config.json")
        if os.path.isfile(cfg_path) and os.path.isfile(os.path.join(base, name, "samples.jsonl")):
            cfg = read_json(cfg_path)
            f = factors(cfg)
            rows.append("%s  %s  %s" % (name, cfg["kind"], "vision=%s" % f["vision_model"] if cfg["kind"] == "probe"
                                        else "image=%s resolution=%s refs=%s" % (f["image_model"], f["resolution"], f["use_refs"])))
    return "\n".join(rows) or "실험 결과가 없습니다."

