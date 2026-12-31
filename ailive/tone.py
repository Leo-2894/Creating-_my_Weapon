"""상황마다의 말투(LC-132): 보통 빠르기에 대한 배율과 말 앞뒤의 쉼(ms). 상황은 모션의 WHEN과 같다.

목소리 모델을 모르는 데이터라 다른 목소리에도 그대로 쓴다. 카드의 tone에 적고, 카드에 없는 상황은 BASE를 쓴다.
"""
PACE, REST = (0.9, 1.2), (0, 600)
STEP = 0.12  # 이어지는 말 사이에서 바뀌는 빠르기의 최대
BASE = {when: dict(zip(("pace", "before", "after"), row, strict=True)) for when, row in {
    "greet": (1.03, 0, 100), "intro": (1.0, 0, 0), "price": (0.94, 100, 150), "thanks": (1.08, 0, 50), "low": (1.06, 0, 50), "unknown": (0.95, 450, 100), "joke": (1.09, 50, 250),
    "comfort": (0.92, 250, 250), "quiet": (0.96, 150, 250), "close": (0.96, 150, 0), "welcome": (1.05, 0, 50), "answer": (1.0, 0, 50), "chat": (1.05, 0, 50), "praise": (1.06, 150, 100),
    "laugh": (1.1, 0, 150), "pricey": (0.96, 200, 100), "detail": (0.96, 50, 100), "scene": (0.98, 100, 150), "choose": (1.0, 50, 100), "ask": (1.02, 0, 0), "view": (1.02, 0, 100),
    "notice": (1.07, 0, 50), "back": (1.02, 100, 0), "next": (1.03, 150, 100), "soldout": (1.05, 0, 100)}.items()}


def clip(v, limits):
    return min(limits[1], max(limits[0], v))


def table(own=None, style=None):
    """이 캐릭터의 말투. own: 카드에 적은 것. style: 카드의 캐릭터가 아닐 때 맞출 움직임의 성격(빠르기, 쉬는 길이)."""
    speed, rest = (style or {}).get("speed", 1), (style or {}).get("rest", 1)
    return {when: {"pace": round(clip(t["pace"] + (speed - 1) * 0.15, PACE), 3), **{k: round(clip(t[k] * rest, REST)) for k in ("before", "after")}} for when, t in {**BASE, **(own or {})}.items()}
