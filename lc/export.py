"""대사 추출(LC-22): 완성된 자막 한 줄을 한 행으로 하는 엑셀용 CSV. 대사 원문이 있으므로 비공개 재생 폴더에만 쓴다."""
import csv
import errno
import io
import re

from . import display, versus

FIELDS = ["줄 번호", "시작", "끝", "대사", "자막 걸린 시간(초)", "규칙 경고", "걸린 단어", "규칙 경고 걸린 시간(초)",
          "AI 결과", "AI 기준", "AI 설명", "AI 경고 걸린 시간(초)", "맞는 대사", "실제 위반 여부",
          "원본 시작", "원본 끝", "자막 모델", "AI 판정 모델", "방송 상태 모델", "편집 설정",
          "고친 대사", "정정 방법", "정정 걸린 시간(초)", "적용하지 않은 이유",
          "카드 번호", "카드 마지막 상태", "카드 상태가 바뀐 시각",
          "상품군", "상품",
          "분류기", "분류기 유형과 점수", "의견이 다른가", "분류기 이름"]  # 새 열은 뒤에만 더한다
QA_FIELDS = ["번호", "물은 위치", "질문", "결과", "답", "근거 자막 번호", "근거 시각", "걸린 시간(초)", "걸린 단어", "길어서 뺀 자막 줄 수", "답한 모델", "버리거나 실패한 이유", "상품 정보 근거", "둘이 다른가", "버린 답"]  # 새 열은 뒤에만 더한다
AI_RESULTS = {"AI": "경고", "AI 통과": "통과", "AI 공백": "답 없음", "상한 초과": "호출 한도 도달", "정지 취소": "정지해서 판정 안 함"}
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


def rows(lines, warns, ai_rows, names, source, models, edit_text, fixes=None, cards=None, waiting=(), about=None, compared=(), classifier=None):
    """source(초)는 원본 파일의 시각, models는 실제로 쓴 모델 이름(stt, judge, context)이다. warns는 줄마다 규칙 1건 이하, 발언마다 AI의 결론 1건 이하다.
    AI는 여러 줄을 묶은 발언마다 답하므로 AI와 카드의 칸에는 그 발언의 줄마다 같은 값을 적는다. waiting: 문장이 끝나지 않아 아직 묻지 않은 줄. about: 판정한 상품군과 상품(packs.pick). compared: 비교 모드에서 발언마다 견준 줄(versus.row)과 든 줄 번호, classifier: 그 분류기."""
    rule = {w["line_id"]: w for w in warns if w["kind"] == "규칙"}
    ai = {i: w for w in warns if w["kind"] != "규칙" for i in w["line_ids"]}
    status = {int(i): r.get("status") for r in ai_rows for i in r["line_ids"].split("|")}
    card = {i: (n, c) for n, c in (cards or {}).items() for i in c["line_ids"]}
    goods = [about["category"], safe(display.product_text(about))] if about else ["", ""]
    versed = {i: r for ids, r in compared for i in ids}
    out = []
    for x in lines:
        v = versed.get(x["id"])
        cls = [v["cls"], safe(", ".join(f"{c} {s:.2f}" for c, s in v["scores"].items()) if v["scores"] else v["cls_why"]), "다름" if versus.differs(v) else "",
               safe(classifier.label)] if v else ["", "", "", safe(classifier.label)] if classifier else ["꺼짐", "", "", ""]
        r, a = rule.get(x["id"]), ai.get(x["id"])
        result = AI_RESULTS.get(status[x["id"]], "확인 대기") if x["id"] in status else "확인 대기" if x["id"] in waiting else "꺼짐"
        n, c = card.get(x["id"], ("", None))
        note = (a.get("explanation") or (display.gap_reason(a["reason"]) if a.get("reason") else "")) if a else ""
        out.append([x["id"], clock(x["start"]), clock(x["end"]), safe(x["text"]), took(x),
                    safe(display.criteria_text(r["criteria"], names)) if r else "", safe(", ".join(r["words"])) if r else "",
                    took(r) if r else "",
                    result, safe(display.criteria_text(a["criteria"], names)) if a else "", safe(note),
                    took(a) if a and a["kind"] == "AI" else "", "", "",
                    clock2(source(x["start"])), clock2(source(x["end"])), safe(models["stt"]),
                    safe(models["judge"]) if result in ASKED else "", safe(models["context"]), edit_text, *fixed(x, (fixes or {}).get(x["id"], [])),
                    n, c["state"] if c else "", " → ".join(f"{s} {clock(t)}" for s, t in c["log"]) if c else "", *goods, *cls])
    return out


def fixed(line, tries):
    """정정(LC-33) 네 칸. 두 단계를 모두 적용했으면 방법을 함께 적고, 글과 시간은 나중 것을 적는다."""
    done = [t for t in tries if t["status"] == "적용"]
    why = [f"{t['method']}: {t['reason'] or '화면에 떴는지 확인 못 함'}" for t in tries if t["status"] in ("버림", "확인 대기")]
    if tries and not done and not why:
        why = ["고칠 것 없음"]
    return [safe(line.get("fixed", "")), " + ".join(t["method"] for t in done), f"{done[-1]['ms'] / 1000:.2f}" if done else "", ", ".join(why)]


def qa_rows(asked):
    return [[r["id"], clock(r["asked_at"]), safe(r["question"]), r["status"], safe(r["answer"]), ", ".join(str(i) for i, _ in r["evidence"]),
             ", ".join(clock(t) for _, t in r["evidence"]), f"{r['took_ms'] / 1000:.1f}", safe(", ".join(r["words"])), r["dropped"],
             safe(r["model"]), r["reason"], ", ".join(x.text for s in r["sides"] for x in s["lines"] if x.key not in dict(r["evidence"])), "다름" if r["differs"] else "",
             safe(" / ".join(s["answer"] for s in r["sides"] if s["state"] == "버린 답"))] for r in asked]


def save(folder, run_id, table, name="대사", fields=FIELDS):
    """새 파일에만 쓴다. 이미 있는 번호는 건너뛰므로 사용자가 고친 이전 파일을 덮어쓰지 않는다."""
    buf = io.StringIO(newline="")
    csv.writer(buf).writerows([fields, *table])
    data = buf.getvalue().encode("utf-8-sig")  # BOM이 있어야 엑셀이 한글을 바로 읽는다
    n = 1
    while True:
        path = folder.resolve() / f"{name}-{run_id}-{n}.csv"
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
