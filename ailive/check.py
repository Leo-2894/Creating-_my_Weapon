"""소리로 바꾸기 전에 코드가 보는 것(LC-97). 상품 정보에 없는 수, 정하지 않은 혜택, 써 본 척하는 말, 욕이 든 닉네임."""
import json
import re
from difflib import SequenceMatcher
from pathlib import Path

import lc  # noqa: F401 - 엔진의 수 읽는 코드를 찾는 길을 넣는다
from lc.numbers import equal, read

BAD = json.loads((Path(__file__).parent / "bad_words.json").read_text("utf-8"))
UNKNOWN = "그건 상품 정보에 없어서 지금은 모르겠어요."
PROMISES = {"할인": r"할인|세일|특가|깎아|반값|최저가", "쿠폰": r"쿠폰|적립|포인트|상품권", "덤": r"사은품|증정|덤으로|하나 더 드|공짜|무료로",
            "배송": r"무료\s?배송|배송비|당일\s?배송|내일\s?(?:도착|받)|모레\s?(?:도착|받)|(?:오늘|내일|모레|이번 주|다음 주)[^.!?]{0,12}(?:도착|배송|받아\s?보)",
            "환불": r"환불|반품|교환", "보증": r"보증|무상\s?수리|A/?S"}
PRETEND = re.compile(r"(?:제가|저도|저는|살구도|살구가|직접)[^.!?]{0,14}(?:써|쓰|먹어|마셔|발라|입어|신어|사용해)\s?(?:봤|보니|본|보면서|왔|고 있|는데|요)"
                     r"|써\s?보니|먹어\s?보니|발라\s?보니|입어\s?보니|제\s?(?:피부|집|방|부엌|주방)")
DENY = re.compile(r"써\s?보(?:지|진|질)|못\s?(?:써|먹|발|입|마|신)|안\s?(?:써|먹|발|입)|쓸 수 없|못 하|수 없")
BOAST = re.compile(r"1\s?위|일\s?위|최저가|최고의?|유일한?|100\s?%\s?(?:안전|만족|보장)|완벽|절대|무조건|보장|효능|치료|낫게|의사도?\s?추천|국내\s?최초|세계\s?최초")
HUMAN = re.compile(r"(?:저는?|제가|살구는?)\s?(?:진짜\s?|정말\s?)?(?:사람(?:이에요|입니다|이랍니다|이죠)|인간(?:이에요|입니다))")
MEASURE = ("원", "ml", "g", "cm", "%")
TITLES = ("손", "사장", "선생", "판매자", "부모", "어머", "아버", "형", "누", "언니", "스", "해", "달", "별", "왕", "주인", "고객", "이웃")
COUNTS = ("개", "명", "가지", "회", "번째", "분", "잔", "컵", "초", "통", "병", "세트", "상자", "박스", "장", "묶음")


def plain(text):
    return re.sub(r"[^가-힣ㄱ-ㅎㅏ-ㅣa-z]", "", text.lower())


def dirty(text):
    low = plain(text)
    return any(w in low for w in BAD)


def mask(text):
    """욕을 가린 글. 띄어 쓰거나 기호를 끼운 것은 글 전체를 가린다."""
    out = text
    for w in BAD:
        out = re.sub(re.escape(w), "*" * len(w), out, flags=re.IGNORECASE)
    return "***" if dirty(out) else out


def nick(raw):
    """부를 수 있는 닉네임. 욕이 들었거나 읽을 글자가 없으면 '손님'."""
    name = re.sub(r"[^가-힣A-Za-z0-9 _-]", "", str(raw or ""))[:12].strip()
    return "손님" if not re.search(r"[가-힣A-Za-z0-9]", name) or dirty(str(raw)) or dirty(name) else name


def same(a, b):
    return SequenceMatcher(None, plain(a), plain(b)).ratio()


def sentences(text):
    return [s for s in re.split(r"(?<=[.!?~])\s+", text.strip()) if s]


def problems(text, facts, card, names=()):
    """말하면 안 되는 까닭의 목록. facts: 근거로 삼을 수 있는 글, names: 불러도 되는 닉네임."""
    out, source = [], "\n".join(facts)
    known = [n for f in facts for n in read(f)]
    for n in read(re.sub("|".join(re.escape(f"{x}님") for x in names if x) or r"(?!)", "", text).replace("3D", "")):  # '100원님'의 수는 보지 않는다
        if n.unit in ("", *COUNTS) and n.same in (1, 2) or n.unit == "번째":
            continue  # '하나만', '두 분', '첫 번째'
        if n.same != n.same and n.unit not in MEASURE or text[n.start:n.end] == "하루":
            continue  # '이 컵', '오늘 하루'
        if not any(equal(n, k) for k in known):
            out.append(f"상품 정보에 없는 수: {text[n.start:n.end]}")
    for name, words in PROMISES.items():
        m = re.search(words, text)
        if m and not re.search(words, source) and not re.search(r"없|모르|아니|몰라|못", text[m.end():m.end() + 25]):
            out.append(f"정하지 않은 {name}: {m[0]}")
    if (m := PRETEND.search(text)) and not DENY.search(text):
        out.append(f"써 본 척하는 말: {m[0]}")
    if (m := BOAST.search(text)) and m[0] not in source:
        out.append(f"근거 없는 자랑: {m[0]}")
    if m := HUMAN.search(text):
        out.append(f"사람인 척하는 말: {m[0]}")
    out += [f"카드가 금지한 말: {w}" for w in card["never"] if w in text]
    if "○" in text:
        out.append("이름이 빠짐")
    for m in re.finditer(r"([가-힣A-Za-z0-9_-]+)님", text):
        if m[1] not in TITLES and not any(x and x.split()[-1] == m[1] for x in names):
            out.append(f"없는 손님을 부름: {m[0]}")
    if dirty(text):
        out.append("욕")
    if not re.search(r"[가-힣]", text):
        out.append("한국어가 아님")
    if len(text) > 130:
        out.append("너무 긺")
    return out


def copied(text, card, recent):
    """예문을 베꼈거나 이미 한 말과 거의 같은가."""
    if any(same(text, e[2]) > 0.75 for e in card["examples"]):
        return "예문을 그대로 베낌"
    if any(same(text, r) > 0.72 for r in recent):
        return "이미 한 말과 거의 같음"
    return None
