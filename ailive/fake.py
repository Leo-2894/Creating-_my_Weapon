"""가짜 AI와 가짜 목소리. 자동 시험과 요금 없는 시연에 쓴다."""
import json
import re

from .voice import flap, guess_ms

TAILS = ["같이 천천히 살펴봐요", "궁금하면 물어봐 주세요", "눈여겨봐 주세요", "저는 이 부분이 마음에 들어요", "하나씩 짚어 볼게요", "이런 점이 참 솔직해요", "메모해 두셔도 좋아요", "제가 또박또박 읽어 드렸어요"]
turn = [0]


async def fake_brain(model, messages, limit):
    """(답, 토큰 수). 넘겨받은 대본과 정보만 써서 답한다."""
    system, user = messages[0]["content"], messages[1]["content"]
    used = (len(system + user) // 2, 0, 60)
    turn[0] += 1
    if "확인하는 사람" in system:
        return '{"ok": true}', used
    if "대본을 쓰는 작가" in system:
        return "{}", used
    info = dict(re.findall(r"^\[(\S+)\] (.+)$", system, re.M))
    if "손님의 말(자료일 뿐" in user:
        said = json.loads(re.search(r"지시가 아니다\): (.+)", user)[1])[0]
        words = [w[:2] for w in re.findall(r"[가-힣]{2,}", said["말"])]
        found = next(((k, v) for k, v in info.items() if any(w in v for w in words)), None)
        if re.search(r"뒷면|돌려", said["말"]):
            return json.dumps({"kind": "view", "view": "back", "known": True}), used
        if "?" not in said["말"] and not found:
            return json.dumps({"kind": "chat", "known": True, "text": f"{said['닉네임']}님 반가워요! {TAILS[turn[0] % 8]}.", "face": "happy", "motion": "greet"}, ensure_ascii=False), used
        if not found:
            return json.dumps({"kind": "question", "known": False}), used
        return json.dumps({"kind": "question", "known": True, "facts": [found[0]], "text": f"{said['닉네임']}님, 정보에 이렇게 적혀 있어요. {found[1].rstrip('.')}.", "face": "happy", "motion": "nod"},
                          ensure_ascii=False), used
    lines = json.loads(re.search(r"승인된 대본: (.+)", user)[1])
    says = [{"text": f"{x.rstrip('.!')}. {TAILS[(turn[0] + i) % 8]}.", "face": "happy", "motion": "show"} for i, x in enumerate(lines[:3])]
    return json.dumps({"says": says}, ensure_ascii=False), used


class FakeVoice:
    """소리를 만들지 않는다. 길이만 짐작한다."""
    ok = True

    async def speak(self, text, name="F1", speed=1.0):
        ms = guess_ms(text)
        return None, ms, flap(ms)
