"""대사 추출(LC-22): 완성된 자막 한 줄을 한 행으로 하는 엑셀용 CSV. 대사 원문이 있으므로 비공개 재생 폴더에만 쓴다."""
import csv
import errno
import io
import re

from . import display

FIELDS = ["줄 번호", "시작", "끝", "대사", "자막 걸린 시간(초)", "규칙 경고", "걸린 단어", "규칙 경고 걸린 시간(초)",
          "AI 결과", "AI 기준", "AI 설명", "AI 경고 걸린 시간(초)", "맞는 대사", "실제 위반 여부",
          "원본 시작", "원본 끝", "자막 모델", "AI 판정 모델", "방송 상태 모델", "편집 설정"]  # 새 열은 뒤에만 더한다
AI_RESULTS = {"AI": "경고", "AI 공백": "답 없음", "상한 초과": "호출 한도 도달", "정지 취소": "정지해서 판정 안 함"}
ASKED = ("경고", "통과", "답 없음", "확인 대기")  # AI에 물은 줄(대기 포함)


def safe(text):
    """엑셀이 수식으로 실행할 수 있는 글자로 시작하면 앞에 작은따옴표를 붙인다."""
    return "'" + text if re.match(r"\s*[=+\-@＝＋－＠]", text) else text


def clock(sec):
    """12.34 → '00:12.3'. 소수 한 자리를 늘 적어야 엑셀이 시:분이 아니라 분:초로 읽는다."""
    m, tenths = divmod(round(sec * 10), 600)
    return f"{m:02d}:{tenths / 10:04.1f}"


def clock2(sec):
    """원본 시각은 소수 두 자리로 적는다: 한 자리면 반올림만으로 0.05초가 어긋난다."""
    m, hundredths = divmod(round(sec * 100), 6000)
    return f"{m:02d}:{hundredths / 100:05.2f}"


def took(item):
    return display.UNKNOWN if item.get("latency_s") is None else f"{item['latency_s']:.1f}"


def rows(lines, warns, ai_rows, names, source, models, edit_text):
    """source(초)는 원본 파일의 시각, models는 실제로 쓴 모델 이름(stt, judge, context)이다. warns는 줄마다 규칙 1건, AI(답 없음·한도·취소 포함) 1건 이하다."""
    rule = {w["line_id"]: w for w in warns if w["kind"] == "규칙"}
    ai = {w["line_id"]: w for w in warns if w["kind"] != "규칙"}
    status = {r["line_id"]: r.get("status") for r in ai_rows}
    out = []
    for x in lines:
        r, a = rule.get(x["id"]), ai.get(x["id"])
        if a:
            result = AI_RESULTS[a["kind"]]
        elif x["id"] not in status:
            result = "꺼짐"
        else:  # 상태가 경고여도 경고 이벤트가 아직이면 화면처럼 대기로 적는다
            result = {"AI 통과": "통과", "분류기 통과": "분류기 통과"}.get(status[x["id"]], "확인 대기")
        note = (a.get("explanation") or (display.gap_reason(a["reason"]) if a.get("reason") else "")) if a else ""
        out.append([x["id"], clock(x["start"]), clock(x["end"]), safe(x["text"]), took(x),
                    safe(display.criteria_text(r["criteria"], names)) if r else "", safe(", ".join(r["words"])) if r else "",
                    took(r) if r else "",
                    result, safe(display.criteria_text(a["criteria"], names)) if a else "", safe(note),
                    took(a) if a and a["kind"] == "AI" else "", "", "",
                    clock2(source(x["start"])), clock2(source(x["end"])), safe(models["stt"]),
                    safe(models["judge"]) if result in ASKED else "", safe(models["context"]), edit_text])
    return out


def save(folder, run_id, table):
    """새 파일에만 쓴다. 이미 있는 번호는 건너뛰므로 사용자가 고친 이전 파일을 덮어쓰지 않는다."""
    buf = io.StringIO(newline="")
    csv.writer(buf).writerows([FIELDS, *table])
    data = buf.getvalue().encode("utf-8-sig")  # BOM이 있어야 엑셀이 한글을 바로 읽는다
    n = 1
    while True:
        path = folder.resolve() / f"대사-{run_id}-{n}.csv"
        try:
            f = path.open("xb")
            break
        except FileExistsError:
            n += 1
    try:
        with f:
            f.write(data)
    except OSError:
        path.unlink(missing_ok=True)  # 쓰다 만 파일을 남기지 않는다
        raise
    return path


def error_text(e):
    if isinstance(e, PermissionError):
        why = "폴더에 쓸 권한이 없습니다"
    elif isinstance(e, FileNotFoundError):
        why = "저장 폴더가 없습니다"
    elif e.errno == errno.ENOSPC:
        why = "디스크 공간이 부족합니다"
    else:
        why = e.strerror or type(e).__name__
    return f"저장하지 못했습니다: {why}"
