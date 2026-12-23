"""이벤트를 Redis Streams로 보낸다(LC-46). 모든 방송이 하나를 함께 쓴다.

못 보낸 이벤트는 순서대로 다시 보내고 eventId와 payload는 바뀌지 않는다. timestamp는 보내는 때다.
Redis가 받았는데 답만 못 받은 때는 같은 eventId로 두 번 들어갈 수 있다. 백엔드가 거른다.
"""

import collections
import logging
import threading
import time

from redis import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry

from .events import MAXLEN, Event, entry

log = logging.getLogger(__name__)

HOLD = 1000  # Redis가 멈춘 동안 모아 두는 이벤트 수
RETRY_S = 1.0
TIMEOUT_S = 2.0


def connect(host: str, port: int, password: str = "", ssl: bool = False) -> Redis:
    """다시 시도하는 것은 Outbox가 맡으므로 redis 패키지의 재시도는 끈다.

    받은 값은 bytes 그대로 둔다: 글자로 바꾸게 하면 틀린 값 하나가 함께 읽은 값까지 못 쓰게 한다.
    """
    return Redis(
        host=host,
        port=port,
        password=password or None,
        ssl=ssl,  # 켜면 서버 인증서도 확인한다
        socket_timeout=TIMEOUT_S,
        socket_connect_timeout=TIMEOUT_S,
        retry=Retry(NoBackoff(), 0),
    )


class Outbox:
    def __init__(self, redis: Redis, stream: str) -> None:
        self.redis, self.stream = redis, stream
        self.q: collections.deque[Event] = collections.deque()
        self.wake, self.closing = threading.Condition(), False
        self.ok, self.dropped = True, 0
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def put(self, event: Event) -> None:
        """쌓기만 하고 바로 돌아온다. Redis가 멈춰도 음성 처리는 멈추지 않는다."""
        with self.wake:
            self.q.append(event)
            if len(self.q) > HOLD:
                self.q.popleft()
                self.dropped += 1
            self.wake.notify()

    def close(self, wait: float = 2.0) -> None:
        """남은 이벤트를 wait초까지만 보낸다."""
        with self.wake:
            self.closing = True
            self.wake.notify()
        self.thread.join(wait)
        if self.q:
            log.warning("보내지 못하고 끝난 이벤트 %d개", len(self.q))

    def _run(self) -> None:
        told = 0  # 로그에 적은 버린 수
        while True:
            with self.wake:
                while not self.q and not self.closing:
                    self.wake.wait()
                if not self.q:
                    return
                item = self.q[0]
            try:
                self.redis.xadd(self.stream, entry(item), maxlen=MAXLEN, approximate=True)
            except Exception as e:  # 어떤 오류든 이 스레드가 끝나면 모든 방송의 결과가 사라진다
                if self.ok:
                    log.warning("Redis에 보내지 못해 모아 둔다: %s", type(e).__name__)
                self.ok = False
                time.sleep(RETRY_S)
            else:
                if not self.ok:
                    log.info("Redis에 다시 보낸다. 모아 둔 이벤트 %d개", len(self.q))
                self.ok = True
                with self.wake:  # 보내는 동안 넘쳐서 이미 버려졌을 수 있다
                    if self.q and self.q[0] is item:
                        self.q.popleft()
            if self.dropped > told:
                log.warning(
                    "모아 둔 이벤트가 %d개를 넘어 오래된 것부터 버렸다: %d개(모두 %d개)",
                    HOLD,
                    self.dropped - told,
                    self.dropped,
                )
                told = self.dropped
