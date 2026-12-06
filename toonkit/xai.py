"""xAI Grok API 클라이언트. 표준 라이브러리(urllib)만 쓴다.

환경 변수
- XAI_API_KEY: xAI API 키. 기본 주소(api.x.ai)를 쓸 때 필요하다.
- XAI_BASE_URL: API 주소(기본 https://api.x.ai/v1). OpenAI 호환 프록시를 쓸 때 바꾼다.
- INSTATOON_GROK_API_STYLE: 요청 형식. xai(기본) 또는 openai(OpenAI 호환 프록시).
- INSTATOON_GROK_IMAGE_MODEL, INSTATOON_GROK_VISION_MODEL: 모델 이름.
"""
import base64
import io
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

from .util import ToonError

DEFAULT_BASE_URL = "https://api.x.ai/v1"
DEFAULT_IMAGE_MODEL = "grok-imagine-image-2.0"
DEFAULT_VISION_MODEL = "grok-4.7"
API_STYLES = ("xai", "openai")
RETRY_STATUS = (408, 409, 429, 500, 502, 503, 504)
# xAI 이미지 API 는 4:5 를 지원하지 않는다. 가장 가까운 세로 비율로 받고 imaging.fit_portrait 로 4:5 에 맞춘다.
PORTRAIT_ASPECT = "3:4"
RESOLUTIONS = ("1k", "1.5k", "2k")
MAX_EDIT_IMAGES = 5
MAX_IMAGE_BYTES = 20 * 1024 * 1024  # xAI 이미지 입력 한도 20MiB
MAX_DOWNLOAD_BYTES = 40 * 1024 * 1024
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """API 요청은 리다이렉트를 따라가지 않는다(Authorization 헤더가 다른 주소로 넘어가지 않게)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


class Config(object):
    def __init__(self, api_key=None, base_url=DEFAULT_BASE_URL, image_model=DEFAULT_IMAGE_MODEL,
                 vision_model=DEFAULT_VISION_MODEL, api_style="xai", timeout=180, attempts=3):
        if api_style not in API_STYLES:
            raise ToonError("INSTATOON_GROK_API_STYLE 는 %s 중 하나여야 합니다: %s" % (", ".join(API_STYLES), api_style))
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.image_model = image_model
        self.vision_model = vision_model
        self.api_style = api_style
        self.timeout = timeout
        self.attempts = attempts

    @classmethod
    def from_env(cls, env=None, **overrides):
        env = os.environ if env is None else env
        values = dict(
            api_key=env.get("XAI_API_KEY") or None,
            base_url=env.get("XAI_BASE_URL") or DEFAULT_BASE_URL,
            image_model=env.get("INSTATOON_GROK_IMAGE_MODEL") or DEFAULT_IMAGE_MODEL,
            vision_model=env.get("INSTATOON_GROK_VISION_MODEL") or DEFAULT_VISION_MODEL,
            api_style=env.get("INSTATOON_GROK_API_STYLE") or "xai",
        )
        values.update(dict((k, v) for k, v in overrides.items() if v is not None))
        return cls(**values)

    def uses_default_host(self):
        return self.base_url == DEFAULT_BASE_URL

    def describe(self):
        """키를 뺀 설정 요약(로그·출력용)."""
        parts = urllib.parse.urlsplit(self.base_url)
        shown = parts._replace(netloc=parts.hostname + (":%d" % parts.port if parts.port else "")).geturl() if parts.hostname else self.base_url
        return {"base_url": shown, "api_style": self.api_style, "image_model": self.image_model,
                "vision_model": self.vision_model, "api_key": "set" if self.api_key else "missing"}


class Client(object):
    def __init__(self, config, sleep=time.sleep):
        if config.uses_default_host() and not config.api_key:
            raise ToonError("XAI_API_KEY 가 없습니다. https://console.x.ai 에서 키를 만들어 환경 변수로 설정하세요.")
        parts = urllib.parse.urlsplit(config.base_url)
        if config.api_key and parts.scheme != "https" and parts.hostname not in LOOPBACK_HOSTS:
            raise ToonError("API 키를 암호화되지 않은 주소로 보내지 않습니다: XAI_BASE_URL 을 https 로 바꾸세요.")
        self.config = config
        self.sleep = sleep

    def _request(self, method, path, body=None):
        url = self.config.base_url + path
        headers = {"Accept": "application/json"}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if self.config.api_key:
            headers["Authorization"] = "Bearer " + self.config.api_key
        return urllib.request.Request(url, data=data, headers=headers, method=method)

    def call(self, method, path, body=None):
        """JSON 요청을 보내고 JSON 응답을 돌려준다. 일시 오류(429, 5xx, 연결 실패)는 다시 시도한다."""
        last = None
        for attempt in range(1, self.config.attempts + 1):
            wait = 2 * attempt
            try:
                with _OPENER.open(self._request(method, path, body), timeout=self.config.timeout) as r:
                    return json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                last = "HTTP %d %s" % (e.code, _error_message(e))
                if e.code not in RETRY_STATUS:
                    break
                wait = _retry_after(e, wait)
            except (urllib.error.URLError, OSError) as e:
                last = "연결 실패: %s" % getattr(e, "reason", e)
            except ValueError:
                last = "응답이 JSON 이 아닙니다"
                break
            if attempt < self.config.attempts:
                self.sleep(wait)
        raise ToonError("Grok API %s %s 실패: %s" % (method, path, last))

    def _image_ref(self, path):
        uri = "data:%s;base64,%s" % image_payload(path)
        if self.config.api_style == "openai":
            return {"image_url": uri}
        return {"url": uri, "type": "image_url"}

    def _image_body(self, prompt, resolution):
        if resolution not in RESOLUTIONS:
            raise ToonError("resolution 은 %s 중 하나여야 합니다: %s" % (", ".join(RESOLUTIONS), resolution))
        body = {"model": self.config.image_model, "prompt": prompt, "n": 1, "aspect_ratio": PORTRAIT_ASPECT,
                "resolution": resolution, "response_format": "b64_json"}
        if self.config.api_style == "openai":
            # OpenAI 호환 프록시(예: OpenCodex 의 xAI 이미지 중계)는 resolution 대신 quality 로 해상도를 정한다.
            body["quality"] = "high" if resolution == "2k" else "standard"
        return body

    def generate_image(self, prompt, resolution="2k"):
        """프롬프트만으로 세로 이미지 1장을 만든다. (PNG 바이트, 메타 정보)"""
        res = self.call("POST", "/images/generations", self._image_body(prompt, resolution))
        return self._first_image(res, "generations")

    def edit_image(self, prompt, image_paths, resolution="2k"):
        """참조 이미지(캐릭터 시트, 그림체 샘플)를 붙여 새 이미지 1장을 만든다. (PNG 바이트, 메타 정보)"""
        if not image_paths:
            raise ToonError("edit_image 에는 참조 이미지가 1장 이상 필요합니다.")
        if len(image_paths) > MAX_EDIT_IMAGES:
            raise ToonError("Grok 이미지 편집은 참조 이미지를 %d장까지 받습니다(%d장 요청). 등장인물이나 레퍼런스를 줄이세요."
                            % (MAX_EDIT_IMAGES, len(image_paths)))
        body = self._image_body(prompt, resolution)
        refs = [self._image_ref(p) for p in image_paths]
        if self.config.api_style == "xai" and len(refs) == 1:
            body["image"] = refs[0]  # xAI 문서의 단일 이미지 편집 예제 형식
        else:
            body["images"] = refs  # 여러 장(xAI) 또는 OpenAI 호환 형식
        res = self.call("POST", "/images/edits", body)
        return self._first_image(res, "edits")

    def _first_image(self, res, endpoint):
        items = res.get("data") if isinstance(res, dict) else None
        if not isinstance(items, list) or not items or not isinstance(items[0], dict):
            raise ToonError("Grok 이미지 응답에 data 가 없습니다.")
        item = items[0]
        if item.get("b64_json"):
            try:
                raw = base64.b64decode(item["b64_json"], validate=True)
            except (ValueError, TypeError):
                raise ToonError("Grok 이미지 응답의 b64_json 이 올바른 base64 가 아닙니다.")
        elif item.get("url"):
            raw = self._download(item["url"])
        else:
            raise ToonError("Grok 이미지 응답에 b64_json 도 url 도 없습니다.")
        meta = {"provider": "grok", "endpoint": endpoint, "model": res.get("model") or self.config.image_model}
        for key in ("generation_id", "revised_prompt"):
            if item.get(key):
                meta[key] = item[key]
        return raw, meta

    def _download(self, url):
        if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
            raise ToonError("Grok 이미지 url 의 형식이 이상합니다: %s" % url[:80])
        try:
            with urllib.request.urlopen(url, timeout=self.config.timeout) as r:
                raw = r.read(MAX_DOWNLOAD_BYTES + 1)
        except (urllib.error.URLError, OSError) as e:
            raise ToonError("Grok 이미지 다운로드 실패: %s" % getattr(e, "reason", e))
        if len(raw) > MAX_DOWNLOAD_BYTES:
            raise ToonError("Grok 이미지가 너무 큽니다(%dMB 초과)." % (MAX_DOWNLOAD_BYTES // (1024 * 1024)))
        return raw

    def ask_about_images(self, text, image_paths):
        """이미지를 보여 주고 질문해 답 텍스트를 받는다(Responses API, 비전 모델)."""
        content = []
        for p in image_paths:
            ref = self._image_ref(p)
            content.append({"type": "input_image", "image_url": ref.get("url") or ref.get("image_url")})
        content.append({"type": "input_text", "text": text})
        body = {"model": self.config.vision_model, "input": [{"role": "user", "content": content}]}
        res = self.call("POST", "/responses", body)
        return output_text(res)

    def list_models(self):
        """사용할 수 있는 모델 id 목록(GET /models)."""
        res = self.call("GET", "/models")
        return sorted(m.get("id", "") for m in (res or {}).get("data") or [] if isinstance(m, dict))


def output_text(res):
    """Responses API 응답에서 답 텍스트를 이어 붙인다."""
    if isinstance(res, dict) and isinstance(res.get("output_text"), str):
        return res["output_text"]
    parts = []
    for item in (res or {}).get("output") or []:
        for c in item.get("content") or []:
            if c.get("type") == "output_text":
                parts.append(c.get("text", ""))
    if not parts:
        raise ToonError("Grok 응답에 텍스트가 없습니다.")
    return "".join(parts)


def _error_message(e):
    """HTTPError 본문에서 서버 오류 문장만 뽑는다(최대 300자)."""
    try:
        raw = e.read().decode("utf-8", "replace")
    except Exception:
        return ""
    try:
        err = json.loads(raw).get("error")
        if isinstance(err, dict):
            raw = err.get("message") or raw
        elif isinstance(err, str):
            raw = err
    except (ValueError, AttributeError):
        pass
    return raw.strip()[:300]


def image_payload(path):
    """참조 이미지를 (MIME, base64) 로 만든다. PNG·JPEG 가 아니면 PNG 로 바꾸고, 20MiB 를 넘으면 오류."""
    from PIL import Image
    try:
        with Image.open(path) as im:
            fmt = im.format
            if fmt in ("PNG", "JPEG"):
                with open(path, "rb") as f:
                    raw = f.read()
            else:
                buf = io.BytesIO()
                im.convert("RGBA" if "A" in im.getbands() else "RGB").save(buf, "PNG")
                raw, fmt = buf.getvalue(), "PNG"
    except OSError as e:
        raise ToonError("참조 이미지를 열 수 없습니다: %s (%s)" % (path, e.__class__.__name__))
    if len(raw) > MAX_IMAGE_BYTES:
        raise ToonError("참조 이미지가 20MiB 를 넘습니다: %s" % path)
    return "image/" + fmt.lower(), base64.b64encode(raw).decode("ascii")


def _retry_after(e, default):
    """Retry-After 헤더(초)가 있으면 그 값을, 없으면 default 를 쓴다(최대 60초)."""
    try:
        return min(60.0, max(0.0, float(e.headers.get("Retry-After"))))
    except (TypeError, ValueError, AttributeError):
        return default
