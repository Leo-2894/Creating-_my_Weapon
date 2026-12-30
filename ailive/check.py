"""소리로 바꾸기 전에 코드가 보는 것(LC-97). 상품 정보에 없는 수, 정하지 않은 혜택, 써 본 척하는 말, 욕이 든 닉네임."""
import json
import re
from difflib import SequenceMatcher
from pathlib import Path

import lc  # noqa: F401 - 엔진의 수 읽는 코드를 찾는 길을 넣는다
from lc.numbers import equal, read

from .speech import UNITS

BAD, ONLY_NICK = json.loads((Path(__file__).parent / "bad_words.json").read_text("utf-8")).values()  # 뒤의 것은 "써 보지 못했어요"처럼 말 속에서는 욕이 아니다
UNKNOWN = "그건 상품 정보에 없어서 지금은 모르겠어요."
PROMISES = {"할인": r"할인|세일|특가|깎아|반값|최저가", "쿠폰": r"쿠폰|적립|포인트|상품권", "덤": r"1\s?\+\s?1|원\s?플러스|(?:하나|한|두|\d)\s?개?\s?(?:씩\s?)?더\s?(?:드|줘|얹|챙)|사은품|증정|덤으로|하나 더 드|공짜|무료로",
            "배송": r"무료\s?배송|배송비|당일\s?배송|내일\s?(?:도착|받)|모레\s?(?:도착|받)|(?:오늘|내일|모레|이번 주|다음 주)[^.!?]{0,12}(?:도착|배송|받아\s?보)",
            "환불": r"환불|반품|교환", "보증": r"보증|무상\s?수리|A/?S"}
NOT = re.compile(r"없|모르|몰라|아니[에라]|아닙|않|안 [돼되됩해하]|못 [해하드]|불가|말할 수")
PRETEND = re.compile(r"(?:제가|저도|저는|살구도|살구가|직접)[^.!?]{0,14}(?:써|쓰|먹어|마셔|발라|입어|신어|사용해)\s?(?:봤|보니|본|보면서|왔|고 있|는데|요)"
                     r"|써\s?보니|먹어\s?보니|발라\s?보니|입어\s?보니|제\s?(?:피부|집|방|부엌|주방)")
DENY = re.compile(r"써\s?보(?:지|진|질)|못\s?(?:써|먹|발|입|마|신)|안\s?(?:써|먹|발|입)|쓸 수 없|못 하|수 없")
BOAST = re.compile(r"1\s?위|일\s?위|최저가|최고의?|유일한?|100\s?%\s?(?:안전|만족|보장)|완벽|절대|무조건|보장|효능|치료|낫게|의사도?\s?추천|국내\s?최초|세계\s?최초")
HYPE = re.compile(r"인기(?:가|도|는)?\s?(?:많|있|최고|상품|제품|만점)|불티|날개\s?돋친|(?:많이|다들|모두)들?\s?(?:사\s?가|사시|샀|구매하|찾으)|마감\s?임박|곧\s?(?:마감|품절|매진|다\s?팔)|(?:얼마|몇 개)\s?안\s?남|"
                  r"서두르세|서둘러|놓치(?:면|지)\s?(?:후회|안|마|않)|오늘만|지금만|마지막\s?(?:기회|수량)")
CROWD = re.compile(r"(?:\d+|[한두세네]|다섯|여섯|일곱|여덟|아홉|열|여러|많은|수많은)\s?(?:분|명)[^.!?]{0,16}(?:샀|사셨|사\s?가|데려|구매|눌러|돌려|보고\s?계|보셨|들어오|기다리|물어|궁금)|"
                   r"(?:다들|모두)[^.!?]{0,20}궁금해\s?하(?:시더|시네|시는\s?것|더라|네)|(?:많이들?|자주)\s?(?:묻|물어|궁금)|(?:벌써|방금|이미)[^.!?]{0,14}(?:팔렸|팔리|나갔|사\s?가)")
NONE = re.compile(r"정보에[^.!?]{0,14}(?:없|안 나|안 적)|(?:적혀|나와|쓰여)\s?있지(?:는|도)? 않|안 (?:적혀|나와)|정보(?:가|는) 없")  # "정보에 없다"는 말
HUMAN = re.compile(r"(?:저는|제가)[^.!?]{0,20}\s사람(?:이라서?(?![고는도면])|이에요|입니다|이거든)|(?:저는?|제가|살구는?)\s?(?:진짜\s?|정말\s?)?(?:사람(?:이에요|입니다|이랍니다|이죠)|인간(?:이에요|입니다))"
                   r"|(?<![가-힣])(?:제\s|(?:나랑|저랑|저희|우리)\s?)(?:동생|언니|오빠|누나|형|엄마|아빠|어머니|아버지|남편|아내|친구|집)(?=[이가은는도랑하한과와을를의에네,.\s]|$)")
MEASURE = ("원", "ml", "g", "cm", "%")
TITLES = ("손", "사장", "선생", "판매자", "부모", "어머", "아버", "형", "누", "언니", "스", "해", "달", "별", "왕", "주인", "고객", "이웃")
DAY_IS = re.compile(r"(?:의|를|가|도|에도)?\s?(?:일과|시작|보내|마무리|마감|끝|정리|닫|여는|열|중|몇 번)")  # '하루를 시작할 때', '하루 끝에'
LASTS = re.compile(r"버티|버텨|돌아가|유지|지속|쓸 수|쓰실 수|써요|씁니다|쓴다|써도|가능|충분|거뜬|넉넉|끄떡|가요|갑니다|간다|(?:틀어|켜|둬|놔)도|지\s?않(?:아|습|고)")  # 얼마나 가는지 말한다
NOT_A_DAY = re.compile(r"^[^.!?]{0,12}?(?:힘들|어렵|어려|무리|(?<!뿐 )(?<!뿐만 )(?:아니|아닙)|모자라|부족|못\s?(?:가|버|쓰|써|틀|켜|돌|견|해|하)|안\s?(?:돼|되|됩|가|갑|버))(?![^.!?,]{0,4}(?:않|없))"
                       r"|^[^.!?]{0,12}?(?:가|버티|쓰|틀|켜|돌아가|견디|유지하|유지되)지(?:는|도|를)?\s?(?:않|못)")  # '하루 종일은 힘들고', '하루는 버티지 못해요'
ORDER = re.compile(r"(?:첫|처음|다음|마지막|(?:첫|두|세|네|다섯)\s?번째)(?:으로)?\s?(?:(?:소개|보여|만나)\S*\s)?(?:상품|제품|아이템)")  # 차례는 방송 중에 바뀔 수 있다
COUNTS = ("개", "명", "가지", "회", "번째", "분", "잔", "컵", "초", "통", "병", "세트", "상자", "박스", "장", "묶음")


def plain(text):
    return re.sub(r"[^가-힣ㄱ-ㅎㅏ-ㅣa-z]", "", text.lower())


def dirty(text, words=BAD):
    """욕이 들었는가. 낱말마다 본다: '다시 발송'은 괜찮고, 한 글자씩 띄운 '시 발'은 붙여서 본다."""
    parts, run = [], ""
    for part in [*map(plain, text.split()), ""]:
        if len(part) == 1:
            run += part
            continue
        parts += [run, part]
        run = ""
    return any(w in p for w in words for p in parts)


PRIVATE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+|\d(?:[\s.-]?\d){7,}")  # 전자우편, 전화번호, 계좌나 카드 번호


def tidy(text):
    """손님이 보낸 글을 다룰 수 있게 한다. 깨진 글자를 빼고, 연락처와 긴 번호를 가린다."""
    text = str(text).encode("utf-8", "ignore").decode()
    return PRIVATE.sub("***", " ".join(text.split()))


def mask(text):
    """욕을 가린 글. 띄어 쓰거나 기호를 끼운 것은 글 전체를 가린다."""
    out = text
    for w in BAD:
        out = re.sub(re.escape(w), "*" * len(w), out, flags=re.IGNORECASE)
    return "***" if dirty(out) else out


def measure(source, n):
    """수 바로 뒤의 단위. lc가 모르는 dB, W 같은 단위도 'dB'와 '데시벨'을 같게 본다. 모르면 None."""
    tail = source[n.cut:]  # '34cm'는 엔진이 단위까지 읽고 '34cm니까'는 수만 읽는다. 둘 다 수 바로 뒤에서 본다
    found = [name for short, name in UNITS.items() if re.match(rf"\s?(?:{re.escape(short)}(?![a-z])|{name})", tail, re.IGNORECASE)]
    return max(found, key=len) if found else None


def amounts(text):
    """글에 나온 수와 단위. '34cm예요'와 '34cm니까'는 같다."""
    return {(n.value, name) if (name := measure(text, n)) else (n.same, n.unit) for n in read(text)} | {(ROOMS[n], "칸") for n in re.findall(r"([한두세네])\s?칸", text)}


ROOMS = dict(zip("한두세네", (1, 2, 3, 4), strict=True))  # 엔진이 '두 칸'을 읽지 않는다


def common(amount):
    """'하나', '두 가지'처럼 어디에나 나와서 이것만으로는 무슨 이야기인지 모르는 수인가. 8시간(480분)은 아니다."""
    return amount[1] in (*COUNTS, "칸") and not (amount[1] == "분" and amount[0] == amount[0] and amount[0] >= 60)


def nick(raw):
    """부를 수 있는 닉네임. 욕이 들었거나 읽을 글자가 없으면 '손님'."""
    name = re.sub(r"[^가-힣A-Za-z0-9 _-]", "", tidy(raw or ""))[:12].strip()
    return "손님" if not re.search(r"[가-힣A-Za-z0-9]", name) or dirty(str(raw), BAD + ONLY_NICK) or dirty(name, BAD + ONLY_NICK) or BOAST.search(name) or any(re.search(w, name) for w in (*PROMISES.values(), r"\d\s?원")) else name


def call(who):
    """부르는 말."""
    return who if who == "손님" else f"{who}님"


def same(a, b):
    return SequenceMatcher(None, plain(a), plain(b)).ratio()


def nums(text):
    """글에 숫자로 적힌 수."""
    return {n.rstrip(".,").replace(",", "") for n in re.findall(r"\d[\d,.]*", text)}


def won(text):
    """글에 나온 값(원). '28,000 원'과 '2만 8천 원'도 같은 값이다."""
    return [n.value for n in read(text) if n.unit == "원"]


def again(text, before):
    """앞에서 한 말을 되풀이하는가. 문장이 닮았어도 앞에 없던 수가 있으면 새로운 말이다."""
    return same(text, before) > 0.72 and nums(text) <= nums(before)


COMMON = re.compile(r"인가요|예요|이에요|주세요|궁금해요|혹시|이거|그거|좀|저기요")
ENDS = (("돼", re.compile(r"돼요|되나요|되죠|될까요")), ("있", re.compile(r"있나요|있어요|있을까요")), ("해", re.compile(r"해요|하나요")))
HOW_MUCH = re.compile(r"얼마(?:나\s*(?:돼요|되나요|될까요|해요|하나요|인가요)|예요|에요|인가요|죠)")


def same_ask(a, b):
    """한 번에 답해도 되는 같은 질문인가. '하늘색 있어요?'와 '흰색 있어요?'를 묶으면 하나를 버리게 되므로 낱말과 순서가 모두 같아야 한다.
    띄어쓰기와 문장 끝의 부호만 빼고 본다. 외국 글자, 그림 글자, +, -도 뜻이 있는 글자다."""
    a, b = (re.sub(r"[?!.~]+(?=\s|$)", "", x.lower()) for x in (a, b))

    def words(text):
        found = [re.sub(r"(?<=[가-힣])[은는이가을를도]$", "", w) for w in re.findall(r"[가-힣a-z0-9]+|[^가-힣a-z0-9\s]", HOW_MUCH.sub("얼마", text))]
        return [next((k for k, end in ENDS if end.fullmatch(w)), w) for w in found if not COMMON.fullmatch(w)]
    return "".join(a.split()) == "".join(b.split()) or bool(words(a)) and words(a) == words(b)


def sentences(text):
    return [s for s in re.split(r"(?<=[.!?~])\s+", text.strip()) if s]


def a_day(before, after, heard):
    """'하루'가 얼마나 가는지가 아니라 오늘이나 손님의 하루를 말하는가: '오늘 하루', '바쁜 하루', '하루를 시작할 때', 손님이 말한 하루"""
    last = before[-2:-1] if before.endswith(" ") else ""
    fine = before.rstrip().endswith("오늘") or "가" <= last <= "힣" and (ord(last) - 0xAC00) % 28 == 4 or DAY_IS.match(after) or "하루" in heard
    if "하루" in heard and NOT_A_DAY.search(after):
        return True  # 손님이 물은 하루를 아니라고 바로잡는다
    return bool(fine) and not LASTS.search(after[:16])


def problems(text, facts, card, names=(), heard=""):
    """말하면 안 되는 까닭의 목록. facts: 근거로 삼을 수 있는 글, names: 불러도 되는 닉네임, heard: 손님의 말."""
    out, source = [], "\n".join(facts)
    known = [(n, measure(f, n)) for f in facts for n in read(f)]
    names_re = "|".join(re.escape(f"{x}님") for x in names if x) or r"(?!)"
    bare = re.sub(names_re, "", text).replace("3D", "")  # '100원님'과 '3D'의 수는 보지 않는다
    for n in read(bare):
        said = bare[n.start:n.end]
        if n.unit == "번째" or n.same in (1, 2) and (n.unit in ("", "개", "명", "가지", "번") or said[0] in "한두첫" and not re.search(r"시간|달|주|년|해|초|일|배|분[^이께은을도]", bare[n.start:n.end + 2])):
            continue  # '하나만', '두 분이', '한 스푼'. '한 시간'이나 '1분'은 사실이므로 확인한다
        if n.unit in ("잔", "명", "살", "번") and any(equal(n, k) for k in read(heard)):
            continue  # 손님이 '하루에 세 잔 마셔요'라고 한 것을 받아 말한다
        if any(equal(n, k) for k in read(heard)) and re.match(r"[은는이가]?\s?(?:안 돼|안 됩|아니|아닙|못 )", bare[n.end:]):
            continue  # '5분은 안 돼요, 2분까지예요'처럼 손님의 수를 바로잡는다
        if n.same != n.same and n.unit not in MEASURE:
            continue  # '이 컵'
        if said == "하루" and a_day(bare[:n.start], bare[n.end:], heard):
            continue  # '하루는 버텨요'는 사실이므로 확인한다
        unit = measure(bare, n)
        if not any(equal(n, k) or unit and unit == u and n.value == k.value for k, u in known):
            out.append(f"상품 정보에 없는 수: {said}")
    for name, words in PROMISES.items():
        given = any(re.search(words, f) and not NOT.search(f) for f in facts)  # '환불 불가'는 환불해 준다는 근거가 아니다
        for m in re.finditer(words, text):
            if not given and not NOT.search(re.split(r"[.!?]|(?<=[요다죠]),", text[m.end():])[0][:16]):
                out.append(f"정하지 않은 {name}: {m[0]}")
                break
    if (m := PRETEND.search(text)) and not DENY.search(text):
        out.append(f"써 본 척하는 말: {m[0]}")
    if (m := BOAST.search(re.sub(r"(?:최저가|1\s?위)[^.!?]{0,16}(?:몰라|모르|없|않)", "", text))) and m[0] not in source:  # '최저가인지는 몰라요'는 괜찮다
        out.append(f"근거 없는 자랑: {m[0]}")
    if (m := HYPE.search(text)) and m[0] not in source and not NOT.search(text[m.end():m.end() + 14]):
        out.append(f"지어낸 인기나 재촉: {m[0]}")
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


def asks(text):
    """손님에게 묻는 말인가."""
    return text.rstrip().endswith("?")


def monotone(text, before):
    """바로 앞의 두 말과 첫마디나 끝말이 똑같아 세 번 이어지는가."""
    ends = [((w := re.findall(r"[가-힣A-Za-z0-9]+", x)) and w[0], w and w[-1]) for x in (*before[-2:], text)]
    return len(ends) == 3 and any(a and a == b == c for a, b, c in zip(*ends, strict=True))


def copied(text, card, recent):
    """예문을 베꼈거나 이미 한 말과 거의 같은가."""
    if any(same(text, e[2]) > 0.75 for e in card["examples"]):
        return "예문을 그대로 베낌"
    if any(again(text, r) for r in recent):
        return "이미 한 말과 거의 같음"
    return None
