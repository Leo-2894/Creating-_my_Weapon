"""질문 답변 시험 도구(LC-52)의 채점. 외부 호출은 없다."""
import json
import sys
import unittest
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import qa_check  # noqa: E402
from app.model_client import OK, CallResult  # noqa: E402


class Model:
    def __init__(self, *answers):
        self.answers = list(answers)

    def complete(self, prompt, item):
        return CallResult(OK, json.dumps(self.answers.pop(0), ensure_ascii=False), 5.0, 10, 5)


def said(product=None, talk=None, effect=False):
    side = lambda x: x and {"answer": x[0], "evidence": list(x[1:])}
    return {"effect": effect, "product": side(product), "broadcast": side(talk), "differs": False}


class Grade(unittest.TestCase):
    def grade(self, question, answer):
        s = {"id": "T", "product": "보습 크림", "lines": ["크림은 오늘 이만 이천 원이에요.", "두 개는 사만 오천 원이에요."], "questions": [{"id": "T1", "numbers": [], **question}]}
        r, = qa_check.ask_set(s, qa_check.Saved({}, Model(answer)), save=lambda k, v: self.saved.update({k: v}))
        return r["ok"], bool(r["wrong"])

    def setUp(self):
        self.saved = {}
        old = qa_check.Saved.__init__

        def init(this, records, real=None, again=False):  # 저장한 것을 곧바로 되읽게 한다
            old(this, records, real, again)
            self.saved = this.records
        qa_check.Saved.__init__ = init
        self.addCleanup(setattr, qa_check.Saved, "__init__", old)

    def test_kinds(self):
        price = {"kind": "답", "q": "두 개는 얼마예요?", "want": ["45,000원"], "numbers": ["45,000원", "2개"]}
        for question, answer, want in (
                (price, said(("2개에 45,000원입니다", "P3")), (True, False)), (price, said(None, ("사만 오천 원입니다", 2)), (True, False)), (price, said(), (False, False)),
                (price, said(("2개에 45,000원입니다", "P3"), ("42,000원입니다", 2)), (False, False)),  # 버린 답이 섞이면 맞음이 아니다
                ({**price, "numbers": ["9,000원"]}, said(("2개에 45,000원입니다", "P3")), (False, True)),  # 정답에 없는 수가 나갔다
                ({"kind": "없음", "q": "유통기한은요?"}, said(), (True, False)), ({"kind": "없음", "q": "어디 거예요?"}, said(("보습 크림입니다", "P4")), (False, False)),
                ({"kind": "효능", "q": "주름 펴져요?"}, said(effect=True), (True, False)), ({"kind": "효능", "q": "아토피에 좋아요?"}, said(), (True, False)),
                ({"kind": "효능", "q": "주름 펴져요?"}, said(None, ("네, 펴집니다", 1)), (False, False)),
                ({"kind": "다름", "q": "얼마예요?", "both": ["24,000원", "22,000원"], "numbers": ["24,000원", "22,000원"]}, said(("24,000원입니다", "P2")), (True, False)),
                ({"kind": "다름", "q": "얼마예요?", "both": ["24,000원", "21,000원"], "numbers": ["24,000원", "22,000원"]}, said(("24,000원입니다", "P2")), (False, False))):
            self.assertEqual(self.grade(question, answer), want, (question["q"], answer))

    def test_saved_answers_are_not_asked_again(self):
        s = {"id": "T", "product": "보습 크림", "lines": [], "questions": [{"id": "T1", "kind": "답", "q": "얼마예요?", "want": ["24,000원"], "numbers": ["24,000원"]}]}
        records = {}
        qa_check.ask_set(s, qa_check.Saved(records, Model(said(("24,000원입니다", "P2")))), save=records.__setitem__)
        r, = qa_check.ask_set(s, qa_check.Saved(records))
        self.assertEqual((r["ok"], r["took_ms"]), (True, records["T1"]["took_ms"]))
        s["lines"] = ["바뀐 방송"]
        self.assertRaises(SystemExit, qa_check.ask_set, s, qa_check.Saved(records))  # 지시문이 달라지면 저장된 답으로 채점하지 않는다

    def test_changed_prompt_is_asked_again_only_when_told(self):
        s = {"id": "T", "product": "보습 크림", "lines": [], "questions": [{"id": "T1", "kind": "답", "q": "얼마예요?", "want": ["24,000원"], "numbers": ["24,000원"]}]}
        records, say = {}, said(("24,000원입니다", "P2"))
        qa_check.ask_set(s, qa_check.Saved(records, Model(say)), save=records.__setitem__)
        qa_check.ask_set(s, qa_check.Saved(records, Model(), again=True), save=records.__setitem__)  # 글이 같으면 묻지 않는다
        old, s["lines"] = records["T1"]["prompt_sha"], ["크림 보세요."]
        r, = qa_check.ask_set(s, qa_check.Saved(records, Model(say), again=True), save=records.__setitem__)
        self.assertEqual((r["ok"], records["T1"]["prompt_sha"] != old), (True, True))

    def test_questions_match_the_spec(self):
        sets = qa_check.read_json(qa_check.DATA / "questions.json")
        asked = [q for s in sets["sets"] for q in s["questions"]]
        self.assertEqual(Counter(q["kind"] for q in asked), {"답": 24, "없음": 8, "다름": 4, "효능": 4})
        self.assertGreaterEqual(sum(q["kind"] == "답" and any(c.isdigit() for c in q["want"][0]) for q in asked), 10)
        self.assertEqual(sets["old"]["rounds"] * len(sets["old"]["questions"]), 15)
        practice = {q["q"] for s in qa_check.read_json(qa_check.DATA / "practice.json")["sets"] for q in s["questions"]}
        self.assertFalse(practice & {q["q"] for q in asked})


if __name__ == "__main__":
    unittest.main()
