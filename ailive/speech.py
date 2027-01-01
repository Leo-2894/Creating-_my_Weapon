"""한마디 묶음: AI가 화면에 넘기는 말, 목소리, 표정, 동작, 보여 줄 상품. 팀과 정하기 전까지 초안이다(LC-96).

화면은 이 모양만 보고 그린다. 2D 그림을 3D 진행자로 바꿔도 AI 쪽은 고치지 않는다.
"""
import re
from dataclasses import dataclass, field

FACES = ("neutral", "relaxed", "happy", "surprised", "sad")
VIEWS = ("front", "back", "turn")


@dataclass
class Say:
    kind: str  # open, script, answer, chat, thanks, stock, tap, welcome, return, nudge, close
    text: str
    face: str = "neutral"
    motion: str | None = None  # 모션 번호(AI가 고름)나 상황(코드가 정함). 말할 때 하나로 정해진다
    product: str | None = None
    view: str = "front"
    topic: str | None = None
    first: bool = False  # 이야기의 첫 마디인가
    last: bool = False  # 이야기의 마지막 마디인가
    reply: list = field(default_factory=list)  # 답한 채팅의 번호
    heard: str = ""  # 이 말이 답하는 손님의 말. 모션을 고를 때만 본다
    facts: list = field(default_factory=list)  # 말한 상품 정보의 번호
    hop: str | None = None  # 이 말이 끝나면 넘어갈 상품
    tone: dict = field(default_factory=dict)  # 말투 {when, pace, before, after}(LC-132). 목소리를 만들 때 정한다
    ask: dict | None = None  # 질문에 답할 때 화면에 띄울 것 {who, text}(LC-101)
    # 목소리를 만든 뒤에 채운다
    id: str = ""
    ms: int = 0
    audio: bytes | None = None
    mouth: str = ""  # 50ms마다 입을 벌린 정도 0~9

    def __post_init__(self):
        self.face = self.face if self.face in FACES else "neutral"
        self.motion = self.motion if isinstance(self.motion, str) else None
        self.view = self.view if self.view in VIEWS else "front"

    def bundle(self, at, move):
        """화면에 넘기는 모양. at: 말하기 시작하는 서버 시각(ms), move: 이번에 할 모션(LC-99)."""
        return {"v": 0, "id": self.id, "kind": self.kind, "text": self.text, "face": self.face, "motion": move["id"], "when": move["when"], "moves": {"flat": move["flat"], "solid": move["solid"]},
                "product": self.product, "view": self.view, "reply": self.reply, "ask": self.ask, "at": round(at), "ms": self.ms,
                "voice": f"/voice/{self.id}" if self.audio else None, "mouth": self.mouth}


# ---- 소리 내어 읽을 글 ----
SINO = "영일이삼사오육칠팔구"
ONES = ["", "한", "두", "세", "네", "다섯", "여섯", "일곱", "여덟", "아홉"]
TENS = ["", "열", "스물", "서른", "마흔", "쉰", "예순", "일흔", "여든", "아흔"]
NATIVE = "개|명|잔|장|시간|번|가지|살|벌|병|통|켤레|마리|박스|상자|세트|봉지|분께|분이|컵"
UNITS = {"ml": "밀리리터", "l": "리터", "kg": "킬로그램", "g": "그램", "mg": "밀리그램", "cm": "센티미터", "mm": "밀리미터", "m": "미터", "%": "퍼센트",
         "w": "와트", "kw": "킬로와트", "kwh": "킬로와트시", "db": "데시벨", "v": "볼트", "hz": "헤르츠", "℃": "도",
         "wh": "와트시", "mah": "밀리암페어시", "㎡": "제곱미터", "m²": "제곱미터", "㎖": "밀리리터", "㎏": "킬로그램", "㎝": "센티미터", "㎜": "밀리미터", "°c": "도", "tb": "테라바이트", "gb": "기가바이트", "rpm": "알피엠"}


def sino(n):
    if n == 0:
        return "영"
    if n >= 10**12:  # 바코드 같은 긴 번호는 한 글자씩 읽는다
        return "".join(SINO[int(d)] for d in str(n))
    out = ""
    for big, name in ((10**8, "억"), (10**4, "만"), (1, "")):
        part, n = n // big, n % big
        if not part:
            continue
        text = ""
        for unit, word in ((1000, "천"), (100, "백"), (10, "십"), (1, "")):
            d, part = part // unit, part % unit
            if d:
                text += ("" if d == 1 and unit > 1 else SINO[d]) + word
        out += ("" if text == "일" and name == "만" else text) + name
    return out


def native(n):
    return "스무" if n == 20 else TENS[n // 10] + ONES[n % 10]


def people(n):
    """'세 분'처럼 사람을 세는 말."""
    return f"{native(n)} 분" if 0 < n < 100 else f"{n}분"


def speakable(text):
    """소리로 바꿀 글. 수와 단위를 한글로 풀고, 읽지 못하는 글자를 뺀다."""
    def one(m):
        whole, frac, gap, unit = int(m[1].replace(",", "")), m[2], m[3], m[4] or ""
        if re.fullmatch(NATIVE, unit) and not frac and 0 < whole < 100:
            return f"{native(whole)} {unit}"
        words = sino(whole) + (" 점 " + "".join(SINO[int(d)] for d in frac[1:]) if frac else "")
        return words + (" " + UNITS[unit.lower()] if unit.lower() in UNITS else gap + unit)
    units = "|".join(sorted(map(re.escape, UNITS), key=len, reverse=True))
    text = re.sub(rf"(\d[\d,]*)(\.\d+)?(\s?)((?i:{units})(?![A-Za-z])|{NATIVE})?", one, text)
    text = re.sub(r"[^가-힣ㄱ-ㅎㅏ-ㅣA-Za-z0-9\s.,!?~'-]", " ", text)
    return re.sub(r"\s+", " ", text).strip()
