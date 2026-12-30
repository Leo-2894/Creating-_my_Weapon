"""상품 사진을 3D로 바꾸기(LC-114). 외부 서비스 fal을 부른다.

사진만 보낸다. 상품 이름과 정보, 파일 이름, 사진에 붙은 기록(찍은 곳 등)은 보내지 않는다.
돈이 드는 일이라 부르기 전에 장부에 적고, 실패해도 스스로 다시 부르지 않는다.
"""
import asyncio
import hashlib
import io
import json
import logging
import time
import uuid
from urllib.parse import urlsplit

import httpx
from PIL import Image, ImageOps

from . import files

log = logging.getLogger("ailive")
SIDES = ("front", "left", "back", "right")  # 여러 방향 모델이 읽는 순서
UPLOAD = "https://rest.fal.ai/storage/upload/initiate?storage_type=fal-cdn-v3"
QUEUE = "https://queue.fal.run/"
HOUR = {"X-Fal-Object-Lifecycle-Preference": json.dumps({"expiration_duration_seconds": 3600})}  # 올린 사진과 결과에 따로 붙여야 둘 다 1시간 뒤 지워진다
# 요청 기록을 남기지 않고, fal이 스스로 다시 하거나 다른 모델로 바꾸지 않게 한다
ONCE = {**HOUR, "X-Fal-Store-IO": "0", "X-Fal-No-Retry": "1", "x-app-fal-disable-fallback": "true"}
MOST = 100 * files.MB  # 받는 GLB
MANY = "tripo3d/h3.1/multiview-to-3d"
# 한 번의 금액(달러, 2026-12-30 확인), fal 말고 사진을 받는 회사, 함께 보낼 설정. 사진 한 장에 쓸 모델은 config.json의 solid.model에서 고른다
MODELS = {
    "fal-ai/trellis-2": (0.3, "", {"resolution": 1024, "decimation_target": 100000}),
    "fal-ai/hyper3d/rodin/v2.5/fast": (0.1, "Hyper3D", {"tier": "Gen-2.5-Low", "texture_mode": "high", "material": "PBR", "geometry_file_format": "glb"}),
    MANY: (0.3, "Tripo", {"texture": True, "texture_quality": "standard", "geometry_quality": "standard", "face_limit": 200000}),
}


class NoSolid(Exception):
    """만들지 못했다. 사진으로 이어 간다."""


def plain_picture(data):
    """그림의 점만 남긴 PNG. 찍은 곳과 날짜 같은 기록은 버린다."""
    with Image.open(io.BytesIO(data)) as im:
        im = ImageOps.exif_transpose(im).convert("RGBA")
        im.thumbnail((2048, 2048))
        bare, out = Image.new("RGBA", im.size), io.BytesIO()
        bare.paste(im)
        bare.save(out, "PNG")
        return out.getvalue()


def request_of(urls, model):
    """보낼 것. urls는 방향 → 주소."""
    photos = {"image_url": urls["front"]} if model == "fal-ai/trellis-2" else {"image_urls": [urls[s] for s in SIDES if s in urls]}
    return {**photos, **MODELS[model][2]}


def at_fal(url):
    """열쇠를 보내도 되는 주소인가."""
    u = urlsplit(str(url))
    if u.scheme != "https" or not (u.hostname or "").endswith(".fal.run"):
        raise NoSolid("fal의 답을 읽지 못했습니다.")
    return url


class Solids:
    def __init__(self, cfg, key="", net=None, folder=None):
        """net: 시험에서 넣는 가짜 통신."""
        self.cfg, self._key, self.folder = cfg["solid"], key, (folder or files.DATA) / "solid"
        self.http = httpx.AsyncClient(transport=net, timeout=30)
        self.each, self.to, _ = MODELS[self.cfg["model"]]
        self.work = {}  # 사진의 지문 → 지금 하는 일
        self.tasks = set()
        book = self.folder / "book.json"
        self.book = json.loads(book.read_text("utf-8")) if book.exists() else {"agreed": False, "made": []}

    def _keep(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        new = self.folder / "book.new"
        new.write_text(json.dumps(self.book, ensure_ascii=False, indent=1), "utf-8")
        new.replace(self.folder / "book.json")

    def today(self):
        """오늘 부른 것. 실패한 것도 센다."""
        return [m for m in self.book["made"] if m["at"].startswith(time.strftime("%Y-%m-%d"))]

    @property
    def agreed(self):
        """동의할 때 알린 모델을 적어 둔다. 그때 알리지 않은 회사에 사진이 가게 되면 다시 묻는다."""
        return bool(self.book["agreed"]) and (not self.to or self.book["agreed"] == self.cfg["model"])

    def about(self):
        made = self.today()
        return {"key": bool(self._key), "agreed": self.agreed, "used": len(made), "most": self.cfg["per_day"], "each": self.each, "many": MODELS[MANY][0], "to": self.to, "usd": round(sum(m["usd"] for m in made), 2)}

    def owns(self, url):
        """AI가 사진으로 만든 3D인가. 시청 화면의 표시에 쓴다."""
        return bool(url) and any(m.get("url") == url for m in self.book["made"])

    def names(self):
        """방송을 지울 때 남길 파일."""
        return {m["url"].rsplit("/", 1)[1] for m in self.book["made"] if m.get("url")}

    def find(self, mid):
        return next((m for m in self.book["made"] if m["id"] == mid and m["state"] == "made"), None)

    def raw(self, mid):
        return self.folder / f"{mid}.glb"

    def look(self, print_):
        """화면에 보일 지금의 모습. 다시 만들다 실패해도 전에 만든 것(id)은 그대로 있다."""
        job, out = self.work.get(print_), {"print": print_, "state": "none"}
        if made := next((m for m in reversed(self.book["made"]) if m["print"] == print_ and m["state"] == "made" and self.raw(m["id"]).exists()), None):
            out = {**out, "state": "made", "id": made["id"], "s": made["s"], "bytes": made["bytes"], "url": made.get("url") if self._there(made) else None}
        if job:
            out.update(state="failed" if job["why"] else "making", step=job["step"], why=job["why"], s=round((job["end"] or time.monotonic()) - job["began"]))
        return out

    def _there(self, made):
        return bool(made.get("url")) and files.find(made["url"].rsplit("/", 1)[1]) is not None

    def start(self, photos, again=False, agree=False):
        """photos: 방향 → 파일의 내용. 하는 중이면 그것을, 만든 것이 있으면 만든 것을 돌려준다."""
        print_ = hashlib.sha256("".join(f"{s}{hashlib.sha256(photos[s]).hexdigest()}" for s in SIDES if s in photos).encode()).hexdigest()
        now = self.look(print_)
        if now["state"] == "making":
            return now
        if "id" in now and not again:
            self.work.pop(print_, None)
            return self.look(print_)
        if not self._key:
            raise NoSolid("FAL_KEY가 없어 3D를 만들 수 없습니다.")
        self._room()
        if agree and not self.agreed:
            self.book["agreed"] = self.cfg["model"]
            self._keep()
        if not self.agreed:
            raise NoSolid("사진을 외부 서비스로 보내도 되는지 먼저 확인해 주세요.")
        job = self.work[print_] = {"step": "사진을 올리는 중", "why": "", "began": time.monotonic(), "end": None}
        t = asyncio.create_task(self._go(print_, job, photos))
        self.tasks.add(t)
        t.add_done_callback(self.tasks.discard)
        return self.look(print_)

    def _room(self):
        if len(self.today()) >= self.cfg["per_day"]:
            raise NoSolid(f"3D는 하루에 {self.cfg['per_day']}번까지만 만들 수 있습니다. 오늘의 한도에 닿았습니다. 내일 다시 만들 수 있습니다.")

    async def _go(self, print_, job, photos):
        row, stop = {"id": uuid.uuid4().hex, "print": print_, "state": "sent", "sides": [s for s in SIDES if s in photos]}, []
        try:
            async with asyncio.timeout(self.cfg["timeout_s"]):
                data = await self._make(job, photos, row, stop)
            await asyncio.to_thread(files.check_glb, data)
            self.folder.mkdir(parents=True, exist_ok=True)
            await asyncio.to_thread(self.raw(row["id"]).write_bytes, data)
            row.update(state="made", bytes=len(data), s=round(time.monotonic() - job["began"]))
            self.work.pop(print_, None)
        except TimeoutError:
            job["why"] = f"{self.cfg['timeout_s'] // 60}분이 넘어 그만두었습니다."
        except NoSolid as e:
            job["why"] = str(e)
        except files.Refused:
            job["why"] = "받은 3D 파일을 읽을 수 없습니다."
        except httpx.HTTPError:
            job["why"] = "fal과 연결이 끊겼습니다."
        except Exception as e:  # noqa: BLE001 - 어떤 고장이든 까닭을 보이고 사진으로 이어 간다
            log.error("3D 만들기가 실패함: %s", type(e).__name__)
            job["why"] = "3D를 만들지 못했습니다."
        finally:
            job["end"] = time.monotonic()
            if job["why"]:
                row.update(state="failed", why=job["why"])
            if "at" in row:  # 부른 것만 장부에 있다
                self._keep()
        if job["why"] and stop:  # 아직 차례를 기다리면 돈이 들지 않게 거둔다
            try:
                await self.http.put(stop[0], headers={"Authorization": f"Key {self._key}"})
            except httpx.HTTPError:
                pass

    async def _patient(self, ask):
        """돈이 들지 않는 읽기만 다시 한다. 잠깐 끊겼다고 이미 낸 돈을 버리지 않는다."""
        while True:
            try:
                return await ask()
            except httpx.TransportError:
                await asyncio.sleep(self.cfg["look_s"])

    async def _status(self, url):
        r = await self.http.get(url, headers={"Authorization": f"Key {self._key}"})
        if r.status_code >= 500:
            raise httpx.TransportError("잠깐 멈춤")
        if not r.is_success:
            raise NoSolid(f"fal에서 문제가 생겼습니다({r.status_code}).")
        return r.json()["status"]

    async def _ask(self, how, url, **more):
        r = await self.http.request(how, url, headers={"Authorization": f"Key {self._key}", **more.pop("headers", {})}, **more)
        if r.status_code == 402 or (r.status_code == 403 and "balance" in r.text.lower()):  # fal은 금액이 떨어지면 403으로 답한다
            raise NoSolid("fal에 남은 금액이 없습니다. fal.ai에서 충전한 뒤 다시 눌러 주세요.")
        if r.status_code in (401, 403):
            raise NoSolid("fal이 열쇠를 받지 않았습니다. FAL_KEY를 확인해 주세요.")
        if r.status_code == 422:
            raise NoSolid("fal이 이 사진으로는 만들 수 없다고 했습니다. 다른 사진을 써 주세요.")
        if r.status_code == 429:
            raise NoSolid("fal이 지금은 바쁩니다. 잠시 뒤에 다시 눌러 주세요.")
        if not r.is_success:
            log.warning("fal이 %s로 답함", r.status_code)
            raise NoSolid(f"fal에서 문제가 생겼습니다({r.status_code}).")
        try:
            return r.json()
        except ValueError as e:
            raise NoSolid("fal의 답을 읽지 못했습니다.") from e

    async def _upload(self, data):
        png = await asyncio.to_thread(plain_picture, data)
        spot = await self._ask("POST", UPLOAD, headers=HOUR, json={"file_name": "photo.png", "content_type": "image/png"})
        r = await self.http.put(spot["upload_url"], content=png, headers={"Content-Type": "image/png"}, timeout=60)
        if not r.is_success:
            raise NoSolid("사진을 올리지 못했습니다.")
        return spot["file_url"]

    async def _make(self, job, photos, row, stop):
        sides = [s for s in SIDES if s in photos]
        urls = dict(zip(sides, await asyncio.gather(*(self._upload(photos[s]) for s in sides)), strict=True))
        model = MANY if len(sides) > 1 else self.cfg["model"]
        self._room()  # 올리는 동안 다른 상품이 한도를 채웠을 수 있다
        row.update(at=time.strftime("%Y-%m-%dT%H:%M:%S"), model=model, usd=MODELS[model][0])
        self.book["made"].append(row)
        self._keep()
        job["step"] = "차례를 기다리는 중"
        sent = await self._ask("POST", QUEUE + model, headers={**ONCE, "X-Fal-Request-Start-Timeout": str(self.cfg["timeout_s"])}, json=request_of(urls, model))
        stop.append(at_fal(sent["cancel_url"]))
        look, read = at_fal(sent["status_url"]), at_fal(sent["response_url"])
        while (now := await self._patient(lambda: self._status(look))) != "COMPLETED":
            job["step"] = "만드는 중" if now == "IN_PROGRESS" else "차례를 기다리는 중"
            await asyncio.sleep(self.cfg["look_s"])
        stop.clear()
        got = await self._patient(lambda: self._ask("GET", read))
        job["step"] = "3D를 받는 중"
        file = got.get("model_glb") or (got.get("model_urls") or {}).get("glb") or got.get("model_mesh") or {}
        url = str(file.get("url"))
        if not url.startswith("https://"):
            raise NoSolid("fal의 답에 3D가 없습니다.")
        return await self._patient(lambda: self._fetch(url))

    async def _fetch(self, url):
        out = bytearray()
        async with self.http.stream("GET", url, follow_redirects=True, timeout=60) as r:  # 열쇠는 보내지 않는다
            if not r.is_success:
                raise NoSolid("만든 3D를 받지 못했습니다.")
            async for part in r.aiter_bytes():
                out += part
                if len(out) > MOST:
                    raise NoSolid(f"만든 3D가 {MOST // files.MB}MB보다 큽니다.")
        return bytes(out)

    def shrunk(self, mid, data):
        """브라우저가 줄인 것을 저장하고 주소를 준다."""
        made = self.find(mid)
        if not self._there(made):  # 이미 있으면 그것을 쓴다. 주소를 바꾸면 쓰던 상품에서 AI 표시가 사라진다
            name, _ = files.save("model", data)
            made["url"] = f"/media/{name}"
            self._keep()
        return self.look(made["print"])
