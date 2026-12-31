"""바꿔 쓴 욕을 되돌리는 코드와 문장을 나누는 코드(LC-115, LC-116, LC-123), 지정어(LC-132). 욕 대신 지어낸 말 "바돌", "나쁜말", "두붑", 쏘아붙이는 말 대신 "저리비켜"를 쓴다."""
import json
import subprocess
import unittest
from pathlib import Path

from claim_window.said import CURSE, MARK, MARKED, WORDS, Curses, asks, ends_here, listed, load, sentences, views, ways, worded

HERE = Path(__file__).parent
SPEECH = Path(HERE, subprocess.run(["git", "rev-parse", "--git-common-dir"], cwd=HERE, capture_output=True, text=True).stdout.strip()).parent / "private/classifier/speech5"

CURSES = Curses({
    "exact": ["바돌", "나쁜말"], "first": ["ㅂㄷ"], "sound": ["바돌", "나쁜말"], "free": [], "pairs": [], "allowed": ["바돌이"],
    "known": ["바다", "나쁜", "바둘"], "front": "이|아", "end": "(?:이|아|같은)?", "lead": "아|진짜|[가-힣]+(?:은|는)", "count": r"(?:\d|두|세|꽃|씨)$", "josa": "(?:은|는|이|가)$",
    "alone": ["두붑", "ㅛ"], "order": "(?:저리)?비켜(?:라|셈)?[아어]*", "must": ".*(?:라|셈)", "call": "좀|빨리|[가-힣]+님", "carry": "길을|잘|싹|[가-힣]+(?:가|이|에|면)|[가-힣]*개", "phrase": "꼭지 ?(?:없|돌)|(?:야|저) ?꼭지$", "surname": "김박",
    "parent": r"(?<![가-힣])(?:네|너희)\s*두목(?:한테|이|야)*(?![가-힣])", "mild": r"(?<![가-힣])에잇(?![가-힣])", "person": r"두목(?:아|이)?(?![가-힣])",
})


class CursesTest(unittest.TestCase):
    def caught(self, *texts):
        for text in texts:
            with self.subTest(text):
                self.assertTrue(CURSES.find(text.split("/")))

    def passed(self, *texts):
        for text in texts:
            with self.subTest(text):
                self.assertFalse(CURSES.find(text.split("/")))

    def test_each_way_of_hiding(self):
        self.caught("버돌", "빠똘아")  # 소리를 바꿈
        self.caught("바 돌", "아 바 돌 진짜", "나 쁜 말")  # 띄어 씀
        self.caught("바1돌", "바ㅋㅋ돌", "바~~돌", "바.돌", "바 @ 돌")  # 끼움
        self.caught("ㅂㄷ", "ㅂ ㄷ", "ㅂ.ㄷ", "ㅂㄷㅋㅋ", "ㅂㅂㄷㄷ")  # 첫소리
        self.caught("ㅂㅏㄷㅗㄹ", "바ㄷㅗㄹ", "바도ㄹ")  # 자모
        self.caught("ㅂr돌", "바己돌", "ㅂト돌")  # 비슷한 모양
        self.caught("바아아돌", "바도올", "바돌ㄹㄹ")  # 늘림
        self.caught("ㅂㅏ 돌", "빠 아 돌")  # 두 꼴

    def test_harmless(self):
        self.passed("바다", "바둘", "바돌이", "일이삼사세 바 돌", "바돌로션", "꽃바 돌려요", "바 돌려서 여세요", "바", "돌", "", "ㅋㅋ", "나쁜 말투")
        self.assertEqual([ways(t) for t in ("60정", "3시", "28센티")], [("60정",), ("3시",), ("28센티",)])  # 수는 모양을 바꿔 읽지 않는다
        self.passed("버ㄷ", "빠ㄷ")  # 첫소리가 섞였으면 나머지는 똑같아야 한다

    def test_only_when_it_stands_alone(self):
        self.caught("두붑", "두붑!", "두붑아 진짜", "이 두붑 같은", "ㅛ", "ㅛㅛㅛ", "ㅛ ㅋㅋ")
        self.passed("두붑찌개", "두 붑", "요", "ㅑ")

    def test_order_only_when_it_is_the_whole_line(self):
        self.caught("비켜", "저리 비켜라!!", "비켜셈ㅋㅋ", "비켜어", "빨리 좀 비켜", "진행자님 비켜", "민준아 비켜", "김가나 저리 비켜", "비켜 빨리", "색이 예뻐요/비켜")
        self.passed("길을 비켜", "비켜요", "비켜 드릴게요", "바다야 비켜", "문 앞에서 비켜", "길을/비켜", "제일 잘/비켜", "김치맛이 비켜")

    def test_order_inside_a_sentence_or_carried_from_the_line_before(self):
        for end in ("요", "라고 해요", "라는 뜻", "세요", "시면", "네", "서 놀랐어요"):
            self.passed(f"문이 비켜{end}", f"자꾸 비켜{end} 진짜")
        for front in ("문이", "불이", "전구가", "하루에", "안 쓰면", "100개", "두 개", "싹", "색이 제일 잘"):
            for order in ("비켜", "저리 비켜!", "비켜ㅋㅋ"):
                self.passed(f"{front}/{order}")
            for order in ("비켜라", "저리 비켜라!!", "비켜셈ㅋㅋ"):  # 명령으로만 쓰는 꼴은 앞줄을 보지 않는다
                self.caught(f"{front}/{order}")
        self.caught("색이 예뻐요/비켜", "안녕하세요/저리 비켜!")
        self.passed("전등이 비켜", "김치가 비켜")  # 토씨가 붙은 세 글자는 이름이 아니다

    def test_word_that_is_a_curse_only_with_its_neighbours(self):
        self.caught("꼭지 없네", "너는 꼭지없어", "꼭지 돌았네", "야 꼭지", "저 꼭지!!")
        self.passed("꼭지", "주전자 꼭지가 길어요", "꼭지 닦으세요", "수도꼭지 없어요", "꼭지/없네")

    def test_over_lines(self):
        self.caught("바/돌", "오늘은 바/돌 진짜", "나/쁜/말", "바/돌아")
        self.passed("바다/돌", "지금 두 바/돌", "꽃 바/돌", "바/돌려서 여세요", "바/무엇이든 말해요/돌", "바/ /이제/돌", "바 바다/돌",
                    "나쁜/말")  # "나쁜"은 온전한 말이다
        self.passed("바/아아아/돌", "바 아/돌")  # 앞줄에서는 마지막 낱말만, 가운데 줄은 두 글자까지만 붙인다
        self.passed("바돌/오늘은 두 개예요", "바 돌/오늘은 두 개예요")  # 앞줄의 욕으로 새 줄을 걸지 않는다

    def test_asks_the_team_list_both_ways(self):
        asked = []
        look = listed(lambda before, text: asked.append((before, text)) or [""], CURSES)
        self.assertEqual(look(["앞줄", "예쁘~네"]), {"kinds": [], "loud": False})
        self.assertEqual(asked, [("앞줄", "예쁘~네"), ("앞줄", "예쁘네")])
        self.assertTrue(listed(lambda before, text: [text == "그대로"], CURSES)(["그대로"])["loud"])
        self.assertTrue(look(["바", "돌"])["loud"])

    def test_tells_a_marked_word_from_a_curse(self):
        look = listed(lambda before, text: [False], CURSES)
        self.assertEqual([look([text])["kinds"] for text in ("바돌", "케찰 코아툴르스", "바돌 케찰코아툴르스", "바다")], [[CURSE], [MARKED], [CURSE, MARKED], []])

    def test_mild_word_is_not_loud_unless_a_curse_is_with_it(self):
        look = listed(lambda before, text: [False], CURSES)
        self.assertEqual([look([text]) for text in ("에잇 또 틀렸네", "에잇 바돌", "에잇이라는 상표예요")],
                         [{"kinds": [CURSE], "loud": False}, {"kinds": [CURSE], "loud": True}, {"kinds": [], "loud": False}])

    def test_mild_word_is_kept_for_the_classifier_when_it_is_said_to_someone(self):
        eased = CURSES.eased
        for lines in (["에잇 저 두목아"], ["저 두목이 에잇"], ["에잇", "저 두목아"], ["에잇 / 두목"]):
            self.assertEqual(eased(lines), lines)
        self.assertEqual(eased(["에잇 또 틀렸네"]), ["  또 틀렸네"])
        self.assertEqual(eased(["에잇", "색은 두 가지예요", "두목"]), [" ", "색은 두 가지예요", "두목"])  # 바로 다음 줄까지만 본다
        self.assertEqual(eased(["두목", "에잇 또 틀렸네"]), ["두목", "  또 틀렸네"])

    def test_calling_and_a_parent_word(self):
        self.caught("네 두목", "네두목이야", "너희 두목한테 가", "이게 다 네/두목이야")
        self.passed("두목", "네 두목님", "네 두목나무", "동네 두목", "네 두목/색은 두 가지예요", "네/색은 두 가지예요 두목")


class MarkedTest(unittest.TestCase):
    def test_spaces_endings_and_the_right_spelling(self):
        for text in ("케찰코아툴르스", "케찰 코아 툴르스", "케 찰 코 아 툴 르 스", "케찰코아툴르스는 날개가 커요", "이건 케찰코아툴르스예요", "진짜케찰코아툴르스다!",
                     "케찰코아틀루스", "케찰코아틀루스가 나왔어요", "오늘은 케찰 코아틀루스를 볼게요",
                     "나쁜말", "나쁜 말", "그런 나쁜말은 하지 마세요", "나쁜말이에요.", "나쁜 말 하지 마", "기분나쁜말만 하네ㅋㅋ", "“나쁜말”이라고 했어요"):
            with self.subTest(text):
                self.assertTrue(ends_here(MARK, [text]))

    def test_over_two_lines_only_when_spoken(self):
        for lines in (["오늘은 케찰코아", "툴르스를 볼게요"], ["케찰", "코아틀루스예요"], ["그런 나쁜", "말은 하지 마세요"], ["이건 나쁜", "말이에요"]):
            with self.subTest(lines):
                self.assertTrue(ends_here(MARK, lines))
                self.assertFalse(any(ends_here(MARK, [line]) for line in lines))  # 채팅은 한 줄씩 묻는다
        self.assertFalse(ends_here(MARK, ["이건 나쁜말이에요", "색은 두 가지예요"]))  # 앞줄의 지정어로 새 줄을 걸지 않는다

    def test_harmless(self):
        for text in ("나쁜 날", "나쁜 날이에요", "나쁜말투", "나쁜 말투가 아니에요", "나쁜 말씀", "나쁜 말씀은 아니에요", "나쁜 상품은 아니에요", "나쁜 냄새가 안 나요", "바쁜 말일에도 배송해요", "예쁜 말만 써 주셨어요",
                     "나쁘지 않은 말이에요", "나쁜 점을 말해 주세요", "나쁜 만두는 없어요", "티라노사우루스", "프테라노돈이에요", "브라키오사우루스 인형", "안킬로사우루스예요", "케찰은 새 이름이에요", "케찰코아틀은 신 이름이에요", "코아 티슈예요"):
            with self.subTest(text):
                self.assertFalse(ends_here(MARK, [text]))


@unittest.skipUnless((SPEECH / "cases.json").exists(), "낱말 파일과 예문은 분류기가 있는 PC에만 있다")
class RealWordsTest(unittest.TestCase):
    """진짜 낱말 파일로 보는 예문. 글은 저장소에 없는 cases.json에 갈래마다 있다. 틀리면 글 대신 번호만 적는다."""

    def test_each_kind(self):
        curses = load(SPEECH / WORDS)
        for kind, (want, items) in json.loads((SPEECH / "cases.json").read_text(encoding="utf-8")).items():
            with self.subTest(kind):
                self.assertEqual([n for n, lines in enumerate(items) if curses.find(lines) != want], [])

    def test_mild_words(self):
        curses = load(SPEECH / WORDS)
        for kind, items in json.loads((SPEECH / "mild.json").read_text(encoding="utf-8")).items():
            with self.subTest(kind):
                self.assertEqual([n for n, lines in enumerate(items) if (curses.eased(lines) == lines) != (kind == "사람에게")], [])


class SentencesTest(unittest.TestCase):
    def test_split(self):
        self.assertEqual(sentences("색은 두 가지예요 오늘만 싸요. 보실까요? 네"), ["색은 두 가지예요", "오늘만 싸요.", "보실까요? 네"])
        self.assertEqual(sentences("무게는 1.5킬로예요 가볍죠"), ["무게는 1.5킬로예요", "가볍죠"])
        for whole in ("다른 것보다 싼 건 없어요", "필요 없는 분은 두세요", "다 드려요", "안녕"):
            self.assertEqual(sentences(whole), [whole])

    def test_views(self):
        self.assertEqual(views("하나예요"), ["하나예요"])
        self.assertEqual(views("하나예요 둘이에요 셋이에요"),
                         ["하나예요 둘이에요 셋이에요", "하나예요", "둘이에요", "셋이에요", "하나예요 둘이에요", "둘이에요 셋이에요"])

    def test_asks_the_whole_sentence(self):
        self.assertEqual(asks(["이거 바르시면"]), [[], ["이거 바르시면"]])  # 아직 끝나지 않았다
        self.assertEqual(asks(["이거 바르시면", "기미가 옅어져요"]), [["이거 바르시면 기미가 옅어져요"], []])
        self.assertEqual(asks(["이건 두 개예요", "색이 예뻐요"]), [["색이 예뻐요"], []])  # 앞줄에서 끝난 문장은 다시 묻지 않는다
        self.assertEqual(asks(["색이 예뻐요 이거", "하루 한 번", "바르세요."]), [["이거 하루 한 번 바르세요."], []])
        self.assertEqual(asks(["이거 바르시면", "기미가 옅어져요 이쪽 색은", "두 가지"])[1], ["이쪽 색은 두 가지"])
        self.assertEqual(asks(["이거 바르시면", "기미가 옅어져요 이쪽 색은"]), [["이거 바르시면 기미가 옅어져요"], ["이쪽 색은"]])
        for text, ended in (("색이 예뻐요", 1), ("보실까요?!", 1), ("이거 하나", 0), ("끝났네.", 1), ("이게 더 필요", 0), ("오늘은 전부 다", 0), ("가볍죠ㅎㅎ", 1)):
            with self.subTest(text):
                self.assertEqual([bool(part) for part in asks([text])], [bool(ended), not ended])

    def test_chat_is_one_line_by_one(self):
        self.assertEqual(asks(["이거 바르시면", "기미가 옅어져요"], chat=True), [["기미가 옅어져요"], []])
        self.assertEqual(asks(["이거 바르시면"], chat=True), [["이거 바르시면"], []])  # 한 줄이 다라서 기다릴 것이 없다

    def test_initials_and_single_letters_are_not_asked(self):
        for text, left in (("ㅇㅈ", ""), ("ㅋㅋㅋ!!", ""), ("ㅠㅠ", ""), ("ㅁ1ㅈ", ""), ("좋아요 ㄱㅅ", "좋아요"), ("좋아요ㅋ", "좋아요"), ("맞아요ㅇㅈ 색은", "맞아요 색은"),
                           ("바ㄷㅗㄹ", "바ㄷㅗㄹ"), ("ㅂr돌", "ㅂr돌"), ("바도ㄹ", "바도ㄹ"), ("60정", "60정"),
                           ("ㅇㅈ요", ""), ("ㅊㅋ합니다!", ""), ("ㄱㅅ드려요 ㅎㅎ", ""), ("ㅇㅈ하는 색", "색"), ("ㅇㅋ바로 주문", "바로 주문"), ("가격ㅇㅈ", "가격"), ("ㅂ돌", "ㅂ돌")):
            with self.subTest(text):
                self.assertEqual(worded(text), left)
        self.assertEqual(asks(["ㅇㅈ"]), [[], []])
        self.assertEqual(asks(["개", "ㅇㅈ"]), [[], []])
        self.assertEqual(asks(["개"]), [[], []])
        self.assertEqual(asks(["색이 예쁜", "ㅋㅋ", "컵"]), [[], ["색이 예쁜 컵"]])

    def test_initials_are_left_to_the_list(self):
        for text in ("좋아요ㅂㄷ", "ㅂ/ㄷ", "ㅂㄷ ㅇㅈ"):
            with self.subTest(text):
                self.assertTrue(CURSES.find(text.split("/")))
        self.assertTrue(CURSES.find(["ㅂㄷ요"]))
        self.assertFalse(CURSES.find(["좋아요ㅇㅈ"]))


if __name__ == "__main__":
    unittest.main()
