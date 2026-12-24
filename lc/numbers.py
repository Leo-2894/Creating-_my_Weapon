"""글에 나온 금액과 수량을 읽는다(LC-52). 한글 금액을 읽는 것은 엔진의 product_check를 가져다 쓰고, 여기서는 단위를 더 읽는다."""
import re
from typing import NamedTuple

from app.product_check import DIGITS, NUMBER, number

NAN = float("nan")
ONES = {"한": 1, "두": 2, "세": 3, "석": 3, "네": 4, "넉": 4, "다섯": 5, "여섯": 6, "일곱": 7, "여덟": 8, "아홉": 9}
TENS = {"열": 10, "스물": 20, "스무": 20, "서른": 30, "마흔": 40, "쉰": 50, "예순": 60, "일흔": 70, "여든": 80, "아흔": 90}
ABOUT = {"한두": (1, 2), "두세": (2, 3), "두서너": (2, 4), "서너": (3, 4), "너댓": (4, 5), "네다섯": (4, 5), "대여섯": (5, 6), "예닐곱": (6, 7)}
PAIRS = {a + b: (i + 1, i + 2) for i, (a, b) in enumerate(zip("일이삼사오육칠팔", "이삼사오육칠팔구"))}
WORDS = {"일주일": 7, "하루": 1, "이틀": 2, "사흘": 3, "나흘": 4, "닷새": 5, "엿새": 6, "열흘": 10, "보름": 15}

# 글자 → (같은 것으로 볼 단위, 몇 배)
PACK = ("개", "통", "병", "팩", "박스", "상자", "세트", "묶음", "튜브", "캔", "봉지", "봉")  # 사고파는 단위
PIECE = ("개입", "포", "장", "매", "정", "알", "캡슐", "스틱", "구", "종", "벌", "줄", "권", "입")  # 안에 든 것을 세는 단위
UNITS = {"원": ("원", 1), "밀리리터": ("ml", 1), "밀리": ("ml", 1), "ml": ("ml", 1), "㎖": ("ml", 1), "리터": ("ml", 1000), "l": ("ml", 1000),
         "mg": ("g", 0.001), "밀리그램": ("g", 0.001), "g": ("g", 1), "그램": ("g", 1), "kg": ("g", 1000), "킬로그램": ("g", 1000), "킬로": ("g", 1000),
         "cm": ("cm", 1), "센티미터": ("cm", 1), "센티": ("cm", 1), "mm": ("cm", 0.1), "%": ("%", 1), "퍼센트": ("%", 1), "프로": ("%", 1),
         "초": ("초", 1), "분": ("분", 1), "시간": ("분", 60), "시": ("시", 1), "일": ("일", 1), "주일": ("일", 7), "주간": ("일", 7), "주": ("일", 7),
         "개월": ("개월", 1), "달": ("개월", 1), "년": ("개월", 12), "월": ("월", 1), "번째": ("번째", 1), "번": ("회", 1), "회": ("회", 1),
         "명": ("명", 1), "살": ("살", 1), "세": ("살", 1), "배": ("배", 1), "가지": ("가지", 1), "단계": ("단계", 1), "방울": ("방울", 1), "스푼": ("스푼", 1),
         "숟갈": ("스푼", 1), "숟가락": ("스푼", 1), "펌프": ("펌프", 1), "컵": ("컵", 1), "잔": ("잔", 1), "인분": ("인분", 1), "군데": ("군데", 1),
         **{u: (u, 1) for u in (*PACK, *PIECE)}}
MEASURE = ("원", "ml", "g", "cm", "%")
either = lambda words: "|".join(sorted(map(re.escape, words), key=len, reverse=True))
JOSA = "[은는이가을를의에도만로으와과씩들까부정짜입예여안뒤후전마당밖뿐보면라나다고인요한용간쯤내동있없걸더분]"
TAIL = rf"(?![A-Za-z가-힣])|(?={JOSA})"
WON = r"(?:(?<!이\s)|(?<=[가-힣0-9]이\s)|(?!원인))원(?!래|료|액|장|단|조|피스)"  # 엔진의 product_check와 같이 원료, 원액은 돈이 아니다. '이 원인'은 까닭이고 '삼만 원인 상품'은 돈이다
UNIT = rf"(?P<unit>{WON}|(?:{either([u for u in UNITS if u != '원'])})(?:{TAIL}))"
SINO, BIG = "일이삼사오육칠팔구", "십백천만"
BY_DIGIT = rf"{NUMBER}(?:\s?[{BIG}](?:\s?(?:{NUMBER}|[{SINO}])(?=\s?[{BIG}원]))?)*"
READ = re.compile(
    rf"(?P<plus>(?<!\d)\d\s?\+\s?\d(?!\d)|[원투]\s?플러스\s?원)"
    rf"|(?P<half>반값|절반)|(?<![0-9A-Za-z가-힣])(?P<some>반|(?:{BY_DIGIT}|[{SINO}{BIG}]+)\s?여)\s?{UNIT.replace('unit', 'unit7')}"
    rf"|(?<![\d.,])(?P<low>{BY_DIGIT})\s?(?:~|∼|-|에서)\s?(?P<high>{BY_DIGIT})\s*{UNIT.replace('unit', 'unit1')}"
    rf"|(?<![\d.,])(?P<digit>{BY_DIGIT})(?:\s*{UNIT.replace('unit', 'unit2')})?"
    rf"|(?<![0-9A-Za-z가-힣])(?:(?P<word>{either(WORDS)})(?:{TAIL})"
    rf"|(?P<pair>{either(PAIRS)})(?P<pair_big>[{BIG}]?)\s*{UNIT.replace('unit', 'unit3')}"
    rf"|(?P<about>{either(ABOUT)})\s*{UNIT.replace('unit', 'unit4')}"
    rf"|(?P<native>(?:{either(TENS)})?(?:{either(ONES)})|{either(TENS)})(?P<gap>\s*){UNIT.replace('unit', 'unit5')}"
    rf"|(?P<sino>(?!만\s?세)[{SINO}{BIG}](?:\s?[{SINO}{BIG}])*)(?P<gap2>\s*){UNIT.replace('unit', 'unit6')}"
    rf"|(?P<bare>[{SINO}{BIG}](?:\s?[{SINO}{BIG}])+)(?:{TAIL})"
    rf"|(?P<one>하나|둘|셋|넷)(?=[\s를을의가이는은씩에면,.]|$)(?!\s다))", re.IGNORECASE)
JOINED = ("개", "달", "번", "가지", "시간", "살", "세트", "방울", "박스", "상자")  # 붙여 써도 수로 읽는 단위. '한정', '두통', '세포', '세정'은 수가 아니다
NOT_NATIVE = ("원", "ml", "g", "일", "%", "월")


class Num(NamedTuple):
    """start~cut: 수만, start~end: 단위까지. value: 읽은 그대로의 수((낮은, 높은)이면 어림), same: 견줄 때 쓰는 값, unit: 같은 것으로 볼 단위. 읽을 수 없으면 value가 nan이다."""

    start: int
    cut: int
    end: int
    value: float | tuple
    same: float | tuple
    unit: str


def _native(s):
    ten = next((t for t in sorted(TENS, key=len, reverse=True) if s.startswith(t)), "")
    return TENS.get(ten, 0) + ONES.get(s[len(ten):], 0)


def _value(m):
    """(값, 수가 끝나는 곳, 단위 글자). 수가 아니면 None."""
    unit = next((m[f"unit{i}"] for i in range(1, 8) if m[f"unit{i}"]), "")
    canon = UNITS.get(unit.lower(), ("", 1))[0]
    if m["plus"]:
        nums = re.findall(r"\d", m["plus"]) or ["2" if m["plus"][0] == "투" else "1", "1"]
        return "+".join(nums), m.end("plus"), "행사"
    if m["half"]:
        return 0.5, m.end("half"), "절반"
    if m["some"]:  # '이만여 원'은 얼마인지 모른다
        return (0.5 if m["some"] == "반" else NAN), m.end("some"), unit
    if m["low"]:
        low, high = number(m["low"]), number(m["high"])
        return ((low, high) if low and high and low < high else NAN), m.end("high"), unit
    if m["digit"]:
        v, text = number(m["digit"]), m.string
        if not unit:  # 모르는 단위도 단위로 둔다: '$24,000', '24,000달러', '3가닥'
            before, after = text[max(0, m.start() - 1):m.start()], re.match(rf"\s?(?!{JOSA})[A-Za-z가-힣]+", text[m.end():])
            unit = before if before in tuple("$€¥£") else "?" + after.group().strip() if after and not after.group().startswith(" ") else ""
        return (NAN if v is None else v), m.end("digit"), unit
    if m["word"]:
        return WORDS[m["word"]], m.end("word"), "일"
    if m["pair"]:
        k = {"십": 10, "백": 100, "천": 1000, "만": 10000}.get(m["pair_big"], 1)
        a, b = PAIRS[m["pair"]]
        # 십의 자리가 더 붙은 '이삼'은 여기 오지 않는다. '일이 분'처럼 단위가 없는 말도 어림으로 본다
        return (a * k, b * k), m.end("pair_big"), unit
    if m["about"]:
        return ABOUT[m["about"]], m.end("about"), unit
    if m["native"]:
        if canon in NOT_NATIVE or not m["gap"] and (unit not in JOINED or m["native"] == "한" and unit == "번"):
            return None
        return _native(m["native"]), m.end("native"), unit
    if m["sino"]:
        s = m["sino"].replace(" ", "")
        if unit in ("살", "세") and re.match(r"만\s", m["sino"]):  # '만 삼 세'
            s = s[1:]
        if len(s) == 1 and unit != "원":
            if not m["gap2"] and not (s in "삼육칠팔" and unit in ("일", "개월", "주")) and unit not in ("퍼센트", "프로", "밀리리터", "그램", "리터", "단계"):
                return None  # '이번', '오일', '사회', '천장'
            if s == "이":  # '이 병', '이 주'는 가리키는 말일 수 있다
                return NAN, m.end("sino"), unit
        if s == "이" or m["sino"].startswith("이 "):  # '이 만 원'은 1만 원인지 2만 원인지 알 수 없다
            return NAN, m.end("sino"), unit
        v = number(s)
        if v is None and canon not in MEASURE:  # '오일 세안', '오일 사회'
            return None
        return (NAN if v is None else v), m.end("sino"), unit
    if m["bare"]:
        s = m["bare"].replace(" ", "")
        v = number(s) if len(s) >= 3 and re.search("[천만]", s) else None  # '이만 사천에 드려요'. '천만에요', '오만'은 뺀다
        return None if v is None else (v, m.end("bare"), "")
    return {"하나": 1, "둘": 2, "셋": 3, "넷": 4}[m["one"]], m.end("one"), "개"


def read(text):
    out = []
    for m in READ.finditer(text):
        got = _value(m)
        if not got:
            continue
        value, cut, unit = got
        canon, k = UNITS.get(unit.lower(), (unit, 1))
        same = value if isinstance(value, str) else tuple(round(v * k, 6) for v in value) if isinstance(value, tuple) else round(value * k, 6)
        out.append(Num(m.start(), cut, m.end(), value, same, canon))
    return out


def digits(text):
    """한글로 적은 수를 숫자로 바꾼 글: '이만 사천 원' → '24,000원'. 모델이 바꾸다 틀리지 않게 코드가 먼저 바꾼다. 읽을 수 없는 수는 그대로 둔다."""
    out, at = [], 0
    for n in read(text):
        raw = text[n.start:n.cut]
        if n.value != n.value or re.match(r"\d", raw) or raw in WORDS or raw in ("하나", "둘", "셋", "넷"):
            continue
        shown = n.value if isinstance(n.value, str) else "~".join(f"{v:,.10g}" for v in (n.value if isinstance(n.value, tuple) else (n.value,)))
        rest = re.match(r"\s*", text[n.cut:]).end() if n.unit != "행사" and n.end > n.cut else 0
        out += [text[at:n.start], shown]
        at = n.cut + rest
    return "".join(out) + text[at:]


def unread(text):
    """read가 읽지 못하고 남은 수가 있는가. 띄어 쓰지 않은 '가격은이만원'이나 '24.000원' 같은 것."""
    left = list(text)
    for n in read(text):
        left[n.start:n.end] = " " * (n.end - n.start)
    return bool(re.search(rf"\d|[{SINO}{BIG}]\s?{WON}", "".join(left)))


def money(n):
    """금액인가. '이만 사천에 드려요'처럼 '원'을 뺀 말도 금액으로 본다."""
    return n.unit == "원" or not n.unit and isinstance(n.same, float) and n.same >= 1000


def equal(a, b):
    """같은 수인가. a: 답의 수, b: 근거의 수. '개'는 통, 병, 포처럼 세는 단위와 같게 본다."""
    if a.same != b.same:
        return False
    counts = {*PACK, *PIECE}
    return (a.unit == b.unit or {a.unit, b.unit} <= counts and "개" in (a.unit, b.unit)
            or money(a) and money(b) or (a.unit, b.unit) == ("명", "분"))
