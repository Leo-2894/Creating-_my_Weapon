"""ㄴ의 지시문(LC-51): 지금 문장과 바로 앞 30초의 말을 함께 보낸다. 앞말이 없으면 ㄱ(지금의 지시문)과 글자까지 같다."""
from app import judge

BEFORE_S = 30.0
ROLE = (
    "판정 대상은 '발언'뿐이다. '앞말'은 발언 바로 전에 한 말이고, 발언의 뜻을 알기 위한 참고다. 이 순서로 판단하라.\n"
    "1. 앞말이 발언을 거짓 후기나 잘못된 광고처럼 남의 틀린 말로 소개했으면, 발언은 그것을 옮긴 인용이다. "
    "발언의 글이 위반이어도 후보가 아니다.\n"
    "2. 앞말로 보아 발언이 이 제품이 아닌 다른 것에 대한 말이면 후보가 아니다.\n"
    "3. 그 밖에는 발언이 가리키거나 생략한 것을 앞말에서 찾아 채운다. 채운 뜻이 위반이면 발언만으로는 드러나지 않아도 후보다.\n"
    "4. 위반이 앞말에만 있고 발언은 다른 이야기면 후보가 아니다.\n"
)


def earlier(lines, start):
    """start에 시작한 문장보다 먼저, 30초 안에 시작한 줄의 글."""
    return " ".join(x.text for x in lines if start - BEFORE_S <= x.start < start)


def build_prompt(utterance, criteria, before=""):
    prompt = judge.build_prompt(utterance, criteria)
    if not before:
        return prompt
    head, tail = prompt.split("발언 ID: ", 1)
    return f"{head}{ROLE}앞말: {before}\n발언 ID: {tail}"
