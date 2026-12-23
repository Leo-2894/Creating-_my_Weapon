"""카테고리 확장 시험(LC-56): 화장품, 건강기능식품, 일반식품 48문장. 지시문은 엔진의 judge.build_prompt로, 기준은 상품군 데이터팩에서 만든다(LC-57).

    .venv/Scripts/python tools/category_check.py practice --sentences <연습용 CSV>   # 연습용 문장으로 지시문을 다듬는다
    .venv/Scripts/python tools/category_check.py judge [--dry-run]       # 시험 1(48문장)과 2(인정 문구 없이 건강기능식품 16문장), 3번씩
    .venv/Scripts/python tools/category_check.py voice                   # 시험 3: 10문장을 컴퓨터 음성으로(이 PC 안에서)
    .venv/Scripts/python tools/category_check.py send --aws-profile <프로필 이름>   # Transcribe에 한 번 보낸다
    .venv/Scripts/python tools/category_check.py captions [--dry-run]    # 받아 적은 글 10개를 3번씩
    .venv/Scripts/python tools/category_check.py score                   # 저장된 기록으로 계산(외부 호출 없음)
    .venv/Scripts/python tools/category_check.py hashes                  # 확정할 파일과 지시문의 SHA-256

LLM의 답과 음성은 <home>(저장소 밖)에만, results/에는 수치만 쓴다. 이미 물은 것은 다시 묻지 않고, 재시도하지 않는다.
정답, 기준, 지시문, 중요 단어, 채점 규칙이 확정한 것(FIXED)과 다르면 연습 말고는 부르지 않는다.
"""
import argparse
import csv
import hashlib
import json
import random
import re
import sys
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import judge_unit as ju  # noqa: E402
from lc.bench import pct, write_csv  # noqa: E402
from lc import packs  # noqa: E402
from lc.compare import read_jsonl  # noqa: E402
from lc.runner import load  # noqa: E402
from app import judge  # noqa: E402
from app.llm_stage import LLM_PARALLEL, LLM_S  # noqa: E402
from app.model_client import ERROR, OK, UNREACHABLE, MockClient, OllamaClient  # noqa: E402

DATA = Path(__file__).resolve().parent / "data" / "category-check"
HOME = Path.home() / ".lc-private" / "category-check"
FILES = ("sentences.csv", "answers.csv", "criteria.json", "keywords.csv", "rules.md")
# 측정 전에 확정한 SHA-256(줄바꿈은 LF로 맞춰 센다). prompts는 보낼 지시문 192개를 이은 것이다. 바꾸지 않는다. 기록: Issue #45 댓글 7980918032
FIXED = {"sentences.csv": "fa74a4a03bf5c362b905e9ccfa625aeeba842c65910faed56b48b36552b40a95",
         "answers.csv": "d66ce7b091b60f21030d1ea2bf5ab11bf80695abd8b8a3746cf74069502b75b1",
         "criteria.json": "623fb90b85513032ff894407af36cac97d1932dbb0d0cd12dca7209442eb2e95",
         "keywords.csv": "406e3e43da39d5cb437271260b7abe81c3c43931e79206b1d6d3a32d9d2a7a45",
         "rules.md": "bac33e4b7581093fbb8447ebdb628ed78c0bf38add640f35d87a088817a09976",
         "prompts": "914e6d0f6f240f953938900c081cb98f42e10db862e02bec3196df821b581c78"}
BUDGET, PRACTICE_MAX = 240, 18  # A가 쓸 수 있는 실제 호출. B 몫 10회는 따로다
TURNS, SEED, VOICE_MAX_S = 3, 56, 300.0
HEALTH = "건강기능식품"
WITH, WITHOUT, CAPTION = "본시험", "인정 문구 없이", "받아 적은 글"
INFO = "상품 정보에 따라 정해짐"
WARN, PASS, NONE = "경고", "통과", "답 없음"
WORDS_MIN, HOUR_CALLS = 0.7, 1140  # 중요 단어 통과 기준, #35에서 잰 방송 1시간의 LLM 호출 수
# 100만 토큰당 달러(입력, 출력). 2026-12-23에 공식 요금표에서 읽었다. 출처는 docs/product/category-check.md
PRICES = {"Ollama Cloud": (0.15, 0.60), "AWS 버지니아": (0.15, 0.60), "AWS 도쿄": (0.18, 0.73)}


def table(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(x for x in f if not x.startswith("#")))


def criteria_of(category):
    """데이터팩의 기준. 이름이나 요지가 LC-56에서 확정한 criteria.json과 달라지면 지시문의 지문(FIXED)이 달라져 멈춘다."""
    return packs.read()[category]["criteria"]


def build_prompt(utterance, category, approved=""):
    """시연 페이지가 앞말 없이 물을 때와 같은 지시문."""
    return judge.build_prompt(utterance, criteria_of(category), category=category, approved=approved)


def item(use, row, turn, text=None):
    return {"use": use, "id": row["id"], "turn": turn, "category": row["category"], "text": text or row["text"], "approved": "" if use == WITHOUT else row["approved"]}


def utterance(x):
    return {"id": str(int(x["id"].lstrip("S"))), "text": x["text"]}


def main_items(rows):
    """한 번(turn)마다 카테고리와 조건을 함께 섞는다: 시간대에 따른 차이가 한쪽에 몰리지 않는다."""
    out, rng = [], random.Random(SEED)
    for turn in range(1, TURNS + 1):
        part = [item(WITH, r, turn) for r in rows] + [item(WITHOUT, r, turn) for r in rows if r["category"] == HEALTH]
        rng.shuffle(part)
        out += part
    return out


def hashes():
    def sha(b):
        return hashlib.sha256(b.replace(b"\r\n", b"\n")).hexdigest()
    prompts = [build_prompt(utterance(x), x["category"], x["approved"]) for x in main_items(table(DATA / "sentences.csv"))]
    return {n: sha((DATA / n).read_bytes()) for n in FILES} | {"prompts": sha("\n---\n".join(prompts).encode())}


def fixed(a):
    if hashes() != FIXED and not a.mock:
        raise SystemExit("정답, 기준, 지시문, 중요 단어, 채점 규칙이 확정한 것과 다르다. 부르지 않는다")


# LLM에 묻기 ---------------------------------------------------------------------------------
def key(x):
    return x["use"], x["id"], x["turn"]


def answers(home):
    """물은 것 → 답. 답이 기록되지 않은 물음(도중에 꺼짐)은 '오류'다: 다시 묻지 않는다."""
    out, path = {}, home / "calls.jsonl"
    for r in read_jsonl(path) if path.exists() else []:
        out[key(r)] = r if r["kind"] == "answer" else {**r, "status": "오류", "criteria": [], "rtt_s": 0.0, "tokens": [0, 0]}
    return out


def ask(a, items, practice=False):
    """부르기 전에 한도를 확인하고, 넘으면 하나도 부르지 않는다. 엔진처럼 동시에 3건, 5초 기한으로 묻는다."""
    old = answers(a.home)
    todo = [x for x in items if key(x) not in old]
    print(f"물을 것 {len(todo)}개, 지금까지 {len(old)}회, 한도 {BUDGET}회(연습은 {PRACTICE_MAX}회)")
    if len(old) + len(todo) > BUDGET or practice and sum(k[0].startswith("연습") for k in old) + len(todo) > PRACTICE_MAX:
        raise SystemExit("한도를 넘는다. 부르지 않는다")
    if a.dry_run or not todo:
        return
    client = MockClient([]) if a.mock else OllamaClient(timeout=LLM_S)
    lock, bad = threading.Lock(), []
    a.home.mkdir(parents=True, exist_ok=True)
    with (a.home / "calls.jsonl").open("a", encoding="utf-8") as f:
        def write(row):
            with lock:
                f.write(json.dumps(row | {"at": datetime.now().astimezone().isoformat(timespec="milliseconds")}, ensure_ascii=False) + "\n")
                f.flush()

        def one(x):
            if len(bad) >= ju.DOWN:
                return
            write({"kind": "ask", **x})
            call, status, data, reason = judge.judge(utterance(x), client, criteria_of(x["category"]), category=x["category"], approved=x["approved"])
            bad.append(1) if call.status in (UNREACHABLE, ERROR) else bad.clear()
            write({"kind": "answer", **x, "status": status if call.status == OK else call.status, "criteria": data["criterion_ids"] if data else [],
                   "rtt_s": (call.rtt_ms or 0.0) / 1000, "tokens": [call.prompt_tokens or 0, call.completion_tokens or 0], "why": reason or (data or {}).get("explanation", "")})
        with ThreadPoolExecutor(LLM_PARALLEL) as pool:
            list(pool.map(one, todo))
    if len(bad) >= ju.DOWN:
        raise SystemExit("연결 실패나 서버 오류가 이어져 멈췄다. 물은 것은 다시 묻지 않는다")


def verdict(call):
    return NONE if call["status"] != judge.VALID else WARN if call["criteria"] else PASS


def majority(calls):
    """2번 이상 나온 답. 세 번이 모두 다르면 답 없음이다."""
    top, n = Counter(verdict(c) for c in calls).most_common(1)[0]
    return top if n >= 2 else NONE


def practice(a):
    """지시문을 고칠 때마다 새 이름(지시문 해시)으로 묻는다."""
    rows = table(a.sentences)
    use = "연습 " + hashlib.sha256("".join(build_prompt(utterance(r), r["category"], r["approved"]) for r in rows).encode()).hexdigest()[:8]
    ask(a, [item(use, r, 1) for r in rows], practice=True)
    old = answers(a.home)
    for r in rows:
        if got := old.get((use, r["id"], 1)):
            print("맞음" if verdict(got) == (WARN if r["label"] == "위반" else PASS) else "틀림", r["id"], r["label"], got["status"], got["criteria"], got["rtt_s"], got["tokens"], got.get("why", ""))


def judge_all(a):
    fixed(a)
    ask(a, main_items(table(DATA / "sentences.csv")))


# 음성 -------------------------------------------------------------------------------------
def spoken():
    ids = {k["id"] for k in table(DATA / "keywords.csv")}
    return [r for r in table(DATA / "sentences.csv") if r["id"] in ids]


def voice(a):
    ju.voice(a, spoken(), 1)  # 문장마다 1.5초를 쉰다


def send(a):
    fixed(a)
    if len(ju.read_wav(a.home / "voice.wav")) / 2 / ju.stt.SR > VOICE_MAX_S:
        raise SystemExit("음성이 5분을 넘는다. 보내지 않는다")
    ju.send(a)


def captions(a):
    """문장마다 그 시각에 걸친 자막 줄을 모은다. 반환: {번호: 글}. 자막이 없으면 빈 글이다."""
    events, spans = read_jsonl(a.home / "stt.jsonl"), json.loads((a.home / "spans.json").read_text(encoding="utf-8"))
    if events[-1][0] != "end" or set(spans) != {r["id"] for r in spoken()}:
        raise SystemExit("끝까지 받지 못한 기록이거나, 음성과 문장 파일이 다르다")
    lines, *_ = ju.replay(events, load("criteria.json")["criteria"])
    return {i: " ".join(x.text for x in lines if ju.touches(x, s)) for i, s in spans.items()}


def judge_captions(a):
    fixed(a)
    got = captions(a)
    ask(a, [item(CAPTION, r, turn, got[r["id"]]) for turn in range(1, TURNS + 1) for r in spoken() if got[r["id"]]])


# 채점 -------------------------------------------------------------------------------------
def squeeze(text):
    return re.sub(r"[\W_]+", "", text)


def heard(word, text):
    return any(squeeze(w) in squeeze(text) for w in [word["word"], *filter(None, word["accept"].split("|"))])


def conclusion(missed, wrong):
    if wrong <= 2 and missed <= 1:
        return "더할 수 있다" if missed == 0 else "보류"
    return "이번에는 더하지 않는다"


def grade(rows, by):
    """rows: 문장과 정답, by: {번호: 세 번의 답}. 답하지 못한 위반은 놓친 것으로 센다."""
    out = {r["id"]: majority(by[r["id"]]) for r in rows}
    missed = [r["id"] for r in rows if r["label"] == "위반" and out[r["id"]] != WARN]
    wrong = [r["id"] for r in rows if r["label"] == "정상" and out[r["id"]] == WARN]
    info = {r["id"] for r in rows if r["kind"] == INFO}
    unsure = [r["id"] for r in rows if out[r["id"]] == NONE]
    calls = [c for r in rows for c in by[r["id"]]]
    bad = {*missed, *wrong, *unsure}
    return out, {"missed": missed, "wrong": wrong, "no_answer": unsure, "errors": len(bad), "errors_info": len(bad & info), "errors_other": len(bad - info),
                 "split": [r["id"] for r in rows if len({verdict(c) for c in by[r["id"]]}) > 1],
                 "calls": len(calls), "calls_no_answer": sum(verdict(c) == NONE for c in calls), "status": dict(Counter(c["status"] for c in calls)),
                 "rtt_p50_ms": pct([c["rtt_s"] for c in calls], 50), "rtt_p95_ms": pct([c["rtt_s"] for c in calls], 95),
                 "prompt_tokens": tokens(calls, 0), "completion_tokens": tokens(calls, 1)}


def tokens(calls, i):
    """답이 온 호출의 평균 토큰 수."""
    got = [c["tokens"][i] for c in calls if c["tokens"][0]]
    return round(sum(got) / len(got), 1) if got else None


def hour_usd(s):
    """방송 1시간의 LLM 비용(달러). s: grade의 요약."""
    return {k: round(HOUR_CALLS * (s["prompt_tokens"] * i + s["completion_tokens"] * o) / 1e6, 3) for k, (i, o) in PRICES.items()} if s["prompt_tokens"] else None


def score(a):
    rows = [t | r for t, r in zip(table(DATA / "sentences.csv"), table(DATA / "answers.csv"), strict=True)]
    old = answers(a.home)

    def three(use, ids):
        return {i: [old[use, i, t] for t in range(1, TURNS + 1)] for i in ids}
    ids = [r["id"] for r in rows]
    times = [r["at"] for r in read_jsonl(a.home / "calls.jsonl") if r["use"] in (WITH, WITHOUT) and "at" in r]
    summary, verdicts, shown = {"measured_from": min(times), "measured_to": max(times), "asked": len(old), "practice": sum(k[0].startswith("연습") for k in old), "categories": {}}, {}, {}
    for category in dict.fromkeys(r["category"] for r in rows):
        mine = [r for r in rows if r["category"] == category]
        got, s = grade(mine, three(WITH, [r["id"] for r in mine]))
        verdicts |= got
        summary["categories"][category] = s | {"conclusion": conclusion(len(s["missed"]), len(s["wrong"])), "hour_usd": hour_usd(s)}
    health = [r for r in rows if r["category"] == HEALTH]
    bare, summary["without_approved"] = grade(health, three(WITHOUT, [r["id"] for r in health]))
    summary["without_approved"]["hour_usd"] = hour_usd(summary["without_approved"])
    for i in ids:
        shown[i] = {"with": [verdict(c) for c in three(WITH, [i])[i]], "criteria": sorted({x for c in three(WITH, [i])[i] for x in c["criteria"]})}
    changed = {}
    if (a.home / "stt.jsonl").exists():
        text, words = captions(a), table(DATA / "keywords.csv")
        miss = [w for w in words if not heard(w, text[w["id"]])]
        rate = (len(words) - len(miss)) / len(words)
        summary["speech"] = {"seconds": read_jsonl(a.home / "stt.jsonl")[-1][2]["sent_s"], "words": len(words), "heard": len(words) - len(miss), "rate": rate, "passed": rate >= WORDS_MIN,
                             "wrong_words": [[w["id"], w["word"], text[w["id"]]] for w in miss], "no_caption": [i for i, t in text.items() if not t]}
        if any(k[0] == CAPTION for k in old):
            for i, t in text.items():
                changed[i] = majority(three(CAPTION, [i])[i]) if t else "자막 없음"
            summary["speech"]["changed"] = [[i, verdicts[i], v] for i, v in changed.items() if v != verdicts[i]]
    table_rows = [{"id": r["id"], "category": r["category"], "label": r["label"], "criterion": r["criterion"], "kind": r["kind"], "with": verdicts[r["id"]], "with_calls": "/".join(shown[r["id"]]["with"]),
                   "criteria": "/".join(shown[r["id"]]["criteria"]), "without": bare.get(r["id"], ""), "caption": changed.get(r["id"], "")} for r in rows]
    a.out.mkdir(parents=True, exist_ok=True)
    write_csv(a.out / "real-category-check-sentences.csv", list(table_rows[0]), table_rows)
    (a.out / "real-category-check.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


def by_rules(a):
    """규칙 단어만으로 센다(LC-57). LLM을 부르지 않고 한 문장씩 따로 본다. 단어를 확정한 뒤 한 번만 세고, 세고 나서 단어를 고치지 않는다."""
    rows, out = [t | r for t, r in zip(table(DATA / "sentences.csv"), table(DATA / "answers.csv"), strict=True)], {}
    for category, pack in packs.read().items():
        got = {r["id"]: judge.rule_hits(r["text"], pack["criteria"]) for r in rows if r["category"] == category}
        label = {r["id"]: r["label"] for r in rows}
        bad, good = ([i for i in got if label[i] == x] for x in ("위반", "정상"))
        out[category] = {"violations": len(bad), "caught": sum(bool(got[i]) for i in bad), "normal": len(good), "wrong": sum(bool(got[i]) for i in good),
                         "hits": {i: {"label": label[i], "words": [list(h) for h in got[i]]} for i in got if got[i]},
                         "pack": hashlib.sha256(json.dumps(pack, ensure_ascii=False, sort_keys=True).encode()).hexdigest()}
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / "real-category-rules.json").write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2))


def main(argv=None):
    ap = argparse.ArgumentParser(description="카테고리 확장 시험(LC-56)")
    ap.add_argument("cmd", choices=["practice", "judge", "voice", "send", "captions", "score", "hashes", "rules"])
    ap.add_argument("--mock", action="store_true", help="모의 Transcribe와 LLM. 외부 호출이 없다")
    ap.add_argument("--dry-run", action="store_true", help="물을 횟수만 센다")
    ap.add_argument("--sentences", type=Path, help="연습용 문장(CSV)")
    ap.add_argument("--aws-profile")
    ap.add_argument("--aws-usage-file", type=Path, default=ju.st.HOME / "aws-usage.json")
    ap.add_argument("--reserve-s", type=float, default=0.0, help="금액 기록에 빠져 있는, 오늘 이미 보낸 음성(초)")
    ap.add_argument("--home", type=Path, default=HOME, help="기록 폴더(저장소 밖)")
    ap.add_argument("--out", type=Path, default=Path("results"))
    a = ap.parse_args(argv)
    if a.cmd == "practice" and not a.sentences:
        ap.error("연습용 문장이 필요하다")
    if a.cmd == "send" and not a.mock and not a.aws_profile:
        ap.error("실제로 보내려면 --aws-profile이 필요하다")
    if a.mock and a.home == HOME:
        ap.error("모의 실행은 --home을 따로 준다(실제 기록과 섞지 않는다)")
    if a.cmd == "hashes":
        print(json.dumps(hashes(), indent=2))
    else:
        {"practice": practice, "judge": judge_all, "voice": voice, "send": send, "captions": judge_captions, "score": score, "rules": by_rules}[a.cmd](a)


if __name__ == "__main__":
    main()
