"""시연 페이지 서버(LC-13~LC-16). STT 엔진·모델 호출부는 모의 객체, 소리는 합성 음(실제 녹음 없음)."""
import array
import csv
import io
import json
import math
import subprocess
import tempfile
import time
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from lc import context, judge, live
from lc.bench import SyncExecutor
from lc.model_client import OK, TIMEOUT, CallResult

SR = live.SR


def tone_pcm(pattern):
    """[(초, 소리 여부)] → 16비트 PCM. 소리는 440Hz 합성 음."""
    a = array.array("h")
    for sec, on in pattern:
        a.extend(int(9000 * math.sin(2 * math.pi * 440 * i / SR)) if on else 0 for i in range(int(sec * SR)))
    return a.tobytes()


def feed_all(s, pcm, chunk=0.5):
    """재생 시계 = 보낸 음성 길이(쉬지 않고 재생한 것과 같다)."""
    step = int(chunk * SR) * 2
    for i in range(0, len(pcm), step):
        s.feed(pcm[i:i + step], (i + len(pcm[i:i + step])) / 2 / SR)


class Fake:
    label = "시험"

    def __init__(self, text):
        self.text, self.calls = text, 0

    def complete(self, prompt, item):
        self.calls += 1
        return CallResult(OK, self.text, 5.0, 100, 20)


GOOD = json.dumps({"current_product": "가나", "summary": "다라", "price": None, "volume": None, "bundle": None})


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out, self.priv = Path(self.tmp.name) / "out", Path(self.tmp.name) / "priv"

    def tearDown(self):
        self.tmp.cleanup()

    def session(self, client=None, **kw):
        return live.Session(live.MockLiveEngine(), client or context.MockContextClient(), self.out, self.priv,
                            ctx_out=io.StringIO(), **kw)


class Latency(unittest.TestCase):  # AC-2
    def test_end_played_to_shown(self):
        marks = [(0.5, 10.5), (1.0, 11.0)]
        self.assertAlmostEqual(live.played_at(marks, 0.8), 10.8)
        self.assertAlmostEqual(live.line_latency(marks, 0.8, 11.3), 0.5)
        self.assertIsNone(live.line_latency(marks, 1.5, 12.0))  # 아직 재생 안 한 위치

    def test_pause_is_not_counted(self):
        # 1.0초 위치까지 재생 → 일시정지(재생 시계 멈춤, 실제로는 5초 흐름) → 재개. 재생 시계는 1.0에서 이어진다
        marks = [(0.5, 0.5), (1.0, 1.0), (1.5, 1.5)]
        self.assertAlmostEqual(live.line_latency(marks, 1.0, 1.2), 0.2)   # 일시정지 중 표시: 멈추기 전까지만
        self.assertAlmostEqual(live.line_latency(marks, 1.0, 1.4), 0.4)   # 재개 뒤 표시: 일시정지 5초는 빠진다


class SessionFlow(Base):  # AC-1 서버 쪽
    def test_lines_partial_shown_and_outputs_without_raw_text(self):
        s = self.session()
        feed_all(s, tone_pcm([(1, 0), (1.5, 1), (1, 0), (1.5, 1), (1, 0)]))
        s.end()
        lines = [e for e in s.events if e["type"] == "line"]
        self.assertEqual(len(lines), 2)
        self.assertAlmostEqual(lines[0]["start"], 1.0, places=1)
        self.assertAlmostEqual(lines[0]["end"], 2.5, places=1)
        lat = s.shown(1, 3.2)
        self.assertAlmostEqual(lat, 3.2 - lines[0]["end"], places=3)
        summary = s.finish()
        self.assertEqual((summary["lines"], summary["lines_shown"], summary["context"]["calls"]), (2, 1, 0))
        text = (self.out / f"live-{s.run_id}.csv").read_text(encoding="utf-8-sig")
        self.assertNotIn("[모의]", text)
        self.assertNotIn("[모의]", json.dumps(summary, ensure_ascii=False))
        self.assertIn("[모의]", (self.priv / s.run_id / "subtitles.jsonl").read_text(encoding="utf-8"))  # 원문은 private에만

    def test_partial_before_confirm(self):
        s = self.session(max_buffer=10.0)
        feed_all(s, tone_pcm([(1.5, 1)]))
        for _ in range(50):
            if any(e["type"] == "partial" and e["text"] for e in s.events):
                break
            time.sleep(0.02)
        self.assertTrue(any(e["type"] == "partial" and e["text"] for e in s.events))
        self.assertFalse(any(e["type"] == "line" for e in s.events))  # 아직 확정 전
        s.end()
        self.assertTrue(any(e["type"] == "line" for e in s.events))
        s.finish()


    def test_segment_times_clipped_to_transcribed_audio(self):
        eng = live.MockLiveEngine()
        eng.transcribe = lambda t0, t1: [(t0 - 0.5, t1 + 0.7, "가나")]  # 받은 음성 밖의 시각을 돌려주는 엔진
        s = live.Session(eng, context.MockContextClient(), self.out, self.priv, ctx_out=io.StringIO())
        feed_all(s, tone_pcm([(1.5, 1)]))
        s.end()
        line = s.lines[0]
        self.assertGreaterEqual(line["start"], 0.0)
        self.assertLessEqual(line["end"], s.received + 1e-9)
        self.assertIsNotNone(s.shown(1, s.received + 0.1))
        s.finish()


class ContextCalls(Base):  # AC-4
    def run_ctx(self, client, on, seconds=35, **kw):
        s = self.session(client, **kw)
        s.set_context(on)
        feed_all(s, tone_pcm([(1.5, 1), (1, 0)] * int(seconds / 2.5)))  # 2.5초마다 말 한 줄
        s.end()
        return s, s.finish()

    def test_off_means_zero_calls(self):
        fake = Fake(GOOD)
        _, summary = self.run_ctx(fake, False)
        self.assertEqual((fake.calls, summary["context"]["calls"]), (0, 0))

    def test_on_calls_each_period_up_to_cap(self):
        fake = Fake(GOOD)
        _, summary = self.run_ctx(fake, True)
        self.assertEqual(fake.calls, 3)  # 10·20·30초
        fake = Fake(GOOD)
        s, summary = self.run_ctx(fake, True, max_calls=2)
        self.assertEqual(fake.calls, 2)
        self.assertIn("상한 초과 미호출", [r["call_status"] for r in s.ctx.rows])

    def test_broken_response_is_invalid(self):
        fake = Fake("{깨진")
        s, summary = self.run_ctx(fake, True, seconds=12)
        self.assertEqual(summary["context"]["invalid"], 1)
        self.assertFalse(any(e["type"] == "state" for e in s.events))


SYN = [{"id": "X1", "name": "합성1", "summary": "합성", "rule_words": ["가나 다", "라마"]},
       {"id": "X2", "name": "합성2", "summary": "합성", "rule_words": ["바사"]}]


class FakeJudge:
    """판정 응답을 정해 둔 모의 호출부. kind: cand(후보)·pass·broken·timeout·slow."""

    label = "시험"

    def __init__(self, kind):
        self.kind, self.calls = kind, 0

    def complete(self, prompt, u):
        self.calls += 1
        if self.kind == "timeout":
            return CallResult(TIMEOUT, rtt_ms=5000.0, detail="5s 초과")
        if self.kind == "broken":
            return CallResult(OK, "{깨진", 10.0)
        cand = self.kind in ("cand", "slow")
        text = json.dumps({"utterance_id": u["id"], "violation_candidate": cand, "criterion_ids": ["X1"] if cand else [],
                           "explanation": "합성"})
        return CallResult(OK, text, 6000.0 if self.kind == "slow" else 10.0, 50, 10)


class RuleWarnings(Base):  # AC-2
    def test_rule_hits_ids_and_words(self):
        self.assertEqual(judge.rule_hits("가나다 그리고 라 마", SYN), [("X1", "가나 다"), ("X1", "라마")])
        self.assertEqual(judge.rule_hits("바사아", SYN), [("X2", "바사")])
        self.assertEqual(judge.rule_hits("아무것도 없음", SYN), [])

    def test_partial_is_not_checked(self):
        eng = live.MockLiveEngine()
        eng.transcribe = lambda t0, t1: [(t0, t1, "가나다")]
        s = live.Session(eng, context.MockContextClient(), self.out, self.priv, ctx_out=io.StringIO(), criteria=SYN, max_buffer=10.0)
        feed_all(s, tone_pcm([(1.5, 1)]))
        for _ in range(50):
            if any(e["type"] == "partial" and e["text"] for e in s.events):
                break
            time.sleep(0.02)
        self.assertTrue(any(e["type"] == "partial" and e["text"] for e in s.events))
        self.assertFalse(any(e["type"] == "warn" for e in s.events))  # 확정 전 자막은 검사하지 않는다
        s.end()
        warns = [e for e in s.events if e["type"] == "warn"]
        self.assertEqual([(w["kind"], w["criteria"]) for w in warns], [(live.RULE, ["X1"])])
        s.finish()


class AiWarnings(Base):  # AC-3
    def run_ai(self, kind, on=True, bursts=4, **kw):
        eng = live.MockLiveEngine()
        eng.transcribe = lambda t0, t1: [(s, e, "가나다") for s, e in eng.vad(t0, t1)]
        fake = FakeJudge(kind)
        s = live.Session(eng, context.MockContextClient(), self.out, self.priv, ctx_out=io.StringIO(), criteria=SYN,
                         judge_client=fake, **kw)
        s.warner.on = on
        feed_all(s, tone_pcm([(1.5, 1), (1, 0)] * bursts))
        s.end()
        return s, fake, s.finish()

    def kinds(self, s):
        return [w["kind"] for w in s.warner.warns if w["kind"] != live.RULE]

    def test_off_means_zero_calls(self):
        s, fake, summary = self.run_ai("cand", on=False)
        self.assertEqual((fake.calls, summary["warnings"]["ai_calls"]), (0, 0))
        self.assertEqual(summary["warnings"]["rule"]["count"], 4)  # 규칙 경고는 계속한다

    def test_candidate_gives_ai_warning(self):
        s, fake, summary = self.run_ai("cand")
        self.assertEqual(self.kinds(s), [live.AI] * 4)
        self.assertEqual(summary["warnings"]["tokens"], {"prompt": 200, "completion": 40})

    def test_failures_become_gap_without_retry(self):
        for kind, detail in (("timeout", "5s 초과"), ("broken", "깨진 JSON"), ("slow", "시간 제한 초과")):
            s, fake, summary = self.run_ai(kind)
            self.assertEqual(fake.calls, 4, kind)  # 줄 4개, 재시도 없음
            self.assertEqual(self.kinds(s), [live.AI_GAP] * 4, kind)
            self.assertEqual(summary["warnings"]["ai_gap"]["reasons"], {detail: 4}, kind)

    def test_cap_stops_calls(self):
        s, fake, summary = self.run_ai("pass", ai_max_calls=2)
        self.assertEqual(fake.calls, 2)
        self.assertEqual(self.kinds(s), [live.AI_CAP] * 2)  # 통과 2줄은 경고 없음, 남은 2줄은 상한 초과
        self.assertEqual(summary["warnings"]["ai_cap_lines"], 2)

    def test_warning_latency_from_played_end(self):
        s, fake, _ = self.run_ai("cand", bursts=1)
        w = s.warner.warns[-1]
        self.assertAlmostEqual(s.warner.shown(w["id"], w["line_end"] + 0.7), 0.7, places=6)

    def test_csv_has_ids_not_text(self):
        s, fake, _ = self.run_ai("cand")
        for name in (f"live-warnings-{s.run_id}.csv", f"live-ai-{s.run_id}.csv"):
            text = (self.out / name).read_text(encoding="utf-8-sig")
            self.assertIn("X1", text)
            self.assertNotIn("가나", text)
            self.assertNotIn("합성", text)  # AI 설명도 CSV에 없다
        self.assertIn("합성", (self.priv / s.run_id / "judgments.jsonl").read_text(encoding="utf-8"))

    def test_ai_warn_event_carries_explanation(self):  # R1-1: 설명은 화면 이벤트에 있고 CSV에는 없다(위 시험)
        s, fake, _ = self.run_ai("cand")
        ev = [e for e in s.events if e["type"] == "warn" and e["kind"] == live.AI]
        self.assertEqual([e.get("explanation") for e in ev], ["합성"] * 4)
        self.assertNotIn("explanation", s.warner.warns[0])


class StopWithBacklog(Base):  # R1-2: 판정이 밀린 채 정지
    def test_in_flight_drawn_queued_cancelled(self):
        from concurrent.futures import ThreadPoolExecutor
        gate, fake = threading.Event(), FakeJudge("cand")
        slow = fake.complete
        fake.complete = lambda p, u: (gate.wait(10), slow(p, u))[1]  # 첫 판정을 정지 뒤까지 붙잡는다
        eng = live.MockLiveEngine()
        eng.transcribe = lambda t0, t1: [(s, e, "가나다") for s, e in eng.vad(t0, t1)]
        s = live.Session(eng, context.MockContextClient(), self.out, self.priv, ctx_out=io.StringIO(), criteria=SYN,
                         judge_client=fake, ai_executor=ThreadPoolExecutor(1))
        s.warner.on = True
        feed_all(s, tone_pcm([(1.5, 1), (1, 0)] * 4))
        ender = threading.Thread(target=s.end)
        ender.start()
        while not s.warner.stopping:  # 정지가 시작된 뒤에 처리 중이던 판정이 끝난다
            time.sleep(0.01)
        gate.set()
        ender.join(10)
        self.assertFalse(ender.is_alive())
        n = len(s.lines)
        self.assertEqual(n, 4)
        ai = [e for e in s.events if e["type"] == "warn" and e["kind"] == live.AI]
        stop = [e for e in s.events if e["type"] == "warn" and e["kind"] == live.AI_STOP]
        self.assertEqual((len(ai), len(stop), fake.calls, s.warner.pending), (1, n - 1, 1, 0))  # end() 응답 전에 모두 이벤트로 나왔다
        for e in ai:  # 페이지의 마지막 조회처럼 그린 뒤 시각을 보낸다
            s.warner.shown(e["wid"], s.lines[-1]["end"] + 1.0)
        summary = s.finish()["warnings"]
        self.assertEqual((summary["ai"]["count"], summary["ai"]["latency_ms"]["n"]), (1, 1))
        self.assertIsNotNone(summary["ai"]["latency_ms"]["p50"])
        self.assertEqual((summary["ai_stop_lines"], summary["ai_calls"]), (n - 1, 1))
        with (self.out / f"live-warnings-{s.run_id}.csv").open(encoding="utf-8-sig") as f:
            rows = [r for r in csv.DictReader(f) if r["kind"] in (live.AI, live.AI_STOP)]
        self.assertEqual(sum(r["kind"] == live.AI and r["latency_ms"] != "" for r in rows), 1)
        self.assertEqual(sum(r["kind"] == live.AI_STOP for r in rows), n - 1)
        with (self.out / f"live-ai-{s.run_id}.csv").open(encoding="utf-8-sig") as f:
            self.assertEqual(sorted(r["status"] for r in csv.DictReader(f)), sorted([live.AI] + [live.AI_STOP] * (n - 1)))


class Server(Base):  # AC-1·AC-3 연결 인터페이스
    def setUp(self):
        super().setUp()
        app = live.App(live.MockLiveEngine(), context.MockContextClient(), SyncExecutor, self.out, self.priv, ctx_out=io.StringIO())
        self.httpd = live.serve(app, 0)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        super().tearDown()

    def req(self, path, body=None, raw=None, headers=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        r = urllib.request.Request(self.base + path, data=data, headers=headers or {})
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                return resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.headers, e.read()

    def test_binds_loopback_only(self):
        self.assertEqual(self.httpd.server_address[0], "127.0.0.1")

    def test_page_loads_nothing_external(self):
        code, headers, body = self.req("/")
        page = body.decode("utf-8")
        self.assertEqual(code, 200)
        self.assertIn("connect-src 'self'", headers["Content-Security-Policy"])
        for bad in ("http://", "https://", "src=\"//", "<link", "@import", "<script src"):
            self.assertNotIn(bad, page)

    def test_foreign_host_rejected(self):
        self.assertEqual(self.req("/", headers={"Host": "evil.example"})[0], 403)

    def test_full_flow(self):
        sid = json.loads(self.req("/api/start", {})[2])["sid"]
        pcm = tone_pcm([(1, 0), (1.5, 1), (1, 0)])
        step = SR  # 0.5초 = 16000바이트
        for i in range(0, len(pcm), step):
            clock = (i + len(pcm[i:i + step])) / 2 / SR
            self.assertEqual(self.req(f"/api/chunk?sid={sid}&clock={clock}", raw=pcm[i:i + step])[0], 200)
        self.req("/api/end", {"sid": sid})
        ev = json.loads(self.req(f"/api/events?sid={sid}&since=0")[2])
        line = [e for e in ev["events"] if e["type"] == "line"][0]
        lat = json.loads(self.req("/api/shown", {"sid": sid, "id": line["id"], "clock": 3.5})[2])["latency_ms"]
        self.assertAlmostEqual(lat, (3.5 - line["end"]) * 1000, delta=1)
        summary = json.loads(self.req("/api/finish", {"sid": sid})[2])
        self.assertEqual(summary["lines"], 1)
        self.assertEqual(len(list(self.out.glob("live-*.csv"))), 4)  # 자막 줄·방송 상태·경고·AI 판정 CSV

    def test_bad_requests(self):
        sid = json.loads(self.req("/api/start", {})[2])["sid"]
        self.assertEqual(self.req("/api/chunk?sid=nope&clock=0", raw=b"\0\0")[0], 404)
        self.assertEqual(self.req(f"/api/chunk?sid={sid}&clock=0", raw=b"\0" * (live.MAX_CHUNK_BYTES + 2))[0], 400)
        self.assertEqual(self.req("/api/shown", {"sid": sid, "id": 0, "clock": 1})[0], 400)
        self.req("/api/finish", {"sid": sid})


class Privacy(unittest.TestCase):  # AC-3 저장소 쪽
    def test_gitignore_covers_live_outputs(self):
        r = subprocess.run(["git", "check-ignore", "results/live-mock-x.csv", "results/live-summary-mock-x.json"],
                           capture_output=True, text=True)
        self.assertEqual(len(r.stdout.split()), 2)


if __name__ == "__main__":
    unittest.main()
