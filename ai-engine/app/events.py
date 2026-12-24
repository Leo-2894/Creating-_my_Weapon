"""AI 엔진 → 백엔드 이벤트 형식(LC-53): 팀의 앱 간 연동 계약 v0(팀 PR #83).

형식이 바뀌면 이 파일을 고치고 스키마를 다시 만든다:

    python -m app.events        # docs/api/ai-engine-v0/*.schema.json (ai-engine/에서 실행)

필드의 뜻은 docs/api/ai-engine-v0.md에 있다. 필드 이름은 백엔드가 받는 JSON 그대로 쓴다.
"""

import datetime as dt
import hashlib
import json
import uuid
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

STREAM, MAXLEN = "stream:analysis:results", 10_000
SCHEMAS = Path(__file__).resolve().parents[2] / "docs/api/ai-engine-v0"
SEVERITY = ("LOW", "MEDIUM", "HIGH")  # 높은 것이 뒤
# eventId를 만드는 고정값. 바꾸면 이미 보낸 이벤트와 같은 것인지 알 수 없게 된다
NAMESPACE = uuid.UUID("6f1b0c52-2c1e-5d0a-9a55-6d1f3f0f4283")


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
ViolationType = Literal[
    "MEDICAL_MISCONCEPTION",
    "EXPERIENCE_CLAIM",
    "UNSUPPORTED_SUPERLATIVE",
    "SPEC_MISMATCH",
    "PROFANITY_SLANDER",
    "CONDITION_OMITTED",
]
GapReason = Literal["AUDIO_LOST", "STT_DISCONNECTED", "RESULT_DROPPED"]


class Model(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, field_title_generator=lambda name, _: name
    )


class Judgment(Model):
    """STT_JUDGMENT_RESULT의 payload."""

    broadcastSessionId: Text
    utteranceId: Annotated[str, Field(pattern=r"^utt-.+-[0-9]+$")]
    productId: int | None
    spokenAt: Time
    judgedAt: Time
    stage: Literal["RULE", "CLASSIFIER", "LLM_RAG"]
    ruleVersion: Text
    criterionIds: Annotated[list[Text], Field(min_length=1)]
    violationTypes: Annotated[list[ViolationType], Field(min_length=1)]
    severity: Literal["LOW", "MEDIUM", "HIGH"]
    reviewRequired: bool
    utteranceText: Text
    reason: str
    lawRef: str
    alternative: str


class AnalysisGap(Model):
    """ANALYSIS_GAP의 payload."""

    broadcastSessionId: Text
    gapStartedAt: Time
    gapEndedAt: Time
    reason: GapReason

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.gapEndedAt <= self.gapStartedAt:
            raise ValueError("구간의 끝이 시작보다 늦지 않다")
        return self


class Envelope(Model):
    """Redis Streams 항목 하나. 다섯 필드가 모두 문자열이다."""

    eventId: Annotated[
        str, Field(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-5[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
    ]
    eventType: Literal["STT_JUDGMENT_RESULT", "ANALYSIS_GAP"]
    broadcastId: Text
    timestamp: Time
    payload: Text


@dataclass(frozen=True)
class Event:
    """보낼 이벤트. 다시 보내도 eventId와 payload는 그대로다."""

    id: str
    type: str
    broadcast: str
    payload: str
    # 보내지 못하고 버리면 백엔드에 알릴 구간. 이벤트에는 적지 않는다
    session: str = ""
    start: str = ""
    end: str = ""


def event_id(*parts: str) -> str:
    """같은 값으로 만들면 늘 같은 UUID다. 서버가 다시 켜져도 백엔드가 중복을 거를 수 있다."""
    return str(uuid.uuid5(NAMESPACE, json.dumps(parts)))


def judgment_event(broadcast: str, p: Judgment, *kind: str, start: str) -> Event:
    """kind: 같은 발언, 같은 단계에서 따로 보내는 결과를 구분한다. start: 발언이 시작한 시각."""
    made = event_id(broadcast, p.broadcastSessionId, p.utteranceId, p.stage, *kind)
    span = p.broadcastSessionId, start, p.spokenAt
    return Event(made, "STT_JUDGMENT_RESULT", broadcast, p.model_dump_json(), *span)


def gap_event(broadcast: str, p: AnalysisGap) -> Event:
    parts = [broadcast, p.broadcastSessionId, "ANALYSIS_GAP", p.gapStartedAt, p.reason]
    if p.reason == "RESULT_DROPPED":  # 시작이 같고 끝이 다른 구간을 뒤에 또 알릴 수 있다
        parts.append(p.gapEndedAt)
    span = p.broadcastSessionId, p.gapStartedAt, p.gapEndedAt
    return Event(event_id(*parts), "ANALYSIS_GAP", broadcast, p.model_dump_json(), *span)


def dropped_event(broadcast: str, session: str, start: str, end: str) -> Event:
    """버린 결과의 구간을 알리는 이벤트. 구간이나 방송 ID가 틀리면 오류를 낸다."""
    if start == end:  # 1ms보다 짧은 발언. 계약의 구간은 끝이 시작보다 늦어야 한다
        end = utc(dt.datetime.fromisoformat(end) + dt.timedelta(milliseconds=1))
    made = gap_event(
        broadcast,
        AnalysisGap(
            broadcastSessionId=session, gapStartedAt=start, gapEndedAt=end, reason="RESULT_DROPPED"
        ),
    )
    entry(made)
    return made


def entry(event: Event) -> dict[str, str]:
    """XADD의 필드. timestamp는 보내는 지금이다."""
    return Envelope(
        eventId=event.id,
        eventType=event.type,
        broadcastId=event.broadcast,
        timestamp=utc(dt.datetime.now(dt.UTC)),
        payload=event.payload,
    ).model_dump()


def why(e: Exception) -> object:
    """로그에 적을 오류의 까닭. 오류 글에는 받은 값이 들어 있어 틀린 필드와 종류만 적는다."""
    if isinstance(e, ValidationError):
        return [(d["loc"], d["type"]) for d in e.errors()]
    return type(e).__name__


def position_ms(start_s: float, last: int | None) -> int:
    """발언 번호의 숫자: 방송의 첫 소리부터 발언 시작까지의 밀리초. last는 같은 연결의 앞 번호다.

    서버가 다시 켜져도 소리의 위치는 앞서므로 번호가 겹치지 않는다. 1ms보다 작은 값은 버린다:
    올리면 끊기기 직전의 발언이 다시 이은 뒤 첫 발언과 같은 번호가 될 수 있다.
    """
    ms = int(start_s * 1000 + 1e-6)  # 1e-6: 4.35초가 4349.999…로 계산되는 오차
    return ms if last is None else max(ms, last + 1)


def rule_version(*docs: object) -> str:
    """기준 목록이나 부정·인용 말 목록이 바뀌면 달라지는 값."""
    return hashlib.sha256(
        json.dumps(docs, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()[:12]


def findings(criteria: list[dict[str, Any]], ids: Collection[str]) -> dict[str, Any]:
    """걸린 기준 → 이벤트에 적을 값. 기준이 여러 개면 심각도는 가장 높은 것이다.

    근거 조항과 대신 쓸 표현은 겹치지 않게 모두 잇는다. 확인하지 못해 비워 둔 조항은 뺀다.
    """
    got = [c for c in criteria if c["id"] in ids]
    return {
        "criterionIds": [c["id"] for c in got],
        "violationTypes": list(dict.fromkeys(c["violation_type"] for c in got)),
        "severity": max((c["severity"] for c in got), key=SEVERITY.index),
        "lawRef": " / ".join(dict.fromkeys(c["law_ref"] for c in got if c["law_ref"])),
        "alternative": " / ".join(dict.fromkeys(c["alternative"] for c in got)),
    }


def schemas() -> dict[str, str]:
    """파일 이름 → 스키마 글."""
    out = {}
    for name, model in (
        ("envelope", Envelope),
        ("stt-judgment-result", Judgment),
        ("analysis-gap", AnalysisGap),
    ):
        s = {"$schema": "https://json-schema.org/draft/2020-12/schema"} | model.model_json_schema()
        out[f"{name}.schema.json"] = json.dumps(s, ensure_ascii=False, indent=2) + "\n"
    return out


if __name__ == "__main__":
    for name, text in schemas().items():
        (SCHEMAS / name).write_text(text, encoding="utf-8", newline="\n")
        print(name)
