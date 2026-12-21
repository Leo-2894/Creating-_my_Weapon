"""STT 지연 측정(LC-06~LC-08).

엔진은 vad(t0, t1) -> [(start, end)]와 transcribe(t0, t1) -> [(start, end, text)]만 제공한다(초, 측정 구간 기준).
stream()은 음성을 chunk초씩 실제 시간 속도로 흘려 넣는 것처럼 진행하고, 발화가 min_silence초 무음으로 닫히면
그 구간을 받아쓰기해 확정 자막으로 낸다. 시각은 clock.now()(측정 시작 기준 초)로 잰다.
"""
import glob
import os
import subprocess
import sys
import threading
import time

SR = 16000
CONFIRMED, MISSED = "확정", "누락"


class RealClock:
    def __init__(self):
        self.t0 = time.perf_counter()

    def now(self):
        return time.perf_counter() - self.t0

    def wait_until(self, t):
        delay = t - self.now()
        if delay > 0:
            time.sleep(delay)


class VirtualClock:
    """모의·시험용: 기다리지 않고, 엔진이 쓴 계산 시간(advance)만큼만 흐른다."""

    def __init__(self):
        self.t = 0.0

    def now(self):
        return self.t

    def wait_until(self, t):
        self.t = max(self.t, t)

    def advance(self, dt):
        self.t += dt


class MockEngine:
    """모의 STT(GPU·음성 파일 없음). speech 구간에서 자막을 내고, ghosts 구간(무음)에서도 자막을 지어내며, drop 구간은 자막을 내지 않는다."""

    label, device, model_name, fallback = "모의", "모의", "모의", ""

    def __init__(self, clock, duration=60.0, speech=None, ghosts=(), drop=(), cost=0.2):
        self.clock, self.duration, self.cost = clock, duration, cost
        self.speech = list(speech) if speech is not None else [(s, s + 3.0) for s in range(2, int(duration) - 4, 6)]
        self.ghosts, self.drop = list(ghosts), set(drop)
        self.hotwords = None

    def set_min_silence(self, sec):
        pass

    def words(self, t0, t1):
        """오프라인 받아쓰기(단어 시각). 발화마다 두 문장: 앞 문장은 발화 가운데에서 끝난다."""
        out = []
        for s, e in self.speech:
            if s >= t0 and e <= t1:
                m = (s + e) / 2
                out += [(s, m - 0.2, "[모의]"), (m - 0.2, m, "앞문장."), (m, e - 0.2, "[모의]"), (e - 0.2, e, "뒷문장.")]
        return out

    def vad(self, t0, t1):
        return [(max(s, t0), min(e, t1)) for s, e in self.speech if e > t0 and s < t1]

    def transcribe(self, t0, t1):
        self.clock.advance(self.cost * (t1 - t0))  # 받아쓰기 계산 시간 흉내
        # 강제 받아쓰기로 잘린 발화는 잘린 부분만 받아 적는다
        segs = [(max(s, t0), min(e, t1), "[모의] 자막") for s, e in self.speech if e > t0 and s < t1 and (s, e) not in self.drop]
        segs += [(s, e, "[모의] 지어낸 자막") for s, e in self.ghosts if s >= t0 and e <= t1]
        return sorted(segs)


def _add_cuda_dll_dirs():
    """pip로 설치한 nvidia-cublas·cudnn DLL을 Windows에서 찾게 한다."""
    if os.name != "nt":
        return
    for d in glob.glob(os.path.join(sys.prefix, "Lib", "site-packages", "nvidia", "*", "bin")):
        os.add_dll_directory(d)
        os.environ["PATH"] = d + os.pathsep + os.environ["PATH"]


class WhisperEngine:
    label = "실제"

    def __init__(self, path, start, duration, model, device, compute_type, cpu_model):
        _add_cuda_dll_dirs()
        from faster_whisper import WhisperModel
        from faster_whisper.vad import VadOptions, get_speech_timestamps

        self._vad, self._VadOptions = get_speech_timestamps, VadOptions
        self.set_min_silence(0.5)
        self.hotwords = None
        if path is None:  # 시연 페이지(LC-13): 브라우저가 보낸 소리를 append()로 쌓는다
            import numpy
            self._np, self.audio = numpy, numpy.zeros(SR, numpy.float32)  # 예열용 1초 무음, _load 뒤 비운다
        else:
            self.load_audio(path, start, duration)
        self.duration = len(self.audio) / SR
        self.fallback = ""
        try:
            self._load(WhisperModel, model, device, compute_type)
        except Exception as e:  # GPU·CUDA 라이브러리 실패는 숨기지 않고 CPU 작은 모델로 대체
            if device == "cpu":
                raise
            self.fallback = f"{device} 실패({type(e).__name__}: {str(e)[:160]}) → cpu/{cpu_model}"
            print(f"[경고] GPU 실행 실패, CPU 대체: {self.fallback}", file=sys.stderr)
            self._load(WhisperModel, cpu_model, "cpu", "int8")
        if path is None:
            self.reset()

    def load_audio(self, path, start, duration):
        from faster_whisper import decode_audio
        self.audio = decode_audio(path, sampling_rate=SR)[int(start * SR): int((start + duration) * SR)]
        self.duration = len(self.audio) / SR

    def reset(self):
        self.audio = self._np.zeros(0, self._np.float32)

    def append(self, pcm):
        """16kHz 단일 채널 16비트 PCM 바이트를 뒤에 붙인다."""
        x = self._np.frombuffer(pcm, "<i2").astype(self._np.float32) / 32768.0
        self.audio = self._np.concatenate([self.audio, x])

    def _load(self, WhisperModel, model, device, compute_type):
        self.model = WhisperModel(model, device=device, compute_type=compute_type)
        self.device, self.model_name = f"{device}/{compute_type}", model
        list(self.model.transcribe(self.audio[:SR], language="ko")[0])  # 첫 호출에서 CUDA 라이브러리 오류를 미리 드러낸다

    def set_min_silence(self, sec):
        self._opts = self._VadOptions(min_silence_duration_ms=int(sec * 1000))

    def words(self, t0, t1):
        """오프라인 받아쓰기(단어 시각 포함, beam 5). 문장 기준 시각과 정답 자막 초안에 쓴다."""
        segs, _ = self.model.transcribe(self.audio[int(t0 * SR): int(t1 * SR)], language="ko", word_timestamps=True)
        return [(t0 + w.start, t0 + w.end, w.word) for seg in segs for w in (seg.words or [])]

    def vad(self, t0, t1):
        ts = self._vad(self.audio[int(t0 * SR): int(t1 * SR)], self._opts)
        return [(t0 + d["start"] / SR, t0 + d["end"] / SR) for d in ts]

    def transcribe(self, t0, t1):
        segs, _ = self.model.transcribe(self.audio[int(t0 * SR): int(t1 * SR)], language="ko",
                                        beam_size=1, condition_on_previous_text=False, hotwords=self.hotwords)
        return [(t0 + s.start, t0 + s.end, s.text.strip()) for s in segs]


def sentences_from_words(words, enders=".?!。"):
    """단어 [(start, end, word)]를 문장 끝 문장부호에서 끊어 [(start, end, text)]로 만든다. 끝에 부호가 없는 꼬리도 한 문장이다."""
    out, cur = [], []
    for w in words:
        cur.append(w)
        if w[2].strip().endswith(tuple(enders)):
            out.append((cur[0][0], cur[-1][1], "".join(x[2] for x in cur).strip()))
            cur = []
    if cur:
        out.append((cur[0][0], cur[-1][1], "".join(x[2] for x in cur).strip()))
    return out


class Track:
    """한 자막 방식의 진행 상태. 확정 자막을 subs에 쌓는다. 자막: dict(start, end, text, confirmed_at)."""

    def __init__(self, engine, clock, subs, min_silence, max_buffer):
        self.engine, self.clock, self.subs = engine, clock, subs
        self.min_silence, self.max_buffer = min_silence, max_buffer
        self.committed = self.busy = 0.0

    def step(self, t, final):
        """t초까지 도착한 음성에서 닫힌 발화나 가득 찬 버퍼가 있으면 받아쓰기해 확정한다."""
        self.engine.set_min_silence(self.min_silence)  # 두 방식이 엔진 하나를 함께 쓰므로 매번 자기 기준으로 맞춘다
        speech = self.engine.vad(self.committed, t)
        closed = [e for s, e in speech if e <= t - self.min_silence]
        if final:
            cut = t
        elif closed:
            cut = closed[-1]
        elif t - self.committed >= self.max_buffer:
            cut = t
        else:
            if not speech:
                self.committed = max(self.committed, t - self.min_silence)  # 무음만 쌓이면 버린다
            return
        c0 = self.clock.now()
        segs = self.engine.transcribe(self.committed, cut)
        confirmed_at = self.clock.now()
        self.busy += confirmed_at - c0
        self.subs.extend({"start": s, "end": e, "text": x, "confirmed_at": confirmed_at} for s, e, x in segs if x)
        self.committed = cut


def stream(engine, duration, clock, subs, chunk=0.5, min_silence=0.5, max_buffer=30.0, on_tick=None):
    """확정 자막을 subs에 쌓고(문맥 파악이 진행 중에 읽는다) 받아쓰기 계산 시간 합계를 돌려준다."""
    track, t = Track(engine, clock, subs, min_silence, max_buffer), 0.0
    while t < duration:
        t = min(t + chunk, duration)
        clock.wait_until(t)  # 이 시각까지의 음성이 도착했다(받아쓰기가 밀리면 기다리지 않고 바로 진행)
        if on_tick:
            on_tick(t)
        track.step(t, t >= duration)
    return track.busy


def stream_dual(clock, duration, fast, precise, chunk=0.5):
    """이중 STT(LC-24): 모델 하나로 빠른 자막을 먼저 처리하고, 빠른 자막이 밀리지 않았을 때만 정밀 자막을 처리한다.
    이미 시작한 정밀 받아쓰기는 중간에 멈추지 않으므로 그 시간만큼 빠른 자막이 늦을 수 있다(그 영향을 재는 것이 목적이다)."""
    t = 0.0
    while t < duration:
        t = min(t + chunk, duration)
        clock.wait_until(t)
        final = t >= duration
        fast.step(t, final)
        if final or clock.now() < t + chunk:
            precise.step(t, final)


def match(utterances, subs):
    """발화별 행과 무음 구간 자막(지어낸 문장 의심) 목록. 누락 발화의 지연은 inf로 둬 p95에 포함한다."""
    rows = []
    for i, (s, e) in enumerate(utterances, 1):
        hit = [x for x in subs if x["start"] < e and x["end"] > s]
        if hit:
            done = max(x["confirmed_at"] for x in hit)
            rows.append({"idx": i, "start": s, "end": e, "status": CONFIRMED, "confirmed_at": done,
                         "latency_s": done - e, "chars": sum(len(x["text"]) for x in hit)})
        else:
            rows.append({"idx": i, "start": s, "end": e, "status": MISSED, "confirmed_at": None,
                         "latency_s": float("inf"), "chars": 0})
    ghosts = [x for x in subs if not any(x["start"] < e and x["end"] > s for s, e in utterances)]
    return rows, ghosts


class GpuMemPeak:
    """nvidia-smi를 0.5초마다 읽어 GPU 전체 메모리 사용량 최댓값(MiB)을 잰다. 못 읽으면 None."""

    def __init__(self):
        self.peak, self._stop = None, threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True)

    def _read(self):
        try:
            out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                                 capture_output=True, text=True, timeout=5).stdout
            return max(int(x) for x in out.split())
        except (OSError, ValueError, subprocess.SubprocessError):
            return None

    def _run(self):
        while not self._stop.is_set():
            v = self._read()
            if v is not None:
                self.peak = max(self.peak or 0, v)
            self._stop.wait(0.5)

    def __enter__(self):
        self.baseline = self._read()
        self._t.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._t.join()
