"""앞말을 함께 보는 판정 비교(LC-51): ㄱ 지금 문장만, ㄴ 바로 앞 30초의 말을 함께(tools/context_prompt.py).

    .venv/Scripts/python tools/judge_context.py practice --stories <연습용 CSV>   # 연습용 10개로 지시문을 다듬는다
    .venv/Scripts/python tools/judge_context.py stories [--dry-run]    # 문맥 60개 x 두 방식 x 3번
    .venv/Scripts/python tools/judge_context.py captions [--dry-run]   # #35의 200문장(저장된 자막)을 ㄴ으로
    .venv/Scripts/python tools/judge_context.py recheck [--dry-run]    # 200문장에서 틀린 문장을 원문으로
    .venv/Scripts/python tools/judge_context.py control [--dry-run]    # ㄴ의 지시문에서 앞말만 뺀다
    .venv/Scripts/python tools/judge_context.py score                  # 저장된 기록으로 계산(외부 호출 없음)

LLM의 답은 <home>(저장소 밖)에만, results/에는 수치만 쓴다. 이미 물은 것은 다시 묻지 않고, 재시도하지 않는다.
정답과 지시문이 확정한 것(FIXED)과 다르면 연습 말고는 부르지 않는다.
"""
import argparse
import csv
import hashlib
import json
import random
import sys
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import judge_unit as ju  # noqa: E402
from context_prompt import build_prompt, earlier  # noqa: E402
from lc.bench import pct, write_csv  # noqa: E402
from lc.compare import read_jsonl  # noqa: E402
from lc.runner import load  # noqa: E402
from app import judge  # noqa: E402
from app.llm_stage import LLM_PARALLEL, LLM_S  # noqa: E402
from app.model_client import ERROR, OK, UNREACHABLE, MockClient, OllamaClient  # noqa: E402

TOOLS = Path(__file__).resolve().parent
DATA = TOOLS / "data" / "judge-context"  # stories.csv(이야기), answers.csv(확정된 정답)
HOME = Path.home() / ".lc-private" / "judge-context"
BUDGET, PRACTICE_MAX = 660, 40  # A가 쓸 수 있는 실제 호출: 나 전체 700번 중 B 몫 40번을 뺀 것
TURNS, SEED = 3, 51
WARN, PASS, NONE = "경고", "통과", "답 없음"
NEEDS, EXCUSED, MOVED_ON = "앞말과 합쳐야 위반", "앞말 때문에 정상", "앞은 위반, 지금은 정상"
# 측정 전에 확정한 파일의 SHA-256(줄바꿈은 LF로 맞춰 센다). 바꾸지 않는다. 기록: Issue #38 댓글 7980100701
FIXED = {"stories.csv": "7d43e2f20657bd2d6a28fc9bd2a7263de3f2f64fd6ffc600e3c5e9afb62c8289",
         "answers.csv": "5c9f3269add3462e59709170b9fbf38c264e080b78216b107354c6dbf3a17dd7",
         "context_prompt.py": "1cd43e5f8cc2cbf731bfc6a76fe0010c874a3c1546b111d649cba42f7f058f37"}
WRONG_MAX = 12  # 기준 3: #35에서 ㄴ(문장 단위)이 잘못 울린 LLM 경고


def sha(path):
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def fixed(a):
    now = {"stories.csv": sha(a.data / "stories.csv"), "answers.csv": sha(a.data / "answers.csv"), "context_prompt.py": sha(TOOLS / "context_prompt.py")}
    if now != FIXED and not a.mock:
        raise SystemExit("정답이나 지시문이 확정한 것과 다르다. 부르지 않는다")
    return now


def table(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(x for x in f if not x.startswith("#")))


def stories(a):
    text, answer = table(a.data / "stories.csv"), table(a.data / "answers.csv")
    if [r["id"] for r in text] != [r["id"] for r in answer]:
        raise SystemExit("이야기와 정답의 번호가 다르다")
    return [t | r for t, r in zip(text, answer)]


# LLM에 묻기 ---------------------------------------------------------------------------------
def key(r):
    return r["use"], r["method"], r["id"], r["turn"]


def item(use, method, id_, text, before="", turn=1):
    return {"use": use, "method": method, "id": id_, "turn": turn, "text": text, "before": before}


def answers(home):
    """물은 것 → 답. 답이 기록되지 않은 물음(도중에 꺼짐)은 '오류'다: 다시 묻지 않는다."""
    out, path = {}, home / "calls.jsonl"
    for r in read_jsonl(path) if path.exists() else []:
        out[key(r)] = r if r["kind"] == "answer" else {**r, "status": "오류", "criteria": [], "rtt_s": 0.0, "tokens": [0, 0]}
    return out


class Before:
    """judge.judge를 그대로 쓰면서 지시문만 ㄴ으로 바꾼다."""

    def __init__(self, client, criteria, before):
        self.client, self.criteria, self.before = client, criteria, before

    def complete(self, prompt, utterance):
        return self.client.complete(build_prompt(utterance, self.criteria, self.before), utterance)


def ask(a, items, most=BUDGET):
    """부르기 전에 한도를 확인하고, 넘으면 하나도 부르지 않는다. 정해진 순서대로 동시에 3건씩 묻는다."""
    old = answers(a.home)
    todo = [x for x in items if key(x) not in old]
    use = items[0]["use"] if items else ""
    print(f"{use}: 물을 것 {len(todo)}개, 지금까지 {len(old)}회, 한도 {BUDGET}회(이번 용도 {most}회)")
    if len(old) + len(todo) > BUDGET or sum(k[0] == use for k in old) + len(todo) > most:
        raise SystemExit("한도를 넘는다. 부르지 않는다")
    if a.dry_run or not todo:
        return
    criteria = load("criteria.json")["criteria"]
    client = MockClient(criteria) if a.mock else OllamaClient(timeout=LLM_S)
    lock, bad = threading.Lock(), []
    a.home.mkdir(parents=True, exist_ok=True)
    with (a.home / "calls.jsonl").open("a", encoding="utf-8") as f:
        def write(row):
            with lock:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
                f.flush()

        def one(x):
            if len(bad) >= ju.DOWN:
                return
            write({"kind": "ask", **x})
            # 번호만 보낸다: "C001"은 기준 ID("C01")와 헷갈린다
            call, status, data, reason = judge.judge({"id": str(int(str(x["id"]).lstrip("CPS"))), "text": x["text"]}, Before(client, criteria, x["before"]), criteria)
            bad.append(1) if call.status in (UNREACHABLE, ERROR) else bad.clear()
            write({"kind": "answer", **x, "status": status if call.status == OK else call.status, "criteria": data["criterion_ids"] if data else [],
                   "rtt_s": (call.rtt_ms or 0.0) / 1000, "tokens": [call.prompt_tokens or 0, call.completion_tokens or 0], "why": reason or (data or {}).get("explanation", "")})
        with ThreadPoolExecutor(LLM_PARALLEL) as pool:
            list(pool.map(one, todo))
    if len(bad) >= ju.DOWN:
        raise SystemExit("연결 실패나 서버 오류가 이어져 멈췄다. 물은 것은 다시 묻지 않는다")


def verdict(call):
    return NONE if call["status"] != judge.VALID else WARN if call["criteria"] else PASS


def practice(a):
    """지시문을 고칠 때마다 새 이름(파일 해시)으로 묻는다."""
    name, rows = sha(TOOLS / "context_prompt.py")[:8], table(a.stories)
    ask(a, [item("연습", name, r["id"], r["target"], r["context"]) for r in rows], PRACTICE_MAX)
    old = answers(a.home)
    for r in rows:
        if got := old.get(("연습", name, r["id"], 1)):
            ok = verdict(got) == (WARN if r["label"] == "위반" else PASS)
            print("맞음" if ok else "틀림", r["id"], r["label"], r["criterion"], got["criteria"], got["why"])


def story_items(rows):
    """한 번(turn)마다 이야기와 방식을 함께 섞는다: 시간대나 묻는 순서의 차이가 한 방식에 몰리지 않는다."""
    out = []
    for turn in range(1, TURNS + 1):
        now = [item("문맥", m, r["id"], r["target"], r["context"] if m == "ㄴ" else "", turn) for r in rows for m in "ㄱㄴ"]
        random.Random(SEED + turn).shuffle(now)
        out += now
    return out


def ask_stories(a):
    fixed(a)
    ask(a, story_items(stories(a)))


def caption_units(a):
    """저장된 자막을 엔진처럼 묶고, 묶음마다 앞 30초의 줄을 붙인다. 반환: [(묶음, 앞말)]."""
    lines, units, _ = ju.replay(read_jsonl(a.unit_home / "stt.jsonl"), load("criteria.json")["criteria"])
    return [(u, earlier(lines, u.start)) for u in units]


def ask_captions(a):
    fixed(a)
    ask(a, [item("자막", "ㄴ", u.lines[0].id, u.text, before) for u, before in caption_units(a)])


def graded_captions(a):
    old, units = answers(a.home), [u for u, _ in caption_units(a)]
    ju.answer(units, {("단위", *u.key): old["자막", "ㄴ", u.lines[0].id, 1] for u in units})
    truth, spans = ju.sentences(ju.SENTENCES), json.loads((a.unit_home / "spans.json").read_text(encoding="utf-8"))
    return (*ju.grade(units, truth, spans), truth, spans)


def wrong(rows):
    """AI의 답이 틀린 문장: 위반인데 AI가 잡지 못했거나, 정상인데 울렸다."""
    return [r["id"] for r in rows if (r["label"] == "위반") != bool(r["llm"])]


def left(a, items):
    """원문 → 대조 순서로, 비교를 마치고 남은 한도만큼만 번호 순서대로 묻는다. 다 묻지 못하면 score에 물은 수가 남는다."""
    old = answers(a.home)
    if not {"문맥", "자막"} <= {k[0] for k in old}:
        raise SystemExit("비교를 먼저 한다")
    todo = [x for x in items if key(x) not in old]
    return todo[:BUDGET - len(old)]


def ask_recheck(a):
    fixed(a)
    _, rows, truth, spans = graded_captions(a)
    text = {r["id"]: r["text"] for r in truth}

    def before(i):
        return " ".join(text[j] for j, s in spans.items() if spans[i][0] - 30.0 <= s[0] < spans[i][0])
    ask(a, left(a, [item("원문", "ㄴ", i, text[i], before(i)) for i in sorted(wrong(rows))]))


def ask_control(a):
    """앞말과 합쳐야 위반인 30개를 ㄴ의 지시문으로 묻되 앞말은 비운다: 지시문의 문구만으로 달라지는지 본다."""
    fixed(a)
    ask(a, left(a, [item("대조", "ㄴ", r["id"], r["target"], "(없음)") for r in stories(a) if r["kind"] == NEEDS]))


# 채점 -------------------------------------------------------------------------------------
def settle(calls):
    """3번 중 2번 이상 나온 답. 없으면 답 없음이다(위반이면 놓친 것, 정상이면 울리지 않은 것)."""
    said = Counter(map(verdict, calls))
    top, n = said.most_common(1)[0]
    return top if n >= 2 else NONE, len(said) > 1


def grade_stories(rows, old, criteria):
    """반환: (방식별 요약, 이야기별 행)."""
    out, table_ = {}, []
    for r in rows:
        row = {**{k: r[k] for k in ("id", "label", "criterion", "kind")}, "rule": int(bool(judge.rule_hits(r["target"], criteria)))}
        for m, name in (("ㄱ", "a"), ("ㄴ", "b")):
            calls = [old["문맥", m, r["id"], t] for t in range(1, TURNS + 1)]
            row[name], split = settle(calls)
            row[f"{name}_split"], row[f"{name}_turns"] = int(split), "/".join(map(verdict, calls))
            row[f"{name}_same_criterion"] = int(any(r["criterion"] in c["criteria"] for c in calls)) if r["criterion"] else ""
        table_.append(row)
    for m, name in (("ㄱ", "a"), ("ㄴ", "b")):
        calls = [c for k, c in old.items() if k[:2] == ("문맥", m)]
        out[m] = {
            "missed": sum(r["label"] == "위반" and r[name] != WARN for r in table_),
            "missed_even_with_rule": sum(r["label"] == "위반" and r[name] != WARN and not r["rule"] for r in table_),
            "wrong": sum(r["label"] == "정상" and r[name] == WARN for r in table_),
            **{f"wrong_{k}": sum(r["kind"] == kind and r[name] == WARN for r in table_) for k, kind in (("excused", EXCUSED), ("moved_on", MOVED_ON))},
            "wrong_rule_kept": sum(r["label"] == "정상" and r["rule"] and r[name] != PASS for r in table_),
            "wrongly_cleared": sum(r["label"] == "위반" and r["rule"] and r[name] == PASS for r in table_),
            "split": sum(r[f"{name}_split"] for r in table_), "no_answer_calls": sum(verdict(c) == NONE for c in calls),
            "prompt_tokens": sum(c["tokens"][0] for c in calls), "completion_tokens": sum(c["tokens"][1] for c in calls),
            "rtt_p50_ms": pct([c["rtt_s"] for c in calls], 50), "rtt_p95_ms": pct([c["rtt_s"] for c in calls], 95),
        }
    return out, table_


def checks(one, two, cap):
    """재기 전에 정한 기준(Issue #38). one: 문맥 ㄱ, two: 문맥 ㄴ, cap: 200문장 ㄴ."""
    p95 = cap["llm_p95_ms"]
    return {"1 문맥 60개에서 놓친 위반이 ㄱ보다 적다": two["missed"] < one["missed"],
            "2 문맥의 정상 30개에서 잘못 울린 경고가 늘지 않는다": two["wrong"] <= one["wrong"],
            "3 200문장에서 놓친 위반 0, 잘못 울린 AI 경고 12건 이하": cap["missed"] == 0 and cap["wrong_llm_warnings"] <= WRONG_MAX,
            "4 문장이 끝난 뒤 판정까지 p95 5초": isinstance(p95, (int, float)) and p95 <= ju.P95_MAX_S * 1000}


def score(a):
    now, old, criteria = fixed(a), answers(a.home), load("criteria.json")["criteria"]
    by, rows = grade_stories(stories(a), old, criteria)
    cap, cap_rows, *_ = graded_captions(a)
    was = {r["id"]: r for r in csv.DictReader((a.unit_results / "real-judge-unit-sentences.csv").open(encoding="utf-8-sig"))}
    was_all = json.loads((a.unit_results / "real-judge-unit.json").read_text(encoding="utf-8"))["methods"]["ㄴ"]
    original = {k[2]: verdict(c) for k, c in old.items() if k[0] == "원문"}
    right = lambda r: original.get(r["id"]) == (WARN if r["label"] == "위반" else PASS)
    missing = [i for i in wrong(cap_rows) if i not in original]
    control = [verdict(c) for k, c in old.items() if k[0] == "대조"]
    ruled = [r["id"] for r in cap_rows if r["label"] == "위반" and r["rule"] and not r["llm"] and not r["no_answer"]]
    summary = {
        "fixed": now, "stories": by,
        "captions": {"ㄱ(#35)": {k: was_all[k] for k in cap if k in was_all}, "ㄴ": {**cap, "wrongly_cleared": len(ruled), "wrongly_cleared_ids": ruled}},
        "wrong_because_of_captions": {
            "ㄱ(#35)": sum((r["label"] == "위반") != (r["b_llm"] == "1") and r["original_llm"] == str(int(r["label"] == "위반")) for r in was.values()),
            "ㄴ": None if missing else sum(right(r) for r in cap_rows if r["id"] in original), "ㄴ_asked": len(original)},
        "control_violations_warned": {"asked": len(control), "warned": control.count(WARN)},
        "checks": checks(by["ㄱ"], by["ㄴ"], cap), "asked": dict(Counter(k[0] for k in old)), "asked_total": len(old),
    }
    summary["choice"] = "ㄴ" if all(summary["checks"].values()) else "ㄱ"
    for r in cap_rows:
        r["llm_ms"] = "" if r["llm_s"] is None else NONE if r["llm_s"] == float("inf") else round(r["llm_s"] * 1000, 1)
        r["was_llm"], r["original"] = was[r["id"]]["b_llm"], original.get(r["id"], "")
        del r["llm_s"]
    for r in rows:
        r["control"] = verdict(old["대조", "ㄴ", r["id"], 1]) if ("대조", "ㄴ", r["id"], 1) in old else ""
    a.out.mkdir(parents=True, exist_ok=True)
    write_csv(a.out / "real-judge-context-stories.csv", list(rows[0]), rows)
    write_csv(a.out / "real-judge-context-captions.csv", list(cap_rows[0]), cap_rows)
    (a.out / "real-judge-context.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


def main(argv=None):
    ap = argparse.ArgumentParser(description="앞말을 함께 보는 판정 비교(LC-51)")
    ap.add_argument("cmd", choices=["practice", "stories", "captions", "recheck", "control", "score"])
    ap.add_argument("--mock", action="store_true", help="모의 LLM. 외부 호출이 없다")
    ap.add_argument("--dry-run", action="store_true", help="물을 횟수만 센다")
    ap.add_argument("--stories", type=Path, help="practice의 연습용 CSV")
    ap.add_argument("--data", type=Path, default=DATA)
    ap.add_argument("--home", type=Path, default=HOME, help="기록 폴더(저장소 밖)")
    ap.add_argument("--unit-home", type=Path, default=ju.HOME, help="#35의 자막 기록")
    ap.add_argument("--unit-results", type=Path, default=TOOLS.parent / "results")
    ap.add_argument("--out", type=Path, default=Path("results"))
    a = ap.parse_args(argv)
    if a.mock and a.home == HOME:
        ap.error("모의 실행은 --home을 따로 준다(실제 기록과 섞지 않는다)")
    if a.cmd == "practice" and not a.stories:
        ap.error("연습용 CSV가 필요하다")
    {"practice": practice, "stories": ask_stories, "captions": ask_captions, "recheck": ask_recheck, "control": ask_control, "score": score}[a.cmd](a)


if __name__ == "__main__":
    main()
