"""함께 보는 방송 하나. 서버에서 한 번만 진행하고, 접속한 모두에게 같은 한마디 묶음을 보낸다(LC-96, LC-97).

한마디가 끝날 때마다 다음 말을 고른다: 수량 알림 → 구매 감사 → 질문 답 → (하던 이야기가 끝났으면) 많이 눌러 본 상품, 들어온 손님, 채팅 반응, 말 걸기 → 대본.
질문 버튼으로 받은 질문(answer)은 버리지 않고 받은 순서대로 모두 답한다. 일반 채팅(chat)은 10초 동안 모아 한 번에 반응한다(LC-101, LC-121).
이야기는 상품 하나를 한 묶음으로 잇고(LC-118), 손님들이 묻거나 눌러 보는 것을 앞으로 당긴다(LC-119, LC-120).
상품은 하나씩 5~10분 동안 소개하고 다음으로 넘어간다(LC-122).
"""
import asyncio
import logging
import math
import random
import re
import uuid
from collections import Counter
from dataclasses import dataclass, field, replace
from functools import partial

from . import check, motion, persona, script, tone
from .brain import BrainDown
from .speech import Say, people
from .voice import flap, guess_ms

log = logging.getLogger("ailive")
TALKS = ("intro", "detail", "price", "scene", "choose", "joke", "comfort", "ask", "answer")
REPLIES = (*TALKS, "chat", "praise", "laugh", "pricey", "greet", "unknown", "low", "soldout", "view", "thanks")
# 말의 종류마다 어울리는 상황. 맨 앞이 보통 하는 것이다. AI가 여기에 없는 것을 고르면 코드가 고른다
FIT = {"open": ("greet",), "script": TALKS, "hop": ("next",), "answer": ("answer", *REPLIES), "chat": ("chat", *REPLIES), "thanks": ("thanks",), "stock": ("low", "soldout"),
       "nudge": ("quiet", "ask"), "tap": ("notice", "choose"), "welcome": ("welcome",), "return": ("back",), "close": ("close",)}
# 손님이 한 말에 이런 낱말이 있으면 그 상황이다
HEARD = (("comfort", r"힘들|우울|속상|피곤|지쳤|슬프|슬퍼|외로"), ("pricey", r"비싸|비싼|깎|부담"), ("praise", r"귀여|귀엽|멋있|멋지|말씀?\s?잘|잘하|목소리.{0,6}좋|재밌|재미있|최고"), ("laugh", r"ㅋㅋ|ㅎㅎ|웃기|웃겨|빵 터"), ("greet", r"안녕|하이|반가"))
# 진행자가 할 말에 이런 낱말이 있으면 그 상황이다. 가격과 묻는 말은 따로 본다
SPOKEN = (("choose", r"고르|골라|망설|고민|견주|비교"), ("detail", r"\d\s?(?:cm|mm|ml|kg|g|l|w|인치|리터|센티|그램|와트|시간|분|단계|가지|칸)|높이|길이|크기|무게|용량|두께|너비|소재|색상|손잡이"),
          ("scene", r"상상|떠올|아침|저녁|주말|퇴근|출근|자리에|때 (?:쓰|좋|딱)"))
PARTS_WHEN = {"show": "detail", "facts": "detail", "use": "scene", "qa": "answer", "both": "choose"}  # 낱말로 알 수 없을 때 대본의 몫으로 정하는 상황
RANK = {"stock": 0, "thanks": 1, "answer": 2, "tap": 3, "welcome": 4, "chat": 5, "nudge": 6}
AFTER_STORY = ("tap", "welcome", "chat", "nudge")  # 하던 이야기가 끝난 뒤에 한다. 채팅만 하던 문장 뒤에 한다
URGENT = ("stock", "thanks")  # 만드는 중이면 조금 기다렸다가 바로 다음에 말한다
ANGLES = ("상품을 처음 보는 손님에게 설명한다", "채팅에서 나온 말이나 자주 묻는 것과 이어서 말한다", "쓰는 모습이 그려지게 말한다", "살짝 장난을 섞어 말한다", "중요한 것 하나만 또렷하게 짚어 준다")
CHATTY = ("상품 정보는 꺼내지 않는다. 이 상품이 있는 하루의 한 장면을 떠올려 수다를 떤다", "상품 정보는 꺼내지 않는다. 손님이 한 말 하나를 골라 이야기를 이어 간다. 없으면 이 상품과 이어진 사소한 취향이나 고민을 말한다",
          "상품 정보는 꺼내지 않는다. 방금 한 말을 스스로 받아 엉뚱한 상상을 보탠다", "상품 정보는 꺼내지 않는다. 고를 때 망설이는 마음에 맞장구친다")  # 이미 한 이야기를 다시 할 때
KEEP_VOICES = 60
STAGE = "/art/stage-studio.webp"  # 고르지 않았을 때의 방송 배경
MOST_WAITING = 3  # 반응을 기다리는 일반 채팅 묶음의 수. 넘으면 반응하지 않는다
MOST_CHATS = 12  # 한 묶음에서 모델에 넘기는 채팅의 수
TALK_S = 180  # 이 안에 두 명이 같은 것을 말하면 그 이야기를 당긴다
TOO_OLD_S = 90  # 이보다 오래된 일반 채팅에는 반응하지 않는다
HOP_S = 8  # 다음 상품으로 넘어가는 말의 길이(초)
THINK_AHEAD = 3  # 미리 답을 만들어 둘 질문의 수. 질문이 몰려도 대본을 만들 차례가 온다
ASKED = re.compile(r"물으셨|물으신|물어보셨|물어보신|물어봐\s?주|말씀하셨|말씀하신|채팅에\s?[^.!?]{0,20}(?:왔|나왔|올라|있네|있었)")  # 손님이 한 말을 받는 말
CLAIMS = re.compile(r"말씀드렸|말씀 드렸|말했|얘기했|얘기드렸|이야기했|(?:알려|보여|들려|읽어)\s?드렸|설명했|설명드렸|아까|앞에서|이미")  # 앞에서 했다고 하는 말
WORN_S = 100  # 이 안에 말한 수(가격, 크기)와 네 낱말 구절은 소개에서 다시 말하지 않는다
JOKE_S = 300  # "저는 AI라" 하는 농담을 다시 해도 되는 때
JOKE = re.compile(r"AI(?:라|이라|니까|이니까|인데|여서|답게|주제에)")
WHO = "○○"  # 정해 둔 문장에서 부를 이름이 들어갈 자리
STOCK = re.compile(r"^(?!.*(?:제한|재입고|다시 들어|들어오|한 사람|한 명|1인|최대)).*(?:재고|품절|매진|수량|(?:아직|지금)[^.!?]{0,8}살 수|몇 개[^.!?]{0,4}남)")
PRICE = re.compile(r"^(?!.*(?:높이|길이|크기|무게|용량|두께|너비|폭|지름|시간|전력|요금|배송)).*(?:가격|얼마예|얼마에|얼마야|얼마인|비싸|비싼|깎|최저가|\d\s*원)")
QUESTION = re.compile(r"\?|나요|까요|가요|얼마|뭐|뭘|무슨|무엇|어디|언제|몇|어떻|어때|되나|돼요|인지|알려")


SAME_WORD = (("빨래", "세탁"), ("빨아", "세탁"), ("세척", "세탁"), ("사이즈", "크기"), ("컬러", "색"), ("색상", "색"), ("재질", "소재"))
SMALL = re.compile(r"어떻|어떤|얼마|궁금|알려|주세|있어|있나|있을|돼요|되나|인가|이거|저거|그거|혹시|진짜|너무|정말|여기|오늘|안녕|좋아|예쁘|예뻐|처음|감사|그냥|많이|저도|저는|해요|하나|나요|까요|상품|정보|지금|뭐가|무슨|이다|예요|이에요|한다|된다|있다|없다")


def keys(text):
    """이야기와 채팅을 견줄 낱말. 조사와 어디에나 나오는 말은 뺀다."""
    for a, b in SAME_WORD:
        text = text.replace(a, b)
    found = {re.sub(r"(?<=[가-힣])(?:에서|으로|은|는|이|가|을|를|도|의|에|로|과|와)$", "", w) for w in re.findall(r"[가-힣]+|[A-Za-z]{2,}", text)}
    return {w for w in found if (len(w) > 1 or w == "색") and not SMALL.match(w)}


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
        self.motions_of = lambda c: []  # 이 캐릭터에 맞게 만든 모션. 서버가 붙인다
        self.style_of = lambda c: None  # 저장한 캐릭터의 움직임의 성격. 서버가 붙인다. 없으면 카드의 것을 쓴다
        self.voice_of = lambda c: None  # 저장한 캐릭터의 목소리. 서버가 붙인다
        self.watching = lambda: []  # 지금 보고 있는 화면마다 그 사람의 번호. 서버가 붙인다
        self.voices = {}  # 한마디 번호 → 소리
        self.seen = set()  # 이번 방송에 들어온 적이 있는 사람
        self.reset()

    def now(self):
        return asyncio.get_running_loop().time()

    def stamp(self, t=None):
        """화면과 맞추는 서버 시각(ms)."""
        return (self.now() if t is None else t) * 1000

    # ---- 준비 ----
    def reset(self):
        self.state = "draft"  # draft → live ⇄ paused → ended
        self.setup = {"card": None, "minutes": 15, "spin_people": self.cfg["tap"]["people"], "character": None, "products": [], "stage": STAGE}
        self.script, self.approved = None, None
        self._clear()

    def _clear(self):
        self.jobs, self.queue, self.said, self.timeline, self.chats, self.sales = [], [], [], [], [], []
        self.echoed = set()  # 소개에서 이미 받아 말한 (닉네임, 말)
        self.used = set()  # 승인된 문장 가운데 이미 했거나 거의 같은 말을 한 것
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
        self.here, self.since, self.free_at = None, 0.0, 0.0  # 지금 소개하는 상품, 그 소개를 시작한 때, 하던 말이 끝나는 때
        self.hop = None  # 넘어가는 말을 줄에 넣었으면 다음 상품
        self.spent = {}  # 소개를 마친 상품 → 걸린 시간(초)
        self.wanted = set()  # 손님들이 많이 찾아 다음에 먼저 소개할 상품
        self.closing = 0.0  # 닫는 말의 길이
        self.taps, self.tapped = {}, {}  # 상품 → {화면: 눌러 본 때}, 상품 → 그것을 마지막으로 말한 때
        self.doubts = {}  # 많이 눌러 봤다고 말했지만 아직 사지 않은 상품 → 말한 때
        self.both = 0  # 두 상품을 견준 수
        self.new, self.welcomed_at = {}, -1e9  # 새로 들어온 사람 → 때, 마지막으로 반긴 때
        self.talk = []  # 채팅과 질문 {at, who, text, topic}. 두 명이 같은 것을 말하는지 본다
        self.pulled = {}  # 이야기 번호 → 앞으로 당긴 때
        self.answered = {}  # 상품 정보 번호 → 답한 때
        self.askers = set()  # 질문했던 손님
        self.asked_last = False  # 바로 앞의 이야기에서 손님에게 물었는가
        self.none_said = set()  # 묻지 않았는데 "정보에 없다"고 한 번 말한 상품
        self.glued = False  # 방금 한 말에 바로 이어질 이야기가 줄의 맨 앞에 있는가
        self.back = None  # 답한 뒤 하던 이야기로 돌아가는 말
        self.last = None  # 마지막으로 한 말
        self.tones, self.paced = tone.table(), 1.0  # 상황마다의 말투, 마지막으로 만든 소개의 빠르기
        self.dice = random.Random(self.seed)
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
        if (n := len(self.products)) < (least := self.cfg["segment"]["least"]):
            raise ValueError(f"상품을 {least}개 이상 넣어야 시작할 수 있습니다. {least - n}개를 더 넣어 주세요.")
        if not self.voice_name:
            raise ValueError("캐릭터의 목소리를 골라 주세요.")
        self._clear()
        self.lines = persona.Lines(self.card, self.seed, self.script.get("lines"))
        self.facts = {k: v for p in self.products for k, v in script.facts(p).items()}
        motions, made = [*self.motions, *self.motions_of(self.setup["character"])], self.motions[len(motion.builtin()):]
        self.covers = {t["id"]: self._facts_in(" ".join([t["title"], *t["lines"]]), t["product"]) for t in self.script["topics"]}
        self.seen = set(self.watching())
        self.system = persona.system(self.card, self.facts, made)
        style = self.style_of(self.setup["character"])
        self.moves = motion.Picker(motions, self.seed, (style or self.card.get("style") or {}).get("often", ()))
        self.tones = tone.table(self.card.get("tone"), style)
        self.state, self.started = "live", self.now()
        self.began = self.last_chat = self.started
        self.here, self.low = self.products[0]["id"], min(self.cfg["segment"]["low_s"], self.setup["minutes"] * 60 / len(self.products))
        self._begin(self.started + sum(guess_ms(x) / 1000 + 0.3 for x in self.script["open"]), sum(guess_ms(x) / 1000 + 0.4 for x in self.script["close"]))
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
        for name in ("started", "end_at", "last_chat", "thanked_at", "nudged_at", "welcomed_at", "since", "free_at"):  # 멈춘 시간은 방송 시간이 아니다
            setattr(self, name, getattr(self, name) + away)
        for name in ("tapped", "doubts", "pulled", "answered", "new"):
            setattr(self, name, {k: t + away for k, t in getattr(self, name).items()})
        self.taps = {p: {w: t + away for w, t in who.items()} for p, who in self.taps.items()}
        for x in self.talk:
            x["at"] += away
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
        self.spent.setdefault(self.here, max(0, (self.paused_at if self.state == "paused" else self.now()) - self.since))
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
        self.guests, self.chats, self.jobs, self.queue, self.said, self.used, self.echoed = {}, [], [], [], [], set(), set()
        self.talk, self.askers, self.seen, self.taps, self.new, self.back, self.last = [], set(), set(), {}, {}, None, None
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
        seen = self.look(self.setup["character"])
        if seen and self.card and not seen.get("style"):
            seen = {**seen, "style": self.card.get("style")}
        out = {"t": "state", "state": self.state, "now": self.stamp(), "minutes": self.setup["minutes"], "card": self.card["name"] if self.setup["card"] else None,
               "character": seen, "products": [{k: p.get(k) for k in ("id", "name", "price", "stock", "photos", "model", "demo")} for p in self.products],
               "current": self.current, "chats": self.chats[-50:], "stage": self.setup.get("stage", STAGE), "ends": self.stamp(self.end_at) if self.end_at else None,
               **self._asks_until()}
        if self.state == "ended":
            out["summary"] = self.summary()
        return out

    def _asks_until(self):
        return {"asks_until": self.stamp(self.end_at - self.cfg["ask_stop_s"]) if self.end_at else None}

    # ---- 상품마다의 시간(LC-122) ----
    def _begin(self, at, closing):
        """at부터 상품을 소개한다. 방송 길이에 여닫는 인사는 넣지 않는다."""
        self.since, self.closing = at, closing
        self.end_at = at + self.setup["minutes"] * 60 + closing

    def _later(self):
        """아직 소개하지 않은, 살 수 있는 상품."""
        return [p["id"] for p in self.products if p["stock"] and p["id"] != self.here and p["id"] not in self.spent]

    def _until(self):
        """지금 상품을 언제까지 소개하는가. 남은 시간을 고르게 나누고, 관심이 많으면 뒤의 상품이 5분씩 쓸 시간만 남기고 더 쓴다."""
        later, high = self._later(), self.cfg["segment"]["high_s"]
        left = self.end_at - self.closing - self.since
        if not later:
            return self.since + min(high, max(self.low, left))
        want = left - self.low * len(later) if self._keen() else left / (1 + len(later))
        return self.since + max(self.low, min(high - 25, want))  # 하던 이야기와 넘어가는 말까지 10분 안에 끝나게 조금 앞에서 멈춘다

    def _keen(self):
        """지금 상품에 질문이나 관심이 많은가."""
        now, asked = self.now(), {x["who"] for x in self.talk if x["product"] == self.here and self.now() - x["at"] <= 120}
        return len(asked) >= 2 or len(self._tapped(self.here, 120)) >= self.setup["spin_people"] and now > self.since

    def _next_product(self):
        """다음에 소개할 상품. 손님들이 많이 찾거나 눌러 본 것을 먼저 고른다."""
        return min(self._later(), key=lambda p: (p not in self.wanted, -len(self._tapped(p, TALK_S))), default=None)

    def _projected(self):
        """줄에 있는 말까지 다 하면 언제인가."""
        return max(self.now(), self.free_at) + sum(self._span(s) for s in self.queue)

    def _over(self):
        """상품 소개를 모두 마쳤는가."""
        return not self._later() and (not self.product(self.here)["stock"] or self.now() >= self._until())

    def _switch(self, to):
        self.spent[self.here] = self.now() - self.since
        self.here, self.since, self.hop = to, self.now(), None
        self.wanted.discard(to)
        self.asked_last = False
        self._settle()

    def _settle(self):
        """남은 상품이 5~10분씩 쓰도록 끝나는 때를 맞춘다. 다 팔린 상품이 있으면 일찍 끝날 수 있다."""
        k = len(self._later())
        ends = min(max(self.end_at - self.closing, self.since + self.low * (k + 1)), self.since + self.cfg["segment"]["high_s"] * (k + 1))
        self.end_at = ends + self.closing
        self.send({"t": "plan", **self._asks_until()})

    async def _hop_says(self, to, plain=False):
        """다음 상품으로 넘어가는 말. 미리 써 둔 이야기가 없거나 바쁘면 정해 둔 문장으로."""
        p, other = self.product(self.here), self.product(to)
        topic = next((t for t in self.script["topics"] if t["product"] == self.here and t.get("to") == to), None)
        says = await self._story(topic) if topic and not plain and p["stock"] else []
        if not any(other["name"] in s.text for s in says) or len(self._later()) > 1 and any("마지막" in s.text for s in says):  # 순서가 바뀌어 마지막이 아니다
            says = [Say("script", self.lines.line("next", item=p["name"], other=other["name"]), "happy", "next", p["id"], first=True, last=True)]
        for s in says:
            s.hop = to
        return [await self._voice(s) for s in says]

    async def _hop_now(self):
        """줄에 남은 지금 상품의 이야기를 빼고 바로 다음 상품으로 넘어간다."""
        if not self.hop or not self.product(self.hop)["stock"] or not any(s.hop for s in self.queue):
            self._drop_hop()
            to = self._next_product()
            says = await self._hop_says(to, plain=True)
            self.queue, self.hop = says, to
        while not self.queue[0].hop:
            self.queue.pop(0)
        return self.queue.pop(0)

    def _drop_hop(self):
        """넘어갈 상품이 그사이 다 팔렸다. 넘어가는 말과 그 상품의 이야기를 뺀다."""
        self.queue = [s for s in self.queue if not s.hop and s.product == self.here]
        self.hop = None

    def plan(self):
        """진행자 화면에 보일 상품마다의 시간(초): 마쳤으면 걸린 시간, 아니면 예정 시간."""
        if self.state == "draft" or not self.here:
            return [{"id": p["id"], "state": "next", "s": round(self.setup["minutes"] * 60 / len(self.products))} for p in self.products]
        now, later = self.paused_at if self.state == "paused" else self.now(), self._later()
        rest = max(0, self.end_at - self.closing - self._until()) / max(1, len(later))
        return [{"id": p["id"], "state": "done", "s": round(self.spent[p["id"]])} if p["id"] in self.spent else
                {"id": p["id"], "state": "now", "s": round(self._until() - self.since), "gone": max(0, round(now - self.since))} if p["id"] == self.here and self.state != "ended" else
                {"id": p["id"], "state": "next" if p["stock"] else "soldout", "s": round(min(self.cfg["segment"]["high_s"], rest))} for p in self.products]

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
        name = check.nick(name)
        mid = self._post(name, text)
        if check.dirty(text):
            return None  # 욕이 든 말에는 반응하지 않는다
        self._heard(who or name, text)
        waiting = [j for j in self.jobs if j.kind == "chat"]
        for j in waiting:
            if j.data["open"]:  # 10초 안에 온 채팅은 한 묶음이다
                self._join(j, name, text, mid, who)
                return None
        if self._asks() or self.last_call or len(waiting) >= MOST_WAITING:
            self._missed(text)
            return None
        job = self._job("chat", name, text, mid, who)
        job.data["open"] = True
        job.task = self._spawn(self._gather(job))
        return None

    async def _gather(self, job):
        await asyncio.sleep(self.cfg["group_s"])
        job.data["open"] = False
        await self._answer(job)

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
        if name != "손님":
            self.askers.add(name)
        self._heard(who or name, text)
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

    # ---- 손님들이 보는 것과 말하는 것 ----
    def tap(self, screen, pid):
        """손님이 상품을 눌러 보거나 3D를 돌려 봤다. screen은 화면마다 다른 번호일 뿐 누구인지 모른다."""
        rule, now, p = self.cfg["tap"], self.now(), self.product(pid)
        if self.state != "live" or not p or not p["stock"]:
            return
        self.taps.setdefault(pid, {})[screen] = now
        who, need = set(self._tapped(pid)), self.setup["spin_people"]
        if job := next((j for j in self.jobs if j.kind == "tap" and j.data.get("who") is not None and j.data["product"] == pid), None):
            job.data["who"] |= who  # 말하기 전에 더 눌러 봤다. 말할 때 수를 다시 본다
            return
        if any(pid in j.data.get("tells", ()) for j in self.jobs):
            return  # 견주는 말을 곧 한다
        if len(who) < need or now - self.tapped.get(pid, -1e9) < rule["every_s"]:
            return
        other = next((x for x in self.products if x["id"] != pid and x["stock"] and len(self._tapped(x["id"])) >= need and abs(len(self._tapped(x["id"])) - len(who)) <= max(1, len(who) // 4)), None)
        if other and self.both < rule["both_most"]:
            self.both += 1
            lines = [f"{x['name']} 가격은 {x['price']:,}원이에요." for x in (p, other)]
            topic = {"id": f"both{self.both}", "product": self.here if self.here == other["id"] else pid, "title": f"{p['name']}, {other['name']} 견주기", "must": False, "part": "both", "lines": lines, "both": (pid, other["id"])}
            self._after_story("tap", pid, lambda: self.lines.line("both", item=p["name"], other=other["name"]), topic=topic, tells=(pid, other["id"]))
            return
        about = [t for t in self.script["topics"] if t["product"] == pid and self._open(t) and t.get("part") not in ("price", "ask", "bridge")]
        topic = min(about, key=lambda t: len(self.told.get(t["id"], []))) if about else None
        if pid != self.here:  # 지금 상품의 시간은 채운다. 한 문장만 알려 주고 다음 순서로 당긴다
            said = [x for t in sorted(about, key=lambda t: t.get("part") in ("hook", "show")) for x in t["lines"] if not check.asks(x) and not check.NONE.search(x)]
            topic = None if pid in self.spent else {"id": "", "product": pid, "lines": [*said[:1], self.lines.line("soon", item=p["name"])]}
            self.wanted.add(pid)
        job = self._after_story("tap", pid, lambda: self.lines.line("tap", item=p["name"], n=people(len(job.data["who"]))), topic=topic, who=who, tells=(pid,))

    def _tapped(self, pid, within=None):
        """요즘 이 상품을 눌러 본 화면."""
        since = self.now() - (within or self.cfg["tap"]["within_s"])
        return [w for w, t in self.taps.get(pid, {}).items() if t >= since]

    def gone(self, screen):
        """화면이 나갔다. 다시 이으면 새 번호가 되므로 두 번 세지 않게 지운다."""
        for who in self.taps.values():
            who.pop(screen, None)

    def join(self, who):
        """누가 들어왔다. 새로고침한 사람은 새로 온 것이 아니다."""
        now = self.now()
        if self.state != "live" or who in self.seen:
            return
        self.seen.add(who)
        self.new = {w: t for w, t in self.new.items() if now - t <= self.cfg["tap"]["within_s"]} | {who: now}
        if len(self.new) < self.setup["spin_people"] or now - self.welcomed_at < self.cfg["tap"]["every_s"] or now > self.end_at - 30 or any(j.kind == "welcome" for j in self.jobs):
            return
        self._after_story("welcome", None, lambda: self.lines.line("welcome", item=self._here()["name"], price=f"{self._here()['price']:,}원"))

    def left(self, who):
        """들어온 줄 알았는데 진행자의 화면이다."""
        self.new.pop(who, None)

    def _here(self):
        """지금 이야기하는 상품."""
        return self.product(self.here)

    def _after_story(self, kind, pid, text, topic=None, who=None, tells=()):
        """하던 이야기 뒤에 할 말. topic이 있으면 그 이야기를 만들어 바로 뒤에 붙인다. 말하기 전에 수나 상품이 바뀌면 말만 다시 만든다.
        tells: 많이 눌러 봤다고 말할 상품. 3분은 말한 때부터 센다"""
        job = Job(kind, self.now(), data={"product": pid, "who": who, "tells": tells})
        job.data["now"] = lambda: len(who) if who is not None else pid or self.here

        async def make():
            job.data["left"] = job.data["now"]()
            say = await self._voice(Say(kind, text(), "surprised" if kind == "tap" else "happy", None, pid or self.here))
            if topic and "story" not in job.data:
                job.data["story"] = await self._told_soon(topic)
            job.say = say
            self.wake.set()
        job.data["make"] = make
        self.jobs.append(job)
        job.task = self._spawn(make())
        return job

    async def _told_soon(self, topic):
        """당겨서 할 이야기. 소리까지 만들어 둔다."""
        self.covers.setdefault(topic["id"], set())
        says = await self._story(topic) if topic["id"] else self._plain(topic)
        says[0].first = says[-1].last = True
        return [await self._voice(s) for s in says]

    def _pull(self, says):
        """만들어 둔 이야기를 하던 이야기 바로 뒤에 넣는다."""
        topic = says[0].topic
        if self.queue and self.queue[0].hop and not self.queue[0].first:
            return  # 다음 상품으로 넘어가는 중이다
        if topic:
            mine = [s for s in self.queue if s.topic == topic]
            says = mine if any(s.first for s in mine) else says  # 만드는 동안 같은 이야기가 줄에 들어갔다. 새것에는 그것과 겹치는 크기나 가격이 빠져 있다
            self._unqueue({topic})
        at = next((i for i, s in enumerate(self.queue) if s.first), len(self.queue))
        self.queue[at:at] = says
        if not topic:
            return  # 다른 상품을 잠깐 알려 주는 말이다
        self.lines_of.setdefault(topic, []).extend(s.text for s in says)
        self.pulled[topic] = self.now()

    def _unqueue(self, topics):
        """아직 시작하지 않은 이야기를 줄에서 뺀다. 나중에 다시 고를 수 있다."""
        out = {s.topic for s in self.queue if s.first and s.topic} & {*topics}  # 채팅에 이어서 하는 말은 이야기가 아니라 번호가 없다
        for s in [s for s in self.queue if s.topic in out and not s.hop]:
            self.queue.remove(s)
            self.lines_of[s.topic].remove(s.text)  # 하지 않은 말이다

    def _facts_in(self, text, pid):
        """글에 들어 있는 상품 정보의 번호. 이름은 어디에나 나오므로 세지 않는다."""
        name, said, nums = keys(self.product(pid)["name"]), keys(text), set(re.findall(r"\d[\d,.]*", text))
        out = set()
        for k, v in self.facts.items():
            if not k.startswith(f"{pid}-") or k == f"{pid}-1":
                continue
            words, n = keys(v) - name, set(re.findall(r"\d[\d,.]*", v))
            hit = sum(any(w in s or s in w for s in said) for w in words)
            if n & nums and (hit or not words) or words and hit * 2 >= len(words) and not n - nums:
                out.add(k)
        return out

    def _told_in(self, text, pid):
        """글이 핵심 낱말과 수를 빠짐없이 말한 상품 정보의 번호. 꺼내기만 한 정보를 말한 것으로 치면 그 소개가 방송 내내 나오지 않는다."""
        said, nums, out = keys(text), check.nums(text), set()
        counts = lambda x: {(n.same, n.unit) for n in check.read(x)}  # noqa: E731
        for k in self._facts_in(text, pid):
            v = re.sub(r"이?다\.?$", "", self.facts[k])
            words = keys(v) - keys(self.product(pid)["name"]) - {"가지", "이고"}
            if len(words) > 2 and "가" <= v[-1:] <= "힣" and (ord(v[-1]) - 0xAC00) % 28 == 4:
                words.discard(v.split()[-1])  # '말린다', '닫는다'는 말할 때 '말리면', '닫아서'로 바뀐다. 다른 낱말이 둘 이상 있으면 그것으로 본다
            if len([w for w in words if not any(w in x for x in words - {w})]) < 2 and not check.nums(v):  # '식빵 두 장', '밝은 나무색': 낱말 하나로는 꺼내기만 한 것과 가를 수 없어 글로 적은 수까지 본다
                if not (need := counts(v)) or need - counts(text):
                    continue
            if words and all(any(w in s for s in said) for w in words) and check.nums(v) <= nums and (check.NOT.search(text) or not check.NOT.search(v)):
                out.add(k)
        return out

    def _about(self, text):
        """손님의 말이 가리키는 이야기. 모르면 None."""
        if PRICE.search(text):
            text += " 가격"
        shown = self.here
        names = {p["id"]: keys(p["name"]) for p in self.products}
        said = keys(text) - set().union(*names.values())
        named = [pid for pid, name in names.items() if name & keys(text) - set().union(*(n for x, n in names.items() if x != pid))]

        def score(t):
            words = keys(" ".join([t["title"], *t["lines"], *(self.facts[f] for f in self.covers[t["id"]])]))
            return sum(any(w in x or x in w for x in words) for w in said)
        topics = [t for t in self.script["topics"] if t.get("part") != "bridge"]  # 넘어가는 말은 상품이 바뀔 때만 한다
        pool = [t for t in topics if t["product"] in named] if len(named) == 1 else sorted(topics, key=lambda t: t["product"] != shown)
        best = max(pool, key=score, default=None)
        return best["id"] if best and score(best) else None

    def _heard(self, who, text):
        """손님들이 무엇을 말하는지 적어 둔다. 두 명이 같은 것을 말하면 그 이야기를 앞으로 당긴다."""
        now, topic = self.now(), self._about(text)
        pid = next((t["product"] for t in self.script["topics"] if t["id"] == topic), None)
        self.talk = [x for x in self.talk if now - x["at"] <= TALK_S] + [{"at": now, "who": who, "text": check.mask(text), "topic": topic, "product": pid}]
        if topic and len({x["who"] for x in self.talk if x["topic"] == topic}) >= 2:
            t = next(t for t in self.script["topics"] if t["id"] == topic)
            if pid != self.here:
                self.wanted.add(pid)
                return
            recent = max([self.pulled.get(topic, -1e9), *self.told.get(topic, [])])
            if now - recent > TALK_S and self._open(t) and topic != (self.telling and self.telling.topic) and self.product(t["product"])["stock"] and not self.last_call:
                self.pulled[topic] = now
                self._spawn(self._pull_soon(t))

    async def _pull_soon(self, topic):
        if any(s.topic == topic["id"] and s.first for s in self.queue):  # 이미 만들어 둔 이야기면 자리만 옮긴다
            says = [s for s in self.queue if s.topic == topic["id"]]
        else:
            at, says = self.now(), await self._told_soon(topic)
            if topic["id"] == (self.telling and self.telling.topic) or any(x >= at for x in self.told.get(topic["id"], [])):
                return  # 만드는 동안 줄에 있던 같은 이야기를 했거나 하는 중이다
        if says and topic["product"] == self.here and self._open(topic) and self.state in ("live", "paused"):
            self._pull(says)
            self.wake.set()

    def _often(self):
        """요즘 두 명 이상이 말한 것. 이야기의 제목이나, 맞는 이야기가 없으면 가린 글."""
        out = []
        for x in self.talk:
            same = {y["who"] for y in self.talk if (y["topic"] == x["topic"] if x["topic"] else check.same(x["text"], y["text"]) > 0.8)}
            name = next((t["title"] for t in self.script["topics"] if t["id"] == x["topic"]), x["text"][:40])
            if len(same) >= 2 and name not in out:
                out.append(name)
        return out[-3:]

    def _title(self, topic):
        """이야기를 부르는 이름. '~ 이야기'라고 부르는 문장에 넣으므로 끝의 '얘기'는 뗀다."""
        return next((re.sub(r"\s*(?:얘기|이야기|소개|정보)$", "", t["title"]) or t["title"] for t in self.script["topics"] if t["id"] == topic), None)

    def _board(self, after=None):
        """코드가 센 방송 상황(LC-119). 이야기와 답을 만들 때마다 넘긴다."""
        now, sold = self.now(), {}
        for s in self.sales:
            name = self.product(s["product"])["name"]
            sold[name] = sold.get(name, 0) + s["qty"]
        return {"지금 소개하는 상품": self._here()["name"],
                "이 상품을 소개한 시간": f"{max(0, now - self.since) / 60:.0f}분", "지난 시간": f"{max(0, now - self.started) / 60:.0f}분", "남은 시간": f"{max(0, self.end_at - now) / 60:.0f}분", "보고 있는 화면": len(self.watching()), "팔린 수": sold,
                "많이 눌러 보는 상품": [p["name"] for p in self.products if len(self._tapped(p["id"], TALK_S)) >= self.setup["spin_people"]], "자주 묻는 것": self._often(),
                "이미 한 이야기": [x for t in sorted(self.told, key=lambda t: self.told[t][-1])[-8:] if (x := self._title(t))], "바로 다음 이야기": after}

    def _fresh_answers(self):
        """이미 답해서 대본에서 되풀이하지 않을 상품 정보."""
        return set(self.answered)

    def _unsaid_must(self, topic):
        """꼭 할 이야기인데 아직 하지 않았는가. 손님에게 먼저 답했거나 안내했어도 그 상품의 시간에 한 번은 한다."""
        return bool(topic.get("must")) and not self.told.get(topic["id"])

    def _open(self, topic):
        """아직 할 말이 남은 이야기인가. 꼭 할 이야기는 답한 뒤에도 한다."""
        covers = self.covers.get(topic["id"])
        return topic["must"] or not covers or bool(covers - self._fresh_answers())

    def _mark_answered(self, say):
        """답에 쓴 정보를 적고, 줄에 있는 말 가운데 그것만 되풀이하는 것을 뺀다."""
        now = self.now()
        self.answered.update({f: now for f in say.facts})
        done, must = self._fresh_answers(), {t["id"] for t in self.script["topics"] if t["must"]}
        drop = [s for s in self.queue if s.topic and s.facts and not s.hop and s.topic not in must and not s.topic.startswith("both") and set(s.facts) <= done]
        for s in drop:
            i = self.queue.index(s)
            rest = [x for x in self.queue if x.topic == s.topic and x is not s]
            self.queue.remove(s)
            self.lines_of[s.topic].remove(s.text)
            if s.first and rest:
                rest[0].first = True
            elif s.last and rest:
                rest[-1].last = True
            elif s.last and not s.first:  # 하던 이야기의 남은 말이 모두 답한 내용이다
                self.told.setdefault(s.topic, []).append(now)
                self.turn = True
            if s.first and not rest or not self.queue[i:]:
                self.wake.set()

    async def _plan_back(self, job):
        """답하는 동안, 하던 이야기로 돌아가는 말을 준비한다. 답이 늦어지지 않게 답과 따로 만든다."""
        self.back, nxt = None, self.queue[0] if self.queue else None
        if not nxt or nxt.first or nxt.hop or not self._title(nxt.topic):  # 이야기가 끝난 자리면 돌아갈 곳이 없다
            return
        self.back_for = job
        topic = next(t for t in self.script["topics"] if t["id"] == nxt.topic)
        text = job.data.get("back") if job.data.get("doing") == nxt.topic else None
        if text == "":
            return  # 답이 다음 말로 바로 이어진다
        if not isinstance(text, str) or len(text) > 60 or self._bad(text) or check.asks(text) and self.asked_last or not await self._verified(text):
            if topic["lines"][0].startswith(topic["title"]):
                return  # 상품 정보를 그대로 읽는 이야기라 부를 이름이 없다
            text = self.lines.line("return", r"답|궁금|질문" if job.kind == "chat" else r"(?!)", topic=self._title(nxt.topic))  # 잡담 뒤에는 "답변 됐을까요"라고 하지 않는다
            if not text:
                return
        say = await self._voice(Say("return", text, "relaxed", "back", nxt.product))
        if self.back_for is job:  # 그사이 다음 질문에 답했으면 그쪽의 말을 쓴다
            self.back = say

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
        self.doubts.pop(pid, None)
        note = "thanks_first" if len(self.sales) == 1 else "thanks_asked" if who in self.askers else "thanks_many" if qty > 1 else None
        self._guest(who)["산 것"].append(f"{p['name']} {qty}개")
        self.send({"t": "sale", "nick": who, "product": pid, "name": p["name"], "qty": qty, "stock": p["stock"]})
        if p["stock"] == 0:
            self._settle()
            self.jobs = [j for j in self.jobs if not (j.kind in ("stock", "tap") and j.data["product"] == pid)]
            self._stock(pid, "soldout")
        elif p["stock"] <= self.cfg["low_stock"] < before:
            self._stock(pid, "low")
        job = next((j for j in self.jobs if j.kind == "thanks"), None)
        if job:
            job.data["sales"].append((who, p, qty, note))
            if job.task.done():
                job.task = self._spawn(self._thank(job))
        else:
            self._thanks([(who, p, qty, note)])

    def _missed(self, text, sure=False):
        """답하지 못한 질문으로 남긴다. 일반 채팅의 인사와 잡담은 적지 않는다."""
        if (sure or QUESTION.search(text)) and (text := check.mask(text)) not in self.unanswered and len(self.unanswered) < 200:
            self.unanswered.append(text)

    def _quiet(self):
        """채팅이 조용하면 먼저 말을 건다."""
        now = self.now()
        for pid in [p for p, t in self.doubts.items() if self.state == "live" and now - t >= self.cfg["tap"]["hesitate_s"]]:  # 많이 눌러 봤는데 산 사람이 없다
            del self.doubts[pid]
            if self.product(pid)["stock"] and now < self.end_at - 30:
                self._after_story("tap", pid, partial(self.lines.line, "hesitate", item=self.product(pid)["name"]))
        if self.state == "live" and now - self.last_chat >= self.cfg["quiet_s"] and now - self.nudged_at >= self.cfg["nudge_every_s"] and now < self.end_at - 30 and not any(j.kind == "nudge" for j in self.jobs):
            job = Job("nudge", now)
            self.jobs.append(job)
            job.task = self._spawn(self._line(job, Say("nudge", self.lines.line("nudge"), "relaxed", "quiet", self.here)))

    def _guest(self, who):
        if who == "손님":  # 이름을 적지 않은 사람들을 한 사람으로 기억하지 않는다
            return {"한 말": [], "들은 답": [], "산 것": []}
        return self.guests.setdefault(who, {"한 말": [], "들은 답": [], "산 것": []})

    # ---- 할 말 만들기 ----
    async def _voice(self, say):
        near = self.paced if say.kind == "script" else (self.telling or self.last or say).tone.get("pace", 1.0)
        when = self._tone_when(say)
        t = self.tones[when]
        pace = round(tone.clip(t["pace"], (near - tone.STEP, near + tone.STEP)), 3)  # 앞말과 갑자기 달라지지 않게 한다
        say.tone = {"when": when, **t, "pace": pace}
        if say.kind == "script":
            self.paced = pace
        say.audio, say.ms, say.mouth = await self.voice.speak(say.text, self.voice_name, self.card["voice"]["speed"] * pace)
        say.id = uuid.uuid4().hex[:12]
        return say

    def _stock(self, pid, line):
        p = self.product(pid)
        job = Job("stock", self.now(), data={"product": pid})
        self.jobs.append(job)

        async def make():
            left = p["stock"]
            text = self.lines.line(line, item=p["name"], item_i=with_josa(p["name"], "이가"), n=left)
            say = Say("stock", text, "surprised" if line == "low" else "happy", line, pid)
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
        who = calls(w for w, *_ in sales)
        goods = list(dict.fromkeys(p["name"] for _, p, *_ in sales))
        note = next((x for x in ("thanks_first", "thanks_asked", "thanks_many") if any(s[3] == x for s in sales) and (x == "thanks_first" or len(sales) == 1)), None)
        item = goods[0] if len(goods) == 1 else f"{goods[0]} 등 상품"
        text = self.lines.line("thanks", who=who, item=item, count=f"{sum(s[2] for s in sales)}개")
        text += f" {self.lines.line(note)}" if note else ""
        return Say("thanks", text, "happy", "thanks", sales[-1][1]["id"])

    def _before(self, text, pid=None, topic=None):
        """되풀이인지 견줄 앞말. 다른 상품의 크기나 가격이 우연히 같을 수 있어, 수가 든 문장은 같은 상품의 말과만 견준다.
        아직 하지 않은 꼭 할 이야기(topic)는 소개에서 한 말과만 견준다."""
        done = self.timeline[:-1] if self.telling else self.timeline  # 말하는 중인 것은 뺀다
        rows = [*((r["text"], r.get("product"), r.get("kind")) for r in done[-150:]), *((s.text, s.product, s.kind) for s in self.queue)]
        told = topic and self._unsaid_must(topic)
        return [x for x, p, kind in rows if (not told or kind == "script") and (not pid or p in (pid, None) or not check.nums(text))]

    def _bad(self, text, *names, heard="", fresh=True, pid=None, topic=None):
        """말하면 안 되는 까닭. 없으면 빈 글. fresh: 이미 한 말과 달라야 하는가."""
        out = check.problems(text, list(self.facts.values()), self.card, [*self.guests, *names], heard)
        if m := check.CROWD.search(text):
            out.append(f"AI가 센 사람이나 판매 수: {m[0]}")  # 그 수는 코드가 정해 둔 문장으로만 말한다
        return out[0] if out else check.copied(text, self.card, self._before(text, pid, topic) if fresh else []) or ""

    async def _verified(self, text, asked=""):
        """상품 정보에 없는 말을 사실처럼 했는지 예비 모델이 한 번 더 본다. 볼 수 없으면 None이고, 말하지 않는다."""
        said = [*self.said, *([self.telling.text] if self.telling else []), *([] if asked else (s.text for s in self.queue))]
        names = {*self.guests, *(c["nick"] for c in self.chats)}
        bare, *said = (check.unnamed(x, names) for x in (text, *said[-150 if CLAIMS.search(text) else -10:]))
        try:
            got, _ = await self.brain.ask(persona.VERIFY, persona.verify(self.facts.values(), asked, bare, self._board(), said), limit=80, note="확인", role="backup")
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
        for who, text in job.data["chats"][:1] if job.kind == "answer" else job.data["chats"]:
            guest = self._guest(who)
            guest["한 말"].append(text)
            guest["들은 답"].append(base.text.replace(WHO, "").strip(", "))
            self.echoed.add((who, text))  # 답하거나 반응한 말을 소개에서 또 꺼내지 않는다
        job.data["base"] = base
        await self._name(job)

    async def _name(self, job):
        """같은 질문을 한 사람이 늘면 이름을 넣어 다시 만든다. 그동안에도 앞서 만든 말은 할 수 있게 둔다."""
        base = job.data["base"]
        if job.kind == "chat":  # 이름은 AI가 필요할 때만 부른다. 정해 둔 문장으로 답할 때는 물은 사람을 부른다
            to = job.data.get("to")
            say = replace(base, text=base.text.replace(WHO, to) if WHO in base.text else f"{to}, {base.text}" if to else base.text)
            job.say, job.data["named"] = await self._voice(say), 1
            self.wake.set()
            for s in job.data.get("more", []):  # 반응이 짧아도 끝나기 전에 이어서 할 말의 소리가 있게 미리 만든다
                await self._voice(s)
            return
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
        return Say(job.kind, self.lines.line("low" if p["stock"] else "soldout", item=p["name"], item_i=with_josa(p["name"], "이가"), n=p["stock"]), "neutral", "low" if p["stock"] else "soldout", p["id"])

    async def _think(self, job):
        """답 하나. 질문이면 이름은 부르지 않는다. 일반 채팅은 모인 것에 한 번에 반응하고, 할 말이 없으면 None."""
        must = job.kind == "answer"
        chats = job.data["chats"][:1] if must else job.data["chats"][-MOST_CHATS:]
        who, text = next((c for c in chats if QUESTION.search(c[1])), chats[0])  # 정해 둔 문장으로 답할 때 볼 말
        said = "\n".join(t for _, t in chats)
        guest, job.data["to"] = self._guest(who), None
        call = lambda: job.data.update(to=check.call(who))  # noqa: E731
        memory = {"닉네임": who, **{k: v[-3:] for k, v in guest.items() if v}} if any(guest.values()) else "처음 온 손님"
        shown = self.product(job.data["shown"])
        got, final, down = None, None, False
        nxt = self.queue[0] if self.queue else None
        doing = {"제목": self._title(nxt.topic), "방금 한 말": self.said[-1:], "바로 다음 말": nxt.text} if must and nxt and not nxt.first and not nxt.hop and self._title(nxt.topic) else None
        job.data["doing"] = nxt.topic if doing else None
        for _ in range(0 if STOCK.search(text) else 2):  # 남은 수량은 상품 정보가 아니라 코드가 안다
            try:
                examples = self.lines.examples(("인사", "질문 답", "모르는 질문", "장난", "위로"), 5)
                got, role = await self.brain.ask(self.system, persona.answer(chats, self.said[-4:], memory, examples, shown, must, self._board(self._after()), doing), limit=260 if must else 360, note="답")
            except BrainDown:
                down = True
                break
            line = " ".join(check.sentences(str(got.get("text") or ""))[:2]).replace("손님님", "손님")
            if got.get("kind") == "skip" and not must:
                return None
            if not must and not re.search(r"AI|에이아이|로봇|사람|인공지능", said, re.I):  # 묻지 않았는데 하는 AI 농담은 뺀다
                line = " ".join([x for x in check.sentences(line) if not JOKE.search(x)] or [line])
            if got.get("known") is False or got.get("kind") == "skip":
                final = "unknown"
                break
            cited = got.get("facts") if isinstance(got.get("facts"), list) else []
            heard = "\n".join([*guest["한 말"], said])
            why = self._bad(line, *(n for n, _ in job.data["chats"]), heard=heard, fresh=not must and got.get("kind") != "question") or ("근거를 대지 않음" if got.get("kind") == "question" and not any(str(c) in self.facts for c in cited) else "")
            more = [] if must or why else self._more(got, shown, line, heard, [n for n, _ in job.data["chats"]])
            seen, fine = (None, None) if why else await asyncio.gather(self._verified(line, said), self._verified(" ".join(more), said) if more else asyncio.sleep(0))
            if not why and seen is None:  # 확인할 모델이 끊겼다. "정보에 없다"고 하면 거짓말이 된다
                down = True
                break
            self.brain.checked(role, not why and seen)
            why = why or ("" if seen else "정보에 없는 말")
            if not why:
                final = line
                job.data["back"] = got.get("back")
                job.data["more"] = [Say("chat", x, got.get("face"), None, shown["id"], facts=sorted(self._told_in(x, shown["id"]))) for x in more if fine]
                break
        got = got if isinstance(got, dict) else {}
        p = self.product(got.get("product")) or shown
        if got.get("kind") == "view":
            call()
            view = got.get("view") if got.get("view") in ("back", "turn") else "turn"
            return Say(job.kind, self.lines.line("back" if p["model"] else "noback", item=p["name"]), "happy" if p["model"] else "sad", "view", p["id"], view if p["model"] else "front")
        if final not in (None, "unknown"):
            rest = re.sub(rf"^(?:{re.escape(check.call(who))}|손님)[\s,!~.]+", "", final) if must else final  # 질문한 사람의 이름은 코드가 한 번만 부른다
            facts = [f for f in map(str, got["facts"] if isinstance(got.get("facts"), list) else []) if f in self.facts and not f.endswith("-1")]
            return Say(job.kind, rest or final, got.get("face"), got.get("motion"), p["id"], heard=said, facts=facts)
        call()
        if STOCK.search(text):
            p = next((x for x in self.products if x["name"] in text or x["name"].split()[-1] in text), p)
            return self._how_many(job, p)
        if final is None and PRICE.search(text):  # 값은 AI 없이도 코드가 답한다
            p = next((x for x in self.products if x["name"] in text), p)
            return Say(job.kind, self.lines.line("price", who=WHO, item=p["name"], price=f"{p['price']:,}원"), "neutral", "price", p["id"], facts=[f"{p['id']}-2"])
        if down:
            if must:
                return self._cannot(job)
            self._missed(text)
            return None
        if final is None and not must and got.get("kind") != "question" and not QUESTION.search(text):
            return None  # 인사와 잡담에 "모르겠어요"라고 하지 않는다. 할 말이 없으면 넘긴다
        self._missed(text, sure=True)
        return Say(job.kind, self.lines.line("unknown"), "sad", "unknown", p["id"])

    def _more(self, got, product, line, heard, names):
        """채팅에 반응한 뒤 이어서 할 말 가운데 쓸 수 있는 것. 반응만 하고 바로 상품 정보로 돌아가면 사람 같지 않다."""
        given = [x for x in check.sentences(str(got.get("more") or ""))[:2] if not self._bad(x, *names, heard=heard)]
        return self._fit(given, {"product": product["id"]}, not self.asked_last, [line])

    async def _go_on(self, job):
        """채팅에 반응하는 동안 이어서 할 말의 소리를 만들어, 하던 소개보다 먼저 한다."""
        await asyncio.wait([job.task])
        says, back = job.data.get("more", []), None
        if self.queue and not self.queue[0].first:  # 이야기 도중에 반응했으면 돌아가는 말로 잇는다
            await self._plan_back(job)
            back, self.back = self.back, None
        if self.state not in ("live", "paused") or self.last_call or not (self.telling is None or self.telling is job.say):
            return
        for s in says:
            self._mark_answered(s)
        middle = bool(self.queue) and not self.queue[0].first  # 하던 이야기에 같은 정보만 남아 다 빠졌으면 돌아갈 곳이 없다
        if says := [*says, *([back] if back and middle else [])]:
            says[0].first = says[-1].last = not middle  # 이야기 도중이면 그 사이에 다른 이야기가 끼어들지 않게 한다
            self.asked_last = any(check.asks(s.text) for s in says)
            self.queue[:0] = says
            self.glued = True
            self.wake.set()

    def _drop(self, job):
        if job in self.jobs:
            self.jobs.remove(job)
        self.wake.set()

    # ---- 대본을 미리 말로 만들기 ----
    def _due(self):
        """(지금 상품의 시간 안에 아직 다 말하지 않은 꼭 할 이야기, 남은 시간이 모자란가)"""
        due = [t for t in self.script["topics"] if t["must"] and t["product"] == self.here and self.product(self.here)["stock"] and not any(x >= self.since for x in self.told.get(t["id"], []))]
        return due, bool(due) and self._until() - self.now() < min(60, self.low / 5) * len(due) + 30

    def _order(self, ahead=()):
        """다음에 할 이야기. 지금 상품(넘어가는 말까지 줄에 있으면 다음 상품)의 묶음을 차례대로 하고, 다 했으면 가장 덜 한 것부터 다시 고른다. ahead: 곧 할 것으로 칠 이야기"""
        waiting = {s.topic for s in self.queue} | {self.telling and self.telling.topic, *ahead}  # 말하는 중인 것도 곧 다 한 이야기다
        mine = [t for t in self.script["topics"] if t["product"] == (self.hop or self.here) and t.get("part") != "bridge" and self.product(t["product"])["stock"]]
        due, short = self._due()
        if not self.hop and short and (due := [t for t in due if t["id"] not in waiting]):
            return due[0]
        rest = [t for t in mine if t["id"] not in waiting]
        near = self._last_two()
        return min([t for t in rest if self._open(t)] or rest, key=lambda t: (t["id"] in near, (n := len(self.told.get(t["id"], []))) + (n and t["must"])), default=None)

    def _last_two(self):
        return sorted(self.told, key=lambda t: self.told[t][-1])[-2:]

    def _after(self):
        """바로 다음에 할 이야기의 제목."""
        nxt = next((s.topic for s in self.queue if s.first), None)
        return self._title(nxt) if nxt else (t := self._order()) and t["title"]

    def _near(self):
        """바로 앞에 한 두 이야기, 지금 하는 것, 줄에 있는 것, 곧 할 꼭 할 이야기."""
        return {*self._last_two(), self.telling and self.telling.topic, *(s.topic for s in self.queue), *(t["id"] for t in self._due()[0])}

    def _better_plain(self):
        """대신할 말이 지난 상품의 것이거나 방금 한 이야기와 겹치고, 겹치지 않는 다른 이야기가 있는가."""
        near, mine = self._near(), [t for t in self.script["topics"] if t["product"] == self.here and t.get("part") != "bridge" and self._open(t)]
        return bool(mine) and (self.extra.product != self.here or self.extra.topic in near and any(t["id"] not in near for t in mine))  # _plain_next가 고를 것이 있을 때만 다시 만든다

    def _make_room(self):
        """시간이 모자라면 꼭 할 이야기보다 앞에 있는, 아직 시작하지 않은 다른 이야기를 줄에서 뺀다. 나중에 다시 고를 수 있다."""
        due, short = self._due()
        if not short or self.hop:
            return
        due, line = {t["id"] for t in due}, [s.topic for s in self.queue]
        ahead = line if due - {*line, self.telling and self.telling.topic} else line[:max((i for i, t in enumerate(line) if t in due), default=0)]
        self._unqueue({*ahead} - due)

    async def _story(self, topic):
        """이야기 하나를 한마디 묶음들로. AI가 안 되면 승인된 문장으로."""
        p, before = self.product(topic["product"]), self.lines_of.get(topic["id"], [])
        ask = topic.get("part", "") in script.MAY_ASK and not self.asked_last
        says, count = [], sum(map(len, self.told.values())) + len({s.topic for s in self.queue})
        ways = [(CHATTY if before and count % 2 else ANGLES)[count % 4], CHATTY[(count + 1) % 4]]  # 새로 할 말이 없으면 수다로 한 번 더 부탁한다
        try:
            for angle in ways:
                says, tired = await self._made_up(topic, before, ask, angle)
                if says or not tired:
                    break
        except BrainDown:
            pass
        if self._owed(topic) - self._said_of(" ".join(s.text for s in says)):
            says = []  # 꼭 할 말(가격, 크기)이 빠졌다. 한 번 했으면 다시 요구하지 않는다: 같은 가격 문장이 되풀이된다
        if not says:
            plain = self._plain(topic)
            fit = self._fit([s.text for s in plain], topic, ask, [])
            says = plain if topic.get("part") == "both" else [s for s in plain if s.text in fit] or self._unsaid(topic) or plain
        self.asked_last = any(check.asks(s.text) for s in says)
        if any(check.NONE.search(s.text) for s in says):
            self.none_said.add(p["id"])
        says[0].first = says[-1].last = True
        for s in says:
            s.topic = topic["id"]
        return says

    def _owed(self, topic):
        """이 이야기에서 꼭 말해야 하는 가격과 크기. 견줄 때는 두 상품의 가격이다. 이미 했거나 꼭 할 이야기가 아니면 없다.
        크기는 그 상품의 소개가 말했거나 줄에 있는 다른 꼭 할 이야기가 말하면 빼고, 답이나 안내에서 말한 것은 세지 않는다."""
        if topic.get("part") == "both":
            return Counter(self.product(pid)["price"] for pid in topic["both"])
        if not self._unsaid_must(topic):
            return Counter()
        price, text = self.product(topic["product"])["price"], " ".join(topic["lines"])
        must = {t["id"] for t in self.script["topics"] if t["must"]} - {topic["id"]}
        told = [*(r["text"] for r in self.timeline if r["kind"] == "script" and r["product"] == topic["product"]), *(s.text for s in self.queue if s.topic in must and s.product == topic["product"])]
        return Counter([*[price] * (price in check.won(text)), *(check.sizes(text) - self._said_of("\n".join(told)).keys())])

    def _said_of(self, text):
        """글이 말한 가격과 크기. _owed와 견준다."""
        return Counter([*check.won(text), *check.sizes(text, bare=True)])

    async def _made_up(self, topic, before, ask, angle):
        """AI가 만든 이야기 하나. (쓸 수 있는 말, 맞는 말이지만 되풀이라서 뺀 것이 있는가)"""
        p, says, picked, tired = self.product(topic["product"]), [], [], False
        guests = {k: v["한 말"][-1] for k, v in list(self.guests.items())[-3:] if v["한 말"] and (k, v["한 말"][-1]) not in self.echoed}
        if not guests and "채팅" in angle:  # 받을 말이 없는데 채팅과 이으라고 하면 없는 질문을 지어낸다
            angle = ANGLES[0]
        after = self._order((topic["id"],))
        answered = self._fresh_answers() - (self.covers.get(topic["id"], set()) if self._unsaid_must(topic) else set())
        got, role = await self.brain.ask(self.system, persona.story(topic, p, self.said[-5:] + [s.text for s in self.queue], before[-4:], angle,
                                                                     self.lines.examples(("장난", "질문 답", "조용할 때", "위로"), 3), guests, self._board(after and after["title"]),
                                                                     [self.facts[f] for f in sorted(answered)], ask), limit=420, note="이야기")
        given = got.get("says") if isinstance(got.get("says"), list) else []
        for s in [s for s in given if isinstance(s, dict)][:3]:
            whole = " ".join(check.sentences(str(s.get("text") or ""))[:2])
            if ASKED.search(whole) and not any(name in whole for name in self.guests):
                continue  # 누가 한 말인지 대지 못하면 지어낸 질문이다
            if topic.get("part") != "bridge" and check.ORDER.search(whole):
                continue  # 소개하는 순서는 바뀔 수 있다
            owed = self._owed(topic)
            if whole and not self._bad(whole, heard="\n".join(guests.values()), fresh=not owed.keys() & self._said_of(whole).keys(), pid=p["id"], topic=topic):  # 다른 상품의 가격 문장과 숫자만 달라도 처음 말하는 가격이다
                cited = s["facts"] if isinstance(s.get("facts"), list) else []
                kept = self._fit(check.sentences(whole), topic, ask, [x for _, xs, _ in picked for x in xs])
                tired = tired or not kept
                if kept:
                    picked.append((s, kept, {str(f) for f in cited if str(f) in self.facts and not str(f).endswith("-1")}))
        fine = await asyncio.gather(*(self._verified(" ".join(kept)) for _, kept, _ in picked))
        for (s, kept, cited), ok in zip(picked, fine, strict=True):
            if ok:  # 한 문장씩 말해야 질문에 빨리 답한다. 시간이 모자라면 묶는다
                says += [Say("script", x, s.get("face"), s.get("motion"), p["id"], facts=sorted(cited | self._facts_in(x, p["id"]))) for x in ([" ".join(kept)] if self._due()[1] else kept)]
        self.brain.checked(role, bool(says) or not given or tired and not picked)
        self.echoed |= {(k, v) for k, v in guests.items() if any(k in s.text for s in says)}
        return says, tired

    def _worn(self, text, topic):
        """방금 말한 수나 네 낱말이 이어지는 구절을 또 말하거나, AI라는 농담을 또 하는가. 처음 하는 꼭 할 이야기는 막지 않는다."""
        since = lambda s, pid=None: [x for x, p in [*((r["text"], r.get("product")) for r in self.timeline if r["at"] > self.now() - self.began - s), *((q.text, q.product) for q in self.queue)] if not pid or p in (pid, None)]  # noqa: E731
        nums = lambda x: {n for n in check.nums(x) if len(n) > 1}  # noqa: E731 - 두 자리부터 본다
        runs = lambda xs: {tuple(w[i:i + 4]) for w in (re.findall(r"\w+", x) for x in xs) for i in range(len(w) - 3)}  # noqa: E731
        must, near = self._unsaid_must(topic), since(WORN_S)
        return not must and bool(nums(text) & nums(" ".join(since(WORN_S, topic["product"]))) or runs([text]) & runs(near)) or bool(JOKE.search(text)) and any(JOKE.search(x) for x in since(JOKE_S))

    def _fit(self, texts, topic, ask, ready):
        """흐름에 맞지 않는 문장을 뺀다: 물으면 안 되는 자리의 질문, 되풀이한 '정보에 없다', 세 번 이어지는 첫마디나 끝말, 이미 한 말, 방금 말한 수. ready: 앞에 이미 고른 문장"""
        out, before, owed = [], [*self.said[-2:], *(s.text for s in self.queue), *ready], self._owed(topic)
        for x in texts:
            if (owed - self._said_of(" ".join([*ready, *out]))).keys() & self._said_of(x).keys():
                out.append(x)  # 처음 말하는 가격과 크기는 빼지 않는다
                continue
            twin = any(check.again(x, y) for y in [*self._before(x, topic["product"], topic), *ready, *out])
            if twin or self._worn(x, topic) or check.monotone(x, [*before, *out]) or check.asks(x) and (not ask or any(check.asks(y) for y in [*ready, *out])) or check.NONE.search(x) and topic["product"] in self.none_said:
                continue
            out.append(x)
        return out

    def _unsaid(self, topic):
        """이 상품의 승인된 문장 가운데 아직 하지 않은 것 하나. 꼭 할 이야기를 대신하지는 않는다."""
        if topic["must"] or topic["product"] != self.here:
            return []
        done = self.used | {s.text for s in self.queue}
        waiting = {s.topic for s in self.queue}
        left = [s for t in self.script["topics"] if t["product"] == self.here and t.get("part") != "bridge" and t["id"] not in waiting and self._open(t) for s in self._plain(t) if s.text not in done and not check.asks(s.text)]
        return sorted(left, key=lambda s: self._worn(s.text, topic))[:1]  # 방금 한 말과 덜 겹치는 것부터

    def _plain(self, topic):
        faces = ("happy", "relaxed", "neutral")
        return [Say("script" if topic["id"] else "tap", x, faces[i % 3], None, topic["product"], facts=sorted(self._facts_in(x, topic["product"]))) for i, x in enumerate(topic["lines"])]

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
        elif self.state == "live" and self._time_to_hop():
            here, to = self.here, self._next_product()
            says = await self._hop_says(to)
            if self.hop or here != self.here or to not in self._later():
                return  # 만드는 동안 넘어갔거나 그 상품이 다 팔렸다
            self.queue += says
            self.hop = to
            self.wake.set()
        elif self.state == "live" and len(self.queue) < self.cfg["ahead"] and (self.hop or self._projected() < self._until() - 3) and (topic := self._order()):
            here, was = (self.here, self.hop), self._fresh_answers()
            says = [await self._voice(s) for s in await self._story(topic)] if self.queue else await self._story(topic)
            if topic["id"] in {s.topic for s in self.queue} or topic["product"] != (self.hop or self.here) or here[0] == self.here and here[1] != self.hop:
                return  # 만드는 동안 손님들이 물어 앞으로 당겨졌거나 상품이 바뀌었다
            if answered := self._fresh_answers() - was:  # 만드는 동안 답한 내용은 뺀다
                says = [s for s in says if topic["must"] or not s.facts or not set(s.facts) & answered]
                if not says:
                    return
                says[0].first = says[-1].last = True
            self.lines_of.setdefault(topic["id"], []).extend(s.text for s in says)
            for s in says:
                self.queue.append(s if s.id else await self._voice(s))
                self.wake.set()
        else:
            self._quiet()
            await asyncio.sleep(0.2)

    def _time_to_hop(self):
        """다음 상품으로 넘어가는 말을 만들 때인가."""
        if self.hop and not self.product(self.hop)["stock"]:
            self._drop_hop()
        return not self.hop and bool(self._later()) and (not self.product(self.here)["stock"] or self._projected() >= self._until() - HOP_S)

    # ---- 진행 ----
    async def _run(self):
        try:
            opens = [Say("open", x, "happy", "greet", self.products[0]["id"], first=True, last=True) for i, x in enumerate(self.script["open"])]
            await asyncio.wait([self._spawn(self._voice(s)) for s in opens], timeout=self.cfg["wait_urgent_s"])
            opens = [s if s.id else self._silent(replace(s)) for s in opens]
            closing = [Say("close", x, "relaxed", "close") for x in self.script["close"]]
            making = [self._spawn(self._voice(s)) for s in closing]
            self._begin(self.now() + sum(self._span(s) for s in opens), self.closing)
            for s in opens:
                await self._say(s)
            if making:
                await asyncio.wait(making, timeout=self.cfg["wait_urgent_s"])
            closing = [s if s.id else self._silent(replace(s)) for s in closing]
            self._begin(self.now(), sum(s.ms + self.cfg["gap_ms"][1] for s in closing) / 1000)
            while not self._over():
                await self._say(await self._next())
            self.spent[self.here] = self.now() - self.since
            self.queue.clear()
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
        now, story_over = self.now(), not self.queue or self.queue[0].first and not self.glued
        hold = bool(self.queue) and not self.turn and not self.last_call and self._due()[1]  # 시간이 모자라면 꼭 할 이야기 하나에 답 하나씩만 한다
        for j in [j for j in self.jobs if j.kind == "chat" and now - j.at > TOO_OLD_S]:
            j.task.cancel()
            self.jobs.remove(j)
            self.echoed -= set(j.data["chats"])  # 반응하지 못했다
            for _, text in j.data["chats"]:
                self._missed(text)
        for j in [j for j in self.jobs if not j.say and j.task and j.task.done()]:  # 만들다 실패한 일을 기다리지 않는다
            if j.kind == "answer":
                j.say = self._silent(replace(self._cannot(j), text=f"{calls(n for n, _ in j.data['chats'])}, {self.lines.line('cannot')}"))
                continue
            self.jobs.remove(j)
            for _, text in j.data["chats"] if j.kind == "chat" else []:
                self._missed(text)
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
            if j.kind in AFTER_STORY and (self.glued if j.kind == "chat" else not story_over) or j.kind == "chat" and self.chats_in_row >= 2:  # 채팅은 하던 문장만 마치고 반응한다
                continue
            if j.say:
                return j
            if j.kind in URGENT or j.kind == "answer" and self.last_call:
                return "기다림"
        return None

    async def _pick(self):
        until = self.now() + self.cfg["wait_urgent_s"]
        while True:
            if self.hop and self.hop not in self._later():
                self._drop_hop()  # 넘어갈 상품이 그사이 다 팔렸다
            best = self._best()
            hop_s = max(HOP_S, sum(self._span(s) for s in self.queue if s.hop))
            if self._later() and self.now() >= self.since + self.cfg["segment"]["high_s"] - hop_s:
                return await self._hop_now()  # 10분이 됐다. 남은 질문은 다음 상품에서 순서대로 답한다
            if isinstance(best, Job):
                if best.kind == "stock" and best.data["left"] != self.product(best.data["product"])["stock"] or best.kind in ("tap", "welcome") and (best.data["left"] != best.data["now"]() or self.lines.stale(best.say.text)):
                    best.say = None  # 말하기 전에 수량이나 사람 수, 보여 주는 상품이 또 바뀌었거나 같은 문장을 먼저 말했다
                    best.task = self._spawn(best.data["make"]())
                    continue
                if best.kind == "thanks" and self.lines.stale(best.say.text):
                    best.task.cancel()
                    best.say, best.data["named"] = None, 0
                    best.task = self._spawn(self._thank(best))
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
                if best.kind == "nudge":
                    self.nudged_at = self.now()
                if best.kind == "welcome":
                    self.welcomed_at, self.new = self.now(), {}
                if best.kind == "tap":
                    self.tapped.update({pid: self.now() for pid in best.data["tells"]})
                    if best.data["who"] is not None:
                        self.doubts[best.data["product"]] = self.now()
                    if best.data.get("story") and (best.data["story"][0].product == self.here or not self._title(best.data["story"][0].topic)):
                        self._pull(best.data["story"])
                        self.glued = True
                if best.kind in ("answer", "chat"):
                    self._mark_answered(best.say)
                if best.kind == "chat":
                    self._spawn(self._go_on(best))
                if best.kind == "answer":
                    self._spawn(self._plan_back(best))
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
        back, self.back = self.back, None
        if back and self.queue and not self.queue[0].first and not self.queue[0].hop and self.queue[0].product == back.product and self.product(back.product)["stock"] and not self.lines.stale(back.text):
            return back
        if self._later() and not self.last_call:
            story_over, alive = not self.queue or self.queue[0].first, self.product(self.here)["stock"]
            if not alive:
                return await self._hop_now()
            if story_over and self.hop and not self._due()[0] and self.now() >= self._until():
                return await self._hop_now()  # 답하느라 늦어졌다. 남은 이야기는 건너뛴다
            if story_over and self.hop and self.queue[0].hop and self.now() + sum(self._span(s) for s in self.queue if s.hop) < self.since + self.low:
                s, self.extra = self.extra, None  # 아직 5분이 되지 않았다
                return s if s and s.product == self.here else self._silent(self._plain_next())
        self.glued = False
        while self.queue:
            s = self.queue.pop(0)
            if s.kind == "return" and self.lines.stale(s.text):
                continue
            if self.product(s.product)["stock"] or s.hop:  # 다 팔린 상품은 권하지 않는다
                return s
        # 미리 만든 말이 없다. 승인된 문장으로 바로 이어 간다. 그 소리도 없으면 브라우저가 읽는다
        s, self.extra = self.extra, None
        return s if s and s.product == self.here else self._silent(self._plain_next())

    def _silent(self, say):
        say.ms = guess_ms(say.text)
        say.audio, say.mouth, say.id = None, flap(say.ms), uuid.uuid4().hex[:12]
        return say

    def _plain_next(self):
        """승인된 문장을 차례로 하나씩."""
        topics = [t for t in self.script["topics"] if t["product"] == self.here and t.get("part") != "bridge"] or self.script["topics"]
        near = self._near()
        # 곧 할 이야기와 겹치지 않게, 덜 쓴 것 가운데 조금 전에 한 것부터 고른다
        new = lambda t: [s for s in self._plain(t) if s.text not in self.used and not check.asks(s.text)]  # noqa: E731 - 아직 하지 않은 말
        topics = [t for t in topics if self._open(t)] or topics
        topic = min([t for t in reversed(topics) if t["id"] not in near] or topics, key=lambda t: (not new(t), self.plain_at.get(t["id"], 0), -self.told.get(t["id"], [0])[-1]))
        n = self.plain_at[topic["id"]] = self.plain_at.get(topic["id"], 0) + 1
        s = (new(topic) or [self._plain(topic)[(n - 1) % len(topic["lines"])]])[0]
        s.topic = topic["id"]
        return s

    async def _nap(self, seconds):
        """seconds만큼, 또는 새 소식이 올 때까지 기다린다."""
        self.wake.clear()
        try:
            await asyncio.wait_for(self.wake.wait(), max(0.01, seconds))
        except TimeoutError:
            pass

    def _span(self, s):
        """한 말이 앞뒤의 쉼까지 차지하는 시간(초)."""
        return s.ms / 1000 + 0.3 + (s.tone.get("before", 0) + s.tone.get("after", 0)) / 1000

    def _gap(self, s):
        """말 사이의 쉼(ms). 손님에게 물은 뒤와 상품이 바뀔 때는 길게 쉰다. 손님에게 답할 때는 늦추지 않고, 모르는 질문에만 한 박자 쉰다. 말투의 쉼을 더해도 가장 긴 쉼을 넘지 않는다."""
        was, quick = self.last, s.kind in ("answer", *URGENT)
        rest = (s.tone.get("before", 0) if not quick or s.tone.get("when") == "unknown" else 0) + (was.tone.get("after", 0) if was and not quick else 0)
        long = was and not quick and (check.asks(was.text) or was.product and s.product and was.product != s.product)
        return min(self.cfg["long_gap_ms"][1], self.dice.randint(*self.cfg["long_gap_ms" if long else "gap_ms"]) + rest)

    def _may(self, s):
        """이 말에 (맞는 상황들. 앞의 것이 더 맞다, 어울릴 수 있는 상황들)."""
        fit = FIT.get("hop" if s.hop else s.kind, FIT["script"])
        part = next((t.get("part") for t in self.script["topics"] if t["id"] == s.topic), "both" if (s.topic or "").startswith("both") else None)
        found = [*(w for w, words in HEARD if re.search(words, s.heard)), *(["ask"] if check.asks(s.text) else []), *(["price"] if PRICE.search(s.text) else []), *(w for w, words in SPOKEN if re.search(words, s.text, re.I)), PARTS_WHEN.get(part)]
        return [*(w for w in found if w in fit), fit[0]], fit

    def _tone_when(self, s):
        """이 말의 말투를 정할 상황. 가격과 수가 든 말은 언제나 그 말투로 하고, 그 밖에는 AI가 고른 모션의 상황을 따른다."""
        (may, fit), got = self._may(s), self.moves.all.get(s.motion)
        wish = got["when"] if got else s.motion
        return next(w for w, ok in (("unknown", wish == "unknown" and wish in fit), ("price", "price" in may), ("detail", "detail" in fit and re.search(r"\d", s.text)), (wish, wish in fit), (may[0], True)) if ok)

    def _when(self, s):
        """이 말에 (보통 어울리는 상황, 어울릴 수 있는 상황들). AI가 고르지 못했을 때 코드가 고른다."""
        (may, fit), lately = self._may(s), [r["when"] for r in self.timeline[-2:]]
        return next((w for w in may if w not in lately), may[0]), fit  # 수를 짚는 말이 이어져도 같은 몸짓만 되풀이하지 않는다

    async def _say(self, s):
        """모두에게 보내고 말이 끝날 때까지 기다린다. 멈추면 끊고, 다시 시작하면 그 말을 처음부터 한다."""
        self.telling = s
        move = self.moves.pick(s.motion, *self._when(s))
        while True:
            while self.state == "paused":
                await self._nap(3600)
            self.skip.clear()
            at = self.now() + self._gap(s) / 1000
            self.voices[s.id], self.free_at = s.audio, at + s.ms / 1000
            while len(self.voices) > KEEP_VOICES:
                self.voices.pop(next(iter(self.voices)))
            self.current = {**s.bundle(self.stamp(at), move), "sex": self.voice_name[0]}  # 브라우저가 대신 읽을 때 쓴다
            self.send({"t": "say", **self.current})
            row = {"at": round(at - self.began, 2), "s": s.ms / 1000, "kind": s.kind, "topic": s.topic, "product": s.product, "text": s.text, "view": s.view, "when": move["when"], "motion": move["id"], "tone": s.tone}
            self.timeline.append(row)
            try:
                await asyncio.wait_for(self.skip.wait(), at + s.ms / 1000 - self.now())
            except TimeoutError:
                break
            row["cut"] = True
            self.current = None
        self.said.append(s.text)
        self.lines.said(s.text)
        self.used |= {x for t in self.script["topics"] if t["product"] == s.product for x in t["lines"] if check.again(x, s.text)}
        self.telling, self.last = None, s
        if s.last and s.topic:
            self.told.setdefault(s.topic, []).append(self.now())
            self.turn = True
        if s.hop and s.last:
            self._switch(s.hop)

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
            "tokens": m.tokens, "role": show.brain.role(), "why": show.brain.why, "stopped": m.spent(), "voice": show.voice.ok, "total": round(m.total, 4), "plan": show.plan()}


