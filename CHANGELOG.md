# 변경 기록

## 0.3.0 (2026-12-09)

- `toon bench`: 연구용 실험 도구. run(반복 생성·검수, 첫 시도 오류 분류, 원본·최종 비율, 지연 p50·p90, 검수 지적률, 윌슨 신뢰구간, 프롬프트 사본), probe(Grok 검수 재현율·오탐률·반복 일치율), report(1개 요약, 2개 비교와 조건 혼입 경고), sheet(사람 평가용 블라인드 비교 시트), list. 에피소드 기록을 건드리지 않아 잠금 없이 실행.
- review: 임의 이미지 파일을 검수하는 review_image 분리.
- 문서: references/research-guide.md 와 실제 Grok 탐색 실험 결과.

## 0.2.1 (2026-12-07)

- 예제 미리보기(ep01_preview.jpg, sheet_preview.jpg)를 Grok 경로로 끝까지 만든 결과로 교체하고, 새 그림에 맞게 예제 letter.json 3개(2·3·5장)의 풍선 위치를 고침.
- `toon review --stage lettered`: 식자로 넣은 대사·효과음·표지·엔딩 문구를 질문에 알려 주어, 이를 허용 밖 글자로 지적하던 오탐을 없앰.

- 실제 Grok 이미지 생성 검증(OpenAI 호환 xAI 이미지 중계 경유) 뒤 수정: OpenAI 호환 형식에서 해상도를 quality 로도 전달(2k 요청이 864x1152 로 오던 문제), `toon review` 가 `--pages` 없이 실행되면 이미지가 있는 장만 검수.
- 문서에 실측 해상도와 시트 레이아웃이 섞여 나온 사례를 기록.

## 0.2.0 (2026-12-06)

xAI Grok 연동을 추가했다. Codex image_gen 경로는 그대로 쓸 수 있다.

- `toon render`, `toon character render`, `toon style render`: 프롬프트 파일과 참조 이미지를 Grok 이미지 API(/images/generations, /images/edits)로 보내고 결과를 4:5 로 맞춰 등록한다. 병렬 요청, 순차 등록, rejected 결과만 재생성, `--dry-run`, 이미 이미지가 있는 장 건너뛰기(`--force` 로 재생성).
- `toon review`: Grok 비전 모델이 장 이미지와 캐릭터 시트를 보고 허용 밖 글자, 로고, 캐릭터 속성, 실존 인물, 시선, 여백, 풍선 가림을 판정한다. 결과는 review.json 과 `toon qa` 경고로 남고, 이미지가 바뀌면 무효가 된다.
- `toon doctor`: 실행 환경과 Grok 설정 점검, `--online` 으로 모델 목록 조회.
- 등록 기록(page.json, character.json, series.json 샘플, ledger.jsonl)에 생성 출처(provider, model, endpoint, generation_id, 크롭 여부)를 남긴다.
- xai 클라이언트: 표준 라이브러리만 사용, 일시 오류 재시도(Retry-After 반영), 리다이렉트 차단, 원격 http 로 키 전송 거부, 키 비출력.
- 투명 배경으로 온 생성 결과를 흰 바탕에 합성한다.
- 문서: references/grok-guide.md, README.en.md, SKILL.md 의 Grok 경로, qa-checklist 의 Grok 검수.
- 테스트: 가짜 Grok API 서버(tests/fake_grok.py) 기반 테스트, GitHub Actions(Python 3.10, 3.13).

## 0.1.0 (2026-11-15)

- 첫 공개 버전: 시리즈 기획, 그림체 프리셋, 캐릭터 시트, 포맷 16종, 콘티, Codex image_gen 연동, 식자, QA, 내보내기.
