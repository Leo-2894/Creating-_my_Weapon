"""서버: 진행자 권한, 올리는 파일의 형식, 방송 준비부터 시작까지(LC-95, LC-96)."""
import io
import json
import struct
import tempfile
import time
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

import numpy as np
from fastapi.testclient import TestClient
from PIL import Image

from ailive import avatar, check, cutout, files, persona, script
from ailive.app import create
from ailive.fake import FakeVoice, fake_brain
from ailive.goods import Goods

KEY = {"X-Host-Key": "열쇠-시험".encode().hex()}
CARD = persona.cards()["host"]
SETUP = {"card": "host", "minutes": 5, "character": {"image": None, "mouth": None},
         "products": [{"name": "구름 머그컵", "price": 12000, "stock": 10, "info": "도자기로 만들었다. 용량은 350ml이다.", "photos": ["/art/mug.webp"], "blanks": []}]}
THREE = {**SETUP, "minutes": 15, "products": [{**SETUP["products"][0], "name": n} for n in ("구름 머그컵", "노을 머그컵", "바다 머그컵")]}  # 시작할 수 있는 가장 적은 상품


def picture(kind, size=(40, 30)):
    out = io.BytesIO()
    Image.new("RGB", size, "orange").save(out, kind)
    return out.getvalue()


def glb(doc=None, version=2, tail=b""):
    text = json.dumps(doc or {"asset": {"version": "2.0"}, "meshes": [{"primitives": []}]}).encode()
    text += b" " * (-len(text) % 4)
    return struct.pack("<4sIII4s", b"glTF", version, 20 + len(text), len(text), b"JSON") + text + tail


class Server(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.enterContext(mock.patch.object(files, "DATA", Path(self.dir.name)))
        self.web = self.enterContext(TestClient(create(fake_brain, FakeVoice(), KEY["X-Host-Key"], usage=None)))

    def test_guests_cannot_run_the_show(self):
        for method, path in (("GET", "show"), ("POST", "start"), ("POST", "pause"), ("POST", "end"), ("POST", "new"), ("PUT", "setup"), ("PUT", "script"), ("POST", "approve"), ("POST", "files/photo"),
                             ("GET", "goods"), ("POST", "goods"), ("PUT", "goods/g1"), ("DELETE", "goods/g1")):
            for headers in ({}, {"X-Host-Key": "틀림".encode().hex()}):
                self.assertEqual(403, self.web.request(method, f"/api/host/{path}", headers=headers, json={}).status_code, path)

    def test_files_are_checked_by_content(self):
        send = lambda kind, data: self.web.post(f"/api/host/files/{kind}", headers=KEY, content=data)  # noqa: E731
        for kind in ("PNG", "JPEG", "WEBP"):
            r = send("photo", picture(kind))
            self.assertEqual(200, r.status_code)
            got = self.web.get(r.json()["url"])
            self.assertEqual((200, f"image/{kind.lower()}"), (got.status_code, got.headers["content-type"]))
        svg = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
        for bad in (svg, b"<html></html>", b"", picture("GIF"), picture("PNG")[:60], b"\x89PNG\r\n\x1a\n" + b"x" * 90):
            self.assertEqual(415, send("photo", bad).status_code, bad[:20])
        self.assertEqual(413, send("photo", b"\x89PNG" + b"0" * (20 * files.MB)).status_code)
        self.assertEqual(3, len(list((Path(self.dir.name) / "media").iterdir())))
        self.assertEqual(404, self.web.get("/media/..%2Fhost-key").status_code)

    def test_3d_files_are_checked_by_content(self):
        send = lambda data: self.web.post("/api/host/files/model", headers=KEY, content=data)  # noqa: E731
        r = send(glb())
        self.assertEqual(200, r.status_code)
        self.assertEqual("model/gltf-binary", self.web.get(r.json()["url"]).headers["content-type"])
        base = {"asset": {"version": "2.0"}, "meshes": [{}]}
        for bad in (b"", b"glTF", picture("PNG"), glb(version=1), glb(tail=b"more"), glb()[:-4], glb({"asset": {"version": "2.0"}}), glb({**base, "images": [{"uri": "https://example.com/a.png"}]}),
                    glb({**base, "buffers": [{"uri": "../host-key"}]}), glb([1])):
            self.assertEqual(415, send(bad).status_code, bad[:30])
        self.assertEqual(413, send(b"glTF" + b"0" * (50 * files.MB)).status_code)
        self.assertEqual(415, self.web.post("/api/host/files/photo", headers=KEY, content=glb()).status_code)

    def ready(self):
        """시작할 수 있게 준비한다."""
        do = lambda order, body=None: self.web.post(f"/api/host/{order}", headers=KEY, json=body)  # noqa: E731
        self.web.put("/api/host/setup", headers=KEY, json=THREE)
        do("approve", {"digest": do("script").json()["digest"]})
        return do

    def test_an_older_draft_gets_the_tone(self):
        """말투(LC-132)가 생기기 전에 저장한 방송을 다시 열어도 말투가 붙고 대본과 승인은 남는다."""
        self.ready()
        path = Path(self.dir.name) / "show.json"
        old = json.loads(path.read_text("utf-8"))
        old["setup"]["card"].pop("tone")
        path.write_text(json.dumps(old, ensure_ascii=False), "utf-8")
        with TestClient(create(fake_brain, FakeVoice(), KEY["X-Host-Key"], usage=None)) as web:
            again = web.put("/api/host/setup", headers=KEY, json={**THREE, "products": old["setup"]["products"]}).json()
            self.assertTrue(again["script"])
            self.assertEqual(200, web.post("/api/host/start", headers=KEY).status_code)
            show = web.app.state.show
            self.assertEqual((show.card["tone"], True), (show.tones, "tone" in show.card))

    def test_a_draft_of_a_host_that_is_gone(self):
        """전에 있던 진행자로 저장한 방송도 열린다. 지금의 진행자와 이 컴퓨터의 기본 캐릭터로 바뀌고, 상품은 남고 대본은 다시 만든다(LC-134)."""
        self.ready()
        path, folder = Path(self.dir.name) / "show.json", Path(self.dir.name) / "avatar"
        old = json.loads(path.read_text("utf-8"))
        old["setup"]["card"].update(id="gone", name="없어진 진행자", image="/art/gone.webp")
        gone = avatar.GONE[0]
        for has in (False, True):  # 자료 폴더에 캐릭터가 없을 때와 있을 때
            for image in ("/art/gone.webp", f"/avatar/{gone}/base.webp", "/media/none.png", None):
                old["setup"]["character"] = {"image": image, "mouth": {"x": 0.5, "y": 0.4, "size": 0.1}, "kind": "2d"}
                path.write_text(json.dumps(old, ensure_ascii=False), "utf-8")
                for key in (gone, *(["0123456789abcdef"] if has else [])):  # 없어진 캐릭터는 남아 있어도 보이지 않는다
                    (folder / key).mkdir(parents=True, exist_ok=True)
                    Image.new("RGBA", (30, 60), "red").save(folder / key / "base.webp")
                first = "/avatar/0123456789abcdef/base.webp" if has else None
                with self.subTest(image=image, has=has), TestClient(create(fake_brain, FakeVoice(), KEY["X-Host-Key"], usage=None)) as web:
                    got = web.get("/api/host/show", headers=KEY).json()
                    self.assertEqual(("host", first, first, None), (got["setup"]["card"], got["first"], got["setup"]["character"]["image"], got["script"]))
                    self.assertIn("대본은 다시", got["note"])
                    self.assertEqual([p["name"] for p in old["setup"]["products"]], [p["name"] for p in got["setup"]["products"]])
                    self.assertEqual([first] * has, [a["image"] for a in web.get("/api/host/avatars", headers=KEY).json()["saved"]])
                    web.put("/api/host/setup", headers=KEY, json={**THREE, "products": got["setup"]["products"], "character": got["setup"]["character"]})
                    made = web.post("/api/host/script", headers=KEY).json()
                    self.assertEqual("", made["note"])
                    web.post("/api/host/approve", headers=KEY, json={"digest": made["digest"]})
                    self.assertEqual(200, web.post("/api/host/start", headers=KEY).status_code)
                    with web.websocket_connect("/ws") as ws:
                        seen = ws.receive_json()
                    self.assertEqual(("live", "AI 진행자", first), (seen["state"], seen["card"], seen["character"]["image"]))
                    self.assertEqual(CARD["style"], seen["character"]["style"])

    def test_a_draft_from_before_stages_keeps_its_color(self):
        """배경을 고르는 기능이 생기기 전에 저장한 방송은 전의 살구색 그대로다. 대본과 승인도 남는다(LC-129)."""
        self.ready()
        path = Path(self.dir.name) / "show.json"
        old = json.loads(path.read_text("utf-8"))
        del old["setup"]["stage"]
        path.write_text(json.dumps(old, ensure_ascii=False), "utf-8")
        with TestClient(create(fake_brain, FakeVoice(), KEY["X-Host-Key"], usage=None)) as web:
            self.assertEqual("plain", web.get("/api/host/show", headers=KEY).json()["setup"]["stage"])
            self.assertEqual(200, web.post("/api/host/start", headers=KEY).status_code)
            with web.websocket_connect("/ws") as ws:
                self.assertEqual("plain", ws.receive_json()["stage"])

    def test_stage_changes_on_every_screen(self):
        """방송 중에 바꾼 배경은 모든 화면과 늦게 들어온 화면이 같고, 하던 말은 다시 시작하지 않는다(LC-129)."""
        put = lambda stage: self.web.put("/api/host/stage", headers=KEY, json={"stage": stage})  # noqa: E731
        up = lambda kind, data: self.web.post(f"/api/host/files/{kind}", headers=KEY, content=data)  # noqa: E731
        first = self.web.get("/api/host/show", headers=KEY).json()
        self.assertEqual("/art/stage-studio.webp", first["setup"]["stage"])
        for url in first["stages"]:
            self.assertTrue(url in ("plain", "clear") or self.web.get(url).status_code == 200, url)
        solid = up("model", glb()).json()["url"]
        for bad in ("", None, 3, "/art/mug.webp", "/art/../host-key", "/media/none.png", "https://example.com/a.png", solid):
            self.assertEqual(422, put(bad).status_code, bad)
        self.assertEqual((403, 422), (self.web.put("/api/host/stage", json={"stage": "plain"}).status_code, self.web.put("/api/host/stage", headers=KEY, json=[]).status_code))
        put("clear")
        do = self.ready()  # 준비 내용을 저장해도 배경은 그대로다
        self.assertEqual("clear", json.loads((Path(self.dir.name) / "show.json").read_text("utf-8"))["setup"]["stage"])
        do("start")
        with self.web.websocket_connect("/ws") as a, self.web.websocket_connect("/ws") as b:
            for ws in (a, b):
                self.assertEqual("clear", ws.receive_json()["stage"])
            mine = up("stage", picture("JPEG"))  # 올리는 것도 방송 중에 된다
            self.assertEqual((200, 409), (mine.status_code, up("photo", picture("JPEG")).status_code))
            put(mine.json()["url"])
            for ws in (a, b):
                seen = []
                while (m := ws.receive_json())["t"] != "stage":
                    seen.append(m["t"])
                self.assertEqual(mine.json()["url"], m["stage"])
                self.assertNotIn("state", seen)  # 이것이 오면 하던 말을 처음부터 다시 튼다
            with self.web.websocket_connect("/ws") as late:
                self.assertEqual(mine.json()["url"], late.receive_json()["stage"])
        do("end")
        self.assertEqual("/art/stage-studio.webp", do("new").json()["setup"]["stage"])  # 올린 그림을 지웠으니 처음 배경으로

    def test_photo_back_is_cut_and_original_stays(self):
        cut = lambda url: self.web.post("/api/host/cutout", headers=KEY, json={"url": url})  # noqa: E731
        up = lambda data: self.web.post("/api/host/files/photo", headers=KEY, content=data).json()["url"]  # noqa: E731
        middle = lambda rgb: np.pad(np.ones((512, 512)), 256)  # noqa: E731 - 가운데만 상품이라고 하는 가짜 모델
        real, times = cutout.cutout, []

        def fake(im, model=middle):
            times.append(1)
            return real(im, model)
        with mock.patch.object(cutout, "cutout", fake):
            one = up(picture("JPEG", (400, 300)))
            got = cut(one).json()
            self.assertEqual({"url": one.replace("/media/", "/media/cut-"), "why": ""}, got)
            file = self.web.get(got["url"])
            self.assertEqual(("image/webp", "RGBA"), (file.headers["content-type"], Image.open(io.BytesIO(file.content)).mode))
            self.assertEqual(200, self.web.get(one).status_code)  # 원본도 남는다
            self.assertEqual((got, 1), (cut(one).json(), len(times)))  # 다시 눌러도 또 지우지 않는다
            self.assertEqual({"url": "/art/cut-goods-bag.webp", "why": ""}, cut("/art/goods-bag.webp").json())
        two = up(picture("PNG", (200, 200)))
        with mock.patch.object(cutout, "MODEL", Path("없음.onnx")), self.assertLogs("ailive"):  # 일부러 실패시킨다
            self.assertEqual({"url": two, "why": "배경 지우기 모델이 없어요. 원본 사진을 씁니다."}, cut(two).json())
        for bad in (got["url"], "/media/none.png", "/art/../host-key", None, 3):
            self.assertEqual(422, cut(bad).status_code, bad)
        self.assertEqual((403, 422), (self.web.post("/api/host/cutout", json={"url": one}).status_code, self.web.post("/api/host/cutout", headers=KEY, json=[]).status_code))
        good = {"name": "나무 주걱", "price": 3000, "stock": 5, "info": "나무로 만들었다.", "photos": [got["url"]], "model": None}
        self.web.post("/api/host/goods", headers=KEY, json=good)
        do = self.ready()
        self.web.app.state.cutting = 1
        self.assertIn("배경을 지우는 중", do("start").json()["detail"])
        self.web.app.state.cutting = 0
        self.assertEqual(200, do("start").status_code)
        self.assertEqual(409, cut(two).status_code)  # 방송 중에는 돌리지 않는다
        do("new")
        self.assertEqual([200, 200, 404], [self.web.get(u).status_code for u in (one, got["url"], two)])  # 목록이 쓰는 것은 원본과 함께 남는다

    def test_limits_stay_after_reload(self):
        do = lambda order, body=None: self.web.post(f"/api/host/{order}", headers=KEY, json=body)  # noqa: E731
        self.web.put("/api/host/setup", headers=KEY, json=THREE)
        do("approve", {"digest": do("script").json()["digest"]})
        do("start")

        def send(kind, text):
            """새로 접속해 하나를 보내고 답을 받는다."""
            with self.web.websocket_connect("/ws") as ws:
                ws.send_json({"t": kind, "nick": "민트", "text": text})
                while (m := ws.receive_json())["t"] != "no" and not m.get("took"):
                    pass
                return m
        self.assertIn("ailive-guest", self.web.get("/").cookies)
        self.assertNotIn("ailive-guest", self.web.get("/").cookies)  # 한 번 준 번호를 그대로 쓴다
        self.assertEqual("ask", send("ask", "용량이 얼마예요?")["took"])
        self.assertIn("초 뒤에", send("ask", "색은요?")["why"])
        self.assertEqual("chat", send("chat", "안녕하세요")["took"])
        self.assertIn("초 뒤에", send("chat", "또 왔어요")["why"])
        self.web.cookies.clear()  # 다른 브라우저
        self.web.get("/")
        self.assertEqual("ask", send("ask", "색은요?")["took"])

    def test_goods_list(self):
        call = lambda how, path="", body=None: self.web.request(how, f"/api/host/goods{path}", headers=KEY, json=body)  # noqa: E731
        first = call("GET").json()["goods"]
        self.assertEqual({"패션": 2, "뷰티": 2, "식품": 2, "가전": 2, "가구·침구": 2}, Counter(g["field"] for g in first))
        for g in first:
            self.assertTrue(g["demo"] and g["price"] and g["stock"] and len(g["info"].splitlines()) >= 8, g["name"])
            self.assertEqual(200, self.web.get(g["photos"][0]).status_code)
            for t in script.plain_topics({**g, "blanks": []}):
                self.assertEqual([], check.problems(t["lines"][0], [g["info"], f"{g['price']:,}원"], {"never": []}), g["name"])
        up = lambda: self.web.post("/api/host/files/photo", headers=KEY, content=picture("PNG")).json()["url"]  # noqa: E731
        good = {"name": "나무 주걱", "price": 3000, "stock": 5, "info": "나무로 만들었다.", "photos": [up()], "model": None}
        for bad in ({**good, "photos": []}, {**good, "info": ""}, {**good, "photos": good["photos"] * 6}, {**good, "name": ""}, {**good, "stock": 0}, None):
            self.assertEqual(422, call("POST", body=bad).status_code)
        made = call("POST", body=good).json()
        self.assertEqual(("나무 주걱", False, 11), (made["goods"][0]["name"], made["goods"][0]["demo"], len(made["goods"])))
        self.assertEqual(5000, call("PUT", f"/{made['saved']}", {**good, "price": 5000}).json()["goods"][0]["price"])
        self.assertEqual((404, 404), (call("PUT", "/none", good).status_code, call("DELETE", "/none").status_code))
        self.assertEqual(9, sum(g["demo"] for g in call("DELETE", f"/{first[0]['id']}").json()["goods"]))
        loose = up()  # 어느 상품에도 넣지 않은 사진
        self.web.put("/api/host/setup", headers=KEY, json={**SETUP, "products": [{**good, "from": made["saved"]}]})
        self.web.app.state.show.product("p1")["stock"] = 1  # 방송에서 팔렸다
        with mock.patch.object(Path, "unlink", side_effect=PermissionError):  # Windows에서 보내는 중인 파일
            files.clear(keep={"없음"})
        self.assertEqual(200, self.web.post("/api/host/new", headers=KEY).status_code)
        self.assertEqual((200, 404), (self.web.get(good["photos"][0]).status_code, self.web.get(loose).status_code))
        again = Goods().all()  # 껐다 켠 것처럼 파일에서 다시 읽는다
        self.assertEqual((10, 5, 5000), (len(again), again[0]["stock"], again[0]["price"]))

    def test_only_the_script_on_the_screen_goes_on_air(self):
        self.web.put("/api/host/setup", headers=KEY, json=THREE)
        do = lambda order, body=None: self.web.post(f"/api/host/{order}", headers=KEY, json=body)  # noqa: E731
        seen = do("script").json()
        long = {**seen["script"], "topics": [{**seen["script"]["topics"][0], "lines": [f"{i}번째 줄이에요." for i in range(9)]}]}
        got = self.web.put("/api/host/script", headers=KEY, json=long)
        self.assertEqual((422, True), (got.status_code, "8줄" in got.json()["detail"]))  # 말없이 자르지 않는다
        new = self.web.put("/api/host/script", headers=KEY, json={**seen["script"], "open": ["안녕하세요, AI 진행자예요."]}).json()
        do("approve", {"digest": new["digest"]})  # 다른 탭에서 고쳐 승인했다
        self.assertEqual(409, do("start", {"digest": seen["digest"]}).status_code)
        self.assertEqual(200, do("start", {"digest": new["digest"]}).status_code)

    def test_prepare_approve_start(self):
        put = lambda d: self.web.put("/api/host/setup", headers=KEY, json=d)  # noqa: E731
        good = SETUP["products"][0]
        for bad in ({**SETUP, "card": "없음"}, {**SETUP, "minutes": 101}, {**SETUP, "products": []}, {**SETUP, "products": [{**good, "price": -1}]},
                    {**SETUP, "products": [{**good, "photos": ["https://example.com/a.png"]}]}, {**SETUP, "products": [{**good, "name": ""}]},
                    {**SETUP, "products": ["머그컵"]}, {**SETUP, "products": [{**good, "blanks": [1]}]}, {**SETUP, "character": "그림"}, [1], None):
            self.assertEqual(422, put(bad).status_code)
        self.assertEqual(200, put(SETUP).status_code)
        do = lambda order, body=None: self.web.post(f"/api/host/{order}", headers=KEY, json=body)  # noqa: E731
        self.assertEqual(409, do("start").status_code)
        made = do("script").json()
        self.assertIn("배송", [b["label"] for b in made["setup"]["products"][0]["blanks"]])
        self.assertEqual(409, do("start").status_code)
        self.assertEqual(200, do("approve", {"digest": made["digest"]}).status_code)
        # 값이 바뀌면 승인이 풀린다
        self.assertFalse(put({**SETUP, "products": [{**good, "price": 9000}]}).json()["approved"])
        put(SETUP)
        self.assertEqual(200, do("approve", {"digest": do("script").json()["digest"]}).status_code)
        # 상품을 빼고 더해도 고친 대본은 남고, 이야기가 다른 상품에 붙지 않는다
        made = self.web.get("/api/host/show", headers=KEY).json()
        cup = made["setup"]["products"][0]
        cup["blanks"][0]["value"] = "두꺼운 도자기"
        spoon = {**good, "name": "나무 주걱", "price": 3000, "info": "나무로 만들었다."}
        two = put({**SETUP, "products": [cup, spoon]}).json()
        self.assertFalse(two["approved"])
        self.assertEqual(made["script"]["topics"], [t for t in two["script"]["topics"] if t["product"] == cup["id"]])
        self.assertIn("나무로 만들었다.", [x for t in two["script"]["topics"] if t["product"] != cup["id"] for x in t["lines"]])
        cup, spoon = two["setup"]["products"]
        self.assertEqual("두꺼운 도자기", cup["blanks"][0]["value"])  # 채운 빈칸은 남는다
        self.assertIn("배송", [b["label"] for b in spoon["blanks"]])  # 더한 상품에도 빈칸이 나온다
        towel = {**good, "name": "수건", "info": "면으로 만들었다."}
        swapped = put({**SETUP, "products": [spoon, towel]}).json()
        ids = [p["id"] for p in swapped["setup"]["products"]]
        self.assertEqual(spoon["id"], ids[0])
        self.assertNotIn(ids[1], (cup["id"], spoon["id"]))
        self.assertEqual(set(ids), {t["product"] for t in swapped["script"]["topics"]})
        self.assertNotIn("도자기", json.dumps(swapped["script"], ensure_ascii=False))
        do("new")
        put(THREE)
        none = self.web.put("/api/host/script", headers=KEY, content="null")
        self.assertEqual((409, "대본을 먼저 만들어 주세요."), (none.status_code, none.json()["detail"]))
        self.assertEqual(200, do("approve", {"digest": do("script").json()["digest"]}).status_code)
        with self.web.websocket_connect("/ws") as ws:
            self.assertEqual("draft", ws.receive_json()["state"])
            self.assertEqual("me", ws.receive_json()["t"])
            self.assertEqual("live", do("start").json()["state"])
            self.assertEqual("live", ws.receive_json()["state"])
            say = ws.receive_json()
            self.assertEqual(("say", "open"), (say["t"], say["kind"]))
            ws.send_json({"t": "buy", "nick": "민트", "product": "p1", "qty": 99})
            while (m := ws.receive_json())["t"] != "no":
                pass
            self.assertIn("10개까지", m["why"])
            time.sleep(0.8)  # 연달아 보내면 막힌다
            ws.send_json({"t": "chat", "nick": "민트\ud800", "text": "hi \ud800"})  # 깨진 글자가 모두의 화면을 멈추지 않는다
            ws.send_json({"t": "ping", "c": "아님"})
            ws.send_json({"t": "ping", "c": 1})
            while (m := ws.receive_json())["t"] != "chat":
                pass
            self.assertEqual(("민트", "hi"), (m["nick"], m["text"]))
            while (m := ws.receive_json())["t"] != "pong":
                pass
            self.assertEqual(1, m["c"])
        self.assertEqual("ended", do("end").json()["state"])
        self.assertEqual("draft", do("new").json()["state"])
        self.assertFalse((Path(self.dir.name) / "media").exists())

    def test_three_to_five_products_and_length(self):
        """W-8: 상품이 모자라면 까닭을 말하고 시작하지 않는다. 방송 길이는 상품 수에 맞춘다."""
        put = lambda n, minutes: self.web.put("/api/host/setup", headers=KEY, json={**SETUP, "minutes": minutes, "products": [{**SETUP["products"][0], "name": f"머그컵 {x}"} for x in "가나다라마바"[:n]]})  # noqa: E731
        do = lambda order, body=None: self.web.post(f"/api/host/{order}", headers=KEY, json=body)  # noqa: E731
        self.assertEqual([15, 30, 20, 40, 25, 50], [put(n, m).json()["setup"]["minutes"] for n in (3, 4, 5) for m in (1, 100)])
        self.assertEqual(422, put(6, 30).status_code)
        put(2, 15)
        do("approve", {"digest": do("script").json()["digest"]})
        got = do("start")
        self.assertEqual(409, got.status_code)
        self.assertIn("1개를 더", got.json()["detail"])

    def test_taps_are_counted_by_screen(self):
        """W-4: 화면마다 한 명이다. 한 화면이 여러 번 눌러도 한 명이고, 준비 화면은 손님이 아니다."""
        do = lambda order, body=None: self.web.post(f"/api/host/{order}", headers=KEY, json=body)  # noqa: E731
        self.web.put("/api/host/setup", headers=KEY, json=THREE)
        do("approve", {"digest": do("script").json()["digest"]})
        do("start")
        show = self.web.app.state.show

        def sync(ws):
            ws.send_json({"t": "ping", "c": 1})
            while ws.receive_json()["t"] != "pong":
                pass
        with self.web.websocket_connect("/ws") as a, self.web.websocket_connect("/ws") as b, self.web.websocket_connect("/ws") as host:
            for ws, times in ((a, 10), (b, 1)):
                for _ in range(times):
                    ws.send_json({"t": "tap", "product": "p2"})
                sync(ws)
            host.send_json({"t": "host", "key": KEY["X-Host-Key"]})
            sync(host)
            self.assertEqual((2, 2), (len(show.taps["p2"]), len(show.watching())))
            a.send_json({"t": "tap", "product": ["p2"]})  # 이상한 값이 와도 끊기지 않는다
            sync(a)
            self.assertFalse([j for j in show.jobs if j.kind == "tap"])
        self.assertEqual({}, show.taps["p2"])  # 나간 화면은 남기지 않는다

    def test_same_name_is_a_new_product(self):
        """이름이 같아도 번호 없이 온 것은 새 상품이다. 뺀 상품의 이야기를 물려받지 않는다."""
        put = lambda d: self.web.put("/api/host/setup", headers=KEY, json=d).json()  # noqa: E731
        old = put(SETUP)["setup"]["products"][0]
        made = self.web.post("/api/host/script", headers=KEY).json()
        self.assertIn("도자기", json.dumps(made["script"], ensure_ascii=False))
        self.web.post("/api/host/approve", headers=KEY, json={"digest": made["digest"]})
        steel = put({**SETUP, "products": [{**SETUP["products"][0], "info": "스테인리스로 만들었다."}]})
        self.assertNotEqual(old["id"], steel["setup"]["products"][0]["id"])
        self.assertNotIn("도자기", json.dumps(steel["script"], ensure_ascii=False))
        self.assertIn("스테인리스", json.dumps(steel["script"], ensure_ascii=False))
        self.assertFalse(steel["approved"])

    def test_same_product_added_back_gets_its_stories(self):
        """빈칸이 없는 상품을 빼고 글까지 똑같이 다시 더해도 새 상품이다. 자기 이야기를 갖고 다시 승인받는다."""
        found = {f: f"{f}은 가나다" for f in script.FIELDS}
        goods = [{**SETUP["products"][0], "name": f"머그컵 {n}", "info": ". ".join(found.values())} for n in "가나다"]

        async def brain(model, messages, limit):  # 일곱 칸을 모두 정보에서 찾은 답
            return json.dumps({"fields": found}, ensure_ascii=False), (1, 0, 1)

        for n, at, to in ((1, 0, 0), (2, 0, 0), (2, 0, 1), (2, 1, 1), (3, 0, 0), (3, 0, 2), (3, 1, 1), (3, 1, 2), (3, 2, 2)):
            with self.subTest(상품=n, 뺀_자리=at, 더한_자리=to), TestClient(create(brain, FakeVoice(), KEY["X-Host-Key"], usage=None)) as web:
                call = lambda method, path, d=None: web.request(method, f"/api/host/{path}", headers=KEY, json=d).json()  # noqa: E731
                call("POST", "new")
                call("PUT", "setup", {**SETUP, "products": goods[:n]})
                call("POST", "approve", {"digest": call("POST", "script")["digest"]})
                kept = call("GET", "show")["setup"]["products"]
                self.assertEqual([[]] * n, [p["blanks"] for p in kept])
                self.assertTrue(call("PUT", "setup", {**SETUP, "products": kept})["approved"])  # 그대로 저장하면 승인이 남는다
                back = {k: v for k, v in kept.pop(at).items() if k != "id"}
                kept.insert(to, back)
                now = call("PUT", "setup", {**SETUP, "products": kept})
                self.assertFalse(now["approved"])
                self.assertEqual({p["id"] for p in now["setup"]["products"]}, {t["product"] for t in now["script"]["topics"]})


if __name__ == "__main__":
    unittest.main()
