# Grok 연동 가이드

instatoon 은 두 가지 이미지 경로를 지원한다.

- **Codex 경로(기본)**: 에이전트가 Codex 내장 image_gen 을 부르고 `toon ingest` 로 등록한다. API 키가 필요 없다.
- **Grok 경로**: `toon render`, `toon character render`, `toon style render` 가 같은 프롬프트 파일과 참조 이미지를 xAI 이미지 API 로 보내고 결과를 바로 등록한다. `toon review` 는 Grok 비전 모델로 그림 내용을 검수한다.

두 경로는 같은 파일(prompt_vN.txt, jobs.json, page.json, ledger.jsonl)을 쓰므로 한 에피소드 안에서 섞어 써도 된다.

## 설정

| 환경 변수 | 기본값 | 설명 |
| --- | --- | --- |
| XAI_API_KEY | 없음 | xAI API 키(https://console.x.ai). 기본 주소를 쓸 때 필요 |
| XAI_BASE_URL | https://api.x.ai/v1 | OpenAI 호환 프록시를 거칠 때 바꾼다 |
| INSTATOON_GROK_API_STYLE | xai | 편집 요청의 참조 이미지 형식. xai: `{"url", "type": "image_url"}`, openai: `{"image_url"}` |
| INSTATOON_GROK_IMAGE_MODEL | grok-imagine-image-2.0 | 이미지 생성·편집 모델 |
| INSTATOON_GROK_VISION_MODEL | grok-4.7 | toon review 의 비전 모델 |

`toon doctor` 로 설정을 보고, `toon doctor --online` 으로 모델 목록까지 조회한다. 키는 어디에도 출력하거나 기록하지 않는다.

## 요청 방식

| 명령 | 참조 이미지 | 엔드포인트 | 4:5 처리 |
| --- | --- | --- | --- |
| toon render <ep> | 등장인물의 승인 시트(jobs.json) | 시트가 있으면 /images/edits, 없으면 /images/generations | 중앙 크롭 |
| toon character render <id> | 승인된 그림체 샘플 | 같음 | 자르지 않음(시트는 비율 제한 없음) |
| toon style render | style/refs 의 레퍼런스 | 같음 | 중앙 크롭 |
| toon review <ep> | 장 이미지 + 등장인물의 승인 시트 | /responses (비전) | 해당 없음 |

- 모든 생성 요청은 `aspect_ratio: "3:4"`, `response_format: "b64_json"`, `--resolution`(기본 2k)으로 보낸다.
- xAI 이미지 API 의 비율 목록에 4:5 가 없다. 그래서 가장 가까운 세로 비율 3:4 로 받고, 0.60~0.90 범위의 세로 이미지는 가운데를 잘라 4:5 로 맞춘다. 3:4 에서 4:5 로 맞추면 위아래가 합쳐 약 6% 잘린다. 가로·정사각 결과는 자르지 않고 ingest 가 rejected 로 기록하며, `--retries`(기본 2)만큼 다시 생성한다.
- 투명 배경(RGBA)으로 온 결과는 흰 바탕에 합성한다.
- 참조 이미지가 한 장이면 `image` 객체, 두 장 이상이면 `images` 배열로 보낸다(xAI 문서 예제 형식). OpenAI 호환 형식(api_style=openai)은 늘 `images` 배열이다.
- 참조 이미지는 5장까지다. 한 장에 등장인물이 6명 이상이면 오류를 낸다.
- 일시 오류(408, 409, 429, 5xx, 연결 실패)는 요청마다 3번까지 시도한다. 400 같은 요청 오류는 서버 메시지를 그대로 보여 주고 멈춘다.
- `--pages` 없이 실행하면 채택한 이미지가 있는 장은 건너뛴다(다시 만들면 비용이 들고 승인이 풀린다). 다시 만들 장은 `--pages` 로 고르거나 `--force` 로 전부 다시 만든다.
- `--dry-run` 은 보낼 요청(엔드포인트, 참조 이미지 수, 프롬프트 파일)만 보여 주고 API 를 호출하지 않는다.

## 검수(toon review)

- `--stage gen`(기본)은 채택된 생성 이미지를, `--stage lettered` 는 식자된 lettered.png 를 본다.
- 질문에는 장면 문구, 등장인물 묘사(lock_prompt), check_attributes, 허용 글자(in_image_text)가 들어가고, 답은 `{"issues": [{"type", "severity", "detail"}]}` JSON 으로 받는다.
- 검사 항목: 허용 밖 글자(stray_text), 로고, 캐릭터 속성, 실존 인물, 시선과 화면 방향, 말풍선 여백, 장면 불일치, 식자본의 풍선 가림.
- 결과는 episodes/epNN/review.json 에 장·단계별로 남는다. `toon qa` 는 검수한 이미지가 지금 채택된 이미지(또는 지금의 lettered.png)와 같을 때만 그 결과를 경고로 보여 준다. 새 버전을 등록하거나 다시 식자하면 옛 결과는 사라진다.
- 모델 판정이므로 승인을 막지 않는다(경고). 오류로 지적된 장은 사람이 view_image 로 확인한다.

## 알려진 한계

- 검증 범위: Grok 비전 검수(`toon review`)는 실제 Grok 모델(grok-4.7)로 확인했다(2026-12-06). 일부러 글자를 넣은 그림에서 그 글자를 오류로 찾아냈다. 이미지 생성·편집은 2026-12-07 OpenAI 호환 xAI 이미지 중계 프록시(api_style=openai)를 거쳐 실제 grok-imagine-image-2.0 으로 확인했다(시트 1장, 장 5장). api.x.ai 에 직접 보내는 xai 형식 요청은 문서 형식과 가짜 서버로만 검증했다.
- 실측: 3:4 요청은 1k 에서 864x1152, 2k 에서 1776x2368 로 왔다(4:5 크롭 뒤 864x1080, 1776x2220). 결과가 JPEG 로 오기도 하며 fit_portrait 가 PNG 로 저장한다.
- 캐릭터 시트를 참조로 넣은 편집 요청이 시트의 표정·소품 줄까지 그대로 그려 넣은 경우가 있었다(참조를 넣은 장 생성 19번 중 2번, 2026-12-09 기준). `toon review` 가 scene 오류로 잡았고 `toon render --pages N` 으로 다시 만들어 해결했다.

- Grok 이미지 모델이 "글자 없음" 지시를 항상 지키는지, 여러 장에서 캐릭터를 같게 유지하는지에 대한 반복 검증 자료는 아직 적다. 그래서 생성 뒤 `toon review` 와 사람의 시각 점검을 함께 쓴다.
- xAI 의 편집 요청이 aspect_ratio 를 따르는지는 문서에 명시돼 있지 않다. 편집 결과의 비율이 달라도 크롭과 rejected 재생성으로 처리한다.
- `--resolution 1k` 로 받으면 4:5 로 자른 결과가 1080x1350 보다 작아 내보내기에서 확대된다. 선이 흐려지지 않게 기본값 2k 를 쓴다.
- 시간 초과로 다시 보낸 생성 요청은 서버가 이미 처리했을 수 있어 중복 과금될 수 있다.
- 키가 있을 때 원격 주소는 https 만 허용하고(로컬 127.0.0.1 프록시는 예외), API 요청은 리다이렉트를 따라가지 않는다.
- 비용은 xAI 요금표를 따른다. 생성 전에 `--dry-run` 으로 요청 수와 참조 이미지 수를 확인한다.

## 출처 (확인일 2026-12-06)

- 이미지 생성: https://docs.x.ai/developers/model-capabilities/images/generation — 비율 목록 `1:1`, `3:4`, `4:3`, `9:16`, `16:9`, `2:3`, `3:2` 등(4:5 없음)
- 이미지 편집: https://docs.x.ai/developers/model-capabilities/imagine — "up to five source images"
- REST 이미지 API: https://docs.x.ai/developers/rest-api-reference/inference/images
- 이미지 이해: https://docs.x.ai/developers/model-capabilities/images/understanding — "Maximum image size: 20MiB"
- 요금표: https://docs.x.ai/developers/pricing
- Grok 스킬 위치: https://grok.com/help/customization/skills — 프로젝트 `.codex/skills/`, 사용자 `~/.codex/skills/`
