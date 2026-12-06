"""생성 이미지를 4:5 세로로 맞추는 처리."""
import io

from PIL import Image

from .util import RATIO_MAX, RATIO_MIN, ToonError, crop_box

# 이 범위의 세로 이미지만 중앙 크롭으로 4:5 에 맞춘다. 3:4(0.75), 2:3(0.667) 출력이 여기에 든다.
# 가로·정사각 이미지는 그대로 두어 ingest 가 rejected 로 기록하게 한다(억지로 자르면 장면이 망가진다).
FIT_MIN, FIT_MAX = 0.60, 0.90


def fit_portrait(raw, dest, crop=True):
    """PNG/JPEG 바이트를 4:5 세로로 맞춰 dest 에 PNG 로 저장한다.

    crop=False 이면 자르지 않고 PNG 로만 저장한다(캐릭터 시트처럼 비율 제한이 없는 이미지).
    돌려주는 값: {"source_size": [w, h], "size": [w, h], "cropped": bool}
    """
    try:
        im = Image.open(io.BytesIO(raw))
        im.load()
    except Exception as e:
        raise ToonError("Grok 이 돌려준 이미지를 열 수 없습니다 (%s)" % e.__class__.__name__)
    w, h = im.size
    r = w / float(h)
    cropped = False
    if crop and FIT_MIN <= r <= FIT_MAX and not (RATIO_MIN <= r <= RATIO_MAX):
        im = im.crop(crop_box(w, h, 4, 5))
        cropped = True
    # Grok 은 배경을 투명하게 돌려주기도 한다. 식자·JPG 내보내기에서 검게 보이지 않도록 흰 바탕에 합성한다.
    if im.mode in ("RGBA", "LA", "P"):
        rgba = im.convert("RGBA")
        im = Image.new("RGB", rgba.size, (255, 255, 255))
        im.paste(rgba, mask=rgba.getchannel("A"))
    elif im.mode != "RGB":
        im = im.convert("RGB")
    im.save(dest, "PNG")
    return {"source_size": [w, h], "size": list(im.size), "cropped": cropped}
