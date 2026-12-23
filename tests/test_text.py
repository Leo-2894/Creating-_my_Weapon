"""문장 시험, 비교 모드, 분류기 연결(LC-58). 분류기는 이 시험이 127.0.0.1에 띄운 가짜고 AI는 모의 객체다. 문장은 지어냈다."""
import contextlib
import csv
import io
import json
import re
import shutil
import subprocess
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from lc import classifier, context, display, live, mock_classifier, packs, text_test, versus
from app import judge
from app.model_client import OK, TIMEOUT, CallResult
from lc.bench import SyncExecutor
from test_live import Base, Server, read_export

LOW = dict.fromkeys(packs.CLAIMS, 0.1)
INFO = {"name": "가짜", "mock": False, "claims": {c: {"low": 0.3, "high": 0.7} for c in packs.CLAIMS}}


class FakeClassifier:
    """score(글)이 돌려준 것을 그대로 답한다. dict면 점수, (상태, 헤더, 본문)이면 그대로, 예외면 연결을 끊는다."""

    def __init__(self, score=lambda text: LOW, info=INFO):
        self.score, self.info, self.seen = score, info, []
        me = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                me.seen.append(self.path)
                self.answer(me.info if isinstance(me.info, tuple) else (200, {}, json.dumps(me.info).encode()))

            def do_POST(self):
                text = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["text"]
                me.seen.append(text)
                got = me.score(text)
                if isinstance(got, Exception):
                    self.close_connection = True
                    return
                self.answer(got if isinstance(got, tuple) else (200, {}, json.dumps({"scores": got}).encode()))

            def answer(self, got):
                code, headers, body = got
                self.send_response(code)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.end_headers()
                with contextlib.suppress(OSError):
                    for part in body if isinstance(body, list) else [body]:
                        self.wfile.write(part)
                        self.wfile.flush()
                        time.sleep(0.1 if isinstance(body, list) else 0)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class WithClassifier(unittest.TestCase):
    def fake(self, *a, **kw):
        f = FakeClassifier(*a, **kw)
        self.addCleanup(f.close)
        return f

    def failed(self, use, *a):
        t0 = time.monotonic()
        with self.assertRaises(classifier.Failed) as e:
            use(*a)
        self.assertLess(time.monotonic() - t0, 1.5)
        return str(e.exception)


class Address(unittest.TestCase):  # Q-7
    def test_only_this_pc(self):
        self.assertEqual(classifier.port_of("127.0.0.1:8766"), 8766)
        for bad in ("localhost:8766", "127.0.0.1", "127.0.0.1:0", "127.0.0.1:70000", "127.0.0.1.example.com:80", "127.0.0.1:80@example.com:80",
                    "http://127.0.0.1:8766", "127.0.0.1:8766/x", "127.0.0.1:8766\n", " 127.0.0.1:8766", "0.0.0.0:8766", "192.168.0.2:8766", "[::1]:8766",
                    "127.0.0.2:8766", "127.1:8766", "2130706433:8766", "１２７.0.0.1:8766", "127.0.0.1:８７６６", ""):
            with self.assertRaises(ValueError, msg=bad):
                classifier.port_of(bad)
            with contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit):
                live.main(["--mode", "mock", f"--classifier={bad}"])  # 켜지지 않는다
            self.assertIn("127.0.0.1", err.getvalue())

    def test_raw_text_folder_must_be_outside_a_repository(self):
        for inside in (".", "results", "ai-engine/app"):
            with contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit):
                live.main(["--mode", "mock", "--private-dir", str(Path(live.__file__).parent.parent / inside)])
            self.assertIn("저장소 밖", err.getvalue())


class Connect(WithClassifier):
    def test_proxy_settings_are_ignored(self):
        f, proxy = self.fake(), self.fake()
        there = f"http://127.0.0.1:{proxy.port}"
        with mock.patch.dict("os.environ", {"HTTP_PROXY": there, "http_proxy": there, "ALL_PROXY": there, "NO_PROXY": "", "no_proxy": ""}):
            self.assertEqual(classifier.connect(f.port).score("가나다"), LOW)
        self.assertEqual((f.seen, proxy.seen), (["/info", "가나다"], []))

    def test_being_sent_elsewhere_is_a_failure(self):
        other = self.fake()
        for code in (301, 302, 307, 308):
            away = (code, {"Location": f"http://127.0.0.1:{other.port}/score"}, b"")
            c = classifier.connect(self.fake(lambda text: away).port)
            self.assertEqual(self.failed(c.score, "가나다"), f"HTTP {code}")
            self.assertEqual(self.failed(classifier.connect, self.fake(info=away).port), f"HTTP {code}")
        self.assertEqual(other.seen, [])

    def test_names_must_be_the_eight(self):  # Q-7, Q-8
        seven = {c: v for c, v in INFO["claims"].items() if c != packs.INSULT}
        for claims, why in ((seven, "없는 유형: 욕설·비방"), ({**INFO["claims"], "새 유형": {"low": 0, "high": 1}}, "모르는 유형"), ({**seven, "욕설": {"low": 0, "high": 1}}, "없는 유형"), ({}, "없는 유형")):
            f = self.fake(info={**INFO, "claims": claims})
            self.assertIn(why, self.failed(classifier.connect, f.port))
            self.assertEqual(f.seen, ["/info"])  # 문장을 보내기 전에 거절한다

    def test_bad_info(self):
        at = lambda low, high: {**INFO, "claims": {**INFO["claims"], packs.INSULT: {"low": low, "high": high}}}
        for info in ({**INFO, "name": " "}, {**INFO, "name": 3}, {**INFO, "mock": "false"}, {**INFO, "claims": list(packs.CLAIMS)}, at(0.8, 0.7), at(-0.1, 1), at(0, 1.1), at("0", 1), at(True, 1),
                     (200, {}, b"[]"), (200, {}, b"{"), (200, {}, b"\xff"), (200, {}, b"[" * 60000), (200, {}, b" " * 70000), (500, {}, b"{}")):
            self.failed(classifier.connect, self.fake(info=info).port)

    def test_bad_scores_are_failures(self):
        got = [None]
        c = classifier.connect(self.fake(lambda text: got[0]).port)
        for bad in ({**LOW, packs.INSULT: 1.01}, {**LOW, packs.INSULT: -0.01}, {**LOW, packs.INSULT: float("nan")}, {**LOW, packs.INSULT: "0.5"}, {**LOW, packs.INSULT: True},
                    {**LOW, packs.INSULT: None}, {k: v for k, v in LOW.items() if k != packs.INSULT}, {**LOW, "새 유형": 0.5}, [0.1] * 8, None, OSError()):
            got[0] = bad
            self.failed(c.score, "가나다")
        got[0] = {**LOW, "체험담": 0.3, packs.INSULT: 1}
        self.assertEqual(c.flagged(c.score("가나다")), [packs.INSULT, "체험담"])  # 낮은 기준과 같으면 걸린 것이다
        got[0] = {**LOW, "체험담": 0.299}
        self.assertEqual(c.flagged(c.score("가나다")), [])

    def test_half_a_second_is_the_whole_wait(self):
        whole = json.dumps({"scores": LOW}).encode()
        slow = lambda text: time.sleep(1.2) or LOW
        for score in (slow, lambda text: (200, {}, [whole[i:i + 20] for i in range(0, len(whole), 20)])):  # 늦는 답, 0.1초마다 조금씩 오는 답
            self.assertEqual(self.failed(classifier.connect(self.fake(score).port).score, "가나다"), classifier.LATE)

    def test_not_running(self):
        f = FakeClassifier()
        c = classifier.connect(f.port)
        f.close()
        why = self.failed(c.score, "가나다")
        self.assertTrue(why.startswith("연결하지 못함"), why)
        self.failed(classifier.connect, f.port)


class MockProgram(WithClassifier):
    def test_scores_follow_the_rule_words(self):
        httpd = mock_classifier.serve(0)
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        self.assertEqual(httpd.server_address[0], "127.0.0.1")
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        with contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()) as out:
            c = classifier.connect(httpd.server_address[1])
            hit, unsure, none = c.score("여드름 치료 됩니다"), c.score("여드름 치료 되는 건 아닙니다"), c.score("오늘 배송됩니다")
        self.assertEqual((hit["질병 치료·예방"], unsure["질병 치료·예방"], none["질병 치료·예방"]), (0.9, 0.5, 0.1))
        self.assertEqual({hit[packs.INSULT], *none.values()}, {0.1})
        self.assertIn("모의, 이 수치로 성능을 말할 수 없음", c.label)
        self.assertEqual((err.getvalue(), out.getvalue()), ("", ""))  # 받은 글을 남기지 않는다


class Judge:
    """글에 '나쁨'이 있으면 위반, '늦음'이 있으면 시간 초과라고 하는 모의 AI."""

    label = "시험"

    def __init__(self, criteria, gate=None):
        self.id, self.gate, self.seen, self.lock = criteria[0]["id"], gate, [], threading.Lock()

    def complete(self, prompt, u):
        with self.lock:
            self.seen.append((u["text"], prompt))
        if self.gate:
            self.gate.wait(5)
        if "늦음" in u["text"]:
            return CallResult(TIMEOUT, rtt_ms=5000.0, detail="시간 초과")
        bad = "나쁨" in u["text"]
        return CallResult(OK, json.dumps({"utterance_id": u["id"], "violation_candidate": bad, "criterion_ids": [self.id] if bad else [], "explanation": "=까닭"}, ensure_ascii=False), 10.0, 5, 5)


class Parse(unittest.TestCase):  # Q-1
    def test_lines(self):
        self.assertEqual(text_test.parse("가 나\r\n\r\n  \n\t다\n라\n"), ["가 나", "다", "라"])
        self.assertEqual(text_test.parse('가\n"나\n다 ""라"""\n"마" 바\n"사"'), ["가", '나 다 "라"', '"마" 바', '"사"'])  # 줄바꿈이 든 엑셀 칸만 한 문장으로 되돌린다
        self.assertEqual(text_test.parse(" \n"), [])
        self.assertEqual(len(text_test.parse("\n\n".join(["가" * 300] * 50))), 50)

    def test_limits_do_not_repeat_the_text(self):
        for text, why in (("\n".join(["가나다"] * 51), "51개"), ("가\n" + "나" * 301, "2번째(301자)"), ("\n".join(["다" * 400] * 9), "외 4개"), (None, "글로"), (["가"], "글로")):
            with self.assertRaises(ValueError) as e:
                text_test.parse(text)
            self.assertIn(why, str(e.exception))
            self.assertNotIn("가나다", str(e.exception))
            self.assertLess(len(str(e.exception)), 100)

    def test_long_paste_is_quick(self):
        t0 = time.monotonic()
        for text in ('"' + "\n" * 200000, '"\n' * 100000, '""\n' * 60000, '"' * 200000):
            with contextlib.suppress(ValueError):
                text_test.parse(text)
        self.assertLess(time.monotonic() - t0, 5)


def recount(table):
    """표의 글자만 보고 네 가지를 다시 센다(Q-3)."""
    rows = [dict(zip(text_test.FIELDS, r)) for r in table]
    bad = [r for r in rows if r["LLM"] == "위반 의심"]
    quiet = [r for r in rows if r["규칙"] == "안 걸림" and r["분류기"] == "안 걸림"]
    return {"llm_bad": len(bad), "rule_caught": sum(r["규칙"] == "걸림" for r in bad), "cls_caught": sum(r["분류기"] == "걸림" for r in bad),
            "cls_missed": sum(r in quiet for r in bad), "can_skip": len(quiet),
            "unjudged": sum(r["LLM"] == "판정 못 함" for r in rows), "cls_failed": sum(r["분류기"] == "분류기 실패" for r in rows)}


class TextTab(Server):  # Q-1, Q-2, Q-3, Q-5. Server의 기존 시험도 이 구성으로 다시 돈다
    def setUp(self):
        Base.setUp(self)
        self.made, self.gate = [], None
        self.cls = FakeClassifier(lambda text: OSError() if "고장" in text else {**LOW, "체험담": 0.8} if "후기" in text else {**LOW, packs.INSULT: 0.9} if "욕" in text else LOW)

        def make(use, m, criteria):
            self.made.append(use)
            return (Judge(criteria, self.gate) if use == "judge" else context.MockContextClient())
        self.app = live.App(live.MockLiveEngine(), None, SyncExecutor, self.out, self.priv, ctx_out=io.StringIO(), make_client=lambda *a: self.keep(make(*a)),
                            classifier=self.cls.port, ai_parallel=3, period=1.0)
        self.httpd = live.serve(self.app, 0)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def keep(self, client):
        self.judge = client if isinstance(client, Judge) else getattr(self, "judge", None)
        return client

    def tearDown(self):
        if self.gate:
            self.gate.set()
        if self.app.session and not self.app.session.finished:
            self.app._close(self.app.session)
        self.cls.close()
        super().tearDown()

    def post(self, path, body):
        code, _, data = self.req(path, body)
        return code, json.loads(data)

    def wait(self, d):
        for _ in range(500):
            if d["done"]:
                return d
            time.sleep(0.02)
            d = {**d, **json.loads(self.req(f"/api/text?id={d['id']}")[2])}
        self.fail("끝나지 않음")

    def run_text(self, lines, **kw):
        code, d = self.post("/api/text/start", {"text": "\n".join(lines), **kw})
        self.assertEqual(code, 200, d)
        return self.wait(d)

    def files(self):
        return [f for d in (self.out, self.priv) if d.exists() for f in d.rglob("*") if f.is_file()]

    def test_fifty_lines(self):
        lines = [f"지어낸 문장 {i}" + (" 나쁨" if i % 5 == 0 else "") for i in range(50)]
        d = self.run_text([x for line in lines for x in (line, "")], ask=True, classifier="compare")
        self.assertEqual([r[0] for r in d["rows"]], lines)
        self.assertTrue(all(all(r[:4]) for r in d["rows"]))
        self.assertEqual((len(self.judge.seen), self.app.text_run.calls, d["counts"][0]), (50, 50, "LLM이 위반이라고 한 문장: 10개"))
        self.assertEqual(sorted(self.cls.seen[1:]), sorted(lines))
        for text, prompt in self.judge.seen:  # 다른 문장이나 앞말이 섞이지 않는다
            self.assertEqual(prompt, judge.build_prompt({"id": f"L{lines.index(text) + 1}", "text": text}, packs.pick()["criteria"]))

    def test_nothing_goes_out_unless_asked(self):  # Q-2
        self.made.clear()
        for ask in ({}, {"ask": False}, {"ask": None}, {"ask": "false"}, {"ask": 1}):  # 참이라고 분명히 보낸 것만 켠 것이다
            d = self.run_text(["여드름 치료 됩니다", "평범한 말"], **ask)
            self.assertEqual([r[3] for r in d["rows"]], ["묻지 않음"] * 2)
            self.assertEqual((self.app.text_run.calls, self.app.text_run.client), (0, None))
        self.post("/api/text/check", {"text": "가\n나"})
        self.assertEqual((self.made, self.cls.seen), ([], []))  # AI 호출부를 만들지도 않고, 끄기 모드면 분류기에도 보내지 않는다
        self.assertEqual(self.files(), [])

    def test_told_before_pressing(self):  # Q-1, Q-2
        code, d = self.post("/api/text/check", {"text": "가\n\n나\n다"})
        self.assertEqual((code, d["count"]), (200, 3))
        self.assertIn("외부로 보내지 않습니다", d["ask"])  # 모의
        self.app.mock = False
        ask = self.post("/api/text/check", {"text": "가\n\n나\n다"})[1]["ask"]
        self.assertTrue("이 PC 밖(Ollama Cloud)" in ask and "3번" in ask, ask)
        local = next(m["model"] for m in self.app.models if m["place"] == "PC 안")
        self.assertIn("밖으로 나가지 않습니다", self.post("/api/text/check", {"text": "가", "judge_model": local})[1]["ask"])
        for path in ("check", "start"):
            for text, why in (("가\n" * 51, "51개"), ("가" * 301, "301자"), ("가" * 190000, "넘은 문장")):
                code, d = self.post(f"/api/text/{path}", {"text": text, "ask": True})
                self.assertEqual((code, why in d["error"]), (400, True), d)
        for bad in ({"text": " "}, {"text": "가", "classifier": "judge"}, {"text": "가", "judge_model": "없음"}, {"text": "가", "category": "없음"}):
            self.assertEqual(self.post("/api/text/start", bad)[0], 400, bad)
        self.assertIsNone(self.app.text_run)

    def test_counts_match_the_table(self):  # Q-3
        lines = ["치료 나쁨", "후기 나쁨", "치료 후기 나쁨", "조용 나쁨", "조용 나쁨 둘", "평범", "치료 평범", "후기 평범", "욕 평범", "늦음", "치료 늦음", "고장 나쁨", "고장 평범"]
        d = self.run_text(lines, ask=True, classifier="compare")
        run = self.app.text_run
        self.assertEqual(versus.count(run.rows), recount(run.table()))
        self.assertEqual(versus.count(run.rows), {"llm_bad": 6, "rule_caught": 2, "cls_caught": 2, "cls_missed": 2, "can_skip": 4, "unjudged": 2, "cls_failed": 2})
        self.assertEqual(d["counts"], ["LLM이 위반이라고 한 문장: 6개", "그 가운데 규칙이 잡은 문장 2개, 분류기가 잡은 문장 2개",
                                       "분류기가 놓친 문장(LLM은 위반, 규칙과 분류기는 안 걸림): 2개", "줄일 수 있는 LLM 호출(규칙과 분류기가 모두 안 걸린 문장): 4개"])
        self.assertEqual([r[4] for r in d["rows"]], ["다름", "다름", "", "다름", "다름", "", "다름", "다름", "다름", "", "다름", "다름", ""])
        self.assertIn("체험담 0.80 → 해당 기준 없음", d["rows"][1][2])
        self.assertIn("욕설·비방 0.90 → 모든 상품군에 쓰는 유형", d["rows"][8][2])
        self.assertEqual(d["rows"][9][3], "판정 못 함 · 시간 초과")
        self.assertTrue(d["rows"][11][2].startswith("분류기 실패 · "))
        self.assertIn("(H05)", self.run_text(["후기 평범"], classifier="compare", category="건강기능식품")["rows"][0][2])

    def test_without_the_classifier_or_ai_nothing_is_claimed(self):
        d = self.run_text(["치료", "평범"], ask=True)
        self.assertEqual(d["counts"][1:], ["그 가운데 규칙이 잡은 문장 0개, 분류기가 잡은 문장 (분류기 꺼짐)", "분류기가 놓친 문장(LLM은 위반, 규칙과 분류기는 안 걸림): 분류기 꺼짐",
                                           "줄일 수 있는 LLM 호출(규칙과 분류기가 모두 안 걸린 문장): 분류기 꺼짐"])
        d = self.run_text(["치료", "평범"], classifier="compare")
        self.assertEqual(["AI에 묻지 않음" in x for x in d["counts"]], [True, True, True, False])

    def test_stop(self):
        self.gate = threading.Event()
        code, d = self.post("/api/text/start", {"text": "\n".join(f"문장 {i} 나쁨" for i in range(10)), "ask": True})
        for _ in range(200):
            if len(self.judge.seen) == 3:
                break
            time.sleep(0.01)
        self.assertEqual(self.post("/api/text/start", {"text": "가"})[0], 400)  # 앞의 시험이 끝나지 않았다
        self.assertEqual(self.post("/api/text/stop", {"id": d["id"]})[0], 200)
        self.gate.set()
        d = self.wait(d)
        self.assertEqual((len(self.judge.seen), self.app.text_run.calls), (3, 3))
        self.assertEqual([r[3].split(" · ")[0] for r in d["rows"]], ["위반 의심"] * 3 + ["판정 못 함"] * 7)
        self.assertEqual(self.post("/api/text/stop", {"id": "x"})[0], 404)
        self.assertEqual(self.req("/api/text?id=x")[0], 404)

    def test_table_is_saved_only_when_asked_and_only_outside(self):  # Q-5
        self.cls.info = {**INFO, "mock": True}
        d = self.run_text(["=비밀 문장 나쁨", "치료 비밀 문장"], ask=True, classifier="compare", category="건강기능식품", approved="비밀 문구")
        self.assertIn(classifier.MOCK_NOTE, d["classifier"])
        self.assertEqual(self.files(), [])
        for n in (1, 2):
            view = self.post("/api/text/export", {"id": d["id"]})[1]["view"]
            self.assertTrue(view.startswith("2문장 저장: "))
            self.assertTrue(Path(view.split(": ", 1)[1]).is_relative_to(self.priv.resolve()))
        self.assertEqual((len(self.files()), self.out.exists()), (2, False))
        with self.files()[0].open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual((rows[0]["문장"], rows[0]["LLM 이유"], rows[0]["LLM"], rows[1]["규칙"]), ("'=비밀 문장 나쁨", "'=까닭", "위반 의심", "걸림"))
        self.assertTrue(all(classifier.MOCK_NOTE in r["분류기 이름"] and r["점수: 체험담"] == "0.1" for r in rows))
        self.assertEqual(self.post("/api/text/export", {"id": "x"})[0], 404)
        with mock.patch.object(text_test.TextRun, "export", side_effect=PermissionError(13, "비밀")):
            self.assertEqual(self.post("/api/text/export", {"id": d["id"]}), (500, {"error": "export", "view": "저장하지 못했습니다: 폴더에 쓸 권한이 없습니다"}))

    def test_without_a_classifier(self):  # Q-7
        self.cls.close()
        for path in ("/api/start", "/api/text/start"):
            code, d = self.post(path, {"text": "가", "classifier": "compare"})
            self.assertEqual((code, d["classifier_now"]["connected"], d["error"].startswith("분류기 연결 안 됨")), (400, False, True))
        self.assertIsNone(self.app.session)
        self.assertFalse(json.loads(self.req("/api/classifier")[2])["connected"])
        self.assertIn("분류기 연결 안 됨", json.loads(self.req("/api/config")[2])["classifier"]["text"])
        self.assertTrue(self.run_text(["가"], ask=True)["done"])
        self.assertEqual(self.post("/api/start", {})[0], 200)
        self.cls = FakeClassifier()  # tearDown이 닫는다

    def test_start_tells_which_classifier_answers(self):  # R1-2: 페이지를 연 뒤에 프로그램이 바뀔 수 있다
        seen = [json.loads(self.req("/api/config")[2])["classifier"]["label"]]
        for info in ({**INFO, "name": "나중", "mock": True}, INFO):
            self.cls.info = info
            for path in ("/api/start", "/api/text/start"):
                now = self.post(path, {"text": "가", "classifier": "compare"})[1]["classifier_now"]
                self.assertTrue(now["connected"] and now["label"] in now["text"])
                seen.append(now["label"])
            self.wait({"id": self.app.text_run.id, "done": False})
        mock_name = f"나중 ({classifier.MOCK_NOTE})"
        self.assertEqual(seen, ["가짜", mock_name, mock_name, "가짜", "가짜"])
        for path in ("/api/start", "/api/text/start"):
            self.assertIsNone(self.post(path, {"text": "가"})[1]["classifier_now"])

    def test_late_once(self):  # R1-3: 첫 확인만 늦으면 알린 말과 분류기 칸이 같다. 화면의 두 함수를 그대로 돌린다
        node = shutil.which("node")
        if not node:
            self.skipTest("node가 없어 분류기 칸을 확인하지 못함(미검증)")
        page = live.PAGE.read_text(encoding="utf-8")
        code = page[page.index("let clsConf ="):page.index("async function checkCls")]
        self.assertEqual(len(re.findall(r"heardCls\(r\.classifier_now\);\n\s+if \(r\.error\)", page)), 2)  # 문장 시험과 방송 시험
        for path in ("/api/start", "/api/text/start"):
            good = json.loads(self.req("/api/classifier")[2])
            with mock.patch.object(classifier, "connect", side_effect=classifier.Failed(classifier.LATE)):
                gone = self.post(path, {"text": "가", "classifier": "compare"})[1]
            self.assertIn("끄기로 바꿨습니다", gone["error"])
            stub = ("const cls = { v: 'off', options: [{ text: '끄기' }, { text: '비교' }], get value() { return this.v; }, set value(x) { this.v = x; },"
                    " get selectedOptions() { return [this.options[this.v === 'off' ? 0 : 1]]; } }, note = {}, $ = id => id === 'cls' ? cls : note;\n")
            run = (f"{stub}{code}\nconst out = () => [cls.value, cls.options[1].disabled, note.textContent];\n"
                   f"heardCls({json.dumps(good)}); cls.value = 'compare'; heardCls(null); const a = out(); heardCls({json.dumps(gone['classifier_now'])}); console.log(JSON.stringify([a, out()]))")
            r = subprocess.run([node, "-e", run], capture_output=True, text=True, encoding="utf-8", timeout=30)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(json.loads(r.stdout), [["compare", False, good["text"]], ["off", True, gone["classifier_now"]["text"]]])


class CompareMode(Base, WithClassifier):  # Q-4, Q-5
    LINES = ["치료 됩니다", "평범한 말", "조용 나쁨", "치료 아니고 나쁨", "늦음", "욕"]

    def play(self, port=None, ai=True, hook=None):
        cls = classifier.connect(port) if port else None
        fake = Judge(packs.pick()["criteria"])
        s = self.session(judge_client=fake, classifier=cls, ai_max_calls=5)
        s.warner.on, took = ai, []
        for i, text in enumerate(self.LINES, 1):
            if hook:
                hook(i)
            t0 = time.monotonic()
            s.warner.step([{"id": i, "start": i - 1.0, "end": float(i), "text": text}], close=True)
            took.append(time.monotonic() - t0)
            s.lines.append({"id": i, "start": i - 1.0, "end": float(i), "text": text, "confirmed_at": float(i)})
        s.end()
        warns = [{k: v for k, v in e.items() if k != "seq"} for e in s.events if e["type"] == "warn"]
        return s, fake, warns, s.finish(), max(took)

    def test_calls_and_warnings_are_the_same_as_off(self):
        base, asked, warns, summary, _ = self.play()
        self.assertEqual((len(asked.seen), base.warner.calls, summary["classifier"]), (5, 5, {"on": False}))
        self.assertFalse([e for e in base.events if e["type"] == "versus"])
        dying = FakeClassifier()
        cases = {"정상": (self.fake(lambda t: {**LOW, "체험담": 0.9}).port, None), "모두 낮음": (self.fake().port, None), "실패": (self.fake(lambda t: OSError()).port, None),
                 "늦음": (self.fake(lambda t: time.sleep(0.7) or LOW).port, None), "틀린 점수": (self.fake(lambda t: {**LOW, packs.INSULT: 7}).port, None),
                 "도중에 꺼짐": (dying.port, lambda i: dying.close() if i == 3 else None)}
        for name, (port, hook) in cases.items():
            s, fake, got, summary, took = self.play(port, hook=hook)
            self.assertEqual((fake.seen, got, s.warner.calls), (asked.seen, warns, 5), name)
            self.assertLess(took, 0.4 if name != "도중에 꺼짐" else 2, name)  # 자막 스레드가 분류기를 기다리지 않는다
            c = summary["classifier"]
            self.assertEqual((c["lines"], c["failed"]), (6, {"정상": 0, "모두 낮음": 0, "도중에 꺼짐": c["failed"]}.get(name, 6)), name)
            self.assertTrue(name != "도중에 꺼짐" or c["failed"] >= 4)
            self.assertFalse([r for _, r in s.warner.compared.values() if versus.waiting(r)], name)

    def test_side_by_side_records(self):
        f = self.fake(lambda t: {**LOW, "질병 치료·예방": 0.9} if "치료" in t else LOW, info={**INFO, "mock": True})
        s, _, _, summary, _ = self.play(f.port)
        self.assertEqual(sorted(f.seen[1:]), sorted(self.LINES))
        said = [(r["rule"], r["cls"], r["llm"]) for _, r in s.warner.compared.values()]
        self.assertEqual(said, [("걸림", "걸림", "정상"), ("안 걸림", "안 걸림", "정상"), ("안 걸림", "안 걸림", "위반 의심"), ("걸림", "걸림", "위반 의심"),
                                ("안 걸림", "안 걸림", "판정 못 함"), ("안 걸림", "안 걸림", "판정 못 함")])
        self.assertEqual((summary["classifier"]["flagged"], summary["classifier"]["differs"]), (2, 2))
        self.assertIn(classifier.MOCK_NOTE, display.stats_view(s.stats())["cls_n"])
        self.assertTrue(any(classifier.MOCK_NOTE in x for x in display.summary_view(summary)))
        last = {e["id"]: e["cells"] for e in s.events if e["type"] == "versus"}
        self.assertEqual([last[i][3] for i in (2, 3, 5, 6)], ["정상 · =까닭", f"위반 의심 · {display.criteria_text(['C01'], s.warner.names)} · =까닭", "판정 못 함 · 시간 초과", "판정 못 함 · 호출 한도 도달"])
        s.export()
        rows = read_export(next(s.priv.glob("대사-*.csv")))
        self.assertEqual([(r["분류기"], r["의견이 다른가"]) for r in rows], [("걸림", "다름"), ("안 걸림", ""), ("안 걸림", "다름"), ("걸림", ""), ("안 걸림", ""), ("안 걸림", "")])
        self.assertTrue(all(classifier.MOCK_NOTE in r["분류기 이름"] for r in rows))
        with (self.out / f"live-ai-{s.run_id}.csv").open(encoding="utf-8-sig", newline="") as f:
            table = list(csv.DictReader(f))
        self.assertEqual([(r["cls_result"], r["cls_claims"]) for r in table][:2], [("걸림", "질병 치료·예방"), ("안 걸림", "")])
        self.assertEqual({r["cls_name"] for r in table}, {f"가짜 ({classifier.MOCK_NOTE})"})  # R1-1: mode가 "실제"여도 모의 분류기의 답임을 안다
        off = self.play()[0]
        with (self.out / f"live-ai-{off.run_id}.csv").open(encoding="utf-8-sig", newline="") as f:
            self.assertEqual({(r["cls_result"], r["cls_claims"], r["cls_name"]) for r in csv.DictReader(f)}, {("", "", "")})
        for f in self.out.rglob("*"):  # 결과 요약과 수치 파일에 발언이 없다
            self.assertFalse([x for x in self.LINES if len(x) > 2 and x in f.read_text(encoding="utf-8-sig")], f.name)

    def test_with_ai_off(self):
        s, fake, _, summary, _ = self.play(self.fake().port, ai=False)
        self.assertEqual((fake.seen, summary["classifier"]["lines"]), ([], 6))
        self.assertEqual({r["llm"] for _, r in s.warner.compared.values()}, {versus.NOT_ASKED})

    def test_does_not_wait_for_the_classifier(self):
        """분류기가 답하기 전에 규칙 경고와 AI의 결론이 나온다."""
        gate = threading.Event()
        f = self.fake(lambda t: gate.wait(0.4) and LOW or LOW)
        s = self.session(judge_client=Judge(packs.pick()["criteria"]), classifier=classifier.connect(f.port), ai_executor=ThreadPoolExecutor(3), ai_parallel=3)
        s.warner.on = True
        s.warner.step([{"id": 1, "start": 0.0, "end": 1.0, "text": "치료 나쁨"}], close=True)
        for _ in range(30):
            if len(s.warner.warns) == 2:
                break
            time.sleep(0.01)
        self.assertEqual([(w["kind"]) for w in s.warner.warns], [live.RULE, live.AI])
        self.assertEqual(s.warner.compared[1][1]["cls"], versus.WAITING)
        gate.set()
        s.end()
        s.finish()


if __name__ == "__main__":
    unittest.main()
