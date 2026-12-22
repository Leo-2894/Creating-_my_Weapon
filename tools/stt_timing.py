"""Transcribe 시간 측정과 줄 나누는 방식 비교(LC-39). lc/ 코드는 고치지 않고 감싸서 쓴다.

    .venv/Scripts/python tools/stt_timing.py send --name syn-0.1 --aws-profile <프로필 이름>
    .venv/Scripts/python tools/stt_timing.py serve --aws-profile <프로필 이름>      # 화면 재생. 페이지에서 timing.run()
    .venv/Scripts/python tools/stt_timing.py score

AWS가 보낸 결과를 도착 시각과 함께 <home>/runs/<이름>.jsonl에 한 줄씩 적고, 같은 기록에 세 방식을 다시 적용한다.
기록이 이미 있으면 다시 보내지 않는다(실패한 기록도 마찬가지). 녹음은 보내기 직전에 음성 사용 거부 설정을 조회하고, 확인되지 않으면 보내지 않는다.
자막 원문은 <home>(저장소 밖)에만, results/에는 수치만 쓴다.
"""
import argparse
import json
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lc import live, stt, stt_vs  # noqa: E402
from app import judge, transcribe as tr, usage  # noqa: E402
from lc.bench import pct, write_csv  # noqa: E402
from lc.compare import read_jsonl  # noqa: E402
from lc.runner import UNKNOWN, load, percentile  # noqa: E402
import voice_review  # noqa: E402

HOME = Path.home() / ".lc-private"
BUDGET_S = 2050.0  # A가 보낼 수 있는 음성(명세 표 34분)
POLL_S = 0.2  # 화면 서버(lc/live.py _run_stream)가 소리가 없어도 깨어나는 간격
RUNS = {"syn-0.1": ("syn", 0.1), "syn-0.5": ("syn", 0.5), "silent": ("silent", 0.1), "rec-0.1": ("rec", 0.1), "rec-0.5": ("rec", 0.5)}
SCREEN = "screen-rec"
METHODS = {"ㄱ": "AWS 확정만", "ㄴ": "확정·문장 끝·3초(현재)", "ㄷ": "확정·문장 끝·2초"}


# 기록 -------------------------------------------------------------------------------------
class Lines(tr.Lines):
    """이 도구의 기록은 LC-40이 문장부호만 있는 줄을 없애기 전에 받았다. 그때 규칙으로 다시 센다."""

    bare_punct = True


class Recorder(Lines):
    """줄 나누기에 들어간 일을 순서와 시각 그대로 적는다. 받는 스레드와 보내는 스레드가 함께 부르므로 적기와 처리를 한 번에 묶는다."""

    def __init__(self, write, now):
        super().__init__()
        self.write, self.now, self.order = write, now, threading.RLock()

    def _log(self, kind, fn, *args):
        with self.order:
            self.write([kind, self.now(), *args])
            return fn(*args)

    def update(self, r, offset):
        self._log("result", super().update, r, offset)

    def tick(self, now):
        self._log("tick", super().tick, now)

    def flush(self):
        self._log("flush", super().flush)

    def take(self):
        with self.order:
            out = super().take()
            self.write(["take", self.now(), out])  # 받을 때 실제로 완성된 줄. 다시 적용한 결과와 맞는지 본다
            return out


class FinalOnly(Lines):
    """ㄱ: AWS가 구간을 확정할 때만 완성한다."""

    def __init__(self):
        super().__init__(float("inf"))

    def _sentence_end(self, cur):
        return cur["done"]


MAKE = {"ㄱ": FinalOnly, "ㄴ": Lines, "ㄷ": lambda: Lines(2.0)}


def replay(events, lines):
    """기록에 줄 나누는 방식을 다시 적용한다. 줄의 완성 시각은 화면 서버처럼 가져간(take) 때다. 반환: (줄 목록, 받을 때 완성된 줄 목록)."""
    out, lived = [], []
    for kind, t, *args in events:
        if kind == "result":
            lines.update(*args)
        elif kind == "tick":
            lines.tick(*args)
        elif kind == "flush":
            lines.flush()
        elif kind == "take":
            out += [{"start": s, "end": e, "text": x, "confirmed_at": t} for s, e, x in lines.take()]
            lived += [{"start": s, "end": e, "text": x, "confirmed_at": t} for s, e, x in args[0]]
    return out, lived


class Log:
    """기록 파일. 한 줄마다 바로 쓴다: 도중에 죽어도 돈을 쓴 기록이 남는다."""

    def __init__(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.f, self.lock = path.open("x", encoding="utf-8"), threading.Lock()  # x: 있으면 실패한다

    def write(self, row):
        with self.lock:
            if not self.f.closed:
                self.f.write(json.dumps(row, ensure_ascii=False) + "\n")
                self.f.flush()

    def close(self):
        with self.lock:
            self.f.close()


def timed_service(service, write, now):
    """연결과 로그인 정보 읽기에 걸린 시간을 적는다(① 구간)."""
    connect, get = service.connect, getattr(service, "get", None)
    if get:
        def timed_get(profile):
            t0 = now()
            try:
                return get(profile)
            finally:
                write(["login", now(), now() - t0])
        service.get = timed_get

    def timed_connect(on_result, on_close):
        t0 = now()
        conn = connect(on_result, on_close)
        write(["connect", now(), now() - t0])
        return conn
    service.connect = timed_connect
    return service


# 보내기 -----------------------------------------------------------------------------------
def opted_out(profile, run=subprocess.run):
    """이 계정에 적용된 음성 사용 거부 설정에서 Transcribe가 optOut인지. 조회하지 못하면 False."""
    try:
        p = run(["aws", "organizations", "describe-effective-policy", "--policy-type", "AISERVICES_OPT_OUT_POLICY", "--profile", profile,
                 "--output", "json"], capture_output=True, text=True, timeout=60)
        services = json.loads(json.loads(p.stdout)["EffectivePolicy"]["PolicyContent"])["services"]
        return p.returncode == 0 and services.get("transcribe", services.get("default", {})).get("opt_out_policy") == "optOut"
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError, AttributeError):
        return False


def budget(home, add=0.0):
    p = home / "sent.json"
    sent = json.loads(p.read_text(encoding="utf-8"))["seconds"] if p.exists() else 0.0
    if add:
        p.write_text(json.dumps({"seconds": round(sent + add, 3)}), encoding="utf-8")
    return sent + add


def stream(eng, pcm, step, clock):
    """소리를 step초씩 실제 시간 속도로 넣고, 화면 서버처럼 소리가 올 때와 0.2초마다 처리한다. 반환: 알림."""
    n, got, last, notes = int(step * stt.SR) * 2, 0.0, 0.0, []

    def turn():
        notes.extend(eng.pump(got))
        eng.lines.take()
    for i in range(0, len(pcm), n):
        due = got + len(pcm[i:i + n]) / 2 / stt.SR
        while last + POLL_S < due - 1e-6:
            last += POLL_S
            clock.wait_until(last)
            turn()
        clock.wait_until(due)
        eng.append(pcm[i:i + n])
        got = last = due
        turn()
    eng.finish()
    eng.lines.take()
    return notes


def send(a):
    sound, step = RUNS[a.name]
    path = a.home / "runs" / f"{a.name}.jsonl"
    if path.exists():
        raise SystemExit("이미 보낸 기록이 있다. 다시 보내지 않는다")
    if a.mock:
        pcm, clock = b"\0\0" * stt.SR * 20, stt.VirtualClock()
        service, ledger = tr.MockService(punct_every=6, final_s=7.0), usage.Usage(a.home / "usage-mock.json", usage.price()["usd_per_second"], 1.0)
    else:
        from faster_whisper import decode_audio
        pcm = (decode_audio(str(a.audio / f"{sound}.wav"), sampling_rate=stt.SR).clip(-1, 1) * 32767).astype("<i2").tobytes()
        clock, service = stt.RealClock(), tr.Service(a.aws_profile)
        ledger = usage.Usage(a.aws_usage_file, usage.price()["usd_per_second"], 1.0)
    seconds = len(pcm) / 2 / stt.SR
    if budget(a.home) + seconds > BUDGET_S:
        raise SystemExit("A가 보낼 수 있는 음성을 넘는다. 보내지 않는다")
    if not a.mock and (ledger.blocked() or (ledger.today_s() + seconds) * ledger.rate > ledger.limit):
        raise SystemExit("하루 금액 한도를 넘거나 금액 기록을 쓸 수 없다. 보내지 않는다")
    before = ledger.today_s()
    if sound == "rec" and not a.mock and not opted_out(a.aws_profile):
        raise SystemExit("음성 사용 거부 설정을 확인하지 못했다. 보내지 않는다")
    log = Log(path)
    log.write(["start", 0.0, {"sound": sound, "step": step, "seconds": seconds, "opt_out": sound == "rec" and not a.mock}])
    eng = tr.Engine(timed_service(service, log.write, clock.now), ledger)
    if isinstance(clock, stt.RealClock):
        clock.t0 = time.perf_counter()  # 재생을 누른 때
    eng.lines = Recorder(log.write, clock.now)
    notes = stream(eng, pcm, step, clock)
    budget(a.home, eng.sent_s)
    log.write(["end", clock.now(), {**eng.stats(), "notes": notes, "ledger_before_s": before, "ledger_after_s": ledger.today_s()}])
    log.close()
    print(a.name, eng.stats(), f"금액 기록 {before:.1f} → {ledger.today_s():.1f}초", *notes)


# 화면 재생 ---------------------------------------------------------------------------------
SCRIPT = r"""
<script>
const timing = { draws: [], sync: [] };
new MutationObserver(ms => { for (const m of ms) for (const el of m.addedNodes) if (el.className === "line") {
  const row = { id: +el.id.slice(4), added: Date.now() / 1000 }; timing.draws.push(row);
  requestAnimationFrame(() => setTimeout(() => { row.painted = Date.now() / 1000; }, 0));  // 다음 화면을 그린 직후
} }).observe($("subs"), { childList: true });
timing.run = async file => {
  timing.state = "준비"; timing.draws.length = 0; timing.sync.length = 0;
  try {
    await review.until(() => sttConf); if (review.name !== file) await review.load(file);
    for (const id of ["ai", "ctx", "fix"]) review.set(id, false);
    if (document.hidden) throw new Error("창이 가려져 있다");
    const c = await (await fetch("/timing/check", { method: "POST" })).json(); if (!c.ok) throw new Error(c.error);
    const w = review.watch(), errors0 = review.errors.length;
    timing.pressed = Date.now() / 1000; $("play").click();
    await review.until(() => sid && playing); timing.state = "재생 중";
    const iv = setInterval(() => { if (playing && !audio.paused) timing.sync.push([Date.now() / 1000, audio.currentTime]); }, 1000);
    await review.until(() => !sid, (audio.duration + 60) * 1000); clearInterval(iv); w.on = false; await review.sleep(300);
    const ok = await fetch("/timing/save", { method: "POST", body: JSON.stringify({ file, stt: sttConf.name, pressed: timing.pressed, draws: timing.draws, sync: timing.sync, watch: w,
      errors: review.errors.slice(errors0), stt_msg: $("stt_msg").textContent, checks: [$("ai").checked, $("ctx").checked, $("fix").checked] }) });
    timing.state = ok.ok ? "끝" : "저장 실패";
  } catch (e) { timing.state = "오류: " + e.message; }
};
</script></body>"""


def serve(a):
    """시연 페이지를 그대로 켜고, 받은 결과와 화면에 그린 시각만 옆에서 적는다. 재생은 이 도구의 확인(/timing/check) 직후에만 된다."""
    runs, state = a.home / "runs", {"ok_until": 0.0, "log": None, "engine": None}
    runs.mkdir(parents=True, exist_ok=True)
    make_handler, base_engine, base_service = live.make_handler, tr.Engine, tr.Service
    if a.mock:
        name = "screen-mock"
        tr.Service = lambda profile: tr.MockService(punct_every=8)
        check = lambda: ""
    else:
        name = SCREEN
        check = lambda: ("이미 보낸 기록이 있다" if (runs / f"{name}.jsonl").exists() else
                         "A가 보낼 수 있는 음성을 넘는다" if budget(a.home) + 600 > BUDGET_S else
                         "" if opted_out(a.aws_profile) else "음성 사용 거부 설정을 확인하지 못했다")

    class Engine(base_engine):
        def __init__(self, service, ledger):
            if time.time() > state["ok_until"]:
                raise ValueError("이 도구에서는 timing.run()으로만 재생한다")
            state["ok_until"] = 0.0
            state["log"] = log = Log(runs / f"{name}.jsonl")
            fresh = base_service(a.aws_profile) if not a.mock else tr.MockService(punct_every=8)
            super().__init__(timed_service(fresh, log.write, time.time), ledger)
            self.lines, state["engine"], self.before = Recorder(log.write, time.time), self, ledger.today_s()
            log.write(["start", time.time(), {"sound": "rec", "step": "화면", "opt_out": not a.mock}])

    def wrapped(app, *args):
        class Handler(make_handler(app, *args)):
            def _send(self, code, body, ctype="application/json; charset=utf-8"):
                if self.path == "/" and isinstance(body, bytes):
                    body = body.replace(b"</body>", voice_review.HARNESS.encode("utf-8")).replace(b"</body>", SCRIPT.encode("utf-8"))
                super()._send(code, body, ctype)

            def do_GET(self):
                if self.path.startswith("/review/audio/") and self._host_ok():
                    f = a.audio / {"rec.wav": "rec.wav", "syn.wav": "syn.wav"}.get(self.path[14:], "없음")
                    return self._send(200, f.read_bytes(), "application/octet-stream") if f.exists() else self._send(404, {})
                super().do_GET()

            def do_POST(self):
                if self.path == "/timing/check" and self._host_ok():
                    why = check()
                    state["ok_until"] = 0.0 if why else time.time() + 15
                    return self._send(200, {"ok": not why, "error": why})
                if self.path == "/timing/save" and self._host_ok():
                    shot, eng = json.loads(self._body(20_000_000)), state["engine"]
                    if not a.mock:
                        budget(a.home, eng.sent_s)
                    state["log"].write(["end", time.time(), {**eng.stats(), "screen": shot, "positions": app.session.positions,
                                                             "ledger_before_s": eng.before, "ledger_after_s": eng.usage.today_s()}])
                    state["log"].close()
                    return self._send(200, {"ok": True})
                super().do_POST()
        return Handler
    live.make_handler, live.transcribe.Engine = wrapped, Engine
    live.main(["--mode", "mock" if a.mock else "real", "--port", str(a.port), "--private-dir", str(a.home / "live"), "--out", str(a.home / "out"),
               *(["--aws-usage-file", str(a.home / "usage-mock.json")] if a.mock else ["--aws-profile", a.aws_profile, "--aws-usage-file", str(a.aws_usage_file)])])


# 채점 -------------------------------------------------------------------------------------
def to_file_time(events, end):
    """화면 재생 기록의 시각(시계)과 단어 위치(받은 음성)를 원본 파일의 시각으로 옮긴다. 반환: (옮긴 기록, 시계 - 파일 시각)."""
    offset = percentile([w - p for w, p in end["screen"]["sync"]], 50)
    shift = percentile([p - r for r, p in end["positions"]], 50)  # 재생 시작 때 빠진 소리만큼
    out = []
    for kind, t, *args in events:
        if kind == "result":
            args = [args[0], args[1] + shift]
        elif kind == "tick":
            args = [args[0] + shift]
        elif kind == "take":
            args = [[(s + shift, e + shift, x) for s, e, x in args[0]]]
        out.append([kind, t - offset, *args])
    return out, offset


def words_of(events):
    """단어마다 [시작, 끝, 처음 온 시각, '더 바꾸지 않음'(Stable) 표시가 처음 온 시각(없으면 None), 구간이 확정된 시각(없으면 None)]. 문장부호는 뺀다.
    AWS는 구간을 확정할 때도 단어마다 이 표시를 붙인다. 그때 처음 표시된 단어도 센다."""
    out = {}
    for kind, t, *args in events:
        if kind != "result":
            continue
        r, offset = args
        for i, it in enumerate((r.get("Alternatives") or [{}])[0].get("Items", [])):
            if it.get("Type") == "punctuation":
                continue
            w = out.setdefault((r["ResultId"], i), [0, 0, t, None, None])
            w[0], w[1] = it["StartTime"] + offset, it["EndTime"] + offset
            if it.get("Stable") and w[3] is None:
                w[3] = t
            if not r.get("IsPartial", True) and w[4] is None:
                w[4] = t
    return sorted(out.values())


def stage(values, missing=0, note=""):
    """시간 한 줄(ms). 없는 것은 수를 따로 세고 보통·느릴 때·가장 느릴 때에는 넣지 않는다."""
    return {"n": len(values), "missing": missing, "p50_ms": pct(values, 50), "p95_ms": pct(values, 95),
            "max_ms": round(max(values) * 1000, 1) if values else None, "note": note}


def stages(events, end, sentences, subs, screen=None):
    """①~④(화면 기록이면 ⑤까지)의 시간. subs: ㄴ(현재 방식)으로 완성된 줄."""
    login = [x[2] for x in events if x[0] == "login"]
    connect = [(x[1], x[2]) for x in events if x[0] == "connect"]
    first_ok = connect[:1]
    words = words_of(events)
    mid = lambda w: (w[0] + w[1]) / 2
    first = [min((w[2] for w in words if s <= mid(w) <= e), default=None) for s, e, _ in sentences]
    marked = [w for w in words if w[3] is not None]
    rows, _ = stt.match([(s, e) for s, e, _ in sentences], subs)
    done = [r["latency_s"] for r in rows if r["status"] == stt.CONFIRMED]
    out = {
        "① 로그인 정보 읽기": stage(login),
        "① 연결": stage([d - sum(login) for _, d in first_ok], note="연결 한 번. 로그인 정보 읽는 시간은 뺌"),
        "② 첫 글자": stage([f - s for (s, _, _), f in zip(sentences, first) if f is not None], first.count(None)),
        "③ 단어 확정": stage([w[3] - w[1] for w in marked], len(words) - len(marked),
                         f"없음 = 끝까지 표시가 오지 않은 단어. {sum(w[3] == w[4] for w in marked)}개는 구간이 확정될 때 처음 표시됨"),
        "③ 구간 확정": stage([w[4] - w[1] for w in words if w[4] is not None], sum(w[4] is None for w in words)),
        "④ 줄 완성(문장 끝부터)": stage(done, len(rows) - len(done)),
        "참고: 줄 완성(줄 끝부터)": stage([x["confirmed_at"] - x["end"] for x in subs]),
    }
    if screen:
        offset, shot = screen
        if first_ok:
            opened = first_ok[0][0] + offset - shot["pressed"]  # 누른 때부터 연결까지. 로그인 정보 읽는 시간은 뺀다
            out["① 연결"] = stage([opened - sum(login)], note="재생을 누른 때부터, 로그인 정보 읽는 시간은 뺌")
        drawn = {d["id"]: d.get("painted") for d in shot["draws"]}
        lag = [drawn[i] - offset - x["confirmed_at"] for i, x in enumerate(subs, 1) if drawn.get(i)]
        out["⑤ 화면 표시"] = stage(lag, len(subs) - len(lag))
        out["참고: 줄 끝부터 화면까지"] = stage([drawn[i] - offset - x["end"] for i, x in enumerate(subs, 1) if drawn.get(i)])
    return out


def wrong_warns(subs, ref, criteria):
    """대본의 한 문장 안에 없는 표현으로 울린 규칙 경고 수(LC-17과 같은 셈을 한 줄·두 줄 검사 모두에 쓴다)."""
    flat = ["".join(x.split()) for x in ref.splitlines()]
    hits = [h for a, b in zip([None, *subs], subs) for h in judge.rule_hits(b["text"], criteria) + judge.joined_hits(a, b, criteria)]
    return sum(not any("".join(w.split()) in x for x in flat) for _, w in hits)


def compare(events, src, criteria):
    """같은 기록에 세 방식을 적용한 표."""
    rows = []
    for m, make in MAKE.items():
        lines = make()
        subs, _ = replay(events, lines)
        r = stt_vs.score({"subs": subs, "partials": [], "gaps": [], "sent_s": 0.0, "revised_lines": len(lines.revised)},
                         src["sentences"], src["ref"], src["window"], src["words"], criteria, 0.0)
        ok, _ = stt.match([(s, e) for s, e, _ in src["sentences"]], subs)
        t = stage([x["latency_s"] for x in ok if x["status"] == stt.CONFIRMED])
        rows.append({"method": m, "name": METHODS[m], "chars_pct": round(100 * (1 - r["cer"]), 1), "chars_raw_pct": round(100 * (1 - r["cer_raw"]), 1),
                     "word_hits": r["word_hits"], "word_total": r["word_total"], "line_p50_ms": r["line_p50_ms"], "line_p95_ms": r["line_p95_ms"], "line_max_ms": t["max_ms"],
                     "lines": len(subs), "sentences": r["sentences"], "missed": r["sentence_missed"], "revised_lines": r["revised_lines"],
                     "rule_criteria": r["rule_criteria"], "rule_hits": r["rule_hits"],
                     "rule_wrong": wrong_warns(subs, src["ref"], criteria) if src["full_ref"] else UNKNOWN,
                     "punct_lines": sum(not any(c.isalnum() for c in x["text"]) for x in subs)})
    return rows


def checks(rec, syn, syn_now):
    """재기 전에 정한 기준 1~4(Issue #28). rec, syn: 같은 방식의 녹음·합성 행. syn_now: 합성의 현재 방식(ㄴ) 행."""
    fast = lambda r: isinstance(r["line_p95_ms"], (int, float)) and r["line_p95_ms"] <= 3000
    return {"1 인식률": all(r["chars_pct"] >= 70 and r["word_hits"] >= 0.7 * r["word_total"] for r in (rec, syn)),
            "2 시간": fast(rec) and fast(syn),
            "3 경고": syn["rule_criteria"] == 7 and syn["rule_wrong"] <= syn_now["rule_wrong"],
            "4 빠짐": all(r["missed"] <= 0.02 * r["sentences"] for r in (rec, syn))}


def choose(table):
    """table[보낸 단위][소리][방식] → 단위마다 통과 여부와 고른 방식, 화면이 보낼 단위. 줄 완성은 실제 녹음의 p95로 견준다."""
    out = {}
    for step in ("0.1", "0.5"):  # 화면 기록에는 합성이 없어 고르는 데 쓰지 않는다
        by = table[step]
        passed = {m: checks(by["rec"][m], by["syn"][m], by["syn"]["ㄴ"]) for m in METHODS}
        good = [m for m in METHODS if all(passed[m].values())]
        p95 = {m: by["rec"][m]["line_p95_ms"] for m in good}
        best = min(good, key=p95.get, default=None)
        if "ㄴ" in good and p95["ㄴ"] - p95[best] <= 200:
            best = "ㄴ"
        out[step] = {"checks": passed, "picked": best, "p95_ms": p95.get(best)}
    a, b = out["0.1"], out["0.5"]
    use = "0.1" if a["picked"] and b["picked"] and b["p95_ms"] - a["p95_ms"] > 300 else "0.5" if b["picked"] else None
    return {"steps": out, "send_step": use, "method": out[use]["picked"] if use else None,
            "note": "고른 방식이 없으면(null) 멈추고 사용자에게 묻는다"}


def sources(home=HOME):
    words = lambda p: live.read_words(p)
    rec, syn = home / "compare" / "real", home / "correct-qa"
    return {"rec": {"sentences": [(x["start"], x["end"], x["text"]) for x in read_jsonl(rec / "sentences.jsonl")],
                    "ref": (rec / "reference.txt").read_text(encoding="utf-8-sig"), "words": words(rec / "words.txt"), "full_ref": False,
                    "window": tuple(json.loads((rec / "reference.window.json").read_text(encoding="utf-8")).values())},
            "syn": {"sentences": [tuple(x) for x in json.loads((home / "stt-vs" / "real" / "합성" / "sentences.json").read_text(encoding="utf-8"))],
                    "ref": (syn / "정답-합성18문장.txt").read_text(encoding="utf-8-sig"), "words": words(syn / "단어-합성.txt"), "full_ref": True, "window": (0.0, 101.937)}}  # 합성 음성 길이. LC-37과 같은 구간


def whisper_rows(srcs, criteria, home=HOME):
    """참고: 저장된 Whisper 자막을 같은 규칙으로 다시 센다."""
    v = home / "stt-vs" / "real" / "합성" / "runs"
    o = home / "compare-overlap" / "real" / "runs"
    found = [("rec", "Whisper 2초", o / "buf2-sil0.3.jsonl"), ("rec", "Whisper 3초", o / "buf3-sil0.3.jsonl"), ("rec", "Whisper 3초(1초 겹침)", o / "buf3-sil0.3-ov1.jsonl"),
             ("syn", "Whisper 2초", v / "w2-1.json"), ("syn", "Whisper 3초(1초 겹침)", v / "w3-1.json")]
    out = []
    for sound, name, p in found:
        subs = read_jsonl(p) if p.suffix == ".jsonl" else json.loads(p.read_text(encoding="utf-8"))["subs"]
        s = srcs[sound]
        r = stt_vs.score({"subs": subs, "partials": [], "gaps": [], "sent_s": 0.0, "revised_lines": 0}, s["sentences"], s["ref"], s["window"], s["words"], criteria, 0.0)
        out.append({"record": "저장된 자막", "sound": sound, "step": "", "method": "참고", "name": name, "chars_pct": round(100 * (1 - r["cer"]), 1),
                    "chars_raw_pct": round(100 * (1 - r["cer_raw"]), 1), "word_hits": r["word_hits"], "word_total": r["word_total"], "line_p50_ms": r["line_p50_ms"],
                    "line_p95_ms": r["line_p95_ms"], "lines": len(subs), "sentences": r["sentences"], "missed": r["sentence_missed"], "rule_criteria": r["rule_criteria"],
                    "rule_hits": r["rule_hits"], "rule_wrong": wrong_warns(subs, s["ref"], criteria) if s["full_ref"] else UNKNOWN})
    return out


def score(a):
    srcs, criteria = sources(a.source_home), load("criteria.json")["criteria"]
    table, methods, parts, each, summary = {}, [], [], [], {"records": {}}
    for name in [*RUNS, SCREEN]:
        path = a.home / "runs" / f"{name}.jsonl"
        if not path.exists():
            continue
        events = read_jsonl(path)
        head, end = events[0][2], events[-1][2] if events[-1][0] == "end" else None
        if end is None:
            raise SystemExit(f"{name}: 끝까지 받지 못한 기록이다")
        screen = None
        events = [x for x in events if x[0] not in ("start", "end")]
        again, lived = replay(events, Lines())
        same = again == lived  # 시각을 옮기기 전에 견준다
        if name == SCREEN:
            events, offset = to_file_time(events, end)
            screen, again = (offset, end["screen"]), replay(events, Lines())[0]
        info = summary["records"][name] = {"lines_live": len(lived), "lines_replayed": len(again), "same": same, "sent_s": end["sent_s"], "error": end["error"],
                                           "reconnects": end["reconnects"], "gap_s": end["gap_s"], "ledger_s": [round(end["ledger_before_s"], 3), round(end["ledger_after_s"], 3)],
                                           "opt_out_checked": head["opt_out"], "results": sum(x[0] == "result" for x in events)}
        if screen:
            info["screen"] = {k: screen[1]["watch"][k] for k in ("hidden", "max_gap_ms", "timer_gap_ms")} | {"page_errors": len(screen[1]["errors"]), "shown": len(screen[1]["draws"])}
        if head["sound"] == "silent":
            info["note"] = "소리 없는 파일. 줄이 나오면 지어낸 자막이다"
            continue
        src = srcs[head["sound"]]
        base = {"record": name, "sound": head["sound"], "step": head["step"]}
        parts += [{**base, "stage": k, **v} for k, v in stages(events, end, src["sentences"], again, screen).items()]
        got = [{**base, **r} for r in compare(events, src, criteria)]
        methods += got
        table.setdefault(str(head["step"]), {})[head["sound"]] = {r["method"]: r for r in got}
        for m, make in MAKE.items():
            rows, _ = stt.match([(s, e) for s, e, _ in src["sentences"]], replay(events, make())[0])
            each += [{**base, "method": m, "sentence": r["idx"], "start_s": round(r["start"], 3), "end_s": round(r["end"], 3),
                      "line_ms": round(r["latency_s"] * 1000, 1) if r["status"] == stt.CONFIRMED else ""} for r in rows]
    if all(set(table.get(s, {})) == {"rec", "syn"} for s in ("0.1", "0.5")):
        summary["choice"] = choose(table)
    else:
        summary["choice"] = UNKNOWN
    summary["sent_s"] = round(sum(r["sent_s"] for r in summary["records"].values()), 1)
    summary["ollama_calls"] = 0
    if a.whisper:
        methods += whisper_rows(srcs, criteria, a.source_home)
    a.out.mkdir(parents=True, exist_ok=True)
    fields = ["record", "sound", "step", "method", "name", "chars_pct", "chars_raw_pct", "word_hits", "word_total", "line_p50_ms", "line_p95_ms", "line_max_ms", "lines", "sentences",
              "missed", "revised_lines", "rule_criteria", "rule_hits", "rule_wrong", "punct_lines"]
    write_csv(a.out / "real-stt-timing-methods.csv", fields, [{k: r.get(k, "") for k in fields} for r in methods])
    write_csv(a.out / "real-stt-timing-stages.csv", ["record", "sound", "step", "stage", "n", "missing", "p50_ms", "p95_ms", "max_ms", "note"], parts)
    write_csv(a.out / "real-stt-timing-sentences.csv", ["record", "sound", "step", "method", "sentence", "start_s", "end_s", "line_ms"], each)
    (a.out / "real-stt-timing.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Transcribe 시간 측정과 줄 나누는 방식 비교(LC-39)")
    ap.add_argument("cmd", choices=["send", "serve", "score"])
    ap.add_argument("--name", choices=list(RUNS))
    ap.add_argument("--mock", action="store_true", help="모의 Transcribe로 확인한다. AWS를 부르지 않는다")
    ap.add_argument("--aws-profile")
    ap.add_argument("--aws-usage-file", type=Path, default=HOME / "aws-usage.json")
    ap.add_argument("--home", type=Path, default=HOME / "stt-timing", help="기록 폴더(저장소 밖)")
    ap.add_argument("--source-home", type=Path, default=HOME, help="정답과 이전 자막이 있는 폴더(저장소 밖)")
    ap.add_argument("--audio", type=Path, default=HOME / "voice-review" / "audio")
    ap.add_argument("--port", type=int, default=8795)
    ap.add_argument("--out", type=Path, default=Path("results"))
    ap.add_argument("--no-whisper", dest="whisper", action="store_false")
    a = ap.parse_args(argv)
    if a.cmd == "send" and not a.name:
        ap.error("send에는 --name이 필요하다")
    if a.cmd != "score" and not a.mock and not a.aws_profile:
        ap.error("실제로 보내려면 --aws-profile이 필요하다")
    if a.mock and a.home == HOME / "stt-timing":
        ap.error("모의 실행은 --home을 따로 준다(실제 기록과 섞지 않는다)")
    {"send": send, "serve": serve, "score": score}[a.cmd](a)


if __name__ == "__main__":
    main()
