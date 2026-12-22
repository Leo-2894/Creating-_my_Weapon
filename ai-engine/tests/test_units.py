"""LLM에 보낼 단위로 묶기(LC-42의 ㄴ)."""

import unittest
from dataclasses import dataclass

from app.transcribe import Lines
from app.units import Units


@dataclass
class Said:
    start: float
    end: float
    text: str


def texts(units: list[list[Said]]) -> list[list[str]]:
    return [[x.text for x in u] for u in units]


class UnitsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.units: Units[Said] = Units()

    def step(
        self, *lines: Said, now: float, stops: tuple[float, ...] = (), coming: float | None = None
    ) -> list[list[str]]:
        return texts(self.units.step(lines, stops, now, coming))

    def test_a_sentence_over_two_lines_closes_at_its_end(self) -> None:
        self.assertEqual(self.step(Said(0, 2, "이 크림은"), now=3.0, coming=2.1), [])
        self.assertEqual(self.step(Said(2.1, 3, "좋아요."), now=4.0), [["이 크림은", "좋아요."]])
        self.assertEqual(self.units.close(), [])

    def test_a_late_full_stop_closes_the_line_before_it(self) -> None:
        self.step(Said(0, 2, "좋아요"), now=3.0, coming=2.1)
        self.assertEqual(self.step(now=3.1, stops=(2.0,), coming=2.1), [["좋아요"]])
        self.step(Said(2.1, 4, "그리고"), now=5.0, coming=4.1)
        # 마침표와 다음 문장의 줄이 함께 왔다
        got = self.step(Said(4.1, 6, "다음"), now=7.0, stops=(4.0,), coming=6.1)
        self.assertEqual(got, [["그리고"]])
        self.assertEqual(texts(self.units.close()), [["다음"]])

    def test_more_than_a_second_of_quiet_closes(self) -> None:
        self.step(Said(0, 1, "가"), now=2.0)
        self.assertEqual(self.step(now=4.0), [])  # 방금 한 말은 아직 자막에 없을 수 있다
        self.assertEqual(self.step(now=4.1), [["가"]])
        self.step(Said(10, 11, "나"), now=12.0)
        self.assertEqual(self.step(now=12.1, coming=12.0), [])
        self.assertEqual(self.step(now=12.2, coming=12.1), [["나"]])
        self.step(Said(20, 21, "다"), now=22.0)
        self.assertEqual(self.step(Said(22.1, 23, "라"), now=22.5, coming=23.1), [["다"]])

    def test_six_seconds_from_the_first_line_closes(self) -> None:
        self.step(Said(0, 2, "가"), now=3.0, coming=2.1)
        self.assertEqual(self.step(Said(2.1, 4, "나"), now=5.9, coming=4.1), [])
        self.assertEqual(self.step(now=6.0, coming=4.1), [["가", "나"]])

    def test_a_line_starting_six_seconds_after_the_first_is_not_joined(self) -> None:
        """줄이 늦게 완성돼 6초가 지난 것을 새 줄과 함께 알게 될 때. 쉬지는 않았다."""
        for start, want in ((5.9, []), (6.0, [["가", "나"]])):
            self.units = Units()
            self.step(Said(0, 3, "가"), Said(3.1, 5.8, "나"), now=5.9, coming=5.9)
            got = self.units.step([Said(start, 6.5, "다")], (), 5.95, 6.6)
            self.assertEqual(texts(got), want)

    def test_lines_that_must_not_be_joined(self) -> None:
        self.units = Units(lambda last, line: last.text[0] == line.text[0])
        got = self.step(Said(0, 1, "a1"), Said(1, 2, "a2"), Said(2, 3, "b1"), now=3, coming=3.1)
        self.assertEqual(got, [["a1", "a2"]])
        self.assertEqual(texts(self.units.close()), [["b1"]])

    def test_lines_in_the_wrong_order_are_not_joined(self) -> None:
        self.step(Said(5, 6, "새 연결"), now=6.5, coming=6.1)
        got = self.step(Said(4, 5, "앞 연결"), now=6.6, coming=6.1)
        self.assertEqual(got, [["새 연결"], ["앞 연결"]])


class LateStopTest(unittest.TestCase):
    def test_lines_tell_when_a_full_stop_came_after_the_line(self) -> None:
        def item(start: float, text: str, kind: str = "pronunciation") -> dict[str, object]:
            end = start if kind == "punctuation" else start + 0.5
            return dict(StartTime=start, EndTime=end, Content=text, Type=kind, Stable=True)

        lines = Lines()
        first = [item(0.0, "좋아요")]
        result = {"ResultId": "r", "IsPartial": True, "Alternatives": [{"Items": first}]}
        lines.update(result, 0.0)
        lines.tick(3.0)
        self.assertEqual((lines.take(), lines.take_stops()), ([(0.0, 0.5, "좋아요")], []))
        items = [*first, item(0.5, ".", "punctuation")]
        lines.update({**result, "IsPartial": False, "Alternatives": [{"Items": items}]}, 10.0)
        self.assertEqual((lines.take(), lines.take_stops(), lines.take_stops()), ([], [10.5], []))


if __name__ == "__main__":
    unittest.main()
