"""잘못 읽은 말 찾기(LC-127): 만든 소리를 Whisper로 받아 적어 읽으라고 준 글과 견주고, 후보마다의 표를 찍는다.

python tools/voices/check.py <Whisper 모델 폴더>
받아 적기도 틀릴 수 있으므로 다른 곳만 추려 내고, 읽기 잘못인지는 사람이 듣고 정한다.
"""
import difflib
import json
import re
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from ailive.speech import speakable  # noqa: E402

OUT = ROOT / "private/voice84/out"
LINES = {x["id"]: speakable(x["text"]) for x in json.loads((Path(__file__).parent / "lines.json").read_text("utf-8"))}
SAME = {"소프트미스트": "softmist", "에이아이": "ai", "유에스비씨": "usbc", "유에스비시": "usbc", "유에스비": "usb", "노트북": "노트북"}
USD_PER_1000 = {"eleven": 0.04}  # https://elevenlabs.io/pricing/api, 2027-01-01


def plain(text):
    """견줄 글: 수를 한글로 풀고 띄어쓰기와 문장부호를 뺀다."""
    text = re.sub(r"[^가-힣a-z0-9]", "", speakable(text).lower())
    for a, b in SAME.items():
        text = text.replace(a, b)
    return text


def apart(want, got):
    """다르게 들린 곳: (준 글, 들린 글)."""
    a, b = plain(want), plain(got)
    return [(a[max(0, i - 2):j + 2], b[max(0, k - 2):n + 2]) for kind, i, j, k, n in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes() if kind != "equal"]


def main(model):
    from faster_whisper import WhisperModel
    ear = WhisperModel(model, device="cpu", compute_type="int8", cpu_threads=8)
    for folder in sorted(p for p in OUT.iterdir() if (p / "times.json").exists()):
        made, heard = json.loads((folder / "times.json").read_text("utf-8")), {}
        for row in made["rows"]:
            clip = f"{row['line']}-{row['take']}"
            parts, _ = ear.transcribe(str(folder / f"{clip}.wav"), language="ko", beam_size=5, condition_on_previous_text=False)
            heard[clip] = "".join(p.text for p in parts).strip()
            for a, b in apart(LINES[row["line"]], heard[clip]):
                print(f"{made['name']:11}{clip:11} 준 글 {a} / 들린 글 {b}", flush=True)
        (folder / "heard.json").write_text(json.dumps(heard, ensure_ascii=False, indent=1), "utf-8")
        mid = {k: [statistics.median(r[k] for r in made["rows"] if r["line"] == i) for i in LINES] for k in ("first_s", "all_s", "sound_s")}
        pace = sum(len(t) for t in LINES.values()) / sum(mid["sound_s"])  # 1초에 읽는 글자
        table = {"첫 소리": [round(f(mid["first_s"]), 2) for f in (min, statistics.median, max)], "다 만들기": [round(f(mid["all_s"]), 2) for f in (min, statistics.median, max)],
                 "만든 시간/소리 길이": round(sum(mid["all_s"]) / sum(mid["sound_s"]), 3), "그래픽 카드 MB": made["gpu_added_mb"], "준비": made["load_s"],
                 "1초에 읽는 글자": round(pace, 2), "15분 쉬지 않고 말할 때 달러": round(pace * 900 / 1000 * USD_PER_1000.get(made["name"], 0), 3)}
        print("표", made["name"], json.dumps(table, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main(sys.argv[1])
