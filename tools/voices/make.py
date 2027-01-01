"""목소리 비교 시험(LC-127): 대사 10개를 한 후보의 목소리로 세 번씩 만들고 시간과 그래픽 카드 메모리를 잰다.

python tools/voices/make.py supertonic   # 방송용 환경(.venv)
python tools/voices/make.py qwen17       # 따로 만든 환경. qwen06, zunda, eleven도 같다
소리와 잰 값은 private/voice84/out/<후보>/에 둔다(저장소에 올리지 않는다).
"""
import json
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
MODELS, OUT = ROOT / "models/voice84", ROOT / "private/voice84/out"
LINES = json.loads((Path(__file__).parent / "lines.json").read_text("utf-8"))
TIMES = 3
LIMIT = 8000  # ElevenLabs에 보낼 수 있는 글자. 무료 한도(한 달 10,000)보다 적게 둔다


def gpu_mb():
    try:
        return int(subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=10).stdout.split()[0])
    except (OSError, IndexError, ValueError, subprocess.TimeoutExpired):
        return 0


class Watch:
    """켜기 전과 견주어 늘어난 그래픽 카드 메모리의 최댓값(MB)."""
    def __enter__(self):
        self.base = self.top = gpu_mb()
        self.on = True
        self.job = threading.Thread(target=self._look, daemon=True)
        self.job.start()
        return self

    def _look(self):
        while self.on:
            self.top = max(self.top, gpu_mb())
            time.sleep(0.5)

    def __exit__(self, *_):
        self.on = False
        self.job.join()


# ---- 후보마다 (글, 대사) -> (소리, 초당 표본 수, 첫 소리까지의 초) ----
def supertonic():
    """지금 방송이 쓰는 것 그대로: 기본 카드의 목소리와 상황마다의 빠르기."""
    import io

    import soundfile as sf

    from ailive import tone
    from ailive.voice import Voice
    card = json.loads((ROOT / "ailive/cards/host.json").read_text("utf-8"))
    voice, tones = Voice(json.loads((ROOT / "ailive/config.json").read_text("utf-8"))["voice"]), tone.table(card["tone"], card["style"])

    def say(line, text):
        start = time.perf_counter()
        mp3, _, _ = voice._make(text, card["voice"]["name"], card["voice"]["speed"] * tones[line["when"]]["pace"])
        return *sf.read(io.BytesIO(mp3), dtype="float32"), time.perf_counter() - start
    return say


def qwen(size):
    import torch
    from qwen_tts import Qwen3TTSModel
    model = Qwen3TTSModel.from_pretrained(str(MODELS / size), device_map="cuda:0", dtype=torch.bfloat16, attn_implementation="sdpa")

    def say(line, text):
        start = time.perf_counter()
        torch.manual_seed(84 + line["take"])
        how = {"instruct": line["mood"] + " 말해 주세요."} if size == "qwen17" else {}  # 0.6B는 말투 지시를 받지 않는다
        waves, rate = model.generate_custom_voice(text=text, language="Korean", speaker="Sohee", **how)
        return waves[0], rate, time.perf_counter() - start  # 이 패키지는 다 만든 뒤에 소리를 준다
    return say


REF = "w a [ t a sh i w a # i ] ts u m o # m i [ n e r a r u w o ] o t a a o # m o [ ch i a r u ] i t e i m a s u .".split()


def zunda():
    """Voiceger v2의 글 읽기만 쓴다. 설치하지 않은 것을 몰래 받으려 하는 곳은 막고, 한국어에 필요한 것만 잇는다."""
    import importlib.machinery
    import types

    import librosa
    import numpy as np
    import torch
    for name in ("GPT-SoVITS", "GPT-SoVITS/GPT_SoVITS"):
        sys.path.insert(0, str(MODELS / "voiceger" / name))

    def fake(name, **has):
        m = types.ModuleType(name)
        m.__spec__ = importlib.machinery.ModuleSpec(name, None)
        m.__dict__.update(has)
        sys.modules[name] = m
        return m
    import mecab
    fake("eunjeon", Mecab=mecab.MeCab)  # g2pk2는 윈도에서 eunjeon을 찾는다. 같은 일을 하는 python-mecab-ko를 잇는다
    words = types.SimpleNamespace(dict=dict)  # 영어 낱말 사전. 영어는 먼저 한글로 바꾸므로 쓰이지 않는다
    fake("nltk", data=types.SimpleNamespace(find=lambda _: True), corpus=fake("nltk.corpus", cmudict=words))
    fake("torchmetrics")
    fake("torchmetrics.classification", MulticlassAccuracy=lambda *a, **k: torch.nn.Identity())  # 학습할 때만 쓴다
    from AR.models.t2s_model import Text2SemanticDecoder
    from module.mel_processing import spectrogram_torch
    from module.models import SynthesizerTrn
    from text import cleaned_text_to_sequence, korean
    from transformers import HubertModel
    device, kind = ("cuda", torch.float16) if torch.cuda.is_available() else ("cpu", torch.float32)
    one = torch.load(MODELS / "zunda/GPT_weights_v2/zudamon_style_1-e15.ckpt", map_location="cpu", weights_only=True)
    read = Text2SemanticDecoder(one["config"])
    print("말 모델:", read.load_state_dict({k.removeprefix("model."): v for k, v in one["weight"].items()}, strict=False))
    read = read.to(device, kind).eval()
    two = torch.load(MODELS / "zunda/SoVITS_weights_v2/zudamon_style_1_e8_s96.pth", map_location="cpu", weights_only=True)
    data, model = two["config"]["data"], {**two["config"]["model"], "semantic_frame_rate": "25hz", "version": "v2"}
    voice = SynthesizerTrn(data["filter_length"] // 2 + 1, two["config"]["train"]["segment_size"] // data["hop_length"], n_speakers=data["n_speakers"], **model)
    del voice.enc_q
    print("소리 모델:", voice.load_state_dict(two["weight"], strict=False))
    voice = voice.to(device, kind).eval()
    hubert = HubertModel.from_pretrained(str(MODELS / "sovits/chinese-hubert-base")).to(device, kind).eval()
    rate, known = data["sampling_rate"], {}

    @torch.no_grad()
    def feel(name):
        """본보기 목소리(감정) 하나를 읽어 둔다."""
        if name not in known:
            path = MODELS / f"voiceger/reference/{name}.wav"
            low, _ = librosa.load(path, sr=16000)
            low = torch.from_numpy(np.concatenate([low, np.zeros(int(rate * 0.3), "float32")])).to(device, kind)
            codes = voice.extract_latent(hubert(low[None])["last_hidden_state"].transpose(1, 2))
            high = torch.from_numpy(librosa.load(path, sr=rate)[0])
            spec = spectrogram_torch(high[None], data["filter_length"], rate, data["hop_length"], data["win_length"], center=False)
            known[name] = codes[0, 0][None], spec.to(device, kind)
        return known[name]

    @torch.no_grad()
    def say(line, text):
        start = time.perf_counter()
        torch.manual_seed(84 + line["take"])
        prompt, spec = feel(line["emo"])
        out = []
        for part in text.replace("? ", "?\n").replace(". ", ".\n").split("\n"):  # 문장마다 만든다
            mine = cleaned_text_to_sequence([p if p in korean.symbols else "UNK" for p in korean.g2p(part)], "v2")
            ids = torch.LongTensor(cleaned_text_to_sequence(REF, "v2") + mine).to(device)[None]
            got, n = read.infer_panel(ids, torch.tensor([ids.shape[-1]]).to(device), prompt, torch.zeros(1, 1024, ids.shape[-1], dtype=kind, device=device),
                                      top_k=20, top_p=0.6, temperature=0.6, early_stop_num=50 * one["config"]["data"]["max_sec"])
            wave = voice.decode(got[:, -n:][None], torch.LongTensor(mine).to(device)[None], [spec]).float().cpu().numpy()[0, 0]
            out += [wave, np.zeros(int(rate * 0.2), "float32")]
            if len(out) == 2:
                first = time.perf_counter() - start
        return np.concatenate(out[:-1]), rate, first
    return say


def eleven():
    """외부 서비스. 무료 글자 수를 지키려고 보낸 글자를 적어 두고 LIMIT을 넘기 전에 멈춘다. 키와 답의 본문은 찍지 않는다."""
    import urllib.error
    import urllib.request

    import numpy as np
    base = ROOT / "private/voice84"
    key = (base / "elevenlabs.env").read_text("utf-8").strip().removeprefix("ELEVENLABS_API_KEY=")
    voice, spent = (base / "eleven-voice.txt").read_text("utf-8").strip(), base / "eleven-chars.txt"

    def say(line, text):
        text = f"[{line['tag']}] {text}"
        used = (int(spent.read_text()) if spent.exists() else 0) + len(text)
        if used > LIMIT:
            raise SystemExit(f"무료 글자 수를 지키려고 멈춤: {used}자")
        spent.write_text(str(used))
        body = {"text": text, "model_id": "eleven_v4_turbo", "language_code": "ko", "seed": 84 + line["take"]}
        ask = urllib.request.Request(f"https://api.elevenlabs.io/v1/text-to-speech/{voice}/stream?output_format=pcm_24000", json.dumps(body).encode(),
                                     {"xi-api-key": key, "Content-Type": "application/json"})
        start = time.perf_counter()
        try:
            with urllib.request.urlopen(ask, timeout=60) as r:
                sound = r.read(4800)  # 0.1초 분량
                first = time.perf_counter() - start
                sound += r.read()
        except urllib.error.HTTPError as e:
            raise SystemExit(f"ElevenLabs가 {e.code}로 거절함") from None
        return np.frombuffer(sound, "<i2").astype("float32") / 32768, 24000, first
    return say


MAKERS = {"supertonic": supertonic, "eleven": eleven, "qwen17": lambda: qwen("qwen17"), "qwen06": lambda: qwen("qwen06"), "zunda": zunda}


def main(name):
    import numpy as np
    import soundfile as sf

    from ailive.speech import speakable
    folder = OUT / name
    folder.mkdir(parents=True, exist_ok=True)
    rows = []
    with Watch() as card:
        start = time.perf_counter()
        say = MAKERS[name]()
        say({**LINES[0], "take": 9}, "안녕하세요.")  # 처음 한 번은 준비 시간이 섞이므로 버린다
        load = time.perf_counter() - start
        for take in range(TIMES):
            for line in LINES:
                start = time.perf_counter()
                wave, rate, first = say({**line, "take": take}, speakable(line["text"]))
                all_s = time.perf_counter() - start
                wave = np.asarray(wave, "float32").squeeze()
                sf.write(folder / f"{line['id']}-{take}.wav", wave, rate)
                rows.append({"line": line["id"], "take": take, "first_s": round(first, 3), "all_s": round(all_s, 3), "sound_s": round(len(wave) / rate, 3)})
                print(rows[-1], flush=True)
    done = {"name": name, "load_s": round(load, 1), "gpu_before_mb": card.base, "gpu_added_mb": card.top - card.base, "rows": rows}
    (folder / "times.json").write_text(json.dumps(done, ensure_ascii=False, indent=1), "utf-8")
    print({k: v for k, v in done.items() if k != "rows"})


if __name__ == "__main__":
    main(sys.argv[1])
