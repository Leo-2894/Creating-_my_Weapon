"""talk.json의 방송을 처음부터 끝까지 해 보고 말, 소리, 답한 시간, 금액을 남긴다. 고치기 전 코드도 같은 순서로 돌린다.

python ailive/tests/talk.py <남길 폴더> [--code 다른 코드의 폴더] [--fake]
--fake가 없으면 실제 AI와 목소리를 쓰고 요금이 나온다.
"""
import argparse
import asyncio
import copy
import io
import json
import re
import sys
from difflib import SequenceMatcher
from itertools import combinations
from pathlib import Path

PLAN = json.loads((Path(__file__).parent / "talk.json").read_text("utf-8"))
NONE = re.compile(r"정보에[^.!?]{0,14}(?:없|안 나|안 적)|(?:적혀|나와|쓰여)\s?있지(?:는|도)? 않|안 (?:적혀|나와)|정보(?:가|는) 없")


def count(rows):
    """W-2: 거의 같은 두 말, 묻지 않았는데 '정보에 없다'고 한 말."""
    letters = [(r, re.sub(r"[^가-힣a-z0-9]", "", r["text"].lower())) for r in rows]
    twins = [(a[0]["text"], b[0]["text"]) for a, b in combinations(letters, 2) if min(len(a[1]), len(b[1])) > 6 and SequenceMatcher(None, a[1], b[1]).ratio() > 0.8]
    none = {}
    for r in rows:
        if r["kind"] not in ("answer", "chat") and NONE.search(r["text"]):
            none.setdefault(r["product"], []).append(r["text"])
    return twins, none


async def go(a, out):
    from ailive import persona, script
    from ailive.app import CONFIG
    from ailive.brain import Brain, Money
    from ailive.fake import FakeVoice, fake_brain
    from ailive.show import Show
    from ailive.voice import Voice
    rows, asked, sounds, took = [], {}, [], []

    def send(m, to=None):
        if m["t"] == "say":
            at = m["at"] / 1000 - show.began
            rows.append({"at": round(at, 2), "s": m["ms"] / 1000, **{k: m[k] for k in ("kind", "product", "text")}})
            if m["ask"] and m["ask"]["text"] in asked:
                took.append({"text": m["ask"]["text"], "s": round(at - asked.pop(m["ask"]["text"]), 1)})
            sounds.append((at, show.voices.get(m["id"])))
    voice = FakeVoice() if a.fake else Voice(CONFIG["voice"])
    if not a.fake:
        await voice.warm()
    money = Money(CONFIG, None if a.fake else out / "usage.jsonl", a.stop)
    show = Show(CONFIG, Brain(CONFIG, money, fake_brain if a.fake else None), voice, send, seed=7)
    products = [{"photos": [], "model": None, "blanks": [], **p} for p in copy.deepcopy(PLAN["products"])]
    show.setup = {**show.setup, "card": persona.cards()[PLAN["card"]], "minutes": PLAN["minutes"], "character": {"image": None, "mouth": None}, "products": products}
    show.script, blanks, by_ai = await script.write(show.brain, show.card, products, PLAN["minutes"])
    (out / "script.json").write_text(json.dumps(show.script, ensure_ascii=False, indent=1), "utf-8")
    if not by_ai:
        sys.exit("AI가 대본을 다 쓰지 못해 방송 전에 멈춤.")
    for p in products:
        p["blanks"] = blanks[p["id"]]
    show.approve(script.digest(show.script))
    ready = money.usd
    show.start()
    for e in PLAN["events"]:
        await asyncio.sleep(max(0, show.began + e["at"] - show.now()))
        if not a.fake and sum(not x for _, x in sounds) > 5:  # 소리가 없으면 말의 길이가 어림이라 비교할 수 없다
            sys.exit("목소리를 제때 만들지 못해 멈춤. 컴퓨터가 한가할 때 다시 한다.")
        do = getattr(show, e["do"], None)  # 고치기 전 코드는 누르기(tap)와 들어온 손님(join)을 모른다
        if e["do"] in ("chat", "ask"):
            no = do(e["nick"], e["text"], e["nick"])
            if e["do"] == "ask":
                asked[e["text"]] = e["at"]
        elif e["do"] == "buy":
            no = do(e["nick"], e["product"], e["qty"])
        else:
            no = do and do(e["who"], *([e["product"]] if "product" in e else []))
        if no:
            print("받지 않음:", e, no)
    while show.state != "ended":
        await asyncio.sleep(0.5)
    twins, none = count(rows)
    gaps = [round(b["at"] - a["at"] - a["s"], 2) for a, b in zip(rows, rows[1:], strict=False)]
    times = {}  # 상품 → [대본의 첫 말, 마지막 말이 끝난 때]
    for r in rows:
        if r["kind"] == "script":
            times[r["product"]] = [times.get(r["product"], [r["at"]])[0], round(r["at"] + r["s"], 1)]
    result = {"by_ai": by_ai, "usd": {"대본": round(ready, 4), "방송": round(money.usd - ready, 4)}, "calls": money.calls, "답한 시간": took, "답하지 않음": list(asked),
              "소리 없는 말": sum(not x for _, x in sounds), "가장 긴 빈틈": max(gaps), "상품마다의 시각": times,
              "상품마다 쓴 시간": getattr(show, "spent", None),
              "비슷한 말": twins, "묻지 않은 '정보에 없다'": none, "script": show.script, "says": rows}
    (out / "talk.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), "utf-8")
    text = [f"{int(r['at'] // 60)}:{r['at'] % 60:04.1f} [{r['kind']}] {r['text']}" for r in rows]
    did = [f"{e['at'] // 60}:{e['at'] % 60:04.1f} "
           f"    ({e.get('nick') or e['who']}, {e['do']}) "
           f"{e.get('text') or e.get('product', '')} {e.get('qty', '')}".rstrip() for e in PLAN["events"]]
    (out / "talk.txt").write_text("\n".join(sorted(text + did, key=lambda x: (int(x.split(":")[0]), float(x.split(":")[1].split(" ")[0])))), "utf-8")
    if not a.fake:
        mix(sounds, out / "talk.mp3")
    print(json.dumps({k: v for k, v in result.items() if k not in ("script", "says")}, ensure_ascii=False, indent=1))


def mix(sounds, path):
    import numpy as np
    import soundfile as sf
    parts = [(at, *sf.read(io.BytesIO(data), dtype="float32")) for at, data in sounds if data]
    rate = parts[0][2]
    wav = np.zeros(int(rate * (max(at + len(x) / rate for at, x, _ in parts) + 1)), "float32")
    for at, x, _ in parts:
        i = int(at * rate)
        wav[i:i + len(x)] += x
    sf.write(path, wav, rate, format="MP3")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path)
    ap.add_argument("--code", type=Path, default=Path(__file__).resolve().parent.parent.parent)
    ap.add_argument("--fake", action="store_true")
    ap.add_argument("--stop", type=float, default=0.6, help="이 폴더에 쌓인 금액이 여기에 닿으면 AI를 부르지 않는다(달러)")
    args = ap.parse_args()
    sys.path[0] = str(args.code.resolve())
    args.out.mkdir(parents=True, exist_ok=True)
    if args.fake:
        from ailive.tests.fast import run
        run(go(args, args.out))
    else:
        asyncio.run(go(args, args.out))
