"""AI 엔진의 실행 환경(LC-44, LC-47)과 이벤트 형식 v0(LC-45). Redis와 외부 AI를 부르지 않는다."""

import copy
import datetime as dt
import json
import re
import sys
import tomllib
import unittest
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from app import events, main, resources
from app.judge import rule_hits

ROOT = Path(__file__).resolve().parents[2]
ENGINE = ROOT / "ai-engine"
DOC = ROOT / "docs/api/ai-engine-v0.md"
EXAMPLES = sorted((events.SCHEMAS / "examples").glob("*.json"))
CRITERIA = resources.load("criteria.json")
MODELS = {"judgment": events.Judgment, "engine-status": events.EngineStatus}
PINNED = (
    ".python-version",
    "ai-engine/pyproject.toml",
    "ai-engine/Dockerfile",
    ".github/workflows/ci.yml",
)


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def versions(files: dict[str, str]) -> dict[str, str | None]:
    """파일마다 정한 Python 버전. 버전을 찾지 못하면 None."""
    ci = files[".github/workflows/ci.yml"]
    base = files[".python-version"].strip()
    project = files["ai-engine/pyproject.toml"]
    low, high = re.findall(r'^requires-python = ">=3\.(\d+),<3\.(\d+)"$', project, re.M)[0]
    image = re.findall(r"^FROM (\S+)", files["ai-engine/Dockerfile"], re.M)
    return {
        ".python-version": base,
        "pyproject.toml": f"3.{low}" if int(high) == int(low) + 1 else None,
        "ruff": "3.12" if 'target-version = "py312"' in project else None,
        "Dockerfile": image[0].removeprefix("python:").removesuffix("-slim")
        if len(image) == 1
        else None,
        "ci.yml": base
        if re.findall(r"^\s*python-version.*$", ci, re.M)
        == ["          python-version-file: .python-version"]
        else None,
    }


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


class Python312(unittest.TestCase):
    def setUp(self) -> None:
        self.files = {name: read(ROOT / name) for name in PINNED}

    def test_every_place_uses_the_same_version(self) -> None:
        self.assertEqual(set(versions(self.files).values()), {"3.12"})
        self.assertEqual(
            "%d.%d" % sys.version_info[:2], "3.12", "테스트를 Python 3.12로 돌려야 한다"
        )

    def test_changing_any_one_place_is_caught(self) -> None:
        for name in PINNED:
            changed = self.files | {
                name: self.files[name]
                .replace("3.12", "3.13")
                .replace("python-version-file: .python-version", 'python-version: "3.13"')
            }
            self.assertNotEqual(changed, self.files, name)
            self.assertGreater(len(set(versions(changed).values())), 1, name)
        project = "ai-engine/pyproject.toml"
        for old, new in (("<3.13", "<3.14"), ("py312", "py313")):
            changed = self.files | {project: self.files[project].replace(old, new)}
            self.assertGreater(len(set(versions(changed).values())), 1, new)

    def test_requirements_are_exact(self) -> None:
        lines = [
            x for x in read(ENGINE / "requirements.txt").splitlines() if x and not x.startswith("#")
        ]
        self.assertTrue(all(re.match(r"[\w-]+==[\d.]+( ;.*)?$", x) for x in lines), lines)

    def test_secrets_stay_out_of_git_and_the_image(self) -> None:
        self.assertIn(".env\n", read(ROOT / ".gitignore"))
        ignore = read(ENGINE / ".dockerignore").splitlines()
        self.assertEqual(
            [x for x in ignore if not x.startswith("#")],
            ["*", "!requirements.txt", "!app/", "**/__pycache__", "**/.env*"],
        )
        self.assertTrue(
            all(
                x.endswith("=")
                for x in read(ROOT / ".env.example").splitlines()
                if not x.startswith("#")
            )
        )
        compose = read(ROOT / "docker-compose.yml")
        self.assertEqual(re.findall(r'ports: \["([\d.]+):', compose), ["127.0.0.1"] * 2)
        self.assertEqual(compose.count("ports:"), 2)

    def test_team_layout(self) -> None:
        """LC-47: 헬스 주소와 내용, 환경변수 이름, 패키지 목록은 한 곳, lc/를 부르지 않음."""
        payload = main.build_health_payload()
        self.assertEqual((payload["status"], payload["service"]), ("ok", "ai-engine"))
        self.assertEqual(payload["python"], "%d.%d.%d" % sys.version_info[:3])
        paths = {r.path for r in main.app.routes if r.endpoint is main.build_health_payload}
        self.assertEqual(paths, {"/health", "/stt-health"})
        compose = read(ROOT / "docker-compose.yml")
        for word in ("AI_ENGINE_PORT: 8000", "REDIS_HOST: redis", "REDIS_PORT: 6379", '"Egx"'):
            self.assertIn(word, compose)
        project = tomllib.loads(read(ENGINE / "pyproject.toml"))
        self.assertEqual(project["project"]["dynamic"], ["dependencies"])
        source = project["tool"]["setuptools"]["dynamic"]["dependencies"]
        self.assertEqual(source, {"file": ["requirements.txt"]})
        self.assertNotIn("ruff", read(ENGINE / "requirements.txt"))
        self.assertNotIn("requirements-dev", read(ENGINE / "Dockerfile"))
        for path in ENGINE.rglob("*.py"):
            self.assertNotRegex(read(path), r"(?m)^\s*(from|import) lc\b", path.name)
            if path.parent.name == "app" and path.name != "__init__.py":
                self.assertFalse((ROOT / "lc" / path.name).exists(), f"두 벌: {path.name}")


class Contract(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.schemas = {
            name: json.loads(read(events.SCHEMAS / f"{name}.schema.json")) for name in MODELS
        }
        cls.examples = {p.stem: json.loads(read(p)) for p in EXAMPLES}

    def kind(self, name: str) -> str:
        return next(k for k in MODELS if name.startswith(k))

    def both(self, name: str, payload: dict[str, Any]) -> tuple[bool, bool]:
        """(엔진이 받아들이는가, 스키마가 받아들이는가)"""
        kind = self.kind(name)
        try:
            MODELS[kind].model_validate_json(json.dumps(payload))
            engine = True
        except ValidationError:
            engine = False
        return engine, valid(payload, self.schemas[kind], self.schemas[kind])

    def test_schema_files_are_current(self) -> None:
        for name, text in events.schemas().items():
            self.assertEqual(
                read(events.SCHEMAS / name), text, "python -m app.events로 다시 만든다"
            )

    def test_examples_pass(self) -> None:
        for name, payload in self.examples.items():
            self.assertEqual(self.both(name, payload), (True, True), name)
        got = {
            (p.get("stage"), p.get("verdict"), p.get("mode"), p.get("phase"))
            for p in self.examples.values()
        }
        self.assertLessEqual(
            {
                ("RULE", "VIOLATION_CANDIDATE", None, None),
                ("LLM", "VIOLATION_CANDIDATE", None, None),
                ("LLM", "CLEAR", None, None),
                ("LLM", "UNJUDGED", None, None),
                (None, None, "RULE_LLM", "STARTED"),
                (None, None, "RULE_ONLY", "CHANGED"),
                (None, None, "NOT_ANALYZING", "CHANGED"),
                (None, None, "RULE_LLM", "ENDED"),
            },
            got,
        )

    def test_wrong_payloads_are_rejected_by_engine_and_schema(self) -> None:
        rule, clear, unjudged = "judgment-rule", "judgment-llm-clear", "judgment-llm-unjudged"
        for name, change in (
            (rule, {"spokenAt": "2027-01-05T20:00:00+09:00"}),
            (rule, {"spokenAt": None}),
            (rule, {"extra": 1}),
            (rule, {"schemaVersion": "1"}),
            (rule, {"utteranceId": "2"}),
            (rule, {"utteranceId": -1, "eventId": "session-1:-1:RULE"}),
            (rule, {"broadcastId": ""}),
            (rule, {"alternative": "촉촉한 크림"}),
            (rule, {"violations": []}),
            (rule, {"verdict": "CLEAR", "violations": []}),
            (rule, {"stage": "LLM", "eventId": "session-1:12400:LLM"}),
            (clear, {"violations": self.examples["judgment-llm-candidate"]["violations"]}),
            (clear, {"classifier": {"status": "NOT_CONNECTED", "score": 0.2}}),
            (clear, {"stage": "CLASSIFIER", "eventId": "session-1:3000:CLASSIFIER"}),
            (unjudged, {"reason": "모름"}),
            ("engine-status-started", {"mode": "RULE_ONLY"}),
            ("engine-status-rule-only", {"mode": "RULE_LLM"}),
            ("engine-status-gap-open", {"mode": "RULE_LLM"}),
            ("engine-status-gap-open", {"mode": "RULE_ONLY"}),
            ("engine-status-gap-open", {"gap": {"startAt": None, "endAt": None}}),
        ):
            self.assertEqual(
                self.both(name, self.examples[name] | change), (False, False), (name, change)
            )
        for name, payload in self.examples.items():
            for key in payload:
                less = {k: v for k, v in payload.items() if k != key}
                self.assertFalse(self.both(name, less)[1], (name, key))

    def test_classifier_can_be_connected_later(self) -> None:
        clear = self.examples["judgment-llm-clear"]
        ok = {
            "stage": "CLASSIFIER",
            "eventId": "session-1:3000:CLASSIFIER",
            "classifier": {"status": "OK", "score": 0.1},
        }
        self.assertEqual(self.both("judgment", clear | ok), (True, True))
        self.assertEqual(
            self.both("judgment", clear | {"classifier": {"status": "UNAVAILABLE", "score": None}}),
            (True, True),
        )

    def test_first_word_at_zero_is_accepted(self) -> None:
        first = {"utteranceId": 0, "eventId": "session-1:0:RULE"}
        self.assertEqual(
            self.both("judgment", self.examples["judgment-rule"] | first), (True, True)
        )

    def test_engine_rejects_what_the_schema_cannot_say(self) -> None:
        rule, gap = self.examples["judgment-rule"], self.examples["engine-status-gap-closed"]
        for name, payload in (
            ("judgment", rule | {"spokenEndAt": "2027-01-05T10:00:00.000Z"}),
            ("judgment", rule | {"eventId": "x"}),
            ("judgment", rule | {"judgedAt": "2027-02-30T11:00:00.000Z"}),
            ("engine-status", gap | {"eventId": "session-1:STATUS:1"}),
            ("engine-status", gap | {"sessionId": "session-2"}),
            (
                "engine-status",
                gap | {"gap": {"startAt": gap["gap"]["endAt"], "endAt": gap["gap"]["startAt"]}},
            ),
        ):
            self.assertFalse(self.both(name, payload)[0], payload)

    def test_document_lists_the_same_fields(self) -> None:
        text = read(DOC)
        self.assertTrue(text.startswith("**팀 합의 전 제안이다."))
        tables = [
            set(re.findall(r"^\| `(\w+)` \|", t, re.M))
            for t in re.findall(r"^\| 필드 \| 형식 \| 뜻 \|\n(?:\|.*\n)+", text, re.M)
        ]
        j, s = self.schemas["judgment"], self.schemas["engine-status"]
        want = [
            j,
            j["$defs"]["Violation"],
            j["$defs"]["Classifier"],
            s,
            s["$defs"]["Components"],
            s["$defs"]["Gap"],
        ]
        self.assertEqual(tables, [set(x["properties"]) for x in want])
        for value in re.findall(r'"enum": (\[[^\]]*\])', json.dumps([j, s], ensure_ascii=False)):
            for word in json.loads(value):
                self.assertIn(f"`{word}`", text)
        self.assertEqual(
            {f"ai-engine-v0/examples/{p.name}" for p in EXAMPLES},
            set(re.findall(r"\((ai-engine-v0/examples/[^)]+)\)", text)),
        )

    def test_document_maps_criteria_the_same_way(self) -> None:
        rows = re.findall(r"^\| (C0\d[^|]*)\| `(\w+)` \| `(\w+)` \|$", read(DOC), re.M)
        doc = {
            cid: (kind, severity)
            for ids, kind, severity in rows
            for cid in re.findall(r"C\d\d", ids)
        }
        self.assertEqual(doc, events.VIOLATION_TYPES)
        self.assertEqual(set(doc), {c["id"] for c in CRITERIA["criteria"]})


class Build(unittest.TestCase):
    def test_one_violation_per_criterion(self) -> None:
        got = events.violations(
            CRITERIA, rule_hits("아토피 치료에 최고인 크림이에요.", CRITERIA["criteria"])
        )
        self.assertEqual(
            [(v.criterionId, v.violationType, v.severity, v.matchedWords) for v in got],
            [
                ("C01", "EFFICACY_EXAGGERATION", "HIGH", ["치료", "아토피"]),
                ("C07", "UNSUPPORTED_SUPERLATIVE", "MEDIUM", ["최고"]),
            ],
        )
        self.assertEqual(
            [v.matchedWords for v in events.violations(CRITERIA, [("C06", None)])], [[]]
        )

    def test_rule_version_follows_the_list(self) -> None:
        changed = copy.deepcopy(CRITERIA)
        changed["criteria"][0]["rule_words"].append("새 단어")
        self.assertEqual(
            events.rule_version(CRITERIA), events.rule_version(copy.deepcopy(CRITERIA))
        )
        self.assertNotEqual(events.rule_version(CRITERIA), events.rule_version(changed))

    def test_time_is_utc_milliseconds(self) -> None:
        kst = dt.timezone(dt.timedelta(hours=9))
        self.assertEqual(
            events.utc(dt.datetime(2027, 1, 5, 20, 0, 1, 234567, kst)), "2027-01-05T11:00:01.234Z"
        )
        with self.assertRaises(ValueError):
            events.utc(dt.datetime(2027, 1, 5))

    def test_utterance_id_is_the_position_in_milliseconds(self) -> None:
        self.assertEqual([events.utterance_id(s, None) for s in (0, 12.4, 4.35)], [0, 12400, 4350])
        for n in range(200_000):  # 순번 × 0.1초가 부동소수점 때문에 1ms 작아지지 않는다
            if events.utterance_id(n * 0.1, None) != n * 100:
                self.fail(n)
        self.assertEqual(events.utterance_id(12.4, 3000), 12400)
        self.assertEqual(events.utterance_id(12.4, 12399), 12400)
        self.assertEqual(events.utterance_id(12.4, 12400), 12401)
        self.assertEqual(events.utterance_id(12.4, 13000), 13001)

    def test_ids_do_not_repeat_after_a_restart(self) -> None:
        """두 번째 서버는 앞 번호를 모른다(last=None). 순번이 이어지면 소리의 위치가 앞선다."""

        def serve(first_piece: int, starts: list[float]) -> list[str]:
            last, out = None, []
            for start in starts:
                last = events.utterance_id(first_piece * 0.1 + start, last)
                out.append(events.judgment_id("session-1", last, "LLM"))
            return [*out, events.status_id("session-1")]

        before = serve(0, [0.0, 0.0, 3.2, 12.3999])  # 12.4초까지 받고 꺼졌다
        after = serve(124, [0.0, 0.0, 3.2])
        self.assertEqual(len(set(before + after)), len(before + after), before + after)

    def test_status_id_is_made_once(self) -> None:
        payload = json.loads(read(events.SCHEMAS / "examples/engine-status-started.json"))
        ids = {events.status_id("a:1") for _ in range(1000)}
        self.assertEqual(len(ids), 1000)
        event = events.EngineStatus(**payload | {"sessionId": "a:1", "eventId": ids.pop()})
        self.assertEqual(events.entry(event), events.entry(event))  # 다시 보내도 같다

    def test_example_ids_follow_the_first_sound(self) -> None:
        first = dt.datetime(2027, 1, 5, 11, 0, tzinfo=dt.UTC)
        for path in (events.SCHEMAS / "examples").glob("judgment-*.json"):
            e = json.loads(read(path))
            at = first + dt.timedelta(milliseconds=e["utteranceId"])
            self.assertEqual(events.utc(at), e["spokenAt"], path.name)

    def test_stream_entry(self) -> None:
        event = events.Judgment.model_validate_json(
            read(events.SCHEMAS / "examples/judgment-rule.json")
        )
        got = events.entry(event)
        self.assertEqual((set(got), got["type"]), ({"type", "payload"}, "JUDGMENT"))
        self.assertEqual(
            json.loads(got["payload"]),
            json.loads(read(events.SCHEMAS / "examples/judgment-rule.json")),
        )


if __name__ == "__main__":
    unittest.main()
