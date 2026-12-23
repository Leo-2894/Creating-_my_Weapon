"""상품군 데이터팩과 고르기(LC-57). 외부 호출 없음."""
import copy
import hashlib
import io
import json
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_live as t  # noqa: E402
from lc import context, correct, live, mock_classifier, packs
from lc.bench import SyncExecutor
from app import events, judge
from app.model_client import OK, CallResult

ROOT = Path(__file__).resolve().parent.parent
PACKS = packs.read()
COSMETIC, HEALTH, FOOD = PACKS
# 0947531(상품군을 받기 전)의 코드와 기준 목록으로 만든 화장품 지시문 두 개(앞말 없음, 있음)의 지문
OLD_COSMETIC = "56570bfc59b540f92f57c42b2bd61d07089af07261c5eae0635017e800542631"
SAID = "치료 유일 미백 효과 의약품 건강기능식품."  # 세 상품군의 규칙 단어가 모두 들어 있다


def ids(category):
    return {c["id"] for c in PACKS[category]["criteria"]}


class Files(unittest.TestCase):  # P-1, P-3
    def test_cosmetic_prompt_is_the_same_to_the_letter(self):
        made = [judge.build_prompt({"id": "1", "text": "가나다"}, packs.pick()["criteria"], b) for b in ("", "앞말입니다.")]
        self.assertEqual(hashlib.sha256(json.dumps(made, ensure_ascii=False).encode()).hexdigest(), OLD_COSMETIC)
        self.assertTrue(correct.build_prompt("가", "", []).startswith("너는 화장품 방송 자막의"))

    def test_same_shape_and_known_names(self):
        self.assertEqual((COSMETIC, HEALTH, FOOD), ("화장품", "건강기능식품", "일반식품"))
        for name, p in PACKS.items():
            self.assertEqual(*({k for k in x if not k.endswith("_note")} for x in (p, PACKS[COSMETIC])), name)  # 설명 글은 상품군마다 다르다
            self.assertEqual(set(p["claim_types"]), ids(name))
            self.assertEqual([len(p["products"]), len({x["name"] for x in p["products"]})], [2, 2])
            for c in p["criteria"]:
                self.assertTrue(p["claim_types"][c["id"]] and set(p["claim_types"][c["id"]]) <= set(packs.CLAIMS), c["id"])
                self.assertEqual(judge.rule_hits(c["alternative"], p["criteria"]), [], c["id"])  # 대신 쓸 표현이 다시 걸리지 않는다
                self.assertTrue(events.findings(p["criteria"], [c["id"]])["alternative"])
                self.assertTrue(set(c["source"]) <= set(p["sources"]))
                if name != COSMETIC:
                    self.assertEqual(set(c["rule_words_source"]), set(c["rule_words"]), c["id"])
        self.assertEqual([bool(x["approved"]) for x in PACKS[HEALTH]["products"]], [True, False])

    def test_claims_added_later(self):  # Q-8
        self.assertEqual(len(set(packs.CLAIMS)), 8)
        used = {name: {c for claims in p["claim_types"].values() for c in claims} for name, p in PACKS.items()}
        self.assertEqual({name: "체험담" in x for name, x in used.items()}, {COSMETIC: False, HEALTH: True, FOOD: True})
        self.assertFalse(any(packs.INSULT in x for x in used.values()))  # 상품군의 기준에 잇지 않는다

    def test_packs_did_not_change_after_counting(self):
        """규칙 단어로 48문장을 센 뒤 데이터팩을 고치면 여기서 걸린다."""
        counted = copy.deepcopy(PACKS)
        # LC-61이 더한 것을 걷어 낸다. 세는 데 쓰지 않는 값이라 잰 결과는 그대로다
        new, old = "C03은 확인된 상품 정보와 다르면 엔진 서버가 SPEC_MISMATCH로 바꿔 보낸다. EXPERIENCE_CLAIM, ", "EXPERIENCE_CLAIM, SPEC_MISMATCH, "
        cosmetic = counted[COSMETIC]
        self.assertIn(new, cosmetic["violation_type_note"])
        cosmetic["violation_type_note"] = cosmetic["violation_type_note"].replace(new, old)
        del cosmetic["rule_word_functions_note"], next(c for c in cosmetic["criteria"] if c["id"] == "C03")["rule_word_functions"]
        for name, own in ((HEALTH, "H"), (FOOD, "F")):  # LC-58이 더한 체험담과 고친 설명
            self.assertEqual(counted[name]["claim_types"][f"{own}05"].pop(), "체험담")
            counted[name]["claim_types_note"] = f"claim_types는 기준마다 해당하는 주장 유형이다(LC-57). 여섯 가지 가운데 A가 골랐다. {own}05의 체험기와 {own}06의 비방은 맞는 유형이 없다."
        for name, r in json.loads((ROOT / "results" / "real-category-rules.json").read_text(encoding="utf-8")).items():
            self.assertEqual(r["pack"], hashlib.sha256(json.dumps(counted[name], ensure_ascii=False, sort_keys=True).encode()).hexdigest(), name)


class Pick(unittest.TestCase):  # P-4
    def test_approved(self):
        given = PACKS[HEALTH]["products"][0]["approved"]
        for args, want in (((HEALTH,), (given, packs.GIVEN)), ((HEALTH, None, "  눈\n건강  "), ("눈 건강", packs.TYPED)), ((HEALTH, None, " "), ("", packs.MISSING)),
                           ((HEALTH, "유산균 제품"), ("", packs.MISSING)), ((FOOD, None, given), ("", packs.UNUSED)), ((), ("", packs.UNUSED))):
            got = packs.pick(*args)
            self.assertEqual((got["approved"], got["approved_kind"]), want, args)

    def test_wrong_choice(self):
        for args in (("의료기기",), (COSMETIC, "홍삼 제품"), (HEALTH, None, "가" * 301), (HEALTH, None, 3), (["화장품"],)):
            with self.assertRaises(ValueError, msg=args):
                packs.pick(*args)


class Recorder:
    """받은 지시문을 모두 남기고, 판정이면 그 기준 목록의 첫 기준으로 위반이라고 답한다."""

    label = "시험"

    def __init__(self, use, criteria, sent):
        self.use, self.criteria, self.sent = use, criteria, sent

    def complete(self, prompt, u):
        self.sent.append((self.use, prompt))
        if self.use == "judge":
            answer = {"utterance_id": u["id"], "violation_candidate": True, "criterion_ids": [self.criteria[0]["id"]], "explanation": "합성"}
        else:
            answer = {"text": u["text"]}
        return CallResult(OK, json.dumps(answer, ensure_ascii=False), 10.0, 50, 10)


class Switch(t.Server):  # P-2, P-4
    def setUp(self):
        t.Base.setUp(self)
        self.sent = []
        cls = mock_classifier.serve(0)
        threading.Thread(target=cls.serve_forever, daemon=True).start()
        self.addCleanup(cls.server_close)
        self.addCleanup(cls.shutdown)

        def make(use, m, criteria):
            return Recorder(use, criteria, self.sent) if use in ("judge", "fix") else correct.MockFixClient() if use == "warm" else context.MockContextClient()

        eng = live.MockLiveEngine()
        eng.transcribe = lambda t0, t1: [(a, b, SAID) for a, b in eng.vad(t0, t1)]
        self.app = live.App(eng, None, SyncExecutor, self.out, self.priv, ctx_out=io.StringIO(), make_client=make, classifier=cls.server_address[1])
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

    def begin(self, **pack):
        code, d = self.post("/api/start", {"ai": True, "fix": True, "classifier": "compare", **pack})
        self.assertEqual(code, 200, d)
        return d

    def say(self, d, n=0):
        self.assertEqual(self.req(f"/api/chunk?sid={d['sid']}&clock={3.5 * (n + 1)}&pos={3.5 * (n + 1)}", raw=t.tone_pcm([(1, 0), (1.5, 1), (1, 0)]))[0], 200)

    def check(self, s, category, approved=""):
        """재생 하나가 쓴 규칙 단어, 카드, 지시문이 모두 그 상품군의 것이다."""
        warns = [w for w in s.warner.warns if w["criteria"]]
        self.assertTrue(warns)
        self.assertLessEqual({c for w in warns for c in w["criteria"]}, ids(category))
        self.assertEqual({use for use, _ in self.sent}, {"judge", "fix"})
        for use, p in self.sent:
            self.assertIn(f"너는 {'라이브커머스 ' if use == 'judge' else ''}{category} 방송", p)
            if use == "judge":
                for name in PACKS:
                    self.assertEqual([c["id"] in p for c in PACKS[name]["criteria"]], [name == category] * len(ids(name)))
                self.assertEqual("이 상품이 인정받은 기능성: " in p, bool(approved))
                self.assertIn(f"이 상품이 인정받은 기능성: {approved}\n" if approved else "", p)
        alternatives = {c["alternative"] for c in PACKS[category]["criteria"]}
        shown = json.dumps([e for e in s.events if e["type"] == "warn"], ensure_ascii=False)
        for name in PACKS:
            for c in PACKS[name]["criteria"]:
                if c["alternative"] not in alternatives:
                    self.assertNotIn(c["alternative"], shown)

    def test_changing_while_playing_applies_to_the_next_play(self):
        first = self.begin(category=HEALTH, product="홍삼 제품")
        self.say(first)
        old = self.app.session
        self.assertEqual(self.post("/api/start", {"category": "없음"})[0], 400)  # 거절된 선택은 지금 재생을 건드리지 않는다
        self.assertFalse(old.finished)
        self.say(first, 1)
        given = PACKS[HEALTH]["products"][0]["approved"]
        self.check(old, HEALTH, given)
        for category in (FOOD, COSMETIC, HEALTH, COSMETIC):  # 앞 상품군의 인정 문구를 함께 보내도 쓰지 않는다
            self.post("/api/finish", {"sid": self.app.session.id})
            self.sent.clear()
            d = self.begin(category=category, approved=given)
            self.assertTrue(d["pack"].startswith(f"{category} · 시험용 상품 "))
            self.assertEqual(given in d["pack"], category == HEALTH)
            self.say(d)
            self.post("/api/end", {"sid": d["sid"]})
            self.check(self.app.session, category, given if category == HEALTH else "")
            cells = [e["cells"] for e in self.app.session.events if e["type"] == "versus"][-1]  # 비교 표의 기준도 그 상품군의 것이다
            for name in PACKS:
                self.assertEqual(any(f"({c})" in cell for cell in cells[1:] for c in ids(name)), name == category)
        self.assertEqual({c for w in old.warner.warns for c in w["criteria"]} - ids(HEALTH), set())

    def test_records(self):
        d = self.begin(category=HEALTH, product="유산균 제품", approved="=장 건강")
        self.say(d)
        self.post("/api/end", {"sid": d["sid"]})
        summary = self.post("/api/finish", {"sid": d["sid"]})[1]
        self.assertEqual(summary["pack"], {"category": HEALTH, "product": "유산균 제품", "approved": packs.TYPED})
        self.assertIn(f"상품군: {HEALTH} · 시험용 상품 유산균 제품 · 인정 문구: {packs.TYPED}", summary["view"])
        self.assertFalse([f for f in self.out.rglob("*") if f.is_file() and "장 건강" in f.read_text(encoding="utf-8-sig")])  # 직접 적은 문구는 results에 남지 않는다
        self.post("/api/export", {"sid": d["sid"]})
        row = t.read_export(sorted(self.app.session.priv.glob("대사-*.csv"))[-1])[0]
        self.assertEqual(list(row)[-6:], ["상품군", "상품", "분류기", "분류기 유형과 점수", "의견이 다른가", "분류기 이름"])
        self.assertEqual((row["상품군"], row["상품"]), (HEALTH, "시험용 상품 유산균 제품 · 인정받은 기능성: =장 건강"))

    def test_config_tells_the_choices(self):
        got = {p["category"]: p for p in json.loads(self.req("/api/config")[2])["packs"]}
        self.assertEqual({k: (v["needs_approved"], bool(v["notice"])) for k, v in got.items()}, {COSMETIC: (False, False), HEALTH: (True, True), FOOD: (False, True)})
        self.assertEqual(got[HEALTH]["no_approved"], "인정받은 기능성을 몰라 정상인 말에도 경고가 울릴 수 있습니다")


if __name__ == "__main__":
    unittest.main()
