"""확정 방식·정확도 비교(LC-10~LC-12). STT 엔진은 모의 객체, 실제 녹음·GPU·네트워크 없음."""
import contextlib
import csv
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from lc import compare, stt
from lc.runner import UNKNOWN


def run_main(*extra):
    out, work = tempfile.mkdtemp(), tempfile.mkdtemp()
    with contextlib.redirect_stdout(io.StringIO()):
        compare.main(["--mode", "mock", "--out", out, "--work-dir", work, *extra])
    csv_p = next(Path(out).glob("compare-*.csv"))
    rows = list(csv.DictReader(csv_p.open(encoding="utf-8-sig")))
    summary = json.loads(next(Path(out).glob("compare-summary-*.json")).read_text(encoding="utf-8"))
    return rows, summary, csv_p, Path(work)


class Sentences(unittest.TestCase):  # AC-2
    def test_split_inside_utterance(self):
        words = [(0.0, 0.5, " 안녕"), (0.5, 1.0, "하세요."), (1.2, 1.8, " 오늘"), (1.8, 2.4, " 방송?"), (2.5, 3.0, " 꼬리")]
        self.assertEqual(stt.sentences_from_words(words),
                         [(0.0, 1.0, "안녕하세요."), (1.2, 2.4, "오늘 방송?"), (2.5, 3.0, "꼬리")])

    def test_sentence_without_subtitle_is_missed_in_p95(self):
        clock = stt.VirtualClock()
        eng = stt.MockEngine(clock, 30.0, drop=[(8, 11)])
        sentences = stt.sentences_from_words(eng.words(0, 30))
        self.assertEqual(len(sentences), 2 * len(eng.speech))  # 발화마다 문장 두 개
        row, _ = compare.run_setting(eng, 30.0, sentences, 3.0, 0.5, real=False)
        self.assertEqual(row["sentence_missed"], 2)
        self.assertEqual(row["sentence_p95_ms"], "누락 포함 산출 불가(inf)")
        self.assertEqual(row["utterance_missed"], 1)


class Accuracy(unittest.TestCase):  # AC-3
    def test_cer_hand_computed(self):
        self.assertEqual(compare.cer("가나다라", "가나라"), 0.25)        # 삭제 1 / 4
        self.assertEqual(compare.cer("가나 다라.", "가 나마라"), 0.25)   # 치환 1 / 4, 띄어쓰기·부호 무시
        self.assertEqual(compare.cer("가나", "가나다라"), 1.0)           # 삽입 2 / 2
        self.assertIsNone(compare.cer("", "가"))

    def test_word_recall_hand_computed(self):
        # 합성 값만 쓴다(실제 단어 목록·자막과 무관). "가나 다"는 띄어 쓴 "가나다" 중복이라 한 번만 센다
        hits, total = compare.word_recall(["가나다", "라마", "바사아", "가나 다"],
                                          "가나다 라마 가나다", "가나다 라바")
        self.assertEqual((hits, total), (1, 3))  # 가나다 min(2,1)=1, 라마 min(1,0)=0, 바사아 0회

    def test_missing_reference_is_unknown_and_run_completes(self):
        rows, summary, _, _ = run_main("--ref", "없는/정답.txt", "--words", "없는/단어.txt")
        self.assertEqual(len(rows), 8)
        self.assertTrue(all(r["cer"] == UNKNOWN and r["word_recall"] == UNKNOWN for r in rows))
        self.assertEqual(summary["hint"], UNKNOWN)

    def test_reference_and_hint(self):
        with tempfile.TemporaryDirectory() as d:
            ref, words = Path(d, "ref.txt"), Path(d, "words.txt")
            ref.write_text("[모의] 자막\n", encoding="utf-8")
            words.write_text("자막\n모의\n", encoding="utf-8")
            rows, summary, _, _ = run_main("--ref", str(ref), "--words", str(words), "--hint")
        self.assertEqual(len(rows), 9)
        self.assertEqual(rows[-1]["hint"], "켬")
        self.assertTrue(all(r["cer"] != UNKNOWN for r in rows))
        self.assertEqual(summary["hint"]["setting"], summary["best"]["setting"] + "-hint")


class MockRunAndPrivacy(unittest.TestCase):  # AC-1, AC-4
    def test_mock_compare_rows_and_no_raw_text(self):
        rows, summary, csv_p, work = run_main()
        self.assertEqual([r["setting"] for r in rows][:2], ["buf2-sil0.3", "buf3-sil0.3"])
        self.assertTrue(all(r["mode"] == "모의" for r in rows))
        self.assertEqual(summary["ollama_calls"], 0)
        self.assertNotIn("[모의]", csv_p.read_text(encoding="utf-8-sig"))
        self.assertFalse(set(rows[0]) & {"text", "subtitle"})
        self.assertTrue((work / "mock" / "sentences.jsonl").exists())

    def test_reuse_saved_runs(self):
        out, work = tempfile.mkdtemp(), tempfile.mkdtemp()
        args = ["--mode", "mock", "--out", out, "--work-dir", work, "--buffers", "3", "--silences", "0.5"]
        log = io.StringIO()
        with contextlib.redirect_stdout(log):
            compare.main(args)
            compare.main(args)
        self.assertEqual(log.getvalue().count("저장분 사용"), 1)

    def test_gitignore_covers_compare_outputs(self):
        root = Path(__file__).resolve().parent.parent
        for path in ["results/compare-mock-1.csv", "results/compare-summary-real-1.json"]:
            self.assertEqual(subprocess.run(["git", "check-ignore", "-q", path], cwd=root).returncode, 0, path)


if __name__ == "__main__":
    unittest.main()
