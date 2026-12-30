"""시간을 빠르게 돌리는 이벤트 루프. 할 일이 없으면 기다리지 않고 다음 예약 시각으로 건너뛴다."""
import asyncio
import copy
import logging
import selectors

from ailive import persona, script
from ailive.app import CONFIG
from ailive.brain import Brain, Money
from ailive.fake import FakeVoice, fake_brain
from ailive.show import Show

logging.getLogger("ailive").setLevel(logging.ERROR)  # 고장 시험이 많아 경고는 줄인다
CARDS = persona.cards()
MUG = {"id": "p1", "name": "구름 머그컵", "price": 12000, "stock": 30, "photos": [], "model": None, "blanks": [],
       "info": "도자기로 만들었다.\n용량은 350ml이다.\n식기세척기에 넣을 수 있다.\n색은 하늘색과 흰색 두 가지다."}


class _Skip(selectors.DefaultSelector):
    ahead = 0.0

    def select(self, timeout=None):
        got = super().select(0)
        if not got and timeout:
            _Skip.ahead += timeout
        return got


class FastLoop(asyncio.SelectorEventLoop):
    def __init__(self):
        self.box = _Skip()
        super().__init__(self.box)

    def time(self):
        return 1000.0 + _Skip.ahead


def run(coro):
    with asyncio.Runner(loop_factory=FastLoop) as r:
        return r.run(coro)


def cfg(**change):
    """시험에서는 상품 하나로도 방송할 수 있게 한다."""
    out = copy.deepcopy(CONFIG)
    out["segment"]["least"] = 1
    return {**out, **change}


async def make(brain=fake_brain, voice=None, minutes=5, products=None, card="salgu", conf=None, **money):
    """승인까지 마친 방송과 보낸 소식의 목록."""
    conf, out = conf or cfg(), []

    def send(m, to=None):
        out.append(m if to is None else {**m, "to": to})
    show = Show(conf, Brain(conf, Money(conf, **money), brain), voice or FakeVoice(), send, seed=1)
    show.setup = {"card": CARDS[card], "minutes": minutes, "spin_people": 3, "character": {"image": None, "mouth": None}, "products": copy.deepcopy(products or [MUG])}
    show.script, _, _ = await script.write(show.brain, show.card, show.products, minutes)
    show.approve(script.digest(show.script))
    show.out = out
    return show, out


def spoken(show, *kinds):
    """시청자가 들은 말. 끝난 방송의 기록에서는 손님에게 한 말이 지워진다."""
    return [m["text"] for m in show.out if m["t"] == "say" and (not kinds or m["kind"] in kinds)]


def gaps(show):
    """말과 말 사이의 조용한 시간(초). 처음 시작할 때까지도 센다."""
    end, out = 0.0, []
    for row in show.timeline:
        out.append(round(row["at"] - end, 2))
        end = row["at"] + row["s"]
    return out
