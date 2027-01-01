"""지정 단어가 나오면 소리를 끄는 것을 보여 주는 발표용 창(LC-108, LC-109). 이 PC에서만 열린다.

걸린 말을 찾고 소리를 끄는 것은 화면(rules.mjs)이 하고, 여기서는 마이크 소리를 Transcribe에 보내 받은 글을 돌려준다.
소리와 글은 파일과 로그에 적지 않는다. 남기는 것은 쓴 시간뿐이다.
"""
import argparse
import asyncio
from pathlib import Path

import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse

from audio_check import team as team_code
from audio_check.server import LEAST_S, Problem, aws_opener, make_usage, why

HERE = Path(__file__).resolve().parent
LONGEST_S = 300  # 시작을 한 번 누르면 듣는 시간
QUIET_S = 5  # 화면에서 이만큼 소리가 오지 않으면 끊는다
FILES = {"": "index.html", "page.mjs": "page.mjs", "rules.mjs": "rules.mjs", "worklet.js": "worklet.js"}


class Listener:
    """받아쓰기 하나. 보낸 시간은 보내기 전에 적어, 갑자기 꺼져도 쓴 시간이 줄지 않는다."""

    def __init__(self, team, open_stream, usage, longest=LONGEST_S):
        self.team, self.open_stream, self.usage, self.longest = team, open_stream, usage, longest
        self.busy = False

    def used(self):
        self.usage.blocked()  # 파일의 최신 값을 읽는다
        return {"used": self.usage.today_s(), "limit": round(self.usage.limit / self.usage.rate), "rate": self.usage.rate}

    def spend(self, seconds):
        if self.usage.blocked(seconds):
            raise Problem("쓸 수 있는 받아쓰기 시간을 다 썼어요.")
        self.usage.add(seconds)
        self.usage.flush()
        if self.usage.unsaved:
            raise Problem("쓴 시간을 저장하지 못해 멈췄어요.")

    async def run(self, receive, tell):
        """receive가 주는 소리를 끝까지 듣는다. 화면이 닫히면 receive가 오류를 낸다."""
        if self.usage.blocked(LEAST_S):
            raise Problem("쓸 수 있는 받아쓰기 시간을 다 썼어요.")
        stream = await self.open_stream()
        lines, heard, spent = self.team.Lines(), 0.0, LEAST_S

        async def put(new):
            for line in new:
                await tell(type="line", at=line.start_s, text=line.text)

        async def read():
            async for result in stream.results():
                await put(lines.update(result))
            raise ConnectionError("받아쓰기가 먼저 끝났다")

        async def send():
            nonlocal heard, spent
            while heard < self.longest:
                piece = await asyncio.wait_for(receive(), QUIET_S)
                heard += len(piece) / self.team.BYTES_PER_S
                if heard > spent:
                    self.spend(1)
                    spent += 1
                await asyncio.wait_for(stream.send(piece), self.team.SILENT_S)
                await put(lines.tick(heard))

        try:
            self.spend(LEAST_S)
            await tell(type="ready", **self.used())
            tasks = [asyncio.create_task(read()), asyncio.create_task(send())]
            try:
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in tasks:
                    if task.done():
                        task.result()
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            await stream.close()
        raise Problem(f"{self.longest // 60}분이 지나 받아쓰기를 멈췄어요. 이어서 하려면 다시 듣기를 눌러 주세요.")


async def without_aws():
    raise Problem("받아쓰기 없이 연 창이에요.")


def make_app(listener):
    app = FastAPI(openapi_url=None)

    @app.get("/used")
    def used():
        return JSONResponse(listener.used())

    @app.get("/")
    @app.get("/{name}")
    def page(name: str = ""):
        if name not in FILES:
            return JSONResponse({}, 404)
        kind = "text/html" if not name else "text/javascript"
        return FileResponse(HERE / FILES[name], media_type=kind, headers={"Cache-Control": "no-store"})

    @app.websocket("/listen")
    async def listen(socket: WebSocket):
        # 다른 사이트의 페이지가 이 PC의 서버로 소리를 보내 돈을 쓰지 못하게 한다
        host = socket.headers.get("host", "")
        if socket.headers.get("origin") != f"http://{host}" or host.split(":")[0] != "127.0.0.1":
            return await socket.close(1008)
        await socket.accept()

        async def tell(**event):
            await socket.send_json(event)

        if listener.busy:
            await tell(type="end", why="다른 창에서 듣고 있어요. 그 창을 닫고 다시 듣기를 눌러 주세요.", **listener.used())
            return await socket.close()
        listener.busy = True
        try:
            await listener.run(socket.receive_bytes, tell)
        except WebSocketDisconnect:
            pass
        except Exception as error:
            try:
                await tell(type="end", why=why(error), **listener.used())
                await socket.close()
            except (WebSocketDisconnect, RuntimeError):  # 화면이 먼저 닫혔다
                pass
        finally:
            listener.busy = False

    return app


def main():
    ap = argparse.ArgumentParser(description="지정 단어 음소거 발표용 창(LC-109)")
    ap.add_argument("--team", required=True, help="팀 저장소 폴더")
    ap.add_argument("--sha", required=True, help="받아쓰기 연결을 읽을 팀 저장소의 커밋")
    ap.add_argument("--aws-profile", help="이 PC의 AWS 로그인 프로필 이름. 없으면 받아쓰기 없이 연다")
    ap.add_argument("--port", type=int, default=8799)
    ap.add_argument("--limit", type=float, default=60, help="받아쓰기에 보낼 수 있는 시간(분)")
    ap.add_argument("--usage", default=str(HERE.parent / "private" / "word-mute.json"), help="쓴 시간을 적는 파일")
    args = ap.parse_args()
    team = team_code.transcribe(args.team, args.sha)
    open_stream = aws_opener(team, args.aws_profile) if args.aws_profile else without_aws
    listener = Listener(team, open_stream, make_usage(args.usage, args.limit))
    print(f"http://127.0.0.1:{args.port}/ 을 Chrome이나 Edge로 여세요. 끄려면 Ctrl+C", flush=True)
    uvicorn.run(make_app(listener), host="127.0.0.1", port=args.port, access_log=False, log_level="warning")


if __name__ == "__main__":
    main()
