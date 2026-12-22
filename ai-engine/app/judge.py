"""판정기: 프롬프트를 만들고, 모델 응답 JSON을 검증한다.

결과는 검토 후보이며 법적 위반 판정이 아니다.
"""

import json
from collections.abc import Collection
from typing import Any

from .model_client import OK, CallResult, Client

VALID, INVALID, NOT_JUDGED = "유효", "판정 무효", "미판정"
JOIN_GAP_S = 1.0  # 이보다 떨어진 두 줄은 규칙 검사에서 잇지 않는다


def build_prompt(utterance: dict[str, Any], criteria: list[dict[str, Any]]) -> str:
    lines = "\n".join(f"- {c['id']}: {c['name']} — {c['summary']}" for c in criteria)
    return (
        "너는 라이브커머스 화장품 방송 발언을 검토하는 보조자다. "
        "아래 기준 목록에 비추어 발언이 표시·광고 위반 '검토 후보'인지 판단하라. "
        "위반 표현을 부정하거나 인용만 한 문장은 후보가 아니다. "
        "금칙어가 없어도 소비자가 같은 의미로 받아들이면 후보다.\n"
        f"기준 목록:\n{lines}\n"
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
    utterance: dict[str, Any], client: Client, criteria: list[dict[str, Any]]
) -> tuple[CallResult, str, dict[str, Any] | None, str | None]:
    """발언 하나를 판정한다. 반환: (CallResult, 판정 상태, 판정 dict 또는 None, 무효 사유)."""
    call = client.complete(build_prompt(utterance, criteria), utterance)
    if call.status != OK:
        return call, NOT_JUDGED, None, call.detail
    data, reason = validate(call.text, utterance["id"], {c["id"] for c in criteria})
    return call, (VALID if data else INVALID), data, reason


def _flat(text: str) -> tuple[str, set[int]]:
    """띄어쓰기를 없앤 글과, 어절의 첫 글자 위치(맨 앞의 따옴표, 괄호 같은 기호는 건너뛴다)."""
    flat, starts = "", set()
    for word in text.split():
        starts.add(len(flat) + next((i for i, ch in enumerate(word) if ch.isalnum()), 0))
        flat += word
    return flat, starts


def _found(word: str, criterion: dict[str, Any], flat: str, starts: set[int]) -> bool:
    """rule_words_at_start에 든 단어는 어절의 첫 글자에서 시작할 때만 찾는다: "주인공인" 제외."""
    w = "".join(word.split())
    if word not in criterion.get("rule_words_at_start", []):
        return w in flat
    return any(flat.startswith(w, i) for i in starts)


def rule_hits(text: str, criteria: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """규칙 대조(LC-17): [(기준 ID, 걸린 규칙 단어)].

    띄어쓰기는 무시한다. 부정·인용 문장도 걸린다(의도된 한계).
    """
    flat, starts = _flat(text)
    return [
        (c["id"], w)
        for c in criteria
        for w in c.get("rule_words", [])
        if _found(w, c, flat, starts)
    ]


def joined_hits(
    prev: dict[str, Any] | None, line: dict[str, Any], criteria: list[dict[str, Any]]
) -> list[tuple[str, str]]:
    """두 줄에 걸친 표현: 앞줄에서 시작해 이번 줄에서 끝나는 것만. 이번 줄이 스스로 걸린 것은 뺀다.
    앞줄이 없거나 두 줄 사이가 1초를 넘으면 잇지 않는다. 세 줄 이상에 걸친 표현은 찾지 못한다."""
    if not prev or line["start"] - prev["end"] > JOIN_GAP_S + 1e-6:
        return []
    (a, starts), (b, _) = _flat(prev["text"]), _flat(line["text"])
    own, out = rule_hits(line["text"], criteria), []
    for c in criteria:
        for w in c.get("rule_words", []):
            n = len("".join(w.split())) - 1
            cut = max(0, len(a) - n)  # 경계 양쪽 n글자: 이 안에서 찾으면 반드시 두 줄에 걸친다
            near = {i - cut for i in starts if i >= cut}
            if n and (c["id"], w) not in own and _found(w, c, a[cut:] + b[:n], near):
                out.append((c["id"], w))
    return out
