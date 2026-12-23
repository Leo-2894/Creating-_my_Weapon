"""상품군 데이터팩(LC-57): 기준, 규칙 단어, 대신 쓸 표현, 주장 유형, 시험용 상품이 상품군마다 한 파일에 있다. 상품군을 더하려면 파일을 더하고 FILES에 적는다."""
from .runner import load

FILES = ("criteria.json", "health.json", "food.json")  # 첫 줄이 기본이다. 화장품은 엔진과 같은 파일을 쓴다
INSULT = "욕설·비방"  # 모든 상품군에 똑같이 쓴다. 상품군의 기준에 잇지 않는다
CLAIMS = ("질병 치료·예방", "몸의 변화", "전문가·기관 추천", "효과·안전 보장", "최고·유일 비교", "원료·성분 효과", "체험담", INSULT)
MAX_APPROVED = 300
GIVEN, TYPED, MISSING, UNUSED = "시험용 상품의 문구", "직접 적음", "없음", "쓰지 않음"
NO_APPROVED = "인정받은 기능성을 몰라 정상인 말에도 경고가 울릴 수 있습니다"
NOT_MEASURED = "앞말을 함께 보는 판정은 화장품으로만 쟀습니다. 이 상품군에서는 아직 재지 않았습니다"


def read():
    """상품군 이름 → 데이터팩."""
    return {p["category"]: p for p in map(load, FILES)}


def pick(category=None, product=None, approved=None):
    """재생 한 번에 쓸 것을 한꺼번에 고른다. approved: 인정받은 기능성 문구. None이면 고른 상품의 것을 쓴다.
    기준과 인정 문구가 다른 상품군의 것과 섞이지 않게, 인정 문구를 쓰지 않는 상품군에서는 받은 문구를 버린다."""
    packs = read()
    pack = next((p for name, p in packs.items() if name == (category or next(iter(packs)))), None)  # 글이 아닌 값이 와도 거절한다
    if not pack:
        raise ValueError("목록에 없는 상품군입니다")
    item = next((x for x in pack["products"] if x["name"] == (product or pack["products"][0]["name"])), None)
    if not item:
        raise ValueError("이 상품군에 없는 상품입니다")
    if approved is not None and not isinstance(approved, str):
        raise ValueError("인정받은 기능성은 글로 적어 주세요")
    text = " ".join((item["approved"] if approved is None else approved).split())
    if len(text) > MAX_APPROVED:
        raise ValueError(f"인정받은 기능성은 {MAX_APPROVED}자까지 적을 수 있습니다")
    kind = UNUSED if not pack["needs_approved"] else MISSING if not text else GIVEN if text == item["approved"] else TYPED
    return {"category": pack["category"], "product": item["name"], "approved": "" if kind == UNUSED else text, "approved_kind": kind,
            "criteria": pack["criteria"], "claim_types": pack["claim_types"]}
