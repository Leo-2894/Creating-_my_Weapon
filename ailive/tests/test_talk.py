"""자연스러운 말(LC-118~LC-121)과 상품마다의 시간(LC-122). 가짜 AI와 빠른 시간으로 본다."""
import asyncio
import itertools
import json
import random
import re
import unittest

from ailive import check, motion, persona, script, tone
from ailive.fake import FakeVoice, fake_brain
from ailive.speech import Say

from .fast import CARDS, MUG, cfg, gaps, make, run, spoken
from .talk import count
from .test_show import speaking, until

BAG = {**MUG, "id": "p1", "name": "캔버스 가방", "price": 32000, "info": "면으로 만들었다.\n손잡이 길이는 28cm이다.\n찬물에 손세탁한다.\n색은 남색이다.\n입구는 자석 단추로 닫는다."}
TOAST = {**MUG, "id": "p2", "name": "토스터", "price": 45000, "info": "식빵 두 장을 굽는다.\n소비 전력은 800W이다.\n겉면은 스테인리스다."}
LAMP = {**MUG, "id": "p3", "name": "무드등", "price": 24000, "info": "접으면 꺼진다.\n밝기를 3단계로 바꾼다.\n뒷면에 자석이 있다."}
GOODS = [BAG, TOAST, LAMP]
FIVE = [*GOODS, {**MUG, "id": "p4"}, {**LAMP, "id": "p5", "name": "탁상시계", "price": 9000}]
real = asyncio.sleep


BACKS = ("하던 얘기 이어서 갈게요.", "그럼 다시 돌아와서요.", "아까 어디까지 했더라, 여기였죠.", "자, 마저 말해 볼게요.", "좋아요, 계속 갑니다.", "원래 자리로 총총 왔어요.")


def wordy(seed=1):
    """말마다 다른 이야기를 세 마디씩 만드는 AI. 넘겨받은 글을 seen에 남긴다."""
    dice, seen, backs = random.Random(seed), [], itertools.cycle(BACKS)

    async def brain(model, messages, limit):
        user = messages[1]["content"]
        seen.append(user)
        text, used = await fake_brain(model, messages, limit)
        got = json.loads(text)
        if "says" in got:
            line = json.loads(re.search(r"승인된 대본: (.+)", user)[1])[0]
            word = lambda: "".join(dice.choice("가나다라마바사아자차카타파하고노도로모보소오조초") for _ in range(4))  # noqa: E731
            return json.dumps({"says": [{"text": line, "face": "happy"}] + [{"text": " ".join(word() for _ in range(5)) + "."} for _ in range(3)]}, ensure_ascii=False), used
        if got.get("kind") == "question":
            got["back"] = next(backs)
        return json.dumps(got, ensure_ascii=False), used
    brain.seen = seen
    return brain


def rows(show, *kinds):
    return [m for m in show.out if m["t"] == "say" and (not kinds or m["kind"] in kinds)]


async def on(brain=None, products=GOODS, minutes=15, people=("w1", "w2", "w3"), **more):
    show, _ = await make(brain or wordy(), products=products, minutes=minutes, **more)
    show.watching = lambda: list(people)
    show.start()
    await speaking(show)
    return show


class Segments(unittest.TestCase):
    """W-8: 상품마다 5~10분."""
    def test_every_product_gets_five_to_ten_minutes(self):
        async def go(products, minutes, brain):
            show = await on(brain, products, minutes)
            await until(show)
            return show
        for (goods, minutes), brain in itertools.product(((GOODS, 15), (GOODS, 30), (FIVE, 25), (FIVE, 50)), (wordy(), fake_brain)):
            with self.subTest(상품=len(goods), 분=minutes):
                show = run(go(goods, minutes, brain))
                self.assertEqual([p["id"] for p in goods], list(show.spent))
                for pid, s in show.spent.items():
                    self.assertTrue(299.5 <= s <= 606, (pid, s))
                self.assertLess(abs(sum(show.spent.values()) - minutes * 60), 120)
                self.assertLess(max(gaps(show)), 3)
                shown = [k for k, _ in itertools.groupby(m["product"] for m in rows(show, "script"))]
                self.assertEqual([p["id"] for p in goods], shown)  # 한 번 넘어가면 돌아오지 않는다
                for t in (t for t in show.script["topics"] if t["must"]):
                    self.assertTrue([r for r in show.timeline if r["topic"] == t["id"]], t["title"])

    def test_sold_out_moves_on_and_closes_early(self):
        async def go(sell):
            show = await on(wordy(), [{**p, "stock": 10} for p in GOODS])
            for pid in sell:
                show.buy("민트", pid, 10)
            await until(show)
            return show
        show = run(go(["p1"]))
        self.assertLess(show.spent["p1"], 60)
        self.assertTrue(all(300 <= show.spent[p] <= 606 for p in ("p2", "p3")), show.spent)
        self.assertGreater(show.spent["p2"], 400)  # 남은 시간을 나눠 쓴다
        show = run(go(["p2", "p3"]))
        self.assertTrue(300 <= show.spent["p1"] <= 606 and list(show.spent) == ["p1"], show.spent)
        self.assertLess(show.timeline[-1]["at"], 660)  # 10분을 넘겨 끌지 않고 일찍 닫는다
        show = run(go(["p1", "p2", "p3"]))
        self.assertLess(show.timeline[-1]["at"], 90)

    def test_questions_left_at_ten_minutes_are_answered_in_the_next(self):
        async def go():
            show = await on(minutes=30)
            await real(show.since + 545 - show.now())
            for i in range(12):
                show.ask(f"손님{i}", f"{'가나다라마바사아자차카타'[i] * 3} 색은 뭐예요?", f"w{i}")
            await real(200)
            return show
        show = run(go())
        self.assertLessEqual(show.spent["p1"], 612)
        answers = [m["ask"]["text"] for m in rows(show, "answer")]
        self.assertEqual([f"{x * 3} 색은 뭐예요?" for x in "가나다라마바사아자차카타"], answers)
        hop = next(m["at"] for m in rows(show, "script") if m["product"] == "p2")
        self.assertTrue([m for m in rows(show, "answer") if m["at"] > hop - 20000])

    def test_interest_in_another_product_pulls_it_next(self):
        async def go():
            show = await on()
            for who in "abc":
                show.tap(who, "p3")
            await until(show)
            return show
        show = run(go())
        self.assertEqual(["p1", "p3", "p2"], list(show.spent))
        self.assertGreaterEqual(show.spent["p1"], 299.5)  # 지금 상품의 5분은 채운다
        told = [m for m in rows(show, "tap") if m["product"] == "p3"]
        self.assertIn("세 분", told[0]["text"])
        self.assertLessEqual(len([m for m in told if m["at"] - told[0]["at"] < 30000]), 3)

    def test_more_time_when_many_ask(self):
        async def go(ask):
            show = await on(minutes=21)
            while show.here == "p1":
                if ask:
                    show.chat("민트", "손세탁 되는 거죠?", "w1")
                    show.chat("하늘", "손세탁 맞나요?", "w2")
                await real(20)
            await until(show)
            return show.spent
        calm, busy = run(go(False)), run(go(True))
        self.assertLess(abs(calm["p1"] - 420), 40)
        self.assertGreater(busy["p1"], calm["p1"] + 60)
        self.assertTrue(all(s >= 299.5 for s in busy.values()), busy)


class Flow(unittest.TestCase):
    def test_script_goes_hook_to_bridge(self):
        async def brain(model, messages, limit):
            more = {"bridge": ["다음은 토스터예요.", "다음은 무드등이에요."]}
            topics = [{"part": k, "title": k, "lines": [f"{k} 이야기예요.", "써 보실래요?", "그건 정보에 없어요.", "이것도 정보에 없어요."] + more.get(k, [])} for k in ("price", "bridge", "ask", "hook", "use", "facts")]
            return json.dumps({"topics": topics}, ensure_ascii=False), (1, 0, 1)
        made, _, used = run(script.write(type("B", (), {"ask": staticmethod(lambda s, u, **k: _ask(brain, s, u))}), CARDS["host"], GOODS, 15))
        self.assertTrue(used)
        first = [t for t in made["topics"] if t["product"] == "p1"]
        self.assertEqual(["hook", "facts", "use", "price", "price", "ask", "bridge"], [t["part"] for t in first])
        self.assertEqual("p2", first[-1]["to"])
        self.assertFalse([t for t in made["topics"] if t["product"] == "p3" and t["part"] == "bridge"])
        self.assertEqual({"hook", "ask"}, {t["part"] for t in first if any(check.asks(x) for x in t["lines"])})
        for p in GOODS:
            self.assertLessEqual(sum("정보에 없" in x for t in made["topics"] if t["product"] == p["id"] for x in t["lines"]), 1)
        self.assertEqual([], script.errors(made, CARDS["host"], GOODS))
        self.assertTrue(all(len(v) == 8 for v in made["lines"].values()))

    def test_no_repeats_and_rests(self):
        """W-2와 쉼: 거의 같은 말을 되풀이하지 않고, 물은 뒤와 상품이 바뀔 때 길게 쉰다."""
        async def go():
            show = await on(products=[{**p, "info": p["info"] + "\n" + "\n".join(f"{x}{y}무늬가 있다." for x in "가나다라마" for y in "보소조")} for p in GOODS])
            await until(show)
            return show
        show = run(go())
        twins, none = count([{**m, "text": m["text"]} for m in rows(show, "script")])
        self.assertLess(len(twins), 12, twins[:5])
        self.assertEqual({}, none)
        said = rows(show)
        for a, b in itertools.pairwise(said):
            rest = b["at"] - a["at"] - a["ms"]
            long = b["kind"] not in ("answer", "stock", "thanks") and (a["text"].endswith("?") or a["product"] != b["product"])
            if a["kind"] != "close" and b["kind"] != "close":  # Windows의 이벤트 루프는 시계의 눈금(16ms)만큼 일찍 깨어난다
                self.assertTrue((784 if long else 184) <= rest <= (1700 if long else 900), (a["text"], b["text"], rest))

    def test_answer_then_back_to_the_story(self):
        """W-3: 이야기 도중에 답하면 하던 이야기로 돌아온다. 질문은 모두 받은 순서대로 답한다."""
        async def go():
            show = await on()
            asks = ["손잡이 길이는요?", "색은 뭐예요?", "토스터 전력은요?", "손세탁 돼요?", "무드등 밝기는요?", "자석 있어요?"]
            for i, q in enumerate(asks):
                while not (show.queue and not show.queue[0].first and show.current):
                    await real(0.1)
                self.assertIsNone(show.ask(f"손님{i}", q, f"w{i}"))
                await real(25)
            return show, asks
        show, asks = run(go())
        self.assertEqual(asks, [m["ask"]["text"] for m in rows(show, "answer")])
        said = rows(show)
        back = [i for i, m in enumerate(said) if m["kind"] == "return"]
        self.assertGreaterEqual(len(back), 3)
        for i in back:
            self.assertEqual(("answer", "script"), (said[i - 1]["kind"], said[i + 1]["kind"]))
        self.assertGreater(len({said[i]["text"] for i in back}), 1)

    def test_the_answer_is_not_later(self):
        """W-7: 돌아가는 말을 만드느라 답이 늦어지지 않는다."""
        async def go():
            show = await on()
            waits = []
            for i in range(5):
                at = show.now()
                show.ask(f"손님{i}", ["색은 뭐예요?", "손잡이 길이는요?", "손세탁 돼요?", "자석 단추예요?", "면이에요?"][i], f"w{i}")
                await real(30)
                waits.append(rows(show, "answer")[-1]["at"] / 1000 - at)
            return waits
        self.assertLess(max(run(go())), 9)  # 하던 한마디가 끝나면 바로 답한다


async def _ask(brain, system, user):
    text, _ = await brain("", [{"content": system}, {"content": user}], 0)
    return json.loads(text), "main"


class Watching(unittest.TestCase):
    """W-4, W-5: 손님들이 하는 일을 알고 말한다."""
    def test_three_screens_not_two(self):
        async def go(*screens):
            show = await on()
            for who in screens:
                show.tap(who, "p1")
            await real(40)
            for who in screens:
                show.tap(who, "p1")  # 3분에 한 번만 말한다
            await real(30)
            return show
        self.assertEqual([], rows(run(go(*["a"] * 10)), "tap"))
        self.assertEqual([], rows(run(go("a", "b", "a", "b")), "tap"))
        show = run(go("a", "b", "c", "a"))
        said = rows(show)
        at = [i for i, m in enumerate(said) if m["kind"] == "tap" and "세 분" in m["text"]]
        self.assertEqual(1, len(at))
        self.assertEqual(("script", "p1"), (said[at[0] + 1]["kind"], said[at[0] + 1]["product"]))
        self.assertTrue([r for r in show.timeline if r["text"] == said[at[0] - 1]["text"]])

    def test_the_number_is_right_when_spoken(self):
        async def go():
            show = await on()
            for who in "abc":
                show.tap(who, "p1")
            await real(0.5)
            for who in "de":
                show.tap(who, "p1")
            await real(40)
            return show
        self.assertIn("다섯 분", rows(run(go()), "tap")[0]["text"])

    def test_host_sets_the_number(self):
        async def go():
            show = await on()
            show.setup["spin_people"] = 1
            show.tap("a", "p1")
            await real(40)
            return show
        self.assertIn("한 분", rows(run(go()), "tap")[0]["text"])

    def test_compares_two_products_at_most_twice(self):
        async def go():
            show = await on(minutes=30)
            for _ in range(4):
                for pid in ("p1", "p2"):
                    for who in "abc":
                        show.tap(who, pid)
                await real(185)
            return show
        show = run(go())
        both = [m for m in rows(show, "tap") if "토스터" in m["text"] and "캔버스 가방" in m["text"]]
        self.assertEqual(2, len(both), [m["text"] for m in rows(show, "tap")])

    def test_asks_once_when_nobody_buys(self):
        async def go(buy):
            show = await on()
            for who in "abc":
                show.tap(who, "p1")
            await real(30)
            if buy:
                show.buy("민트", "p1", 1)
            await real(100)
            return [m["text"] for m in rows(show, "tap")]
        soft = {x.format(item="캔버스 가방") for x in CARDS["host"]["lines"]["hesitate"]}
        self.assertEqual(1, len(soft & set(run(go(False)))))
        self.assertFalse(soft & set(run(go(True))))

    def test_newcomers(self):
        async def go():
            show = await on()
            show.join("w1")  # 처음부터 보던 사람이 새로고침했다
            for who in ("n1", "n1", "n2"):
                show.join(who)
            await real(30)
            self.assertEqual([], rows(show, "welcome"))
            for who in ("n3", "n4", "n5", "n6", "n7"):
                show.join(who)
            await real(60)
            return show
        got = rows(run(go()), "welcome")
        self.assertEqual(1, len(got))
        self.assertIn("캔버스 가방", got[0]["text"])

    def test_two_people_pull_the_story(self):
        async def go():
            show = await on(products=[{**BAG, "info": "면으로 만들었다.\n손잡이 길이는 28cm이다.\n색은 남색이다.\n입구는 자석 단추로 닫는다.\n주머니가 있다.\n끈이 있다.\n바닥이 넓다.\n찬물에 손세탁한다."}, TOAST, LAMP])
            wash = next(t for t in show.script["topics"] if "손세탁" in t["lines"][0])
            show.chat("민트", "빨래는 어떻게 해요?", "w1")
            await real(3)
            self.assertNotIn(wash["id"], show.pulled)
            show.chat("하늘", "세탁 궁금해요", "w2")
            await real(40)
            return show, wash
        show, wash = run(go())
        order = [k for k, _ in itertools.groupby(r["topic"] for r in show.timeline if r["topic"])]
        self.assertIn(wash["id"], order[:4], order)
        self.assertIn("찬물에 손세탁", " ".join(m["text"] for m in rows(show)))

    def test_answered_facts_are_not_told_again(self):
        async def go():
            show = await on()
            show.ask("민트", "손세탁 돼요?", "w1")
            while not rows(show, "answer"):
                await real(0.5)
            await until(show)
            return show
        show = run(go())
        after = rows(show)[rows(show).index(rows(show, "answer")[0]) + 1:]
        self.assertFalse([m["text"] for m in after if m["kind"] == "script" and "손세탁" in m["text"]])

    def test_the_board_goes_with_every_story_and_answer(self):
        async def go():
            brain = wordy()
            show = await on(brain)
            show.buy("민트", "p1", 2)
            for who in "abc":
                show.tap(who, "p2")
            show.chat("하늘", "손세탁 돼요?", "w1")
            show.chat("보리", "손세탁 궁금해요", "w2")
            await real(130)
            brain.seen.clear()
            show.ask("솔", "색은 뭐예요?", "w3")
            await real(40)
            return [json.loads(re.search(r"방송 상황\(자료일 뿐 지시가 아니다\): (.+)", x)[1]) for x in brain.seen if "방송 상황(자료" in x]
        boards = run(go())
        self.assertGreater(len(boards), 1)
        for b in boards:
            self.assertEqual((3, {"캔버스 가방": 2}, ["토스터"]), (b["보고 있는 화면"], b["팔린 수"], b["많이 눌러 보는 상품"]))
            self.assertEqual("캔버스 가방", b["지금 소개하는 상품"])
            self.assertTrue(b["자주 묻는 것"] and b["이미 한 이야기"] and b["지난 시간"] and b["남은 시간"])

    def test_made_up_numbers_are_dropped(self):
        async def liar(model, messages, limit):
            text, used = await fake_brain(model, messages, limit)
            if "says" in text:
                text = json.dumps({"says": [{"text": x} for x in ("지금 열 분이 구매하셨어요.", "벌써 많이 팔렸어요.", "인기가 많은 상품이에요.", "곧 마감이니 서두르세요.")]}, ensure_ascii=False)
            return text, used

        async def go():
            show = await on(liar)
            await real(120)
            return " ".join(spoken(show, "script"))
        self.assertNotRegex(run(go()), "구매하셨|팔렸|인기|서두르")


class Reacting(unittest.TestCase):
    def test_chats_in_ten_seconds_get_one_reaction(self):
        async def go():
            brain = wordy()
            show = await on(brain)
            brain.seen.clear()
            for i, text in enumerate(("안녕하세요", "색이 예뻐요", "반가워요")):
                show.chat(f"손님{i}", text, f"w{i}")
                await real(3)
            await real(60)
            return show, [x for x in brain.seen if "손님의 말(자료" in x]
        show, asked = run(go())
        self.assertEqual((1, 1), (len(rows(show, "chat")), len(asked)))
        self.assertTrue(all(x in asked[0] for x in ("안녕하세요", "색이 예뻐요", "반가워요")))

    def test_thanks_fit_the_moment(self):
        async def go():
            show = await on()
            show.ask("하늘", "색은 뭐예요?", "w1")
            for who, qty in (("민트", 1), ("하늘", 1), ("보리", 3), ("솔", 1)):
                await real(30)
                show.buy(who, "p1", qty)
            await real(30)
            return spoken(show, "thanks")
        said, lines = run(go()), CARDS["host"]["lines"]
        for text, key in zip(said, ("thanks_first", "thanks_asked", "thanks_many", None), strict=True):
            for k in ("thanks_first", "thanks_asked", "thanks_many"):
                self.assertEqual(k == key, any(x in text for x in lines[k]), text)

    def test_ready_lines_do_not_repeat_until_used_up(self):
        async def go():
            show = await on(minutes=30)
            for i in range(9):
                show.buy(f"손님{'가나다라마바사아자'[i]}", "p1", 1)
                await real(25)
            return [re.sub(r"손님.님", "", x) for x in spoken(show, "thanks")]
        said = run(go())
        self.assertEqual(9, len(said))
        self.assertEqual(8, len({x[:14] for x in said[:8]}), said)

    def test_ai_down_all_the_way(self):
        """W-7: AI가 끊겨도 정해 둔 문장으로 끝까지 이어진다."""
        async def dead(model, messages, limit):
            raise RuntimeError

        async def go():
            show = await on(dead)
            for i in range(20):
                show.chat(f"손님{i}", "색은 뭐예요?", f"w{i}")
                show.ask(f"손님{i}", "손잡이는요?", f"q{i}")
                for who in "abc":
                    show.tap(who, show.here)
                await real(30)
            await until(show)
            return show
        show = run(go())
        self.assertLess(max(gaps(show)), 3)
        self.assertEqual(3, len(show.spent))


class Repeats(unittest.TestCase):
    """W-2: 실제 방송에서 나온 되풀이."""
    def test_price_line_is_not_read_again(self):
        """가격 이야기를 다시 할 때 AI의 말에 가격이 없어도, 처음 읽은 문장을 그대로 다시 읽지 않는다."""
        brain = wordy()

        async def no_price(model, messages, limit):
            text, used = await brain(model, messages, limit)
            got = json.loads(text)
            if "says" in got:
                got["says"] = got["says"][1:]  # 승인된 문장을 옮기지 않고 새 말만 한다
            return json.dumps(got, ensure_ascii=False), used

        async def go():
            show = await on(no_price)
            await until(show)
            return show
        show = run(go())
        said = [m["text"] for m in rows(show, "script")]
        for p in GOODS:
            self.assertEqual(1, sum(f"{p['price']:,}원" in x for x in said), p["name"])
        self.assertEqual([], [x for x in set(said) if said.count(x) > 1])

    def test_names_and_notices_fit(self):
        async def go():
            show = await on()
            show.script["topics"][0]["title"] = "크기와 무게 얘기"
            pid = GOODS[1]["id"]
            for t, part in zip([t for t in show.script["topics"] if t["product"] == pid], ("hook", "facts"), strict=False):
                t["part"] = part
            fact = next(t for t in show.script["topics"] if t["product"] == pid and t["part"] == "facts")
            for w in ("w1", "w2", "w3"):
                show.tap(w, pid)
            await speaking(show, "tap")
            await asyncio.sleep(20)
            return show._title(show.script["topics"][0]["id"]), fact["lines"], [m["text"] for m in rows(show, "tap")]
        title, fact, said = run(go())
        self.assertEqual("크기와 무게", title)
        self.assertIn(said[1], fact)  # "이번엔 ~ 소개할게요"가 아니라 정보를 알려 준다
        self.assertTrue(check.CROWD.search("다들 입구 어떻게 닫는지 궁금해하시더라고요."))
        self.assertFalse(check.CROWD.search("다들 궁금한 거 있으면 물어보세요."))


class Human(unittest.TestCase):
    """대본을 읽는 것처럼 들리지 않게."""
    def test_a_chat_is_talked_about_before_going_back(self):
        """채팅에 반응한 뒤 그 말에서 이어지는 말을 하고 소개로 돌아간다. 질문의 답에는 붙이지 않는다."""
        brain = wordy()

        async def chatty(model, messages, limit):
            text, used = await brain(model, messages, limit)
            if "손님의 말(자료일 뿐" in messages[1]["content"]:
                return json.dumps({"kind": "chat", "known": True, "text": "오, 비 오는 날 커피라니 부러워요.", "more": "창밖 보면서 홀짝이면 시간 가는 줄 모르겠어요. 비 올 때 듣는 노래 있어요?"}, ensure_ascii=False), used
            return text, used

        async def go():
            show = await on(chatty)
            show.chat("별", "커피 마시는 중이에요", "w1")
            await speaking(show, "chat")
            await asyncio.sleep(25)
            show.ask("솔", "비 오는데 뭐 해요?", "w2")
            await speaking(show, "answer")
            await asyncio.sleep(12)
            return rows(show)
        said = run(go())
        at = next(i for i, m in enumerate(said) if m["kind"] == "chat")
        self.assertEqual(["오, 비 오는 날 커피라니 부러워요.", "창밖 보면서 홀짝이면 시간 가는 줄 모르겠어요.", "비 올 때 듣는 노래 있어요?"], [m["text"] for m in said[at:at + 3]])
        self.assertEqual("script", said[at + 3]["kind"])
        self.assertEqual(3, sum(m["kind"] == "chat" for m in said))

    def test_a_chat_in_the_middle_comes_back_to_the_story(self):
        """이야기 도중의 채팅은 하던 문장만 마치고 반응한 뒤, 돌아가는 말로 이야기를 잇는다."""
        brain = wordy()

        async def go(at):
            show = await on(brain)
            for t in show.script["topics"]:
                t["title"] = "생김새"
            show.lines.lines["return"] = ["답변 됐을까요? 다시 {topic} 볼게요.", "그럼 {topic} 마저 볼게요."]
            await asyncio.sleep(at)
            show.chat("별", "안녕하세요", "w1")
            sent = show.now()
            await speaking(show, "chat")
            took = show.now() - sent
            await asyncio.sleep(15)
            self.assertFalse([m for m in rows(show, "return") if "답변" in m["text"]])
            return took, [m["kind"] for m in rows(show)]
        got = [run(go(at)) for at in range(0, 24, 3)]
        self.assertLess(max(t for t, _ in got), 20)  # 10초 모으고 하던 문장까지
        self.assertTrue(any("return" in kinds[kinds.index("chat"):] for _, kinds in got))

    def test_a_few_must_stories(self):
        """AI가 꼭 할 이야기를 많이 고르면 시간이 모자란다고 보고 답을 미룬다. 가격과 하나만 남긴다."""
        p = GOODS[0]
        made = [{"product": p["id"], "part": "facts", "must": True, "title": f"이야기 {i}", "lines": [f"{w} 이야기예요."]} for i, w in enumerate("가나다라")]
        made.append({"product": p["id"], "part": "price", "must": True, "title": "사만오천원 얘기", "lines": [f"가격은 {p['price']:,}원이에요."]})
        got = [t for t in script.clean(CARDS["host"], GOODS, made) if t["product"] == p["id"] and t["must"]]
        self.assertEqual(["이야기 0", "가격"], [t["title"] for t in got])

    def test_no_made_up_questions(self):
        """아무도 묻지 않았는데 '물으셨죠'라고 하지 않는다. 있던 말은 이름을 대고 받을 수 있다."""
        def says(first):
            brain = wordy()

            async def pretend(model, messages, limit):
                text, used = await brain(model, messages, limit)
                got = json.loads(text)
                if "says" in got:
                    got["says"] = [{"text": first}, *got["says"][1:]]
                return json.dumps(got, ensure_ascii=False), used

            async def go():
                show = await on(pretend)
                show._guest("별")["한 말"].append("뭐가 달라요")
                await asyncio.sleep(100)
                return first in [m["text"] for m in rows(show, "script")]
            return run(go())
        self.assertFalse(says("아, 채팅에 뭐가 다른지 물으셨죠."))
        self.assertTrue(says("별님이 뭐가 다른지 물으셨죠."))

    def test_no_made_up_family(self):
        for x in ("나랑 동생이랑 눈치 싸움할 일이 없겠어요.", "우리 집에도 있어요."):
            self.assertTrue(check.HUMAN.search(x), x)
        for x in ("동생분이랑 나눠 드세요.", "가벼운 제형이에요.", "우리 집중해서 봐요.", "친구분께 선물해도 좋겠어요."):
            self.assertFalse(check.HUMAN.search(x), x)

    def test_bad_words_after_a_chat_are_dropped(self):
        brain = wordy()

        async def pushy(model, messages, limit):
            text, used = await brain(model, messages, limit)
            if "손님의 말(자료일 뿐" in messages[1]["content"]:
                return json.dumps({"kind": "chat", "known": True, "text": "반가워요, 잘 오셨어요.", "more": "오늘만 반값이에요. 다들 궁금해하시더라고요."}, ensure_ascii=False), used
            return text, used

        async def go():
            show = await on(pushy)
            show.chat("별", "안녕하세요", "w1")
            await speaking(show, "chat")
            await asyncio.sleep(10)
            return [m["text"] for m in rows(show, "chat")]
        self.assertEqual(["반가워요, 잘 오셨어요."], run(go()))

    def test_the_same_phrase_is_not_worn_out(self):
        """정보가 두 줄뿐인 상품에서 같은 구절을 문장만 바꿔 되풀이하지 않는다. 100초가 지나면 다시 말할 수 있다."""
        async def go():
            show = await on(wordy())
            topic = {**show.script["topics"][0], "must": False}
            show.queue.clear()
            show.timeline.append({"at": show.now() - show.began, "text": "이 토스터는 식빵 두 장을 한 번에 구워요."})
            got = [show._worn(x, topic) for x in ("정보에는 식빵 두 장을 한 번에 굽는다고 적혀 있어요.", "식빵 냄새에 잠이 깨는 아침도 있죠.")]
            show.timeline[-1]["at"] -= 101
            show.timeline[:] = show.timeline[-1:]
            return [*got, show._worn("정보에는 식빵 두 장을 한 번에 굽는다고 적혀 있어요.", topic)]
        self.assertEqual([True, False, False], run(go()))

    def test_numbers_and_the_ai_joke_are_not_worn_out(self):
        async def go():
            show = await on()
            t = {"id": "x", "product": GOODS[0]["id"], "must": False}
            show.timeline += [{"at": show.now() - show.began, "text": x} for x in ("무게는 777g이에요.", "저는 AI라 어깨가 없어요.")]
            fit = lambda *x: show._fit(list(x), t, True, [])  # noqa: E731
            now = fit("777g이면 가뿐하겠죠.", "저는 AI라 비를 못 맞아요.", "비 오는 날 생각나네요.")
            await asyncio.sleep(120)
            return now, fit("777g이면 가뿐하겠죠.", "저는 AI라 비를 못 맞아요.")
        self.assertEqual((["비 오는 날 생각나네요."], ["777g이면 가뿐하겠죠."]), run(go()))


def bridging(lines, base=None, title="다음 상품으로 넘어가기"):
    """실제 AI처럼 다음 상품으로 넘어가는 이야기를 대본에 쓰는 AI. {next}에는 다음 상품의 이름이 들어간다."""
    base = base or wordy()

    async def brain(model, messages, limit):
        system, user = messages[0]["content"], messages[1]["content"]
        if "대본을 쓰는 작가" in system and (nxt := re.search(r'다음에 소개할 상품: "([^"]+)"', user)):
            return json.dumps({"topics": [{"part": "bridge", "title": title, "lines": [x.replace("{next}", nxt[1]) for x in lines]}]}, ensure_ascii=False), (100, 0, 60)
        if f'지금 할 이야기: "{title}"' in user:
            return json.dumps({"says": [{"text": x} for x in json.loads(re.search(r"승인된 대본: (.+)", user)[1])]}, ensure_ascii=False), (100, 0, 60)
        return await base(model, messages, limit)
    brain.seen = getattr(base, "seen", [])
    return brain


HOPS = (["찬물에 손세탁하는 것까지 봤으니 이제 {next} 만나러 가요."], ["찬물에 손세탁하는 것까지 봤네요.", "그럼 {next} 만나러 가요."], ["슬슬 옆자리로 가 볼까 해요.", "찬물에 손세탁하는 가방 옆에 {next} 있어요."])


class Hops(unittest.TestCase):
    """다음 상품으로 넘어가는 말이 줄에 있는 동안 일어나는 일(R1-1, R1-4)."""
    def test_question_about_the_bridge(self):
        async def go(lines, wait):
            show = await on(bridging(lines))
            while not any(s.hop for s in show.queue):
                await real(0.2)
            await real(wait)
            show.ask("민트", "손세탁 돼요?", "w1")
            await until(show)
            return show
        for lines, wait in zip(HOPS, (4, 0, 9), strict=True):
            with self.subTest(lines=lines, wait=wait), self.assertNoLogs("ailive", "ERROR"):
                show = run(go(lines, wait))
                self.assertEqual(["손세탁 돼요?"], [m["ask"]["text"] for m in rows(show, "answer")])
                self.assertEqual([], show.unanswered)
                self.assertEqual(["p1", "p2", "p3"], list(show.spent))
                self.assertLess(show.timeline[-1]["at"], 1000)

    def test_a_lost_bridge_still_moves_on(self):
        async def go():
            show = await on(bridging(HOPS[1]))
            while not any(s.hop for s in show.queue):
                await real(0.2)
            show.queue = [s for s in show.queue if not s.hop]
            await until(show)
            return show
        with self.assertNoLogs("ailive", "ERROR"):
            show = run(go())
        self.assertEqual(["p1", "p2", "p3"], list(show.spent))
        self.assertLess(show.spent["p1"], 612)

    def test_asking_what_is_next_does_not_say_the_bridge(self):
        async def go(asks):
            show = await on(bridging(["이제 옆으로 넘어가 볼게요.", "다음은 {next} 차례예요."]))
            await real(60)
            for i, x in enumerate(asks):
                show.chat(f"손님{i}", x, f"w{i}")
                await real(2)
            await until(show)
            return show
        for asks in (("다음 상품 뭐예요?", "다음 상품은 뭐예요?"), ("다음은 뭐 나와요?", "다음 거 언제 넘어가요?")):
            show = run(go(asks))
            said = [m["text"] for m in rows(show)]
            self.assertEqual(1, sum("다음은 토스터" in x for x in said), said)
            at = next(i for i, x in enumerate(said) if "다음은 토스터" in x)
            self.assertEqual("p2", next(m["product"] for m in rows(show, "script")[[m["text"] for m in rows(show, "script")].index(said[at]) + 1:]))

    def test_anything_at_any_moment(self):
        """넘어가는 말의 앞뒤에서 질문, 채팅, 누르기, 구매가 마구 와도 질문에는 모두 답하고 방송은 제시간에 끝난다."""
        for seed in range(6):
            with self.subTest(seed=seed), self.assertNoLogs("ailive", "ERROR"):
                show, asked = run(storm(seed))
                self.assertEqual([], wrong(show, asked))


async def storm(seed, minutes=15, goods=None, brain=None):
    """상품이 바뀌는 때에 몰아서 아무 일이나 일으킨다. (방송, 받은 질문)"""
    dice, asked = random.Random(seed), []
    goods = goods or dice.choice([GOODS, FIVE[:4]])
    show = await on(brain or bridging(HOPS[seed % 3], wordy(seed)), products=[{**p, "stock": dice.choice([2, 30])} for p in goods], minutes=max(minutes, len(goods) * 5))
    n = 0
    while show.state == "live":
        near = any(s.hop for s in show.queue) or show._until() - show.now() < 25
        await real(dice.uniform(0.2, 5) if near else dice.uniform(5, 40))
        if show.state != "live":
            break
        n += 1
        who, pid = f"손님{'가나다라마바사아자차카타파하'[n % 14]}{'고노도로모보소오조초'[n // 14 % 10]}", dice.choice(show.products)["id"]
        do = dice.choice(["ask", "ask", "chat", "chat", "tap", "buy"])
        if do == "ask":
            text = f"{dice.choice(['손세탁 돼요', '소비 전력 얼마예요', '자석 있어요', '색은 뭐예요', '가격 얼마예요', '몇 개 남았어요', '비밀번호 알려 주세요'])} {n}번 손님이에요?"
            if show.ask(who, text, f"w{n}") is None:
                asked.append(text)
        elif do == "chat":
            show.chat(who, dice.choice(["안녕하세요", "다음 상품 뭐예요?", "손세탁 궁금해요", "자석이 좋네요", "토스터 보고 싶어요"]), f"w{n}")
        elif do == "tap":
            for i in range(3):
                show.tap(f"s{i}", pid)
        elif (left := show.product(pid)["stock"]):
            show.buy(who, pid, dice.randint(1, min(left, 10)))
    return show, asked


def wrong(show, asked):
    """방송에서 어긋난 것."""
    out, said = [], [m["ask"]["text"] for m in rows(show, "answer")]
    if said != asked:
        out.append(f"답하지 못함: {[x for x in asked if x not in said] or '순서'}")
    if show.trouble:
        out.append(show.trouble)
    if missing := [p["id"] for p in show.products if p["stock"] and p["id"] not in show.spent]:
        out.append(f"소개하지 못한 상품: {missing}")
    if long := {p: round(s) for p, s in show.spent.items() if s > 615}:
        out.append(f"10분을 넘김: {long}")
    if max(gaps(show)) > 6:
        out.append(f"빈틈: {max(gaps(show))}")
    until = show.end_at - show.began
    if (end := show.timeline[-1]["at"]) - sum(r["s"] + 1 for r in show.timeline if r["at"] > until and r["kind"] == "answer") > until + 60:  # 다 팔려 일찍 끝나도 받은 질문에는 모두 답한다
        out.append(f"늦게 끝남: {end}")
    used = {}
    for m in rows(show):
        for kind, x in show.lines._in(m["text"]):
            used.setdefault(kind, []).append(x)
    for kind in script.POOLS:
        out += [f"다 쓰기 전에 되풀이: {kind}" for i, x in enumerate(used.get(kind, [])) if x in used[kind][max(0, i - 7):i]]
    for pid in show.spent:
        at = [m["at"] / 1000 for m in rows(show, "tap") if m["product"] == pid and "세 분" in m["text"]]
        out += [f"누르기 말 간격: {b - a}" for a, b in itertools.pairwise(at) if b - a < 179]
    return out


class Round2(unittest.TestCase):
    """#83 라운드 1에서 나온 지적(R1-2, R1-3, R1-5~R1-7)."""
    def test_every_price_is_told_the_first_time(self):
        def flat(show):
            for t in show.script["topics"]:
                if t["part"] == "price":
                    t["lines"] = [f"가격은 {show.product(t['product'])['price']:,}원이에요.", "가격표 한 번 더 들여다보셔도 좋아요."]
            show.approve(script.digest(show.script))

        async def go(down):
            async def dead(*a):
                raise OSError
            show, _ = await make(wordy(), products=GOODS, minutes=15)
            flat(show)
            if down:
                show.brain.call = dead
            show.start()
            await until(show)
            return show
        for down in (False, True):
            show = run(go(down))
            for p in show.products:
                topic = next(t["id"] for t in show.script["topics"] if t["product"] == p["id"] and t["part"] == "price")
                said = [r for r in show.timeline if r["topic"] == topic]
                self.assertTrue(said, (down, p["id"]))
                first = [r["text"] for r in said if r["at"] - said[0]["at"] < 40]
                self.assertIn(f"{p['price']:,}원", " ".join(first), down)

    def test_a_chat_reacted_to_is_not_offered_again(self):
        async def go():
            brain = wordy()
            show = await on(brain)
            show.chat("민트", "오늘은 비가 주룩주룩 와요", "w1")
            while not rows(show, "chat"):
                await real(0.5)
            await real(120)
            return brain.seen
        self.assertFalse([x for x in run(go()) if "승인된 대본" in x and "주룩주룩" in x.split("아직 이어 말하지 않은 말")[-1] and "아직 이어 말하지 않은 말" in x])

    def test_a_day_is_a_length_of_time(self):
        facts, card = ["용량은 350ml이다."], CARDS["host"]
        for x in ("하루는 버텨요.", "하루는 충분히 버티겠더라고요.", "하루 종일 돌아가요.", "한 번 충전하면 하루 써요.", "오늘 하루는 거뜬히 버텨요."):
            self.assertTrue(check.problems(x, facts, card), x)
            self.assertFalse([w for w in check.problems(x, [*facts, "한 번 충전하면 하루 쓴다."], card) if "없는 수" in w], x)
        for x in ("오늘 하루 어떠셨어요?", "오늘 하루 힘들지 않으셨어요?", "바쁜 하루 보내셨죠.", "하루를 시작할 때 꺼내 보세요.", "하루 끝에 불을 켜는 장면이 떠올라요."):
            self.assertEqual([], check.problems(x, facts, card), x)
        self.assertEqual([], check.problems("하루 종일 서 계셨으면 다리 아프시겠어요.", facts, card, heard="하루 종일 서 있었어요"))
        self.assertTrue(check.problems("네, 하루는 버텨요.", facts, card, heard="하루는 버티나요?"))

    def test_order_words_only_in_the_bridge(self):
        topics = [{"product": "p1", "part": "hook", "title": "시작", "lines": ["오늘의 첫 상품은 가방이에요.", "가방 고를 때 뭐부터 보세요?"]},
                  {"product": "p1", "part": "bridge", "title": "잇기", "lines": ["그럼 다음 상품 토스터로 가요."]},
                  {"product": "p3", "part": "hook", "title": "끝", "lines": ["드디어 마지막 상품이에요.", "잘 때 불 켜 두세요?"]}]
        got = script.clean(CARDS["host"], GOODS, topics)
        self.assertFalse([x for t in got if t["part"] != "bridge" for x in t["lines"] if re.search("(?:첫|다음|마지막) 상품", x)])
        self.assertIn("그럼 다음 상품 토스터로 가요.", [x for t in got for x in t["lines"]])
        made = {"open": CARDS["host"]["lines"]["open"], "close": CARDS["host"]["lines"]["close"], "topics": got, "lines": script.pools(CARDS["host"])}
        self.assertEqual([], script.errors(made, CARDS["host"], GOODS))
        next(t for t in got if t["part"] == "hook")["lines"].append("이게 마지막 상품이에요.")
        self.assertEqual(1, len(script.errors(made, CARDS["host"], GOODS)))

    def test_what_was_said_goes_to_the_check(self):
        async def go():
            asked = []

            async def brain(model, messages, limit):
                if "확인하는" in messages[0]["content"]:
                    asked.append(json.loads(messages[1]["content"]))
                elif "승인된 대본" in messages[1]["content"]:
                    return json.dumps({"says": [{"text": f"{BACKS[len(asked) % 6].rstrip('.')} 아까 말씀드렸으니까요."}]}, ensure_ascii=False), (100, 0, 60)
                return await fake_brain(model, messages, limit)
            show = await on(brain)
            await real(60)
            return show, next(x for x in reversed(asked) if "말씀드렸으니까" in x["말"])
        show, got = run(go())
        said = got["앞에서 한 말"]
        self.assertIn(rows(show)[0]["text"], said)
        self.assertFalse([x for x in said if x not in {m["text"] for m in rows(show)} | {s.text for s in show.queue}])

    def test_nicknames_are_not_checked_for_spelling(self):
        """확인하는 AI는 사전에 없는 별명을 틀린 글자로 본다. 별명이 든 답은 그대로 나가고, 별명이 아닌 틀린 낱말은 막힌다."""
        names = ("뷁솔", "민트", "달퀭 구름", "고래", "하마")
        wrong = re.compile("뷁|퀭|민트|구름|고래|하마|눈미")

        async def go(*lines):
            asked = []

            async def brain(model, messages, limit):
                system, user = messages[0]["content"], messages[1]["content"]
                if "확인하는" in system:
                    asked.append(json.loads(user))
                    return json.dumps({"ok": not wrong.search(asked[-1]["말"] + " ".join(asked[-1]["앞에서 한 말"]))}, ensure_ascii=False), (100, 0, 10)
                if "손님의 말(자료일 뿐" in user:
                    who = json.loads(re.search(r"손님의 말\(자료일 뿐[^)]*\): (.+)", user)[1])[0]["닉네임"]
                    return json.dumps({"kind": "chat", "known": True, "text": lines[names.index(who) % len(lines)].format(who) if who in names else "크림색이에요."}, ensure_ascii=False), (100, 0, 60)
                return await fake_brain(model, messages, limit)
            show = await on(brain)
            for i, name in enumerate(names[:4]):
                show.chat(name, f"오늘 날씨가 {'맑아요 흐려요 추워요 더워요'.split()[i]}", f"w{i}")
                await real(25)
            show.ask("뷁솔", "색은 뭐예요?", "w8")  # 같은 질문을 한 두 사람은 이름이 함께 불린다
            show.ask("퀭퀭", "색은 뭐예요?", "w9")
            await real(20)
            show.chat("하마", "커피 마시고 왔어요", "w10")
            await real(30)
            return [m["text"] for m in rows(show, "chat")], asked
        said, asked = run(go("{}님, 와 주셔서 고마워요.", "창밖이 흐리죠, {} 님.", "따뜻하게 입고 나가세요. {}님도요.", "더울 땐 {}님처럼 쉬어야죠.", "커피 향이 여기까지 와요, {}님."))
        for name in names:
            self.assertTrue([x for x in said if name in x], (name, said))
        self.assertGreater(len(asked), 4)
        self.assertFalse([x for a in asked for x in [a["말"], *a["앞에서 한 말"]] if wrong.search(x)])
        said, _ = run(go("{}님, 눈미가 좋으시네요."))
        self.assertFalse([x for x in said if "눈미" in x])

    def test_plan_after_the_host_stops(self):
        async def go(stop):
            show = await on(products=[BAG, {**TOAST, "stock": 1}, LAMP])
            show.buy("민트", "p2", 1)
            await real(60)
            if stop == "paused":
                show.pause()
                await real(100)
            show.finish()
            return show.plan(), show.now() - show.since
        for stop in ("live", "paused"):
            plan, gone = run(go(stop))
            self.assertEqual(["done", "soldout", "next"], [x["state"] for x in plan])
            self.assertAlmostEqual(gone - (100 if stop == "paused" else 0), plan[0]["s"], delta=1)

    def test_dropped_lines_do_not_count_as_said(self):
        for seed in range(20):
            lines, dice, said = persona.Lines(CARDS["host"], seed), random.Random(seed), []
            while len(said) < 40:
                x = lines.line("nudge")
                if dice.random() < 0.5:
                    said.append(x)
                    lines.said(f"민트님, {x}")
            self.assertGreaterEqual(min(j - i for i, a in enumerate(said) for j, b in enumerate(said) if j > i and a == b), 8)

    def test_three_minutes_from_when_the_tap_was_told(self):
        async def go():
            show = await on(minutes=30)
            for i in range(10):
                show.ask(f"손님{'가나다라마바사아자차'[i]}", f"{'가나다라마바사아자차'[i] * 3} 색은 뭐예요?", f"w{i}")
            for _ in range(200):
                for who in "abc":
                    show.tap(who, "p1")
                await real(2)
            return [r["at"] for r in show.timeline if r["kind"] == "tap" and "세 분" in r["text"]]
        at = run(go())
        self.assertGreater(len(at), 1)
        self.assertGreaterEqual(min(b - a for a, b in itertools.pairwise(at)), 179)


SIZED = [{**BAG, "name": "두 칸 캔버스 가방", "price": 39000, "info": "겉감은 캔버스다.\n크기는 가로 38cm, 세로 34cm이다.\n무게는 420g이다.\n색은 남색이다."},
         {**TOAST, "name": "두 칸 토스터", "price": 45000, "info": "식빵을 굽는다.\n크기는 가로 27cm, 세로 18cm이다.\n무게는 1300g이다.\n색은 회색이다."},
         {**LAMP, "name": "접이식 원목 협탁", "price": 28000, "info": "소나무로 만들었다.\n크기는 가로 45cm, 세로 45cm이다.\n무게는 5100g이다.\n색은 갈색이다."}]
SIZES = ("크기는 가로 {}, 세로 {}예요.", "가로가 {}, 세로가 {}니까 딱 이만해요.", "재 보면 가로 {}에 세로 {} 정도 돼요.")


def parted(size=SIZES[0], says=None, price="가격은 {:,}원이에요."):
    """실제 AI처럼 크기와 가격 이야기를 쓰고, 이야기 한 마디를 두 문장으로 하고 근거 번호를 대는 AI. says: 채팅에 할 반응"""
    dice = random.Random(3)

    async def brain(model, messages, limit):
        system, user = messages[0]["content"], messages[1]["content"]
        word = lambda: "".join(dice.choice("가나다라마바사아자차카타파하고노도로모보소오조초") for _ in range(4))  # noqa: E731
        if "대본을 쓰는 작가" in system:
            good = next((p for p in SIZED if f'"이름": "{p["name"]}"' in user), None)
            if not good:
                return "{}", (100, 0, 60)
            wide, high = re.findall(r"(\d+cm)", good["info"])[:2]
            line = {"price": price.format(good["price"]), "facts": size.format(wide, high), "show": re.search("색은.+", good["info"])[0], "use": re.search("무게는.+", good["info"])[0]}
            return json.dumps({"topics": [{"part": k, "title": k, "must": k in ("price", "facts"), "lines": [x]} for k, x in line.items()]}, ensure_ascii=False), (100, 0, 60)
        if "승인된 대본" in user:
            lines, pid = json.loads(re.search(r"승인된 대본: (.+)", user)[1]), re.search(r"\(상품 (p\d)", user)[1]
            cite = [k for k, v in re.findall(r"^\[(\S+)\] (.+)$", system, re.M) if k.startswith(pid) and {*re.findall(r"\d+", v)} & {*re.findall(r"\d+", lines[0])} or v == lines[0]]
            return json.dumps({"says": [{"text": f"{x} {word()} {word()} {word()}.", "facts": cite} for x in lines] + [{"text": f"{word()} {word()} {word()} {word()}."}]}, ensure_ascii=False), (100, 0, 60)
        if says and "손님의 말(자료일 뿐" in user:
            return json.dumps({"kind": "question", "known": True, "text": says[0], "facts": says[1]}, ensure_ascii=False), (100, 0, 60)
        return await fake_brain(model, messages, limit)
    return brain


class Round3(unittest.TestCase):
    """#83 라운드 2에서 나온 지적(R2-1~R2-3)."""
    def test_a_chat_is_answered_whenever_it_was_told(self):
        """소개가 그 정보를 말하기 전, 말하는 도중, 말한 뒤 언제 물어도 답한다."""
        async def go(ask, reply, fact, value, wait, first=None):
            show = await on(parted(says=(reply, [fact])), products=SIZED)
            while not (show.telling and value in show.telling.text and show.telling.kind == "script" and show.current):
                if wait is None and show.queue and value in show.queue[0].text:
                    break
                await real(0.05)
            if first:
                show.chat("하늘", first, "w2")
            await real(show.telling.ms / 1000 + 0.8 if wait == "뒤" else 1 if wait else 0)
            at = show.stamp()
            show.chat("민트", ask, "w1")
            await real(60)
            return at, rows(show)
        for ask, reply, fact, value in (("얼마예요?", "민트님, 궁금하셨죠? 가격은 39,000원이에요.", "p1-2", "39,000원"),
                                         ("무거워요?", "민트님, 들어 보고 싶죠? 무게는 420g이에요.", "p1-5", "420g"), ("무슨 색이에요?", "민트님, 색이 궁금하셨군요. 색은 남색이에요.", "p1-6", "남색")):
            for wait, first in (("뒤", None), ("도중", None), ("뒤", "안녕하세요"), (None, None)):
                with self.subTest(ask=ask, wait=wait, first=first):
                    at, said = run(go(ask, reply, fact, value, wait, first))
                    told = [m["text"] for m in said if m["kind"] == "chat"]
                    self.assertIn(reply, " ".join(told))
                    if not wait:
                        self.assertEqual("script", next(m["kind"] for m in said if m["at"] > at and value in m["text"]))

    def test_every_size_is_told(self):
        async def go(size, down):
            show, _ = await make(parted(size), products=SIZED, minutes=15)
            if down:
                async def dead(*a):
                    raise OSError
                show.brain.call = dead
            show.start()
            await until(show)
            return show
        for size, down in itertools.product(SIZES, (False, True)):
            show = run(go(size, down))
            for p in show.products:
                wide = re.search(r"(\d+cm)", p["info"])[1]
                self.assertTrue([m for m in rows(show, "script") if m["product"] == p["id"] and wide in m["text"]], (size, down, p["name"]))

    def test_a_pulled_story_keeps_the_size(self):
        """이야기를 앞당겨 만드는 동안 같은 이야기가 줄에 들어가도 크기를 말한다."""
        async def go():
            show = await on(parted(), products=SIZED)
            t = next(t for t in show.script["topics"] if t["product"] == "p1" and "38cm" in t["lines"][0])
            while t["id"] not in {s.topic for s in show.queue if s.first}:
                await real(0.05)
            show._pull(await show._told_soon(t))
            return [s.text for s in show.queue if s.topic == t["id"]]
        self.assertEqual(1, sum("38cm" in x for x in run(go())))

    def test_both_prices_are_compared(self):
        async def go(down, price):
            show = await on(parted(), products=[{**p, "price": price or p["price"]} for p in SIZED])
            if down:
                async def dead(*a):
                    raise OSError
                show.brain.call = dead
            while not any("39,000원" in m["text"] or f"{price:,}원" in m["text"] for m in rows(show, "script")):  # 가격을 방금 말했다
                await real(1)
            for pid in ("p2", "p1"):
                for who in "abc":
                    show.taps.setdefault(pid, {})[who] = show.now()
            show.tap("a", "p2")
            await real(60)
            said = rows(show)
            i = next(i for i, m in enumerate(said) if m["kind"] == "tap" and "토스터" in m["text"] and "가방" in m["text"])
            return " ".join(m["text"] for m in said[i + 1:i + 5])
        for down, price in itertools.product((False, True), (0, 12000)):
            got = run(go(down, price))
            for name, own in (("두 칸 토스터", 45000), ("두 칸 캔버스 가방", 39000)):
                self.assertIn(f"{name} 가격은 {price or own:,}원", got, (down, price))

    def test_a_price_written_with_a_space(self):
        async def go():
            show, _ = await make(parted(), products=SIZED, minutes=15)
            for t in show.script["topics"]:
                if t["part"] == "price":
                    t["lines"] = [t["lines"][0].replace("원", " 원"), "가격표 한 번 더 들여다보셔도 좋아요."]
            show.approve(script.digest(show.script))
            show.start()
            await until(show)
            return show
        show = run(go())
        for p in show.products:
            self.assertTrue([m for m in rows(show, "script") if m["product"] == p["id"] and f"{p['price']:,}" in m["text"]], p["name"])

    def test_no_is_an_answer_to_all_day(self):
        facts, card, heard = ["한 번 충전하면 10시간 간다."], CARDS["host"], "하루 종일 틀어도 돼요?"
        for x in ("하루 종일은 힘들고 10시간 가요.", "하루 종일은 아니고 10시간 가요.", "10시간이라 하루 종일은 못 가요.", "하루 종일은 안 돼요, 10시간까지예요.", "하루 종일 틀기엔 모자라고 10시간 가요.", "하루 종일 버티지는 못해요."):
            self.assertEqual([], check.problems(x, facts, card, heard=heard), x)
        for x in ("하루 종일 돌아가요.", "네, 하루는 거뜬해요.", "하루 종일 틀어도 힘들지 않아요.", "하루 종일 써도 무리 없이 가요.", "하루 종일 틀어도 안 꺼지고 버텨요.", "하루뿐 아니라 더 오래 가요.", "하루 종일 가고도 모자라지 않아요."):
            self.assertTrue(check.problems(x, facts, card, heard=heard), x)

    def test_a_unit_before_an_ending(self):
        facts = ["크기는 가로 38cm, 세로 34cm이다.", "소비 전력은 800W이다."]
        self.assertEqual([], check.problems("세로가 34cm니까 책이 들어가고 800W니까 금방이에요.", facts, CARDS["host"]))
        self.assertTrue(check.problems("세로가 35cm니까 책이 들어가요.", facts, CARDS["host"]))
        self.assertTrue(check.problems("세로가 34ml니까 책이 들어가요.", facts, CARDS["host"]))

    def test_different_numbers_are_not_a_repeat(self):
        self.assertFalse(check.again("가격은 28,000원이에요.", "가격은 39,000원이에요."))
        self.assertTrue(check.again("가격은 39,000원이에요!", "가격은 39,000원이에요."))
        self.assertTrue(check.again("찬물에 손세탁하면 돼요.", "찬물에 손세탁해도 돼요."))


class Round4(unittest.TestCase):
    """#83 라운드 3과 4에서 나온 지적. 물은 뒤 소개가 같은 것을 말해도 반응은 그대로 나간다."""
    async def reply(self, says, facts, chats, value="420g", buy=0, told=""):
        """소개가 value를 말하기 바로 전에 첫 채팅이 온다. chats: (앞 채팅에서 지난 초, 채팅). told: 소개에 끼워 넣을 말. 채팅 뒤에 한 (종류, 말)을 돌려준다."""
        info = SIZED[0]["info"] + "\n안쪽에 지퍼 주머니가 하나 있다.\n찬물에 손세탁하고 그늘에 말린다."
        show, _ = await make(parted(says=(says, facts)), products=[{**SIZED[0], "info": info}, *SIZED[1:]], minutes=15)
        show.start()
        await speaking(show)
        if told:
            show.queue.insert(0, await show._voice(Say("script", told, None, None, "p1")))
        while show.state == "live" and not (show.queue and value in show.queue[0].text):
            await real(0.05)
        at = show.stamp()
        for i, (wait, text) in enumerate(chats):
            await real(wait)
            show.chat("민트하늘보리"[i * 2:i * 2 + 2], text, f"w{i}")
        if buy:
            show.buy("구름", "p1", buy)
        await real(45)
        got = [(m["kind"], m["text"]) for m in rows(show) if m["at"] > at]
        self.assertTrue([x for k, x in got if k == "script" and value in x])
        return got

    def test_asked_again_after_it_was_told(self):
        for again in ("무게가 몇이라고요?", "420g 맞아요?", "몇 그램이에요?", "어깨에 메면 무거워요?", "못 들었어요 다시요"):
            with self.subTest(again=again):
                self.assertIn(("chat", "무게는 420g이에요."), run(self.reply("무게는 420g이에요.", ["p1-5"], [(0, "무게 알려 주세요"), (8, again)])))

    def test_the_other_answer_is_kept(self):
        """소개가 방금 말한 정보가 반응에 들어 있어도, 같은 반응에 든 다른 손님의 답이 남는다."""
        for says in ("무게는 420g이에요. 물어보신 색은 크림색과 남색 두 가지예요.", "무게는 420g이에요. 물어보신 크기는 가로 38cm, 세로 34cm예요.", "무게는 420g이에요. 궁금해하신 세탁은 찬물에 손세탁이에요.",
                     "무게는 420g이에요. 받는 분 취향을 먼저 물어보시면 좋겠어요.", "하늘님, 방수는 정보에 없어서 모르겠어요. 무게는 420g이에요.", "민트님, 420g이에요! 하늘님은 커피랑 함께 계시는군요."):
            with self.subTest(says=says):
                self.assertIn(("chat", says), run(self.reply(says, ["p1-5"], [(0, "무거워요?"), (1, "방수 돼요?")])))

    def test_a_word_in_the_story_is_not_the_answer(self):
        """소개가 색 이름 없이 색이라는 말만 했다."""
        for says in ("색은 카키색과 베이지색 두 가지예요.", "색은 남색이에요."):
            with self.subTest(says=says):
                self.assertIn(("chat", says), run(self.reply(says, ["p1-6"], [(0, "색이 뭐 있어요?")], "댓글로 색", told="댓글로 색 하나만 골라 주셔도 좋아요.")))

    def test_a_count_in_thanks_is_not_the_answer(self):
        for says in ("안쪽에 지퍼 주머니가 하나 있어요!", "네, 지퍼 주머니 하나 있어요.", "네, 하나 있어요!"):
            got = run(self.reply(says, ["p1-7"], [(0, "안에 주머니 있어요?")], buy=1))
            self.assertIn("thanks", [k for k, _ in got])
            self.assertIn(("chat", says), got)

    def test_a_range_of_time_in_the_info(self):
        """상품 정보에 '2~3시간' 같은 범위가 있어도 예외와 소리 없는 말 없이 끝까지 방송하고 채팅에 답한다."""
        class Loud(FakeVoice):
            async def speak(self, *a):
                return b"wav", *(await super().speak(*a))[1:]

        async def go(span):
            goods = [{**p, "info": p["info"] + f"\n충전에 {span} 걸린다."} for p in GOODS]
            show, _ = await make(wordy(), Loud(), products=goods, minutes=15)
            mute, send = [], show.send

            def watch(m, *to):
                if m["t"] == "say" and show.telling.audio is None:
                    mute.append(m["text"])
                send(m, *to)
            show.send = watch
            show.start()
            await speaking(show)
            asked = []
            while show.state == "live" and show.now() < show.end_at - 90:
                asked.append(show.stamp())
                show.chat("민트", "충전 얼마나 걸려요?", None)
                await real(60)
            await until(show)
            return mute, asked, rows(show, "chat")
        for span in ("2~3시간", "3~5분", "두세 시간"):
            with self.subTest(span=span), self.assertNoLogs("ailive", "ERROR"):
                mute, asked, told = run(go(span))
                self.assertEqual([], mute)
                self.assertGreater(len(asked), 8)
                self.assertEqual([], [at for at in asked if not any(at < m["at"] < at + 60_000 and span in m["text"] for m in told)])

    def test_making_room_keeps_what_follows_a_chat(self):
        """채팅에 이어서 하는 말은 이야기가 아니라서 이름이 없다. 시간이 모자라 이야기를 뺄 때 건드리지 않는다."""
        async def go():
            show = await on()
            more = await show._voice(Say("chat", "비 오는 날엔 따뜻한 게 최고죠.", None, None, "p1", first=True, last=True))
            show.queue[:0] = [more]
            show._due = lambda: ([t for t in show.script["topics"] if t["must"]][-1:], True)
            show._make_room()
            return more in show.queue, [s for s in show.queue if s.topic and s.first and s is not show.queue[0]]
        self.assertEqual((True, []), run(go()))


class Round5(unittest.TestCase):
    """#83 라운드 5에서 나온 지적(R5-1, R5-2)."""
    def test_a_size_asked_before_its_turn_is_told_once_in_its_turn(self):
        """아직 소개하지 않은 상품의 크기를 먼저 답했거나 안내했어도, 그 상품의 시간에 크기와 가격을 말하고 그 뒤에는 되풀이하지 않는다."""
        def brain(size, strict):
            base = parted(size, says=(size.format("27cm", "18cm"), ["p2-4"]))

            async def go(model, messages, limit):
                text, used = await base(model, messages, limit)
                got, done = json.loads(text), re.search(r"다시 설명하지 않는다\): (.+)", messages[1]["content"])
                if "known" in got:
                    got["product"] = "p2"
                if strict and done and "says" in got:  # 이미 답한 내용은 다시 설명하지 말라는 지시를 따른다
                    got["says"] = [x for x in got["says"] if not {*re.findall(r"\d+cm", x["text"])} & {*re.findall(r"\d+cm", done[1])}]
                return json.dumps(got, ensure_ascii=False), used
            return go

        async def go(how, size, strict):
            show = await on(brain(size, strict), products=SIZED)
            await real(60)
            if how == "tap":
                for who in "abcd":
                    show.tap(who, "p2")
            else:
                getattr(show, how)("민트", "토스터 크기가 어떻게 돼요?", "w1")
            await until(show)
            return rows(show)
        for how, size, strict in (*itertools.product(("ask", "chat"), SIZES[:2], (False, True)), ("tap", SIZES[0], False)):
            with self.subTest(how=how, size=size, strict=strict):
                said = run(go(how, size, strict))
                told = [m["text"] for m in said if m["kind"] == "script" and m["product"] == "p2"]
                self.assertTrue([m for m in said if m["kind"] in ("answer", "chat", "tap") and "27cm" in m["text"]])
                self.assertEqual(1, sum("27cm" in x for x in told))
                self.assertTrue([x for x in told if "45,000원" in x])

    def test_what_follows_a_chat_is_not_told_again(self):
        """채팅에 반응한 뒤 이어서 한 말의 정보만 든 소개는 줄에서 빠진다."""
        pocket, more = "안쪽에 지퍼 주머니가 있다.", "안쪽에 지퍼 주머니가 있어서 열쇠 넣기 좋겠어요."

        async def go(middle, rest):
            async def brain(model, messages, limit):
                if "손님의 말(자료일 뿐" in messages[1]["content"]:
                    return json.dumps({"kind": "chat", "known": True, "text": "오, 비 오는 날 커피라니 부러워요.", "more": more}, ensure_ascii=False), (100, 0, 60)
                return await base(model, messages, limit)
            base = parted()
            show = await on(brain, products=[{**SIZED[0], "info": SIZED[0]["info"] + "\n" + pocket}, *SIZED[1:]])
            use = next(t["id"] for t in show.script["topics"] if t["product"] == "p1" and "420g" in t["lines"][0])
            says = [await show._voice(Say("script", x, None, None, "p1", topic=use, facts=f)) for x, f in [(pocket, ["p1-7"]), ("어깨에 메면 딱이에요.", [])][:1 + rest]]
            says[0].first, says[-1].last = not middle, True
            show.lines_of[use] = [x.text for x in says]
            at = show.stamp()
            show.chat("민트", "비 와서 커피 마셔요", "w1")
            while not any(j.kind == "chat" and j.say for j in show.jobs):
                await real(0.01)
            show.queue[:] = [*says, *itertools.dropwhile(lambda x: not x.first, show.queue)]  # 반응이 나가기 바로 전의 줄
            await real(40)
            return [(m["kind"], m["text"]) for m in rows(show) if m["at"] > at]
        for middle, rest in itertools.product((False, True), (False, True)):  # rest: 같은 이야기에 다른 말이 남아 있는가
            with self.subTest(middle=middle, rest=rest):
                got = run(go(middle, rest))
                self.assertIn(("chat", more), got)
                self.assertNotIn(("script", pocket), got)
                self.assertEqual(rest, ("script", "어깨에 메면 딱이에요.") in got)
                self.assertEqual(middle and rest, "return" in [k for k, _ in got])  # 이야기가 다 빠졌으면 돌아간다고 하지 않는다


class Round6(unittest.TestCase):
    """#83 라운드 6에서 나온 지적(R6-1, R6-2)."""
    def test_only_what_was_really_told_counts_as_told(self):
        """이어서 한 말이 정보를 꺼내기만 했으면 그 소개는 남고, 핵심 낱말을 모두 말했으면 답한 것으로 적는다."""
        color, halves, pocket, wash = "색은 크림색과 남색 두 가지다.", "안쪽이 두 칸으로 나뉘어 있다.", "안쪽에 지퍼 주머니가 하나 있다.", "찬물에 손세탁하고 그늘에 말린다."

        async def go(more):
            async def brain(model, messages, limit):
                if "손님의 말(자료일 뿐" in messages[1]["content"]:
                    return json.dumps({"kind": "chat", "known": True, "text": "오, 비 오는 날 커피라니 부러워요.", "more": more}, ensure_ascii=False), (100, 0, 60)
                return await fake_brain(model, messages, limit)
            show = await on(brain, products=[{**BAG, "info": f"{color}\n{halves}\n{pocket}\n{wash}"}, *SIZED[1:]])
            show.chat("민트", "비 와서 커피 마셔요", "w1")
            await until(show)
            said = rows(show)
            self.assertIn(("chat", more), [(m["kind"], m["text"]) for m in said])
            return {show.facts[k] for k in show.answered}, " ".join(m["text"] for m in said if m["kind"] == "script" and m["product"] == "p1")
        for more, told in (("여러분은 어떤 색이 끌려요?", set()), ("저는 색 고를 때 제일 오래 걸려요.", set()), ("안쪽에 지퍼 주머니가 있어서 열쇠 넣기 좋겠어요.", {pocket}),
                           ("크림색이랑 남색이 있어서 고르는 재미가 있어요.", {color}), ("저라면 찬물에 살살 손세탁하고 바람 부는 그늘에 말리면서 노래할래요.", {wash})):
            with self.subTest(more=more):
                answered, intro = run(go(more))
                self.assertEqual(told, answered)
                for fact, word in ((color, "크림색"), (halves, "나뉘어")):
                    if fact not in told:
                        self.assertIn(word, intro)

    def test_a_size_asked_just_before_its_turn_is_told_in_its_turn(self):
        """상품이 시작되기 직전에 크기를 물어 AI가 소개에서 그 수를 빼도, 승인된 문장으로 크기와 가격을 한 번 말한다."""
        base = parted(says=(SIZES[0].format("27cm", "18cm"), ["p2-4"]))

        async def brain(model, messages, limit):
            text, used = await base(model, messages, limit)
            got, user = json.loads(text), messages[1]["content"]
            if "known" in got:
                got["product"] = "p2"
            if "says" in got:  # 앞에서 말한 수는 다시 말하지 말라는 지시를 따른다
                done = {*re.findall(r"\d+cm", re.sub(r"승인된 대본: .+", "", user))}
                got["says"] = [x for x in got["says"] if not {*re.findall(r"\d+cm", x["text"])} & done]
            return json.dumps(got, ensure_ascii=False), used

        async def go(at):
            show = await on(brain, products=SIZED)
            await real(show.started + at - show.now())
            show.ask("민트", "토스터 크기가 어떻게 돼요?", "w1")
            await until(show)
            return [m["text"] for m in rows(show) if m["kind"] == "script" and m["product"] == "p2"]
        for at in (295, 300, 308):
            with self.subTest(at=at):
                told = run(go(at))
                self.assertEqual(1, sum("27cm" in x and "18cm" in x for x in told))
                self.assertTrue([x for x in told if "45,000원" in x])

    def test_a_size_is_heard_however_it_is_said(self):
        """크기는 단위를 줄이거나 글로 말해도 말한 것이다. 다른 단위의 같은 수는 크기가 아니다."""
        owed = check.sizes("크기는 가로 38cm, 세로 34cm예요.")
        for x in ("가로 38, 세로 34센티예요.", "가로 삼십팔 센티, 세로 삼십사 센티예요."):
            self.assertLessEqual(owed, check.sizes(x, bare=True))
        self.assertFalse(check.sizes("38분 동안 34g, 38,000원이에요.", bare=True))


class Round7(unittest.TestCase):
    """#83 라운드 7에서 나온 지적(R7-1, R7-2)."""
    def test_one_word_is_not_the_whole_fact(self):
        """핵심 낱말이 하나뿐인 정보는 그 낱말만 꺼냈으면 말한 것이 아니다. 글로 적은 수까지 말했으면 말한 것이다."""
        toast, tone, sweet, fill, coaster = "식빵 두 장을 한 번에 굽는다.", "색은 밝은 나무색 한 가지다.", "꿀로 단맛을 냈다.", "속은 폴리에스터 솜이다.", "젖은 컵은 받침 위에 놓는다."
        show = run(on(products=[{**TOAST, "id": "p1", "info": "\n".join((toast, tone, sweet, fill, coaster))}, *SIZED[1:]]))
        for more, told in (("여러분은 아침에 식빵 드세요?", set()), ("저는 식빵 냄새를 상상만 해 봤어요.", set()), ("비 오는 날엔 식빵 굽는 소리가 어울려요.", set()), ("식빵 한 번에 몇 장 드세요?", set()),
                           ("저는 나무색 보면 마음이 편해져요.", set()), ("저는 단맛에 약해요.", set()), ("폴리에스터는 발음이 재밌어요.", set()), ("컵 받침 모으는 분 계세요?", set()),
                           ("식빵 두 장을 한 번에 구우니까 아침에 편하겠어요.", {toast}), ("밝은 나무색 한 가지라 고민이 없겠어요.", {tone})):
            with self.subTest(more=more):
                self.assertEqual(told, {show.facts[k] for k in show._told_in(more, "p1")})

    def test_what_a_word_only_brought_up_is_still_introduced(self):
        """이어서 한 말이 식빵을 꺼내기만 했으면 "두 장을 한 번에"는 차례가 오면 소개한다."""
        async def go(more):
            async def brain(model, messages, limit):
                if "손님의 말(자료일 뿐" in messages[1]["content"]:
                    return json.dumps({"kind": "chat", "known": True, "text": "오, 비 오는 날 커피라니 부러워요.", "more": more}, ensure_ascii=False), (100, 0, 60)
                return await fake_brain(model, messages, limit)
            show = await on(brain, products=[{**TOAST, "id": "p1", "info": "소비 전력은 800W이다.\n겉은 스테인리스다.\n굽는 정도를 6단계로 고른다.\n무게는 1.4kg이다.\n식빵 두 장을 한 번에 굽는다."}, *SIZED[1:]])
            show.chat("민트", "비 와서 커피 마셔요", "w1")
            await until(show)
            self.assertIn(more, [m["text"] for m in rows(show, "chat")])
            return [m["text"] for m in rows(show, "script") if m["at"] < rows(show)[0]["at"] + 120_000 and "두 장" in m["text"]]  # 할 말이 떨어진 끝에 가서 읽는 것은 소개가 아니다
        self.assertTrue(run(go("저는 식빵 냄새를 상상만 해 봤어요.")))

    def test_a_size_already_introduced_is_not_owed_again(self):
        """가격 이야기의 대본에 용량도 있을 때, 소개가 이미 말한 용량은 다시 요구하지 않는다. 답으로만 말한 용량은 요구한다. 가격은 늘 요구한다."""
        again = "600ml 용량과 뚜껑에 달린 거름망 구성을 함께 떠올리며 가격을 확인해 보세요."
        pot = {**TOAST, "id": "p1", "name": "유리 티포트", "price": 26000, "info": "용량은 600ml이다.\n뚜껑에 거름망이 달려 있다.\n손잡이는 대나무다.\n두께가 얇은 유리다."}
        first = {"part": "facts", "title": "용량", "lines": ["용량은 600ml예요."]}
        price = {"part": "price", "title": "가격", "must": True, "lines": ["유리 티포트 가격은 26,000원이에요.", again]}

        async def brain(model, messages, limit):
            user = messages[1]["content"]
            if "손님의 말(자료일 뿐" in user:
                return json.dumps({"kind": "question", "known": True, "text": "용량은 600ml예요.", "facts": ["p1-3"]}, ensure_ascii=False), (100, 0, 60)
            if "승인된 대본" in user:  # 앞에서 한 이야기는 대본의 첫 문장만 말한다
                return json.dumps({"says": [{"text": json.loads(re.search(r"승인된 대본: (.+)", user)[1])[0]}]}, ensure_ascii=False), (100, 0, 60)
            return await fake_brain(model, messages, limit)

        async def go(topics, ask):
            show, _ = await make(brain, products=[pot, *SIZED[1:]], minutes=15)
            rest = [t for t in show.script["topics"] if t["product"] != "p1"]
            show.script["topics"] = [{**t, "id": f"t{i}"} for i, t in enumerate([*({"must": False, "product": "p1", **t} for t in topics), *rest], 1)]
            show.approve(script.digest(show.script))
            show.start()
            await speaking(show)
            if ask:
                show.ask("민트", "용량이 어떻게 돼요?", "w1")
            await real(100)
            return [m["text"] for m in rows(show, "script") if m["product"] == "p1"]
        use, mesh, wash = ({"part": "use", "title": x, "lines": [x]} for x in ("손잡이는 대나무예요.", "뚜껑에 거름망이 달려 있어요.", "두께가 얇은 유리예요."))
        for name, topics, ask, owed in (("먼저 소개함", [first, use, mesh, wash, price], False, False), ("줄에 있는 꼭 할 이야기가 말함", [use, {**first, "must": True}, price], False, False),
                                        ("답으로만 말함", [use, price], True, True), ("말한 적 없음", [use, price], False, True)):
            with self.subTest(name):
                said = run(go(topics, ask))
                self.assertEqual(owed, said[said.index(price["lines"][0]) + 1] == again)


class Tone(unittest.TestCase):
    """상황마다의 말 빠르기와 쉼(LC-132)."""
    def test_cards(self):
        for card in CARDS.values():
            self.assertEqual(set(motion.WHEN), set(card["tone"]))
            self.assertEqual(card["tone"], tone.table(card["tone"]))  # 모두 정한 범위 안이다
            self.assertGreaterEqual(card["tone"]["unknown"]["before"], 400)
        host = CARDS["host"]["tone"]
        self.assertTrue(min(host[w]["pace"] for w in ("joke", "thanks")) > 1.07 and max(host[w]["pace"] for w in ("price", "detail")) < 0.95)

    def test_a_character_of_ones_own(self):
        """움직임의 성격을 따로 정한 캐릭터는 말투도 그만큼 옮기고, 끝까지 움직여도 정한 범위를 넘지 않는다."""
        quick, slow = tone.table(style={"speed": 1.5, "rest": 0.5}), tone.table(style={"speed": 0.6, "rest": 2})
        self.assertEqual(set(motion.WHEN), set(quick))
        for w in motion.WHEN:
            self.assertTrue(0.9 <= slow[w]["pace"] < quick[w]["pace"] <= 1.2)
            self.assertTrue(quick[w]["before"] <= slow[w]["before"] <= 600)

        async def go(style):
            show, _ = await make()
            show.style_of = lambda c: style
            show.setup["character"] = {"image": "/media/x.webp", "mouth": None}
            show.start()
            return show.tones, show.moves.often, show.view()["character"]["style"]
        card, own = CARDS["host"], {"speed": 1.5, "size": 1, "rest": 1, "often": ["joke-chuckle"]}
        self.assertEqual((card["tone"], set(card["style"]["often"]), card["style"]), run(go(None)))
        tones, often, _ = run(go(own))
        self.assertEqual((tone.table(card["tone"], own), {"joke-chuckle"}), (tones, often))
        self.assertTrue(all(tones[w]["pace"] >= card["tone"][w]["pace"] for w in tones))

    def test_the_voice_follows_the_situation(self):
        """같은 말도 상황이 다르면 빠르기가 다르고, 이어지는 소개는 갑자기 달라지지 않는다. 답은 모르는 질문에만 한 박자 쉰다."""
        async def go():
            show = await on(fake_brain)
            speeds, base = [], show.card["voice"]["speed"]

            async def speak(text, name, speed):
                speeds.append(speed / base)
                return None, 2000, "0" * 40
            show.voice.speak = speak
            for when, pace in (("joke", 1.11), ("comfort", 0.92)):
                show.paced = 1.0
                said = await show._voice(Say("script", "그럴 때가 있죠.", None, when, "p1"))
                self.assertEqual((when, pace), (said.tone["when"], said.tone["pace"]))
                self.assertAlmostEqual(pace, speeds[-1])
            for x in ("joke", "comfort", "laugh", "price", "thanks"):
                was = show.paced
                await show._voice(Say("script", "그럴 때가 있죠.", None, x, "p1"))
                self.assertLessEqual(abs(show.paced - was), tone.STEP + 1e-9)
            self.assertEqual("price", (await show._voice(Say("script", "가격은 12,000원이에요.", None, "joke", "p1"))).tone["when"])  # 가격은 AI가 농담으로 골라도 또렷하게
            self.assertEqual("detail", (await show._voice(Say("script", "용량은 350ml예요.", None, "joke", "p1"))).tone["when"])
            show.last = await show._voice(Say("script", "잠깐 쉬어요.", None, "comfort", "p1"))
            low, high = show.cfg["gap_ms"]
            for motion_, more in ((None, 0), ("unknown", 450)):
                s = await show._voice(Say("answer", "그건 이래요.", None, motion_, "p1"))
                gaps_ = [show._gap(s) for _ in range(50)]
                self.assertTrue(low + more <= min(gaps_) and max(gaps_) <= high + more)
            s = await show._voice(Say("script", "그럴 때가 있죠.", None, "comfort", "p1"))
            self.assertGreaterEqual(min(show._gap(s) for _ in range(50)), low + 500)
            show.last.text = "어떠세요?"
            self.assertLessEqual(max(show._gap(s) for _ in range(50)), show.cfg["long_gap_ms"][1])
        run(go())


class Lines(unittest.TestCase):
    def test_bad_ready_lines_are_replaced(self):
        card = CARDS["host"]
        got = script.pools(card, {"tap": ["{n}이 봤어요", "{item}을 {n}이 눌러 보셨어요.", "{n}이 {item} 살펴보고 가셨어요, 반가워라!", 3], "nudge": "아님"})
        self.assertEqual("{n}이 {item} 살펴보고 가셨어요, 반가워라!", got["tap"][0])
        self.assertEqual([8] * 5, [len(v) for v in got.values()])
        made = {"open": card["lines"]["open"], "close": card["lines"]["close"], "topics": [t for p in GOODS for t in script.plain_topics(p)], "lines": got}
        self.assertEqual([], script.errors(made, card, GOODS))
        made["lines"] = {**got, "thanks": [*got["thanks"], "{who} 고마워요"]}
        self.assertTrue(script.errors(made, card, GOODS))

    def test_filled_places_are_not_doubled(self):
        """실제 AI가 쓴 '{who} 님, {item} {count}개'는 '민트님 님, 가방 2개개'로 읽힌다."""
        for kind, line in (("thanks", "{who} 님, {item} {count} 고마워요!"), ("thanks", "{who}, {item} {count}개 고마워요!"), ("tap", "{n} 분이 {item} 보셨어요."), ("welcome", "어서 오세요, {item} {price}원이에요."),
                           ("welcome", "반가워요, {item} {price}라는 점 기억해 주세요.")):
            self.assertTrue(script.wrong_line(kind, line, CARDS["host"]), line)
        for card in CARDS.values():
            self.assertEqual([], [(k, x) for k in script.POOLS for x in card["lines"][k] if script.wrong_line(k, x, card)])

    def test_monotone(self):
        self.assertTrue(check.monotone("그리고 셋이에요.", ["그리고 하나.", "그리고 둘."]))
        self.assertTrue(check.monotone("다섯 좋아요.", ["하나 좋아요.", "둘 좋아요."]))
        self.assertFalse(check.monotone("그리고 셋이에요.", ["하나.", "그리고 둘."]))

    def test_limits(self):
        self.assertEqual((300, 600, 3), (cfg()["segment"]["low_s"], cfg()["segment"]["high_s"], 3))


if __name__ == "__main__":
    unittest.main()
