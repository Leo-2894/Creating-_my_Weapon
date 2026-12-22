"""모델 호출부를 가짜 객체로 바꿔 실제 호출 없이 판정기·실행기를 시험한다. python -m unittest discover -s tests"""
import io
import json
import socket
import subprocess
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from lc import runner
from app.judge import INVALID, NOT_JUDGED, VALID, judge
from app.model_client import OK, TIMEOUT, UNREACHABLE, CallResult, MockClient, OllamaClient

CRITERIA = runner.load("criteria.json")["criteria"]
SCRIPT = runner.load("script.json")
U = {"id": "U99", "text": "시험 발언", "expected": {"violation": True, "criteria": ["C01"]}}


class Fake:
    """미리 정한 CallResult를 차례로 돌려주고 호출 수를 센다."""
    label = "시험"

    def __init__(self, *results):
        self.results, self.calls = list(results), 0

    def complete(self, prompt, utterance):
        self.calls += 1
        r = self.results[min(self.calls, len(self.results)) - 1]
        return r(utterance) if callable(r) else r


def reply(**kw):
    base = {"utterance_id": "U99", "violation_candidate": True, "criterion_ids": ["C01"], "explanation": "설명"}
    base.update(kw)
    return CallResult(OK, json.dumps(base, ensure_ascii=False), 10.0, 5, 7)


def run(client, utterances=(U,), **kw):
    out = io.StringIO()
    rows, calls = runner.run(client, list(utterances), CRITERIA, out=out, **kw)
    return rows, calls, out.getvalue()


class InvalidResponses(unittest.TestCase):  # AC-2
    def assert_invalid(self, result):
        rows, _, log = run(Fake(result))
        self.assertEqual(rows[0]["judgment_status"], INVALID)
        self.assertNotIn("위반 후보", log)

    def test_unknown_criterion(self):
        self.assert_invalid(reply(criterion_ids=["C99"]))

    def test_missing_field(self):
        r = reply()
        d = json.loads(r.text)
        del d["explanation"]
        self.assert_invalid(CallResult(OK, json.dumps(d)))

    def test_broken_json(self):
        self.assert_invalid(CallResult(OK, '{"utterance_id": "U99", "violation_'))

    def test_wrong_types_and_mismatch(self):
        self.assert_invalid(reply(violation_candidate="true"))
        self.assert_invalid(reply(utterance_id="U01"))
        self.assert_invalid(reply(violation_candidate=True, criterion_ids=[]))

    def test_non_string_criterion_ids_continue(self):
        for ids in ([["C01"]], [{"id": "C01"}], [1]):
            us = [dict(U, id="U91"), dict(U, id="U92")]
            fake = Fake(lambda u, ids=ids: reply(utterance_id=u["id"], criterion_ids=ids if u["id"] == "U91" else ["C01"]))
            rows, _, log = run(fake, us)
            self.assertEqual([r["judgment_status"] for r in rows], [INVALID, VALID])
            self.assertNotIn("U91 \"", log)  # 무효 발언에는 위반 로그 없음
            self.assertIn("[위반 후보] U92", log)  # 다음 발언은 이어서 판정

    def test_valid_logs_candidate(self):
        rows, _, log = run(Fake(reply()))
        self.assertEqual(rows[0]["judgment_status"], VALID)
        self.assertIn("위반 후보", log)
        self.assertEqual((rows[0]["prompt_tokens"], rows[0]["completion_tokens"]), (5, 7))


class FailuresAndCap(unittest.TestCase):  # AC-3
    def test_timeout_and_unreachable_no_retry_and_continue(self):
        fake = Fake(CallResult(TIMEOUT, detail="t"), CallResult(UNREACHABLE, detail="HTTP 404"), reply)
        us = [dict(U, id=f"U9{i}") for i in range(3)]
        fake.results[2] = lambda u: reply(utterance_id=u["id"])
        rows, calls, _ = run(fake, us)
        self.assertEqual(fake.calls, 3)  # 재시도 없음: 발언당 한 번
        self.assertEqual([r["call_status"] for r in rows], [TIMEOUT, UNREACHABLE, OK])
        self.assertEqual([r["judgment_status"] for r in rows], [NOT_JUDGED, NOT_JUDGED, VALID])
        self.assertEqual(rows[0]["prompt_tokens"], runner.UNKNOWN)

    def test_cap_stops_calls(self):
        fake = Fake(lambda u: reply(utterance_id=u["id"]))
        us = [dict(U, id=f"U9{i}") for i in range(5)]
        rows, calls, _ = run(fake, us, max_calls=2)
        self.assertEqual((fake.calls, calls), (2, 2))
        self.assertEqual([r["call_status"] for r in rows][2:], [runner.CAP_SKIPPED] * 3)

    def test_ollama_client_maps_errors_without_network(self):
        c = OllamaClient(timeout=0.01)
        cases = [
            (socket.timeout(), TIMEOUT),
            (urllib.error.URLError(ConnectionRefusedError()), UNREACHABLE),
            (urllib.error.HTTPError("u", 404, "not found", None, None), UNREACHABLE),
        ]
        for exc, status in cases:
            with mock.patch("urllib.request.urlopen", side_effect=exc):
                self.assertEqual(c.complete("p", U).status, status)


class MockModeAndData(unittest.TestCase):  # AC-1, AC-5
    def test_mock_full_script(self):
        rows, calls, log = run(MockClient(CRITERIA), SCRIPT["utterances"])
        self.assertEqual(len(rows), len(SCRIPT["utterances"]))
        self.assertTrue(all(r["mode"] == "모의" and r["judgment_status"] == VALID for r in rows))
        self.assertIn("[모의][위반 후보]", log)
        s = runner.summarize(rows, calls, "모의")
        self.assertEqual(s["utterances"], 18)

    def test_synthetic_marks_and_sources(self):
        self.assertTrue(SCRIPT["synthetic"] and SCRIPT["broadcast"]["synthetic"])
        self.assertTrue(all(p["synthetic"] and p["name"].startswith("[합성]") for p in SCRIPT["products"]))
        sources = runner.load("criteria.json")["sources"]
        ids = {c["id"] for c in CRITERIA}
        self.assertTrue(5 <= len(CRITERIA) <= 10)
        for c in CRITERIA:
            self.assertTrue(c["source"] and all(s in sources for s in c["source"]))
        for s in sources.values():
            self.assertTrue(s["title"] and s["url"] and s["checked_at"])
        for u in SCRIPT["utterances"]:
            self.assertTrue(set(u["expected"]["criteria"]) <= ids)

    def test_demo_page_needs_no_extra_packages(self):  # LC-47: 엔진 코드를 불러 써도 엔진의 패키지는 필요 없다
        code = "import sys, lc.live; print(*{'pydantic', 'fastapi', 'uvicorn', 'redis', 'websockets'} & set(sys.modules))"
        p = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).parents[1], capture_output=True, text=True, timeout=60)
        self.assertEqual((p.returncode, p.stdout.strip(), p.stderr), (0, "", ""))

    def test_percentile(self):
        self.assertEqual(runner.percentile([5, 1, 3, 2, 4], 50), 3)
        self.assertEqual(runner.percentile(list(range(1, 21)), 95), 19)
        self.assertIsNone(runner.percentile([], 50))


if __name__ == "__main__":
    unittest.main()
