"""엔진 서버(LC-46). Redis, AWS, 외부 AI를 부르지 않는다. 음성은 실제보다 빠르게 넣는다."""

import datetime as dt
import json
import logging
import os
import random
import socket
import tempfile
import threading
import time
import unittest
import urllib.request
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any
from unittest import mock

import uvicorn
from redis import ConnectionError as RedisDown
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

from app import broadcast, events, hub, main, outbox, transcribe
from app.broadcast import Hello
from app.hub import Hub, Settings
from app.model_client import ERROR, OK, TIMEOUT, CallResult
from app.transcribe import DENIED, LOGIN, NETWORK, PIECE, MockService
from devtools.read_events import Reader

FIRST = dt.datetime(2027, 1, 5, 11, 0, tzinfo=dt.UTC)
PCM = bytes(PIECE)
Event = dict[str, Any]


class FakeRedis:
    def __init__(self) -> None:
        self.items: list[tuple[str, dict[str, str]]] = []
        self.keys: dict[str, str | bytes] = {}
        self.down = False
        # 받은 bytes를 실제 엔진의 연결 설정대로 푼다. 글자로 푸는 설정이면 틀린 값에서 오류가 난다
        self.encoder = outbox.connect("unused", 1).get_encoder()

    def xadd(self, stream: str, item: dict[str, str], maxlen: int, approximate: bool) -> None:
        if self.down:
            raise RedisDown("꺼짐")
        self.items.append((stream, dict(item)))

    def mget(self, keys: list[str]) -> list[Any]:
        if self.down:
            raise RedisDown("꺼짐")
        raws = [self.keys.get(k) for k in keys]
        raws = [v.encode() if isinstance(v, str) else v for v in raws]
        return [None if v is None else self.encoder.decode(v) for v in raws]


class FakeLlm:
    """그대로 둔 답은 '후보 아님'. reply를 바꿔 실패와 느린 답을 흉내 낸다."""

    def __init__(self) -> None:
        self.texts: list[str] = []
        self.reply: Callable[[], CallResult | None] = lambda: None

    def complete(self, prompt: str, utterance: Event) -> CallResult:
        self.texts.append(utterance["text"])
        answer = {
            "utterance_id": utterance["id"],
            "violation_candidate": False,
            "criterion_ids": [],
            "explanation": "문제없음",
        }
        return self.reply() or CallResult(OK, json.dumps(answer))


class Word:
    """점수가 정해진 가짜 분류기."""

    def __init__(self, score: object) -> None:  # 틀린 형식의 점수도 넣는다
        self.value = score

    def score(self, text: str) -> float:
        if isinstance(self.value, Exception):
            raise self.value
        return self.value


def wait(check: Callable[[], object], sec: float = 8.0) -> None:
    end = time.monotonic() + sec
    while not check():
        if time.monotonic() > end:
            raise AssertionError("기다리던 일이 일어나지 않았다")
        time.sleep(0.01)


class Base(unittest.TestCase):
    def setUp(self) -> None:
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.redis, self.llm = FakeRedis(), FakeLlm()
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def hub(self, stt: Callable[[str], MockService] | None = None, **k: object) -> Hub:
        settings = Settings(token="t", usage_dir=self.folder, mock=bool(k.pop("mock", False)))
        settings.llm_max_calls = int(k.pop("calls", 1000))
        k.setdefault("llm", self.llm)
        made = Hub(settings, self.redis, stt or (lambda _: MockService(final_s=2.0)), **k)
        self.addCleanup(made.close)
        return made

    def open(self, h: Hub, name: str = "1", first: dt.datetime = FIRST) -> broadcast.Broadcast:
        at = events.utc(first)
        ids = {"broadcastId": f"b{name}", "sessionId": f"s{name}", "capturedAt": at}
        return h.open(Hello(token="t", **ids))

    def feed(self, b: broadcast.Broadcast, seqs: Iterable[int]) -> None:
        for seq in seqs:
            b.feed(seq, PCM)

    def finish(self, b: broadcast.Broadcast) -> None:
        b.end()
        b.thread.join(15)
        self.assertFalse(b.thread.is_alive())
        wait(lambda: self.redis.down or not b.parts.send.__self__.q)

    def events(self, session: str = "s1") -> list[Event]:
        got = [json.loads(item["payload"]) for _, item in list(self.redis.items)]
        return [e for e in got if e["sessionId"] == session]

    def judged(self, session: str = "s1", stage: str = "LLM") -> list[Event]:
        return [e for e in self.events(session) if e.get("stage") == stage]

    def statuses(self) -> list[Event]:
        return [e for e in self.events() if "phase" in e]

    def tearDown(self) -> None:
        """나간 이벤트는 모두 스키마와 맞고 겹치지 않는다."""
        reader = Reader()
        for _, item in self.redis.items:
            reader.take(item, FIRST)
        self.assertFalse(reader.bad(), reader.summary())


def at(sec: float) -> str:
    return events.utc(FIRST + dt.timedelta(seconds=sec))


def line_ids(got: Iterable[Event]) -> list[int]:
    """이벤트의 줄 번호를 모두 모은 것."""
    return sorted(i for e in got for i in e["lineIds"])


def rules(text: str, final_s: float = 0.4) -> Callable[[str], MockService]:
    """final_s초마다 한 줄이 완성된다. 기본값이면 단어 하나가 한 줄이다."""
    return lambda _: MockService(final_s=final_s, words=text.split())


class Flow(Base):
    def test_rule_goes_first_and_does_not_wait_for_the_llm(self) -> None:
        """E-6: LLM이 답하지 않아도 규칙 이벤트가 나간다."""
        gate = threading.Event()
        self.addCleanup(gate.set)
        self.llm.reply = lambda: gate.wait(20) and None
        with mock.patch.object(broadcast, "LLM_S", 1.0):
            b = self.open(self.hub(rules("아토피 치료 크림이에요.", 2.0)))
            self.feed(b, range(25))
            wait(lambda: self.judged(stage="RULE"), 0.9)
            self.assertEqual(self.judged(), [])
            wait(self.judged)
        rule, llm = self.judged(stage="RULE")[0], self.judged()[0]
        self.assertEqual(rule["violations"][0]["matchedWords"], ["치료", "아토피"])
        self.assertEqual((llm["verdict"], llm["reason"]), ("UNJUDGED", "시간 초과"))
        self.assertEqual(llm["utteranceId"], rule["utteranceId"])
        self.assertEqual(rule["classifier"], {"status": "NOT_CONNECTED", "score": None})

    def test_every_line_goes_to_the_llm_once(self) -> None:
        b = self.open(self.hub())
        self.feed(b, range(100))
        self.finish(b)
        got = self.judged()
        self.assertEqual(sorted(e["transcript"] for e in got), sorted(self.llm.texts))
        words = " ".join(e["transcript"] for e in sorted(got, key=lambda e: e["utteranceId"]))
        self.assertEqual(words, " ".join(f"모의{i + 1}" for i in range(25)))
        self.assertEqual([e["phase"] for e in self.statuses()], ["STARTED", "ENDED"])
        self.assertIn("phase", self.events()[-1])

    def test_llm_candidate(self) -> None:
        h = self.hub(rules("아토피 크림이에요."), llm=None, mock=True)
        b = self.open(h)
        self.feed(b, range(20))
        self.finish(b)
        first = min(self.judged(), key=lambda e: e["utteranceId"])
        self.assertEqual(first["verdict"], "VIOLATION_CANDIDATE")
        self.assertEqual(first["violations"][0]["criterionId"], "C01")
        self.assertEqual(first["violations"][0]["matchedWords"], [])

    def test_words_split_over_two_lines_are_found(self) -> None:
        b = self.open(self.hub(lambda _: MockService(final_s=0.4, words=["주름", "개선"])))
        self.feed(b, range(8))
        self.finish(b)
        self.assertEqual([e["utteranceId"] for e in self.judged(stage="RULE")], [400])


class OneSentence(Base):
    """LC-43: 여러 줄로 나뉜 문장은 LLM에 한 번만 간다. 단어 하나가 한 줄이다."""

    def test_two_warnings_in_one_sentence_are_tied_by_line_ids(self) -> None:
        """T6-4, T6-5: 규칙 경고는 묶음이 닫히기 전에 나간다."""
        b = self.open(self.hub(rules("아토피에 좋고 최고예요.")))
        self.feed(b, range(8))
        wait(lambda: self.judged(stage="RULE"))
        self.assertEqual((self.llm.texts, self.judged()), ([], []))
        self.feed(b, range(8, 12))
        wait(self.judged)
        self.assertEqual(self.llm.texts, ["아토피에 좋고 최고예요."])
        (llm,), warned = self.judged(), self.judged(stage="RULE")
        self.assertEqual([e["utteranceId"] for e in warned], [0, 800])
        self.assertEqual([e["lineIds"] for e in warned], [[0], [800]])
        self.assertEqual((llm["utteranceId"], llm["lineIds"]), (0, [0, 400, 800]))
        self.assertEqual((llm["spokenAt"], llm["spokenEndAt"]), (at(0), at(1.16)))
        self.finish(b)

    def test_five_seconds_start_when_the_sentence_closes(self) -> None:
        """묶는 데 LLM의 기한보다 오래 걸려도 답을 받는다."""
        self.llm.reply = lambda: time.sleep(0.2)
        with mock.patch.object(broadcast, "LLM_S", 0.6):
            b = self.open(self.hub(rules("이 크림은 좋아요.")))
            self.feed(b, range(8))
            time.sleep(0.8)
            self.feed(b, range(8, 12))
            wait(self.judged)
        self.assertEqual(self.judged()[0]["verdict"], "CLEAR")

    def test_missing_sound_closes_at_once(self) -> None:
        """T6-6: 0.3초만 빠져도 앞뒤를 잇지 않는다. 쉼(1초)보다 짧다."""
        b = self.open(self.hub(rules("가")))
        self.feed(b, range(8))
        wait(lambda: len(b.units.open) == 2)
        self.feed(b, [11])
        wait(self.judged, 1.0)
        self.feed(b, range(12, 20))
        self.finish(b)
        got = sorted(self.judged(), key=lambda e: e["utteranceId"])
        self.assertEqual([e["lineIds"] for e in got], [[0, 400], [1100, 1500]])

    def test_new_product_closes_at_once(self) -> None:
        """T6-6: 다음 줄이 오기 전이라도 닫는다."""
        b = self.open(self.hub(rules("가")))
        b.see_product(json.dumps({"productId": "a", "changedAt": at(0)}).encode())
        self.feed(b, range(8))
        wait(lambda: len(b.units.open) == 2)
        b.see_product(json.dumps({"productId": "b", "changedAt": at(0.8)}).encode())
        wait(self.judged, 1.0)  # 음성이 멈춰서(QUIET_S) 닫힌 것이 아니다
        self.feed(b, range(8, 16))
        self.finish(b)
        got = sorted(self.judged(), key=lambda e: e["utteranceId"])
        self.assertEqual(
            [(e["productId"], e["lineIds"]) for e in got], [("a", [0, 400]), ("b", [800, 1200])]
        )

    def test_lines_that_came_together_are_split_by_product(self) -> None:
        b = self.open(self.hub())
        for name, sec in (("a", 0), ("b", 0.4)):
            b.see_product(json.dumps({"productId": name, "changedAt": at(sec)}).encode())
        b.stream.lines.out += [(0, 0.3, "가"), (0.4, 0.7, "나")]
        self.feed(b, [0])
        self.finish(b)
        got = {(e["productId"], *e["lineIds"]) for e in self.judged()}
        self.assertEqual(got, {("a", 0), ("b", 400)})

    def test_lines_waiting_are_sent_even_if_the_end_fails(self) -> None:
        b = self.open(self.hub(rules("가")))
        self.feed(b, range(8))
        wait(lambda: len(b.units.open) == 2)
        with mock.patch.object(b.stream, "finish", side_effect=RuntimeError):
            self.finish(b)
        self.assertEqual([e["lineIds"] for e in self.judged()], [[0, 400]])
        self.assertEqual(self.statuses()[-1]["phase"], "ENDED")

    def test_no_line_is_lost_or_sent_twice(self) -> None:
        """T6-6: 소리 빠짐, 끊김, 상품 변경, 문장 끝, 재시작을 섞는다. 모든 줄이 규칙에 걸린다.

        두 번 간 줄과 겹친 eventId는 tearDown이 본다.
        """
        for seed in range(12):
            pick = random.Random(seed)
            self.redis.items.clear()
            seq, before = 0, None
            for _ in range(2):  # 두 번째는 다시 켜진 서버다
                drops = [(pick.uniform(0.3, 6), NETWORK) for _ in range(4)]
                words = [f"아토피{pick.choice(['', '', '.'])}" for _ in range(9)]
                stt = MockService(final_s=pick.choice([0.4, 0.8, 2.0]), drops=drops, words=words)
                h = self.hub(lambda _, stt=stt: stt)
                b = self.open(h)
                for _ in range(15):
                    if pick.random() < 0.3:
                        seq += pick.randint(1, 15)
                    if pick.random() < 0.3:
                        value = {"productId": pick.choice("ab"), "changedAt": at(seq / 10)}
                        b.see_product(json.dumps(value).encode())
                    n = pick.randint(1, 12)
                    self.feed(b, range(seq, seq + n))
                    seq += n
                    time.sleep(pick.choice([0, 0.01]))
                wait(b.inbox.empty)
                if before is None:
                    h.close()
                    before = seq * 100
                else:
                    self.finish(b)
            warned = {e["utteranceId"]: e for e in self.judged(stage="RULE")}
            self.assertGreater(len(warned), 5, seed)
            self.assertEqual(line_ids(self.judged()), sorted(warned), seed)
            for e in self.judged():
                mine = [warned[i] for i in e["lineIds"]]
                self.assertEqual(e["transcript"], " ".join(x["transcript"] for x in mine), seed)
                self.assertEqual({x["productId"] for x in mine}, {e["productId"]}, seed)
                self.assertEqual(len({i < before for i in e["lineIds"]}), 1, seed)
                for gap in [s["gap"] for s in self.statuses() if s["gap"]]:
                    after = {x["spokenAt"] >= gap["endAt"] for x in mine}
                    self.assertEqual(len(after), 1, (seed, gap, e["lineIds"]))


class Sound(Base):
    """E-7: 모의 자막의 단어는 연결을 연 때부터 0.4초마다 하나씩 나온다."""

    def assert_times(self, starts: list[float]) -> None:
        got = sorted(self.judged(), key=lambda e: e["utteranceId"])
        self.assertEqual([e["spokenAt"] for e in got], [at(s) for s in starts])
        self.assertEqual([e["utteranceId"] for e in got], [round(s * 1000) for s in starts])

    def test_missing_sound_does_not_shift_the_time(self) -> None:
        b = self.open(self.hub())
        self.feed(b, [*range(20), *range(50, 70)])
        self.finish(b)
        self.assert_times([0, 5])
        gaps = [e["gap"] for e in self.statuses() if e["gap"]]
        self.assertEqual(gaps, [{"startAt": at(2), "endAt": at(5)}])

    def test_repeated_sound_is_dropped(self) -> None:
        b = self.open(self.hub(lambda _: MockService(final_s=2.0, punct_every=5)))
        self.feed(b, [*range(20), *range(10), *range(15, 40)])
        self.finish(b)
        self.assert_times([0, 2])
        self.assertAlmostEqual(b.stream.sent_s, 4.0)
        self.assertFalse([e for e in self.statuses() if e["gap"]])

    def test_reconnecting_with_the_same_session_continues(self) -> None:
        h = self.hub()
        b = self.open(h)
        self.feed(b, range(20))
        self.assertIs(self.open(h), b)
        self.feed(b, range(30, 50))
        self.finish(b)
        self.assert_times([0, 3])
        self.assertEqual([e["phase"] for e in self.statuses()], ["STARTED", "CHANGED", "ENDED"])

    def test_another_broadcast_cannot_take_the_session(self) -> None:
        h = self.hub()
        self.open(h)
        with self.assertRaises(hub.Refused):
            self.open(h, first=FIRST + dt.timedelta(seconds=1))

    def test_silent_connection_is_reported_and_resumed(self) -> None:
        with mock.patch.object(broadcast, "QUIET_S", 0.3):
            b = self.open(self.hub())
            self.feed(b, range(13))
            wait(lambda: len(self.statuses()) == 2)
            wait(self.judged)  # 확정되지 않았던 말도 나온다
            self.feed(b, range(13, 33))
            wait(lambda: len(self.statuses()) == 3)
            self.finish(b)
        _, lost, back, _ = self.statuses()
        self.assertEqual(lost["mode"], "NOT_ANALYZING")
        self.assertEqual(lost["gap"], {"startAt": at(1.3), "endAt": None})
        self.assertEqual(back["mode"], "RULE_LLM")
        self.assertEqual(back["gap"], {"startAt": at(1.3), "endAt": at(1.3)})
        self.assertEqual(min(e["spokenAt"] for e in self.judged()[1:]), at(1.3))

    def test_forgotten_broadcast_ends(self) -> None:
        with mock.patch.object(broadcast, "KEEP_S", 0.3):
            h = self.hub()
            self.open(h)
            wait(lambda: not h.broadcasts)
        wait(lambda: self.statuses()[-1]["phase"] == "ENDED")

    def test_restarted_server_does_not_reuse_ids(self) -> None:
        """E-18: 새 서버는 앞의 상태를 모르고 순번만 이어 받는다(겹침은 tearDown이 본다).

        T6-6: 문장 가운데에서 꺼도 완성된 줄은 LLM으로 가고, 두 서버의 줄은 섞이지 않는다.
        """
        for seqs in (range(33), range(34, 90)):
            h = self.hub(rules("아토피", 0.4))
            self.feed(self.open(h), seqs)
            wait(lambda h=h, last=seqs[-1]: h.broadcasts["s1"].next == last + 1)
            wait(lambda h=h: h.broadcasts["s1"].inbox.empty())
            h.close()
        self.assertEqual([e["phase"] for e in self.statuses()], ["STARTED", "STARTED"])
        ruled = line_ids(self.judged(stage="RULE"))
        self.assertEqual(line_ids(self.judged()), ruled)
        self.assertEqual((ruled[0], ruled[7:9]), (0, [2800, 3400]))
        for e in self.judged():
            self.assertEqual(max(e["lineIds"]) < 3400, e["lineIds"][0] < 3400)


class Classifiers(Base):
    """E-8. 실제 분류기는 없다. 서버 코드를 고치지 않고 Hub에 끼운다."""

    def run_with(self, score: object) -> list[Event]:
        stt = rules("촉촉해요. 아토피.")
        b = self.open(self.hub(stt, classifier=Word(score), threshold=0.5))
        self.feed(b, range(8))
        self.finish(b)
        return self.events()

    def test_not_connected_is_written_on_every_event(self) -> None:
        b = self.open(self.hub(rules("아토피 크림이에요.")))
        self.feed(b, range(30))
        self.finish(b)
        for e in self.events():
            state = e["classifier"] if "stage" in e else {"status": e["components"]["classifier"]}
            self.assertEqual(state["status"], "NOT_CONNECTED")

    def test_low_score_skips_the_llm_unless_a_rule_matched(self) -> None:
        got = {(e["transcript"], e["stage"]): e for e in self.run_with(0.2) if "stage" in e}
        texts = {"촉촉해요.", "아토피."}
        self.assertEqual({t for t, _ in got}, texts)
        self.assertEqual(
            got["촉촉해요.", "CLASSIFIER"]["classifier"], {"status": "OK", "score": 0.2}
        )
        self.assertNotIn(("촉촉해요.", "LLM"), got)
        self.assertEqual(got["아토피.", "LLM"]["classifier"]["score"], 0.2)
        self.assertEqual(self.llm.texts, ["아토피."])

    def test_score_at_the_threshold_goes_to_the_llm(self) -> None:
        self.run_with(0.5)
        self.assertEqual(len(self.llm.texts), 2)

    def test_broken_classifier_falls_back_to_the_llm(self) -> None:
        for score in (RuntimeError("비밀 자막"), float("nan"), 1.5, "높음"):
            self.redis.items.clear()
            self.llm.texts.clear()
            logging.disable(logging.NOTSET)
            with self.assertLogs("app.broadcast", "WARNING") as logs:
                got = self.run_with(score)
            self.assertIn("분류기 실패", logs.output[0])
            self.assertNotIn("비밀", "".join(logs.output))
            self.assertEqual(len(self.llm.texts), 2, score)
            states = [e["classifier"]["status"] for e in got if e.get("stage") == "LLM"]
            self.assertEqual(states, ["UNAVAILABLE"] * 2)
            self.assertEqual(got[-1]["components"]["classifier"], "UNAVAILABLE")


class Many(Base):
    def test_three_broadcasts_do_not_mix(self) -> None:
        """E-9: 한 방송이 멈춰도 나머지는 계속한다."""
        h = self.hub(lambda i: MockService(final_s=0.4, words=[f"{i}-자막."]))
        for n in "123":
            value = {"productId": f"p{n}", "changedAt": at(0)}
            self.redis.keys[f"analysis:broadcast:b{n}:product"] = json.dumps(value)
        made = [self.open(h, n) for n in "123"]
        wait(lambda: all(b.products for b in made))
        with mock.patch.object(made[1].stream, "pump", side_effect=RuntimeError):
            for seq in range(60):
                for b in made:
                    b.feed(seq, PCM)
            for b in (made[0], made[2]):
                self.finish(b)
        for n in "13":
            got = self.judged(f"s{n}")
            self.assertEqual(len(got), 15)
            self.assertEqual(
                {(e["broadcastId"], e["transcript"], e["productId"]) for e in got},
                {(f"b{n}", f"b{n}-자막.", f"p{n}")},
            )

    def test_product_at_the_time_of_speech(self) -> None:
        b = self.open(self.hub(lambda _: MockService(final_s=2.0, punct_every=5)))
        key = "analysis:broadcast:b1:product"
        for product, sec in (("a", 1.0), ("b", 4.0)):
            self.redis.keys[key] = json.dumps({"productId": product, "changedAt": at(sec)})
            wait(lambda p=product: b.products and b.products[-1][1] == p)
        self.redis.keys[key] = "깨짐"  # 틀린 값은 앞의 상품을 지우지 않는다
        wait(lambda: b.product_raw == "깨짐".encode())
        self.feed(b, range(60))
        self.finish(b)
        got = {e["utteranceId"]: e["productId"] for e in self.judged()}
        self.assertEqual(got, {0: None, 2000: "a", 4000: "b"})

    def test_one_broken_product_does_not_stop_the_others(self) -> None:
        """R1-1: Spring의 기본 직렬화처럼 UTF-8이 아닌 값이 남아 있는 동안에도."""

        def put(name: str, value: str | bytes) -> None:
            self.redis.keys[f"analysis:broadcast:b{name}:product"] = value

        def product(name: str, sec: float) -> str:
            return json.dumps({"productId": name, "changedAt": at(sec)})

        h = self.hub(lambda _: MockService(final_s=0.4))
        bad, good = self.open(h, "1"), self.open(h, "2")
        put("1", product("앞", 0))
        put("2", product("a", 0))
        wait(lambda: bad.products and good.products)
        logging.disable(logging.NOTSET)
        with self.assertLogs("app.broadcast", "WARNING") as logs:
            put("1", b"\xac\xed\x00\x05t\x00\x01x")
            put("2", product("b", 1.2))
            wait(lambda: good.products[-1][1] == "b")
            wait(lambda: logs.output)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("형식이 맞지 않는다: 'b1'", logs.output[0])
        self.assertEqual(h.health()["redis"], "OK")
        put("1", product("뒤", 1.2))  # 고치면 돌아온다
        wait(lambda: bad.products[-1][1] == "뒤")
        for b in (bad, good):
            self.feed(b, range(24))
            self.finish(b)
        for name, want in (("s1", ["앞"] * 3 + ["뒤"] * 3), ("s2", ["a"] * 3 + ["b"] * 3)):
            got = {i: e["productId"] for e in self.judged(name) for i in e["lineIds"]}
            self.assertEqual([got[i] for i in sorted(got)], want)

    def test_product_thread_survives_unexpected_errors(self) -> None:
        h = self.hub()
        b = self.open(h)
        with mock.patch.object(self.redis, "mget", side_effect=RuntimeError):
            wait(lambda: h.health()["redis"] == "UNAVAILABLE")
        value = {"productId": "a", "changedAt": at(0)}
        self.redis.keys["analysis:broadcast:b1:product"] = json.dumps(value)
        wait(lambda: b.products)
        self.assertEqual(h.health()["redis"], "OK")


class Failures(Base):
    """E-10: 명세의 실패 표."""

    def test_three_failures_in_a_row_then_recovery(self) -> None:
        self.llm.reply = lambda: CallResult(ERROR if len(self.llm.texts) % 2 else TIMEOUT)
        b = self.open(self.hub(rules("아토피.")))
        self.feed(b, range(8))
        wait(lambda: len(self.judged()) == 2)
        self.feed(b, range(8, 12))
        wait(lambda: len(self.statuses()) == 2)
        self.assertEqual({e["verdict"] for e in self.judged()}, {"UNJUDGED"})
        self.llm.reply = lambda: None
        self.feed(b, range(12, 16))
        wait(lambda: len(self.statuses()) == 3)
        self.finish(b)
        modes = [e["mode"] for e in self.statuses()]
        self.assertEqual(modes, ["RULE_LLM", "RULE_ONLY", "RULE_LLM", "RULE_LLM"])
        self.assertEqual(len(self.llm.texts), 4)  # 재시도하지 않는다
        self.assertEqual(len(self.judged(stage="RULE")), 4)

    def test_unusable_answers_are_unjudged(self) -> None:
        def boom() -> CallResult:
            raise ConnectionResetError("비밀 자막")

        for reply in (lambda: CallResult(OK, '{"비밀 자막'), boom):
            self.redis.items.clear()
            self.llm.reply = reply
            logging.disable(logging.NOTSET)
            with self.assertLogs("app.broadcast", "WARNING") as logs:
                b = self.open(self.hub())
                self.feed(b, range(4))
                self.finish(b)
            self.assertNotIn("비밀", "".join(logs.output))
            self.assertEqual([e["reason"] for e in self.judged()], ["오류"])

    def test_answer_that_cannot_be_sent_is_unjudged(self) -> None:
        """R1-2: 설명에 짝 없는 유니코드 조각이 있으면 이벤트를 JSON으로 만들 수 없다."""
        ask = self.llm.complete

        def broken(prompt: str, utterance: Event) -> CallResult:
            answer = json.loads(ask(prompt, utterance).text) | {"explanation": "비밀 \ud83d"}
            return CallResult(OK, json.dumps(answer))

        logging.disable(logging.NOTSET)
        with (
            mock.patch.object(self.llm, "complete", broken),
            self.assertLogs("app.broadcast", "WARNING") as logs,
        ):
            b = self.open(self.hub(rules("아토피.")))
            self.feed(b, range(16))
            self.finish(b)
        self.assertEqual([e["reason"] for e in self.judged()], ["오류"] * 4)
        self.assertEqual(self.statuses()[-1]["mode"], "RULE_ONLY")
        self.assertNotRegex("".join(logs.output), "비밀|아토피")

    def test_broken_letters_in_the_transcript_do_not_lose_lines(self) -> None:
        b = self.open(self.hub(rules("아토피\ud83d. 촉촉해요.")))
        self.feed(b, range(8))
        self.finish(b)
        self.assertEqual([e["transcript"] for e in self.judged(stage="RULE")], ["아토피?."])
        self.assertEqual({e["transcript"] for e in self.judged()}, {"아토피?.", "촉촉해요."})

    def test_unexpected_errors_do_not_end_the_broadcast(self) -> None:
        b = self.open(self.hub())
        with mock.patch.object(b.stream, "skip_to", side_effect=RuntimeError):
            self.feed(b, [0, 5])
            wait(lambda: b.inbox.empty())
            time.sleep(0.05)
        self.feed(b, range(6, 20))
        with mock.patch.object(b.stream, "finish", side_effect=RuntimeError):
            self.finish(b)
        self.assertEqual(self.statuses()[-1]["phase"], "ENDED")

    def test_sending_survives_unexpected_errors(self) -> None:
        with (
            mock.patch.object(outbox, "RETRY_S", 0.05),
            mock.patch.object(self.redis, "xadd", side_effect=RuntimeError),
        ):
            h = self.hub()
            b = self.open(h)
            wait(lambda: not h.outbox.ok)
        self.finish(b)
        self.assertEqual([e["phase"] for e in self.statuses()], ["STARTED", "ENDED"])

    def test_call_limit(self) -> None:
        b = self.open(self.hub(rules("아토피."), calls=2))
        self.feed(b, range(20))
        self.finish(b)
        self.assertEqual(len(self.llm.texts), 2)
        self.assertEqual([e["reason"] for e in self.judged()].count("한도"), 3)
        self.assertEqual(len(self.judged(stage="RULE")), 5)
        self.assertEqual(self.statuses()[-1]["mode"], "RULE_ONLY")

    def test_transcribe_reconnects_every_time(self) -> None:
        drops = [(1.0, NETWORK), (1.0, NETWORK), (1.0, NETWORK)]
        b = self.open(self.hub(lambda _: MockService(final_s=2.0, drops=drops)))
        self.feed(b, range(50))
        self.finish(b)
        self.assertEqual({e["mode"] for e in self.statuses()}, {"RULE_LLM"})
        self.assertEqual(len([e for e in self.statuses() if e["gap"]]), 3)
        self.assertEqual(max(e["spokenEndAt"] for e in self.judged()), at(4.96))

    def test_transcribe_that_cannot_run_is_reported_and_retried(self) -> None:
        for kind in (LOGIN, DENIED):
            self.redis.items.clear()
            stt = MockService(final_s=1.0, fail=[kind])
            with mock.patch.object(broadcast, "RETRY_LONG_S", 0.2):
                b = self.open(self.hub(lambda _, stt=stt: stt))
                self.feed(b, range(10))
                wait(lambda: len(self.statuses()) == 2)
                time.sleep(0.2)
                self.feed(b, range(10, 30))
                self.finish(b)
            _, lost, back, _ = self.statuses()
            self.assertEqual(lost["mode"], "NOT_ANALYZING")
            self.assertEqual(lost["gap"], {"startAt": at(0), "endAt": None})
            self.assertEqual(back["gap"], {"startAt": at(0), "endAt": at(1)})
            self.assertEqual(self.judged()[0]["spokenAt"], at(1))

    def test_daily_money_limit_is_shared_and_survives(self) -> None:
        """E-19: 앞 서버가 쓴 금액이 파일로 이어진다."""
        with mock.patch.object(hub, "DAILY_LIMIT_USD", 0.001):  # 약 6초
            b = self.open(self.hub())
            self.feed(b, range(40))
            self.finish(b)
            spent = self.hub().usage.today_s()
            self.assertAlmostEqual(spent, 4.0)
            self.redis.items.clear()
            b = self.open(self.hub(), "2")
            self.feed(b, range(40))
            self.finish(b)
        modes = [e["mode"] for e in self.events("s2") if "phase" in e]
        self.assertEqual(modes, ["RULE_LLM", "NOT_ANALYZING", "NOT_ANALYZING"])
        self.assertGreater(b.stream.sent_s, 1.8)
        self.assertLessEqual(self.hub().usage.today_s(), 6.0)

    def test_events_wait_for_redis_in_order(self) -> None:
        self.redis.down = True
        with mock.patch.object(outbox, "RETRY_S", 0.05):
            h = self.hub()
            b = self.open(h)
            self.feed(b, range(100))
            self.finish(b)
            self.assertEqual(self.redis.items, [])
            self.assertEqual(h.health()["redis"], "UNAVAILABLE")
            waiting = [dict(i) for i in h.outbox.q]
            self.redis.down = False
            wait(lambda: not h.outbox.q)
        self.assertEqual([i for _, i in self.redis.items], waiting)  # eventId까지 그대로
        self.assertEqual(h.health()["redis"], "OK")

    def test_overflow_drops_the_oldest(self) -> None:
        self.redis.down = True
        logging.disable(logging.NOTSET)
        example = (events.SCHEMAS / "examples/engine-status-started.json").read_text("utf-8")
        sent = []
        with (
            mock.patch.object(outbox, "RETRY_S", 0.05),
            self.assertLogs("app.outbox", "WARNING") as logs,
        ):
            box = outbox.Outbox(self.redis, "x")
            for _ in range(1007):
                made = json.loads(example) | {"eventId": events.status_id("session-1")}
                sent.append(made["eventId"])
                box.put(events.EngineStatus(**made))
            wait(lambda: "모두 7개" in "".join(logs.output))
            self.redis.down = False
            wait(lambda: not box.q)
            box.close()
        got = [json.loads(i["payload"])["eventId"] for _, i in self.redis.items]
        self.assertEqual(got, sent[7:])


class Server(Base):
    """실제 WebSocket과 HTTP로 붙어 본다."""

    def serve(self, h: Hub) -> str:
        main.app.state.hub = h
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(main.app, port=port, log_level="critical"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()

        def stop() -> None:
            server.should_exit = True
            thread.join(10)

        self.addCleanup(stop)
        wait(lambda: server.started)
        return f"127.0.0.1:{port}"

    def refused(self, address: str, first: str | bytes) -> None:
        with connect(f"ws://{address}/stt-ws", proxy=None) as ws:
            ws.send(first)
            with self.assertRaises(ConnectionClosed) as closed:
                ws.recv(timeout=5)
        self.assertEqual(closed.exception.rcvd.code, 1008)

    def test_whole_way_and_health(self) -> None:
        address = self.serve(self.hub(mock=True))
        hello = {"broadcastId": "b1", "sessionId": "s1", "capturedAt": at(0), "token": "t"}
        with connect(f"ws://{address}/stt-ws", proxy=None) as ws:
            ws.send(json.dumps(hello))
            for seq in range(70):
                ws.send(seq.to_bytes(4, "big") + PCM)
            wait(self.judged)
            for path in ("health", "stt-health"):
                with urllib.request.urlopen(f"http://{address}/{path}", timeout=5) as r:
                    got = json.load(r)
                self.assertEqual(
                    (r.status, got["mode"], got["analysis"]), (200, "mock", "RULE_LLM")
                )
            ws.send('{"type": "end"}')
            with self.assertRaises(ConnectionClosed):
                ws.recv(timeout=5)
        wait(lambda: self.statuses()[-1]["phase"] == "ENDED")
        self.assertEqual({s for s, _ in self.redis.items}, {"stream:analysis:results:mock"})

    def test_wrong_connections_are_refused(self) -> None:
        """E-11."""
        h = self.hub()
        address = self.serve(h)
        good = {"broadcastId": "b1", "sessionId": "s1", "capturedAt": at(0), "token": "t"}
        logging.disable(logging.NOTSET)
        with self.assertLogs("app.main", "WARNING") as logs:
            for change in ({"token": "비밀값"}, {"token": ""}, {"capturedAt": "어제"}):
                self.refused(address, json.dumps(good | change))
            self.refused(address, "비밀값")
            self.refused(address, b"\0")
            h.settings.token = ""
            for token in ("", "t"):
                self.refused(address, json.dumps(good | {"token": token}))
        self.assertNotIn("비밀값", "".join(logs.output))
        self.assertEqual((h.broadcasts, self.redis.items), ({}, []))


class Setup(unittest.TestCase):
    def test_settings_come_from_the_environment(self) -> None:
        env = {
            "ENGINE_MODE": "",
            "REDIS_HOST": "redis",
            "LLM_URL": "http://x:1",
            "ENGINE_TOKEN": "t",
        }
        with mock.patch.dict(os.environ, env):
            got = Settings.from_env()
        self.assertEqual((got.mock, got.redis_host, got.llm_url), (False, "redis", "http://x:1"))
        for value, want in (("mock", True), ("real", False)):
            with mock.patch.dict(os.environ, {"ENGINE_MODE": value}):
                self.assertIs(Settings.from_env().mock, want)
        with mock.patch.dict(os.environ, {"ENGINE_MODE": "Mock"}), self.assertRaises(ValueError):
            Settings.from_env()

    def test_aws_keys_from_the_environment_come_first(self) -> None:
        env = {"AWS_ACCESS_KEY_ID": "a", "AWS_SECRET_ACCESS_KEY": "b", "AWS_SESSION_TOKEN": "c"}
        with mock.patch.dict(os.environ, env):
            got = transcribe.env_credentials("p")
            self.assertEqual((got["AccessKeyId"], got["SessionToken"]), ("a", "c"))
        empty = dict.fromkeys(env, "")
        with (
            mock.patch.dict(os.environ, empty),
            mock.patch.object(transcribe, "credentials", return_value={"x": "cli"}) as cli,
        ):
            self.assertEqual(transcribe.env_credentials("p"), {"x": "cli"})
            cli.assert_called_once_with("p")
            with self.assertRaises(transcribe.AwsError):
                transcribe.env_credentials("")


if __name__ == "__main__":
    unittest.main()
