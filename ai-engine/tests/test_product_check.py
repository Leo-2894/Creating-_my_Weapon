"""말한 가격·용량과 상품 정보의 비교(LC-62). 문장은 모두 지어냈다."""

import time
import unittest

from app import events
from app.product_check import CHECK, Spec, mismatches, number, read, spec

THIS = spec(1, "시험 수분 앰플 50ml", 29900)


def reasons(text: str, now: Spec = THIS, before: str = "") -> list[str]:
    begin = len(before) + 1 if before else 0
    return [
        m.reason for m in mismatches(f"{before} {text}" if before else text, begin, lambda _: now)
    ]


def price(said: str) -> str:
    return f"등록한 가격은 29,900원인데 {said}원이라고 말했습니다."


def volume(said: str) -> str:
    return f"등록한 용량은 50ml인데 {said}ml라고 말했습니다."


class Numbers(unittest.TestCase):
    def test_every_way_to_write_a_number(self) -> None:
        for text, want in (
            ("29,900", 29900),
            ("29900", 29900),
            ("2만 9천 9백", 29900),
            ("2만9,900", 29900),
            ("이만구천구백", 29900),
            ("이만 구천 구백", 29900),
            ("만 구천구백", 19900),
            ("십이만 삼천사백오십", 123450),
            ("천만", 10_000_000),
            ("만", 10000),
            ("오십", 50),
            ("0.5", 0.5),
        ):
            self.assertEqual(number(text), want, text)

    def test_what_is_not_one_number(self) -> None:
        for text in (
            "50 29,900",
            "이삼만",
            "오늘 3 5천",
            "2만 29,900",
            "3억 5천만",
            "100억",
            "9백 9천",
            "만 만",
        ):
            self.assertIsNone(number(text), text)

    def test_korean_digits_inside_other_words_are_not_numbers(self) -> None:
        for text, want in (
            ("가격이 만 원", [10000]),
            ("하지만 29,900원", [29900]),
            ("이 29,900원짜리", [29900]),
            ("하지만 원래", []),
            ("이만 원래대로", []),
            ("오십 밀리미터", []),
            ("50mg", []),
            ("SPF50 60ml", [60]),
            ("1.1리터", [1100]),
        ):
            self.assertEqual([s.value for s in read(text)], want, text)
        (this,) = read("이 만 원")  # "이 상품이 만 원"인지 2만 원인지 알 수 없다
        self.assertNotEqual(this.value, this.value)

    def test_a_very_long_number_does_not_stop_the_engine(self) -> None:
        start = time.monotonic()
        for text in ("1" * 3000, "1 " * 1500, "일" * 3000, "일 " * 1500, "1," * 1500):
            read(text)
        self.assertLess(time.monotonic() - start, 5)


class Registered(unittest.TestCase):
    def test_volume_only_when_the_name_has_one(self) -> None:
        for name, want in (
            ("앰플 50ml", (50, "ml")),
            ("SPF50+ 선크림 50 mL", (50, "ml")),
            ("크림 80g", (80, "g")),
            ("샴푸 1L", (1000, "ml")),
            ("앰플", None),
            ("앰플 50ml+10ml", None),
            ("앰플 50ml 2개", None),
            ("앰플 50ml x 2", None),
            ("앰플 50ml 1+1", None),
            ("앰플 세트 50ml", None),
            (None, None),
            (50, None),
        ):
            self.assertEqual(spec(1, name, 1).volume, want, name)

    def test_a_broken_price_is_unknown(self) -> None:
        for value in (None, 0, -1, True, "29900", 29900.5, [29900]):
            self.assertIsNone(spec(1, "앰플 50ml", value).price, value)
            self.assertEqual(reasons("19,900원이에요", spec(1, "앰플 50ml", value)), [])
        self.assertEqual(reasons("30ml예요", spec(1, "앰플", 29900)), [])
        self.assertEqual(reasons("30g이에요"), [])  # 단위가 다르면 비교할 수 없다


class Found(unittest.TestCase):
    def test_different_values(self) -> None:
        for text, want in (
            ("19,900원이에요", price("19,900")),
            ("만 구천구백 원에 드려요", price("19,900")),
            ("이만 구천 원이에요", price("29,000")),
            ("이 19,900원짜리 앰플", price("19,900")),
            ("하나에 2만 원입니다", price("20,000")),
            ("한 병에 19,900원", price("19,900")),
            ("100개 한정으로 19,900원", price("19,900")),
            ("19,900원 선착순이에요", price("19,900")),
            ("19,900원 이 상품", price("19,900")),
            ("19,900원에 무료 배송까지", price("19,900")),
            ("용량이 30ml예요", volume("30")),
            ("삼십 밀리 들어 있어요", volume("30")),
            ("0.1리터예요", volume("100")),
            ("백 밀리 대용량이에요", volume("100")),
        ):
            self.assertEqual(reasons(text), [want], text)

    def test_the_right_number_is_picked_from_several(self) -> None:
        for text, want in (
            ("정가 39,900원인데 오늘은 19,900원이에요", [price("19,900")]),
            ("원래 4만 원인데 지금은 29,900원이에요", []),
            ("다른 데는 4만 원인데 저희는 19,900원이에요", [price("19,900")]),
            ("29,900원 아니고 19,900원이에요", [price("19,900")]),
            ("19,900원 아니고 29,900원이에요", []),
            ("50ml에 19,900원이에요", [price("19,900")]),
            ("30ml에 29,900원이에요", [volume("30")]),
            ("가격은 19,900원, 용량은 30ml", [price("19,900"), volume("30")]),
            ("SPF50에 용량은 50ml, 가격은 29,900원", []),
        ):
            self.assertEqual(reasons(text), want, text)


class Skipped(unittest.TestCase):
    """지금 파는 상품 하나의 값이라고 볼 수 없는 말."""

    def test_not_compared(self) -> None:
        for text in (
            # 등록한 값과 같다
            "29,900원이에요", "2만 9천 9백 원", "이만구천구백 원", "50ml예요", "오십 밀리",
            # 정가와 할인
            "원래 4만 원이에요", "4만 원이 정가예요", "만 원 할인해 드려요", "할인해서 19,900원",
            "만 원 쿠폰 드려요", "만 원 깎아 드려요", "만 원이나 싸요", "4만 원 하던 거예요",
            "만 원 차이예요", "방송 끝나면 4만 원이에요",
            # 여러 개
            "두 개에 5만 원", "5만 원에 두 개", "세 병 사시면 8만 원", "둘이 합쳐서 5만 원",
            "1+1에 4만 원", "49,900원에 50ml 두 개", "50ml 두 개에 49,900원", "두 병이면 100ml예요",
            # 조건, 배송, 다른 상품
            "5만 원 이상 무료 배송", "5만 원 넘으면 무료", "배송비는 3천 원",
            "카드 결제하면 2만 원", "다른 데는 4만 원이에요", "백화점에서 4만 원", "토너는 3만 원",
            "사은품으로 10ml 드려요", "리필 40ml는 19,900원", "30ml도 있어요", "매출 3억 5천만 원",
            # 어림한 값과 범위
            "3만 원대예요", "3만 원도 안 해요", "3만 원이 안 돼요", "약 3만 원", "한 3만 원 해요",
            "3만 원쯤 해요", "3만 원 정도", "거의 3만 원", "몇만 원씩 해요", "2만~3만 원",
            "2, 3만 원", "2만 원에서 3만 원 사이", "이삼만 원", "약 60ml", "60ml 정도",
            # 쓰는 양과 나눈 값
            "하루에 2ml만 바르세요", "2ml씩 발라 주세요", "100ml당 6만 원", "만 원꼴", "월 9,900원",
            # 부정, 인용, 질문
            "19,900원 아니에요", "19,900원이라는 말은 틀려요", "19,900원인가요?", "4만 원?",
            # 어느 것이 이 상품의 값인지 알 수 없다
            "29,900원짜리를 19,900원에", "작은 병은 19,900원이고 큰 병은 39,900원", "이 만 원",
            "19,900원 또는 25,000원이에요",
        ):  # fmt: skip
            self.assertEqual(reasons(text), [], text)

    def test_words_before_this_sentence(self) -> None:
        self.assertEqual(reasons("4만 원이에요", before="원래"), [])
        self.assertEqual(reasons("5만 원이에요", before="두 개에"), [])
        self.assertEqual(reasons("9천 9백 원이에요", before="2만"), [])  # 한 수인지 알 수 없다
        self.assertEqual(reasons("19,900원이에요", before="원래 비싸요."), [price("19,900")])
        self.assertEqual(reasons("좋아요", before="19,900원이에요."), [])  # 앞에서 이미 봤다


class Criteria(unittest.TestCase):
    def test_every_value_the_event_needs(self) -> None:
        for c in CHECK["criteria"]:
            got = events.findings(CHECK["criteria"], [c["id"]])
            self.assertEqual((got["violationTypes"], got["severity"]), (["SPEC_MISMATCH"], "HIGH"))
            self.assertEqual(reasons(got["alternative"]), [])
