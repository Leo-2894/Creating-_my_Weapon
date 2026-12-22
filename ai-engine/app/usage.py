"""AWS 사용 금액 추정(LC-36): 보낸 음성 길이 × 1초 요금.

날짜별 초와 금액만 저장소 밖 파일에 적는다.
"""

import contextlib
import datetime as dt
import json
import logging
import os
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

try:
    import msvcrt
except ImportError:
    import fcntl

    msvcrt = None

from .resources import load

log = logging.getLogger(__name__)

SAVE_EVERY_S = 4.0  # 저장하지 않은 음성이 이만큼 쌓이면 쓴다: 비정상 종료 때 빠지는 양을 5초 이하로
MAX_UNSAVED_S = 5.0  # 저장하지 못한 음성이 이보다 많아지면 더 보내지 않는다
WARN_AT = 0.8
BROKEN, UNSAVED, LIMIT = "금액 기록 파일을 읽지 못함", "금액 기록을 저장하지 못함", "하루 한도 도달"


def price() -> dict[str, Any]:
    """app/data/aws_price.json의 Transcribe 1초 요금(달러)과 확인한 날짜."""
    p = load("aws_price.json")["transcribe_streaming"]
    if not (
        isinstance(p["usd_per_second"], (int, float)) and p["usd_per_second"] > 0 and p["checked"]
    ):
        raise ValueError("aws_price.json의 요금과 확인한 날짜를 적어야 한다")
    return p


@contextlib.contextmanager
def _locked(path: Path, wait: float = 0.5) -> Iterator[None]:
    """다른 프로그램과 같이 쓰는 잠금. 프로그램이 죽으면 운영체제가 푼다.

    wait초 안에 못 얻으면 OSError.
    """
    with open(path, "a+b") as f:
        end = time.monotonic() + wait
        while True:
            try:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1) if msvcrt else fcntl.flock(
                    f, fcntl.LOCK_EX | fcntl.LOCK_NB
                )
                break
            except OSError:
                if time.monotonic() >= end:
                    raise
                time.sleep(0.01)
        try:
            yield
        finally:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1) if msvcrt else fcntl.flock(
                f, fcntl.LOCK_UN
            )


class Usage:
    """오늘·누적 금액 = 파일의 최신 값(다른 프로그램이 쓴 것 포함) + 아직 저장하지 않은 초.
    파일이 깨졌으면 broken: 금액을 '확인 불가'로 보이고 Transcribe를 막는다."""

    def __init__(
        self,
        path: str | Path,
        rate: float,
        daily_limit: float,
        today: Callable[[], str] | None = None,
    ) -> None:
        self.path, self.rate, self.limit = Path(path), rate, daily_limit
        self.today = today or (lambda: dt.date.today().isoformat())
        self.lock, self.saved, self.pending, self.broken = threading.Lock(), {}, {}, False
        for _ in range(10):  # 다른 프로그램이 잠깐 열고 있을 수 있다
            if self._refresh():
                return
            time.sleep(0.05)
        self.broken = True

    @property
    def unsaved(self) -> float:
        return sum(self.pending.values())

    def _read(self) -> dict[str, float]:
        try:
            days = json.loads(self.path.read_text(encoding="utf-8"))["days"]
        except FileNotFoundError:
            return self.saved  # 쓰는 도중 파일이 없어졌으면 아는 값으로 다시 만든다
        if not all(
            isinstance(v.get("seconds"), (int, float)) and v["seconds"] >= 0 for v in days.values()
        ):
            raise ValueError("seconds")
        return {d: float(v["seconds"]) for d, v in days.items()}

    def _refresh(self) -> bool:
        """파일의 최신 값을 읽는다.

        잠깐 못 읽으면 False(앞서 읽은 값을 쓴다), 내용이 깨졌으면 broken.
        """
        try:
            self.saved = self._read()
        except OSError:
            return False
        except (ValueError, KeyError, TypeError, AttributeError):
            self.broken = True
        return True

    def _days(self) -> dict[str, float]:
        return {
            d: self.saved.get(d, 0.0) + self.pending.get(d, 0.0)
            for d in self.saved.keys() | self.pending.keys()
        }

    def today_s(self) -> float:
        return self._days().get(self.today(), 0.0)

    def blocked(self, extra_s: float = 0.0) -> str:
        """Transcribe를 쓸 수 없는 이유, 쓸 수 있으면 ''.

        extra_s: 이제 보낼 음성, 0이면 재생을 시작해도 되는지.
        """

        def full() -> bool:
            if extra_s:
                return self.unsaved + extra_s > MAX_UNSAVED_S + 1e-6
            return self.unsaved >= SAVE_EVERY_S - 1e-6

        with self.lock:
            if self.pending and full():
                self._save()
            self._refresh()
            if self.broken:
                return BROKEN
            if self.pending and full():
                return UNSAVED
            today = self.today_s()
            if (
                today * self.rate >= self.limit - 1e-12
                or (today + extra_s) * self.rate > self.limit + 1e-12
            ):
                return LIMIT
            return ""

    def add(self, sec: float) -> None:
        with self.lock:
            d = self.today()
            self.pending[d] = self.pending.get(d, 0.0) + sec
            if self.unsaved >= SAVE_EVERY_S - 1e-6:
                self._save()

    def flush(self) -> None:
        with self.lock:
            if self.pending:
                self._save()

    def _save(self) -> None:
        """파일의 최신 값에 저장하지 않은 초만 더해 쓴다.

        못 쓰면 그대로 두고 다음 저장 때 다시 한다.

        로그에는 오류 종류와 초만 적는다: 오류 글에는 사용자 폴더 경로가 들어 있다.
        """
        if self.broken:  # 망가진 파일을 덮어써서 지난 기록을 잃지 않는다
            log.error("금액 기록 %.1f초를 저장하지 않았다: 기록 파일이 깨졌다", self.unsaved)
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with _locked(self.path.with_suffix(".lock")):
                if not self._refresh() or self.broken:
                    log.warning("금액 기록 %.1f초 저장 실패: 파일을 읽지 못했다", self.unsaved)
                    return
                days = self._days()
                data = {
                    "note": "Transcribe로 보낸 음성 길이(초)와 추정 금액(달러). "
                    "무료 사용량·크레딧은 빼지 않았다",
                    "days": {
                        d: {"seconds": round(s, 3), "usd": round(s * self.rate, 4)}
                        for d, s in sorted(days.items())
                    },
                }
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
                os.replace(tmp, self.path)  # 쓰다 끊겨도 앞 파일이 남는다
                self.saved, self.pending = days, {}
        except OSError as e:
            log.warning("금액 기록 %.1f초 저장 실패: %s", self.unsaved, type(e).__name__)

    def view(self, playback_s: float = 0.0) -> dict[str, Any]:
        """화면 맨 위 줄. level: ok, warn(80%), stop(한도), broken."""
        with self.lock:
            self._refresh()
            days, today_s = self._days(), self.today_s()
        if self.broken:
            return {
                "text": "AWS 사용 금액(추정) · 확인 불가: "
                "금액 기록 파일을 읽지 못했습니다. Transcribe를 쓸 수 없습니다",
                "level": "broken",
            }
        today, total = today_s * self.rate, sum(days.values()) * self.rate
        level = (
            "stop"
            if today >= self.limit - 1e-12
            else "warn"
            if today >= WARN_AT * self.limit
            else "ok"
        )
        return {
            "text": f"AWS 사용 금액(추정) · 이번 재생 ${playback_s * self.rate:.2f} · "
            f"오늘 ${today:.2f} / 한도 ${self.limit:.2f} · "
            f"누적 ${total:.2f} (음성 {sum(days.values()) / 60:.0f}분)",
            "level": level,
            "playback_usd": playback_s * self.rate,
            "today_usd": today,
            "total_usd": total,
        }
