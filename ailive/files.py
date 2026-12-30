"""진행자가 올린 파일. 확장자가 아니라 내용으로 형식을 확인하고, 방송을 지우면 함께 지운다(LC-95)."""
import io
import json
import os
import re
import shutil
import struct
import uuid
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("AILIVE_DATA") or ROOT / "private/ailive")
MB = 1024 * 1024
LIMITS = {"character": 20 * MB, "photo": 20 * MB, "stage": 20 * MB, "model": 50 * MB}
CUT = "cut-"  # 배경을 지운 그림의 이름은 원본의 이름 앞에 이것을 붙인다. 내용은 늘 WebP다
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


def check_glb(data):
    """GLB 2.0의 머리와 목록을 읽는다. 파일 밖의 자료를 부르는 것은 받지 않는다."""
    try:
        magic, version, total, size, name = struct.unpack_from("<4sIII4s", data)
        doc = json.loads(data[20:20 + size])
        ok = magic == b"glTF" and version == 2 and total == len(data) and name == b"JSON" and 20 + size <= total and doc["asset"]["version"].startswith("2") and doc["meshes"]
        outside = [x["uri"] for x in (*doc.get("buffers", []), *doc.get("images", [])) if not str(x.get("uri", "data:")).startswith("data:")]
    except Exception as e:  # noqa: BLE001 - 망가진 파일은 여러 오류를 낸다
        raise Refused("GLB 파일이 아니거나 망가졌습니다.") from e
    if not ok:
        raise Refused("GLB 파일이 아니거나 망가졌습니다.")
    if outside:
        raise Refused("다른 파일을 부르는 GLB는 넣을 수 없습니다. 자료를 모두 담아 내보내 주세요.")


def save(kind, data, folder=None):
    """(이름, 정보). 받을 수 없으면 Refused."""
    if kind not in LIMITS:
        raise Refused("모르는 종류입니다.")
    if len(data) > LIMITS[kind]:
        raise Refused(f"{LIMITS[kind] // MB}MB보다 큰 파일은 넣을 수 없습니다.")
    if kind == "model":
        check_glb(data)
        ext, about = "glb", {}
    else:
        ext, _, size = image_kind(data)
        about = {"width": size[0], "height": size[1]}
    folder = folder or DATA / "media"
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{uuid.uuid4().hex}.{ext}"
    (folder / name).write_bytes(data)
    return name, {"bytes": len(data), **about}


def find(name, folder=None):
    """올린 파일의 자리와 형식. 없으면 None."""
    m = re.fullmatch(r"(cut-)?[0-9a-f]{32}\.(png|jpg|webp|glb)", name)
    path = (folder or DATA / "media") / name
    if not m or not path.is_file():
        return None
    return path, {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp", "glb": "model/gltf-binary"}["webp" if m[1] else m[2]]


def clear(folder=None, keep=()):
    """올린 파일을 지운다. keep: 상품 목록이 쓰는 이름. 배경을 지운 그림과 원본은 함께 남긴다."""
    folder, keep = folder or DATA / "media", {n.removeprefix(CUT) for n in keep}
    if not keep:
        shutil.rmtree(folder, ignore_errors=True)
    for path in folder.glob("*"):
        if path.name.removeprefix(CUT) not in keep:
            try:
                path.unlink(missing_ok=True)
            except OSError:  # Windows에서는 보내는 중인 파일을 지울 수 없다. 남아도 쓰이지 않는다
                pass
