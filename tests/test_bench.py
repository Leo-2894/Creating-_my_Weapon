"""STT 엔진과 모델 호출부를 모의 객체로 바꿔 실제 녹음·GPU·클라우드 없이 측정기를 시험한다."""
import contextlib
import csv
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from lc import bench, context, stt
from app.model_client import OK, TIMEOUT, UNREACHABLE, CallResult

STATE = {"current_product": "크림", "summary": "요약", "price": "1만원", "volume": None, "bundle": None}


class Fake:
    label = "시험"

    def __init__(self, *results):
        self.results, self.calls = list(results), 0

    def complete(self, prompt, item):
        self.calls += 1
        return self.results[min(self.calls, len(self.results)) - 1]


def ok(**kw):
    return CallResult(OK, json.dumps(dict(STATE, **kw), ensure_ascii=False), 5.0, 100, 20)


def run_stt(**engine_kw):
    clock = stt.VirtualClock()
    eng = stt.MockEngine(clock, **engine_kw)
    utt, subs = eng.vad(0.0, eng.duration), []
    busy = stt.stream(eng, eng.duration, clock, subs)
    return utt, subs, busy


class SttCounting(unittest.TestCase):  # AC-2
    def test_missed_utterance_is_failure_in_p95(self):
        utt, subs, _ = run_stt(duration=60.0, drop=[(14, 17)])
        rows, _ = stt.match(utt, subs)
        missed = [r for r in rows if r["status"] == stt.MISSED]
        self.assertEqual([(r["start"], r["end"]) for r in missed], [(14, 17)])
        self.assertEqual(missed[0]["latency_s"], float("inf"))
        self.assertEqual(bench.pct([r["latency_s"] for r in rows], 95), "누락 포함 산출 불가(inf)")
        self.assertIsInstance(bench.pct([r["latency_s"] for r in rows], 50), float)

    def test_subtitle_in_vad_silence_is_hallucination_suspect(self):
        utt, subs, _ = run_stt(duration=30.0, ghosts=[(1.6, 1.9)])
        rows, ghosts = stt.match(utt, subs)
        self.assertEqual([(g["start"], g["end"]) for g in ghosts], [(1.6, 1.9)])
        self.assertTrue(all(r["status"] == stt.CONFIRMED for r in rows))

    def test_latency_is_speech_end_to_confirmation(self):
        utt, subs, busy = run_stt(duration=30.0, cost=0.0)
        rows, _ = stt.match(utt, subs)
        # 비용 0이면 지연은 무음 판정 대기(min_silence 0.5초)만 남는다
        self.assertTrue(all(abs(r["latency_s"] - 0.5) < 1e-9 for r in rows))
        self.assertEqual(busy, 0.0)


class ContextLoopSafety(unittest.TestCase):  # AC-3
    def loop(self, client, max_calls=60, ticks=3):
        subs = [{"start": t - 2, "end": t - 1, "text": "자막", "confirmed_at": t} for t in (10, 20, 30, 40, 50)]
        out = io.StringIO()
        ctx = bench.ContextLoop(client, subs, stt.VirtualClock(), period=10, window=60, max_calls=max_calls, out=out)
        for t in range(1, ticks * 10 + 1):
            ctx.tick(float(t))
        return ctx, out.getvalue()

    def test_broken_json_and_missing_field_invalid(self):
        bad = CallResult(OK, '{"current_product": "x", "summ', 1.0)
        d = dict(STATE)
        del d["price"]
        missing = CallResult(OK, json.dumps(d), 1.0)
        ctx, log = self.loop(Fake(bad, missing, ok()))
        self.assertEqual([r["state_status"] for r in ctx.rows], [context.INVALID, context.INVALID, context.VALID])
        self.assertEqual(log.count("방송 상태"), 1)

    def test_timeout_unreachable_no_retry_and_continue(self):
        fake = Fake(CallResult(TIMEOUT, detail="t"), CallResult(UNREACHABLE, detail="HTTP 404"), ok())
        ctx, _ = self.loop(fake)
        self.assertEqual(fake.calls, 3)
        self.assertEqual([r["call_status"] for r in ctx.rows], [TIMEOUT, UNREACHABLE, OK])
        self.assertEqual(ctx.rows[0]["prompt_tokens"], bench.UNKNOWN)
        self.assertEqual(ctx.rows[2]["prompt_tokens"], 100)

    def test_cap_stops_calls(self):
        fake = Fake(ok())
        ctx, _ = self.loop(fake, max_calls=2, ticks=5)
        self.assertEqual((fake.calls, ctx.calls), (2, 2))
        self.assertEqual([r["call_status"] for r in ctx.rows][2:], [bench.CAP_SKIPPED] * 3)

    def test_empty_window_and_busy_not_called(self):
        fake = Fake(ok())
        ctx = bench.ContextLoop(fake, [], stt.VirtualClock(), out=io.StringIO())
        ctx.tick(10.0)
        self.assertEqual((fake.calls, ctx.rows[0]["call_status"]), (0, bench.EMPTY_SKIPPED))


class MockRunAndPrivacy(unittest.TestCase):  # AC-1, AC-4
    def test_mock_cli_outputs_without_raw_text(self):
        with tempfile.TemporaryDirectory() as out, tempfile.TemporaryDirectory() as priv:
            with contextlib.redirect_stdout(io.StringIO()):
                bench.main(["--mode", "mock", "--out", out, "--private-dir", priv])
            files = sorted(p.name.split("-")[0] for p in Path(out).iterdir())
            self.assertEqual(files, ["context", "stt", "summary"])
            for p in Path(out).glob("*.csv"):
                rows = list(csv.DictReader(p.open(encoding="utf-8-sig")))
                self.assertTrue(rows and all(r["mode"] == "모의" for r in rows))
                self.assertNotIn("자막", "".join(rows[0].keys()).replace("subtitles", ""))
                self.assertNotIn("[모의] 자막", p.read_text(encoding="utf-8-sig"))
            summary = json.loads(next(Path(out).glob("summary-*.json")).read_text(encoding="utf-8"))
            self.assertEqual(summary["mode"], "모의")
            raw = list(Path(priv).rglob("*.jsonl"))
            self.assertEqual(sorted(p.name for p in raw), ["states.jsonl", "subtitles.jsonl"])

    def test_gitignore_covers_audio_models_and_raw(self):
        root = Path(__file__).resolve().parent.parent
        for path in ["a.mp3", "x/b.wav", ".venv/x", "private/s.jsonl", "results/stt-mock-1.csv",
                     "results/context-real-1.csv", "results/summary-mock-1.json", "models/m.bin"]:
            r = subprocess.run(["git", "check-ignore", "-q", path], cwd=root)
            self.assertEqual(r.returncode, 0, path)


if __name__ == "__main__":
    unittest.main()
