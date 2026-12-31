"""움직이는 진행자: 자세 만들기, 배경과 발 위치, 모션 데이터, 고장(LC-99, LC-100). Astra는 가짜다."""
import asyncio
import io
import json
import re
import tempfile
import time
import unittest
from itertools import groupby
from pathlib import Path
from unittest import mock

import numpy as np
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from ailive import avatar, cutout, files, motion, persona
from ailive.app import CONFIG, create
from ailive.astra import Astra, AstraDown
from ailive.fake import FakeVoice, fake_brain
from ailive.show import FIT
from ailive.speech import Say

from .fast import make, run
from .test_app import KEY, THREE, glb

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
        self.many = [{**MOTION, "id": f"own-{w}", "when": w} for w in motion.OWN]
        self.voice = {"voice": "M5", "why": "차분한 인상이다."}
        self.blind = False  # 입의 자리를 찾지 못한다
        self.models = set()  # (샌드박스, 부른 모델)

    async def __call__(self, args, folder, timeout):
        if args[0] == "login":
            return 0 if self.logged_in else 1
        assert args[-2] == "--"
        self.models.add((args[args.index("-s") + 1], args[args.index("-m") + 1]))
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
            if self.blind and "pictures" in shape:
                return 1
            pictures = {"pictures": [{"name": n, **spot} for n in self.asked[-1] if n.endswith(".png")]}
            motions = {"motions": self.many if "face.png" in self.asked[-1] else [self.motion]}
            answer = self.voice if "voice" in shape else pictures if "pictures" in shape else motions if "motions" in shape else dict.fromkeys(("mouth", "left", "right"), spot)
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
        self.assertTrue(avatar.pick_key(Image.new("RGBA", (20, 20), "#7fe0b0")).startswith("자홍"))  # 옅은 초록도 바랜다
        self.assertTrue(avatar.pick_key(Image.new("RGBA", (20, 20), "#20c030")).startswith("자홍"))
        self.assertTrue(avatar.pick_key(Image.new("RGBA", (20, 20), "#c030c0")).startswith("초록"))


class Motions(unittest.TestCase):
    def test_every_situation_has_three_that_look_different(self):
        flows = {}
        for m in motion.builtin():
            flows.setdefault(m["when"], []).append(tuple(k for k, _ in groupby(s["pose"] for s in m["flat"])))
        self.assertEqual(set(motion.WHEN), set(flows))
        for when, all_ in flows.items():
            self.assertGreaterEqual(len(set(all_)), 3, when)  # 자세의 순서가 다르다. 자리와 기울기만 다른 것은 세지 않는다
            self.assertEqual(len(set(all_)), len(all_), when)
        self.assertEqual(10, len(motion.OWN))

    def test_every_extra_pose_has_a_stand_in_and_is_used(self):
        """화면의 CLOSE와 여기의 MORE가 어긋나면 자세가 기본으로 떨어진다."""
        line = re.search(r"const CLOSE = \{(.+?)\};", (Path(avatar.__file__).parent / "web/core/stage.mjs").read_text("utf-8"))[1]
        close = dict(re.findall(r"(\w+): '(\w+)'", line))
        self.assertEqual(set(avatar.MORE), set(close))
        self.assertLessEqual(set(close.values()), set(avatar.POSES))
        self.assertLessEqual(set(avatar.MORE), {s["pose"] for m in motion.builtin() for s in m["flat"]})
        for m in motion.builtin():  # 9장뿐인 캐릭터에서도 상황마다 서로 다르게 보인다
            twins = [x["id"] for x in motion.builtin() if x["when"] == m["when"] and self.flow(x, close) == self.flow(m, close)]
            self.assertEqual([m["id"]], twins)
        self.assertEqual(set(avatar.POSES), set(motion.SCHEMA["properties"]["motions"]["items"]["properties"]["flat"]["items"]["properties"]["pose"]["enum"]))  # 캐릭터의 모션은 9장으로만 만들게 한다

    def flow(self, m, close):
        return [k for k, _ in groupby(close.get(s["pose"], s["pose"]) for s in m["flat"])]

    def test_situation_comes_from_the_words_when_model_does_not_choose(self):
        show, _ = run(make())
        when = lambda kind, text, heard="", wish=None, **more: show.moves.pick(wish, *show._when(Say(kind, text, motion=wish, heard=heard, **more)))["when"]  # noqa: E731
        show.moves = motion.Picker(motion.builtin(), 1)
        for want, got in (("pricey", when("chat", "그 마음 알아요.", "너무 비싸요")), ("praise", when("chat", "고마워요.", "진행 너무 잘하시네요")), ("laugh", when("chat", "그러게요.", "ㅋㅋㅋㅋ")),
                          ("comfort", when("chat", "고생하셨어요.", "오늘 회사에서 힘들었어요")),
                          ("chat", when("chat", "그렇군요.", "점심 먹었어요")), ("answer", when("answer", "네, 그렇게 쓰시면 돼요.")), ("detail", when("answer", "높이는 24cm예요.")), ("price", when("script", "가격은 32,000원이에요.")),
                          ("ask", when("script", "여러분은 어떤 색이 좋으세요?")), ("choose", when("script", "천천히 골라 보세요.")),
                          ("next", when("script", "다음 상품이에요.", hop="p2")), ("intro", when("script", "오늘의 주인공이에요.")),
                          ("back", when("return", "하던 이야기 이어 갈게요.")), ("notice", when("tap", "세 분이 눌러 보셨어요.")), ("welcome", when("welcome", "어서 오세요.")),
                          ("detail", when("script", "무게는 300g이에요.", wish="thanks")),  # 소개하면서 감사 인사를 하지 않는다
                          ("scene", when("script", "무게는 300g이에요.", wish="scene")), ("intro", when("script", "좋네요.", wish="없는 것"))):
            self.assertEqual(want, got)

    def test_saved_motions_do_not_hide_the_new_ones(self):
        mine = [motion.read({**MOTION, "id": f"own-{w}", "when": w}) for w in motion.OWN]
        pick = motion.Picker([*motion.builtin(), *mine], 1, often=("intro-reveal", "own-intro", "price-point"))
        for when in motion.WHEN:
            self.assertLessEqual({m["id"] for m in motion.builtin() if m["when"] == when}, {pick.pick(None, when)["id"] for _ in range(12)})

    def test_prompt_stays_short(self):
        card, own = next(iter(persona.cards().values())), motion.read(MOTION)
        text = persona.system(card, {}, [own])
        self.assertTrue(all(f"{w}(" in text for w in [*motion.WHEN, "two-hands"]))
        self.assertLess(len(text) - len(persona.system({**card}, {}, [])), 40)
        self.assertNotIn("greet-bounce", text)  # 기본 모션이 늘어도 길어지지 않는다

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
        want = {"open": {"greet"}, "thanks": {"thanks"}, "stock": {"low", "soldout"}, "nudge": {"quiet", "ask"}, "close": {"close"}, "answer": {"unknown", "low", "soldout"}, "script": {*FIT["script"], "next"}}
        for r in rows:
            self.assertIn(r["when"], want.get(r["kind"], set(motion.WHEN)), r["kind"])
        self.assertGreaterEqual(len({r["motion"] for r in rows if r["kind"] == "thanks"}), 2)
        self.assertGreaterEqual(len({r["when"] for r in rows if r["kind"] == "script"}), 3)

    def test_model_picks_from_the_list(self):
        pick = motion.Picker([*motion.builtin(), motion.read(MOTION)], 1)
        self.assertEqual("two-hands", pick.pick("two-hands", "joke")["id"])
        self.assertEqual("intro", pick.pick("two-hands", "joke")["when"])  # 바로 이어서 고르면 같은 상황의 다른 것
        self.assertEqual("joke", pick.pick("없는 것", "joke")["when"])

    def test_favourite_motions_come_first_and_twice_as_often(self):
        for seed in range(20):
            pick = motion.Picker(motion.builtin(), seed, ["price-point"])
            got = [(pick.pick("price", "price")["id"], pick.pick("joke", "joke"))[0] for _ in range(40)]
            self.assertEqual("price-point", got[0])
            self.assertAlmostEqual(20, got.count("price-point"), delta=2)  # 가격 모션 3개에서 2 : 1 : 1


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
        self.assertEqual({("workspace-write", "gpt-6.2-sol"), ("read-only", "gpt-6.3-astra")}, self.codex.models)  # 그림만 다른 모델이 그린다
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
        self.ask("PUT", "setup", json={**THREE, "character": {"image": image, "mouth": {"x": 0.5, "y": 0.2, "size": 0.1}, "kind": "3d"}})
        with self.web.websocket_connect("/ws") as ws:
            seen = ws.receive_json()["character"]
        self.assertEqual({*avatar.POSES, "base"} - {"bow"}, set(seen["poses"]))
        self.assertEqual("2d", seen["kind"])  # 3D 파일이 없으면 2D다
        # 더 있으면 좋은 자세는 부탁할 때만 만든다
        now = self.ask("GET", "avatars")
        self.assertEqual((set(avatar.POSES), set(avatar.MORE)), (set(now["names"]), set(now["more"])))
        self.assertIn("open", self.poses(key, ["open"])["poses"])
        self.assertEqual(10, self.astra.used)
        # 하나만 다시 만든다
        again = self.poses(key, ["bow"])
        self.assertTrue(again["poses"]["bow"]["on"])
        self.assertEqual(11, self.astra.used)
        self.ask("DELETE", f"avatars/{key}")
        self.assertEqual([], self.ask("GET", "avatars")["saved"])
        self.assertIsNone(self.ask("GET", "show")["setup"]["character"]["image"])  # 기본 캐릭터가 없다

    def test_show_goes_on_when_logged_out(self):
        key, image = self.saved()
        self.poses(key, ["idle"])
        self.codex.logged_in = False
        self.assertFalse(self.ask("GET", "avatars")["login"])
        self.assertEqual("로그인 필요", self.ask("POST", f"avatars/{key}/poses", 409, json={"names": ["bow"]})["detail"])
        self.assertEqual("로그인 필요", self.ask("POST", "motions", 409, json={"wish": "손 흔들기"})["detail"])
        self.ask("PUT", "setup", json={**THREE, "character": {"image": image, "mouth": None, "kind": "2d"}})
        self.ask("POST", "approve", json={"digest": self.ask("POST", "script")["digest"]})
        self.assertEqual("live", self.ask("POST", "start")["state"])
        with self.web.websocket_connect("/ws") as ws:
            m = ws.receive_json()
            while m["t"] != "say":
                m = ws.receive_json()
        self.assertTrue(m["moves"]["flat"] and m["moves"]["solid"])
        self.ask("POST", f"avatars/{key}/poses", 409, json={"names": ["bow"]})  # 방송 중에는 그리지 않는다

    def test_voice_that_fits_the_character(self):
        key, image = self.saved()
        show = self.web.app.state.show
        self.ask("PUT", "setup", json={**THREE, "character": {"image": image, "mouth": None}})
        self.assertEqual("F1", show.voice_name)  # 아직 고르지 않았으면 카드의 목소리
        self.codex.logged_in = False
        self.ask("POST", f"avatars/{key}/poses", 409, json={"names": ["voice"]})
        self.codex.logged_in = True
        for wrong in ({"voice": "F9", "why": ""}, {"voice": "M1"}, []):
            self.codex.voice = wrong
            self.assertIn("목소리", self.poses(key, ["voice"])["work"]["voice"])
            self.assertEqual("F1", show.voice_name)
        self.codex.voice = {"voice": "M5", "why": "차분한 인상이다."}
        self.assertEqual({"name": "M5", "why": "차분한 인상이다.", "by": "astra"}, self.poses(key, ["voice"])["voice"])
        self.assertEqual(["face.png", "schema.json"], self.codex.asked[-1])
        self.assertEqual("M5", show.voice_name)
        self.assertIsNone(show.look(show.setup["character"])["style"])  # 성격이 없거나 틀려도 목소리는 쓴다
        ids = [m["id"] for m in motion.builtin()]
        style = {"speed": 1.3, "size": 1.2, "rest": 0.7, "often": ids[:3]}
        self.codex.voice["style"] = {**style, "speed": 9}
        self.assertIsNone(self.poses(key, ["voice"])["style"])
        self.codex.voice["style"] = style
        self.assertEqual({**style, "by": "astra"}, self.poses(key, ["voice"])["style"])
        for wrong in ({}, {**style, "size": 0}, {**style, "often": ["none"]}, {**style, "often": ids[:motion.OFTEN + 1]}, {**style, "rest": True}):
            self.ask("PUT", f"avatars/{key}/style", 422, json=wrong)
        self.ask("PUT", f"avatars/{key}/style", json={**style, "size": 0.8, "often": [ids[5]]})
        self.assertEqual((0.8, [ids[5]], "host"), tuple(show.look(show.setup["character"])["style"][k] for k in ("size", "often", "by")))
        self.codex.voice = {"voice": "모름", "why": "복숭아 모양이다."}
        self.poses(key, ["voice"])
        self.ask("POST", "approve", json={"digest": self.ask("POST", "script")["digest"]})
        self.assertIn("목소리", self.ask("POST", "start", 409)["detail"])  # 알기 어려우면 진행자가 고른다
        self.ask("PUT", f"avatars/{key}/voice", 422, json={"name": "F9"})
        self.ask("PUT", f"avatars/{key}/voice", json={"name": "F3"})
        heard = []

        async def speak(text, name, speed):
            heard.append(name)
            return None, 500, "0" * 10
        with mock.patch.object(show.voice, "speak", speak):
            self.ask("POST", "start")
            with self.web.websocket_connect("/ws") as ws:
                while (m := ws.receive_json())["t"] != "say":
                    pass
        self.assertEqual({ids[5]}, show.moves.often)
        self.assertEqual(({"F3"}, "F"), (set(heard), m["sex"]))
        self.assertEqual(0, self.astra.used)  # 그림은 만들지 않았다

    def test_everything_for_a_new_character(self):
        """배경이 있는 그림: 기본 자세부터 배경 없이 그려 나머지의 원본으로 쓴다."""
        flat = Image.new("RGB", (560, 1120), "white")
        flat.paste(person(), mask=person().getchannel("A"))
        url = self.ask("POST", "files/character", content=png(flat))["url"]
        self.ask("POST", "avatars", 422, json={"image": url, "source": "../x"})
        got = self.ask("POST", "avatars", json={"image": url, "source": "a" * 64})
        key, image = got["key"], got["image"]
        self.codex.many = self.codex.many[:9]
        one = self.poses(key, [*avatar.POSES, "motions", "voice"])
        self.assertEqual((set(avatar.POSES), 9, "a" * 64, "M5"), (set(one["poses"]), self.astra.used, one["source"], one["voice"]["name"]))
        self.assertIn("상황마다", one["work"]["motions"])  # 모자라면 받지 않고 기본 모션으로 방송한다
        self.assertEqual([], one["motions"])
        with Image.open(Path(self.dir.name) / "avatar" / key / "stand.webp") as im:
            self.assertEqual((avatar.WIDE, avatar.TALL), im.size)
            self.assertEqual(0, im.convert("RGBA").getpixel((5, 5))[3])
        for p in one["poses"].values():
            self.assertAlmostEqual(0.9844, p["foot"][1], delta=0.02)
            self.assertGreater(p["same"], 0.9)
        self.codex.many = [{**MOTION, "id": f"own-{w}", "when": w} for w in motion.OWN]
        self.assertEqual(set(motion.OWN), {m["when"] for m in self.poses(key, ["motions"])["motions"]})
        self.assertEqual(9, self.astra.used)  # 모션은 그림의 수에 세지 않는다
        show = self.web.app.state.show
        self.ask("PUT", "setup", json={**THREE, "character": {"image": image, "mouth": None}})
        self.ask("POST", "approve", json={"digest": self.ask("POST", "script")["digest"]})
        self.ask("POST", "start")
        self.assertNotIn("own-greet", show.system)  # AI는 상황만 고르고, 기본 모션과 섞어 고르는 것은 코드다
        self.assertIn("own-greet", show.moves.all)

    def test_wrongly_cut_character_goes_back_to_the_original(self):
        """배경을 지운 그림과 원본을 짝으로 두고, 고른 쪽을 방송과 다시 넣을 때 쓴다(R1-1)."""
        flat = Image.new("RGB", (560, 1120), "white")
        flat.paste(person(), mask=person().getchannel("A"))
        whole = self.ask("POST", "files/character", content=png(flat))["url"]
        middle = lambda rgb: np.pad(np.ones((512, 512)), 256)  # noqa: E731 - 가운데만 남기는 가짜 모델
        real = cutout.cutout
        with mock.patch.object(cutout, "cutout", lambda im: real(im, middle)):
            cut = self.ask("POST", "cutout", json={"url": whole})["url"]
        clear = self.ask("POST", "avatars", json={"image": cut, "source": "a" * 64})
        self.assertEqual((clear, clear), (self.ask("POST", "avatars", json={"image": cut, "source": "a" * 64}), self.ask("POST", "avatars", json={"image": clear["image"]})))
        saved = lambda: {a["key"]: a for a in self.ask("GET", "avatars")["saved"]}  # noqa: E731
        other = saved()[clear["key"]]["pair"]["key"]
        self.assertEqual([(True, False), (False, True)], [(saved()[k]["pair"]["clear"], saved()[k]["off"]) for k in (clear["key"], other)])
        self.ask("PUT", f"avatars/{clear['key']}/voice", json={"name": "F3"})
        self.ask("PUT", f"avatars/{clear['key']}/style", json={"speed": 1.2, "size": 0.7, "rest": 1.4, "often": []})
        self.ask("PUT", f"avatars/{other}/pick")
        self.assertEqual([True, False], [saved()[k]["off"] for k in (clear["key"], other)])
        self.assertEqual(("F3", 1.2), (saved()[other]["voice"]["name"], saved()[other]["style"]["speed"]))  # 고른 목소리와 움직임의 성격은 따라온다
        self.assertEqual(f"/avatar/{other}/base.webp", self.ask("GET", "show")["first"])  # 기본 캐릭터도 고른 쪽이다
        image = f"/avatar/{other}/base.webp"
        self.assertEqual(png(flat), self.web.get(image).content)  # 원본 그대로다
        self.assertEqual([image, image], [self.ask("POST", "files/character", content=png(flat))["url"], self.ask("POST", "avatars", json={"image": cut})["image"]])  # 다시 넣어도 고른 쪽이다
        self.ask("PUT", "setup", json={**THREE, "character": {"image": image, "mouth": None}})
        with self.web.websocket_connect("/ws") as ws:
            self.assertEqual(image, ws.receive_json()["character"]["image"])  # 방송 화면에도 원본이 나온다
        self.ask("PUT", f"avatars/{other}/voice", json={"name": "M1"})
        self.ask("PUT", f"avatars/{clear['key']}/pick")
        self.ask("PUT", f"avatars/{clear['key']}/pick")  # 두 번 눌러도 같다
        self.assertEqual((False, "M1"), (saved()[clear["key"]]["off"], saved()[clear["key"]]["voice"]["name"]))
        work = self.web.app.state.avatars.work
        work[clear["key"]] = {"voice": "만드는 중"}
        for method, path in (("PUT", f"avatars/{other}/pick"), ("DELETE", f"avatars/{other}")):  # 만드는 동안에는 바꾸지도 지우지도 않는다
            self.ask(method, path, 409)
        work.clear()
        self.assertEqual(403, self.web.put(f"/api/host/avatars/{other}/pick").status_code)
        self.ask("DELETE", f"avatars/{clear['key']}")
        self.assertEqual({}, saved())  # 짝도 함께 지운다
        self.assertEqual(None, self.ask("GET", "show")["setup"]["character"]["image"])

    def test_another_3d_is_not_the_file_brought_before(self):
        """가 파일로 만든 캐릭터에 나 파일을 더하면, 가 파일을 다시 넣었을 때 나의 3D를 '만들어 둔 것'으로 내놓지 않는다."""
        key, _ = self.saved()
        has = lambda got: "a" * 64 in json.dumps(got["saved"])  # noqa: E731
        self.assertTrue(has(self.ask("PUT", f"avatars/{key}/body?source={'a' * 64}", content=glb())))
        self.assertFalse(has(self.ask("PUT", f"avatars/{key}/body", content=glb())))
        self.ask("PUT", f"avatars/{key}/body?source=../x", 422, content=glb())

    def test_others_wait_when_the_first_pose_fails(self):
        url = self.ask("POST", "files/character", content=png(Image.new("RGB", (400, 800), "white")))["url"]
        key = self.ask("POST", "avatars", json={"image": url})["key"]
        self.astra.most = 0
        self.assertEqual({"idle", "bow"}, set(self.poses(key, ["idle", "bow"])["work"]))
        self.assertIn("기본 자세", self.poses(key, ["bow"])["work"]["bow"])

    def test_no_drawing_during_the_show(self):
        key, _ = self.saved()
        self.ask("PUT", "setup", json=THREE)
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

    def test_missing_mouth_is_told_and_the_picture_is_kept(self):
        key, _ = self.saved()
        self.codex.blind = True
        with self.assertLogs("ailive"):
            one = self.poses(key, ["idle"])
        self.assertIn("입을 눌러", one["work"]["idle"])
        self.assertIsNone(one["poses"]["idle"]["mouth"])
        self.ask("PUT", f"avatars/{key}/poses/idle", json={"mouth": {"x": 0.1, "y": 0.2, "size": 0.03, "tilt": 0}})
        self.assertEqual({}, next(a for a in self.ask("GET", "avatars")["saved"] if a["key"] == key)["work"])

    def test_record_that_cannot_be_read_now_is_not_emptied(self):
        key, _ = self.saved()
        self.poses(key, ["idle"])
        avatars = self.web.app.state.avatars
        with mock.patch.object(Path, "read_text", side_effect=PermissionError), self.assertRaises(PermissionError):
            avatars.set_voice(key, "F3")
        self.assertIn("idle", avatars.info(key)["poses"])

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
        self.ask("PUT", "setup", json={**THREE, "character": {"image": image, "mouth": None, "kind": "3d"}})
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
    def test_pictures_are_counted_by_the_day(self):
        with tempfile.TemporaryDirectory() as d:
            book = Path(d) / "images.jsonl"
            book.write_text('{"at": "2020-01-01T10:00:00", "what": "idle"}\n' * 60, "utf-8")
            astra = Astra(CONFIG, book=book, call=FakeCodex())
            self.assertEqual((0, 60), (astra.used, astra.most))
            asyncio.run(astra.draw("idle", b"x", "그려라"))
            self.assertEqual(1, astra.used)

    def test_usage_limit_is_told(self):
        async def full(args, folder, timeout):
            if folder:
                (folder / "log.txt").write_text("ERROR: You've hit your usage limit. try again at 9:15 PM.", "utf-8")
            return 1 if folder else 0
        with self.assertRaisesRegex(AstraDown, "사용량 한도"):
            asyncio.run(Astra(CONFIG, book=None, call=full).write("답하라", {}))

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
