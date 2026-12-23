"""여러 방송을 맡는다(LC-46): 설정, 연결 허가(LC-54), 방송 목록, 상품 조회, 헬스에 적을 상태."""

import datetime as dt
import logging
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Self

from pydantic import ValidationError
from redis import Redis

from .broadcast import Broadcast, Hello, Parts, Received
from .events import STREAM, Text
from .llm_stage import LLM_S, LlmParts, LlmStage, Scorer
from .model_client import Client, MockClient, OllamaClient
from .outbox import Outbox, connect
from .resources import load
from .transcribe import MockService, Service, env_credentials
from .usage import Usage, price

log = logging.getLogger(__name__)

KST = dt.timezone(dt.timedelta(hours=9))
DAILY_LIMIT_USD = 1.0
PRODUCT_POLL_S = 0.2
KEEP_SILENT = 100  # 침묵으로 끝난 방송을 기억하는 수
TICKET = "stt-ticket:"  # 뒤에 티켓을 붙인 것이 Redis 키다
MODES = ("RULE_LLM", "RULE_ONLY", "NOT_ANALYZING")  # 나쁜 것이 뒤


@dataclass
class Settings:
    mock: bool = False
    redis_host: str = "127.0.0.1"
    redis_port: int = 6379
    redis_password: str = field(default="", repr=False)
    redis_ssl: bool = False
    llm_url: str = ""  # 비어 있으면 LLM을 부르지 않고 규칙만 쓴다
    llm_max_calls: int = 1000
    aws_profile: str = ""
    usage_dir: Path = Path.home() / ".lc-private"

    @classmethod
    def from_env(cls) -> Self:
        """빈 값은 안 적은 것과 같다."""

        def get(name: str, default: object) -> str:
            return os.environ.get(name) or str(default)

        mode = get("ENGINE_MODE", "real")
        if mode not in ("real", "mock"):
            raise ValueError("ENGINE_MODE는 real 또는 mock이다")
        ssl = get("REDIS_SSL_ENABLED", "false").lower()
        if ssl not in ("true", "false"):
            raise ValueError("REDIS_SSL_ENABLED는 true 또는 false이다")
        return cls(
            mock=mode == "mock",
            redis_host=get("REDIS_HOST", cls.redis_host),
            redis_port=int(get("REDIS_PORT", cls.redis_port)),
            redis_password=get("REDIS_PASSWORD", ""),
            redis_ssl=ssl == "true",
            llm_url=get("LLM_URL", cls.llm_url),
            llm_max_calls=int(get("LLM_MAX_CALLS", cls.llm_max_calls)),
            aws_profile=get("AWS_PROFILE", ""),
            usage_dir=Path(get("USAGE_DIR", cls.usage_dir)),
        )


def mock_stt(broadcast_id: str) -> MockService:
    """방송 ID를 말하는 모의 자막. 여러 방송의 자막이 섞이면 보인다."""
    script = f"{broadcast_id} 방송의 모의 자막이에요. 이 크림은 아토피 치료에 좋아요. 촉촉해요."
    return MockService(final_s=5.0, words=script.split())


class Ticket(Received):
    """백엔드가 방송 진행자에게 발급하며 Redis에 넣는 값."""

    broadcastId: Text
    broadcastSessionId: Text


class Refused(Exception):
    """받을 수 없는 연결."""


class Hub:
    """LLM은 settings.llm_url이 있거나 llm을 주면 켜진다.

    분류기를 붙일 때는 classifier와 threshold를 주어 만들고 app.state.hub에 넣는다.
    """

    def __init__(
        self,
        settings: Settings,
        redis: Redis | None = None,
        stt: Callable[[str], Service | MockService] | None = None,
        llm: Client | None = None,
        classifier: Scorer | None = None,
        threshold: float = 0.0,
    ) -> None:
        criteria = load("criteria.json")["criteria"]
        self.settings = settings
        self.redis = redis or connect(
            settings.redis_host,
            settings.redis_port,
            settings.redis_password,
            settings.redis_ssl,
        )
        self.outbox = Outbox(self.redis, STREAM + (":mock" if settings.mock else ""))
        self.aws = Service(settings.aws_profile, env_credentials)  # 로그인 정보를 함께 쓴다
        self.stt = stt or (mock_stt if settings.mock else lambda _: self.aws)
        if not llm and settings.llm_url:
            llm = (
                MockClient(criteria)
                if settings.mock
                else OllamaClient(host=settings.llm_url, timeout=LLM_S)
            )
        later = None
        if llm:
            shared = LlmParts(criteria, llm, settings.llm_max_calls, classifier, threshold)
            later = partial(LlmStage, shared)
        self.usage = Usage(
            settings.usage_dir / ("aws-usage-mock.json" if settings.mock else "aws-usage.json"),
            price()["usd_per_second"],
            DAILY_LIMIT_USD,
            lambda: dt.datetime.now(KST).date().isoformat(),  # 컨테이너의 시계는 UTC다
        )
        self.parts = Parts(criteria, self.usage, self.outbox.put, later)
        self.lock, self.broadcasts = threading.Lock(), dict[str, Broadcast]()
        # 침묵으로 끝난 방송의 세션 → (방송 ID, capturedAt, 끝난 소리 위치). 다시 이을 때 쓴다
        self.silent: dict[str, tuple[str, str, float]] = {}
        self.closed, self.reading = threading.Event(), True
        threading.Thread(target=self._products, daemon=True).start()

    def admit(self, hello: Hello) -> Broadcast:
        """티켓을 쓰고 방송을 연다. 확인하지 못하면 거절한다. 티켓은 로그에 적지 않는다."""
        try:
            raw = self.redis.getdel(TICKET + hello.token)  # 읽으면서 지워 한 번만 쓰인다
        except Exception as e:
            raise Refused(f"Redis에서 티켓을 읽지 못했다({type(e).__name__})") from None
        if raw is None:
            raise Refused("티켓이 없거나, 만료됐거나, 이미 썼다")
        try:
            ticket = Ticket.model_validate_json(raw)
        except ValidationError:
            raise Refused("티켓 값의 형식이 다르다") from None
        if (ticket.broadcastId, ticket.broadcastSessionId) != (hello.broadcastId, hello.sessionId):
            raise Refused("다른 방송의 티켓이다")
        return self.open(hello)

    def open(self, hello: Hello) -> Broadcast:
        """같은 sessionId면 하던 방송을 이어 간다."""
        with self.lock:
            if self.closed.is_set():
                raise Refused("서버가 꺼지는 중이다")
            b = self.broadcasts.get(hello.sessionId)
            if b is None:
                *whose, end = self.silent.pop(hello.sessionId, (None, None, None))
                since = end if whose == [hello.broadcastId, hello.capturedAt] else None
                stt = self.stt(hello.broadcastId)
                b = Broadcast(hello, stt, self.parts, self._done, since)
                self.broadcasts[hello.sessionId] = b
            elif (b.id, b.captured_at) != (hello.broadcastId, hello.capturedAt):
                raise Refused("같은 sessionId인데 broadcastId나 capturedAt이 다르다")
            elif b.ended:  # 여기에 이으면 소리가 아무 데도 가지 않는다
                raise Refused("방송을 마무리하는 중이다")
            return b

    def _done(self, b: Broadcast) -> None:
        with self.lock:
            self.broadcasts.pop(b.session, None)
            if b.silent_end and b.next is not None:
                self.silent[b.session] = b.id, b.captured_at, b.stream.pos
                if len(self.silent) > KEEP_SILENT:
                    del self.silent[next(iter(self.silent))]

    def _all(self) -> list[Broadcast]:
        with self.lock:
            return list(self.broadcasts.values())

    def _products(self) -> None:
        while not self.closed.wait(PRODUCT_POLL_S):
            if not (now := self._all()):
                continue
            try:
                raws = self.redis.mget([f"broadcast:{b.id}:product-context" for b in now])
                for b, raw in zip(now, raws, strict=True):
                    b.see_product(raw)
                self.reading = True
            except Exception as e:  # 이 스레드가 끝나면 모든 방송의 상품이 멈춘다
                if self.reading:
                    log.warning("상품을 읽지 못해 마지막 값을 쓴다: %s", type(e).__name__)
                self.reading = False

    def health(self) -> dict[str, object]:
        modes = [b.mode() for b in self._all()]
        return {
            "mode": "mock" if self.settings.mock else "real",
            "analysis": max(modes, key=MODES.index, default="IDLE"),
            "broadcasts": {m: modes.count(m) for m in MODES},
            "llm": "ON" if self.parts.later else "OFF",
            "redis": "OK" if self.outbox.ok and self.reading else "UNAVAILABLE",
            "queued": len(self.outbox.q),
            "dropped": self.outbox.dropped,
        }

    def close(self) -> None:
        self.closed.set()
        now, end = self._all(), time.monotonic() + 3
        for b in now:
            b.stop()
        for b in now:
            b.thread.join(max(0.0, end - time.monotonic()))
        self.outbox.close()
