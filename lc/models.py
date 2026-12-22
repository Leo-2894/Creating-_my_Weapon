"""고를 수 있는 모델 목록(LC-31). 목록은 lc/data/models.json 하나에만 둔다."""
from .runner import load

LOCAL, EXTERNAL = "PC 안", "외부 전송"
WORDS_ONLY = {"name": "단어 목록만", "model": "words", "place": LOCAL}  # 자막 정정(LC-33)에서 AI를 쓰지 않는 선택


def read(data=None):
    """목록을 검사해 돌려준다. 잘못 적은 줄이 있으면 서버를 켜지 않는다: 외부로 나가는 모델이 'PC 안'으로 보이면 안 된다."""
    items = (data or load("models.json"))["models"]
    if not items:
        raise ValueError("모델 목록이 비어 있다")
    for m in items:
        if not all(isinstance(m.get(k), str) and m[k].strip() for k in ("name", "model", "place")):
            raise ValueError(f"모델 줄에 name, model, place가 있어야 한다: {m}")
        if m["place"] not in (LOCAL, EXTERNAL):
            raise ValueError(f"place는 '{LOCAL}' 또는 '{EXTERNAL}'이어야 한다: {m['model']}")
        if m["place"] == LOCAL and m["model"].endswith(("-cloud", ":cloud")):
            raise ValueError(f"Ollama Cloud 모델은 '{EXTERNAL}'으로 적어야 한다: {m['model']}")
    if len({m["model"] for m in items}) != len(items):
        raise ValueError("같은 모델이 두 번 있다")
    return items


def pick(items, model):
    for m in items:
        if m["model"] == model:
            return m
    raise ValueError("목록에 없는 모델입니다")
