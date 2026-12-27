"""음성 파일을 실제 방송처럼 받아 적고, 걸린 말을 경고 로그로 보여 주는 시험 사이트(LC-76). 이 PC에서만 열린다.

소리, 받아 적은 글, 걸린 말은 메모리에만 두고 파일과 로그에 적지 않는다. 남기는 것은 쓴 시간뿐이다.
"""
import argparse
import asyncio
import datetime as dt
import json
import logging
import math
import subprocess
import sys
from pathlib import Path

import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE.parent / "ai-engine")]

from app import transcribe as ours  # noqa: E402
from app.usage import LIMIT, Usage, price  # noqa: E402
from audio_check import team as team_code  # noqa: E402

log = logging.getLogger("uvicorn.error")

PIECE_S = 0.1
LEAST_S = 15  # AWS는 연결 하나에 적어도 15초의 요금을 받는다
MAX_BYTES = 32_000 * 60 * 31  # 전체 상한 30분보다 조금 크게
OPT_OUT = ["aws", "organizations", "describe-effective-policy", "--policy-type", "AISERVICES_OPT_OUT_POLICY",
           "--output", "json", "--profile"]


class Problem(Exception):
    """화면에 그대로 보여 줄 까닭."""


def charged(seconds):
    return max(LEAST_S, math.ceil(seconds))


def check_opt_out(profile, run=subprocess.run):
    """음성을 AWS의 서비스 개선에 쓰지 않게 거부되어 있을 때만 지나간다."""
    try:
        p = run([*OPT_OUT, profile], capture_output=True, text=True, timeout=60)
        services = json.loads(json.loads(p.stdout)["EffectivePolicy"]["PolicyContent"])["services"]
        value = services.get("transcribe", services.get("default", {}))["opt_out_policy"]
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError, AttributeError):
        raise Problem("음성 사용 거부 설정을 확인하지 못해 보내지 않았어요. AWS 로그인이 만료됐는지 확인해 주세요.") from None
    if value != "optOut":
        raise Problem("음성 사용 거부 설정이 켜져 있지 않아 보내지 않았어요.")


def aws_opener(team, profile):
    async def open_stream():
        await asyncio.to_thread(check_opt_out, profile)
        try:
            keys = await asyncio.to_thread(ours.credentials, profile)
        except ours.AwsError:
            raise Problem("AWS 로그인이 만료됐어요. 다시 로그인한 뒤 시작해 주세요.") from None
        url = team.signed_url({**keys, "Token": keys["SessionToken"]}, dt.datetime.now(dt.UTC))
        return await team.TranscribeStream.open(url)
    return open_stream


class Site:
    def __init__(self, team, match, open_stream, usage, pace=PIECE_S):
        self.team, self.match, self.open_stream, self.usage, self.pace = team, match, open_stream, usage, pace
        self.busy = False

    def used(self):
        self.usage.blocked()  # 파일의 최신 값을 읽는다
        limit = self.usage.limit / self.usage.rate
        return {"used": self.usage.today_s(), "limit": round(limit), "rate": self.usage.rate, "least": LEAST_S,
                "broken": self.usage.broken}

    def spend(self, seconds):
        """보내기 전에 적는다. 프로그램이 갑자기 꺼져도 쓴 시간이 줄지 않는다."""
        self.usage.add(seconds)
        self.usage.flush()
        if self.usage.unsaved:
            raise Problem("쓴 시간을 저장하지 못해 멈췄어요.")

    async def run(self, pcm, stopped, tell):
        """끝난 까닭을 돌려준다: done, stopped. 끝까지 확인하지 못했으면 오류를 낸다."""
        if not pcm or len(pcm) % 2:
            raise Problem("파일에서 소리를 읽지 못했어요.")
        piece = round(self.team.BYTES_PER_S * PIECE_S)
        pcm += bytes(-len(pcm) % piece)
        need = charged(len(pcm) / self.team.BYTES_PER_S)
        if why := self.usage.blocked(need):
            raise Problem("남은 시간보다 긴 파일이라 시작하지 않았어요." if why == LIMIT else
                          "쓴 시간을 적은 파일을 읽거나 저장하지 못해 시작하지 않았어요.")
        stream = await self.open_stream()
        try:
            self.spend(LEAST_S)
            return await self.listen(stream, pcm, piece, stopped, tell)
        finally:
            await stream.close()

    async def listen(self, stream, pcm, piece, stopped, tell):
        lines, check = self.team.Lines(), team_code.Checker(self.match)
        heard, sent_all, unsure = 0.0, False, set()

        async def put(new):
            for line in new:
                kind, word = check(line.text)
                await tell(type="line", at=line.start_s, text=line.text, kind=kind, word=word)

        async def read():
            async for result in stream.results():
                # 고쳐질 수 있는 채로 남은 말이 있으면 그 말은 견주지 못한 것이다
                words = (result.get("Alternatives") or [{}])[0].get("Items")
                (unsure.add if words and result.get("IsPartial", True) else unsure.discard)(result["ResultId"])
                await put(lines.update(result))
            if not sent_all:
                raise ConnectionError("소리를 다 보내기 전에 끊겼다")

        async def send():
            nonlocal heard, sent_all
            clock = asyncio.get_running_loop().time
            start = clock()
            for n in range(len(pcm) // piece):
                await asyncio.sleep(start + (n + 1) * self.pace - clock())
                if stopped.is_set():
                    break
                if n % 10 == 0:
                    if n >= LEAST_S * 10:
                        self.spend(1)
                    await tell(type="sent", seconds=n // 10, **self.used())
                heard += PIECE_S
                await asyncio.wait_for(stream.send(pcm[n * piece:(n + 1) * piece]), self.team.SILENT_S)
                await put(lines.tick(heard))
            sent_all = True
            await stream.finish()

        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(read())
            tasks.create_task(send())
        if unsure:
            raise ConnectionError("마지막 말이 확정되지 않았다")
        return ("stopped" if stopped.is_set() else "done"), heard


def why(error):
    while isinstance(error, BaseExceptionGroup):
        error = error.exceptions[0]
    if isinstance(error, Problem):
        return str(error)
    # 오류 글에는 서명한 주소나 들은 말이 들어 있을 수 있어 종류만 적는다
    status = getattr(getattr(error, "response", None), "status_code", "")
    log.warning("받아쓰기를 마치지 못함: %s %s", type(error).__name__, status)
    return "받아쓰기가 실패하거나 도중에 끊겼어요. 인터넷과 AWS 로그인을 확인해 주세요."


def make_app(site):
    app = FastAPI(openapi_url=None)

    @app.get("/")
    def page():
        return FileResponse(HERE / "index.html", headers={"Cache-Control": "no-store"})

    @app.get("/page.mjs")
    def script():
        return FileResponse(HERE / "page.mjs", media_type="text/javascript", headers={"Cache-Control": "no-store"})

    @app.get("/used")
    def used():
        return JSONResponse(site.used())

    @app.websocket("/listen")
    async def listen(socket: WebSocket):
        # 다른 사이트의 페이지가 이 PC의 서버로 소리를 보내 돈을 쓰지 못하게 한다
        host = socket.headers.get("host", "")
        if socket.headers.get("origin") != f"http://{host}" or host.split(":")[0] != "127.0.0.1":
            return await socket.close(1008)
        await socket.accept()

        async def tell(**event):
            await socket.send_json(event)

        if site.busy:
            await tell(type="end", state="failed", why="다른 창에서 듣고 있어요. 끝난 뒤에 시작해 주세요.", **site.used())
            return await socket.close()
        site.busy = True
        tasks = []
        try:
            pcm = await socket.receive_bytes()
            stopped = asyncio.Event()

            async def work():
                try:
                    state, seconds = await site.run(pcm, stopped, tell)
                    end = {"state": state, "seconds": round(seconds, 1)}
                except Exception as error:
                    end = {"state": "failed", "why": why(error)}
                await tell(type="end", **end, **site.used())

            async def wait_stop():
                """'멈추기'는 글 하나로 온다. 페이지를 닫으면 끝난다."""
                while (await socket.receive())["type"] != "websocket.disconnect":
                    stopped.set()

            tasks = [asyncio.create_task(work()), asyncio.create_task(wait_stop())]
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        except (WebSocketDisconnect, KeyError):  # 소리를 보내기 전에 닫았거나 소리가 아닌 것을 보냈다
            pass
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            site.busy = False

    return app


def main():
    ap = argparse.ArgumentParser(description="음성 파일 시험 사이트(LC-76)")
    ap.add_argument("--team", required=True, help="팀 저장소 폴더. backend를 한 번 빌드해 둔 것")
    ap.add_argument("--sha", required=True, help="견주는 코드와 목록을 읽을 팀 저장소의 커밋")
    ap.add_argument("--aws-profile", required=True, help="이 PC의 AWS 로그인 프로필 이름")
    ap.add_argument("--port", type=int, default=8797)
    ap.add_argument("--limit", type=float, default=20, help="보낼 수 있는 시간(분)")
    ap.add_argument("--usage", default=str(HERE.parent / "private" / "audio-check.json"), help="쓴 시간을 적는 파일")
    args = ap.parse_args()
    team = team_code.transcribe(args.team, args.sha)
    match = team_code.Matcher(args.team, args.sha)
    site = Site(team, match, aws_opener(team, args.aws_profile), make_usage(args.usage, args.limit))
    try:
        uvicorn.run(make_app(site), host="127.0.0.1", port=args.port, ws_max_size=MAX_BYTES)
    finally:
        match.close()


def make_usage(path, minutes):
    """있던 금액 기록을 쓰되, 날짜로 나누지 않고 모두 더한다."""
    rate = price()["usd_per_second"]
    return Usage(path, rate, minutes * 60 * rate, today=lambda: "total")


if __name__ == "__main__":
    main()
