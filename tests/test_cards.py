"""경고 카드(LC-50): 발언 하나에 카드 하나, 네 상태, 엔진과 같은 문장 묶음."""
import array
import io
import json
import re
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from lc import aws, context, export, live
from lc.runner import load
from app import broadcast, llm_stage, usage
from app.model_client import OK, TIMEOUT, CallResult
from app.transcribe import PIECE

SYN = [{"id": "X1", "name": "합성1", "summary": "합성", "rule_words": ["가나다", "라마"]},
       {"id": "X2", "name": "합성2", "summary": "합성", "rule_words": ["바사"]}]
RATE = 0.0001


class Judge:
    """글에 든 말로 답을 정한다: 위반, 실패, 늦음(gate가 열릴 때까지), 깨짐, 오류. 없으면 문제없음."""

    label = "시험"

    def __init__(self):
        self.gate, self.asked, self.prompts = threading.Event(), [], []

    def complete(self, prompt, u):
        text = u["text"]
        self.asked.append(text)
        self.prompts.append(prompt)
        if "늦음" in text:
            self.gate.wait(10)
        if "실패" in text:
            return CallResult(TIMEOUT, rtt_ms=5000.0, detail="5s 초과")
        if "오류" in text:
            raise RuntimeError("시험")
        bad = "위반" in text or "늦음" in text
        why = "이유 \ud83d" if "조각" in text else "이유"
        body = json.dumps({"utterance_id": u["id"], "violation_candidate": bad, "criterion_ids": ["X2"] if bad else [], "explanation": why})
        return CallResult(OK, "{깨진" if "깨짐" in text else body, 10.0, 50, 10)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir, self.judge, self.sessions = Path(self.tmp.name), Judge(), []

    def tearDown(self):
        self.judge.gate.set()
        for s in self.sessions:
            s.finish()
        self.tmp.cleanup()

    def session(self, workers=3, engine=None, on=True, **kw):
        kw = {"criteria": SYN, "judge_client": self.judge, **kw}
        s = live.Session(engine or live.MockLiveEngine(), context.MockContextClient(), self.dir / "out", self.dir / "priv", ctx_out=io.StringIO(),
                         ai_executor=ThreadPoolExecutor(workers), ai_parallel=workers, **kw)
        s._quiet = lambda: False  # 시험은 소리를 넣지 않고 줄만 넣는다: 멈춘 것으로 보고 묶음을 닫지 않게
        s.warner.on = on
        self.sessions.append(s)
        return s

    def say(self, s, *texts, now=None):
        """한 줄에 1초. 앞줄에 바로 이어진다."""
        at = s.lines[-1]["end"] if s.lines else 0.0
        s._add_lines([(at + i, at + i + 1, x) for i, x in enumerate(texts)], now or at + len(texts))

    def until(self, ok):
        t0 = time.monotonic()
        while not ok():
            self.assertLess(time.monotonic() - t0, 10)
            time.sleep(0.005)

    def idle(self, s):
        self.until(lambda: not s.warner.pending)

    @staticmethod
    def history(s):
        """카드마다 화면에 간 상태."""
        out = {}
        for e in list(s.events):
            if e["type"] == "warn" and e["card"]:
                out.setdefault(e["card"]["id"], []).append(e["card"]["state"])
        return out


class States(Base):
    def test_four_states(self):
        s = self.session()
        self.say(s, "가나다 위반.", "가나다 괜찮음.", "가나다 실패.", "가나다 깨짐.", "가나다 오류.", "평범한 위반.", "평범.", "평범 실패.")
        self.idle(s)
        c, v, k, u = live.CHECKING, live.SUSPECT, live.CLEARED, live.UNJUDGED
        self.assertEqual(self.history(s), {1: [c, v], 2: [c, k], 3: [c, u], 4: [c, u], 5: [c, u], 6: [v]})  # 7, 8번은 카드가 없다
        st = s.stats()
        self.assertEqual((st["cards"], st["no_card"]), ({v: 1 + 1, c: 0, k: 1, u: 3 + 1}, 1))
        view = live.display.stats_view(st)
        self.assertIn("1개 있습니다", view["notice"])  # 카드가 없어도 맨 위에 알린다
        last = {e["card"]["id"]: e["card"] for e in s.events if e["type"] == "warn" and e["card"]}
        self.assertEqual((last[2]["why"], last[2]["criteria"], last[1]["criteria"]), ("이유", "합성1 (X1)", "합성2 (X2)"))
        self.assertIn("경고를 유지합니다", last[3]["why"])

    def test_earlier_words_go_with_the_sentence_and_nowhere_else(self):  # V-8
        s = self.session(workers=1)
        self.say(s, "먼저 한 이야기.", "그거 위반.")
        self.idle(s)
        self.assertNotIn("앞말", self.judge.prompts[0])
        self.assertIn("앞말: 먼저 한 이야기.\n발언 ID: L2\n발언: 그거 위반.\n", self.judge.prompts[1])
        self.assertNotIn("먼저 한", json.dumps([s.warner.ai_rows, s.warner.warns, [e for e in s.events if e["type"] == "warn"]], ensure_ascii=False))

    def test_rule_warns_before_the_sentence_ends_and_one_card(self):
        s = self.session()
        self.say(s, "가나다 앞")
        self.assertEqual((self.history(s), self.judge.asked), ({1: [live.CHECKING]}, []))  # AI를 기다리지 않는다
        self.say(s, "바사 가운데")
        self.say(s, "라마 위반.")
        self.idle(s)
        self.assertEqual(self.history(s), {1: [live.CHECKING] * 3 + [live.SUSPECT]})  # 세 번 걸려도 카드는 하나
        self.assertEqual(self.judge.asked, ["가나다 앞 바사 가운데 라마 위반."])
        self.assertEqual([e["card"]["said"] for e in s.events if e["type"] == "warn"][-1], self.judge.asked[0])
        self.assertEqual([x for x, _ in s.warner.cards[1]["log"]], [live.CHECKING, live.SUSPECT])
        self.assertEqual([w["line_end"] for w in s.warner.warns], [1.0, 2.0, 3.0, 3.0])

    def test_hung_call_ends_at_the_limit_and_late_answer_is_dropped(self):
        s = self.session(workers=1, ai_time_limit=0.2)
        self.say(s, "가나다 늦음.", "라마 위반.")  # 두 번째는 순서를 기다리다 기한이 지난다
        self.until(lambda: s.stats()["cards"][live.UNJUDGED] == 2)
        self.assertEqual(s.warner.pending, 2)
        self.judge.gate.set()
        self.idle(s)
        self.assertEqual(self.history(s), {i: [live.CHECKING, live.UNJUDGED] for i in (1, 2)})
        self.assertEqual((len(self.judge.asked), s.warner.calls), (1, 1))  # 기한이 지난 것은 부르지 않는다
        self.assertIn("시간 초과", live.display.stats_view(s.stats())["notice"])

    def test_cap_keeps_the_warning(self):
        s = self.session(ai_max_calls=1)
        self.say(s, "평범.", "가나다 위반.", "평범.")
        self.idle(s)
        self.assertEqual((self.history(s), len(self.judge.asked)), ({2: [live.CHECKING, live.UNJUDGED]}, 1))
        self.assertIn("한도", live.display.stats_view(s.stats())["notice"])

    def test_ai_off_keeps_the_warning(self):
        s = self.session(on=False)
        self.say(s, "가나다 위반.", "평범.")
        self.assertEqual((self.history(s), self.judge.asked), ({1: [live.CHECKING, live.UNJUDGED]}, []))
        self.assertIn("꺼짐", live.display.stats_view(s.stats())["now_base"])

    def test_stop_concludes_every_card_and_asks_the_last_sentence(self):
        for workers in (1, 3):
            s = self.session(workers)
            self.say(s, "가나다 위반")  # 끝나지 않은 문장
            s.end()
            self.assertEqual(self.history(s), {1: [live.CHECKING, live.SUSPECT]})
        self.judge.gate.clear()
        s = self.session(1)
        self.say(s, "가나다 늦음.", "가나다 위반.", "가나다")
        self.until(lambda: "가나다 늦음." in self.judge.asked)
        ender = threading.Thread(target=s.end)
        ender.start()
        self.until(lambda: s.warner.stopping)
        self.judge.gate.set()
        ender.join(10)
        self.assertEqual(self.history(s), {1: [live.CHECKING, live.SUSPECT], 2: [live.CHECKING, live.UNJUDGED], 3: [live.CHECKING, live.UNJUDGED]})

    def test_broken_unicode_does_not_hide_a_card(self):
        s = self.session()
        self.say(s, "가나다 위반 조각 \ud83d.")
        self.idle(s)
        self.assertEqual(self.history(s), {1: [live.CHECKING, live.SUSPECT]})
        json.dumps(s.events, ensure_ascii=False).encode("utf-8")

    def test_pause_closes_the_sentence(self):
        s = self.session(engine=aws.Engine(aws.MockService(words=["가나다"]), aws.Usage(self.dir / "u.json", RATE, 1.0)))
        del s._quiet
        s.feed(bytes(32000), 1.0)
        s.pause()
        self.until(lambda: self.history(s) == {1: [live.CHECKING, live.CLEARED]})

    def test_export_marks_the_card_on_every_line(self):
        s = self.session()
        self.say(s, "가나다", "위반.", "평범.", "라마")
        self.idle(s)
        path, _ = s.export()
        rows = [dict(zip(export.FIELDS, r)) for r in live.export.csv.reader(io.StringIO(path.read_text(encoding="utf-8-sig")))][1:]
        self.assertEqual([(r["AI 결과"], r["카드 번호"], r["카드 마지막 상태"]) for r in rows],
                         [("경고", "1", "위반 의심")] * 2 + [("통과", "", ""), ("확인 대기", "4", "확인 중")])
        self.assertRegex(rows[0]["카드 상태가 바뀐 시각"], r"^확인 중 \d\d:\d\d\.\d → 위반 의심 \d\d:\d\d\.\d$")
        self.assertEqual(export.FIELDS[-10], "적용하지 않은 이유")  # 새 열은 맨 뒤에만 있다


class Script(aws.MockService):
    """자막 기록: 음성을 이만큼(0.1초 조각 수) 보내면 이 결과가 온다."""

    def __init__(self, results):
        super().__init__()
        self.results = sorted(results.items())

    def connect(self, on_result, on_close):
        results, sent = list(self.results), 0

        class Conn:
            def send(self, pcm):
                nonlocal sent
                sent += len(pcm)
                while results and results[0][0] * PIECE <= sent:
                    on_result(results.pop(0)[1])

            def finish(self):
                while results:
                    on_result(results.pop(0)[1])
                on_close(None)

            def abort(self):
                pass
        return Conn()


def results(words, late=8, every=3):
    """[(시작, 글)] → {보낸 조각 수: AWS 결과}. 0.3초마다 임시 결과가 오고, 뒤의 단어 셋을 빼면 안정된 것이다."""
    out, n = {}, int(words[-1][0] * 10) + 30
    items = [{"StartTime": a, "EndTime": a + 0.3, "Content": w, "Type": "punctuation" if w == "." else "pronunciation"} for a, w in words]
    for t in range(1, n, every):
        heard = [i for i in items if i["StartTime"] * 10 + late <= t]
        if heard:
            out[t] = {"ResultId": "r", "IsPartial": True,
                      "Alternatives": [{"Items": [dict(x, Stable=k < len(heard) - 3) for k, x in enumerate(heard)]}]}
    return out, n


class SameUnits(Base):  # V-3
    # 쉼 없이 이어짐(6초에서 자름), 늦게 온 마침표, 1초 넘는 쉼, 붙은 마침표
    WORDS = ([(i * 0.4, f"말{i}") for i in range(30)] + [(12.1, "."), *[(12.2 + i * 0.4, f"둘{i}") for i in range(6)]]
             + [(17.0 + i * 0.5, f"셋{i}") for i in range(4)] + [(19.1, "끝."), (19.5, "넷"), (19.9, "넷끝"), (20.3, "."), (20.4, "다섯"), (23.4, "여섯")])

    # 7.8초에 시작해 이어진다: 13.8초에 6초가 찬다. 위치를 다르게 더하면 여기서 갈린다
    EDGE = [(7.8 + i * 0.4, f"말{i}") for i in range(30)]

    def engine_units(self, script, n):
        seen = []

        class Keep(llm_stage.LlmStage):
            def _ask_all(self, units):
                seen.extend(([x.text for x in u], self.units.before(u)) for u in units)
        criteria, sent = load("criteria.json")["criteria"], []
        shared = llm_stage.LlmParts(criteria, self.judge)
        parts = broadcast.Parts(criteria, usage.Usage(self.dir / "e.json", RATE, 1.0), sent.append, lambda session, send: Keep(shared, session, send))
        b = broadcast.Broadcast(broadcast.Hello(broadcastId="b", sessionId="s", capturedAt="2026-12-23T00:00:00.000Z", token="t"), script, parts)
        for i in range(n):
            b.feed(i, bytes(3200))
        b.end()
        b.thread.join(20)
        return seen

    def page_units(self, script, n, samples):
        s = self.session(engine=aws.Engine(script, aws.Usage(self.dir / f"p{samples}.json", RATE, 1.0)))
        seen, real = [], s.warner._send
        s.warner._send = lambda unit: (seen.append(([x.text for x in unit], s.warner.units.before(unit))), real(unit))
        pcm = bytes(PIECE * n)
        for i in range(0, len(pcm), samples * 2):
            s.feed(pcm[i:i + samples * 2], i / 32000)
        s.end()
        return seen

    def test_same_as_engine(self):
        # 고치기 전에는 (WORDS, 24, 1)이 8192에서만, (EDGE, 20, 3)이 모든 크기에서 달랐다(R1-1)
        for words, late, every in ((self.WORDS, 3, 3), (self.WORDS, 8, 3), (self.WORDS, 16, 3), (self.WORDS, 24, 1), (self.EDGE, 20, 3)):
            got, n = results(words, late, every)
            want = self.engine_units(Script(got), n)
            self.assertTrue(any(len(u) > 1 for u, _ in want) and any(b for _, b in want))
            for samples in (1600, 8192, 16000):  # 화면은 8192씩 보낸다. 크기와 관계없이 같다
                with self.subTest(start=words[0][0], late=late, samples=samples):
                    self.assertEqual(self.page_units(Script(got), n, samples), want)

    def test_every_sound_is_sent_once(self):
        """0.1초로 나누어떨어지지 않아도 정지, 일시정지, 이어서 재생, 처음부터에서 소리가 빠지거나 겹치거나 섞이지 않는다."""
        sent = []

        class Keep(aws.MockService):
            def connect(self, on_result, on_close):
                conn, real = super().connect(on_result, on_close), []
                real.append(conn.send)
                conn.send = lambda pcm: (sent.append(pcm), real[0](pcm))
                return conn
        for run in (1, 2):  # 두 번째가 "처음부터"다: 새 재생이다
            sent.clear()
            s = self.session(engine=aws.Engine(Keep(), aws.Usage(self.dir / "u.json", RATE, 1.0)))
            sound = array.array("h", (((i * 7 + run) % 30000) for i in range(8192 * 5 + 77))).tobytes()
            cut = 8192 * 2 * 3
            for i in range(0, cut, 8192 * 2):
                s.feed(sound[i:i + 8192 * 2], i / 32000)
            s.pause()
            self.until(lambda: len(b"".join(sent)) == cut)  # 이어서 재생하지 않아도 마지막 소리까지 갔다
            self.assertEqual(b"".join(sent), sound[:cut])
            for i in range(cut, len(sound), 8192 * 2):
                s.feed(sound[i:i + 8192 * 2], i / 32000)
            s.end()
            self.assertEqual(b"".join(sent), sound)
            self.assertAlmostEqual(s.engine.pos, len(sound) / 32000)

    def test_one_copy_of_the_code(self):
        root = Path(live.__file__).parent
        self.assertIs(live.Units, llm_stage.Units)
        for p in root.glob("*.py"):
            self.assertIsNone(re.search(r"UNIT_S|class Units", p.read_text(encoding="utf-8")), p.name)
        self.assertEqual(live.QUIET_S, broadcast.QUIET_S)


class Page(unittest.TestCase):  # V-1의 구조, V-5
    page = live.PAGE.read_text(encoding="utf-8")

    def test_folded_parts(self):
        folded = "".join(re.findall(r"(?s)<details.*?</details>", self.page[:self.page.index("<script>")]))
        self.assertNotIn("<details open", self.page)
        for i in ("subs", "partial", "edit", "ai", "m_judge", "fix", "ctx", "versus_rows", "lines", "ai_calls", "summary"):
            self.assertIn(f'id="{i}"', folded)
        # 못 한 까닭과 멈춤 안내는 접힌 곳에 있으면 안 보인다
        for i in ("now", "warns", "question", "qa_list", "counts", "stt_msg", "notice", "edit_msg", "export_msg", "status", "usage", "n_out", "play", "file", "cls", "cls_note",
                  "sentences", "text_ai", "text_ask", "text_go", "text_stop", "text_export", "text_msg", "text_rows"):
            self.assertIn(f'id="{i}"', self.page)
            self.assertNotIn(f'id="{i}"', folded)

    def test_rarely_used_settings(self):  # LC-58
        rare = re.search(r'(?s)<details id="d_rare">(.*?)</details>', self.page)[1]
        for i in ("edit", "e_start", "wav", "fix", "m_fix", "ctx", "m_context"):
            self.assertIn(f'id="{i}"', rare)
        for i in ("ai", "m_judge", "m_qa"):
            self.assertNotIn(f'id="{i}"', rare)

    def test_every_element_the_script_uses_exists(self):
        used = set(re.findall(r'\$\("(\w+)"\)', self.page)) | {p + u for p in ("n_", "m_") for u in ("judge", "context", "fix", "qa")}
        self.assertEqual({i for i in used if f'id="{i}"' not in self.page}, set())
        self.assertIn('id="ai" checked', self.page)
        for state in live.STATES.values():
            self.assertIn(f'"{state}"', self.page)


if __name__ == "__main__":
    unittest.main()
