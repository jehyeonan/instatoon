"""Grok 경로 E2E: 가짜 Grok API 서버로 예제 시리즈를 style render → character render → render → review → letter → qa → approve → export 까지 돌린다.
키와 네트워크가 필요 없다. 사용: python tests/e2e_grok.py"""
import os
import shutil
import tempfile

import helpers
from fake_grok import FakeGrok


def run(*a):
    code, o, e = helpers.toon(*a)
    print("$ toon", " ".join(a[2:]), "->", code)
    if code != 0:
        print(o.rstrip()[-1500:])
        print(e.rstrip())
    return code


def main():
    work = tempfile.mkdtemp(prefix="toon_e2e_grok_")
    root = os.path.join(work, "series")
    shutil.copytree(helpers.EXAMPLE, root, ignore=shutil.ignore_patterns("*.jpg"))
    r = ["--root", root]
    with FakeGrok() as g:
        os.environ.update(XAI_API_KEY="e2e-key", XAI_BASE_URL=g.base_url)
        assert run(*(r + ["doctor", "--online"])) == 0
        assert run(*(r + ["style", "prompt", "--presets", "bw_manga"])) == 0
        assert run(*(r + ["style", "render"])) == 0
        assert run(*(r + ["style", "approve"])) == 0
        assert run(*(r + ["character", "prompt", "yunseo"])) == 0
        assert run(*(r + ["character", "render", "yunseo"])) == 0
        assert run(*(r + ["character", "approve", "yunseo"])) == 0
        assert run(*(r + ["prompt", "1"])) == 0
        assert run(*(r + ["render", "1", "--dry-run"])) == 0
        assert run(*(r + ["render", "1"])) == 0
        assert run(*(r + ["review", "1"])) == 0
        assert run(*(r + ["letter", "1"])) == 0
        assert run(*(r + ["review", "1", "--stage", "lettered"])) == 0
        assert run(*(r + ["qa", "1"])) == 0
        for n in range(1, 9):
            assert run(*(r + ["approve", "1", str(n)])) == 0
        assert run(*(r + ["export", "1"])) == 0
        paths = [q["path"].rsplit("/v1", 1)[-1] for q in g.requests]
    print("Grok 요청:", ", ".join("%s x%d" % (p, paths.count(p)) for p in sorted(set(paths))))
    assert paths.count("/images/edits") == 9  # 시트 1 + 장 8
    assert os.path.isfile(os.path.join(root, "episodes/ep01/out/preview.jpg"))
    shutil.rmtree(work, ignore_errors=True)
    print("Grok 경로 E2E 통과")


if __name__ == "__main__":
    main()
