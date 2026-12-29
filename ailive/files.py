"""진행자가 올린 파일. 확장자가 아니라 내용으로 형식을 확인하고, 방송을 지우면 함께 지운다(LC-95)."""
import io
import os
import re
import shutil
import uuid
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("AILIVE_DATA") or ROOT / "private/ailive")
MB = 1024 * 1024
LIMITS = {"character": 20 * MB, "photo": 20 * MB, "model": 50 * MB}
TYPES = {"PNG": ("png", "image/png"), "JPEG": ("jpg", "image/jpeg"), "WEBP": ("webp", "image/webp")}
Image.MAX_IMAGE_PIXELS = 80_000_000


class Refused(ValueError):
    pass


def image_kind(data):
    try:
        with Image.open(io.BytesIO(data), formats=list(TYPES)) as im:
            kind, size = im.format, im.size
            im.verify()
        with Image.open(io.BytesIO(data), formats=list(TYPES)) as im:
            im.load()  # 끝까지 읽힌다
    except Image.DecompressionBombError as e:
        raise Refused("그림의 가로세로가 너무 큽니다.") from e
    except Exception as e:  # noqa: BLE001 - 망가진 파일은 여러 오류를 낸다
        raise Refused("PNG, WebP, JPG 그림만 넣을 수 있습니다.") from e
    return *TYPES[kind], size


def save(kind, data, folder=None):
    """(이름, 정보). 받을 수 없으면 Refused."""
    if kind not in LIMITS:
        raise Refused("모르는 종류입니다.")
    if len(data) > LIMITS[kind]:
        raise Refused(f"{LIMITS[kind] // MB}MB보다 큰 파일은 넣을 수 없습니다.")
    if kind == "model":
        raise Refused("3D 파일은 아직 받지 않습니다.")
    ext, _, size = image_kind(data)
    folder = folder or DATA / "media"
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{uuid.uuid4().hex}.{ext}"
    (folder / name).write_bytes(data)
    return name, {"bytes": len(data), "width": size[0], "height": size[1]}


def find(name, folder=None):
    """올린 파일의 자리와 형식. 없으면 None."""
    m = re.fullmatch(r"[0-9a-f]{32}\.(png|jpg|webp|glb)", name)
    path = (folder or DATA / "media") / name
    if not m or not path.is_file():
        return None
    return path, {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp", "glb": "model/gltf-binary"}[m[1]]


def clear(folder=None):
    shutil.rmtree(folder or DATA / "media", ignore_errors=True)
