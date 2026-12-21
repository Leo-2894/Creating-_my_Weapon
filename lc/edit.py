"""음원 편집 설정(LC-32)의 검사와 원본 시각 계산. 소리를 고치는 계산은 브라우저가 lc/edit.js로 한다."""
LIMITS = {"speed": (0.8, 1.5), "volume": (0.1, 3.0), "noise": (0, 50)}  # 배, 배, 최대 진폭(%)
NAMES = {"start": "시작", "end": "끝", "speed": "재생 속도", "volume": "소리 크기", "noise": "잡음 세기"}
NONE = {"start": 0.0, "end": None, "speed": 1.0, "volume": 1.0, "noise": 0.0}  # end None은 파일 끝까지
MIN_LENGTH = 0.5  # 초


def check(values=None):
    """브라우저가 보낸 편집 값 → 빠진 값을 채운 설정. 숫자가 아니거나 범위를 벗어나면 ValueError."""
    if values is not None and not isinstance(values, dict):
        raise ValueError("편집 설정의 형식이 맞지 않습니다")
    out = dict(NONE)
    for k, v in (values or {}).items():
        if k not in NONE:
            raise ValueError("모르는 편집 항목입니다")
        if v is None:
            continue
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ValueError(f"{NAMES[k]}: 숫자를 적어 주세요")
        low, high = LIMITS.get(k, (0, 86400))
        if not low <= v <= high:  # NaN도 여기서 걸린다
            raise ValueError(f"{NAMES[k]}: {low:g}~{high:g} 사이로 적어 주세요")
        out[k] = float(v)
    if out["end"] is not None and out["end"] < out["start"] + MIN_LENGTH:
        raise ValueError(f"끝은 시작보다 {MIN_LENGTH:g}초 이상 뒤여야 합니다")
    return out


def source_time(edit, played):
    """재생한 소리의 위치(초) → 원본 파일의 위치(초)."""
    return edit["start"] + played * edit["speed"]
