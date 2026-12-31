"""과장·욕설 분류기 프로그램(LC-112). 창이 켜고, 창이 꺼지면 같이 꺼진다. 학습한 폴더(private)의 파이썬으로 돈다.

한 줄에 {"id", "lines", "chat"}을 받아 {"kinds": 걸린 묶음들, "loud": 소리를 끌 만큼 확실한가, "top": [가장 높은 묶음, 점수]} 둘을 돌려준다.
앞의 것은 마지막 줄에서 끝난 문장들의 답이고, 뒤의 것은 아직 끝나지 않은 문장의 답이다(said.asks). 물은 것이 없으면 top이 null이다.
사용: classify.py <분류기 폴더> <모델 폴더 이름>
"""
import json
import math
import sys
from pathlib import Path


def louder(cuts, scores, kinds):
    """묶음마다 소리를 끄는 점수. 조정용 문장의 걸 말 가운데 기준 점수로 걸리는 것의 95%가 그대로 끄는 가장 높은 점수다."""
    out = {}
    for n, (name, cut) in enumerate(cuts.items()):
        got = sorted((s[n] for s, kind in zip(scores, kinds, strict=True) if kind == name and s[n] >= cut), reverse=True)
        out[name] = got[math.ceil(len(got) * 0.95) - 1]
    return out


def main():
    here, run = Path(sys.argv[1]), Path(sys.argv[1]) / "runs" / sys.argv[2]
    out, sys.stdout = sys.stdout, sys.stderr  # 라이브러리가 찍는 글이 답에 섞이지 않게 한다
    sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(here)]
    from claim_window.said import WORDS, asks, load
    from score import score  # 시험할 때와 같은 셈을 쓴다
    from transformers import AutoModelForSequenceClassification, AutoTokenizer
    report = json.loads((run / "report.json").read_text(encoding="utf-8"))
    cuts = report["기준 점수"]
    tuned = (here / "data" / "조정.jsonl").read_text(encoding="utf-8").splitlines()
    louds = louder(cuts, report["점수"], [json.loads(line)["kind"] for line in tuned])
    mild = load(here / WORDS).mild
    tok = AutoTokenizer.from_pretrained(run / "model", local_files_only=True)
    model = AutoModelForSequenceClassification.from_pretrained(run / "model", local_files_only=True).eval()

    def look(lines, chat=False):
        asked = asks([mild.sub(" ", line) for line in lines], chat)  # 약한 말은 코드가 경고만 한다
        told = iter(score(model, tok, [t for texts in asked for t in texts], "cpu"))
        seen = []
        for texts in asked:
            best = dict(zip(cuts, map(max, zip(*[next(told) for _ in texts])))) if texts else {}
            top = max(best, key=best.get, default=None)
            seen.append({"kinds": [k for k, v in best.items() if v >= cuts[k]], "loud": any(v >= louds[k] for k, v in best.items()),
                         "top": top and [top, round(best[top], 4)]})
        return seen

    look(["준비"])  # 첫 답이 늦지 않게 한 번 돌려 둔다
    print("ready", file=out, flush=True)
    for line in sys.stdin:
        asked = json.loads(line)
        print(json.dumps({"id": asked["id"], "seen": look(asked["lines"], asked["chat"])}), file=out, flush=True)


if __name__ == "__main__":
    main()
