"""과장·욕설 분류기 시험 창(LC-112, LC-113). 이 PC에서만 열린다. 발표용 창(word_mute)과는 따로 돈다.

받아쓰기는 발표용 창의 것을 그대로 쓴다. 여기서는 말 한 줄을 욕설 목록과 분류기에 물어본다.
소리와 글은 파일과 로그에 적지 않는다.
"""
import argparse
import contextlib
import itertools
import json
import subprocess
import threading
from concurrent.futures import CancelledError, Future
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.responses import FileResponse
from pydantic import BaseModel
from starlette.middleware.trustedhost import TrustedHostMiddleware

from audio_check import team as team_code
from audio_check.server import aws_opener, make_usage
from claim_window import said as said_code
from word_mute.server import Listener, without_aws
from word_mute.server import make_app as listening_app

HERE = Path(__file__).resolve().parent
LATE_S = 1  # 이보다 늦은 답은 쓰지 않는다
PILED = 10  # 답하지 않은 물음이 이만큼 쌓이면 더 묻지 않는다


class Classifier:
    """분류기 프로그램 하나. 꺼졌거나 답이 늦으면 None을 돌려준다."""

    def __init__(self, command):
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                        text=True, encoding="utf-8")
        self.ready = self.process.stdout.readline().strip() == "ready"
        self.ids, self.waiting, self.lock = itertools.count(), {}, threading.Lock()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        for line in self.process.stdout:
            told = json.loads(line)
            self.waiting.pop(told["id"]).set_result(told["seen"])
        for answer in list(self.waiting.values()):
            answer.cancel()

    def __call__(self, lines, chat=False):
        with self.lock:
            if not self.ready or self.process.poll() is not None or len(self.waiting) >= PILED:
                return None
            n, answer = next(self.ids), Future()
            self.waiting[n] = answer
            try:
                self.process.stdin.write(json.dumps({"id": n, "lines": lines, "chat": chat}) + "\n")
                self.process.stdin.flush()
            except OSError:
                return None
        try:
            return answer.result(LATE_S)
        except (TimeoutError, CancelledError):
            return None

    def close(self):
        self.process.kill()
        self.process.wait(5)
        self.reader.join(5)
        self.process.stdout.close()
        with contextlib.suppress(OSError):  # 못 보낸 글이 남아 있으면 오류가 난다
            self.process.stdin.close()


class Said(BaseModel):
    lines: list[str]  # 앞줄들과 이번 줄
    chat: bool = False


def make_app(listener, listed, classify):
    """listed(줄들)는 마지막 줄이 욕설 목록이나 지정어에 걸린 까닭들과 소리를 끌 말인가를, classify(줄들, 채팅인가)는 분류기의 답이나 None을 돌려준다."""
    app = FastAPI(openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1"])
    one = threading.Lock()  # 목록 프로그램은 한 번에 하나만 답한다

    @app.post("/list")
    def look_up(said: Said):
        with one:
            return listed(said.lines)

    @app.post("/look")
    def look(said: Said):
        return {"seen": classify(said.lines, said.chat)}

    def page(name, kind):
        return lambda: FileResponse(HERE / name, media_type=kind, headers={"Cache-Control": "no-store"})
    for path, name, kind in (("/", "index.html", "text/html"), ("/page.mjs", "page.mjs", "text/javascript"),
                             ("/rules.mjs", "rules.mjs", "text/javascript")):
        app.get(path)(page(name, kind))
    app.mount("/", listening_app(listener))  # 나머지(/listen, /used, /worklet.js)는 발표용 창과 같다
    return app


def main():
    ap = argparse.ArgumentParser(description="과장·욕설 분류기 시험 창(LC-113)")
    ap.add_argument("--team", required=True, help="팀 저장소 폴더")
    ap.add_argument("--sha", required=True, help="받아쓰기 연결과 욕설 목록을 읽을 팀 저장소의 커밋")
    ap.add_argument("--python", required=True, help="분류기를 돌릴 파이썬")
    ap.add_argument("--speech", required=True, help="분류기 폴더")
    ap.add_argument("--run", required=True, help="모델 폴더 이름")
    ap.add_argument("--aws-profile", help="이 PC의 AWS 로그인 프로필 이름. 없으면 받아쓰기 없이 연다")
    ap.add_argument("--port", type=int, default=8798)
    ap.add_argument("--limit", type=float, default=30, help="받아쓰기에 보낼 수 있는 시간(분)")
    ap.add_argument("--usage", default=str(HERE.parent / "private" / "claim-window.json"), help="쓴 시간을 적는 파일")
    args = ap.parse_args()
    team = team_code.transcribe(args.team, args.sha)
    open_stream = aws_opener(team, args.aws_profile) if args.aws_profile else without_aws
    print("분류기를 켜는 중이에요", flush=True)
    match = team_code.Matcher(args.team, args.sha)
    classifier = Classifier([args.python, "-X", "utf8", str(HERE / "classify.py"), args.speech, args.run])
    print("" if classifier.ready else "분류기가 켜지지 않았어요. 목록에 있는 욕설만 걸어요.", flush=True)
    app = make_app(Listener(team, open_stream, make_usage(args.usage, args.limit)), said_code.listed(match, said_code.load(Path(args.speech) / said_code.WORDS)), classifier)
    print(f"http://127.0.0.1:{args.port}/ 을 Chrome이나 Edge로 여세요. 끄려면 Ctrl+C", flush=True)
    try:
        uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False, log_level="warning")
    finally:
        classifier.close()
        match.close()


if __name__ == "__main__":
    main()
