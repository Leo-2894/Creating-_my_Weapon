"""이벤트를 Redis Streams로 보낸다(LC-46). 모든 방송이 하나를 함께 쓴다.

못 보낸 이벤트는 순서대로 다시 보내고 eventId와 payload는 바뀌지 않는다. timestamp는 보내는 때다.
형식이 틀려 늘 실패할 이벤트는 버린다. 버린 수는 dropped에 더하고 까닭은 로그에 적는다.
버린 구간은 방송마다 하나로 묶어, 모아 둔 이벤트를 다 보낸 뒤에 알린다(LC-64).
Redis가 받았는데 답만 못 받은 때는 같은 eventId로 두 번 들어갈 수 있다. 백엔드가 거른다.
"""

import collections
import logging
import threading
import time

from redis import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry

from .events import MAXLEN, Event, dropped_event, entry, why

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
        # 아래 셋은 wake를 잡고 바꾼다
        self.sending = False  # 맨 앞의 이벤트를 Redis에 보내는 중이다
        self.lost: dict[tuple[str, str], Event] = {}  # (방송, 세션) → 아직 보내 보지 않은 알림
        self.notice: Event | None = None  # 보내기 시작한 알림. 나갈 때까지 바꾸지 않는다
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def put(self, event: Event) -> None:
        """쌓기만 하고 바로 돌아온다. Redis가 멈춰도 음성 처리는 멈추지 않는다."""
        with self.wake:
            self.q.append(event)
            if len(self.q) > HOLD:
                old = self.q.popleft()
                if self.sending:  # 나갈지 버려질지는 보내 봐야 안다. _run이 센다
                    self.sending = False
                else:
                    self._drop(old)
            self.wake.notify()

    def _drop(self, e: Event) -> None:
        """버린 것으로 세고 그 구간을 알림에 합친다. wake를 잡고 부른다."""
        self.dropped += 1
        try:
            made = dropped_event(e.broadcast, e.session, e.start, e.end)
            if old := self.lost.get((e.broadcast, e.session)):
                span = min(old.start, made.start), max(old.end, made.end)
                made = dropped_event(e.broadcast, e.session, *span)
        except Exception as error:
            log.error("버린 구간을 알릴 수 없다: %s", why(error))
        else:
            self.lost[e.broadcast, e.session] = made

    def close(self, wait: float = 2.0) -> None:
        """남은 이벤트를 wait초까지만 보낸다."""
        with self.wake:
            self.closing = True
            self.wake.notify()
        self.thread.join(wait)
        with self.wake:
            left = len(self.q) + len(self.lost) + bool(self.notice)
        if left:
            log.warning("보내지 못하고 끝난 이벤트 %d개", left)

    def _run(self) -> None:
        told = 0  # 로그에 적은 버린 수
        while True:
            with self.wake:
                while not (self.q or self.lost or self.notice or self.closing):
                    self.wake.wait()
                if not (self.q or self.lost or self.notice):
                    return
                # 알림은 모아 둔 것을 다 보낸 뒤에 보낸다: 그사이 버린 것도 한 번에 묶인다.
                # 서버가 꺼질 때는 시간이 모자랄 수 있어 먼저 보낸다
                hurry = self.closing and self.ok and (self.lost or self.notice)
                if about := not self.q or bool(hurry):  # 알림을 보낼 차례다
                    self.notice = self.notice or self.lost.pop(next(iter(self.lost)))
                item = self.notice if about else self.q[0]
            try:
                fields = entry(item)
            except Exception as e:  # 다시 해도 늘 실패한다. 남겨 두면 모든 방송의 결과가 막힌다
                with self.wake:
                    if about:
                        self.notice = None
                    elif self.q and self.q[0] is item:  # 넘쳐서 버려졌으면 이미 셌다
                        self._drop(self.q.popleft())
                        told += 1
                log.error(
                    "보낼 수 없는 이벤트를 버렸다: %r %s %s %s",
                    item.broadcast,
                    item.type,
                    item.id,
                    why(e),
                )
                continue
            with self.wake:
                if not about:
                    if not self.q or self.q[0] is not item:
                        continue  # 그사이 넘쳐서 버려졌고 이미 셌다. 보내면 두 번 센 것이 된다
                    self.sending = True
            try:
                self.redis.xadd(self.stream, fields, maxlen=MAXLEN, approximate=True)
            except Exception as e:  # 어떤 오류든 이 스레드가 끝나면 모든 방송의 결과가 사라진다
                if self.ok:
                    log.warning("Redis에 보내지 못해 모아 둔다: %s", type(e).__name__)
                self.ok = False
                with self.wake:
                    if not about and not self.sending:  # 보내는 동안 넘쳐서 밀려났고, 못 나갔다
                        self._drop(item)
                    self.sending = False
                time.sleep(RETRY_S)
            else:
                if not self.ok:
                    log.info("Redis에 다시 보낸다. 모아 둔 이벤트 %d개", len(self.q))
                self.ok = True
                with self.wake:
                    if about:
                        self.notice = None
                    elif self.sending:  # 아니면 보내는 동안 넘쳐서 이미 밀려났다
                        self.q.popleft()
                    self.sending = False
            if (dropped := self.dropped) > told:
                log.warning(
                    "모아 둔 이벤트가 %d개를 넘어 오래된 것부터 버렸다: %d개(모두 %d개)",
                    HOLD,
                    dropped - told,
                    dropped,
                )
                told = dropped
