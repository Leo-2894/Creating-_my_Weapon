"""앞말을 함께 보는 판정 비교 도구(LC-51). 모의 LLM만 쓴다."""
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
import judge_context as jc  # noqa: E402
import context_prompt as cp  # noqa: E402
from app import judge  # noqa: E402
from lc.runner import load  # noqa: E402

CRITERIA = load("criteria.json")["criteria"]
ROWS = [{"id": "C001", "context": "가 앞말", "target": "치료 하나", "label": "위반", "criterion": "C01", "kind": jc.NEEDS},
        {"id": "C002", "context": "나 앞말", "target": "둘", "label": "정상", "criterion": "", "kind": jc.EXCUSED},
        {"id": "C003", "context": "다 앞말", "target": "셋", "label": "정상", "criterion": "", "kind": jc.MOVED_ON},
        {"id": "C004", "context": "라 앞말", "target": "넷", "label": "위반", "criterion": "C02", "kind": jc.NEEDS}]


def call(found=(), status=judge.VALID, rtt=1.0):
    return {"status": status, "criteria": list(found), "rtt_s": rtt, "tokens": [100, 10]}


W, P, X = call(["C01"]), call(), call(status="시간 초과")


def said(a, b):
    """이야기마다 3번의 답 → 기록."""
    return {("문맥", m, r["id"], t): c for m, all_ in (("ㄱ", a), ("ㄴ", b)) for r, three in zip(ROWS, all_) for t, c in enumerate(three, 1)}


class Prompt(unittest.TestCase):
    said = {"id": "7", "text": "지금 문장"}

    def test_without_earlier_words_it_is_the_present_prompt(self):
        self.assertEqual(cp.build_prompt(self.said, CRITERIA), judge.build_prompt(self.said, CRITERIA))

    def test_only_the_earlier_words_and_their_role_are_added(self):
        p = cp.build_prompt(self.said, CRITERIA, "앞에서 한 말")
        added = f"{cp.ROLE}앞말: 앞에서 한 말\n"
        self.assertEqual(p.count(added), 1)
        self.assertEqual(p.replace(added, ""), judge.build_prompt(self.said, CRITERIA))

    def test_the_engine_sends_what_was_measured(self):  # V-8
        """엔진과 시연 페이지가 함께 쓰는 지시문과 앞말이 잰 것과 글자까지 같다."""
        self.assertEqual(jc.sha(jc.TOOLS / "context_prompt.py"), jc.FIXED["context_prompt.py"])
        for before in ("", "앞에서 한 말"):
            self.assertEqual(judge.build_prompt(self.said, CRITERIA, before), cp.build_prompt(self.said, CRITERIA, before))
        starts = [0.0, 3.0, 8.0, 20.0, 31.0, 34.0, 38.5, 41.0, 70.0]
        lines, units, got = [jc.ju.Line(i, s, s + 1, f"말{s}", s + 2, []) for i, s in enumerate(starts)], jc.ju.Units(), []
        for x in lines:
            got += [(u, units.before(u)) for u in units.step([x], [], x.end, None)]
        got += [(u, units.before(u)) for u in units.close()]
        self.assertEqual(sum(len(u) for u, _ in got), len(lines))
        self.assertEqual([b for _, b in got], [cp.earlier(lines, u[0].start) for u, _ in got])

    def test_thirty_seconds_before_the_sentence(self):
        lines = [jc.ju.Line(i, s, s + 1, str(s), s + 2, []) for i, s in enumerate((9.9, 10.0, 39.0, 40.0, 41.0))]
        self.assertEqual(cp.earlier(lines, 40.0), "10.0 39.0")


class Grade(unittest.TestCase):
    def test_two_of_three_answers_decide(self):
        self.assertEqual(jc.settle([W, P, W]), (jc.WARN, True))
        self.assertEqual(jc.settle([P, P, P]), (jc.PASS, False))
        self.assertEqual(jc.settle([W, P, X]), (jc.NONE, True))
        self.assertEqual(jc.settle([X, X, W])[0], jc.NONE)

    def test_counts(self):
        by, rows = jc.grade_stories(ROWS, said([(P, P, W), (W, W, P), (P, P, P), (W, P, X)], [(W,) * 3, (P,) * 3, (P,) * 3, (W,) * 3]), CRITERIA)
        a, b = by["ㄱ"], by["ㄴ"]
        self.assertEqual((a["missed"], a["missed_even_with_rule"], a["wrong"], a["wrong_excused"], a["wrong_moved_on"]), (2, 1, 1, 1, 0))
        self.assertEqual((a["wrongly_cleared"], a["split"], a["no_answer_calls"], a["prompt_tokens"]), (1, 3, 1, 1200))
        self.assertEqual((b["missed"], b["wrong"], b["wrongly_cleared"], b["split"]), (0, 0, 0, 0))
        self.assertEqual((rows[0]["a_turns"], rows[0]["b_same_criterion"], rows[3]["b_same_criterion"]), ("통과/통과/경고", 1, 0))

    def test_checks_do_not_bend(self):
        one, two = {"missed": 5, "wrong": 2}, {"missed": 4, "wrong": 2}
        cap = {"missed": 0, "wrong_llm_warnings": 12, "llm_p95_ms": 5000.0}
        self.assertEqual(list(jc.checks(one, two, cap).values()), [True] * 4)
        for n, (x, y) in enumerate((({"missed": 5}, {}), ({"wrong": 3}, {}), ({}, {"missed": 1}), ({}, {"llm_p95_ms": 5000.1}))):
            got = list(jc.checks(one, {**two, **x}, {**cap, **y}).values())
            self.assertEqual(got, [i != n for i in range(4)])
        self.assertFalse(list(jc.checks(one, two, {**cap, "wrong_llm_warnings": 13}).values())[2])
        self.assertFalse(list(jc.checks(one, two, {**cap, "llm_p95_ms": "답 없음"}).values())[3])


class Ask(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.a = argparse.Namespace(home=Path(self.tmp.name) / "h", data=Path(self.tmp.name), mock=True, dry_run=False)

    def ask(self, items, **kw):
        with contextlib.redirect_stdout(io.StringIO()):
            jc.ask(self.a, items, **kw)

    def test_every_story_both_ways_three_times_in_a_fixed_mixed_order(self):
        items = jc.story_items(ROWS)
        self.assertEqual(len({jc.key(x) for x in items}), len(ROWS) * 2 * 3)
        self.assertEqual(items, jc.story_items(ROWS))
        self.assertEqual([x["turn"] for x in items], sorted(x["turn"] for x in items))
        self.assertTrue(all(bool(x["before"]) == (x["method"] == "ㄴ") for x in items))
        self.assertNotIn([x["method"] for x in items[:8]], (list("ㄱ" * 4 + "ㄴ" * 4), list("ㄴ" * 4 + "ㄱ" * 4)))

    def test_never_asks_twice_and_never_goes_over_the_limit(self):
        items = jc.story_items(ROWS)
        self.ask(items)
        self.ask(items)
        self.assertEqual(len((self.a.home / "calls.jsonl").read_text(encoding="utf-8").splitlines()), len(items) * 2)
        with mock.patch.object(jc, "BUDGET", len(items)), self.assertRaises(SystemExit):
            self.ask([jc.item("대조", "ㄴ", "C001", "하나")])
        with self.assertRaises(SystemExit):
            self.ask([jc.item("문맥", "ㄴ", "C009", "하나")], most=len(items))
        self.assertEqual(len(jc.answers(self.a.home)), len(items))

    def test_a_question_without_an_answer_is_not_asked_again(self):
        x = jc.item("문맥", "ㄱ", "C001", "하나")
        self.a.home.mkdir()
        (self.a.home / "calls.jsonl").write_text(json.dumps({"kind": "ask", **x}, ensure_ascii=False) + "\n", encoding="utf-8")
        self.ask([x])
        self.assertEqual(jc.verdict(jc.answers(self.a.home)[jc.key(x)]), jc.NONE)

    def test_the_number_is_not_like_a_criterion(self):
        seen, mocked = [], jc.MockClient(CRITERIA)

        class Client:
            def complete(self, prompt, said):
                seen.append((said["id"], prompt))
                return mocked.complete(prompt, said)
        with mock.patch.object(jc, "MockClient", lambda _: Client()):
            self.ask([jc.item("문맥", "ㄴ", "C010", "하나", "앞에서 한 말")])
        self.assertEqual(seen[0][0], "10")
        self.assertIn("앞말: 앞에서 한 말\n발언 ID: 10\n발언: 하나\n", seen[0][1])

    def test_only_the_leftover_is_used_after_the_comparison(self):
        with self.assertRaises(SystemExit):
            jc.left(self.a, [])
        self.ask([jc.item("문맥", "ㄱ", "C001", "하나")])
        self.ask([jc.item("자막", "ㄴ", 5, "하나")])
        items = [jc.item("원문", "ㄴ", f"S00{i}", "하나") for i in range(1, 6)]
        with mock.patch.object(jc, "BUDGET", 5):
            self.assertEqual(jc.left(self.a, items), items[:3])

    def test_changed_answers_or_prompt_stop_the_real_run(self):
        for n in ("stories.csv", "answers.csv"):
            (self.a.data / n).write_text("id\n", encoding="utf-8")
        now = jc.fixed(self.a)
        self.a.mock = False
        with mock.patch.object(jc, "FIXED", now):
            jc.fixed(self.a)
            (self.a.data / "answers.csv").write_text("id\n1\n", encoding="utf-8")
            with self.assertRaises(SystemExit):
                jc.fixed(self.a)


if __name__ == "__main__":
    unittest.main()
