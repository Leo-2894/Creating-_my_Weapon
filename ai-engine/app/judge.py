"""판정기: 프롬프트를 만들고, 모델 응답 JSON을 검증한다.

결과는 검토 후보이며 법적 위반 판정이 아니다.
"""

import json
from collections.abc import Collection
from typing import Any

from .model_client import OK, CallResult, Client
from .rules import JOIN_GAP_S, joined_hits, rule_hits

# 규칙은 rules.py에 있다. 시연 페이지와 도구가 judge.rule_hits로 부른다
__all__ = [
    "COSMETIC",
    "INVALID",
    "JOIN_GAP_S",
    "NOT_JUDGED",
    "VALID",
    "build_prompt",
    "joined_hits",
    "judge",
    "rule_hits",
    "validate",
]

VALID, INVALID, NOT_JUDGED = "유효", "판정 무효", "미판정"
COSMETIC = "화장품"  # 엔진 서버는 이 상품군으로만 돈다


# LC-51에서 고정하고 잰 글이다. 고치면 다시 재야 한다(docs/adr/0002-judge-routing.md)
BEFORE_ROLE = (
    "판정 대상은 '발언'뿐이다. '앞말'은 발언 바로 전에 한 말이고, "
    "발언의 뜻을 알기 위한 참고다. 이 순서로 판단하라.\n"
    "1. 앞말이 발언을 거짓 후기나 잘못된 광고처럼 남의 틀린 말로 소개했으면, "
    "발언은 그것을 옮긴 인용이다. 발언의 글이 위반이어도 후보가 아니다.\n"
    "2. 앞말로 보아 발언이 이 제품이 아닌 다른 것에 대한 말이면 후보가 아니다.\n"
    "3. 그 밖에는 발언이 가리키거나 생략한 것을 앞말에서 찾아 채운다. "
    "채운 뜻이 위반이면 발언만으로는 드러나지 않아도 후보다.\n"
    "4. 위반이 앞말에만 있고 발언은 다른 이야기면 후보가 아니다.\n"
)


def build_prompt(
    utterance: dict[str, Any],
    criteria: list[dict[str, Any]],
    before: str = "",
    category: str = COSMETIC,
    approved: str = "",
) -> str:
    """before: 발언 바로 전에 한 말(units.Units.before). 없으면 발언만 묻는다.

    category: 상품군, approved: 상품이 인정받은 기능성 문구(LC-57).
    둘 다 주지 않으면 화장품 지시문이다.
    """
    benefit = f"이 상품이 인정받은 기능성: {approved}\n" if approved else ""
    context = f"{BEFORE_ROLE}앞말: {before}\n" if before else ""
    lines = "\n".join(f"- {c['id']}: {c['name']} — {c['summary']}" for c in criteria)
    return (
        f"너는 라이브커머스 {category} 방송 발언을 검토하는 보조자다. "
        "아래 기준 목록에 비추어 발언이 표시·광고 위반 '검토 후보'인지 판단하라. "
        "위반 표현을 부정하거나 인용만 한 문장은 후보가 아니다. "
        "금칙어가 없어도 소비자가 같은 의미로 받아들이면 후보다.\n"
        f"기준 목록:\n{lines}\n{benefit}{context}"
        f"발언 ID: {utterance['id']}\n발언: {utterance['text']}\n"
        'JSON 객체 하나만 출력하라: {"utterance_id": "<발언 ID>", '
        '"violation_candidate": true|false, '
        '"criterion_ids": ["<기준 ID>", ...], "explanation": "<한국어 한두 문장>"}. '
        "후보가 아니면 criterion_ids는 빈 배열이다. 목록에 없는 기준 ID를 쓰지 마라."
    )


def validate(
    text: str, utterance_id: str, valid_ids: Collection[str]
) -> tuple[dict[str, Any] | None, str | None]:
    """(판정 dict, None) 또는 (None, 무효 사유)를 돌려준다."""
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return None, "깨진 JSON"
    if not isinstance(data, dict):
        return None, "JSON 객체 아님"
    for key, typ in (
        ("utterance_id", str),
        ("violation_candidate", bool),
        ("criterion_ids", list),
        ("explanation", str),
    ):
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


def judge(
    utterance: dict[str, Any],
    client: Client,
    criteria: list[dict[str, Any]],
    before: str = "",
    category: str = COSMETIC,
    approved: str = "",
) -> tuple[CallResult, str, dict[str, Any] | None, str | None]:
    """발언 하나를 판정한다. 반환: (CallResult, 판정 상태, 판정 dict 또는 None, 무효 사유)."""
    prompt = build_prompt(utterance, criteria, before, category, approved)
    call = client.complete(prompt, utterance)
    if call.status != OK:
        return call, NOT_JUDGED, None, call.detail
    data, reason = validate(call.text, utterance["id"], {c["id"] for c in criteria})
    return call, (VALID if data else INVALID), data, reason
