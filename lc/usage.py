"""AWS 사용 금액 추정(LC-36): 보낸 음성 길이 × 1초 요금. 날짜별 초와 금액만 저장소 밖 파일에 적는다."""
import datetime as dt
import json
import os
import threading
from pathlib import Path

from .runner import load

SAVE_EVERY_S = 4.0  # 저장하지 않은 음성이 이만큼 쌓이면 쓴다: 비정상 종료 때 빠지는 양을 5초 이하로
WARN_AT = 0.8


def price():
    """lc/data/aws_price.json의 Transcribe 1초 요금(달러)과 확인한 날짜."""
    p = load("aws_price.json")["transcribe_streaming"]
    if not (isinstance(p["usd_per_second"], (int, float)) and p["usd_per_second"] > 0 and p["checked"]):
        raise ValueError("aws_price.json의 요금과 확인한 날짜를 적어야 한다")
    return p


class Usage:
    """오늘·누적 금액. 파일을 읽지 못하면 broken: 금액을 '확인 불가'로 보이고 Transcribe를 막는다."""

    def __init__(self, path, rate, daily_limit, today=None):
        self.path, self.rate, self.limit = Path(path), rate, daily_limit
        self.today = today or (lambda: dt.date.today().isoformat())
        self.lock, self.unsaved, self.days, self.broken = threading.Lock(), 0.0, {}, False
        try:
            if self.path.exists():
                days = json.loads(self.path.read_text(encoding="utf-8"))["days"]
                if not all(isinstance(v.get("seconds"), (int, float)) and v["seconds"] >= 0 for v in days.values()):
                    raise ValueError
                self.days = {d: float(v["seconds"]) for d, v in days.items()}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self.broken = True

    def today_s(self):
        return self.days.get(self.today(), 0.0)

    def blocked(self, extra_s=0.0):
        """Transcribe를 쓸 수 없는 이유, 쓸 수 있으면 ''."""
        if self.broken:
            return "금액 기록 파일을 읽지 못함"
        if self.today_s() * self.rate >= self.limit - 1e-12 or (self.today_s() + extra_s) * self.rate > self.limit + 1e-12:
            return "하루 한도 도달"
        return ""

    def add(self, sec):
        with self.lock:
            d = self.today()
            self.days[d] = self.days.get(d, 0.0) + sec
            self.unsaved += sec
            if self.unsaved >= SAVE_EVERY_S:
                self._save()

    def flush(self):
        with self.lock:
            if self.unsaved:
                self._save()

    def _save(self):
        if self.broken:  # 망가진 파일을 덮어써서 지난 기록을 잃지 않는다
            return
        data = {"note": "Transcribe로 보낸 음성 길이(초)와 추정 금액(달러). 무료 사용량·크레딧은 빼지 않았다",
                "days": {d: {"seconds": round(s, 1), "usd": round(s * self.rate, 4)} for d, s in sorted(self.days.items())}}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)  # 쓰다 끊겨도 앞 파일이 남는다
        self.unsaved = 0.0

    def view(self, playback_s=0.0):
        """화면 맨 위 줄. level: ok, warn(80%), stop(한도), broken."""
        if self.broken:
            return {"text": "AWS 사용 금액(추정) · 확인 불가: 금액 기록 파일을 읽지 못했습니다. Transcribe를 쓸 수 없습니다", "level": "broken"}
        today, total = self.today_s() * self.rate, sum(self.days.values()) * self.rate
        level = "stop" if today >= self.limit - 1e-12 else "warn" if today >= WARN_AT * self.limit else "ok"
        return {"text": f"AWS 사용 금액(추정) · 이번 재생 ${playback_s * self.rate:.2f} · 오늘 ${today:.2f} / 한도 ${self.limit:.2f} · "
                        f"누적 ${total:.2f} (음성 {sum(self.days.values()) / 60:.0f}분)", "level": level,
                "playback_usd": playback_s * self.rate, "today_usd": today, "total_usd": total}
