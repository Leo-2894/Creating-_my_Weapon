"""이름을 가리고 듣는 페이지(LC-127). make.py로 만든 소리를 대사마다 섞어 들려주고, 다 고른 뒤에만 이름을 알려 준다.

python tools/voices/hear.py          # http://127.0.0.1:8786
섞은 순서와 고른 것은 private/voice84/hear/에 남는다. 다시 켜도 이어서 고른다.
"""
import json
import random
import secrets
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
LETTERS, KEEP = "가나다", "지금 것 그대로 (Supertonic 3)"
NAMES = {"supertonic": "Supertonic 3 (지금 목소리)", "qwen17": "Qwen3-TTS 1.7B, Sohee", "zunda": "Voiceger:Zundamon"}


def level(wave, rate):
    """앞뒤의 조용한 부분을 자르고, 말하는 동안의 크기를 -20dB로 맞춘다."""
    import numpy as np
    loud = np.flatnonzero(np.abs(wave) > 0.02 * np.abs(wave).max())
    wave = wave[max(0, loud[0] - rate // 20):loud[-1] + rate // 5]
    step = rate // 20
    power = np.array([np.mean(wave[i:i + step] ** 2) for i in range(0, len(wave), step)])
    wave = wave * 0.1 / np.sqrt(power[power > power.max() / 1000].mean())
    return np.clip(wave, -0.98, 0.98)


def usual(seconds):
    """들려줄 번호: 가장 짧은 것보다 1.5배 넘게 길면 말이 끝나지 않고 늘어진 것이므로 건너뛴다."""
    return next(i for i, s in enumerate(seconds) if s <= 1.5 * min(seconds))


def mix(lines, voices, old=None):
    """대사마다 글자와 목소리를 새로 짝짓는다. 이미 섞은 것이 지금의 목소리와 맞으면 그대로 쓴다."""
    if old and all(sorted(c["voice"] for c in old.get(x["id"], {}).values()) == sorted(voices) for x in lines):
        return old
    return {x["id"]: {k: {"voice": v, "file": secrets.token_hex(8)} for k, v in zip(LETTERS, random.sample(voices, len(voices)), strict=False)} for x in lines}


class Test:
    def __init__(self, lines, order, picks):
        self.lines, self.order, self.picks = lines, order, picks

    def view(self):
        """페이지에 넘기는 것. 다 고르기 전에는 어느 글자가 누구인지 들어 있지 않다."""
        voices = sorted({c["voice"] for c in self.order[self.lines[0]["id"]].values()}, key=lambda v: NAMES[v])
        out = {"voices": [NAMES[v] for v in voices], "picks": self.picks,
               "lines": [{"id": x["id"], "name": x["name"], "text": x["text"], "clips": {k: f"/clip/{c['file']}" for k, c in self.order[x["id"]].items()}} for x in self.lines]}
        if all(x["id"] in self.picks["best"] for x in self.lines):
            who = {x["id"]: {k: NAMES[c["voice"]] for k, c in self.order[x["id"]].items()} for x in self.lines}
            won = [who[i][k] for i, k in self.picks["best"].items()]
            out["result"] = {"who": who, "count": sorted(((n, won.count(n)) for n in out["voices"]), key=lambda r: -r[1]), "choices": [*(n for n in out["voices"] if n != NAMES["supertonic"]), KEEP]}
        return out

    def pick(self, got):
        """고른 것을 받는다. 이름을 본 뒤에는 대사마다의 선택을 바꾸지 못한다."""
        line, letter, seen = got.get("line"), got.get("best"), "result" in self.view()
        if "final" in got:
            if not seen or got["final"] not in self.view()["result"]["choices"]:
                raise ValueError("final")
            self.picks["final"] = got["final"]
        elif seen or line not in self.order or letter not in self.order[line]:
            raise ValueError("pick")
        else:
            self.picks["best"][line] = letter
        return self.view()


def serve(port):
    import soundfile as sf
    base = ROOT / "private/voice84"
    hear = base / "hear"
    hear.mkdir(parents=True, exist_ok=True)
    lines = json.loads((HERE / "lines.json").read_text("utf-8"))
    voices = [v for v in NAMES if all((base / f"out/{v}/{x['id']}-0.wav").exists() for x in lines)]

    def kept(name, empty):
        return json.loads((hear / name).read_text("utf-8")) if (hear / name).exists() else empty

    def keep(name, what):
        (hear / name).write_text(json.dumps(what, ensure_ascii=False, indent=1), "utf-8")
    old = kept("order.json", None)
    order = mix(lines, voices, old)
    test = Test(lines, order, kept("picks.json", {"best": {}}) if order is old else {"best": {}})  # 다시 섞었으면 고른 것도 처음부터
    keep("order.json", order)
    keep("picks.json", test.picks)
    for x in lines:
        for c in order[x["id"]].values():
            takes = sorted((base / f"out/{c['voice']}").glob(f"{x['id']}-?.wav"))
            wave, rate = sf.read(takes[usual([sf.info(t).duration for t in takes])], dtype="float32")
            sf.write(hear / f"{c['file']}.wav", level(wave, rate), rate)
    files = {c["file"] for row in order.values() for c in row.values()}

    class Page(BaseHTTPRequestHandler):
        def answer(self, body, kind="application/json", code=200):
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/":
                self.answer((HERE / "hear.html").read_bytes(), "text/html; charset=utf-8")
            elif self.path == "/api/test":
                self.answer(json.dumps(test.view(), ensure_ascii=False).encode())
            elif self.path.removeprefix("/clip/") in files:
                self.answer((hear / f"{self.path.removeprefix('/clip/')}.wav").read_bytes(), "audio/wav")
            else:
                self.answer(b"{}", code=404)

        def do_POST(self):
            try:
                view = test.pick(json.loads(self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 1000))))
            except (ValueError, AttributeError):
                return self.answer(b"{}", code=400)
            keep("picks.json", test.picks)
            self.answer(json.dumps(view, ensure_ascii=False).encode())

        def log_message(self, *_):
            pass
    print(f"http://127.0.0.1:{port} 목소리 {len(voices)}개, 대사 {len(lines)}개", flush=True)
    ThreadingHTTPServer(("127.0.0.1", port), Page).serve_forever()


if __name__ == "__main__":
    serve(int(sys.argv[1]) if len(sys.argv) > 1 else 8786)
