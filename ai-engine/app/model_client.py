"""모델 호출부. 판정기는 Client만 알면 되므로 다른 모델로 바꿀 때 이 파일에 클라이언트를 더한다."""

import http.client
import json
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Protocol

OK, TIMEOUT, UNREACHABLE, ERROR = "성공", "시간 초과", "모델 미접근", "오류"


@dataclass
class CallResult:
    status: str
    text: str = ""
    rtt_ms: float | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    detail: str = ""


class Client(Protocol):
    def complete(self, prompt: str, utterance: dict[str, Any]) -> CallResult: ...


class OllamaClient:
    """로컬 Ollama 서버를 거쳐 Ollama Cloud 모델을 부른다.

    발언 텍스트가 외부(ollama.com)로 전송되고 과금 대상일 수 있다.
    """

    label = "실제"
    # localhost로 두면 Windows가 IPv6(::1)를 먼저 시도해 접속마다 약 2초가 더 걸린다

    def __init__(
        self,
        model: str = "gpt-oss:120b-cloud",
        host: str = "http://127.0.0.1:11434",
        timeout: float = 60.0,
        think: str | None = "low",
        options: dict[str, Any] | None = None,
    ) -> None:
        self.model, self.host, self.timeout, self.think = model, host.rstrip("/"), timeout, think
        self.options = options

    def complete(self, prompt: str, utterance: dict[str, Any]) -> CallResult:
        # 추론을 못 하는 모델은 이 항목을 받으면 오류(HTTP 400)를 낸다
        opts = {} if self.think is None else {"think": self.think}
        if self.options:
            opts["options"] = self.options
        body = json.dumps(
            {
                "model": self.model,
                "messages": [{"role": "user", "content": prompt}],
                "stream": False,
                "format": "json",
                **opts,  # 기본 low: 지연 측정 목적으로 추론 수준을 낮게 고정
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            self.host + "/api/chat", data=body, headers={"Content-Type": "application/json"}
        )
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as e:
            rtt = (time.perf_counter() - t0) * 1000
            e.close()
            status = UNREACHABLE if e.code in (401, 403, 404) else ERROR
            return CallResult(status, rtt_ms=rtt, detail=f"HTTP {e.code}")
        except (TimeoutError, socket.timeout):
            return CallResult(
                TIMEOUT, rtt_ms=(time.perf_counter() - t0) * 1000, detail=f"{self.timeout}s 초과"
            )
        except urllib.error.URLError as e:
            rtt = (time.perf_counter() - t0) * 1000
            if isinstance(e.reason, (TimeoutError, socket.timeout)):
                return CallResult(TIMEOUT, rtt_ms=rtt, detail=f"{self.timeout}s 초과")
            return CallResult(UNREACHABLE, rtt_ms=rtt, detail=type(e.reason).__name__)
        except (OSError, http.client.HTTPException) as e:
            # 응답을 기다리거나 읽는 중에 끊기면 urllib이 URLError로 감싸지 않는다
            rtt = (time.perf_counter() - t0) * 1000
            return CallResult(UNREACHABLE, rtt_ms=rtt, detail=type(e).__name__)
        rtt = (time.perf_counter() - t0) * 1000
        try:
            data = json.loads(raw)
            text = data["message"]["content"]
        except (ValueError, KeyError, TypeError):
            return CallResult(ERROR, rtt_ms=rtt, detail="응답 형식 오류")
        return CallResult(OK, text, rtt, data.get("prompt_eval_count"), data.get("eval_count"))


class MockClient:
    """모의 응답. 기준 목록의 mock_keywords 단순 포함 여부로 판정한다(외부 호출 없음).

    부정·인용 문장도 걸리는 것이 의도된 한계다.
    """

    label = "모의"

    def __init__(self, criteria: list[dict[str, Any]]) -> None:
        self.criteria = criteria

    def complete(self, prompt: str, utterance: dict[str, Any]) -> CallResult:
        t0 = time.perf_counter()
        hits = [
            c["id"]
            for c in self.criteria
            if any(k in utterance["text"] for k in c.get("mock_keywords", []))
        ]
        text = json.dumps(
            {
                "utterance_id": utterance["id"],
                "violation_candidate": bool(hits),
                "criterion_ids": hits,
                "explanation": ("[모의] 키워드 일치: " + ", ".join(hits))
                if hits
                else "[모의] 일치 키워드 없음",
            },
            ensure_ascii=False,
        )
        return CallResult(OK, text, (time.perf_counter() - t0) * 1000)
