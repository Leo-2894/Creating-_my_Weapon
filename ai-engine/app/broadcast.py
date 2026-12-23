"""방송 하나의 처리(LC-46): 음성 → Transcribe → 완성된 줄 → 규칙 → 이벤트.

LLM을 켰으면 줄을 LLM 단계(llm_stage.py)에도 넘긴다. 이 파일은 LLM 코드를 부르지 않는다.
방송마다 스레드, 자막, 앞줄, 상품, 한도를 따로 둔다. 로그에는 ID, 시간, 상태만 적는다.
"""

import datetime as dt
import logging
import queue
import threading
import time
from bisect import bisect_left
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Annotated, Any, NamedTuple, Protocol

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError

from .events import (
    AnalysisGap,
    Event,
    Judgment,
    Text,
    Time,
    findings,
    gap_event,
    judgment_event,
    position_ms,
    rule_version,
    utc,
)
from .product_check import CHECK, Mismatch, Said, Spec, mismatches, spec
from .rules import NEGATION, doubted, joined_hits, rule_hits
from .transcribe import NETWORK, STALLED, Engine, MockService, Service
from .units import Units
from .usage import Usage

log = logging.getLogger(__name__)

QUIET_S = 3.0  # 이만큼 음성이 오지 않으면 Transcribe를 닫는다
KEEP_S = 300.0  # 이만큼 음성이 오지 않으면 방송이 끝난 것으로 본다
# Transcribe가 멈춘 뒤 다시 해 보기까지. 로그인, 권한, 한도는 금방 풀리지 않는다
RETRY_S, RETRY_LONG_S = 1.0, 30.0
FINISH_S, LAST_S = 5.0, 6.0  # 방송이 끝났을 때 남은 자막과 남은 LLM 답을 기다리는 시간
STOP_S = 1.2  # 서버가 꺼질 때는 둘 다 이만큼만 기다린다. Hub.close는 3초를 기다린다
AUDIO_LOST, STT_DISCONNECTED = "AUDIO_LOST", "STT_DISCONNECTED"  # events.GapReason
FUNCTIONAL = "C03"  # 기능성화장품 기준. 상품의 기능성 정보와 맞춰 본다(LC-61)
IS_FUNCTIONAL, NOT_FUNCTIONAL = "VERIFIED_FUNCTIONAL", "VERIFIED_NON_FUNCTIONAL"
# 가격·용량 비교(LC-62)는 "만 원 / 할인"처럼 다음 줄까지 봐야 해서 문장이 끝나기를 기다린다.
# shortcut: 마침표도 쉼도 없이 이보다 오래 말하면 여기서 끊는다, 잘못 알리는 일이 잦으면 늘린다
SENTENCE_S = 15.0
AHEAD = dt.timedelta(hours=24)  # capturedAt이 서버 시각보다 이만큼까지 앞서도 받는다
CHECK_VERSION = rule_version(CHECK, NEGATION)


class Received(BaseModel):
    """받는 JSON. 계약의 변경 규칙대로 모르는 필드는 무시한다."""

    model_config = ConfigDict(extra="ignore", strict=True)


def _not_ahead(s: str) -> str:
    if dt.datetime.fromisoformat(s) > dt.datetime.now(dt.UTC) + AHEAD:
        raise ValueError("서버 시각보다 너무 미래다")
    return s


class Hello(Received):
    """음성 연결의 첫 메시지. 결과를 하나도 만들 수 없는 값은 여기서 거절한다(LC-64)."""

    # 줄바꿈과 제어 문자가 있으면 utteranceId가 계약의 형식에 맞지 않는다
    broadcastId: Annotated[str, Field(pattern=r"^[^\x00-\x1f\x7f-\x9f\u2028\u2029]+$")]
    sessionId: Text
    # 지난 시각은 받는다: 다시 연결할 때 처음 값을 그대로 보낸다
    capturedAt: Annotated[Time, AfterValidator(_not_ahead)]
    token: Annotated[str, Field(min_length=1, max_length=256, repr=False)]  # 1회용 티켓


class Snapshot(Received):
    """백엔드가 Redis에 넣는 소개 중인 상품. 엔진이 쓰는 것만 읽는다."""

    productId: int | None
    functionalStatus: str
    # 아래 셋은 틀려도 나머지를 쓴다: 형식은 product()와 product_check.spec()이 본다
    functionalCertifications: Any = None
    productName: Any = None
    price: Any = None
    updatedAt: Time

    def product(self) -> "Product":
        """상태와 범위가 계약과 맞지 않으면 기능성은 확인 안 됨으로 본다."""
        status, codes = self.functionalStatus, self.functionalCertifications
        if status == NOT_FUNCTIONAL and codes == []:
            return Product(self.productId, status)
        if status == IS_FUNCTIONAL and isinstance(codes, list) and codes:
            if all(isinstance(c, str) for c in codes):
                return Product(self.productId, status, frozenset(codes))
        return Product(self.productId, "UNKNOWN")


class Product(NamedTuple):
    id: int | None
    functional: str  # 기능성 확인 상태
    scope: frozenset[str] = frozenset()  # 확인된 기능의 코드


NO_PRODUCT = Product(None, "UNKNOWN")


@dataclass
class Line:
    """완성된 줄 하나, 또는 LLM에 함께 물을 줄의 묶음."""

    id: int  # 방송의 첫 소리부터 발언 시작까지의 밀리초
    start: float
    end: float
    text: str
    product: Product
    rules: list[tuple[str, str]]
    doubt: bool  # 부정·인용·정정하는 말이 있다
    mixed: bool = False  # 말하는 동안 상품의 기능성 정보가 바뀌었다


class Claims(NamedTuple):
    """기능성화장품 기준에 걸린 말을 상품 정보와 맞춰 본 결과."""

    rules: list[tuple[str, str]]  # 통과한 말을 뺀 나머지
    mismatch: bool = False  # 확인된 상품 정보와 다르다
    unsure: bool = False  # 확인할 수 없어 운영자에게만 보낸다


def check_claims(line: Line, functions: dict[str, str | None]) -> Claims:
    """functions: 규칙 단어 → 기능 코드(criteria.json의 rule_word_functions)."""
    p, words = line.product, [w for i, w in line.rules if i == FUNCTIONAL]
    if not words:
        return Claims(line.rules)
    if line.mixed or p.functional not in (IS_FUNCTIONAL, NOT_FUNCTIONAL):
        return Claims(line.rules, unsure=True)
    if p.functional == NOT_FUNCTIONAL:
        return Claims(line.rules, mismatch=True)
    inside = {w for w in words if functions.get(w) in p.scope}
    undecided = {w for w in words if functions.get(w, "") is None}
    # 모르는 코드가 있으면 그 말이 확인된 기능인지 알 수 없다
    known = p.scope <= set(functions.values())
    mismatch = known and bool(set(words) - inside - undecided)
    # 부정하거나 인용한 말은 통과시키지 않고 운영자에게 보낸다
    passed = set() if line.doubt else inside
    rules = [(i, w) for i, w in line.rules if i != FUNCTIONAL or w not in passed]
    return Claims(rules, mismatch, not mismatch and bool(set(words) - passed))


def mismatched(criterion: dict[str, Any]) -> dict[str, Any]:
    """기능성화장품 기준의 위반 유형만 상품 정보 불일치로 바꾼다."""
    if criterion["id"] != FUNCTIONAL:
        return criterion
    return criterion | {"violation_type": "SPEC_MISMATCH"}


class Later(Protocol):
    """규칙 다음 단계의 자리(llm_stage.LlmStage)."""

    down: bool

    def lines(
        self, new: list[Line], cuts: list[float], now: float, coming: float | None
    ) -> None: ...
    def last(self) -> Line | None: ...
    def close(self) -> None: ...
    def wait(self, sec: float) -> None: ...


@dataclass
class Parts:
    """모든 방송이 함께 쓰는 것."""

    criteria: list[dict[str, Any]]
    usage: Usage
    send: Callable[[Event], None]
    # (세션 ID, 결과를 보내는 함수) → 다음 단계. None이면 규칙만 쓴다
    later: Callable[[str, Callable[[Line, str, list[str], str], None]], Later] | None = None


class Rest(NamedTuple):
    """끝난 방송이 멈춘 곳. 같은 세션이 다시 이으면 여기서부터가 빠진 구간이다."""

    pos: float  # 소리 위치(초)
    at: float | None  # 그때의 monotonic 시각. end로 끝났으면 None: 그 뒤는 방송이 아니다


class Stream(Engine):
    """검사하지 못한 구간을 이유와 함께 모은다."""

    def __init__(self, service: Service | MockService, usage: Usage) -> None:
        super().__init__(service, usage)
        self.missed: list[tuple[float, float, str]] = []  # 아직 알리지 않은 (시작, 끝, 이유)
        self.why = STT_DISCONNECTED
        self.told = 0.0  # 앞서 끝난 방송이 여기까지 알렸다

    def skip_to(self, pos: float) -> None:
        """소리가 빠졌다. 새 연결로 이어야 그 뒤 자막의 시각이 밀리지 않는다."""
        with self.lock:
            lost, self.lost = self.lost, None
            if lost:  # 소리가 빠지기 전에 받아쓰기도 끊겼다: 구간이 겹치지 않게 먼저 닫는다
                self._lost_gap(self.pos)
            self.pause()
            self.why = AUDIO_LOST
            try:
                self._gap(self.pos, pos)
            finally:
                self.why = STT_DISCONNECTED
            self.pos = pos

    def _gap(self, s: float, e: float) -> None:
        with self.lock:
            super()._gap(s, e)
            s = max(s, self.told)
            if e - s <= 1e-6:
                return
            out: list[tuple[float, float, str]] = []
            for a, b, why in sorted([*self.missed, (s, e, self.why)]):
                if out and why == out[-1][2] and a - out[-1][1] <= 1e-6:
                    out[-1] = (out[-1][0], max(out[-1][1], b), why)
                else:
                    out.append((a, b, why))
            self.missed = out

    def cut(self) -> bool:
        """받아쓰기가 끊긴 뒤 아직 돌아오지 않았다. 새 연결이 말을 받아 적어야 돌아온 것이다."""
        with self.lock:
            back = self.conn is not None and self.heard_at >= self.opened
            return bool(self.missed) and self.missed[-1][2] == STT_DISCONNECTED and not back

    def finished(self, ended: bool) -> list[tuple[float, float, str]]:
        """끝난 구간을 꺼낸다. 받아쓰기가 돌아오지 않은 마지막 구간은 더 길어질 수 있어 남긴다."""
        with self.lock:
            keep = 1 if self.cut() and not ended else 0
            n = len(self.missed) - keep
            out, self.missed = self.missed[:n], self.missed[n:]
            return out


class Broadcast:
    def __init__(
        self,
        hello: Hello,
        stt: Service | MockService,
        parts: Parts,
        on_done: Callable[["Broadcast"], None] = lambda b: None,
        rest: Rest | None = None,
    ) -> None:
        """rest: 같은 세션이 앞서 멈춘 곳. 그 뒤 첫 소리나 끝난 때까지도 빠진 구간이다."""
        self.id, self.session = hello.broadcastId, hello.sessionId
        self.captured_at, self.parts, self.on_done = hello.capturedAt, parts, on_done
        self.first = dt.datetime.fromisoformat(hello.capturedAt)
        self.rule_version = rule_version(parts.criteria, NEGATION)
        self.stream = Stream(stt, parts.usage)
        self.inbox: queue.SimpleQueue[tuple[int, bytes] | None] = queue.SimpleQueue()
        self.stopped = False  # 서버가 꺼진다
        self.gate = threading.Lock()  # inbox에 넣는 것과 ended를 함께 바꾼다
        self.ended = False  # 끝났거나 끝나기로 했다. 소리를 더 받지 않는다
        self.silent_end = False  # 소리가 오래 오지 않아 끝났다
        self.rest = rest  # 끝나면 이 방송이 멈춘 곳으로 바뀐다
        if rest:
            self.stream.pos = self.stream.told = rest.pos
        # 음성
        self.next: int | None = None  # 다음 순번
        self.heard, self.flowing, self.retry_at = time.monotonic(), True, 0.0
        # 자막
        self.last: int | None = None
        self.prev: dict[str, Any] | None = None
        self.products: list[tuple[str, Product]] = []  # (이때부터, 상품). 늘 시각 순서다
        self.specs: list[tuple[str, Spec]] = []  # products와 같은 때의 가격과 용량
        self.sentences: Units[Line] = Units(limit=SENTENCE_S)
        self.product_raw: bytes | None = None
        self.later = parts.later(self.session, self._send) if parts.later else None
        self.told_mode = ""
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    # 밖에서 부르는 것 ----------------------------------------------------------------------
    def feed(self, seq: int, pcm: bytes) -> bool:
        """받지 않았으면 False. 받은 소리는 모두 처리한다."""
        with self.gate:
            if not self.ended:
                self.inbox.put((seq, pcm))
            return not self.ended

    def end(self) -> None:
        with self.gate:
            self.ended = True
            self.inbox.put(None)

    def stop(self) -> None:
        """서버가 꺼진다."""
        self.stopped = True
        self.end()

    def mode(self) -> str:
        """헬스와 로그에만 쓴다. 계약에 값이 없어 백엔드로 보내지 않는다."""
        if self.stream.error or self.stream.cut() or not self.flowing:
            return "NOT_ANALYZING"
        return "RULE_LLM" if self.later and not self.later.down else "RULE_ONLY"

    def see_product(self, raw: bytes | None) -> None:
        """Redis 키의 지금 값. 바뀐 때를 남겨 두고 발언한 시각의 상품을 찾는다."""
        if raw == self.product_raw:
            return
        self.product_raw = raw
        now = utc(dt.datetime.now(dt.UTC))
        since, product, known = now, NO_PRODUCT, Spec()
        if raw is not None:
            try:
                p = Snapshot.model_validate_json(raw)
                since, product = p.updatedAt, p.product()
                known = spec(p.productId, p.productName, p.price)
            except ValidationError:
                log.warning("상품 키의 형식이 맞지 않는다: %r", self.id)
                # 앞의 상품 번호는 두지만, 기능성이 아니라고 확인된 것으로 치지 않는다
                before = self.products[-1][1] if self.products else NO_PRODUCT
                product = Product(before.id, "UNKNOWN")
        if self.products and since <= self.products[-1][0]:
            # updatedAt이 상품을 바꾼 때가 아니라 상품 정보를 고친 때일 수 있다: 본 때부터로 친다
            since = max(now, self.products[-1][0])
        self.products.append((since, product))
        self.specs.append((since, known))

    # 음성 ---------------------------------------------------------------------------------
    def _run(self) -> None:
        try:
            while not self._step():
                pass
            self._finish()
        except Exception as e:
            log.error("방송을 마무리하다가 난 오류: %r %s", self.session, type(e).__name__)
        finally:
            self.parts.usage.flush()
            self.on_done(self)
            log.info("방송 끝: %r%s", self.session, " (서버 종료)" if self.stopped else "")

    def _finish(self) -> None:
        """남은 자막과 검사하지 못한 구간을 낸다. 하나가 실패해도 나머지는 나가야 한다."""
        now = time.monotonic()
        steps = [
            lambda: self.stream.finish(STOP_S if self.stopped else FINISH_S),
            self._lines,
            lambda: self._compare(self.sentences.close()),
            lambda: self._report(now),
        ]
        if self.later:
            steps += [
                self.later.close,
                lambda: self.later.wait(STOP_S if self.stopped else LAST_S),
            ]
        for step in steps:
            try:
                step()
            except Exception as e:
                log.error("방송을 마무리하다가 난 오류: %r %s", self.session, type(e).__name__)

    def _step(self) -> bool:
        """0.1초마다 한 번. 끝났으면 True."""
        try:
            item, quiet = self.inbox.get(timeout=0.1), 0.0
        except queue.Empty:
            item, quiet = (), time.monotonic() - self.heard
        if item is None or quiet > KEEP_S and self._silent():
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
        if (mode := self.mode()) != self.told_mode:
            self.told_mode = mode
            log.info("상태: %r %s", self.session, mode)
        return False

    def _silent(self) -> bool:
        """소리가 오래 오지 않아 끝낸다. 그 순간 소리가 왔으면 끝내지 않는다."""
        with self.gate:
            if not self.inbox.empty():
                return False
            self.ended = self.silent_end = True
            return True

    def _piece(self, seq: int, pcm: bytes) -> None:
        self.heard = time.monotonic()
        pos = seq / 10
        if self.next is None and self.rest and pos > self.rest.pos:
            self.stream.skip_to(pos)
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
            if s.heard_at >= s.opened:
                # 시연 페이지는 한 번만 다시 잇지만 서버는 받아쓰다가 끊길 때마다 바로 잇는다.
                # 결과 없이 또 끊기면 pump가 멈추고, 아래에서 쉬었다가 다시 잇는다
                s.reconnects = 0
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
        """완성된 줄은 규칙을 바로 검사하고, LLM을 켰으면 넘긴다."""
        criteria, s, new = self.parts.criteria, self.stream, []
        # 줄은 다른 스레드에서도 완성된다. 줄을 맨 뒤에 꺼내야 경계만 보이고 줄은 없는 때가 없다.
        # 빠진 구간의 끝도 경계다. 1ms는 이은 뒤 첫 줄이 계산 오차로 앞 구간에 들지 않게 한다
        cuts = [*s.lines.take_stops(), *(end - 1e-3 for _, end in list(s.gaps))]
        coming = min((a for a, _ in s.lines.pending_spans()), default=None)
        for start, end, said in s.lines.take():
            # 짝 없는 유니코드 조각은 이벤트로 보낼 수 없다: '?'로 바꿔 줄이 빠지지 않게 한다
            text = said.encode("utf-8", "replace").decode()
            self.last = position_ms(start, self.last)
            now = {"start": start, "end": end, "text": text}
            # 닫힌 연결의 줄이 새 연결의 줄보다 늦게 올 수 있다: 순서가 뒤집힌 두 줄은 잇지 않는다
            prev = self.prev if self.prev and self.prev["start"] <= start else None
            across = joined_hits(prev, now, criteria)
            hits = rule_hits(text, criteria) + across
            doubt = doubted(text, prev["text"]) if prev and across else doubted(text)
            self.prev = now
            product, seen = self._product(start), [self._product(end)]
            if prev and any(i == FUNCTIONAL for i, _ in across):
                seen.append(self._product(prev["end"]))
            mixed = any(p[1:] != product[1:] for p in seen)
            line = Line(self.last, start, end, text, product, hits, doubt, mixed)
            new.append(line)
            if hits:
                self._warn(line)
        self._compare(self.sentences.step(new, cuts, s.pos, coming))
        if not self.flowing:
            self._compare(self.sentences.close())
        if self.later:
            self.later.lines(new, cuts, s.pos, coming)
            # 음성이 멈췄거나 소개 중인 상품이 바뀌었으면 이어질 줄이 없다
            last = self.later.last()
            if last and (not self.flowing or last.product != self._product(s.pos)):
                self.later.close()

    def _product(self, start: float) -> Product:
        at = self._at(start)
        return next((p for since, p in reversed(self.products) if since <= at), NO_PRODUCT)

    def _warn(self, line: Line) -> None:
        criteria = self.parts.criteria
        functions = next((c for c in criteria if c["id"] == FUNCTIONAL), {})
        claims = check_claims(line, functions.get("rule_word_functions", {}))
        if not claims.rules:
            return
        ids = [c["id"] for c in criteria if c["id"] in {i for i, _ in claims.rules}]
        names = ", ".join(c["name"] for c in criteria if c["id"] in ids)
        words = ", ".join(dict.fromkeys(w for _, w in claims.rules))
        try:
            self._send(line, "RULE", ids, f"검토 후보: {names} (걸린 말: {words})", claims)
        except Exception as e:  # 한 줄이 실패해도 함께 온 다음 줄은 검사한다
            log.error("결과를 못 보냈다: %r %d %s", self.session, line.id, type(e).__name__)

    def _send(
        self, line: Line, stage: str, ids: list[str], reason: str, claims: Claims | None = None
    ) -> None:
        """claims: 규칙 단어면 준다. LLM의 답은 어느 기능인지 알 수 없어 상태만 본다."""
        unsure = FUNCTIONAL in ids and line.product.functional != NOT_FUNCTIONAL
        found = findings(self.parts.criteria, ids)
        if claims:
            unsure = claims.unsure
            if claims.mismatch:
                found = findings([mismatched(c) for c in self.parts.criteria], ids)
        review = line.doubt or unsure
        self._judged(line, line.product.id, stage, reason, review, found, self.rule_version)

    def _compare(self, sentences: list[list[Line]]) -> None:
        for lines in sentences:
            try:
                self._compare_one(lines)
            except Exception as e:  # 비교가 실패해도 다음 문장과 LLM 단계는 이어 간다
                log.error("비교하지 못했다: %r %d %s", self.session, lines[0].id, type(e).__name__)

    def _compare_one(self, lines: list[Line]) -> None:
        """말한 가격과 용량을 그때의 상품 정보와 비교한다(LC-62). 운영자에게만 보낸다.

        다른 경고의 처리를 바꾸지 않도록 같은 발언이라도 이벤트를 따로 보낸다.
        """
        before = self.sentences.before(lines)
        text = before + " " if before else ""
        begin, ends = len(text), []  # ends: 줄마다 글이 끝나는 자리
        for x in lines:
            text += x.text + " "
            ends.append(len(text) - 1)

        def span(s: Said) -> tuple[int, int]:
            return bisect_left(ends, s.start + 1), bisect_left(ends, s.end)

        def at(s: Said) -> Spec | None:
            a, b = span(s)
            seen = {self._spec(lines[a].start), self._spec(lines[b].end)}
            return seen.pop() if len(seen) == 1 else None

        # utteranceId가 끝나는 줄의 번호라서, 같은 줄에서 끝난 값은 이벤트 하나로 보낸다
        found: dict[int, list[Mismatch]] = {}
        for m in mismatches(text, begin, at):
            found.setdefault(span(m.said)[1], []).append(m)
        for b, ms in found.items():
            a = min(span(m.said)[0] for m in ms)
            text = " ".join(x.text for x in lines[a : b + 1])
            line = replace(lines[b], start=lines[a].start, text=text)
            values = findings(CHECK["criteria"], [m.criterion for m in ms])
            reason, product = " ".join(m.reason for m in ms), ms[0].spec.product
            self._judged(line, product, "RULE", reason, True, values, CHECK_VERSION, "product")

    def _spec(self, pos: float) -> Spec:
        at = self._at(pos)
        return next((s for since, s in reversed(self.specs) if since <= at), Spec())

    def _judged(
        self,
        line: Line,
        product: int | None,
        stage: str,
        reason: str,
        review: bool,
        found: dict[str, Any],
        version: str,
        *kind: str,
    ) -> None:
        self.parts.send(
            judgment_event(
                self.id,
                Judgment(
                    broadcastSessionId=self.session,
                    utteranceId=f"utt-{self.id}-{line.id}",
                    productId=product,
                    spokenAt=self._at(line.end),
                    judgedAt=utc(dt.datetime.now(dt.UTC)),
                    stage=stage,
                    ruleVersion=version,
                    reviewRequired=review,
                    utteranceText=line.text,
                    reason=reason,
                    **found,
                ),
                *kind,
                start=self._at(line.start),
            )
        )

    # 검사하지 못한 구간 ----------------------------------------------------------------------
    def _at(self, pos: float) -> str:
        return utc(self.first + dt.timedelta(seconds=pos))

    def _report(self, now: float | None = None) -> None:
        """끝난 구간을 한 번씩 알린다. now: 방송이 끝난 때."""
        s, ended = self.stream, now is not None
        if ended:
            # 소리가 끊긴 채 끝났다. 끝난 시각까지가 빠진 구간이다
            if self.next is not None and not self.flowing:
                s.skip_to(s.pos + now - self.heard)
            elif self.next is None and self.rest and self.rest.at is not None:
                s.skip_to(self.rest.pos + now - self.rest.at)
            if self.next is not None or self.rest and self.rest.at is not None:
                self.rest = Rest(max(s.pos, s.told), now if self.silent_end else None)
        for start, end, why in s.finished(ended):
            a, b = self._at(start), self._at(end)
            if a >= b:  # 1ms보다 짧다
                continue
            log.info("검사하지 못한 구간: %r %s ~ %s %s", self.session, a, b, why)
            gap = AnalysisGap(
                broadcastSessionId=self.session, gapStartedAt=a, gapEndedAt=b, reason=why
            )
            self.parts.send(gap_event(self.id, gap))
