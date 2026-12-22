"""여러 방송을 맡는다(LC-46): 설정, 연결 허가, 방송 목록, 상품 조회, 헬스에 적을 상태."""

import datetime as dt
import hmac
import logging
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Self

from redis import Redis

from .broadcast import LLM_S, Broadcast, Hello, Parts, Scorer
from .events import STREAM
from .model_client import Client, MockClient, OllamaClient
from .outbox import Outbox, connect
from .resources import load
from .transcribe import MockService, Service, env_credentials
from .usage import Usage, price

log = logging.getLogger(__name__)

KST = dt.timezone(dt.timedelta(hours=9))
DAILY_LIMIT_USD = 1.0
PRODUCT_POLL_S = 0.2
MODES = ("RULE_LLM", "RULE_ONLY", "NOT_ANALYZING")  # 나쁜 것이 뒤


@dataclass
class Settings:
    token: str = ""
    mock: bool = False
    redis_host: str = "127.0.0.1"
    redis_port: int = 6379
    llm_url: str = "http://127.0.0.1:11434"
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
        return cls(
            token=get("ENGINE_TOKEN", ""),
            mock=mode == "mock",
            redis_host=get("REDIS_HOST", cls.redis_host),
            redis_port=int(get("REDIS_PORT", cls.redis_port)),
            llm_url=get("LLM_URL", cls.llm_url),
            llm_max_calls=int(get("LLM_MAX_CALLS", cls.llm_max_calls)),
            aws_profile=get("AWS_PROFILE", ""),
            usage_dir=Path(get("USAGE_DIR", cls.usage_dir)),
        )


def mock_stt(broadcast_id: str) -> MockService:
    """방송 ID를 말하는 모의 자막. 여러 방송의 자막이 섞이면 보인다."""
    script = f"{broadcast_id} 방송의 모의 자막이에요. 이 크림은 아토피 치료에 좋아요. 촉촉해요."
    return MockService(final_s=5.0, words=script.split())


class Refused(Exception):
    """받을 수 없는 연결."""


class Hub:
    """분류기를 붙일 때는 classifier와 threshold를 주어 만들고 app.state.hub에 넣는다."""

    def __init__(
        self,
        settings: Settings,
        redis: Redis | None = None,
        stt: Callable[[str], Service | MockService] | None = None,
        llm: Client | None = None,
        classifier: Scorer | None = None,
        threshold: float = 0.0,
    ) -> None:
        criteria = load("criteria.json")
        self.settings = settings
        self.redis = redis or connect(settings.redis_host, settings.redis_port)
        self.outbox = Outbox(self.redis, STREAM + (":mock" if settings.mock else ""))
        self.aws = Service(settings.aws_profile, env_credentials)  # 로그인 정보를 함께 쓴다
        self.stt = stt or (mock_stt if settings.mock else lambda _: self.aws)
        if not llm:
            llm = (
                MockClient(criteria["criteria"])
                if settings.mock
                else OllamaClient(host=settings.llm_url, timeout=LLM_S)
            )
        self.usage = Usage(
            settings.usage_dir / ("aws-usage-mock.json" if settings.mock else "aws-usage.json"),
            price()["usd_per_second"],
            DAILY_LIMIT_USD,
            lambda: dt.datetime.now(KST).date().isoformat(),  # 컨테이너의 시계는 UTC다
        )
        self.parts = Parts(
            criteria,
            llm,
            self.usage,
            self.outbox.put,
            settings.llm_max_calls,
            classifier,
            threshold,
        )
        self.lock, self.broadcasts = threading.Lock(), dict[str, Broadcast]()
        self.closed, self.reading = threading.Event(), True
        threading.Thread(target=self._products, daemon=True).start()

    def allowed(self, token: str) -> bool:
        want = self.settings.token
        return bool(want) and hmac.compare_digest(want.encode(), token.encode())

    def open(self, hello: Hello) -> Broadcast:
        """같은 sessionId면 하던 방송을 이어 간다."""
        with self.lock:
            b = self.broadcasts.get(hello.sessionId)
            if b is None:
                b = Broadcast(hello, self.stt(hello.broadcastId), self.parts, self._done)
                self.broadcasts[hello.sessionId] = b
            elif (b.id, b.captured_at) != (hello.broadcastId, hello.capturedAt):
                raise Refused("같은 sessionId인데 broadcastId나 capturedAt이 다르다")
            return b

    def _done(self, b: Broadcast) -> None:
        with self.lock:
            self.broadcasts.pop(b.session, None)

    def _all(self) -> list[Broadcast]:
        with self.lock:
            return list(self.broadcasts.values())

    def _products(self) -> None:
        while not self.closed.wait(PRODUCT_POLL_S):
            if not (now := self._all()):
                continue
            try:
                raws = self.redis.mget([f"analysis:broadcast:{b.id}:product" for b in now])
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
