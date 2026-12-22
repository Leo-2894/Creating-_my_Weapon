"""AI 엔진 서버(LC-44, LC-46, LC-47): 헬스체크와 음성 연결 /stt-ws.

연결 형식은 docs/api/ai-engine-v0.md를 따른다.
"""

import asyncio
import json
import logging
import os
import platform
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from pydantic import ValidationError

from .broadcast import Broadcast, Hello
from .hub import Hub, Refused, Settings
from .transcribe import PIECE

log = logging.getLogger(__name__)

HELLO_S = 5.0  # 첫 메시지를 기다리는 시간
MAX_MESSAGE = 64 * 1024
# WebSocket 닫는 이유(RFC 6455): 정상, 약속과 다름
DONE, WRONG = 1000, 1008


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    app.state.hub = hub = app.state.hub or Hub(Settings.from_env())
    if not hub.settings.token:
        log.warning("ENGINE_TOKEN이 비어 있어 음성 연결을 모두 거절한다")
    yield
    await asyncio.to_thread(hub.close)
    app.state.hub = None


app = FastAPI(title="AI 엔진", lifespan=lifespan)
app.state.hub = None


@app.get("/health")
@app.get("/stt-health")
def build_health_payload() -> dict[str, object]:
    """로드밸런서와 컨테이너의 헬스체크. 켜져 있으면 늘 200이고 상태는 내용에 적는다."""
    hub: Hub | None = app.state.hub
    return {
        "status": "ok",
        "service": "ai-engine",
        "python": platform.python_version(),
        **(hub.health() if hub else {"analysis": "STOPPED"}),
    }


@app.websocket("/stt-ws")
async def stt_ws(ws: WebSocket) -> None:
    await ws.accept()
    try:
        broadcast = await _hello(ws)
        if not broadcast:
            await ws.close(WRONG)
            return
        await ws.close(await _listen(ws, broadcast))
    except WebSocketDisconnect:
        log.info("음성 연결이 끊겼다")


async def _hello(ws: WebSocket) -> Broadcast | None:
    """첫 메시지를 확인한다. 거절한 이유는 로그에만 적고, 받은 내용은 적지 않는다."""
    hub: Hub = app.state.hub
    try:
        first = await asyncio.wait_for(ws.receive_text(), HELLO_S)
        hello = Hello.model_validate_json(first)
    except (TimeoutError, KeyError, ValidationError) as e:
        log.warning("음성 연결 거절: 첫 메시지 %s", type(e).__name__)
        return None
    if not hub.allowed(hello.token):
        log.warning("음성 연결 거절: 토큰")
        return None
    try:
        return hub.open(hello)
    except Refused as e:
        log.warning("음성 연결 거절: %r %s", hello.sessionId, e)
        return None


async def _listen(ws: WebSocket, broadcast: Broadcast) -> int:
    """끝날 때까지 음성을 넘긴다. 반환: 닫는 이유."""
    while True:
        m = await ws.receive()
        if m["type"] == "websocket.disconnect":
            raise WebSocketDisconnect(m["code"])
        data, text = m.get("bytes"), m.get("text")
        if data is not None and len(data) == 4 + PIECE:
            broadcast.feed(int.from_bytes(data[:4], "big"), data[4:])
        elif text is not None and _is_end(text):
            broadcast.end()
            return DONE
        else:
            log.warning("형식이 다른 메시지라 연결을 닫는다: %r", broadcast.session)
            return WRONG


def _is_end(text: str) -> bool:
    try:
        return json.loads(text) == {"type": "end"}
    except ValueError:
        return False


def run() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=int(os.environ.get("AI_ENGINE_PORT", "8000")),
        access_log=False,
        ws_max_size=MAX_MESSAGE,
    )


if __name__ == "__main__":
    run()
