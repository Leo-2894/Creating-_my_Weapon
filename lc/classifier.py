"""규칙 검사와 AI 판정 사이의 분류기 자리(LC-31). 재생마다 고른 상품군의 기준 목록으로 새로 만든다. score(text) -> 의심 점수 0~1만 있으면 다른 분류기로 바꿀 수 있다."""


class MockClassifier:
    """모의: 기준 목록의 규칙 단어가 있으면 0.9, 없으면 0.1. 학습한 분류기가 아니므로 이 점수로 정확도를 말할 수 없다."""

    label = "모의"

    def __init__(self, criteria):
        self.words = ["".join(w.split()) for c in criteria for w in c.get("rule_words", [])]

    def score(self, text):
        flat = "".join(text.split())
        return 0.9 if any(w in flat for w in self.words) else 0.1
