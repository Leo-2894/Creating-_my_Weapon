"""엔진 서버(LC-46, LC-53, LC-54). Redis, AWS, 외부 AI를 부르지 않는다.

음성은 실제보다 빠르게 넣는다.
"""

import concurrent.futures
import dataclasses
import datetime as dt
import http.server
import json
import logging
import os
import queue
import random
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
import uuid
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any
from unittest import mock

import uvicorn
from redis import ConnectionError as RedisDown
from redis import SSLConnection
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

from app import broadcast, events, hub, llm_stage, main, outbox, transcribe
from app.broadcast import AUDIO_LOST, STT_DISCONNECTED, Hello
from app.hub import Hub, Settings
from app.llm_stage import Answer, LlmStage
from app.model_client import ERROR, OK, TIMEOUT, CallResult
from app.transcribe import DENIED, LOGIN, NETWORK, PIECE, STALLED, MockService
from devtools.read_events import Reader

# 상품을 바꾼 때보다 늘 뒤가 되게 조금 미래로 둔다. 24시간 넘게 미래면 연결이 거절된다
FIRST = dt.datetime.now(dt.UTC).replace(microsecond=0) + dt.timedelta(hours=12)
PCM = bytes(PIECE)
TICKET = "비밀티켓-1"
Event = dict[str, Any]


class FakeRedis:
    def __init__(self) -> None:
        self.items: list[tuple[str, dict[str, str]]] = []
        self.keys: dict[str, str | bytes] = {}
        self.down = False
        self.lock = threading.Lock()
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

    def getdel(self, key: str) -> bytes | None:
        if self.down:
            raise RedisDown(f"꺼짐 {key}")
        with self.lock:
            value = self.keys.pop(key, None)
        return value.encode() if isinstance(value, str) else value

    def issue(self, ticket: str = TICKET, broadcast: str = "b1", session: str = "s1") -> None:
        value = {"broadcastId": broadcast, "broadcastSessionId": session, "issuedBy": "시험"}
        self.keys[hub.TICKET + ticket] = json.dumps(value)


class FakeLlm:
    """답은 '후보 아님'. reply를 바꿔 실패와 느린 답을 흉내 낸다. bad가 든 글은 C01이다."""

    def __init__(self) -> None:
        self.texts: list[str] = []
        self.prompts: list[str] = []
        self.bad = "없는 말"
        self.reply: Callable[[], CallResult | None] = lambda: None

    def complete(self, prompt: str, utterance: Event) -> CallResult:
        self.texts.append(utterance["text"])
        self.prompts.append(prompt)
        found = self.bad in utterance["text"]
        answer = {
            "utterance_id": utterance["id"],
            "violation_candidate": found,
            "criterion_ids": ["C01"] if found else [],
            "explanation": "낫는다는 말" if found else "문제없음",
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
        # 문제없음과 판정 못 함은 이벤트로 나가지 않으므로 LLM 단계의 답을 여기서 본다
        self.answers: list[tuple[str, broadcast.Line, Answer]] = []
        real = LlmStage._answered

        def keep(stage: LlmStage, line: broadcast.Line, a: Answer) -> None:
            real(stage, line, a)
            self.answers.append((stage.session, line, a))

        patch = mock.patch.object(LlmStage, "_answered", keep)
        patch.start()
        self.addCleanup(patch.stop)

    def hub(self, stt: Callable[[str], MockService] | None = None, **k: object) -> Hub:
        settings = Settings(usage_dir=self.folder, mock=bool(k.pop("mock", False)))
        settings.llm_max_calls = int(k.pop("calls", 1000))
        k.setdefault("llm", self.llm)
        made = Hub(settings, self.redis, stt or (lambda _: MockService(final_s=2.0)), **k)
        self.addCleanup(made.close)
        return made

    def hello(self, name: str = "1", first: dt.datetime = FIRST) -> Hello:
        ids = {"broadcastId": f"b{name}", "sessionId": f"s{name}"}
        return Hello(token=TICKET, capturedAt=events.utc(first), **ids)

    def open(self, h: Hub, name: str = "1", first: dt.datetime = FIRST) -> broadcast.Broadcast:
        return h.open(self.hello(name, first))

    def no_poll(self) -> None:
        """상품을 see_product로 직접 넣는 시험: 비어 있는 Redis 키를 읽어 지우지 않게 한다."""
        patch = mock.patch.object(hub, "PRODUCT_POLL_S", 60)
        patch.start()
        self.addCleanup(patch.stop)

    def feed(self, b: broadcast.Broadcast, seqs: Iterable[int]) -> None:
        for seq in seqs:
            b.feed(seq, PCM)

    def finish(self, b: broadcast.Broadcast) -> None:
        b.end()
        b.thread.join(20)
        self.assertFalse(b.thread.is_alive())
        wait(lambda: self.redis.down or not b.parts.send.__self__.q)

    def payloads(self, kind: str, session: str = "s1") -> list[Event]:
        got = [
            json.loads(i["payload"]) for _, i in list(self.redis.items) if i["eventType"] == kind
        ]
        return [e for e in got if e["broadcastSessionId"] == session]

    def results(self, session: str = "s1", stage: str = "RULE") -> list[Event]:
        """판정 결과. at은 발언 번호의 밀리초다."""
        got = [e for e in self.payloads("STT_JUDGMENT_RESULT", session) if e["stage"] == stage]
        return [e | {"at": int(e["utteranceId"].rsplit("-", 1)[1])} for e in got]

    def gaps(self, session: str = "s1") -> list[tuple[str, str, str]]:
        got = self.payloads("ANALYSIS_GAP", session)
        return [(e["gapStartedAt"], e["gapEndedAt"], e["reason"]) for e in got]

    def asked(self, session: str = "s1") -> list[tuple[broadcast.Line, Answer]]:
        """LLM 단계가 끝낸 묶음, 시각 순서."""
        got = [(line, a) for s, line, a in list(self.answers) if s == session]
        return sorted(got, key=lambda x: x[0].id)

    def tearDown(self) -> None:
        """나간 이벤트는 모두 계약의 스키마와 맞고 겹치지 않는다."""
        reader = Reader()
        for _, item in self.redis.items:
            reader.take(item, FIRST)
        self.assertFalse(reader.bad(), reader.summary())


def at(sec: float) -> str:
    return events.utc(FIRST + dt.timedelta(seconds=sec))


CONTRACT = object()  # 상태에 맞게 계약대로 적는다


def product(number: int, sec: float, status: str = "UNKNOWN", codes: object = CONTRACT) -> str:
    """계약 2장의 상품 스냅샷. codes: 확인된 기능의 코드."""
    if codes is CONTRACT:
        codes = {"VERIFIED_NON_FUNCTIONAL": [], "VERIFIED_FUNCTIONAL": ["WHITENING"]}.get(status)
    return json.dumps(
        {
            "broadcastId": 42,
            "productId": number,
            "productName": "앰플",
            "price": 29900,
            "functionalStatus": status,
            "functionalCertifications": codes,
            "verifiedClaimScope": None,
            "ingredients": ["판테놀"],
            "discountConditions": None,
            "updatedAt": at(sec),
        }
    )


def gaps(count: int, name: str = "1", first: int = 0) -> list[events.Event]:
    """방송 b{name}, 세션 s{name}의 1초짜리 구간들. first초부터 시작한다."""
    return [
        events.gap_event(
            f"b{name}",
            events.AnalysisGap(
                broadcastSessionId=f"s{name}",
                gapStartedAt=at(n),
                gapEndedAt=at(n + 1),
                reason=AUDIO_LOST,
            ),
        )
        for n in range(first, first + count)
    ]


def rules(text: str, final_s: float = 0.4) -> Callable[[str], MockService]:
    """final_s초마다 한 줄이 완성된다. 기본값이면 단어 하나가 한 줄이다."""
    return lambda _: MockService(final_s=final_s, words=text.split())


class Flow(Base):
    def test_one_result_with_everything_the_team_needs(self) -> None:
        """W-2."""
        b = self.open(self.hub(rules("바르면 피부 재생됩니다", 1.2), llm=None))
        self.feed(b, range(12))
        self.finish(b)
        ((_, item),) = self.redis.items
        self.assertEqual(set(item), {"eventId", "eventType", "broadcastId", "timestamp", "payload"})
        self.assertEqual((item["eventType"], item["broadcastId"]), ("STT_JUDGMENT_RESULT", "b1"))
        got = json.loads(item["payload"])
        self.assertLessEqual(got.pop("judgedAt"), item["timestamp"])
        self.assertRegex(got.pop("ruleVersion"), "^[0-9a-f]{12}$")
        self.assertEqual(
            got,
            {
                "broadcastSessionId": "s1",
                "utteranceId": "utt-b1-0",
                "productId": None,
                "spokenAt": at(1.16),
                "stage": "RULE",
                "criterionIds": ["C02"],
                "violationTypes": ["MEDICAL_MISCONCEPTION"],
                "severity": "HIGH",
                "reviewRequired": False,
                "utteranceText": "바르면 피부 재생됩니다",
                "reason": "검토 후보: 신체 구조·기능 개선 표방 (걸린 말: 재생)",
                "lawRef": "화장품법 제13조 제1항 제1호",
                "alternative": "피부를 가꾸기 위해 바르는 화장품입니다",
            },
        )

    def test_several_criteria_are_one_event_with_the_highest_severity(self) -> None:
        b = self.open(self.hub(rules("최고 아토피 크림", 1.2), llm=None))
        self.feed(b, range(12))
        self.finish(b)
        (got,) = self.results()
        self.assertEqual((got["criterionIds"], got["severity"]), (["C01", "C07"], "HIGH"))
        self.assertEqual(
            got["violationTypes"], ["MEDICAL_MISCONCEPTION", "UNSUPPORTED_SUPERLATIVE"]
        )

    def test_nothing_is_sent_when_nothing_is_found(self) -> None:
        """W-1: 문제없음, 판정 못 함, 엔진 상태는 계약에 값이 없어 보내지 않는다."""
        for reply in (lambda: None, lambda: CallResult(ERROR)):
            self.answers.clear()
            self.llm.reply = reply
            b = self.open(self.hub(rules("촉촉해요.")))
            self.feed(b, range(20))
            self.finish(b)
            self.assertEqual(len(self.asked()), 5)
        self.assertEqual(self.redis.items, [])

    def test_spoken_at_does_not_depend_on_when_the_sound_arrives(self) -> None:
        """W-3."""
        got = []
        for delay in (0.0, 0.6):
            self.redis.items.clear()
            b = self.open(self.hub(rules("촉촉한 아토피 크림", 1.2), llm=None))
            self.feed(b, range(6))
            time.sleep(delay)
            self.feed(b, range(6, 12))
            time.sleep(delay)
            self.finish(b)
            got += [(e["spokenAt"], e["utteranceId"]) for e in self.results()]
        self.assertEqual(got, [(at(1.16), "utt-b1-0")] * 2)

    def test_event_id_is_the_same_when_made_again(self) -> None:
        """서버가 다시 켜져 같은 소리를 다시 판정해도 같다. 세션이나 단계가 다르면 다르다."""
        seen = []
        for name in ("1", "1", "2"):
            b = self.open(self.hub(rules("아토피", 0.4), llm=None), name)
            self.feed(b, range(8))
            self.finish(b)
            seen.append([i["eventId"] for _, i in self.redis.items])
            self.redis.items.clear()
        self.assertEqual(seen[0], seen[1])
        self.assertEqual(len(set(seen[0] + seen[2])), 4)
        self.assertEqual({uuid.UUID(i).version for i in seen[0]}, {5})
        self.assertNotEqual(events.event_id("a", "bc"), events.event_id("ab", "c"))

    def test_rule_goes_first_and_does_not_wait_for_the_llm(self) -> None:
        """E-6: LLM이 답하지 않아도 규칙 이벤트가 나간다."""
        gate = threading.Event()
        self.addCleanup(gate.set)
        self.llm.reply = lambda: gate.wait(20) and None
        with mock.patch.object(llm_stage, "LLM_S", 1.0):
            b = self.open(self.hub(rules("아토피 치료 크림이에요.", 2.0)))
            self.feed(b, range(25))
            wait(self.results, 0.9)
            self.assertEqual(self.asked(), [])
            wait(self.asked)
        self.assertIn("걸린 말: 치료, 아토피", self.results()[0]["reason"])
        self.assertEqual(self.asked()[0][1], Answer(None, "시간 초과"))

    def test_every_line_goes_to_the_llm_once(self) -> None:
        b = self.open(self.hub())
        self.feed(b, range(100))
        self.finish(b)
        got = [line.text for line, _ in self.asked()]
        self.assertEqual(sorted(got), sorted(self.llm.texts))
        self.assertEqual(" ".join(got), " ".join(f"모의{i + 1}" for i in range(25)))

    def test_llm_candidate(self) -> None:
        """규칙과 LLM이 같은 발언을 찾으면 단계가 다른 두 이벤트다."""
        self.llm.bad = "병원"
        b = self.open(self.hub(rules("병원 안 가요.")))
        self.feed(b, range(12))
        self.finish(b)
        (got,) = self.results(stage="LLM_RAG")
        self.assertEqual((got["criterionIds"], got["reason"]), (["C01"], "낫는다는 말"))
        self.assertEqual((got["at"], got["spokenAt"]), (0, at(1.16)))
        self.assertEqual(self.results(), [])

    def test_words_split_over_two_lines_are_found(self) -> None:
        b = self.open(self.hub(rules("주름 개선")))
        self.feed(b, range(8))
        self.finish(b)
        self.assertEqual([e["at"] for e in self.results()], [400])


class Review(Base):
    """LC-53: 운영자에게만 보낼 경고. 경고를 없애지는 않는다."""

    def review(self, text: str, snapshot: str | None = None) -> list[bool]:
        self.no_poll()
        self.redis.items.clear()
        words = text.split()
        b = self.open(self.hub(rules(text, 0.4 * len(words)), llm=None))
        if snapshot:
            b.see_product(snapshot.encode())
        self.feed(b, range(4 * len(words)))
        self.finish(b)
        return [e["reviewRequired"] for e in self.results()]

    def test_negation_or_quotation_in_the_same_line(self) -> None:
        for text in (
            "아토피 치료제는 아니에요",
            "아토피를 치료하지 않습니다",
            "최고 라는 글 봤어요",
        ):
            self.assertEqual(self.review(text), [True], text)
        self.assertEqual(self.review("부작용이 전혀 없어요"), [False])

    def test_negation_in_the_next_line_is_not_seen(self) -> None:
        """알려진 한계: 줄마다 바로 보내므로 다음 줄의 부정은 모른다."""
        b = self.open(self.hub(rules("아토피가 아니에요"), llm=None))
        self.feed(b, range(8))
        self.finish(b)
        self.assertEqual([e["reviewRequired"] for e in self.results()], [False])

    def test_negation_in_either_line_of_a_split_expression(self) -> None:
        self.no_poll()
        stt = MockService(final_s=0.8, words=["아니고", "주름", "개선", "크림"])
        b = self.open(self.hub(lambda _: stt, llm=None))
        b.see_product(product(1, 0, "VERIFIED_NON_FUNCTIONAL").encode())
        self.feed(b, range(16))
        self.finish(b)
        self.assertEqual([(e["at"], e["reviewRequired"]) for e in self.results()], [(800, True)])

    def test_functional_claims_need_a_product_known_not_to_be_functional(self) -> None:
        text = "미백 효과 좋아요"
        self.assertEqual(self.review(text), [True])
        for status, want in (
            ("VERIFIED_NON_FUNCTIONAL", False),
            ("UNKNOWN", True),
            ("새 값", True),
        ):
            self.assertEqual(self.review(text, product(1, 0, status)), [want], status)
            self.assertEqual(self.review("아토피 좋아요", product(1, 0, status)), [False])

    def test_broken_product_is_not_trusted_as_not_functional(self) -> None:
        self.no_poll()
        b = self.open(self.hub(rules("미백 효과", 0.8), llm=None))
        b.see_product(product(7, 0, "VERIFIED_NON_FUNCTIONAL").encode())
        with mock.patch.object(broadcast, "utc", return_value=at(0.8)):
            b.see_product(b"{")
        self.feed(b, range(16))
        self.finish(b)
        got = [(e["productId"], e["reviewRequired"]) for e in self.results()]
        self.assertEqual(got, [(7, False), (7, True)])


YES, NO = "VERIFIED_FUNCTIONAL", "VERIFIED_NON_FUNCTIONAL"
MEDICAL, SPEC = "MEDICAL_MISCONCEPTION", "SPEC_MISMATCH"
# (걸린 기준, 위반 유형, 운영자에게만)
ASK, WRONG = (["C03"], [MEDICAL], True), (["C03"], [SPEC], False)
DISEASE = (["C01"], [MEDICAL], False)


class Functional(Base):
    """LC-61: 기능성으로 확인된 상품."""

    def lines(self, text: str, *snapshots: str | bytes, final_s: float = 0.4) -> list[Any]:
        """snapshots를 차례로 본 방송의 결과: [(걸린 기준, 위반 유형, 운영자에게만)]."""
        self.no_poll()
        self.redis.items.clear()
        b = self.open(self.hub(rules(text, final_s), llm=None))
        with mock.patch.object(broadcast, "utc", return_value=at(0.8)):  # 깨진 값을 본 때
            for s in snapshots:
                b.see_product(s if isinstance(s, bytes) else s.encode())
        self.feed(b, range(4 * len(text.split())))
        self.finish(b)
        self.got = self.results()
        return [(e["criterionIds"], e["violationTypes"], e["reviewRequired"]) for e in self.got]

    def one(self, text: str, *snapshots: str | bytes) -> list[Any]:
        """text 전체가 한 줄이다."""
        return self.lines(text, *snapshots, final_s=0.4 * len(text.split()))

    def test_every_word_of_the_criterion_against_every_kind_of_product(self) -> None:
        """T-1. 걸린 말 네 개 × 상품 상태."""
        words = ["미백 효과", "주름 개선", "주름이 사라", "자외선 차단"]
        criteria = {c["id"]: c for c in hub.load("criteria.json")["criteria"]}
        self.assertEqual(criteria["C03"]["rule_words"], words)
        self.assertEqual(
            criteria["C03"]["rule_word_functions"],
            {"미백 효과": "WHITENING", "주름 개선": "WRINKLE", "자외선 차단": None},
        )
        self.assertEqual([i for i, c in criteria.items() if "rule_word_functions" in c], ["C03"])
        for codes, want in (
            (["WHITENING"], [None, WRONG, WRONG, ASK]),
            (["WRINKLE"], [WRONG, None, WRONG, ASK]),
            (["WRINKLE", "WHITENING"], [None, None, WRONG, ASK]),
        ):
            for word, result in zip(words, want, strict=True):
                got = self.one(f"{word} 크림", product(1, 0, YES, codes))
                self.assertEqual(got, [result] if result else [], (codes, word))
        for word in words:
            self.assertEqual(self.one(f"{word} 크림", product(1, 0, NO)), [WRONG], word)
            self.assertEqual(self.one(f"{word} 크림", product(1, 0, "UNKNOWN")), [ASK], word)
            self.assertEqual(self.one(f"{word} 크림"), [ASK], word)

    def test_values_that_do_not_fit_the_contract_are_not_trusted(self) -> None:
        """T-3: 상태와 범위가 어긋나거나 깨졌으면 확인 안 됨. 상품 번호는 그대로 쓴다."""
        for status, codes in (
            (YES, None),
            (YES, []),
            (YES, "WHITENING"),
            (YES, {"WHITENING": True}),
            (YES, ["WHITENING", 1]),
            (YES, [["WHITENING"]]),
            (NO, None),
            (NO, ["WHITENING"]),
            (NO, ""),
            ("UNKNOWN", ["WHITENING"]),
            ("verified_functional", ["WHITENING"]),
        ):
            got = self.one("미백 효과 크림", product(7, 0, status, codes))
            self.assertEqual((got, self.got[0]["productId"]), ([ASK], 7), (status, codes))
        old = json.loads(product(7, 0, YES))  # 범위 필드가 없다
        del old["functionalCertifications"]
        self.assertEqual(self.one("미백 효과 크림", json.dumps(old)), [ASK])

    def test_code_the_engine_does_not_know(self) -> None:
        """확인된 말은 통과시키지만, 나머지는 범위 밖이라고 단정하지 않는다."""
        for text, want in (("미백 효과", []), ("주름 개선", [ASK]), ("주름이 사라져요", [ASK])):
            got = self.one(text, product(1, 0, YES, ["WHITENING", "새 코드"]))
            self.assertEqual(got, want, text)

    def test_only_the_verified_words_are_dropped(self) -> None:
        """T-2와 한 발언의 여러 말. 통과한 말이 다른 말을 데려가지 않는다."""
        both = (["C01", "C03"], [MEDICAL, SPEC], False)
        for text, want, words in (
            ("주름 개선에 좋고 아토피도 치료해요", DISEASE, "치료, 아토피"),
            ("주름 개선에 미백 효과", WRONG, "미백 효과"),
            ("주름 개선하고 주름이 사라져요", WRONG, "주름이 사라"),
            ("주름 개선에 자외선 차단", ASK, "자외선 차단"),
            ("미백 효과에 자외선 차단", WRONG, "미백 효과, 자외선 차단"),
            ("주름 개선, 미백 효과, 아토피", both, "아토피, 미백 효과"),
        ):
            got = self.one(text, product(1, 0, YES, ["WRINKLE"]))
            self.assertEqual(got, [want], text)
            self.assertTrue(self.got[0]["reason"].endswith(f"(걸린 말: {words})"), text)

    def test_negated_or_quoted_words_still_go_to_the_operator(self) -> None:
        wrong = (["C03"], [SPEC], True)
        for text, want in (
            ("주름 개선이라는 말은", ASK),
            ("미백 효과라는 말은", wrong),
            ("주름이 사라진다는 말은", wrong),
            ("주름 개선은 돼도 미백 효과는 아니에요", wrong),
        ):
            self.assertEqual(self.one(text, product(1, 0, YES, ["WRINKLE"])), [want], text)
        self.assertEqual(self.one("미백 효과라는 말은", product(1, 0, NO)), [wrong])

    def test_words_split_over_two_lines(self) -> None:
        """줄 하나가 단어 하나다."""
        for text, want in (
            ("주름 개선", []),
            ("주름이 사라져요", [WRONG]),
            ("미백 효과", [WRONG]),
            ("자외선 차단", [ASK]),
            ("주름 개선주름이 사라져요", [WRONG]),
            ("미백 효과주름개선", [WRONG]),
            ("주름 개선아토피", [DISEASE]),
            ("아니고주름 개선", [ASK]),
        ):
            self.assertEqual(self.lines(text, product(1, 0, YES, ["WRINKLE"])), want, text)

    def test_product_at_the_time_of_the_words(self) -> None:
        """T-3: 상품이 바뀌거나 정보가 고쳐지면 발언한 때의 것으로 본다. 두 단어가 한 줄이다."""
        text = "주름 개선 주름 개선"
        yes, no = product(1, 0, YES, ["WRINKLE"]), product(2, 0.8, NO)
        self.assertEqual(self.lines(text, yes, no, final_s=0.8), [WRONG])
        self.assertEqual((self.got[0]["at"], self.got[0]["productId"]), (800, 2))
        back = product(1, 0, NO), product(2, 0.8, YES, ["WRINKLE"])
        self.assertEqual(self.lines(text, *back, final_s=0.8), [WRONG])
        self.assertEqual((self.got[0]["at"], self.got[0]["productId"]), (0, 1))
        for later, want in (
            (product(1, 0.8, YES, ["WHITENING"]), [WRONG]),  # 범위만 고쳤다
            (product(1, 0.8, YES, "WRINKLE"), [ASK]),
        ):
            self.assertEqual(self.lines(text, yes, later, final_s=0.8), want)
        self.assertEqual(self.lines(text, yes, b"{", final_s=0.8), [ASK])

    def test_product_changes_in_the_middle_of_the_words(self) -> None:
        """어느 상품의 말인지 알 수 없으면 통과시키지도, 어긋난다고 하지도 않는다."""
        yes, no = product(1, 0, YES, ["WRINKLE"]), product(2, 0.4, NO)
        for final_s in (0.4, 0.8):  # 두 줄에 걸친 말, 한 줄 안의 말
            self.assertEqual(self.lines("주름 개선", yes, no, final_s=final_s), [ASK], final_s)
            back = product(1, 0, NO), product(2, 0.4, YES, ["WRINKLE"])
            self.assertEqual(self.lines("주름 개선", *back, final_s=final_s), [ASK], final_s)
            same = product(2, 0.4, YES, ["WRINKLE"])  # 다른 상품이지만 확인된 것이 같다
            self.assertEqual(self.lines("주름 개선", yes, same, final_s=final_s), [], final_s)

    def test_llm_answers_are_handled_as_before(self) -> None:
        """LLM이 C03이라고 하면 어느 기능인지 알 수 없다."""
        self.no_poll()
        for snapshot, review in (
            (product(1, 0, YES, ["WRINKLE"]), True),
            (product(1, 0, NO), False),
        ):
            self.redis.items.clear()
            answer = {
                "utterance_id": "0",
                "violation_candidate": True,
                "criterion_ids": ["C03"],
                "explanation": "기능성",
            }
            self.llm.reply = lambda a=answer: CallResult(OK, json.dumps(a))
            b = self.open(self.hub(rules("주름 개선.", 0.8)))
            b.see_product(snapshot.encode())
            self.feed(b, range(8))
            self.finish(b)
            (got,) = self.results(stage="LLM_RAG")
            self.assertEqual((got["violationTypes"], got["reviewRequired"]), ([MEDICAL], review))


class Values(Base):
    """LC-62: 등록한 가격·용량과 다르게 말하면 운영자에게만 알린다."""

    def said(self, text: str, *snapshots: str | bytes, final_s: float = 0.4) -> list[Event]:
        """snapshots를 차례로 본 방송에서 나간 비교 결과. final_s마다 한 줄이 완성된다."""
        self.no_poll()
        self.redis.items.clear()
        b = self.open(self.hub(rules(text, final_s), llm=None))
        with mock.patch.object(broadcast, "utc", return_value=at(9)):  # 깨진 값을 본 때
            for s in snapshots:
                b.see_product(s if isinstance(s, bytes) else s.encode())
        self.feed(b, range(4 * len(text.split())))
        self.finish(b)
        got = self.results()
        self.rest = [e for e in got if e["criterionIds"][0] not in ("P01", "P02")]
        return [e for e in got if e not in self.rest]

    def sold(self, sec: float = 0, number: int = 1, **values: object) -> str:
        given = {"productName": "시험 앰플 50ml", "price": 29900} | values
        return json.dumps(json.loads(product(number, sec, NO)) | given)

    def test_event_for_the_operator(self) -> None:
        """G-2."""
        for final_s in (0.4, 1.2):  # 한 단어가 한 줄, 문장이 한 줄
            (got,) = self.said("이만 구천 원이에요.", self.sold(number=7), final_s=final_s)
            self.assertEqual(
                {k: v for k, v in got.items() if k not in ("judgedAt", "at", "utteranceId")},
                {
                    "broadcastSessionId": "s1",
                    "productId": 7,
                    "spokenAt": at(1.16),
                    "stage": "RULE",
                    "ruleVersion": broadcast.CHECK_VERSION,
                    "criterionIds": ["P01"],
                    "violationTypes": [SPEC],
                    "severity": "HIGH",
                    "reviewRequired": True,
                    "utteranceText": "이만 구천 원이에요.",
                    "reason": "등록한 가격은 29,900원인데 29,000원이라고 말했습니다.",
                    "lawRef": "",
                    "alternative": "가격은 상품 정보에 적힌 금액을 확인해 주세요",
                },
            )
        (got,) = self.said("30ml에 만 원이에요.", self.sold(), final_s=1.2)
        self.assertEqual((got["criterionIds"], got["violationTypes"]), (["P01", "P02"], [SPEC]))
        self.assertIn("50ml인데 30ml라고", got["reason"])

    def test_words_that_change_the_meaning_are_in_the_next_line(self) -> None:
        """한 단어가 한 줄이다."""
        for text, count in (
            ("만 원 할인해 드려요.", 0),
            ("원래 4만 원이에요.", 0),
            ("두 개에 5만 원이에요.", 0),
            ("3만 원도 안 해요.", 0),
            ("2만 9천 9백 원이에요.", 0),
            ("2만 9천 원이에요.", 1),
            ("정가 4만 원인데 오늘은 2만 원이에요.", 1),
            ("오늘은 2만 원이에요", 1),  # 마침표 없이 방송이 끝났다
        ):
            self.assertEqual(len(self.said(text, self.sold())), count, text)

    def test_every_value_is_told_wherever_the_lines_are_cut(self) -> None:
        """값마다 이벤트에 한 번 들어 있고, 다른 이벤트는 eventId가 다르다."""
        for text, final_s, want in (
            ("오늘은 2만 원에 30ml예요.", 1.6, [["P01", "P02"]]),  # 한 줄
            ("오늘은 2만 원에 30ml예요.", 0.8, [["P01", "P02"]]),  # "오늘은 2만" / "원에 30ml예요."
            ("오늘은 30 밀리에 2만원이에요.", 0.8, [["P01", "P02"]]),  # 가격이 뒤에 온다
            ("2만 8천 원에30ml예요.", 0.4, [["P01", "P02"]]),  # 세 줄에 걸친 가격
            ("30ml를 2만 8천 원에 드려요.", 0.8, [["P02"], ["P01"]]),  # 앞줄에서 끝난 용량
        ):
            got = self.said(text, self.sold(), final_s=final_s)
            self.assertEqual([e["criterionIds"] for e in got], want, text)
            self.assertEqual(sum(e["reason"].count("등록한") for e in got), 2, text)
            self.assertIn("2만", got[-1]["utteranceText"], text)
            self.assertEqual(len({i["eventId"] for _, i in self.redis.items}), len(want), text)

    def test_words_before_a_sentence_that_was_cut(self) -> None:
        """너무 길어 나뉜 문장도 앞말을 함께 본다."""
        with mock.patch.object(broadcast, "SENTENCE_S", 0.5):
            for text, count in (("원래 이게 4만 원이에요.", 0), ("오늘 이게 4만 원이에요.", 1)):
                self.assertEqual(len(self.said(text, self.sold(), final_s=0.8)), count, text)

    def test_long_silence_closes_the_sentence(self) -> None:
        """마침표가 없어도 말이 멈추면 방송 중에 나간다."""
        self.no_poll()
        b = self.open(self.hub(rules("2만 원이에요"), llm=None))
        b.see_product(self.sold().encode())
        self.feed(b, range(8))
        self.assertEqual(self.results(), [])
        b.heard -= broadcast.QUIET_S
        wait(self.results)
        self.finish(b)
        self.assertEqual(len(self.results()), 1)

    def test_value_at_the_time_of_the_words(self) -> None:
        """G-3: 가격이나 상품이 바뀌면 발언한 때의 값과 비교한다."""
        text = "가격은 19,900원이에요. 가격은 19,900원이에요."
        old, new = self.sold(), self.sold(0.8, price=19900)
        self.assertEqual([e["at"] for e in self.said(text, old, new, final_s=0.8)], [0])
        old, new = self.sold(price=19900), self.sold(0.8, 2)
        got = self.said(text, old, new, final_s=0.8)
        self.assertEqual([(e["at"], e["productId"]) for e in got], [(800, 2)])
        # 말하는 동안 바뀌었다
        self.assertEqual(self.said("가격은 만 원이에요.", old, self.sold(0.6), final_s=1.2), [])

    def test_unknown_values_are_not_compared_and_other_rules_still_run(self) -> None:
        """G-3."""
        text = "아토피에 좋은 만 원 30ml예요."
        for snapshots, want in (
            ([self.sold()], [["P01", "P02"]]),
            ([], []),
            ([b"{"], []),
            ([self.sold(), b"{"], [["P01", "P02"]]),  # 깨지기 전에 한 말이다
            ([self.sold(price="29900")], [["P02"]]),
            ([self.sold(productName=None)], [["P01"]]),
            ([self.sold(price=None, productName=3)], []),
        ):
            got = self.said(text, *snapshots, final_s=2)
            self.assertEqual([e["criterionIds"] for e in got], want, snapshots)
            self.assertEqual([e["criterionIds"] for e in self.rest], [["C01"]], snapshots)

    def test_the_other_warning_of_the_same_words_does_not_change(self) -> None:
        """G-4: 이벤트가 따로 나가고, 앞의 경고는 상품 값이 맞을 때와 같다."""
        for text, review in (
            ("아토피에 좋은 만 원이에요.", False),
            ("아토피는 아니고 만 원이에요.", True),
            ("미백 효과 앰플 만 원이에요.", False),
        ):
            changed = []
            for value in (10000, 29900):
                got = self.said(text, self.sold(price=value), final_s=2)
                changed.append([e | {"judgedAt": ""} for e in self.rest])
                self.assertEqual(len(got), int(value == 29900), text)
            self.assertEqual(changed[0], changed[1], text)
            self.assertEqual([e["reviewRequired"] for e in changed[0]], [review], text)
            self.assertEqual(len({i["eventId"] for _, i in self.redis.items}), 2, text)

    def test_failure_does_not_stop_the_other_rules(self) -> None:
        with mock.patch.object(broadcast, "mismatches", side_effect=RuntimeError("비밀")):
            self.assertEqual(self.said("아토피에 만 원이에요.", self.sold(), final_s=1.2), [])
        self.assertEqual(len(self.rest), 1)


class OneSentence(Base):
    """LC-43: 여러 줄로 나뉜 문장은 LLM에 한 번만 간다. 단어 하나가 한 줄이다."""

    def units(self, session: str = "s1") -> list[list[int]]:
        """묶음마다 [첫 줄 번호, 끝 시각(ms)]."""
        return [[x.id, round(x.end * 1000)] for x, _ in self.asked(session)]

    def test_warnings_go_out_before_the_sentence_closes(self) -> None:
        """T6-4, T6-5."""
        b = self.open(self.hub(rules("아토피에 좋고 최고예요.")))
        self.feed(b, range(8))
        wait(self.results)
        self.assertEqual((self.llm.texts, self.asked()), ([], []))
        self.feed(b, range(8, 12))
        wait(self.asked)
        self.assertEqual(self.llm.texts, ["아토피에 좋고 최고예요."])
        self.assertEqual([e["at"] for e in self.results()], [0, 800])
        self.assertEqual(self.units(), [[0, 1160]])
        self.finish(b)

    def before(self) -> dict[str, str]:
        """물은 문장 → 함께 보낸 앞말."""
        found = [re.search("앞말: (.*)\n발언 ID: ", p) for p in self.llm.prompts]
        return dict(zip(self.llm.texts, [m[1] if m else "" for m in found], strict=True))

    def test_earlier_words_go_with_the_sentence_but_not_into_the_event_or_log(self) -> None:
        """V-8."""
        self.llm.bad = "그거"
        logging.disable(logging.NOTSET)
        with self.assertLogs("app", "DEBUG") as logs:
            b = self.open(self.hub(rules("비밀 이야기. 그거 없어져요.")))
            self.feed(b, range(16))
            self.finish(b)
        self.assertEqual(self.before(), {"비밀 이야기.": "", "그거 없어져요.": "비밀 이야기."})
        ((_, item),) = self.redis.items
        self.assertEqual(json.loads(item["payload"])["utteranceText"], "그거 없어져요.")
        self.assertNotIn("비밀", item["payload"] + "".join(logs.output))

    def test_words_about_another_product_are_not_sent(self) -> None:
        """V-8: 앞 상품으로 돌아와도 그 사이에 다른 상품이 있었으면 보내지 않는다."""
        self.no_poll()
        b = self.open(self.hub(rules("가. 나. 다. 라. 마. 바.")))
        for number, sec in ((1, 0.0), (2, 0.8), (1, 1.6)):
            b.see_product(product(number, sec).encode())
        self.feed(b, range(24))
        self.finish(b)
        want = {"가.": "", "나.": "가.", "다.": "", "라.": "다.", "마.": "", "바.": "마."}
        self.assertEqual(self.before(), want)

    def test_five_seconds_start_when_the_sentence_closes(self) -> None:
        """묶는 데 LLM의 기한보다 오래 걸려도 답을 받는다."""
        self.llm.reply = lambda: time.sleep(0.2)
        with mock.patch.object(llm_stage, "LLM_S", 0.6):
            b = self.open(self.hub(rules("이 크림은 좋아요.")))
            self.feed(b, range(8))
            time.sleep(0.8)
            self.feed(b, range(8, 12))
            wait(self.asked)
        self.assertEqual(self.asked()[0][1].criteria, [])

    def test_missing_sound_closes_at_once(self) -> None:
        """T6-6: 0.3초만 빠져도 앞뒤를 잇지 않는다. 쉼(1초)보다 짧다."""
        b = self.open(self.hub(rules("가")))
        self.feed(b, range(8))
        wait(lambda: len(b.later.units.open) == 2)
        self.feed(b, [11])
        wait(self.asked, 1.0)
        self.feed(b, range(12, 20))
        self.finish(b)
        self.assertEqual(self.units(), [[0, 760], [1100, 1860]])

    def test_new_product_closes_at_once(self) -> None:
        """T6-6: 다음 줄이 오기 전이라도 닫는다."""
        self.no_poll()
        b = self.open(self.hub(rules("가")))
        b.see_product(product(1, 0).encode())
        self.feed(b, range(8))
        wait(lambda: len(b.later.units.open) == 2)
        b.see_product(product(2, 0.8).encode())
        wait(self.asked, 1.0)  # 음성이 멈춰서(QUIET_S) 닫힌 것이 아니다
        self.feed(b, range(8, 16))
        self.finish(b)
        self.assertEqual(self.units(), [[0, 760], [800, 1560]])
        self.assertEqual([x.product.id for x, _ in self.asked()], [1, 2])

    def test_lines_that_came_together_are_split_by_product(self) -> None:
        self.no_poll()
        b = self.open(self.hub())
        for number, sec in ((1, 0), (2, 0.4)):
            b.see_product(product(number, sec).encode())
        b.stream.lines.out += [(0, 0.3, "가"), (0.4, 0.7, "나")]
        self.feed(b, [0])
        self.finish(b)
        self.assertEqual([(x.product.id, x.id) for x, _ in self.asked()], [(1, 0), (2, 400)])

    def test_lines_waiting_are_sent_even_if_the_end_fails(self) -> None:
        b = self.open(self.hub(rules("가")))
        self.feed(b, range(8))
        wait(lambda: len(b.later.units.open) == 2)
        with mock.patch.object(b.stream, "finish", side_effect=RuntimeError):
            self.finish(b)
        self.assertEqual(self.units(), [[0, 760]])

    def test_no_line_is_lost_or_sent_twice(self) -> None:
        """T6-6: 소리 빠짐, 끊김, 상품 변경, 문장 끝, 재시작을 섞는다. 모든 줄이 규칙에 걸린다.

        겹친 eventId는 tearDown이 본다. 빠진 구간은 서로 겹치지 않고, 그 안에서 시작한 줄은 없다.
        """
        self.no_poll()
        for seed in range(12):
            pick = random.Random(seed)
            self.redis.items.clear()
            self.answers.clear()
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
                        b.see_product(product(pick.choice([1, 2]), seq / 10).encode())
                    n = pick.randint(1, 12)
                    self.feed(b, range(seq, seq + n))
                    seq += n
                    time.sleep(pick.choice([0, 0.01]))
                wait(b.inbox.empty)
                if before is None:
                    h.close()
                    wait(lambda b=b: not b.thread.is_alive())
                    before = seq * 100
                else:
                    self.finish(b)
            warned = sorted(self.results(), key=lambda e: e["at"])
            self.assertGreater(len(warned), 5, seed)
            units = [x for x, _ in self.asked()]
            text = " ".join(x.text for x in units)
            self.assertEqual(text, " ".join(e["utteranceText"] for e in warned), seed)
            gaps = sorted(self.gaps())
            for (_, end, _), (start, _, _) in zip(gaps, gaps[1:], strict=False):
                self.assertLessEqual(end, start, seed)
            for unit, after in zip(units, [*units[1:], None], strict=True):
                last = after.id if after else 10**9
                mine = [e for e in warned if unit.id <= e["at"] < last]
                self.assertEqual({e["productId"] for e in mine}, {unit.product.id}, seed)
                self.assertEqual(len({e["at"] < before for e in mine}), 1, seed)
                for start, end, _ in gaps:
                    self.assertEqual(len({at(e["at"] / 1000) >= end for e in mine}), 1, seed)
                    inside = [e for e in mine if start <= at(e["at"] / 1000) < end]
                    self.assertEqual(inside, [], (seed, start, end))


class Sound(Base):
    """E-7: 모의 자막의 단어는 연결을 연 때부터 0.4초마다 하나씩 나온다."""

    def words(self) -> Callable[[str], MockService]:
        return lambda _: MockService(final_s=2.0, words=["아토피"])

    def assert_starts(self, ms: list[int]) -> None:
        self.assertEqual(sorted(e["at"] for e in self.results()), ms)

    def test_missing_sound_does_not_shift_the_time(self) -> None:
        b = self.open(self.hub(self.words()))
        self.feed(b, [*range(20), *range(50, 70)])
        self.finish(b)
        self.assert_starts([0, 5000])
        self.assertEqual(self.gaps(), [(at(2), at(5), AUDIO_LOST)])

    def test_repeated_sound_is_dropped(self) -> None:
        b = self.open(self.hub(self.words()))
        self.feed(b, [*range(20), *range(10), *range(15, 40)])
        self.finish(b)
        self.assert_starts([0, 2000])
        self.assertAlmostEqual(b.stream.sent_s, 4.0)
        self.assertEqual(self.gaps(), [])

    def test_reconnecting_with_the_same_session_continues(self) -> None:
        h = self.hub(self.words())
        b = self.open(h)
        self.feed(b, range(20))
        self.assertIs(self.open(h), b)
        self.feed(b, range(30, 50))
        self.finish(b)
        self.assert_starts([0, 3000])

    def test_another_broadcast_cannot_take_the_session(self) -> None:
        h = self.hub()
        self.open(h)
        with self.assertRaises(hub.Refused):
            self.open(h, first=FIRST + dt.timedelta(seconds=1))

    def test_ending_or_closing_does_not_take_new_sound(self) -> None:
        """마무리하는 방송에 이으면 소리가 사라지므로 거절하고, 끝나면 새로 연다."""
        gate = threading.Event()
        self.addCleanup(gate.set)
        h = self.hub()
        b = self.open(h)
        with mock.patch.object(b.stream, "finish", lambda wait: gate.wait(10)):
            b.end()
            wait(lambda: b.ended)
            with self.assertRaises(hub.Refused):
                self.open(h)
            gate.set()
            b.thread.join(10)
        self.assertIsNot(self.open(h), b)
        h.close()
        with self.assertRaises(hub.Refused):
            self.open(h, "9")

    def test_no_sound_enters_after_the_end_was_asked(self) -> None:
        """R1-1: end가 아직 처리되지 않았어도 같은 세션으로 잇지 못한다."""
        gate = threading.Event()
        self.addCleanup(gate.set)
        h = self.hub(rules("아토피"), llm=None)
        b = self.open(h)
        with mock.patch.object(b, "_lines", side_effect=lambda: gate.wait(10)):
            self.feed(b, range(8))
            b.end()
            with self.assertRaises(hub.Refused):
                self.open(h)
            self.assertFalse(b.feed(8, PCM))
            self.assertTrue(b.inbox.qsize())  # 앞에 온 소리와 end는 아직 처리되지 않았다
            gate.set()
        b.thread.join(10)
        self.assertEqual(len(self.results()), 2)  # 앞에 온 소리는 모두 검사했다
        self.assertEqual(self.gaps(), [])

    def test_sound_just_before_the_silence_limit_is_kept(self) -> None:
        """R1-1: 5분이 됐다고 보는 순간에 온 소리도 검사한다."""
        with mock.patch.object(broadcast, "KEEP_S", 0.3):
            b = self.open(self.hub(rules("아토피"), llm=None))
            get = b.inbox.get

            def late(timeout: float) -> object:
                try:
                    return get(timeout=timeout)
                except queue.Empty:
                    if b.next is None and time.monotonic() - b.heard > 0.3:
                        self.assertTrue(all(b.feed(seq, PCM) for seq in range(4)))
                    raise

            with mock.patch.object(b, "inbox", mock.Mock(wraps=b.inbox, get=late)):
                wait(self.results)
        self.finish(b)

    def test_quiet_sound_closes_transcribe_and_is_told_once_when_it_returns(self) -> None:
        """W-8."""
        conns = []

        class Kept(MockService):
            def connect(self, *a: object) -> object:
                conns.append(super().connect(*a))
                return conns[-1]

        with mock.patch.object(broadcast, "QUIET_S", 0.3):
            b = self.open(self.hub(lambda _: Kept(final_s=2.0, words=["아토피"])))
            self.feed(b, range(13))
            wait(lambda: b.mode() == "NOT_ANALYZING")
            wait(lambda: not conns[0].alive)
            wait(self.results)  # 확정되지 않았던 말도 나온다
            self.assertEqual(self.gaps(), [])  # 아직 끝나지 않았다
            self.feed(b, range(43, 63))
            wait(self.gaps)
            self.assertEqual(b.mode(), "RULE_LLM")
            self.finish(b)
        self.assertEqual(self.gaps(), [(at(1.3), at(4.3), AUDIO_LOST)])
        self.assertEqual([c.alive for c in conns], [False, False])

    def test_sound_that_never_returns_is_closed_at_the_end(self) -> None:
        """W-8: 다시 오지 않으면 끝난 시각으로 닫는다."""
        with (
            mock.patch.object(broadcast, "QUIET_S", 0.2),
            mock.patch.object(broadcast, "KEEP_S", 1.0),
        ):
            h = self.hub()
            b = self.open(h)
            self.feed(b, range(10))
            wait(lambda: not h.broadcasts)
        wait(self.gaps)
        ((start, end, why),) = self.gaps()
        self.assertEqual((start, why), (at(1), AUDIO_LOST))
        self.assertGreater(end, at(1.9))
        self.assertLess(end, at(4))

    def test_normal_end_has_no_gap(self) -> None:
        b = self.open(self.hub())
        self.feed(b, range(20))
        self.finish(b)
        self.assertEqual(self.gaps(), [])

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
        ruled = sorted(e["at"] for e in self.results())
        self.assertEqual((ruled[0], ruled[7:9]), (0, [2800, 3400]))
        units = [x for x, _ in self.asked()]
        self.assertEqual(sum(len(x.text.split()) for x in units), len(ruled))
        for x in units:
            self.assertEqual(x.end < 3.4, x.id < 3400)


class Returning(Base):
    """R2-1: 침묵, 다시 잇기, end, 서버 종료가 이어져도 빠진 시간은 빈틈없이 한 번씩 알린다."""

    def setUp(self) -> None:
        super().setUp()
        for name, sec in (("QUIET_S", 0.1), ("KEEP_S", 0.4)):
            patch = mock.patch.object(broadcast, name, sec)
            patch.start()
            self.addCleanup(patch.stop)

    def silence(self, h: Hub, name: str = "1") -> None:
        """이은 방송이 소리 없이 침묵으로 끝난다."""
        self.open(h, name).thread.join(10)
        self.assertNotIn(f"s{name}", h.broadcasts)

    def joined(self, session: str = "s1") -> list[str]:
        """맞닿은 구간을 하나로 이은 [시작, 끝]. 빈틈이나 겹침이 있으면 실패한다."""
        gaps = sorted(self.gaps(session))
        self.assertEqual({why for _, _, why in gaps}, {AUDIO_LOST})
        for (_, end, _), (start, _, _) in zip(gaps, gaps[1:], strict=False):
            self.assertEqual(end, start)
        return [gaps[0][0], gaps[-1][1]]

    def test_speech_after_connections_without_sound(self) -> None:
        for name, empty in (("1", 1), ("2", 2)):
            h = self.hub(rules("아토피"), llm=None)
            self.feed(self.open(h, name), range(8))
            wait(lambda h=h: not h.broadcasts)
            for _ in range(empty):
                self.silence(h, name)
            b = self.open(h, name)
            self.feed(b, range(50, 58))
            self.finish(b)
            self.assertEqual(self.joined(f"s{name}"), [at(0.8), at(5)])
            starts = sorted(e["at"] for e in self.results(f"s{name}"))
            self.assertEqual(starts, [0, 400, 5000, 5400])

    def test_end_or_server_stop_without_sound_closes_the_gap(self) -> None:
        for name, empty, stop in (("1", 0, False), ("2", 2, False), ("3", 0, True), ("4", 1, True)):
            h = self.hub(rules("아토피"), llm=None)
            began = time.monotonic()
            self.feed(self.open(h, name), range(8))
            wait(lambda h=h: not h.broadcasts)
            time.sleep(0.3)  # 이어지지 않은 동안도 빠진 시간이다
            for _ in range(empty):
                self.silence(h, name)
            b = self.open(h, name)
            time.sleep(0.05)
            took = time.monotonic() - began
            h.close() if stop else self.finish(b)
            start, end = self.joined(f"s{name}")
            self.assertEqual(start, at(0.8))
            self.assertGreaterEqual(end, at(0.8 + took - 0.1))
            self.assertLess(end, at(0.8 + took + 0.5))

    def test_connection_that_never_speaks_again_is_told_when_it_ends(self) -> None:
        """그 뒤 아무도 다시 잇지 않아도 이어 둔 동안은 알린다."""
        h = self.hub(rules("아토피"), llm=None)
        self.feed(self.open(h), range(8))
        wait(lambda: not h.broadcasts and self.gaps())
        before = self.joined()[1]
        self.silence(h)
        wait(lambda: len(self.gaps()) == 2)
        self.assertGreater(self.joined()[1], before)

    def test_return_after_the_end(self) -> None:
        """end 뒤의 시간은 방송이 아니다. 소리가 다시 오면 그때 알린다."""
        h = self.hub(rules("아토피"), llm=None)
        b = self.open(h)
        self.feed(b, range(8))
        self.finish(b)
        self.finish(self.open(h))
        self.silence(h)
        self.assertEqual(self.gaps(), [])
        b = self.open(h)
        self.feed(b, range(50, 58))
        self.finish(b)
        self.assertEqual(self.gaps(), [(at(0.8), at(5), AUDIO_LOST)])

    def test_sound_from_before_the_told_end_is_not_told_again(self) -> None:
        """시계가 조금 어긋나 앞 구간의 끝보다 이른 소리가 와도 구간은 겹치지 않는다."""
        h = self.hub(rules("아토피"), llm=None)
        self.feed(self.open(h), range(8))
        wait(lambda: not h.broadcasts and self.gaps())
        b = self.open(h)
        self.feed(b, [9, 50])
        self.finish(b)
        self.assertEqual(self.joined(), [at(0.8), at(5)])

    def test_any_order_leaves_no_hole_and_no_overlap(self) -> None:
        # 쉼은 가장 길게 두 번(0.4초) 이어진다. 침묵 한도에 못 미쳐야 쉬는 중에 방송이 끝나지 않는다
        patch = mock.patch.object(broadcast, "KEEP_S", 1.0)
        patch.start()
        self.addCleanup(patch.stop)
        h = self.hub(rules("아토피"), llm=None)

        def go(seed: int) -> tuple[str, list[str], list[tuple[float, float]]]:
            """말하기, 침묵, end를 섞고 말하기나 서버 종료로 끝낸다."""
            rng, name = random.Random(seed), str(seed)
            did, heard, seq, b = [], [], 0, None
            for step in ["말", *rng.choices(["말", "침묵", "쉼", "end"], k=7), "말"]:
                did.append(step)
                b = b or self.open(h, name)
                if step == "말":
                    n = rng.randint(1, 8)
                    took = [b.feed(i, PCM) for i in range(seq, seq + n)]
                    self.assertTrue(all(took), f"방송이 먼저 끝나 소리를 거절했다: {name} {did}")
                    heard.append((seq / 10, (seq + n) / 10))
                    seq += n + 100  # 실제로 흐른 시간보다 넉넉히 건너뛴다
                    wait(lambda b=b, at=heard[-1][1]: b.next == round(at * 10))
                elif step == "쉼":
                    time.sleep(0.2)
                else:
                    if step == "end":
                        b.end()
                    b.thread.join(10)
                    b = None
            return name, did, heard

        with concurrent.futures.ThreadPoolExecutor(24) as pool:
            done = list(pool.map(go, range(24)))
        h.close()
        for name, did, heard in done:
            told = [(at(a), at(b)) for a, b in heard]
            told += [(a, b) for a, b, _ in self.gaps(f"s{name}")]
            told.sort()
            for (_, end), (start, _) in zip(told, told[1:], strict=False):
                self.assertEqual(end, start, (did, told))


class Classifiers(Base):
    """E-8. 실제 분류기는 없다. 서버 코드를 고치지 않고 Hub에 끼운다."""

    def run_with(self, score: object) -> None:
        stt = rules("촉촉해요. 아토피.")
        b = self.open(self.hub(stt, classifier=Word(score), threshold=0.5))
        self.feed(b, range(8))
        self.finish(b)

    def test_low_score_skips_the_llm_unless_a_rule_matched(self) -> None:
        self.run_with(0.2)
        self.assertEqual(self.llm.texts, ["아토피."])
        self.assertEqual([a.criteria for _, a in self.asked()], [[], []])

    def test_score_at_the_threshold_goes_to_the_llm(self) -> None:
        self.run_with(0.5)
        self.assertEqual(len(self.llm.texts), 2)

    def test_broken_classifier_falls_back_to_the_llm(self) -> None:
        for score in (RuntimeError("비밀 자막"), float("nan"), 1.5, "높음"):
            self.redis.items.clear()
            self.llm.texts.clear()
            logging.disable(logging.NOTSET)
            with self.assertLogs("app.llm_stage", "WARNING") as logs:
                self.run_with(score)
            self.assertIn("분류기 실패", logs.output[0])
            self.assertNotIn("비밀", "".join(logs.output))
            self.assertEqual(len(self.llm.texts), 2, score)


class Many(Base):
    KEY = "broadcast:b{}:product-context"

    def test_three_broadcasts_do_not_mix(self) -> None:
        """E-9: 한 방송이 멈춰도 나머지는 계속한다."""
        h = self.hub(lambda i: MockService(final_s=0.4, words=[f"{i}-아토피."]))
        for n in "123":
            self.redis.keys[self.KEY.format(n)] = product(int(n), 0)
        made = [self.open(h, n) for n in "123"]
        wait(lambda: all(b.products for b in made))
        with mock.patch.object(made[1].stream, "pump", side_effect=RuntimeError):
            for seq in range(60):
                for b in made:
                    b.feed(seq, PCM)
            for b in (made[0], made[2]):
                self.finish(b)
        for n in "13":
            got = self.results(f"s{n}")
            self.assertEqual(len(got), 15)
            self.assertEqual(
                {(e["utteranceId"][:7], e["utteranceText"], e["productId"]) for e in got},
                {(f"utt-b{n}-", f"b{n}-아토피.", int(n))},
            )
        sent = {
            (i["broadcastId"], json.loads(i["payload"])["broadcastSessionId"])
            for _, i in self.redis.items
        }
        self.assertLessEqual(sent, {("b1", "s1"), ("b2", "s2"), ("b3", "s3")})

    def test_product_at_the_time_of_speech(self) -> None:
        b = self.open(self.hub(lambda _: MockService(final_s=2.0, words=["아토피"])))
        for number, sec in ((1, 1.0), (2, 4.0)):
            self.redis.keys[self.KEY.format(1)] = product(number, sec)
            wait(lambda n=number: b.products and b.products[-1][1].id == n)
        self.feed(b, range(60))
        self.finish(b)
        got = {e["at"]: e["productId"] for e in self.results()}
        self.assertEqual(got, {0: None, 2000: 1, 4000: 2})

    def test_product_whose_time_is_older_still_replaces_the_last_one(self) -> None:
        """updatedAt이 상품을 바꾼 때가 아니라 상품 정보를 고친 때여도 앞의 상품에 머물지 않는다."""
        self.no_poll()
        b = self.open(self.hub())
        b.see_product(product(1, 5).encode())
        b.see_product(product(2, 1).encode())
        b.see_product(None)
        self.assertEqual([p.id for _, p in b.products], [1, 2, None])
        self.assertEqual([b._product(s).id for s in (4, 5)], [None, None])
        times = [t for t, _ in b.products]
        self.assertEqual(times, sorted(times))

    def test_one_broken_product_does_not_stop_the_others(self) -> None:
        """R1-1: Spring의 기본 직렬화처럼 UTF-8이 아닌 값이 남아 있는 동안에도."""
        h = self.hub(lambda _: MockService(final_s=0.4, words=["아토피"]))
        bad, good = self.open(h, "1"), self.open(h, "2")
        self.redis.keys[self.KEY.format(1)] = product(1, 0)
        self.redis.keys[self.KEY.format(2)] = product(3, 0)
        wait(lambda: bad.products and good.products)
        logging.disable(logging.NOTSET)
        with self.assertLogs("app.broadcast", "WARNING") as logs:
            self.redis.keys[self.KEY.format(1)] = b"\xac\xed\x00\x05t\x00\x01x"
            self.redis.keys[self.KEY.format(2)] = product(4, 1.2)
            wait(lambda: good.products[-1][1].id == 4)
            wait(lambda: logs.output)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("형식이 맞지 않는다: 'b1'", logs.output[0])
        self.assertEqual(h.health()["redis"], "OK")
        self.redis.keys[self.KEY.format(1)] = product(2, 1.2)  # 고치면 돌아온다
        wait(lambda: bad.products[-1][1].id == 2)
        for b in (bad, good):
            self.feed(b, range(24))
            self.finish(b)
        for name, want in (("s1", [1] * 3 + [2] * 3), ("s2", [3] * 3 + [4] * 3)):
            got = sorted(self.results(name), key=lambda e: e["at"])
            self.assertEqual([e["productId"] for e in got], want)

    def test_product_thread_survives_unexpected_errors(self) -> None:
        h = self.hub()
        b = self.open(h)
        with mock.patch.object(self.redis, "mget", side_effect=RuntimeError):
            wait(lambda: h.health()["redis"] == "UNAVAILABLE")
        self.redis.keys[self.KEY.format(1)] = product(1, 0)
        wait(lambda: b.products)
        self.assertEqual(h.health()["redis"], "OK")


class Failures(Base):
    """E-10: 명세의 실패 표."""

    def test_three_failures_in_a_row_then_recovery(self) -> None:
        self.llm.reply = lambda: CallResult(ERROR if len(self.llm.texts) % 2 else TIMEOUT)
        b = self.open(self.hub(rules("아토피.")))
        self.feed(b, range(8))
        wait(lambda: len(self.asked()) == 2)
        self.assertEqual(b.mode(), "RULE_LLM")
        self.feed(b, range(8, 12))
        wait(lambda: b.mode() == "RULE_ONLY")
        self.assertEqual({a.criteria for _, a in self.asked()}, {None})
        self.llm.reply = lambda: None
        self.feed(b, range(12, 16))
        wait(lambda: b.mode() == "RULE_LLM")
        self.finish(b)
        self.assertEqual(len(self.llm.texts), 4)  # 재시도하지 않는다
        self.assertEqual(len(self.results()), 4)

    def test_unusable_answers_are_not_sent(self) -> None:
        def boom() -> CallResult:
            raise ConnectionResetError("비밀 자막")

        for reply in (lambda: CallResult(OK, '{"비밀 자막'), boom):
            self.answers.clear()
            self.llm.reply = reply
            logging.disable(logging.NOTSET)
            with self.assertLogs("app.llm_stage", "WARNING") as logs:
                b = self.open(self.hub())
                self.feed(b, range(4))
                self.finish(b)
            self.assertNotIn("비밀", "".join(logs.output))
            self.assertEqual([a for _, a in self.asked()], [Answer(None, "오류")])
        self.assertEqual(self.redis.items, [])

    def test_answer_that_cannot_be_sent_does_not_stop_the_rest(self) -> None:
        """R1-2: 설명에 짝 없는 유니코드 조각이 있으면 이벤트를 JSON으로 만들 수 없다."""
        ask = self.llm.complete
        self.llm.bad = "아토피"

        def broken(prompt: str, utterance: Event) -> CallResult:
            answer = json.loads(ask(prompt, utterance).text) | {"explanation": "비밀 \ud83d"}
            return CallResult(OK, json.dumps(answer))

        logging.disable(logging.NOTSET)
        with (
            mock.patch.object(self.llm, "complete", broken),
            self.assertLogs("app.llm_stage", "WARNING") as logs,
        ):
            b = self.open(self.hub(rules("아토피.")))
            self.feed(b, range(16))
            self.finish(b)
        self.assertEqual([a.reason for _, a in self.asked()], ["오류"] * 4)
        self.assertEqual((len(self.results()), self.results(stage="LLM_RAG")), (4, []))
        self.assertNotRegex("".join(logs.output), "비밀|아토피")

    def test_broken_letters_in_the_transcript_do_not_lose_lines(self) -> None:
        b = self.open(self.hub(rules("아토피\ud83d. 촉촉해요.")))
        self.feed(b, range(8))
        self.finish(b)
        self.assertEqual([e["utteranceText"] for e in self.results()], ["아토피?."])
        self.assertEqual({x.text for x, _ in self.asked()}, {"아토피?.", "촉촉해요."})

    def test_one_line_that_cannot_be_sent_does_not_lose_the_next(self) -> None:
        b = self.open(self.hub(llm=None))
        real, fails = b._send, [RuntimeError("비밀 자막")]

        def send(*a: object) -> None:
            if fails:
                raise fails.pop()
            real(*a)

        b.stream.lines.out += [(0, 0.3, "아토피"), (0.4, 0.7, "무좀")]
        logging.disable(logging.NOTSET)
        with (
            mock.patch.object(b, "_send", send),
            self.assertLogs("app.broadcast", "ERROR") as logs,
        ):
            self.feed(b, [0])
            wait(self.results)
        self.finish(b)
        self.assertEqual([e["utteranceText"] for e in self.results()], ["무좀"])
        self.assertNotIn("비밀", "".join(logs.output))

    def test_unexpected_errors_do_not_end_the_broadcast(self) -> None:
        b = self.open(self.hub(rules("아토피")))
        with mock.patch.object(b.stream, "skip_to", side_effect=RuntimeError):
            self.feed(b, [0, 5])
            wait(lambda: b.inbox.empty())
            time.sleep(0.05)
        self.feed(b, range(6, 20))
        with mock.patch.object(b.stream, "finish", side_effect=RuntimeError):
            self.finish(b)
        self.assertTrue(self.results())

    def test_sending_survives_unexpected_errors(self) -> None:
        with (
            mock.patch.object(outbox, "RETRY_S", 0.05),
            mock.patch.object(self.redis, "xadd", side_effect=RuntimeError),
        ):
            h = self.hub(rules("아토피"), llm=None)
            b = self.open(h)
            self.feed(b, range(4))
            wait(lambda: not h.outbox.ok)
        self.finish(b)
        self.assertEqual(len(self.results()), 1)

    def test_call_limit(self) -> None:
        b = self.open(self.hub(rules("아토피."), calls=2))
        self.feed(b, range(20))
        self.finish(b)
        self.assertEqual(len(self.llm.texts), 2)
        self.assertEqual([a.reason for _, a in self.asked()].count("한도"), 3)
        self.assertEqual(len(self.results()), 5)
        self.assertEqual(b.mode(), "RULE_ONLY")

    def test_transcribe_reconnects_every_time(self) -> None:
        """W-8: 받아쓰기가 끊길 때마다 한 번씩 알린다."""
        drops = [(1.0, NETWORK), (1.0, NETWORK), (1.0, NETWORK)]
        stt = MockService(final_s=2.0, drops=drops, words=["아토피"])
        b = self.open(self.hub(lambda _: stt))
        self.feed(b, range(50))
        self.finish(b)
        self.assertEqual([why for *_, why in self.gaps()], [STT_DISCONNECTED] * 3)
        self.assertEqual(max(e["spokenAt"] for e in self.results()), at(4.96))
        self.assertEqual(stt.connects, 4)

    def test_transcribe_that_cannot_run_is_told_once_when_it_returns(self) -> None:
        for kind in (LOGIN, DENIED, STALLED):
            self.redis.items.clear()
            stt = MockService(final_s=1.0, fail=[kind, kind], words=["아토피"])
            with (
                mock.patch.object(broadcast, "RETRY_LONG_S", 0.2),
                mock.patch.object(broadcast, "RETRY_S", 0.2),
            ):
                b = self.open(self.hub(lambda _, stt=stt: stt))
                for seqs in (range(10), range(10, 20)):
                    self.feed(b, seqs)
                    wait(lambda b=b: b.inbox.empty() and b.mode() == "NOT_ANALYZING")
                    self.assertEqual(self.gaps(), [])
                    time.sleep(0.3)
                self.feed(b, range(20, 40))
                self.finish(b)
            self.assertEqual(self.gaps(), [(at(0), at(2), STT_DISCONNECTED)])
            self.assertEqual(self.results()[0]["at"], 2000)

    def test_transcribe_that_never_returns_is_closed_at_the_end(self) -> None:
        b = self.open(self.hub(lambda _: MockService(fail=[DENIED])))
        self.feed(b, range(10))
        self.finish(b)
        self.assertEqual(self.gaps(), [(at(0), at(1), STT_DISCONNECTED)])

    def test_gaps_survive_a_server_that_is_turned_off(self) -> None:
        h = self.hub(lambda _: MockService(fail=[DENIED]))
        b = self.open(h)
        self.feed(b, range(10))
        wait(lambda: b.next == 10)
        h.close()
        self.assertEqual(self.gaps(), [(at(0), at(1), STT_DISCONNECTED)])

    def test_two_reasons_do_not_overlap(self) -> None:
        """받아쓰기가 멈춘 채 소리까지 빠졌다."""
        stt = MockService(final_s=1.0, fail=[DENIED], words=["아토피"])
        with mock.patch.object(broadcast, "RETRY_LONG_S", 0.2):
            b = self.open(self.hub(lambda _: stt))
            self.feed(b, range(10))
            wait(lambda: b.next == 10 and b.mode() == "NOT_ANALYZING")
            time.sleep(0.3)
            self.feed(b, range(20, 40))
            self.finish(b)
        want = [(at(0), at(1), STT_DISCONNECTED), (at(1), at(2), AUDIO_LOST)]
        self.assertEqual(self.gaps(), want)

    def test_sound_lost_right_after_transcribe_was_cut(self) -> None:
        """끊긴 것을 처리하기 전에 소리도 빠졌다: 같은 때를 두 번 알리지 않는다."""
        stt = MockService(final_s=0.4, drops=[(1.0, NETWORK)], words=["아토피"])
        b = self.open(self.hub(lambda _: stt))
        self.feed(b, range(10))
        wait(lambda: b.stream.lost)
        self.feed(b, range(20, 30))
        self.finish(b)
        want = [(at(0.76), at(1), STT_DISCONNECTED), (at(1), at(2), AUDIO_LOST)]
        self.assertEqual(self.gaps(), want)

    def test_daily_money_limit_is_shared_and_survives(self) -> None:
        """E-19: 앞 서버가 쓴 금액이 파일로 이어진다."""
        with mock.patch.object(hub, "DAILY_LIMIT_USD", 0.001):  # 약 6초
            b = self.open(self.hub())
            self.feed(b, range(40))
            self.finish(b)
            spent = self.hub().usage.today_s()
            self.assertAlmostEqual(spent, 4.0)
            logging.disable(logging.NOTSET)
            with self.assertLogs("app.broadcast", "WARNING") as logs:
                b = self.open(self.hub(), "2")
                self.feed(b, range(40))
                self.finish(b)
        self.assertIn("하루 한도 도달", "".join(logs.output))
        ((_, end, why),) = self.gaps("s2")
        self.assertEqual((end, why), (at(4), STT_DISCONNECTED))
        self.assertGreater(b.stream.sent_s, 1.8)
        self.assertLessEqual(self.hub().usage.today_s(), 6.0)

    def test_events_wait_for_redis_in_order(self) -> None:
        self.redis.down = True
        with mock.patch.object(outbox, "RETRY_S", 0.05):
            h = self.hub(rules("아토피"), llm=None)
            b = self.open(h)
            self.feed(b, range(100))
            self.finish(b)
            self.assertEqual(self.redis.items, [])
            self.assertEqual(h.health()["redis"], "UNAVAILABLE")
            waiting = [(e.id, e.payload) for e in h.outbox.q]
            self.assertEqual(len(waiting), 25)
            self.redis.down = False
            wait(lambda: not h.outbox.q)
        self.assertEqual([(i["eventId"], i["payload"]) for _, i in self.redis.items], waiting)
        self.assertEqual(h.health()["redis"], "OK")

    def test_overflow_drops_the_oldest(self) -> None:
        self.redis.down = True
        logging.disable(logging.NOTSET)
        sent = gaps(1007)
        with (
            mock.patch.object(outbox, "RETRY_S", 0.05),
            self.assertLogs("app.outbox", "WARNING") as logs,
        ):
            box = outbox.Outbox(self.redis, "x")
            for e in sent:
                box.put(e)
            wait(lambda: "모두 7개" in "".join(logs.output))
            self.redis.down = False
            wait(lambda: not box.q)
            box.close()
        *others, last = [i["eventId"] for _, i in self.redis.items]
        self.assertEqual(others, [e.id for e in sent[7:]])
        self.assertEqual(last, events.dropped_event("b1", "s1", at(0), at(7)).id)

    def test_a_broken_event_does_not_hold_back_the_others(self) -> None:
        """G-6: 형식이 틀린 이벤트만 버리고, Redis가 멈춰 모아 둔 것은 순서대로 보낸다."""
        (a, b), (c,) = gaps(2), gaps(1, "다른 방송")
        broken = [
            events.Event(events.event_id("x"), "ANALYSIS_GAP", "", "비밀 자막"),
            events.Event(events.event_id("y"), "ANALYSIS_GAP", "7\n가짜 줄", "비밀 자막\ud800"),
        ]
        self.redis.down = True
        logging.disable(logging.NOTSET)
        with (
            mock.patch.object(outbox, "RETRY_S", 0.05),
            self.assertLogs("app.outbox", "WARNING") as logs,
        ):
            box = outbox.Outbox(self.redis, "x")
            for e in (broken[0], a, broken[1], b, broken[0]):
                box.put(e)
            wait(lambda: not box.ok)
            self.assertEqual((len(box.q), box.dropped), (4, 1))  # 맨 앞의 것은 멈춘 동안에도 버린다
            self.redis.down = False
            box.put(c)
            wait(lambda: not box.q)
            box.close()
        self.assertEqual([i["eventId"] for _, i in self.redis.items], [a.id, b.id, c.id])
        self.assertEqual(box.dropped, 3)
        text = "\n".join(logs.output)
        self.assertEqual(text.count("보낼 수 없는 이벤트를 버렸다"), 3)
        self.assertIn("'7\\n가짜 줄' ANALYSIS_GAP", text)  # 방송 ID의 줄바꿈이 로그를 나누지 않는다
        self.assertIn("broadcastId", text)  # 무엇이 틀렸는지 알 수 있다
        self.assertNotIn("비밀", text)
        self.assertNotIn("넘어", text)  # 넘쳐서 버린 것으로 세지 않는다

    def test_broken_events_while_the_oldest_are_dropped(self) -> None:
        """G-6: 넘쳐서 버려지는 중에 틀린 이벤트가 나와도 정상은 남고, 버린 것은 한 번씩만 센다."""
        sent = gaps(9)
        for n in (0, 6):
            sent[n] = dataclasses.replace(sent[n], type="틀린 종류")
        real, during = outbox.entry, iter([sent[4:]])

        def entry(e: events.Event) -> dict[str, str]:
            if e is sent[0]:  # 맨 앞의 틀린 것을 보는 동안 다섯 개가 더 와서 넘친다
                for x in next(during, []):
                    box.put(x)
            return real(e)

        self.redis.down = True
        logging.disable(logging.NOTSET)
        with (
            mock.patch.multiple(outbox, RETRY_S=0.05, HOLD=4, entry=entry),
            self.assertLogs("app.outbox", "WARNING") as logs,
        ):
            box = outbox.Outbox(self.redis, "x")
            with box.wake:  # 네 개가 모두 쌓인 뒤에 보내기 시작한다
                for e in sent[:4]:
                    box.put(e)
            wait(lambda: "넘어" in "".join(logs.output))
            self.assertEqual((len(box.q), box.dropped), (4, 5))
            self.redis.down = False
            wait(lambda: not box.q)
            box.close()
        notice = events.dropped_event("b1", "s1", at(0), at(7))
        self.assertEqual(
            [i["eventId"] for _, i in self.redis.items],
            [*(sent[n].id for n in (5, 7, 8)), notice.id],
        )
        self.assertEqual(box.dropped, 6)
        self.assertIn("5개(모두 5개)", "".join(logs.output))

    def test_connections_that_never_answer_are_one_gap_and_wait(self) -> None:
        """R1-2: 연결은 되지만 결과 없이 끊기는 일이 이어진다."""
        stt = MockService(word_s=0.4, drops=[(0.1, NETWORK)] * 1000)
        b = self.open(self.hub(lambda _: stt, llm=None))
        for seq in range(25):  # 2.5초 동안 실제 속도로
            b.feed(seq, PCM)
            time.sleep(0.1)
        self.assertLess(stt.connects, 6)
        self.assertEqual((self.gaps(), b.mode()), ([], "NOT_ANALYZING"))
        self.finish(b)
        self.assertEqual(self.gaps(), [(at(0), at(2.5), STT_DISCONNECTED)])

    def test_one_gap_when_transcribe_answers_again(self) -> None:
        """R1-2: 방송이 끝나기 전이라도 받아쓰기가 돌아오면 바로 알린다."""
        stt = MockService(final_s=0.4, drops=[(0.1, NETWORK)] * 3, words=["아토피"])
        with mock.patch.object(broadcast, "RETRY_S", 0.05):
            b = self.open(self.hub(lambda _: stt, llm=None))
            for seq in range(40):
                b.feed(seq, PCM)
                time.sleep(0.02)
            wait(self.gaps)
            self.assertEqual(b.mode(), "RULE_ONLY")
            self.finish(b)
        ((start, end, why),) = self.gaps()
        self.assertEqual((start, why, stt.connects), (at(0), STT_DISCONNECTED, 4))
        self.assertEqual(at(min(e["at"] for e in self.results()) / 1000), end)

    def test_cut_after_the_end_signal_is_a_gap(self) -> None:
        """R1-3: 소리가 멈췄을 때, 순번을 건너뛸 때, 방송이 끝날 때. 확정된 말 뒤부터가 빠졌다."""
        for why in (NETWORK, DENIED, LOGIN, STALLED):
            for case in ("쉼", "건너뜀", "끝"):
                self.redis.items.clear()
                stt = MockService(final_s=1.0, stable_s=9, cuts=[why], words=["아토피"])
                with mock.patch.object(broadcast, "QUIET_S", 0.15):
                    b = self.open(self.hub(lambda _, stt=stt: stt, llm=None))
                    self.feed(b, range(18))
                    if case == "쉼":
                        wait(lambda b=b: b.mode() == "NOT_ANALYZING")
                    if case != "끝":
                        self.feed(b, range(30, 50))
                    self.finish(b)
                want = [(at(1.56), at(1.8), STT_DISCONNECTED)]
                if case != "끝":
                    want.append((at(1.8), at(3), AUDIO_LOST))
                self.assertEqual(sorted(self.gaps()), want, (why, case))


class Dropped(Base):
    """LC-64: 버린 구간을 방송마다 하나로 묶어 알리고, 보낸 것과 버린 것을 한 번씩만 센다."""

    def box(self, hold: int, retry: float = 0.02) -> outbox.Outbox:
        patch = mock.patch.multiple(outbox, RETRY_S=retry, HOLD=hold)
        patch.start()
        self.addCleanup(patch.stop)
        made = outbox.Outbox(self.redis, "x")
        self.addCleanup(made.close)
        return made

    def settle(self, box: outbox.Outbox) -> None:
        wait(lambda: not (box.q or box.lost or box.notice))

    def sent(self) -> list[str]:
        return [i["eventId"] for _, i in self.redis.items]

    def dropped(self, session: str = "s1") -> list[tuple[str, str]]:
        return [(a, b) for a, b, why in self.gaps(session) if why == "RESULT_DROPPED"]

    def test_one_notice_for_each_broadcast_that_lost_something(self) -> None:
        """N-1: 알림은 모아 둔 것 뒤에 나가고, 버린 것이 없는 방송에는 없다. 세션마다 따로다."""
        box = self.box(1000)
        self.redis.down = True
        one, two, three = gaps(600), gaps(600, "2", 5000), gaps(10, "3")
        two = [dataclasses.replace(e, broadcast="b1") for e in two]  # 같은 방송의 다른 세션
        mixed = [e for pair in zip(one, two, strict=True) for e in pair] + three
        for e in mixed:
            box.put(e)
        wait(lambda: box.dropped == 210)
        self.assertEqual((len(box.q), len(box.lost), box.notice), (1000, 2, None))
        self.redis.down = False
        self.settle(box)
        self.assertEqual(self.sent()[:-2], [e.id for e in mixed[210:]])
        self.assertEqual(self.dropped("s1"), [(at(0), at(105))])
        self.assertEqual(self.dropped("s2"), [(at(5000), at(5105))])
        self.assertEqual(self.dropped("s3"), [])

    def test_notice_goes_first_when_the_server_is_closing(self) -> None:
        """끄는 동안에는 모아 둔 것을 다 보낼 시간이 없을 수 있다."""
        box, made = self.box(3), gaps(5)
        self.redis.down = True
        for e in made:
            box.put(e)
        wait(lambda: box.dropped == 2 and not box.ok)
        with box.wake:
            self.redis.down, box.closing = False, True
        self.settle(box)
        first, notice, *rest = self.sent()
        self.assertEqual([first, *rest], [e.id for e in made[2:]])
        self.assertEqual(notice, events.dropped_event("b1", "s1", at(0), at(2)).id)

    def test_result_knows_when_the_words_began(self) -> None:
        """판정 결과의 구간은 이벤트에 적힌 글의 시작과 끝이다."""
        self.no_poll()
        self.redis.down, self.llm.bad = True, "아토피"
        h = self.hub(rules("아토피 이만 구천 원이에요."))
        b = self.open(h)
        b.see_product(product(1, 0).encode())
        self.feed(b, range(16))
        self.finish(b)
        got = {
            json.loads(e.payload)["utteranceText"]: (e.session, e.start, e.end) for e in h.outbox.q
        }
        want = {
            "아토피": ("s1", at(0), at(0.36)),
            "이만 구천 원이에요.": ("s1", at(0.4), at(1.56)),
            "아토피 이만 구천 원이에요.": ("s1", at(0), at(1.56)),
        }
        self.assertEqual(got, want)

    def test_span_that_is_not_known_is_only_logged(self) -> None:
        """N-2: 방송 ID나 시각이 틀린 것이 섞여도 다른 구간의 알림과 결과는 모두 나간다."""
        box, good = self.box(1000), gaps(4)
        (wrong,) = [dataclasses.replace(e, type="틀린 종류") for e in gaps(1, first=2)]
        bad = [
            dataclasses.replace(wrong, **change)
            for change in (
                {"broadcast": ""},
                {"session": ""},
                {"start": "비밀 시각"},
                {"start": at(9)},  # 끝보다 늦다
                {"end": None},
            )
        ]
        logging.disable(logging.NOTSET)
        with self.assertLogs("app.outbox", "ERROR") as logs:
            with box.wake:  # 모두 쌓인 뒤에 보내기 시작한다
                for e in (*bad[:2], good[0], wrong, *bad[2:], *good[1:]):
                    box.put(e)
            self.settle(box)
        self.assertEqual(self.sent()[:-1], [e.id for e in good])
        self.assertEqual((box.dropped, self.dropped()), (6, [(at(2), at(3))]))
        text = "\n".join(logs.output)
        self.assertEqual(text.count("버린 구간을 알릴 수 없다"), 5)
        self.assertNotIn("비밀", text)

    def test_failure_while_making_a_notice_does_not_stop_sending(self) -> None:
        """N-2."""
        box, made = self.box(2), gaps(6)
        self.redis.down = True
        with mock.patch.object(outbox, "dropped_event", side_effect=RuntimeError):
            for e in made:
                box.put(e)
            wait(lambda: box.dropped == 4)
        self.redis.down = False
        self.settle(box)
        self.assertEqual(self.sent(), [e.id for e in made[4:]])

    def test_notice_does_not_change_after_the_first_try(self) -> None:
        """N-3: 실패한 알림은 그대로 다시 보내고, 그 뒤에 버린 구간은 새 알림이 된다."""
        tried, real = [], self.redis.xadd

        def xadd(stream: str, item: dict[str, str], **k: object) -> None:
            tried.append((item["eventId"], item["payload"]))
            real(stream, item, **k)

        box, made = self.box(2), gaps(5)
        self.redis.down = True
        with mock.patch.object(self.redis, "xadd", xadd):
            box.put(dataclasses.replace(made[0], type="틀린 종류"))
            wait(lambda: len(tried) >= 3)
            for e in made:  # 앞 알림과 시작이 같다
                box.put(e)
            wait(lambda: box.dropped == 4)
            self.redis.down = False
            self.settle(box)
        self.assertEqual(len(set(tried[:3])), 1)
        got = [(i["eventId"], i["payload"]) for _, i in self.redis.items]
        self.assertEqual([i for i, _ in got[:2]], [e.id for e in made[3:]])
        self.assertEqual(got[2], tried[0])
        self.assertEqual(self.dropped(), [(at(0), at(1)), (at(0), at(3))])

    def slow(
        self, real: Callable[..., Any], fails: bool
    ) -> tuple[threading.Event, threading.Event, Callable[..., Any]]:
        """처음 부른 것만 go가 켜질 때까지 멈춘다. there는 멈춘 때에 켜진다."""
        there, go = threading.Event(), threading.Event()

        def call(*a: object, **k: object) -> object:
            if there.is_set():
                return real(*a, **k)
            there.set()
            go.wait(5)
            if fails:
                raise RedisDown("꺼짐")
            return real(*a, **k)

        return there, go, call

    def test_pushed_out_at_the_moment_of_sending(self) -> None:
        """N-4: 보내는 중에 밀려난 것은 나갔으면 보낸 것, 못 나갔으면 버린 것이다."""
        for where, name, fails, sent, span in (
            (self.redis, "xadd", False, (0, 2, 3), (at(1), at(2))),
            (self.redis, "xadd", True, (2, 3), (at(0), at(2))),
            (outbox, "entry", False, (2, 3), (at(0), at(2))),  # 보내기 직전에 밀려났다
        ):
            self.redis.items.clear()
            box, made = self.box(2), gaps(4)
            there, go, call = self.slow(getattr(where, name), fails)
            with self.subTest(name, fails=fails), mock.patch.object(where, name, call):
                box.put(made[0])
                there.wait(5)
                for e in made[1:]:
                    box.put(e)
                go.set()
                self.settle(box)
                self.assertEqual(self.sent()[:-1], [made[n].id for n in sent])
                self.assertEqual((box.dropped, self.dropped()), (4 - len(sent), [span]))

    def test_no_result_is_counted_twice_or_missed(self) -> None:
        """N-4: 버리기, 성공, 실패, 알림, 끄기가 어떤 순서로 겹쳐도 한쪽으로만 센다."""
        sent = dropped = 0
        for seed in range(40):
            with self.subTest(seed):
                self.redis.items.clear()
                a, b = self.shuffle(random.Random(seed))
                sent, dropped = sent + a, dropped + b
        self.assertGreater(min(sent, dropped), 500)  # 둘 다 많이 일어났다

    def shuffle(self, rng: random.Random) -> tuple[int, int]:
        """세 방송이 함께 보내는 동안 Redis가 켜졌다 꺼졌다 한다. 반환: (보낸 수, 버린 수)."""
        tried: dict[str, set[str]] = {}
        real, fails = self.redis.xadd, [0.6]

        def xadd(stream: str, item: dict[str, str], **k: object) -> None:
            tried.setdefault(item["eventId"], set()).add(item["payload"])
            time.sleep(rng.choice((0, 0, 0.001)))
            if rng.random() < fails[0]:
                raise RedisDown("꺼짐")
            real(stream, item, **k)

        made = {name: gaps(50, name) for name in ("1", "2", "3")}
        broken = {e.id for es in made.values() for e in es if rng.random() < 0.1}

        def produce(name: str) -> None:
            for e in made[name]:
                box.put(dataclasses.replace(e, type="틀린 종류") if e.id in broken else e)
                time.sleep(rng.choice((0, 0, 0, 0.001)))

        box = self.box(5, 0.0005)
        with mock.patch.object(self.redis, "xadd", xadd):
            threads = [threading.Thread(target=produce, args=(name,)) for name in made]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            fails[0] = rng.choice((0, 0.3))
            box.close(10)  # 남은 것과 알림을 모두 보내고 끝난다
        self.assertFalse(box.thread.is_alive())
        sent = self.sent()
        self.assertEqual({len(p) for p in tried.values()}, {1})  # 다시 보내도 내용이 같다
        self.assertEqual(len(sent), len(set(sent)))
        self.assertFalse(broken & set(sent))
        missing = 0
        for name, es in made.items():
            lost, told = [e for e in es if e.id not in sent], self.dropped(f"s{name}")
            missing += len(lost)
            for e in lost:
                self.assertTrue(any(a <= e.start and e.end <= b for a, b in told))
            for a, b in told:  # 보낸 것까지 넓히지 않는다
                self.assertIn(a, [e.start for e in lost])
                self.assertIn(b, [e.end for e in lost])
        self.assertEqual(box.dropped, missing)
        return 150 - missing, missing


class RulesOnly(Base):
    """W-10: LLM_URL이 비어 있으면 LLM을 부르지 않는다."""

    def test_no_llm_unless_the_address_is_set(self) -> None:
        with mock.patch.object(hub, "OllamaClient") as made:
            h = self.hub(rules("아토피."), llm=None)
            b = self.open(h)
            self.feed(b, range(8))
            wait(lambda: len(self.results()) == 2)
            self.assertEqual((h.health()["llm"], b.mode()), ("OFF", "RULE_ONLY"))
            self.finish(b)
            made.assert_not_called()
            on = Hub(Settings(usage_dir=self.folder, llm_url="http://x:1"), self.redis)
            self.addCleanup(on.close)
            made.assert_called_once_with(host="http://x:1", timeout=llm_stage.LLM_S)
            self.assertEqual(on.health()["llm"], "ON")
        self.assertEqual((self.answers, len(self.results())), ([], 2))

    def test_llm_code_can_be_taken_out(self) -> None:
        """hub.py만 LLM 코드를 부른다. LLM 파일이 없어도 나머지는 불러올 수 있다."""
        llm = ("llm_stage", "judge", "model_client")
        code = (
            "import sys\n"
            f"for m in {llm}: sys.modules['app.' + m] = None\n"
            "import app.broadcast, app.events, app.outbox, app.rules, app.transcribe, app.usage\n"
        )
        folder = Path(broadcast.__file__).parents[1]
        subprocess.run([sys.executable, "-c", code], cwd=folder, check=True, timeout=60)
        for path in (folder / "app").glob("*.py"):
            if path.stem not in (*llm, "hub"):
                used = re.findall(r"^from \.(\w+) import", path.read_text("utf-8"), re.M)
                self.assertFalse(set(used) & set(llm), path.name)


class Server(Base):
    """실제 WebSocket과 HTTP로 붙어 본다."""

    GOOD = {"broadcastId": "b1", "sessionId": "s1", "capturedAt": at(0), "token": TICKET}

    def serve(self, h: Hub | None) -> str:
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

    def health(self, address: str) -> Event:
        for path in ("health", "stt-health"):
            with urllib.request.urlopen(f"http://{address}/{path}", timeout=5) as r:
                self.assertEqual(r.status, 200)
                got = json.load(r)
        return got

    def test_whole_way_and_health(self) -> None:
        address = self.serve(self.hub(hub.mock_stt, mock=True))
        self.redis.issue()
        with connect(f"ws://{address}/stt-ws", proxy=None) as ws:
            ws.send(json.dumps(self.GOOD | {"새 필드": 1}))
            for seq in range(70):
                ws.send(seq.to_bytes(4, "big") + PCM)
            wait(self.results)
            got = self.health(address)
            self.assertEqual((got["mode"], got["analysis"], got["llm"]), ("mock", "RULE_LLM", "ON"))
            ws.send('{"type": "end"}')
            with self.assertRaises(ConnectionClosed):
                ws.recv(timeout=5)
        self.assertEqual({s for s, _ in self.redis.items}, {"stream:analysis:results:mock"})

    def test_connections_without_a_good_ticket_are_refused(self) -> None:
        """E-11, W-6, W-7."""
        stt = mock.Mock(side_effect=AssertionError)
        h = self.hub(stt)
        address = self.serve(h)
        logging.disable(logging.NOTSET)
        with self.assertLogs("app", "INFO") as logs:
            for change in ({"token": ""}, {"token": "비밀" * 200}, {"capturedAt": "어제"}, {}):
                self.refused(address, json.dumps(self.GOOD | change))  # {}: 없거나 만료된 티켓
            self.refused(address, "비밀값")
            self.refused(address, b"\0")
            for other in ({"broadcast": "b2"}, {"session": "s2"}):
                self.redis.issue(**other)
                self.refused(address, json.dumps(self.GOOD))
                self.assertEqual(self.redis.keys, {})  # 거절해도 티켓은 쓴 것이다
            for value in ("{", b"\xac\xed", '{"broadcastId": "b1"}', "null"):
                self.redis.keys[hub.TICKET + TICKET] = value
                self.refused(address, json.dumps(self.GOOD))
            self.redis.issue()
            self.redis.down = True
            self.refused(address, json.dumps(self.GOOD))
        self.assertNotIn("비밀", "".join(logs.output))
        self.assertIn("Redis에서 티켓을 읽지 못했다(ConnectionError)", "".join(logs.output))
        self.assertEqual((h.broadcasts, self.redis.items), ({}, []))
        stt.assert_not_called()

    def test_connections_that_cannot_make_results_are_refused(self) -> None:
        """N-5: 받은 값은 로그에 적지 않고, 거절해도 티켓은 쓰지 않는다."""
        now = dt.datetime.now(dt.UTC)
        h = self.hub(llm=None)
        address = self.serve(h)
        self.redis.issue()
        ahead = events.utc(now + dt.timedelta(hours=24, minutes=1))
        logging.disable(logging.NOTSET)
        with self.assertLogs("app", "INFO") as logs:
            for bad in ("\n", "\r", "\t", "\0", "\x7f", "\x85", "\u2028"):
                self.refused(address, json.dumps(self.GOOD | {"broadcastId": f"비밀{bad}1"}))
            self.assertEqual(sum("broadcastId" in x for x in logs.output), 7)
            for far in (ahead, "9999-12-31T23:59:59.999Z"):
                self.refused(address, json.dumps(self.GOOD | {"capturedAt": far}))
            self.assertEqual(sum("capturedAt" in x for x in logs.output), 2)
        self.assertNotRegex("".join(logs.output), f"비밀|{ahead}|9999")
        self.assertEqual((len(self.redis.keys), h.broadcasts), (1, {}))

    def test_clock_that_is_a_little_fast_and_old_broadcasts_are_taken(self) -> None:
        """N-5: 다시 이을 때는 처음의 capturedAt을 그대로 보내므로 지난 시각은 거절하지 않는다."""
        h = self.hub(llm=None)
        address = self.serve(h)
        now = dt.datetime.now(dt.UTC)
        for name, ago in (("1", {"minutes": -5}), ("2", {"days": 3}), ("2", {"days": 3})):
            self.redis.issue(TICKET, f"b{name}", f"s{name}")
            hello = self.hello(name, now - dt.timedelta(**ago)).model_dump()
            with connect(f"ws://{address}/stt-ws", proxy=None) as ws:
                ws.send(json.dumps(hello))
                ws.send((0).to_bytes(4, "big") + PCM)
                wait(lambda name=name: f"s{name}" in h.broadcasts and not self.redis.keys)
        self.assertEqual(set(h.broadcasts), {"s1", "s2"})

    def test_ticket_works_once_and_reconnecting_needs_a_new_one(self) -> None:
        """W-6."""
        h = self.hub()
        address = self.serve(h)
        self.redis.issue()
        with connect(f"ws://{address}/stt-ws", proxy=None) as ws:
            ws.send(json.dumps(self.GOOD))
            ws.send((0).to_bytes(4, "big") + PCM)
            wait(lambda: h.broadcasts and h.broadcasts["s1"].next == 1)
        first = h.broadcasts["s1"]
        self.refused(address, json.dumps(self.GOOD))
        self.redis.issue("새 티켓")
        with connect(f"ws://{address}/stt-ws", proxy=None) as ws:
            ws.send(json.dumps(self.GOOD | {"token": "새 티켓"}))
            ws.send((10).to_bytes(4, "big") + PCM)
            wait(lambda: first.next == 11)
        self.assertIs(h.broadcasts["s1"], first)

    def test_long_silence_closes_the_socket_and_the_same_session_can_return(self) -> None:
        """R1-1: 끝난 방송으로 소리가 계속 들어가지 않는다. 다시 이으면 그 사이도 알린다."""
        h = self.hub(rules("아토피"), llm=None)
        address = self.serve(h)
        self.redis.issue()
        with (
            mock.patch.object(broadcast, "QUIET_S", 0.2),
            mock.patch.object(broadcast, "KEEP_S", 0.6),
        ):
            with connect(f"ws://{address}/stt-ws", proxy=None) as ws:
                ws.send(json.dumps(self.GOOD))
                for seq in range(8):
                    ws.send(seq.to_bytes(4, "big") + PCM)
                with self.assertRaises(ConnectionClosed) as closed:
                    ws.recv(timeout=5)
            self.assertEqual(closed.exception.rcvd.code, 1001)
            wait(lambda: not h.broadcasts)
            self.redis.issue("새 티켓")
            with connect(f"ws://{address}/stt-ws", proxy=None) as ws:
                ws.send(json.dumps(self.GOOD | {"token": "새 티켓"}))
                for seq in range(50, 58):
                    ws.send(seq.to_bytes(4, "big") + PCM)
                ws.send('{"type": "end"}')
                with self.assertRaises(ConnectionClosed):
                    ws.recv(timeout=5)
        wait(lambda: not h.broadcasts and len(self.results()) == 4 and len(self.gaps()) == 2)
        (a, b, why), (c, d, why2) = sorted(self.gaps())
        self.assertEqual((a, b, d), (at(0.8), c, at(5)))
        self.assertEqual({why, why2}, {AUDIO_LOST})
        self.assertEqual(sorted(e["at"] for e in self.results()), [0, 400, 5000, 5400])

    def test_same_ticket_at_the_same_time_lets_one_in(self) -> None:
        """W-6."""
        h = self.hub()
        address = self.serve(h)
        self.redis.issue()
        ready = threading.Barrier(8)

        def go(_: int) -> bool:
            with connect(f"ws://{address}/stt-ws", proxy=None) as ws:
                ready.wait(5)
                ws.send(json.dumps(self.GOOD))
                try:
                    ws.recv(timeout=1.5)
                except TimeoutError:
                    return True  # 열려 있다
                except ConnectionClosed:
                    return False

        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            self.assertEqual(sum(pool.map(go, range(8))), 1)

    def test_empty_settings_still_serve_health_and_refuse_sound(self) -> None:
        """W-10: 설정이 비어 있고 Redis도 없다."""
        names = [k for k in os.environ if re.match("REDIS_|LLM_|AWS_|ENGINE_", k)]
        with (
            mock.patch.dict(os.environ, {"USAGE_DIR": str(self.folder), "REDIS_PORT": "1"}),
            mock.patch.object(transcribe, "instance_credentials", side_effect=AssertionError),
        ):
            for k in names:
                os.environ.pop(k, None)
            os.environ["REDIS_PORT"] = "1"  # 이 PC에서 켜 둔 Redis에 붙지 않게 한다
            address = self.serve(None)
            self.assertEqual(self.health(address)["llm"], "OFF")
            self.refused(address, json.dumps(self.GOOD))
            self.assertEqual(self.health(address)["analysis"], "IDLE")


class Secrets(Base):
    """W-7: 티켓, 비밀번호, AWS 키, 자막이 로그와 헬스에 없다."""

    def test_nothing_secret_in_logs_or_health(self) -> None:
        self.no_poll()
        settings = Settings(usage_dir=self.folder, redis_password="비밀번호", redis_port=1)
        self.assertNotIn("비밀번호", repr(settings))
        self.assertNotIn(TICKET, repr(self.hello()))
        logging.disable(logging.NOTSET)
        drops = [(1.0, NETWORK), (0.5, LOGIN)]
        stt = MockService(final_s=0.4, drops=drops, words=["비밀자막", "아토피"])
        with self.assertLogs("app", "DEBUG") as logs:
            h = Hub(settings, None, lambda _: stt)
            self.addCleanup(h.close)
            with self.assertRaises(hub.Refused):  # 실제 연결을 해 보고 실패한다
                h.admit(self.hello())
            b = self.open(h)
            b.see_product(b"\xff")
            self.feed(b, [*range(30), *range(40, 60)])
            b.end()
            b.thread.join(15)
            health = json.dumps(h.health(), ensure_ascii=False)
        text = "".join(logs.output) + health
        self.assertIn("Transcribe가 멈췄다: 's1' 로그인 만료", text)
        self.assertNotRegex(text, "비밀|아토피")


class Metadata(http.server.BaseHTTPRequestHandler):
    """가짜 EC2 메타데이터(IMDSv2)."""

    def do_PUT(self) -> None:
        ok = (
            self.path == "/latest/api/token"
            and self.headers["X-aws-ec2-metadata-token-ttl-seconds"]
        )
        self.answer(200 if ok else 400, "SECRETTOKEN")

    def do_GET(self) -> None:
        s = self.server
        s.asked += 1
        if self.headers["X-aws-ec2-metadata-token"] != "SECRETTOKEN":
            return self.answer(401, "")
        if s.status != 200:
            return self.answer(s.status, "비밀 오류")
        if self.path == transcribe.ROLE_PATH:
            return self.answer(200, "secret-role\n")
        if self.path != transcribe.ROLE_PATH + "secret-role":
            return self.answer(404, "")
        s.made += 1
        until = dt.datetime.now(dt.UTC) + dt.timedelta(seconds=s.life)
        keys = {
            "AccessKeyId": f"SECRETKEY{s.made}",
            "SecretAccessKey": "비밀키",
            "Token": "비밀세션",
        }
        keys["Expiration"] = until.strftime("%Y-%m-%dT%H:%M:%SZ")
        self.answer(200, json.dumps({"Code": "Success"} | keys) if s.body is None else s.body)

    def answer(self, status: int, text: str) -> None:
        body = text.encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a: object) -> None: ...


class ServerRole(Base):
    """W-9: EC2 서버에 붙은 권한. 가짜 메타데이터 서버로만 본다."""

    def setUp(self) -> None:
        super().setUp()
        self.meta = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Metadata)
        self.meta.status, self.meta.life, self.meta.body = 200, 3600, None
        self.meta.asked = self.meta.made = 0
        threading.Thread(target=self.meta.serve_forever, daemon=True).start()
        self.addCleanup(self.meta.server_close)
        self.addCleanup(self.meta.shutdown)
        for patch in (
            mock.patch.object(transcribe, "METADATA", f"127.0.0.1:{self.meta.server_port}"),
            mock.patch.dict(os.environ, {"AWS_ACCESS_KEY_ID": "", "AWS_SECRET_ACCESS_KEY": ""}),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.aws = transcribe.Service("", transcribe.env_credentials)

    def test_keys_are_reused_and_renewed_before_they_expire(self) -> None:
        got = [self.aws.login()["AccessKeyId"] for _ in range(3)]
        self.assertEqual(got, ["SECRETKEY1"] * 3)
        self.assertEqual(self.aws.login()["SessionToken"], "비밀세션")
        self.aws.creds = None
        self.meta.life = 100  # 2분도 남지 않았다
        got = [self.aws.login()["AccessKeyId"] for _ in range(2)]
        self.assertEqual(got, ["SECRETKEY2", "SECRETKEY3"])

    def test_keys_that_still_work_are_used_when_renewing_fails(self) -> None:
        self.meta.life = 100
        self.aws.login()
        self.meta.status = 500
        self.assertEqual(self.aws.login()["AccessKeyId"], "SECRETKEY1")
        self.aws.creds["Expiration"] = "2026-01-01T00:00:00Z"
        with self.assertRaises(transcribe.AwsError):
            self.aws.login()

    def test_no_permission_is_logged_and_the_server_stays_up(self) -> None:
        logging.disable(logging.NOTSET)
        for status, body in (
            (404, None),
            (200, "비밀 깨짐"),
            (200, '{"Code": "Failed"}'),
            (200, "[]"),
        ):
            self.meta.status, self.meta.body = status, body
            self.redis.items.clear()
            with self.assertLogs("app", "WARNING") as logs:
                h = self.hub(lambda _: self.aws, llm=None)
                b = self.open(h)
                self.feed(b, range(5))
                wait(lambda b=b: b.mode() == "NOT_ANALYZING")
                self.assertEqual(h.health()["analysis"], "NOT_ANALYZING")
                self.finish(b)
            text = "".join(logs.output)
            self.assertIn("EC2 서버에 붙은 AWS 권한을 받지 못했다", text)
            self.assertNotRegex(text, "비밀|SECRET|secret")
            self.assertEqual(self.gaps(), [(at(0), at(0.5), STT_DISCONNECTED)])

    def test_unreachable_metadata_fails_in_time(self) -> None:
        with socket.socket() as s:  # 받기만 하고 답하지 않는다
            s.bind(("127.0.0.1", 0))
            s.listen()
            start = time.monotonic()
            with mock.patch.object(transcribe, "METADATA", f"127.0.0.1:{s.getsockname()[1]}"):
                with self.assertRaises(transcribe.AwsError) as e:
                    self.aws.login()
        self.assertEqual(e.exception.kind, LOGIN)
        self.assertLess(time.monotonic() - start, transcribe.CONNECT_S)


class Setup(unittest.TestCase):
    def test_settings_come_from_the_environment(self) -> None:
        env = {
            "ENGINE_MODE": "",
            "REDIS_HOST": "redis",
            "REDIS_PASSWORD": "p",
            "REDIS_SSL_ENABLED": "True",
            "LLM_URL": "http://x:1",
        }
        with mock.patch.dict(os.environ, env):
            got = Settings.from_env()
        self.assertEqual((got.mock, got.redis_host, got.llm_url), (False, "redis", "http://x:1"))
        self.assertEqual((got.redis_password, got.redis_ssl), ("p", True))
        for value, want in (("mock", True), ("real", False)):
            with mock.patch.dict(os.environ, {"ENGINE_MODE": value}):
                self.assertIs(Settings.from_env().mock, want)
        for name, value in (("ENGINE_MODE", "Mock"), ("REDIS_SSL_ENABLED", "yes")):
            with mock.patch.dict(os.environ, {name: value}), self.assertRaises(ValueError):
                Settings.from_env()
        with mock.patch.dict(os.environ, dict.fromkeys(env, "")):
            got = Settings.from_env()
        self.assertEqual((got.llm_url, got.redis_password, got.redis_ssl), ("", "", False))

    def test_redis_uses_the_password_and_checks_the_certificate(self) -> None:
        plain, secure = outbox.connect("h", 1), outbox.connect("h", 1, "p", True)
        self.assertIsNone(plain.connection_pool.make_connection().password)
        made = secure.connection_pool.make_connection()
        self.assertIsInstance(made, SSLConnection)
        self.assertEqual((made.password, made.check_hostname), ("p", True))
        self.assertEqual(made.cert_reqs.name, "CERT_REQUIRED")

    def test_aws_keys_from_the_environment_come_first(self) -> None:
        env = {"AWS_ACCESS_KEY_ID": "a", "AWS_SECRET_ACCESS_KEY": "b", "AWS_SESSION_TOKEN": "c"}
        with mock.patch.dict(os.environ, env):
            got = transcribe.env_credentials("p")
            self.assertEqual((got["AccessKeyId"], got["SessionToken"]), ("a", "c"))
        empty = dict.fromkeys(env, "")
        with (
            mock.patch.dict(os.environ, empty),
            mock.patch.object(transcribe, "credentials", return_value={"x": "cli"}) as cli,
            mock.patch.object(transcribe, "instance_credentials", return_value={"x": "ec2"}),
        ):
            self.assertEqual(transcribe.env_credentials("p"), {"x": "cli"})
            cli.assert_called_once_with("p")
            self.assertEqual(transcribe.env_credentials(""), {"x": "ec2"})


if __name__ == "__main__":
    unittest.main()
