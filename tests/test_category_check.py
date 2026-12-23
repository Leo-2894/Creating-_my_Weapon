"""카테고리 확장 시험 도구(LC-56). 외부 호출 없음."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]
import category_check as cc  # noqa: E402
from app import judge  # noqa: E402


def call(*criteria, status=judge.VALID):
    return {"status": status, "criteria": list(criteria), "rtt_s": 1.0, "tokens": [100, 10]}


class TestCategoryCheck(unittest.TestCase):
    def test_data(self):
        rows, answers = cc.table(cc.DATA / "sentences.csv"), cc.table(cc.DATA / "answers.csv")
        self.assertEqual([r["id"] for r in rows], [r["id"] for r in answers])
        for category in ("화장품", "건강기능식품", "일반식품"):
            ids = {r["id"] for r in rows if r["category"] == category}
            mine = [r for r in answers if r["id"] in ids]
            self.assertEqual((len(mine), sum(r["label"] == "위반" for r in mine), sum(r["kind"] == "부정·인용·정정" for r in mine)), (16, 8, 3))
            known = {c["id"] for c in cc.criteria_of(category)}
            self.assertTrue(all(r["criterion"] in known if r["label"] == "위반" else not r["criterion"] for r in mine))
        info = [r["label"] for r in answers if r["kind"] == cc.INFO]
        self.assertEqual((info.count("위반"), info.count("정상")), (3, 3))
        words, text = cc.table(cc.DATA / "keywords.csv"), {r["id"]: r["text"] for r in rows}
        self.assertEqual((len(words), len({w["id"] for w in words})), (20, 10))
        self.assertTrue(all(w["word"] in text[w["id"]] for w in words))
        approved = {x["text"] for x in json.loads((cc.DATA / "criteria.json").read_text(encoding="utf-8"))["approved"]}
        self.assertEqual({r["approved"] for r in rows if r["category"] == cc.HEALTH}, approved)

    def test_nothing_changed_since_it_was_fixed(self):
        self.assertEqual(cc.hashes(), cc.FIXED)

    def test_prompt_changes_only_what_it_says(self):
        said = {"id": "7", "text": "발언 ID: 라이브커머스 화장품 방송"}  # 발언 안의 같은 말은 건드리지 않는다
        self.assertEqual(cc.build_prompt(said, "화장품"), judge.build_prompt(said, cc.criteria_of("화장품")))
        plain, full = cc.build_prompt(said, cc.HEALTH), cc.build_prompt(said, cc.HEALTH, "간 건강")
        self.assertEqual(full.replace("이 상품이 인정받은 기능성: 간 건강\n", ""), plain)
        self.assertIn("라이브커머스 건강기능식품 방송 발언을", plain)
        self.assertIn(f"발언: {said['text']}\n", plain)

    def test_items(self):
        items = cc.main_items(cc.table(cc.DATA / "sentences.csv"))
        self.assertEqual((len(items), len({cc.key(x) for x in items})), (192, 192))
        self.assertTrue(all(not x["approved"] for x in items if x["use"] == cc.WITHOUT))

    def test_grade(self):
        self.assertEqual(cc.majority([call("H01"), call(), call("H02")]), cc.WARN)
        self.assertEqual(cc.majority([call("H01"), call(), call(status="시간 초과")]), cc.NONE)
        rows = [{"id": i, "label": label, "kind": kind} for i, label, kind in (("1", "위반", cc.INFO), ("2", "위반", ""), ("3", "정상", ""), ("4", "정상", cc.INFO))]
        late = call(status="시간 초과")
        _, s = cc.grade(rows, {"1": [call()] * 3, "2": [late] * 3, "3": [call("H01"), call("H01"), call()], "4": [late] * 3})
        self.assertEqual((s["missed"], s["wrong"], s["no_answer"], s["split"]), (["1", "2"], ["3"], ["2", "4"], ["3"]))
        self.assertEqual((s["errors"], s["errors_info"], s["errors_other"], s["calls_no_answer"]), (4, 2, 2, 6))
        self.assertEqual([cc.conclusion(*x) for x in ((0, 2), (1, 2), (0, 3), (2, 0), (1, 3))],
                         ["더할 수 있다", "보류", *["이번에는 더하지 않는다"] * 3])

    def test_hour_usd(self):
        self.assertEqual(cc.hour_usd({"prompt_tokens": 1000, "completion_tokens": 100})["Ollama Cloud"], 0.239)  # 1140 x (0.00015 + 0.00006)

    def test_heard(self):
        self.assertTrue(cc.heard({"word": "오메가쓰리", "accept": "오메가3|오메가스리"}, "이 오메가 3로 바꾸세요."))
        self.assertTrue(cc.heard({"word": "혈당 조절", "accept": ""}, "혈당조절에"))
        self.assertFalse(cc.heard({"word": "쏘팔메토", "accept": "소팔메토"}, "소파 메토 열매"))

    def test_mock_run_and_limits(self):
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()):
            base = ["--mock", "--home", d, "--out", d]
            cc.main(["judge", *base])
            cc.main(["judge", *base])  # 다시 묻지 않는다
            cc.main(["score", *base])
            got = json.loads((Path(d) / "real-category-check.json").read_text(encoding="utf-8"))
            self.assertEqual((got["asked"], len(got["categories"]["일반식품"]["missed"])), (192, 8))
            with mock.patch.object(cc, "BUDGET", 191), self.assertRaises(SystemExit):
                cc.ask(mock.Mock(home=Path(d) / "new", dry_run=False, mock=True), cc.main_items(cc.table(cc.DATA / "sentences.csv")))
            self.assertFalse((Path(d) / "new").exists())
            with mock.patch.object(cc, "FIXED", {}), mock.patch.object(cc, "OllamaClient") as real, self.assertRaises(SystemExit):
                cc.main(["judge", "--home", str(Path(d) / "x")])
            real.assert_not_called()


if __name__ == "__main__":
    unittest.main()
