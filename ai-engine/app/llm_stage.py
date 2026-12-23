"""LLM 단계(LC-43, LC-51): 줄을 문장 단위로 묶어 앞말과 함께 LLM에 묻고, 위반 후보만 돌려준다.

LLM_URL이 비어 있으면 쓰지 않는다. 이 파일과 units.py, judge.py, model_client.py를 빼고
hub.py에서 LlmStage를 만드는 곳을 지우면 규칙만 남는다.
"""

import logging
import math
import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from .broadcast import Line
from .judge import INVALID, judge
from .model_client import OK, TIMEOUT, Client
from .units import Units

log = logging.getLogger(__name__)

LLM_S = 5.0  # 묶음을 닫은 때부터 분류기와 LLM의 답을 기다리는 시간
LLM_PARALLEL = 3  # 방송 하나가 동시에 부르는 수(LC-20과 같다)
LLM_FAILS = 3  # 연속으로 이만큼 실패하면 RULE_ONLY
SLOW, FAILED, LIMITED = "시간 초과", "오류", "한도"
SKIPPED = "분류기 점수가 기준보다 낮다"


class Scorer(Protocol):
    """분류기 자리. 의심 점수 0~1을 돌려준다. 지금은 붙인 것이 없다."""

    def score(self, text: str) -> float: ...


@dataclass
class LlmParts:
    """모든 방송이 함께 쓰는 것."""

    criteria: list[dict[str, Any]]
    client: Client
    max_calls: int = 1000
    classifier: Scorer | None = None
    threshold: float = 0.0  # 분류기를 붙일 때 함께 정한다. 점수가 이보다 낮으면 LLM에 묻지 않는다


@dataclass
class Answer:
    """criteria: 걸린 기준. 빈 목록이면 문제없음, None이면 판정하지 못했고 reason이 까닭이다."""

    criteria: list[str] | None
    reason: str


def joined(lines: list[Line]) -> Line:
    return Line(
        lines[0].id,
        lines[0].start,
        max(x.end for x in lines),
        " ".join(x.text for x in lines),
        lines[0].product,
        [r for x in lines for r in x.rules],
        any(x.doubt for x in lines),
    )


class LlmStage:
    def __init__(
        self,
        parts: LlmParts,
        session: str,
        send: Callable[[Line, str, list[str], str], None],
    ) -> None:
        """send(묶음, 단계, 기준 ID 목록, 이유)."""
        self.parts, self.session, self.send = parts, session, send
        self.units: Units[Line] = Units(lambda a, b: a.product == b.product)
        self.lock = threading.RLock()
        self.idle = threading.Condition(self.lock)
        self.pending, self.calls, self.fails, self.limited = 0, 0, 0, False
        self.down = False  # LLM을 쓸 수 없어 규칙만 남았다
        self.slots = threading.BoundedSemaphore(LLM_PARALLEL)

    def lines(self, new: list[Line], cuts: list[float], now: float, coming: float | None) -> None:
        """완성된 줄을 더하고 닫힌 묶음을 묻는다."""
        self._ask_all(self.units.step(new, cuts, now, coming))

    def last(self) -> Line | None:
        """아직 닫히지 않은 묶음의 마지막 줄."""
        return self.units.open[-1] if self.units.open else None

    def close(self) -> None:
        self._ask_all(self.units.close())

    def wait(self, sec: float) -> None:
        with self.idle:
            self.idle.wait_for(lambda: not self.pending, sec)

    def _ask_all(self, units: list[list[Line]]) -> None:
        for unit in units:
            with self.lock:
                self.pending += 1
            due = time.monotonic() + LLM_S
            args = joined(unit), self.units.before(unit), due
            threading.Thread(target=self._judge, args=args, daemon=True).start()

    def _judge(self, line: Line, before: str, due: float) -> None:
        """LLM_S 안에 답이 없으면 기다리지 않는다. 늦은 답은 버린다."""
        box: queue.SimpleQueue[Answer] = queue.SimpleQueue()
        threading.Thread(
            target=lambda: box.put(self._answer(line, before, due)), daemon=True
        ).start()
        try:
            answer = box.get(timeout=max(0.0, due - time.monotonic()))
        except queue.Empty:
            answer = Answer(None, SLOW)
        try:
            if answer.criteria:
                try:
                    self.send(line, "LLM_RAG", answer.criteria, answer.reason)
                except Exception as e:  # LLM이 쓴 글을 이벤트로 만들 수 없다
                    log.warning("답을 못 보냈다: %r %d %s", self.session, line.id, type(e).__name__)
                    answer = Answer(None, FAILED)
            self._answered(line, answer)
        except Exception as e:  # 오류 글에 자막이 들어 있을 수 있어 종류만 적는다
            log.error("결과를 처리하지 못했다: %r %d %s", self.session, line.id, type(e).__name__)
        finally:
            with self.idle:
                self.pending -= 1
                self.idle.notify_all()

    def _answer(self, line: Line, before: str, due: float) -> Answer:
        try:
            if self.parts.classifier:
                score = self._score(self.parts.classifier, line.text)
                if score is not None and score < self.parts.threshold and not line.rules:
                    return Answer([], SKIPPED)
            return self._ask(line, before, due)
        except Exception as e:
            log.warning("판정하다가 난 오류: %r %d %s", self.session, line.id, type(e).__name__)
            return Answer(None, FAILED)

    def _score(self, classifier: Scorer, text: str) -> float | None:
        """점수를 못 내면 None이고 LLM에 맡긴다."""
        try:
            score = float(classifier.score(text))
            if not (math.isfinite(score) and 0 <= score <= 1):
                raise ValueError("0~1이 아닌 점수")
            return score
        except Exception as e:
            log.warning("분류기 실패, LLM으로 보낸다: %r %s", self.session, type(e).__name__)
            return None

    def _ask(self, line: Line, before: str, due: float) -> Answer:
        if not self.slots.acquire(timeout=max(0.0, due - time.monotonic())):
            return Answer(None, SLOW)
        try:
            with self.lock:
                if self.calls >= self.parts.max_calls:
                    return Answer(None, LIMITED)
                self.calls += 1
            said = {"id": str(line.id), "text": line.text}
            call, _, data, _ = judge(said, self.parts.client, self.parts.criteria, before)
        finally:
            self.slots.release()
        if data is None:
            # 무효 사유에는 모델이 쓴 글이 들어 있을 수 있어 적지 않는다
            why = INVALID if call.status == OK else call.status
            log.warning("LLM 실패: %r %d %s", self.session, line.id, why)
            return Answer(None, SLOW if call.status == TIMEOUT else FAILED)
        return Answer(data["criterion_ids"], data["explanation"])

    def _answered(self, line: Line, a: Answer) -> None:
        """판정하지 못한 것은 이벤트로 보내지 않고 로그와 헬스에만 남긴다(계약에 값이 없다)."""
        with self.lock:
            if a.criteria is not None:
                self.fails = self.fails if a.reason == SKIPPED else 0
            elif a.reason == LIMITED:
                self.limited = True  # 이 방송에서는 다시 부르지 않는다
            else:
                self.fails += 1
                log.warning("판정하지 못했다: %r %d %s", self.session, line.id, a.reason)
            down = self.limited or self.fails >= LLM_FAILS
            if down != self.down:
                self.down = down
                log.warning("LLM 상태: %r %s", self.session, "UNAVAILABLE" if down else "OK")
