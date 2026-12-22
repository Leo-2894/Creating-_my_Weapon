"""Transcribe 시간 측정 도구(LC-39). 모의 Transcribe만 쓴다."""
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import stt_timing as st  # noqa: E402
from app import transcribe as tr  # noqa: E402
from lc import aws  # noqa: E402
from lc.compare import read_jsonl  # noqa: E402


def result(rid, words, partial=True):
    """words: (시작, 끝, 글, 안정)"""
    return {"ResultId": rid, "IsPartial": partial, "Alternatives": [{"Items": [
        {"StartTime": s, "EndTime": e, "Content": x, "Type": "pronunciation", "Stable": ok} for s, e, x, ok in words]}]}


EVENTS = [["login", 0.2, 0.2], ["connect", 0.3, 0.3],
          ["result", 1.0, result("a", [(0.2, 0.8, "좋은", False)]), 0.0], ["tick", 1.0, 1.0], ["take", 1.0, []],
          ["result", 2.4, result("a", [(0.2, 0.8, "좋은", True), (1.0, 1.6, "크림", False)]), 0.0], ["tick", 2.4, 2.4], ["take", 2.4, []],
          ["result", 3.4, result("a", [(0.2, 0.8, "좋은", True), (1.0, 1.6, "크림", True)]), 0.0], ["tick", 3.4, 3.4], ["take", 3.4, []],
          ["result", 5.0, result("a", [(0.2, 0.8, "좋은", True), (1.0, 1.6, "그림", True), (4.0, 4.4, "세일", False)], partial=False), 0.0], ["take", 5.0, []]]


class Replay(unittest.TestCase):
    def test_three_methods_on_the_same_record(self):
        got = {}
        for m, make in st.MAKE.items():
            lines = make()
            got[m] = ([(x["text"], x["confirmed_at"]) for x in st.replay(EVENTS, lines)[0]], len(lines.revised))
        self.assertEqual(got["ㄱ"], ([("좋은 그림 세일", 5.0)], 0))
        self.assertEqual(got["ㄴ"], ([("좋은 크림", 3.4), ("세일", 5.0)], 1))
        self.assertEqual(got["ㄷ"], ([("좋은", 2.4), ("크림", 3.4), ("세일", 5.0)], 1))

    def test_stage_times(self):
        s = st.stages(EVENTS, {}, [(0.0, 2.0, ""), (3.9, 4.5, ""), (8.0, 9.0, "")], st.replay(EVENTS, tr.Lines())[0])
        self.assertEqual((s["② 첫 글자"]["n"], s["② 첫 글자"]["missing"], s["② 첫 글자"]["max_ms"]), (2, 1, 1100.0))
        self.assertEqual((s["③ 단어 확정"]["n"], s["③ 단어 확정"]["missing"], s["③ 단어 확정"]["p50_ms"]), (2, 1, 1600.0))
        self.assertEqual(s["① 연결"]["p50_ms"], 100.0)  # 로그인 정보 0.2초는 뺀다
        self.assertEqual((s["④ 줄 완성(문장 끝부터)"]["max_ms"], s["④ 줄 완성(문장 끝부터)"]["missing"]), (1400.0, 1))

    def test_screen_record_moves_to_file_time(self):
        end = {"screen": {"sync": [[100.0 + p, p] for p in range(5)], "pressed": 99.0, "draws": [{"id": 1, "painted": 103.65}]}, "positions": [[0.5, 0.6], [1.0, 1.1]]}
        moved, offset = st.to_file_time([[k, t + 100.0, *a] for k, t, *a in EVENTS], end)
        subs = st.replay(moved, tr.Lines())[0]
        self.assertAlmostEqual(offset, 100.0)
        self.assertAlmostEqual(subs[0]["start"], 0.3)
        s = st.stages(moved, end, [(0.0, 2.0, "")], subs, (offset, end["screen"]))
        self.assertEqual((s["① 연결"]["p50_ms"], s["⑤ 화면 표시"]["p50_ms"], s["⑤ 화면 표시"]["missing"]), (1100.0, 250.0, 1))


class Sending(unittest.TestCase):
    def run_send(self, d, name, *extra):
        st.main(["send", "--name", name, "--home", f"{d}/h", *extra])

    def test_record_replays_to_the_same_lines_and_is_never_sent_twice(self):
        with tempfile.TemporaryDirectory() as d:
            for name in ("syn-0.1", "syn-0.5"):
                self.run_send(d, name, "--mock")
                events = read_jsonl(Path(d) / "h" / "runs" / f"{name}.jsonl")
                again, lived = st.replay(events, tr.Lines())
                self.assertTrue(lived)
                self.assertEqual(again, lived)
                self.assertEqual(events[-1][2]["sent_s"], 20.0)
                with self.assertRaises(SystemExit):
                    self.run_send(d, name, "--mock")
            self.assertEqual(st.budget(Path(d) / "h"), 40.0)
            self.assertLessEqual(len([e for e in events if e[0] == "take"]), 20 / 0.5 * 3 + 1)

    def test_recording_is_not_sent_without_the_opt_out(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(sys.modules, {"faster_whisper": mock.MagicMock()}) as mods, \
                mock.patch.object(st, "opted_out", return_value=False), mock.patch.object(aws.Service, "connect") as connect:
            pcm = mods["faster_whisper"].decode_audio.return_value.clip.return_value.__mul__.return_value.astype.return_value
            pcm.tobytes.return_value = b"\0\0" * 16000
            with self.assertRaisesRegex(SystemExit, "사용 거부"):
                self.run_send(d, "rec-0.1", "--aws-profile", "x", "--aws-usage-file", f"{d}/u.json")
            connect.assert_not_called()
            self.assertFalse((Path(d) / "h" / "runs").exists())

    def test_opt_out_answers(self):
        def ask(services, code=0):
            body = json.dumps({"EffectivePolicy": {"PolicyContent": json.dumps({"services": services})}})
            return st.opted_out("x", lambda *a, **k: types.SimpleNamespace(returncode=code, stdout=body))
        out, on = {"opt_out_policy": "optOut"}, {"opt_out_policy": "optIn"}
        self.assertEqual([ask({"transcribe": out}), ask({"default": out}), ask({"default": out, "transcribe": on}), ask({}), ask({"transcribe": out}, 1)],
                         [True, True, False, False, False])
        self.assertFalse(st.opted_out("x", lambda *a, **k: types.SimpleNamespace(returncode=254, stdout="")))


class Choice(unittest.TestCase):
    @staticmethod
    def table(p95, **over):
        row = lambda m, v: {"chars_pct": 90.0, "word_hits": 21, "word_total": 29, "line_p95_ms": v, "rule_criteria": 7, "rule_wrong": 0, "missed": 2, "sentences": 134, **over.get(m, {})}
        return {step: {s: {m: row(m, v) for m, v in zip(st.METHODS, vals)} for s in ("rec", "syn")} for step, vals in p95.items()}

    def test_fastest_wins_only_by_more_than_200ms(self):
        c = st.choose({**self.table({"0.1": (3500, 2000, 1800), "0.5": (3500, 2300, 2000)}), "화면": {"rec": {}}})  # 화면 기록은 고르는 데 쓰지 않는다
        self.assertEqual([c["steps"][s]["picked"] for s in ("0.1", "0.5")], ["ㄴ", "ㄷ"])
        self.assertFalse(c["steps"]["0.1"]["checks"]["ㄱ"]["2 시간"])
        self.assertEqual((c["send_step"], c["method"]), ("0.5", "ㄷ"))
        self.assertEqual(st.choose(self.table({"0.1": (3500, 2000, 1900), "0.5": (3500, 2301, 2200)}))["send_step"], "0.1")

    def test_nothing_passes(self):
        bad = {m: {"word_hits": 20} for m in st.METHODS}  # 29번 중 20번은 70%에 못 미친다
        c = st.choose(self.table({"0.1": (2000,) * 3, "0.5": (2000,) * 3}, **bad))
        self.assertEqual((c["send_step"], c["method"]), (None, None))
        self.assertFalse(st.checks(*[{"chars_pct": 90, "word_hits": 29, "word_total": 29, "line_p95_ms": "누락 포함 산출 불가(inf)", "rule_criteria": 7, "rule_wrong": 0, "missed": 9, "sentences": 134}] * 3)["2 시간"])


if __name__ == "__main__":
    unittest.main()
