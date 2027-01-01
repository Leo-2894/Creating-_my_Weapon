"""음성 파일 시험 사이트(LC-76). 받아쓰기는 가짜이고 AWS를 부르지 않는다.

팀 코드와 견주는 시험은 TEAM_REPO(팀 저장소 폴더)와 TEAM_SHA(커밋)를 줄 때만 돈다. 욕설은 그 커밋의 시험 파일에서 읽는다.
"""
import asyncio
import json
import os
import re
import socket
import subprocess
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import uvicorn
from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.sync.client import connect

from audio_check import server, team

ENDS, WARNS = "끝낼말", "경고할말"
SECOND = bytes(32_000)


def result(text, at=0.0, final=True, name=None):
    items = [{"Content": w, "Type": "pronunciation", "StartTime": at, "EndTime": at} for w in text.split()]
    return {"ResultId": name or text, "IsPartial": not final, "Alternatives": [{"Items": items}] if items else []}


class FakeLines:
    def update(self, r):
        if r["IsPartial"] or not r["Alternatives"]:
            return []
        items = r["Alternatives"][0]["Items"]
        return [types.SimpleNamespace(start_s=items[0]["StartTime"], text=" ".join(i["Content"] for i in items))]

    def tick(self, heard):
        return []


TEAM = types.SimpleNamespace(Lines=FakeLines, BYTES_PER_S=32_000, SILENT_S=5.0)


class FakeStream:
    """soon은 소리를 받자마자, late는 소리가 다 온 뒤에 들려준다. Exception이면 그때 끊긴다. None이면 말없이 닫힌다."""

    def __init__(self, soon=(), late=()):
        self.soon, self.late, self.heard, self.closed = list(soon), list(late), 0, False
        self.queue = asyncio.Queue()

    async def send(self, pcm):
        self.heard += len(pcm)
        while self.soon:
            self.queue.put_nowait(self.soon.pop(0))

    async def results(self):
        while (r := await self.queue.get()) is not None:
            if isinstance(r, Exception):
                raise r
            yield r

    async def finish(self):
        for r in [*self.late, None]:
            self.queue.put_nowait(r)

    async def close(self):
        self.closed = True


def match(before, text):
    return (ENDS if ENDS in before + text else ""), (WARNS if WARNS in text else "")


class SiteTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = Path(self.dir.name) / "used.json"
        self.streams, self.next = [], lambda: FakeStream()

        async def open_stream():
            stream = self.next()
            self.streams.append(stream)
            return stream

        self.open_stream = open_stream
        self.start()

    def start(self, minutes=1, pace=0):
        self.site = server.Site(TEAM, match, self.open_stream, server.make_usage(self.path, minutes), pace=pace)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        run = uvicorn.Server(uvicorn.Config(server.make_app(self.site), host="127.0.0.1", port=self.port, log_config=None))
        thread = threading.Thread(target=run.run, daemon=True)
        thread.start()
        while not run.started:
            time.sleep(0.01)
        self.addCleanup(lambda: (setattr(run, "should_exit", True), thread.join(5)))

    def connect(self, origin=None):
        return connect(f"ws://127.0.0.1:{self.port}/listen", origin=origin or f"http://127.0.0.1:{self.port}")

    def listen(self, stream=None, seconds=2, stop=False):
        if stream:
            self.next = lambda: stream
        with self.connect() as ws:
            ws.send(SECOND * seconds)
            events = []
            for raw in ws:
                events.append(json.loads(raw))
                if stop and events[-1]["type"] == "sent":
                    ws.send("stop")
                if events[-1]["type"] == "end":
                    return [e for e in events if e["type"] == "line"], events[-1]

    def test_kinds(self):
        lines, end = self.listen(FakeStream([result("좋은 상품"), result(f"아 {WARNS}", 3.5)], [result(f"{ENDS} {WARNS}", 7)]))
        self.assertEqual([(x["at"], x["kind"], x["word"]) for x in lines], [(0, "", ""), (3.5, "warn", WARNS), (7, "end", ENDS)])
        self.assertEqual((end["state"], end["seconds"]), ("done", 2))
        self.assertTrue(self.streams[0].closed)
        self.assertEqual(self.streams[0].heard, len(SECOND) * 2)

    def test_cut_off_is_not_done(self):
        """끝까지 확인하지 못했으면 done이 아니다."""
        async def refuse():
            raise OSError("비밀 주소")

        self.start(minutes=5)
        cases = {
            "도중에 오류": FakeStream([result("좋은 상품"), ConnectionError("비밀 글")]),
            "오류 없이 일찍 닫힘": FakeStream([result("좋은 상품"), None]),
            "마지막 말이 확정되지 않음": FakeStream([result("좋은 상품")], [result("마지막", final=False)]),
            "끝맺다가 오류": FakeStream([result("좋은 상품")], [ConnectionError()]),
        }
        for name, stream in cases.items():
            with self.subTest(name), self.assertLogs("uvicorn.error", "WARNING") as logs:
                _, end = self.listen(stream)
                self.assertEqual(end["state"], "failed")
                self.assertIn("끊겼어요", end["why"])
                self.assertNotIn("비밀", str(logs.output) + str(end))
                self.assertTrue(stream.closed)
        self.site.open_stream = refuse
        used = self.site.used()["used"]
        with self.assertLogs("uvicorn.error", "WARNING") as logs:
            self.assertEqual(self.listen()[1]["state"], "failed")
        self.assertNotIn("비밀", str(logs.output))
        self.assertEqual(self.site.used()["used"], used, "열지 못한 연결은 요금이 없다")

    def test_last_words_fixed_later(self):
        lines, end = self.listen(FakeStream([result("마지막", final=False, name="1")], [result(ENDS, name="1"), result("", final=False, name="2")]))
        self.assertEqual((end["state"], lines[-1]["kind"]), ("done", "end"))

    def test_stop(self):
        self.start(pace=0.02)
        lines, end = self.listen(FakeStream([], [result("좋은 상품")]), seconds=30, stop=True)
        self.assertEqual((end["state"], len(lines)), ("stopped", 1), "들은 말은 마저 적는다")
        self.assertLess(self.streams[0].heard, len(SECOND) * 5)

    def test_leaving_stops_sending(self):
        self.start(pace=0.02)
        with self.connect() as ws:
            ws.send(SECOND * 30)
            ws.recv()
            with self.connect() as other:
                self.assertIn("다른 창", json.loads(other.recv())["why"])
        end = time.monotonic() + 5
        while self.site.busy and time.monotonic() < end:
            time.sleep(0.01)
        self.assertFalse(self.site.busy)
        self.assertTrue(self.streams[0].closed)
        self.assertLess(self.streams[0].heard, len(SECOND) * 10)

    def test_limit_and_restart(self):
        self.listen(seconds=2)
        self.assertEqual(self.site.used()["used"], 15, "연결 하나는 적어도 15초로 센다")
        self.listen(seconds=17)
        self.start()
        self.assertEqual(self.site.used()["used"], 32, "다시 켜도 남는다")
        _, end = self.listen(seconds=29)
        self.assertEqual(end["state"], "failed")
        self.assertIn("남은 시간보다 긴", end["why"])
        self.assertEqual(len(self.streams), 2, "연결하지 않는다")
        self.assertEqual(self.listen(seconds=28)[1]["used"], 60)
        self.assertIn("남은 시간보다 긴", self.listen(seconds=1)[1]["why"])

    def test_bad_input(self):
        for pcm in (b"", b"123"):
            with self.connect() as ws:
                ws.send(pcm)
                self.assertIn("읽지 못했어요", json.loads(ws.recv())["why"])
        self.path.write_text("깨짐", encoding="utf-8")
        self.start()
        self.assertIn("시작하지 않았어요", self.listen()[1]["why"])
        self.assertTrue(self.site.used()["broken"])
        self.assertEqual(self.streams, [])

    def test_other_sites_are_refused(self):
        for origin in ("http://example.com", "http://localhost:1"):
            with self.assertRaises((InvalidStatus, ConnectionClosed)):
                with self.connect(origin) as ws:
                    ws.recv(timeout=2)

    def test_nothing_said_is_kept(self):
        with self.assertLogs("uvicorn", "INFO") as logs:
            self.listen(FakeStream([result(f"좋은 {ENDS}")]))
        self.assertNotIn(ENDS, str(logs.output))
        files = [p for p in Path(self.dir.name).iterdir() if p.suffix != ".lock"]
        self.assertEqual(files, [self.path])
        self.assertNotIn(ENDS, self.path.read_text(encoding="utf-8"))

    def test_opt_out(self):
        def answer(value):
            policy = json.dumps({"services": {"default": {"opt_out_policy": value}}})
            return lambda *a, **k: types.SimpleNamespace(stdout=json.dumps({"EffectivePolicy": {"PolicyContent": policy}}))
        server.check_opt_out("x", answer("optOut"))
        for run in (answer("optIn"), lambda *a, **k: types.SimpleNamespace(stdout=""), lambda *a, **k: subprocess.run("없는-프로그램")):
            with self.assertRaises(server.Problem):
                server.check_opt_out("x", run)


@unittest.skipUnless(os.environ.get("TEAM_REPO") and os.environ.get("TEAM_SHA"), "TEAM_REPO와 TEAM_SHA가 없다")
class TeamTest(unittest.TestCase):
    """팀 백엔드의 시험이 바라는 답과 사이트의 답이 모두 같다. 틀려도 문장은 보여 주지 않고 자리만 알린다."""

    @classmethod
    def setUpClass(cls):
        cls.repo, cls.sha = os.environ["TEAM_REPO"], os.environ["TEAM_SHA"]
        cls.match = team.Matcher(cls.repo, cls.sha)
        cls.addClassCleanup(cls.match.close)

    def said(self, file, method):
        """시험 메서드 바로 앞의 @ValueSource에 적힌 문장들."""
        java = team.show(self.repo, self.sha, f"backend/src/test/java/com/tcomuse/{file}.java").decode()
        block = java[:java.index(f"void {method}(")].rsplit("@ValueSource", 1)[1]
        return [json.loads(s) for s in re.findall(r'"(?:[^"\\]|\\.)*"', block)]

    def words(self, name):
        yml = team.show(self.repo, self.sha, f"backend/src/main/resources/{name}/profanity.yml").decode()
        return re.findall(r"^ +- (\S+)", yml.split("allowed:")[0], re.M)

    def check(self, *lines):
        """이어서 온 줄 가운데 마지막 줄의 종류."""
        site = team.Checker(self.match)
        return [site(line)[0] for line in lines][-1]

    def compare(self, name, cases):
        wrong = [i for i, (lines, want) in enumerate(cases) if (self.check(*lines) == "end") != want]
        print(f"\n{name}: {len(cases)}개, 다른 것 {len(wrong)}개")
        self.assertTrue(cases)
        self.assertEqual(wrong, [])

    def test_speech(self):
        cases = []
        for text in self.said("speech/SpeechProfanityTest", "ignoresOrdinaryWords"):
            cases.append(([text], False))
            for m in re.finditer(" ", text):
                a, b = text[:m.start()], text[m.end():]
                cases += [([a], False), ([b], False), ([a, b], False)]
        self.compare("멀쩡한 문장과 두 줄로 나눈 것", cases)
        self.compare("채팅에서만 막는 문장", [([s], False) for s in self.said("speech/SpeechProfanityTest", "ignoresWordsBlockedOnlyInChat")])
        words, cases, split = self.words("speech"), [], []
        for word in words:
            cases += [([s], True) for s in (word, word + ".", f"진짜 {word}이네", "아" + word, "야" + word, "이" + word)]
            letters = " ".join(word)
            cases += [([f"이거 진짜 {letters}"], False), ([letters], False)]
            for sigh in ("아 ", "야 ", "아, "):
                text = f"이거 {sigh}{letters} 다음 상품이에요"
                cases.append(([text], True))
                start, end = text.index(sigh) + len(sigh) - 1, text.index(" 다음")
                split += [([text[:i], text[i + 1:]], True) for i in range(start, end) if text[i] == " "]
        self.compare("목록의 말", cases)
        self.compare("목록의 말을 두 줄로 나눈 것", split)

    def test_end(self):
        """ProfanityEndTest의 문장. 욕설 대신 지어낸 말이 든 시험용 목록으로 견준다."""
        real, fake = team.LISTS + "speech/profanity.yml", "backend/src/test/resources/speech/fake-profanity.yml"
        with mock.patch.object(team, "SOURCES", {fake if k == real else k: v for k, v in team.SOURCES.items()}):
            match = team.Matcher(self.repo, self.sha)
        self.addCleanup(match.close)
        java = team.show(self.repo, self.sha, "backend/src/test/java/com/tcomuse/broadcast/ProfanityEndTest.java").decode()
        said = re.search(r'SAID = "(.*?)"', java)[1]
        ends = [said, *self.said("broadcast/ProfanityEndTest", "ends")[:-1]]  # 맨 끝은 시험의 이름이다
        others = re.findall(r'"(.*?)"', java.split("void otherWordsDoNotEnd")[1].split("List.of(")[1].split("))")[0])
        # 아래 줄들은 endsAcrossLines와 joinsOnlyPreviousLine의 것이다. 연결이 바뀌는 것은 이 사이트에 없다
        cases = [([s], True) for s in ends] + [(others[:n + 1], False) for n in range(len(others))]
        cases += [(["이거 뭐야. 아 뿡", "빵 다음 상품이에요"], True), (["이거 뭐야. 아 뿡", "다음 상품이에요", "빵 드세요"], False)]
        with mock.patch.object(self, "match", match, create=True):
            self.compare("ProfanityEndTest", cases)
        self.assertEqual((len(ends), len(others)), (6, 7))

    def test_chat(self):
        cases = [(s, True) for s in self.said("chat/ProfanityFilterTest", "blocks")]
        cases += [(s, False) for s in self.said("chat/ProfanityFilterTest", "allows")]
        wrong = [i for i, (text, want) in enumerate(cases) if bool(self.match("", text)[1]) != want]
        print(f"\n채팅 문장: {len(cases)}개, 다른 것 {len(wrong)}개")
        self.assertEqual(wrong, [])
        for text, blocked in cases:
            if blocked:
                self.assertTrue(self.match("", self.match("", text)[1])[1], "보여 주는 토막도 걸려야 한다")
        only = [self.check(s) for s in self.said("speech/SpeechProfanityTest", "ignoresWordsBlockedOnlyInChat")]
        self.assertEqual(set(only), {"warn"})

    def test_previous_line(self):
        """바로 앞줄만, 20초 안에서만 잇고, 끝난 뒤에는 잇지 않는다(SpeechService)."""
        word = self.words("speech")[0]
        first, rest = f"이거 아 {word[0]}", " ".join(word[1:])
        self.assertEqual(self.check(first, rest), "end")
        self.assertNotEqual(self.check(first, "다음", rest), "end")
        self.assertNotEqual(self.check(f"{word} 아 {word[0]}", rest), "end")
        now = [0.0]
        for wait, kind in ((19, "end"), (21, "")):
            site = team.Checker(self.match, lambda: now[0])
            site(first)
            now[0] += wait
            self.assertEqual(site(rest)[0] == "end", kind == "end")

    def test_team_lines(self):
        """팀의 줄 나누기로 끝까지 듣는다. 받아쓰기는 팀의 가짜(3초마다 한 마디)다."""
        code = team.transcribe(self.repo, self.sha)

        async def run():
            got = []

            async def tell(**event):
                got.append(event)
            with tempfile.TemporaryDirectory() as d:
                site = server.Site(code, self.match, code.MockStream.open, server.make_usage(Path(d) / "u.json", 1), pace=0)
                state = await site.run(SECOND * 10, asyncio.Event(), tell)
            return state[0], [(e["at"], e["kind"]) for e in got if e["type"] == "line"]
        self.assertEqual(asyncio.run(run()), ("done", [(0, ""), (3, ""), (6, "")]))


if __name__ == "__main__":
    unittest.main()
