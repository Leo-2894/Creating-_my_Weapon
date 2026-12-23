"""완성된 줄을 문장 단위로 묶는다(LC-42의 ㄴ). LLM과 가격·용량 비교가 쓴다.

규칙 단어 검사는 묶음을 기다리지 않는다.
"""

from collections.abc import Callable, Sequence
from typing import Protocol

from .rules import JOIN_GAP_S
from .transcribe import ENDERS

UNIT_S = 6.0  # 첫 줄이 시작된 때부터 이만큼 지나면 문장이 끝나지 않았어도 보낸다
# 말한 단어가 임시 자막에 나타나기까지. 녹음과 합성에서 p95가 1.9초 이하였다(ADR 0001의 ②)
WORD_LATE_S = 2.0
BEFORE_S = 30.0  # 문장보다 이만큼 앞에서 시작한 줄까지 앞말로 함께 보낸다(LC-51)


class Said(Protocol):
    @property
    def start(self) -> float: ...
    @property
    def end(self) -> float: ...
    @property
    def text(self) -> str: ...


class Units[T: Said]:
    """시각은 모두 방송 소리의 위치(초)다."""

    def __init__(
        self, joins: Callable[[T, T], bool] = lambda last, line: True, limit: float = UNIT_S
    ) -> None:
        """joins: 앞줄과 새 줄을 이어도 되는가. limit: 문장이 끝나지 않아도 닫는 시간."""
        self.limit = limit
        self.open: list[T] = []
        self.said: list[T] = []  # 앞말로 쓸 줄. 메모리에만 두고 로그에 적지 않는다
        self.joins = joins

    def step(
        self, lines: Sequence[T], stops: Sequence[float], now: float, coming: float | None
    ) -> list[list[T]]:
        """새로 완성된 줄을 더하고, 이번에 닫힌 묶음을 돌려준다. 줄이 없어도 시간이 가면 부른다.

        stops: 넘어서 이으면 안 되는 시각. 줄이 나간 뒤에 온 마침표(Lines.take_stops) 등.
        coming: 아직 줄이 되지 않은 첫 단어의 시작(Lines.pending_spans). 없으면 None.
        """
        out = []
        for line in lines:
            if self.open and self._apart(line, stops):
                out += self.close()
            self.open.append(line)
            # 닫히기를 기다리는 묶음은 BEFORE_S보다 짧다: 두 배를 두면 그 앞말이 모두 남는다
            self.said = [x for x in self.said if x.start >= line.start - 2 * BEFORE_S]
            self.said.append(line)
            if line.text.endswith(ENDERS):
                out += self.close()
        if self.open:
            last = self.open[-1]
            quiet = now - WORD_LATE_S if coming is None else coming
            if (
                any(s > last.start for s in stops)
                or now - self.open[0].start >= self.limit
                or quiet - last.end > JOIN_GAP_S
            ):
                out += self.close()
        return out

    def before(self, unit: Sequence[T]) -> str:
        """묶음보다 먼저, 30초 안에 시작한 줄의 글. 이을 수 없는 줄(다른 상품)부터 앞은 뺀다."""
        first = after = unit[0]
        out: list[str] = []
        for line in reversed(self.said):
            if line.start >= first.start:
                continue
            if not self.joins(line, after):
                break
            if line.start >= first.start - BEFORE_S:
                out.append(line.text)
            after = line
        return " ".join(reversed(out))

    def close(self) -> list[list[T]]:
        """남은 줄을 기다리지 않고 닫는다."""
        out, self.open = [self.open] if self.open else [], []
        return out

    def _apart(self, line: T, stops: Sequence[float]) -> bool:
        first, last = self.open[0], self.open[-1]
        return (
            line.start < last.start  # 닫힌 연결의 줄이 늦게 왔다: 뒤집힌 순서로 잇지 않는다
            or line.start - last.end > JOIN_GAP_S
            or line.start - first.start >= self.limit
            or any(last.start < s <= line.start + 1e-3 for s in stops)
            or not self.joins(last, line)
        )
