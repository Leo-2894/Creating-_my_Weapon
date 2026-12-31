"""발표용 창의 서버(LC-109). 받아쓰기는 가짜이고 AWS를 부르지 않는다."""
import asyncio
import contextlib
import json
import socket
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

import uvicorn
from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.sync.client import connect

from audio_check.server import Problem, make_usage
from tests.test_audio_check import TEAM, FakeStream, result
from word_mute import server

SAID = "이건 비밀스러운 말이에요"
PIECE = bytes(3200)


class WordMuteTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = Path(self.dir.name) / "used.json"

    def site(self, stream, longest=1, minutes=1):
        async def open_stream():
            if isinstance(stream, Exception):
                raise stream
            return stream
        listener = server.Listener(TEAM, open_stream, make_usage(self.path, minutes), longest)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        run = uvicorn.Server(uvicorn.Config(server.make_app(listener), host="127.0.0.1", port=port, log_config=None))
        thread = threading.Thread(target=run.run, daemon=True)
        thread.start()
        while not run.started:
            time.sleep(0.01)
        self.addCleanup(lambda: (setattr(run, "should_exit", True), thread.join(5)))
        return listener, port

    def talk(self, port, pieces=20):
        """소리를 보내고 끝날 때까지 온 소식."""
        told = []
        with connect(f"ws://127.0.0.1:{port}/listen", origin=f"http://127.0.0.1:{port}") as page:
            told.append(json.loads(page.recv(10)))
            if told[0]["type"] == "ready":
                with contextlib.suppress(ConnectionClosed):  # 보내는 도중에 서버가 끝낼 수 있다
                    for _ in range(pieces):
                        page.send(PIECE)
            while told[-1]["type"] != "end":
                told.append(json.loads(page.recv(10)))
        return told

    def test_line_then_stops_at_the_limit(self):
        stream = FakeStream(soon=[result(SAID, at=0.5)])
        listener, port = self.site(stream, longest=60, minutes=2)
        told = self.talk(port, 600)
        self.assertEqual([t["type"] for t in told], ["ready", "line", "end"])
        self.assertEqual((told[1]["text"], told[1]["at"]), (SAID, 0.5))
        self.assertIn("1분이 지나", told[-1]["why"])
        self.assertTrue(stream.closed)
        self.assertAlmostEqual(stream.heard / 32_000, 60, delta=0.2)
        self.assertAlmostEqual(told[-1]["used"], 60, delta=1)  # 1초씩 보내기 전에 적는다
        self.assertFalse(listener.busy)

    def test_failures_say_why(self):
        for problem, text in ((Problem("AWS 로그인이 만료됐어요."), "로그인"), (ConnectionError("x"), "끊겼어요")):
            with self.subTest(text), self.assertLogs("uvicorn.error") if text == "끊겼어요" else mock.MagicMock():
                self.assertIn(text, self.talk(self.site(problem)[1])[-1]["why"])
        with self.assertLogs("uvicorn.error"):
            told = self.talk(self.site(FakeStream(soon=[ConnectionError("x")]), longest=60)[1])
        self.assertIn("끊겼어요", told[-1]["why"])

    def test_silent_page_is_cut_off(self):
        with mock.patch.object(server, "QUIET_S", 0.05), self.assertLogs("uvicorn.error"):
            stream = FakeStream()
            self.assertEqual(self.talk(self.site(stream)[1], pieces=0)[-1]["type"], "end")
        self.assertTrue(stream.closed)

    def test_no_time_left(self):
        opened = FakeStream()
        told = self.talk(self.site(opened, minutes=0.2)[1])
        self.assertIn("다 썼어요", told[-1]["why"])
        self.assertFalse(opened.closed)  # 잇지도 않는다

    def test_without_aws(self):
        with self.assertRaises(Problem):
            asyncio.run(server.without_aws())

    def test_keeps_no_words(self):
        with self.assertLogs(level="INFO") as logs:
            self.talk(self.site(FakeStream(soon=[result(SAID)]))[1])
            self.talk(self.site(ConnectionError(SAID))[1])
        kept = "\n".join(logs.output) + "".join(p.read_text(encoding="utf-8", errors="replace") for p in Path(self.dir.name).iterdir())
        self.assertNotIn("비밀", kept)
        self.assertEqual(set(json.loads(self.path.read_text(encoding="utf-8"))), {"note", "days"})

    def test_only_this_pc_and_own_page(self):
        port = self.site(FakeStream())[1]
        for origin, host in (("http://evil.test", None), (f"http://pc.test:{port}", f"pc.test:{port}")):
            headers = {"Host": host} if host else {}
            with self.assertRaises(InvalidStatus):
                connect(f"ws://127.0.0.1:{port}/listen", origin=origin, additional_headers=headers).close()
        with mock.patch.object(server.uvicorn, "run") as run, mock.patch.object(server.team_code, "transcribe"), \
                mock.patch("sys.argv", ["x", "--team", "t", "--sha", "s", "--usage", str(self.path)]), mock.patch("builtins.print"):
            server.main()
        self.assertEqual(run.call_args.kwargs["host"], "127.0.0.1")
        self.assertFalse(run.call_args.kwargs["access_log"])
        self.assertEqual(run.call_args.kwargs["log_level"], "warning")  # 더 자세히 남기면 주고받은 글이 적힌다

    def test_pages(self):
        port = self.site(FakeStream())[1]
        for name in server.FILES:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/{name}") as page:
                self.assertEqual(page.status, 200, name)
        with self.assertRaises(urllib.error.HTTPError) as missing:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/server.py")
        missing.exception.close()


if __name__ == "__main__":
    unittest.main()
