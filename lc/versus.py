"""규칙, 분류기, LLM의 답을 한 줄에 나란히 놓는다(LC-58). 방송 시험의 비교 모드와 문장 시험이 함께 쓴다.

LLM의 답은 정답이 아니라 비교 기준이다. 줄에는 글이 들어 있으므로 화면과 저장소 밖 파일에만 쓴다.
"""
from . import display
from .classifier import Failed

HIT, MISS, FAILED = "걸림", "안 걸림", "분류기 실패"  # 규칙과 분류기의 결과
BAD, GOOD, UNJUDGED = "위반 의심", "정상", "판정 못 함"  # LLM의 결과
OFF, WAITING, NOT_ASKED = "꺼짐", "확인 중", "묻지 않음"


def row(i, text, rule_ids, words, classifier, asked):
    return {"id": i, "text": text, "rule": HIT if words else MISS, "rule_ids": rule_ids, "words": words,
            "cls": WAITING if classifier else OFF, "scores": None, "cls_why": "",
            "llm": WAITING if asked else NOT_ASKED, "llm_ids": [], "llm_why": ""}


def classify(classifier, r):
    """분류기에 묻고 줄에 적는다. 실패하면 이유를 적는다. 예외를 내지 않는다."""
    try:
        scores = classifier.score(r["text"])
        r.update(scores=scores, cls=HIT if classifier.flagged(scores) else MISS)
    except Exception as e:  # 무엇이 잘못돼도 '확인 중'에 남지 않는다
        r.update(cls=FAILED, cls_why=str(e) if isinstance(e, Failed) else "예상 밖 오류")


def waiting(r):
    return WAITING in (r["cls"], r["llm"])


def differs(r):
    """규칙, 분류기, LLM 가운데 답이 있는 것끼리 의견이 다른가."""
    said = {r["rule"] == HIT}
    if r["cls"] in (HIT, MISS):
        said.add(r["cls"] == HIT)
    if r["llm"] in (BAD, GOOD):
        said.add(r["llm"] == BAD)
    return len(said) > 1


def count(rows):
    """표 위의 네 가지와 답이 없는 수. 분류기가 실패한 문장은 분류기가 걸지 않은 것으로 세지 않는다."""
    bad = [r for r in rows if r["llm"] == BAD]
    quiet = lambda xs: sum(r["rule"] == MISS and r["cls"] == MISS for r in xs)
    return {"llm_bad": len(bad), "rule_caught": sum(r["rule"] == HIT for r in bad), "cls_caught": sum(r["cls"] == HIT for r in bad),
            "cls_missed": quiet(bad), "can_skip": quiet(rows),
            "unjudged": sum(r["llm"] == UNJUDGED for r in rows), "cls_failed": sum(r["cls"] == FAILED for r in rows)}


def cells(r, names, classifier, claim_types):
    """화면의 한 줄: [문장, 규칙, 분류기, LLM, 다른가]."""
    rule = f"{', '.join(r['words'])} → {display.criteria_text(r['rule_ids'], names)}" if r["words"] else MISS
    cls = r["cls"]
    if r["scores"]:
        cls = display.claims_text(r["scores"], classifier.flagged(r["scores"]), claim_types, names)
    elif r["cls_why"]:
        cls = f"{cls} · {r['cls_why']}"
    llm = " · ".join(x for x in (r["llm"], display.criteria_text(r["llm_ids"], names), r["llm_why"]) if x)
    return [r["text"], rule, cls, llm, "다름" if differs(r) else ""]
