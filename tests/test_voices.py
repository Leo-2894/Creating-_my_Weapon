"""목소리 비교 페이지(LC-127): 다 고르기 전에는 이름이 새지 않고, 본 뒤에는 바꾸지 못한다."""
import json
import unittest

from tools.voices.check import apart
from tools.voices.hear import KEEP, LETTERS, NAMES, Test, mix, usual

LINES = [{"id": f"l{i}", "name": "인사", "text": "안녕하세요."} for i in range(10)]
VOICES = ["supertonic", "qwen17", "zunda"]


class Blind(unittest.TestCase):
    def setUp(self):
        self.order = mix(LINES, VOICES)
        self.test = Test(LINES, self.order, {"best": {}})

    def test_every_line_has_every_voice_in_its_own_order(self):
        for row in self.order.values():
            self.assertEqual((list(row), sorted(c["voice"] for c in row.values())), (list(LETTERS), sorted(VOICES)))
        self.assertGreater(len({tuple(c["voice"] for c in row.values()) for row in self.order.values()}), 1)

    def test_names_stay_hidden_until_every_line_is_picked(self):
        for line in LINES:
            view = self.test.view()
            self.assertNotIn("result", view)
            self.assertFalse([v for v in (*VOICES, *NAMES.values()) if v in json.dumps(view["lines"], ensure_ascii=False)])
            with self.assertRaises(ValueError):
                self.test.pick({"final": NAMES["zunda"]})
            self.test.pick({"line": line["id"], "best": next(k for k, c in self.order[line["id"]].items() if c["voice"] == "qwen17")})
        result = self.test.view()["result"]
        self.assertEqual(result["count"][0], (NAMES["qwen17"], 10))
        self.assertEqual(sum(n for _, n in result["count"]), 10)

    def test_picks_are_closed_after_the_names_are_shown(self):
        for line in LINES:
            self.test.pick({"line": line["id"], "best": "가"})
        with self.assertRaises(ValueError):
            self.test.pick({"line": "l0", "best": "나"})
        self.assertEqual(self.test.pick({"final": KEEP})["picks"]["final"], KEEP)

    def test_wrong_picks_are_refused(self):
        for bad in ({}, {"line": "l0", "best": "마"}, {"line": "없음", "best": "가"}):
            with self.assertRaises(ValueError):
                self.test.pick(bad)

    def test_the_order_is_kept_but_mixed_again_when_a_voice_is_added(self):
        self.assertIs(mix(LINES, VOICES, self.order), self.order)
        self.assertIsNot(mix(LINES, VOICES[:2], self.order), self.order)


class Take(unittest.TestCase):
    def test_a_take_that_never_ends_is_skipped(self):
        self.assertEqual([usual(s) for s in ([10.5, 9.3, 9.7], [37.6, 13.8, 13.3], [31.7, 14.0, 38.8])], [0, 1, 1])


class Heard(unittest.TestCase):
    def test_only_words_read_differently_are_listed(self):
        self.assertEqual(apart("가방은 삼만 이천 원, 물통은 이 점 오 리터예요.", "가방은 32,000원 물통은 2.5L예요"), [])
        self.assertEqual(apart("Soft Mist 가습기는 USB-C로 꽂아요.", "소프트 미스트 가습기는 유에스비 씨로 꽂아요."), [])
        self.assertEqual(len(apart("가방은 삼만 이천 원이에요.", "가방은 사만 이천 원이에요.")), 1)


if __name__ == "__main__":
    unittest.main()
