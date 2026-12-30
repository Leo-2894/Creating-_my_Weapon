"""상품 사진을 3D로 바꾸기(LC-114): 부르는 횟수, 실패, 한도, 보내는 것과 설정, 방송 중 바꾸기."""
import asyncio
import io
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient
from PIL import Image

from ailive import files, solid
from ailive.app import create
from ailive.fake import FakeFal, FakeVoice, cube, fake_brain
from ailive.tests.fast import cfg, make, run
from ailive.tests.test_app import KEY, SETUP, picture

QUICK = {"per_day": 20, "model": "fal-ai/trellis-2", "timeout_s": 5, "look_s": 0.01}
SECRET = "fal-비밀".encode().hex()


def seen(ws):
    """막 들어온 화면이 받은 첫 상품의 3D와 AI 표시."""
    p = ws.receive_json()["products"][0]
    return p["model"], p["ai"]


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.enterContext(mock.patch.object(files, "DATA", Path(self.dir.name)))
        self.fal = FakeFal(0)

    def open(self, key=SECRET, **change):
        app = create(fake_brain, FakeVoice(), KEY["X-Host-Key"], cfg(solid={**QUICK, **change}), usage=None, fal_key=key, fal=self.fal.net)
        self.web = self.enterContext(TestClient(app))
        return self.web

    def call(self, how, path, body=None, **more):
        return self.web.request(how, f"/api/host/{path}", headers=KEY, json=body, **more)

    def make(self, photos=None, wait=True, **more):
        r = self.call("POST", "solids", {"photos": photos or {"front": "/art/mug.webp"}, "agree": True, **more})
        if r.status_code != 200 or not wait:
            return r
        now = r.json()
        while now["state"] == "making":
            time.sleep(0.02)
            now = self.call("GET", f"solids/{now['print']}").json()
        return now


class Making(Base):
    def test_one_photo_is_asked_once(self):
        self.open()
        asked = self.call("POST", "solids", {"photos": {"front": "/art/mug.webp"}})
        self.assertEqual((409, 0), (asked.status_code, len(self.fal.sent)))  # 처음 한 번은 확인받는다
        self.assertIn("확인", asked.json()["detail"])
        got = self.make()
        self.assertEqual(("made", None), (got["state"], got["url"]))
        self.assertEqual(cube(), self.call("GET", f"solids/{got['id']}/file").content)
        self.assertEqual({"key": True, "agreed": True, "used": 1, "most": 20, "each": 0.3, "many": 0.3, "to": "", "usd": 0.3}, got["about"])
        self.assertEqual(got["id"], self.call("POST", "solids", {"photos": {"front": "/art/mug.webp"}}).json()["id"])
        self.assertEqual(1, len(self.fal.orders()))
        self.assertNotEqual(got["id"], self.make(again=True)["id"])  # 다시 만들기를 누를 때만 새로 부른다
        self.assertEqual(2, len(self.fal.orders()))

    def test_two_clicks_ask_once(self):
        self.fal.seconds = 0.4
        self.open()
        first, second = self.make(wait=False).json(), self.make(wait=False, again=True).json()
        self.assertEqual(("making", "making", first["print"]), (first["state"], second["state"], second["print"]))
        self.assertEqual("made", self.make()["state"])
        self.assertEqual(1, len(self.fal.orders()))

    def test_only_the_picture_goes_out_and_nothing_stays(self):
        self.open()
        out, exif = io.BytesIO(), Image.Exif()
        exif[0x010E] = "비밀 장소"
        Image.new("RGB", (40, 30), "orange").save(out, "JPEG", exif=exif)
        url = self.web.post("/api/host/files/photo", headers=KEY, content=out.getvalue()).json()["url"]
        self.make({"front": url})
        self.make({"back": url, "front": "/art/mug.webp"})
        ups = [r for r in self.fal.sent if r.url.host == "rest.fal.ai"]
        one, many = self.fal.orders()
        for r in (*ups, one, many):
            self.assertEqual({"expiration_duration_seconds": 3600}, json.loads(r.headers["x-fal-object-lifecycle-preference"]))
        self.assertEqual(3, len(ups))
        self.assertEqual([{"file_name": "photo.png", "content_type": "image/png"}] * 3, [json.loads(r.content) for r in ups])
        for r in (one, many):
            self.assertEqual(("0", "1", "true"), (r.headers["x-fal-store-io"], r.headers["x-fal-no-retry"], r.headers["x-app-fal-disable-fallback"]))
        self.assertEqual("/fal-ai/trellis-2", one.url.path)
        self.assertEqual({"image_url", "resolution", "decimation_target"}, set(json.loads(one.content)))
        self.assertEqual("/tripo3d/h3.1/multiview-to-3d", many.url.path)
        self.assertEqual(2, len(json.loads(many.content)["image_urls"]))
        for r in self.fal.sent:  # 열쇠는 fal의 두 곳에만 간다. 사진에 붙은 기록은 가지 않는다
            self.assertEqual(r.url.host in ("rest.fal.ai", "queue.fal.run"), "authorization" in r.headers, r.url)
            self.assertNotIn("비밀 장소".encode(), r.content)
            self.assertFalse(b"Exif" in r.content or b"eXIf" in r.content)

    def test_photo_order_is_the_one_the_model_reads(self):
        body = solid.request_of({s: s for s in ("back", "right", "front", "left")}, solid.MANY)
        self.assertEqual(["front", "left", "back", "right"], body["image_urls"])

    def test_photos_must_be_ours(self):
        self.open()
        for bad in (None, [], {}, {"back": "/art/mug.webp"}, {"front": "https://example.com/a.png"}, {"front": "/media/../host-key"}, {"front": "/art/mug.webp", "top": "/art/mug.webp"}):
            self.assertEqual(422, self.call("POST", "solids", {"photos": bad, "agree": True}).status_code, bad)
        self.assertEqual([], self.fal.sent)


    def test_another_model_brings_its_price_and_asks_again(self):
        self.open()
        self.make()
        self.open(model="fal-ai/hyper3d/rodin/v2.5/fast")  # 고른 모델이 바뀌면 사진이 가는 회사도 바뀐다
        about = self.call("GET", "solids").json()
        self.assertEqual((False, 0.1, 0.3, "Hyper3D", 0.3), tuple(about[k] for k in ("agreed", "each", "many", "to", "usd")))
        other = {"front": "/art/goods-toaster.webp"}
        self.assertEqual(409, self.call("POST", "solids", {"photos": other}).status_code)
        self.assertEqual("made", self.make(other)["state"])
        many = self.make({**other, "back": "/art/mug.webp"}, agree=False)
        self.assertEqual((True, 3, 0.7), tuple(many["about"][k] for k in ("agreed", "used", "usd")))
        _, one, two = self.fal.orders()
        self.assertEqual(("/fal-ai/hyper3d/rodin/v2.5/fast", "/tripo3d/h3.1/multiview-to-3d"), (one.url.path, two.url.path))
        self.assertEqual(1, len(json.loads(one.content)["image_urls"]))
        self.assertEqual("0", one.headers["x-fal-store-io"])
        self.assertIn("3600", one.headers["x-fal-object-lifecycle-preference"])


class Trouble(Base):
    def test_no_key(self):
        self.open(key="")
        self.assertFalse(self.call("GET", "solids").json()["key"])
        r = self.make()
        self.assertEqual((409, []), (r.status_code, self.fal.sent))
        self.assertIn("FAL_KEY", r.json()["detail"])

    def test_failures_say_why_and_never_ask_again(self):
        self.open()
        for n, (trouble, why) in enumerate(((500, "문제"), (422, "다른 사진"), (402, "남은 금액"), (429, "바쁩니다"), ("result", "문제"), ("file", "읽을 수 없습니다")), 1):
            self.fal.trouble = trouble
            got = self.make()
            self.assertEqual("failed", got["state"], trouble)
            self.assertIn(why, got["why"])
            self.assertEqual((n, n), (len(self.fal.orders()), got["about"]["used"]))  # 실패한 것도 센다
        self.fal.trouble = "key"  # 열쇠가 틀리면 만들기를 부르기 전에 멈춘다
        self.assertIn("FAL_KEY", self.make()["why"])
        self.fal.trouble = "empty"
        self.assertIn("충전", self.make()["why"])
        self.assertEqual(6, len(self.fal.orders()))

    def test_a_blink_does_not_waste_the_money(self):
        self.open()
        self.fal.trouble = "blink"
        self.assertEqual("made", self.make()["state"])
        self.assertEqual(1, len(self.fal.orders()))

    def test_too_long(self):
        self.open(timeout_s=0.3)
        self.fal.trouble = "slow"
        got = self.make()
        self.assertEqual("failed", got["state"])
        self.assertIn("넘어", got["why"])
        time.sleep(0.1)
        self.assertEqual((1, 1), (len(self.fal.orders()), sum(r.url.path.endswith("/cancel") for r in self.fal.sent)))

    def test_failed_again_keeps_the_first(self):
        self.open()
        first = self.make()
        self.fal.trouble = 500
        again = self.make(again=True)
        self.assertEqual(("failed", first["id"]), (again["state"], again["id"]))
        self.assertEqual(("made", first["id"]), (self.make()["state"], self.make()["id"]))
        self.assertEqual(2, len(self.fal.orders()))

    def test_daily_limit_survives_restart(self):
        self.open(per_day=2)
        self.make()
        self.make(again=True)
        self.open(per_day=2)
        self.assertIn("한도", self.make(again=True).json()["detail"])
        self.assertEqual("made", self.make()["state"])  # 만들어 둔 것은 그대로 쓴다
        self.assertEqual(2, len(self.fal.orders()))
        with mock.patch.object(solid.time, "strftime", return_value="2999-01-01"):
            self.assertEqual(0, self.call("GET", "solids").json()["used"])

    def test_key_goes_only_to_fal(self):
        for bad in ("http://queue.fal.run/a", "https://queue.fal.run.example.com/a", "https://example.com/.fal.run", None):
            with self.assertRaises(solid.NoSolid):
                solid.at_fal(bad)

    def test_key_is_not_written_or_shown(self):
        self.open()
        with self.assertLogs("ailive", "DEBUG") as logs:
            self.fal.trouble = 500
            self.make()
        self.fal.trouble = None
        self.make()
        shown = "".join(self.call("GET", p).text for p in ("solids", "show", "goods")) + self.web.get("/").text + self.web.get("/host").text
        self.assertNotIn(SECRET, shown + "".join(logs.output))
        for f in Path(self.dir.name).rglob("*"):
            self.assertFalse(f.is_file() and SECRET.encode() in f.read_bytes(), f)


class OnAir(Base):
    def test_only_the_host(self):
        self.open()
        for how, path in (("GET", "solids"), ("POST", "solids"), ("GET", "solids/x"), ("GET", "solids/x/file"), ("PUT", "solids/x/file"), ("PUT", "products/p1/model")):
            for headers in ({}, {"X-Host-Key": "틀림".encode().hex()}):
                self.assertEqual(403, self.web.request(how, f"/api/host/{path}", headers=headers, json={}).status_code, path)
        self.assertEqual([], self.fal.sent)

    def test_swap_while_live(self):
        self.open()
        got = self.make()
        self.assertEqual((409, 404), (self.call("PUT", "products/p1/model", {"model": None}).status_code, self.web.put("/api/host/solids/none/file", headers=KEY, content=cube()).status_code))
        self.assertEqual(415, self.web.put(f"/api/host/solids/{got['id']}/file", headers=KEY, content=picture("PNG")).status_code)
        url = self.web.put(f"/api/host/solids/{got['id']}/file", headers=KEY, content=cube()).json()["url"]
        self.assertEqual(url, self.web.put(f"/api/host/solids/{got['id']}/file", headers=KEY, content=cube()).json()["url"])  # 두 탭에서 줄여도 하나다
        self.call("PUT", "setup", SETUP)
        ready = self.call("POST", "approve", {"digest": self.call("POST", "script").json()["digest"]}).json()
        self.call("POST", "start")
        own = self.web.app.state.show.setup["products"][0]
        with self.web.websocket_connect("/ws") as a, self.web.websocket_connect("/ws") as b:
            self.assertEqual((None, False), seen(a))
            self.assertEqual(422, self.call("PUT", "products/p1/model", {"model": "/media/none.glb"}).status_code)
            self.assertEqual(404, self.call("PUT", "products/p9/model", {"model": url}).status_code)
            after = self.call("PUT", "products/p1/model", {"model": url}).json()
            for ws in (a, b):
                while (m := ws.receive_json())["t"] != "model":
                    self.assertTrue(ws is b or m["t"] != "state")  # 처음부터 다시 그리게 하지 않는다
                self.assertEqual({"t": "model", "product": "p1", "model": url, "ai": True}, m)
        self.assertEqual((ready["digest"], True, "live"), (after["digest"], after["approved"], after["state"]))
        with self.web.websocket_connect("/ws") as late:
            self.assertEqual((url, True), seen(late))
        self.assertEqual(url, own["model"])
        self.call("POST", "new")  # 새 방송을 만들어도 만든 3D는 남아 돈을 다시 쓰지 않는다
        self.assertEqual((200, url), (self.web.get(url).status_code, self.make()["url"]))
        self.assertEqual(1, len(self.fal.orders()))

    def test_own_glb_has_no_label(self):
        self.open()
        url = self.web.post("/api/host/files/model", headers=KEY, content=cube()).json()["url"]
        self.call("PUT", "setup", {**SETUP, "products": [{**SETUP["products"][0], "model": url}]})
        with self.web.websocket_connect("/ws") as ws:
            self.assertEqual((url, False), seen(ws))

    def test_speech_goes_on_while_swapping(self):
        async def go():
            show, out = await make()
            show.start()
            await asyncio.sleep(20)
            before = [m for m in out if m["t"] == "say"][-1]
            show.set_model("p1", "/media/a.glb")
            await asyncio.sleep(20)
            says = [m for m in out if m["t"] == "say"]
            show.finish()
            return before, says
        before, says = run(go())
        self.assertEqual(1, sum(m["id"] == before["id"] for m in says))
        gaps = [b["at"] - (a["at"] + a["ms"]) for a, b in zip(says, says[1:], strict=False)]
        self.assertLess(max(gaps), 1000)
