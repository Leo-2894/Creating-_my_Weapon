"""움직이는 진행자: 자세 만들기, 배경과 발 위치, 모션 데이터, 고장(LC-99, LC-100). Astra는 가짜다."""
import asyncio
import io
import json
import tempfile
import time
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

import numpy as np
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from ailive import avatar, files, motion
from ailive.app import CONFIG, create
from ailive.astra import Astra, AstraDown
from ailive.fake import FakeVoice, fake_brain

from .fast import make, run
from .test_app import KEY, SETUP, glb

GREEN = (0, 255, 0)


def person(size=(300, 600), at=(150, 580), tall=500, back=(0, 0, 0, 0), bend=0):
    """머리, 몸, 다리, 신발이 있는 사람 모양. at: 발끝 가운데."""
    im = Image.new("RGBA", size, back)
    d, (x, y), u = ImageDraw.Draw(im), at, tall / 10
    d.rectangle((x - u * 0.9, y - u * 4.5, x - u * 0.2, y), fill="#333366")
    d.rectangle((x + u * 0.2, y - u * 4.5, x + u * 0.9, y), fill="#333366")
    d.rectangle((x - u * 1.2, y - u * 0.4, x + u * 1.2, y), fill="#552222")
    d.rectangle((x - u * 1.3, y - u * (8 - bend), x + u * 1.3, y - u * 4.4), fill="#aa3333")
    d.ellipse((x - u, y - u * (10 - bend), x + u, y - u * (8 - bend)), fill="#ffddcc")
    return im


def png(im):
    out = io.BytesIO()
    im.save(out, "PNG")
    return out.getvalue()


MOTION = {"id": "two-hands", "name": "두 손으로 소개", "when": "intro", "flat": [{"pose": "show", "s": 1, "x": 0, "y": 0, "tilt": 0, "size": 1}],
          "solid": [{"s": 1, "turn": -20, "bend": 0, "twist": 0, "sway": 0, "nod": 0, "look": 0, "tip": 0, "arms": 0, "hop": 0}]}


class FakeCodex:
    """codex 대신 답한다. 부를 때마다 다른 자리와 크기의 사람을 그린다."""

    def __init__(self, logged_in=True):
        self.logged_in, self.now, self.most, self.asked = logged_in, 0, 0, []
        self.motion = MOTION

    async def __call__(self, args, folder, timeout):
        if args[0] == "login":
            return 0 if self.logged_in else 1
        assert "gpt-6.3-astra" in args and args[-2] == "--"
        self.asked.append(sorted(p.name for p in folder.iterdir()))
        self.now += 1
        self.most = max(self.most, self.now)
        await asyncio.sleep(0.01)
        self.now -= 1
        if not self.logged_in:
            return 1
        if "read-only" in args:
            shape = json.loads((folder / "schema.json").read_text("utf-8"))["properties"]
            spot = {"x": 0.5, "y": 0.5, "width": 0.1, "height": 0.05, "tilt": 3}
            answer = {"pictures": [{"name": n, **spot} for n in self.asked[-1] if n.endswith(".png")]} if "pictures" in shape else {"motions": [self.motion]} if "motions" in shape else dict.fromkeys(("mouth", "left", "right"), spot)
            (folder / "answer.json").write_text(json.dumps(answer), "utf-8")
        else:
            n = len(self.asked)
            tall = 900 + 12 * (n % 5)
            person((560, 1120), (280 + 9 * (n % 7) - 27, 1080 - 6 * (n % 3)), tall, GREEN, bend=1 if n == 4 else 0).convert("RGB").save(folder / "out.png")
        return 0


class Pictures(unittest.TestCase):
    def test_background_is_cut_and_feet_line_up(self):
        base = person()
        for x, y, tall, bend in ((280, 1080, 933, 0), (300, 1060, 900, 0), (250, 1100, 980, 1.5)):
            cut = avatar.cut(person((560, 1120), (x, y), tall, (*GREEN, 255), bend), GREEN)
            made, same = avatar.fit(cut, base)
            a = np.asarray(made)
            self.assertEqual((avatar.WIDE, avatar.TALL), made.size)
            self.assertEqual(0, a[0, 0, 3])
            seen = a[a[..., 3] > 0].astype(int)
            self.assertLess((seen[:, 1] - seen[:, [0, 2]].max(1)).max(), 30)  # 초록이 남지 않는다
            foot_x, foot_y = avatar.feet(a[..., 3] > 128)
            self.assertLess(abs(foot_x / avatar.WIDE - 0.5), 0.02)
            self.assertLess(abs((foot_y + 1 - avatar.FOOT) / avatar.TALL), 0.02)
            self.assertGreater(same, 0.9)

    def test_key_color_is_not_in_the_character(self):
        self.assertTrue(avatar.pick_key(Image.new("RGBA", (20, 20), "#20c030")).startswith("자홍"))
        self.assertTrue(avatar.pick_key(Image.new("RGBA", (20, 20), "#c030c0")).startswith("초록"))


class Motions(unittest.TestCase):
    def test_ten_situations_have_two_or_more(self):
        count = Counter(m["when"] for m in motion.builtin())
        self.assertEqual(set(motion.WHEN), set(count))
        self.assertGreaterEqual(min(count.values()), 2)
        self.assertEqual(10, len(motion.WHEN))

    def test_only_known_fields_and_ranges(self):
        self.assertEqual("two-hands", motion.read(MOTION)["id"])
        flat, solid = MOTION["flat"][0], MOTION["solid"][0]
        for bad in ({**MOTION, "code": "alert(1)"}, {**MOTION, "when": "춤"}, {**MOTION, "id": "../x"}, {**MOTION, "flat": []}, {**MOTION, "flat": [flat] * 9}, {**MOTION, "flat": [{**flat, "pose": "fly"}]},
                    {**MOTION, "flat": [{**flat, "x": 0.5}]}, {**MOTION, "flat": [{**flat, "tilt": "5"}]}, {**MOTION, "flat": [{**flat, "size": float("nan")}]}, {**MOTION, "solid": [{**solid, "arms": 40}]},
                    {**MOTION, "id": "thanks"}, {**MOTION, "solid": [{**solid, "s": 4}] * 3}, {**MOTION, "solid": [{k: v for k, v in solid.items() if k != "nod"}]}, {**MOTION, "solid": [{**solid, "elbow": 1}]}, [], None):
            with self.assertRaises(motion.Wrong):
                motion.read(bad)

    def test_show_picks_by_situation_and_never_twice_in_a_row(self):
        async def go():
            show, _ = await make(minutes=10)
            show.start()
            for i in range(9):
                await asyncio.sleep(50)
                show.buy(f"손님{i}", "p1", 3)
                show.chat(f"질문{i}", "우주에서도 쓸 수 있나요?")
            await show.runner
            return show
        show = run(go())
        rows = show.timeline
        self.assertGreater(len(rows), 60)
        self.assertFalse([a["motion"] for a, b in zip(rows, rows[1:], strict=False) if a["motion"] == b["motion"]])
        want = {"open": {"greet"}, "thanks": {"thanks"}, "stock": {"low", "thanks"}, "nudge": {"quiet"}, "close": {"close"}, "answer": {"unknown", "low", "intro", "price"}, "script": {"intro", "price"}}
        for r in rows:
            self.assertIn(r["when"], want.get(r["kind"], set(motion.WHEN)), r["kind"])
        self.assertGreaterEqual(len({r["motion"] for r in rows if r["kind"] == "thanks"}), 2)

    def test_model_picks_from_the_list(self):
        pick = motion.Picker([*motion.builtin(), motion.read(MOTION)], 1)
        self.assertEqual("two-hands", pick.pick("two-hands", "joke")["id"])
        self.assertEqual("intro", pick.pick("two-hands", "joke")["when"])  # 바로 이어서 고르면 같은 상황의 다른 것
        self.assertEqual("joke", pick.pick("없는 것", "joke")["when"])


class Studio(unittest.TestCase):
    """준비 화면이 부르는 주소."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.enterContext(mock.patch.object(files, "DATA", Path(self.dir.name)))
        self.codex = FakeCodex()
        self.astra = Astra(CONFIG, book=None, call=self.codex)
        self.web = self.enterContext(TestClient(create(fake_brain, FakeVoice(), KEY["X-Host-Key"], usage=None, astra=self.astra)))

    def ask(self, method, path, code=200, **more):
        r = self.web.request(method, f"/api/host/{path}", headers=KEY, **more)
        self.assertEqual(code, r.status_code, r.text)
        return r.json()

    def saved(self):
        url = self.ask("POST", "files/character", content=png(person()))["url"]
        got = self.ask("POST", "avatars", json={"image": url})
        return got["key"], got["image"]

    def poses(self, key, names, tries=300):
        self.ask("POST", f"avatars/{key}/poses", json={"names": names})
        for _ in range(tries):
            one = next(a for a in self.ask("GET", "avatars")["saved"] if a["key"] == key)
            if "만드는 중" not in one["work"].values():
                return one
            time.sleep(0.05)
        self.fail("끝나지 않음")

    def test_nine_poses_three_at_a_time_and_kept(self):
        key, image = self.saved()
        one = self.poses(key, list(avatar.POSES))
        self.assertEqual(set(avatar.POSES), set(one["poses"]))
        self.assertEqual(3, self.codex.most)
        self.assertEqual(9, self.astra.used)
        self.assertEqual(["base.png"], self.codex.asked[0])  # 필요한 그림만 넘긴다
        for p in one["poses"].values():
            self.assertLess(abs(p["foot"][0] - 0.5), 0.02)
            self.assertAlmostEqual(0.9844, p["foot"][1], delta=0.02)
            self.assertEqual((0.5, 0.3125), (p["mouth"]["x"], p["mouth"]["y"]))  # 보낸 윗부분(640/1024)의 가운데
            self.assertEqual("image/webp", self.web.get(p["url"]).headers["content-type"])
        # 방송을 지워도 남고, 같은 그림을 넣으면 저장한 것을 쓴다
        self.ask("POST", "new")
        self.assertEqual(image, self.ask("POST", "files/character", content=png(person()))["url"])
        self.assertEqual(9, self.astra.used)
        # 뺀 자세는 화면에 넘기지 않는다
        self.ask("PUT", f"avatars/{key}/poses/bow", json={"on": False})
        self.ask("PUT", "setup", json={**SETUP, "character": {"image": image, "mouth": {"x": 0.5, "y": 0.2, "size": 0.1}, "kind": "3d"}})
        with self.web.websocket_connect("/ws") as ws:
            seen = ws.receive_json()["character"]
        self.assertEqual({*avatar.POSES, "base"} - {"bow"}, set(seen["poses"]))
        self.assertEqual("2d", seen["kind"])  # 3D 파일이 없으면 2D다
        # 하나만 다시 만든다
        again = self.poses(key, ["bow"])
        self.assertTrue(again["poses"]["bow"]["on"])
        self.assertEqual(10, self.astra.used)
        self.ask("DELETE", f"avatars/{key}")
        self.assertEqual([], self.ask("GET", "avatars")["saved"])
        self.assertEqual("/art/salgu.webp", self.ask("GET", "show")["setup"]["character"]["image"])

    def test_show_goes_on_when_logged_out(self):
        key, image = self.saved()
        self.poses(key, ["idle"])
        self.codex.logged_in = False
        self.assertFalse(self.ask("GET", "avatars")["login"])
        self.assertEqual("로그인 필요", self.ask("POST", f"avatars/{key}/poses", 409, json={"names": ["bow"]})["detail"])
        self.assertEqual("로그인 필요", self.ask("POST", "motions", 409, json={"wish": "손 흔들기"})["detail"])
        self.ask("PUT", "setup", json={**SETUP, "character": {"image": image, "mouth": None, "kind": "2d"}})
        self.ask("POST", "approve", json={"digest": self.ask("POST", "script")["digest"]})
        self.assertEqual("live", self.ask("POST", "start")["state"])
        with self.web.websocket_connect("/ws") as ws:
            m = ws.receive_json()
            while m["t"] != "say":
                m = ws.receive_json()
        self.assertTrue(m["moves"]["flat"] and m["moves"]["solid"])
        self.ask("POST", f"avatars/{key}/poses", 409, json={"names": ["bow"]})  # 방송 중에는 그리지 않는다

    def test_no_drawing_during_the_show(self):
        key, _ = self.saved()
        self.ask("PUT", "setup", json=SETUP)
        self.ask("POST", "approve", json={"digest": self.ask("POST", "script")["digest"]})
        self.ask("POST", f"avatars/{key}/poses", json={"names": ["idle"]})
        self.ask("POST", "start", 409)
        self.poses(key, ["idle"])
        self.ask("POST", "start")

    def test_empty_picture_is_refused_before_drawing(self):
        url = self.ask("POST", "files/character", content=png(Image.new("RGBA", (40, 40))))["url"]
        for _ in range(2):
            self.ask("POST", "avatars", 422, json={"image": url})
        self.assertEqual([], self.ask("GET", "avatars")["saved"])

    def test_mouth_set_by_hand_stays_and_a_broken_record_is_survived(self):
        key, image = self.saved()
        self.poses(key, ["idle"])
        mouth = {"x": 0.11, "y": 0.22, "size": 0.03, "tilt": 0}
        self.ask("PUT", f"avatars/{key}/poses/idle", json={"mouth": mouth})
        avatars = self.web.app.state.avatars
        asyncio.run(avatars.find_mouths(key, ["idle"]))
        self.assertEqual(mouth, avatars.info(key)["poses"]["idle"]["mouth"])
        self.assertTrue(avatars.look({"image": image, "mouth": None})["poses"]["base"]["mouth"])  # 빠진 자세를 대신할 원본에도 입이 있다
        (Path(self.dir.name) / "avatar" / key / "info.json").write_text("{}x", "utf-8")
        with self.assertLogs("ailive"):
            self.assertEqual({}, avatars.look({"image": image, "mouth": None})["poses"])

    def test_failed_pose_keeps_the_others_and_the_limit_holds(self):
        key, _ = self.saved()
        self.astra.most = 2
        one = self.poses(key, ["idle", "greet", "bow"])
        self.assertEqual(2, len(one["poses"]))
        self.assertIn("한도", next(iter(one["work"].values())))
        self.assertEqual(2, self.astra.used)

    def test_new_motion_from_words(self):
        got = self.ask("POST", "motions", json={"wish": "신상품을 두 손으로 소개"})
        self.assertEqual("two-hands", got["made"])
        self.assertEqual(["two-hands"], [m["id"] for m in motion.own(files.DATA)])
        self.assertIn("two-hands", [m["id"] for m in self.web.app.state.show.motions])
        self.ask("POST", "motions", 409, json={"wish": "또 같은 것"})  # 번호가 겹친다
        self.codex.motion = {**MOTION, "id": "wild", "solid": [{**MOTION["solid"][0], "turn": 180}]}
        self.ask("POST", "motions", 409, json={"wish": "빙글빙글"})
        self.ask("DELETE", "motions/two-hands")
        self.assertEqual([], motion.own(files.DATA))

    def test_3d_body(self):
        key, image = self.saved()
        self.ask("PUT", f"avatars/{key}/body", 415, content=b"glTF")
        self.ask("PUT", f"avatars/{key}/body", content=glb())
        got = self.ask("PUT", f"avatars/{key}/face", content=png(person()))["saved"][0]["body"]
        self.assertEqual(0.5, got["face"]["mouth"]["x"])
        self.ask("PUT", "setup", json={**SETUP, "character": {"image": image, "mouth": None, "kind": "3d"}})
        with self.web.websocket_connect("/ws") as ws:
            seen = ws.receive_json()["character"]
        self.assertEqual("3d", seen["kind"])
        self.assertEqual("model/gltf-binary", self.web.get(seen["body"]["url"]).headers["content-type"])

    def test_only_the_host_and_only_known_files(self):
        key, _ = self.saved()
        for method, path in (("GET", "avatars"), ("POST", "avatars"), ("POST", f"avatars/{key}/poses"), ("PUT", f"avatars/{key}/body"), ("DELETE", f"avatars/{key}"), ("POST", "login"), ("POST", "motions"), ("DELETE", "motions/x")):
            self.assertEqual(403, self.web.request(method, f"/api/host/{path}", json={}).status_code, path)
        for path in (f"/avatar/{key}/info.json", "/avatar/..%2F..%2Fx/base.webp", f"/avatar/{key}/..%2Finfo.json", "/avatar/0000000000000000/base.webp"):
            self.assertEqual(404, self.web.get(path).status_code, path)
        self.ask("POST", "avatars", 422, json={"image": "/etc/passwd"})
        self.ask("POST", "avatars/0000000000000000/poses", 404, json={"names": ["idle"]})


class Calls(unittest.TestCase):
    def test_timeout_and_missing_file_are_reported(self):
        async def slow(args, folder, timeout):
            raise TimeoutError

        async def nothing(args, folder, timeout):
            return 0
        for call, why in ((slow, "제시간"), (nothing, "만들지 못했습니다")):
            astra = Astra(CONFIG, book=None, call=call)
            with self.assertRaisesRegex(AstraDown, why):
                asyncio.run(astra.draw("idle", b"x", "그려라"))
            self.assertEqual(1, astra.used)  # 실패한 장도 센다
