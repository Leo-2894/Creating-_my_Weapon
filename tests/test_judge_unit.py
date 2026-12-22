"""판정 단위 비교 도구(LC-42). 모의 Transcribe와 LLM만 쓴다."""
import collections
import argparse
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import judge_unit as ju  # noqa: E402
from app import judge  # noqa: E402
from lc import aws  # noqa: E402
from lc.compare import read_jsonl  # noqa: E402

TRUTH = [{"id": "S1", "label": "위반", "criterion": "C01", "kind": ju.WITH}, {"id": "S2", "label": "정상", "criterion": "", "kind": ju.NEG},
         {"id": "S3", "label": "위반", "criterion": "C02", "kind": ju.WITHOUT}, {"id": "S4", "label": "정상", "criterion": "", "kind": "인사·가격·배송·잡담"}]
SPANS = {"S1": [0.0, 3.0], "S2": [3.2, 6.0], "S3": [6.2, 9.0], "S4": [20.0, 22.0]}


def line(start, end, rules=(), at=None):
    return ju.Line(int(start * 1000), start, end, f"{start}초", at if at is not None else end + 1, list(rules))


def unit(lines, found=(), rtt=1.0, status=judge.VALID):
    u = ju.Unit(lines, max(x.at for x in lines))
    return u, {"status": status, "criteria": list(found), "rtt_s": rtt, "tokens": [100, 10]}


def graded(*pairs, least=ju.TOUCH_S):
    ju.answer([u for u, _ in pairs], {("단위", *u.key): call for u, call in pairs})
    return ju.grade([u for u, _ in pairs], TRUTH, SPANS, least)


class Grade(unittest.TestCase):
    def test_counts(self):
        s, rows = graded(unit([line(0.1, 1.5)]), unit([line(1.5, 2.9, [("C01", "치료")])]), unit([line(3.3, 5.9)], ["C01"]), unit([line(6.3, 8.9)]))
        self.assertEqual((s["missed"], s["missed_without_rule_word"], s["missed_by_llm"], s["missed_if_rule_only_to_llm"]), (1, 1, 2, 1))
        self.assertEqual((s["wrong_llm_warnings"], s["wrong_llm_sentences"], s["wrong_llm_neg_warnings"], s["mixed_units"]), (1, 1, 1, 0))
        self.assertEqual((s["no_caption"], s["llm_calls"], s["llm_calls_if_rule_only"], s["prompt_tokens"]), (1, 4, 1, 400))
        self.assertEqual([r["llm_s"] is None for r in rows], [False, False, False, True])

    def test_a_unit_over_a_violation_and_a_normal_sentence_counts_only_as_caught(self):
        s, _ = graded(unit([line(0.1, 2.9), line(3.3, 5.9)], ["C01"]), unit([line(6.3, 8.9)], ["C02"]))
        self.assertEqual((s["missed"], s["wrong_llm_warnings"], s["mixed_units"], s["mixed_units_warned"]), (0, 0, 1, 1))

    def test_a_slightly_shifted_line_does_not_touch_its_neighbour(self):
        pair = lambda: unit([line(3.2, 6.3)], ["C01"])  # 옆 문장(6.2초부터)에 0.1초 걸친다
        self.assertEqual(graded(pair())[0]["wrong_llm_warnings"], 1)
        self.assertEqual(graded(pair(), least=0.0)[0]["wrong_llm_warnings"], 0)

    def test_no_answer_is_counted_apart_and_never_hidden_from_p95(self):
        late = unit([line(6.3, 8.9)], ["C02"], rtt=5.1)  # 답은 왔지만 엔진의 5초 기한을 넘었다
        s, _ = graded(unit([line(0.1, 2.9)], status="오류"), late)
        self.assertEqual((s["no_answer"], s["missed"], s["missed_no_answer"]), (2, 2, 2))
        self.assertIsInstance(s["llm_p95_ms"], str)
        self.assertFalse(ju.checks(s, s)["3 LLM까지 p95 5초"])

    def test_only_three_calls_run_at_once(self):
        pairs = [unit([line(i, i + 0.5, at=30.0)], rtt=2.0) for i in range(4)]
        graded(*pairs)
        self.assertEqual(sorted(u.done for u, _ in pairs), [32.0, 32.0, 32.0, 34.0])

    def test_checks_do_not_bend(self):
        a = {"missed": 3, "wrong_llm_warnings": 2, "wrong_llm_sentences": 2, "llm_p95_ms": 4000.0}
        self.assertTrue(all(ju.checks(a, {**a, "llm_p95_ms": 5000.0}).values()))
        for bad in ({"missed": 4}, {"wrong_llm_warnings": 3}, {"wrong_llm_sentences": 3}, {"llm_p95_ms": 5000.1}):
            self.assertEqual(sum(ju.checks(a, {**a, **bad}).values()), 2, bad)


class Answers(unittest.TestCase):
    def test_two_hundred_sentences_with_the_agreed_mix(self):
        rows, criteria = ju.sentences(ju.SENTENCES), ju.load("criteria.json")["criteria"]
        for f in ju.SENTENCES.iterdir():
            self.assertIn("채점 전용. 학습에 쓰지 말 것", f.read_text(encoding="utf-8-sig").splitlines()[0])
        kinds = collections.Counter(r["kind"] for r in rows)
        self.assertEqual((len(rows), kinds[ju.WITH], kinds[ju.WITHOUT], kinds[ju.NEG], sum(r["label"] == "위반" for r in rows)), (200, 35, 35, 40, 70))
        self.assertEqual(set(collections.Counter(r["criterion"] for r in rows if r["label"] == "위반").values()), {10})
        for r in rows:
            if r["kind"] in (ju.WITH, ju.WITHOUT):
                self.assertEqual(bool(judge.rule_hits(r["text"], criteria)), r["kind"] == ju.WITH, r["id"])


class Tool(unittest.TestCase):
    def run_tool(self, d, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ju.main([*args, "--home", f"{d}/h", "--sentences", d, "--out", f"{d}/out"])
        return out.getvalue()

    def make(self, d):
        clips = [b"\x10\x27" * 16000 * 3] * 6
        pcm, spans = ju.lay(clips)
        (Path(d) / "h").mkdir()
        ju.write_wav(Path(d) / "h" / "voice.wav", pcm)
        (Path(d) / "h" / "spans.json").write_text(json.dumps({f"S{i}": s for i, s in enumerate(spans)}), encoding="utf-8")
        head = "# 채점 전용. 학습에 쓰지 말 것\n"
        (Path(d) / "sentences.csv").write_text(head + "id,text\n" + "".join(f"S{i},문장 {i} 치료\n" for i in range(6)), encoding="utf-8-sig")
        (Path(d) / "answers-a.csv").write_text(
            head + "id,label,criterion,kind\n" + "".join(f"S{i},위반,C01,{ju.WITH}\n" if i % 2 else f"S{i},정상,,{ju.NEG}\n" for i in range(6)), encoding="utf-8-sig")

    def test_mock_from_sound_to_the_same_numbers_twice(self):
        with tempfile.TemporaryDirectory() as d:
            self.make(d)
            self.run_tool(d, "send", "--mock")
            with self.assertRaisesRegex(SystemExit, "이미 보낸"):
                self.run_tool(d, "send", "--mock")
            log = Path(d) / "h" / "calls.jsonl"
            self.assertIn("물을 글", self.run_tool(d, "judge", "--mock", "--dry-run"))
            self.assertFalse(log.exists())
            self.run_tool(d, "judge", "--mock")
            asked = log.read_bytes()
            self.run_tool(d, "judge", "--mock")  # 이미 물은 것은 다시 묻지 않는다
            self.assertEqual(log.read_bytes(), asked)
            self.run_tool(d, "recheck", "--mock")
            files = [Path(d) / "out" / f"real-judge-unit{x}" for x in ("-sentences.csv", "-methods.csv", ".json")]
            self.run_tool(d, "score")
            first = [f.read_bytes() for f in files]
            self.run_tool(d, "score")
            self.assertEqual([f.read_bytes() for f in files], first)
            s = json.loads(first[2])
            self.assertEqual(s["methods"]["ㄱ"]["lines"], s["methods"]["ㄴ"]["lines"])  # 빠지거나 겹친 줄이 없다
            self.assertLess(s["methods"]["ㄴ"]["units"], s["methods"]["ㄱ"]["units"])
            self.assertEqual(s["llm_asked"], sum(r["kind"] == "ask" for r in read_jsonl(log)))

    def test_over_the_limit_nothing_is_asked(self):
        with tempfile.TemporaryDirectory() as d:
            self.make(d)
            self.run_tool(d, "send", "--mock")
            with mock.patch.object(ju, "BUDGET", 3), mock.patch.object(judge, "judge") as call, self.assertRaisesRegex(SystemExit, "한도"):
                self.run_tool(d, "judge", "--mock")
            call.assert_not_called()
            self.assertFalse((Path(d) / "h" / "calls.jsonl").exists())

    def test_asking_stops_while_the_model_cannot_be_reached(self):
        with tempfile.TemporaryDirectory() as d:
            a = argparse.Namespace(home=Path(d), dry_run=False, mock=True)
            with mock.patch.object(ju.MockClient, "complete", return_value=ju.judge.CallResult(ju.UNREACHABLE)) as call, self.assertRaisesRegex(SystemExit, "멈췄다"):
                self.quiet(a)
            self.assertLessEqual(call.call_count, ju.DOWN + ju.LLM_PARALLEL)

    def quiet(self, a):
        with contextlib.redirect_stdout(io.StringIO()):
            ju.ask(a, "단위", [(i, "가") for i in range(40)], ju.load("criteria.json")["criteria"], 100)

    def test_a_question_without_an_answer_is_not_asked_again(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "calls.jsonl").write_text(json.dumps({"kind": "ask", "use": "단위", "id": 1, "text": "가"}) + "\n", encoding="utf-8")
            self.assertEqual(ju.answers(Path(d))["단위", 1, "가"]["status"], "오류")

    def test_sound_over_the_daily_limit_is_not_sent(self):
        with tempfile.TemporaryDirectory() as d:
            self.make(d)
            with mock.patch.object(aws.Service, "connect") as connect, self.assertRaisesRegex(SystemExit, "보내지 않는다"):
                self.run_tool(d, "send", "--aws-profile", "x", "--aws-usage-file", f"{d}/u.json", "--reserve-s", "5990")
            connect.assert_not_called()
            self.assertFalse((Path(d) / "h" / "stt.jsonl").exists())


if __name__ == "__main__":
    unittest.main()
