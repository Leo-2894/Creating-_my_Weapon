"""음성판 전체 재검수(LC-38) 도구. lc/ 코드는 고치지 않고 시연 페이지를 감싸 실행하고, 기록하고, 채점한다.

    .venv/Scripts/python tools/voice_review.py prepare --synthetic <합성 wav> [--recording <녹음>]
    .venv/Scripts/python tools/voice_review.py serve [--fault <이름>] -- --port 8795 [--aws-profile <프로필 이름> | --stt whisper] [--fix-words <단어 목록>]
    .venv/Scripts/python tools/voice_review.py qa --questions <질문 CSV>
    .venv/Scripts/python tools/voice_review.py score

serve는 lc.live의 화면에 검수용 스크립트(HARNESS)만 덧붙인다. 원문과 화면 기록은 --home(저장소 밖)에만, results/에는 수치만 쓴다.
외부 AI 호출은 <home>/cloud-calls.jsonl에 한 줄씩 세고, --cloud-budget에 닿으면 보내지 않는다.
녹음은 이름이 rec로 시작한다. 화면 스크립트는 rec 파일을 Transcribe로 재생하지 않는다.
"""
import argparse
import csv
import functools
import io
import json
import re
import shutil
import socket
import ssl
import sys
import threading
import time
import types
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lc import aws, correct, live, measure, stt, stt_vs  # noqa: E402
from app import transcribe  # noqa: E402
from lc.bench import pct, write_csv  # noqa: E402
from lc.compare import edit_distance, normalize  # noqa: E402
from app.model_client import ERROR, CallResult, OllamaClient  # noqa: E402

FAULTS = ("ai-down", "ai-502", "ai-hang", "aws-login", "aws-badkey", "aws-net", "aws-drop", "aws-silent", "aws-stuck", "aws-quiet", "aws-limit")
PRICE_IDS, ROUNDS = ("1", "3", "7"), 5  # 가격을 묻는 질문. 3번은 1번에 이어지는 질문이라 한 재생 안에서 1, 3, 7 순서로 묻는다

HARNESS = r"""
<script>
const review = { runs: {}, errors: [] };
addEventListener("error", e => review.errors.push(e.message));
addEventListener("unhandledrejection", e => review.errors.push(String(e.reason)));
review.sleep = ms => new Promise(r => setTimeout(r, ms));
review.until = async (ok, ms = 30000) => { const t = performance.now(); while (!ok()) { if (performance.now() - t > ms) throw new Error("기다리다 멈춤: " + ok); await review.sleep(100); } };
review.load = async name => {
  const r = await fetch("/review/audio/" + name); if (!r.ok) throw new Error("파일 없음");
  const d = new DataTransfer(); d.items.add(new File([await r.blob()], name)); $("file").files = d.files; $("file").dispatchEvent(new Event("change")); review.name = name;
};
review.set = (id, on) => { if ($(id).checked !== on) $(id).click(); };
review.ask = async q => {
  const n = $("qa_list").children.length, t = performance.now(); $("question").value = q; $("ask").requestSubmit();
  await review.until(() => !$("ask_go").disabled, 70000);
  return { at: audio.currentTime, screen_ms: Math.round(performance.now() - t), drawn: $("qa_list").children.length === n + 1, msg: $("qa_msg").textContent };
};
review.screen = () => ({ lines: [...document.querySelectorAll(".line")].map(x => ({ id: x.id, text: x.firstChild.textContent, lat: x.children[1].textContent, before: x.querySelector("details")?.textContent || "" })),
  warns: [...$("warns").children].map(x => x.textContent), qa: [...$("qa_list").children].map(x => [...x.children].map(y => y.textContent)), stt_msg: $("stt_msg").textContent,
  status: $("status").textContent, usage: $("usage").textContent, info: $("info").textContent, summary: [...$("summary").children].map(x => x.textContent), state: $("state").textContent, clast: $("clast").textContent, edit: $("edit_msg").textContent });
review.save = (name, data) => fetch("/review/save/" + name, { method: "POST", body: JSON.stringify(data) }).then(r => r.ok);
// 화면이 멈췄는지: 화면을 그리는 간격과 0.1초 타이머 간격의 최댓값, 창이 가려진 적이 있는지 잰다
review.watch = () => {
  const w = { hidden: document.hidden, max_gap_ms: 0, timer_gap_ms: 0, on: true, hidden_log: [] }; let last = performance.now(), tick = last;
  const step = t => { w.max_gap_ms = Math.max(w.max_gap_ms, Math.round(t - last)); last = t; w.hidden ||= document.hidden; if (w.on) requestAnimationFrame(step); };
  requestAnimationFrame(t => { last = t; step(t); });
  let was = null;
  const iv = setInterval(() => { const t = performance.now();
    if (document.hidden !== was) { was = document.hidden; w.hidden ||= was; w.hidden_log.push([new Date().toLocaleTimeString("ko-KR"), Math.round(audio.currentTime), was ? "가려짐" : "보임"]); } w.timer_gap_ms = Math.max(w.timer_gap_ms, Math.round(t - tick)); tick = t; if (!w.on) clearInterval(iv); }, 100);
  return w;
};
review.run = async (label, { file, ai = false, ctx: state = false, fix = false, questions = [], start = "play" }) => {
  await review.until(() => sttConf); const stt = sttConf.name;  // 음성 인식은 서버를 켤 때 정한다
  if (file.startsWith("rec") && stt !== "whisper") throw new Error("녹음은 Transcribe로 보내지 않는다");
  const me = review.runs[label] = { state: "시작", asked: [] }, errors0 = review.errors.length;
  try {
    if (review.name !== file) await review.load(file);
    review.set("ai", ai); review.set("ctx", state); review.set("fix", fix);
    const before = await (await fetch("/api/usage")).json(), w = review.watch();
    $(start).click(); await review.until(() => sid && playing); me.state = "재생 중";
    const len = audio.duration, todo = questions.map(([at, q]) => (async () => { await review.until(() => audio.currentTime >= at || !sid, 1e7); me.asked.push(await review.ask(q)); })());
    await review.until(() => !sid, (len + 60) * 1000); await Promise.all(todo); w.on = false;
    $("export").click(); await review.until(() => $("export_msg").textContent);
    if (questions.length) { $("qa_msg").textContent = ""; $("export_qa").click(); await review.until(() => $("qa_msg").textContent); }
    const after = await (await fetch("/api/usage")).json();
    Object.assign(me, { audio_len: len, watch: w, usage: [before, after], export: $("export_msg").textContent, export_qa: $("qa_msg").textContent, errors: review.errors.slice(errors0), screen: review.screen(), file, stt, ai, ctx: state, fix });
    me.saved = await review.save(label, me); me.state = "끝";
  } catch (e) { me.state = "오류: " + e.message; }
};
</script></body>"""


def prepare(a):
    out = a.home / "audio"
    out.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(a.synthetic, out / "syn.wav")
    with wave.open(str(a.synthetic)) as w:
        p, x = w.getparams(), w.readframes(w.getnframes())
    size = int(a.seconds * p.framerate) * p.sampwidth * p.nchannels
    with wave.open(str(out / "syn-loop.wav"), "wb") as w:
        w.setparams(p)
        w.writeframes((x * (size // len(x) + 1))[:size])
    with wave.open(str(out / "silent.wav"), "wb") as w:  # 소리가 없는 파일
        w.setparams(p)
        w.writeframes(b"\0" * p.framerate * p.sampwidth * p.nchannels * 10)
    (out / "broken.mp3").write_bytes(b"not audio " * 500)  # 읽을 수 없는 파일
    if a.recording:  # 원래 파일 이름은 쓰지 않는다
        from faster_whisper import decode_audio
        x = decode_audio(str(a.recording), sampling_rate=16000)[:int(a.seconds * 16000)]
        with wave.open(str(out / "rec.wav"), "wb") as w:
            w.setparams((1, 2, 16000, 0, "NONE", ""))
            w.writeframes((x.clip(-1, 1) * 32767).astype("<i2").tobytes())
    print("준비한 파일:", ", ".join(sorted(f.name for f in out.iterdir())))


class Counted(OllamaClient):
    """외부 모델 호출을 파일에 세고, 한도에 닿으면 보내지 않는다."""

    home, budget, lock, use = None, 0, threading.Lock(), ""

    def complete(self, prompt, item):
        if self.model.endswith("-cloud") and self.host == "http://127.0.0.1:11434":
            path = self.home / "cloud-calls.jsonl"
            with self.lock:
                if (sum(1 for _ in path.open(encoding="utf-8")) if path.exists() else 0) >= self.budget:
                    return CallResult(ERROR, detail="검수 호출 한도")
                with path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "by": self.use}) + "\n")
        return super().complete(prompt, item)


def fake_ollama(kind):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if kind == "ai-hang":
                time.sleep(70)
            data = b'{"error":"fake: cloud unreachable"}'
            try:
                self.send_response(502)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except OSError:
                pass
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{srv.server_address[1]}"


def local_tls(server):
    """이 PC 안에서만 쓰는 TLS. 상대를 확인하지 않는 익명 암호라 인증서와 키 파일이 필요 없다. ssl의 PSK는 Python 3.13부터라 쓰지 않는다."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER if server else ssl.PROTOCOL_TLS_CLIENT)
    if not server:
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    ctx.maximum_version = ssl.TLSVersion.TLSv1_2  # TLS 1.3에는 익명 암호가 없다
    ctx.set_ciphers("AECDH-AES256-SHA:@SECLEVEL=0")
    return ctx


def fake_aws(kind, talk_s=10.0):
    """이 PC 안의 시험용 AWS(TLS). 실제 AWS처럼 소리 조각마다 답한다. 반환: 포트.
    talk_s초까지는 0.4초마다 단어 하나를 들은 것으로 치고, 그 뒤에는 오류 없이
    aws-silent: 받기만 하고 답하지 않는다 / aws-stuck: 받지도 답하지도 않는다 / aws-cut: 끝 신호를 받으면 남은 결과 없이 끊는다 / aws-limit: 첫 소리에 오류를 보내고 끊는다 / aws-quiet: 말이 없을 때처럼 빈 결과만 보낸다."""
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    srv.bind(("127.0.0.1", 0))
    srv.listen()

    def talk(c):
        f, t = c.makefile("rb"), 0.0
        while f.readline().strip():
            pass
        c.sendall(b"HTTP/1.1 101 Switching Protocols\r\n\r\n")

        def frame(op, data):
            c.sendall(bytes([0x80 | op]) + (bytes([len(data)]) if len(data) < 126 else b"\x7e" + len(data).to_bytes(2, "big")) + data)
        while True:
            h = f.read(2)
            n = h[1] & 0x7F
            n = int.from_bytes(f.read(2), "big") if n == 126 else n
            mask, data = f.read(4), f.read(n)
            if h[0] & 15 != 2:
                return c.close()
            pcm = transcribe.decode_event(bytes(b ^ mask[i % 4] for i, b in enumerate(data)))[1]
            t += len(pcm) / 2 / transcribe.SR
            if kind == "aws-limit":
                frame(2, transcribe.encode_event(b'{"Message": "limit"}', {":message-type": "exception", ":exception-type": "LimitExceededException"}))
                return c.close()
            if kind == "aws-cut" and not pcm:
                return c.close()
            if kind not in ("aws-quiet", "aws-cut") and t > talk_s:
                if kind == "aws-stuck":
                    return threading.Event().wait()
                continue
            words = [{"StartTime": i * 0.4, "EndTime": i * 0.4 + 0.3, "Content": f"모의{i + 1}", "Type": "pronunciation", "Stable": True} for i in range(int(min(t, talk_s) / 0.4))]
            results = [{"ResultId": "r", "IsPartial": bool(pcm), "Alternatives": [{"Items": words}]}] if words and (t <= talk_s or not pcm) else []
            frame(2, transcribe.encode_event(json.dumps({"Transcript": {"Results": results}}).encode(), {":message-type": "event", ":event-type": "TranscriptEvent"}))
            if not pcm:
                frame(8, b"")

    def one(c):
        try:
            c = local_tls(True).wrap_socket(c, server_side=True)
            talk(c)
        except (OSError, IndexError):  # 상대가 끊었다
            c.close()

    def accept():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=one, args=(c,), daemon=True).start()
    threading.Thread(target=accept, daemon=True).start()
    return srv.getsockname()[1]


def use_fake_aws(port):
    transcribe.presign = lambda *a, **k: (f"127.0.0.1:{port}", "/")
    transcribe.ssl = types.SimpleNamespace(create_default_context=lambda: local_tls(False))


def set_fault(kind, home, rest):
    """실제 인터넷과 사용자 프로그램은 건드리지 않고 오류 상황을 만든다. 금액은 늘 임시 파일에 센다."""
    ledger = home / "fault" / f"usage-{kind}.json"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.unlink(missing_ok=True)
    if kind.startswith("ai"):
        host = "http://127.0.0.1:9" if kind == "ai-down" else fake_ollama(kind)
        live.OllamaClient = functools.partial(OllamaClient, host=host)
        return [*rest, "--aws-usage-file", str(ledger)]
    fake = {"AccessKeyId": "AKIAFAKEFAKEFAKEFAKE", "SecretAccessKey": "fake", "SessionToken": None, "Expiration": None}
    real = aws.Service
    if kind == "aws-login":  # 이 PC에 없는 프로필: AWS CLI가 로그인 정보를 주지 않는다
        make = lambda profile: real("lc-review-no-such-profile")
    elif kind == "aws-badkey":  # AWS가 가짜 키를 거절한다. 거절이 오기 전에 첫 조각(0.5초)이 나갈 수 있으니 합성 음성으로만 쓴다
        make = lambda profile: real(profile, lambda p: fake)
    elif kind == "aws-net":  # 없는 주소
        sign = transcribe.presign
        transcribe.presign = lambda *a, **k: ("transcribe.invalid:8443", sign(*a, **k)[1])
        make = lambda profile: real(profile, lambda p: fake)
    elif kind in ("aws-silent", "aws-stuck", "aws-quiet"):
        use_fake_aws(fake_aws(kind))
        make = lambda profile: real(profile, lambda p: fake)
    elif kind == "aws-drop":  # 10초 뒤 끊기고, 다시 연결해 5초 뒤 또 끊긴다
        make = lambda profile: aws.MockService(drops=[(10, transcribe.NETWORK), (5, transcribe.NETWORK)])
    else:  # 하루 한도까지 음성 10초어치만 남긴 금액 파일
        rate = live.usage.price()["usd_per_second"]
        today = time.strftime("%Y-%m-%d")
        ledger.write_text(json.dumps({"days": {today: {"seconds": 1.0 / rate - 10, "usd": 1.0}}}), encoding="utf-8")
        make = lambda profile: aws.MockService(punct_every=8)
    live.aws.Service = make
    return [*rest, "--aws-profile", "x", "--aws-usage-file", str(ledger)]


def serve(a):
    Counted.home, Counted.budget, Counted.use = a.home, a.cloud_budget, "page"
    live.OllamaClient, rest = Counted, [x for x in a.rest if x != "--"]
    if a.fault:
        rest = set_fault(a.fault, a.home, rest)
    make_handler, screens = live.make_handler, a.home / "screens"
    screens.mkdir(parents=True, exist_ok=True)

    def wrapped(app, *args):
        base = make_handler(app, *args)

        class Handler(base):
            def _send(self, code, body, ctype="application/json; charset=utf-8"):
                if self.path == "/" and isinstance(body, bytes):
                    body = body.replace(b"</body>", HARNESS.encode("utf-8"))
                super()._send(code, body, ctype)

            def do_GET(self):
                if self.path.startswith("/review/audio/") and self._host_ok():
                    f = {x.name: x for x in (a.home / "audio").iterdir()}.get(unquote(self.path[14:]))
                    return self._send(200, f.read_bytes(), "application/octet-stream") if f else self._send(404, {})
                if self.path in ("/review/pcm", "/review/source") and self._host_ok():  # 방금 재생에서 서버가 받은 소리와, 0.5초마다의 원본 시각
                    x, s = app.engine.audio, app.session
                    if self.path == "/review/pcm":
                        return self._send(200, (x.clip(-1, 1) * 32767).astype("<i2").tobytes(), "application/octet-stream")
                    return self._send(200, [[i / 2, s.source(i / 2)] for i in range(int(len(x) / stt.SR * 2))])
                super().do_GET()

            def do_POST(self):
                m = re.fullmatch(r"/review/save/([\w가-힣-]+)", unquote(self.path))
                if m and self._host_ok():
                    (screens / f"{m[1]}.json").write_bytes(self._body(20_000_000))
                    return self._send(200, {"ok": True})
                super().do_POST()
        return Handler
    live.make_handler = wrapped

    def gpu():
        probe = stt.GpuMemPeak()
        with (a.home / "gpu.csv").open("a", encoding="utf-8") as f:
            while True:
                f.write(f"{time.strftime('%Y%m%d-%H%M%S')},{probe._read()}\n")
                f.flush()
                time.sleep(5)
    threading.Thread(target=gpu, daemon=True).start()
    live.main(["--mode", "real", "--private-dir", str(a.home / "live"), "--out", str(a.home / "out"), *rest])


def amounts(text):
    """글 안의 원 단위 금액들. '이만 사천 원', '24,000원'은 모두 24000."""
    return {int(x) for x in re.findall(r"(\d+)\s*원", stt_vs.numbers(text))}


def qa(a):
    """질문 12개를 한 번, 가격 질문 3개를 5번(번마다 새 재생) 묻는다. 끝난 회차는 다시 부르지 않는다."""
    Counted.home, Counted.budget, Counted.use = a.home, a.cloud_budget, "qa"
    measure.OllamaClient = Counted
    rows = measure.read_sheet(a.questions)
    for name, picked in [("12", rows)] + [(f"price{i}", [r for r in rows if r["번호"] in PRICE_IDS]) for i in range(1, ROUNDS + 1)]:
        work = a.home / "qa" / name
        work.mkdir(parents=True, exist_ok=True)
        if (work / "채점표-real.csv").exists():
            continue
        write_csv(work / "questions.csv", list(rows[0]), picked)
        measure.main(["qa", "--mode", "real", "--questions", str(work / "questions.csv"), "--work-dir", str(work)])


def read(path):
    return list(csv.DictReader(io.StringIO(path.read_text(encoding="utf-8-sig"), newline="")))


num = lambda v: float(v) if v not in ("", None) else None
known = lambda xs: [x / 1000 for x in xs if x is not None]


def score_run(label, home, ref, sentences):
    shot = json.loads((home / "screens" / f"{label}.json").read_text(encoding="utf-8"))
    run = re.search(r"대사-(.+?)-\d+\.csv", shot["export"])[1]
    part = lambda kind: read(home / "out" / f"live-{kind}{run}.csv")
    lines, warns, ai, fixes, ctx = part(""), part("warnings-"), part("ai-"), part("fix-"), part("context-")
    s = json.loads((home / "out" / f"live-summary-{run}.json").read_text(encoding="utf-8"))
    sheet = read(sorted((home / "live" / run).glob("대사-*.csv"))[-1])
    lat = lambda rows, lo=0.0, hi=1e9: pct(known(num(r["latency_ms"]) for r in rows if lo <= float(r.get("line_end_s") or r["end_s"]) < hi), 95)
    rule, by_ai = [w for w in warns if w["kind"] == "규칙"], [w for w in warns if w["kind"] == "AI"]
    end = float(s["audio_s"])
    subs = [{"start": float(x["start_s"]), "end": float(x["end_s"]), "confirmed_at": float(x["confirmed_at_s"]), "text": ""} for x in lines]
    heard, _ = stt.match([(b, e) for b, e, *_ in sentences if e <= end], subs) if sentences else ([], [])
    text = [normalize(r["대사"]) for r in sheet]
    new = [normalize(r["고친 대사"] or r["대사"]) for r in sheet]
    err, change = None, {}
    if ref:
        err = edit_distance(ref, "".join(text)), edit_distance(ref, "".join(new))
        for i, r in enumerate(sheet):
            if r["고친 대사"]:
                change[r["줄 번호"]] = edit_distance(ref, "".join(text[:i] + [new[i]] + text[i + 1:])) - err[0]
    tried = {}
    for t in fixes:
        tried.setdefault(t["line_id"], []).append(t["reason"])
    late = (correct.LATE, correct.FAILED, correct.STOPPED, correct.CAP)
    in_time = sum(not any(r in late for r in rs) for rs in tried.values())
    judged = [r for r in ai if r["status"] in ("AI", "AI 통과", "AI 공백")]
    cap = next((r["line_end_s"] for r in ai if r["status"] == "상한 초과"), "")
    ctx_cap = next((r["tick_s"] for r in ctx if r["call_status"] == "상한 초과 미호출" or "상한" in r["call_status"]), "")
    row = {"run": label, "stt": s["stt"]["engine"], "audio_s": end, "file_s": round(shot["audio_len"], 1), "lines": len(lines), "sub_p50_ms": s["latency_ms"]["p50"], "sub_p95_ms": s["latency_ms"]["p95"],
           "missed_sentences": sum(r["status"] == stt.MISSED for r in heard) if heard else "", "sentences": len(heard) or "", "stt_gaps": len(s["stt"]["gaps"]),
           "rule_warns": len(rule), "rule_criteria": len({c for w in rule for c in w["criterion_ids"].split("|")}), "rule_p50_ms": s["warnings"]["rule"]["latency_ms"]["p50"], "rule_p95_ms": s["warnings"]["rule"]["latency_ms"]["p95"],
           "ai_judged": len(judged), "ai_warns": len(by_ai), "ai_p50_ms": s["warnings"]["ai"]["latency_ms"]["p50"], "ai_p95_ms": s["warnings"]["ai"]["latency_ms"]["p95"], "ai_no_answer": sum(r["status"] == "AI 공백" for r in judged),
           "ai_cap_at_s": cap, "ai_calls": s["warnings"]["ai_calls"], "ai_calls_needed": len(ai), "ctx_calls": s["context"]["calls"], "ctx_valid": s["context"]["valid"], "ctx_cap_at_s": ctx_cap,
           "fix_lines": len(tried), "fix_in_time": in_time, "fix_applied": len(change) if ref else s["fix"]["applied"], "fix_p95_ms": s["fix"]["p95_ms"] or "",
           "ref_chars": len(ref) if ref else "", "errors_before": err[0] if err else "", "errors_after": err[1] if err else "", "fix_worse_lines": sum(v > 0 for v in change.values()) if ref else "",
           "qa_asked": len(shot["asked"]), "qa_max_ms": max((q["screen_ms"] for q in shot["asked"]), default=""), "gpu_peak_mib": s["gpu_mem_peak_mib"], "sent_s": s["stt"]["sent_s"], "usd": s["stt"]["usd"],
           "sub_first2_p95_ms": lat(lines, 0, 120) if end > 300 else "", "sub_last2_p95_ms": lat(lines, end - 120) if end > 300 else "",
           "rule_first2_p95_ms": lat(rule, 0, 120) if end > 300 else "", "rule_last2_p95_ms": lat(rule, end - 120) if end > 300 else "",
           "screen_gap_max_ms": shot["watch"]["max_gap_ms"], "timer_gap_max_ms": shot["watch"].get("timer_gap_ms", ""), "window_hidden": shot["watch"]["hidden"], "page_errors": len(shot["errors"])}
    tag = lambda rows: [{"run": label, **{k: v for k, v in r.items() if k != "mode"}} for r in rows]
    detail = {"lines": tag(lines), "warnings": tag(warns), "ai": tag(ai), "context": tag(ctx),
              "fix": [{**t, "error_change": change.get(t["line_id"], "") if t["status"] == "적용" else ""} for t in tag(fixes)]}
    return row, detail, compare_sheet(shot, sheet)


def compare_sheet(shot, sheet):
    """화면 글자와 추출 파일이 다른 칸 수. 화면은 '번호. 대사', '말한 뒤 1.2초', 경고 글을 보인다."""
    lines, bad = shot["screen"]["lines"], {"줄 수": int(len(shot["screen"]["lines"]) != len(sheet)), "대사": 0, "지연": 0, "규칙 경고": 0, "AI 경고": 0, "정정": 0}
    plain = lambda s: "".join(s.split()).lstrip("'")
    warn = lambda kind, n: next((w for w in shot["screen"]["warns"] if w.startswith(f"[{kind}] {n}번 자막")), "")
    for x, r in zip(lines, sheet):
        n = r["줄 번호"]
        bad["대사"] += plain(x["text"]) != plain(f"{n}. {r['고친 대사'] or r['대사']}")
        bad["정정"] += bool(x["before"]) != bool(r["고친 대사"]) or bool(r["고친 대사"]) and plain(r["대사"]) not in plain(x["before"])
        took = re.search(r"(\d+\.\d)초", x["lat"])
        bad["지연"] += (took[1] if took else "") != r["자막 걸린 시간(초)"]
        w = warn("규칙", n)
        bad["규칙 경고"] += bool(w) != bool(r["규칙 경고"]) or any(c not in w for c in re.findall(r"C\d\d", r["규칙 경고"]))
        w = next((v for v in shot["screen"]["warns"] if re.match(rf"\[AI[^\]]*\] {n}번 자막", v)), "")
        bad["AI 경고"] += (r["AI 결과"] == "경고") != ("(C" in w) or any(c not in w for c in re.findall(r"C\d\d", r["AI 기준"]))
    return bad


def score_qa(home):
    rows, prices = [], {}
    for f in sorted((home / "qa").glob("*/채점표-real.csv")):
        for r in read(f):
            want = amounts(r["정답"])
            if want:  # 가격: 정답 금액만 말해야 맞다
                ok = amounts(r["받은 답"]) == want
            elif r["구분"] == measure.NOT_IN:
                ok = r["결과"] == "확인되지 않음"
            else:
                ok = r["맞음(O/X)"].strip().upper() or "미채점"  # 사람이 채점한다. O, X, 애매하면 보류
            rows.append({"set": f.parent.name, "id": r["번호"], "group": r["구분"], "price": int(bool(want)), "status": r["결과"], "took_ms": r["걸린 시간(밀리초)"],
                         "grade": {True: "O", False: "X"}.get(ok, ok)})
    return rows


def score(a):
    ref = normalize(a.ref.read_text(encoding="utf-8-sig"))
    base = [tuple(x) for x in json.loads(a.sentences.read_text(encoding="utf-8"))]
    with wave.open(str(a.home / "audio" / "syn.wav")) as w:
        one = w.getnframes() / w.getframerate()
    loop = [(b + k * one, e + k * one) for k in range(6) for b, e, *_ in base]
    rec = [(x["start"], x["end"]) for x in map(json.loads, a.rec_sentences.read_text(encoding="utf-8").splitlines())] if a.rec_sentences else []
    table, details, sheets = [], {}, {}
    for label in a.runs.split(","):
        shot = json.loads((a.home / "screens" / f"{label}.json").read_text(encoding="utf-8"))
        syn = shot["file"] == "syn.wav"
        row, detail, sheets[label] = score_run(label, a.home, ref if syn else None, base if syn else loop if shot["file"] == "syn-loop.wav" else rec)
        table.append(row)
        for k, v in detail.items():
            details.setdefault(k, []).extend(v)
    a.out.mkdir(parents=True, exist_ok=True)
    write_csv(a.out / "real-voice-review.csv", list(table[0]), table)
    for k, v in details.items():
        write_csv(a.out / f"real-voice-review-{k}.csv", list(v[0]) if v else ["run"], v)
    q = score_qa(a.home)
    if q:
        write_csv(a.out / "real-voice-review-qa.csv", list(q[0]), q)
    count = lambda f: [sum(r["grade"] == "O" for r in q if f(r)), sum(1 for r in q if f(r))]
    calls = a.home / "cloud-calls.jsonl"
    summary = {"runs": table, "sheet_mismatch": sheets, "qa": {"known": count(lambda r: r["set"] == "12" and r["group"] != measure.NOT_IN), "absent": count(lambda r: r["set"] == "12" and r["group"] == measure.NOT_IN),
               "price_repeat": count(lambda r: r["set"] != "12"), "price_repeat_by_id": {i: count(lambda r, i=i: r["set"] != "12" and r["id"] == i) for i in PRICE_IDS}, "max_ms": max((float(r["took_ms"]) for r in q), default=None)},
               "cloud_calls": sum(1 for _ in calls.open(encoding="utf-8")) if calls.exists() else 0, "transcribe_sent_s": round(sum(r["sent_s"] for r in table), 1)}
    (a.out / "real-voice-review.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


def main():
    ap = argparse.ArgumentParser(description="음성판 전체 재검수(LC-38)")
    ap.add_argument("--home", type=Path, default=Path.home() / ".lc-private" / "voice-review", help="원문과 화면 기록 폴더(저장소 밖)")
    ap.add_argument("--cloud-budget", type=int, default=500, help="이 폴더에서 보낼 수 있는 외부 AI 호출 수")
    sub = ap.add_subparsers(dest="what", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("--synthetic", type=Path, required=True)
    p.add_argument("--recording", type=Path)
    p.add_argument("--seconds", type=float, default=600.0)
    p = sub.add_parser("serve")
    p.add_argument("--fault", choices=FAULTS)
    p.add_argument("rest", nargs=argparse.REMAINDER, help="-- 뒤는 lc.live에 그대로 넘긴다")
    p = sub.add_parser("qa")
    p.add_argument("--questions", required=True)
    p = sub.add_parser("score")
    p.add_argument("--runs", default="ga-w,ga-t,na-w,na-t,da-w1,da-w2,da-t1,da-t2,long-rec,long-syn")
    p.add_argument("--ref", type=Path, default=Path.home() / ".lc-private/correct-qa/정답-합성18문장.txt")
    p.add_argument("--sentences", type=Path, default=Path.home() / ".lc-private/stt-vs/real/합성/sentences.json")
    p.add_argument("--rec-sentences", type=Path, default=Path.home() / ".lc-private/compare/real/sentences.jsonl")
    p.add_argument("--out", type=Path, default=Path("results"))
    a = ap.parse_args()
    a.home.mkdir(parents=True, exist_ok=True)
    {"prepare": prepare, "serve": serve, "qa": qa, "score": score}[a.what](a)


if __name__ == "__main__":
    main()
