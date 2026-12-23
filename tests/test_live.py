"""시연 페이지 서버(LC-13~LC-16). STT 엔진·모델 호출부는 모의 객체, 소리는 합성 음(실제 녹음 없음)."""
import array
import csv
import io
import json
import math
import re
import subprocess
import tempfile
import time
import threading
import unittest
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from lc import context, display, export, live
from app import judge
from lc.bench import SyncExecutor
from app.model_client import OK, TIMEOUT, CallResult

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
        self.assertEqual([(w["kind"], w["criteria"]) for w in warns], [(live.RULE, ["X1"]), (live.AI_OFF, [])])
        s.finish()


class AiWarnings(Base):  # AC-3
    def run_ai(self, kind, on=True, bursts=4, **kw):
        eng = live.MockLiveEngine()
        eng.transcribe = lambda t0, t1: [(s, e, "가나다.") for s, e in eng.vad(t0, t1)]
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
        self.assertEqual(self.kinds(s), [live.AI_PASS] * 2 + [live.AI_CAP] * 2)  # 규칙이 걸렸으므로 통과한 2줄은 해제, 남은 2줄은 상한 초과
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


class SlowJudge:
    """실제로 시간이 걸리는 모의 호출부. 동시 실행 최대치를 재고, 설명에 발언 ID를 넣어 줄이 뒤바뀌는지 볼 수 있게 한다."""

    label = "시험"

    def __init__(self, delay=lambda n: 0.05, gate=None):
        self.delay, self.gate, self.lock, self.calls, self.now, self.peak = delay, gate, threading.Lock(), 0, 0, 0

    def complete(self, prompt, u):
        with self.lock:
            self.calls += 1
            self.now += 1
            self.peak = max(self.peak, self.now)
        time.sleep(self.delay(int(u["id"][1:])))
        if self.gate:
            self.gate.wait(10)
        with self.lock:
            self.now -= 1
        return CallResult(OK, json.dumps({"utterance_id": u["id"], "violation_candidate": True, "criterion_ids": ["X1"],
                                          "explanation": u["id"]}), 50.0, 50, 10)


class ParallelJudge(Base):  # LC-20
    def session(self, fake, workers, **kw):
        eng = live.MockLiveEngine()
        eng.transcribe = lambda t0, t1: [(s, e, "가나다.") for s, e in eng.vad(t0, t1)]
        s = live.Session(eng, context.MockContextClient(), self.out, self.priv, ctx_out=io.StringIO(), criteria=SYN,
                         judge_client=fake, ai_executor=ThreadPoolExecutor(workers), ai_parallel=workers, **kw)
        s.warner.on = True
        return s

    def warns(self, s, kind):
        return [e for e in s.events if e["type"] == "warn" and e["kind"] == kind]

    def wait_idle(self, s, limit=10):
        t0 = time.perf_counter()
        while s.warner.pending and time.perf_counter() - t0 < limit:
            time.sleep(0.005)
        return time.perf_counter() - t0

    def run_lines(self, fake, workers, n):
        s = self.session(fake, workers)
        t0 = time.perf_counter()
        for i in range(1, n + 1):
            s.warner.step([{"id": i, "start": i - 1.0, "end": float(i), "text": "가나다."}])
        self.wait_idle(s)
        took = time.perf_counter() - t0
        s.end()
        return s, took

    def test_three_at_once_and_less_waiting(self):
        one, three = SlowJudge(), SlowJudge()
        s1, t1 = self.run_lines(one, 1, 12)
        s3, t3 = self.run_lines(three, 3, 12)
        s1.finish(), s3.finish()
        self.assertEqual((one.peak, three.peak), (1, 3))
        self.assertLess(t3, t1 * 0.6)

    def test_out_of_order_keeps_line_and_unique_ids(self):
        fake = SlowJudge(delay=lambda n: 0.03 if n % 3 == 1 else 0.001)  # 먼저 보낸 줄이 늦게 끝난다
        s, _ = self.run_lines(fake, 3, 30)
        ai = self.warns(s, live.AI)
        self.assertEqual(sorted(e["line_id"] for e in ai), list(range(1, 31)))  # 누락·중복 없음
        self.assertNotEqual([e["line_id"] for e in ai], list(range(1, 31)))  # 정말로 순서가 섞였다
        for e in ai:
            self.assertEqual(e["explanation"], f"L{e['line_id']}")  # 다른 줄에 붙지 않는다
            self.assertEqual((e["card"]["id"], e["card"]["state"]), (e["line_id"], live.SUSPECT))
        self.assertEqual([w["id"] for w in s.warner.warns], list(range(1, len(s.warner.warns) + 1)))
        self.assertEqual([e["seq"] for e in s.events], list(range(len(s.events))))
        for e in s.events:
            if e["type"] == "warn":
                self.assertEqual(s.warner.warns[e["wid"] - 1]["line_id"], e["line_id"])
        s.finish()

    def test_unexpected_error_is_gap_and_pending_returns_to_zero(self):
        class Broken(SlowJudge):
            def complete(self, prompt, u):
                super().complete(prompt, u)
                raise RuntimeError("비밀 문장")
        fake = Broken()
        s, _ = self.run_lines(fake, 3, 5)
        self.assertEqual((fake.calls, s.warner.pending, len(self.warns(s, live.AI_GAP))), (5, 0, 5))
        self.assertIn("예상 밖 오류", self.warns(s, live.AI_GAP)[0]["card"]["why"])
        summary = s.finish()
        self.assertEqual(summary["warnings"]["ai_gap"]["reasons"], {"예상 밖 오류: RuntimeError": 5})
        self.assertNotIn("비밀", (self.out / f"live-ai-{s.run_id}.csv").read_text(encoding="utf-8-sig"))

    def test_default_cap_is_300(self):
        fake = SlowJudge(delay=lambda n: 0)
        s, _ = self.run_lines(fake, 3, 305)
        self.assertEqual((fake.calls, len(self.warns(s, live.AI_CAP)), s.warner.pending), (300, 5, 0))
        s.finish()

    def test_stop_finishes_in_flight_and_cancels_rest(self):  # 처리 중인 판정은 정지 뒤에 끝난다
        for workers in (1, 3):
            gate = threading.Event()
            fake = SlowJudge(gate=gate)
            s = self.session(fake, workers)
            feed_all(s, tone_pcm([(1.5, 1), (1, 0)] * 6))
            while fake.now < workers:
                time.sleep(0.005)
            ender = threading.Thread(target=s.end)
            ender.start()
            while not s.warner.stopping:
                time.sleep(0.005)
            gate.set()
            ender.join(10)
            self.assertFalse(ender.is_alive())
            n = len(s.lines)
            self.assertEqual(n, 6)
            ai, stop = self.warns(s, live.AI), self.warns(s, live.AI_STOP)
            self.assertEqual((len(ai), len(stop), fake.calls, s.warner.pending), (workers, n - workers, workers, 0))  # end() 응답 전에 모두 나왔다
            for e in s.events:  # 페이지의 마지막 조회처럼 규칙·AI 경고를 그린 뒤 시각을 보낸다
                if e["type"] == "warn" and e["kind"] in (live.RULE, live.AI):
                    s.warner.shown(e["wid"], s.lines[-1]["end"] + 1.0)
            view = display.stats_view(s.stats())
            summary = s.finish()
            w = summary["warnings"]
            self.assertEqual((w["ai"]["count"], w["ai"]["latency_ms"]["n"], w["ai_stop_lines"], w["ai_calls"], w["ai_parallel"]),
                             (workers, workers, n - workers, workers, workers))
            self.assertEqual((view["ai_n"], view["stop_n"], view["ai_pending"]), (f"{workers}건", f"{n - workers}개", "0개"))
            self.assertIn(f"정지해서 판정 안 함: {n - workers}개", display.summary_view(summary))
            with (self.out / f"live-warnings-{s.run_id}.csv").open(encoding="utf-8-sig") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(sum(r["kind"] == live.AI and r["latency_ms"] != "" for r in rows), workers)
            self.assertEqual(sum(r["kind"] == live.AI_STOP for r in rows), n - workers)
            with (self.out / f"live-ai-{s.run_id}.csv").open(encoding="utf-8-sig") as f:
                self.assertEqual(sorted(r["status"] for r in csv.DictReader(f)), sorted([live.AI] * workers + [live.AI_STOP] * (n - workers)))


class PlanJudge:
    """줄 번호마다 정한 판정을 돌려주는 모의 호출부. gate에 든 번호는 신호가 올 때까지 답하지 않는다."""

    label = "시험"

    def __init__(self, plan, gate=None):
        self.plan, self.gate = plan, gate or {}

    def complete(self, prompt, u):
        n = int(u["id"][1:])
        if n in self.gate:
            self.gate[n].wait(10)
        kind = self.plan[n]
        if kind == "timeout":
            return CallResult(TIMEOUT, rtt_ms=5000.0, detail="5s 초과")
        if kind == "error":
            raise RuntimeError("시험")
        ids = [] if kind == "pass" else ["X1", "X2"]
        return CallResult(OK, json.dumps({"utterance_id": u["id"], "violation_candidate": bool(ids), "criterion_ids": ids,
                                          "explanation": kind}), 10.0, 50, 10)


def read_export(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


class Export(Base):  # LC-22
    def session(self, judge_client, texts=None, workers=1, **kw):
        eng = live.MockLiveEngine()
        eng.transcribe = lambda t0, t1: [(a, b, texts[int(a / 2.5)] if texts else "평범.") for a, b in eng.vad(t0, t1)]
        return live.Session(eng, context.MockContextClient(), self.out, self.priv, ctx_out=io.StringIO(), criteria=SYN,
                            judge_client=judge_client, ai_executor=ThreadPoolExecutor(workers), **kw)

    def feed_lines(self, s, n):
        have = len(s.lines)
        pcm, base = tone_pcm([(1.5, 1), (1, 0)] * n), s.received
        for i in range(0, len(pcm), SR):
            s.feed(pcm[i:i + SR], base + (i + SR) / 2 / SR)
        self.until(lambda: len(s.lines) == have + n)

    def until(self, ok):
        t0 = time.perf_counter()
        while not ok():
            self.assertLess(time.perf_counter() - t0, 10)
            time.sleep(0.005)

    def test_every_ai_result_on_its_line(self):  # AC-2
        gate = {5: threading.Event(), 6: threading.Event()}
        s = self.session(PlanJudge({1: "이유", 2: "pass", 3: "timeout", 4: "error", 5: "늦음"}, gate),
                         ["가나다 라마 바사.", "평범.", "평범.", "평범.", "평범.", "평범.", "라마.", "평범."], ai_max_calls=6)
        s.warner.on = True
        self.feed_lines(s, 7)
        self.until(lambda: s.warner.pending == 2)
        s.warner.on = False
        self.feed_lines(s, 1)
        s.shown(1, 1.9)
        for w in list(s.warner.warns):
            if w["line_id"] == 1:
                s.warner.shown(w["id"], 2.0 if w["kind"] == live.RULE else 4.0)
        first, n = s.export()
        before = first.read_bytes()
        rows = read_export(first)
        self.assertEqual((n, len(rows), list(rows[0])), (8, 8, export.FIELDS))
        self.assertEqual([r["줄 번호"] for r in rows], [str(i) for i in range(1, 9)])
        self.assertEqual([r["대사"] for r in rows], [x["text"] for x in s.lines])
        self.assertEqual([r["AI 결과"] for r in rows],
                         ["경고", "통과", "답 없음", "답 없음", "확인 대기", "확인 대기", "호출 한도 도달", "꺼짐"])
        names = display.criteria_text(["X1", "X2"], s.warner.names)
        self.assertEqual({k: rows[0][k] for k in export.FIELDS[1:14]}, {  # 규칙 기준 2개·단어 3개와 AI 경고가 한 행에 있다
            "시작": "00:00.0", "끝": "00:01.5", "대사": "가나다 라마 바사.", "자막 걸린 시간(초)": "0.4", "규칙 경고": names,
            "걸린 단어": "가나 다, 라마, 바사", "규칙 경고 걸린 시간(초)": "0.5", "AI 결과": "경고", "AI 기준": names, "AI 설명": "이유",
            "AI 경고 걸린 시간(초)": "2.5", "맞는 대사": "", "실제 위반 여부": ""})
        self.assertEqual([r["AI 설명"] for r in rows[1:]], ["", "시간 초과", "예상 밖 오류", "", "", "", ""])
        self.assertEqual((rows[1]["자막 걸린 시간(초)"], rows[1]["규칙 경고 걸린 시간(초)"], rows[6]["규칙 경고 걸린 시간(초)"]),
                         ("확인 불가", "", "확인 불가"))
        # 판정 중에 뽑은 파일은 그대로이고, 끝난 뒤 뽑은 새 파일에만 결과가 들어간다. 시작 못 한 줄은 정지로 남는다
        ender = threading.Thread(target=s.end)
        ender.start()
        self.until(lambda: s.warner.stopping)
        for g in gate.values():
            g.set()
        ender.join(10)
        s.finish()
        second, _ = s.export()  # 정지·결과 저장 뒤에도 된다
        self.assertNotEqual(first, second)
        self.assertEqual(first.read_bytes(), before)
        self.assertEqual([(r["AI 결과"], r["AI 설명"]) for r in read_export(second)][4:6], [("경고", "늦음"), ("정지해서 판정 안 함", "")])

    def test_export_during_judging_does_not_block_lines(self):
        gate = {1: threading.Event()}
        s = self.session(PlanJudge(dict.fromkeys(range(1, 5), "이유"), gate))
        s.warner.on = True
        self.feed_lines(s, 1)
        s.export()
        self.feed_lines(s, 3)  # 첫 판정이 붙잡혀 있어도 자막은 계속 확정된다
        gate[1].set()
        s.finish()
        self.assertEqual(len(s.lines), 4)

    def test_awkward_text_and_new_file_each_time(self):  # AC-3
        texts = [x + "." for x in ('한글, "따옴표"', "첫 줄\n둘째 줄\r\n셋째", "=1+1", "+1", "-1", "@SUM(A1)", " =1", "＝1", "10-1")]
        s = self.session(PlanJudge(dict.fromkeys(range(1, 10), "=HYPERLINK(1)")), texts)
        s.warner.on = True
        self.feed_lines(s, 9)
        self.until(lambda: not s.warner.pending)
        a, _ = s.export()
        self.assertTrue(a.read_bytes().startswith(b"\xef\xbb\xbf"))
        rows = read_export(a)
        self.assertEqual([r["대사"] for r in rows], [t if i in (0, 1, 8) else "'" + t for i, t in enumerate(texts)])
        self.assertEqual({r["AI 설명"] for r in rows}, {"'=HYPERLINK(1)"})
        self.assertTrue(all(None not in r and None not in r.values() for r in rows))  # 칸이 밀리지 않는다
        a.write_text("사용자가 고침", encoding="utf-8")
        b, _ = s.export()
        self.assertEqual((a.read_text(encoding="utf-8"), len(list(a.parent.glob("대사-*.csv")))), ("사용자가 고침", 2))
        self.assertEqual(len(read_export(b)), 9)
        s.finish()

    def test_clock(self):
        self.assertEqual([export.clock(x) for x in (0, 59.96, 65.34, 3725)], ["00:00.0", "01:00.0", "01:05.3", "62:05.0"])


class Display(unittest.TestCase):  # LC-21
    def test_table(self):
        d = display
        for got, want in (
                (d.usual_slow(392, 1224), "보통 0.4초 · 느릴 때 1.2초"), (d.after_speech(392.0), "말한 뒤 0.4초"),
                (d.speed(0.344), "1분 음성을 약 21초에 처리"), (d.speed(1.25), "1분 음성에 75초 걸림 · 실시간보다 느림"),
                (d.memory(7126), "7.0GB"), (d.device("cuda/float16"), "그래픽카드로 처리"),
                (d.device("cpu/int8"), "CPU로 처리, 느릴 수 있음"),
                (d.settings(2.0, 0.3, "끔"), "0.3초 쉬거나 2초가 차면 자막 확정 · 단어 힌트 끔"),
                (d.usage(494, 163), "AI 사용량: 입력 494 · 출력 163토큰"), (d.duration(70), "1분 10초"),
                (d.card_view("AI 공백", "판정 못 함", 751.9, "말", ["C02"], {"C02": "신체 구조·기능 개선 표방"}, ["재생"], reason="5.0s 초과"),
                 {"state": "판정 못 함", "at": "12:31", "criteria": "신체 구조·기능 개선 표방 (C02)", "said": "말",
                  "why": "AI가 답하지 못해(시간 초과) 확인하지 못했습니다. 경고를 유지합니다", "rule": "걸린 단어: 재생"}),
                (d.card_view("AI", "위반 의심", 0, "말", [], {}, explanation="설명")["why"], "설명")):
            self.assertEqual(got, want)

    def test_none_and_unknown_differ(self):
        d = display
        self.assertEqual((d.secs(None), d.speed(None), d.usual_slow(None, None)), ("아직 없음",) * 3)
        self.assertEqual((d.secs(None, True), d.memory(None), d.memory("확인 불가"), d.secs(float("inf"))), ("확인 불가",) * 4)
        self.assertIn("확인 불가", d.usage("확인 불가", "확인 불가"))
        self.assertIn("확인 불가", d.after_speech(None))

    def test_gap_reasons_have_no_jargon(self):
        for detail, want in (("5.0s 초과", "시간 초과"), ("시간 제한 초과", "시간 초과"), ("깨진 JSON", "답 형식이 맞지 않음"),
                             ("발언 ID 불일치", "답 형식이 맞지 않음"), ("HTTP 429", "AI 서버 오류 429번"),
                             ("ConnectionRefusedError", "AI에 연결하지 못함"), ("예상 밖 오류: KeyError", "예상 밖 오류")):
            self.assertEqual(display.gap_reason(detail), want)

    def test_page_ids_match_view_and_no_jargon(self):
        page = live.PAGE.read_text(encoding="utf-8")
        stats = {k: 1 for k in ("lines", "shown", "p50_ms", "p95_ms", "audio_s", "rtf", "gpu_mem_peak_mib", "rule_warns", "rule_p50_ms",
                                "rule_p95_ms", "ai_warns", "ai_p50_ms", "ai_p95_ms", "ai_gaps", "ai_caps", "ai_stops", "ai_calls",
                                "ai_max", "ai_pending", "context_calls", "context_max")}
        empty = {"n": 0, "p50": None, "p95": None}
        stats |= {"stt": {"engine": "Whisper", "error": "없음"}, "ai_on": True, "ai_failing": "", "no_card": 0, "first_ms": empty, "final_ms": empty,
                  "cards": {live.SUSPECT: 3, live.CHECKING: 1, live.CLEARED: 2, live.UNJUDGED: 0}, "parts_ms": dict.fromkeys(("stt_ms", "wait_ms", "ai_ms"), empty)}
        stats["context_last"] = {"tick_s": 70, "call_status": "성공", "state_status": "유효", "update_latency_ms": 900.0,
                                 "prompt_tokens": 494, "completion_tokens": 163}
        view = display.stats_view(stats)
        self.assertEqual(view["clast"], "최근 1분 10초 지점 · 성공 · 답까지 0.9초 · AI 사용량: 입력 494 · 출력 163토큰")
        self.assertEqual(view["counts"], "위반 의심 3 · 확인 중 1 · 해제 2 · 판정 못 함 0")
        for k in view:
            self.assertIn(f'id="{k}"', page)
        body = re.sub(r"<[^>]+>", " ", re.sub(r"(?s)<(script|style)>.*?</\1>", "", page))
        for bad in ("p50", "p95", "ms", "MiB", "rtf"):
            self.assertNotIn(bad, body + " ".join(view.values()))

    def test_file_names_and_units_unchanged(self):  # PR #10 파일과 비교할 수 있게 고정한다
        self.assertEqual(live.WARN_FIELDS, "mode warn_id kind line_id line_end_s criterion_ids shown_clock_s latency_ms "
                                           "card_id card_state".split())  # 새 열은 뒤에만 더한다
        self.assertEqual(live.AI_FIELDS, "mode line_id line_end_s status call_status detail queued_at_s done_at_s queue_wait_ms "
                                         "judge_rtt_ms criterion_ids prompt_tokens completion_tokens line_ids stt_ms wait_ms ai_ms "
                                         "cls_result cls_claims cls_name".split())
        self.assertEqual(live.LINE_FIELDS, "mode idx start_s end_s chars confirmed_at_s played_end_clock_s shown_clock_s latency_ms".split())
        self.assertEqual((live.RULE, live.AI, live.AI_GAP, live.AI_CAP, live.AI_PASS, live.AI_STOP),
                         ("규칙", "AI", "AI 공백", "상한 초과", "AI 통과", "정지 취소"))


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
        self.assertIn("완성된 자막: 1줄 (화면 표시 1줄)", summary["view"])
        self.assertNotIn("view", json.loads(next(self.out.glob("live-summary-*.json")).read_text(encoding="utf-8")))
        self.assertEqual(len(list(self.out.glob("live-*.csv"))), 5)  # 자막 줄·방송 상태·경고·AI 판정·자막 정정 CSV

    def test_bad_requests(self):
        sid = json.loads(self.req("/api/start", {})[2])["sid"]
        self.assertEqual(self.req("/api/chunk?sid=nope&clock=0", raw=b"\0\0")[0], 404)
        self.assertEqual(self.req(f"/api/chunk?sid={sid}&clock=0", raw=b"\0" * (live.MAX_CHUNK_BYTES + 2))[0], 400)
        self.assertEqual(self.req("/api/shown", {"sid": sid, "id": 0, "clock": 1})[0], 400)
        self.req("/api/finish", {"sid": sid})


    def test_export_request(self):  # LC-22 AC-1·AC-4
        def ask(**extra):
            code, _, body = self.req("/api/export", {"sid": sid, **extra})
            return code, json.loads(body)
        sid = json.loads(self.req("/api/start", {})[2])["sid"]
        self.assertEqual(ask(), (200, {"lines": 0, "view": "추출할 대사가 없습니다"}))
        self.assertEqual(list(self.priv.rglob("대사-*")), [])
        pcm = tone_pcm([(1, 0), (1.5, 1), (1, 0)])
        self.req(f"/api/chunk?sid={sid}&clock=3.5", raw=pcm)
        self.req("/api/finish", {"sid": sid})
        bad = str(Path(self.tmp.name) / "bad")
        code, d = ask(path=bad, dir=bad, private_dir=bad, name="../bad", run_id="../bad")  # 페이지가 경로를 정할 수 없다
        files = list(Path(self.tmp.name).rglob("대사-*"))
        self.assertEqual((code, d["lines"], len(files), files[0].parent.parent), (200, 1, 1, self.priv))
        self.assertEqual(d["view"], f"1줄 저장: {files[0].resolve()}")
        self.assertFalse(list(Path(self.tmp.name).rglob("*bad*")))
        self.assertNotIn("[모의]", json.dumps(d, ensure_ascii=False))
        self.assertFalse([f for f in self.out.iterdir() if "[모의]" in f.read_text(encoding="utf-8-sig")])
        with mock.patch.object(export, "save", side_effect=PermissionError(13, "x")):
            self.assertEqual(ask(), (500, {"error": "export", "view": "저장하지 못했습니다: 폴더에 쓸 권한이 없습니다"}))
        old, sid = sid, json.loads(self.req("/api/start", {})[2])["sid"]
        self.assertEqual(self.req("/api/export", {"sid": old})[0], 404)  # 다음 재생을 시작하면 이전 재생은 추출하지 않는다
        self.req("/api/finish", {"sid": sid})


class Privacy(unittest.TestCase):  # AC-3 저장소 쪽
    def test_gitignore_covers_live_outputs(self):
        r = subprocess.run(["git", "check-ignore", "results/live-mock-x.csv", "results/live-summary-mock-x.json"],
                           capture_output=True, text=True)
        self.assertEqual(len(r.stdout.split()), 2)


if __name__ == "__main__":
    unittest.main()
