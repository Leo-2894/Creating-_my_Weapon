"""방송 녹음 STT·문맥 파악 속도·비용 측정기(LC-06~LC-09).

    python -m lc.bench --mode mock
    python -m lc.bench --mode real --audio <저장소 밖 mp3> --start 0 --duration 600

CSV·요약에는 시간·상태·글자 수만 쓴다. 자막·방송 상태 원문은 --private-dir(기본 저장소 밖 ~/.lc-private)에만 쓴다.
"""
import argparse
import csv
import datetime as dt
import json
import sys
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

from . import context, stt
from app.model_client import OK, OllamaClient
from .runner import UNKNOWN, percentile

CAP_SKIPPED, BUSY_SKIPPED, EMPTY_SKIPPED = "상한 초과 미호출", "이전 호출 진행 중 미호출", "자막 없음 미호출"
STT_FIELDS = ["mode", "kind", "idx", "speech_start_s", "speech_end_s", "confirmed_at_s", "latency_ms", "status", "chars"]
CTX_FIELDS = ["mode", "tick_s", "window_start_s", "window_end_s", "subtitles", "window_chars", "output_at_s",
              "update_latency_ms", "call_status", "call_detail", "state_status", "model_rtt_ms", "prompt_tokens",
              "completion_tokens"]


class SyncExecutor:
    """모의·시험용: 바로 실행하고 끝난 Future를 돌려준다."""

    def submit(self, fn, *args):
        f = Future()
        f.set_result(fn(*args))
        return f

    def shutdown(self, wait=True):
        pass


class ContextLoop:
    """stream()의 on_tick으로 불린다. period초마다 최근 window초 자막을 문맥 파악에 보낸다. 재시도 없음, 동시 호출 1개."""

    def __init__(self, client, subs, clock, period=10.0, window=60.0, max_calls=60, executor=None,
                 private=None, out=None):
        self.client, self.subs, self.clock = client, subs, clock
        self.period, self.window, self.max_calls = period, window, max_calls
        self.executor = executor or SyncExecutor()
        self.private, self.out = private, out or sys.stdout
        self.next, self.calls, self.rows, self.pending = period, 0, [], None

    def tick(self, t):
        while self.next <= t + 1e-9:
            self._fire(self.next)
            self.next += self.period

    def _fire(self, tick):
        win = [x for x in self.subs if tick - self.window < x["end"] <= tick]
        row = {"mode": self.client.label, "tick_s": round(tick, 2), "window_start_s": round(max(0.0, tick - self.window), 2),
               "window_end_s": round(tick, 2), "subtitles": len(win), "window_chars": sum(len(x["text"]) for x in win),
               "state_status": context.NOT_CALLED, "prompt_tokens": UNKNOWN, "completion_tokens": UNKNOWN}
        self.rows.append(row)
        if not win:
            row["call_status"] = EMPTY_SKIPPED
        elif self.calls >= self.max_calls:
            row["call_status"] = CAP_SKIPPED
        elif self.pending and not self.pending.done():
            row["call_status"] = BUSY_SKIPPED
        else:
            self.calls += 1
            text = "\n".join(x["text"] for x in win)
            self.pending = self.executor.submit(self._call, tick, text, row)
            return
        print(f"[문맥 t={tick:.0f}s] {row['call_status']}", file=self.out)

    def _call(self, tick, text, row):
        call, status, data, reason = context.infer(self.client, text, {"chars": row["window_chars"]})
        out_at = self.clock.now()
        row.update(output_at_s=round(out_at, 3), update_latency_ms=round((out_at - tick) * 1000, 1),
                   call_status=call.status, call_detail=reason or "", state_status=status,
                   model_rtt_ms="" if call.rtt_ms is None else round(call.rtt_ms, 1),
                   prompt_tokens=UNKNOWN if call.prompt_tokens is None else call.prompt_tokens,
                   completion_tokens=UNKNOWN if call.completion_tokens is None else call.completion_tokens)
        if data:
            print(f"[{self.client.label}][방송 상태 t={tick:.0f}s] 상품: {data['current_product']} / {data['summary']} "
                  f"/ 가격 {data['price']} 용량 {data['volume']} 구성 {data['bundle']}", file=self.out)
            if self.private:
                self.private.write(json.dumps({"tick_s": tick, "state": data}, ensure_ascii=False) + "\n")
        else:
            print(f"[문맥 t={tick:.0f}s] 호출 {call.status} / {status}" + (f" ({reason})" if reason else ""), file=self.out)

    def finish(self):
        self.executor.shutdown(wait=True)


def pct(values, p):
    v = percentile(values, p)
    if v is None:
        return None
    return "누락 포함 산출 불가(inf)" if v == float("inf") else round(v * 1000, 1)


def summarize(mode, engine, duration, utterances, stt_rows, ghosts, busy, gpu_peak, ctx, price_in=None, price_out=None, max_buffer=30.0):
    lat = [r["latency_s"] for r in stt_rows]
    ok = [r for r in ctx.rows if r["call_status"] == OK]
    upd = [r["update_latency_ms"] / 1000 for r in ok]
    toks = [r for r in ok if isinstance(r["prompt_tokens"], int) and isinstance(r["completion_tokens"], int)]
    per_hour = 3600 / duration if duration else 0
    tin, tout = sum(r["prompt_tokens"] for r in toks), sum(r["completion_tokens"] for r in toks)
    cost = UNKNOWN
    if price_in is not None and price_out is not None and toks:
        cost = {"run": round((tin * price_in + tout * price_out) / 1e6, 6),
                "per_hour_estimate": round((tin * price_in + tout * price_out) / 1e6 * per_hour, 6),
                "unit": "인자로 준 100만 토큰당 단가 기준"}
    counts = lambda rows, k: {s: sum(r[k] == s for r in rows) for s in sorted({r[k] for r in rows})}
    return {
        "mode": mode,
        "stt": {
            "device": engine.device, "model": engine.model_name, "fallback": engine.fallback or "없음",
            "segment_s": round(duration, 2), "utterances": len(utterances),
            "confirmed_utterances": sum(r["status"] == stt.CONFIRMED for r in stt_rows),
            "missed": sum(r["status"] == stt.MISSED for r in stt_rows),
            "hallucination_suspect": len(ghosts),
            "latency_ms": {"n": len(lat), "p50": pct(lat, 50), "p95": pct(lat, 95), "note": "말 끝 → 확정 자막, 누락은 inf로 포함"},
            "rtf": round(busy / duration, 3) if duration else None, "max_buffer_s": max_buffer,
            "gpu_mem_peak_mib": gpu_peak if gpu_peak is not None else UNKNOWN,
        },
        "context": {
            "ticks": len(ctx.rows), "calls": ctx.calls, "call_status": counts(ctx.rows, "call_status"),
            "state_status": counts(ctx.rows, "state_status"),
            "update_latency_ms": {"n": len(upd), "p50": pct(upd, 50), "p95": pct(upd, 95), "note": "자막 창 끝 → 상태 출력, 호출 성공만"},
            "tokens": {"prompt": tin, "completion": tout, "counted_calls": len(toks)} if toks else UNKNOWN,
            "per_hour_estimate": {"calls": round(ctx.calls * per_hour, 1),
                                  "prompt_tokens": round(tin * per_hour) if toks else UNKNOWN,
                                  "completion_tokens": round(tout * per_hour) if toks else UNKNOWN},
            "cost": cost,
        },
        "note": "측정 구간 1회 실행 기준 추정. 정확도는 재지 않았다. 원문은 private 경로에만 있다.",
    }


def write_csv(path, fields, rows):
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def main(argv=None):
    ap = argparse.ArgumentParser(description="방송 녹음 STT·문맥 파악 속도·비용 측정")
    ap.add_argument("--mode", choices=["mock", "real"], default="mock")
    ap.add_argument("--audio", help="실제 모드: 녹음 파일 경로(저장소 밖)")
    ap.add_argument("--start", type=float, default=0.0, help="측정 구간 시작(초)")
    ap.add_argument("--duration", type=float, help="측정 구간 길이(초). 기본: 실제 600(앞 10분), 모의 60")
    ap.add_argument("--stt-model", default="large-v3-turbo")
    ap.add_argument("--device", default="cuda", help="cuda 또는 cpu. cuda 실패 시 cpu/--cpu-model로 대체")
    ap.add_argument("--compute-type", default="float16")
    ap.add_argument("--cpu-model", default="small")
    ap.add_argument("--max-buffer", type=float, default=30.0, help="무음으로 닫히지 않아도 강제로 받아쓰기할 버퍼 길이(초)")
    ap.add_argument("--period", type=float, default=10.0, help="문맥 파악 주기(초)")
    ap.add_argument("--window", type=float, default=60.0, help="문맥 파악 자막 창(초)")
    ap.add_argument("--max-calls", type=int, default=60, help="문맥 파악 호출 상한")
    ap.add_argument("--timeout", type=float, default=60.0)
    ap.add_argument("--model", default="gpt-oss:120b-cloud")
    ap.add_argument("--price-in", type=float, help="입력 100만 토큰당 단가(없으면 금액 확인 불가)")
    ap.add_argument("--price-out", type=float, help="출력 100만 토큰당 단가")
    ap.add_argument("--out", default="results", help="CSV·요약 폴더")
    ap.add_argument("--private-dir", default=str(Path.home() / ".lc-private"), help="자막·방송 상태 원문 폴더(저장소 밖)")
    args = ap.parse_args(argv)

    run_id = f"{args.mode}-{dt.datetime.now():%Y%m%d-%H%M%S}"
    if args.mode == "real":
        if not args.audio:
            ap.error("--mode real에는 --audio가 필요하다")
        engine = stt.WhisperEngine(args.audio, args.start, args.duration or 600.0, args.stt_model, args.device,
                                   args.compute_type, args.cpu_model)
        client, executor = OllamaClient(args.model, timeout=args.timeout), ThreadPoolExecutor(1)
        print(f"STT: {engine.device} / {engine.model_name}" + (f" (대체: {engine.fallback})" if engine.fallback else ""))
        print(f"문맥 파악 모델: {args.model} (Ollama Cloud, 자막 텍스트가 외부로 전송됨, 음성은 전송 안 됨) / 실제 호출 상한: {args.max_calls} / 재시도 없음")
    else:
        clock = stt.VirtualClock()
        engine = stt.MockEngine(clock, args.duration or 60.0)
        client, executor = context.MockContextClient(), SyncExecutor()
        print("STT: 모의(GPU·음성 없음) / 문맥 파악: 모의 응답(외부 호출 없음)")
    duration = engine.duration
    utterances = engine.vad(0.0, duration)  # ① 측정 구간 전체 VAD로 발화와 말 끝 시각을 먼저 기록
    if args.mode == "real":
        clock = stt.RealClock()  # ② 흘려 넣기 시작 시각. 모델 적재·사전 VAD 시간은 빼고 잰다
    print(f"측정 구간 {args.start:.0f}s부터 {duration:.0f}s, 문맥 주기 {args.period}s 창 {args.window}s")

    priv = Path(args.private_dir) / run_id
    priv.mkdir(parents=True, exist_ok=True)
    subs = []
    with (priv / "states.jsonl").open("w", encoding="utf-8") as pf:
        ctx = ContextLoop(client, subs, clock, args.period, args.window, args.max_calls, executor, pf)
        with stt.GpuMemPeak() if args.mode == "real" else _NoGpu() as gpu:
            busy = stt.stream(engine, duration, clock, subs, max_buffer=args.max_buffer, on_tick=ctx.tick)
            ctx.finish()
    (priv / "subtitles.jsonl").write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in subs), encoding="utf-8")

    stt_rows, ghosts = stt.match(utterances, subs)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    rows = [{"mode": engine.label, "kind": "발화", "idx": r["idx"], "speech_start_s": round(r["start"], 3),
             "speech_end_s": round(r["end"], 3),
             "confirmed_at_s": "" if r["confirmed_at"] is None else round(r["confirmed_at"], 3),
             "latency_ms": "" if r["status"] == stt.MISSED else round(r["latency_s"] * 1000, 1),
             "status": r["status"], "chars": r["chars"]} for r in stt_rows]
    rows += [{"mode": engine.label, "kind": "무음 구간 자막(지어낸 문장 의심)", "idx": i, "speech_start_s": round(g["start"], 3),
              "speech_end_s": round(g["end"], 3), "confirmed_at_s": round(g["confirmed_at"], 3), "status": "의심",
              "chars": len(g["text"])} for i, g in enumerate(ghosts, 1)]
    write_csv(out / f"stt-{run_id}.csv", STT_FIELDS, rows)
    write_csv(out / f"context-{run_id}.csv", CTX_FIELDS, ctx.rows)
    summary = summarize(engine.label, engine, duration, utterances, stt_rows, ghosts, busy,
                        gpu.peak, ctx, args.price_in, args.price_out, args.max_buffer)
    if args.mode == "real":
        summary["stt"]["gpu_mem_baseline_mib"] = gpu.baseline if gpu.baseline is not None else UNKNOWN
    (out / f"summary-{run_id}.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"CSV: {out / f'stt-{run_id}.csv'}, {out / f'context-{run_id}.csv'}  원문: {priv}")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


class _NoGpu:
    peak = baseline = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass


if __name__ == "__main__":
    main()
