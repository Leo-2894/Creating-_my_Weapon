"""AI 엔진의 실행 환경(LC-44)과 이벤트 형식 v0(LC-45). Redis와 외부 AI를 부르지 않는다."""
import copy
import datetime as dt
import json
import re
import sys
import unittest
from pathlib import Path

from pydantic import ValidationError

from engine import events
from lc.judge import rule_hits

ROOT = Path(__file__).resolve().parent.parent
DOC = ROOT / "docs/api/ai-engine-v0.md"
EXAMPLES = sorted((events.SCHEMAS / "examples").glob("*.json"))
CRITERIA = json.loads((ROOT / "lc/data/criteria.json").read_text(encoding="utf-8"))
MODELS = {"judgment": events.Judgment, "engine-status": events.EngineStatus}
PINNED = (".python-version", "pyproject.toml", "Dockerfile", ".github/workflows/ci.yml")


def read(path):
    return path.read_text(encoding="utf-8")


def versions(files):
    """파일마다 정한 Python 버전. 버전을 찾지 못하면 None."""
    ci = files[".github/workflows/ci.yml"]
    base = files[".python-version"].strip()
    project = re.findall(r'^requires-python = "==(\d+\.\d+)\.\*"$', files["pyproject.toml"], re.M)
    image = re.findall(r"^FROM (\S+)", files["Dockerfile"], re.M)
    return {
        ".python-version": base,
        "pyproject.toml": project[0] if len(project) == 1 else None,
        "Dockerfile": image[0].removeprefix("python:").removesuffix("-slim") if len(image) == 1 else None,
        "ci.yml": base if re.findall(r"^\s*python-version.*$", ci, re.M) == ["          python-version-file: .python-version"] else None,
    }


def valid(value, schema, root):
    """우리 스키마가 쓰는 만큼만 아는 JSON Schema 검사기. 모르는 낱말이 나오면 멈춘다."""
    known = {"$schema", "$defs", "title", "description", "default"}
    is_a = {"object": dict, "array": list, "string": str, "number": (int, float), "integer": int, "null": type(None)}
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
            ok.append(valid(value, schema.get("then" if valid(value, arg, root) else "else", {}), root))
        elif key == "type":
            ok.append(isinstance(value, is_a[arg]) and not isinstance(value, bool))
        elif key == "const":
            ok.append(value == arg)
        elif key == "enum":
            ok.append(value in arg)
        elif key == "properties":
            ok += [valid(value[k], s, root) for k, s in arg.items() if has(key, dict) and k in value]
        elif key == "required":
            ok.append(not has(key, dict) or all(k in value for k in arg))
        elif key == "additionalProperties" and arg is False:
            ok.append(not has(key, dict) or set(value) <= set(schema["properties"]))
        elif key == "items":
            ok += [valid(v, arg, root) for v in value] if has(key, list) else []
        elif key in ("minItems", "maxItems"):
            ok.append(not has(key, list) or (len(value) >= arg if key == "minItems" else len(value) <= arg))
        elif key == "minLength":
            ok.append(not has(key, str) or len(value) >= arg)
        elif key == "pattern":
            ok.append(not has(key, str) or bool(re.search(arg, value)))
        elif key in ("minimum", "maximum"):
            ok.append(not has(key, (int, float)) or (value >= arg if key == "minimum" else value <= arg))
        else:
            raise AssertionError(f"검사기가 모르는 낱말: {key}")
    return all(ok)


class Python312(unittest.TestCase):
    def setUp(self):
        self.files = {name: read(ROOT / name) for name in PINNED}

    def test_every_place_uses_the_same_version(self):
        self.assertEqual(set(versions(self.files).values()), {"3.12"})
        self.assertEqual("%d.%d" % sys.version_info[:2], "3.12", "테스트를 Python 3.12로 돌려야 한다")

    def test_changing_any_one_place_is_caught(self):
        for name in PINNED:
            changed = self.files | {name: self.files[name].replace("3.12", "3.13").replace("python-version-file: .python-version", 'python-version: "3.13"')}
            self.assertNotEqual(changed, self.files, name)
            self.assertGreater(len(set(versions(changed).values())), 1, name)

    def test_requirements_are_exact(self):
        lines = [x for x in read(ROOT / "requirements.txt").splitlines() if x and not x.startswith("#")]
        self.assertTrue(all(re.match(r"[\w-]+==[\d.]+( ;.*)?$", x) for x in lines), lines)

    def test_secrets_stay_out_of_git_and_the_image(self):
        self.assertIn(".env\n", read(ROOT / ".gitignore"))
        ignore = read(ROOT / ".dockerignore").splitlines()
        self.assertEqual([x for x in ignore if not x.startswith("#")], ["*", "!requirements.txt", "!engine/", "**/__pycache__", "**/.env*"])
        self.assertTrue(all(x.endswith("=") for x in read(ROOT / ".env.example").splitlines() if not x.startswith("#")))
        self.assertEqual(set(re.findall(r'ports: \["([^"]*):\d+:\d+"\]', read(ROOT / "docker-compose.yml"))), {"127.0.0.1"})


class Contract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schemas = {name: json.loads(read(events.SCHEMAS / f"{name}.schema.json")) for name in MODELS}
        cls.examples = {p.stem: json.loads(read(p)) for p in EXAMPLES}

    def kind(self, name):
        return next(k for k in MODELS if name.startswith(k))

    def both(self, name, payload):
        """(엔진이 받아들이는가, 스키마가 받아들이는가)"""
        kind = self.kind(name)
        try:
            MODELS[kind].model_validate_json(json.dumps(payload))
            engine = True
        except ValidationError:
            engine = False
        return engine, valid(payload, self.schemas[kind], self.schemas[kind])

    def test_schema_files_are_current(self):
        for name, text in events.schemas().items():
            self.assertEqual(read(events.SCHEMAS / name), text, "python -m engine.events로 다시 만든다")

    def test_examples_pass(self):
        for name, payload in self.examples.items():
            self.assertEqual(self.both(name, payload), (True, True), name)
        got = {(p.get("stage"), p.get("verdict"), p.get("mode"), p.get("phase")) for p in self.examples.values()}
        self.assertLessEqual({("RULE", "VIOLATION_CANDIDATE", None, None), ("LLM", "VIOLATION_CANDIDATE", None, None), ("LLM", "CLEAR", None, None),
                              ("LLM", "UNJUDGED", None, None), (None, None, "RULE_LLM", "STARTED"), (None, None, "RULE_ONLY", "CHANGED"),
                              (None, None, "NOT_ANALYZING", "CHANGED"), (None, None, "RULE_LLM", "ENDED")}, got)

    def test_wrong_payloads_are_rejected_by_engine_and_schema(self):
        rule, clear, unjudged = "judgment-rule", "judgment-llm-clear", "judgment-llm-unjudged"
        for name, change in (
            (rule, {"spokenAt": "2027-01-05T20:00:00+09:00"}), (rule, {"spokenAt": None}), (rule, {"extra": 1}), (rule, {"schemaVersion": "1"}),
            (rule, {"utteranceId": "2"}), (rule, {"broadcastId": ""}), (rule, {"alternative": "촉촉한 크림"}),
            (rule, {"violations": []}), (rule, {"verdict": "CLEAR", "violations": []}), (rule, {"stage": "LLM", "eventId": "session-1:2:LLM"}),
            (clear, {"violations": self.examples["judgment-llm-candidate"]["violations"]}), (clear, {"classifier": {"status": "NOT_CONNECTED", "score": 0.2}}),
            (clear, {"stage": "CLASSIFIER", "eventId": "session-1:1:CLASSIFIER"}), (unjudged, {"reason": "모름"}),
            ("engine-status-started", {"mode": "RULE_ONLY"}), ("engine-status-rule-only", {"mode": "RULE_LLM"}), ("engine-status-gap-open", {"mode": "RULE_LLM"}),
            ("engine-status-gap-open", {"mode": "RULE_ONLY"}), ("engine-status-gap-open", {"gap": {"startAt": None, "endAt": None}}),
        ):
            self.assertEqual(self.both(name, self.examples[name] | change), (False, False), (name, change))
        for name, payload in self.examples.items():
            for key in payload:
                less = {k: v for k, v in payload.items() if k != key}
                self.assertFalse(self.both(name, less)[1], (name, key))

    def test_classifier_can_be_connected_later(self):
        clear = self.examples["judgment-llm-clear"]
        ok = {"stage": "CLASSIFIER", "eventId": "session-1:1:CLASSIFIER", "classifier": {"status": "OK", "score": 0.1}}
        self.assertEqual(self.both("judgment", clear | ok), (True, True))
        self.assertEqual(self.both("judgment", clear | {"classifier": {"status": "UNAVAILABLE", "score": None}}), (True, True))

    def test_engine_rejects_what_the_schema_cannot_say(self):
        rule, gap = self.examples["judgment-rule"], self.examples["engine-status-gap-closed"]
        for name, payload in (("judgment", rule | {"spokenEndAt": "2027-01-05T10:00:00.000Z"}), ("judgment", rule | {"eventId": "x"}),
                              ("judgment", rule | {"judgedAt": "2027-02-30T11:00:00.000Z"}),
                              ("engine-status", gap | {"gap": {"startAt": gap["gap"]["endAt"], "endAt": gap["gap"]["startAt"]}})):
            self.assertFalse(self.both(name, payload)[0], payload)

    def test_document_lists_the_same_fields(self):
        text = read(DOC)
        self.assertTrue(text.startswith("**팀 합의 전 제안이다."))
        tables = [set(re.findall(r"^\| `(\w+)` \|", t, re.M)) for t in re.findall(r"^\| 필드 \| 형식 \| 뜻 \|\n(?:\|.*\n)+", text, re.M)]
        j, s = self.schemas["judgment"], self.schemas["engine-status"]
        want = [j, j["$defs"]["Violation"], j["$defs"]["Classifier"], s, s["$defs"]["Components"], s["$defs"]["Gap"]]
        self.assertEqual(tables, [set(x["properties"]) for x in want])
        for value in re.findall(r'"enum": (\[[^\]]*\])', json.dumps([j, s], ensure_ascii=False)):
            for word in json.loads(value):
                self.assertIn(f"`{word}`", text)
        self.assertEqual({f"ai-engine-v0/examples/{p.name}" for p in EXAMPLES}, set(re.findall(r"\((ai-engine-v0/examples/[^)]+)\)", text)))

    def test_document_maps_criteria_the_same_way(self):
        rows = re.findall(r"^\| (C0\d[^|]*)\| `(\w+)` \| `(\w+)` \|$", read(DOC), re.M)
        doc = {cid: (kind, severity) for ids, kind, severity in rows for cid in re.findall(r"C\d\d", ids)}
        self.assertEqual(doc, events.VIOLATION_TYPES)
        self.assertEqual(set(doc), {c["id"] for c in CRITERIA["criteria"]})


class Build(unittest.TestCase):
    def test_one_violation_per_criterion(self):
        got = events.violations(CRITERIA, rule_hits("아토피 치료에 최고인 크림이에요.", CRITERIA["criteria"]))
        self.assertEqual([(v.criterionId, v.violationType, v.severity, v.matchedWords) for v in got],
                         [("C01", "EFFICACY_EXAGGERATION", "HIGH", ["치료", "아토피"]), ("C07", "UNSUPPORTED_SUPERLATIVE", "MEDIUM", ["최고"])])
        self.assertEqual([v.matchedWords for v in events.violations(CRITERIA, [("C06", None)])], [[]])

    def test_rule_version_follows_the_list(self):
        changed = copy.deepcopy(CRITERIA)
        changed["criteria"][0]["rule_words"].append("새 단어")
        self.assertEqual(events.rule_version(CRITERIA), events.rule_version(copy.deepcopy(CRITERIA)))
        self.assertNotEqual(events.rule_version(CRITERIA), events.rule_version(changed))

    def test_time_is_utc_milliseconds(self):
        kst = dt.timezone(dt.timedelta(hours=9))
        self.assertEqual(events.utc(dt.datetime(2027, 1, 5, 20, 0, 1, 234567, kst)), "2027-01-05T11:00:01.234Z")
        with self.assertRaises(ValueError):
            events.utc(dt.datetime(2027, 1, 5))

    def test_stream_entry(self):
        event = events.Judgment.model_validate_json(read(events.SCHEMAS / "examples/judgment-rule.json"))
        got = events.entry(event)
        self.assertEqual((set(got), got["type"]), ({"type", "payload"}, "JUDGMENT"))
        self.assertEqual(json.loads(got["payload"]), json.loads(read(events.SCHEMAS / "examples/judgment-rule.json")))


if __name__ == "__main__":
    unittest.main()
