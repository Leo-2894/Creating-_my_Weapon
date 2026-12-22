"""시연 페이지의 Transcribe(LC-48). 엔진(ai-engine/app)의 것을 물려받아 화면에 보일 글과 Session이 쓰는 것만 덧붙인다."""
from app import transcribe as tr, usage
from app.transcribe import DENIED, LOGIN, NETWORK, STALLED
from app.usage import BROKEN, LIMIT, UNSAVED

WARN_AT = 0.8  # 하루 한도의 이만큼을 쓰면 화면의 금액을 눈에 띄게 한다
NO_PROFILE = "로그인 프로필 없음"
LOGIN_HOW = "PowerShell에서 aws login --profile <프로필 이름> 을 실행해 로그인"
# 종류 → (이유, 할 일)
MESSAGES = {
    LOGIN: ("AWS 로그인이 만료됐거나 로그인 정보가 없습니다", f"{LOGIN_HOW}한 뒤 ▶를 누르세요"),
    DENIED: ("이 AWS 로그인으로는 Transcribe를 쓸 권한이 없습니다", "AWS 계정 관리자에게 Transcribe 권한을 받은 뒤 ▶를 누르세요"),
    NETWORK: ("AWS와의 연결이 끊겼습니다", "인터넷 연결을 확인한 뒤 ▶를 누르세요"),
    STALLED: ("AWS에서 답이 오지 않습니다", "인터넷 연결을 확인한 뒤 ▶를 누르세요"),
    NO_PROFILE: ("AWS 로그인 프로필을 정하지 않고 서버를 켰습니다",
                 f"{LOGIN_HOW}한 뒤, 서버를 끄고 --aws-profile <프로필 이름> 을 붙여 다시 켜세요"),
    LIMIT: ("오늘 쓸 수 있는 금액 한도에 닿았습니다", "내일 다시 재생하거나, 서버를 끄고 --aws-daily-limit을 늘려 다시 켜세요"),
    BROKEN: ("금액 기록 파일을 읽지 못했습니다", "서버를 끄고 금액 기록 파일(--aws-usage-file)을 확인한 뒤 다시 켜세요"),
    UNSAVED: ("금액 기록을 저장하지 못했습니다", "디스크 공간과 기록 폴더의 쓰기 권한을 확인한 뒤 ▶를 누르세요"),
}
STOPPED, CANNOT = "자막과 경고가 멈췄습니다", "자막과 경고를 켤 수 없어 재생하지 않습니다"
RETRYING = "AWS와의 연결이 끊겨 한 번 다시 연결합니다"


def guide(kind, title=STOPPED):
    """화면에 크게 보일 [제목, 이유, 할 일]."""
    why, todo = MESSAGES[kind]
    return [title, f"이유: {why}", f"할 일: {todo}"]


class Service(tr.Service):
    label, place = "실제", "AWS 서울(외부 전송)"
    notice = "음성이 AWS(서울)로 전송됩니다. 보낸 음성 길이만큼 돈이 듭니다"


class MockService(tr.MockService):
    label, place = "모의", "모의(외부 전송 없음)"
    notice = "모의 Transcribe: 음성을 밖으로 보내지 않습니다. 금액은 모의 기록 파일에만 셉니다"
    login_error = ""  # 로그인하지 않은 상황을 흉내 낼 때 오류 종류를 넣는다

    def login(self):
        if self.login_error:
            raise tr.AwsError(self.login_error)


class Lines(tr.Lines):
    def partial(self):
        """확정 전 자막: 아직 줄이 되지 않은 단어."""
        with self.lock:
            return " ".join(t for t in (tr._join(c["items"][c["done"]:]) for c in self.results.values()) if t)


class Engine(tr.Engine):
    """Session의 엔진 자리에 들어간다(streaming). Whisper 엔진과 이름을 맞춘다."""

    streaming, fallback, hotwords, model_name = True, "", None, "Amazon Transcribe"

    def __init__(self, service, usage):
        super().__init__(service, usage)
        self.lines, self.label, self.device = Lines(), service.label, service.place

    def reset(self):
        pass

    def set_min_silence(self, sec):
        pass

    def pump(self, now):
        """쌓인 음성을 보낸다. 반환: 화면에 보일 새 알림 목록."""
        return [RETRYING] if super().pump(now) else []

    def stats(self):
        return {"engine": "Transcribe", "sent_s": round(self.sent_s, 1), "usd": round(self.sent_s * self.usage.rate, 4),
                "revised_lines": len(self.lines.revised), "reconnects": self.reconnects, "error": self.error or "없음",
                "gaps": [[round(s, 1), round(e, 1)] for s, e in self.gaps], "gap_s": round(sum(e - s for s, e in self.gaps), 1)}


class Usage(usage.Usage):
    def view(self, playback_s=0.0):
        """화면 맨 위 줄. level: ok, warn(80%), stop(한도), broken."""
        with self.lock:
            self._refresh()
            days, today_s = self._days(), self.today_s()
        if self.broken:
            return {"text": "AWS 사용 금액(추정) · 확인 불가: 금액 기록 파일을 읽지 못했습니다. Transcribe를 쓸 수 없습니다", "level": "broken"}
        today, total = today_s * self.rate, sum(days.values()) * self.rate
        level = "stop" if today >= self.limit - 1e-12 else "warn" if today >= WARN_AT * self.limit else "ok"
        return {"text": f"AWS 사용 금액(추정) · 이번 재생 ${playback_s * self.rate:.2f} · 오늘 ${today:.2f} / 한도 ${self.limit:.2f} · "
                        f"누적 ${total:.2f} (음성 {sum(days.values()) / 60:.0f}분)",
                "level": level, "playback_usd": playback_s * self.rate, "today_usd": today, "total_usd": total}
