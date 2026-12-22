"""Whisper와 Transcribe 비교(LC-37): 같은 소리를 실제 시간 속도로 흘려 세 방식을 잰다.

    python -m lc.stt_vs --mode mock
    .venv/Scripts/python -m lc.stt_vs --mode real --source 합성 --audio <wav> --ref <정답> --aws-profile <프로필 이름>

방식: Whisper 2초, Whisper 3초(1초 겹침), Transcribe(--runs번). 실행 기록(자막 원문)은 저장소 밖 작업 폴더에만 두고,
이미 있는 기록은 다시 돌리지 않는다(AWS 금액을 두 번 쓰지 않게). 결과 파일에는 수치만 쓴다.
"""
import argparse
import datetime as dt
import hashlib
import json
import re
import time
from pathlib import Path

from app import judge, transcribe as tr, usage
from . import overlap, stt
from .bench import pct, write_csv
from .compare import cer, normalize, window_text, word_recall
from .runner import UNKNOWN, load

METHODS = {"w2": "Whisper 2초", "w3": "Whisper 3초(1초 겹침)", "aws": "Transcribe"}
FIELDS = ["source", "method", "run", "cer", "cer_raw", "word_hits", "word_total", "line_p50_ms", "line_p95_ms", "first_p50_ms", "first_p95_ms",
          "sentences", "sentence_missed", "gaps", "gap_s", "sent_s", "usd", "revised_lines", "rule_warn_lines", "rule_hits",
          "rule_criteria", "rule_added", "rule_added_wrong"]
BUDGET_S = 3600.0  # 이 작업 전체에서 Transcribe로 보낼 수 있는 음성(60분)

# 숫자 표기 맞추기 -------------------------------------------------------------------------
SINO = dict(zip("일이삼사오육칠팔구", range(1, 10)))
SMALL, BIG = {"십": 10, "백": 100, "천": 1000}, {"만": 10_000, "억": 100_000_000}
NATIVE = {"한": 1, "두": 2, "세": 3, "네": 4, "다섯": 5, "여섯": 6, "일곱": 7, "여덟": 8, "아홉": 9, "열": 10}
UNITS = "원|개|병|통|세트|박스|가지|퍼센트|프로|%|ml|g|kg|밀리|그램|번|분|초|시간|일|달|개월|년|명|배|장|팩|포"
NUM = re.compile(rf"(₩\s*)?((?:\d[\d,.]*|[일이삼사오육칠팔구십백천만억])(?:\s?(?:\d[\d,.]*|[일이삼사오육칠팔구십백천만억]))*)(?=\s?(?:{UNITS})|[\s.,?!]|$)")
NATIVE_NUM = re.compile(rf"(?<![가-힣])(열\s?)?(한|두|세|네|다섯|여섯|일곱|여덟|아홉)(?=\s?(?:개|병|통|세트|박스|가지|번|분|시간|주|달|명|배|장|팩|포)(?![가-힣]))")


def _value(tok):
    """'삼만 오천', '3만', '30,000', '이만사천' → 정수. 수가 아니면 None."""
    tok = tok.replace(",", "").replace(" ", "")
    if re.fullmatch(r"\d+", tok):
        return int(tok)
    total = part = num = 0
    for m in re.finditer(r"\d+(?:\.\d+)?|[일이삼사오육칠팔구십백천만억]", tok):
        x = m.group()
        if x[0].isdigit():
            num = float(x)
        elif x in SINO:
            num = SINO[x]
        elif x in SMALL:
            part, num = part + (num or 1) * SMALL[x], 0
        else:
            total, part, num = total + (part + num or 1) * BIG[x], 0, 0
    v = total + part + num
    return int(v) if v == int(v) else None


def numbers(text):
    """세 방식의 숫자 표기를 같은 규칙으로 맞춘다: '삼만 원', '3만 원', '₩30,000'은 모두 '30000원'이 된다.
    한자어 수는 수를 나타내는 글자(십·백·천·만·억)가 있거나 숫자와 섞였거나 단위 앞일 때만, 고유어 수는 셈 단위 앞일 때만 바꾼다."""
    def sino(m):
        won, tok = m.group(1), m.group(2)
        plain = tok.replace(" ", "")
        if not re.search(r"\d|[십백천만억]", plain) and not re.match(rf"\s?(?:{UNITS})", m.string[m.end():]):
            return m.group()
        if plain in ("만", "천", "억", "백", "십") and not re.match(r"\s?원", m.string[m.end():]):  # '오늘만'의 '만'처럼 수가 아닌 경우가 많다
            return m.group()
        v = _value(tok)
        return m.group() if v is None else f"{v}" + ("원" if won else "")
    text = re.sub(r"₩\s*(\d+)", r"\1원", re.sub(r"(?<=\d),(?=\d{3})", "", text))
    text = NUM.sub(sino, text)
    return NATIVE_NUM.sub(lambda m: str(NATIVE[m.group(2)] + (10 if m.group(1) else 0)), text)


# 실행 ------------------------------------------------------------------------------------
class _Partials:
    """Whisper 엔진을 감싸 시연 페이지처럼 1초마다 확정 전 자막을 받아 적고, 화면에 뜬 시각을 기록한다."""

    def __init__(self, inner, clock, every=1.0):
        self.inner, self.clock, self.every, self.last, self.log = inner, clock, every, 0.0, []

    def __getattr__(self, k):
        return getattr(self.inner, k)

    def vad(self, t0, t1):
        if t1 - self.last >= self.every and t1 - t0 > 0.3:
            self.last = t1
            segs = self.inner.transcribe(t0, t1)
            self.log.append((self.clock.now(), [(s, e) for s, e, x in segs if x]))
        return self.inner.vad(t0, t1)


def run_whisper(engine, duration, clock, buf, ov):
    wrapped, subs = _Partials(engine, clock), []
    if ov:
        overlap.stream(wrapped, duration, clock, subs, min_silence=0.3, max_buffer=buf, overlap=ov)
    else:
        stt.stream(wrapped, duration, clock, subs, min_silence=0.3, max_buffer=buf)
    return {"subs": subs, "partials": wrapped.log, "gaps": [], "sent_s": 0.0, "revised_lines": 0}


def run_aws(pcm, clock, service, ledger, step=0.1):
    """소리를 0.1초씩 실제 시간 속도로 보낸다. 자막 시각과 화면 시각은 모두 소리 위치(초)다."""
    eng, subs, partials, n = tr.Engine(service, ledger), [], [], int(step * stt.SR) * 2
    notes = []
    for i in range(0, len(pcm), n):
        t = (i + len(pcm[i:i + n])) / 2 / stt.SR
        clock.wait_until(t)
        eng.append(pcm[i:i + n])
        notes += eng.pump(clock.now())
        now = clock.now()
        subs += [{"start": s, "end": e, "text": x, "confirmed_at": now} for s, e, x in eng.lines.take()]
        spans = eng.lines.pending_spans()
        if spans:
            partials.append((now, spans))
    eng.finish()
    now = clock.now()
    subs += [{"start": s, "end": e, "text": x, "confirmed_at": now} for s, e, x in eng.lines.take()]
    st = eng.stats()
    return {"subs": subs, "partials": partials, "gaps": st["gaps"], "sent_s": st["sent_s"], "revised_lines": st["revised_lines"],
            "error": st["error"], "notes": notes}


def score(rec, sentences, ref, window, words, criteria, rate):
    subs = rec["subs"]
    rows, _ = stt.match([(s, e) for s, e, _ in sentences], subs)
    lat = [r["latency_s"] for r in rows]
    first = []
    for s, e, _ in sentences:
        # 문장이 시작된 뒤에 뜬 것만 센다: Whisper는 무음에서 아직 오지 않은 시각까지 뻗은 자막을 지어내기도 한다
        seen = [t for t, spans in rec["partials"] if t >= s and any(a < e and b > s for a, b in spans)]
        seen += [x["confirmed_at"] for x in subs if x["confirmed_at"] >= s and x["start"] < e and x["end"] > s]
        first.append(min(seen) - s if seen else float("inf"))
    hyp = window_text(subs, *window) if window else ""
    c_raw, c = (cer(ref, hyp), cer(numbers(ref), numbers(hyp))) if ref else (None, None)
    joined = [judge.joined_hits(a, b, criteria) for a, b in zip([None, *subs], subs)]  # 시연 페이지와 같은 두 줄 검사(LC-17)
    hits = [judge.rule_hits(x["text"], criteria) + j for x, j in zip(subs, joined)]
    said = lambda w: any("".join(w.split()) in "".join(x.split()) for x in ref.splitlines())  # 대본의 한 문장 안에 정말 있는 표현인가
    added = [{"line": i + 1, "criterion_id": c, "right": said(w) if ref else UNKNOWN} for i, j in enumerate(joined) for c, w in j]
    w = word_recall(words, ref, hyp) if ref and words else (UNKNOWN, UNKNOWN)  # LC-12와 같은 셈: 숫자 표기를 맞추지 않은 글로 센다
    r4 = lambda v: UNKNOWN if v is None else round(v, 4)
    return {"cer": r4(c), "cer_raw": r4(c_raw), "word_hits": w[0], "word_total": w[1],
            "line_p50_ms": pct(lat, 50), "line_p95_ms": pct(lat, 95), "first_p50_ms": pct(first, 50), "first_p95_ms": pct(first, 95),
            "sentences": len(rows), "sentence_missed": sum(r["status"] == stt.MISSED for r in rows),
            "gaps": len(rec["gaps"]), "gap_s": round(sum(b - a for a, b in rec["gaps"]), 1), "sent_s": rec["sent_s"],
            "usd": round(rec["sent_s"] * rate, 4), "revised_lines": rec["revised_lines"],
            "rule_warn_lines": sum(bool(h) for h in hits), "rule_hits": sum(len(h) for h in hits),
            "rule_criteria": len({c for h in hits for c, _ in h}), "rule_added": len(added),
            "rule_added_wrong": sum(x["right"] is False for x in added) if ref else UNKNOWN, "added": added}


def verdict(rows):
    """기본값을 Transcribe로 바꾸는 추천 기준(측정 전에 정함). Transcribe 실행 모두가 넷을 만족해야 한다."""
    ws = [r for r in rows if r["method"] != METHODS["aws"]]
    aws = [r for r in rows if r["method"] == METHODS["aws"]]
    num = lambda v: isinstance(v, (int, float)) and v == v
    if not aws or not ws:
        return UNKNOWN
    best_cer = min((r["cer"] for r in ws if num(r["cer"])), default=None)
    best_hits = max((r["word_hits"] for r in ws if num(r["word_hits"])), default=None)
    checks = {
        "틀린 글자 비율이 더 좋은 Whisper 이하": all(num(r["cer"]) and best_cer is not None and r["cer"] <= best_cer for r in aws) if best_cer is not None else UNKNOWN,
        "맞힌 중요 단어가 더 좋은 Whisper 이상": all(num(r["word_hits"]) and r["word_hits"] >= best_hits for r in aws) if best_hits is not None else UNKNOWN,
        "완성된 줄 p95가 3초 안": all(num(r["line_p95_ms"]) and r["line_p95_ms"] <= 3000 for r in aws),
        "빠진 구간 없음": all(r["gaps"] == 0 for r in aws),
    }
    return {"checks": checks, "recommend": all(v is True for v in checks.values()),
            "note": "기준을 넘어도 기본값을 자동으로 바꾸지 않는다. 사용자가 정한다."}


def main(argv=None):
    ap = argparse.ArgumentParser(description="Whisper와 Transcribe 비교(LC-37)")
    ap.add_argument("--mode", choices=["mock", "real"], default="mock")
    ap.add_argument("--source", choices=["합성", "녹음"], default="합성")
    ap.add_argument("--audio", help="소리 파일(저장소 밖)")
    ap.add_argument("--start", type=float, default=0.0)
    ap.add_argument("--duration", type=float)
    ap.add_argument("--ref", help="정답 글 파일(저장소 밖)")
    ap.add_argument("--ref-window", help="정답이 덮는 구간 JSON {start, end}(소리 기준 초). 없으면 전체")
    ap.add_argument("--words", help="중요 단어 목록 파일(저장소 밖)")
    ap.add_argument("--methods", default="w2,w3,aws")
    ap.add_argument("--runs", type=int, default=2, help="Transcribe 실행 수")
    ap.add_argument("--aws-profile", help="실제 Transcribe에 쓸 AWS 로그인 프로필 이름")
    ap.add_argument("--aws-usage-file", default=str(Path.home() / ".lc-private" / "aws-usage.json"))
    ap.add_argument("--stt-model", default="large-v3-turbo")
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--compute-type", default="float16")
    ap.add_argument("--cpu-model", default="small")
    ap.add_argument("--work-dir", default=str(Path.home() / ".lc-private" / "stt-vs"))
    ap.add_argument("--out", default="results")
    args = ap.parse_args(argv)
    methods = args.methods.split(",")
    if set(methods) - set(METHODS) or args.runs < 1:
        ap.error("--methods는 w2,w3,aws에서 고르고 --runs는 1 이상이다")
    real = args.mode == "real"
    if real and not args.audio:
        ap.error("실제 모드에는 --audio가 필요하다")
    if real and "aws" in methods and not args.aws_profile:
        ap.error("실제 Transcribe에는 --aws-profile이 필요하다")

    work = Path(args.work_dir) / args.mode / args.source
    (work / "runs").mkdir(parents=True, exist_ok=True)
    rate = usage.price()["usd_per_second"]
    if real:
        engine = stt.WhisperEngine(args.audio, args.start, args.duration or 600.0, args.stt_model, args.device, args.compute_type, args.cpu_model)
        pcm = (engine.audio.clip(-1, 1) * 32767).astype("<i2").tobytes()
        service, ledger = tr.Service(args.aws_profile), usage.Usage(args.aws_usage_file, rate, 1.0)
        if ledger.broken:
            raise SystemExit("금액 기록 파일을 읽지 못했다. Transcribe를 보내지 않는다")
    else:
        engine = stt.MockEngine(stt.VirtualClock(), args.duration or 30.0)
        pcm = b"\0\0" * int(engine.duration * stt.SR)
        service, ledger = tr.MockService(punct_every=6), usage.Usage(work / "usage-mock.json", rate, 1.0)
    duration = engine.duration
    sent_p = work.parent.parent / "sent.json"  # 실제 모드: 이 작업 전체에서 보낸 초
    spent = json.loads(sent_p.read_text(encoding="utf-8"))["seconds"] if sent_p.exists() else 0.0

    sent_cache = work / "sentences.json"
    if not sent_cache.exists():
        sent_cache.write_text(json.dumps(stt.sentences_from_words(engine.words(0.0, duration)), ensure_ascii=False), encoding="utf-8")
    sentences = [tuple(x) for x in json.loads(sent_cache.read_text(encoding="utf-8"))]
    ref = Path(args.ref).read_text(encoding="utf-8-sig") if args.ref else None
    window = tuple(json.loads(Path(args.ref_window).read_text(encoding="utf-8")).values()) if args.ref_window else (0.0, duration)
    words = [w.strip() for w in Path(args.words).read_text(encoding="utf-8-sig").splitlines() if w.strip()] if args.words else None
    criteria = load("criteria.json")["criteria"]
    print(f"소리 {duration:.1f}초 · 문장 기준 {len(sentences)}개 · 작업 폴더 {work}")

    plan = [(m, 1) for m in methods if m != "aws"] + ([("aws", i) for i in range(1, args.runs + 1)] if "aws" in methods else [])
    rows = []
    for m, n in plan:
        p = work / "runs" / f"{m}-{n}.json"
        if p.exists():
            rec = json.loads(p.read_text(encoding="utf-8"))
            print(f"[{METHODS[m]} {n}] 저장된 기록 사용")
        else:
            clock = stt.RealClock() if real else stt.VirtualClock()
            if not real:
                engine.clock = clock
            if m == "aws":
                if real and spent + duration > BUDGET_S:
                    raise SystemExit(f"이 작업에서 보낸 음성 {spent:.0f}초 + 이번 {duration:.0f}초가 한도 {BUDGET_S:.0f}초를 넘는다. 보내지 않는다")
                print(f"[{METHODS[m]} {n}] AWS로 음성 {duration:.0f}초 전송(추정 ${duration * rate:.2f}, 이 작업 누적 {spent:.0f}초)" if real else f"[{METHODS[m]} {n}] 모의")
                rec = run_aws(pcm, clock, service, ledger)
                if real:
                    spent += rec["sent_s"]
                    sent_p.write_text(json.dumps({"seconds": round(spent, 1)}), encoding="utf-8")
                for note in rec.get("notes", []):
                    print(f"  알림: {note}")
                if real and rec["error"] != "없음":
                    raise SystemExit("Transcribe가 중간에 멈췄다. 이 실행은 결과로 남기지 않고, 다시 시도하지도 않는다")
            else:
                print(f"[{METHODS[m]}] 실행 중(약 {duration / 60:.0f}분)" if real else f"[{METHODS[m]}] 모의")
                rec = run_whisper(engine, duration, clock, 2.0 if m == "w2" else 3.0, 0.0 if m == "w2" else 1.0)
            p.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
        row = {"source": args.source, "method": METHODS[m], "run": n, **score(rec, sentences, ref, window, words, criteria, rate)}
        rows.append(row)
        print(f"  틀린 글자 {row['cer']}(맞추기 전 {row['cer_raw']}) · 중요 단어 {row['word_hits']}/{row['word_total']} · 줄 p95 {row['line_p95_ms']}ms · "
              f"첫 임시 p95 {row['first_p95_ms']}ms · 빠진 구간 {row['gaps']} · 보낸 {row['sent_s']}초")

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    name = f"stt-vs-{args.mode}-{'rec' if args.source == '녹음' else 'syn'}"
    write_csv(out / f"{name}.csv", FIELDS, rows)
    summary = {"mode": args.mode, "source": args.source, "segment_s": round(duration, 1), "sentences": len(sentences),
               "reference": {"given": ref is not None, "words_given": words is not None, "window_s": [round(x, 1) for x in window],
                             "words_sha256_16": hashlib.sha256(Path(args.words).read_bytes()).hexdigest()[:16] if args.words else None},
               "rows": rows, "verdict": verdict(rows), "aws_sent_s_this_task": round(spent, 1) if real else 0.0, "ollama_calls": 0,
               "number_rule": "채점 전에 정답과 자막의 숫자 표기를 같은 규칙(lc/stt_vs.py numbers)으로 맞춘다. cer_raw는 맞추기 전 값",
               "note": "같은 소리 1건을 방식마다 실제 시간 속도로 돌렸다. 자막 원문은 작업 폴더에만 있다."}
    (out / f"{name}.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary["verdict"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
