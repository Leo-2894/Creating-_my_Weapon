"""규칙 검사(LC-17)와 운영자 확인이 필요한지(LC-53). LLM을 쓰지 않는다."""

from typing import Any

from .resources import load

JOIN_GAP_S = 1.0  # 이보다 떨어진 두 줄은 규칙 검사에서 잇지 않는다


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


def doubted(*texts: str) -> bool:
    """부정·인용·정정하는 말이 있는가. 있으면 경고는 두고 운영자에게만 보낸다.

    띄어쓰기는 무시한다. 말 목록은 data/negation.json에 있다.
    """
    flat = [_flat(t)[0] for t in texts]
    return any(w in t for t in flat for w in NEGATION)


NEGATION = ["".join(w.split()) for words in load("negation.json")["words"].values() for w in words]
