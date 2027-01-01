"""과장·욕설 분류기 프로그램(LC-112). 창이 켜고, 창이 꺼지면 같이 꺼진다. 학습한 폴더(private)의 파이썬으로 돈다.

한 줄에 {"id", "lines", "chat"}을 받아 {"kinds": 걸린 묶음들, "top": [가장 높은 묶음, 점수]} 둘을 돌려준다.
앞의 것은 마지막 줄에서 끝난 문장들의 답이고, 뒤의 것은 아직 끝나지 않은 문장의 답이다(said.asks). 물은 것이 없으면 top이 null이다.
사용: classify.py <분류기 폴더> <모델 폴더 이름>
"""
import json
import sys
from pathlib import Path


def main():
    here, run = Path(sys.argv[1]), Path(sys.argv[1]) / "runs" / sys.argv[2]
    out, sys.stdout = sys.stdout, sys.stderr  # 라이브러리가 찍는 글이 답에 섞이지 않게 한다
    sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(here)]
    from claim_window.said import asks
    from score import score  # 시험할 때와 같은 셈을 쓴다
    from transformers import AutoModelForSequenceClassification, AutoTokenizer
    cuts = json.loads((run / "report.json").read_text(encoding="utf-8"))["기준 점수"]
    tok = AutoTokenizer.from_pretrained(run / "model", local_files_only=True)
    model = AutoModelForSequenceClassification.from_pretrained(run / "model", local_files_only=True).eval()

    def look(lines, chat=False):
        asked = asks(lines, chat)
        told = iter(score(model, tok, [t for texts in asked for t in texts], "cpu"))
        seen = []
        for texts in asked:
            best = dict(zip(cuts, map(max, zip(*[next(told) for _ in texts])))) if texts else {}
            top = max(best, key=best.get, default=None)
            seen.append({"kinds": [k for k, v in best.items() if v >= cuts[k]], "top": top and [top, round(best[top], 4)]})
        return seen

    look(["준비"])  # 첫 답이 늦지 않게 한 번 돌려 둔다
    print("ready", file=out, flush=True)
    for line in sys.stdin:
        asked = json.loads(line)
        print(json.dumps({"id": asked["id"], "seen": look(asked["lines"], asked["chat"])}), file=out, flush=True)


if __name__ == "__main__":
    main()
