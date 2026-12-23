"""조용히 넘기던 오류가 로그에 남고, 로그에 자막·키·폴더 경로가 없는지 본다(LC-47).

AWS를 부르지 않는다.
"""

import json
import logging
import ssl
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from app import transcribe, usage

SECRETS = ("비밀 자막", "AKIDEXAMPLE", "SECRETKEY", "TOKENVALUE", "비밀폴더")


class Logs(unittest.TestCase):
    def check(self, logs: list[str], *words: str) -> None:
        """logs에 words가 있고 SECRETS는 없다."""
        text = "\n".join(logs)
        for word in words:
            self.assertIn(word, text)
        for secret in SECRETS:
            self.assertNotIn(secret, text)

    def test_failed_save_is_logged_and_kept(self) -> None:
        with tempfile.TemporaryDirectory(suffix="비밀폴더") as folder:
            path = Path(folder) / "usage.json"
            ledger = usage.Usage(path, 0.01, 1.0)
            error = PermissionError(13, "Permission denied", str(path))
            with (
                self.assertLogs("app.usage", "WARNING") as got,
                mock.patch.object(usage.os, "replace", side_effect=error),
            ):
                ledger.add(4.0)
            self.check(got.output, "4.0초 저장 실패", "PermissionError")
            with (
                self.assertLogs("app.usage", "WARNING") as got,
                mock.patch.object(ledger, "_read", side_effect=error),
            ):
                ledger.flush()
            self.check(got.output, "4.0초 저장 실패", "읽지 못했다")
            self.assertEqual(ledger.unsaved, 4.0)
            with self.assertNoLogs("app.usage"):
                ledger.flush()  # 다시 쓸 수 있으면 빠짐없이 저장한다
            saved = json.loads(path.read_text("utf-8"))["days"]
            self.assertEqual(saved[ledger.today()]["seconds"], 4.0)
            path.write_text("{깨짐", encoding="utf-8")
            with self.assertLogs("app.usage", "WARNING") as got:
                ledger.add(4.0)
                ledger.add(4.0)
            self.check(got.output, "읽지 못했다", "깨졌다")
            self.assertEqual(path.read_text("utf-8"), "{깨짐")

    def connection(self, results: list[tuple[int, bytes]]) -> transcribe.Connection:
        """받을 메시지가 정해져 있고, 보내거나 닫으면 오류가 나는 연결."""
        error = OSError("비밀 자막 AKIDEXAMPLE SECRETKEY TOKENVALUE")
        ws = transcribe.WebSocket.__new__(transcribe.WebSocket)
        ws.sock = mock.Mock(**{f"{k}.side_effect": error for k in ("send", "shutdown", "close")})
        ws.lock, ws.dead, ws.closed = threading.Condition(threading.Lock()), False, False
        ws.out, ws.queued, ws.sent, ws.asked, ws.sending = bytearray(), 0, 0, None, None
        ws.pushing, ws.released, ws.going = False, False, ssl.MemoryBIO()
        ws.tls = mock.Mock(**{"write.side_effect": ws.going.write})
        conn = transcribe.Connection.__new__(transcribe.Connection)
        conn.ws, conn.ending, conn.on_close = ws, False, mock.Mock()
        conn.on_result = mock.Mock(side_effect=ValueError("비밀 자막"))
        ws.recv = mock.Mock(side_effect=results)
        return conn

    def test_closing_errors_are_debug_logs(self) -> None:
        conn = self.connection([(8, b"")])
        with self.assertLogs("app.transcribe", "DEBUG") as got:
            conn.finish()
            conn.ending = False
            conn._read(threading.Event())
        self.check(got.output, "끝 신호", "(알림)", "(끊기)", "(닫기)")
        self.assertEqual({r.levelno for r in got.records}, {logging.DEBUG})
        conn.on_close.assert_called_once_with(transcribe.NETWORK)

    def test_broken_result_is_logged_without_the_transcript(self) -> None:
        body = json.dumps({"Transcript": {"Results": [{"x": "비밀 자막"}]}}).encode()
        event = transcribe.encode_event(body, {":event-type": "TranscriptEvent"})
        conn = self.connection([(2, event)])
        with self.assertLogs("app.transcribe", "WARNING") as got:
            conn._read(threading.Event())
        self.check(got.output, "결과를 받다가 끊겼다: ValueError")
        conn.on_close.assert_called_once_with(transcribe.NETWORK)


if __name__ == "__main__":
    unittest.main()
