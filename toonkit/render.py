"""Grok 으로 이미지를 생성해 바로 등록한다(toon render, toon character render, toon style render).

에이전트가 image_gen 을 부르는 대신, 이미 만든 프롬프트 파일과 참조 이미지를 Grok 이미지 API 로 보낸다.
참조 이미지가 있으면 /images/edits, 없으면 /images/generations 를 쓴다. 결과는 4:5 로 맞춘 뒤
각 명령의 기존 등록 함수(ingest)로 넘기므로 버전 기록, rejected 처리, 승인 해제 규칙이 그대로 적용된다.
"""
import concurrent.futures
import os
import shutil
import tempfile

from . import imaging
from .xai import MAX_EDIT_IMAGES
from .util import ToonError


class Job(object):
    """생성 1건. register(path, origin) 은 등록 후 rejected 사유(없으면 None)를 돌려준다."""

    def __init__(self, label, slug, prompt_file, refs, register, crop=True):
        self.label = label
        self.slug = slug
        self.prompt_file = prompt_file
        self.refs = list(refs)
        self.register = register
        self.crop = crop

    def endpoint(self):
        return "edits" if self.refs else "generations"


def describe(jobs, config, resolution):
    """--dry-run 출력: 보낼 요청을 보여 준다(API 는 호출하지 않는다)."""
    lines = ["Grok 요청 %d건 (model=%s, resolution=%s, base_url=%s, api_style=%s)"
             % (len(jobs), config.image_model, resolution, config.base_url, config.api_style)]
    for job in jobs:
        warn = " — 오류: 참조 이미지는 %d장까지" % MAX_EDIT_IMAGES if len(job.refs) > MAX_EDIT_IMAGES else ""
        lines.append("  %s: /images/%s, 참조 이미지 %d장, 프롬프트 %s%s" % (job.label, job.endpoint(), len(job.refs), job.prompt_file, warn))
    return "\n".join(lines)


def _generate(client, job, resolution):
    with open(job.prompt_file, encoding="utf-8") as f:
        prompt = f.read()
    if job.refs:
        return client.edit_image(prompt, job.refs, resolution=resolution)
    return client.generate_image(prompt, resolution=resolution)


def run(jobs, client, resolution="2k", retries=2, parallel=4, out=print):
    """jobs 를 병렬로 생성하고 차례대로 등록한다. (성공 label 목록, {실패 label: 사유})

    API 오류는 클라이언트가 이미 재시도했으므로 다시 보내지 않는다. 비율이 맞지 않아 rejected 로
    등록된 결과만 retries 번까지 다시 생성한다. 등록은 한 번에 하나씩 해서 버전 번호가 겹치지 않는다.
    """
    for job in jobs:
        if not os.path.isfile(job.prompt_file):
            raise ToonError("%s: 프롬프트 파일이 없습니다: %s" % (job.label, job.prompt_file))
        for ref in job.refs:
            if not os.path.isfile(ref):
                raise ToonError("%s: 참조 이미지가 없습니다: %s" % (job.label, ref))
        if len(job.refs) > MAX_EDIT_IMAGES:
            raise ToonError("%s: 참조 이미지가 %d장입니다. Grok 이미지 편집은 %d장까지 받습니다(요청 전 중단)."
                            % (job.label, len(job.refs), MAX_EDIT_IMAGES))
    done, failed = [], {}
    pending = list(jobs)
    tmp = tempfile.mkdtemp(prefix="toon_grok_")
    try:
        for attempt in range(retries + 1):
            if not pending:
                break
            workers = max(1, min(parallel, len(pending)))
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [(job, pool.submit(_generate, client, job, resolution)) for job in pending]
            retry = []
            for job, future in futures:
                try:
                    raw, meta = future.result()
                    path = os.path.join(tmp, "%s_try%d.png" % (job.slug, attempt + 1))
                    info = imaging.fit_portrait(raw, path, crop=job.crop)
                    origin = dict(meta, resolution=resolution, source_size=info["source_size"], cropped=info["cropped"])
                    reason = job.register(path, origin)
                except Exception as e:  # 한 건이 실패해도 나머지 결과는 등록한다(이미 비용이 든 결과다)
                    failed[job.label] = str(e)
                    out("%s: 생성 실패 — %s" % (job.label, e))
                    continue
                if not reason:
                    done.append(job.label)
                elif attempt < retries:
                    retry.append(job)
                    out("%s: 다시 생성합니다(%d/%d)." % (job.label, attempt + 1, retries))
                else:
                    failed[job.label] = reason
            pending = retry
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return done, failed
