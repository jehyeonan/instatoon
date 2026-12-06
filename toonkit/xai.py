"""xAI Grok API 클라이언트. 표준 라이브러리(urllib)만 쓴다.

환경 변수
- XAI_API_KEY: xAI API 키. 기본 주소(api.x.ai)를 쓸 때 필요하다.
- XAI_BASE_URL: API 주소(기본 https://api.x.ai/v1). OpenAI 호환 프록시를 쓸 때 바꾼다.
- INSTATOON_GROK_API_STYLE: 요청 형식. xai(기본) 또는 openai(OpenAI 호환 프록시).
- INSTATOON_GROK_IMAGE_MODEL, INSTATOON_GROK_VISION_MODEL: 모델 이름.
"""
import json
import os
import time
import urllib.error
import urllib.request

from .util import ToonError

DEFAULT_BASE_URL = "https://api.x.ai/v1"
DEFAULT_IMAGE_MODEL = "grok-imagine-image-2.0"
DEFAULT_VISION_MODEL = "grok-4.7"
API_STYLES = ("xai", "openai")
RETRY_STATUS = (408, 409, 429, 500, 502, 503, 504)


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
        return {"base_url": self.base_url, "api_style": self.api_style, "image_model": self.image_model,
                "vision_model": self.vision_model, "api_key": "set" if self.api_key else "missing"}


class Client(object):
    def __init__(self, config, sleep=time.sleep):
        if config.uses_default_host() and not config.api_key:
            raise ToonError("XAI_API_KEY 가 없습니다. https://console.x.ai 에서 키를 만들어 환경 변수로 설정하세요.")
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
            try:
                with urllib.request.urlopen(self._request(method, path, body), timeout=self.config.timeout) as r:
                    return json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                last = "HTTP %d %s" % (e.code, _error_message(e))
                if e.code not in RETRY_STATUS:
                    break
            except (urllib.error.URLError, OSError) as e:
                last = "연결 실패: %s" % getattr(e, "reason", e)
            except ValueError:
                last = "응답이 JSON 이 아닙니다"
                break
            if attempt < self.config.attempts:
                self.sleep(2 * attempt)
        raise ToonError("Grok API %s %s 실패: %s" % (method, path, last))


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
