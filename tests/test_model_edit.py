"""모델 선택·분류기 자리(LC-31)와 음원 편집(LC-32). STT·AI는 모의 객체, 소리는 합성 음이다."""
import contextlib
import csv
import io
import json
import re
import shutil
import subprocess
import threading
import unittest
from pathlib import Path
from unittest import mock

from lc import context, display, edit, export, live, models
from app import model_client
from lc.bench import SyncExecutor
from lc.classifier import MockClassifier
from test_live import SR, SYN, Base, FakeJudge, Server, feed_all, read_export, tone_pcm

A = {"name": "가", "model": "a:cloud", "place": "외부 전송", "think": "low"}
B = {"name": "나", "model": "b:1b", "place": "PC 안"}
C = {"name": "다", "model": "c:2b", "place": "PC 안"}


class ModelList(unittest.TestCase):  # 나-1
    def test_shipped_list(self):
        items = models.read()
        self.assertEqual(items[0]["model"], "gpt-oss:120b-cloud")  # 기본 모델은 지금과 같다
        self.assertEqual({m["place"] for m in items}, {models.LOCAL, models.EXTERNAL})

    def test_bad_lines_are_rejected(self):
        for bad in ({"name": "가", "model": "a"}, {**A, "place": "어딘가"}, {**A, "place": "PC 안"},
                    {**B, "model": "x:120b-cloud"}, {**B, "model": " "}, {**B, "name": 3}):
            with self.assertRaises(ValueError, msg=bad):
                models.read({"models": [bad]})
        for items in ([], [A, A]):
            with self.assertRaises(ValueError):
                models.read({"models": items})

    def test_unlisted_default_does_not_start(self):
        with contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit):
            live.main(["--mode", "mock", "--model", "없는:모델"])
        self.assertIn("목록에 없는 모델", err.getvalue())


class ThinkOption(unittest.TestCase):  # 추론 수준을 받지 않는 모델
    def sent(self, client):
        got = {}

        def urlopen(req, timeout):
            got.update(json.loads(req.data))
            return contextlib.closing(io.BytesIO(json.dumps({"message": {"content": "{}"}}).encode()))
        with mock.patch.object(model_client.urllib.request, "urlopen", urlopen):
            self.assertEqual(client.complete("가", {}).status, model_client.OK)
        return got

    def test_think_is_sent_only_when_listed(self):
        self.assertEqual(self.sent(model_client.OllamaClient())["think"], "low")  # 기본 호출은 그대로다
        self.assertNotIn("think", self.sent(model_client.OllamaClient("b:1b", think=None)))


class ModelServer(Server):  # 나-1, 나-2의 기록. Server의 기존 시험도 이 구성으로 다시 돈다
    def setUp(self):
        Base.setUp(self)
        self.made = []

        def make(use, m, criteria):
            self.made.append((use, m["model"]))
            return FakeJudge("cand") if use == "judge" else context.MockContextClient()
        eng = live.MockLiveEngine()
        self.app = live.App(eng, None, SyncExecutor, self.out, self.priv, ctx_out=io.StringIO(), criteria=SYN,
                            make_client=make, model_list=[A, B, C], classifier=MockClassifier, period=1.0)
        self.httpd = live.serve(self.app, 0)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        if self.app.session and not self.app.session.finished:
            self.app._close(self.app.session)
        super().tearDown()

    def post(self, path, body):
        code, _, data = self.req(path, body)
        return code, json.loads(data)

    def play(self, **start):
        code, d = self.post("/api/start", start)
        self.assertEqual(code, 200, d)
        self.assertEqual(self.req(f"/api/chunk?sid={d['sid']}&clock=3.5&pos=3.5", raw=tone_pcm([(1, 0), (1.5, 1), (1, 0)]))[0], 200)
        self.post("/api/end", {"sid": d["sid"]})
        summary = self.post("/api/finish", {"sid": d["sid"]})[1]
        self.post("/api/export", {"sid": d["sid"]})
        return summary, read_export(sorted(self.app.session.priv.glob("대사-*.csv"))[-1])

    def test_added_line_is_offered(self):
        d = json.loads(self.req("/api/config")[2])
        self.assertEqual([m["model"] for m in d["models"]], ["a:cloud", "b:1b", "c:2b"])
        self.assertEqual((d["models"][2]["text"], d["default"]), ("다 (PC 안)", "a:cloud"))

    def test_unlisted_model_is_rejected_and_play_goes_on(self):
        sid = self.post("/api/start", {})[1]["sid"]
        self.made.clear()
        for body in ({"judge_model": "z"}, {"context_model": "z"}, {"judge_model": ["a:cloud"]}, {"judge_model": {"model": "z"}},
                     {"threshold": 1.1}, {"threshold": None}, {"threshold": True}, {"edit": {"speed": 2}}):
            self.assertEqual(self.post("/api/start", body)[0], 400, body)
        self.assertEqual((self.made, self.app.session.id, self.app.session.finished), ([], sid, False))

    def test_chosen_models_are_used_and_recorded(self):
        summary, rows = self.play(ai=True, context=True, judge_model="b:1b", context_model="c:2b")
        self.assertEqual(self.made, [("context", "c:2b"), ("judge", "b:1b"), ("qa", "a:cloud"), ("fix", "b:1b")])
        self.assertEqual(summary["models"], {"stt": "모의", "judge": "모의(b:1b)", "context": "모의(c:2b)", "fix": "모의(b:1b)", "qa": "모의(a:cloud)"})
        self.assertEqual([rows[0][k] for k in ("AI 결과", "자막 모델", "AI 판정 모델", "방송 상태 모델", "편집 설정")],
                         ["경고", "모의", "모의(b:1b)", "모의(c:2b)", "없음"])
        self.assertIn("AI 판정 모델: 모의(b:1b)", summary["view"])
        self.made.clear()
        self.play()  # 고르지 않으면 기본 모델
        self.assertEqual(self.made, [("context", "a:cloud"), ("judge", "a:cloud"), ("qa", "a:cloud"), ("fix", "b:1b")])

    def test_start_tells_the_models_in_use(self):  # 페이지의 전송 안내는 이 값을 따른다(R1-1)
        d = self.post("/api/start", {"judge_model": "b:1b"})[1]
        self.assertEqual(d["using"], {"judge": "b:1b", "context": "a:cloud", "fix": "b:1b", "qa": "a:cloud"})
        self.assertEqual(self.post("/api/start", {"judge_model": "z"})[0], 400)
        self.assertEqual(self.app.using, d["using"])  # 거절된 시작은 바꾸지 않는다
        self.assertEqual(self.post("/api/start", {})[1]["using"], {"judge": "a:cloud", "context": "a:cloud", "fix": "b:1b", "qa": "a:cloud"})

    def test_unused_models_are_blank(self):  # 부르지 않은 모델을 쓴 것처럼 적지 않는다
        _, rows = self.play(ai=False)
        self.assertEqual([rows[0][k] for k in ("AI 결과", "AI 판정 모델", "방송 상태 모델")], ["꺼짐", "", ""])
        _, rows = self.play(ai=True, classifier=True, threshold=0.5)  # 모의 자막에 SYN 단어가 없어 0.1점
        self.assertEqual([rows[0][k] for k in ("AI 결과", "AI 판정 모델")], ["분류기 통과", ""])

    def test_edit_is_checked_and_recorded(self):
        e = {"start": 10, "end": 40, "speed": 1.5, "volume": 2, "noise": 5}
        self.assertEqual(self.post("/api/edit", {"edit": e})[1]["view"], "구간 10~40초 · 속도 1.5배 · 크기 2배 · 잡음 5%")
        self.assertFalse(self.post("/api/edit", {"edit": dict.fromkeys(e)})[1]["edited"])
        self.assertEqual(self.post("/api/edit", {"edit": {"noise": 51}})[0], 400)
        summary, rows = self.play(edit=e)
        self.assertEqual([rows[0][k] for k in ("시작", "끝", "원본 시작", "원본 끝", "편집 설정")],
                         ["00:01.0", "00:02.5", "00:11.50", "00:13.75", "구간 10~40초 · 속도 1.5배 · 크기 2배 · 잡음 5%"])
        self.assertEqual(summary["edit"], e)

    def test_bad_position_is_rejected(self):
        sid = self.post("/api/start", {})[1]["sid"]
        for bad in ("nan", "inf", "x"):
            self.assertEqual(self.req(f"/api/chunk?sid={sid}&clock=0&pos={bad}", raw=b"\0\0")[0], 400)


class Scores:
    label = "시험"

    def __init__(self, scores):
        self.scores = list(scores)

    def score(self, text):
        v = self.scores.pop(0)
        if isinstance(v, Exception):
            raise v
        return v


class ClassifierSlot(Base):  # 나-3
    def run_lines(self, classifier, n=6, text="평범", **kw):
        fake = FakeJudge("pass")
        s = self.session(criteria=SYN, judge_client=fake, classifier=classifier, **kw)
        s.warner.on = True
        for i in range(1, n + 1):
            s.warner.step([{"id": i, "start": i - 1.0, "end": float(i), "text": text}], close=True)
        s.end()
        return s, fake, s.finish()

    def test_off_asks_every_line(self):
        s, fake, summary = self.run_lines(None)
        self.assertEqual((fake.calls, summary["classifier"]), (6, {"on": False}))
        self.assertNotIn(live.AI_SKIP, summary["warnings"]["ai_status"])

    def test_only_lines_below_threshold_are_skipped(self):
        s, fake, summary = self.run_lines(Scores([0.0, 0.49, 0.5, 0.51, 1.0, 0.2]))
        self.assertEqual([r["status"] for r in s.warner.ai_rows],
                         [live.AI_SKIP, live.AI_SKIP, live.AI_PASS, live.AI_PASS, live.AI_PASS, live.AI_SKIP])
        c = summary["classifier"]
        self.assertEqual((fake.calls, s.warner.calls, c["to_ai"], c["skipped"], c["to_ai_ratio"]), (3, 3, 3, 3, 0.5))
        self.assertIsNotNone(c["time_ms"]["p95"])
        self.assertIn("발언 6개 중 AI로 3개 (50%) · 분류기 통과 3개", display.stats_view(s.stats())["cls_n"])
        self.assertTrue(any(x.startswith("분류기: ") for x in display.summary_view(summary)))

    def test_rule_hit_always_goes_to_ai(self):  # 건너뛰면 카드가 '확인 중'에 남는다. 엔진과 같다
        s, fake, summary = self.run_lines(Scores([0.0] * 6), text="가나다")
        self.assertEqual((fake.calls, summary["classifier"]["skipped"]), (6, 0))
        self.assertEqual(summary["warnings"]["cards"], {live.SUSPECT: 0, live.CHECKING: 0, live.CLEARED: 6, live.UNJUDGED: 0})

    def test_failures_go_to_ai(self):
        s, fake, summary = self.run_lines(Scores([RuntimeError("시험"), None, "x", float("nan"), -0.1, 1.1]))
        self.assertEqual((fake.calls, summary["classifier"]["failed"], summary["classifier"]["to_ai"]), (6, 6, 6))
        self.assertEqual({r["status"] for r in s.warner.ai_rows}, {live.AI_PASS})

    def test_skipped_lines_do_not_use_the_call_limit(self):
        _, fake, summary = self.run_lines(Scores([0, 0, 0, 0, 1, 1]), ai_max_calls=2)
        self.assertEqual((fake.calls, summary["warnings"]["ai_cap_lines"]), (2, 0))

    def test_mock_classifier(self):
        c = MockClassifier(SYN)
        self.assertEqual((c.score("가 나다"), c.score("평범")), (0.9, 0.1))


class EditValues(unittest.TestCase):  # 나-4: 서버 검사
    def test_defaults_and_limits(self):
        self.assertEqual(edit.check(), edit.NONE)
        self.assertEqual(edit.check({"speed": 0.8, "volume": 3, "noise": 50})["speed"], 0.8)
        for bad in ({"speed": 0.79}, {"speed": 1.51}, {"volume": 0}, {"volume": 3.1}, {"noise": -1}, {"noise": 51}, {"start": -1},
                    {"start": 5, "end": 5.4}, {"end": 0}, {"speed": "1"}, {"speed": True}, {"speed": float("nan")},
                    {"end": float("inf")}, {"path": "x"}, [1], "x"):
            with self.assertRaises(ValueError, msg=bad):
                edit.check(bad)


class SourceTime(Base):  # 나-4: 원본 시각
    def test_follows_playback_position(self):
        s = self.session(edits=edit.check({"start": 30, "speed": 0.8}))
        half = tone_pcm([(0.5, 1)])
        # 처음 0.05초를 놓쳤고, 두 번째 조각 뒤 일시정지에서 다시 0.2초를 놓쳤다
        for i, pos in enumerate((0.55, 1.05, 1.75, 2.25)):
            s.feed(half, (i + 1) / 2, pos)
        s.end()
        for t, pos in ((0.5, 0.55), (0.75, 0.8), (1.0, 1.05), (1.25, 1.5), (2.0, 2.25), (2.1, 2.35)):
            self.assertAlmostEqual(s.source(t), 30 + pos * 0.8, places=6)
        s.finish()

    def test_without_position_uses_received_time(self):
        s = self.session()
        feed_all(s, tone_pcm([(1.5, 1), (1, 0)]))
        s.end()
        s.finish()
        self.assertAlmostEqual(s.source(1.5), 1.5)


class ExportColumns(unittest.TestCase):  # 나-5
    def test_old_columns_come_first_unchanged(self):
        self.assertEqual(export.FIELDS[:14], ["줄 번호", "시작", "끝", "대사", "자막 걸린 시간(초)", "규칙 경고", "걸린 단어",
                                              "규칙 경고 걸린 시간(초)", "AI 결과", "AI 기준", "AI 설명", "AI 경고 걸린 시간(초)",
                                              "맞는 대사", "실제 위반 여부"])
        self.assertEqual([export.clock2(x) for x in (0, 59.996, 65.347, 3725)], ["00:00.00", "01:00.00", "01:05.35", "62:05.00"])


JS = r"""
const assert = require("assert"), E = require("./lc/edit.js"), sr = 16000, total = 60;
// 잔잔한 소리 위에 0.1초짜리 큰 소리를 불규칙한 자리에 둔다. 자리는 원본 시각이다
const marks = [1.0, 7.3, 15.9, 23.2, 31.7, 40.4, 48.9, 57.1, 58.6];
const x = new Float32Array(total * sr);
for (let i = 0; i < x.length; i++) x[i] = 0.02 * Math.sin(i / 9.7) + 0.02 * Math.sin(i / 23.1);
for (const m of marks) for (let i = 0; i < sr / 10; i++) x[Math.round(m * sr) + i] = 0.6 * Math.sin(i / 5);
const before = x.slice(), none = { start: 0, end: null, speed: 1, volume: 1, noise: 0 };
const rms = a => Math.sqrt(a.reduce((s, v) => s + v * v, 0) / a.length);
let worst = 0;
for (const speed of [0.8, 0.95, 1, 1.25, 1.5]) for (const [start, end] of [[0, null], [6.13, 59.4]]) {
  const y = E.renderEdit(x, sr, { ...none, start, end, speed });
  assert.ok(Math.abs(y.length / sr - ((end ?? total) - start) / speed) < 0.001);
  const found = [];
  for (let i = 0; i < y.length; i++) if (Math.abs(y[i]) > 9000) { found.push(i / sr); i += sr / 2; }
  const want = marks.filter(m => m >= start && m < (end ?? total));
  assert.equal(found.length, want.length);
  found.forEach((t, i) => { worst = Math.max(worst, Math.abs(start + t * speed - want[i])); });
  // 높낮이는 그대로다: 0을 지나는 횟수가 1초에 몇 번인지 비교한다
  const cross = (a, k) => { let n = 0; for (let i = 1; i < a.length; i++) n += (a[i - 1] < 0) !== (a[i] < 0); return n / a.length * sr; };
  assert.ok(Math.abs(cross(y) / cross(x) - 1) < 0.05, `높낮이 ${speed} ${cross(y) / cross(x)}`);
}
assert.ok(worst < 0.03, `원본 시각 차이 ${worst}`);
const plain = E.renderEdit(x, sr, none), loud = E.renderEdit(x, sr, { ...none, volume: 1.5 });
assert.ok(Math.abs(rms(loud) / rms(plain) - 1.5) < 0.01);
assert.equal(Math.max(...E.renderEdit(x, sr, { ...none, volume: 3 }).subarray(sr, sr * 2)), 32767);  // 넘치면 잘린다(뒤집히지 않는다)
const n1 = E.renderEdit(x, sr, { ...none, noise: 10 }), n2 = E.renderEdit(x, sr, { ...none, noise: 10 });
assert.deepEqual(n1, n2);
const diff = Float64Array.from(n1, (v, i) => (v - plain[i]) / 32767);
assert.ok(diff.every(v => Math.abs(v) < 0.1001) && Math.abs(rms(diff) - 0.1 / Math.sqrt(3)) < 0.001);
assert.deepEqual(x, before);
for (const bad of [{ start: 60 }, { end: 61 }]) assert.throws(() => E.renderEdit(x, sr, { ...none, ...bad }), /음성 길이/);
const w = Buffer.from(E.wavBytes(Int16Array.of(1, -2, 300), sr));
process.stdout.write(JSON.stringify({ worst, wav: w.toString("hex") }));
"""


class ModelNote(unittest.TestCase):  # R1-1: 재생 중 안내는 고른 모델이 아니라 쓰는 모델을 따른다
    def test_note(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node가 없어 모델 안내를 확인하지 못함(미검증)")
        fn = re.search(r"(?ms)^function modelNote.*?^}", live.PAGE.read_text(encoding="utf-8"))[0]
        items = [{"model": m["model"], "text": display.model_option(m), "notice": display.model_notice(m, False)} for m in (A, B)]
        ask = [("a:cloud", None), ("b:1b", None), ("a:cloud", "a:cloud"), ("b:1b", "a:cloud"), ("a:cloud", "b:1b")]
        r = subprocess.run([node, "-e", f"{fn}\nconst m = {json.dumps(items)};\n"
                            f"process.stdout.write(JSON.stringify({json.dumps(ask)}.map(([s, u]) => modelNote(m, s, u))))"],
                           capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr[-500:])
        out, stay = "(Ollama Cloud)으로 나갑니다", "밖으로 나가지 않습니다"
        a, b, same, to_local, to_cloud = json.loads(r.stdout)
        self.assertTrue(out in a[0] and stay in b[0] and len(a) == len(b) == len(same) == 1)
        self.assertTrue(same[0].startswith("지금 재생: 가 (외부 전송)") and out in same[0])
        self.assertTrue(out in to_local[0] and stay not in "".join(to_local))
        self.assertEqual(to_local[1], "다음 재생부터: 나 (PC 안)")
        self.assertTrue(stay in to_cloud[0] and to_cloud[0].startswith("지금 재생: 나 (PC 안)"))
        self.assertEqual(to_cloud[1], "다음 재생부터: 가 (외부 전송)")


class AudioEdit(unittest.TestCase):  # 나-4: 편집 계산. 브라우저가 쓰는 파일을 그대로 node로 돌린다
    def test_edits(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node가 없어 음원 편집 계산을 확인하지 못함(미검증)")
        r = subprocess.run([node, "-e", JS], capture_output=True, text=True, encoding="utf-8", cwd=Path(__file__).parents[1])
        self.assertEqual(r.returncode, 0, r.stderr[-1500:])
        import wave
        with wave.open(io.BytesIO(bytes.fromhex(json.loads(r.stdout)["wav"]))) as f:
            self.assertEqual((f.getnchannels(), f.getsampwidth(), f.getframerate(), f.readframes(9)),
                             (1, 2, 16000, b"\x01\0\xfe\xff\x2c\x01"))


del Server  # 가져온 기존 시험이 이 파일에서 한 번 더 돌지 않게 한다(ModelServer가 새 구성으로 돌린다)

if __name__ == "__main__":
    unittest.main()
