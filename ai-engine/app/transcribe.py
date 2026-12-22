"""Amazon Transcribe 실시간 받아쓰기(LC-35).

표준 라이브러리만 쓴다: 로그인 정보는 AWS CLI에서 받고,
SigV4로 서명한 WebSocket에 이벤트 스트림을 보낸다.
키와 토큰은 메모리에만 두고 화면·로그·파일에 적지 않는다.
AWS가 돌려준 오류 글도 그대로 보이지 않고 네 가지로만 나눠 알린다.
줄 나누기(Lines): AWS가 확정할 때, 안정된 단어가 문장 끝까지 왔을 때,
줄이 시작되고 3초가 지났을 때 중 먼저 되는 때에 줄을 완성한다.
"""

import base64
import collections
import datetime as dt
import hashlib
import hmac
import json
import logging
import os
import socket
import ssl
import struct
import subprocess
import threading
import time
import zlib
from collections.abc import Callable, Iterable
from typing import Any
from urllib.parse import quote

from .usage import BROKEN, LIMIT, UNSAVED, Usage

log = logging.getLogger(__name__)

Creds = dict[str, str | None]
OnResult = Callable[[dict[str, Any]], None]  # AWS 결과 하나
OnClose = Callable[[str | None], None]  # 오류 종류, 정상으로 끝났으면 None

REGION = "ap-northeast-2"
SR, PIECE = 16000, 3200  # 16kHz 16비트 단일 채널, 0.1초 조각
LINE_S = 3.0
ENDERS = (".", "?", "!")
LOGIN, DENIED, NETWORK, STALLED = "로그인 만료", "권한 없음", "인터넷 끊김", "AWS 응답 없음"
# AWS는 말이 없어도 받은 소리에 빈 결과로 답한다(무음 8초에 100개).
# 그래서 아무 답도 없는 것이 곧 멈춤이고, 무음이나 음악과 헷갈리지 않는다.
# 정상일 때 답 사이의 가장 긴 간격은 1.1초였다(합성 음성과 무음 127초).
# SILENT_S 동안 답이 없으면(보내기가 막힌 때도) 다시 연결하지 않고 멈춘다.
SILENT_S = 5.0
# 연결 한 번에 쓰는 최대 시간(실측 0.2~1.5초). 자막 없이 소리만 나오는 시간은 보통 SILENT_S,
# 가장 길어도 첫 연결 실패 + 다시 연결 + 답 없음 = 5 + 5 + 5 = 15초다
# (여기에 화면이 알아채는 1초 안팎이 더해진다).
CONNECT_S = 5.0
NO_PROFILE = "로그인 프로필 없음"
LOGIN_HOW = "PowerShell에서 aws login --profile <프로필 이름> 을 실행해 로그인"
# 종류 → (이유, 할 일)
MESSAGES = {
    LOGIN: ("AWS 로그인이 만료됐거나 로그인 정보가 없습니다", f"{LOGIN_HOW}한 뒤 ▶를 누르세요"),
    DENIED: (
        "이 AWS 로그인으로는 Transcribe를 쓸 권한이 없습니다",
        "AWS 계정 관리자에게 Transcribe 권한을 받은 뒤 ▶를 누르세요",
    ),
    NETWORK: ("AWS와의 연결이 끊겼습니다", "인터넷 연결을 확인한 뒤 ▶를 누르세요"),
    STALLED: ("AWS에서 답이 오지 않습니다", "인터넷 연결을 확인한 뒤 ▶를 누르세요"),
    NO_PROFILE: (
        "AWS 로그인 프로필을 정하지 않고 서버를 켰습니다",
        f"{LOGIN_HOW}한 뒤, 서버를 끄고 --aws-profile <프로필 이름> 을 붙여 다시 켜세요",
    ),
    LIMIT: (
        "오늘 쓸 수 있는 금액 한도에 닿았습니다",
        "내일 다시 재생하거나, 서버를 끄고 --aws-daily-limit을 늘려 다시 켜세요",
    ),
    BROKEN: (
        "금액 기록 파일을 읽지 못했습니다",
        "서버를 끄고 금액 기록 파일(--aws-usage-file)을 확인한 뒤 다시 켜세요",
    ),
    UNSAVED: (
        "금액 기록을 저장하지 못했습니다",
        "디스크 공간과 기록 폴더의 쓰기 권한을 확인한 뒤 ▶를 누르세요",
    ),
}
STOPPED, CANNOT = "자막과 경고가 멈췄습니다", "자막과 경고를 켤 수 없어 재생하지 않습니다"


def guide(kind: str, title: str = STOPPED) -> list[str]:
    """화면에 크게 보일 [제목, 이유, 할 일]."""
    why, todo = MESSAGES[kind]
    return [title, f"이유: {why}", f"할 일: {todo}"]


class AwsError(Exception):
    def __init__(self, kind: str, sent_s: float = 0.0) -> None:
        super().__init__(kind)
        self.kind, self.sent_s = kind, sent_s  # sent_s: 이번 조각에서 끊기기 전에 보낸 초


def credentials(
    profile: str, run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run
) -> Creds:
    """AWS CLI가 가진 로그인 정보(임시 키).

    실패 이유는 버리고 종류만 남긴다(오류 글에 프로필 이름이 들어 있다).
    """
    try:
        p = run(
            ["aws", "configure", "export-credentials", "--profile", profile, "--format", "process"],
            capture_output=True,
            text=True,
            timeout=60,
        )
    except FileNotFoundError:
        raise AwsError(LOGIN) from None
    except subprocess.TimeoutExpired:
        raise AwsError(NETWORK) from None
    if p.returncode:
        err = (p.stderr or "").lower()
        raise AwsError(
            NETWORK
            if any(
                k in err
                for k in ("could not connect", "connect timeout", "name resolution", "endpoint")
            )
            else LOGIN
        )
    try:
        d = json.loads(p.stdout)
        return {k: d[k] for k in ("AccessKeyId", "SecretAccessKey")} | {
            "SessionToken": d.get("SessionToken"),
            "Expiration": d.get("Expiration"),
        }
    except (ValueError, KeyError, TypeError):
        raise AwsError(LOGIN) from None


def env_credentials(profile: str) -> Creds:
    """환경변수의 임시 키(컨테이너에는 AWS CLI가 없다). 없으면 profile로 AWS CLI에 묻는다(LC-46)."""
    env = os.environ
    if env.get("AWS_ACCESS_KEY_ID") and env.get("AWS_SECRET_ACCESS_KEY"):
        return {
            "AccessKeyId": env["AWS_ACCESS_KEY_ID"],
            "SecretAccessKey": env["AWS_SECRET_ACCESS_KEY"],
            "SessionToken": env.get("AWS_SESSION_TOKEN") or None,
            "Expiration": None,  # 만료되면 AWS가 거절해 로그인 만료로 알게 된다
        }
    if not profile:
        raise AwsError(LOGIN)
    return credentials(profile)


def presign(
    creds: Creds, now: dt.datetime, region: str = REGION, expires: int = 300
) -> tuple[str, str]:
    """서명한 WebSocket 주소(host, path). 서명은 AWS SigV4 쿼리 서명이다."""
    host, path = (
        f"transcribestreaming.{region}.amazonaws.com:8443",
        "/stream-transcription-websocket",
    )
    amz = now.strftime("%Y%m%dT%H%M%SZ")
    scope = f"{amz[:8]}/{region}/transcribe/aws4_request"
    q = {
        "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
        "X-Amz-Credential": f"{creds['AccessKeyId']}/{scope}",
        "X-Amz-Date": amz,
        "X-Amz-Expires": str(expires),
        "X-Amz-SignedHeaders": "host",
        "language-code": "ko-KR",
        "media-encoding": "pcm",
        "sample-rate": str(SR),
        "enable-partial-results-stabilization": "true",
        "partial-results-stability": "high",
    }
    if creds.get("SessionToken"):
        q["X-Amz-Security-Token"] = creds["SessionToken"]
    qs = "&".join(f"{quote(k, safe='-_.~')}={quote(v, safe='-_.~')}" for k, v in sorted(q.items()))
    canon = "\n".join(["GET", path, qs, f"host:{host}\n", "host", hashlib.sha256(b"").hexdigest()])
    to_sign = "\n".join(
        ["AWS4-HMAC-SHA256", amz, scope, hashlib.sha256(canon.encode()).hexdigest()]
    )
    key = ("AWS4" + creds["SecretAccessKey"]).encode()
    for part in (amz[:8], region, "transcribe", "aws4_request"):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    signature = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
    return host, f"{path}?{qs}&X-Amz-Signature={signature}"


# 이벤트 스트림(application/vnd.amazon.eventstream) --------------------------------------
AUDIO = {
    ":content-type": "application/octet-stream",
    ":event-type": "AudioEvent",
    ":message-type": "event",
}


def encode_event(payload: bytes, headers: dict[str, str] = AUDIO) -> bytes:
    h = b"".join(
        bytes([len(k)]) + k.encode() + b"\x07" + struct.pack(">H", len(v.encode())) + v.encode()
        for k, v in headers.items()
    )
    prelude = struct.pack(">II", 16 + len(h) + len(payload), len(h))
    msg = prelude + struct.pack(">I", zlib.crc32(prelude)) + h + payload
    return msg + struct.pack(">I", zlib.crc32(msg))


def decode_event(data: bytes) -> tuple[dict[str, str | bytes], bytes]:
    """반환: (머리글 dict, 내용 bytes). 길이나 검사값이 맞지 않으면 ValueError."""
    if len(data) < 16:
        raise ValueError("짧은 이벤트")
    total, hlen = struct.unpack(">II", data[:8])
    if (
        total != len(data)
        or struct.unpack(">I", data[8:12])[0] != zlib.crc32(data[:8])
        or struct.unpack(">I", data[-4:])[0] != zlib.crc32(data[:-4])
    ):
        raise ValueError("이벤트 검사값")
    heads, i, end = {}, 12, 12 + hlen
    sizes = {0: 0, 1: 0, 2: 1, 3: 2, 4: 4, 5: 8, 8: 8, 9: 16}
    while i < end:
        n = data[i]
        name, kind = data[i + 1 : i + 1 + n].decode(), data[i + 1 + n]
        i += 2 + n
        if kind in (6, 7):
            size = struct.unpack(">H", data[i : i + 2])[0]
            value, i = data[i + 2 : i + 2 + size], i + 2 + size
            heads[name] = value.decode() if kind == 7 else value
        else:
            heads[name], i = data[i : i + sizes[kind]], i + sizes[kind]
    return heads, data[end:-4]


# WebSocket(RFC 6455, 클라이언트 쪽만) ----------------------------------------------------
class HandshakeError(Exception):
    def __init__(self, status: int, body: str) -> None:
        super().__init__(status)
        self.status, self.body = status, body


class WebSocket:
    def __init__(self, host: str, path: str, timeout: float = CONNECT_S) -> None:
        name, port = host.rsplit(":", 1)
        raw = socket.create_connection((name, int(port)), timeout)
        self.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=name)
        self.f, self.wlock = self.sock.makefile("rb"), threading.Lock()
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall(
            (
                f"GET {path} HTTP/1.1\r\nHost: {host}\r\n"
                "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
            ).encode()
        )
        first = self.f.readline().split()
        if len(first) < 2 or not first[1].isdigit():  # 응답 없이 끊겼다
            self.sock.close()
            raise ConnectionError("응답 없음")
        status = int(first[1])
        heads = {}
        while line := self.f.readline().strip():
            k, _, v = line.decode("latin-1").partition(":")
            heads[k.strip().lower()] = v.strip()
        if status != 101:
            body = self.f.read(min(int(heads.get("content-length", 0) or 0), 4096))
            self.sock.close()
            raise HandshakeError(status, body.decode("utf-8", "replace"))
        # 두 스레드가 함께 쓰는 TLS 소켓에 시간 제한을 걸면 보내기와 받기가 겹칠 때
        # 멀쩡한 연결이 오류를 낸다. 제한은 watch()가 본다
        self.sock.settimeout(None)
        self.dead = False
        self.asked: float | None = None  # 보냈는데 아직 답이 없는 첫 때
        self.sending: float | None = None  # 지금 보내기를 시작한 때

    def watch(self, done: threading.Event) -> None:
        """done이 될 때까지 멈춤을 지켜본다.

        보낸 소리에 답이 없거나 보내기가 막힌 지 SILENT_S가 지나면
        연결을 끊어 두 스레드를 깨운다.
        """
        while not done.wait(0.1):
            if any(t and time.monotonic() - t > SILENT_S for t in (self.asked, self.sending)):
                self.dead = True
                return self.close()

    def send(self, data: bytes, op: int = 2) -> None:
        mask = os.urandom(4)
        n = len(data)
        head = bytes([0x80 | op]) + (
            bytes([0x80 | n])
            if n < 126
            else bytes([0x80 | 126]) + struct.pack(">H", n)
            if n < 65536
            else bytes([0x80 | 127]) + struct.pack(">Q", n)
        )
        body = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        with self.wlock:
            self.sending = time.monotonic()
            self.asked = self.asked or self.sending
            try:
                self.sock.sendall(head + mask + body)
            finally:
                self.sending = None

    def recv(self) -> tuple[int, bytes]:
        """다음 메시지 (op, 내용). 서버가 닫으면 (8, b'')."""
        parts, op = [], None
        while True:
            h = self.f.read(2)
            if len(h) < 2:
                return 8, b""
            self.asked = None
            n = h[1] & 0x7F
            if n == 126:
                n = struct.unpack(">H", self.f.read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self.f.read(8))[0]
            mask = self.f.read(4) if h[1] & 0x80 else None
            data = self.f.read(n)
            if mask:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            kind = h[0] & 0x0F
            if kind == 9:
                self.send(data, 10)
                continue
            if kind == 10:
                continue
            if kind == 8:
                return 8, data
            op = op if kind == 0 else kind
            parts.append(data)
            if h[0] & 0x80:
                return op, b"".join(parts)

    @staticmethod
    def _quietly(what: str, step: Callable[[], object]) -> None:
        """닫는 한 단계. 이미 끊긴 연결이면 오류가 나는 것이 보통이라 디버그 로그만 남긴다."""
        try:
            step()
        except OSError as e:
            log.debug("연결을 닫다가 난 오류(%s): %s", what, type(e).__name__)

    def close(self) -> None:
        """닫는다고 알리고 끊는다. 받는 스레드가 깨어나 release()로 소켓을 놓아준다.

        답이 없는 연결(dead)에는 알리지 않는다: 또 막힌다.
        """
        if not self.dead:
            self._quietly("알림", lambda: self.send(b"", 8))
        self._quietly("끊기", lambda: self.sock.shutdown(socket.SHUT_RDWR))
        # 상대도 멈췄으면 윈도우의 shutdown은 막힌 보내기와 받기를 깨우지 못한다.
        # 읽기용 파일이 열려 있어도 소켓을 바로 닫는다
        if self.dead:
            self._quietly("바로 닫기", lambda: socket.close(self.sock.detach()))
        self._quietly("닫기", self.sock.close)

    def release(self) -> None:
        """받는 스레드가 마지막에 부른다. 읽기용 파일까지 닫아야 운영체제가 소켓을 정리한다."""
        self.close()
        self._quietly("읽기용 파일", self.f.close)


def _kind(text: str) -> str:
    t = text.lower()
    if "expired" in t or "security token" in t or "signature" in t:
        return LOGIN
    if (
        "accessdenied" in t
        or "access denied" in t
        or "not authorized" in t
        or "unrecognizedclient" in t
        or "forbidden" in t
    ):
        return DENIED
    return NETWORK


class Connection:
    """연결 한 번. 받은 결과는 on_result, 끝나면 on_close를 받는 스레드에서 부른다."""

    def __init__(
        self,
        creds: Creds,
        on_result: OnResult,
        on_close: OnClose,
        now: dt.datetime | None = None,
    ) -> None:
        host, path = presign(creds, now or dt.datetime.now(dt.timezone.utc))
        try:
            self.ws = WebSocket(host, path)
        except HandshakeError as e:
            raise AwsError(
                _kind(e.body) if e.status in (400, 403) else DENIED if e.status == 401 else NETWORK
            ) from None
        except (OSError, ValueError):
            raise AwsError(NETWORK) from None
        self.on_result, self.on_close, self.ending = on_result, on_close, False
        done = threading.Event()
        threading.Thread(target=self._read, args=(done,), daemon=True).start()
        threading.Thread(target=self.ws.watch, args=(done,), daemon=True).start()

    def send(self, pcm: bytes) -> None:
        for i in range(0, len(pcm), PIECE):
            try:
                self.ws.send(encode_event(pcm[i : i + PIECE]))
            except OSError:
                raise AwsError(STALLED if self.ws.dead else NETWORK, i / 2 / SR) from None

    def finish(self) -> None:
        """보낼 음성이 끝났다. AWS가 남은 결과를 확정해 보내고 닫는다."""
        self.ending = True
        try:
            self.ws.send(encode_event(b""))
        except OSError as e:
            log.debug("끝 신호를 보내지 못해 연결을 닫는다: %s", type(e).__name__)
            self.ws.close()

    def abort(self) -> None:
        self.ending = True
        self.ws.close()

    def _read(self, done: threading.Event) -> None:
        why = None
        try:
            while True:
                op, data = self.ws.recv()
                if op == 8:
                    break
                heads, body = decode_event(data)
                if heads.get(":message-type") == "exception":
                    said = body[:300].decode("utf-8", "replace")
                    why = _kind(f"{heads.get(':exception-type', '')} {said}")
                    break
                if heads.get(":event-type") == "TranscriptEvent":
                    for r in json.loads(body)["Transcript"]["Results"]:
                        self.on_result(r)
        except Exception as e:
            # 어떤 오류든 끊긴 것으로 알린다: 받는 스레드가 말없이 끝나면 자막만 멈춘다.
            # 오류 글에는 자막이 들어 있을 수 있어 종류만 적는다
            log.log(
                logging.DEBUG if self.ending else logging.WARNING,
                "Transcribe 결과를 받다가 끊겼다: %s",
                type(e).__name__,
            )
            why = None if self.ending else NETWORK
        else:
            why = why or (None if self.ending else NETWORK)
        if self.ws.dead:
            why = STALLED
        self.ws.release()
        done.set()
        self.on_close(why)


class Service:
    """실제 Transcribe. 로그인 정보는 만료 2분 전까지 다시 쓴다."""

    label, place = "실제", "AWS 서울(외부 전송)"
    notice = "음성이 AWS(서울)로 전송됩니다. 보낸 음성 길이만큼 돈이 듭니다"

    def __init__(self, profile: str, get_credentials: Callable[[str], Creds] = credentials) -> None:
        self.profile, self.get, self.creds = profile, get_credentials, None

    def login(self) -> Creds:
        """로그인 정보를 준비한다. 못 읽으면 AwsError."""
        exp = (self.creds or {}).get("Expiration")
        if (
            not self.creds
            or exp
            and dt.datetime.fromisoformat(exp.replace("Z", "+00:00"))
            < dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=2)
        ):
            self.creds = self.get(self.profile)
        return self.creds

    def connect(self, on_result: OnResult, on_close: OnClose) -> Connection:
        def closed(why: str | None) -> None:
            self._forget(why)
            on_close(why)

        try:
            return Connection(self.login(), on_result, closed)
        except AwsError as e:
            self._forget(e.kind)
            raise

    def _forget(self, why: str | None) -> None:
        if why == LOGIN:  # 거절된 로그인 정보를 들고 있으면 다시 로그인해도 또 거절된다
            self.creds = None


# 줄 나누기 --------------------------------------------------------------------------------
def _join(items: list[dict[str, Any]]) -> str:
    out = ""
    for it in items:
        out += (" " if out and it["Type"] != "punctuation" else "") + it["Content"]
    return out


class Lines:
    """AWS 결과 → 완성된 줄.

    한 번 완성한 단어는 다시 내지 않고, AWS가 나중에 바꾸면 바뀐 줄 수만 센다.
    """

    # True면 문장부호로 시작하는 줄도 그대로 낸다(LC-39의 기록을 그때 규칙으로 다시 셀 때만)
    bare_punct = False

    def __init__(self, line_s: float = LINE_S) -> None:
        self.line_s, self.results, self.out, self.revised, self.n = line_s, {}, [], set(), 0
        self.stops: list[float] = []  # 줄이 나간 뒤에 온 문장 끝(마침표)의 시각. units.py가 쓴다
        self.lock = threading.Lock()

    def update(self, r: dict[str, Any], offset: float) -> None:
        with self.lock:
            items = [
                dict(it, StartTime=it["StartTime"] + offset, EndTime=it["EndTime"] + offset)
                for it in (r.get("Alternatives") or [{}])[0].get("Items", [])
            ]
            cur = self.results.setdefault(r["ResultId"], {"items": [], "done": 0, "line_of": []})
            for i, it in enumerate(items[: cur["done"]]):
                if cur["line_of"][i] and it["Content"] != cur["items"][i]["Content"]:
                    self.revised.add(cur["line_of"][i])
            if len(items) < cur["done"]:  # AWS가 줄였다: 이미 낸 단어는 그대로 두고 뒤만 받는다
                items = cur["items"][: cur["done"]]
            else:
                items = cur["items"][: cur["done"]] + items[cur["done"] :]
            cur["items"], cur["final"] = items, not r.get("IsPartial", True)
            self._commit(cur, len(items) if cur["final"] else self._sentence_end(cur))

    def tick(self, now: float) -> None:
        """규칙 3: 줄이 시작되고 3초가 지났으면 안정된 단어까지 완성한다."""
        with self.lock:
            for cur in self.results.values():
                if (
                    cur["done"] < len(cur["items"])
                    and now - cur["items"][cur["done"]]["StartTime"] >= self.line_s - 1e-6
                ):
                    self._commit(cur, self._stable_end(cur))

    def flush(self) -> None:
        """연결이 끝났는데 확정이 오지 않은 단어까지 모두 낸다."""
        with self.lock:
            for cur in self.results.values():
                self._commit(cur, len(cur["items"]))

    def take(self) -> list[tuple[float, float, str]]:
        with self.lock:
            out, self.out = self.out, []
            return out

    def take_stops(self) -> list[float]:
        with self.lock:
            out, self.stops = self.stops, []
            return out

    def partial(self) -> str:
        with self.lock:
            return " ".join(
                t for t in (_join(c["items"][c["done"] :]) for c in self.results.values()) if t
            )

    def pending_spans(self) -> list[tuple[float, float]]:
        """아직 완성하지 않은 단어의 (시작, 끝). 첫 임시 자막 지연을 잴 때 쓴다."""
        with self.lock:
            return [
                (it["StartTime"], it["EndTime"])
                for c in self.results.values()
                for it in c["items"][c["done"] :]
            ]

    def last_end(self, before: float = float("inf")) -> float | None:
        with self.lock:
            return max(
                (
                    it["EndTime"]
                    for c in self.results.values()
                    for it in c["items"][: c["done"]]
                    if it["StartTime"] < before
                ),
                default=None,
            )

    def _stable_end(self, cur: dict[str, Any]) -> int:
        k = cur["done"]
        while k < len(cur["items"]) and cur["items"][k].get("Stable"):
            k += 1
        return k

    def _sentence_end(self, cur: dict[str, Any]) -> int:
        """규칙 2: 안정된 단어 안의 마지막 문장 끝까지."""
        stable = self._stable_end(cur)
        return max(
            (
                k + 1
                for k in range(cur["done"], stable)
                if cur["items"][k]["Content"].endswith(ENDERS)
            ),
            default=cur["done"],
        )

    def _commit(self, cur: dict[str, Any], k: int) -> None:
        part = cur["items"][cur["done"] : k]
        if not part:
            return
        cur["done"] = k
        # 앞줄이 끝난 뒤에 온 마침표. 이것만으로 줄을 만들지 않는다
        while part and part[0]["Type"] == "punctuation" and not self.bare_punct:
            if part[0]["Content"] in ENDERS:
                self.stops.append(part[0]["StartTime"])
            part = part[1:]
            cur["line_of"] = cur["line_of"] + [0]
        if not part:
            return
        self.n += 1
        cur["line_of"] = cur["line_of"] + [self.n] * len(part)
        self.out.append((part[0]["StartTime"], part[-1]["EndTime"], _join(part)))


# 시연 페이지의 엔진 자리 ------------------------------------------------------------------
class Engine:
    """Session의 엔진 자리에 들어간다(streaming).

    append()는 음성을 쌓기만 하고, 작업 스레드가 pump()로 보낸다.
    일시정지하면 연결을 닫고 다음 음성이 오면 새로 연다. 시각은 받은 음성 길이로 이어 센다.
    """

    streaming, fallback, hotwords, model_name = True, "", None, "Amazon Transcribe"

    def __init__(self, service: "Service | MockService", usage: Usage) -> None:
        self.service, self.usage = service, usage
        self.label, self.device = service.label, service.place
        self.lines, self.lock = Lines(), threading.RLock()
        self.q: collections.deque[tuple[float, bytes]] = collections.deque()
        self.conn: Connection | _MockConn | None = None
        self.closing: dict[Any, tuple[float, float]] = {}  # 끝 신호를 보낸 연결 → (시작, 끝)
        self.pos, self.sent_s, self.reconnects = 0.0, 0.0, 0
        self.error, self.notices = "", []
        self.gaps: list[list[float]] = []
        self.lost: str | None = None  # 끊긴 이유
        self.opened = 0.0  # 지금 연결이 시작된 시각

    def reset(self) -> None:
        pass

    def set_min_silence(self, sec: float) -> None:
        pass

    def append(self, pcm: bytes) -> None:
        self.q.append((self.pos, pcm))
        self.pos += len(pcm) // 2 / SR

    def pause(self) -> None:
        """일시정지: 연결을 닫는다. 멈춘 동안에는 보내지 않는다."""
        with self.lock:
            if self.conn:
                conn, self.conn = self.conn, None
                self.closing[conn] = self.opened, self.q[0][0] if self.q else self.pos
                conn.finish()

    def _gap(self, s: float, e: float) -> None:
        if e - s > 1e-6:
            if self.gaps and s - self.gaps[-1][1] <= 1e-6:
                self.gaps[-1][1] = e
            else:
                self.gaps.append([s, e])

    def _lost_gap(self, at: float, opened: float | None = None) -> None:
        """끊긴 연결에서 받은 말을 모두 내고, 그 뒤부터 at까지를 빠진 구간으로 남긴다.

        받은 말이 없으면 연결 시작부터다.
        """
        self.lines.flush()
        self._gap(
            max(self.lines.last_end(at) or 0.0, self.opened if opened is None else opened), at
        )

    def _stop(self, kind: str, at: float) -> None:
        """받아쓰기를 멈춘다. 연결도 닫고, 이 뒤에 오는 연결 종료는 무시한다.

        보낸 음성의 남은 자막은 받는다.
        """
        with self.lock:
            lost, self.lost = self.lost, None
            self.error = kind
            self.pause()
        if lost:
            self._lost_gap(at)
        self.usage.flush()

    def _closed(self, conn: "Connection | _MockConn | None", why: str | None) -> None:
        """받는 스레드에서 불린다."""
        with self.lock:
            span = self.closing.pop(conn, None)
            if span and why == STALLED:  # 끝 신호에도 답이 없었다: 마지막 말을 못 받았다
                self._lost_gap(span[1], span[0])
            if conn is not self.conn:
                return
            self.conn = None
            if why:
                self.lost = why

    def _open(self, at: float) -> "Connection | _MockConn":
        """CONNECT_S 안에 연결한다.

        주소 찾기처럼 시간 제한을 걸 수 없는 단계가 있어 따로 돌리고, 늦게 된 연결은 버린다.
        """
        conn = error = None
        done, late, lock = threading.Event(), False, threading.Lock()

        def on_close(why: str | None) -> None:
            if not late:
                self._closed(conn, why)

        def run() -> None:
            nonlocal conn, error
            try:
                conn = self.service.connect(lambda r: self.lines.update(r, at), on_close)
            except Exception as e:
                error = e
            with lock:
                done.set()
                if late and conn:
                    conn.abort()
                elif late:
                    log.debug("늦게 끝난 연결의 오류: %s", type(error).__name__)

        threading.Thread(target=run, daemon=True).start()
        done.wait(CONNECT_S)
        with lock:
            late = not done.is_set()
        if late:
            raise AwsError(NETWORK)
        if error:
            raise error
        return conn

    def pump(self, now: float) -> list[str]:
        """쌓인 음성을 보낸다. 반환: 새 알림 목록."""
        while self.q:
            at, pcm = self.q.popleft()
            sec = len(pcm) // 2 / SR
            with self.lock:
                lost, self.lost = self.lost, None
                if lost:
                    self.conn = None
            if lost:
                self._lost_gap(at)
                if lost != NETWORK or self.reconnects:
                    self._stop(lost, at)
                else:
                    self.notices.append("AWS와의 연결이 끊겨 한 번 다시 연결합니다")
            if not self.error and (why := self.usage.blocked(sec)):
                self._stop(why, at)
            if self.error:
                self._gap(at, at + sec)
                continue
            with self.lock:
                conn, just_lost = self.conn, self.lost
            if just_lost:  # 위에서 확인한 뒤에 끊겼다: 처음부터 다시 해 빠진 구간을 남긴다
                self.q.appendleft((at, pcm))
                continue
            try:
                if conn is None:
                    if lost:
                        self.reconnects += 1
                    self.opened = at
                    try:
                        conn = self._open(at)
                    except AwsError as e:
                        if e.kind != NETWORK or self.reconnects:
                            raise
                        self.reconnects += 1
                        conn = self._open(at)
                    with self.lock:
                        self.conn = conn
            except AwsError as e:
                self._stop(e.kind, at)
                self._gap(at, at + sec)
                continue
            try:
                conn.send(pcm)
            except AwsError as e:
                # 보내는 도중 끊겼다: 보낸 만큼 세고, 나머지는 다시 연결해 보낸다
                sec = e.sent_s
                self.q.appendleft((at + sec, pcm[round(sec * SR) * 2 :]))
                self._drop(conn, e.kind)
            self.sent_s += sec
            if sec:
                self.usage.add(sec)
        self.lines.tick(now)
        out, self.notices = self.notices, []
        return out

    def _drop(self, conn: "Connection | _MockConn", kind: str) -> None:
        """보내기에 실패한 연결을 버린다.

        끊긴 이유(로그인 만료 등)는 받는 스레드가 알려 주므로 잠깐 기다린다.
        """
        end = time.monotonic() + 0.5
        while conn is self.conn and time.monotonic() < end:
            time.sleep(0.01)
        with self.lock:
            self.lost, self.conn = self.lost or kind, None
        conn.abort()

    def finish(self, wait: float = 5.0) -> None:
        """재생 끝: 연결을 닫고 남은 확정을 기다린 뒤 남은 단어를 모두 낸다."""
        self.pause()
        t0 = time.monotonic()
        with self.lock:
            lost, self.lost = self.lost, None
        if lost:
            self._lost_gap(self.pos)
        while self.closing and time.monotonic() - t0 < wait:
            time.sleep(0.05)
        with self.lock:
            left, self.closing = self.closing, {}
        for c, (opened, end) in left.items():  # 끝 신호에 답이 없는 연결
            c.abort()
            self._lost_gap(end, opened)
        self.lines.flush()
        self.usage.flush()

    def stats(self) -> dict[str, Any]:
        return {
            "engine": "Transcribe",
            "sent_s": round(self.sent_s, 1),
            "usd": round(self.sent_s * self.usage.rate, 4),
            "revised_lines": len(self.lines.revised),
            "reconnects": self.reconnects,
            "error": self.error or "없음",
            "gaps": [[round(s, 1), round(e, 1)] for s, e in self.gaps],
            "gap_s": round(sum(e - s for s, e in self.gaps), 1),
        }


# 모의 Transcribe(자동 테스트와 모의 모드). AWS를 부르지 않는다 -----------------------------------
class MockService:
    """보낸 음성 word_s초마다 단어 하나를 들은 것으로 친다. 단어 끝에서 stable_s초가 지나면 '안정'.

    final_s초마다(None이면 연결이 끝날 때만) 확정한다: 쉬지 않고 말하는 방송을 흉내 낸다.
    words: 들은 것으로 칠 단어를 차례로 돌려 쓴다(없으면 모의1, 모의2, …).
    fail: 연결할 때마다 하나씩 꺼내 쓰는 오류 종류(None이면 연결됨).
    drops: 연결마다 하나씩 꺼내 쓰는 (이만큼 보낸 뒤, 끊긴 이유).
    실제 연결처럼 0.1초씩 보내므로 소리 조각 가운데에서도 끊긴다.
    """

    label, place = "모의", "모의(외부 전송 없음)"
    login_error = ""  # 로그인하지 않은 상황을 흉내 낼 때 오류 종류를 넣는다
    notice = "모의 Transcribe: 음성을 밖으로 보내지 않습니다. 금액은 모의 기록 파일에만 셉니다"

    def __init__(
        self,
        word_s: float = 0.4,
        stable_s: float = 1.5,
        final_s: float | None = None,
        punct_every: int = 0,
        fail: Iterable[str | None] = (),
        drops: Iterable[tuple[float, str]] = (),
        words: Iterable[str] = (),
    ) -> None:
        self.word_s, self.stable_s = word_s, stable_s
        self.final_s, self.punct = final_s, punct_every
        self.words = list(words)
        self.fail, self.drops, self.connects, self.sent = list(fail), list(drops), 0, 0.0

    def login(self) -> None:
        if self.login_error:
            raise AwsError(self.login_error)

    def connect(self, on_result: OnResult, on_close: OnClose) -> "_MockConn":
        self.connects += 1
        kind = self.fail.pop(0) if self.fail else None
        if kind:
            raise AwsError(kind)
        return _MockConn(self, on_result, on_close, self.drops.pop(0) if self.drops else None)


class _MockConn:
    def __init__(
        self,
        svc: MockService,
        on_result: OnResult,
        on_close: OnClose,
        drop: tuple[float, str] | None,
    ) -> None:
        self.svc, self.on_result, self.on_close, self.drop = svc, on_result, on_close, drop
        self.t, self.base, self.rid, self.alive = 0.0, 0, 0, True

    def _word(self, i: int) -> dict[str, Any]:
        s = i * self.svc.word_s
        w = self.svc.words
        text = (w[i % len(w)] if w else f"모의{i + 1}") + (
            "." if self.svc.punct and (i + 1) % self.svc.punct == 0 else ""
        )
        return {
            "StartTime": s,
            "EndTime": s + self.svc.word_s * 0.9,
            "Content": text,
            "Type": "pronunciation",
        }

    def _emit(self, final: bool) -> None:
        n = int(self.t / self.svc.word_s + 1e-9)
        items = [
            dict(
                self._word(i),
                Stable=final or self.t - self._word(i)["EndTime"] >= self.svc.stable_s,
            )
            for i in range(self.base, n)
        ]
        if items:
            self.on_result(
                {
                    "ResultId": f"r{id(self)}-{self.rid}",
                    "IsPartial": not final,
                    "Alternatives": [{"Items": items}],
                }
            )
        if final:
            self.base, self.rid = n, self.rid + 1

    def send(self, pcm: bytes) -> None:
        for i in range(0, len(pcm), PIECE):
            if not self.alive:
                raise AwsError(NETWORK, i / 2 / SR)
            sec = len(pcm[i : i + PIECE]) // 2 / SR
            self.t += sec
            self.svc.sent += sec
            if self.drop and self.t >= self.drop[0] - 1e-9:
                self.alive = False
                self.on_close(self.drop[1])
        if not self.alive:
            return
        f = self.svc.final_s
        self._emit(bool(f) and self.t + 1e-9 >= (self.rid + 1) * f)

    def finish(self) -> None:
        if self.alive:
            self.alive = False
            self._emit(True)
            self.on_close(None)

    def abort(self) -> None:
        self.alive = False
