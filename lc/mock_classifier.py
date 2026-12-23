"""모의 분류기(LC-58): 실제 분류기와 같은 방법으로 연결되는 작은 프로그램. 학습한 것이 아니므로 이 점수로 성능을 말할 수 없다.

    python -m lc.mock_classifier --port 8766

규칙 단어가 있으면 그 기준의 주장 유형에 높은 점수, 부정하거나 인용하는 말이 함께 있으면 중간 점수, 없으면 낮은 점수를 준다.
어느 상품군인지는 받지 않으므로 세 상품군의 규칙 단어를 모두 찾는다. 욕설·비방에는 규칙 단어가 없어 늘 낮다. 받은 글은 남기지 않는다.
"""
import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from app import rules
from . import packs
from .classifier import HOST

HIGH, MIDDLE, LOW = 0.9, 0.5, 0.1
PACKS = list(packs.read().values())
INFO = {"name": "규칙 단어 모의 분류기", "mock": True, "claims": {c: {"low": 0.3, "high": 0.7} for c in packs.CLAIMS}}


def scores(text):
    out = dict.fromkeys(packs.CLAIMS, LOW)
    found = MIDDLE if rules.doubted(text) else HIGH
    for pack in PACKS:
        for criterion, _ in rules.rule_hits(text, pack["criteria"]):
            out.update(dict.fromkeys(pack["claim_types"][criterion], found))
    return out


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body):
        data = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._send(200, INFO) if self.path == "/info" else self._send(404, {})

    def do_POST(self):
        try:
            text = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 65536)))["text"]
            self._send(200, {"scores": scores(text)}) if self.path == "/score" else self._send(404, {})
        except (ValueError, KeyError, TypeError, AttributeError):
            self._send(400, {})


def serve(port):
    return ThreadingHTTPServer((HOST, port), Handler)


def main(argv=None):
    ap = argparse.ArgumentParser(description="모의 분류기. 이 PC 안(127.0.0.1)에서만 답한다")
    ap.add_argument("--port", type=int, default=8766)
    httpd = serve(ap.parse_args(argv).port)
    print(f"모의 분류기: {HOST}:{httpd.server_address[1]} (끝내려면 Ctrl+C)", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
