"""음성 파일을 실제 속도로 엔진에 보낸다(LC-46). 브라우저와 티켓을 발급하는 백엔드를 대신한다.

    python -m devtools.send_audio 소리.wav --broadcast 42     # ai-engine/에서

16kHz 16비트 단일 채널 WAV만 받는다. 연결할 때마다 1회용 티켓을 Redis에 넣는다.
Redis 주소와 비밀번호는 엔진과 같은 환경변수에서 읽는다.
연결이 끊기면 같은 sessionId와 capturedAt으로 다시 잇고, 끊긴 동안의 소리는 순번만 넘긴다.
"""

import argparse
import datetime as dt
import json
import secrets
import sys
import time
import uuid
import wave

from redis import Redis
from websockets.exceptions import ConnectionClosed, InvalidHandshake
from websockets.sync.client import ClientConnection, connect

from app.events import utc
from app.hub import TICKET, Settings
from app.outbox import connect as connect_redis
from app.transcribe import PIECE, SR

STEP = 0.1  # 조각 하나의 길이(초)
REFUSED = 1008
TICKET_S = 60


def pieces(path: str) -> list[bytes]:
    with wave.open(path, "rb") as w:
        if (w.getframerate(), w.getsampwidth(), w.getnchannels()) != (SR, 2, 1):
            raise SystemExit("16kHz 16비트 단일 채널 WAV가 아니다")
        pcm = w.readframes(w.getnframes())
    return [pcm[i : i + PIECE].ljust(PIECE, b"\0") for i in range(0, len(pcm), PIECE)]


def ticket(redis: Redis, hello: dict[str, str]) -> str:
    """백엔드처럼 60초짜리 1회용 티켓을 발급한다."""
    made = secrets.token_urlsafe(24)
    value = {"broadcastId": hello["broadcastId"], "broadcastSessionId": hello["sessionId"]}
    redis.set(TICKET + made, json.dumps(value), ex=TICKET_S)
    return made


def send(url: str, hello: dict[str, str], audio: list[bytes], redis: Redis) -> int:
    """다 보내면 0, 엔진이 거절하면 1."""
    start, ws, sent = time.monotonic(), None, 0
    hello = hello | {"capturedAt": utc(dt.datetime.now(dt.UTC))}
    for seq, pcm in enumerate(audio):
        # 브라우저처럼 그 0.1초가 지난 뒤에 보낸다
        due = start + (seq + 1) * STEP
        time.sleep(max(0.0, due - time.monotonic()))
        if ws is None and time.monotonic() - due > STEP:
            continue  # 끊긴 동안 지나간 소리는 보내지 않는다
        try:
            if ws is None:
                ws = open_ws(url, hello | {"token": ticket(redis, hello)})
                print(f"{seq * STEP:.1f}초: 연결", flush=True)
            ws.send(seq.to_bytes(4, "big") + pcm)
            sent += 1
        except (OSError, InvalidHandshake, ConnectionClosed) as e:
            if isinstance(e, ConnectionClosed) and e.rcvd and e.rcvd.code == REFUSED:
                print("엔진이 연결을 거절했다", file=sys.stderr)
                return 1
            print(f"{seq * STEP:.1f}초: 끊김 {type(e).__name__}", flush=True)
            ws = None
    if ws:
        ws.send(json.dumps({"type": "end"}))
        ws.close()
    print(f"조각 {sent}/{len(audio)}개를 보냈다")
    return 0 if ws else 1


def open_ws(url: str, hello: dict[str, str]) -> ClientConnection:
    ws = connect(url, open_timeout=2, proxy=None, legacy=True)
    ws.send(json.dumps(hello))
    return ws


def main() -> int:
    ap = argparse.ArgumentParser(description="음성 파일을 실제 속도로 엔진에 보낸다")
    ap.add_argument("wav")
    ap.add_argument("--url", default="ws://127.0.0.1:8000/stt-ws")
    ap.add_argument("--broadcast", default="42")
    ap.add_argument("--session", default="", help="안 주면 새로 만든다")
    args = ap.parse_args()
    hello = {
        "broadcastId": args.broadcast,
        "sessionId": args.session or f"sess-{args.broadcast}-{uuid.uuid4().hex[:8]}",
    }
    print(f"{hello['broadcastId']} {hello['sessionId']}", flush=True)
    s = Settings.from_env()
    redis = connect_redis(s.redis_host, s.redis_port, s.redis_password, s.redis_ssl)
    return send(args.url, hello, pieces(args.wav), redis)


if __name__ == "__main__":
    sys.exit(main())
