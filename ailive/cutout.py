"""사진의 배경 지우기(LC-130). 이 컴퓨터에서만 돌리고 사진을 밖으로 보내지 않는다.

모델은 BiRefNet lite(MIT)이고 저장소에 없다. 아래 파일(224MB)을 받아 models/cutout/birefnet-lite.onnx로 둔다.
https://github.com/ZhengPeng7/BiRefNet/releases/download/v1/BiRefNet-general-bb_swin_v1_tiny-epoch_232.onnx
모델이 없거나 잘 지우지 못하면 원본을 쓰고 까닭을 알린다.
"""
import logging
import os
import threading
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter, ImageOps

log = logging.getLogger("ailive")
MODEL = Path(os.environ.get("AILIVE_CUTOUT") or Path(__file__).resolve().parent.parent / "models/cutout/birefnet-lite.onnx")
SIDE = 1024  # 모델이 받는 크기
LONG = 1280  # 만든 그림의 긴 변. 화면이 사진을 줄이는 크기와 같다
LEAST, MOST = 0.02, 0.95  # 남은 넓이가 이 밖이면 상품이 지워졌거나 배경이 남은 것이다. 시연용 11장은 0.26~0.59
_one = threading.Lock()  # 한 번에 한 장. 여러 장이 겹치면 목소리가 늦는다


def _model(rgb):
    """1024×1024 그림(0~1) → 상품인 정도(0~1)."""
    import onnxruntime as ort  # 배경을 지울 때만 읽는다
    options = ort.SessionOptions()
    options.intra_op_num_threads = min(8, os.cpu_count() or 1)
    options.enable_cpu_mem_arena = False  # 결과는 같고, 도는 동안의 메모리가 약 7.7GB에서 6.4GB로 준다
    net = ort.InferenceSession(MODEL, options, providers=["CPUExecutionProvider"])  # 쓰고 나면 메모리를 돌려준다
    x = (rgb - np.float32([0.485, 0.456, 0.406])) / np.float32([0.229, 0.224, 0.225])
    y = net.run(None, {net.get_inputs()[0].name: x.transpose(2, 0, 1)[None]})[-1].squeeze()
    return 1 / (1 + np.exp(-y))


def _edges(rgb, alpha):
    """가장자리에 섞인 배경색을 뺀다. 상품 안쪽(alpha 1)의 색은 그대로다."""
    back = alpha < 0.02
    blur = lambda a: np.asarray(Image.fromarray(a.astype(np.uint8)).filter(ImageFilter.BoxBlur(8)), np.float32)  # noqa: E731 - 가까운 배경의 평균
    weight = blur(back * 255)
    near = blur(rgb * back[..., None]) * 255 / np.maximum(weight, 1)[..., None]
    soft = (alpha > 0.02) & (alpha < 0.98) & (weight > 8)
    a = np.maximum(alpha, 0.2)[..., None]
    return np.where(soft[..., None], np.clip((rgb - (1 - a) * near) / a, 0, 255), rgb)


def cutout(image, model=_model):
    """(배경을 지우고 빈 가장자리를 자른 그림, ""). 원본을 그대로 쓸 때는 (None, 까닭). 오래 걸리므로 다른 스레드에서 부른다."""
    image = ImageOps.exif_transpose(image)
    if "A" in image.getbands() or "transparency" in image.info:
        rgba = image.convert("RGBA")
        if (np.asarray(rgba)[..., 3] < 128).mean() >= LEAST:
            return None, "이미 투명한 그림이라 그대로 씁니다."
    image = image.convert("RGB")
    image.thumbnail((LONG, LONG))
    try:
        with _one:
            mask = model(np.asarray(image.resize((SIDE, SIDE), Image.BILINEAR), np.float32) / 255)
    except Exception as e:  # noqa: BLE001 - 파일이 없거나 망가졌거나 메모리가 모자라도 원본으로 방송한다
        log.warning("배경을 지우지 못함(%s)", type(e).__name__)
        return None, "배경을 지우지 못했어요. 원본 사진을 씁니다." if MODEL.is_file() else "배경 지우기 모델이 없어요. 원본 사진을 씁니다."
    kept = float((mask > 0.5).mean())
    if not LEAST <= kept <= MOST:  # NaN도 여기서 걸린다
        return None, "배경이 거의 남아요. 원본 사진을 씁니다." if kept > MOST else "상품이 거의 다 지워져요. 원본 사진을 씁니다."
    alpha = np.asarray(Image.fromarray(mask.astype(np.float32)).resize(image.size, Image.BILINEAR)).clip(0, 1)
    alpha = np.where(alpha < 0.02, 0, np.where(alpha > 0.98, 1, alpha))
    color = _edges(np.asarray(image, np.float32), alpha)
    out = Image.fromarray(np.dstack([color, alpha * 255]).round().astype(np.uint8), "RGBA")
    return out.crop(out.getchannel("A").point(lambda a: 255 * (a > 8)).getbbox()), ""  # 상품의 아래 끝이 그림의 아래 끝이어야 바닥에 놓인다
