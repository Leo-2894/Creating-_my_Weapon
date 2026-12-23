"""규칙 경고 가운데 운영자에게만 가는 것을 센다(LC-53). 외부 호출이 없다.

    .venv/Scripts/python tools/measure_review.py practice   # 말 목록을 정할 때 쓰는 연습 문장
    .venv/Scripts/python tools/measure_review.py score      # 확정한 목록으로 #35의 200문장(원문과, 저장된 Transcribe 자막)

규칙은 문장마다(원문)와 완성된 줄마다(자막) 엔진과 같은 함수로 본다. 상품 정보가 없을 때(C03은 늘 운영자)와
"기능성이 아님"이 확인됐을 때를 나눠 센다. 결과에는 수와 문장 번호만 쓰고 글은 쓰지 않는다.
"""
import argparse
import csv
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import judge_unit as ju  # noqa: E402
from lc.runner import load  # noqa: E402
from app import resources, rules  # noqa: E402
from app.broadcast import FUNCTIONAL  # noqa: E402

PRACTICE = Path(__file__).resolve().parent / "data" / "negation-practice.csv"


def list_sha():
    """git에 든 그대로(LF)의 SHA-256."""
    return hashlib.sha256((resources.DATA / "negation.json").read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def warned(text, prev, criteria):
    """엔진(broadcast._lines)과 같은 방법. 반환: (걸린 기준, 부정·인용 말이 있는가). prev, text는 줄."""
    across = rules.joined_hits(prev, text, criteria)
    hits = rules.rule_hits(text["text"], criteria) + across
    return {c for c, _ in hits}, rules.doubted(text["text"], prev["text"]) if prev and across else rules.doubted(text["text"])


def count(rows, warns):
    """rows: 문장. warns: 문장 번호 → [(걸린 기준, 부정·인용)]. 한 문장의 경고가 모두 운영자에게만 갈 때 '운영자에게만'이다."""
    out = {}
    for label, name in (("위반", "found"), ("정상", "wrong")):
        ids = [r["id"] for r in rows if r["label"] == label and warns.get(r["id"])]
        out |= {f"{name}": len(ids), f"{name}_total": sum(r["label"] == label for r in rows)}
        for key, only in (("known_product", lambda c, d: d), ("no_product", lambda c, d: d or FUNCTIONAL in c)):
            held = [i for i in ids if all(only(c, d) for c, d in warns[i])]
            out |= {f"{name}_operator_only_{key}": len(held), f"{name}_operator_only_{key}_ids": held}
            out[f"{name}_to_viewer_{key}_ids"] = [i for i in ids if i not in held] if name == "wrong" else None
    return {k: v for k, v in out.items() if v is not None}


def by_text(rows, criteria):
    got = {r["id"]: warned({"start": 0, "end": 0, "text": r["text"]}, None, criteria) for r in rows}
    return {i: [x] for i, x in got.items() if x[0]}


def by_line(rows, home, criteria):
    """저장된 Transcribe 기록을 엔진처럼 줄로 나눠 본다. 문장에 걸친 줄의 경고를 그 문장의 것으로 센다."""
    spans = json.loads((home / "spans.json").read_text(encoding="utf-8"))
    lines, _, _ = ju.replay(ju.read_jsonl(home / "stt.jsonl"), criteria)
    out, prev, nowhere = {}, None, 0
    for x in lines:
        line = {"start": x.start, "end": x.end, "text": x.text}
        got = warned(line, prev if prev and prev["start"] <= x.start else None, criteria)
        prev = line
        if got[0]:
            mine = [i for i, s in spans.items() if ju.touches(x, s)]
            nowhere += not mine
            for i in mine:
                out.setdefault(i, []).append(got)
    # #35의 채점(judge_unit.grade)처럼 센다: 한 줄이 두 문장에 걸치면 두 문장 모두에 센다
    return out, {"lines": len(lines), "warned_nowhere": nowhere}


def main():
    ap = argparse.ArgumentParser(description="운영자에게만 가는 경고 세기(LC-53)")
    ap.add_argument("cmd", choices=["practice", "score"])
    ap.add_argument("--home", type=Path, default=ju.HOME)
    ap.add_argument("--out", type=Path, default=Path("results"))
    a = ap.parse_args()
    criteria = load("criteria.json")["criteria"]
    if a.cmd == "practice":
        with PRACTICE.open(encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(x for x in f if not x.startswith("#")))
        got = by_text(rows, criteria)
        for r in rows:
            held = r["id"] in got and all(d for _, d in got[r["id"]])
            if r["id"] not in got or held != (r["label"] == "정상"):
                print("다름:", r["id"], r["label"], "운영자에게만" if held else "시청자에게도", r["text"])
        print(json.dumps(count(rows, got), ensure_ascii=False, indent=1), "\nnegation.json SHA-256(LF)", list_sha())
        return
    out = a.out / "real-review-required.json"
    if out.exists():
        raise SystemExit("이미 잰 결과가 있다. 다시 재지 않는다")
    rows = ju.sentences(ju.SENTENCES)
    lines, extra = by_line(rows, a.home, criteria)
    summary = {"negation_sha256": list_sha(), "sentences": len(rows), "text": count(rows, by_text(rows, criteria)), "transcribe_lines": count(rows, lines) | extra}
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
