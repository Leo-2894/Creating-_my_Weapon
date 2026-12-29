"""함께 보는 방송 하나. 서버에서 한 번만 진행하고, 접속한 모두에게 같은 한마디 묶음을 보낸다(LC-96, LC-97).

한마디가 끝날 때마다 다음 말을 고른다: 수량 알림 → 구매 감사 → 질문 답 → (하던 이야기가 끝났으면) 돌려 보기, 채팅 반응, 말 걸기 → 대본.
질문 버튼으로 받은 질문(answer)은 버리지 않고 받은 순서대로 모두 답한다. 일반 채팅(chat)에는 여유가 있을 때만 반응한다(LC-101).
"""
import asyncio
import logging
import math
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
MOST_WAITING = 3  # 반응을 기다리는 일반 채팅의 수. 넘으면 반응하지 않는다
TOO_OLD_S = 90  # 이보다 오래된 일반 채팅에는 반응하지 않는다
THINK_AHEAD = 3  # 미리 답을 만들어 둘 질문의 수. 질문이 몰려도 대본을 만들 차례가 온다
WHO = "○○"  # 정해 둔 문장에서 부를 이름이 들어갈 자리
STOCK = re.compile(r"^(?!.*(?:제한|재입고|다시 들어|들어오|한 사람|한 명|1인|최대)).*(?:재고|품절|매진|수량|(?:아직|지금)[^.!?]{0,8}살 수|몇 개[^.!?]{0,4}남)")
PRICE = re.compile(r"^(?!.*(?:높이|길이|크기|무게|용량|두께|너비|폭|지름|시간|전력|요금|배송)).*(?:가격|얼마예|얼마에|얼마야|얼마인|비싸|비싼|깎|최저가|\d\s*원)")
QUESTION = re.compile(r"\?|나요|까요|가요|얼마|뭐|뭘|무슨|무엇|어디|언제|몇|어떻|어때|되나|돼요|인지|알려")


def with_josa(word, pair):
    """받침에 맞는 조사를 붙인다."""
    last = word.strip()[-1:] or " "
    batchim = "가" <= last <= "힣" and (ord(last) - 0xAC00) % 28 > 0 or last in "013678LMNRlmnr"
    return word + pair[0 if batchim else 1]


def calls(names):
    """여러 사람을 함께 부르는 말."""
    names = list(dict.fromkeys(map(check.call, names)))
    return ", ".join(names[:3]) + (f" 외 {len(names) - 3}분" if len(names) > 3 else "")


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
        self.by_ai = lambda url: False  # AI가 사진으로 만든 3D인가
        self.motions_of = lambda c: []  # 이 캐릭터에 맞게 만든 모션. 서버가 붙인다
        self.voice_of = lambda c: None  # 저장한 캐릭터의 목소리. 서버가 붙인다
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
        self.turn = True  # 꼭 할 이야기가 밀렸을 때 채팅에 답할 차례인가
        self.lines_of = {}  # 이야기 번호 → 그때 한 말
        self.warned = set()
        self.chats_in_row, self.thanked_at, self.last_chat, self.nudged_at = 0, -1e9, 0.0, -1e9
        self.started = self.end_at = None
        self.plain_at = {}
        self.spins, self.spun_at, self.spun = {}, -1e9, None  # 상품 → {누가: 언제}, 마지막으로 말한 때, 이어서 설명할 상품
        self.extra = None  # 말이 모자랄 때 바로 할 승인된 문장. 소리까지 만들어 둔다
        self.sent = {}  # 누가(브라우저마다 다른 번호) → {"chat": 언제, "ask": 언제}
        self.last_call = False  # 질문을 더 받지 않고 받은 질문에 마저 답하는 중인가
        self.telling = None  # 지금 하는 말. 멈춘 동안에도 남는다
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
        if not self.voice_name:
            raise ValueError("캐릭터의 목소리를 골라 주세요.")
        self._clear()
        self.lines = persona.Lines(self.card, self.seed)
        self.facts = {k: v for p in self.products for k, v in script.facts(p).items()}
        motions = [*self.motions, *self.motions_of(self.setup["character"])]
        self.system = persona.system(self.card, self.facts, motions)
        self.moves = motion.Picker(motions, self.seed)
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
        if self.telling and self.telling.ask:  # 답하던 중에 끝냈다
            self._missed(self.telling.ask["text"], sure=True)
        for j in self._asks():
            self._missed(j.data["chats"][0][1], sure=True)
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
               "character": self.look(self.setup["character"]), "products": [{**{k: p.get(k) for k in ("id", "name", "price", "stock", "photos", "model", "demo")}, "ai": self.by_ai(p.get("model"))} for p in self.products],
               "current": self.current, "chats": self.chats[-50:], "ends": self.stamp(self.end_at) if self.end_at else None,
               "asks_until": self.stamp(self.end_at - self.cfg["ask_stop_s"]) if self.end_at else None}
        if self.state == "ended":
            out["summary"] = self.summary()
        return out

    def set_model(self, pid, url):
        """방송 중에 상품의 3D를 바꾼다. 하던 말은 그대로 두고 상품 그림만 바꾸게 알린다."""
        self.product(pid)["model"] = url
        self.send({"t": "model", "product": pid, "model": url, "ai": self.by_ai(url)})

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
    def _left(self, who, kind):
        """다시 보낼 수 있을 때까지 남은 시간(초). who를 모르면 세지 않는다."""
        return self.sent.get(who, {}).get(kind, -1e9) + self.cfg[f"{kind}_every_s"] - self.now()

    def _post(self, name, text, ask=False):
        """채팅창에 올린다."""
        self.last_chat = self.now()
        msg = {"id": uuid.uuid4().hex[:8], "nick": name, "text": check.mask(text), "ask": ask}
        self.chats.append(msg)
        self.send({"t": "chat", **msg})
        return msg["id"]

    def _join(self, job, name, text, mid, who):
        """같은 말을 한 사람을 이미 있는 일에 더한다."""
        for key, value in (("chats", (name, text)), ("ids", mid), ("who", who)):
            job.data[key].append(value)
        if job.data.get("base") and job.task.done():
            job.task = self._spawn(self._name(job))

    def _job(self, kind, name, text, mid, who):
        job = Job(kind, self.now(), data={"chats": [(name, text)], "ids": [mid], "who": [who], "shown": self._shown()})
        self.jobs.append(job)
        return job

    def _shown(self):
        return (self.product((self.current or {}).get("product")) or self.products[0])["id"]

    def chat(self, name, text, who=None):
        """일반 채팅. 여유 있을 때만 말로 반응한다. 받지 않으면 까닭을 돌려준다."""
        if self.state != "live" or not (text := check.tidy(text)[:200]):
            return "방송 중에만 채팅할 수 있어요." if self.state != "live" else "채팅을 적어 주세요."
        if (left := self._left(who, "chat")) > 0:
            return f"채팅은 {math.ceil(left)}초 뒤에 보낼 수 있어요."
        if who is not None:
            self.sent.setdefault(who, {})["chat"] = self.now()
        name, now = check.nick(name), self.now()
        mid = self._post(name, text)
        if check.dirty(text):
            return None  # 욕이 든 말에는 반응하지 않는다
        waiting = [j for j in self.jobs if j.kind == "chat"]
        for j in waiting:  # 10초 안의 같은 말은 묶는다
            first = j.data["chats"][0][1]
            if now - j.at < self.cfg["group_s"] and check.same(first, text) > 0.8 and re.findall(r"\d+", first) == re.findall(r"\d+", text):
                self._join(j, name, text, mid, who)
                return None
        if self._asks() or self.last_call or len(waiting) >= MOST_WAITING:
            self._missed(text)
            return None
        job = self._job("chat", name, text, mid, who)
        job.task = self._spawn(self._answer(job))
        return None

    def ask(self, name, text, who=None):
        """질문 버튼으로 보낸 질문. 받으면 반드시 말로 답한다. 받지 않으면 까닭을 돌려주고 시간도 세지 않는다."""
        if self.state != "live":
            return "방송 중에만 질문할 수 있어요."
        if not (text := check.tidy(text)[:200]):
            return "질문을 적어 주세요."
        if self.last_call or self.now() >= self.end_at - self.cfg["ask_stop_s"]:
            return "곧 방송을 마쳐서 질문을 더 받지 않아요."
        if (left := self._left(who, "ask")) > 0:
            return f"질문은 {math.ceil(left)}초 뒤에 보낼 수 있어요."
        if check.dirty(text):
            return "욕이 든 질문은 받지 않아요. 고쳐서 다시 보내 주세요."
        if who is not None:
            self.sent.setdefault(who, {})["ask"] = self.now()
        name = check.nick(name)
        mid = self._post(name, text, ask=True)
        same = next((j for j in self._asks() if j.data["shown"] == self._shown() and check.same_ask(j.data["chats"][0][1], text)), None)
        if same:
            self._join(same, name, text, mid, who)
        else:
            self._job("answer", name, text, mid, who)
            self._think_ahead()
        return None

    def _asks(self):
        """답을 기다리는 질문. 받은 순서다."""
        return [j for j in self.jobs if j.kind == "answer"]

    def _think_ahead(self):
        for j in self._asks()[:THINK_AHEAD]:
            if not j.task:
                j.task = self._spawn(self._answer(j))

    def me(self, who):
        """한 사람에게만 보내는 것: 다시 보낼 수 있는 시각과 자기 질문의 순서."""
        return {"t": "me", **{f"{k}_at": self.stamp(self.now() + max(0, self._left(who, k))) for k in ("chat", "ask")},
                "waiting": [{"text": check.mask(text), "ahead": i} for i, j in enumerate(self._asks()) for w, (_, text) in zip(j.data["who"], j.data["chats"], strict=True) if w == who]}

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
        """답하지 못한 질문으로 남긴다. 일반 채팅의 인사와 잡담은 적지 않는다."""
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
        say.audio, say.ms, say.mouth = await self.voice.speak(say.text, self.voice_name, self.card["voice"]["speed"])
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
        who = calls(w for w, _, _ in sales)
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
        """답을 만들고 부를 이름을 붙인다. 질문은 무슨 일이 있어도 정해 둔 문장으로라도 답한다."""
        try:
            base = await self._think(job)
        except Exception:
            log.exception("답을 만들지 못함")
            base = self._cannot(job) if job.kind == "answer" else None
        if base is None:
            self._drop(job)
            return
        guest = self._guest(job.data["chats"][0][0])
        guest["한 말"].append(job.data["chats"][0][1])
        guest["들은 답"].append(base.text.replace(WHO, "").strip(", "))
        job.data["base"] = base
        await self._name(job)

    async def _name(self, job):
        """같은 질문을 한 사람이 늘면 이름을 넣어 다시 만든다. 그동안에도 앞서 만든 말은 할 수 있게 둔다."""
        base = job.data["base"]
        while job.data.get("named", 0) < (n := len(job.data["chats"])):
            who = calls(name for name, _ in job.data["chats"][:n])
            say = replace(base, text=base.text.replace(WHO, who) if WHO in base.text else f"{who}, {base.text}")
            try:
                await self._voice(say)
            except Exception:
                log.exception("답의 소리를 만들지 못함")
                self._silent(say)
            job.say, job.data["named"] = say, n
            self.wake.set()

    def _cannot(self, job):
        """AI가 끊겨 답을 만들 수 없을 때의 정해 둔 답."""
        self._missed(job.data["chats"][0][1], sure=True)
        return Say(job.kind, self.lines.line("cannot"), "sad", "unknown", job.data["shown"])

    def _how_many(self, job, p):
        job.data["left"] = (p, p["stock"])
        return Say(job.kind, self.lines.line("low" if p["stock"] else "soldout", item=p["name"], item_i=with_josa(p["name"], "이가"), n=p["stock"]), "neutral", "low", p["id"])

    async def _think(self, job):
        """답 하나. 이름은 부르지 않는다. 일반 채팅에 할 말이 없으면 None."""
        who, text = job.data["chats"][0]
        must, guest = job.kind == "answer", self._guest(who)
        memory = {"닉네임": who, **{k: v[-3:] for k, v in guest.items() if v}} if any(guest.values()) else "처음 온 손님"
        shown = self.product(job.data["shown"])
        got, final, down = None, None, False
        for _ in range(0 if STOCK.search(text) else 2):  # 남은 수량은 상품 정보가 아니라 코드가 안다
            try:
                examples = self.lines.examples(("인사", "질문 답", "모르는 질문", "장난", "위로"), 5)
                got, role = await self.brain.ask(self.system, persona.answer(job.data["chats"][:1], self.said[-4:], memory, examples, shown, must), note="답")
            except BrainDown:
                down = True
                break
            line = " ".join(check.sentences(str(got.get("text") or ""))[:2]).replace("손님님", "손님")
            if got.get("kind") == "skip" and not must:
                return None
            if got.get("known") is False or got.get("kind") == "skip":
                final = "unknown"
                break
            cited = got.get("facts") if isinstance(got.get("facts"), list) else []
            heard = "\n".join([*guest["한 말"], text])
            why = self._bad(line, *(n for n, _ in job.data["chats"]), heard=heard, fresh=not must and got.get("kind") != "question") or ("근거를 대지 않음" if got.get("kind") == "question" and not any(str(c) in self.facts for c in cited) else "")
            seen = None if why else await self._verified(line, text)
            if not why and seen is None:  # 확인할 모델이 끊겼다. "정보에 없다"고 하면 거짓말이 된다
                down = True
                break
            self.brain.checked(role, not why and seen)
            why = why or ("" if seen else "정보에 없는 말")
            if not why:
                final = line
                break
        got = got if isinstance(got, dict) else {}
        p = self.product(got.get("product")) or shown
        if got.get("kind") == "view":
            view = got.get("view") if got.get("view") in ("back", "turn") else "turn"
            text = self.lines.line("back" if p["model"] else "noback", item=p["name"]) + (" AI가 사진으로 만든 3D라 실제와 다를 수 있어요." if self.by_ai(p["model"]) else "")
            return Say(job.kind, text, "happy" if p["model"] else "sad", "intro", p["id"], view if p["model"] else "front")
        if final not in (None, "unknown"):
            rest = re.sub(rf"^(?:{re.escape(check.call(who))}|손님)[\s,!~.]+", "", final)  # 이름은 코드가 한 번만 부른다
            return Say(job.kind, rest or final, got.get("face"), got.get("motion"), p["id"])
        if STOCK.search(text):
            p = next((x for x in self.products if x["name"] in text or x["name"].split()[-1] in text), p)
            return self._how_many(job, p)
        if final is None and PRICE.search(text):  # 값은 AI 없이도 코드가 답한다
            p = next((x for x in self.products if x["name"] in text), p)
            return Say(job.kind, self.lines.line("price", who=WHO, item=p["name"], price=f"{p['price']:,}원"), "neutral", "price", p["id"])
        if down:
            if must:
                return self._cannot(job)
            self._missed(text)
            return None
        if final is None and not must and got.get("kind") != "question" and not QUESTION.search(text):
            return None  # 인사와 잡담에 "모르겠어요"라고 하지 않는다. 할 말이 없으면 넘긴다
        self._missed(text, sure=True)
        return Say(job.kind, self.lines.line("unknown"), "sad", "unknown", p["id"])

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
        waiting = {s.topic for s in self.queue} | {self.telling and self.telling.topic}  # 말하는 중인 것도 곧 다 한 이야기다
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
        return {*sorted(self.told, key=lambda t: self.told[t][-1])[-2:], self.telling and self.telling.topic, *(s.topic for s in self.queue), *(t["id"] for t in self._due()[0])}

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
        ahead = line if due - {*line, self.telling and self.telling.topic} else line[:max((i for i, t in enumerate(line) if t in due), default=0)]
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
                    says += [Say("script", x, s.get("face"), s.get("motion"), p["id"]) for x in ([text] if self._due()[1] else check.sentences(text))]  # 한 문장씩 말해야 질문에 빨리 답한다. 시간이 모자라면 묶는다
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
        if self.last_call:
            await asyncio.sleep(1)
            return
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
            late, self.last_call = min(self.now(), self.end_at) + 20, True
            while self._asks() or self.now() < late and any(j.kind in URGENT for j in self.jobs):  # 받은 질문에는 모두 답하고, 마지막에 산 사람에게도 인사한다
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
        hold = bool(self.queue) and not self.turn and not self.last_call and self._due()[1]  # 시간이 모자라면 꼭 할 이야기 하나에 답 하나씩만 한다
        for j in [j for j in self.jobs if j.kind == "chat" and now - j.at > TOO_OLD_S]:
            j.task.cancel()
            self.jobs.remove(j)
            self._missed(j.data["chats"][0][1])
        for j in [j for j in self.jobs if not j.say and j.task and j.task.done()]:  # 만들다 실패한 일을 기다리지 않는다
            if j.kind == "answer":
                j.say = self._silent(replace(self._cannot(j), text=f"{calls(n for n, _ in j.data['chats'])}, {self.lines.line('cannot')}"))
                continue
            self.jobs.remove(j)
            if j.kind == "chat":
                self._missed(j.data["chats"][0][1])
        head = next(iter(self._asks()), None)
        for j in sorted(self.jobs, key=lambda j: (RANK[j.kind], j.at)):
            if j.kind == "thanks" and now - self.thanked_at < self.cfg["group_s"] and now < self.end_at - 15 and any(p["stock"] for p in self.products):
                continue  # 방금 인사했으면 10초 동안 산 사람을 모은다
            if j.kind == "nudge" and self.last_chat > j.at:
                self.jobs.remove(j)  # 그사이 채팅이 왔다
                continue
            if j.kind == "answer" and j is not head:
                continue  # 뒤의 답이 먼저 되어도 받은 순서를 지킨다
            if hold and j.kind not in URGENT:
                continue
            if j.kind in AFTER_STORY and (not story_over or j.kind == "chat" and self.chats_in_row >= 2):
                continue
            if j.say:
                return j
            if j.kind in URGENT or j.kind == "answer" and self.last_call:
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
                if best.kind in ("answer", "chat") and (left := best.data.get("left")) and left[0]["stock"] != left[1]:  # 답을 만든 뒤에 팔렸다
                    best.task.cancel()
                    best.say, best.data["named"], best.data["base"] = None, 0, self._how_many(best, left[0])
                    best.task = self._spawn(self._name(best))
                    continue
                self.jobs.remove(best)
                self.chats_in_row = self.chats_in_row + 1 if best.kind == "chat" else 0
                self.turn = self.turn and best.kind in URGENT
                if best.kind == "thanks":
                    self.thanked_at = self.now()
                    best.task.cancel()
                    if rest := best.data["sales"][best.data["named"]:]:  # 아직 부르지 못한 사람은 다음 감사에
                        self._thanks(rest)
                if best.kind == "answer":
                    best.task.cancel()
                    best.say.reply = best.data["ids"]
                    best.say.ask = {"who": calls(n for n, _ in best.data["chats"]), "text": best.data["chats"][0][1]}
                    self._think_ahead()
                    for who in {*best.data["who"], *(w for j in self._asks() for w in j.data["who"])} - {None}:  # 순서가 당겨졌다
                        self.send(self.me(who), to=who)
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
        self.telling = s
        move = self.moves.pick(s.motion, USUAL.get(s.kind, "intro"))
        while True:
            while self.state == "paused":
                await self._nap(3600)
            self.skip.clear()
            at = self.now() + self.cfg["gap_ms"] / 1000
            self.voices[s.id] = s.audio
            while len(self.voices) > KEEP_VOICES:
                self.voices.pop(next(iter(self.voices)))
            self.current = {**s.bundle(self.stamp(at), move), "sex": self.voice_name[0]}  # 브라우저가 대신 읽을 때 쓴다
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
    def voice_name(self):
        """진행자가 고른 것 → 캐릭터를 보고 고른 것 → 카드의 목소리. 골라야 하면 빈 글."""
        c = self.setup["character"] or {}
        got = c.get("voice") or self.voice_of(c)
        return self.card["voice"]["name"] if got is None else got

    @property
    def card(self):
        return self.setup["card"]


def dump(show):
    """진행자 화면에 보일 금액과 상태."""
    m, now = show.brain.money, show.now()
    return {"t": "cost", "usd": round(m.usd, 4), "per_hour": round(m.per_hour(now), 2) if show.state == "live" else None, "calls": m.calls,
            "tokens": m.tokens, "role": show.brain.role(), "why": show.brain.why, "stopped": m.spent(), "voice": show.voice.ok, "total": round(m.total, 4)}


