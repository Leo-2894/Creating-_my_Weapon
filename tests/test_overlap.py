"""AI 기본 주소(LC-29)와 겹쳐 자르기(LC-30). STT는 모의 엔진, 글은 합성 글자. 실제 녹음·GPU·네트워크 없음."""
import contextlib
import csv
import io
import random
import tempfile
import unittest
from pathlib import Path

from lc import compare, overlap, stt
from lc.compare import normalize
from app.model_client import OllamaClient


class Address(unittest.TestCase):  # 가-1
    def test_default_host_is_ipv4_address(self):
        self.assertEqual(OllamaClient().host, "http://127.0.0.1:11434")


def joined(*chunks):
    """chunks: (단어, 조각 끝, 강제로 잘랐는지). 이어 붙인 글을 돌려준다."""
    j, out = overlap.Joiner(1.0), []
    for words, t1, forced in chunks:
        out += j.push(words, t1, forced)
    return " ".join(w[2].strip() for w in out + j.flush())


class Join(unittest.TestCase):  # 가-3: 첫 조각 0~3초, 둘째 조각 2~5초. 첫 조각은 가운데가 2.5초 전인 단어까지 바로 낸다
    A = [(1.0, 1.4, " 가나"), (2.0, 2.4, " 다라"), (2.45, 2.75, " 마바")]
    WANT = "가나 다라 마바 사아"

    def test_same_word_with_shifted_times(self):
        for d in (-0.3, -0.15, 0.0, 0.15, 0.3):  # 둘째 조각이 같은 단어를 이만큼 이르거나 늦게 적는다
            b = [(2.0 + d, 2.4 + d, " 다라"), (2.45 + d, 2.75 + d, " 마바"), (3.4, 3.8, " 사아")]
            self.assertEqual(joined((self.A, 3.0, True), (b, 5.0, False)), self.WANT, d)

    def test_word_cut_at_the_edge_is_taken_from_the_next_chunk(self):
        a = [*self.A[:2], (2.7, 3.0, " 마")]  # '마바사'가 3.0초에 잘렸다
        b = [(2.0, 2.4, " 라"), (2.7, 3.3, " 마바사"), (3.4, 3.8, " 아")]  # 앞에서는 '다라'가 잘렸다
        self.assertEqual(joined((a, 3.0, True), (b, 5.0, False)), "가나 다라 마바사 아")
        b[0] = (2.0, 2.4, " 쿵")  # 잘린 앞부분을 다른 글자로 들었다
        a[1] = (1.8, 2.4, " 다라")
        self.assertEqual(joined((a, 3.0, True), (b, 5.0, False)), "가나 다라 마바사 아")

    def test_words_split_differently(self):
        b = [(2.0, 2.75, " 다라마바"), (3.4, 3.8, " 사아")]  # 이미 낸 '다라'와 새 '마바'를 한 단어로 적었다
        self.assertEqual(normalize(joined((self.A, 3.0, True), (b, 5.0, False))), normalize(self.WANT))

    def test_word_said_twice_stays_twice(self):
        a = [(1.9, 2.2, " 정말"), (2.3, 2.6, " 정말"), (2.65, 2.95, " 좋아")]
        b = [(2.05, 2.3, " 정말"), (2.4, 2.7, " 정말"), (2.7, 3.05, " 좋아요")]
        self.assertEqual(joined((a, 3.0, True), (b, 5.0, False)), "정말 정말 좋아요")

    def test_held_word_is_not_lost(self):
        self.assertEqual(joined((self.A, 3.0, True)), "가나 다라 마바")  # 뒤에 말이 없다
        self.assertEqual(joined((self.A, 3.0, True), ([(3.4, 3.8, " 사아")], 5.0, False)), self.WANT)  # 다음 조각이 겹친 말을 놓쳤다
        long = [(1.0, 1.4, " 가나"), (1.6, 3.0, " 다라마바")]  # 다음 조각에는 뒷부분만 있다
        self.assertEqual(joined((long, 3.0, True), ([(2.0, 3.0, " 마바"), (3.4, 3.8, " 사아")], 5.0, False)), "가나 다라마바 사아")


class Speech(stt.MockEngine):
    """정해진 단어를 돌려주는 모의 STT. 조각에 걸린 단어는 들린 글자만 적고, 시각은 부를 때마다 jitter초 안에서 흔들린다."""

    def __init__(self, spoken, duration, rnd, jitter, cost=0.1):
        super().__init__(stt.VirtualClock(), duration, [], cost=cost)
        self.spoken, self.rnd, self.jitter = spoken, rnd, jitter

    def vad(self, t0, t1):
        out = []
        for s, e, _ in self.spoken:
            s, e = max(s, t0), min(e, t1)
            if e > s:
                if out and s - out[-1][1] < 0.3:
                    out[-1] = (out[-1][0], e)
                else:
                    out.append((s, e))
        return out

    def transcribe_words(self, t0, t1):
        self.clock.advance(self.cost * (t1 - t0))
        out, last = [], t0
        for s, e, text in self.spoken:
            if e <= t0 or s >= t1:
                continue
            i, j = (round((min(max(x, s), e) - s) / (e - s) * len(text)) for x in (t0, t1))
            if j > i:
                a = max(last, max(s, t0) + self.rnd.uniform(-self.jitter, self.jitter))
                b = max(a + 0.05, min(e, t1) + self.rnd.uniform(-self.jitter, self.jitter))
                last = (a + b) / 2
                out.append((a, b, " " + text[i:j]))
        return out


def talk(rnd, duration, repeat=True):
    out, t = [], 0.3
    while t < duration - 1:
        text = "".join(rnd.choice("가나다라마바사아자차카타파하") for _ in range(rnd.choice((1, 2, 2, 3, 3, 4))))
        if repeat and out and rnd.random() < 0.08:  # 같은 말을 이어서 두 번 한다
            text = out[-1][2]
        end = t + len(text) * rnd.uniform(0.12, 0.2)
        out.append((t, end, text))
        t = end + (0.5 if rnd.random() < 0.05 else rnd.choice((0.02, 0.05, 0.1)))
    return out


class Stream(unittest.TestCase):  # 가-3
    def run_one(self, seed, jitter, repeat, cost=0.1):
        rnd, subs = random.Random(seed), []
        spoken = talk(rnd, 40.0, repeat)
        eng = Speech(spoken, 40.0, rnd, jitter, cost)
        _, dropped = overlap.stream(eng, 40.0, eng.clock, subs)
        self.assertGreater(dropped, 5)  # 실제로 겹쳐서 받아썼다
        self.assertEqual(normalize("".join(x["text"] for x in subs)), "".join(w[2] for w in spoken), (seed, jitter))
        return subs

    def test_long_speech_keeps_every_word_once(self):
        for seed in range(60):
            self.run_one(seed, 0.0, True)
            self.run_one(seed, 0.1, False)  # 조각마다 단어 시각이 ±0.1초 다르다
        self.run_one(1, 0.0, True, cost=1.2)  # 받아쓰기가 밀려도 같다

    def test_new_subtitle_every_two_seconds(self):
        spoken = [(i * 0.5, i * 0.5 + 0.45, chr(0xAC00 + i * 28)) for i in range(40)]
        eng, subs = Speech(spoken, 20.0, random.Random(0), 0.0, cost=0.0), []
        overlap.stream(eng, 20.0, eng.clock, subs)
        self.assertEqual([x["confirmed_at"] for x in subs][:4], [3.0, 5.0, 7.0, 9.0])


class Compare(unittest.TestCase):  # 가-4 흐름
    def test_repeated_words(self):
        sub = lambda s, e, text: {"start": s, "end": e, "text": text}
        self.assertEqual(overlap.repeated_words([sub(0, 2, "가나 다라"), sub(2, 4, "다라 마바"), sub(4, 6, "사아")]), 1)
        self.assertEqual(overlap.repeated_words([sub(0, 2, "가나 다라"), sub(3.5, 4, "다라 마바")]), 0)  # 떨어진 말
        self.assertEqual(overlap.repeated_words([sub(0, 2, "가나"), sub(2, 4, "나비")]), 0)  # 한 글자만 우연히 같다

    def test_three_settings_in_one_table(self):
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()):
            compare.main(["--mode", "mock", "--out", f"{d}/out", "--work-dir", f"{d}/work", "--buffers", "2,3", "--silences", "0.3", "--overlap", "3:1"])
            with next(Path(d, "out").glob("compare-mock-*.csv")).open(encoding="utf-8-sig") as f:
                rows = list(csv.DictReader(f))
        self.assertEqual([(r["setting"], r["overlap_s"]) for r in rows], [("buf2-sil0.3", "0.0"), ("buf3-sil0.3", "0.0"), ("buf3-sil0.3-ov1", "1.0")])
        self.assertTrue(all(r["repeated_words"] != "" for r in rows))
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            compare.main(["--overlap", "3:3"])


if __name__ == "__main__":
    unittest.main()
