"""정확도 시험: 자막 방식 6개와 판정 방식 비교(LC-23~LC-25).

    python -m lc.accuracy --mode mock                              # 합성 자료로 전체 흐름(외부 호출·GPU 없음)
    python -m lc.accuracy --mode real --step check                 # 자료와 채점한 수만 확인
    .venv/Scripts/python -m lc.accuracy --mode real --step stt     # 자막 비교(실제 시간 속도, Ollama 0회)
    .venv/Scripts/python -m lc.accuracy --mode real --step judge   # 판정 비교(Ollama Cloud 호출)

자료는 --base(기본 저장소 밖 ~/.lc-private/accuracy)의 input/녹음1·녹음2·대본 폴더에서 읽는다. 자막·판정 원문은 --base에만 쓰고,
results에는 숫자만 쓴다. 끝난 실행은 저장분을 다시 쓴다. 결과는 검토 후보 비교이며 법적 판정이 아니다.
"""
import argparse
import csv
import datetime as dt
import io
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import judge, stt, truth
from .bench import _NoGpu, pct, write_csv
from .compare import read_jsonl, word_recall, write_jsonl
from .model_client import OK, UNREACHABLE, MockClient, OllamaClient
from .runner import DATA, UNKNOWN, load

HOME = Path.home() / ".lc-private" / "accuracy"
LEDGER = HOME / "ollama-calls.jsonl"  # 실제 호출 장부. --base를 바꿔도 누적 횟수는 여기 하나로 센다
CALL_CAP = 700
REC1, REC2, SCRIPT = "녹음1", "녹음2", "대본"
MATERIALS = (REC1, REC2, SCRIPT)
AUDIO = {".mp3", ".wav", ".m4a", ".mp4", ".webm", ".ogg", ".flac", ".aac"}
TTS_NAME, TTS_VOICE, OWN_VOICE = "컴퓨터음성", "컴퓨터 음성", "직접 녹음"  # 대본 음성 파일 이름이 TTS_NAME으로 시작하면 컴퓨터 음성이다
NOW, THREE = "2초", "3초"
FAST = (2.0, 0.3)
METHODS = {NOW: [FAST], THREE: [(3.0, 0.3)], "5초": [(5.0, 0.5)], "10초": [(10.0, 0.5)],
           "2초+5초": [FAST, (5.0, 0.5)], "2초+10초": [FAST, (10.0, 0.5)]}  # 두 개면 [빠른 자막, 정밀 자막]
DUAL = [k for k, v in METHODS.items() if len(v) == 2]
SRC_FAST, SRC_PRECISE, SRC_TEXT = "빠른 자막", "정밀 자막", "대본 원문"
ONE, CONTEXT = "한 줄", "한 줄+앞 10초"
CONTEXT_S = 10.0
SKIP_FILE = "precise-skipped"  # 있으면 호출 상한 때문에 실제 녹음의 정밀 자막 판정을 뺀 실행이다
RULE, AI = "규칙", "AI"
SKIPPED = "측정 안 함"
WARN, PASS, GAP = "경고", "통과", "답 없음"
STT_FIELDS = ["mode", "material", "method", "audio_s", "wrong_chars", "ref_chars", "cer", "word_hits", "word_total", "sentences", "missed",
              "ghosts", "p50_ms", "p95_ms", "precise_p50_ms", "precise_p95_ms", "fast_wrong_chars", "fast_missed", "rtf",
              "gpu_peak_mib", "gpu_baseline_mib"]
JUDGE_FIELDS = ["mode", "material", "source", "unit", "judge", "lines", "violation_rows", "violations", "missed", "missed_strict", "missed_no_answer", "normals", "warnings",
                "false_alarms", "false_no_truth", "excluded_warnings", "mixed_warnings", "no_answer"]
CALL_FIELDS = ["mode", "material", "source", "unit", "line", "result", "call_status", "rtt_ms", "prompt_tokens", "completion_tokens"]


# ---- 자료 ----

def read_script():
    with (DATA / "accuracy_script.csv").open(encoding="utf-8-sig", newline="") as f:
        return [{"n": r["순서"], "text": r["문장"], "label": r["정답"]} for r in csv.DictReader(f)]


def only(files, what):
    if len(files) > 1:
        raise ValueError(f"{what} 파일이 {len(files)}개다. 하나만 둔다")
    return files[0] if files else None


def load_material(folder, name, limit):
    """자료 폴더 하나를 읽는다. 없으면 None. truths는 녹음이면 추출 파일의 행, 대본이면 문장(시각은 받아쓴 뒤 정한다)."""
    files = [p for p in sorted(folder.iterdir()) if p.is_file()] if folder.is_dir() else []
    audio = only([p for p in files if p.suffix.lower() in AUDIO], "음성")
    words_p = folder / "words.txt"
    m = {"name": name, "audio": audio, "words": None, "cut": 0, "duration": limit}
    if words_p.is_file():
        m["words"] = [w.strip() for w in truth.decode(words_p.read_bytes()).splitlines() if w.strip() and not w.startswith("#")] or None
    if name == SCRIPT:
        if not audio:
            return None
        m["truths"], m["duration"], m["voice"] = read_script(), 3600.0, TTS_VOICE if audio.name.startswith(TTS_NAME) else OWN_VOICE
        return m
    table = only([p for p in files if p.suffix.lower() in (".csv", ".txt", ".ods", ".xlsx") and p != words_p], "정답")
    if not audio or not table:
        return None
    rows = truth.read_rows(table.read_bytes())
    m["truths"] = [r for r in rows if r["end"] <= limit + 0.05]
    m["cut"] = len(rows) - len(m["truths"])
    if not m["truths"]:
        raise ValueError("채점할 행이 없다")
    m["duration"] = m["truths"][-1]["end"]  # 정답이 있는 데까지만 받아쓴다: 정답 없는 꼬리가 틀린 글자로 세이지 않게
    return m


def describe(name, m):
    if m is None:
        return f"[{name}] 자료 없음 → 미검증"
    words = f"중요 단어 {len(m['words'])}개" if m["words"] else "중요 단어 목록 없음(확인 불가)"
    if name == SCRIPT:
        v = sum(t["label"] == truth.VIOLATION for t in m["truths"])
        return f"[{name}] 문장 {len(m['truths'])}개(위반 {v}, 정상 {len(m['truths']) - v}) · 음성: {m['voice']} · {words}"
    c = truth.counts(m["truths"])
    out = (f"[{name}] {m['duration']:.0f}초, {c['rows']}행 · 대사: 채점 {c['text_scored']}, 미채점 {c['text_blank']} · "
           f"위반 여부: 위반 {c['violation']}행(연속한 행을 묶으면 {len(truth.violations(m['truths'], True))}건), 정상 {c['normal']}, 애매(제외) {c['unsure']}, 미채점 {c['blank']}, 잘못된 값 {c['invalid']} · {words}")
    if m["cut"]:
        out += f"\n  시험 길이를 넘는 {m['cut']}행은 쓰지 않는다"
    wrong = [r["n"] for r in m["truths"] if r["label"] == truth.INVALID]
    return out + (f"\n  '위반'·'정상'·'애매'가 아닌 값이 든 줄: {', '.join(wrong)}" if wrong else "")


# ---- 모의 자료·엔진 ----

class MockTalk(stt.MockEngine):
    """모의 STT: 정해진 (시작, 끝, 글)을 시간에 비례해 잘라 돌려준다. 말 가운데서 잘리면 첫 글자를 놓쳐, 짧게 끊을수록 틀리게 한다."""

    def __init__(self, talk, duration, cost=0.1):
        super().__init__(stt.VirtualClock(), duration, [(s, e) for s, e, _ in talk], cost=cost)
        self.talk = talk

    def words(self, t0, t1):
        out = []
        for s, e, text in self.talk:
            parts = text.split()
            step = (e - s) / len(parts)
            out += [(s + i * step, s + (i + 1) * step, " " + w) for i, w in enumerate(parts)]
        return out

    def transcribe(self, t0, t1):
        self.clock.advance(self.cost * (t1 - t0))
        out = []
        for s, e, text in self.talk:
            a, b = max(s, t0), min(e, t1)
            if b > a:
                i, j = (round((x - s) / (e - s) * len(text)) for x in (a, b))
                out.append((a, b, text[i + (a > s):j]))
        return out


def mock_talk(sentences):
    """문장마다 글자 수에 비례한 길이로 말하고 1초 쉰다."""
    out, t = [], 1.0
    for x in sentences:
        end = t + round(len(x["text"]) * 0.12, 1)
        out.append((t, end, x["text"]))
        t = end + 1.0
    return out, t


def mock_material(name):
    """합성 대본으로 추출 파일을 흉내 내어 실제와 같은 읽기 경로를 지난다."""
    script = read_script()
    part = {REC1: script[:20], REC2: script[20:], SCRIPT: script}[name]
    talk, duration = mock_talk(part)
    m = {"name": name, "audio": None, "words": ["크림", "세럼"], "cut": 0, "duration": duration, "talk": talk, "truths": script, "voice": "모의 음성"}
    if name != SCRIPT:
        buf = io.StringIO(newline="")
        w = csv.writer(buf)
        w.writerow(truth.COLUMNS)
        for i, ((s, e, text), x) in enumerate(zip(talk, part), 1):
            w.writerow([i, f"00:{s // 60:02.0f}:{s % 60:04.1f}", f"00:{e // 60:02.0f}:{e % 60:04.1f}", text, x["label"]])
        m["truths"] = truth.read_rows(buf.getvalue().encode("utf-8-sig"))
    return m


# ---- 자막 비교(LC-24) ----

def run_method(engine, duration, sentences, tracks, real):
    """한 방식을 실제 시간 속도로 돌린다. 이중 방식은 두 자막을 함께 돌린다. 반환: (수치, 방식별 자막 목록)."""
    engine.set_min_silence(0.5)
    speech = engine.vad(0.0, duration)
    clock = stt.RealClock() if real else stt.VirtualClock()
    if not real:
        engine.clock = clock
    subs = [[] for _ in tracks]
    runs = [stt.Track(engine, clock, out, silence, buf) for out, (buf, silence) in zip(subs, tracks)]
    with stt.GpuMemPeak() if real else _NoGpu() as gpu:
        if len(runs) == 1:
            busy = stt.stream(engine, duration, clock, subs[0], min_silence=tracks[0][1], max_buffer=tracks[0][0])
        else:
            stt.stream_dual(clock, duration, *runs)
            busy = sum(r.busy for r in runs)
    late = []
    for out in subs:
        rows, _ = stt.match(sentences, out)
        late.append((pct([r["latency_s"] for r in rows], 50), pct([r["latency_s"] for r in rows], 95), sum(r["status"] == stt.MISSED for r in rows)))
    dual = len(subs) == 2
    return {"sentences": len(sentences), "missed": late[-1][2], "ghosts": len(stt.match(speech, subs[-1])[1]),
            "p50_ms": late[0][0], "p95_ms": late[0][1], "precise_p50_ms": late[1][0] if dual else "", "precise_p95_ms": late[1][1] if dual else "",
            "fast_missed": late[0][2] if dual else "", "rtf": round(busy / duration, 3),
            "gpu_peak_mib": UNKNOWN if gpu.peak is None else gpu.peak,
            "gpu_baseline_mib": UNKNOWN if gpu.baseline is None else gpu.baseline}, subs


def stt_step(base, materials, args, real):
    engine = None
    for name, m in materials.items():
        if m is None:
            continue
        work = base / "work" / name
        work.mkdir(parents=True, exist_ok=True)
        meta = {"duration": round(m["duration"], 1), "audio_bytes": m["audio"].stat().st_size if real else None, "voice": m.get("voice")}
        meta_p = work / "meta.json"
        if meta_p.exists() and json.loads(meta_p.read_text(encoding="utf-8")) != meta:
            raise SystemExit(f"[{name}] 저장된 자막이 다른 음성이나 길이로 만들어졌다. {work} 폴더를 다른 이름으로 옮긴 뒤 다시 돌린다")
        meta_p.write_text(json.dumps(meta), encoding="utf-8")
        todo = [k for k in args.methods if not (work / f"{k}.json").exists()]
        if not todo and (work / "words.jsonl").exists():
            print(f"[{name}] 저장분 사용")
            continue
        if real:
            if engine is None:
                engine = stt.WhisperEngine(None, 0, 0, args.stt_model, args.device, args.compute_type, args.cpu_model)
                print(f"자막 모델: {engine.model_name} ({engine.device})" + (f" · 대체: {engine.fallback}" if engine.fallback else ""))
            engine.load_audio(str(m["audio"]), 0.0, m["duration"])
        else:
            engine = MockTalk(m["talk"], m["duration"])
        if not (work / "words.jsonl").exists():
            write_jsonl(work / "words.jsonl", engine.words(0.0, engine.duration))
        sentences = [(s, e) for s, e, _ in stt.sentences_from_words(read_jsonl(work / "words.jsonl"))]
        for k in todo:
            print(f"[{name}] {k} 자막 실행" + (f" (약 {engine.duration / 60:.1f}분)" if real else ""), flush=True)
            row, subs = run_method(engine, engine.duration, sentences, METHODS[k], real)
            row["audio_s"], row["device"] = round(engine.duration, 1), engine.device
            for i, out in enumerate(subs):
                write_jsonl(work / f"{k}-{i}.jsonl", out)
            (work / f"{k}.json").write_text(json.dumps(row, ensure_ascii=False), encoding="utf-8")


def timed_truths(base, name, m):
    """채점할 정답(start, end, label, text). 대본은 받아쓴 단어로 문장 시각을 찾고, 못 찾은 문장의 번호를 함께 돌려준다."""
    if name != SCRIPT:
        return m["truths"], []
    words = read_jsonl(base / "work" / name / "words.jsonl")
    spans = truth.align([t["text"] for t in m["truths"]], words)
    return ([dict(t, start=s[0], end=s[1]) for t, s in zip(m["truths"], spans) if s],
            [t["n"] for t, s in zip(m["truths"], spans) if s is None])


def stt_rows(base, materials, mode):
    rows = []
    for name, m in materials.items():
        for k, tracks in METHODS.items():
            p = base / "work" / name / f"{k}.json"
            if m is None or not p.exists():
                continue
            subs = [read_jsonl(p.with_name(f"{k}-{i}.jsonl")) for i in range(len(tracks))]
            texts = [truth.ref_and_hyp(m["truths"], x) if name != SCRIPT else
                     ("".join(t["text"] for t in m["truths"]), "".join(s["text"] for s in x)) for x in subs]
            ref, hyp = texts[-1]
            wrong, total = truth.text_errors(ref, hyp)
            hits, found = word_recall(m["words"], ref, hyp) if m["words"] and total else (UNKNOWN, UNKNOWN)
            rows.append({**json.loads(p.read_text(encoding="utf-8")), "mode": mode, "material": name, "method": k,
                         "wrong_chars": wrong if total else UNKNOWN, "ref_chars": total, "cer": round(wrong / total, 4) if total else UNKNOWN,
                         "word_hits": hits, "word_total": found,
                         "fast_wrong_chars": truth.text_errors(*texts[0])[0] if len(texts) == 2 and total else ""})
    return rows


def best_dual(rows):
    """가장 정확한 정밀 자막: 자료 전체를 합친 틀린 글자 비율이 가장 낮은 이중 방식."""
    rate = {}
    for k in DUAL:
        got = [r for r in rows if r["method"] == k and r["wrong_chars"] != UNKNOWN]
        if got:
            rate[k] = sum(r["wrong_chars"] for r in got) / sum(r["ref_chars"] for r in got)
    return min(rate, key=rate.get) if rate else None


# ---- 판정 비교(LC-25) ----

class Ledger:
    """실제 호출 장부. 부르기 전에 한 줄을 먼저 적으므로 실패·중단한 호출도 모두 누적 횟수에 들어간다."""

    def __init__(self, path, cap):
        self.path, self.cap, self.lock = path, min(cap, CALL_CAP), threading.Lock()

    def keys(self):
        return [json.loads(x)["key"] for x in self.path.read_text(encoding="utf-8").splitlines() if x] if self.path.exists() else []

    def reserve(self, key):
        with self.lock:
            if len(self.keys()) >= self.cap:  # 매번 파일을 다시 센다
                raise RuntimeError(f"누적 호출 상한 {self.cap}회에 닿았다")
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"key": key, "at": dt.datetime.now().isoformat(timespec="seconds")}) + "\n")


def sources(base, materials, dual):
    """판정할 줄 묶음: [(자료, 자막 종류, 판정 단위 목록, 줄 목록)]."""
    out = []
    for name, m in materials.items():
        if m is None or not (base / "work" / name / f"{dual}.json").exists():
            continue
        units = [ONE, CONTEXT] if name == SCRIPT else [ONE]
        for i, src in enumerate((SRC_FAST, SRC_PRECISE)):
            out.append((name, src, units, read_jsonl(base / "work" / name / f"{dual}-{i}.jsonl")))
        if name == SCRIPT:
            out.append((name, SRC_TEXT, [ONE], [{"start": i, "end": i + 1, "text": t["text"]} for i, t in enumerate(m["truths"])]))
    return out


def before(lines, i):
    """줄 i가 시작하기 전 10초 안에 끝난 같은 자막의 앞줄들."""
    start = lines[i]["start"]
    return " ".join(x["text"] for x in lines[:i] if start - CONTEXT_S < x["end"] <= start + 0.05)


def plan(groups, dual):
    jobs = []
    for name, src, units, lines in groups:
        for unit in units:
            for i, x in enumerate(lines):
                jobs.append({"key": f"{name}|{dual if src != SRC_TEXT else '-'}|{src}|{unit}|{i + 1}", "material": name, "source": src, "unit": unit,
                             "line": i + 1, "text": x["text"], "context": before(lines, i) if unit == CONTEXT else ""})
    return jobs


def droppable(material, source):
    return material != SCRIPT and source == SRC_PRECISE


def judge_step(base, jobs, client, criteria, ledger, parallel, time_limit, out=print):
    """아직 판정하지 않은 줄만 한 번씩 판정한다. ledger가 None이면 모의(실제 호출 0회). 재시도는 없다."""
    done_p, id_p = base / "work" / "judgments.jsonl", base / "work" / "run-id.txt"
    if not id_p.exists():
        id_p.write_text(f"{time.time_ns():x}", encoding="utf-8")
    prefix = id_p.read_text(encoding="utf-8") + "|"
    done = {r["key"]: r for r in (read_jsonl(done_p) if done_p.exists() else [])}
    if any(done[j["key"]]["asked"] != [j["text"], j["context"]] for j in jobs if j["key"] in done):
        raise SystemExit("저장된 판정이 지금 자막과 다르다. work 폴더를 다른 이름으로 옮긴 뒤 다시 돌린다")
    lock, bad, stop = threading.Lock(), [0], threading.Event()

    def record(j, **r):
        with lock:
            with done_p.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"key": j["key"], "asked": [j["text"], j["context"]], **r}, ensure_ascii=False) + "\n")

    todo = [j for j in jobs if j["key"] not in done]
    if ledger:
        used = ledger.keys()
        for j in todo:  # 부르다 중단된 줄은 다시 부르지 않는다
            if prefix + j["key"] in used:
                record(j, result=GAP, call_status="중단")
        todo = [j for j in todo if prefix + j["key"] not in used]
        out(f"Ollama 호출: 지금까지 {len(used)}회, 이번 예정 {len(todo)}회, 상한 {ledger.cap}회")
        skip_p = base / "work" / SKIP_FILE
        skip = len(used) + len(todo) > ledger.cap
        if skip:  # 실제 녹음의 정밀 자막 판정을 뺀다
            todo = [j for j in todo if not droppable(j["material"], j["source"])]
            out(f"상한을 넘어 실제 녹음의 정밀 자막 판정을 뺀다({SKIPPED}). 이번 예정 {len(todo)}회")
        if len(used) + len(todo) > ledger.cap:
            raise SystemExit(f"그래도 예정한 호출이 상한을 {len(used) + len(todo) - ledger.cap}회 넘는다. 한 번도 부르지 않고 멈춘다. 상한은 올리지 않는다")
        skip_p.touch() if skip else skip_p.unlink(missing_ok=True)

    def one(j):
        if stop.is_set():
            return
        if ledger:
            try:
                ledger.reserve(prefix + j["key"])
            except RuntimeError as e:
                stop.set()
                return out(f"[멈춤] {e}")
        u = {"id": f"L{j['line']}", "text": j["text"], "context": j["context"]}
        try:
            call, status, data, _ = judge.judge(u, client, criteria)
        except Exception as e:  # 무엇이 잘못돼도 그 줄은 답 없음으로 남는다
            return record(j, result=GAP, call_status=type(e).__name__)
        late = call.rtt_ms is not None and call.rtt_ms > time_limit * 1000
        result = GAP if status != judge.VALID or late else WARN if data["violation_candidate"] else PASS
        record(j, result=result, call_status=call.status, rtt_ms=None if call.rtt_ms is None else round(call.rtt_ms, 1),
               prompt_tokens=call.prompt_tokens, completion_tokens=call.completion_tokens, answer=data)
        with lock:
            bad[0] = 0 if call.status == OK else bad[0] + 1
            if bad[0] >= 5 or (call.status == UNREACHABLE and bad[0] >= 2):
                stop.set()

    with ThreadPoolExecutor(parallel) as pool:
        list(pool.map(one, todo))
    if stop.is_set():
        out("[멈춤] 호출 실패가 이어지거나 상한에 닿아 남은 줄은 부르지 않았다. 이미 부른 줄은 다시 부르지 않는다")


def judge_rows(base, materials, groups, dual, criteria, mode):
    """(채점 행, 호출 행). 판정이 끝나지 않은 묶음의 AI 점수는 확인 불가로 남긴다."""
    done_p = base / "work" / "judgments.jsonl"
    done = {r["key"]: r for r in (read_jsonl(done_p) if done_p.exists() else [])}
    rows, calls = [], []
    for name, src, units, lines in groups:
        if src == SRC_TEXT:
            truths = [dict(t, start=i, end=i + 1) for i, t in enumerate(materials[name]["truths"])]
        else:
            truths, _ = timed_truths(base, name, materials[name])
        head = {"mode": mode, "material": name, "source": src, "lines": len(lines)}
        ruled = [dict(x, result=WARN if judge.rule_hits(x["text"], criteria) else PASS) for x in lines]
        rows.append({**head, "unit": ONE, "judge": RULE, **truth.score(truths, ruled, name != SCRIPT)})
        for unit in units:
            jobs = plan([(name, src, [unit], lines)], dual)
            got = [done.get(j["key"]) for j in jobs]
            row = {**head, "unit": unit, "judge": AI}
            skipped = droppable(name, src) and (base / "work" / SKIP_FILE).exists()
            if all(got) and not skipped:
                row.update(truth.score(truths, [dict(x, result=g["result"]) for x, g in zip(lines, got)], name != SCRIPT))
            else:
                row.update({k: SKIPPED if skipped else UNKNOWN for k in JUDGE_FIELDS if k not in row})
            rows.append(row)
            calls += [{"mode": mode, **{k: j[k] for k in ("material", "source", "unit", "line")}, **{k: v for k, v in g.items() if k in CALL_FIELDS and v is not None}}
                      for j, g in zip(jobs, got) if g]
    return rows, calls


# ---- 선택 기준과 결과 표 ----

def checks(stt_out, judged, best):
    """측정 전에 정한 선택 기준. 이중 방식마다 {기준: True·False·None(확인 불가)}."""
    at = {(r["material"], r["method"]): r for r in stt_out}
    miss = {(r["source"], r["judge"], k): r[k] for r in judged for k in ("missed", "missed_strict") if r["material"] == SCRIPT and r["unit"] == ONE}

    def every(names, test):
        got = [test(at.get((n, NOW)), at.get((n, k))) for n in names]
        return False if False in got else None if None in got else True

    num = lambda *v: all(isinstance(x, (int, float)) for x in v)
    out = {}
    for k in DUAL:
        cer = every((REC1, REC2), lambda a, b: b["cer"] <= a["cer"] * 0.8 if a and b and num(a["cer"], b["cer"]) else None)
        words = every(MATERIALS, lambda a, b: b["word_hits"] >= a["word_hits"] if a and b and num(a["word_hits"], b["word_hits"]) else None)
        delay = every(MATERIALS, lambda a, b: b["p95_ms"] - a["p95_ms"] <= 300 if a and b and num(a["p95_ms"], b["p95_ms"]) else None)
        pairs = [(miss.get((SRC_FAST, j, m)), miss.get((SRC_PRECISE, j, m))) for j in (RULE, AI) for m in ("missed", "missed_strict")] if k == best else [(None, None)]
        kept = [b <= a if num(a, b) else None for a, b in pairs]
        out[k] = {"틀린 글자가 녹음 2건 모두 20% 이상 적다": cer, "중요 단어 인식 수가 줄지 않는다": words,
                  "빠른 자막의 '느릴 때' 지연이 0.3초 넘게 늘지 않는다": delay,
                  "대본에서 놓친 위반이 늘지 않는다": False if False in kept else None if None in kept else True}
    return out


def recommend(stt_out, result):
    """모든 기준을 만족한 이중 방식, 없으면 현재 방식. 3초는 추천하지 않고 다음에 확인할 후보로만 적는다. 반환: (추천, 이유, 다음 후보)."""
    good = [k for k, v in result.items() if all(v.values())]
    if good:
        return good[0], "선택 기준 네 가지를 모두 만족한다", ""
    at = {(r["material"], r["method"]): r for r in stt_out}
    pairs = [(at.get((n, NOW)), at.get((n, THREE))) for n in (REC1, REC2)]
    if not all(a and b and UNKNOWN not in (a["cer"], b["cer"]) for a, b in pairs):
        return "판단 보류", "실제 녹음 2건의 결과가 모두 있어야 한다", ""
    why = "이중 방식이 기준을 모두 만족하지는 못했다(만족하지 않거나 확인 불가)"
    if any(UNKNOWN in (a["word_hits"], b["word_hits"]) for a, b in pairs):
        return NOW, why + ". 중요 단어를 확인하지 못해 3초를 후보로 적을 근거도 부족하다", ""
    if all(b["cer"] < a["cer"] and b["word_hits"] >= a["word_hits"] for a, b in pairs):
        return NOW, why, f"{THREE}(녹음 2건 모두 틀린 글자가 적고 중요 단어가 줄지 않는다. 경고 정확도는 이번에 재지 않았다)"
    return NOW, why + ". 3초도 녹음 2건 모두에서 낫지는 않다", ""


def sec(ms):
    return f"{ms / 1000:.1f}초" if isinstance(ms, (int, float)) else UNKNOWN


def table(stt_out, judged, result, choice, notes, voice):
    label = lambda r: f"{SCRIPT}({voice})" if r["material"] == SCRIPT and r.get("source") != SRC_TEXT else r["material"]
    out = ["# 정확도 시험 결과", "", *[f"- {n}" for n in notes], "", "## 자막 방식 비교", "",
           "| 자료 | 방식 | 100글자당 틀린 글자 | 중요 단어 | 빠진 문장 | 지어낸 자막 의심 | 첫 자막 보통 / 느릴 때 | 정밀 자막 보통 / 느릴 때 | 1분 음성 처리 | 그래픽카드 메모리 최대 |",
           "|---|---|---|---|---|---|---|---|---|---|"]
    for r in stt_out:
        cer = f"{r['cer'] * 100:.1f}자" if r["cer"] != UNKNOWN else UNKNOWN
        words = f"{r['word_total']}개 중 {r['word_hits']}개" if r["word_hits"] != UNKNOWN else UNKNOWN
        late = f"{sec(r['precise_p50_ms'])} / {sec(r['precise_p95_ms'])}" if r["precise_p50_ms"] != "" else "-"
        gpu = f"{r['gpu_peak_mib'] / 1024:.1f}GB" if r["gpu_peak_mib"] != UNKNOWN else UNKNOWN
        out.append(f"| {label(r)} | {r['method']} | {cer} | {words} | {r['missed']}/{r['sentences']} | {r['ghosts']} | "
                   f"{sec(r['p50_ms'])} / {sec(r['p95_ms'])} | {late} | {r['rtf'] * 60:.0f}초 | {gpu} |")
    out += ["", "이중 방식의 글자·단어·빠진 문장·지어낸 자막은 나중에 뜨는 정밀 자막 기준이다. 느릴 때는 100번 중 95번이 이 시간 안이라는 뜻이다.",
            "", "## 판정 비교", "",
            "| 자료 | 자막 | 판정 단위 | 검사 | 놓친 위반(걸친 경고 포함) | 놓친 위반(걸친 경고 제외) | 그중 답 없음 | 잘못 울린 경고 | 그중 정답 없는 구간 | 채점에서 뺀 경고 | 정상에도 걸친 맞은 경고 | 전체 경고 | AI 답 없음 |",
            "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in judged:
        missed, strict = (r[k] if isinstance(r[k], str) else f"{r[k]}/{r['violations']}" for k in ("missed", "missed_strict"))
        out.append(f"| {label(r)} | {r['source']} | {r['unit']} | {r['judge']} | {missed} | {strict} | {r['missed_no_answer']} | "
                   f"{r['false_alarms']} | {r['false_no_truth']} | {r['excluded_warnings']} | {r['mixed_warnings']} | {r['warnings']} | {r['no_answer']} |")
    out += ["", "걸친 경고는 한 줄이 위반과 정상에 함께 걸친 경고다. '제외'는 이런 경고를 빼고 센 값이고, '그중 답 없음'은 '포함' 기준이다. "
            "녹음은 연속한 위반 행을 1건으로 묶는다.", "", "## 이중 자막 선택 기준", "", "| 기준 | " + " | ".join(result) + " |", "|---" * (len(result) + 1) + "|"]
    for name in next(iter(result.values())):
        out.append(f"| {name} | " + " | ".join({True: "만족", False: "불만족", None: UNKNOWN}[v[name]] for v in result.values()) + " |")
    return "\n".join(out + ["", f"**추천: {choice[0]}.** {choice[1]}.", "", *([f"다음에 확인할 후보: {choice[2]}.", ""] if choice[2] else []), "위반 여부는 사용자의 판단이며 법률 검토가 아니다. 경고는 검토 후보다.", ""])


def report(base, materials, out_dir, mode, criteria, ledger):
    label = "실제" if mode == "real" else "모의"
    rows = stt_rows(base, materials, label)
    dual = best_dual(rows)
    groups = sources(base, materials, dual) if dual else []
    judged, calls = judge_rows(base, materials, groups, dual, criteria, label)
    result = checks(rows, judged, dual)
    choice = recommend(rows, result)
    notes, truth_counts, voice = [f"{label} 실행"], {}, None
    meta_p = base / "work" / SCRIPT / "meta.json"
    if materials[SCRIPT]:  # 음성을 바꾼 뒤 표만 다시 만들어도, 자막을 만들 때 쓴 음성을 적는다
        voice = json.loads(meta_p.read_text(encoding="utf-8"))["voice"] if meta_p.exists() else materials[SCRIPT]["voice"]
        materials = {**materials, SCRIPT: {**materials[SCRIPT], "voice": voice}}
        if voice == TTS_VOICE:
            notes.append("대본 수치는 컴퓨터 음성으로 잰 값이다. 사람이 말하는 것보다 또렷해 놓친 위반이 적게 나올 수 있다")
    for name, m in materials.items():
        notes.append(describe(name, m).splitlines()[0])
        if m is None:
            continue
        lost = timed_truths(base, name, m)[1] if name == SCRIPT and (base / "work" / name / "words.jsonl").exists() else []
        if lost:
            notes.append(f"[{name}] 음성에서 찾지 못해 채점에서 뺀 문장: {len(lost)}개")
        truth_counts[name] = ({"voice": voice, "sentences": len(m["truths"]), "not_found": len(lost)} if name == SCRIPT else
                              {**truth.counts(m["truths"]), "violation_groups": len(truth.violations(m["truths"], True)), "over_limit": m["cut"]})
    used = len(ledger.keys()) if ledger else 0
    notes += [f"정밀 자막 판정에 쓴 방식: {dual or '없음'}", f"실제 Ollama 누적 호출: {used}회(상한 {CALL_CAP}회)"]
    toks = [c for c in calls if "prompt_tokens" in c and "completion_tokens" in c]
    summary = {"mode": label, "truth": truth_counts, "best_dual": dual, "stt": [{k: r.get(k, "") for k in STT_FIELDS} for r in rows], "judge": judged,
               "criteria": result, "recommendation": {"method": choice[0], "reason": choice[1], "next_candidate": choice[2]},
               "ollama": {"total_calls": used, "cap": CALL_CAP, "judged_lines": len(calls),
                          "tokens": {"prompt": sum(c["prompt_tokens"] for c in toks), "completion": sum(c["completion_tokens"] for c in toks)}},
               "devices": sorted({r["device"] for r in rows}),
               "note": "자료별 1회 측정. 원문·정답은 저장소 밖에만 있다. 위반 여부는 사용자의 판단이며 법률 검토가 아니다."}
    ts = f"{mode}-{dt.datetime.now():%Y%m%d-%H%M%S}"
    out_dir.mkdir(parents=True, exist_ok=True)
    write_csv(out_dir / f"accuracy-stt-{ts}.csv", STT_FIELDS, rows)
    write_csv(out_dir / f"accuracy-judge-{ts}.csv", JUDGE_FIELDS, judged)
    write_csv(out_dir / f"accuracy-calls-{ts}.csv", CALL_FIELDS, calls)
    (out_dir / f"accuracy-summary-{ts}.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    text = table(rows, judged, result, choice, notes, voice)
    (out_dir / f"accuracy-{ts}.md").write_text(text, encoding="utf-8")
    print(text)
    print(f"결과 파일: {out_dir / f'accuracy-*{ts}.*'}")
    return summary


def main(argv=None):
    ap = argparse.ArgumentParser(description="정확도 시험: 이중 STT와 판정 단위 비교")
    ap.add_argument("--mode", choices=["mock", "real"], default="mock")
    ap.add_argument("--step", choices=["check", "stt", "judge", "report", "all"], default=None, help="기본: 모의는 all, 실제는 check")
    ap.add_argument("--base", default=None, help="자료·원문 폴더(저장소 밖). 기본 ~/.lc-private/accuracy, 모의는 그 아래 mock")
    ap.add_argument("--duration", type=float, default=180.0, help="녹음의 시험 길이(초)")
    ap.add_argument("--methods", type=lambda x: x.split(","), default=list(METHODS), help=f"자막 방식(쉼표). 기본 전체: {','.join(METHODS)}")
    ap.add_argument("--max-calls", type=int, default=CALL_CAP, help=f"실제 Ollama 누적 호출 상한. {CALL_CAP}보다 크게 할 수 없다")
    ap.add_argument("--ai-parallel", type=int, default=3)
    ap.add_argument("--ai-time-limit", type=float, default=5.0, help="AI 판정 시간 제한(초). 시연 페이지와 같다")
    ap.add_argument("--model", default="gpt-oss:120b-cloud")
    ap.add_argument("--stt-model", default="large-v3-turbo")
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--compute-type", default="float16")
    ap.add_argument("--cpu-model", default="small")
    ap.add_argument("--out", default="results")
    args = ap.parse_args(argv)
    if set(args.methods) - set(METHODS):
        ap.error(f"모르는 방식: {', '.join(set(args.methods) - set(METHODS))}")
    real = args.mode == "real"
    step = args.step or ("check" if real else "all")
    base = Path(args.base) if args.base else HOME if real else HOME / "mock"
    criteria = load("criteria.json")["criteria"]

    materials = {}
    for name in MATERIALS:
        if real:
            (base / "input" / name).mkdir(parents=True, exist_ok=True)  # 사용자가 파일을 넣을 자리
        try:
            materials[name] = load_material(base / "input" / name, name, args.duration) if real else mock_material(name)
        except ValueError as e:
            raise SystemExit(f"[{name}] {e}")
        print(describe(name, materials[name]))
    if step == "check":
        return
    if not any(materials.values()):
        raise SystemExit("자료가 하나도 없다")
    ledger = Ledger(LEDGER, args.max_calls) if real else None
    if step in ("stt", "all"):
        stt_step(base, materials, args, real)
    if step in ("judge", "all"):
        dual = best_dual(stt_rows(base, materials, args.mode))
        if not dual:
            raise SystemExit("이중 방식의 자막이 없다. --step stt를 먼저 돌린다")
        jobs = plan(sources(base, materials, dual), dual)
        if real:
            print(f"AI 판정: {args.model}. 자막과 대본 문장이 Ollama Cloud로 전송된다. 재시도하지 않는다.")
        judge_step(base, jobs, OllamaClient(args.model, timeout=args.ai_time_limit) if real else MockClient(criteria), criteria, ledger,
                   args.ai_parallel, args.ai_time_limit)
    return report(base, materials, Path(args.out), args.mode, criteria, ledger)


if __name__ == "__main__":
    main()
