"""답의 금액과 수량을 근거와 견준다(LC-52). 값과 단위가 같아도 뜻(정가와 판매가, 한 개와 묶음, 배송비, 덤)이나 상품이 다르면 같은 수로 보지 않는다.

뜻은 수의 앞뒤 말에서 찾는다. 알 수 없으면 맞다고 하지 않고 답을 버리는 쪽을 고른다. 버린 답 대신 근거를 그대로 보여 준다.
"""
import re
from typing import NamedTuple

from app.product_check import CHECK, CLAUSE
from .numbers import PACK, PIECE, equal, money, read, unread

OWN = "이 상품"
NO_NUMBER, OTHER_MEANING, OTHER_ITEM, ASKED_NUMBER = "근거에 없는 수가 들어 있음", "근거와 뜻이 다른 수일 수 있음", "다른 상품의 말일 수 있음", "질문에 든 수가 근거에 없음"
NO_BUNDLE = "물은 개수의 값이 근거에 없음"
LIST, SALE, OFF, SHIP, OVER, ELSEWHERE, LATER, EXTRA = "정가", "판매가", "할인액", "배송비", "기준 금액", "다른 곳의 값", "다른 때의 값", "추가 금액"
# 금액 앞의 말. 가장 가까운 것을 쓴다
MONEY_BEFORE = [(LIST, "정가|정상가|원래|평소|원가|소비자가|기존|출시가"), (OVER, r"무료\s?배송|기준|최소\s?주문"), (SHIP, "배송비|배송료|택배비"), (OFF, "쿠폰|적립금?|포인트"),
                (ELSEWHERE, "인터넷|백화점|홈쇼핑|마트|타사|면세점|시중|매장|다른 ?데|다른 ?곳"), (LATER, r"어제|지난|저번|예전|작년|내일부터|내일은|다음\s?(?:주|달|번|방송)|방송\s?(?:이\s?)?(?:끝|후|뒤)|끝나"),
                (SALE, "오늘|지금|방송|할인|특가|판매가|세일|행사")]
# 금액 바로 뒤의 말. 앞의 말보다 먼저 본다
MONEY_AFTER = [(OVER, "(?:이상|[을은]?넘|어치|부터|을?채우)"), (OFF, "(?:이나|정도|만큼|이|을|를|씩|더|도)*(?:할인|깎|빼|저렴|싸|쌉|쌀|적립|덜|세일|이득|절약|아끼|아낄|쿠폰|차이)"), (EXTRA, "(?:이|을|를|만)?추가"),
               (LIST, "(?:에(?:팔던|팔았|판매하던|판매했|팔리던)|이?었|이?였|이?던|이?정가|이?원래)")]
GIFT, RETURN, LEAVE, ARRIVE, SHIPPING, KEEP = "덤", "교환", "출발", "도착", "배송", "보관"
TOPICS = [(GIFT, "샘플|증정|사은품|파우치|여행용|미니|리필|덤으로"), (RETURN, "교환|반품|환불"), (LEAVE, "출발|발송|나갑|나가요"), (ARRIVE, "도착|받아 ?보|받으실"), (SHIPPING, "배송|택배"),
          (KEEP, "기한|개봉|뜯|보관|상온|냉장")]
EACH = re.compile(rf"(?:{'|'.join((*PACK, *PIECE, '하나', 'ml', 'g'))})\s?당(?![가-힣])")
GOODS = ("원", "ml", "g", *PACK, *PIECE)  # 어느 상품의 것인지 따지는 단위
COMMON = (SHIP, OVER, SHIPPING, LEAVE, ARRIVE, RETURN)  # 상품 하나의 것이 아닌 수. 앞에서 말한 상품을 잇지 않는다


# '쌀 과자'처럼 이 상품의 말 앞에 다른 이름이 붙으면 다른 상품이다. 앞말이 아래로 끝나거나 아래의 말이면 이름이 아니다
NOT_NAME = re.compile(r".*[은는이가을를의에도만로과와랑고서요면께죠지게한운인된진할던]|그|저|자|네|또|오늘|지금|먼저|다음|이제|다시|그럼|일단|바로|정말|진짜|여기|같이|함께|건|거|것|걸|게|분|신상|신제품|본품|인기|추천|국산|대용량|판매|방송|시험용|[가-힣]?(?:" + "|".join(PACK) + ")")
# 상품 목록에 없는 것의 이름: '비타민은요.', '식혜는 팔천 원'. 아래의 말은 상품이 아니다
SUBJECT = re.compile(r"(?<![가-힣A-Za-z0-9])([가-힣A-Za-z]{2,}?)(?:은|는)(?:요)?(?=[\s.,?!]|$)")
NOT_SUBJECT = re.compile(r".*(?:에|께|게|서|시|하|되|있|없|으|까지|부터|보|오|주|려|리|라|다|지|기|들|이|사|쓰|드)|.*(?:가격|값|금액|가|비|료|법|양|량|때|날|번|개|통|병|박스|상자|세트|묶음|포|봉지|캡슐|분|명)"
                         r"|오늘|지금|이거|이것|이건|그건|저건|우리|여러분|제품|상품|크기|무게|구성|내용물|성분|배송|택배|교환|환불|기한|보관|사용|하루|아침|저녁|점심|고객|회원|방송|행사|혜택|할인|이번|다음|내일|어제|주문|결제|구매|재고|샘플|파우치"
                         r"|사은품|증정품|방법|제형|색상|색깔|뚜껑|용기|포장|전체|전부|모두|하나|둘|셋|본품|원래|평소|요즘|처음|기본|정도|쿠폰|적립금|포인트|인터넷|백화점|홈쇼핑|마트|매장")


class Line(NamedTuple):
    """근거 한 줄. key: 상품 정보는 'P1', 방송은 줄 번호. before: 바로 앞줄의 글(한 문장이 두 줄로 나뉠 수 있다). item: 앞에서 마지막으로 말한 상품."""

    key: object
    text: str
    before: str = ""
    item: str = ""


class Items:
    """상품을 부르는 말 찾기. own: 지금 파는 상품의 말, others: 시험용 상품 전체의 말. 엔진의 상품 종류 단어도 함께 쓴다."""

    def __init__(self, own=(), others=()):
        self.own = set(own)
        words = sorted({*CHECK["items"], *own, *others}, key=len, reverse=True)
        self.find = re.compile("|".join(map(re.escape, words)))

    def all(self, text):
        return [self._name(m[0], text[:m.start()]) for m in self.find.finditer(text)]

    def _name(self, word, front):
        if word not in self.own:
            return word
        name = re.search(r"([가-힣A-Za-z]+) ?$", front)
        if not name or NOT_NAME.fullmatch(name[1]) or name[1] + word in {"".join(w.split()) for w in self.own}:
            return OWN
        return name[1] + word


def subject(text):
    """상품 목록에 없는 것을 말하고 있으면 그 이름. 없으면 ''."""
    names = [x for x in SUBJECT.findall(text) if not NOT_SUBJECT.fullmatch(x)]
    return f"?{names[-1]}" if names else ""


class Seen(NamedTuple):
    """글 속의 수 하나와 그 뜻."""

    num: object
    kind: str  # 금액의 뜻이나 다른 수의 주제. 모르면 ''
    packs: frozenset  # 함께 말한 개수('두 개에 45,000원'). 말하지 않았으면 비어 있다
    outer: frozenset  # packs 가운데 사고파는 단위
    each: bool  # '개당'
    item: str


def _last(pairs, text):
    hits = [(m.start(), m.end(), name) for name, p in pairs for m in re.finditer(p, text)]
    return max(hits)[2] if hits else ""


def _bundle(text):
    nums = [n for n in read(text) if n.unit in (*PACK, *PIECE) and n.same == n.same]
    if not nums and re.search("세트|묶음|묶어", text):
        return frozenset({"세트"}), frozenset({"세트"})
    return frozenset(n.same for n in nums), frozenset(n.same for n in nums if n.unit in PACK)


def seen(text, items, before="", item=""):
    """글에 나온 수와 그 뜻. before: 앞줄, item: 앞에서 마지막으로 말한 상품."""
    nums, out = read(text), []
    for n in nums:
        won = money(n)
        near = [x for x in nums if x is not n and (money(x) or not won)]
        left = max((x.end for x in near if x.end <= n.start), default=None)
        right = min((x.start for x in near if x.start >= n.end), default=len(text))
        own = items.all(text[left or 0:n.start])
        here, tail = text[left or 0:n.start], CLAUSE.split(text[n.end:right])[0]
        head = here
        if left is None and before:
            head = before[max((x.end for x in read(before) if money(x) or not won), default=0):] + " " + here
        packs = outer = frozenset()
        if won:
            kind = next((k for k, p in MONEY_AFTER if re.match(p, "".join(tail.split()))), "") or _last(MONEY_BEFORE, head)
            packs, outer = _bundle(head)
            if not packs:
                packs, outer = _bundle(tail)
        else:
            kind = _last(TOPICS, here) or _last(TOPICS, tail) or _last(TOPICS, head)
            if kind == SHIPPING:  # '배송: 2일 안에 출발'은 도착이 아니다
                kind = _last(TOPICS, tail) if _last(TOPICS, tail) in (LEAVE, ARRIVE) else kind
        carried = ""
        if n.unit in ("", *GOODS) and kind not in COMMON:
            near_before = left is None and not items.all(before) and subject(before)
            carried = subject(here) or (items.all(tail) or [""])[-1] or near_before or item
        out.append(Seen(n, kind, packs, outer, bool(won and EACH.search(head)), own[-1] if own else carried))
    return out


def _kind_ok(a, b, won):
    if won:
        return (a or SALE) == (b or SALE)
    if GIFT in (a, b):
        return a == b
    return not a or not b or a == b or SHIPPING in (a, b) and {a, b} <= {SHIPPING, LEAVE, ARRIVE}


def _packs_ok(want, have, outer):
    """want: 답이나 질문이 말한 개수, have: 근거가 말한 개수. 1은 말하지 않은 것과 같다."""
    return want - {1} <= have and outer - {1} <= want


def _item_ok(have, target, text):
    if have.startswith("?"):
        return have[1:] in text
    if not have or have == OWN:
        return not target or OWN in target
    return have in target


def check(answer, question, cited, items, past=""):
    """답 한 줄의 수가 근거(cited: Line 목록)와 맞는가. 맞으면 '', 아니면 버리는 이유. past: 앞선 질문과 답('그건 얼마야?'가 가리키는 것)."""
    asked_items = set(items.all(question) or items.all(past)[-1:])
    evidence = [s for x in cited for s in seen(x.text, items, x.before, x.item)]
    said = seen(answer, items)
    if unread(answer):
        return NO_NUMBER
    for s in said:
        n = s.num
        if n.unit == "일" and n.same == 1 and re.match(r"에?\s*(?:한|두|세|\d)", answer[n.end:]):  # '하루에 두 번'의 하루
            continue
        if n.same != n.same:  # 읽을 수 없는 수는 근거에 글자 그대로 있어야 한다
            if any(answer[n.start:n.end] in x.text for x in cited):
                continue
            return NO_NUMBER
        same = [e for e in evidence if equal(n, e.num)]
        if not same:
            return NO_NUMBER
        won = money(n)
        kind, packs = s.kind or _last(MONEY_BEFORE if won else TOPICS, question), s.packs or _bundle(question)[0]
        same = [e for e in same if _kind_ok(kind, e.kind, won) and (not won or _packs_ok(packs, e.packs, e.outer) and s.each == e.each)]
        if not same:
            return OTHER_MEANING
        target = {s.item} if s.item and s.item[0] != "?" else set(items.all(answer)) or asked_items
        if n.unit in ("", *GOODS) and not any(e.kind in COMMON or _item_ok(e.item, target, f"{question} {answer} {past}") for e in same):
            return OTHER_ITEM
    missing = [q for q in read(question) if not any(equal(q, e.num) for e in evidence)]
    if any(q.unit in PACK and q.same != 1 for q in missing):  # "네 박스는?"에 두 박스의 값
        return NO_BUNDLE
    if not said and any(q.unit in (*GOODS, "%") or re.match("네|예|맞|그렇", answer) for q in missing):  # "2만 원 맞죠?"에 "네, 맞습니다"
        return ASKED_NUMBER
    target = set(items.all(answer)) | asked_items or {OWN}
    talked = [set(items.all(x.text)) for x in cited if not re.search("배송|택배|교환|반품|환불", x.text)]
    if talked and all(t and not t & {*target, OWN} for t in talked):  # 수가 없어도 다른 상품의 말로 답하면 버린다
        return OTHER_ITEM
    return ""


def plain(x):
    """묶음도 정가도 아닌, 이 상품 한 개의 판매가인가."""
    return (x.kind or SALE) == SALE and not x.packs & x.outer - {1} and not x.each


def differ(a, b):
    """단위와 뜻이 같은데 값이 다른 수가 있는가. a, b: Seen 목록."""
    sure = lambda x, y: x.num.unit in ("원", "ml", "g") or x.kind and y.kind  # 다른 수는 무엇의 수인지 둘 다 알 때만 견준다
    return any(x.num.unit == y.num.unit and x.num.same != y.num.same and sure(x, y) and x.packs - {1} == y.packs - {1} and x.each == y.each
               and (x.item or OWN) == (y.item or OWN) == OWN and _kind_ok(x.kind, y.kind, money(x.num)) for x in a for y in b)
