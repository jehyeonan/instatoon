# instatoon

![Example EP.1](examples/yunseo/ep01_preview.jpg)

*Example episode made with the Grok path: art by grok-imagine-image-2.0, checked by Grok vision, lettered by toon.*

[한국어](README.md)

instatoon is an agent skill plus a small CLI (`toon`) for producing serialized Korean Instagram webtoons: 4:5 vertical carousel comics exported at 1080x1350. It runs inside Codex or Grok Build. The agent follows SKILL.md, and the CLI holds the state, versions, lettering and checks.

The pipeline: series plan approval → art style → character sheet approval → topic → storyboard → text-free image generation → Grok vision review → speech-bubble, cover and ending lettering (Pillow) → automated QA → export.

## Why Grok

Image models are unreliable at two things a comic needs: lettering, and seeing their own output. instatoon splits the work.

- **Grok Imagine draws, the CLI letters.** Every prompt asks for a text-free page with empty space for balloons. `toon render` sends the page prompt plus the approved character sheets to `/v1/images/edits` (up to five references), crops the 3:4 result to 4:5, and registers it as a new version. Korean dialogue is then typeset with real fonts, so it is never misspelled by the image model.
- **Grok vision checks what code cannot.** `toon review` shows each page and the character sheets to a Grok vision model with a checklist built from the storyboard: stray text outside the allowed list, logos, character attributes, real-person likeness, gaze/screen direction, balloon space, and, after lettering, balloons covering faces. Findings land in `review.json` and surface as `toon qa` warnings only while the reviewed image is still the current one.

Both paths share the same prompt files, version history and approval gates as the Codex image_gen path, so you can mix them inside one episode.

## Install

    git clone https://github.com/jehyeonan/instatoon.git ~/.codex/skills/instatoon

Codex and Grok Build both read skills from `~/.codex/skills/` ([Grok skills docs](https://grok.com/help/customization/skills)). Requirements: Python 3.9+, bash. `scripts/toon` uses `uv` when available, otherwise it creates a cached venv with Pillow.

For the Grok path:

    export XAI_API_KEY=...          # https://console.x.ai
    toon doctor --online            # checks Python, Pillow, fonts, config and model list

| Variable | Default | Purpose |
| --- | --- | --- |
| XAI_API_KEY | — | xAI API key (required for api.x.ai) |
| XAI_BASE_URL | https://api.x.ai/v1 | point at an OpenAI-compatible proxy if needed |
| INSTATOON_GROK_API_STYLE | xai | reference image shape for edits: `xai` or `openai` |
| INSTATOON_GROK_IMAGE_MODEL | grok-imagine-image-2.0 | image model |
| INSTATOON_GROK_VISION_MODEL | grok-4.7 | vision model for `toon review` |

The key is never printed or written to disk.

## Quick start (Grok path)

    toon init mytoon --title "My Series" && cd mytoon
    toon plan set --purpose growth --premise "one-line pitch" --who "office workers in their 20s" \
                  --kpi shares --format-mix anecdote,comparison
    toon plan pillar add work --share 40 && toon plan pillar add money --share 30 && toon plan pillar add hobby --share 30
    toon plan approve                                   # needs an audience and 3-5 pillars
    toon style prompt --presets bw_manga,doodle,chibi
    toon style render --dry-run && toon style render     # 3 style samples
    toon style approve --version 1
    toon character add hero --name Hero --role main      # fill lock_prompt / check_attributes
    toon character prompt hero && toon character render hero && toon character approve hero
    toon episode new --format ranking                   # then write storyboard.json
    toon prompt 1 && toon render 1                      # pages without an image yet, 4 requests in parallel
    toon review 1                                       # Grok vision QA
    toon letter 1 && toon review 1 --stage lettered && toon qa 1
    toon approve 1 <page>                               # for every page, after a human look
    toon export 1

In practice the agent drives these commands and stops at each approval gate described in SKILL.md.

## How rendering works

- Requests use `aspect_ratio: "3:4"` and `response_format: "b64_json"`. xAI does not offer 4:5, so portrait results between 0.60 and 0.90 are center-cropped to 4:5 (about 6% of the height for 3:4). Landscape or square results are recorded as rejected and regenerated (`--retries`, default 2).
- Transparent results are flattened onto white.
- Requests run in parallel (`--parallel`, default 4). Registration runs one at a time under the series lock, so version numbers never collide. Transient errors (408/409/429/5xx, connection failures) are retried with backoff.
- Every Grok version records provider, model, endpoint, generation id, resolution, source size and whether it was cropped, in `page.json` and `ledger.jsonl`.
- Without `--pages`, pages that already have a usable image are skipped so approved pages are not regenerated. Use `--pages` or `--force` to redo them.
- `--dry-run` prints the requests (endpoint, number of reference images, prompt file) without calling the API.

Details and sources: [references/grok-guide.md](references/grok-guide.md).

## Research use

`toon bench` turns the pipeline into an experiment harness without touching episode history. `bench run` regenerates the same pages N times under one changed condition (model, prompt variant via `--prompt-dir`, `--no-refs`, resolution) and records first-attempt error kinds, source vs. final aspect-ratio compliance, latency p50/p90 and Grok-review issue rates with Wilson 95% intervals. `bench probe` measures the vision reviewer itself (recall on injected text at two sizes/contrasts, false positives on clean pages and on allowed text, repeat agreement). `bench report` compares two runs and warns when more than one factor changed, and `bench sheet` builds a blinded side-by-side sheet for human rating. A first live exploration (2026-12-09): the reviewer caught 32/32 injected texts with 0/16 false positives, and 2 of 19 reference-guided page edits copied the character sheet instead of drawing the scene. See [references/research-guide.md](references/research-guide.md).

## Tests

    python -m unittest              # 170+ tests, no network
    python tests/e2e_example.py     # example episode end to end with placeholder images
    python tests/e2e_grok.py        # the whole Grok path against the fake API server

Grok tests run against a local fake API server (`tests/fake_grok.py`) that checks request shape, retries, cropping, regeneration and review invalidation. CI runs on Python 3.10 and 3.13 (Python 3.9 is checked locally because current GitHub runners no longer ship it).

## Limitations

- Verification status: Grok vision review and Grok image generation/editing (grok-imagine-image-2.0, through an OpenAI-compatible xAI image relay) were run against the live models. The direct api.x.ai request shape follows the xAI docs and is tested against a local fake server.
- In two of nineteen live reference-guided page generations, an edit that used the character sheet as reference copied the sheet's expression and prop rows into the page. `toon review` flagged it and a re-render fixed it.
- Grok vision review is a model judgment, so it only produces warnings. A human still looks at every lettered page before approval.
- Character consistency across pages and strict text-free output from image models are not guaranteed. That is why the review step exists.
- Balloon placement is chosen by the agent from a coordinate grid. There is no automatic face avoidance.

## License

Code and docs: MIT. Fonts in `fonts/` (Pretendard, Nanum Pen Script): SIL Open Font License 1.1 (see LICENSES.md).
