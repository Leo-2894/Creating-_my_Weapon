"""정확도 시험(LC-23~LC-25). STT·AI는 모의 객체, 글은 합성 문장. 실제 녹음·GPU·네트워크 없음."""
import contextlib
import csv
import io
import json
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from lc import accuracy, export, judge, stt, truth
from lc.model_client import OK, TIMEOUT, UNREACHABLE, CallResult
from lc.runner import UNKNOWN, load

V, N, U, B = truth.VIOLATION, truth.NORMAL, truth.UNSURE, truth.BLANK
CRITERIA = load("criteria.json")["criteria"]


def span(start, end, label):
    return {"start": start, "end": end, "label": label}


def line(start, end, result="경고"):
    return {"start": start, "end": end, "result": result}


def quiet(fn, *a, **kw):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        r = fn(*a, **kw)
    return r, out.getvalue()


class ReadTruth(unittest.TestCase):  # AC-1
    HEAD = export.FIELDS

    def table(self, *rows, encoding="utf-8-sig", delimiter=","):
        buf = io.StringIO(newline="")
        w = csv.writer(buf, delimiter=delimiter)
        w.writerow(self.HEAD)
        for n, a, b, said, label in rows:
            w.writerow([n, a, b, "자막", "", "", "", "", "꺼짐", "", "", "", said, label])
        return buf.getvalue().encode(encoding)

    ROWS = [(1, "00:00.0", "00:02.0", "가나, 다", "위반"), (2, "00:02.0", "00:04.0", "라마", " 정상 "), (3, "00:04.0", "00:06.0", "바", "애매"),
            (4, "00:06.0", "00:08.0", "", ""), (5, "00:08.0", "00:10.0", "사", "위반?"),
            (7, "00:12.0", "00:13.0", "(없음)", "정상"), (8, "00:13.0", "00:14.0", "'=차", "정상")]

    def test_kinds_are_kept_apart(self):
        rows = truth.read_rows(self.table(*self.ROWS))
        self.assertEqual([r["label"] for r in rows], [V, N, U, B, truth.INVALID, N, N])
        self.assertEqual([r["text"] for r in rows], ["가나, 다", "라마", "바", None, "사", "", "=차"])  # 빈칸은 미채점, (없음)은 말 없음
        self.assertEqual(truth.counts(rows), {"rows": 7, "text_scored": 6, "text_blank": 1, "violation": 1, "normal": 3, "unsure": 1,
                                              "blank": 1, "invalid": 1})

    def test_files_saved_again_by_spreadsheet(self):
        want = truth.read_rows(self.table(*self.ROWS))
        for encoding, delimiter in (("cp949", ","), ("utf-8", ","), ("utf-16", "\t"), ("utf-8-sig", ";")):
            self.assertEqual(truth.read_rows(self.table(*self.ROWS, encoding=encoding, delimiter=delimiter)), want, encoding)
        tail = self.table(*self.ROWS) + (b"," * (len(self.HEAD) - 1) + b"\r\n") * 2  # 표 프로그램이 끝에 남긴 빈 행
        self.assertEqual(truth.read_rows(tail), want)
        self.assertEqual(truth.read_rows(self.table(*self.ROWS[::-1])), want)  # 줄 순서를 바꿔 저장해도 시각순으로 읽는다
        self.assertEqual([truth.seconds(x) for x in ("01:05.3", "0:01:05.30", "62:05.0", "1", "")], [65.3, 65.3, 3725.0, None, None])

    def test_changed_times_stop_scoring(self):
        # 표 프로그램이 시각을 시간 값으로 바꾼 합성 예. 소수점 아래가 그대로인 형식은 읽고, 하나라도 사라졌으면 채점하지 않는다
        row = lambda n, a, b: (n, a, b, "가", "정상")
        same = truth.read_rows(self.table(row(1, "01:05.3", "01:07.0")))
        for a, b in (("01:05.30", "01:07.00"), ("00:01:05.3", "00:01:07.0")):
            self.assertEqual(truth.read_rows(self.table(row(1, a, b))), same)
        for a, b in (("00:01:05", "00:01:07"), ("01:05", "01:07"), ("01:05.3", "01:07"), ("0.000755787037037037", "0.000775462962962963"),
                     ("오전 12:01:05", "오전 12:01:07"), ("01:05,3", "01:07,0"), ("", "01:07.0"), ("01:07.0", "01:05.3")):
            with self.assertRaisesRegex(ValueError, "1개다.줄 번호 7.*텍스트"):
                truth.read_rows(self.table(row(1, "00:01.0", "00:02.0"), row(7, a, b)))
        with tempfile.TemporaryDirectory() as d:  # 자료 확인 단계에서 바로 멈춘다
            folder = Path(d, "input", accuracy.REC1)
            folder.mkdir(parents=True)
            (folder / "a.wav").write_bytes(b"0")
            (folder / "b.csv").write_bytes(self.table(row(3, "00:01:05", "00:01:07")))
            with self.assertRaisesRegex(SystemExit, "줄 번호 3"):
                quiet(accuracy.main, ["--mode", "real", "--base", d])

    def test_wrong_files_say_why(self):
        with self.assertRaisesRegex(ValueError, "UTF-8 CSV"):
            truth.read_rows(b"PK\x03\x04")
        with self.assertRaisesRegex(ValueError, "맞는 대사"):
            truth.read_rows("줄 번호,시작,끝\n1,00:00.0,00:01.0\n".encode())

    def test_reads_what_the_page_writes(self):
        t = export.rows([{"id": 1, "start": 61.0, "end": 62.5, "text": "=가"}], [], [], {})
        t[0][-2:] = [t[0][3], "정상"]
        buf = io.StringIO(newline="")
        csv.writer(buf).writerows([export.FIELDS, *t])
        self.assertEqual(truth.read_rows(buf.getvalue().encode("utf-8-sig")),
                         [{"n": "1", "start": 61.0, "end": 62.5, "text": "=가", "label": N}])

    def test_material_folder_reports_counts(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(accuracy.load_material(Path(d) / "없음", accuracy.REC1, 180))
            Path(d, "a.wav").write_bytes(b"0")
            Path(d, "b.csv").write_bytes(self.table(*self.ROWS))
            m = accuracy.load_material(Path(d), accuracy.REC1, 10)
            text = accuracy.describe(accuracy.REC1, m)
            for part in ("5행", "채점 4, 미채점 1", "위반 1행(연속한 행을 묶으면 1건), 정상 1, 애매(제외) 1, 미채점 1, 잘못된 값 1", "2행은 쓰지 않는다", "든 줄: 5", "확인 불가"):
                self.assertIn(part, text)
            self.assertEqual(m["duration"], 10.0)
            Path(d, "c.ods").write_bytes(b"")
            with self.assertRaisesRegex(ValueError, "2개"):
                accuracy.load_material(Path(d), accuracy.REC1, 10)


class Scoring(unittest.TestCase):  # AC-2: 기대값은 손으로 계산했다
    def check(self, truths, lines, merge=False, **want):
        got = truth.score(truths, lines, merge)
        self.assertEqual({k: got[k] for k in want}, want)

    def test_line_across_violation_and_normal(self):
        # 위반 0~3초, 정상 3~6초. 자막 한 줄 2~5초에 경고 1건 → 위반을 찾았고(놓침 0) 맞은 경고다(잘못 울림 0)
        self.check([span(0, 3, V), span(3, 6, N)], [line(2, 5)], missed=0, missed_strict=1, false_alarms=0, warnings=1, mixed_warnings=1)
        self.check([span(0, 3, V), span(3, 6, N)], [line(0, 3), line(3, 6)], missed=0, missed_strict=0, false_alarms=1, warnings=2, mixed_warnings=0)
        # 위반에만 걸친 경고가 하나 더 있으면 '제외'로 세어도 찾은 것이다
        self.check([span(0, 3, V), span(3, 6, N)], [line(0, 2), line(2, 5)], missed=0, missed_strict=0, mixed_warnings=1)
        self.check([span(0, 3, V), span(3, 6, N)], [line(2, 5, "통과")], missed=1, false_alarms=0, warnings=0)

    def test_one_sentence_over_many_lines_counts_once(self):
        # 위반 0~6초가 세 줄로 나뉘고 두 줄에 경고 → 위반 1개를 한 번 찾음. 정상 6~10초의 두 줄에 경고 → 잘못 울린 경고 2건
        self.check([span(0, 6, V), span(6, 10, N)], [line(0, 2), line(2, 4, "통과"), line(4, 6), line(6, 8), line(8, 10)],
                   violations=1, missed=0, false_alarms=2, warnings=4)

    def test_one_line_over_two_violations(self):
        self.check([span(0, 2, V), span(2, 4, V), span(5, 6, V)], [line(0, 4)], violations=3, missed=1, false_alarms=0)

    def test_rounding_is_not_overlap(self):
        # 위반이 0~2.1초로 반올림돼 옆 줄 2.0~4.0과 0.1초 겹쳐 보인다 → 겹침이 아니다
        self.check([span(0, 2.1, V), span(2, 4, N)], [line(0, 2, "통과"), line(2.0, 4.0)], missed=1, false_alarms=1)
        self.check([span(0, 2.2, V), span(2.2, 4, N)], [line(2.0, 2.2)], missed=0, false_alarms=0)  # 0.2초 겹침

    def test_consecutive_violation_rows_are_one_in_recordings(self):
        # 위반 0~2·2~4, 정상 4~6, 위반 6~8, 미채점 8~10, 위반 10~12. 묶으면 3건(5행 중 위반 4행), 묶지 않으면 4건. 경고는 둘째 행과 10~12
        truths = [span(0, 2, V), span(2, 4, V), span(4, 6, N), span(6, 8, V), span(8, 10, B), span(10, 12, V)]
        lines = [line(0, 2, "통과"), line(2, 4), line(6, 8, "통과"), line(10, 12)]
        self.check(truths, lines, merge=True, violation_rows=4, violations=3, missed=1, missed_strict=1, false_alarms=0)
        self.check(truths, lines, violation_rows=4, violations=4, missed=2)

    def test_unsure_blank_and_outside(self):
        # 애매 0~2, 미채점 2~4, 정상 4~6. 경고 줄 넷: 애매, 미채점+정상, 정상, 어디에도 없음(8~9)
        self.check([span(0, 2, U), span(2, 4, B), span(4, 6, N)], [line(0, 2), line(3, 5), line(4.5, 6), line(8, 9)],
                   violations=0, normals=1, excluded_warnings=2, false_alarms=2, false_no_truth=1)

    def test_no_answer_is_counted_apart(self):
        self.check([span(0, 2, V), span(2, 4, V), span(4, 6, N)], [line(0, 2, "답 없음"), line(2, 4, "통과"), line(4, 6, "답 없음")],
                   missed=2, missed_no_answer=1, false_alarms=0, no_answer=2)
        # 겹친 줄 하나는 답 없음, 하나는 통과 → 놓쳤지만 답 없음 때문이 아니다. 겹친 줄이 아예 없어도 마찬가지다
        self.check([span(0, 4, V), span(6, 8, V)], [line(0, 2, "답 없음"), line(2, 4, "통과")], missed=2, missed_no_answer=0)

    def test_wrong_chars_skip_blank_rows(self):
        truths = [{"start": 0, "end": 2, "text": "가나 다."}, {"start": 2, "end": 4, "text": None}, {"start": 4, "end": 6, "text": "라마바"}]
        subs = [{"start": 4, "end": 6, "text": "라바"}, {"start": 0, "end": 2, "text": "가너다"}, {"start": 2, "end": 4, "text": "빼야 할 줄"}]
        ref, hyp = truth.ref_and_hyp(truths, subs)
        self.assertEqual(hyp, "가너다라바")
        self.assertEqual(truth.text_errors(ref, hyp), (2, 6))  # 나→너 1, 마 빠짐 1

    def test_align_script_sentences(self):
        words = [(1.0, 1.5, " 가나"), (1.5, 2.0, " 다라"), (4.0, 4.4, " 마버"), (4.4, 5.0, " 사아"), (9.0, 9.5, " 자차카")]
        got = truth.align(["가나 다라.", "마바 사아.", "전혀 읽지 않은 문장", "자차카"], words)
        self.assertEqual(got, [(1.0, 2.0), (4.0, 5.0), None, (9.0, 9.5)])


class Script(unittest.TestCase):
    def test_forty_sentences(self):
        with (accuracy.DATA / "accuracy_script.csv").open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        names = {c["id"]: c["name"] for c in CRITERIA}
        self.assertEqual((len(rows), len({r["ID"] for r in rows}), [int(r["순서"]) for r in rows]), (40, 40, list(range(1, 41))))
        self.assertEqual([sum(r["정답"] == x for r in rows) for x in (V, N)], [20, 20])
        self.assertGreaterEqual(sum(r["종류"] == "부정·인용" and r["정답"] == N for r in rows), 8)
        self.assertTrue(all(r["기준 이름"] == names.get(r["기준 ID"], "") and bool(r["기준 ID"]) == (r["정답"] == V) for r in rows))
        old = {u["id"]: u for u in load("script.json")["utterances"]}
        self.assertEqual({r["ID"]: r["문장"] for r in rows if r["ID"] in old}, {k: u["text"] for k, u in old.items()})


class Tagged(stt.MockEngine):
    """받아쓴 구간과 그때의 무음 기준을 적어 두는 모의 엔진."""

    def __init__(self, clock, duration, speech, cost):
        super().__init__(clock, duration, speech, cost=cost)
        self.log = []

    def set_min_silence(self, sec):
        self.silence = sec

    def transcribe(self, t0, t1):
        self.log.append((self.silence, t0, t1))
        return [(s, e, f"{self.silence}") for s, e, _ in super().transcribe(t0, t1)]


class Dual(unittest.TestCase):  # AC-3
    SPEECH = [(1.0, 4.2), (5.0, 17.0), (17.4, 19.0), (22.0, 29.5)]

    def run_dual(self, cost):
        clock = stt.VirtualClock()
        eng = Tagged(clock, 30.0, self.SPEECH, cost)
        fast, precise = stt.Track(eng, clock, [], 0.3, 2.0), stt.Track(eng, clock, [], 0.5, 10.0)
        stt.stream_dual(clock, 30.0, fast, precise)
        return eng, fast, precise

    def test_both_cover_all_speech_without_mixing(self):
        for cost in (0.05, 0.4):  # 0.4는 두 자막이 밀리는 경우
            eng, fast, precise = self.run_dual(cost)
            for track, silence in ((fast, 0.3), (precise, 0.5)):
                self.assertEqual({x["text"] for x in track.subs}, {str(silence)})
                for s, e in self.SPEECH:  # 말한 구간이 빈틈도 겹침도 없이 덮인다
                    parts = sorted((max(x["start"], s), min(x["end"], e)) for x in track.subs if x["end"] > s and x["start"] < e)
                    self.assertEqual((parts[0][0], parts[-1][1]), (s, e))
                    self.assertTrue(all(abs(a[1] - b[0]) < 1e-9 for a, b in zip(parts, parts[1:])))
            self.assertGreater(len(fast.subs), len(precise.subs))

    def test_fast_goes_first_and_precise_waits_when_late(self):
        eng, fast, precise = self.run_dual(0.05)
        alone, clock = [], stt.VirtualClock()
        stt.stream(Tagged(clock, 30.0, self.SPEECH, 0.05), 30.0, clock, alone, min_silence=0.3, max_buffer=2.0)
        self.assertEqual([(x["start"], x["end"]) for x in fast.subs], [(x["start"], x["end"]) for x in alone])
        at_end = [s for s, _, t1 in eng.log if t1 == 30.0]
        self.assertEqual(at_end, [0.3, 0.5])  # 같은 시각이면 빠른 자막 먼저
        clock = stt.VirtualClock()
        eng = Tagged(clock, 30.0, [(0.0, 30.0)], 0.8)  # 빠른 자막만으로도 밀린다
        fast, precise = stt.Track(eng, clock, [], 0.3, 2.0), stt.Track(eng, clock, [], 0.5, 10.0)
        stt.stream_dual(clock, 30.0, fast, precise)
        first = next(i for i, x in enumerate(eng.log) if x[0] == 0.5)
        self.assertGreaterEqual(first, 5)  # 밀리는 동안 정밀 자막은 기다린다
        self.assertEqual(precise.committed, 30.0)


class Fake:
    label = "시험"

    def __init__(self, status=OK):
        self.status, self.seen, self.lock = status, [], threading.Lock()

    def complete(self, prompt, u):
        with self.lock:
            self.seen.append((prompt, u))
        if self.status != OK:
            return CallResult(self.status, rtt_ms=5.0, detail="시험")
        return CallResult(OK, json.dumps({"utterance_id": u["id"], "violation_candidate": False, "criterion_ids": [], "explanation": ""}), 5.0, 10, 2)


def jobs(n):
    return [{"key": f"k{i}", "material": accuracy.SCRIPT, "source": accuracy.SRC_TEXT, "unit": accuracy.ONE, "line": i, "text": f"문장{i}", "context": ""}
            for i in range(1, n + 1)]


class Calls(unittest.TestCase):  # AC-5
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        (self.base / "work").mkdir()
        self.ledger = accuracy.Ledger(self.base / "ledger.jsonl", 700)

    def tearDown(self):
        self.tmp.cleanup()

    def judge(self, n, client, ledger=None, parallel=3):
        accuracy.judge_step(self.base, jobs(n), client, CRITERIA, ledger or self.ledger, parallel, 5.0, out=lambda *_: None)
        return [json.loads(x) for x in (self.base / "work" / "judgments.jsonl").read_text(encoding="utf-8").splitlines()]

    def test_every_call_counts_and_no_retry(self):
        fake = Fake()
        self.assertEqual(len(self.judge(10, fake)), 10)
        self.assertEqual((len(fake.seen), len(self.ledger.keys())), (10, 10))
        self.judge(10, fake)  # 다시 돌려도 끝난 줄은 부르지 않는다
        self.assertEqual(len(fake.seen), 10)

    def test_failed_and_interrupted_calls_are_not_repeated(self):
        fake = Fake(TIMEOUT)
        self.assertEqual({r["result"] for r in self.judge(3, fake)}, {accuracy.GAP})
        run_id = (self.base / "work" / "run-id.txt").read_text(encoding="utf-8")
        self.ledger.reserve(f"{run_id}|k4")  # 장부에 적고 부르다 중단된 줄
        rows = self.judge(5, fake)
        self.assertEqual((len(fake.seen), rows[3]["key"], rows[3]["call_status"]), (4, "k4", "중단"))
        self.assertEqual(len(self.ledger.keys()), 5)

    def test_plan_over_cap_calls_nothing(self):
        fake = Fake()
        small = accuracy.Ledger(self.base / "ledger.jsonl", 5)
        with self.assertRaises(SystemExit):
            self.judge(6, fake, small)
        self.assertEqual((len(fake.seen), small.keys()), (0, []))
        self.assertEqual(accuracy.Ledger(self.base / "x", 9999).cap, 700)  # 인자로 상한을 올릴 수 없다

    def test_over_cap_drops_precise_recording_first(self):
        fake, todo = Fake(), jobs(4)
        todo[1].update(material=accuracy.REC1, source=accuracy.SRC_PRECISE)
        todo[2].update(material=accuracy.REC1, source=accuracy.SRC_FAST)
        run = lambda cap: accuracy.judge_step(self.base, todo, fake, CRITERIA, accuracy.Ledger(self.ledger.path, cap), 1, 5.0, out=lambda *_: None)
        mark = self.base / "work" / accuracy.SKIP_FILE
        with self.assertRaises(SystemExit):
            run(2)
        self.assertEqual((fake.seen, mark.exists()), ([], False))
        run(3)
        self.assertEqual([u["id"] for _, u in fake.seen], ["L1", "L3", "L4"])  # 실제 녹음의 정밀 자막(L2)만 뺐다
        run(3)
        self.assertEqual((len(fake.seen), mark.exists()), (3, True))

    def test_reserve_never_passes_cap(self):
        led = accuracy.Ledger(self.base / "l2.jsonl", 20)
        got = []

        def take(i):
            try:
                led.reserve(str(i))
                got.append(i)
            except RuntimeError:
                pass
        ts = [threading.Thread(target=take, args=(i,)) for i in range(40)]
        [t.start() for t in ts], [t.join() for t in ts]
        self.assertEqual((len(got), len(led.keys())), (20, 20))

    def test_stops_when_model_is_down(self):
        fake = Fake(UNREACHABLE)
        self.judge(50, fake, parallel=1)
        self.assertEqual(len(fake.seen), 2)

    def test_context_is_only_the_ten_seconds_before(self):
        lines = [{"start": a, "end": b, "text": t} for a, b, t in ((0, 2, "가"), (2, 4, "나"), (8, 11, "다"), (12.5, 14, "라"), (14, 16, "마"))]
        self.assertEqual([accuracy.before(lines, i) for i in range(5)], ["", "가", "가 나", "나 다", "다 라"])
        u = {"id": "L1", "text": "가"}
        self.assertEqual(judge.build_prompt({**u, "context": ""}, CRITERIA), judge.build_prompt(u, CRITERIA))
        self.assertIn("참고용, 판정 대상 아님): 나\n발언 ID: L1", judge.build_prompt({**u, "context": "나"}, CRITERIA))


class Choice(unittest.TestCase):
    def rows(self, dual_cer=0.2, dual_words=5, dual_p95=1200.0, three=(0.24, 5)):
        out = []
        for name in accuracy.MATERIALS:
            for k in accuracy.METHODS:
                cer, words, p95 = {accuracy.NOW: (0.25, 5, 1000.0), accuracy.THREE: (*three, 2000.0)}.get(k, (dual_cer, dual_words, dual_p95))
                out.append({"material": name, "method": k, "cer": cer, "word_hits": words, "p95_ms": p95})
        return out

    def judged(self, fast=3, precise=3):
        return [{"material": accuracy.SCRIPT, "source": s, "unit": accuracy.ONE, "judge": j, "missed": n, "missed_strict": n}
                for s, n in ((accuracy.SRC_FAST, fast), (accuracy.SRC_PRECISE, precise)) for j in (accuracy.RULE, accuracy.AI)]

    def pick(self, judged=None, **kw):
        rows = self.rows(**kw)
        got = accuracy.recommend(rows, accuracy.checks(rows, judged or self.judged(), "2초+5초"))
        return got[0], got[2][:2]

    def test_all_four_needed(self):
        now, three = (accuracy.NOW, ""), (accuracy.NOW, accuracy.THREE)  # 3초는 추천이 아니라 다음 후보다
        self.assertEqual(self.pick(), ("2초+5초", ""))  # 정확히 20% 적음, 지연 0.2초 늘어남
        self.assertEqual(self.pick(dual_cer=0.201), three)
        self.assertEqual(self.pick(dual_words=4), three)
        self.assertEqual(self.pick(dual_p95=1301.0), three)
        self.assertEqual(self.pick(judged=self.judged(3, 4)), three)
        self.assertEqual(self.pick(judged=self.judged(3, UNKNOWN)), three)  # 확인 불가는 만족이 아니다
        self.assertEqual(self.pick(dual_words=4, three=(0.26, 5)), now)
        self.assertEqual(self.pick(dual_words=UNKNOWN, three=(0.2, UNKNOWN)), now)
        for i in range(4):  # 규칙·AI, '포함'·'제외' 가운데 하나만 늘어도 불만족
            judged = self.judged()
            judged[2 + i // 2][("missed", "missed_strict")[i % 2]] = 4
            self.assertEqual(self.pick(judged=judged), three)

    def test_missing_recording_holds_judgement(self):
        rows = [r for r in self.rows() if r["material"] != accuracy.REC2]
        result = accuracy.checks(rows, self.judged(), "2초+5초")
        self.assertIsNone(result["2초+5초"]["틀린 글자가 녹음 2건 모두 20% 이상 적다"])
        self.assertEqual(accuracy.recommend(rows, result)[0], "판단 보류")


class MockRun(unittest.TestCase):  # AC-4·AC-5·AC-6 흐름
    def test_whole_run_has_numbers_only_and_no_real_call(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(accuracy, "OllamaClient", side_effect=AssertionError("실제 호출")), \
                mock.patch.object(accuracy, "LEDGER", Path(d) / "ledger.jsonl"):
            args = ["--mode", "mock", "--base", f"{d}/base", "--out", f"{d}/out"]
            summary, _ = quiet(accuracy.main, args)
            self.assertFalse(Path(d, "ledger.jsonl").exists())
            self.assertEqual(summary["ollama"]["total_calls"], 0)
            self.assertEqual({(r["material"], r["method"]) for r in summary["stt"]}, {(a, b) for a in accuracy.MATERIALS for b in accuracy.METHODS})
            got = {(r["material"], r["source"], r["unit"]) for r in summary["judge"] if r["judge"] == accuracy.AI}
            one, ctx, fast, precise = accuracy.ONE, accuracy.CONTEXT, accuracy.SRC_FAST, accuracy.SRC_PRECISE
            self.assertEqual(got, {(m, s, one) for m in accuracy.MATERIALS for s in (fast, precise)}
                             | {(accuracy.SCRIPT, s, ctx) for s in (fast, precise)} | {(accuracy.SCRIPT, accuracy.SRC_TEXT, one)})
            files = {p.name.split("-mock")[0]: p for p in Path(d, "out").iterdir()}
            self.assertEqual(set(files), {"accuracy", "accuracy-stt", "accuracy-judge", "accuracy-calls", "accuracy-summary"})
            text = "".join(p.read_text(encoding="utf-8-sig") for p in files.values())
            for s in accuracy.read_script():
                self.assertNotIn(s["text"][:8], text)
            with files["accuracy-stt"].open(encoding="utf-8-sig") as f:
                for r in csv.DictReader(f):
                    self.assertAlmostEqual(float(r["cer"]), int(r["wrong_chars"]) / int(r["ref_chars"]), places=4)
            again, log = quiet(accuracy.main, args)  # 다시 돌리면 저장분을 쓰고 결과가 같다
            self.assertEqual(log.count("저장분 사용"), 3)
            self.assertEqual((again["stt"], again["judge"]), (summary["stt"], summary["judge"]))

    def test_unfinished_judging_is_unknown(self):
        with tempfile.TemporaryDirectory() as d:
            summary, _ = quiet(accuracy.main, ["--mode", "mock", "--step", "stt", "--base", f"{d}/b", "--out", f"{d}/o"])
            self.assertTrue(all(r["missed"] == UNKNOWN for r in summary["judge"] if r["judge"] == accuracy.AI))
            self.assertNotIn(summary["recommendation"]["method"], accuracy.DUAL)
            Path(d, "b", "work", accuracy.SKIP_FILE).touch()
            summary, log = quiet(accuracy.main, ["--mode", "mock", "--step", "report", "--base", f"{d}/b", "--out", f"{d}/o"])
            got = {(r["material"], r["source"]) for r in summary["judge"] if r["missed"] == accuracy.SKIPPED}
            self.assertEqual(got, {(m, accuracy.SRC_PRECISE) for m in (accuracy.REC1, accuracy.REC2)})
            self.assertIn("측정 안 함", log)

    def test_real_check_without_material(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(accuracy, "OllamaClient", side_effect=AssertionError("실제 호출")):
            _, log = quiet(accuracy.main, ["--mode", "real", "--base", d])
            self.assertEqual(log.count("자료 없음 → 미검증"), 3)
            with self.assertRaises(SystemExit):
                quiet(accuracy.main, ["--mode", "real", "--step", "judge", "--base", d])

    def test_script_voice_is_shown(self):
        with tempfile.TemporaryDirectory() as d:
            for file, want in (("컴퓨터음성-1.wav", accuracy.TTS_VOICE), ("내 녹음.wav", accuracy.OWN_VOICE)):
                p = Path(d, file)
                p.write_bytes(b"0")
                m = accuracy.load_material(Path(d), accuracy.SCRIPT, 180)
                self.assertEqual(m["voice"], want)
                self.assertIn(f"음성: {want}", accuracy.describe(accuracy.SCRIPT, m))
                p.unlink()
            quiet(accuracy.main, ["--mode", "mock", "--step", "stt", "--base", f"{d}/b", "--out", f"{d}/o"])
            meta = Path(d, "b", "work", accuracy.SCRIPT, "meta.json")
            meta.write_text(json.dumps({**json.loads(meta.read_text(encoding="utf-8")), "voice": accuracy.TTS_VOICE}), encoding="utf-8")
            summary, text = quiet(accuracy.main, ["--mode", "mock", "--step", "report", "--base", f"{d}/b", "--out", f"{d}/o"])
            self.assertEqual(summary["truth"][accuracy.SCRIPT]["voice"], accuracy.TTS_VOICE)  # 지금 폴더가 아니라 자막을 만들 때의 음성
            self.assertIn("대본 수치는 컴퓨터 음성으로 잰 값이다", text)
            self.assertIn("| 대본(컴퓨터 음성) | 2초 |", text)
            self.assertIn("| 대본 | 대본 원문 |", text)

    def test_gitignore_covers_outputs(self):
        root = Path(__file__).resolve().parent.parent
        for path in ("results/accuracy-stt-real-1.csv", "results/accuracy-real-1.md"):
            self.assertEqual(subprocess.run(["git", "check-ignore", "-q", path], cwd=root).returncode, 0, path)


if __name__ == "__main__":
    unittest.main()
