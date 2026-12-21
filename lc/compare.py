"""STT 확정 방식·자막 정확도 비교(LC-10~LC-12, LC-30). 문맥 파악은 호출하지 않는다(Ollama 0회).

    python -m lc.compare --mode mock
    .venv/Scripts/python -m lc.compare --mode real --audio <mp3> --draft --ref-start 120     # 정답 자막 초안
    .venv/Scripts/python -m lc.compare --mode real --audio <mp3>                             # 조합 비교(정확도 확인 불가)
    .venv/Scripts/python -m lc.compare --mode real --audio <mp3> --ref <고친 정답> --words <단어 목록> --hint
    .venv/Scripts/python -m lc.compare --mode real --audio <mp3> --buffers 2,3 --silences 0.3 --overlap 3:1   # 겹쳐 자르기

조합별 자막은 --work-dir(기본 저장소 밖 ~/.lc-private/compare)에 저장되고, 같은 명령을 다시 돌리면 끝난 조합은
다시 실행하지 않고 저장분을 읽는다(정답 자막이 나중에 준비돼도 정확도만 다시 계산). CSV·요약에는 수치만 쓴다.
"""
import argparse
import csv
import datetime as dt
import json
import os
from pathlib import Path

from . import stt
from .bench import _NoGpu, pct
from .runner import UNKNOWN, percentile

FIELDS = ["mode", "setting", "max_buffer_s", "min_silence_s", "hint", "sentences", "sentence_missed",
          "sentence_p50_ms", "sentence_p95_ms", "utterances", "utterance_missed", "utterance_p95_ms",
          "hallucination_suspect", "rtf", "gpu_mem_peak_mib", "gpu_mem_baseline_mib",
          "cer", "word_hits", "word_total", "word_recall", "ref_chars", "hyp_chars",
          "overlap_s", "repeated_words", "overlap_dropped_words"]


def normalize(text):
    """CER·단어 비교용: 글자·숫자만 남기고 소문자로(띄어쓰기·문장부호 무시)."""
    return "".join(c for c in text.lower() if c.isalnum())


def edit_distance(a, b):
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def cer(ref, hyp):
    r, h = normalize(ref), normalize(hyp)
    return edit_distance(r, h) / len(r) if r else None


def word_recall(words, ref, hyp):
    """(맞게 받아 적은 수, 정답에 나온 수). 단어마다 min(정답 등장 수, 자막 등장 수)를 맞은 수로 센다."""
    r, h = normalize(ref), normalize(hyp)
    hits = total = 0
    for w in {normalize(w) for w in words} - {""}:
        n = r.count(w)
        total += n
        hits += min(n, h.count(w))
    return hits, total


def window_text(subs, t0, t1):
    """가운데 시각이 [t0, t1]에 드는 자막을 이어 붙인다."""
    return "".join(x["text"] for x in sorted(subs, key=lambda x: x["start"]) if t0 <= (x["start"] + x["end"]) / 2 <= t1)


def run_setting(engine, duration, sentences, max_buffer, min_silence, real, overlap_s=0.0):
    """한 조합을 측정 구간 전체에 실제 시간 속도로 돌린다. 반환: (수치 행, 확정 자막)."""
    from . import overlap  # overlap이 이 파일의 normalize를 쓰므로 여기서 불러온다
    engine.set_min_silence(min_silence)
    utterances = engine.vad(0.0, duration)
    clock = stt.RealClock() if real else stt.VirtualClock()
    if not real:
        engine.clock = clock
    subs = []
    with stt.GpuMemPeak() if real else _NoGpu() as gpu:
        if overlap_s:
            busy, dropped = overlap.stream(engine, duration, clock, subs, min_silence=min_silence, max_buffer=max_buffer, overlap=overlap_s)
        else:
            busy, dropped = stt.stream(engine, duration, clock, subs, min_silence=min_silence, max_buffer=max_buffer), 0
    utt_rows, ghosts = stt.match(utterances, subs)
    sent_rows, _ = stt.match([(s, e) for s, e, _ in sentences], subs)
    sl, ul = [r["latency_s"] for r in sent_rows], [r["latency_s"] for r in utt_rows]
    row = {
        "max_buffer_s": max_buffer, "min_silence_s": min_silence, "hint": "켬" if engine.hotwords else "끔",
        "sentences": len(sent_rows), "sentence_missed": sum(r["status"] == stt.MISSED for r in sent_rows),
        "sentence_p50_ms": pct(sl, 50), "sentence_p95_ms": pct(sl, 95),
        "utterances": len(utt_rows), "utterance_missed": sum(r["status"] == stt.MISSED for r in utt_rows),
        "utterance_p95_ms": pct(ul, 95), "hallucination_suspect": len(ghosts),
        "rtf": round(busy / duration, 3) if duration else None,
        "gpu_mem_peak_mib": gpu.peak if gpu.peak is not None else UNKNOWN,
        "gpu_mem_baseline_mib": gpu.baseline if gpu.baseline is not None else UNKNOWN,
        "overlap_s": overlap_s, "repeated_words": overlap.repeated_words(subs), "overlap_dropped_words": dropped,
        "_p95_s": percentile(sl, 95), "_p50_s": percentile(sl, 50),
    }
    return row, subs


def add_accuracy(row, subs, ref, ref_window, words):
    if ref is None:
        row.update(cer=UNKNOWN, ref_chars=UNKNOWN, hyp_chars=UNKNOWN)
    else:
        hyp = window_text(subs, *ref_window)
        c = cer(ref, hyp)
        row.update(cer=UNKNOWN if c is None else round(c, 4), ref_chars=len(normalize(ref)), hyp_chars=len(normalize(hyp)))
    if ref is None or words is None:
        row.update(word_hits=UNKNOWN, word_total=UNKNOWN, word_recall=UNKNOWN)
    else:
        hits, total = word_recall(words, ref, window_text(subs, *ref_window))
        row.update(word_hits=hits, word_total=total, word_recall=round(hits / total, 4) if total else UNKNOWN)


def best_of(rows):
    """문장 단위 p95가 가장 낮은 설정(같으면 p50, 그다음 CER). 누락이 많아 p95가 inf면 뒤로."""
    key = lambda r: (r["_p95_s"], r["_p50_s"], r["cer"] if isinstance(r["cer"], float) else 1e9)
    return min(rows, key=key)


def read_jsonl(p):
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x]


def write_jsonl(p, rows):
    p.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in rows), encoding="utf-8")


def buffer_overlap(text):
    """'3:1' → (3.0, 1.0): 버퍼 길이와 겹침(초)."""
    buf, ov = (float(x) for x in text.split(":"))
    if not 0 < ov < buf:
        raise ValueError("겹침은 0보다 크고 버퍼보다 짧아야 한다")
    return buf, ov


def floats(text):
    return [float(x) for x in text.split(",") if x.strip()]


def main(argv=None):
    ap = argparse.ArgumentParser(description="STT 확정 방식·자막 정확도 비교")
    ap.add_argument("--mode", choices=["mock", "real"], default="mock")
    ap.add_argument("--audio", help="실제 모드: 녹음 파일 경로(저장소 밖)")
    ap.add_argument("--start", type=float, default=0.0)
    ap.add_argument("--duration", type=float, help="측정 구간 길이(초). 기본: 실제 600, 모의 60")
    ap.add_argument("--buffers", type=floats, default=[2.0, 3.0, 5.0, 10.0], help="강제 받아쓰기 버퍼 목록(초, 쉼표)")
    ap.add_argument("--silences", type=floats, default=[0.3, 0.5], help="무음 기준 목록(초, 쉼표)")
    ap.add_argument("--overlap", type=buffer_overlap, help="겹쳐 자르기 조합을 더한다. 버퍼:겹침(초), 예 3:1")
    ap.add_argument("--draft", action="store_true", help="정답 자막 초안(reference.txt)만 만들고 끝낸다")
    ap.add_argument("--ref-start", type=float, default=120.0, help="정답 자막 2분 구간 시작(측정 구간 기준 초)")
    ap.add_argument("--ref-len", type=float, default=120.0)
    ap.add_argument("--ref", help="사용자가 고친 정답 자막 파일(없으면 정확도 확인 불가)")
    ap.add_argument("--words", help="단어 목록 파일(한 줄에 한 단어, 저장소 밖)")
    ap.add_argument("--hint", action="store_true", help="가장 나은 설정에서 단어 힌트 켬 비교(--words 필요)")
    ap.add_argument("--stt-model", default="large-v3-turbo")
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--compute-type", default="float16")
    ap.add_argument("--cpu-model", default="small")
    ap.add_argument("--work-dir", default=str(Path.home() / ".lc-private" / "compare"), help="원문·조합별 자막 폴더(저장소 밖)")
    ap.add_argument("--out", default="results")
    args = ap.parse_args(argv)
    if args.hint and not args.words:
        ap.error("--hint에는 --words가 필요하다")

    real = args.mode == "real"
    work = Path(args.work_dir) / args.mode
    (work / "runs").mkdir(parents=True, exist_ok=True)
    if real:
        if not args.audio:
            ap.error("--mode real에는 --audio가 필요하다")
        engine = stt.WhisperEngine(args.audio, args.start, args.duration or 600.0, args.stt_model, args.device,
                                   args.compute_type, args.cpu_model)
        meta = {"audio_bytes": os.path.getsize(args.audio), "start": args.start, "duration": engine.duration,
                "model": engine.model_name, "device": engine.device}
    else:
        engine = stt.MockEngine(stt.VirtualClock(), args.duration or 60.0)
        meta = {"audio_bytes": None, "start": args.start, "duration": engine.duration, "model": "모의", "device": "모의"}
    meta_p = work / "meta.json"
    if meta_p.exists() and json.loads(meta_p.read_text(encoding="utf-8")) != meta:
        raise SystemExit(f"작업 폴더의 저장분이 다른 녹음·구간·모델로 만들어졌다. --work-dir를 바꾸거나 {work}를 비운다")
    meta_p.write_text(json.dumps(meta), encoding="utf-8")
    duration = engine.duration
    print(f"STT: {engine.device} / {engine.model_name}" + (f" (대체: {engine.fallback})" if engine.fallback else "")
          + f" / 구간 {duration:.0f}s / 문맥 파악 호출 없음 / 작업 폴더 {work}")

    # LC-10: 오프라인 받아쓰기 한 번으로 문장 기준 시각을 만든다(저장분 재사용)
    sent_p = work / "sentences.jsonl"
    if not sent_p.exists():
        write_jsonl(sent_p, [{"start": s, "end": e, "text": t} for s, e, t in stt.sentences_from_words(engine.words(0.0, duration))])
    sentences = [(x["start"], x["end"], x["text"]) for x in read_jsonl(sent_p)]
    print(f"문장 기준 {len(sentences)}개")

    if args.draft:
        r0, r1 = args.ref_start, args.ref_start + args.ref_len
        picked = [x for x in sentences if r0 <= (x[0] + x[1]) / 2 < r1]
        if not picked:
            raise SystemExit("정답 자막 구간에 문장이 없다")
        (work / "reference.txt").write_text("\n".join(t for _, _, t in picked) + "\n", encoding="utf-8")
        (work / "reference.window.json").write_text(json.dumps({"start": picked[0][0], "end": picked[-1][1]}), encoding="utf-8")
        print(f"정답 자막 초안: {work / 'reference.txt'} (녹음 기준 {args.start + picked[0][0]:.1f}s ~ {args.start + picked[-1][1]:.1f}s, 문장 {len(picked)}개)")
        return

    ref = Path(args.ref).read_text(encoding="utf-8") if args.ref and Path(args.ref).exists() else None
    if args.ref and ref is None:
        print(f"[경고] 정답 자막 파일이 없다: 정확도는 확인 불가로 남긴다")
    win_p = work / "reference.window.json"
    ref_window = tuple(json.loads(win_p.read_text(encoding="utf-8")).values()) if win_p.exists() else (args.ref_start, args.ref_start + args.ref_len)
    words = None
    if args.words and Path(args.words).exists():
        words = [w.strip() for w in Path(args.words).read_text(encoding="utf-8").splitlines() if w.strip()]

    def measure(buf, sil, hint, ov=0.0):
        key = f"buf{buf:g}-sil{sil:g}" + (f"-ov{ov:g}" if ov else "") + ("-hint" if hint else "")
        row_p, subs_p = work / "runs" / f"{key}.json", work / "runs" / f"{key}.jsonl"
        if row_p.exists() and subs_p.exists():
            row, subs = json.loads(row_p.read_text(encoding="utf-8")), read_jsonl(subs_p)
            print(f"[{key}] 저장분 사용")
        else:
            print(f"[{key}] 실행 중(약 {duration / 60:.0f}분)" if real else f"[{key}] 모의 실행")
            engine.hotwords = " ".join(words) if hint else None
            row, subs = run_setting(engine, duration, sentences, buf, sil, real, ov)
            engine.hotwords = None
            row_p.write_text(json.dumps(row), encoding="utf-8")
            write_jsonl(subs_p, subs)
        row = dict(row, mode=engine.label, setting=key)
        add_accuracy(row, subs, ref, ref_window, words)
        print(f"[{key}] 문장 p50 {row['sentence_p50_ms']} / p95 {row['sentence_p95_ms']} ms, 누락 {row['sentence_missed']}, CER {row['cer']}")
        return row

    rows = [measure(b, s, False) for s in args.silences for b in args.buffers]
    if args.overlap:
        rows += [measure(args.overlap[0], s, False, args.overlap[1]) for s in args.silences]
    best = best_of(rows)
    hint_row = measure(best["max_buffer_s"], best["min_silence_s"], True, best.get("overlap_s", 0.0)) if args.hint and words else None

    ts = f"{args.mode}-{dt.datetime.now():%Y%m%d-%H%M%S}"
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    all_rows = rows + ([hint_row] if hint_row else [])
    with (out / f"compare-{ts}.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(all_rows)
    clean = lambda r: {k: v for k, v in r.items() if not k.startswith("_")}
    summary = {
        "mode": engine.label, "device": engine.device, "model": engine.model_name, "fallback": engine.fallback or "없음",
        "segment_s": round(duration, 2), "sentences": len(sentences), "ollama_calls": 0,
        "reference": {"window_s": [round(x, 2) for x in ref_window], "given": ref is not None, "words_given": words is not None},
        "rows": [clean(r) for r in all_rows],
        "best": {"setting": best["setting"], "reason": "문장 단위 말 끝 → 확정 p95가 가장 낮음(같으면 p50, 그다음 CER)"},
        "hint": UNKNOWN if not hint_row else {
            "setting": hint_row["setting"], "cer_off": best["cer"], "cer_on": hint_row["cer"],
            "word_recall_off": best["word_recall"], "word_recall_on": hint_row["word_recall"],
            "sentence_p95_ms_off": best["sentence_p95_ms"], "sentence_p95_ms_on": hint_row["sentence_p95_ms"],
            "rtf_off": best["rtf"], "rtf_on": hint_row["rtf"]},
        "note": "녹음 1건·구간 1회 측정. 정답 자막·단어 목록·자막 원문은 작업 폴더에만 있다.",
    }
    (out / f"compare-summary-{ts}.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"CSV: {out / f'compare-{ts}.csv'}")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
