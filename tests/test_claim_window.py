"""분류기 시험 창의 서버(LC-112). 분류기는 가짜 프로그램이고 AWS를 부르지 않는다."""
import json
import logging
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

import uvicorn

from audio_check.server import make_usage
from claim_window import server
from claim_window.classify import louder
from tests.test_audio_check import TEAM
from word_mute.server import Listener, without_aws

SAID = "이건 비밀스러운 말이에요"
# "늦게"가 들어 있으면 늦게 답하고, "꺼져"가 들어 있으면 답하지 않고 끝난다
FAKE = """
import json, sys, time
print("ready", flush=True)
for line in sys.stdin:
    asked = json.loads(line)
    if "꺼져" in asked["lines"][0]: sys.exit(1)
    if "늦게" in asked["lines"][0]: time.sleep(0.6)
    print(json.dumps({"id": asked["id"], "seen": [{"kinds": [t], "top": [t, 1]} for t in asked["lines"]]}), flush=True)
"""


def fake(code=FAKE):
    return [sys.executable, "-X", "utf8", "-c", code]


class LouderTest(unittest.TestCase):
    def test_keeps_95_percent_of_what_is_caught_now(self):
        scores = [[n / 100, 0.9] for n in range(100)] + [[1, 0]]
        # "가"의 기준에 걸리는 40개(0.60~0.99) 가운데 38개를 남긴다. 기준에 못 미친 말과 다른 묶음의 말은 세지 않는다
        self.assertEqual(louder({"가": 0.6, "나": 0.5}, scores, ["가"] * 99 + ["나", "나"]), {"가": 0.61, "나": 0.9})


class ClassifierTest(unittest.TestCase):
    def open(self, code=FAKE):
        classifier = server.Classifier(fake(code))
        self.addCleanup(classifier.close)
        return classifier

    def test_answers_go_to_who_asked(self):
        classifier, got = self.open(), {}
        threads = [threading.Thread(target=lambda n=n: got.update({n: classifier([f"말 {n}"])})) for n in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual({n: seen[0]["kinds"] for n, seen in got.items()}, {n: [f"말 {n}"] for n in range(8)})

    def test_late_answer_is_dropped_and_next_one_is_right(self):
        classifier = self.open()
        with mock.patch.object(server, "LATE_S", 0.2):
            self.assertIsNone(classifier(["늦게"]))
        self.assertEqual(classifier(["다음"])[0]["kinds"], ["다음"])

    def test_dead_or_missing_program_says_none_at_once(self):
        classifier, t0 = self.open(), time.monotonic()
        self.assertIsNone(classifier(["꺼져"]))
        self.assertIsNone(classifier(["다음"]))
        self.assertLess(time.monotonic() - t0, 0.9)  # 1초를 기다리지 않는다
        broken = self.open("raise SystemExit(1)")
        self.assertFalse(broken.ready)
        self.assertIsNone(broken(["다음"]))

    def test_does_not_pile_up(self):
        classifier = self.open("import time; print('ready', flush=True); time.sleep(60)")
        with mock.patch.object(server, "LATE_S", 0.01):
            for _ in range(server.PILED + 5):
                self.assertIsNone(classifier([SAID]))
        self.assertEqual(len(classifier.waiting), server.PILED)


class ClaimWindowTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.asked = []
        listener = Listener(TEAM, without_aws, make_usage(self.dir / "used.json", 1))
        app = server.make_app(listener, lambda lines: self.asked.append(lines) or {"kinds": ["욕"] * ("목록" in lines[-1]), "loud": "목록" in lines[-1]}, lambda texts, chat: [{"kinds": texts, "chat": chat}])
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        run = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=self.port, log_config=None))
        thread = threading.Thread(target=run.run, daemon=True)
        thread.start()
        while not run.started:
            time.sleep(0.01)
        self.addCleanup(lambda: (setattr(run, "should_exit", True), thread.join(5)))

    def ask(self, path, texts=None, chat=False, **headers):
        body = None if texts is None else json.dumps({"lines": texts, "chat": chat}).encode()
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", body, {"Content-Type": "application/json", **headers})
        with urllib.request.urlopen(request) as page:
            return page.read().decode()

    def test_list_and_classifier(self):
        self.assertEqual(json.loads(self.ask("/list", ["앞줄", "목록"])), {"kinds": ["욕"], "loud": True})
        self.assertEqual(self.asked, [["앞줄", "목록"]])
        self.assertEqual(json.loads(self.ask("/look", ["하나", "둘"])), {"seen": [{"kinds": ["하나", "둘"], "chat": False}]})
        self.assertTrue(json.loads(self.ask("/look", ["하나"], chat=True))["seen"][0]["chat"])

    def test_own_pages_over_the_other_window(self):
        self.assertIn("분류기 시험 창", self.ask("/"))
        self.assertIn("PLAIN", self.ask("/rules.mjs"))
        self.assertIn("PLAIN", self.ask("/page.mjs"))
        self.assertIn("registerProcessor", self.ask("/worklet.js"))
        self.assertEqual(json.loads(self.ask("/used"))["limit"], 60)

    def test_only_this_pc(self):
        for path, texts in (("/", None), ("/look", [SAID])):
            with self.assertRaises(urllib.error.HTTPError) as refused:
                self.ask(path, texts, Host="pc.test")
            self.assertEqual(refused.exception.code, 400)
            refused.exception.close()

    def test_keeps_no_words(self):
        with self.assertLogs(level="INFO") as logs:
            logging.getLogger("claim").info("시작")
            self.ask("/look", [SAID])
            self.ask("/list", ["", SAID])
        kept = "\n".join(logs.output) + "".join(p.read_text(encoding="utf-8") for p in self.dir.iterdir())
        self.assertNotIn("비밀", kept)

    def test_opens_quietly_on_this_pc_and_closes_the_programs(self):
        classifier, match = mock.MagicMock(), mock.MagicMock()
        with mock.patch.object(server.uvicorn, "run", side_effect=KeyboardInterrupt) as run, mock.patch.object(server.team_code, "transcribe"), \
                mock.patch.object(server.team_code, "Matcher", return_value=match), mock.patch.object(server, "Classifier", return_value=classifier) as opened, mock.patch.object(server.said_code, "load"), \
                mock.patch("sys.argv", ["x", "--team", "t", "--sha", "s", "--python", "p", "--speech", "f", "--run", "r", "--usage", str(self.dir / "u.json")]), \
                mock.patch("builtins.print"), self.assertRaises(KeyboardInterrupt):
            server.main()
        self.assertEqual((run.call_args.kwargs["host"], run.call_args.kwargs["port"]), ("127.0.0.1", 8798))
        self.assertFalse(run.call_args.kwargs["access_log"])
        self.assertEqual(run.call_args.kwargs["log_level"], "warning")
        self.assertEqual(opened.call_args.args[0][-2:], ["f", "r"])
        classifier.close.assert_called_once()
        match.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
