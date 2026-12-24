"""근거 있는 질문 답변(LC-52): 수를 읽는 것, 답의 수를 근거와 견주는 것, 두 근거를 나눠 보이는 것. 모델은 정해 둔 답을 하는 모의 객체이고 문장은 모두 합성이다."""
import csv
import io
import json
import unittest
from types import SimpleNamespace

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


    def test_other_words_after_the_price(self):  # R1-1
        for end in ("인데요", "인데", "인 상품이에요", "인 거예요", "인가요", "인지라 부담 없어요", "인 만큼 서두르세요", "이에요", "이고요", "이거든요"):
            for won in ("이만 사천 원", "이만사천원", "24,000원"):
                line = f"크림은 오늘 {won}{end}"
                self.assertIn(f"24,000원{end}", numbers.digits(line))
                self.assertEqual([n.same for n in numbers.read(line)], [24000], line)
            for won in ("삼만 원", "30,000원"):
                self.assertEqual(self.why("얼마예요?", f"오늘 {won}{end}", [22]), grounding.NO_NUMBER, end)
        self.assertEqual(numbers.read("이 원인은 건조함이고 원료는 좋아요"), [])
        self.assertFalse(numbers.unread("이 원인은 건조함이에요"))

    def test_price_before_the_name(self):  # '만 구천 원인 비타민'은 비타민의 값, '32,000원인 정가'는 정가다
        items = grounding.Items(CREAM["words"], CREAM["others"])
        for line, item, kind in (("크림이랑 같이 만 구천 원인 비타민도 드려요", "?비타민", ""), ("크림 옆에 이만 구천 원인 세럼도 있어요", "세럼", ""), ("만 구천 원인 이 크림", grounding.OWN, ""), ("크림은 32,000원인 정가를", grounding.OWN, grounding.LIST)):
            (x,) = grounding.seen(line, items)
            self.assertEqual((x.item, x.kind), (item, kind), line)

    def test_question_names_another_product(self):  # R1-2
        for q in ("수건은 얼마예요?", "수건 얼마예요?", "수건 가격이요", "수건이요?", "쇼핑백은 얼마예요?", "비타민 두 개는 얼마예요?", "라면 한 박스에 얼마예요?", "꿀 얼마예요?", "크림 말고 양말은 얼마예요?", "세럼은 얼마예요?",
                  "머그컵 있어요? 얼마예요?", "수건은 할인해서 얼마예요?", "얼마예요 텀블러는?", "크림이랑 치약 중에 치약은 얼마예요?", "아까 보여준 담요 얼마예요?"):
            for a, key in (("24,000원입니다", "P2"), ("45,000원입니다", "P3"), ("크림은 24,000원입니다", "P2")):
                self.assertTrue(self.why(q, a, [key]), (q, a))

    def test_names_that_end_like_verbs(self):  # R2-2: '맥주는'의 '주는'은 동사가 아니다
        for w in ("맥주", "소파", "양파", "괄사", "행주", "카카오", "소주"):
            self.assertEqual(self.why(f"{w}는 얼마예요?", "24,000원입니다", ["P2"]), grounding.OTHER_ITEM, w)
        for q in ("지금 사는 가격은 얼마예요?", "지금 파는 건 얼마예요?", "판매하는 한 개 얼마예요?", "학생들은 얼마예요?", "집에서는 얼마예요?", "금주는 얼마예요?"):
            self.assertEqual(self.why(q, "24,000원입니다", ["P2"]), "", q)

    def test_question_without_a_product_name(self):
        items = grounding.Items(CREAM["words"], CREAM["others"])
        for q in ("얼마예요?", "가격은 얼마예요?", "두 개는 얼마예요?", "지금 사면 얼마예요?", "엄마 선물로 사면 얼마예요?", "소리가 안 들렸어요 얼마예요?", "빨간 거 얼마예요?", "피부가 예민한데 써도 돼요? 얼마예요?", "화면에 안 나와요 얼마예요?", "군인 할인은 얼마예요?", "헉 얼마예요?", "카드가는 얼마예요?", "내년에는 얼마예요?", "기본 구성은 얼마예요?", "초등학생은 몇 개 먹어요?",
                  "박스당 얼마예요?", "배송비는 얼마예요?", "저도 얼마예요?", "용량이요?", "크림 얼마예요?", "보습크림 가격이요", "크림 두 개 세트는 얼마예요?", "프리미엄 보습 크림 얼마예요?"):
            self.assertLessEqual(set(items.topics(q)), {grounding.OWN}, q)

    def test_calling_this_product(self):  # R1-3
        items = grounding.Items(CREAM["words"], CREAM["others"])
        for text in ("저희 보습 크림", "프리미엄 보습 크림", "국내산 보습크림", "고보습 크림", "저희 크림", "우리 크림", "겨울 필수품 보습 크림", "새 보습 크림"):
            self.assertEqual(items.all(text), [grounding.OWN], text)
        for text in ("수분 크림", "저희 수분 크림", "수분크림", "타사 보습 크림", "꿀 보습 크림", "어린이 보습 크림", "다른 회사 보습 크림"):
            self.assertNotIn(grounding.OWN, items.all(text), text)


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

    def test_uncertain_counts_follow_the_model(self):  # R1-4
        for product, q, fact, line, a, b in (("유산균 제품", "하루에 몇 개 먹어요?", "P7", "유산균은 하루 세 캡슐 드세요.", "하루 2캡슐", "하루 3캡슐"), ("보리 과자", "한 상자에 몇 봉지예요?", "P5", "과자 한 상자에 열 봉지예요.", "12봉지", "10봉지"),
                                              ("보습 크림", "하루에 몇 번 발라요?", "P7", "크림은 하루 세 번 바르세요.", "하루 2번", "하루 3번")):
            r = self.ask(q, reply((a, fact), (b, 1), differs=True), [line], product)
            self.assertTrue(r["differs"], r["answer"])
            for x in ("다릅니다", a, b):
                self.assertIn(x, r["answer"])
            r = self.ask(q, reply((a, fact), (a, 1), differs=True), [line.replace("세 ", "두 ").replace("열 봉지", "열두 봉지")], product)
            self.assertEqual((r["status"], r["differs"]), (qa.ANSWERED, False))
        r = self.ask("얼마예요?", reply(("정가는 32,000원, 방송 판매가는 24,000원입니다", "P1", "P2"), ("1개에 24,000원입니다", 1), differs=True), ["크림 한 개 이만 사천 원이에요."])
        self.assertFalse(r["differs"])

    def test_bundles_are_not_a_difference(self):  # 묶음이 달라 값과 개수가 다른 것은 모델이 다르다고 해도 알리지 않는다
        info = qa.goods("홍삼 제품")
        items = grounding.Items(info["words"], info["others"])
        see = lambda text: grounding.seen(text, items)
        self.assertFalse(grounding.unsure(see("홍삼 1박스 30포에 59,000원"), see("홍삼 2박스 60포에 110,000원")))
        self.assertFalse(grounding.unsure(see("홍삼 1박스에 59,000원"), see("홍삼 2박스에 59,000원")))
        self.assertTrue(grounding.unsure(see("홍삼 1박스 30포에 59,000원"), see("홍삼 1박스 28포에 59,000원")))

    def test_price_of_one_unit(self):  # R2-1: '1박스, 30포'는 한 개의 값이다
        for product, unit, sale, other, bundle in (("보습 크림", "한 개", "24,000원", "21,000원", ("두 개", "45,000원")), ("세안제", "한 개", "12,900원", "11,000원", ("세 개", "33,000원")),
                                                   ("홍삼 제품", "한 박스", "59,000원", "55,000원", ("두 박스", "110,000원")), ("유산균 제품", "한 통", "29,900원", "33,000원", ("세 통", "79,000원")),
                                                   ("보리 과자", "한 상자", "9,900원", "7,900원", ("세 상자", "27,000원")), ("사과즙", "한 박스", "19,900원", "17,000원", ("두 박스", "36,000원"))):
            mine, both = (f"{sale}입니다", "P2"), lambda v: (f"{v}입니다", 1)
            for line in (f"{product}은 오늘 {{}}이에요.", f"{product} {unit}에 {{}}이에요."):
                for a in (reply(mine, both(other), differs=True), reply(None, both(other)), reply(mine)):
                    r = self.ask("얼마예요?", a, [line.format(other)], product)
                    self.assertEqual((r["status"], r["differs"]), (qa.ANSWERED, True), (line, a))
                    for x in ("다릅니다", sale, other):
                        self.assertIn(x, r["answer"], (line, a))
                for a in (reply(mine, both(sale), differs=True), reply(None, both(sale)), reply(mine)):
                    r = self.ask("얼마예요?", a, [line.format(sale)], product)
                    self.assertEqual((r["status"], r["differs"]), (qa.ANSWERED, False), (line, a))
            for before in ("사은품 하나 더 챙겨 드릴게요.", "샘플 하나 더 드리고", "쇼핑백 한 개 더 드려요.", "사시면 사은품 하나 더 드려요.", "샘플 한 통 더 드려요.", "한 번 더 주문하시는 분들 많아요.", "한 박스 더 주문하시는 분들 많아요.",
                           "하루 한 통 더 드시는 분도 계세요.", "플러스 친구 추가하시면"):  # R3-1: 덤, 횟수, '플러스'는 이 상품이 하나 더 오는 말이 아니다
                for line in (f"{product} 오늘 {other}이에요.", f"{product} {unit}에 {other}이에요."):
                    for a in (reply(mine, (f"{other}입니다", 2), differs=True), reply(None, (f"{other}입니다", 2))):
                        r = self.ask("얼마예요?", a, [before, line], product)
                        for x in ("다릅니다", sale, other):
                            self.assertIn(x, r["answer"], (before, line, a))
            r = self.ask("얼마예요?", reply(mine, (f"{bundle[0]}에 {bundle[1]}입니다", 1), differs=True), [f"{product} {bundle[0]}에 {bundle[1]}이에요."], product)
            self.assertEqual((r["status"], r["differs"]), (qa.ANSWERED, False), product)

    def test_not_the_price_of_one_unit(self):  # 묶음, 1+1, 한 포의 값은 한 개의 값과 견주지 않는다
        for line in ("홍삼 1+1에 110,000원이에요.", "홍삼 한 박스에 110,000원, 한 박스 더 드려요.", "홍삼 한 박스에 한 박스 더 드려서 110,000원이에요.", "홍삼 원 플러스 원으로 110,000원이에요.", "홍삼 하나 사시면 하나 더 드려요. 110,000원이에요.", "홍삼 하나 사시면 하나 더, 110,000원이에요.",
                     "홍삼 한 박스에 하나 더 드려서 110,000원이에요.", "홍삼 똑같은 거 하나 더 드려서 110,000원이에요.", "홍삼 한 세트에 110,000원이에요.", "홍삼 두 박스 육십 포에 110,000원이에요.", "홍삼 한 포에 2,000원꼴이에요."):
            won = "2,000원" if "2,000" in line else "110,000원"
            self.assertFalse(self.ask("얼마예요?", reply(("59,000원입니다", "P2"), (f"{won}입니다", 1)), [line], "홍삼 제품")["differs"], line)
        for q in ("한 봉지에 얼마예요?", "봉지당 얼마예요?", "낱개로 얼마예요?", "두 봉지에 얼마예요?", "1+1은 얼마예요?", "두 상자에 얼마예요?"):
            self.assertNotEqual(self.ask(q, reply(("9,900원입니다", "P2")), [], "보리 과자")["status"], qa.ANSWERED, q)
        items = grounding.Items(["현미칩"], [], "봉지")  # 봉지로 파는 상품의 한 상자는 묶음이다
        (one, _), (box, _) = ([x for x in grounding.seen(t, items) if x.num.unit == "원"] * 2 for t in ("방송 판매가(1봉지): 1,500원", "한 상자에 열 봉지, 만 이천 원"))
        self.assertFalse(grounding.differ([one], [box]) or not grounding.plain(one) or grounding.plain(box))

    def test_introduced_with_other_words(self):  # R1-3: 맞는 답은 나가고 다른 값은 둘 다 보인다
        for name in ("저희 보습 크림", "프리미엄 보습 크림", "저희 크림"):
            r = self.ask("얼마예요?", reply(None, ("24,000원입니다", 2)), [f"오늘은 {name} 보여 드릴게요.", "이만 사천 원이에요."])
            self.assertEqual((r["status"], r["differs"]), (qa.ANSWERED, False), name)
            r = self.ask("얼마예요?", reply(("24,000원입니다", "P2")), [f"오늘은 {name} 보여 드릴게요.", "이만 이천 원이에요."])
            self.assertTrue(r["differs"], name)
            self.assertIn("이만 이천 원이에요", r["answer"])

    KINDS = ("초코", "치즈", "비건", "유기농", "도라지", "매운", "명품", "프리미엄")
    PLAIN_FRONT = ("", "이 ", "그 ", "저 ", "이번 ", "저희 ", "우리 ", "오늘 ", "지금 ", "방금 ", "제품은 ", "상품은 ", "오늘은 ", "저희의 ", "이번은 ")
    PRODUCTS = {"보습 크림": "과", "세안제": "와", "홍삼 제품": "과", "유산균 제품": "과", "보리 과자": "와", "사과즙": "과"}

    def quick(self, question, answer, lines, product):
        """재생을 띄우지 않고 묻는다."""
        about = packs.pick(next(c for c, p in packs.read().items() if any(x["name"] == product for x in p["products"])), product)
        s = SimpleNamespace(lines=[{"id": i, "start": i * 4.0, "text": t} for i, t in enumerate(lines, 1)], received=0.0, about=about, screen_text=lambda x: x["text"])
        self.qa = qa.Qa(s, CRITERIA, Say(answer))
        return self.qa.ask(question)

    def test_other_kind_said_on_air(self):  # W-1: 방송에서 '초코 보리 과자'라고 말함
        for product, josa in self.PRODUCTS.items():
            for kind in self.KINDS:
                name = f"{kind} {product}"
                for lines in ([f"{name} 만 천 원이에요."], [f"{name} 볼게요.", "만 천 원이에요."], [f"{name} 볼게요.", "인기가 많아요.", "만 천 원이에요."]):
                    n = len(lines)
                    quote = ", ".join(f'00:{i * 4:02} "{lines[i - 1]}"' for i in sorted({1, n}))
                    note = f"방송에서 한 말: {quote}. 지금 파는 {product}{josa} 다른 종류일 수 있습니다."
                    # 답, 버린 답, 모델이 빠뜨린 다른 값
                    for a, state in ((reply(None, ("11,000원입니다", n)), "방송 "), (reply(None, ("7,777원입니다", n)), "방송: 답을 버렸습니다"), (reply((qa.goods(product)["facts"][1][1] + "입니다", "P2")), "방송: 다른 값이 있어")):
                        out = self.quick("얼마예요?", a, lines, product)["answer"].split("\n")
                        self.assertEqual(out.count(note), 1, (out, note))
                        self.assertTrue(out[out.index(note) - 1].startswith(state), out)
                        self.assertFalse(any(x.startswith("물어보신") for x in out))
        r = self.quick("얼마예요?", reply(None, ("9,900원입니다", 2)), ["초코 보리 과자 보셨죠.", "보리 과자는 구천구백 원이에요."], "보리 과자")
        self.assertNotIn("다른 종류", r["answer"])  # 이 상품의 이름을 다시 부름

    def test_other_kind_in_the_question(self):  # W-2: '치즈 보리 과자는 얼마예요?'
        for product, josa in self.PRODUCTS.items():
            for kind in self.KINDS:
                name = f"{kind} {product}"
                for q, a in ((f"{name} 얼마예요?", reply((qa.goods(product)["facts"][1][1] + "입니다", "P2"))), (f"{name}에 우유가 들어가요?", reply(("성분이 적혀 있습니다", "P6"))), (f"{name} 얼마예요?", reply(("7,777원입니다", "P2")))):
                    r = self.quick(q, a, [], product)
                    note = f'물어보신 "{name}"{"은" if josa == "과" else "는"} 지금 파는 {product}{josa} 다른 종류일 수 있습니다.'
                    self.assertEqual(r["answer"].split("\n")[0], note)
                    self.assertNotIn("다른 종류", r["plain"])
                    self.qa.client = Say(a)
                    r = self.qa.ask("그건 얼마예요?")
                    self.assertEqual((r["answer"].split("\n")[0], r["answer"].count(note)), (note, 1))
                    self.assertNotIn("다른 종류", self.qa.client.prompts[-1])
        for q in ("사과즙은 얼마예요?", "그건 얼마예요?"):  # 앞선 질문에서 마지막으로 말한 것은 이 상품
            self.qa.client = Say(reply(("19,900원입니다", "P2")))
            r = self.qa.ask(q)
            self.assertEqual(r["status"], qa.ANSWERED)
            self.assertNotIn("다른 종류", r["answer"])
        r = self.quick("치즈 보리 과자는 얼마예요?", reply(("9,900원입니다", "P2"), ("11,000원입니다", 1), differs=True), ["초코 보리 과자는 만 천 원이에요."], "보리 과자")
        self.assertEqual(r["answer"], '물어보신 "치즈 보리 과자"는 지금 파는 보리 과자와 다른 종류일 수 있습니다.\n상품 정보와 방송의 말이 다릅니다. 둘 다 확인해 주세요.\n시험용 상품 정보: 9,900원입니다\n방송 00:04: 11,000원입니다\n'
                                      '방송에서 한 말: 00:04 "초코 보리 과자는 만 천 원이에요.". 지금 파는 보리 과자와 다른 종류일 수 있습니다.')

    def test_no_kind_notice(self):  # W-3: 이름만 부르거나 가리키는 말, 파는 사람, 때, 소개하는 말만 붙음
        for product in self.PRODUCTS:
            for front in self.PLAIN_FRONT:
                r = self.quick(f"{front}{product} 얼마예요?", reply(None, ("11,000원입니다", 2)), [f"{front}{product} 볼게요.", "만 천 원이에요."], product)
                self.assertEqual(r["status"], qa.ANSWERED, front)
                self.assertNotIn("다른 종류", r["answer"], front)
        for q, a, status in (("초코 보리 과자는 얼마예요?", reply(), qa.NOT_FOUND), ("초코 보리 과자가 감기에 좋아요?", reply(), qa.NO_CLAIM), ("초코 보리 과자는 얼마예요?", {}, qa.REJECTED)):
            r = self.quick(q, a, ["초코 보리 과자는 만 천 원이에요."], "보리 과자")
            self.assertEqual(r["status"], status)
            self.assertNotIn("다른 종류", r["answer"])

    def test_what_counts_as_another_kind(self):
        info = qa.goods("보리 과자")
        items = grounding.Items(info["words"], info["others"])
        for text, names in (("‘초코’ 보리 과자", ["초코 보리 과자"]), ("매운보리과자", ["매운보리과자"]), ("초코 보리 과자랑 100% 보리 과자", ["초코 보리 과자", "100% 보리 과자"]), ("저희 초코 보리 과자", ["초코 보리 과자"]),
                            ("보리 과자", []), ("안녕하세요. 보리 과자", []), ("타사 보리 과자", []), ("초코맛 보리 과자", []), ("초코 과자", []), ("매운 과자", [])):
            self.assertEqual(items.other_kind(text), names, text)
        two, a = "초코 보리 과자랑 사과즙 있어요.", lambda n: reply(None, ("7,777원입니다", n))
        self.assertIn("다른 종류", self.quick("얼마예요?", a(1), [two], "보리 과자")["answer"])
        self.assertNotIn("다른 종류", self.quick("얼마예요?", a(2), [two, "만 천 원이에요."], "보리 과자")["answer"])  # 마지막으로 말한 것은 사과즙
        self.quick("치즈 보리 과자는 얼마예요?", reply(("9,900원입니다", "P2")), [], "보리 과자")
        self.qa.client = Say(reply(("9,900원입니다", "P2")))
        self.assertNotIn("다른 종류", self.qa.ask("그거 말고, 보리 과자는 얼마예요?")["answer"])

    def test_another_product_said_on_air(self):  # R1-2: 방송에서 말한 그 상품의 값은 나간다
        lines = ["크림 보셨죠.", "이번엔 수건도 볼게요.", "인기가 많아요.", "팔천 원에 드려요.", "보습 크림은 이만 사천 원이에요."]
        self.assertEqual(self.ask("수건은 얼마예요?", reply(None, ("8,000원입니다", 4)), lines)["status"], qa.ANSWERED)
        self.assertEqual(self.ask("수건 얼마예요?", reply(None, ("24,000원입니다", 5)), lines)["status"], qa.REJECTED)
        r = self.ask("수건 얼마예요?", reply(("24,000원입니다", "P2")), lines)
        self.assertEqual((r["status"], r["plain"]), (qa.REJECTED, ""))
        self.s.qa.client = Say(reply(("24,000원입니다", "P2")))
        self.assertEqual(self.s.qa.ask("그건 얼마예요?")["status"], qa.REJECTED)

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
