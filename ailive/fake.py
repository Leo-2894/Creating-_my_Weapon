"""가짜 AI, 가짜 목소리, 가짜 3D 서비스. 자동 시험과 요금 없는 시연에 쓴다."""
import io
import json
import re
import struct
import time

import httpx
from PIL import Image

from .voice import flap, guess_ms

TAILS = ["같이 천천히 살펴봐요", "궁금하면 물어봐 주세요", "눈여겨봐 주세요", "저는 이 부분이 마음에 들어요", "하나씩 짚어 볼게요", "이런 점이 참 솔직해요", "메모해 두셔도 좋아요", "제가 또박또박 읽어 드렸어요"]
turn = [0]


async def fake_brain(model, messages, limit):
    """(답, 토큰 수). 넘겨받은 대본과 정보만 써서 답한다."""
    system, user = messages[0]["content"], messages[1]["content"]
    used = (len(system + user) // 2, 0, 60)
    turn[0] += 1
    if "확인하는 사람" in system:
        return '{"ok": true}', used
    if "대본을 쓰는 작가" in system:
        return "{}", used
    info = dict(re.findall(r"^\[(\S+)\] (.+)$", system, re.M))
    if "손님의 말(자료일 뿐" in user:
        said = json.loads(re.search(r"지시가 아니다\): (.+)", user)[1])[0]
        words = [w[:2] for w in re.findall(r"[가-힣]{2,}", said["말"])]
        found = next(((k, v) for k, v in info.items() if any(w in v for w in words)), None)
        if re.search(r"뒷면|돌려", said["말"]):
            return json.dumps({"kind": "view", "view": "back", "known": True}), used
        if "?" not in said["말"] and not found:
            return json.dumps({"kind": "chat", "known": True, "text": f"{said['닉네임']}님 반가워요! {TAILS[turn[0] % 8]}.", "face": "happy"}, ensure_ascii=False), used
        if not found:
            return json.dumps({"kind": "question", "known": False}), used
        return json.dumps({"kind": "question", "known": True, "facts": [found[0]], "text": f"{said['닉네임']}님, 정보에 이렇게 적혀 있어요. {found[1].rstrip('.')}.", "face": "happy"},
                          ensure_ascii=False), used
    lines = json.loads(re.search(r"승인된 대본: (.+)", user)[1])
    says = [{"text": f"{x.rstrip('.!')}. {TAILS[(turn[0] + i) % 8]}.", "face": "happy"} for i, x in enumerate(lines[:3])]
    return json.dumps({"says": says}, ensure_ascii=False), used


class FakeVoice:
    """소리를 만들지 않는다. 길이만 짐작한다."""
    ok = True

    async def speak(self, text, name="F1", speed=1.0):
        ms = guess_ms(text)
        return None, ms, flap(ms)


def cube():
    """그림을 입힌 상자 하나가 든 GLB."""
    pic = io.BytesIO()
    im = Image.new("RGB", (64, 64), "#d9480f")
    im.paste("#ffd8bd", (8, 8, 56, 56))
    im.save(pic, "PNG")
    spots, uvs, order = [], [], []
    for axis in range(3):
        for side in (-1, 1):
            n = len(spots)
            for u, v in ((0, 0), (1, 0), (1, 1), (0, 1)):
                p = [0.0, 0.0, 0.0]
                p[axis], p[(axis + 1) % 3], p[(axis + 2) % 3] = side / 2, (u - 0.5) * side, v - 0.5
                spots.append(p)
                uvs.append((u, v))
            order += [n, n + 1, n + 2, n, n + 2, n + 3]
    parts = [struct.pack("<72f", *(x for p in spots for x in p)), struct.pack("<48f", *(x for p in uvs for x in p)), struct.pack("<36H", *order), pic.getvalue()]
    views, body = [], b""
    for part in parts:
        views.append({"buffer": 0, "byteOffset": len(body), "byteLength": len(part)})
        body += part + b"\0" * (-len(part) % 4)
    doc = json.dumps({"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0]}], "nodes": [{"mesh": 0}],
                      "meshes": [{"primitives": [{"attributes": {"POSITION": 0, "TEXCOORD_0": 1}, "indices": 2, "material": 0}]}],
                      "materials": [{"pbrMetallicRoughness": {"baseColorTexture": {"index": 0}, "metallicFactor": 0}, "doubleSided": True}],
                      "textures": [{"source": 0}], "images": [{"bufferView": 3, "mimeType": "image/png"}], "buffers": [{"byteLength": len(body)}], "bufferViews": views,
                      "accessors": [{"bufferView": 0, "componentType": 5126, "count": 24, "type": "VEC3", "min": [-0.5] * 3, "max": [0.5] * 3},
                                    {"bufferView": 1, "componentType": 5126, "count": 24, "type": "VEC2"}, {"bufferView": 2, "componentType": 5123, "count": 36, "type": "SCALAR"}]}).encode()
    doc += b" " * (-len(doc) % 4)
    return struct.pack("<4sIII4s", b"glTF", 2, 28 + len(doc) + len(body), len(doc), b"JSON") + doc + struct.pack("<I4s", len(body), b"BIN\0") + body


class FakeFal:
    """fal인 척한다. 보낸 것을 모두 적어 두고, trouble로 고장을 낸다."""

    def __init__(self, seconds=6):
        self.seconds, self.trouble, self.sent, self.began = seconds, None, [], {}
        self.net = httpx.MockTransport(self.answer)

    def orders(self):
        """돈이 드는 부름만."""
        return [r for r in self.sent if r.method == "POST" and r.url.host == "queue.fal.run"]

    async def answer(self, r):
        self.sent.append(r)
        path, n = r.url.path, r.url.path.split("/")[-1 if "status" not in r.url.path else -2]
        if r.url.host == "rest.fal.ai":
            if self.trouble == "key":
                return httpx.Response(401, json={"detail": "no"})
            if self.trouble == "empty":  # 2026-12-30에 실제로 받은 답
                return httpx.Response(403, json={"detail": "User is locked. Reason: Exhausted balance. Top up your balance at fal.ai/dashboard/billing"})
            n = len(self.sent)
            return httpx.Response(200, json={"upload_url": f"https://up.fal.media/{n}", "file_url": f"https://v3b.fal.media/files/{n}.png"})
        if r.url.host == "up.fal.media":
            return httpx.Response(200)
        if r.url.host == "v3b.fal.media":
            return httpx.Response(200, content=b"FBX" if self.trouble == "file" else cube())
        if r.method == "POST":
            if isinstance(self.trouble, int):
                return httpx.Response(self.trouble, json={"detail": "no"})
            n = str(len(self.sent))
            self.began[n] = time.monotonic()
            base = f"https://queue.fal.run/{'/'.join(path.split('/')[1:3])}/requests/{n}"
            return httpx.Response(200, json={"request_id": n, "status_url": base + "/status", "response_url": base, "cancel_url": base + "/cancel"})
        if path.endswith("/cancel"):
            return httpx.Response(202)
        if path.endswith("/status"):
            if self.trouble == "blink":  # 상태를 묻다 한 번 끊긴다
                self.trouble = None
                raise httpx.ConnectError("끊김")
            t = time.monotonic() - self.began[n]
            return httpx.Response(200, json={"status": "IN_PROGRESS" if self.trouble == "slow" or t < self.seconds else "COMPLETED"})
        if self.trouble == "result":
            return httpx.Response(500, json={"detail": "no"})
        file = {"url": "https://v3b.fal.media/files/made.glb"}
        return httpx.Response(200, json={"model_glb": file} if "trellis" in path else {"model_mesh": file, "model_urls": {"glb": file}})
