"""분류기 연결(LC-58). 분류기는 이 PC에서 따로 도는 프로그램이고, 글을 보내면 주장 유형마다 점수(0~1)를 준다.

주고받는 것: GET /info → {"name", "mock", "claims": {유형: {"low", "high"}}}, POST /score {"text"} → {"scores": {유형: 점수}}.
주소는 127.0.0.1로 고정한다. http.client는 프록시 설정을 읽지 않고, 다른 곳으로 가라는 응답(3xx)을 따라가지 않는다. 그래서 문장이 PC 밖으로 나가지 않는다.
실패한 이유에는 보낸 문장도 받은 글도 넣지 않는다.
"""
import http.client
import json
import re
import socket
import threading
import time
from dataclasses import dataclass

from . import packs

HOST = "127.0.0.1"
WAIT_S = 0.5  # 연결부터 답을 다 읽을 때까지
MAX_ANSWER = 64 * 1024
MOCK_NOTE = "모의, 이 수치로 성능을 말할 수 없음"
LATE = f"{WAIT_S:g}초 안에 답하지 않음"


class Failed(Exception):
    """분류기를 쓸 수 없다. 글은 화면과 파일에 그대로 보인다."""


def port_of(address):
    """'127.0.0.1:포트'만 받는다. localhost도 받지 않는다: 이름은 다른 곳을 가리키게 바꿀 수 있다."""
    m = re.fullmatch(r"127\.0\.0\.1:([1-9][0-9]{0,4})", address)
    if not m or int(m[1]) > 65535:
        raise ValueError("분류기 주소는 이 PC 안의 127.0.0.1:포트 로만 적을 수 있습니다(예: 127.0.0.1:8766)")
    return int(m[1])


def _cut(sock):
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass  # 이미 닫혔다


def _ask(port, path, body=None):
    start = time.monotonic()
    conn, timer = http.client.HTTPConnection(HOST, port, timeout=WAIT_S), None
    late = lambda: time.monotonic() - start >= WAIT_S
    try:
        conn.connect()
        # 소켓의 제한 시간은 한 번 읽을 때마다 새로 센다. 조금씩 나눠 답해도 0.5초에 끊는다
        timer = threading.Timer(max(0, WAIT_S - (time.monotonic() - start)), _cut, (conn.sock,))
        timer.daemon = True
        timer.start()
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode()
        conn.request("GET" if data is None else "POST", path, data, {"Content-Type": "application/json", "Connection": "close"})
        with conn.getresponse() as r:
            status, raw = r.status, r.read(MAX_ANSWER + 1)
    except (OSError, http.client.HTTPException) as e:
        raise Failed(LATE if timer and (late() or isinstance(e, TimeoutError)) else "연결하지 못함(켜져 있는지 확인)") from None  # timer가 없으면 연결 전이다
    finally:
        if timer:
            timer.cancel()
        conn.close()
    if late():
        raise Failed(LATE)
    if status != 200:
        raise Failed(f"HTTP {status}")
    try:
        got = json.loads(raw) if len(raw) <= MAX_ANSWER else None
    except (ValueError, RecursionError):
        got = None
    if not isinstance(got, dict):
        raise Failed("답 형식이 맞지 않음")
    return got


def _ratio(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 1


@dataclass(frozen=True)
class Classifier:
    port: int
    name: str
    mock: bool
    low: dict  # 유형 → 이 점수 이상이면 걸린 것으로 센다
    high: dict

    @property
    def label(self):
        return f"{self.name} ({MOCK_NOTE})" if self.mock else self.name

    def score(self, text):
        """주장 유형 → 점수. 답이 약속과 다르면 Failed."""
        got = _ask(self.port, "/score", {"text": text}).get("scores")
        if not isinstance(got, dict) or set(got) != set(packs.CLAIMS) or not all(map(_ratio, got.values())):
            raise Failed("답 형식이 맞지 않음")
        return {c: got[c] for c in packs.CLAIMS}

    def flagged(self, scores):
        """걸린 유형. 점수가 높은 것부터."""
        return sorted((c for c, v in scores.items() if v >= self.low[c]), key=lambda c: -scores[c])


def connect(port):
    """연결을 확인하고 이름과 기준 점수를 받는다. 여기서 맞지 않으면 문장을 보내지 않는다."""
    got = _ask(port, "/info")
    name, mock, claims = got.get("name"), got.get("mock"), got.get("claims")
    if not isinstance(name, str) or not name.strip() or not isinstance(mock, bool) or not isinstance(claims, dict):
        raise Failed("분류기 정보의 형식이 맞지 않음")
    if set(claims) != set(packs.CLAIMS):
        missing = [c for c in packs.CLAIMS if c not in claims]
        raise Failed(f"주장 유형이 정해진 {len(packs.CLAIMS)}가지와 다름" + (f"(없는 유형: {', '.join(missing)})" if missing else "(모르는 유형이 있음)"))
    for v in claims.values():
        if not isinstance(v, dict) or not _ratio(v.get("low")) or not _ratio(v.get("high")) or v["low"] > v["high"]:
            raise Failed("기준 점수가 맞지 않음(0~1, 낮은 기준이 높은 기준보다 클 수 없음)")
    clean = " ".join(name.encode("utf-8", "replace").decode().split())[:60]
    return Classifier(port, clean, mock, {c: claims[c]["low"] for c in packs.CLAIMS}, {c: claims[c]["high"] for c in packs.CLAIMS})
