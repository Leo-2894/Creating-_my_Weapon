"""자막 정정(LC-33)과 방송 내용 Q&A(LC-34) 측정. 원문은 --work-dir(저장소 밖)에만, 결과 CSV·요약에는 수치만 쓴다.

    python -m lc.measure fix --mode mock
    .venv/Scripts/python -m lc.measure fix --mode real --source 녹음 --audio <mp3> --start 113.4 --duration 125.6 --ref <정답> --words <단어 목록>
    python -m lc.measure qa --mode real --questions <질문 CSV>
    python -m lc.measure grade --sheet <채점표 CSV>

정정은 실제 시간 속도로 시연 페이지와 같은 코드(Session)에 소리를 흘려 넣고, 0.2초마다 가져가는 화면을 흉내 내 잰다.
끝난 실행은 작업 폴더에 남아 같은 명령을 다시 돌리면 다시 부르지 않는다. 다시 재려면 그 파일을 옮긴다.
"""
import argparse
import csv
import datetime as dt
import io
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import context, correct, display, export, live, models, qa, stt
from .bench import pct, write_csv
from .compare import edit_distance, normalize
from app.model_client import OllamaClient
from .runner import load

METHODS = {"off": "끔", "words": "단어 목록만", "local": "PC 안 모델", "external": "외부 모델"}
TABLE = ["source", "method", "model", "lines", "tried_lines", "in_time_lines", "in_time_ratio", "applied_lines", "dropped_lines", "ref_chars",
         "errors_before", "errors_after", "cer_before", "cer_after", "better_lines", "worse_lines", "same_lines",
         "sub_p50_ms", "sub_p95_ms", "fix_p50_ms", "fix_p95_ms", "ai_calls", "gpu_mem_peak_mib"]
LINES = ["source", "method", "line_id", "chars", "sub_ms", "in_time", "fixed", "fix_ms", "ai_rtt_ms", "error_change", "reasons"]
QA_NUMBERS = ["id", "group", "status", "took_ms", "evidence_count", "grade"]
SHEET = ["번호", "구분", "질문", "정답", "받은 답", "결과", "근거 자막", "걸린 시간(밀리초)", "맞음(O/X)"]
NOT_IN = "방송에 없음"


def play(s, pcm, real=True):
    """소리를 0.5초씩 흘려 넣으며 화면을 흉내 낸다. 모의이면 기다리지 않는다."""
    t0, since, n = time.perf_counter(), 0, 0
    drawn, clock = {}, lambda: (time.perf_counter() - t0) if real else s.received

    def draw():
        nonlocal since
        for ev in s.events[since:]:
            since = ev["seq"] + 1
            if ev["type"] == "line":
                drawn[ev["id"]] = time.perf_counter()
                s.shown(ev["id"], clock())
            elif ev["type"] == "fix":
                s.fixer.shown(ev["fid"], (time.perf_counter() - drawn[ev["line_id"]]) * 1000)
    stop = threading.Event()

    def screen():
        while not stop.wait(0.2 if real else 0.01):
            draw()
    th = threading.Thread(target=screen)
    th.start()
    step = live.SR  # 0.5초
    for i in range(0, len(pcm), step):
        n += len(pcm[i:i + step]) / 2 / live.SR
        if real:
            time.sleep(max(0.0, t0 + n - time.perf_counter()))
        s.feed(pcm[i:i + step], n)
    s.end()
    stop.set()
    th.join()
    draw()


def score(record, ref):
    """한 실행 → (표의 한 행, 줄별 수치). 줄별 error_change는 그 줄만 정정했을 때 전체 틀린 글자 수의 변화다."""
    lines, ref = record["lines"], normalize(ref)
    before = [normalize(x["text"]) for x in lines]
    after = [normalize(x.get("fixed", x["text"])) for x in lines]
    e0, e1 = edit_distance(ref, "".join(before)), edit_distance(ref, "".join(after))
    rows = []
    for i, x in enumerate(lines):
        tries = x["tries"]
        rtt = [t["rtt_ms"] for t in tries if t.get("rtt_ms") is not None]
        done = [t["ms"] for t in tries if t["status"] == correct.APPLIED]
        change = edit_distance(ref, "".join(before[:i] + [after[i]] + before[i + 1:])) - e0 if before[i] != after[i] else 0
        rows.append({"line_id": x["id"], "chars": len(before[i]), "sub_ms": "" if x["sub_s"] is None else round(x["sub_s"] * 1000, 1),
                     "in_time": int(not any(t["reason"] in (correct.LATE, correct.FAILED, correct.STOPPED, correct.CAP) for t in tries)) if tries else "",
                     "fixed": int("fixed" in x), "fix_ms": round(done[-1], 1) if done else "", "ai_rtt_ms": round(rtt[0], 1) if rtt else "",
                     "error_change": change if "fixed" in x else "", "reasons": "|".join(t["reason"] for t in tries if t["reason"])})
    tried, fixed = [r for r in rows if r["in_time"] != ""], [r for r in rows if r["fixed"]]
    sub, ms = [x["sub_s"] for x in lines if x["sub_s"] is not None], [r["fix_ms"] / 1000 for r in fixed]
    ok = sum(r["in_time"] for r in tried)
    return {"lines": len(lines), "tried_lines": len(tried), "in_time_lines": ok, "in_time_ratio": round(ok / len(tried), 4) if tried else "",
            "applied_lines": len(fixed), "dropped_lines": sum(any(t["status"] == correct.DROPPED for t in x["tries"]) for x in lines),
            "ref_chars": len(ref), "errors_before": e0, "errors_after": e1, "cer_before": round(e0 / len(ref), 4), "cer_after": round(e1 / len(ref), 4),
            "better_lines": sum(r["error_change"] < 0 for r in fixed), "worse_lines": sum(r["error_change"] > 0 for r in fixed),
            "same_lines": sum(r["error_change"] == 0 for r in fixed), "sub_p50_ms": pct(sub, 50), "sub_p95_ms": pct(sub, 95),
            "fix_p50_ms": pct(ms, 50), "fix_p95_ms": pct(ms, 95), "ai_calls": record["calls"], "gpu_mem_peak_mib": record["gpu"] or "확인 불가"}, rows


def verdict(row, off):
    """도입 추천 기준 네 가지(측정 전에 정함). '고친 줄'은 정정을 적용한 줄이다."""
    return {"95% 이상이 1초 안": row["in_time_ratio"] != "" and row["in_time_ratio"] >= 0.95, "틀린 글자 감소": row["errors_after"] < row["errors_before"],
            "더 틀려진 줄 10% 이하": row["worse_lines"] <= 0.1 * row["applied_lines"],
            "느릴 때 자막 지연 +0.3초 이하": row["sub_p95_ms"] - off["sub_p95_ms"] <= 300 if off else None}


def fix_main(args):
    real, work = args.mode == "real", Path(args.work_dir) / "runs" / args.mode
    work.mkdir(parents=True, exist_ok=True)
    items, criteria = models.read(), load("criteria.json")["criteria"]
    first = lambda place: next(m for m in items if m["place"] == place)
    chosen = {"local": first(models.LOCAL), "external": first(models.EXTERNAL)}
    words = live.read_words(args.words) if args.words else []
    ref = Path(args.ref).read_text(encoding="utf-8-sig") if args.ref else "모의 피부 재생 문장"
    engine = pcm = None
    for method in args.methods.split(","):
        path = work / f"{args.source}-{method}.json"
        if path.exists():
            print(f"[{args.source}/{method}] 저장분 사용")
            continue
        if engine is None:
            if real:
                engine = stt.WhisperEngine(None, 0, 0, args.stt_model, "cuda", "float16", "small")
                from faster_whisper import decode_audio
                x = decode_audio(args.audio, sampling_rate=live.SR)[int(args.start * live.SR):]
                x = x[:int(args.duration * live.SR)] if args.duration else x
                pcm = (x.clip(-1, 1) * 32767).astype("<i2").tobytes()
            else:
                engine, pcm = live.MockLiveEngine(), (b"\0\0" * live.SR + b"\x00\x20\x00\xe0" * live.SR) * 3
        spent = sum(json.loads(p.read_text(encoding="utf-8"))["calls"] for p in work.glob("*-external.json"))
        m = chosen.get(method)
        client = None
        if m:
            client = OllamaClient(m["model"], timeout=correct.LIMIT_S, think=m.get("think"), options={"temperature": 0}) if real else correct.MockFixClient()
            if real and method == "local":  # 모델을 메모리에 올리는 시간은 재지 않는다
                print("예열:", OllamaClient(m["model"], timeout=120, think=m.get("think")).complete("가", {}).status)
        gpu = stt.GpuMemPeak() if real else None
        s = live.Session(engine, context.MockContextClient(), work / "out", work / "raw", ctx_out=io.StringIO(), criteria=criteria,
                         fix_words=words, fix_client=client, fix_executor=ThreadPoolExecutor(3),
                         fix_max_calls=max(0, args.max_calls - spent) if method == "external" else None)
        s.fixer.set_on(method != "off")
        print(f"[{args.source}/{method}] 실행 중(약 {len(pcm) / 2 / live.SR:.0f}초)" if real else f"[{args.source}/{method}] 모의 실행", flush=True)
        if gpu:
            gpu.__enter__()
        play(s, pcm, real)
        if gpu:
            gpu.__exit__(None, None, None)
        by = s.fixer.by_line()
        record = {"model": m["model"] if m else "", "calls": s.fixer.calls if method == "external" else 0, "gpu": gpu.peak if gpu else None,
                  "lines": [{"id": x["id"], "start": x["start"], "end": x["end"], "text": x["text"], "sub_s": x.get("latency_s"),
                             "tries": by.get(x["id"], []), **({"fixed": x["fixed"]} if "fixed" in x else {})} for x in s.lines]}
        s.finish()
        path.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    table, detail = [], []
    for method in args.methods.split(","):
        record = json.loads((work / f"{args.source}-{method}.json").read_text(encoding="utf-8"))
        row, rows = score(record, ref)
        tag = {"source": args.source, "method": METHODS[method]}
        table.append({**tag, "model": record["model"], **row})
        detail += [{**tag, **r} for r in rows]
    off = next((r for r in table if r["method"] == METHODS["off"]), None)
    out, name = Path(args.out), f"fix-{args.mode}-{args.source}-{dt.datetime.now():%Y%m%d-%H%M%S}"
    out.mkdir(parents=True, exist_ok=True)
    write_csv(out / f"{name}.csv", TABLE, table)
    write_csv(out / f"{name}-lines.csv", LINES, detail)
    summary = {"mode": args.mode, "source": args.source, "rows": table, "verdict": {r["method"]: verdict(r, off) for r in table if r is not off}}
    (out / f"{name}.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


def read_sheet(path):
    data = Path(path).read_bytes()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:  # 엑셀에서 그냥 "CSV"로 저장하면 이 글자 방식이 된다
        text = data.decode("cp949")
    return list(csv.DictReader(io.StringIO(text, newline="")))


def qa_main(args):
    """질문 CSV(번호, 구분, 질문, 정답)를 차례로 묻고 채점표를 만든다. 질문마다 한 번만 부른다."""
    real, work = args.mode == "real", Path(args.work_dir)
    sheet = work / f"채점표-{args.mode}.csv"
    if sheet.exists():
        raise SystemExit(f"채점표가 이미 있다. 다시 부르지 않는다: {sheet}")
    questions = read_sheet(args.questions)
    m = models.pick(models.read(), args.model) if args.model else models.read()[0]
    client = OllamaClient(m["model"], timeout=60.0, think=m.get("think")) if real else qa.MockQaClient()
    s = live.Session(live.MockLiveEngine(), context.MockContextClient(), work / "out", work / "raw", ctx_out=io.StringIO(), qa_client=client)
    s.qa = qa.Qa(s, load("criteria.json")["criteria"], client, m["model"], info=qa.goods(""))  # 이 대본의 상품은 시험용 상품 정보에 없다. 방송의 말만 본다
    for i, text in enumerate(load("qa_script.json")["lines"]):
        s.lines.append({"id": i + 1, "start": i * 4.0, "end": i * 4.0 + 3.5, "text": text, "confirmed_at": i * 4.0 + 4})
    rows = []
    for q in questions:
        r = s.qa.ask(q["질문"])
        view = display.qa_view(r)
        ev = " / ".join(f"{i}번: {s.lines[i - 1]['text']}" for i, _ in r["evidence"])
        rows.append(dict(zip(SHEET, [q["번호"], q["구분"], q["질문"], q["정답"], view["answer"], r["status"], ev, round(r["took_ms"], 1), ""])))
        print(f"{q['번호']}번: {r['status']} {r['took_ms'] / 1000:.1f}초", flush=True)
    s.finish()
    write_csv(sheet, SHEET, [{k: export.safe(v) if isinstance(v, str) else v for k, v in r.items()} for r in rows])
    print(f"모델 {m['model']} · 채점표: {sheet} · '맞음(O/X)' 칸을 채운 뒤 grade를 돌린다")


def grade_main(args):
    """사용자가 채점한 표 → 수치 CSV·요약. 방송에 없는 질문은 결과가 '확인되지 않음'인지로 센다."""
    rows = read_sheet(args.sheet)
    took = [float(r["걸린 시간(밀리초)"]) for r in rows]
    known, absent = [r for r in rows if r["구분"] != NOT_IN], [r for r in rows if r["구분"] == NOT_IN]
    mark = lambda r: r["맞음(O/X)"].strip().upper()
    graded = all(mark(r) in ("O", "X") for r in known)
    right, refused, fast = sum(mark(r) == "O" for r in known), sum(r["결과"] == qa.NOT_FOUND for r in absent), sum(t <= 5000 for t in took)
    summary = {"questions": len(rows), "known": len(known), "known_right": right if graded else "미채점", "absent": len(absent), "absent_refused": refused,
               "within_5s": fast, "took_ms": {"p50": pct([t / 1000 for t in took], 50), "max": max(took)},
               "verdict": {"답할 수 있는 8개 중 7개 이상": right >= 7 if graded else "미채점", "방송에 없는 4개 모두 확인되지 않음": refused == len(absent) == 4,
                           "12개 중 11개 이상이 5초 안": fast >= 11}}
    out, name = Path(args.out), f"qa-{dt.datetime.now():%Y%m%d-%H%M%S}"
    out.mkdir(parents=True, exist_ok=True)
    write_csv(out / f"{name}.csv", QA_NUMBERS, [{"id": r["번호"], "group": r["구분"], "status": r["결과"], "took_ms": r["걸린 시간(밀리초)"],
                                                 "evidence_count": len([x for x in r["근거 자막"].split(" / ") if x]), "grade": mark(r)} for r in rows])
    (out / f"{name}.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


def main(argv=None):
    ap = argparse.ArgumentParser(description="자막 정정과 방송 내용 Q&A 측정")
    ap.add_argument("what", choices=["fix", "qa", "grade"])
    ap.add_argument("--mode", choices=["mock", "real"], default="mock")
    ap.add_argument("--source", choices=["녹음", "합성"], default="합성")
    ap.add_argument("--audio")
    ap.add_argument("--start", type=float, default=0.0)
    ap.add_argument("--duration", type=float)
    ap.add_argument("--ref", help="정답 글 파일(저장소 밖)")
    ap.add_argument("--words", help="단어 목록 파일(저장소 밖)")
    ap.add_argument("--methods", default="off,words,local,external")
    ap.add_argument("--max-calls", type=int, default=150, help="정정 비교 전체의 외부 모델 호출 상한(저장된 실행을 포함해 센다)")
    ap.add_argument("--stt-model", default="large-v3-turbo")
    ap.add_argument("--questions")
    ap.add_argument("--model", help="Q&A 모델(기본: 목록의 첫 줄)")
    ap.add_argument("--sheet")
    ap.add_argument("--work-dir", default=str(Path.home() / ".lc-private" / "correct-qa"))
    ap.add_argument("--out", default="results")
    args = ap.parse_args(argv)
    if args.what == "fix" and (set(args.methods.split(",")) - set(METHODS) or args.mode == "real" and not (args.audio and args.ref)):
        ap.error("--methods는 off,words,local,external에서 고르고, 실제 모드에는 --audio와 --ref가 필요하다")
    if args.what == "qa" and not args.questions or args.what == "grade" and not args.sheet:
        ap.error("qa에는 --questions, grade에는 --sheet가 필요하다")
    {"fix": fix_main, "qa": qa_main, "grade": grade_main}[args.what](args)


if __name__ == "__main__":
    main()
