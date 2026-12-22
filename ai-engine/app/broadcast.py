"""방송 하나의 처리(LC-46): 음성 → Transcribe → 완성된 줄 → 규칙 → 이벤트.

LLM에는 줄을 문장 단위로 묶어 보낸다(LC-43): 줄 → 묶음(units.py) → 분류기 자리 → LLM → 이벤트.

방송마다 스레드, 자막, 앞줄, 상품, 한도를 따로 둔다. 로그에는 ID, 시간, 상태만 적는다.
"""

import datetime as dt
import logging
import math
import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from pydantic import ValidationError

from .events import (
    Classifier,
    Components,
    EngineStatus,
    Gap,
    Judgment,
    Model,
    Text,
    Time,
    judgment_id,
    mode,
    rule_version,
    status_id,
    utc,
    utterance_id,
    violations,
)
from .judge import INVALID, joined_hits, judge, rule_hits
from .model_client import OK, TIMEOUT, Client
from .transcribe import NETWORK, STALLED, Engine, MockService, Service
from .units import Units
from .usage import Usage

log = logging.getLogger(__name__)

LLM_S = 5.0  # 묶음을 닫은 때부터 분류기와 LLM의 답을 기다리는 시간
LLM_PARALLEL = 3  # 방송 하나가 동시에 부르는 수(LC-20과 같다)
LLM_FAILS = 3  # 연속으로 이만큼 실패하면 RULE_ONLY
QUIET_S = 3.0  # 이만큼 음성이 오지 않으면 Transcribe를 닫고 NOT_ANALYZING으로 알린다
KEEP_S = 300.0  # 이만큼 음성이 오지 않으면 방송이 끝난 것으로 본다
# Transcribe가 멈춘 뒤 다시 해 보기까지. 로그인, 권한, 한도는 금방 풀리지 않는다
RETRY_S, RETRY_LONG_S = 1.0, 30.0
STOP_S = 2.0  # 서버가 꺼질 때 마지막 묶음의 답을 기다리는 시간. Hub.close는 3초를 기다린다
SLOW, FAILED, LIMITED = "시간 초과", "오류", "한도"  # events.UNJUDGED_REASONS


class Hello(Model):
    """음성 연결의 첫 메시지."""

    broadcastId: Text
    sessionId: Text
    capturedAt: Time
    token: str


class Product(Model):
    """백엔드가 Redis 키에 넣는 소개 중인 상품."""

    productId: Text | None
    changedAt: Time


class Scorer(Protocol):
    """분류기 자리. 의심 점수 0~1을 돌려준다. 지금은 붙인 것이 없다."""

    def score(self, text: str) -> float: ...


@dataclass
class Parts:
    """모든 방송이 함께 쓰는 것."""

    criteria: dict[str, Any]
    llm: Client
    usage: Usage
    send: Callable[[Judgment | EngineStatus], None]
    llm_max_calls: int = 1000
    classifier: Scorer | None = None
    threshold: float = 0.0  # 분류기를 붙일 때 함께 정한다. 점수가 이보다 낮으면 LLM에 묻지 않는다


@dataclass
class Line:
    """완성된 줄 하나, 또는 LLM에 함께 보낼 줄의 묶음."""

    ids: list[int]
    start: float
    end: float
    text: str
    product: str | None
    rules: list[tuple[str, str]]
    due: float = 0.0  # 이때까지 답이 없으면 시간 초과. 묶음에만 쓴다

    @property
    def id(self) -> int:
        return self.ids[0]


def joined(lines: list[Line]) -> Line:
    return Line(
        [i for x in lines for i in x.ids],
        lines[0].start,
        max(x.end for x in lines),
        " ".join(x.text for x in lines),
        lines[0].product,
        [r for x in lines for r in x.rules],
        time.monotonic() + LLM_S,
    )


@dataclass
class Answer:
    stage: str
    verdict: str
    reason: str
    classifier: Classifier
    criteria: list[str]


class Stream(Engine):
    def skip_to(self, pos: float) -> None:
        """소리가 빠졌다. 새 연결로 이어야 그 뒤 자막의 시각이 밀리지 않는다."""
        self.pause()
        self._gap(self.pos, pos)
        self.pos = pos


class Broadcast:
    def __init__(
        self,
        hello: Hello,
        stt: Service | MockService,
        parts: Parts,
        on_done: Callable[["Broadcast"], None] = lambda b: None,
    ) -> None:
        self.id, self.session = hello.broadcastId, hello.sessionId
        self.captured_at, self.parts, self.on_done = hello.capturedAt, parts, on_done
        self.first = dt.datetime.fromisoformat(hello.capturedAt)
        self.rule_version = rule_version(parts.criteria)
        self.stream = Stream(stt, parts.usage)
        self.inbox: queue.SimpleQueue[tuple[int, bytes] | None] = queue.SimpleQueue()
        self.stopped = False
        # 음성
        self.next: int | None = None  # 다음 순번
        self.heard, self.flowing, self.retry_at = time.monotonic(), True, 0.0
        # 자막
        self.last: int | None = None
        self.prev: dict[str, Any] | None = None
        self.units: Units[Line] = Units(lambda a, b: a.product == b.product)
        self.products: list[tuple[str, str | None]] = []
        self.product_raw: bytes | None = None
        # 상태. 여러 스레드가 바꾸므로 lock 안에서만 만진다
        self.lock = threading.RLock()
        self.idle = threading.Condition(self.lock)
        self.pending, self.calls, self.fails, self.limited = 0, 0, 0, False
        self.llm, self.classifier = "OK", "OK" if parts.classifier else "NOT_CONNECTED"
        self.open_gap: float | None = None  # 아직 끊겨 있는 구간의 시작
        self.told: dict[float, float] = {}  # 알린 빠진 구간의 시작 → 끝
        self.slots = threading.BoundedSemaphore(LLM_PARALLEL)
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    # 밖에서 부르는 것 ----------------------------------------------------------------------
    def feed(self, seq: int, pcm: bytes) -> None:
        self.inbox.put((seq, pcm))

    def end(self) -> None:
        self.inbox.put(None)

    def stop(self) -> None:
        """서버가 꺼진다. 방송이 끝난 것이 아니므로 ENDED를 보내지 않는다."""
        self.stopped = True
        self.inbox.put(None)

    def mode(self) -> str:
        return mode("OK" if self.open_gap is None else "UNAVAILABLE", self.llm)

    def see_product(self, raw: bytes | None) -> None:
        """Redis 키의 지금 값. 바뀐 때를 남겨 두고 발언한 시각의 상품을 찾는다."""
        if raw == self.product_raw:
            return
        self.product_raw = raw
        if raw is None:
            self.products.append((utc(dt.datetime.now(dt.UTC)), None))
            return
        try:
            p = Product.model_validate_json(raw)
        except ValidationError:
            log.warning("상품 키의 형식이 맞지 않는다: %r", self.id)
            return
        self.products.append((p.changedAt, p.productId))

    # 음성 ---------------------------------------------------------------------------------
    def _run(self) -> None:
        try:
            self._status("STARTED")
            while not self._step():
                pass
            if self.stopped:
                self.stream.pause()
                self._to_llm(self.units.close())
                with self.idle:
                    self.idle.wait_for(lambda: not self.pending, STOP_S)
            else:
                self._finish()
                with self.idle:
                    self.idle.wait_for(lambda: not self.pending, LLM_S + 1)
                self._status("ENDED")
        except Exception as e:
            log.error("방송을 마무리하다가 난 오류: %r %s", self.session, type(e).__name__)
        finally:
            self.parts.usage.flush()
            self.on_done(self)

    def _finish(self) -> None:
        """남은 자막을 낸다. 실패해도 ENDED는 나가야 한다."""
        try:
            self.stream.finish()
            self._lines()
            self._report()
        except Exception as e:
            log.error("남은 자막을 내다가 난 오류: %r %s", self.session, type(e).__name__)
        finally:
            self._to_llm(self.units.close())

    def _step(self) -> bool:
        """0.1초마다 한 번. 끝났으면 True."""
        try:
            item, quiet = self.inbox.get(timeout=0.1), 0.0
        except queue.Empty:
            item, quiet = (), time.monotonic() - self.heard
        if item is None or quiet > KEEP_S:
            return True
        try:
            if item:
                self._piece(*item)
            elif quiet > QUIET_S and self.flowing:
                self.flowing = False
                self.stream.pause()
            self._listen()
            self._lines()
            self._report()
        except Exception as e:
            # 오류 글에는 자막이 들어 있을 수 있어 종류만 적는다. 다음 음성은 계속 처리한다
            log.error("음성을 처리하다가 난 오류: %r %s", self.session, type(e).__name__)
        return False

    def _piece(self, seq: int, pcm: bytes) -> None:
        self.heard = time.monotonic()
        pos = seq / 10
        if self.next is not None and seq < self.next:
            return  # 겹친 소리
        if self.next is not None and seq > self.next:
            self.stream.skip_to(pos)
        self.next, self.flowing = seq + 1, True
        self.stream.pos = pos
        self.stream.append(pcm)

    def _listen(self) -> None:
        s = self.stream
        if s.q:
            if s.error and time.monotonic() >= self.retry_at:
                s.error = ""
            s.reconnects = 0  # 시연 페이지는 한 번만 다시 잇지만 서버는 끊길 때마다 잇는다
        was = s.error
        s.pump(s.pos)
        if s.error and not was:
            wait = RETRY_S if s.error in (NETWORK, STALLED) else RETRY_LONG_S
            self.retry_at = time.monotonic() + wait
            log.warning("Transcribe가 멈췄다: %r %s", self.session, s.error)
        if not self.flowing and not s.closing:
            s.lines.flush()

    # 자막과 판정 ---------------------------------------------------------------------------
    def _lines(self) -> None:
        """완성된 줄은 규칙을 바로 검사하고, 닫힌 묶음은 LLM으로 보낸다."""
        criteria, s, new = self.parts.criteria["criteria"], self.stream, []
        # 줄은 다른 스레드에서도 완성된다. 줄을 맨 뒤에 꺼내야 경계만 보이고 줄은 없는 때가 없다.
        # 빠진 구간의 끝도 경계다. 1ms는 이은 뒤 첫 줄이 계산 오차로 앞 구간에 들지 않게 한다
        cuts = [*s.lines.take_stops(), *(end - 1e-3 for _, end in list(s.gaps))]
        coming = min((a for a, _ in s.lines.pending_spans()), default=None)
        for start, end, said in s.lines.take():
            # 짝 없는 유니코드 조각은 이벤트로 보낼 수 없다: '?'로 바꿔 줄이 빠지지 않게 한다
            text = said.encode("utf-8", "replace").decode()
            self.last = utterance_id(start, self.last)
            now = {"start": start, "end": end, "text": text}
            # 닫힌 연결의 줄이 새 연결의 줄보다 늦게 올 수 있다: 순서가 뒤집힌 두 줄은 잇지 않는다
            prev = self.prev if self.prev and self.prev["start"] <= start else None
            hits = rule_hits(text, criteria) + joined_hits(prev, now, criteria)
            self.prev = now
            line = Line([self.last], start, end, text, self._product(start), hits)
            new.append(line)
            if hits:
                words = ", ".join(dict.fromkeys(w for _, w in hits))
                state = Classifier(status=self.classifier)
                rule = Answer("RULE", "VIOLATION_CANDIDATE", f"규칙 단어: {words}", state, [])
                self._send(line, rule)
        self._to_llm(self.units.step(new, cuts, s.pos, coming))
        # 음성이 멈췄거나 소개 중인 상품이 바뀌었으면 이어질 줄이 없다
        last = self.units.open[-1:]
        if last and (not self.flowing or last[0].product != self._product(s.pos)):
            self._to_llm(self.units.close())

    def _to_llm(self, units: list[list[Line]]) -> None:
        for unit in map(joined, units):
            with self.lock:
                self.pending += 1
            threading.Thread(target=self._judge, args=(unit,), daemon=True).start()

    def _product(self, start: float) -> str | None:
        at = self._at(start)
        before = [p for p in list(self.products) if p[0] <= at]
        return max(before, key=lambda p: p[0])[1] if before else None

    def _judge(self, line: Line) -> None:
        """LLM_S 안에 답이 없으면 기다리지 않고 알린다. 늦은 답은 버린다."""
        box: queue.SimpleQueue[Answer] = queue.SimpleQueue()
        threading.Thread(target=lambda: box.put(self._answer(line)), daemon=True).start()
        try:
            answer = box.get(timeout=max(0.0, line.due - time.monotonic()))
        except queue.Empty:
            answer = self._unjudged(SLOW, Classifier(status=self.classifier))
        try:
            try:
                self._send(line, answer)
            except Exception as e:  # LLM이 쓴 글을 이벤트로 만들 수 없다
                log.warning("답을 못 보냈다: %r %d %s", self.session, line.id, type(e).__name__)
                answer = self._unjudged(FAILED, answer.classifier)
                self._send(line, answer)
            self._health(answer)
        except Exception as e:  # 오류 글에 자막이 들어 있을 수 있어 종류만 적는다
            log.error("결과를 못 보냈다: %r %d %s", self.session, line.id, type(e).__name__)
        finally:
            with self.idle:
                self.pending -= 1
                self.idle.notify_all()

    def _unjudged(self, reason: str, state: Classifier) -> Answer:
        return Answer("LLM", "UNJUDGED", reason, state, [])

    def _answer(self, line: Line) -> Answer:
        state = Classifier(status=self.classifier)
        try:
            if self.parts.classifier:
                state = self._score(self.parts.classifier, line.text)
                if state.score is not None and state.score < self.parts.threshold:
                    if not line.rules:
                        reason = "분류기 점수가 기준보다 낮다"
                        return Answer("CLASSIFIER", "CLEAR", reason, state, [])
            return self._ask(line, state)
        except Exception as e:
            log.warning("판정하다가 난 오류: %r %d %s", self.session, line.id, type(e).__name__)
            return self._unjudged(FAILED, state)

    def _score(self, classifier: Scorer, text: str) -> Classifier:
        """점수를 못 내면 UNAVAILABLE로 적고 LLM에 맡긴다."""
        try:
            score = float(classifier.score(text))
            if not (math.isfinite(score) and 0 <= score <= 1):
                raise ValueError("0~1이 아닌 점수")
            return Classifier(status="OK", score=score)
        except Exception as e:
            log.warning("분류기 실패, LLM으로 보낸다: %r %s", self.session, type(e).__name__)
            return Classifier(status="UNAVAILABLE")

    def _ask(self, line: Line, state: Classifier) -> Answer:
        if not self.slots.acquire(timeout=max(0.0, line.due - time.monotonic())):
            return self._unjudged(SLOW, state)
        try:
            with self.lock:
                if self.calls >= self.parts.llm_max_calls:
                    return self._unjudged(LIMITED, state)
                self.calls += 1
            said = {"id": str(line.id), "text": line.text}
            criteria = self.parts.criteria["criteria"]
            call, status, data, _ = judge(said, self.parts.llm, criteria)
        finally:
            self.slots.release()
        if data is None:
            # 무효 사유에는 모델이 쓴 글이 들어 있을 수 있어 적지 않는다
            why = INVALID if call.status == OK else call.status
            log.warning("LLM 실패: %r %d %s", self.session, line.id, why)
            return self._unjudged(SLOW if call.status == TIMEOUT else FAILED, state)
        found = data["criterion_ids"]
        verdict = "VIOLATION_CANDIDATE" if found else "CLEAR"
        return Answer("LLM", verdict, data["explanation"], state, found)

    def _send(self, line: Line, a: Answer) -> None:
        hits = line.rules if a.stage == "RULE" else [(c, None) for c in a.criteria]
        self.parts.send(
            Judgment(
                eventId=judgment_id(self.session, line.id, a.stage),
                broadcastId=self.id,
                sessionId=self.session,
                productId=line.product,
                utteranceId=line.id,
                lineIds=line.ids,
                spokenAt=self._at(line.start),
                spokenEndAt=self._at(line.end),
                transcript=line.text,
                stage=a.stage,
                verdict=a.verdict,
                violations=violations(self.parts.criteria, hits),
                reason=a.reason,
                ruleVersion=self.rule_version,
                classifier=a.classifier,
                judgedAt=utc(dt.datetime.now(dt.UTC)),
            )
        )

    # 상태 ---------------------------------------------------------------------------------
    def _at(self, pos: float) -> str:
        return utc(self.first + dt.timedelta(seconds=pos))

    def _health(self, a: Answer) -> None:
        """LLM이나 분류기의 상태가 바뀌었으면 알린다."""
        with self.lock:
            before = self.llm, self.classifier
            self.classifier = a.classifier.status
            if a.reason == LIMITED and a.verdict == "UNJUDGED":
                self.limited = True  # 이 방송에서는 다시 부르지 않는다
            elif a.verdict == "UNJUDGED":
                self.fails += 1
            elif a.stage == "LLM":
                self.fails = 0
            down = self.limited or self.fails >= LLM_FAILS
            self.llm = "UNAVAILABLE" if down else "OK"
            if before != (self.llm, self.classifier):
                self._status("CHANGED")

    def _report(self) -> None:
        """자막이 끊기거나 돌아온 것, 빠진 구간을 알린다."""
        s = self.stream
        with self.lock:
            down = bool(s.error) or not self.flowing
            if down and self.open_gap is None:
                self.open_gap = s.gaps[-1][0] if s.error and s.gaps else s.pos
                self._status("CHANGED")
            elif not down and self.open_gap is not None:
                start, self.open_gap = self.open_gap, None
                end = max(start, s.opened)
                self.told |= {a: b for a, b in s.gaps if start <= a and b <= end}
                self._status("CHANGED", (start, end))
            for a, b in [tuple(g) for g in s.gaps]:
                still_open = self.open_gap is not None and a >= self.open_gap
                if self.told.get(a) != b and not still_open:
                    self.told[a] = b
                    self._status("CHANGED", (a, b))

    def _status(self, phase: str, gap: tuple[float, float] | None = None) -> None:
        with self.lock:
            stt = "OK" if self.open_gap is None else "UNAVAILABLE"
            if gap:
                span = Gap(startAt=self._at(gap[0]), endAt=self._at(gap[1]))
            elif self.open_gap is not None:
                span = Gap(startAt=self._at(self.open_gap), endAt=None)
            else:
                span = None
            now = mode(stt, self.llm)
            log.info("상태: %r %s %s gap=%s", self.session, phase, now, span)
            self.parts.send(
                EngineStatus(
                    eventId=status_id(self.session),
                    broadcastId=self.id,
                    sessionId=self.session,
                    phase=phase,
                    mode=now,
                    components=Components(stt=stt, llm=self.llm, classifier=self.classifier),
                    gap=span,
                    occurredAt=utc(dt.datetime.now(dt.UTC)),
                )
            )
