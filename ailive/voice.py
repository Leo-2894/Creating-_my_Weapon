"""글을 목소리로 바꾼다. Supertonic 3을 이 컴퓨터에서 돌린다. 안 되면 소리 없이 넘기고, 화면이 브라우저 음성으로 읽는다."""
import asyncio
import io
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .speech import speakable

log = logging.getLogger("ailive")
ROOT = Path(__file__).resolve().parent.parent
MODEL = Path(os.environ.get("AILIVE_VOICE_DIR") or ROOT / "models/ai-live/supertonic3")
STEP_MS = 50
VOICES = {"F1": "여성, 차분하고 조금 낮음", "F2": "여성, 밝고 장난기 있음", "F3": "여성, 또렷한 아나운서", "F4": "여성, 당차고 분명함", "F5": "여성, 다정하고 부드러움",
          "M1": "남성, 활기차고 자신 있음", "M2": "남성, 깊고 진지함", "M3": "남성, 믿음직하고 세련됨", "M4": "남성, 부드럽고 젊음", "M5": "남성, 따뜻하고 잔잔함"}


def guess_ms(text):
    """소리를 만들지 못했을 때 읽는 데 걸릴 시간."""
    return 600 + 150 * len(speakable(text))


def flap(ms):
    """소리가 없을 때 입을 움직이는 모양."""
    return "".join("0473625140"[i % 10] for i in range(ms // STEP_MS))


class Voice:
    def __init__(self, cfg, model=MODEL):
        self.cfg, self.model = cfg, model
        self.tts, self.styles = None, {}
        self.pool = ThreadPoolExecutor(2, thread_name_prefix="voice")
        self.down_until = 0.0
        self.turn = asyncio.Semaphore(2)  # 차례를 기다린 시간은 고장으로 세지 않는다

    @property
    def ok(self):
        return time.monotonic() >= self.down_until

    def _load(self):
        if self.tts is None:
            from supertonic import TTS
            self.tts = TTS(model_dir=str(self.model), auto_download=False, intra_op_num_threads=self.cfg["threads"])

    def _make(self, text, name, speed):
        import numpy as np
        import soundfile as sf
        self._load()
        if name not in self.styles:
            self.styles[name] = self.tts.get_voice_style(name)
        wav, _ = self.tts.synthesize(speakable(text), voice_style=self.styles[name], total_steps=self.cfg["steps"],
                                     speed=speed, lang="ko")
        wav, rate = np.asarray(wav).squeeze(), self.tts.sample_rate
        loud = np.flatnonzero(np.abs(wav) > 0.01)  # 앞뒤의 조용한 부분은 자른다
        if len(loud):
            wav = wav[max(0, loud[0] - rate // 50):loud[-1] + rate // 8]
        step = rate * STEP_MS // 1000
        level = np.array([np.sqrt(np.mean(wav[i:i + step] ** 2)) for i in range(0, len(wav), step)])
        top = np.percentile(level, 95) or 1
        mouth = "".join(str(int(min(9, 9 * v / top))) for v in level)
        out = io.BytesIO()
        sf.write(out, wav, rate, format="MP3")
        return out.getvalue(), round(1000 * len(wav) / rate), mouth

    async def warm(self):
        """모델을 미리 읽어 둔다. 첫 마디가 늦지 않게 한다."""
        try:
            await asyncio.get_running_loop().run_in_executor(self.pool, self._make, "안녕하세요.", "F1", 1.05)
        except Exception as e:  # noqa: BLE001 - 어떤 고장이든 브라우저 음성으로 이어 간다
            self._broken(e)

    def _broken(self, e):
        self.down_until = time.monotonic() + self.cfg["retry_s"]
        log.warning("목소리를 만들지 못해 브라우저 음성으로 바꾼다: %s", type(e).__name__)

    async def speak(self, text, name="F1", speed=1.05):
        """(소리, 길이 ms, 입 모양). 만들지 못하면 소리는 None이다."""
        if self.ok:
            try:
                async with self.turn:
                    if self.ok:
                        job = asyncio.get_running_loop().run_in_executor(self.pool, self._make, text, name, speed)
                        return await asyncio.wait_for(job, self.cfg["timeout_s"])
            except Exception as e:  # noqa: BLE001
                self._broken(e)
        ms = guess_ms(text)
        return None, ms, flap(ms)
