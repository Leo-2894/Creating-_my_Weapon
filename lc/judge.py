"""판정기: 프롬프트를 만들고, 모델 응답 JSON을 검증한다. 결과는 검토 후보이며 법적 위반 판정이 아니다."""
import json

from .model_client import OK

VALID, INVALID, NOT_JUDGED = "유효", "판정 무효", "미판정"


def build_prompt(utterance, criteria):
    """utterance에 context(바로 앞 자막)가 있으면 참고로 함께 준다. 없으면 한 줄만 판정한다."""
    before = utterance.get("context")
    ref = f"바로 앞 발언(참고용, 판정 대상 아님): {before}\n" if before else ""
    lines = "\n".join(f"- {c['id']}: {c['name']} — {c['summary']}" for c in criteria)
    return (
        "너는 라이브커머스 화장품 방송 발언을 검토하는 보조자다. 아래 기준 목록에 비추어 발언이 표시·광고 위반 '검토 후보'인지 판단하라. "
        "위반 표현을 부정하거나 인용만 한 문장은 후보가 아니다. 금칙어가 없어도 소비자가 같은 의미로 받아들이면 후보다.\n"
        f"기준 목록:\n{lines}\n"
        f"{ref}발언 ID: {utterance['id']}\n발언: {utterance['text']}\n"
        'JSON 객체 하나만 출력하라: {"utterance_id": "<발언 ID>", "violation_candidate": true|false, '
        '"criterion_ids": ["<기준 ID>", ...], "explanation": "<한국어 한두 문장>"}. '
        "후보가 아니면 criterion_ids는 빈 배열이다. 목록에 없는 기준 ID를 쓰지 마라."
    )


def validate(text, utterance_id, valid_ids):
    """(판정 dict, None) 또는 (None, 무효 사유)를 돌려준다."""
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return None, "깨진 JSON"
    if not isinstance(data, dict):
        return None, "JSON 객체 아님"
    for key, typ in (("utterance_id", str), ("violation_candidate", bool), ("criterion_ids", list), ("explanation", str)):
        if not isinstance(data.get(key), typ):
            return None, f"필수 필드 누락·형식 오류: {key}"
    if data["utterance_id"] != utterance_id:
        return None, "발언 ID 불일치"
    if not all(isinstance(c, str) for c in data["criterion_ids"]):
        return None, "기준 ID 형식 오류: 문자열 아님"
    bad = [c for c in data["criterion_ids"] if c not in valid_ids]
    if bad:
        return None, f"목록에 없는 기준 ID: {bad}"
    if data["violation_candidate"] != bool(data["criterion_ids"]):
        return None, "후보 여부와 기준 ID 불일치"
    return data, None


def judge(utterance, client, criteria):
    """발언 하나를 판정한다. 반환: (CallResult, 판정 상태, 판정 dict 또는 None, 무효 사유)."""
    call = client.complete(build_prompt(utterance, criteria), utterance)
    if call.status != OK:
        return call, NOT_JUDGED, None, call.detail
    data, reason = validate(call.text, utterance["id"], {c["id"] for c in criteria})
    return call, (VALID if data else INVALID), data, reason


def rule_hits(text, criteria):
    """규칙 대조(LC-17): [(기준 ID, 걸린 규칙 단어)]. 띄어쓰기는 무시한다. 부정·인용 문장도 걸린다(의도된 한계)."""
    flat = "".join(text.split())
    return [(c["id"], w) for c in criteria for w in c.get("rule_words", []) if "".join(w.split()) in flat]
