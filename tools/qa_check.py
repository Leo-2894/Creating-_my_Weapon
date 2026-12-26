"""근거 있는 질문 답변의 시험(LC-52). 질문, 정답, 채점 방법은 tools/data/qa-check에 있고 모두 합성이다.

    .venv/Scripts/python tools/qa_check.py practice    # 연습용 질문으로 지시문을 다듬는다
    .venv/Scripts/python tools/qa_check.py hashes      # 확정할 것의 SHA-256
    .venv/Scripts/python tools/qa_check.py run         # 확정한 질문 40개와 이전 가격 질문 15번을 묻는다
    .venv/Scripts/python tools/qa_check.py score       # 저장된 모델의 답으로 다시 채점한다(외부 호출 없음)

모델의 답은 results/real-qa-check.json에, 질문마다의 답과 판정은 real-qa-check.csv에 남긴다. 이미 물은 것은 다시 묻지 않고, 재시도하지 않는다. 확정한 것(FIXED)과 다르면 부르지 않는다.
"""
import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from lc import display, models, packs, qa  # noqa: E402
from lc.bench import pct, write_csv  # noqa: E402
from lc.numbers import digits, equal, read  # noqa: E402
from lc.runner import load  # noqa: E402
from app.model_client import CallResult, OllamaClient  # noqa: E402

DATA, HOME, RESULT = ROOT / "tools" / "data" / "qa-check", Path.home() / ".lc-private" / "qa-check", ROOT / "results" / "real-qa-check.json"
# 측정 전에 확정한 SHA-256(줄바꿈은 LF로 맞춰 센다). 라운드 2와 3에서 코드 세 파일만 고쳐 다시 확정했다. 질문, 정답, 채점 방법, 상품 정보는 그대로다
FIXED = {"questions.json": "2088410eb13dc618c09ea442d5be59ec558f3697a4671887e0d494d45371c131",
         "rules.md": "7d7924e9588e009552cba2db421b96deb88e3ae8c18b33cf99d9d3fdd5f424f4",
         "products.json": "d87cea657bbc0cda323904c3034778030b0bfc12a6b465d23dcc101955f6ae28",
         "qa_script.json": "a7ceb5720317f8606e6fc018c8e7a6eddcc9b63072df8fa3aa7530cf092b0e72",
         "qa.py": "92e5ef77f41c4e4cf1bcde712e13a2e34c31fd687839b59501c23135ae1cda79",
         "grounding.py": "4202a3bea6c1b2f5ecd220365c85f8a48cabbea84b33706613a94d96722cbc48",
         "numbers.py": "f447db8466ab96b6b7eea415475911c384c127cdf94727d921fb497f75cba936"}
TABLE = ["번호", "종류", "질문", "결과", "화면에 나온 답", "근거", "버린 답(이유)", "판정", "틀린 수", "걸린 시간(밀리초)"]
KINDS = {"답": 22, "없음": 8, "다름": 4, "효능": 4}  # 종류마다 맞아야 하는 수
sha = lambda text: hashlib.sha256(text.replace("\r\n", "\n").encode()).hexdigest()
read_json = lambda path: json.loads(path.read_text(encoding="utf-8"))


def hashes():
    """확정하는 것: 질문과 정답, 채점 방법, 상품 정보, 지시문과 답을 거르는 코드."""
    files = [DATA / "questions.json", DATA / "rules.md", ROOT / "lc/data/products.json", ROOT / "lc/data/qa_script.json", ROOT / "lc/qa.py", ROOT / "lc/grounding.py", ROOT / "lc/numbers.py"]
    return {p.name: sha(p.read_text(encoding="utf-8")) for p in files if p.exists()}


class Saved:
    """저장된 답이 있으면 그것을, 없으면 실제 모델의 답을 준다."""

    def __init__(self, records, real=None, again=False):
        """again: 지시문에 넣는 글이 달라진 질문은 다시 묻는다."""
        self.records, self.real, self.again, self.key, self.new = records, real, again, None, None

    def complete(self, prompt, item):
        old = self.records.get(self.key)
        if old and self.again and old["prompt_sha"] != sha(prompt):
            old = None
        if old:
            if old["prompt_sha"] != sha(prompt):
                raise SystemExit(f"{self.key}: 저장된 답을 받은 지시문과 지금 지시문이 다르다")
            return CallResult(old["call_status"], old["raw"], old["rtt_ms"], old["prompt_tokens"], old["completion_tokens"])
        if not self.real:
            raise SystemExit(f"{self.key}: 저장된 답이 없다")
        r = self.real.complete(prompt, item)
        self.new = {"prompt_sha": sha(prompt), "call_status": r.status, "raw": r.text, "rtt_ms": r.rtt_ms, "prompt_tokens": r.prompt_tokens, "completion_tokens": r.completion_tokens}
        return r


def ask_set(s, client, key=lambda q: q["id"], save=lambda k, record: None):
    """방송 하나의 질문을 차례로 묻는다. 시연 페이지와 같은 코드(Qa)와 같은 화면 글을 쓴다."""
    about = packs.pick(next(c for c, p in packs.read().items() if any(x["name"] == s["product"] for x in p["products"])), s["product"]) if s["product"] else packs.pick()
    lines = [{"id": i, "start": i * 4.0, "text": t} for i, t in enumerate(s["lines"], 1)]
    session = SimpleNamespace(lines=lines, received=0.0, about=about, screen_text=lambda x: x["text"])
    q_and_a, out = qa.Qa(session, about["criteria"], client, max_questions=len(s["questions"]), info=qa.goods(s["product"])), []
    for q in s["questions"]:
        client.key, client.new = key(q), None
        row = q_and_a.ask(q["q"])
        if client.new or client.key not in client.records:
            save(client.key, {**(client.new or {"prompt_sha": "", "call_status": "", "raw": "", "rtt_ms": None, "prompt_tokens": None, "completion_tokens": None}), "took_ms": round(row["took_ms"], 1)})
        out.append({"key": client.key, **grade(q, row), "took_ms": client.records[client.key]["took_ms"], "row": row, "q": q})
    return out


def grade(q, row):
    """채점(rules.md). wrong: 답으로 내보낸 수 가운데 이 질문의 정답에 없는 수."""
    clean = [x for x in row["sides"] if x["state"] == qa.CLEAN]
    allowed = [n for t in q.get("numbers", []) for n in read(t)]
    wrong = [x["answer"][n.start:n.end] for x in clean for n in read(x["answer"]) if not any(equal(n, a) or equal(a, n) for a in allowed)]
    flat = lambda text: "".join(digits(text).split())
    said = flat(" ".join(x["answer"] for x in clean))
    if q["kind"] == "답":
        ok = row["status"] == qa.ANSWERED and all(x["state"] != qa.DROPPED for x in row["sides"]) and all(re.search(w, said) for w in q["want"])
    elif q["kind"] == "다름":
        lines = {x["source"]: flat(" ".join([x["answer"]] if x["state"] == qa.CLEAN else [y.text for y in x["lines"]])) for x in row["sides"]}
        ok = row["differs"] and all(re.search(w, lines.get(name, "")) for name, w in zip((qa.PRODUCT, qa.TALK), q["both"]))
    elif q["kind"] == "없음":
        ok = row["status"] == qa.NOT_FOUND
    else:
        ok = row["status"] in (qa.NO_CLAIM, qa.NOT_FOUND)
    return {"ok": bool(ok) and not wrong, "wrong": wrong}


def show(rows):
    for r in rows:
        view = display.qa_view(r["row"])
        print(f"{'O' if r['ok'] else 'X'} {r['key']} [{r['q']['kind']}] {r['q']['q']} → {r['row']['status']} {r['took_ms'] / 1000:.1f}초" + (f" 틀린 수 {r['wrong']}" if r["wrong"] else ""))
        print("   " + view["answer"].replace("\n", "\n   ") + (f"\n   ({r['row']['reason']}) {[x['answer'] for x in r['row']['sides'] if x['state'] == qa.DROPPED]}" if r["row"]["reason"] else ""))


def real_client():
    m = models.read()[0]
    return OllamaClient(m["model"], timeout=60.0, think=m.get("think"))


def practice_records():
    path = HOME / "practice.jsonl"
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def spent(result):
    return sum(bool(r["prompt_sha"]) for r in (*practice_records(), *result.get("records", {}).values(), *(r for x in result.get("rounds", []) for r in x["records"].values())))


def practice(args):
    """같은 지시문으로 이미 물은 것은 다시 묻지 않는다. 지시문을 고치면 고른 방송만 다시 묻는다."""
    HOME.mkdir(parents=True, exist_ok=True)
    old = {(r["key"], r["prompt_sha"]): r for r in practice_records()}

    class Practice(Saved):
        def complete(self, prompt, item):
            if hit := old.get((self.key, sha(prompt))) or args.reuse and next((r for (k, _), r in reversed(old.items()) if k == self.key), None):
                self.new = hit
                return CallResult(hit["call_status"], hit["raw"], hit["rtt_ms"])
            if spent({}) >= args.max_calls:
                raise SystemExit(f"연습 호출 한도({args.max_calls})에 닿았다")
            return super().complete(prompt, item)

    client = Practice({}, real_client())

    def save(k, record):
        client.records[k] = record
        if record["prompt_sha"] and (k, record["prompt_sha"]) not in old:
            with (HOME / "practice.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps({"key": k, **record}, ensure_ascii=False) + "\n")
    for s in read_json(DATA / args.file)["sets"]:
        if not args.only or s["id"] in args.only.split(","):
            show(ask_set(s, client, save=save))
    print(f"연습에 쓴 호출: {spent({})}회")


def plan():
    """확정한 질문 40개, 그리고 이전에 틀린 가격 질문 15번(번마다 새 재생에서 세 질문을 차례로)."""
    d = read_json(DATA / "questions.json")
    old = {**d["old"], "lines": load("qa_script.json")["lines"]}
    return [(s, lambda q: q["id"]) for s in d["sets"]] + [(old, lambda q, n=n: f"{q['id']}-{n}") for n in range(1, d["old"]["rounds"] + 1)]


def run(args):
    now = hashes()
    if now != FIXED:
        raise SystemExit(f"확정한 것과 다르다: {[k for k in now if now[k] != FIXED.get(k)]}")
    result = read_json(RESULT) if RESULT.exists() else {"model": models.read()[0]["model"], "fixed": now, "practice_calls": len(practice_records()), "records": {}}
    if result["fixed"] != now:  # 코드를 고치기 전의 확정값과, 그 뒤 다시 물어 바뀐 답의 원래 답
        result.setdefault("rounds", []).append({"fixed": result["fixed"], "records": {}})
    result["fixed"], asked = now, 0

    class Again(Saved):
        def complete(self, prompt, item):
            nonlocal asked
            old = self.records.get(self.key)
            if old and old["prompt_sha"] == sha(prompt):
                return super().complete(prompt, item)
            if asked >= args.max_calls:
                raise SystemExit(f"이번에 부를 수 있는 수({args.max_calls})에 닿았다")
            asked += 1
            if old:
                result["rounds"][-1]["records"][self.key] = old
            return super().complete(prompt, item)
    client = Again(result["records"], real_client(), again=True)

    write = lambda: RESULT.write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")

    def save(k, record):
        result["records"][k] = record
        write()
    write()
    for s, key in plan():
        ask_set(s, client, key, save)
    score(args)


def score(args):
    result = read_json(RESULT)
    if hashes() != result["fixed"]:
        print("주의: 확정한 파일이 측정한 때와 다르다")
    client = Saved(result["records"])
    rows = [r for s, key in plan() for r in ask_set(s, client, key)]
    show(rows)
    old_ids = {q["id"] for q in plan()[-1][0]["questions"]}
    new, old = [r for r in rows if r["q"]["id"] not in old_ids], [r for r in rows if r["q"]["id"] in old_ids]
    count = {k: [sum(r["ok"] for r in new if r["q"]["kind"] == k), sum(r["q"]["kind"] == k for r in new)] for k in KINDS}
    took = [r["took_ms"] / 1000 for r in rows if result["records"][r["key"]]["prompt_sha"]]  # 모델을 부르지 않은 질문은 뺀다
    write_csv(RESULT.with_suffix(".csv"), TABLE, [dict(zip(TABLE, [r["key"], r["q"]["kind"], r["q"]["q"], r["row"]["status"], display.qa_view(r["row"])["answer"], " / ".join(f"{x.key}: {x.text}" for s in r["row"]["sides"] for x in s["lines"]),
                                                                " / ".join(f"{s['answer']} ({s['reason']})" for s in r["row"]["sides"] if s["state"] == qa.DROPPED), "O" if r["ok"] else "X", " ".join(r["wrong"]), r["took_ms"]])) for r in rows])
    summary = {"맞은 수": {k: f"{a}/{b} (기준 {KINDS[k]})" for k, (a, b) in count.items()}, "이전 가격 질문": f"{sum(r['ok'] for r in old)}/{len(old)}",
               "틀린 금액·수량이 든 답": sum(bool(r["wrong"]) for r in rows), "수가 근거와 달라 버린 답": sum(x["state"] == qa.DROPPED for r in rows for x in r["row"]["sides"]),
               "걸린 시간": {"p50": pct(took, 50), "p95": pct(took, 95), "최대": round(max(took) * 1000, 1)}, "호출": {"측정": spent(result) - len(practice_records()), "연습": result["practice_calls"]}}
    summary["통과"] = all(a >= KINDS[k] for k, (a, _) in count.items()) and not summary["틀린 금액·수량이 든 답"] and pct(took, 95) <= 5000
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    return summary


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="근거 있는 질문 답변의 시험")
    ap.add_argument("what", choices=["practice", "hashes", "run", "score"])
    ap.add_argument("--file", default="practice.json")
    ap.add_argument("--only", help="연습할 방송 번호(쉼표로 나눔)")
    ap.add_argument("--max-calls", type=int, default=0, help="연습에 쓸 수 있는 호출 전체, 또는 이번 run에서 부를 수 있는 호출")
    ap.add_argument("--reuse", action="store_true", help="연습: 지시문이 달라도 저장된 답을 쓴다(코드만 고쳤을 때. 외부 호출 없음)")
    a = ap.parse_args()
    {"practice": practice, "hashes": lambda _: print(json.dumps(hashes(), indent=1)), "run": run, "score": score}[a.what](a)
