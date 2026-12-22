"""AI 엔진 → 백엔드 이벤트 형식 v0(LC-45, 팀 합의 전 제안).

형식이 바뀌면 이 파일을 고치고 스키마를 다시 만든다:

    python -m app.events        # docs/api/ai-engine-v0/*.schema.json (ai-engine/에서 실행)

필드의 뜻은 docs/api/ai-engine-v0.md에 있다. 필드 이름은 백엔드가 받는 JSON 그대로 쓴다.
"""

import datetime as dt
import hashlib
import json
import re
import uuid
from collections.abc import Iterable
from pathlib import Path
from typing import Annotated, Any, ClassVar, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

STREAM, MAXLEN = "stream:analysis:results", 10_000
SCHEMAS = Path(__file__).resolve().parents[2] / "docs/api/ai-engine-v0"
UNJUDGED_REASONS = ("시간 초과", "오류", "한도")

# 기준 ID → (violationType, severity). C06은 6종에 맞는 자리가 없어 임시로 넣었다
VIOLATION_TYPES = {
    **dict.fromkeys(("C01", "C02", "C03", "C04", "C05"), ("EFFICACY_EXAGGERATION", "HIGH")),
    **dict.fromkeys(("C06", "C07"), ("UNSUPPORTED_SUPERLATIVE", "MEDIUM")),
}


def utc(t: dt.datetime) -> str:
    """시간대가 있는 datetime → "2026-12-22T01:02:03.456Z"."""
    if t.tzinfo is None:
        raise ValueError("시간대가 없는 시각")
    return t.astimezone(dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _real_time(s: str) -> str:
    dt.datetime.fromisoformat(s)  # 2월 30일 같은 값을 거른다
    return s


Text = Annotated[str, Field(min_length=1)]
Time = Annotated[
    str,
    Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z$"),
    AfterValidator(_real_time),
]
UtteranceId = Annotated[int, Field(ge=0)]
State = Literal["OK", "UNAVAILABLE"]
ClassifierState = Literal["NOT_CONNECTED", "OK", "UNAVAILABLE"]


def when(
    field: str, value: str, then: dict[str, Any], other: dict[str, Any] | None = None
) -> dict[str, Any]:
    """스키마의 조건: field가 value면 then, 아니면 other를 지켜야 한다.

    아래 validator의 조건과 같아야 하며 테스트가 둘을 견준다.
    """
    rule = {"if": {"properties": {field: {"const": value}}}, "then": {"properties": then}}
    return rule | ({"else": {"properties": other}} if other else {})


def _words(**k: int) -> dict[str, Any]:
    return {"items": {"properties": {"matchedWords": k}}}


def _components(**k: str) -> dict[str, Any]:
    return {"components": {"properties": {n: {"const": v} for n, v in k.items()}}}


class Model(BaseModel):
    # 기본값이 있는 필드도 늘 보내므로 스키마에서 필수로 적는다
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        json_schema_serialization_defaults_required=True,
        field_title_generator=lambda name, _: name,
    )


class Violation(Model):
    violationType: Literal[
        "EFFICACY_EXAGGERATION",
        "UNSUPPORTED_SUPERLATIVE",
        "TESTIMONIAL_EFFICACY",
        "SPEC_MISMATCH",
        "ABUSE",
        "CONDITION_OMITTED",
    ]
    severity: Literal["HIGH", "MEDIUM"]
    criterionId: Text
    criterionName: Text
    source: list[Text]
    matchedWords: list[Text]


class Classifier(Model):
    status: ClassifierState = "NOT_CONNECTED"
    score: Annotated[float, Field(ge=0, le=1)] | None = None


class Judgment(Model):
    TYPE: ClassVar = "JUDGMENT"
    model_config = ConfigDict(
        json_schema_extra={
            "allOf": [
                when(
                    "verdict",
                    "VIOLATION_CANDIDATE",
                    {"violations": {"minItems": 1}},
                    {"violations": {"maxItems": 0}},
                ),
                when(
                    "verdict",
                    "UNJUDGED",
                    {"stage": {"const": "LLM"}, "reason": {"enum": list(UNJUDGED_REASONS)}},
                ),
                when(
                    "stage",
                    "RULE",
                    {
                        "verdict": {"const": "VIOLATION_CANDIDATE"},
                        "violations": _words(minItems=1),
                        "lineIds": {"maxItems": 1},
                    },
                    {"violations": _words(maxItems=0)},
                ),
                when(
                    "stage",
                    "CLASSIFIER",
                    {
                        "verdict": {"const": "CLEAR"},
                        "classifier": {"properties": {"score": {"type": "number"}}},
                    },
                ),
                {
                    "properties": {
                        "classifier": when("status", "OK", {}, {"score": {"type": "null"}})
                    }
                },
            ]
        }
    )

    schemaVersion: Literal["0"] = "0"
    eventId: Text
    broadcastId: Text
    sessionId: Text
    productId: Text | None
    utteranceId: UtteranceId
    lineIds: Annotated[list[UtteranceId], Field(min_length=1)]
    spokenAt: Time
    spokenEndAt: Time
    transcript: Text
    stage: Literal["RULE", "CLASSIFIER", "LLM"]
    verdict: Literal["VIOLATION_CANDIDATE", "CLEAR", "UNJUDGED"]
    violations: list[Violation]
    reason: str
    alternative: None = None
    ruleVersion: Text
    classifier: Classifier = Classifier()
    judgedAt: Time

    @model_validator(mode="after")
    def _check(self) -> Self:
        found, c = self.verdict == "VIOLATION_CANDIDATE", self.classifier
        ok = {
            "eventId": self.eventId == judgment_id(self.sessionId, self.utteranceId, self.stage),
            "lineIds": self.lineIds == sorted(set(self.lineIds))
            and self.lineIds[0] == self.utteranceId
            and (self.stage != "RULE" or len(self.lineIds) == 1),
            "발언 시각": self.spokenAt <= self.spokenEndAt,
            "violations": found == bool(self.violations),
            "matchedWords": all(
                bool(v.matchedWords) == (self.stage == "RULE") for v in self.violations
            ),
            "UNJUDGED": self.verdict != "UNJUDGED"
            or self.stage == "LLM"
            and self.reason in UNJUDGED_REASONS,
            "RULE": self.stage != "RULE" or found,
            "CLASSIFIER": self.stage != "CLASSIFIER"
            or self.verdict == "CLEAR"
            and c.score is not None,
            "classifier": c.score is None or c.status == "OK",
        }
        if bad := [k for k, v in ok.items() if not v]:
            raise ValueError(f"맞지 않는 값: {', '.join(bad)}")
        return self


class Components(Model):
    stt: State
    llm: State
    classifier: ClassifierState = "NOT_CONNECTED"


class Gap(Model):
    startAt: Time
    endAt: Time | None


class EngineStatus(Model):
    TYPE: ClassVar = "ENGINE_STATUS"
    model_config = ConfigDict(
        json_schema_extra={
            "allOf": [
                when("mode", "RULE_LLM", _components(stt="OK", llm="OK")),
                when("mode", "RULE_ONLY", _components(stt="OK", llm="UNAVAILABLE")),
                when("mode", "NOT_ANALYZING", _components(stt="UNAVAILABLE")),
            ]
        }
    )

    schemaVersion: Literal["0"] = "0"
    eventId: Text
    broadcastId: Text
    sessionId: Text
    phase: Literal["STARTED", "CHANGED", "ENDED"]
    mode: Literal["RULE_LLM", "RULE_ONLY", "NOT_ANALYZING"]
    components: Components
    gap: Gap | None
    occurredAt: Time

    @model_validator(mode="after")
    def _check(self) -> Self:
        if not re.fullmatch(re.escape(self.sessionId) + ":STATUS:[0-9a-f]{32}", self.eventId):
            raise ValueError("eventId가 sessionId와 맞지 않는다")
        if self.mode != mode(self.components.stt, self.components.llm):
            raise ValueError("mode와 components가 맞지 않는다")
        if self.gap and self.gap.endAt and self.gap.endAt < self.gap.startAt:
            raise ValueError("gap의 끝이 시작보다 빠르다")
        return self


def utterance_id(start_s: float, last: int | None) -> int:
    """발언 번호: 방송의 첫 소리부터 발언 시작까지의 밀리초. last는 같은 연결의 앞 번호다.

    서버가 다시 켜져도 소리의 위치는 앞서므로 번호가 겹치지 않는다. 1ms보다 작은 값은 버린다:
    올리면 끊기기 직전의 발언이 다시 이은 뒤 첫 발언과 같은 번호가 될 수 있다.
    """
    ms = int(start_s * 1000 + 1e-6)  # 1e-6: 4.35초가 4349.999…로 계산되는 오차
    return ms if last is None else max(ms, last + 1)


def judgment_id(session: str, utterance: int, stage: str) -> str:
    """다시 만들어도 같은 값이라 백엔드가 중복을 거를 수 있다."""
    return f"{session}:{utterance}:{stage}"


def status_id(session: str) -> str:
    """이벤트를 만들 때 한 번만 부른다. 다시 보낼 때는 만들어 둔 이벤트를 그대로 보내 값이 같다.

    임의의 값이라 서버가 다시 켜지거나 시계가 뒤로 가도 앞의 것과 겹치지 않는다.
    """
    return f"{session}:STATUS:{uuid.uuid4().hex}"


def mode(stt: str, llm: str) -> str:
    return "NOT_ANALYZING" if stt != "OK" else "RULE_LLM" if llm == "OK" else "RULE_ONLY"


def rule_version(doc: dict[str, Any]) -> str:
    """criteria.json의 기준 목록이 바뀌면 달라지는 값."""
    return hashlib.sha256(
        json.dumps(doc["criteria"], ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()[:12]


def violations(doc: dict[str, Any], hits: Iterable[tuple[str, str | None]]) -> list[Violation]:
    """[(기준 ID, 걸린 단어 또는 None)] → 기준마다 하나.

    규칙은 judge.rule_hits의 결과를 그대로, LLM은 단어를 None으로 넣는다.
    """
    words: dict[str, list[str]] = {}
    for cid, word in hits:
        words.setdefault(cid, []).extend([word] if word else [])
    return [
        Violation(
            violationType=VIOLATION_TYPES[c["id"]][0],
            severity=VIOLATION_TYPES[c["id"]][1],
            criterionId=c["id"],
            criterionName=c["name"],
            source=[doc["sources"][s]["title"] for s in c["source"]],
            matchedWords=words[c["id"]],
        )
        for c in doc["criteria"]
        if c["id"] in words
    ]


def entry(event: Judgment | EngineStatus) -> dict[str, str]:
    """Redis Streams 항목 하나(XADD의 필드)."""
    return {"type": event.TYPE, "payload": event.model_dump_json()}


def schemas() -> dict[str, str]:
    """파일 이름 → 스키마 글."""
    out = {}
    for name, model in (("judgment", Judgment), ("engine-status", EngineStatus)):
        s = {"$schema": "https://json-schema.org/draft/2020-12/schema"} | model.model_json_schema(
            mode="serialization"
        )
        out[f"{name}.schema.json"] = json.dumps(s, ensure_ascii=False, indent=2) + "\n"
    return out


if __name__ == "__main__":
    for name, text in schemas().items():
        (SCHEMAS / name).write_text(text, encoding="utf-8", newline="\n")
        print(name)
