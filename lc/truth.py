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
    """표 프로그램이 다시 저장한 CSV도 읽는다: UTF-8(BOM 있음·없음), UTF-16, 한국어 윈도 기본(CP949)."""
    if data[:2] == b"PK":
        raise ValueError("CSV가 아니라 표 프로그램 문서(.ods·.xlsx)다. 쉼표로 구분한 UTF-8 CSV로 저장한다")
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp949")


def seconds(text):
    """'01:05.3'·'0:01:05.30' → 65.3. 추출 파일은 소수 한 자리를 늘 적으므로, 소수가 없으면 표 프로그램이 바꾼 값으로 보고 None."""
    m = re.fullmatch(r"(?:(\d+):)?(\d+):(\d+\.\d+)", text.strip())
    return int(m[1] or 0) * 3600 + int(m[2]) * 60 + float(m[3]) if m else None


def unquote(text):
    """추출할 때 수식 실행을 막으려고 붙인 작은따옴표를 뗀다."""
    return text[1:] if re.match(r"'\s*[=+\-@＝＋－＠]", text) else text


def read_rows(data):
    """추출 파일 → 시각순 [{n, start, end, text(없으면 None), label}]. 시각을 믿을 수 없는 행이 하나라도 있으면 채점하지 않고 알린다."""
    text = decode(data)
    head = text.splitlines()[0] if text else ""
    table = csv.DictReader(io.StringIO(text, newline=""), delimiter=max(",\t;", key=head.count))
    missing = [c for c in COLUMNS if c not in (table.fieldnames or [])]
    if missing:
        raise ValueError(f"열이 없다: {', '.join(missing)}")
    rows, bad = [], []
    for r in table:
        cell = {c: (r[c] or "").strip() for c in COLUMNS}
        if not any(cell.values()):  # 표 프로그램이 끝에 남긴 빈 행
            continue
        a, b = seconds(cell["시작"]), seconds(cell["끝"])
        if a is None or b is None or b < a:
            bad.append(cell["줄 번호"])
            continue
        said, label = unquote(cell["맞는 대사"]), cell["실제 위반 여부"]
        rows.append({"n": cell["줄 번호"], "start": a, "end": b,
                     "text": "" if said.replace(" ", "") == NO_SPEECH else said or None,
                     "label": label if label in (VIOLATION, NORMAL, UNSURE) else INVALID if label else BLANK})
    if bad:
        raise ValueError(f"시각이 '01:05.3' 형식이 아닌 줄이 {len(bad)}개다(줄 번호 {', '.join(bad[:5])}{' …' if len(bad) > 5 else ''}). "
                         "표 프로그램이 시각을 바꿔 저장했을 수 있어 채점하지 않는다. 추출한 원래 파일을 '시작'·'끝' 열을 텍스트로 지정해 열고, "
                         "두 열을 정답 파일에 다시 붙여 넣는다")
    return sorted(rows, key=lambda x: (x["start"], x["end"]))


def violations(truths, merge):
    """위반 목록(위반마다 행 목록). merge면 시각순으로 연속한 "위반" 행을 1건으로 묶는다(실제 녹음). 대본은 문장 하나가 1건이다."""
    out, prev = [], None
    for t in truths:
        if t["label"] == VIOLATION:
            if merge and prev == VIOLATION:
                out[-1].append(t)
            else:
                out.append([t])
        prev = t["label"]
    return out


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
    return min(a["end"], b["end"]) - max(a["start"], b["start"]) > MIN_OVERLAP + 1e-9


def score(truths, lines, merge=False):
    """경고 채점(Issue #15 채점 규칙 1~6). truths: 시각순 start, end, label. lines: start, end, result("경고"·"통과"·"답 없음").

    - 위반 1건은 겹친 줄 가운데 하나라도 경고면 찾은 것이다. 여러 번 떠도 한 번만 센다. merge는 violations() 참고.
    - 위반과 정상에 함께 걸친 경고(mixed)는 맞은 경고로 센다. missed_strict는 이런 경고를 빼고 센 놓친 위반이다.
    - 위반과 겹치지 않는 경고가 애매·미채점 행에 겹치면 채점에서 빼고, 나머지는 잘못 울린 경고다.
    """
    warned = [(x, {t["label"] for t in truths if overlaps(t, x)}) for x in lines if x["result"] == "경고"]
    hits = [(x, NORMAL in labels) for x, labels in warned if VIOLATION in labels]
    wrong = [labels for _, labels in warned if VIOLATION not in labels]
    found = violations(truths, merge)
    touch = lambda v, x: any(overlaps(t, x) for t in v)
    missed = [v for v in found if not any(touch(v, x) for x, _ in hits)]
    near = [[x["result"] for x in lines if touch(v, x)] for v in missed]
    return {"violation_rows": sum(map(len, found)), "violations": len(found), "missed": len(missed),
            "missed_strict": sum(not any(touch(v, x) for x, mixed in hits if not mixed) for v in found),
            "missed_no_answer": sum(set(r) == {"답 없음"} for r in near),
            "normals": sum(t["label"] == NORMAL for t in truths), "warnings": len(warned),
            "false_alarms": sum(labels <= {NORMAL} for labels in wrong), "false_no_truth": sum(not labels for labels in wrong),
            "excluded_warnings": sum(not labels <= {NORMAL} for labels in wrong), "mixed_warnings": sum(mixed for _, mixed in hits),
            "no_answer": sum(x["result"] == "답 없음" for x in lines)}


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
