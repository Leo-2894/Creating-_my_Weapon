"""실행기: 고정 대본을 한 줄씩 흘려보내 판정하고 지연·호출 상태·토큰을 CSV로 남긴다.

    python -m lc.runner --mode mock
    python -m lc.runner --mode real --max-calls 20
"""
import argparse
import csv
import datetime as dt
import json
import math
import sys
import time
from pathlib import Path

from app import resources
from app.judge import VALID, NOT_JUDGED, judge
from app.model_client import MockClient, OllamaClient

DATA = Path(__file__).parent / "data"
CAP_SKIPPED = "상한 초과 미호출"
UNKNOWN = "확인 불가"
FIELDS = [
    "mode", "utterance_id", "kind", "text", "input_at", "logged_at", "e2e_latency_ms", "model_rtt_ms",
    "call_status", "call_detail", "judgment_status", "violation_candidate", "criterion_ids", "explanation",
    "prompt_tokens", "completion_tokens", "expected_violation", "expected_criteria",
]


def load(name):
    if (resources.DATA / name).exists():  # 기준 목록과 요금은 엔진과 같은 파일을 쓴다
        return resources.load(name)
    return json.loads((DATA / name).read_text(encoding="utf-8"))


def now():
    return dt.datetime.now().astimezone().isoformat(timespec="milliseconds")


def percentile(values, p):
    """nearest-rank 방식. 표본이 적으면 p95는 최댓값에 가깝다."""
    if not values:
        return None
    s = sorted(values)
    return s[max(0, math.ceil(p / 100 * len(s)) - 1)]


def run(client, utterances, criteria, interval=0.0, max_calls=20, out=sys.stdout, sleep=time.sleep):
    """발언마다 행 dict를 만든다. 재시도 없음. 호출 수가 max_calls에 이르면 남은 발언은 호출하지 않는다."""
    rows, calls = [], 0
    for i, u in enumerate(utterances):
        if i and interval:
            sleep(interval)
        input_at, t0 = now(), time.perf_counter()
        row = {
            "mode": client.label, "utterance_id": u["id"], "kind": u.get("kind", ""), "text": u["text"],
            "input_at": input_at, "expected_violation": u["expected"]["violation"],
            "expected_criteria": "|".join(u["expected"]["criteria"]),
        }
        if calls >= max_calls:
            row.update(call_status=CAP_SKIPPED, judgment_status=NOT_JUDGED, model_rtt_ms="",
                       prompt_tokens=UNKNOWN, completion_tokens=UNKNOWN)
            print(f"[{u['id']}] {CAP_SKIPPED} (상한 {max_calls})", file=out)
        else:
            calls += 1
            call, status, data, reason = judge(u, client, criteria)
            row.update(
                call_status=call.status, call_detail=call.detail if status == NOT_JUDGED else (reason or ""),
                judgment_status=status,
                model_rtt_ms="" if call.rtt_ms is None else round(call.rtt_ms, 1),
                prompt_tokens=UNKNOWN if call.prompt_tokens is None else call.prompt_tokens,
                completion_tokens=UNKNOWN if call.completion_tokens is None else call.completion_tokens,
            )
            if data:
                row.update(violation_candidate=data["violation_candidate"],
                           criterion_ids="|".join(data["criterion_ids"]), explanation=data["explanation"])
            if data and data["violation_candidate"]:
                print(f"[{client.label}][위반 후보] {u['id']} \"{u['text']}\" 기준 {row['criterion_ids']}: {data['explanation']}", file=out)
            else:
                print(f"[{u['id']}] 호출 {call.status} / {status}" + (f" ({row['call_detail']})" if row["call_detail"] else ""), file=out)
        out.flush()
        row["logged_at"] = now()
        row["e2e_latency_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        rows.append(row)
    return rows, calls


def summarize(rows, calls, mode):
    pos = [r for r in rows if r["expected_violation"]]
    neg = [r for r in rows if not r["expected_violation"]]
    flagged = lambda r: r["judgment_status"] == VALID and r.get("violation_candidate") is True
    tp = [r for r in pos if flagged(r)]
    ok = [r for r in rows if r["call_status"] == "성공"]
    toks = [r for r in ok if isinstance(r["prompt_tokens"], int) and isinstance(r["completion_tokens"], int)]
    e2e = [r["e2e_latency_ms"] for r in ok]
    rtt = [r["model_rtt_ms"] for r in ok]
    return {
        "mode": mode,
        "utterances": len(rows),
        "calls": calls,
        "call_status": {s: sum(r["call_status"] == s for r in rows) for s in sorted({r["call_status"] for r in rows})},
        "judgment_status": {s: sum(r["judgment_status"] == s for r in rows) for s in sorted({r["judgment_status"] for r in rows})},
        "e2e_latency_ms": {"n": len(e2e), "p50": percentile(e2e, 50), "p95": percentile(e2e, 95)},
        "model_rtt_ms": {"n": len(rtt), "p50": percentile(rtt, 50), "p95": percentile(rtt, 95)},
        "tokens": ({"prompt": sum(r["prompt_tokens"] for r in toks), "completion": sum(r["completion_tokens"] for r in toks),
                    "counted_calls": len(toks)} if toks else UNKNOWN),
        "detection": f"{len(tp)}/{len(pos)}",
        "criterion_match": f"{sum(set(r['expected_criteria'].split('|')) <= set(r.get('criterion_ids', '').split('|')) for r in tp)}/{len(tp)}",
        "false_positive": f"{sum(flagged(r) for r in neg)}/{len(neg)}",
        "note": "검토 후보 집계이며 법적 위반 판정이 아니다. 지연 통계는 호출 성공 발언만, 분모는 대본 전체 정답 기준(무효·미호출은 미탐지).",
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="가상 방송 발언 AI 규제 판정 지연 측정")
    ap.add_argument("--mode", choices=["mock", "real"], default="mock")
    ap.add_argument("--interval", type=float, default=1.0, help="발언 사이 간격(초)")
    ap.add_argument("--max-calls", type=int, default=20, help="실행당 호출 상한")
    ap.add_argument("--timeout", type=float, default=60.0, help="호출 시간 초과(초)")
    ap.add_argument("--model", default="gpt-oss:120b-cloud")
    ap.add_argument("--out", help="결과 CSV 경로(기본 results/run-<mode>-<시각>.csv)")
    args = ap.parse_args(argv)

    criteria = load("criteria.json")["criteria"]
    script = load("script.json")
    if args.mode == "real":
        client = OllamaClient(args.model, timeout=args.timeout)
        print(f"모델: {args.model} (Ollama Cloud, 발언이 외부로 전송됨) / 실제 호출 상한: {args.max_calls} / 시간 초과: {args.timeout}s / 재시도 없음")
    else:
        client = MockClient(criteria)
        print(f"모델: 모의 응답(외부 호출 없음) / 호출 상한: {args.max_calls}")
    print(f"대본: {script['broadcast']['title']} 발언 {len(script['utterances'])}건, 간격 {args.interval}s")

    rows, calls = run(client, script["utterances"], criteria, args.interval, args.max_calls)
    out = Path(args.out or f"results/run-{args.mode}-{dt.datetime.now():%Y%m%d-%H%M%S}.csv")
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, FIELDS)
        w.writeheader()
        w.writerows(rows)
    summary = summarize(rows, calls, client.label)
    out.with_suffix(".summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"CSV: {out}")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
