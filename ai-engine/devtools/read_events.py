"""소비자 그룹으로 이벤트를 읽어 스키마와 맞춰 본다(LC-46). 백엔드의 자리를 대신한다.

    python -m devtools.read_events --mock          # ai-engine/에서. Ctrl+C나 --seconds로 끝낸다

자막은 화면에 적지 않는다.
틀린 이벤트, 겹친 eventId, LLM으로 두 번 간 줄이 있으면 종료 코드가 1이다.
지연은 말이 끝난 때(spokenEndAt)부터 이 도구가 받은 때까지다.
음성을 보내는 것과 같은 PC에서 재야 맞다.
"""

import argparse
import collections
import datetime as dt
import json
import math
import os
import re
import sys
import time
from typing import Any

from redis import Redis, ResponseError

from app.events import SCHEMAS, STREAM

FILES = {"JUDGMENT": "judgment", "ENGINE_STATUS": "engine-status"}


def valid(value: object, schema: dict[str, Any], root: dict[str, Any]) -> bool:
    """우리 스키마가 쓰는 만큼만 아는 JSON Schema 검사기. 모르는 낱말이 나오면 멈춘다."""
    known = {"$schema", "$defs", "title", "description", "default"}
    is_a = {
        "object": dict,
        "array": list,
        "string": str,
        "number": (int, float),
        "integer": int,
        "null": type(None),
    }
    has, ok = lambda key, kind: key in schema and isinstance(value, kind), []
    for key, arg in schema.items():
        if key in known or key in ("then", "else"):
            continue
        elif key == "$ref":
            ok.append(valid(value, root["$defs"][arg.removeprefix("#/$defs/")], root))
        elif key == "allOf":
            ok += [valid(value, s, root) for s in arg]
        elif key == "anyOf":
            ok.append(any(valid(value, s, root) for s in arg))
        elif key == "if":
            ok.append(
                valid(value, schema.get("then" if valid(value, arg, root) else "else", {}), root)
            )
        elif key == "type":
            ok.append(isinstance(value, is_a[arg]) and not isinstance(value, bool))
        elif key == "const":
            ok.append(value == arg)
        elif key == "enum":
            ok.append(value in arg)
        elif key == "properties":
            ok += [
                valid(value[k], s, root) for k, s in arg.items() if has(key, dict) and k in value
            ]
        elif key == "required":
            ok.append(not has(key, dict) or all(k in value for k in arg))
        elif key == "additionalProperties" and arg is False:
            ok.append(not has(key, dict) or set(value) <= set(schema["properties"]))
        elif key == "items":
            ok += [valid(v, arg, root) for v in value] if has(key, list) else []
        elif key in ("minItems", "maxItems"):
            ok.append(
                not has(key, list)
                or (len(value) >= arg if key == "minItems" else len(value) <= arg)
            )
        elif key == "minLength":
            ok.append(not has(key, str) or len(value) >= arg)
        elif key == "pattern":
            ok.append(not has(key, str) or bool(re.search(arg, value)))
        elif key in ("minimum", "maximum"):
            ok.append(
                not has(key, (int, float)) or (value >= arg if key == "minimum" else value <= arg)
            )
        else:
            raise AssertionError(f"검사기가 모르는 낱말: {key}")
    return all(ok)


def p(values: list[float], q: float) -> float:
    """nearest-rank 백분위."""
    return sorted(values)[math.ceil(len(values) * q) - 1]


class Reader:
    def __init__(self) -> None:
        self.schemas = {
            kind: json.loads((SCHEMAS / f"{name}.schema.json").read_text("utf-8"))
            for kind, name in FILES.items()
        }
        self.seen: collections.Counter[str] = collections.Counter()
        self.kinds: collections.Counter[str] = collections.Counter()
        self.wrong = 0
        self.judged: collections.Counter[tuple[str, int]] = collections.Counter()  # LLM에 간 줄
        self.ruled: set[tuple[str, int]] = set()
        self.delays: dict[str, list[float]] = {}

    def take(self, item: dict[str, str], now: dt.datetime) -> str:
        """이벤트 하나를 확인하고 화면에 적을 한 줄을 돌려준다."""
        schema = self.schemas.get(item.get("type", ""))
        try:
            e = json.loads(item["payload"])
            ok = schema is not None and valid(e, schema, schema)
        except (KeyError, ValueError):
            ok = False
        if not ok:
            self.wrong += 1
            return "형식이 틀린 이벤트"
        again = " (겹침)" if self.seen[e["eventId"]] else ""
        self.seen[e["eventId"]] += 1
        if item["type"] == "ENGINE_STATUS":
            what = f"{e['phase']} {e['mode']} gap={e['gap']}"
            self.kinds[e["phase"]] += 1
        else:
            end = dt.datetime.fromisoformat(e["spokenEndAt"])
            delay = (now - end).total_seconds()
            what = f"{e['verdict']} 상품={e['productId']} {delay:.2f}초"
            self.kinds[f"{e['stage']} {e['verdict']}"] += 1
            lines = [(e["sessionId"], i) for i in e["lineIds"]]
            if e["stage"] == "RULE":
                self.ruled.update(lines)
            elif not again:
                self.judged.update(lines)
            if e["verdict"] != "UNJUDGED":
                self.delays.setdefault(e["stage"], []).append(delay)
        return f"{e['eventId']} {what}{again}"

    def summary(self) -> str:
        total, repeated = sum(self.seen.values()), sum(n - 1 for n in self.seen.values())
        lines = [
            f"이벤트 {total}개, 형식이 틀린 것 {self.wrong}개, 겹친 것 {repeated}개",
            f"LLM에 간 줄 {len(self.judged)}개, 두 번 간 줄 {self.twice()}개, "
            f"LLM 결과와 묶이지 않은 규칙 경고 {len(self.ruled - set(self.judged))}개",
            *(f"  {k}: {n}" for k, n in sorted(self.kinds.items())),
            *(
                f"  말 끝 → {k} 이벤트: p50 {p(v, 0.5):.2f}초, p95 {p(v, 0.95):.2f}초 ({len(v)}개)"
                for k, v in sorted(self.delays.items())
            ),
        ]
        return "\n".join(lines)

    def twice(self) -> int:
        return sum(n > 1 for n in self.judged.values())

    def bad(self) -> bool:
        return bool(self.wrong or self.twice()) or any(n > 1 for n in self.seen.values())


def read(redis: Redis, args: argparse.Namespace, reader: Reader) -> None:
    stream = STREAM + (":mock" if args.mock else "")
    try:
        redis.xgroup_create(stream, args.group, id="0", mkstream=True)
    except ResponseError as e:
        if "BUSYGROUP" not in str(e):  # 이미 있는 그룹이면 이어서 읽는다
            raise
    end = time.monotonic() + args.seconds if args.seconds else math.inf
    while time.monotonic() < end:
        got: Any = redis.xreadgroup(args.group, "read_events", {stream: ">"}, count=100, block=500)
        now = dt.datetime.now(dt.UTC)
        for _, items in got or []:
            for item_id, item in items:
                print(reader.take(item, now), flush=True)
                redis.xack(stream, args.group, item_id)


def main() -> int:
    ap = argparse.ArgumentParser(description="이벤트를 읽어 스키마와 맞춰 본다")
    ap.add_argument("--mock", action="store_true", help="모의 스트림을 읽는다")
    ap.add_argument("--group", default="read-events", help="소비자 그룹. 새 이름이면 처음부터")
    ap.add_argument("--seconds", type=float, default=0, help="이만큼 읽고 끝낸다. 0이면 계속")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=int(os.environ.get("REDIS_PORT") or 6379))
    args = ap.parse_args()
    reader = Reader()
    try:
        read(Redis(args.host, args.port, decode_responses=True, socket_timeout=5), args, reader)
    except KeyboardInterrupt:
        print("멈춤")
    print(reader.summary())
    return int(reader.bad() or not reader.seen)


if __name__ == "__main__":
    sys.exit(main())
