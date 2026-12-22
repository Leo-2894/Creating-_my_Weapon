"""규칙 검사와 LLM 응답 검증. 실제 모델을 부르지 않는다."""

import http.client
import json
import socket
import unittest
import urllib.error
from typing import Any
from unittest import mock

from app.judge import INVALID, NOT_JUDGED, VALID, joined_hits, judge, rule_hits
from app.model_client import OK, TIMEOUT, UNREACHABLE, CallResult, MockClient, OllamaClient
from app.resources import load

CRITERIA = load("criteria.json")["criteria"]
UTTERANCE = {"id": "U1", "text": "시험 발언"}


class Fixed:
    """정해 둔 응답 하나만 돌려준다."""

    def __init__(self, result: CallResult) -> None:
        self.result = result

    def complete(self, prompt: str, utterance: dict[str, Any]) -> CallResult:
        return self.result


def reply(**changes: object) -> CallResult:
    body = {
        "utterance_id": "U1",
        "violation_candidate": True,
        "criterion_ids": ["C01"],
        "explanation": "설명",
    }
    return CallResult(OK, json.dumps(body | changes, ensure_ascii=False))


class RuleTest(unittest.TestCase):
    def test_spacing_is_ignored(self) -> None:
        self.assertEqual(rule_hits("자외선차단 돼요", CRITERIA), [("C03", "자외선 차단")])
        self.assertEqual(rule_hits("발림성이 좋아요", CRITERIA), [])

    def test_expression_split_over_two_lines(self) -> None:
        first = {"start": 0.0, "end": 2.0, "text": "이 크림은 자외선"}
        for gap, hits in (
            (0.2, [("C03", "자외선 차단")]),
            (1.0, [("C03", "자외선 차단")]),
            (1.01, []),
        ):
            line = {"start": 2.0 + gap, "end": 5.0, "text": "차단 기능이 있어요"}
            self.assertEqual(joined_hits(first, line, CRITERIA), hits, gap)
        self.assertEqual(joined_hits(None, first, CRITERIA), [])

    def test_some_words_match_only_at_the_start_of_a_spaced_word(self) -> None:
        """LC-49: '주인공인'은 '공인'이 아니다."""
        for text, want in (
            ("오늘의 주인공인 크림", []),
            ("성공인가요", []),
            ("자외선 차단 지수가 오십이고 기능성 심사를", ["C03"]),
            ("주인공인 크림은 공인 제품", ["C06"]),
            ("정부 공인 기관", ["C06"]),
            ("공인된 제품", ["C06"]),
            ("국가공인 제품", ["C06"]),
            ("정부공인 제품", ["C06"]),
            ("고기능성 원료", ["C05"]),
            ("피부재생", ["C02"]),
            ("국내최고", ["C07"]),
            ('"공인" 받은 제품', ["C06"]),
            ("‘고기능성’ 원료", ["C05"]),
            ("(공인 기관)", ["C06"]),
            ('"주인공인" 크림', []),
        ):
            got = [c for c, _ in rule_hits(text, CRITERIA)]
            self.assertEqual(list(dict.fromkeys(got)), want, text)

    def test_start_of_word_over_two_lines(self) -> None:
        for a, b, want in (
            ("오늘의 주인공", "인 크림", []),
            ("오십이고", "기능성 심사", []),
            ("정부 공", "인 기관", [("C06", "공인"), ("C06", "정부공인")]),
            ("공", "인 기관", [("C06", "공인")]),
            ("이 고", "기능성 크림", [("C05", "고기능성")]),
            ("국가공", "인 제품", [("C06", "국가공인")]),
            ("피부재", "생 크림", [("C02", "재생")]),
            ('"공', '인" 기관', [("C06", "공인")]),
            ('"주인공', '인" 크림', []),
        ):
            first = {"start": 0.0, "end": 1.0, "text": a}
            line = {"start": 1.2, "end": 2.0, "text": b}
            self.assertEqual(joined_hits(first, line, CRITERIA), want, (a, b))

    def test_words_marked_for_the_start_are_rule_words(self) -> None:
        marked = {c["id"]: c.get("rule_words_at_start", []) for c in CRITERIA}
        self.assertEqual(
            {k: v for k, v in marked.items() if v}, {"C05": ["고기능성"], "C06": ["공인"]}
        )
        for c in CRITERIA:
            self.assertLessEqual(set(marked[c["id"]]), set(c["rule_words"]))


class JudgeTest(unittest.TestCase):
    def status(self, result: CallResult) -> str:
        return judge(UTTERANCE, Fixed(result), CRITERIA)[1]

    def test_valid_reply(self) -> None:
        self.assertEqual(self.status(reply()), VALID)
        self.assertEqual(self.status(reply(violation_candidate=False, criterion_ids=[])), VALID)

    def test_broken_or_inconsistent_reply_is_invalid(self) -> None:
        for bad in (
            CallResult(OK, '{"utterance_id": "U1", "viol'),
            CallResult(OK, "[]"),
            reply(criterion_ids=["C99"]),
            reply(criterion_ids=[["C01"]]),
            reply(criterion_ids=[]),
            reply(violation_candidate="true"),
            reply(utterance_id="U2"),
            reply(explanation=None),
        ):
            self.assertEqual(self.status(bad), INVALID, bad.text)

    def test_failed_call_is_not_judged(self) -> None:
        for status in (TIMEOUT, UNREACHABLE):
            self.assertEqual(self.status(CallResult(status, detail="실패")), NOT_JUDGED)

    def test_mock_client_follows_the_same_format(self) -> None:
        utterance = {"id": "U1", "text": "아토피가 치료돼요"}
        _, status, data, _ = judge(utterance, MockClient(CRITERIA), CRITERIA)
        self.assertEqual((status, data and data["criterion_ids"]), (VALID, ["C01"]))

    def test_ollama_errors_become_statuses(self) -> None:
        client = OllamaClient(timeout=0.01)
        for error, status in (
            (socket.timeout(), TIMEOUT),
            (urllib.error.URLError(ConnectionRefusedError()), UNREACHABLE),
            (urllib.error.HTTPError("u", 404, "not found", None, None), UNREACHABLE),
            (http.client.RemoteDisconnected("closed"), UNREACHABLE),
            (http.client.IncompleteRead(b""), UNREACHABLE),
        ):
            with mock.patch("urllib.request.urlopen", side_effect=error):
                self.assertEqual(client.complete("p", UTTERANCE).status, status)


if __name__ == "__main__":
    unittest.main()
