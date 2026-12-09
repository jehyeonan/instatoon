"""Grok 비전 검수(toon review).

자동 qa 는 그림 내용을 보지 못한다(캐릭터 속성, 그림 속 글자, 로고, 풍선이 얼굴을 가리는지).
이 모듈은 장 이미지와 등장인물의 승인 시트를 Grok 비전 모델에 보여 주고, qa-checklist 의
시각 점검 항목을 JSON 으로 판정받는다. 결과는 episodes/epNN/review.json 에 남고,
검수한 이미지가 지금도 같은 파일일 때만 toon qa 경고로 이어진다.
"""
import concurrent.futures
import hashlib
import json
import os
import re

from . import lettering
from .util import ToonError, now, read_json, write_json

STAGES = ("gen", "lettered")
ISSUE_TYPES = ("stray_text", "logo", "character", "real_person", "gaze", "layout", "balloon", "scene", "other")
SEVERITIES = ("error", "warning")

COMMON = """You are a strict QA reviewer for a Korean Instagram webtoon (4:5 vertical comic page).
The FIRST attached image is the page under review. Any further images are the approved character reference sheets, in this order: {sheets}.
Scene the page should show: {scene}
Characters that should appear: {cast}
Text allowed inside the artwork (anything else is a problem): {allow}
"""

GEN_CHECKS = """Check the artwork (speech bubbles are added later, so there must be none yet):
1. stray_text: any letters, numbers, fake writing, signs, screen text or speech bubbles that are not in the allowed list.
2. logo: brand marks or logos on clothes, devices, cups, bags, signs.
3. character: each character's look differs from the sheet or from these required attributes: {attrs}
4. real_person: a face that resembles a real or famous person.
5. gaze: a person looks at a phone/laptop/monitor whose screen faces the viewer instead of the person.
6. layout: not enough clean empty space for speech bubbles, or the requested empty area is filled.
7. scene: props, number of people or action contradict the scene.
"""

LETTERED_CHECKS = """This is the lettered page: speech bubbles, captions, sound effects and titles were added on purpose.
Text added on purpose by lettering (never report these as stray text): {added}
At this stage do not report scene, pose, layout or empty-space issues; only check:
1. balloon: a bubble, caption or title covers a face, hands or a key prop; a tail points at the wrong person; text is cut off or too small to read.
2. stray_text: text drawn inside the artwork itself that is neither added lettering nor in the allowed list.
3. character: a character's look differs from the sheet or from these required attributes: {attrs}
"""

ANSWER = """Answer with JSON only, no prose, in this exact shape:
{{"issues": [{{"type": "<one of: {types}>", "severity": "error|warning", "detail": "<short description in Korean>"}}]}}
Use "error" only for problems that clearly need regeneration or re-lettering. Return {{"issues": []}} when the page is fine."""


def file_hash(path):
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def page_image(proj, ep, n, stage):
    """검수할 이미지 경로와 채택 버전. 없으면 ToonError."""
    v, src = proj.chosen_file(ep, n)
    if stage == "lettered":
        src = os.path.join(proj.page_dir(ep, n), "lettered.png")
        if not os.path.isfile(src):
            raise ToonError("%d장: lettered.png 가 없습니다. toon letter 를 먼저 실행하세요." % n)
    elif not src or not os.path.isfile(src):
        raise ToonError("%d장: 채택된 이미지가 없습니다. %s" % (n, proj.no_image_hint(ep, n)))
    return src, v


def lettered_texts(proj, page):
    """식자로 일부러 얹은 글자: 대사, 표지 제목·라벨, 엔딩 문구."""
    texts = [str(ln.get("text", "")) for ln in page.get("lines") or [] if isinstance(ln, dict)]
    if page.get("kind") == "cover":
        texts += [str(t) for t in page.get("cover_title") or []]
        texts.append("series title and episode label (e.g. %s)" % proj.series.get("title", ""))
    if page.get("kind") == "ending":
        ending = proj.series.get("ending") or {}
        texts += [str(ending[k]) for k in ("series_line", "tagline", "follow_text") if ending.get(k)]
    return texts


def build_question(proj, page, stage):
    cast, attrs, sheets = [], [], []
    for cid in page.get("cast") or []:
        c = proj.load_char(cid)
        cast.append("%s (%s)" % (c.get("name", cid), (c.get("lock_prompt") or "").strip() or "no description"))
        attrs += c.get("check_attributes") or []
        if proj.approved_sheet(cid):
            sheets.append(c.get("name", cid))
    allow = page.get("in_image_text") or []
    text = COMMON.format(sheets=", ".join(sheets) or "none", scene=str(page.get("scene", "")).strip(),
                         cast="; ".join(cast) or "none",
                         allow=", ".join('"%s"' % t for t in allow) or "none (no text at all)")
    checks = LETTERED_CHECKS if stage == "lettered" else GEN_CHECKS
    added = "; ".join('"%s"' % t for t in lettered_texts(proj, page)) or "none"
    text += "\n" + checks.format(attrs="; ".join(attrs) or "(none listed)", added=added)
    text += "\n" + ANSWER.format(types=", ".join(ISSUE_TYPES))
    return text


def parse_issues(answer):
    """모델 답에서 issues 목록을 꺼낸다. 형식이 틀린 항목은 type=other, severity=warning 으로 고친다."""
    m = re.search(r"\{.*\}", answer, re.S)
    if not m:
        raise ToonError("Grok 검수 답에서 JSON 을 찾지 못했습니다: %s" % answer.strip()[:200])
    try:
        data = json.loads(m.group(0))
    except ValueError:
        raise ToonError("Grok 검수 답의 JSON 형식이 틀렸습니다: %s" % m.group(0)[:200])
    issues = []
    for it in data.get("issues") or []:
        if not isinstance(it, dict) or not str(it.get("detail", "")).strip():
            continue
        issues.append({"type": it.get("type") if it.get("type") in ISSUE_TYPES else "other",
                       "severity": it.get("severity") if it.get("severity") in SEVERITIES else "warning",
                       "detail": str(it["detail"]).strip()})
    return issues


def review_image(client, proj, page, image_path, stage):
    """이미지 파일 하나를 장(page)의 콘티 기준으로 검수해 issues 목록을 돌려준다(toon bench 도 쓴다)."""
    sheets = [s for s in (proj.approved_sheet(c) for c in page.get("cast") or []) if s]
    answer = client.ask_about_images(build_question(proj, page, stage), [image_path] + sheets)
    return parse_issues(answer)


def review_page(client, proj, ep, sb, n, stage):
    page = lettering.sb_page(sb, n)
    src, v = page_image(proj, ep, n, stage)
    sha1 = file_hash(src)  # 호출 전에 계산해 판정과 이미지가 어긋나지 않게 한다
    issues = review_image(client, proj, page, src, stage)
    return {"page": n, "stage": stage, "version": v, "image": proj.store_path(src), "sha1": sha1,
            "issues": issues, "ts": now()}


def review_path(proj, ep):
    return os.path.join(proj.ep_dir(ep), "review.json")


def load(proj, ep):
    p = review_path(proj, ep)
    return read_json(p) if os.path.isfile(p) else {"episode": ep, "pages": {}}


def run(proj, ep, sb, pages, client, stage, parallel=4):
    """pages 를 병렬로 검수하고 성공한 장만 review.json 에 장·단계별로 덮어쓴다. (결과 목록, {장: 실패 사유})"""
    def one(n):
        try:
            return review_page(client, proj, ep, sb, n, stage), None
        except Exception as e:  # 한 장이 실패해도 다른 장의 판정은 남긴다
            return None, (n, str(e))

    workers = max(1, min(parallel, len(pages)))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        outcomes = list(pool.map(one, pages))
    results = [r for r, _ in outcomes if r]
    failed = dict(f for _, f in outcomes if f)
    data = load(proj, ep)
    data["model"] = client.config.vision_model
    for r in results:
        data["pages"].setdefault(str(r["page"]), {})[stage] = r
    if results:
        write_json(review_path(proj, ep), data)
    return results, failed


def current_issues(proj, ep, n):
    """검수한 이미지가 지금 채택된 이미지(gen) 또는 지금의 lettered.png 와 같은 단계의 문제만 돌려준다. [(stage, issue)]"""
    found = []
    for stage, r in sorted((load(proj, ep)["pages"].get(str(n)) or {}).items()):
        try:
            path, _ = page_image(proj, ep, n, stage)
        except ToonError:
            continue
        if file_hash(path) == r.get("sha1"):
            found += [(stage, it) for it in r.get("issues") or []]
    return found
