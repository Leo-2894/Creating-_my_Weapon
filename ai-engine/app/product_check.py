"""말한 가격과 용량을 소개 중인 상품의 값과 비교한다(LC-62). LLM을 쓰지 않는다.

지금 파는 상품 하나의 값이라고 볼 수 있는 숫자만 비교한다. 비교하지 않는 말은
data/product_check.json에 있다.
"""

import re
from collections.abc import Callable
from typing import NamedTuple

from .resources import load
from .rules import NEGATION

CHECK = load("product_check.json")
PRICE, VOLUME = "P01", "P02"

# (?>…): 긴 숫자를 여러 갈래로 나눠 보느라 멈추지 않게 한다
NUMBER = r"(?>\d{1,3}(?:,\d{3})+(?![\d,])|\d+(?:\.\d+)?)"
TOKEN = rf"(?:{NUMBER}|[일이삼사오육칠팔구십백천만억])"
# 한글 숫자는 낱말의 처음에서만 읽는다: "가격이 만 원"의 "이"는 숫자가 아니다
SAID = re.compile(
    rf"(?:(?<![0-9A-Za-z.,])(?=\d)|(?<![0-9A-Za-z가-힣])(?=[^\d]))"
    rf"(?P<number>{TOKEN}(?:\s*{TOKEN})*)\s*"
    r"(?:(?P<won>원(?!래|료|액|장|단|조))"
    r"|(?P<ml>ml|㎖|밀리리터|밀리(?!미터|그램))(?![A-Za-z])"
    r"|(?P<l>l|리터)(?![A-Za-z])|(?P<kg>kg|킬로그램)(?![A-Za-z])|(?P<g>g|그램)(?![A-Za-z]))",
    re.IGNORECASE,
)
SCALE = {"won": ("원", 1), "ml": ("ml", 1), "l": ("ml", 1000), "g": ("g", 1), "kg": ("g", 1000)}
DIGITS = {ch: i for i, ch in enumerate("일이삼사오육칠팔구", 1)}
TENS = {"십": 10, "백": 100, "천": 1000}

# 여기서 마디가 끝난다: "원래 4만 원인데 / 오늘은 19,900원"
CLAUSE = re.compile(
    r"[.!?](?!\d)|(?<=니다)\s|(?<=[에예세해어아네돼여]요)\s|(?<=죠)\s"
    r"|(?<=[인은는한운던]데)\s|(?<=지만)\s|(?<=니까)\s|(?<=[이하리되드]고)\s"
)
# "19,900원, 25,000원", "2만~3만 원", "2만에서 3만 원"의 뒤 숫자. 어디까지가 한 값인지 알 수 없다
RANGE = re.compile(r"(?:\d\s*,|[~\-–]|[\d십백천만]\s*에서)\s*$")
MANY = re.compile(
    r"(?<![0-9A-Za-z가-힣])(?:(?:두|세|네|다섯|여섯|일곱|여덟|아홉|열|[2-9]|[1-9]\d)\s*"
    r"(?:개(?!월)|병|통|팩|박스|세트|종|장|묶음|상자|봉|가지)(?!\s*(?:한정|만|뿐|남|밖))"
    r"|(?:둘|셋|넷)(?=[\s이에다을은]))|\d\+\d|[x×*]\s*\d",
    re.IGNORECASE,
)
ITEMS = re.compile("|".join(CHECK["items"]))
NEXT = re.compile("|".join(CHECK["skip"]["next"]))


class Spec(NamedTuple):
    """상품에 등록한 값. 모르는 값은 None이고 비교하지 않는다."""

    product: int | None = None
    price: int | None = None
    volume: tuple[float, str] | None = None  # (값, ml 또는 g)
    items: frozenset[str] = frozenset()


class Said(NamedTuple):
    """글에서 읽은 가격이나 용량 하나."""

    start: int
    end: int
    value: float
    unit: str  # 원, ml, g


def spec(product: int | None, name: object, price: object) -> Spec:
    """스냅샷의 값이 계약과 다르면 그 값만 모르는 것으로 본다."""
    name = name if isinstance(name, str) else ""
    sizes = [s for s in read(name) if s.unit != "원"]
    # 여러 개를 묶은 상품은 "50ml"과 "100ml"이 모두 맞는 말일 수 있다
    one = len(sizes) == 1 and not MANY.search(name) and "세트" not in name
    return Spec(
        product,
        price if type(price) is int and price > 0 else None,
        (sizes[0].value, sizes[0].unit) if one else None,
        frozenset(ITEMS.findall(name)),
    )


def number(text: str) -> float | None:
    """ "29,900", "2만 9천 9백", "이만구천구백" → 29900. 한 수로 읽을 수 없으면 None."""
    total = part = 0.0
    last: float | None = None  # 아직 단위를 만나지 않은 숫자
    room = float("inf")  # 다음 자리는 이보다 작아야 한다
    for t in re.findall(TOKEN, text):
        if t == "억":
            return None
        if t == "만":
            if total or part + (last or 0) >= 10_000:
                return None
            total, part, last, room = (part + (last or 0) or 1) * 10_000, 0.0, None, 10_000
        elif t in TENS:
            if TENS[t] >= room or (last or 0) >= 10:
                return None
            part, last, room = part + (last or 1) * TENS[t], None, TENS[t]
        else:
            value = float(DIGITS.get(t) or t.replace(",", ""))
            if last is not None or value >= room:
                return None
            last = value
    return total + part + (last or 0)


def read(text: str) -> list[Said]:
    """글에 나온 가격과 용량. 읽을 수 없는 것도 value를 nan으로 남겨 앞뒤 말의 경계로 쓴다."""
    out = []
    for m in SAID.finditer(text):
        digits = m["number"]
        this = re.match(r"이\s+", digits)
        if this and digits[this.end()].isdigit():  # "이 29,900원짜리"
            digits = digits[this.end() :]
        # "이 만 원"은 1만 원인지 2만 원인지 알 수 없다
        value = None if this and digits == m["number"] else number(digits)
        unit, scale = next(v for k, v in SCALE.items() if m[k])
        value = float("nan") if value is None else round(value * scale, 3)  # 1.1리터 = 1,100ml
        out.append(Said(m.start(), m.end(), value, unit))
    return out


def _flat(text: str) -> str:
    return "".join(text.split())


def _comparable(before: str, after: str, items: frozenset[str]) -> bool:
    """before, after: 숫자의 앞과 뒤에서 다른 숫자가 나오기 전까지의 글."""
    if RANGE.search(before):
        return False
    before = CLAUSE.split(before)[-1]
    end = CLAUSE.search(after)
    if end and end.group() == "?":
        return False
    after = after[: end.start()] if end else after
    front, back, skip = _flat(before), _flat(after), CHECK["skip"]
    others = set(ITEMS.findall(front))
    return not (
        any(w in front or w in back for w in skip["around"])
        or any(w in front for w in skip["before"])
        or NEXT.match(back)
        or any(before.split()[-1:] == [w] for w in skip["last"])
        or front.endswith("당")
        or any(w in back for w in (*skip["after"], *NEGATION))
        or MANY.search(before)
        or MANY.search(after)
        or (items and others and not others & items)
    )


class Mismatch(NamedTuple):
    criterion: str
    said: Said
    spec: Spec
    reason: str


def mismatches(text: str, begin: int, at: Callable[[Said], Spec | None]) -> list[Mismatch]:
    """등록한 값과 다른 말. text의 begin부터가 이번 문장이고 그 앞은 앞말이다.

    at: 그 말을 한 때의 값. 말하는 동안 상품 정보가 바뀌어 알 수 없으면 None.
    한 문장에 같은 종류의 다른 값이 둘 이상이면 어느 것이 이 상품의 값인지 알 수 없어
    비교하지 않는다.
    """
    said, out = read(text), []
    found: dict[tuple[str, Spec], list[Said]] = {}
    for s in said:
        # 앞말에서 시작한 숫자는 두 문장으로 나뉘어 있어 한 수인지 알 수 없다
        if s.start < begin or s.value != s.value or s.unit == "원" and s.value < 100:
            continue
        # 가격은 용량을 건너 본다: "49,900원에 50ml 두 개"
        near = [x for x in said if s.unit != "원" or x.unit == "원"]
        before = text[max((x.end for x in near if x.end <= s.start), default=0) : s.start]
        after = text[s.end : min((x.start for x in near if x.start >= s.end), default=None)]
        now = at(s)
        if now and _comparable(before, after, now.items):
            found.setdefault((PRICE if s.unit == "원" else VOLUME, now), []).append(s)
    for (kind, now), values in found.items():
        want = (now.price, "원") if kind == PRICE else now.volume or (None, "")
        s = values[0]
        if len({v[2:] for v in values}) > 1 or want[0] in (None, s.value) or want[1] != s.unit:
            continue
        name = "가격" if kind == PRICE else "용량"
        right, wrong = (f"{v:,.10g}{s.unit}" for v in (want[0], s.value))
        tail = "라고" if s.unit == "ml" else "이라고"
        reason = f"등록한 {name}은 {right}인데 {wrong}{tail} 말했습니다."
        out.append(Mismatch(kind, s, now, reason))
    return out
