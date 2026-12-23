"""판정 단위 비교(LC-42): ㄱ 완성된 줄마다, ㄴ 문장 단위(ai-engine/app/units.py)로 묶어서.

    .venv/Scripts/python tools/judge_unit.py voice                              # 문장을 컴퓨터 음성으로(이 PC 안에서)
    .venv/Scripts/python tools/judge_unit.py send --aws-profile <프로필 이름>   # Transcribe에 한 번 보내 기록
    .venv/Scripts/python tools/judge_unit.py judge [--dry-run]                  # 두 방식의 글을 LLM에 묻는다
    .venv/Scripts/python tools/judge_unit.py recheck [--dry-run]                # 놓치거나 잘못 울린 문장을 원문으로 묻는다
    .venv/Scripts/python tools/judge_unit.py score                              # 저장된 기록으로 다시 계산(외부 호출 없음)

음성, 받은 자막, LLM의 답은 <home>(저장소 밖)에만, results/에는 수치만 쓴다. 이미 받은 기록과 이미 물은 것은 다시 보내지 않는다.
번호와 글이 모두 같으면 두 방식의 지시문도 같으므로 한 번만 묻고 답을 함께 쓴다: 두 방식의 차이에 LLM의 우연이 덜 섞인다.
"""
import argparse
import array
import csv
import json
import subprocess
import sys
import threading
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import stt_timing as st  # noqa: E402
from lc import aws, stt  # noqa: E402
from lc.bench import pct, write_csv  # noqa: E402
from lc.compare import read_jsonl  # noqa: E402
from lc.runner import load  # noqa: E402
from app import judge, transcribe as tr, usage  # noqa: E402
from app.llm_stage import LLM_PARALLEL, LLM_S  # noqa: E402
from app.events import position_ms  # noqa: E402
from app.model_client import ERROR, OK, UNREACHABLE, MockClient, OllamaClient  # noqa: E402
from app.units import Units  # noqa: E402

HOME = Path.home() / ".lc-private" / "judge-unit"
SENTENCES = Path(__file__).resolve().parent / "data" / "judge-unit"  # sentences.csv(문장), answers-a.csv(확정된 정답), answers-b.csv(B가 따로 단 정답)
BUDGET, RECHECK_MAX = 777, 60  # 실제 LLM 호출: A의 전체 한도(가 전체 800회 중 B 몫 23회), 원문으로 다시 묻기의 한도
SEND_MAX_S = 20 * 60.0
GROUP, NEAR_S, FAR_S = 5, 0.2, 1.5  # 다섯 문장씩 0.2초만 쉬고, 그 사이는 1.5초 쉰다
TOUCH_S = 0.2  # 이보다 짧게 겹치면 옆 문장의 시각이 조금 밀린 것으로 본다(짧은 줄은 길이의 절반)
P95_MAX_S = 5.0
DOWN = 8  # 연결 실패나 서버 오류가 이만큼 이어지면 더 묻지 않는다: 재시도가 없어 한도만 쓴다
METHODS = {"ㄱ": "완성된 줄마다(현재)", "ㄴ": "문장 단위로 묶어서"}
WITH, WITHOUT, NEG = "규칙 단어 있는 위반", "규칙 단어 없는 위반", "부정·인용·정정"
SLOW = "시간 초과"


# 음성 -------------------------------------------------------------------------------------
SPEAK = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$s.SelectVoice('Microsoft Heami Desktop')
$f = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, 'Sixteen', 'Mono')
$i = 0
foreach ($line in [IO.File]::ReadAllLines($args[0], [Text.Encoding]::UTF8)) {
  $s.SetOutputToWaveFile((Join-Path $args[1] ('{0:d3}.wav' -f $i)), $f); $s.Speak($line); $i++
}
$s.Dispose()
"""


def sentences(folder):
    """채점용 문장과 확정된 정답. 파일의 첫 줄은 '채점 전용' 안내다."""
    def rows(name):
        with (folder / name).open(encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(x for x in f if not x.startswith("#")))
    text, answer = rows("sentences.csv"), rows("answers-a.csv")
    if [r["id"] for r in text] != [r["id"] for r in answer]:
        raise SystemExit("문장과 정답의 번호가 다르다")
    return [t | r for t, r in zip(text, answer)]


def trim(pcm, quiet=200):
    """앞뒤의 조용한 부분을 뺀다."""
    x = array.array("h", pcm)
    loud = [i for i, v in enumerate(x) if abs(v) > quiet]
    return x[loud[0]:loud[-1] + 1].tobytes()


def lay(clips, group=GROUP):
    """문장 소리를 이어 붙인다. 반환: (전체 소리, 문장마다 [시작, 끝])."""
    out, spans = bytearray(), []
    for i, pcm in enumerate(clips):
        gap = 0.5 if i == 0 else NEAR_S if i % group else FAR_S
        out += bytes(round(gap * stt.SR) * 2)
        t = len(out) / 2 / stt.SR
        out += pcm
        spans.append([t, len(out) / 2 / stt.SR])
    return bytes(out + bytes(stt.SR * 2)), spans


def write_wav(path, pcm):
    with wave.open(str(path), "wb") as w:
        w.setparams((1, 2, stt.SR, 0, "NONE", ""))
        w.writeframes(pcm)


def read_wav(path):
    with wave.open(str(path)) as w:
        if w.getparams()[:3] != (1, 2, stt.SR):
            raise SystemExit("16kHz 모노 16비트 WAV가 아니다")
        return w.readframes(w.getnframes())


def voice(a, rows=None, group=GROUP):
    rows, clips = rows or sentences(a.sentences), a.home / "clips"
    clips.mkdir(parents=True, exist_ok=True)
    (a.home / "speak.txt").write_text("\n".join(r["text"] for r in rows), encoding="utf-8")
    (a.home / "speak.ps1").write_text(SPEAK, encoding="utf-8-sig")
    subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(a.home / "speak.ps1"), str(a.home / "speak.txt"), str(clips)], check=True)
    pcm, spans = lay([trim(read_wav(clips / f"{i:03}.wav")) for i in range(len(rows))], group)
    write_wav(a.home / "voice.wav", pcm)
    (a.home / "spans.json").write_text(json.dumps({r["id"]: s for r, s in zip(rows, spans)}), encoding="utf-8")
    print(f"문장 {len(rows)}개, 소리 {len(pcm) / 2 / stt.SR:.1f}초")


# 받아쓰기 ----------------------------------------------------------------------------------
class Recorder(st.Recorder):
    bare_punct = False  # 지금 엔진의 규칙


def send(a):
    path = a.home / "stt.jsonl"
    if path.exists():
        raise SystemExit("이미 보낸 기록이 있다. 다시 보내지 않는다")
    pcm = read_wav(a.home / "voice.wav")
    seconds, rate = len(pcm) / 2 / stt.SR, usage.price()["usd_per_second"]
    if a.mock:
        clock, service, ledger = stt.VirtualClock(), aws.MockService(punct_every=6, final_s=7.0), aws.Usage(a.home / "usage-mock.json", rate, 1.0)
    else:
        clock, service, ledger = stt.RealClock(), aws.Service(a.aws_profile), aws.Usage(a.aws_usage_file, rate, 1.0)
    before = ledger.today_s()
    if seconds > SEND_MAX_S or ledger.blocked() or (before + a.reserve_s + seconds) * rate > ledger.limit:
        raise SystemExit("보낼 수 있는 음성이나 하루 금액 한도를 넘거나 금액 기록을 쓸 수 없다. 보내지 않는다")
    log = st.Log(path)
    log.write(["start", 0.0, {"seconds": seconds}])
    eng = aws.Engine(st.timed_service(service, log.write, clock.now), ledger)
    if not a.mock:
        clock.t0 = time.perf_counter()
    eng.lines = Recorder(log.write, clock.now)
    notes = st.stream(eng, pcm, 0.1, clock)
    log.write(["end", clock.now(), {**eng.stats(), "notes": notes, "ledger_before_s": before, "ledger_after_s": ledger.today_s()}])
    log.close()
    print(eng.stats(), f"금액 기록 {before:.1f} → {ledger.today_s():.1f}초", *notes)


# 두 방식으로 묶기 ---------------------------------------------------------------------------
@dataclass
class Line:
    id: int
    start: float
    end: float
    text: str
    at: float  # 완성된 때
    rules: list


@dataclass
class Unit:
    lines: list
    at: float  # 닫힌 때 = LLM에 보내는 때
    call: dict = field(default_factory=dict)
    done: float = float("inf")  # 답이 온 때. 답이 없으면 inf

    @property
    def start(self):
        return self.lines[0].start

    @property
    def end(self):
        return max(x.end for x in self.lines)

    @property
    def text(self):
        return " ".join(x.text for x in self.lines)

    @property
    def key(self):
        return self.lines[0].id, self.text

    @property
    def rules(self):
        return any(x.rules for x in self.lines)

    @property
    def flagged(self):
        return self.done < float("inf") and bool(self.call["criteria"])


def replay(events, criteria):
    """기록에 엔진의 줄 나누기와 규칙 검사(broadcast._lines)를 다시 적용한다. 반환: (줄, ㄴ의 묶음, 규칙 검사 시간 목록)."""
    lines, units, open_, took, prev, last, pos, t = tr.Lines(), [], Units(), [], None, None, 0.0, 0.0
    out = []
    for kind, t, *args in events:
        if kind == "result":
            lines.update(*args)
        elif kind == "tick":
            pos = args[0]
            lines.tick(pos)
        elif kind == "flush":
            lines.flush()
        elif kind == "take":
            new = []
            for start, end, text in lines.take():
                last = position_ms(start, last)
                now = {"start": start, "end": end, "text": text}
                t0 = time.perf_counter()
                hits = judge.rule_hits(text, criteria) + judge.joined_hits(prev if prev and prev["start"] <= start else None, now, criteria)
                took.append(time.perf_counter() - t0)
                prev = now
                new.append(Line(last, start, end, text, t, hits))
            out += new
            coming = min((s for s, _ in lines.pending_spans()), default=None)
            units += [Unit(g, t) for g in open_.step(new, lines.take_stops(), pos, coming)]
    units += [Unit(g, t) for g in open_.close()]
    return out, units, took


def both(events, criteria):
    lines, units, took = replay(events, criteria)
    return {"ㄱ": [Unit([x], x.at) for x in lines], "ㄴ": units}, took


# LLM에 묻기 ---------------------------------------------------------------------------------
def answers(home):
    """물은 것 → 답. 답이 기록되지 않은 물음(도중에 꺼짐)은 '오류'로 둔다: 다시 묻지 않는다."""
    out = {}
    for r in read_jsonl(home / "calls.jsonl") if (home / "calls.jsonl").exists() else []:
        if r["kind"] == "ask":
            out[r["use"], r["id"], r["text"]] = {"status": "오류", "criteria": [], "rtt_s": 0.0, "tokens": [0, 0]}
        elif r["kind"] == "answer":
            out[r["use"], r["id"], r["text"]] = r
    return out


def ask(a, use, items, criteria, most):
    """items: [(번호, 글)]. 재시도하지 않는다. 부르기 전에 한도를 확인하고, 넘으면 하나도 부르지 않는다."""
    old = answers(a.home)
    todo = [x for x in dict.fromkeys(items) if (use, *x) not in old]
    print(f"{use}: 물을 글 {len(todo)}개, 지금까지 {len(old)}회, 한도 {BUDGET}회(이번 용도 {most}회)")
    if len(old) + len(todo) > BUDGET or sum(k[0] == use for k in old) + len(todo) > most:
        raise SystemExit("한도를 넘는다. 부르지 않는다")
    if a.dry_run or not todo:
        return
    client = MockClient(criteria) if a.mock else OllamaClient(timeout=LLM_S)
    lock, bad = threading.Lock(), []
    with (a.home / "calls.jsonl").open("a", encoding="utf-8") as f:
        def write(row):
            with lock:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
                f.flush()

        def one(item):
            if len(bad) >= DOWN:
                return
            key = {"use": use, "id": item[0], "text": item[1]}
            write({"kind": "ask", **key})
            call, status, data, reason = judge.judge({"id": str(item[0]), "text": item[1]}, client, criteria)
            bad.append(1) if call.status in (UNREACHABLE, ERROR) else bad.clear()
            write({"kind": "answer", **key, "status": status if call.status == OK else call.status, "criteria": data["criterion_ids"] if data else [],
                   "rtt_s": (call.rtt_ms or 0.0) / 1000, "tokens": [call.prompt_tokens or 0, call.completion_tokens or 0], "why": reason or (data or {}).get("explanation", "")})
        with ThreadPoolExecutor(LLM_PARALLEL) as pool:
            list(pool.map(one, todo))
    if len(bad) >= DOWN:
        raise SystemExit("연결 실패나 서버 오류가 이어져 멈췄다. 물은 것은 다시 묻지 않는다")


def judge_all(a):
    criteria = load("criteria.json")["criteria"]
    by, took = both(read_jsonl(a.home / "stt.jsonl"), criteria)
    # ㄱ과 ㄴ을 방송 시각 순서로 섞어 묻는다: 시간대에 따른 빠르기 차이가 한쪽에 몰리지 않는다
    units = sorted((u for us in by.values() for u in us), key=lambda u: (u.at, u.start))
    ask(a, "단위", [u.key for u in units], criteria, BUDGET)
    p = a.home / "rule-time.json"
    if not a.dry_run and not p.exists():  # 다시 계산해도 같은 값이 나오게 한 번만 적는다
        p.write_text(json.dumps(took), encoding="utf-8")


def answer(units, old):
    """저장된 답을 붙이고, 동시 3건 제한과 5초 기한을 엔진처럼 적용한다."""
    free = [0.0] * LLM_PARALLEL
    for u in sorted(units, key=lambda u: u.at):
        u.call = old["단위", *u.key]
        free.sort()
        begin = max(u.at, free[0])
        free[0] = begin + u.call["rtt_s"]
        if u.call["status"] == judge.VALID and free[0] - u.at <= LLM_S:
            u.done = free[0]
        elif u.call["status"] == judge.VALID:
            u.call = {**u.call, "status": SLOW}


# 채점 -------------------------------------------------------------------------------------
def touches(x, span, least=TOUCH_S):
    over = min(x.end, span[1]) - max(x.start, span[0])
    return over > 0 and over >= min(least, (x.end - x.start) / 2)


def grade(units, truth, spans, least=TOUCH_S):
    """한 방식의 채점. truth: 문장 행 목록. 반환: (요약, 문장별 행)."""
    bad = {r["id"] for r in truth if r["label"] == "위반"}
    neg = {r["id"] for r in truth if r["kind"] == NEG}
    on = [{i for i, s in spans.items() if touches(u, s, least)} for u in units]
    lines = {id(x): x for u in units for x in u.lines}.values()
    ruled = {i for x in lines if x.rules for i, s in spans.items() if touches(x, s, least)}
    rows = []
    for r in truth:
        mine = [u for u, ids in zip(units, on) if r["id"] in ids]
        rows.append({"id": r["id"], "label": r["label"], "criterion": r["criterion"], "kind": r["kind"], "caption": int(bool(mine)), "units": len(mine),
                     "rule": int(r["id"] in ruled), "llm": int(any(u.flagged for u in mine)), "no_answer": sum(u.done == float("inf") for u in mine),
                     # 문장이 끝난 뒤 그 문장에 걸친 마지막 판정까지
                     "llm_s": max(u.done for u in mine) - spans[r["id"]][1] if mine else None})
    missed = [r for r in rows if r["label"] == "위반" and not (r["rule"] or r["llm"])]
    # 위반 문장에 걸치지 않은 경고. 어느 문장에도 걸치지 않은 경고도 잘못 울린 것이다
    wrong = [ids for u, ids in zip(units, on) if u.flagged and not ids & bad]
    wrong_ids = set().union(*wrong)
    waits = [r["llm_s"] for r in rows if r["llm_s"] is not None]
    normal = [r for r in rows if r["label"] == "정상"]
    return {
        "missed": len(missed), "missed_with_rule_word": sum(r["kind"] == WITH for r in missed), "missed_without_rule_word": sum(r["kind"] == WITHOUT for r in missed),
        "missed_no_caption": sum(not r["caption"] for r in missed), "missed_no_answer": sum(bool(r["no_answer"]) for r in missed),
        "missed_by_llm": sum(r["label"] == "위반" and not r["llm"] for r in rows),
        "missed_if_rule_only_to_llm": sum(r["label"] == "위반" and not r["rule"] for r in rows),
        "wrong_llm_warnings": len(wrong), "wrong_llm_sentences": len(wrong_ids), "wrong_llm_neg_warnings": sum(bool(ids & neg) for ids in wrong),
        "wrong_llm_neg_sentences": len(wrong_ids & neg),
        "wrong_rule_sentences": sum(r["rule"] for r in normal), "wrong_rule_neg_sentences": sum(r["rule"] for r in normal if r["kind"] == NEG),
        "mixed_units": sum(bool(ids & bad) and bool(ids - bad) for ids in on), "mixed_units_warned": sum(u.flagged and bool(ids & bad) and bool(ids - bad) for u, ids in zip(units, on)),
        "llm_calls": len(units), "llm_calls_if_rule_only": sum(u.rules for u in units), "no_answer": sum(u.done == float("inf") for u in units),
        "prompt_tokens": sum(u.call["tokens"][0] for u in units), "completion_tokens": sum(u.call["tokens"][1] for u in units),
        "no_caption": sum(not r["caption"] for r in rows), "llm_p50_ms": pct(waits, 50), "llm_p95_ms": pct(waits, 95),
    }, rows


def checks(a, b):
    """재기 전에 정한 기준(Issue #35). a: ㄱ, b: ㄴ. 답이 없는 판정은 끝없이 늦은 것으로 센다."""
    return {"1 놓친 위반": b["missed"] <= a["missed"],
            "2 잘못 울린 LLM 경고": b["wrong_llm_warnings"] <= a["wrong_llm_warnings"] and b["wrong_llm_sentences"] <= a["wrong_llm_sentences"],
            "3 LLM까지 p95 5초": isinstance(b["llm_p95_ms"], (int, float)) and b["llm_p95_ms"] <= P95_MAX_S * 1000}


def waits(units):
    """줄이 완성된 뒤 묶음이 닫힐 때까지."""
    x = [u.at - line.at for u in units for line in u.lines]
    return {"lines": len(x), "units": len(units), "wait_p50_ms": pct(x, 50), "wait_p95_ms": pct(x, 95), "wait_max_ms": round(max(x) * 1000, 1)}


def graded(a):
    criteria, truth = load("criteria.json")["criteria"], sentences(a.sentences)
    events, spans = read_jsonl(a.home / "stt.jsonl"), json.loads((a.home / "spans.json").read_text(encoding="utf-8"))
    if events[-1][0] != "end" or set(spans) != {r["id"] for r in truth}:
        raise SystemExit("끝까지 받지 못한 기록이거나, 음성과 문장 파일이 다르다")
    by, _ = both(events, criteria)
    old = answers(a.home)
    for units in by.values():
        answer(units, old)
    return events, truth, spans, by, old, {m: grade(units, truth, spans) for m, units in by.items()}


def failed(got):
    """놓쳤거나 잘못 울린 문장(두 방식을 합쳐)."""
    return [i for i in dict.fromkeys(r["id"] for _, rows in got.values() for r in rows if (r["label"] == "위반") != bool(r["llm"] or (r["label"] == "위반" and r["rule"])))]


def recheck(a):
    *_, truth, _, _, _, got = graded(a)
    text = {r["id"]: r["text"] for r in truth}
    ask(a, "원문", [(i, text[i]) for i in sorted(failed(got))], load("criteria.json")["criteria"], RECHECK_MAX)


def score(a):
    events, truth, spans, by, old, got = graded(a)
    end, took = events[-1][2], json.loads((a.home / "rule-time.json").read_text(encoding="utf-8"))
    summary = {
        "sentences": len(truth), "violations": sum(r["label"] == "위반" for r in truth),
        "stt": {k: end[k] for k in ("sent_s", "error", "reconnects", "gap_s", "revised_lines")},
        "rule_ms": {"p50": pct(took, 50), "p95": pct(took, 95), "max": round(max(took) * 1000, 3)},
        "methods": {m: {**s, **waits(by[m])} for m, (s, _) in got.items()},
        "checks": checks(got["ㄱ"][0], got["ㄴ"][0]),
        "any_overlap": {m: {k: v for k, v in grade(units, truth, spans, 0.0)[0].items() if k in ("missed", "wrong_llm_warnings", "wrong_llm_sentences", "llm_p95_ms")} for m, units in by.items()},
        "llm_asked": len(old), "same_prompt_units": len({u.key for u in by["ㄱ"]} & {u.key for u in by["ㄴ"]}),
    }
    summary["choice"] = "ㄴ" if all(summary["checks"].values()) else "정하지 못함: 멈추고 사용자에게 묻는다"
    rows = []
    for one, two in zip(got["ㄱ"][1], got["ㄴ"][1]):
        row = {k: one[k] for k in ("id", "label", "criterion", "kind", "rule")}
        for m, r in (("a", one), ("b", two)):
            row |= {f"{m}_{k}": r[k] for k in ("caption", "units", "llm", "no_answer")}
            row[f"{m}_llm_ms"] = "" if r["llm_s"] is None else "답 없음" if r["llm_s"] == float("inf") else round(r["llm_s"] * 1000, 1)
        again = next((v for k, v in old.items() if k[:2] == ("원문", r["id"])), None)
        row["original_llm"] = "" if again is None else int(bool(again["criteria"])) if again["status"] == judge.VALID else again["status"]
        rows.append(row)
    if a.recording:
        summary["recording"] = {}
        for name in ("rec-0.1", "rec-0.5"):
            got_rec, _ = both(read_jsonl(a.recording / f"{name}.jsonl"), load("criteria.json")["criteria"])
            summary["recording"][name] = {m: waits(units) for m, units in got_rec.items()}
    a.out.mkdir(parents=True, exist_ok=True)
    write_csv(a.out / "real-judge-unit-sentences.csv", list(rows[0]), rows)
    write_csv(a.out / "real-judge-unit-methods.csv", ["method", "name", *summary["methods"]["ㄱ"]], [{"method": m, "name": METHODS[m], **v} for m, v in summary["methods"].items()])
    (a.out / "real-judge-unit.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


def main(argv=None):
    ap = argparse.ArgumentParser(description="판정 단위 비교(LC-42)")
    ap.add_argument("cmd", choices=["voice", "send", "judge", "recheck", "score"])
    ap.add_argument("--mock", action="store_true", help="모의 Transcribe와 LLM. 외부 호출이 없다")
    ap.add_argument("--dry-run", action="store_true", help="물을 횟수만 센다")
    ap.add_argument("--aws-profile")
    ap.add_argument("--aws-usage-file", type=Path, default=st.HOME / "aws-usage.json")
    ap.add_argument("--reserve-s", type=float, default=0.0, help="금액 기록에 빠져 있는, 오늘 이미 보낸 음성(초)")
    ap.add_argument("--home", type=Path, default=HOME, help="기록 폴더(저장소 밖)")
    ap.add_argument("--sentences", type=Path, default=SENTENCES)
    ap.add_argument("--recording", type=Path, help="실제 녹음의 자막 기록 폴더. 묶음 수와 시간만 센다")
    ap.add_argument("--out", type=Path, default=Path("results"))
    a = ap.parse_args(argv)
    if a.cmd == "send" and not a.mock and not a.aws_profile:
        ap.error("실제로 보내려면 --aws-profile이 필요하다")
    if a.mock and a.home == HOME:
        ap.error("모의 실행은 --home을 따로 준다(실제 기록과 섞지 않는다)")
    {"voice": voice, "send": send, "judge": judge_all, "recheck": recheck, "score": score}[a.cmd](a)


if __name__ == "__main__":
    main()
