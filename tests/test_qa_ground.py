"""근거 있는 질문 답변(LC-52): 수를 읽는 것, 답의 수를 근거와 견주는 것, 두 근거를 나눠 보이는 것. 모델은 정해 둔 답을 하는 모의 객체이고 문장은 모두 합성이다."""
import csv
import io
import json
import unittest

from lc import display, grounding, numbers, packs, qa
from test_correct_qa import CRITERIA, Say
from test_live import Base
from test_model_edit import ModelServer as _ModelServer

CREAM = qa.goods("보습 크림")


class Read(unittest.TestCase):  # V-10: 한글 금액과 숫자를 같은 수로 본다
    def test_same_number(self):
        for a, b in (("이만 사천 원", "24,000원"), ("2만 4천원", "24000원"), ("2만 4000원", "이만사천원"), ("만 팔천 원", "18,000원"), ("오십 밀리리터", "50ml"), ("1리터", "1,000ml"),
                     ("두 통", "2통"), ("두 통", "2개"), ("스무 포", "20포"), ("이틀", "2일"), ("일주일", "7일"), ("두세 방울", "2~3방울"), ("이삼 일", "2~3일"), ("이만 구천 구백에", "29,900원"),
                     ("원 플러스 원", "1+1"), ("하나", "1개"), ("육십 분", "1시간"), ("만 삼 세", "3세"), ("백 퍼센트", "100%")):
            (x,), (y,) = numbers.read(a), numbers.read(b)
            self.assertTrue(numbers.equal(x, y) or numbers.equal(y, x), (a, b, x, y))

    def test_different_number(self):
        for a, b in (("24,000원", "42,000원"), ("50ml", "50g"), ("30포", "30박스"), ("2~3방울", "2방울"), ("24,000원", "24,000개"), ("2일", "2회"), ("24,000달러", "24,000원"), ("$24,000", "24,000원")):
            (x,), (y,) = numbers.read(a), numbers.read(b)
            self.assertFalse(numbers.equal(x, y) or numbers.equal(y, x), (a, b, x, y))

    def test_words_that_look_like_numbers(self):
        text = "이번 주 이분이 한정 수량으로 세포 재생 두통 오일 사회 천장 세정력 세안 이만 줄일게요 천만에요 일회용 원료 한번 보세요"
        self.assertEqual(numbers.read(text), [])
        self.assertEqual(numbers.digits(text), text)

    def test_digits_for_the_model(self):
        for a, b in (("오늘만 이만 사천 원이에요", "오늘만 24,000원이에요"), ("두 통에 사만 오천 원", "2통에 45,000원"), ("이 만 원짜리", "이 만 원짜리"), ("하루에 두세 방울", "하루에 2~3방울"),
                     ("하나 사시면 하나 더", "하나 사시면 하나 더"), ("24,000원", "24,000원"), ("만 세 살부터", "만 3살부터")):
            self.assertEqual(numbers.digits(a), b)

    def test_unreadable_numbers_are_noticed(self):
        for t in ("가격은이만원", "몇만 원"):
            self.assertTrue(numbers.unread(t), t)
        self.assertFalse(numbers.unread("원료는 이만 사천 원, 2통"))


TALK = ["크림 두 개 세트예요.", "사만 오천 원이에요.", "세럼도 있어요.", "이만 구천 원이에요.", "삼십 밀리리터고요.", "다시 크림 볼게요.", "평소에는 삼만 이천 원인데 오늘은 이만 사천 원이에요.",
        "샘플은 십 밀리리터예요.", "이만 사천 원에서 삼천 원 할인해 드려요.", "개당 이만 이천오백 원꼴이에요.", "백화점에서는 사만 원이에요.", "배송비는 삼천 원이고 오만 원 넘으면 무료예요.",
        "한 개 이만 사천 원, 두 개 사만 오천 원이에요.", "사만 오천 원에 두 개 드려요.", "내일부터는 이만 팔천 원이에요.", "어제는 이만 오천 원에 드렸어요.", "포장은 이천 원 추가예요.",
        "같이 드리는 비타민은요.", "만 구천 원이에요.", "빗은 육천 원이에요.", "수분 크림은 이만 천 원이에요.", "이 크림은 이만 사천 원이에요."]


class Check(unittest.TestCase):  # V-10, 확인 질문: 근거에 없는 수, 다른 상품·단위·뜻의 수가 나가지 않는다
    def why(self, question, answer, keys, past=""):
        q = object.__new__(qa.Qa)
        q.info, q.items = CREAM, grounding.Items(CREAM["words"], CREAM["others"])
        sources = q._sources(list(enumerate(TALK, 1)))
        return grounding.check(answer, question, [sources[str(k)] for k in keys], q.items, past)

    def test_right_answers_pass(self):
        for q, a, keys in (("얼마예요?", "24,000원입니다", ["P2"]), ("얼마예요?", "이만 사천 원입니다", ["P2"]), ("정가 얼마예요?", "32,000원입니다", ["P1"]),
                           ("얼마예요?", "정가는 32,000원이고 방송 판매가는 24,000원입니다", ["P1", "P2"]), ("두 개 사면 얼마예요?", "45,000원입니다", ["P3"]), ("배송비 얼마예요?", "3,000원입니다", ["P9"]),
                           ("얼마부터 무료배송이에요?", "30,000원 이상 주문하면 무료입니다", ["P10"]), ("하루에 몇 번 발라요?", "하루에 2번 바릅니다", ["P7"]), ("두 개는요?", "45,000원입니다", [1, 2]),
                           ("세럼 얼마예요?", "29,000원입니다", [4]), ("얼마예요?", "24,000원입니다", [7]), ("원래 얼마예요?", "32,000원입니다", [7]), ("샘플 용량은요?", "10ml입니다", [8]),
                           ("개당 얼마예요?", "개당 22,500원입니다", [10]), ("배송비는요?", "3,000원이고 50,000원 넘으면 무료입니다", [12]), ("얼마예요?", "24,000원입니다", [13]),
                           ("포장 돼요?", "2,000원을 추가하면 됩니다", [17]), ("비타민은 얼마예요?", "19,000원입니다", [18, 19]), ("수분 크림은요?", "21,000원입니다", [21]),
                           ("얼마예요?", "24,000원입니다", [22])):
            self.assertEqual(self.why(q, a, keys), "", (q, a))

    def test_numbers_not_in_the_source(self):
        for q, a in (("얼마예요?", "22,000원입니다"), ("얼마예요?", "이만 이천 원입니다"), ("얼마예요?", "24,000개입니다"), ("얼마예요?", "24,000달러입니다"), ("얼마예요?", "$24,000입니다"), ("얼마예요?", "2만 원대입니다"),
                     ("얼마예요?", "이만여 원입니다"), ("얼마예요?", "반값입니다"), ("얼마예요?", "24.000원입니다"), ("얼마예요?", "24,000~32,000원입니다"), ("얼마예요?", "가격은이만원입니다"), ("얼마예요?", "30% 할인해서 24,000원입니다")):
            self.assertEqual(self.why(q, a, [7]), grounding.NO_NUMBER, a)
        self.assertEqual(self.why("용량이요?", "50g입니다", ["P4"]), grounding.NO_NUMBER)

    def test_same_number_with_another_meaning(self):
        for q, a, keys in (("얼마예요?", "32,000원입니다", ["P1"]), ("얼마예요?", "정가는 24,000원이고 방송 판매가는 32,000원입니다", ["P1", "P2"]), ("얼마예요?", "45,000원입니다", ["P3"]),
                           ("두 개 사면 얼마예요?", "24,000원입니다", ["P2"]), ("얼마예요?", "3,000원입니다", ["P9"]), ("배송비 얼마예요?", "30,000원입니다", ["P10"]), ("교환 언제까지요?", "2일 안에 신청하세요", ["P8"]),
                           ("언제 와요?", "2일 안에 도착합니다", ["P8"]), ("배송 언제 와요?", "7일 안입니다", ["P11"]), ("얼마예요?", "45,000원입니다", [2]), ("얼마예요?", "32,000원입니다", [7]), ("원래 얼마예요?", "24,000원입니다", [7]),
                           ("용량이요?", "10ml입니다", [8]), ("얼마예요?", "3,000원입니다", [9]), ("얼마예요?", "22,500원입니다", [10]), ("얼마예요?", "40,000원입니다", [11]), ("배송비는요?", "50,000원입니다", [12]),
                           ("얼마예요?", "45,000원입니다", [13]), ("두 개는요?", "24,000원입니다", [13]), ("얼마예요?", "45,000원입니다", [14]), ("얼마예요?", "28,000원입니다", [15]), ("얼마예요?", "25,000원입니다", [16]),
                           ("얼마예요?", "2,000원입니다", [17])):
            self.assertEqual(self.why(q, a, keys), grounding.OTHER_MEANING, (q, a))

    def test_another_product(self):
        for q, a, keys in (("얼마예요?", "29,000원입니다", [4]), ("용량이요?", "30ml입니다", [5]), ("세럼은 얼마예요?", "24,000원입니다", ["P2"]), ("뭐가 있어요?", "세트가 있어요", [3]),
                           ("얼마예요?", "19,000원입니다", [19]), ("얼마예요?", "21,000원입니다", [21])):
            self.assertEqual(self.why(q, a, keys), grounding.OTHER_ITEM, (q, a))
        self.assertEqual(self.why("그건 얼마예요?", "24,000원입니다", ["P2"], past="세럼은 언제 발라요? 저녁에 바릅니다"), grounding.OTHER_ITEM)

    def test_number_in_the_question(self):  # 수를 되풀이하지 않는 "네"도 틀린 금액을 말하는 것이다
        self.assertEqual(self.why("이만 원 맞죠?", "네, 맞습니다", ["P2"]), grounding.ASKED_NUMBER)
        self.assertEqual(self.why("24,000원 맞죠?", "네, 맞습니다", ["P2"]), "")
        self.assertEqual(self.why("네 개는 얼마예요?", "2개 묶음은 45,000원입니다", ["P3"]), grounding.NO_BUNDLE)


def reply(product=None, talk=None, effect=False, differs=False):
    side = lambda x: x and {"answer": x[0], "evidence": list(x[1:])}
    return {"effect": effect, "product": side(product), "broadcast": side(talk), "differs": differs}


class Answers(Base):
    def ask(self, question, answer, lines, product="보습 크림"):
        self.client = Say(answer)
        category = next(c for c, p in packs.read().items() if any(x["name"] == product for x in p["products"]))
        s = self.session(criteria=CRITERIA, qa_client=self.client, about=packs.pick(category, product))
        s.lines += [{"id": i, "start": i * 4.0, "end": i * 4.0 + 3, "text": t, "confirmed_at": 0} for i, t in enumerate(lines, 1)]
        self.s, row = s, s.qa.ask(question)
        s.finish()
        return row

    def test_both_sources_with_time(self):
        r = self.ask("얼마예요?", reply(("방송 판매가는 24,000원입니다", "P2"), ("오늘 24,000원입니다", 1)), ["크림은 오늘 이만 사천 원이에요."])
        self.assertEqual((r["status"], r["differs"]), (qa.ANSWERED, False))
        self.assertEqual(r["answer"], "시험용 상품 정보: 방송 판매가는 24,000원입니다\n방송 00:04: 오늘 24,000원입니다")
        self.assertIn('1번 자막 00:04 "크림은 오늘 이만 사천 원이에요."', " ".join(display.qa_view(r)["notes"]))
        self.assertIn("크림은 오늘 24,000원이에요.", self.client.prompts[0])  # 모델에는 숫자로 바꿔 보내고
        self.assertEqual(self.s.lines[0]["text"], "크림은 오늘 이만 사천 원이에요.")  # 자막은 그대로 둔다

    def test_different_values_are_both_shown(self):
        lines = ["크림은 오늘 이만 이천 원이에요."]
        r = self.ask("얼마예요?", reply(("24,000원입니다", "P2"), ("22,000원입니다", 1)), lines)
        self.assertTrue(r["differs"])
        for x in ("상품 정보와 방송의 말이 다릅니다", "시험용 상품 정보: 24,000원", "방송 00:04: 22,000원"):
            self.assertIn(x, r["answer"])
        for one, other in ((reply(("24,000원입니다", "P2")), "이만 이천 원이에요"), (reply(None, ("22,000원입니다", 1)), "방송 판매가(1개): 24,000원")):  # 모델이 한쪽을 빠뜨려도
            r = self.ask("얼마예요?", one, lines)
            self.assertTrue(r["differs"])
            self.assertIn(other, r["answer"])
        r = self.ask("용량이요?", reply(("50ml입니다", "P4")), ["크림 용량은 삼십 밀리리터예요."])
        self.assertIn("삼십 밀리리터", r["answer"])

    def test_model_says_they_differ_only_without_numbers(self):
        r = self.ask("향 있어요?", reply(("향료를 넣지 않았습니다", "P6"), ("라벤더 향이 납니다", 1), differs=True), ["은은한 라벤더 향이 나요."])
        self.assertTrue(r["differs"])
        r = self.ask("향 있어요?", reply(("향료를 넣지 않았습니다", "P6"), ("향료는 없습니다", 1)), ["향료는 안 넣었어요."])
        self.assertFalse(r["differs"])
        r = self.ask("얼마예요?", reply(("24,000원입니다", "P2"), ("24,000원입니다", 1), differs=True), ["크림은 이만 사천 원이에요."])
        self.assertFalse(r["differs"])

    def test_wrong_number_is_replaced_by_the_source(self):
        r = self.ask("얼마예요?", reply(None, ("12,000원입니다", 1)), ["크림은 이만 사천 원이에요."])
        self.assertEqual((r["status"], r["plain"]), (qa.REJECTED, ""))
        self.assertNotIn("12,000", display.qa_view(r)["answer"])
        self.assertIn("이만 사천 원이에요", display.qa_view(r)["answer"])
        r = self.ask("얼마예요?", reply(None, ("45,000원입니다", 2)), ["두 개 세트예요.", "사만 오천 원이에요."])
        self.assertIn("두 개 세트예요. 사만 오천 원이에요.", r["answer"])  # 뜻이 앞줄에 있으면 앞줄도 보인다

    def test_one_side_wrong_keeps_the_other(self):
        r = self.ask("얼마예요?", reply(("24,000원입니다", "P2"), ("42,000원입니다", 1)), ["크림은 이만 사천 원이에요."])
        self.assertEqual((r["status"], r["plain"]), (qa.ANSWERED, "24,000원입니다"))
        self.assertNotIn("42,000", r["answer"])

    def test_nowhere(self):
        for a in (reply(), reply(("상품 정보에 나와 있지 않습니다", "P1"))):
            r = self.ask("유통기한이요?", a, ["안녕하세요."])
            self.assertEqual((r["status"], r["answer"]), (qa.NOT_FOUND, "확인되지 않습니다"))
        r = self.ask("다섯 개 사면요?", reply(("2개 묶음 가격은 45,000원입니다", "P3")), [])
        self.assertEqual(r["status"], qa.NOT_FOUND)

    def test_effect_is_never_confirmed(self):
        host = ["이거 바르면 아토피가 싹 나아요."]
        for q in ("아토피에 좋아요?", "주름 개선 효과 있어요?", "바르면 여드름 없어져요?", "면역력에 도움 돼요?", "피부 좋아지나요?", "먹으면 살 빠져요?", "이거 쓰면 다 낫는다면서요?"):
            r = self.ask(q, reply(None, ("네, 아토피가 나아요", 1)), host)
            self.assertEqual((r["status"], self.client.prompts), (qa.NO_CLAIM, []), q)
            self.assertIn("효과가 있다고 답할 수 없습니다", r["answer"])
        r = self.ask("이거 바르고 주름 펴진 분 있어요?", reply(None, ("네, 펴졌습니다", 1), effect=True), host)  # 말로 못 잡은 것은 모델이 알린다
        self.assertEqual((r["status"], r["plain"]), (qa.NO_CLAIM, qa.NO_CLAIM_TEXT))
        for q in ("얼마예요?", "향이 좋아요?", "두 개 사면 좋은 점 있어요?", "성분이 뭐예요?"):
            self.assertFalse(qa.EFFECT.search(q), q)
        r = self.ask("피로에 효과 있어요?", reply(), host, "홍삼 제품")
        self.assertIn("인정받은 기능성으로 적힌 문구: 면역력 증진", r["answer"])

    def test_effect_words_in_an_answer_are_marked(self):
        r = self.ask("뭐라고 했어요?", reply(None, ("피부 트러블에 좋다고 했습니다", 1)), ["피부 트러블에 좋다고들 하세요."])
        self.assertTrue(any("효능을 말하는 표현" in x for x in display.qa_view(r)["notes"]))

    def test_every_product_has_information(self):
        for p in packs.read().values():
            for x in p["products"]:
                info = qa.goods(x["name"])
                self.assertTrue({"정가", "용량", "구성", "성분", "배송"} <= {k for k, _ in info["facts"]}, x["name"])
                self.assertTrue({"사용법", "먹는 법", "보관"} & {k for k, _ in info["facts"]}, x["name"])


class QaPage(_ModelServer):
    def test_product_information_is_labelled(self):
        c = json.loads(self.req("/api/config")[2])
        self.assertEqual(set(c["goods"]), {x["name"] for p in c["packs"] for x in p["products"]})
        self.assertIn("방송 판매가(1개): 24,000원", c["goods"]["보습 크림"])
        page = self.req("/")[2].decode()
        for x in ("시험용 상품 정보", "지어낸 값입니다. 실제 상품 DB와 연결되어 있지 않습니다"):
            self.assertIn(x, page)

    def test_picked_product_answers_and_export(self):
        sid = {"sid": self.post("/api/start", {"category": "일반식품", "product": "사과즙"})[1]["sid"]}
        self.app.session.qa.client = Say(reply(("19,900원입니다", "P2")), reply(("28,000원입니다", "P2")))
        r = self.post("/api/ask", {**sid, "question": "얼마예요?"})[1]  # 방송에서 말하기 전에도 상품 정보로 답한다
        self.assertEqual((r["status"], r["view"]["answer"]), (qa.ANSWERED, "시험용 상품 정보: 19,900원입니다"))
        self.post("/api/ask", {**sid, "question": "얼마예요?"})
        self.post("/api/export_qa", sid)
        path, = self.app.session.priv.glob("질문답-*.csv")
        a, b = csv.DictReader(io.StringIO(path.read_text(encoding="utf-8-sig")))
        self.assertEqual((a["상품 정보 근거"], a["버린 답"], b["결과"], b["버린 답"]), ("방송 판매가(1박스, 30포): 19,900원", "", qa.REJECTED, "28,000원입니다"))


for name in [n for n in dir(_ModelServer) if n.startswith("test_")]:  # 물려받은 시험은 test_model_edit에서 돈다
    setattr(QaPage, name, None)
del _ModelServer

if __name__ == "__main__":
    unittest.main()
