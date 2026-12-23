"""Transcribe 음성 인식과 금액 표시(LC-35, LC-36). 모의 Transcribe만 쓰고 AWS를 부르지 않는다."""
import contextlib
import datetime as dt
import io
import json
import os
import select
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from lc import aws, context, display, export, live
from app import transcribe as tr, usage
from lc.bench import SyncExecutor
from lc.runner import load
from test_live import feed_all, tone_pcm

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import voice_review  # noqa: E402

RATE = 0.0001667


def silence(sec):
    return b"\0\0" * int(sec * live.SR)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.ledger = self.dir / "usage.json"

    def tearDown(self):
        self.tmp.cleanup()

    def usage(self, limit=1.0):
        return aws.Usage(self.ledger, RATE, limit)

    def session(self, svc, use=None):
        self.eng = aws.Engine(svc, use or self.usage())
        return live.Session(self.eng, context.MockContextClient(), self.dir / "out", self.dir / "priv", ctx_out=io.StringIO())

    def feed(self, s, sec, chunk=0.5, start=0.0):
        """조각마다 작업 스레드가 보낼 때까지 기다린다: 실제 시간으로 재생한 것과 같다."""
        for i in range(round(sec / chunk)):
            s.feed(silence(chunk), start + (i + 1) * chunk)
            self.wait(lambda: self.eng.pos > s.received - 1e-6 and not self.eng.q)

    @staticmethod
    def notes(s):
        """화면에 간 음성 인식 안내. 멈춤은 [제목, 이유, 할 일], 나머지는 글이다."""
        return [e.get("lines") or e["text"] for e in s.events if e["type"] in ("stt", "stt_stop")]

    def app(self, **kw):
        """서버를 처음 켠 것과 같은 App: Whisper 엔진 없이 Transcribe만."""
        return live.App(None, context.MockContextClient(), SyncExecutor, self.dir / "out", self.dir / "priv", ctx_out=io.StringIO(),
                        **{"transcribe_service": aws.MockService(), "aws_usage": self.usage(), **kw})

    def serve(self, app):
        httpd = live.serve(app, 0)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        return f"http://127.0.0.1:{httpd.server_address[1]}"

    def wait(self, cond):
        t0 = time.monotonic()
        while not cond():
            self.assertLess(time.monotonic() - t0, 5)
            time.sleep(0.01)


class Whisper(Base):  # T-1
    def test_whisper_makes_no_aws_connection_and_same_lines(self):
        pcm = tone_pcm([(1, False), (2, True), (1, False), (2, True), (1, False)])
        texts = []
        for with_aws in (False, True):
            svc = aws.MockService()
            app = live.App(live.MockLiveEngine(), context.MockContextClient(), SyncExecutor, self.dir / "out", self.dir / "priv", ctx_out=io.StringIO(),
                           transcribe_service=svc if with_aws else None, aws_usage=self.usage() if with_aws else None)
            s = app.start()
            feed_all(s, pcm)
            summary = app._close(s)
            texts.append([x["text"].split(" ", 1)[1] for x in s.lines])
            self.assertEqual((svc.connects, svc.sent), (0, 0.0))
            self.assertEqual((summary["stt"]["engine"], summary["stt"]["sent_s"], summary["stt"]["usd"]), ("Whisper", 0.0, 0.0))
        self.assertEqual(texts[0], texts[1])
        self.assertTrue(texts[0])
        self.assertFalse(self.ledger.exists())


class LineRules(Base):  # T-2
    def words(self, lines):
        return [w.rstrip(".") for _, _, x in lines for w in x.split()]

    def test_nonstop_speech_completes_lines_every_three_seconds(self):
        s = self.session(aws.MockService(final_s=None))
        self.feed(s, 20, 0.1)
        s.finish()
        self.assertEqual([x["text"] for x in s.lines][0].split()[0], "모의1")
        got = [w for x in s.lines for w in x["text"].split()]
        self.assertEqual(got, [f"모의{i}" for i in range(1, 51)])  # 빠지거나 두 번 나온 단어가 없다
        early = [x for x in s.lines if x["confirmed_at"] < 20]
        self.assertGreaterEqual(len(early), 5)
        for x in early:
            self.assertLessEqual(x["confirmed_at"] - x["start"], 3.0 + 0.1 + 1e-6)  # 줄이 시작되고 3초(조각 0.1초 안)에 완성
            self.assertLessEqual(x["end"] - x["start"], 3.0)
        for a, b in zip(s.lines, s.lines[1:]):
            self.assertLessEqual(a["end"], b["start"])

    def test_sentence_end_and_aws_final(self):
        s = self.session(aws.MockService(punct_every=4))
        self.feed(s, 8, 0.1)
        s.finish()
        ends = [x for x in s.lines if x["text"].endswith(".")]
        self.assertGreaterEqual(len(ends), 4)
        self.assertTrue(all(x["confirmed_at"] - x["end"] <= 1.5 + 0.1 + 1e-6 for x in ends))  # 문장 끝이 안정되자마자, 3초를 기다리지 않는다
        self.assertTrue(all(x["confirmed_at"] - x["start"] <= 3.1 + 1e-6 for x in ends))
        s = self.session(aws.MockService(final_s=1.0, stable_s=99))
        self.feed(s, 4, 0.1)
        s.finish()
        self.assertEqual(len(s.lines), 4)
        self.assertEqual(self.words([(0, 0, x["text"]) for x in s.lines]), [f"모의{i}" for i in range(1, 11)])

    def test_completed_words_are_never_changed_only_counted(self):
        lines = aws.Lines()
        item = lambda t, c, stable=True: {"StartTime": t, "EndTime": t + 0.3, "Content": c, "Type": "pronunciation", "Stable": stable}
        lines.update({"ResultId": "a", "IsPartial": True, "Alternatives": [{"Items": [item(0, "가"), item(0.4, "나."), item(0.8, "다", False)]}]}, 10.0)
        self.assertEqual(lines.take(), [(10.0, 10.7, "가 나.")])
        self.assertEqual(lines.partial(), "다")
        lines.update({"ResultId": "a", "IsPartial": False, "Alternatives": [{"Items": [item(0, "카"), item(0.4, "나."), item(0.8, "라")]}]}, 10.0)
        self.assertEqual(lines.take(), [(10.8, 11.1, "라")])
        self.assertEqual(len(lines.revised), 1)
        self.assertEqual(lines.partial(), "")


class JoinedRules(Base):  # T-1, T-10: 두 줄에 걸친 규칙 표현(LC-17). 두 음성 인식 방식이 같은 길을 지난다
    def run_lines(self, lines, engine=None):
        """[(시작, 끝, 글)]을 완성된 줄로 넣는다. 반환: (세션, [(줄, 기준, 걸린 단어, 이어진 표현)])."""
        eng = engine or aws.Engine(aws.MockService(), self.usage())
        s = live.Session(eng, context.MockContextClient(), self.dir / "out", self.dir / "priv", ctx_out=io.StringIO(),
                         criteria=load("criteria.json")["criteria"], judge_client=self.judge)
        s.warner.on = True
        for a, b, x in lines:
            s._add_lines([(a, b, x)], b)
        self.addCleanup(s.finish)
        return s, [(w["line_id"], w["criteria"], w["words"], w.get("joined", [])) for w in s.warner.warns if w["kind"] == live.RULE]

    def setUp(self):
        super().setUp()
        self.asked = asked = []

        class Judge(live.MockLiveJudge):
            def complete(self, prompt, utterance):
                asked.append(utterance["text"])
                return super().complete(prompt, utterance)
        self.judge = Judge(load("criteria.json")["criteria"])

    def tearDown(self):
        self.doCleanups()  # 세션이 연 파일을 닫은 뒤 폴더를 지운다
        super().tearDown()

    SPLIT = [(0.0, 2.0, "이 크림은 자외선"), (2.2, 4.0, "차단 기능이 있어요"), (4.0, 5.0, "감사합니다")]

    def test_split_expression_warns_once_on_the_later_line_for_both_engines(self):
        for engine in (live.MockLiveEngine(), None):
            s, warns = self.run_lines(self.SPLIT, engine)
            self.assertEqual(warns, [(2, ["C03"], ["자외선 차단"], ["자외선 차단"])])
            ev = [e for e in s.events if e["type"] == "warn" and e["kind"] == live.RULE]
            self.assertEqual(len(ev), 1)
            self.assertIn("앞줄과 이어진 표현: 자외선 차단", ev[0]["card"]["rule"])
            self.assertNotIn("걸린 단어", ev[0]["card"]["rule"])
            self.assertEqual(s.warner.warns[ev[0]["wid"] - 1]["line_end"], 4.0)  # 지연은 이번 줄의 말 끝부터
            table = export.rows(s.lines, s.warner.warns, [], s.warner.names, lambda t: t, dict.fromkeys(("stt", "judge", "context"), ""), "없음")
            self.assertEqual([r[6] for r in table], ["", "자외선 차단", ""])  # 추출 파일에도 이번 줄에 남는다
            s.end()
            self.assertEqual(s.finish()["warnings"]["rule"]["count"], 1)

    def test_expression_inside_one_line_is_not_repeated(self):
        _, warns = self.run_lines([(0, 2, "자외선 차단"), (2, 4, "제품이에요"), (4, 6, "자외선 차단"), (6, 8, "자외선 차단")])
        self.assertEqual(warns, [(i, ["C03"], ["자외선 차단"], []) for i in (1, 3, 4)])

    def test_both_lines_warn_by_themselves_and_join_into_one_warning(self):
        s, warns = self.run_lines([(0, 2, "치료 말고 자외선"), (2, 4, "차단 레이저")])
        self.assertEqual(warns, [(1, ["C01"], ["치료"], []), (2, ["C03", "C04"], ["레이저", "자외선 차단"], ["자외선 차단"])])
        view = [e["card"]["rule"] for e in s.events if e["type"] == "warn" and e["kind"] == live.RULE][-1]
        self.assertIn("걸린 단어: 레이저, 치료 · 앞줄과 이어진 표현: 자외선 차단", view)

    def test_gap_boundary_is_one_second(self):
        for gap, n in ((-0.5, 1), (0.0, 1), (1.0, 1), (1.01, 0)):
            _, warns = self.run_lines([(0, 2, "자외선"), (2 + gap, 5, "차단")])
            self.assertEqual(len(warns), n, gap)

    def test_other_playback_and_three_lines_are_not_joined(self):
        app = live.App(live.MockLiveEngine(), context.MockContextClient(), SyncExecutor, self.dir / "out", self.dir / "priv", ctx_out=io.StringIO(),
                       criteria=load("criteria.json")["criteria"])
        app.start()._add_lines([(0.0, 0.5, "자외선")], 0.5)
        s = app.start()
        s._add_lines([(0.6, 1.0, "차단")], 1.0)
        app._close(s)
        self.assertEqual([w for w in s.warner.warns if w["kind"] == live.RULE], [])
        self.assertEqual(self.run_lines([(0, 1, "자외"), (1, 2, "선"), (2, 3, "차단")])[1], [])

    def test_only_joined_warnings_are_new(self):  # T-1
        lines = [*self.SPLIT, (5, 6, "질병 치료"), (6, 7, "부작용이"), (7, 8, "전혀 없는 레이저")]
        s, after = self.run_lines(lines)
        s.end()
        asked, self.asked[:] = list(self.asked), []
        with mock.patch.object(live.judge, "joined_hits", lambda *a: []):  # 버전 12의 규칙 검사
            old, before = self.run_lines(lines)
            old.end()
        self.assertEqual(" ".join(asked), " ".join(x for _, _, x in lines))  # AI에는 줄의 글을 빠짐없이 한 번씩 묻는다
        self.assertEqual(" ".join(self.asked), " ".join(asked))
        self.assertEqual(s.lines, old.lines)
        own = [(i, [w for w in words if w not in j]) for i, _, words, j in after]
        self.assertEqual([x for x in own if x[1]], [(i, words) for i, _, words, _ in before])
        self.assertEqual([(i, j) for i, _, _, j in after if j], [(2, ["자외선 차단"]), (6, ["부작용이 전혀"])])


class Pause(Base):  # T-3
    def test_pause_sends_nothing_and_time_continues(self):
        svc, use = aws.MockService(), self.usage()
        s = self.session(svc, use)
        self.feed(s, 2)
        s.pause()
        self.wait(lambda: self.eng.conn is None and not self.eng.q)
        sent, today = svc.sent, use.today_s()
        time.sleep(0.3)  # 멈춘 동안
        self.assertEqual((svc.sent, use.today_s()), (sent, today))
        self.assertAlmostEqual(sent, 2.0)
        self.feed(s, 2, start=2.0)  # 다시 재생: 받은 음성 길이로 시각을 이어 센다
        s.end()
        self.assertEqual(svc.connects, 2)
        self.assertAlmostEqual(self.eng.sent_s, 4.0)
        self.assertAlmostEqual(use.today_s(), 4.0)
        starts = [x["start"] for x in s.lines]
        self.assertEqual(starts, sorted(starts))
        self.assertTrue(any(x["start"] >= 2.0 for x in s.lines))
        self.assertEqual(s.finish()["stt"]["sent_s"], 4.0)


class Errors(Base):  # T-4
    def run_with(self, svc, use=None, sec=3.0):
        s = self.session(svc, use)
        self.feed(s, sec)
        s.finish()
        return s, self.notes(s)

    def test_four_errors_have_different_messages(self):
        seen = {}
        for kind in (tr.LOGIN, tr.DENIED):
            s, notes = self.run_with(aws.MockService(fail=[kind]))
            self.assertEqual(notes, [aws.guide(kind)])
            self.assertEqual(self.eng.stats()["error"], kind)
            self.assertEqual(self.eng.stats()["gaps"], [[0.0, 3.0]])
            seen[kind] = notes[0]
        svc = aws.MockService(fail=[tr.NETWORK, tr.NETWORK])
        s, notes = self.run_with(svc)
        self.assertEqual(svc.connects, 2)  # 한 번만 다시 연결한다
        seen[tr.NETWORK] = notes[-1]
        s, notes = self.run_with(aws.MockService(), aws.Usage(self.dir / "u2.json", RATE, RATE * 1.0))
        self.assertAlmostEqual(self.eng.sent_s, 1.0)  # 1초 보낸 뒤 한도
        self.assertEqual(self.eng.stats()["gaps"], [[1.0, 3.0]])
        seen[usage.LIMIT] = notes[-1]
        self.assertEqual([len({m[i] for m in seen.values()}) for i in range(3)], [1, 4, 4])  # 제목은 같고 이유와 할 일은 모두 다르다
        self.assertNotIn("Whisper", str(aws.MESSAGES))

    def test_drop_reconnects_once_then_stops(self):
        svc = aws.MockService(drops=[(1.0, tr.NETWORK)])
        s, notes = self.run_with(svc, sec=4.0)
        self.assertEqual((svc.connects, self.eng.reconnects, self.eng.error), (2, 1, ""))
        self.assertEqual(notes, ["AWS와의 연결이 끊겨 한 번 다시 연결합니다"])
        svc = aws.MockService(drops=[(1.0, tr.NETWORK), (1.0, tr.NETWORK)])
        s, notes = self.run_with(svc, sec=4.0)
        self.assertEqual((svc.connects, self.eng.error), (2, tr.NETWORK))
        self.assertEqual(notes[-1], aws.guide(tr.NETWORK))
        gaps = self.eng.stats()["gaps"]
        self.assertTrue(gaps and gaps[-1][1] == 4.0)
        self.assertIn("자막이 빠진 구간", display.stt_text(self.eng.stats()))
        self.assertTrue(any("자막이 빠진 구간" in x for x in display.summary_view(s.finish())))

    def test_expired_login_drop_does_not_reconnect(self):
        svc = aws.MockService(drops=[(1.0, tr.LOGIN)])
        self.run_with(svc)
        self.assertEqual((svc.connects, self.eng.error), (1, tr.LOGIN))


    def test_limit_closes_connection_and_late_close_changes_nothing(self):  # R1-2
        svc = aws.MockService()
        s = self.session(svc, aws.Usage(self.ledger, RATE, RATE * 2.0))
        self.feed(s, 2)
        conn = self.eng.conn
        self.feed(s, 1, start=2.0)
        self.assertIsNone(self.eng.conn)
        self.assertFalse(conn.alive)
        before = self.eng.stats()
        conn.on_close(tr.NETWORK)  # AWS가 뒤늦게 연결을 닫았다고 알려 온다
        self.feed(s, 1, start=3.0)
        s.finish()
        self.assertEqual(self.notes(s), [aws.guide(usage.LIMIT)])
        self.assertEqual((before["error"], self.eng.error, svc.connects, self.eng.reconnects), (usage.LIMIT, usage.LIMIT, 1, 0))
        self.assertEqual(self.eng.stats()["gaps"], [[2.0, 4.0]])
        self.assertEqual([w for x in s.lines for w in x["text"].split()], [f"모의{i}" for i in range(1, 6)])  # 보낸 2초의 자막은 다 받는다

    def test_drop_in_the_middle_of_a_chunk(self):  # R1-3
        svc, use = aws.MockService(drops=[(1.2, tr.NETWORK)]), self.usage()
        s, notes = self.run_with(svc, use, sec=4.0)
        self.assertEqual((svc.connects, self.eng.reconnects, self.eng.error), (2, 1, ""))
        self.assertEqual(notes, ["AWS와의 연결이 끊겨 한 번 다시 연결합니다"])
        self.assertAlmostEqual(svc.sent, 4.0)  # 끊긴 조각의 나머지를 이어 보낸다: 빠지거나 두 번 보낸 소리가 없다
        self.assertAlmostEqual(self.eng.sent_s, 4.0)
        self.assertAlmostEqual(use.today_s(), 4.0)
        self.assertTrue(any(x["start"] >= 1.2 for x in s.lines))
        svc, use = aws.MockService(drops=[(1.2, tr.NETWORK), (1.0, tr.NETWORK)]), aws.Usage(self.dir / "u3.json", RATE, 1.0)
        s, notes = self.run_with(svc, use, sec=4.0)
        self.assertEqual((svc.connects, self.eng.error), (2, tr.NETWORK))
        self.assertEqual(notes[-1], aws.guide(tr.NETWORK))
        self.assertAlmostEqual(svc.sent, 2.2)
        self.assertAlmostEqual(use.today_s(), 2.2)
        svc = aws.MockService(drops=[(1.2, tr.LOGIN)])  # 끊긴 이유가 로그인 만료면 다시 연결하지 않는다
        self.run_with(svc)
        self.assertEqual((svc.connects, self.eng.error), (1, tr.LOGIN))

    def test_real_connection_reports_seconds_sent_before_the_drop(self):  # R1-3
        class Ws:
            n, dead = 0, False

            def send(self, data):
                self.n += 1
                if self.n == 4:
                    raise ConnectionResetError
        conn = tr.Connection.__new__(tr.Connection)
        conn.ws = Ws()
        with self.assertRaises(tr.AwsError) as e:
            conn.send(silence(0.5))
        self.assertEqual((e.exception.kind, round(e.exception.sent_s, 3)), (tr.NETWORK, 0.3))

    def test_drop_between_check_and_send_keeps_the_gap(self):
        for kind, reconnects in ((tr.NETWORK, 1), (tr.STALLED, 0)):
            eng, n = aws.Engine(aws.MockService(), self.usage()), []

            def blocked(sec=0.0):
                n.append(1)
                if len(n) == 5:  # 끊김을 확인한 뒤, 연결을 꺼내기 전
                    eng._closed(eng.conn, kind)
                return ""
            with mock.patch.object(eng.usage, "blocked", blocked):
                for _ in range(8):
                    eng.append(silence(0.5))
                    eng.pump(eng.pos)
                eng.finish()
            stats = eng.stats()
            self.assertEqual((stats["reconnects"], stats["gaps"][0][0]), (reconnects, 2.0), kind)

    def test_no_reply_to_handshake_is_network_error(self):  # R1-4 ㉢
        srv = socket.create_server(("127.0.0.1", 0))

        def serve():
            for _ in range(2):
                c = voice_review.local_tls(True).wrap_socket(srv.accept()[0], server_side=True)
                c.recv(4096)
                c.close()
        threading.Thread(target=serve, daemon=True).start()
        svc = aws.Service("p", lambda _: {"AccessKeyId": "a", "SecretAccessKey": "b"})
        try:
            with mock.patch.object(tr, "presign", lambda *a: (f"127.0.0.1:{srv.getsockname()[1]}", "/")), \
                    mock.patch.object(tr.ssl, "create_default_context", lambda: voice_review.local_tls(False)):
                s, notes = self.run_with(svc, sec=1.0)
        finally:
            srv.close()
        self.assertEqual((self.eng.error, self.eng.reconnects, self.eng.sent_s), (tr.NETWORK, 1, 0.0))
        self.assertEqual(notes, [aws.guide(tr.NETWORK)])

    def test_gap_before_the_first_line(self):  # R1-5
        s, _ = self.run_with(aws.MockService(word_s=9, drops=[(1.0, tr.NETWORK)]), sec=3.0)
        self.assertEqual(self.eng.stats()["gaps"], [[0.0, 1.0]])
        svc = aws.MockService(word_s=0.4)  # 다시 연결한 뒤에는 앞 연결의 마지막 줄이 아니라 새 연결의 시작부터
        s = self.session(svc)
        self.feed(s, 1)
        s.pause()
        self.wait(lambda: self.eng.conn is None)
        svc.word_s, svc.drops = 9, [(1.0, tr.NETWORK)]
        self.feed(s, 2, start=1.0)
        s.finish()
        self.assertEqual(self.eng.stats()["gaps"], [[1.0, 2.0]])


class Shared(Base):  # R1-1, R1-4: 두 프로그램이 같은 금액 파일을 쓴다
    def test_two_ledgers_add_up_and_see_each_other(self):
        a, b = self.usage(), self.usage()
        for _ in range(40):
            a.add(0.5)
        for _ in range(400):
            b.add(0.5)
        for _ in range(20):
            a.add(0.5)
        a.flush()
        b.flush()
        self.assertAlmostEqual(self.usage().today_s(), 230.0)
        self.assertAlmostEqual(a.view()["today_usd"], 230 * RATE)
        self.assertAlmostEqual(b.view()["today_usd"], 230 * RATE)

    def test_two_ledgers_stop_at_one_limit(self):
        a, b = (aws.Usage(self.ledger, RATE, RATE * 100) for _ in range(2))
        sent = 0.0
        for _ in range(400):
            for u in (a, b):
                if not u.blocked(0.5):
                    u.add(0.5)
                    sent += 0.5
        self.assertGreaterEqual(sent, 100.0)
        self.assertLessEqual(sent, 105.0)
        self.assertEqual((a.blocked(0.5), b.blocked(0.5)), (usage.LIMIT, usage.LIMIT))

    def test_two_processes_saving_at_once_lose_nothing(self):
        code = ("import sys; import lc; from app.usage import Usage\n"
                "u = Usage(sys.argv[1], 0.0001, 1000.0)\n"
                "for _ in range(60): u.add(4.0)\n"
                "u.flush(); sys.exit(u.unsaved > 0)")
        ps = [subprocess.Popen([sys.executable, "-c", code, str(self.ledger)], cwd=Path(__file__).parents[1]) for _ in range(3)]
        self.assertEqual([p.wait(60) for p in ps], [0, 0, 0])
        self.assertAlmostEqual(self.usage().today_s(), 720.0)

    def test_file_broken_while_running_blocks_and_is_kept(self):
        s = self.session(aws.MockService())
        self.feed(s, 1)
        self.ledger.write_text("{깨진", encoding="utf-8")
        self.feed(s, 1, start=1.0)
        s.finish()
        self.assertEqual(self.eng.error, usage.BROKEN)
        self.assertIsNone(self.eng.conn)
        self.assertEqual(self.ledger.read_text(encoding="utf-8"), "{깨진")

    def test_short_file_lock_is_retried(self):  # R1-4 ㉠
        svc = aws.MockService()
        s = self.session(svc)
        with mock.patch.object(usage.os, "replace", side_effect=PermissionError):
            self.feed(s, 4.5)
            self.assertFalse(self.ledger.exists())
        self.feed(s, 4, start=4.5)
        s.finish()
        self.assertEqual((self.eng.error, svc.connects), ("", 1))
        self.assertAlmostEqual(self.usage().today_s(), 8.5)
        self.assertGreaterEqual(s.lines[-1]["end"], 8.0)

    def test_unwritable_folder_stops_within_five_seconds(self):  # R1-4 ㉡
        svc, use = aws.MockService(), aws.Usage(self.dir / "막힘" / "u.json", RATE, 1.0)
        (self.dir / "막힘").write_text("", encoding="utf-8")  # 켠 뒤에 폴더 자리에 파일이 생겨 쓸 수 없다
        s = self.session(svc, use)
        self.feed(s, 8)
        self.assertTrue(s._worker.is_alive())
        s.finish()
        self.assertEqual(self.eng.error, usage.UNSAVED)
        self.assertLessEqual(svc.sent, 5.0 + 1e-6)
        self.assertEqual(self.notes(s), [aws.guide(usage.UNSAVED)])
        self.assertEqual(use.blocked(), usage.UNSAVED)  # 다시 시작하는 것도 막는다


class Money(Base):  # T-5, T-6
    def test_cost_is_sent_seconds_times_rate_and_survives_restart(self):
        s = self.session(aws.MockService())
        self.feed(s, 10)
        summary = s.finish()
        self.assertAlmostEqual(summary["stt"]["usd"], round(10 * RATE, 4))
        v = aws.Usage(self.ledger, RATE, 1.0).view(10.0)  # 서버를 다시 켠 것과 같다
        self.assertAlmostEqual(v["today_usd"], 10 * RATE)
        self.assertAlmostEqual(v["playback_usd"], 10 * RATE)
        self.assertEqual(v["text"], "AWS 사용 금액(추정) · 이번 재생 $0.00 · 오늘 $0.00 / 한도 $1.00 · 누적 $0.00 (음성 0분)")
        saved = json.loads(self.ledger.read_text(encoding="utf-8"))["days"]
        self.assertEqual(list(saved.values()), [{"seconds": 10.0, "usd": round(10 * RATE, 4)}])  # 날짜, 초, 금액만

    def test_at_most_five_seconds_are_lost(self):
        u = self.usage()
        for _ in range(37):
            u.add(0.5)
            self.assertLessEqual(u.unsaved, 5.0)
            on_disk = aws.Usage(self.ledger, RATE, 1.0).today_s()
            self.assertLessEqual(u.today_s() - on_disk, 5.0)

    def test_warn_and_stop_levels(self):
        u = aws.Usage(self.ledger, 0.01, 1.0)
        u.add(79)
        self.assertEqual(u.view()["level"], "ok")
        u.add(1)
        self.assertEqual(u.view()["level"], "warn")
        u.add(20)
        self.assertEqual((u.view()["level"], u.blocked()), ("stop", "하루 한도 도달"))
        self.assertIn("오늘 $1.00 / 한도 $1.00", u.view()["text"])

    def test_limit_blocks_transcribe_but_not_whisper(self):
        u = aws.Usage(self.ledger, RATE, RATE * 2)
        u.add(2)
        with self.assertRaises(live.SttBlocked) as e:
            self.app(aws_usage=u).start()
        self.assertEqual(e.exception.lines, aws.guide(usage.LIMIT, aws.CANNOT))
        app = live.App(live.MockLiveEngine(), context.MockContextClient(), SyncExecutor, self.dir / "out", self.dir / "priv", ctx_out=io.StringIO(), aws_usage=u)
        s = app.start()  # --stt whisper로 켰으면 계속 쓸 수 있다
        feed_all(s, tone_pcm([(1, False), (2, True), (1, False)]))
        self.assertTrue(app._close(s)["lines"])

    def test_broken_ledger_shows_unknown_and_blocks(self):
        self.ledger.write_text("{깨진", encoding="utf-8")
        u = self.usage()
        self.assertTrue(u.broken)
        self.assertIn("확인 불가", u.view()["text"])
        self.assertNotIn("$0.00", u.view()["text"])
        with self.assertRaisesRegex(live.SttBlocked, "읽지 못했습니다"):
            self.app(aws_usage=u).start()
        u.add(10)
        u.flush()
        self.assertEqual(self.ledger.read_text(encoding="utf-8"), "{깨진")  # 망가진 기록을 덮어쓰지 않는다

    def test_usage_is_served_without_playback(self):
        base = self.serve(self.app())
        d = json.loads(urllib.request.urlopen(base + "/api/usage").read())
        self.assertTrue(d["text"].startswith("AWS 사용 금액(추정)"))
        page = urllib.request.urlopen(base + "/").read().decode("utf-8")
        for k in ('id="usage"', "position: sticky", "/api/pause", "setInterval(usageNow, 1000)", "accN >= 8000"):
            self.assertIn(k, page)


class Default(Base):  # T5-5, T5-6: 처음 켠 화면은 Transcribe이고, 쓸 수 없으면 소리를 내기 전에 이유와 할 일을 알린다
    def run_main(self, *argv):
        """main()을 서버가 열리기 직전까지 실행한다. 반환: (App, 콘솔 글, Whisper를 불러온 횟수)."""
        made = []

        class Server:
            server_address = ("127.0.0.1", 1)
            serve_forever = server_close = staticmethod(lambda: None)
        whisper = mock.Mock(return_value=live.MockLiveEngine())
        with mock.patch.object(live, "serve", lambda app, port: made.append(app) or Server()), mock.patch.object(live.stt, "WhisperEngine", whisper), \
                mock.patch("sys.stdout", io.StringIO()) as out:
            live.main([*argv, "--aws-usage-file", str(self.ledger), "--out", str(self.dir / "out"), "--private-dir", str(self.dir / "priv")])
        return made[0], out.getvalue(), whisper.call_count

    def test_transcribe_is_default_and_whisper_is_not_loaded(self):
        for mode in ("real", "mock"):
            app, _, loaded = self.run_main("--mode", mode)
            self.assertEqual((loaded, app.engine, app.stt_view()["name"]), (0, None, "transcribe"))
            app, out, loaded = self.run_main("--mode", mode, "--stt", "whisper")
            self.assertEqual((loaded, app.stt_view()["name"], app.stt_block(), app.transcribe is None or mode == "mock"), (int(mode == "real"), "whisper", [], True))
            self.assertNotIn("확인 필요", out)
        page = live.PAGE.read_text(encoding="utf-8")
        self.assertNotRegex(page, "(?i)whisper")
        self.assertIn('$("wav").disabled = !has || working || playing;', page)  # R2-2

    def test_mock_mode_plays_without_aws_and_still_warns(self):
        with mock.patch.object(tr.subprocess, "run", side_effect=AssertionError("AWS CLI를 불렀다")):
            app, _, _ = self.run_main("--mode", "mock")
            s = app.start()
            for i in range(40):
                s.feed(silence(0.5), (i + 1) * 0.5)
            summary = app._close(s)
        self.assertEqual((summary["mode"], summary["stt"]["engine"]), ("모의", "Transcribe"))
        self.assertGreater(summary["warnings"]["rule"]["count"], 0)

    def test_server_without_login_says_why_and_how(self):
        app, out, _ = self.run_main("--mode", "real")
        want = aws.guide(aws.NO_PROFILE, aws.CANNOT)
        self.assertEqual(app.stt_block(), want)
        for x in want:
            self.assertIn(f"[확인 필요] {x}", out)
        self.assertIn("aws login --profile <프로필 이름>", want[2])
        base = self.serve(app)
        self.assertEqual(json.loads(urllib.request.urlopen(base + "/api/config").read())["stt"]["block"], want)
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(urllib.request.Request(base + "/api/start", b"{}"))
        with e.exception as r:
            self.assertEqual((r.code, json.loads(r.read())["stt_stop"]), (400, want))
        self.assertIsNone(app.session)

    def test_logging_in_again_works_without_restarting_the_server(self):
        svc = aws.MockService()
        app = self.app(transcribe_service=svc)
        svc.login_error = tr.LOGIN
        self.assertEqual(app.stt_block(), aws.guide(tr.LOGIN, aws.CANNOT))
        self.assertRaises(live.SttBlocked, app.start)
        self.assertEqual(svc.connects, 0)
        svc.login_error = ""
        app._close(app.start())

    def test_rejected_login_is_read_again(self):
        asked = []
        svc = aws.Service("p", lambda _: asked.append(1) or {"AccessKeyId": "a", "SecretAccessKey": "b"})
        closes = []
        with mock.patch.object(tr, "Connection", lambda creds, on_result, on_close: closes.append(on_close)):
            for why, reads in ((None, 1), (tr.NETWORK, 1), (tr.LOGIN, 1), (None, 2)):  # 로그인이 거절된 다음에만 다시 읽는다
                svc.connect(None, lambda why: None)
                self.assertEqual(len(asked), reads)
                closes[-1](why)
        with mock.patch.object(tr, "Connection", side_effect=tr.AwsError(tr.LOGIN)):
            self.assertRaises(tr.AwsError, svc.connect, None, None)
        self.assertIsNone(svc.creds)


class BarePunctuation(unittest.TestCase):  # T5-7: 마침표만 있는 줄
    @staticmethod
    def item(t, c, stable=True):
        return {"StartTime": t, "EndTime": t + 0.3, "Content": c, "Type": "punctuation" if c in ".?" else "pronunciation", "Stable": stable}

    def lines(self, late, cls=tr.Lines):
        """3초 규칙으로 앞말을 먼저 완성한 뒤 late가 온다."""
        x = cls()
        send = lambda items, final: x.update({"ResultId": "a", "IsPartial": not final, "Alternatives": [{"Items": items}]}, 0.0)
        send([self.item(0, "가")], False)
        x.tick(3.0)
        self.assertEqual([t for _, _, t in x.take()], ["가"])
        send([self.item(0, "가"), *late], True)
        return x, x.take()

    def test_late_punctuation_makes_no_line_and_no_word_is_lost(self):
        self.assertEqual(self.lines([self.item(0.3, ".")])[1], [])
        x, out = self.lines([self.item(0.3, "."), self.item(0.9, "나"), self.item(1.2, "?")])
        self.assertEqual(out, [(0.9, 1.5, "나?")])
        x.update({"ResultId": "a", "IsPartial": False, "Alternatives": [{"Items": [self.item(0, "가"), self.item(0.3, "?"), self.item(0.9, "나"), self.item(1.2, "?")]}]}, 0.0)
        self.assertEqual((x.take(), len(x.revised)), ([], 0))  # 내지 않은 마침표가 바뀐 것은 고친 줄로 세지 않는다
        x.update({"ResultId": "a", "IsPartial": False, "Alternatives": [{"Items": [self.item(0, "가"), self.item(0.3, "?"), self.item(0.9, "다"), self.item(1.2, "?")]}]}, 0.0)
        self.assertEqual(x.revised, {2})

    def test_measured_records_keep_the_old_rule(self):
        self.assertEqual([t for _, _, t in self.lines([self.item(0.3, ".")], type("Old", (tr.Lines,), {"bare_punct": True}))[1]], ["."])


class Stalled(Base):  # R1-1, R1-2: 연결이 오류 없이 멈춘다. 이 PC 안의 시험 서버로 실제 연결 코드를 그대로 지난다
    def setUp(self):
        super().setUp()
        for name, value in (("SILENT_S", 0.6), ("presign", tr.presign), ("ssl", tr.ssl)):
            p = mock.patch.object(tr, name, value)
            p.start()
            self.addCleanup(p.stop)

    def play(self, kind, sec, talk_s=2.0, piece=0.5):
        """합성 소리를 5배 빠르기로 넣는다. 반환: (App, 재생, 멈춤 안내가 나온 때의 소리 위치)."""
        voice_review.use_fake_aws(voice_review.fake_aws(kind, talk_s))
        app = self.app(transcribe_service=aws.Service("p", lambda _: {"AccessKeyId": "a", "SecretAccessKey": "b"}))
        s, at = app.start(), None
        for i in range(int(sec / piece)):
            s.feed(silence(piece), (i + 1) * piece)
            time.sleep(piece / 5)
            if at is None and any(e["type"] == "stt_stop" for e in s.events):
                at = (i + 1) * piece
        return app, s, at

    def test_no_answer_stops_saves_and_plays_again(self):
        for kind in ("aws-silent", "aws-stuck"):
            app, s, at = self.play(kind, 8)
            self.assertIsNotNone(at, kind)
            self.assertLess(at, 2 + (0.6 + 0.6) * 5, kind)
            t0 = time.monotonic()
            stats = app._close(s)["stt"]
            self.assertLess(time.monotonic() - t0, 3, kind)
            self.assertEqual(self.notes(s), [aws.guide(tr.STALLED)], kind)  # 다시 연결하지 않고 한 번만 알린다
            self.assertEqual((stats["error"], stats["reconnects"], stats["gaps"]), (tr.STALLED, 0, [[1.5, 8.0]]), kind)
            self.assertTrue(list((self.dir / "out").glob("live-summary-*.json")), kind)
            app._close(app.start())

    def test_silence_and_music_do_not_stop(self):  # 말이 없어도 AWS는 빈 결과로 답한다
        app, s, at = self.play("aws-quiet", 12)
        stats = app._close(s)["stt"]
        self.assertEqual((at, stats["error"], stats["gaps"], self.notes(s)), (None, "없음", [], []))

    def test_healthy_tls_connection_is_never_cut(self):  # R2-1: 보내기와 받기가 겹쳐도 끊기지 않는다
        port, end, cut = voice_review.fake_aws("aws-quiet", 0), time.monotonic() + 4, []
        voice_review.use_fake_aws(port)

        def one():
            why = []
            conn = tr.Connection({}, lambda r: None, why.append)
            try:
                while time.monotonic() < end and not why:
                    conn.send(silence(0.5))
                    time.sleep(0.05)
            except tr.AwsError as e:
                why.append(e.kind)
            cut.append(why[:1])
            conn.abort()
        threads = [threading.Thread(target=one) for _ in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(cut, [[]] * 20)  # 연결하지 못한 것도 실패로 센다

    def test_no_sound_to_send_is_not_a_stall(self):  # R2-2: 화면이 멈춰 소리를 못 보낸 것은 AWS가 답하지 않은 것이 아니다
        voice_review.use_fake_aws(voice_review.fake_aws("aws-quiet", 0))
        why = []
        conn = tr.Connection({}, lambda r: None, why.append)
        for _ in range(2):
            conn.send(silence(0.5))
            time.sleep(1.5)
        self.assertEqual(why, [])
        conn.abort()

    def test_no_answer_to_the_end_signal_is_a_gap(self):  # 멈춘 직후 파일이 끝나거나 ⏹를 누른 때
        for kind in ("aws-silent", "aws-stuck"):
            app, s, at = self.play(kind, 2.5)
            stats = app._close(s)["stt"]
            self.assertEqual((at, stats["gaps"]), (None, [[1.5, 2.5]]), kind)

    def test_cut_after_the_end_signal_is_a_gap(self):  # #42 R1-3: 정상 종료와 구분한다
        for kind, gaps in (("aws-cut", [[1.5, 2.5]]), ("aws-quiet", [])):
            app, s, at = self.play(kind, 2.5)
            stats = app._close(s)["stt"]
            self.assertEqual((at, stats["error"], stats["gaps"]), (None, "없음", gaps), kind)

    def test_late_gap_does_not_erase_a_later_one(self):
        eng = tr.Engine(aws.MockService(), mock.Mock())
        for s, e in ((10, 15), (8, 9), (15, 16), (9, 10)):
            eng._gap(s, e)
        self.assertEqual(eng.gaps, [[8, 16]])

    def test_blocked_send_gives_up(self):
        voice_review.use_fake_aws(voice_review.fake_aws("aws-stuck", 0))
        why, done = [], threading.Event()
        conn = tr.Connection({}, lambda r: None, lambda k: (why.append(k), done.set()))
        t0 = time.monotonic()
        with self.assertRaises(tr.AwsError):
            conn.send(b"\0" * 20_000_000)
        self.assertTrue(done.wait(3))
        self.assertLess(time.monotonic() - t0, 5)
        self.assertEqual(why, [tr.STALLED])

    def test_slow_connect_is_given_up_and_thrown_away(self):
        go, conn = threading.Event(), mock.Mock()
        svc = aws.MockService()
        svc.connect = lambda *a: go.wait(5) and conn
        with mock.patch.object(tr, "CONNECT_S", 0.1):
            s = self.session(svc)
            self.feed(s, 1)
            t0 = time.monotonic()
            s.finish()
        self.assertLess(time.monotonic() - t0, 2)
        self.assertEqual(self.notes(s), [aws.guide(tr.NETWORK)])
        go.set()
        self.wait(lambda: conn.abort.call_count == 2)


class Sockets(unittest.TestCase):  # P16: 끝난 연결은 서버를 켜 둔 채로도 바로 정리된다
    def test_finished_and_aborted_connections_release_the_socket(self):
        srv = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(srv.close)

        def serve(server_closes):
            c = voice_review.local_tls(True).wrap_socket(srv.accept()[0], server_side=True)
            c.recv(4096)
            c.sendall(b"HTTP/1.1 101 Switching Protocols\r\n\r\n")
            c.recv(4096)
            if server_closes:
                c.sendall(b"\x88\x00")
            try:
                while c.recv(4096):
                    pass
            except ConnectionResetError:  # 받을 것이 남은 채 닫으면 윈도우는 이렇게 알린다
                pass
            c.close()
        for server_closes, end in ((True, "finish"), (False, "abort")):
            t = threading.Thread(target=serve, args=(server_closes,), daemon=True)
            t.start()
            closed = threading.Event()
            with mock.patch.object(tr, "presign", lambda *a: (f"127.0.0.1:{srv.getsockname()[1]}", "/")), \
                    mock.patch.object(tr.ssl, "create_default_context", lambda: voice_review.local_tls(False)):
                conn = tr.Connection({}, None, lambda why: closed.set())
            getattr(conn, end)()
            self.assertTrue(closed.wait(5), end)
            OneAtATime.returned(self, conn.ws)
            t.join(5)
            self.assertFalse(t.is_alive(), end)


class Sent(unittest.TestCase):  # 보낸 초: 나간 소리는 그 직후에 끊겨도 보낸 것이다
    def test_sound_that_left_counts_even_if_the_connection_ends_right_after(self):
        for after in ("closed", "error"):
            ws = tr.WebSocket.__new__(tr.WebSocket)
            ws.lock, ws.out, ws.queued, ws.sent = threading.Condition(threading.Lock()), bytearray(b"mine"), 4, 0
            ws.pushing, ws.pumping, ws.closed, ws.sending = False, True, False, None

            def send(data):
                if ws.sent:
                    raise ConnectionResetError
                ws.closed = after == "closed"
                ws.out += b"other"  # 그 사이 다른 스레드가 더한 것
                return len(data)
            ws.sock = mock.Mock(**{"send.side_effect": send})
            ws._push(4)
            self.assertEqual(ws.sent, 4)
            ws.closed = True
            self.assertRaises(ConnectionError, ws._push, 9)  # 못 나간 것은 오류다


class OneAtATime(unittest.TestCase):  # LC-59: 한 연결의 TLS는 한 번에 한 스레드만 쓴다
    class Tls:
        """TLS인 척하는 계산기. 두 스레드가 동시에 들어오면 센다. 풀 것이 없으면 ssl처럼 더 달라고 한다."""

        def __init__(self, coming, going):
            self.coming, self.going, self.inside, self.overlaps, self.uses = coming, going, 0, 0, 0

        def use(self, step):
            self.inside += 1
            self.uses += 1
            self.overlaps += self.inside > 1
            try:
                time.sleep(0.0005)  # 겹칠 틈을 넓힌다
                return step()
            finally:
                self.inside -= 1

        def do_handshake(self):
            pass

        def write(self, data):
            return self.use(lambda: self.going.write(data[:1000]))  # 조금씩만 받는다

        def read(self, n):
            data = self.use(lambda: self.coming.read(n))
            if not data and not self.coming.eof:
                raise tr.SSLWantReadError
            return data

    class Lock:
        """누가 잡고 있는지 아는 잠금. on이 False면 잠그지 않는다."""

        def __init__(self, on=True):
            self.lock, self.on, self.owner = threading.Condition(threading.Lock()), on, None

        def __enter__(self):
            if self.on:
                self.lock.acquire()
                self.owner = threading.get_ident()

        def __exit__(self, *_):
            if self.on:
                self.owner = None
                self.lock.release()

        def wait(self, sec):
            self.owner = None
            self.lock.wait(sec) if self.on else time.sleep(0.001)
            self.owner = threading.get_ident() if self.on else None

        def notify_all(self):
            if self.on:
                self.lock.notify_all()

    class Sock:
        """소켓이나 받아 둔 줄(raw)을 감싸, 잠금을 잡은 채 기다린 수(held)와, 쓰는 스레드가 있는데 닫은 수(early)를 센다."""

        def __init__(self, sock, lock):
            self.sock, self.lock, self.held, self.busy, self.early = sock, lock, 0, 0, 0

        def use(self, step, arg):
            if self.lock.owner == threading.get_ident():
                self.held += 1
                raise OSError("잠금을 잡은 채 기다린다")  # 그대로 두면 시험이 멈춘다
            self.busy += 1
            try:
                return step(arg)
            finally:
                self.busy -= 1

        def send(self, data):
            return self.use(self.sock.send, data)

        def recv(self, n):
            return self.use(self.sock.recv, n)

        def get(self):
            return self.use(lambda _: self.sock.get(), None)

        def close(self):
            self.early += self.busy > 0
            self.sock.close()

        def __getattr__(self, name):
            return getattr(self.sock, name)

    def play(self, on=True, cut=False):
        """세 스레드가 보내고 하나가 받는 사이 상대는 보내고, 묻고(ping), 끝에 끊는다. cut이면 그 도중에 우리가 닫는다. 반환: (TLS, 소켓, 상대가 받은 메시지, 우리가 받은 메시지)."""
        srv, got, lock = socket.create_server(("127.0.0.1", 0)), [], self.Lock(on)
        self.addCleanup(srv.close)

        def peer():
            c, _ = srv.accept()
            with contextlib.suppress(OSError, IndexError), c, c.makefile("rb") as f:
                while f.readline().strip():
                    pass
                c.sendall(b"HTTP/1.1 101 Switching Protocols\r\n\r\n\x82\x02ab")  # 첫 메시지가 머리글에 붙어 온다
                while len(got) < 63 and len(h := f.read(2)) == 2:  # 보낸 60개와 ping의 답 3개
                    n = h[1] & 0x7F
                    n = int.from_bytes(f.read(2), "big") if n == 126 else n
                    mask, data = f.read(4), f.read(n)
                    got.append((h[0] & 15, bytes(b ^ mask[i % 4] for i, b in enumerate(data))))
                    c.sendall(b"\x89\x01p" if len(got) in (10, 20, 30) else b"\x82\x7e\x01\x00" + b"x" * 256)
        t = threading.Thread(target=peer, daemon=True)
        t.start()
        ctx = mock.Mock(**{"wrap_bio.side_effect": lambda coming, going, server_hostname: self.Tls(coming, going)})
        connect = socket.create_connection
        with mock.patch.object(tr.ssl, "create_default_context", lambda: ctx), \
                mock.patch.object(tr.socket, "create_connection", lambda *a: self.Sock(connect(*a), lock)):
            ws = tr.WebSocket(f"127.0.0.1:{srv.getsockname()[1]}", "/")
            ws.lock, ws.raw = lock, self.Sock(ws.raw, lock)
            read = []

            def reader():
                try:
                    while True:
                        read.append(ws.recv())
                except OSError:
                    ws.close()

            def writer(k):
                try:
                    for _ in range(20):
                        ws.send(bytes([k]) * 5000)
                except OSError:  # 빠진 메시지는 아래에서 센다
                    pass
            threads = [threading.Thread(target=writer, args=(k,), daemon=True) for k in range(3)]
            threads.append(threading.Thread(target=reader, daemon=True))
            for x in threads:
                x.start()
            if cut:
                threads[0].join(0.1)
                self.assertTrue(threads[0].is_alive() or not on)  # 보내는 도중이다
                ws.close()
            for x in (*threads, *([] if cut else [t])):
                x.join(20)
                self.assertFalse(x.is_alive())
        self.returned(ws)
        ws.sock.held += ws.raw.held
        return ws.tls, ws.sock, got, read

    def returned(self, ws):
        end = time.monotonic() + 5
        while ws.sock.fileno() != -1 and time.monotonic() < end:
            time.sleep(0.01)
        self.assertEqual(ws.sock.fileno(), -1)  # 운영체제가 소켓을 돌려받았다

    def check(self, tls, sock):
        self.assertEqual((tls.overlaps, sock.held), (0, 0))
        if os.name != "nt":  # 윈도우는 닫아야 막힌 스레드가 깨어난다
            self.assertEqual(sock.early, 0)

    def test_reads_and_writes_never_overlap_and_nobody_waits_with_the_lock(self):
        tls, sock, got, read = self.play()
        self.check(tls, sock)
        self.assertGreater(tls.uses, 300)
        self.assertEqual(sorted(d[0] for op, d in got if op == 2), [0] * 20 + [1] * 20 + [2] * 20)
        self.assertTrue(all(len(d) == 5000 and len(set(d)) == 1 for op, d in got if op == 2))  # 메시지가 서로 섞이지 않는다
        self.assertEqual([d for op, d in got if op == 10], [b"p"] * 3)
        self.assertEqual((read[0], len(read)), ((2, b"ab"), 61))

    def test_closing_in_the_middle_does_not_overlap_either(self):
        for _ in range(5):
            self.check(*self.play(cut=True)[:2])

    def test_this_check_fails_without_the_lock(self):
        self.assertGreater(self.play(on=False, cut=True)[0].overlaps, 0)


class LastWords(unittest.TestCase):  # #49 R1-1
    def test_the_reason_survives_a_forced_cut(self):
        """이유를 알리고 곧바로 강제로 끊겨도(RST) 이유와 마지막 결과를 받는다. 그 사이 다른 스레드가 잠금을 잡고 있어도 된다.

        윈도우는 강제로 끊기면 아직 읽지 않은 내용을 버린다. 리눅스는 버리지 않아 CI에서는 고치기 전에도 통과한다.
        """
        srv = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(srv.close)
        frame = lambda d: b"\x82\x7e" + len(d).to_bytes(2, "big") + d
        result = tr.encode_event(json.dumps({"Transcript": {"Results": [{"ResultId": "r"}]}}).encode(),
                                 {":message-type": "event", ":event-type": "TranscriptEvent"})
        reason = tr.encode_event(b"{}", {":message-type": "exception", ":exception-type": "AccessDeniedException"})
        say, cut = threading.Event(), threading.Event()

        def serve():
            c = voice_review.local_tls(True).wrap_socket(srv.accept()[0], server_side=True)
            c.recv(4096)
            c.sendall(b"HTTP/1.1 101 Switching Protocols\r\n\r\n")
            select.select([c], [], [], 5)  # 소리가 왔지만 읽지 않는다: 그래서 닫으면 강제로 끊긴다
            say.wait(5)
            for d in (result, reason):  # 따로 온다: 결과를 푸는 사이에 온 이유도 놓치지 않아야 한다
                c.sendall(frame(d))
                time.sleep(0.05)
            c.close()
            cut.set()
        threading.Thread(target=serve, daemon=True).start()
        results, why, closed = [], [], threading.Event()
        with mock.patch.object(tr, "presign", lambda *a: (f"127.0.0.1:{srv.getsockname()[1]}", "/")), \
                mock.patch.object(tr.ssl, "create_default_context", lambda: voice_review.local_tls(False)):
            conn = tr.Connection({}, results.append, lambda k: (why.append(k), closed.set()))
        conn.send(silence(0.1))
        with conn.ws.lock:
            conn.ws.out += b"x"  # 다른 스레드가 아직 못 보낸 것. 받는 스레드가 대신 보내다 오류로 끝나면 안 된다
            say.set()
            self.assertTrue(cut.wait(5))
            time.sleep(0.05)
        self.assertTrue(closed.wait(5))
        self.assertEqual((why, len(results)), ([tr.DENIED], 1))


class Protocol(unittest.TestCase):
    def test_event_round_trip_and_check(self):
        msg = tr.encode_event(b"\1\2\3")
        heads, body = tr.decode_event(msg)
        self.assertEqual((heads, body), (tr.AUDIO, b"\1\2\3"))
        bad = msg[:-1] + bytes([msg[-1] ^ 1])
        self.assertRaises(ValueError, tr.decode_event, bad)

    def test_presign_has_settings_and_no_secret(self):
        creds = {"AccessKeyId": "AKIDEXAMPLE", "SecretAccessKey": "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY", "SessionToken": "tok/en+="}
        host, path = tr.presign(creds, dt.datetime(2026, 12, 22, 1, 2, 3, tzinfo=dt.timezone.utc))
        self.assertEqual(host, "transcribestreaming.ap-northeast-2.amazonaws.com:8443")
        for k in ("language-code=ko-KR", "sample-rate=16000", "media-encoding=pcm", "partial-results-stability=high",
                  "enable-partial-results-stabilization=true", "X-Amz-Date=20261222T010203Z", "X-Amz-Security-Token=tok%2Fen%2B%3D"):
            self.assertIn(k, path)
        self.assertRegex(path, r"X-Amz-Signature=[0-9a-f]{64}$")
        self.assertNotIn(creds["SecretAccessKey"], path)

    def test_credentials_errors_are_kinds_only(self):
        run = lambda code, out="", err="": (lambda *a, **k: subprocess.CompletedProcess(a, code, out, err))
        with self.assertRaises(tr.AwsError) as e:
            tr.credentials("p", run(255, err="Error when retrieving token from sso: Token has expired and refresh failed"))
        self.assertEqual(e.exception.kind, tr.LOGIN)
        with self.assertRaises(tr.AwsError) as e:
            tr.credentials("p", run(255, err="Could not connect to the endpoint URL"))
        self.assertEqual(e.exception.kind, tr.NETWORK)
        ok = tr.credentials("p", run(0, json.dumps({"Version": 1, "AccessKeyId": "a", "SecretAccessKey": "b", "SessionToken": "c", "Expiration": "x"})))
        self.assertEqual(ok, {"AccessKeyId": "a", "SecretAccessKey": "b", "SessionToken": "c", "Expiration": "x"})
        self.assertEqual(tr._kind("ExpiredTokenException The security token included in the request is expired"), tr.LOGIN)
        self.assertEqual(tr._kind("AccessDeniedException"), tr.DENIED)


if __name__ == "__main__":
    unittest.main()
