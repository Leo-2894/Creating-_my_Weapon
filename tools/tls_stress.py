"""Transcribe 연결 하나를 두 스레드가 동시에 쓰지 않는지 보는 되풀이 시험(LC-59). 상대는 이 PC 안의 가짜 AWS이고 외부 호출은 없다.

    .venv/Scripts/python tools/tls_stress.py stress --seconds 10 --runs 20
    .venv/Scripts/python tools/tls_stress.py stress --seconds 10 --runs 4 --code <고치기 전 transcribe.py>
    .venv/Scripts/python tools/tls_stress.py pace --conns 20 --seconds 60
    .venv/Scripts/python tools/tls_stress.py real --wav <합성 음성.wav> --aws-profile <프로필 이름> --seconds 60

stress: 상대가 소리를 조금 받은 뒤 닫는다는 말 없이 자기 쪽만 끊고, 그때 엔진은 계속 소리를 보낸다. 연결 8개를 되풀이한다.
고치기 전 코드는 윈도우에서 메모리 접근 오류로 꺼진다. 꺼지는 것을 세려고 한 번마다 따로 프로세스를 띄운다.
pace: 연결 --conns개로 0.1초마다 한 조각씩 --seconds초 보내고, 답이 오기까지의 시간과 CPU 사용량을 잰다. 가짜 AWS는 따로 띄운다.
real: **실제 Transcribe에 보내며 돈이 든다.** 합성 음성으로만 쓴다. 자막 글은 적지 않고 줄 수, 지연, 닫힌 이유만 적는다.
--code를 주면 저장소의 코드 대신 그 파일을 시험한다.
"""
import argparse
import faulthandler
import importlib.util
import json
import os
import random
import socket
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "ai-engine"), str(ROOT / "tools")]
WORKERS = 8


def load(code):
    """시험할 transcribe와 가짜 AWS. code가 있으면 그 파일을 app.transcribe로 쓴다."""
    if code:
        spec = importlib.util.spec_from_file_location("app.transcribe", code)
        module = sys.modules["app.transcribe"] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        import app
        app.transcribe = module
    import voice_review
    return voice_review.transcribe, voice_review


def half_closing_aws(local_tls):
    """소리를 조금 받은 뒤 오류 없이 자기 쪽만 끊는 상대. 반환: 포트."""
    srv = socket.create_server(("127.0.0.1", 0), backlog=128)

    def one(c):
        try:
            c = local_tls(True).wrap_socket(c, server_side=True)
            while b"\r\n\r\n" not in c.recv(8192):
                pass
            c.sendall(b"HTTP/1.1 101 Switching Protocols\r\n\r\n")
            for _ in range(random.randint(1, 12)):
                c.recv(8192)
            socket.socket.shutdown(c, socket.SHUT_WR)
            end = time.monotonic() + 0.03
            while time.monotonic() < end:
                c.recv(65536)
        except OSError:
            pass
        finally:
            c.close()

    def accept():
        while True:
            threading.Thread(target=one, args=(srv.accept()[0],), daemon=True).start()
    threading.Thread(target=accept, daemon=True).start()
    return srv.getsockname()[1]


def stress(a):
    """한 프로세스에서 seconds초 동안. 꺼지지 않으면 '연결 수, 연결 실패, 제때 닫히지 않은 수'를 적는다."""
    faulthandler.enable()
    tr, fake = load(a.code)
    fake.use_fake_aws(half_closing_aws(fake.local_tls))
    stop, lock, count = time.monotonic() + a.seconds, threading.Lock(), {"연결": 0, "연결 실패": 0, "닫히지 않음": 0}

    def add(name):
        with lock:
            count[name] += 1

    def work():
        while time.monotonic() < stop:
            closed = threading.Event()
            try:
                conn = tr.Connection({}, lambda r: None, lambda why, done=closed: done.set())
            except tr.AwsError:
                add("연결 실패")
                continue
            try:
                while not closed.is_set():
                    conn.send(b"\0" * tr.PIECE)
            except tr.AwsError:
                pass
            conn.abort()
            add("연결")
            if not closed.wait(5):
                add("닫히지 않음")
    threads = [threading.Thread(target=work) for _ in range(WORKERS)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    print(", ".join(f"{k} {v}" for k, v in count.items()), flush=True)
    os._exit(1 if count["닫히지 않음"] else 0)


def p(values, q):
    """nearest-rank, 밀리초."""
    s = sorted(values)
    return round(s[max(0, -(-q * len(s) // 100) - 1)] * 1000, 1) if s else None


def pace(a):
    tr, fake = load(a.code)
    aws = subprocess.Popen([sys.executable, __file__, "aws"], stdout=subprocess.PIPE, text=True)
    lags, drops, recv, lock = [], [], tr.WebSocket.recv, threading.Lock()

    def timed(ws):
        got = recv(ws)
        if got[0] == 2:
            ws.answered = getattr(ws, "answered", [])
            ws.answered.append(time.perf_counter())
        return got
    tr.WebSocket.recv = timed
    try:
        fake.use_fake_aws(int(aws.stdout.readline()))

        def one():
            why, sent = [], []
            try:
                conn = tr.Connection({}, lambda r: None, why.append)
                start = time.perf_counter()
                for i in range(int(a.seconds * 10)):
                    time.sleep(max(0.0, start + i * 0.1 - time.perf_counter()))
                    if why:
                        break
                    sent.append(time.perf_counter())
                    conn.send(b"\0" * tr.PIECE)
                time.sleep(0.5)
            except tr.AwsError as e:
                why.append(e.kind)
            answered = getattr(conn.ws, "answered", []) if sent else []
            with lock:
                drops.extend(why[:1])
                lags.extend(y - x for x, y in zip(sent, answered))
                if not why and len(answered) != len(sent):
                    drops.append("답이 모자람")
            conn.abort()
        cpu, t0 = time.process_time(), time.perf_counter()
        threads = [threading.Thread(target=one) for _ in range(a.conns)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        cpu, took = time.process_time() - cpu, time.perf_counter() - t0
    finally:
        aws.kill()
    print(json.dumps({"연결": a.conns, "조각": len(lags), "끊김": len(drops), "p50_ms": p(lags, 50), "p95_ms": p(lags, 95), "max_ms": p(lags, 100),
                      "cpu_percent": round(cpu / took * 100, 1)}, ensure_ascii=False), flush=True)


def real(a):
    tr, _ = load(a.code)
    from app import usage
    ledger = usage.Usage(a.aws_usage_file, usage.price()["usd_per_second"], 1.0)  # 시연 페이지와 같은 기록, 같은 하루 한도($1)
    with wave.open(str(a.wav)) as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (tr.SR, 1, 2):
            sys.exit("16kHz 16비트 단일 채널 wav가 필요하다")
        pcm = w.readframes(int(a.seconds * tr.SR))
    if why := ledger.blocked(len(pcm) / 2 / tr.SR):
        sys.exit(f"보내지 않았다: {why}")
    first, last, seen, closed, why = [], [], set(), threading.Event(), []

    def on_result(r):
        now, items = time.perf_counter() - start, (r.get("Alternatives") or [{}])[0].get("Items", [])
        if items and r["ResultId"] not in seen:
            seen.add(r["ResultId"])
            first.append(now - items[0]["StartTime"])
        if items and not r.get("IsPartial", True):
            last.append(now - items[-1]["EndTime"])
    start = time.perf_counter()
    conn = tr.Service(a.aws_profile).connect(on_result, lambda k: (why.append(k), closed.set()))
    start = time.perf_counter()
    try:
        for i in range(0, len(pcm), tr.PIECE):
            time.sleep(max(0.0, start + (i + tr.PIECE) / 2 / tr.SR - time.perf_counter()))
            conn.send(pcm[i:i + tr.PIECE])
            ledger.add(len(pcm[i:i + tr.PIECE]) / 2 / tr.SR)
        conn.finish()
    except tr.AwsError as e:
        why.append(f"보내다 끊김: {e.kind}")
    finally:
        ledger.flush()
    ok = closed.wait(10)
    print(json.dumps({"보낸 초": round(len(pcm) / 2 / tr.SR, 1), "확정 줄": len(last), "첫 글자 p50/p95_ms": [p(first, 50), p(first, 95)],
                      "확정 p50/p95_ms": [p(last, 50), p(last, 95)], "정상으로 닫힘": ok and why == [None], "이유": why}, ensure_ascii=False), flush=True)


def aws_server(a):
    """가짜 AWS만 띄운다(pace가 부른다). 조각마다 빈 결과로 답한다."""
    print(load(None)[1].fake_aws("aws-quiet", 0), flush=True)
    threading.Event().wait()


def repeat(a):
    """runs번, 한 번에 parallel개씩. 반환: 정상으로 끝나지 않은 횟수."""
    cmd = [sys.executable, __file__, "stress", "--seconds", str(a.seconds), *(["--code", str(a.code)] if a.code else [])]
    bad = left = 0
    for i in range(0, a.runs, a.parallel):
        logs = [tempfile.TemporaryFile() for _ in range(min(a.parallel, a.runs - i))]  # 파이프로 받으면 로그가 가득 차 시험이 멈춘다
        ps = [subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=f, text=True, encoding="utf-8", env={**os.environ, "PYTHONUTF8": "1"}) for f in logs]
        for n, (proc, f) in enumerate(zip(ps, logs), i + 1):
            out = proc.communicate()[0]
            bad += proc.returncode != 0
            left += proc.returncode == 0
            f.seek(0)
            fatal = next((x for x in f.read().decode("utf-8", "replace").splitlines() if "atal" in x), "")
            f.close()
            print(f"{n}번: 종료 코드 {proc.returncode & 0xFFFFFFFF:#x} {out.strip()} {fatal}".rstrip(), flush=True)
    print(f"정상 {left}번, 비정상 종료 {bad}번")
    return bad


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=["stress", "pace", "real", "aws"])
    ap.add_argument("--seconds", type=float, default=10)
    ap.add_argument("--runs", type=int, help="주면 따로 띄운 프로세스로 그만큼 되풀이하고 꺼진 횟수를 센다")
    ap.add_argument("--parallel", type=int, default=1, help="동시에 띄울 프로세스 수")
    ap.add_argument("--code", type=Path, help="시험할 transcribe.py(기본: 저장소의 코드)")
    ap.add_argument("--conns", type=int, default=1, help="pace: 연결 수")
    ap.add_argument("--wav", type=Path, help="real: 합성 음성")
    ap.add_argument("--aws-profile", help="real: 이 PC의 AWS 로그인 프로필 이름")
    ap.add_argument("--aws-usage-file", type=Path, default=Path.home() / ".lc-private" / "aws-usage.json", help="real: 금액 기록 파일")
    a = ap.parse_args(argv)
    if a.runs:
        return 1 if repeat(a) else 0
    {"stress": stress, "pace": pace, "real": real, "aws": aws_server}[a.what](a)


if __name__ == "__main__":
    sys.exit(main())
