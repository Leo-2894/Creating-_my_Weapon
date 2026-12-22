"""문맥 파악(LC-09): 최근 자막 창으로 방송 상태 JSON을 받고 검증한다. 모델 호출부는 lc.model_client를 그대로 쓴다."""
import json
import time

from app.model_client import OK, CallResult

VALID, INVALID, CALL_FAILED, NOT_CALLED = "유효", "무효", "호출 실패", "미호출"
FIELDS = {"current_product": (str, type(None)), "summary": str, "price": (str, type(None)),
          "volume": (str, type(None)), "bundle": (str, type(None))}


def build_prompt(window_text):
    return (
        "너는 라이브커머스 방송 진행을 따라가는 보조자다. 아래는 최근 방송 음성을 자동 인식한 자막이다(오인식이 있을 수 있다). "
        "지금 방송 상태를 JSON 객체 하나로만 답하라: "
        '{"current_product": "<지금 소개 중인 상품명 또는 null>", "summary": "<진행 요약 한두 문장>", '
        '"price": "<최근 언급된 가격 또는 null>", "volume": "<최근 언급된 용량 또는 null>", '
        '"bundle": "<최근 언급된 구성 또는 null>"}. 자막에 없는 내용은 지어내지 말고 null로 둔다.\n'
        f"자막:\n{window_text}"
    )


def validate(text):
    """(상태 dict, None) 또는 (None, 무효 사유)."""
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return None, "깨진 JSON"
    if not isinstance(data, dict):
        return None, "JSON 객체 아님"
    for key, typ in FIELDS.items():
        if key not in data or not isinstance(data[key], typ):
            return None, f"필수 필드 누락·형식 오류: {key}"
    return data, None


class MockContextClient:
    """모의 응답(외부 호출 없음). OllamaClient와 같은 complete(prompt, item) 모양."""

    label = "모의"

    def complete(self, prompt, item):
        t0 = time.perf_counter()
        text = json.dumps({"current_product": "[모의] 상품", "summary": f"[모의] 최근 자막 {item['chars']}자",
                           "price": None, "volume": None, "bundle": None}, ensure_ascii=False)
        return CallResult(OK, text, (time.perf_counter() - t0) * 1000)


def infer(client, window_text, item):
    """반환: (CallResult, 판정, 상태 dict 또는 None, 사유). 재시도 없음."""
    call = client.complete(build_prompt(window_text), item)
    if call.status != OK:
        return call, CALL_FAILED, None, call.detail
    data, reason = validate(call.text)
    return call, (VALID if data else INVALID), data, reason
