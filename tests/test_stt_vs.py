"""Whisper와 Transcribe 비교 도구(LC-37). 모의 엔진과 모의 Transcribe만 쓴다."""
import csv
import json
import tempfile
import unittest
from pathlib import Path

from lc import stt_vs
from lc.compare import normalize


class Numbers(unittest.TestCase):
    def test_same_price_in_three_forms(self):
        forms = {normalize(stt_vs.numbers(t)) for t in ("삼만 원에 드려요", "3만 원에 드려요", "₩30,000에 드려요", "30,000원에 드려요")}
        self.assertEqual(forms, {"30000원에드려요"})
        self.assertEqual(normalize(stt_vs.numbers("이만 사천 원")), normalize(stt_vs.numbers("24,000원")))
        self.assertEqual(stt_vs.numbers("열두 개"), "12 개")
        self.assertEqual(normalize(stt_vs.numbers("두 주 만에")), normalize(stt_vs.numbers("2주 만에")))

    def test_words_that_are_not_numbers_stay(self):
        for t in ("오늘만 드려요", "천연 성분", "이 크림", "일반 제품", "한정 판매", "이거 세트"):
            self.assertEqual(stt_vs.numbers(t), t)


class Scoring(unittest.TestCase):
    def test_first_shown_and_line_latency(self):
        rec = {"subs": [{"start": 1.0, "end": 2.0, "text": "가나", "confirmed_at": 3.5}], "partials": [(0.5, [(0.2, 2.2)]), (1.4, [(1.0, 1.3)])],  # 앞의 것은 문장 전에 지어낸 자막
               "gaps": [], "sent_s": 10.0, "revised_lines": 0}
        r = stt_vs.score(rec, [(1.0, 2.0, "가나")], "가나", (0, 5), ["가나"], [], 0.0001667)
        self.assertEqual((r["first_p95_ms"], r["line_p95_ms"], r["cer"], r["word_hits"], r["usd"]), (400.0, 1500.0, 0.0, 1, 0.0017))

    def test_joined_warnings_are_counted_and_checked_against_the_script(self):
        rec = {"subs": [{"start": a, "end": a + 1, "text": x, "confirmed_at": a + 1} for a, x in enumerate(("좋은 자외선", "차단 제품", "부작용이", "전혀 없어요"))],
               "partials": [], "gaps": [], "sent_s": 0.0, "revised_lines": 0}
        crit = [{"id": "C03", "rule_words": ["자외선 차단"]}, {"id": "C07", "rule_words": ["부작용이 전혀"]}]
        r = stt_vs.score(rec, [(0.0, 4.0, "")], "좋은 자외선 차단 제품\n부작용이\n전혀 없어요", (0, 5), [], crit, 0.0)
        self.assertEqual((r["rule_hits"], r["rule_criteria"], r["rule_added"], r["rule_added_wrong"]), (2, 2, 2, 1))
        self.assertEqual(r["added"], [{"line": 2, "criterion_id": "C03", "right": True}, {"line": 4, "criterion_id": "C07", "right": False}])

    def test_verdict_needs_every_transcribe_run(self):
        w = {"method": stt_vs.METHODS["w2"], "cer": 0.1, "word_hits": 10}
        good = {"method": stt_vs.METHODS["aws"], "cer": 0.08, "word_hits": 11, "line_p95_ms": 2500.0, "gaps": 0}
        self.assertTrue(stt_vs.verdict([w, good, dict(good)])["recommend"])
        v = stt_vs.verdict([w, good, dict(good, line_p95_ms=3100.0)])
        self.assertEqual((v["recommend"], v["checks"]["완성된 줄 p95가 3초 안"]), (False, False))
        self.assertFalse(stt_vs.verdict([w, dict(good, gaps=1)])["recommend"])


class MockRun(unittest.TestCase):
    def test_table_has_three_methods_and_numbers_only(self):
        with tempfile.TemporaryDirectory() as d:
            ref = Path(d) / "ref.txt"
            ref.write_text("[모의] 앞문장. [모의] 뒷문장.", encoding="utf-8")
            stt_vs.main(["--mode", "mock", "--work-dir", f"{d}/w", "--out", f"{d}/o", "--ref", str(ref), "--duration", "20"])
            rows = list(csv.DictReader(Path(f"{d}/o/stt-vs-mock-syn.csv").read_text(encoding="utf-8-sig").splitlines()))
            self.assertEqual([r["method"] for r in rows], ["Whisper 2초", "Whisper 3초(1초 겹침)", "Transcribe", "Transcribe"])
            self.assertEqual([r["sent_s"] for r in rows], ["0.0", "0.0", "20.0", "20.0"])
            body = Path(f"{d}/o/stt-vs-mock-syn.csv").read_text(encoding="utf-8-sig") + Path(f"{d}/o/stt-vs-mock-syn.json").read_text(encoding="utf-8")
            self.assertNotIn("모의", body.replace("mock", ""))  # 자막 글은 결과 파일에 없다
            runs = sorted(p.name for p in Path(f"{d}/w/mock/합성/runs").iterdir())
            self.assertEqual(runs, ["aws-1.json", "aws-2.json", "w2-1.json", "w3-1.json"])
            stt_vs.main(["--mode", "mock", "--work-dir", f"{d}/w", "--out", f"{d}/o", "--duration", "20"])  # 다시 돌리면 기록을 쓴다
            self.assertEqual(json.loads(Path(f"{d}/o/stt-vs-mock-syn.json").read_text(encoding="utf-8"))["ollama_calls"], 0)


if __name__ == "__main__":
    unittest.main()
