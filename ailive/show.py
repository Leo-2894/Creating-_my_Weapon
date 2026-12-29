"""함께 보는 방송 하나. 서버에서 한 번만 진행하고, 접속한 모두에게 같은 한마디 묶음을 보낸다(LC-96, LC-97).

한마디가 끝날 때마다 다음 말을 고른다: 수량 알림 → 구매 감사 → 채팅 답 → (하던 이야기가 끝났으면) 돌려 보기, 잡담, 말 걸기 → 대본.
"""
import asyncio
import logging
import re
import uuid
from dataclasses import dataclass, field, replace

from . import check, motion, persona, script
from .brain import BrainDown
from .speech import Say
from .voice import flap, guess_ms

log = logging.getLogger("ailive")
USUAL = {"open": "greet", "chat": "joke", "thanks": "thanks", "stock": "low", "nudge": "quiet", "close": "close"}  # 말의 종류마다 보통 하는 상황. 나머지는 상품 소개
RANK = {"stock": 0, "thanks": 1, "answer": 2, "spin": 3, "chat": 4, "nudge": 5}
AFTER_STORY = ("spin", "chat", "nudge")  # 하던 이야기가 끝난 뒤에 한다
URGENT = ("stock", "thanks")  # 만드는 중이면 조금 기다렸다가 바로 다음에 말한다
ANGLES = ("상품을 처음 보는 손님에게 설명한다", "손님에게 가볍게 질문을 던지며 말한다", "쓰는 모습이 그려지게 말한다", "살짝 장난을 섞어 말한다", "중요한 것 하나만 또렷하게 짚어 준다")
KEEP_VOICES = 60
MOST_WAITING = 8  # 답을 기다리는 채팅의 수. 넘으면 답하지 못한 질문에 적는다
TOO_OLD_S = 90  # 이보다 오래된 채팅에는 답하지 않는다
STOCK = re.compile(r"재고|품절|매진|수량|(?:아직|지금)[^.!?]{0,8}살 수|몇 개[^.!?]{0,4}남")
PRICE = re.compile(r"^(?!.*(?:높이|길이|크기|무게|용량|두께|너비|폭|지름|시간|전력|요금|배송)).*(?:가격|얼마예|얼마에|얼마야|얼마인|비싸|비싼|깎|최저가|\d\s*원)")
QUESTION = re.compile(r"\?|나요|까요|가요|얼마|뭐|뭘|무슨|무엇|어디|언제|몇|어떻|어때|되나|돼요|인지|알려")


def with_josa(word, pair):
    """받침에 맞는 조사를 붙인다."""
    last = word.strip()[-1:] or " "
    batchim = "가" <= last <= "힣" and (ord(last) - 0xAC00) % 28 > 0 or last in "013678LMNRlmnr"
    return word + pair[0 if batchim else 1]


@dataclass
class Job:
    """생긴 일 하나에 할 말. say가 채워지면 말할 수 있다."""
    kind: str
    at: float
    say: Say | None = None
    task: asyncio.Task | None = None
    data: dict = field(default_factory=dict)


class Show:
    def __init__(self, cfg, brain, voice, send, seed=None):
        """send(dict): 접속한 모두에게 보낸다."""
        self.cfg, self.brain, self.voice, self.send, self.seed = cfg, brain, voice, send, seed
        self.motions = motion.builtin()
        self.look = lambda c: c  # 화면에 넘길 진행자의 모습. 서버가 저장한 자세와 3D를 붙인다
        self.voices = {}  # 한마디 번호 → 소리
        self.reset()

    def now(self):
        return asyncio.get_running_loop().time()

    def stamp(self, t=None):
        """화면과 맞추는 서버 시각(ms)."""
        return (self.now() if t is None else t) * 1000

    # ---- 준비 ----
    def reset(self):
        self.state = "draft"  # draft → live ⇄ paused → ended
        self.setup = {"card": None, "minutes": 5, "spin_people": self.cfg["spin"]["people"], "character": None, "products": []}
        self.script, self.approved = None, None
        self._clear()

    def _clear(self):
        self.jobs, self.queue, self.said, self.timeline, self.chats, self.sales = [], [], [], [], [], []
        self.guests = {}  # 닉네임 → 있었던 일. 방송이 끝나면 지운다
        self.unanswered, self.current, self.held = [], None, None
        self.trouble = None  # 방송이 저절로 멈춘 까닭
        self.tasks, self.runner = set(), None
        self.told = {}  # 이야기 번호 → 끝까지 말한 시각들
        self.telling = None  # 지금 말하는 이야기
        self.turn = True  # 꼭 할 이야기가 밀렸을 때 채팅에 답할 차례인가
        self.lines_of = {}  # 이야기 번호 → 그때 한 말
        self.warned = set()
        self.chats_in_row, self.thanked_at, self.last_chat, self.nudged_at = 0, -1e9, 0.0, -1e9
        self.started = self.end_at = None
        self.plain_at = {}
        self.spins, self.spun_at, self.spun = {}, -1e9, None  # 상품 → {누가: 언제}, 마지막으로 말한 때, 이어서 설명할 상품
        self.extra = None  # 말이 모자랄 때 바로 할 승인된 문장. 소리까지 만들어 둔다
        self.wake = asyncio.Event()
        self.skip = asyncio.Event()

    @property
    def products(self):
        return self.setup["products"]

    def product(self, pid):
        return next((p for p in self.products if p["id"] == pid), None)

    def approve(self, digest):
        """진행자가 본 대본과 지금 대본이 같을 때만 승인한다."""
        if not self.script:
            raise ValueError("대본을 먼저 만들어 주세요.")
        if self.state != "draft" or digest != script.digest(self.script):
            raise ValueError("대본이 바뀌었습니다. 다시 읽고 승인하세요.")
        if wrong := script.errors(self.script, self.card, self.products):
            raise ValueError("\n".join(wrong))
        self.approved = digest

    @property
    def ready(self):
        return bool(self.script) and self.approved == script.digest(self.script)

    # ---- 시작, 멈춤, 끝 ----
    def start(self):
        if self.state != "draft":
            raise ValueError("이미 시작한 방송입니다.")
        if not self.ready:
            raise ValueError("승인한 대본이 있어야 시작할 수 있습니다.")
        self._clear()
        self.lines = persona.Lines(self.card, self.seed)
        self.facts = {k: v for p in self.products for k, v in script.facts(p).items()}
        self.system = persona.system(self.card, self.facts, self.motions)
        self.moves = motion.Picker(self.motions, self.seed)
        self.state, self.started = "live", self.now()
        self.began = self.last_chat = self.started
        self.end_at = self.started + self.setup["minutes"] * 60
        self.brain.money.start(self.started)
        self.runner = asyncio.create_task(self._run())
        self._spawn(self._write_ahead())
        self.tell_state()

    def pause(self):
        if self.state != "live":
            raise ValueError("켜져 있는 방송이 아닙니다.")
        self.state, self.paused_at = "paused", self.now()
        self.current = None
        self.skip.set()  # 하던 말을 바로 끊는다
        self.tell_state()

    def resume(self):
        if self.state != "paused":
            raise ValueError("멈춘 방송이 아닙니다.")
        away = self.now() - self.paused_at
        for name in ("started", "end_at", "last_chat", "thanked_at", "nudged_at", "spun_at"):  # 멈춘 시간은 방송 시간이 아니다
            setattr(self, name, getattr(self, name) + away)
        self.told = {k: [t + away for t in v] for k, v in self.told.items()}
        for j in self.jobs:
            j.at += away
        self.state = "live"
        self.wake.set()
        self.tell_state()

    def finish(self):
        """진행자가 끝내거나 마치는 말까지 끝났다. 하던 말도 바로 끊는다."""
        if self.state not in ("live", "paused"):
            raise ValueError("켜져 있는 방송이 아닙니다.")
        self.state, self.current = "ended", None
        for j in self.jobs:
            if j.kind == "answer":
                self._missed(j.data["chats"][0][1])
        for t in [*self.tasks, self.runner]:
            if t is not asyncio.current_task():
                t.cancel()
        for row in self.timeline:  # 손님에게 한 말은 시각만 남기고, 이야기에서 부른 이름은 가린다
            row["text"] = "" if row["kind"] in ("thanks", "answer", "chat") else re.sub("|".join(re.escape(f"{g}님") for g in self.guests) or r"(?!)", "○○님", row["text"])
        self.guests, self.chats, self.jobs, self.queue, self.said = {}, [], [], [], []
        self.lines_of, self.extra = {}, None
        self.voices.clear()
        self.tell_state()

    def summary(self):
        sold = {}
        for s in self.sales:
            row = sold.setdefault(s["product"], {"name": self.product(s["product"])["name"], "qty": 0, "won": 0})
            row["qty"] += s["qty"]
            row["won"] += s["qty"] * self.product(s["product"])["price"]
        return {"sold": list(sold.values()), "unanswered": self.unanswered}

    def view(self):
        """방금 들어온 사람에게 보내는 지금의 모습."""
        out = {"t": "state", "state": self.state, "now": self.stamp(), "minutes": self.setup["minutes"], "card": self.card["name"] if self.setup["card"] else None,
               "character": self.look(self.setup["character"]), "products": [{k: p.get(k) for k in ("id", "name", "price", "stock", "photos", "model")} for p in self.products],
               "current": self.current, "chats": self.chats[-50:], "ends": self.stamp(self.end_at) if self.end_at else None}
        if self.state == "ended":
            out["summary"] = self.summary()
        return out

    def tell_state(self):
        self.send(self.view())

    def _spawn(self, coro):
        t = asyncio.create_task(coro)
        self.tasks.add(t)

        def done(t):
            self.tasks.discard(t)
            if not t.cancelled() and t.exception():
                log.error("방송 일이 실패함: %s", type(t.exception()).__name__, exc_info=t.exception())
        t.add_done_callback(done)
        return t

    # ---- 손님이 한 일 ----
    def chat(self, who, text):
        if self.state != "live" or not (text := check.tidy(text)[:200]):
            return
        who, now, dirty = check.nick(who), self.now(), check.dirty(text)
        msg = {"id": uuid.uuid4().hex[:8], "nick": who, "text": check.mask(text)}
        self.chats.append(msg)
        self.send({"t": "chat", **msg})
        self.last_chat = now
        if dirty:
            return  # 욕이 든 말에는 답하지 않는다
        # 10초 안의 같은 질문은 묶는다
        for j in self.jobs:
            if j.kind in ("answer", "chat") and now - j.at < self.cfg["group_s"] and check.same(j.data["chats"][0][1], text) > 0.8 \
                    and re.findall(r"\d+", j.data["chats"][0][1]) == re.findall(r"\d+", text):
                j.data["chats"].append((who, text))
                j.data["ids"].append(msg["id"])
                if j.say:
                    j.say.reply = j.data["ids"]
                return
        if sum(j.kind in ("answer", "chat") for j in self.jobs) >= MOST_WAITING:
            self._missed(text)
            return
        job = Job("answer", now, data={"chats": [(who, text)], "ids": [msg["id"]]})
        self.jobs.append(job)
        job.task = self._spawn(self._answer(job))

    def spin(self, who, pid):
        """손님이 3D 상품을 돌려 봤다. who는 접속마다 다른 번호일 뿐 누구인지 모른다."""
        rule, now, p = self.cfg["spin"], self.now(), self.product(pid)
        if self.state != "live" or not p or not p["model"] or not p["stock"]:
            return
        seen = self.spins.setdefault(pid, {})
        seen[who] = now
        for w in [w for w, t in seen.items() if now - t > rule["within_s"]]:
            del seen[w]
        if len(seen) < self.setup["spin_people"] or now - self.spun_at < rule["every_s"]:
            return
        self.spun_at = now
        job = Job("spin", now)
        self.jobs.append(job)
        job.task = self._spawn(self._line(job, Say("spin", self.lines.line("spin", item=p["name"], n=len(seen)), "surprised", "intro", pid, "turn")))
        self.spun = pid

    async def _line(self, job, say):
        job.say = await self._voice(say)
        self.wake.set()

    def buy(self, who, pid, qty):
        """모의 구매. 남은 수량은 여기서만 줄인다."""
        p = self.product(pid)
        if self.state != "live" or not p:
            raise ValueError("지금은 살 수 없습니다.")
        if type(qty) is not int or not 1 <= qty <= 10:
            raise ValueError("한 번에 1개부터 10개까지 살 수 있습니다.")
        if p["stock"] < qty:
            raise ValueError("다 팔렸습니다." if not p["stock"] else f"{p['stock']}개 남았습니다.")
        who, before = check.nick(who), p["stock"]
        p["stock"] -= qty
        self.sales.append({"product": pid, "qty": qty})
        self._guest(who)["산 것"].append(f"{p['name']} {qty}개")
        self.send({"t": "sale", "nick": who, "product": pid, "name": p["name"], "qty": qty, "stock": p["stock"]})
        if p["stock"] == 0:
            self.jobs = [j for j in self.jobs if not (j.kind == "stock" and j.data["product"] == pid)]
            self._stock(pid, "soldout")
        elif p["stock"] <= self.cfg["low_stock"] < before:
            self._stock(pid, "low")
        job = next((j for j in self.jobs if j.kind == "thanks"), None)
        if job:
            job.data["sales"].append((who, p, qty))
            if job.task.done():
                job.task = self._spawn(self._thank(job))
        else:
            self._thanks([(who, p, qty)])

    def _missed(self, text, sure=False):
        """답하지 못한 질문으로 남긴다. 인사와 잡담은 적지 않는다."""
        if (sure or QUESTION.search(text)) and (text := check.mask(text)) not in self.unanswered and len(self.unanswered) < 200:
            self.unanswered.append(text)

    def _quiet(self):
        """채팅이 조용하면 먼저 말을 건다."""
        now = self.now()
        if self.state == "live" and now - self.last_chat >= self.cfg["quiet_s"] and now - self.nudged_at >= self.cfg["nudge_every_s"] and now < self.end_at - 30:
            self.nudged_at = now
            job = Job("nudge", now)
            self.jobs.append(job)
            job.task = self._spawn(self._line(job, Say("nudge", self.lines.line("nudge"), "relaxed", "quiet", self.queue[0].product if self.queue else self.products[0]["id"])))

    def _guest(self, who):
        if who == "손님":  # 이름을 적지 않은 사람들을 한 사람으로 기억하지 않는다
            return {"한 말": [], "들은 답": [], "산 것": []}
        return self.guests.setdefault(who, {"한 말": [], "들은 답": [], "산 것": []})

    # ---- 할 말 만들기 ----
    async def _voice(self, say):
        v = self.card["voice"]
        say.audio, say.ms, say.mouth = await self.voice.speak(say.text, v["name"], v["speed"])
        say.id = uuid.uuid4().hex[:12]
        return say

    def _stock(self, pid, line):
        p = self.product(pid)
        job = Job("stock", self.now(), data={"product": pid})
        self.jobs.append(job)

        async def make():
            left = p["stock"]
            text = self.lines.line(line, item=p["name"], item_i=with_josa(p["name"], "이가"), n=left)
            say = Say("stock", text, "surprised" if line == "low" else "happy", "low" if line == "low" else "thanks", pid)
            job.data["left"] = left
            job.say = await self._voice(say)
            self.wake.set()
        job.data["make"] = make
        job.task = self._spawn(make())

    def _thanks(self, sales):
        job = Job("thanks", self.now(), data={"sales": sales, "named": 0})
        self.jobs.append(job)
        job.task = self._spawn(self._thank(job))

    async def _thank(self, job):
        """산 사람이 늘면 다시 만든다. 그동안에도 앞서 만든 말은 할 수 있게 둔다."""
        while job.data["named"] < (n := len(job.data["sales"])):
            job.say = await self._voice(self._thank_line(job.data["sales"][:n]))
            job.data["named"] = n
            self.wake.set()

    def _thank_line(self, sales):
        names = list(dict.fromkeys(check.call(w) for w, _, _ in sales))
        who = ", ".join(names[:3]) + (f" 외 {len(names) - 3}분" if len(names) > 3 else "")
        goods = list(dict.fromkeys(p["name"] for _, p, _ in sales))
        item = goods[0] if len(goods) == 1 else f"{goods[0]} 등 상품"
        text = self.lines.line("thanks", who=who, item=item, count=f"{sum(q for _, _, q in sales)}개")
        return Say("thanks", text, "happy", "thanks", sales[-1][1]["id"])

    def _bad(self, text, *names, heard="", fresh=True):
        """말하면 안 되는 까닭. 없으면 빈 글. fresh: 이미 한 말과 달라야 하는가."""
        out = check.problems(text, list(self.facts.values()), self.card, [*self.guests, *names], heard)
        return out[0] if out else check.copied(text, self.card, self.said[-150:] if fresh else []) or ""

    async def _verified(self, text, asked=""):
        """상품 정보에 없는 말을 사실처럼 했는지 예비 모델이 한 번 더 본다. 볼 수 없으면 None이고, 말하지 않는다."""
        try:
            got, _ = await self.brain.ask(persona.VERIFY, persona.verify(self.facts.values(), asked, text), limit=80, note="확인", role="backup")
            return got.get("ok") is not False
        except BrainDown:
            return None

    async def _answer(self, job):
        who, text = job.data["chats"][0]
        guest = self._guest(who)
        memory = {"닉네임": who, **{k: v[-3:] for k, v in guest.items() if v}} if any(guest.values()) else "처음 온 손님"
        shown = self.product((self.current or {}).get("product")) or self.products[0]
        got, final = None, None
        for _ in range(0 if STOCK.search(text) else 2):  # 남은 수량은 상품 정보가 아니라 코드가 안다
            try:
                examples = self.lines.examples(("인사", "질문 답", "모르는 질문", "장난", "위로"), 5)
                got, role = await self.brain.ask(self.system, persona.answer(job.data["chats"][:1], self.said[-4:], memory, examples, shown), note="답")
            except BrainDown:
                break
            line = " ".join(check.sentences(str(got.get("text") or ""))[:2]).replace("손님님", "손님")
            if got.get("kind") == "skip":
                self._drop(job)
                return
            if got.get("known") is False:
                final = "unknown"
                break
            cited = got.get("facts") if isinstance(got.get("facts"), list) else []
            heard = "\n".join([*guest["한 말"], text])
            why = self._bad(line, *(n for n, _ in job.data["chats"]), heard=heard, fresh=got.get("kind") != "question") or ("근거를 대지 않음" if got.get("kind") == "question" and not any(str(c) in self.facts for c in cited) else "")
            seen = None if why else await self._verified(line, text)
            if why or seen is not None:
                self.brain.checked(role, not why and seen)
            why = why or ("" if seen else "정보에 없는 말")
            if not why:
                final = line
                break
        got = got if isinstance(got, dict) else {}
        kind = got.get("kind")
        p = self.product(got.get("product")) or shown
        if kind == "view":
            view = got.get("view") if got.get("view") in ("back", "turn") else "turn"
            job.say = Say("answer", self.lines.line("back" if p["model"] else "noback", item=p["name"]), "happy" if p["model"] else "sad", "intro", p["id"], view if p["model"] else "front")
        elif final in (None, "unknown"):
            if final is None and kind != "question" and not QUESTION.search(text) and not PRICE.search(text) and not STOCK.search(text):
                self._drop(job)  # 인사와 잡담에 "모르겠어요"라고 하지 않는다. 할 말이 없으면 넘긴다
                return
            if STOCK.search(text):
                p = next((x for x in self.products if x["name"] in text or x["name"].split()[-1] in text), p)
                job.say = Say("answer", f"{check.call(who)}, " + self.lines.line("low" if p["stock"] else "soldout", item=p["name"], item_i=with_josa(p["name"], "이가"), n=p["stock"]), "neutral", "low", p["id"])
            elif final is None and PRICE.search(text):  # 값은 AI 없이도 코드가 답한다
                p = next((x for x in self.products if x["name"] in text), p)
                job.say = Say("answer", self.lines.line("price", who=check.call(who), item=p["name"], price=f"{p['price']:,}원"), "neutral", "price", p["id"])
            else:
                self._missed(text, sure=True)
                job.say = Say("answer", f"{check.call(who)}, " + self.lines.line("unknown"), "sad", "unknown", p["id"])
        else:
            job.kind = "chat" if kind == "chat" else "answer"
            job.say = Say(job.kind, final, got.get("face"), got.get("motion"), p["id"])
        say, job.say = job.say, None
        say.reply = job.data["ids"]
        guest["한 말"].append(text)
        guest["들은 답"].append(say.text)
        job.say = await self._voice(say)
        self.wake.set()

    def _drop(self, job):
        if job in self.jobs:
            self.jobs.remove(job)
        self.wake.set()

    # ---- 대본을 미리 말로 만들기 ----
    def _due(self):
        """(이번 10분 안에 아직 다 말하지 않은 꼭 할 이야기, 남은 시간이 모자란가)"""
        now, every = self.now(), self.cfg["must_every_s"]
        block = self.started + (now - self.started) // every * every
        due = [t for t in self.script["topics"] if t["must"] and (self.product(t["product"]) or {}).get("stock") and not any(x >= block for x in self.told.get(t["id"], []))]
        return due, bool(due) and min(block + every, self.end_at) - now < 60 * len(due) + 30

    def _order(self):
        """다음에 할 이야기. 꼭 할 이야기는 10분마다 다시 하고, 끝나기 전에 모두 한다."""
        waiting = {s.topic for s in self.queue} | {self.telling}  # 말하는 중인 것도 곧 다 한 이야기다
        topics = [t for t in self.script["topics"] if (self.product(t["product"]) or {}).get("stock") and t["id"] not in waiting]
        if not topics:
            return None
        due, short = self._due()
        due = [t for t in due if t["id"] not in waiting]
        if due and (short or not self.told and not self.queue):
            return due[0]
        if self.spun and (about := [t for t in topics if t["product"] == self.spun]):  # 많이 돌려 본 상품을 이어서 설명한다
            self.spun = None
            return min(about, key=lambda t: self.told.get(t["id"], [0])[-1])
        fresh = [t for t in topics if t["id"] not in self.told]
        return fresh[0] if fresh else due[0] if due else min(topics, key=lambda t: self.told[t["id"]][-1])

    def _near(self):
        """바로 앞에 한 두 이야기, 지금 하는 것, 줄에 있는 것, 곧 할 꼭 할 이야기."""
        return {*sorted(self.told, key=lambda t: self.told[t][-1])[-2:], self.telling, *(s.topic for s in self.queue), *(t["id"] for t in self._due()[0])}

    def _better_plain(self):
        """대신할 말이 방금 한 이야기와 겹치고, 겹치지 않는 다른 이야기가 있는가."""
        near = self._near()
        return self.extra.topic in near and any(t["id"] not in near and self.product(t["product"])["stock"] for t in self.script["topics"])

    def _make_room(self):
        """시간이 모자라면 꼭 할 이야기보다 앞에 있는, 아직 시작하지 않은 다른 이야기를 줄에서 뺀다. 나중에 다시 고를 수 있다."""
        due, short = self._due()
        if not short:
            return
        due, line = {t["id"] for t in due}, [s.topic for s in self.queue]
        ahead = line if due - {*line, self.telling} else line[:max((i for i, t in enumerate(line) if t in due), default=0)]
        out = ({s.topic for s in self.queue if s.first} & {*ahead}) - due
        for s in [s for s in self.queue if s.topic in out]:
            self.queue.remove(s)
            self.lines_of[s.topic].remove(s.text)  # 하지 않은 말이다

    async def _story(self, topic):
        """이야기 하나를 한마디 묶음들로. AI가 안 되면 승인된 문장으로."""
        p, before = self.product(topic["product"]), self.lines_of.get(topic["id"], [])
        says = []
        try:
            guests = {k: v["한 말"][-1] for k, v in list(self.guests.items())[-3:] if v["한 말"]}
            count = sum(map(len, self.told.values())) + len({s.topic for s in self.queue})
            got, role = await self.brain.ask(self.system, persona.story(topic, p, self.said[-5:] + [s.text for s in self.queue], before[-4:], ANGLES[count % len(ANGLES)],
                                                                         self.lines.examples(("장난", "질문 답", "조용할 때"), 3), guests), limit=420, note="이야기")
            given = got.get("says") if isinstance(got.get("says"), list) else []
            for s in [s for s in given if isinstance(s, dict)][:3]:
                text = " ".join(check.sentences(str(s.get("text") or ""))[:2])
                if text and not self._bad(text) and await self._verified(text):
                    says.append(Say("script", text, s.get("face"), s.get("motion"), p["id"]))
            self.brain.checked(role, bool(says))
        except BrainDown:
            pass
        price = f"{p['price']:,}원"
        if topic["must"] and any(price in x for x in topic["lines"]) and not any(price in s.text for s in says):
            says = []  # 꼭 할 말(가격)이 빠졌다
        if not says:
            says = self._plain(topic)
        says[0].first = says[-1].last = True
        for s in says:
            s.topic = topic["id"]
        return says

    def _plain(self, topic):
        faces = ("happy", "relaxed", "neutral")
        return [Say("script", x, faces[i % 3], "price" if PRICE.search(x) else "intro", topic["product"]) for i, x in enumerate(topic["lines"])]

    async def _write_ahead(self):
        """다음 말을 미리 만들어 둔다."""
        while self.state in ("live", "paused"):
            try:
                await self._write_some()
            except Exception:  # 하나가 잘못돼도 다음 이야기는 만든다
                log.exception("이야기를 만들지 못함")
                await asyncio.sleep(1)

    async def _write_some(self):
        self._make_room()
        if self.state == "live" and (self.extra is None or self._better_plain()):
            self.extra = await self._voice(self._plain_next())
        elif self.state == "live" and len(self.queue) < self.cfg["ahead"] and (topic := self._order()):
            says = await self._story(topic)
            self.lines_of.setdefault(topic["id"], []).extend(s.text for s in says)
            for s in says:
                self.queue.append(await self._voice(s))
                self.wake.set()
        else:
            self._quiet()
            await asyncio.sleep(0.2)

    # ---- 진행 ----
    async def _run(self):
        try:
            opens = [Say("open", x, "happy", "greet", self.products[0]["id"], first=True, last=True) for i, x in enumerate(self.script["open"])]
            await asyncio.wait([self._spawn(self._voice(s)) for s in opens], timeout=self.cfg["wait_urgent_s"])
            opens = [s if s.id else self._silent(replace(s)) for s in opens]
            closing = [Say("close", x, "relaxed", "close") for x in self.script["close"]]
            making = [self._spawn(self._voice(s)) for s in closing]
            for s in opens:
                await self._say(s)
            if making:
                await asyncio.wait(making, timeout=self.cfg["wait_urgent_s"])
            closing = [s if s.id else self._silent(replace(s)) for s in closing]
            length = sum(s.ms + self.cfg["gap_ms"] for s in closing) / 1000
            while self.now() < self.end_at - length and any(p["stock"] for p in self.products):
                await self._say(await self._next())
            late = min(self.now(), self.end_at) + 20
            while self.now() < late and any(j.kind in URGENT for j in self.jobs):  # 마지막에 산 사람에게도 인사한다
                await self._say(await self._next())
            for s in closing:
                await self._say(s)
            self.finish()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.exception("방송이 멈췄다")
            self.trouble = f"오류가 나서 방송이 끝났습니다({type(e).__name__}). 자세한 까닭은 서버를 켠 창에 있습니다."
            self.finish()

    async def _next(self):
        try:
            return await self._pick()
        except Exception:
            log.exception("다음 말을 고르지 못함")
            return self._silent(self._plain_next())

    def _best(self):
        """지금 말할 수 있는 일 가운데 가장 앞선 것. 더 급한 일을 만드는 중이면 '기다림'."""
        now, story_over = self.now(), not self.queue or self.queue[0].first
        hold = bool(self.queue) and not self.turn and self._due()[1]  # 시간이 모자라면 꼭 할 이야기 하나에 답 하나씩만 한다
        for j in [j for j in self.jobs if j.kind in ("answer", "chat") and now - j.at > TOO_OLD_S]:
            j.task.cancel()
            self.jobs.remove(j)
            self._missed(j.data["chats"][0][1])
        for j in [j for j in self.jobs if not j.say and j.task and j.task.done()]:  # 만들다 실패한 일을 기다리지 않는다
            self.jobs.remove(j)
            if j.kind in ("answer", "chat"):
                self._missed(j.data["chats"][0][1])
        for j in sorted(self.jobs, key=lambda j: (RANK[j.kind], j.at)):
            if j.kind == "thanks" and now - self.thanked_at < self.cfg["group_s"] and now < self.end_at - 15 and any(p["stock"] for p in self.products):
                continue  # 방금 인사했으면 10초 동안 산 사람을 모은다
            if j.kind == "nudge" and self.last_chat > j.at:
                self.jobs.remove(j)  # 그사이 채팅이 왔다
                continue
            if hold and j.kind not in URGENT:
                continue
            if j.kind in AFTER_STORY and (not story_over or j.kind == "chat" and self.chats_in_row >= 2):
                continue
            if j.say:
                return j
            if j.kind in URGENT:
                return "기다림"
        return None

    async def _pick(self):
        until = self.now() + self.cfg["wait_urgent_s"]
        while True:
            best = self._best()
            if isinstance(best, Job):
                if best.kind == "stock" and best.data["left"] != self.product(best.data["product"])["stock"]:
                    best.say = None  # 말하기 전에 수량이 또 바뀌었다
                    best.task = self._spawn(best.data["make"]())
                    continue
                self.jobs.remove(best)
                self.chats_in_row = self.chats_in_row + 1 if best.kind == "chat" else 0
                self.turn = self.turn and best.kind in URGENT
                if best.kind == "thanks":
                    self.thanked_at = self.now()
                    best.task.cancel()
                    if rest := best.data["sales"][best.data["named"]:]:  # 아직 부르지 못한 사람은 다음 감사에
                        self._thanks(rest)
                return best.say
            if best is None or self.now() >= until:
                break
            await self._nap(until - self.now())
        self.chats_in_row = 0
        while self.queue:
            s = self.queue.pop(0)
            if self.product(s.product)["stock"]:  # 다 팔린 상품은 권하지 않는다
                return s
        # 미리 만든 말이 없다. 승인된 문장으로 바로 이어 간다. 그 소리도 없으면 브라우저가 읽는다
        s, self.extra = self.extra, None
        return s if s and self.product(s.product)["stock"] else self._silent(self._plain_next())

    def _silent(self, say):
        say.ms = guess_ms(say.text)
        say.audio, say.mouth, say.id = None, flap(say.ms), uuid.uuid4().hex[:12]
        return say

    def _plain_next(self):
        """승인된 문장을 차례로 하나씩."""
        topics = [t for t in self.script["topics"] if self.product(t["product"])["stock"]] or self.script["topics"]
        near = self._near()
        # 곧 할 이야기와 겹치지 않게, 덜 쓴 것 가운데 조금 전에 한 것부터 고른다
        topic = min([t for t in reversed(topics) if t["id"] not in near] or topics, key=lambda t: (self.plain_at.get(t["id"], 0), -self.told.get(t["id"], [0])[-1]))
        n = self.plain_at[topic["id"]] = self.plain_at.get(topic["id"], 0) + 1
        s = self._plain(topic)[(n - 1) % len(topic["lines"])]
        s.topic = topic["id"]
        return s

    async def _nap(self, seconds):
        """seconds만큼, 또는 새 소식이 올 때까지 기다린다."""
        self.wake.clear()
        try:
            await asyncio.wait_for(self.wake.wait(), max(0.01, seconds))
        except TimeoutError:
            pass

    async def _say(self, s):
        """모두에게 보내고 말이 끝날 때까지 기다린다. 멈추면 끊고, 다시 시작하면 그 말을 처음부터 한다."""
        move = self.moves.pick(s.motion, USUAL.get(s.kind, "intro"))
        while True:
            while self.state == "paused":
                await self._nap(3600)
            self.skip.clear()
            at = self.now() + self.cfg["gap_ms"] / 1000
            self.voices[s.id] = s.audio
            self.telling = s.topic
            while len(self.voices) > KEEP_VOICES:
                self.voices.pop(next(iter(self.voices)))
            self.current = s.bundle(self.stamp(at), move)
            self.send({"t": "say", **self.current})
            row = {"at": round(at - self.began, 2), "s": s.ms / 1000, "kind": s.kind, "topic": s.topic, "text": s.text, "view": s.view, "when": move["when"], "motion": move["id"]}
            self.timeline.append(row)
            try:
                await asyncio.wait_for(self.skip.wait(), at + s.ms / 1000 - self.now())
            except TimeoutError:
                break
            row["cut"] = True
            self.current = None
        self.said.append(s.text)
        self.telling = None
        if s.last and s.topic:
            self.told.setdefault(s.topic, []).append(self.now())
            self.turn = True

    @property
    def card(self):
        return self.setup["card"]


def dump(show):
    """진행자 화면에 보일 금액과 상태."""
    m, now = show.brain.money, show.now()
    return {"t": "cost", "usd": round(m.usd, 4), "per_hour": round(m.per_hour(now), 2) if show.state == "live" else None, "calls": m.calls,
            "tokens": m.tokens, "role": show.brain.role(), "why": show.brain.why, "stopped": m.spent(), "voice": show.voice.ok, "total": round(m.total, 4)}


