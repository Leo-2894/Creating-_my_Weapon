"""정답 읽기와 채점 계산(LC-23~LC-25). 파일·GPU·모델 호출 없이 계산만 한다. 맞고 틀림은 사용자가 적은 정답 기준이며 법적 판정이 아니다."""
import csv
import io
import re

from .compare import edit_distance, normalize

VIOLATION, NORMAL, UNSURE, BLANK, INVALID = "위반", "정상", "애매", "미채점", "잘못된 값"
NO_SPEECH = "(없음)"  # 자막은 떴지만 실제로는 아무 말도 없던 줄에 사용자가 적는 값
MIN_OVERLAP = 0.1  # 추출 파일의 시각 단위(초). 반올림만으로 옆 줄과 겹쳐 보이는 것을 겹침으로 세지 않는다
COLUMNS = ("줄 번호", "시작", "끝", "맞는 대사", "실제 위반 여부")


def decode(data):
    """엑셀이 다시 저장한 CSV도 읽는다: UTF-8(BOM 있음·없음), UTF-16, 한국어 윈도 기본(CP949)."""
    if data[:2] == b"PK":
        raise ValueError("엑셀 통합 문서(.xlsx)다. 엑셀에서 파일 형식을 'CSV UTF-8'로 골라 저장한다")
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp949")


def seconds(text):
    """'01:05.3'·'0:01:05.3' → 65.3. 읽을 수 없으면 None."""
    m = re.fullmatch(r"(?:(\d+):)?(\d+):(\d+(?:\.\d+)?)", text.strip())
    return int(m[1] or 0) * 3600 + int(m[2]) * 60 + float(m[3]) if m else None


def unquote(text):
    """추출할 때 수식 실행을 막으려고 붙인 작은따옴표를 뗀다."""
    return text[1:] if re.match(r"'\s*[=+\-@＝＋－＠]", text) else text


def read_rows(data):
    """추출 파일 → 시각순 [{n, start, end, text(없으면 None), label}]와 시각을 읽지 못한 행의 줄 번호."""
    text = decode(data)
    head = text.splitlines()[0] if text else ""
    table = csv.DictReader(io.StringIO(text, newline=""), delimiter=max(",\t;", key=head.count))
    missing = [c for c in COLUMNS if c not in (table.fieldnames or [])]
    if missing:
        raise ValueError(f"열이 없다: {', '.join(missing)}")
    rows, bad = [], []
    for r in table:
        cell = {c: (r[c] or "").strip() for c in COLUMNS}
        if not any(cell.values()):  # 엑셀이 끝에 남긴 빈 행
            continue
        a, b = seconds(cell["시작"]), seconds(cell["끝"])
        if a is None or b is None or b < a:
            bad.append(cell["줄 번호"])
            continue
        said, label = unquote(cell["맞는 대사"]), cell["실제 위반 여부"]
        rows.append({"n": cell["줄 번호"], "start": a, "end": b,
                     "text": "" if said.replace(" ", "") == NO_SPEECH else said or None,
                     "label": label if label in (VIOLATION, NORMAL, UNSURE) else INVALID if label else BLANK})
    return sorted(rows, key=lambda x: (x["start"], x["end"])), bad


def counts(rows):
    return {"rows": len(rows), "text_scored": sum(r["text"] is not None for r in rows), "text_blank": sum(r["text"] is None for r in rows),
            **{k: sum(r["label"] == v for r in rows) for k, v in
               (("violation", VIOLATION), ("normal", NORMAL), ("unsure", UNSURE), ("blank", BLANK), ("invalid", INVALID))}}


def ref_and_hyp(truths, subs):
    """(정답 글, 자막 글). '맞는 대사'가 빈 행의 시간에 가운데가 드는 자막은 양쪽에서 모두 뺀다."""
    blank = [r for r in truths if r["text"] is None]
    kept = [x for x in sorted(subs, key=lambda x: x["start"])
            if not any(r["start"] <= (x["start"] + x["end"]) / 2 <= r["end"] for r in blank)]
    return "".join(r["text"] for r in truths if r["text"]), "".join(x["text"] for x in kept)


def text_errors(ref, hyp):
    """(틀린 글자 수, 정답 글자 수). 띄어쓰기·문장부호는 무시한다."""
    return edit_distance(normalize(ref), normalize(hyp)), len(normalize(ref))


def overlaps(a, b):
    ov = min(a["end"], b["end"]) - max(a["start"], b["start"])
    shorter = min(a["end"] - a["start"], b["end"] - b["start"])
    return ov > MIN_OVERLAP + 1e-9 or (ov > 0 and ov >= shorter / 2)  # 0.1초보다 짧은 줄도 반 넘게 겹치면 센다


def score(truths, lines):
    """경고 채점. truths: start, end, label. lines: start, end, result("경고"·"통과"·"답 없음").

    - 위반 문장은 겹친 줄 가운데 하나라도 경고면 찾은 것이다. 여러 번 떠도 한 번만 센다.
    - 경고 줄이 위반 문장과 하나라도 겹치면 맞은 경고다. 옆 정상 문장에 함께 걸쳐도 잘못 울린 경고로 세지 않는다.
    - 위반과 겹치지 않는 경고가 애매·미채점 행에 겹치면 채점에서 빼고, 나머지는 잘못 울린 경고다.
    """
    warned, silent = [x for x in lines if x["result"] == "경고"], [x for x in lines if x["result"] == "답 없음"]
    violations = [t for t in truths if t["label"] == VIOLATION]
    missed = [v for v in violations if not any(overlaps(v, x) for x in warned)]
    out = {"violations": len(violations), "missed": len(missed), "missed_no_answer": sum(any(overlaps(v, x) for x in silent) for v in missed),
           "normals": sum(t["label"] == NORMAL for t in truths), "warnings": len(warned), "false_alarms": 0, "false_no_truth": 0,
           "excluded_warnings": 0, "mixed_warnings": 0, "no_answer": len(silent)}
    for x in warned:
        labels = {t["label"] for t in truths if overlaps(t, x)}
        if VIOLATION in labels:
            out["mixed_warnings"] += NORMAL in labels  # 맞은 경고지만 정상 문장에도 걸친 수를 따로 남긴다
            continue
        if labels - {NORMAL}:
            out["excluded_warnings"] += 1
        else:
            out["false_alarms"] += 1
            out["false_no_truth"] += not labels
    return out


def align(sentences, words):
    """대본 문장의 시각을 찾는다: 대본 글자와 받아쓴 글자를 편집 거리로 맞추고, 문장에 맞은 단어들의 처음~끝을 그 문장의 시각으로 쓴다.
    words: [(start, end, 글)]. 반환: 문장마다 (start, end), 글자의 절반도 맞지 않으면 None."""
    ref = [(c, i) for i, s in enumerate(sentences) for c in normalize(s)]
    hyp = [(c, j) for j, w in enumerate(words) for c in normalize(w[2])]
    prev, back = list(range(len(hyp) + 1)), []
    for i, (a, _) in enumerate(ref, 1):  # back[i-1][j]: 0 대각선, 1 정답 글자 빠짐, 2 군글자
        cur, step = [i], bytearray(len(hyp) + 1)
        step[0] = 1
        for j, (b, _) in enumerate(hyp, 1):
            opts = (prev[j - 1] + (a != b), prev[j] + 1, cur[j - 1] + 1)
            best = min(opts)
            cur.append(best)
            step[j] = opts.index(best)
        prev = cur
        back.append(step)
    votes, same = [{} for _ in words], [0] * len(sentences)
    i, j = len(ref), len(hyp)
    while i and j:
        step = back[i - 1][j]
        if step == 0:
            (a, s), (b, w) = ref[i - 1], hyp[j - 1]
            votes[w][s] = votes[w].get(s, 0) + (3 if a == b else 1)  # 똑같은 글자를 더 믿는다
            same[s] += a == b
        i, j = i - (step != 2), j - (step != 1)
    spans = [[] for _ in sentences]
    for w, v in zip(words, votes):
        if v:
            spans[max(v, key=v.get)].append(w)
    size = [len(normalize(s)) for s in sentences]
    return [(ws[0][0], ws[-1][1]) if ws and n * 2 >= m else None for ws, n, m in zip(spans, same, size)]
