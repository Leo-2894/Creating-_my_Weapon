"""AI 엔진의 실행 환경(LC-44, LC-47)과 이벤트 형식(LC-53). Redis와 외부 AI를 부르지 않는다."""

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
from app.judge import build_prompt
from app.product_check import CHECK
from app.rules import doubted, rule_hits
from devtools.read_events import valid

ROOT = Path(__file__).resolve().parents[2]
ENGINE = ROOT / "ai-engine"
DOC = ROOT / "docs/api/ai-engine-v0.md"
EXAMPLES = sorted((events.SCHEMAS / "examples").glob("*.json"))
CRITERIA = resources.load("criteria.json")["criteria"]
MODELS = {
    "envelope": events.Envelope,
    "stt-judgment-result": events.Judgment,
    "analysis-gap": events.AnalysisGap,
}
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
        if set(re.findall(r"^\s*python-version.*$", ci, re.M))
        == {"          python-version-file: .python-version"}
        else None,
    }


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
            if path.parent.name == "app":  # LC-48: 시연 화면의 글은 lc/aws.py에만 있다
                self.assertNotRegex(read(path), "PowerShell|▶|--aws-", path.name)
            if path.parent.name == "app" and path.name != "__init__.py":
                self.assertFalse((ROOT / "lc" / path.name).exists(), f"두 벌: {path.name}")


# 팀 연동 계약 v0(팀 PR #83, fdbbb78)의 예시를 그대로 옮긴 것. 우리 형식이 계약에서 벗어나면 걸린다
TEAM_RESULT = {
    "broadcastSessionId": "sess-42-01",
    "utteranceId": "utt-42-0019",
    "productId": 101,
    "spokenAt": "2026-12-22T04:30:05.120Z",
    "judgedAt": "2026-12-22T04:30:05.520Z",
    "stage": "RULE",
    "ruleVersion": "v2026.12.22-1",
    "criterionIds": ["C02"],
    "violationTypes": ["MEDICAL_MISCONCEPTION"],
    "severity": "HIGH",
    "reviewRequired": False,
    "utteranceText": "바르면 피부 재생됩니다",
    "reason": "화장품을 의약품·신체 구조 개선 효능으로 오인하게 하는 표현 후보입니다.",
    "lawRef": "화장품법 제13조 제1항 제1호",
    "alternative": "피부 컨디션 관리에 도움을 줍니다",
}
TEAM_GAP = {
    "broadcastSessionId": "sess-42-01",
    "gapStartedAt": "2026-12-22T04:30:05.120Z",
    "gapEndedAt": "2026-12-22T04:30:09.120Z",
    "reason": "STT_DISCONNECTED",
}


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
        made = events.schemas()
        for name, text in made.items():
            self.assertEqual(
                read(events.SCHEMAS / name), text, "python -m app.events로 다시 만든다"
            )
        self.assertEqual({p.name for p in events.SCHEMAS.glob("*.json")}, set(made))

    def test_same_fields_as_the_team_contract(self) -> None:
        """W-1."""
        for name, team in (("stt-judgment-result", TEAM_RESULT), ("analysis-gap", TEAM_GAP)):
            self.assertEqual(self.both(name, team), (True, True))
            self.assertEqual(list(self.schemas[name]["properties"]), list(team))
        self.assertEqual(
            list(self.schemas["envelope"]["properties"]),
            ["eventId", "eventType", "broadcastId", "timestamp", "payload"],
        )

    def test_examples_pass(self) -> None:
        for name, payload in self.examples.items():
            self.assertEqual(self.both(name, payload), (True, True), name)
        self.assertEqual({self.kind(name) for name in self.examples}, set(MODELS))
        for name in ("rule", "review-required"):  # 규칙이 실제로 이렇게 답한다
            e = self.examples[f"stt-judgment-result-{name}"]
            ids = {c for c, _ in rule_hits(e["utteranceText"], CRITERIA)}
            self.assertEqual(e, e | events.findings(CRITERIA, ids))
            self.assertEqual(e["reviewRequired"], doubted(e["utteranceText"]))
        e = self.examples["envelope"]
        result = events.Judgment.model_validate_json(e["payload"])
        self.assertEqual(result.model_dump(), self.examples["stt-judgment-result-rule"])
        made = events.judgment_event(e["broadcastId"], result, start=result.spokenAt)
        self.assertEqual(made.id, e["eventId"])

    def test_wrong_payloads_are_rejected_by_engine_and_schema(self) -> None:
        rule, gap = "stt-judgment-result-rule", "analysis-gap-audio-lost"
        for name, change in (
            (rule, {"spokenAt": "2027-01-05T20:00:00+09:00"}),
            (rule, {"spokenAt": "2027-01-05T11:00:00Z"}),
            (rule, {"spokenAt": None}),
            (rule, {"extra": 1}),
            (rule, {"utteranceId": 81240}),
            (rule, {"utteranceId": "utt-42"}),
            (rule, {"productId": "101"}),
            (rule, {"stage": "LLM"}),
            (rule, {"criterionIds": []}),
            (rule, {"violationTypes": ["EFFICACY"]}),
            (rule, {"severity": "높음"}),
            (rule, {"reviewRequired": None}),
            (rule, {"reviewRequired": 1}),
            (rule, {"alternative": None}),
            (gap, {"reason": "LIMIT"}),
            (gap, {"gapEndedAt": None}),
            ("envelope", {"eventType": "ENGINE_STATUS"}),
            ("envelope", {"broadcastId": 42}),
            ("envelope", {"payload": {}}),
            ("envelope", {"eventId": "s1:1:RULE"}),
        ):
            self.assertEqual(
                self.both(name, self.examples[name] | change), (False, False), (name, change)
            )
        for name, payload in self.examples.items():
            for key in payload:
                less = {k: v for k, v in payload.items() if k != key}
                self.assertEqual(self.both(name, less), (False, False), (name, key))

    def test_engine_rejects_what_the_schema_cannot_say(self) -> None:
        gap = self.examples["analysis-gap-audio-lost"]
        for change in (
            {"gapEndedAt": gap["gapStartedAt"]},
            {"gapEndedAt": "2027-01-05T10:00:00.000Z"},
            {"gapEndedAt": "2027-02-30T11:00:00.000Z"},
        ):
            self.assertFalse(self.both("analysis-gap", gap | change)[0], change)

    def test_document_lists_the_same_fields(self) -> None:
        text = read(DOC)
        tables = [
            re.findall(r"^\| `(\w+)` \|", t, re.M)
            for t in re.findall(r"^\| 필드 \| 형식 \| 뜻 \|\n(?:\|.*\n)+", text, re.M)
        ]
        self.assertEqual(tables, [list(s["properties"]) for s in self.schemas.values()])
        dumped = json.dumps(list(self.schemas.values()), ensure_ascii=False)
        for value in re.findall(r'"enum": (\[[^\]]*\])', dumped):
            for word in json.loads(value):
                self.assertIn(f"`{word}`", text)
        self.assertEqual(
            {f"ai-engine-v0/examples/{p.name}" for p in EXAMPLES},
            set(re.findall(r"\((ai-engine-v0/examples/[^)]+)\)", text)),
        )

    def test_document_maps_criteria_the_same_way(self) -> None:
        text = read(DOC)
        rows = re.findall(r"^\| (C0\d[^|]*)\| `(\w+)` \| `(\w+)` \|$", text, re.M)
        doc = {
            cid: (kind, severity)
            for ids, kind, severity in rows
            for cid in re.findall(r"C\d\d", ids)
        }
        self.assertEqual(doc, {c["id"]: (c["violation_type"], c["severity"]) for c in CRITERIA})
        self.assertEqual(len(doc), 7)
        laws = re.findall(r"^\| (C0\d) \| ([^|]+) \| [^|]+ \| ([^|]+) \|$", text, re.M)
        want = [(c["id"], c["law_ref"] or "(비어 있음)", c["alternative"]) for c in CRITERIA]
        self.assertEqual(laws, want)
        checks = re.findall(r"^\| (P0\d) (\S+) \| `(\w+)` \| `(\w+)` \| (.+) \|$", text, re.M)
        keys = ("id", "name", "violation_type", "severity", "alternative")
        self.assertEqual(checks, [tuple(c[k] for k in keys) for c in CHECK["criteria"]])


class Category(unittest.TestCase):
    def test_only_the_name_and_one_line_change(self) -> None:
        """LC-57: 상품군과 인정 문구는 정한 자리에만 들어가고, 안 주면 화장품이다."""
        said = {"id": "1", "text": "가"}
        base = build_prompt(said, CRITERIA, "앞말")
        self.assertEqual(base, build_prompt(said, CRITERIA, "앞말", "화장품", ""))
        got = build_prompt(said, CRITERIA, "앞말", "건강기능식품", "눈 건강")
        line = "이 상품이 인정받은 기능성: 눈 건강\n"
        last = f"- {CRITERIA[-1]['id']}"
        self.assertLess(got.index(last), got.index(line))
        self.assertLess(got.index(line), got.index("앞말"))
        back = got.replace(line, "").replace("건강기능식품 방송", "화장품 방송")
        self.assertEqual(back, base)


class Criteria(unittest.TestCase):
    def test_every_criterion_has_a_known_type_and_severity(self) -> None:
        """LC-49: 빠지거나 모르는 이름이 criteria.json에 있으면 여기서 걸린다."""
        for c in CRITERIA:
            got = events.findings(CRITERIA, [c["id"]])
            events.Judgment.model_validate_json(json.dumps(TEAM_RESULT | got))
            for key in ("violation_type", "severity", "law_ref", "alternative"):
                broken = copy.deepcopy(c)
                del broken[key]
                with self.assertRaises(KeyError):
                    events.findings([broken], [c["id"]])

    def test_alternatives_do_not_break_a_rule(self) -> None:
        """W-4: 대신 쓸 표현이 규칙에 걸리지 않고, 확인하지 못한 조항만 비어 있다."""
        self.assertEqual(len(CRITERIA), 7)
        for c in CRITERIA:
            self.assertTrue(c["alternative"])
            self.assertEqual(rule_hits(c["alternative"], CRITERIA), [], c["id"])
        together = " ".join(c["alternative"] for c in CRITERIA)
        self.assertEqual(rule_hits(together, CRITERIA), [])
        self.assertEqual([c["id"] for c in CRITERIA if not c["law_ref"]], ["C04"])
        for c in CRITERIA:
            self.assertRegex(c["law_ref"], r"^$|^화장품법 제13조 제[12]항")

    def test_several_criteria(self) -> None:
        got = events.findings(CRITERIA, ["C07", "C04", "C02", "C01"])
        self.assertEqual(got["criterionIds"], ["C01", "C02", "C04", "C07"])
        self.assertEqual(
            got["violationTypes"], ["MEDICAL_MISCONCEPTION", "UNSUPPORTED_SUPERLATIVE"]
        )
        self.assertEqual(got["severity"], "HIGH")
        self.assertEqual(
            got["lawRef"],
            "화장품법 제13조 제1항 제1호 / 화장품법 제13조 제2항, 시행규칙 별표 5 제2호 사목",
        )
        self.assertEqual(got["alternative"].count(" / "), 3)
        self.assertEqual(events.findings(CRITERIA, ["C04"])["lawRef"], "")

    def test_words_that_need_an_operator(self) -> None:
        for text in (
            "치료제 아니에요",
            "낫지 않습니다",
            "낫 는 다 는 말은",
            "최고라는 글",
            "정정할게요",
        ):
            self.assertTrue(doubted(text), text)
        for text in ("부작용이 전혀 없어요", "끈적이지 않고 주름 개선", "", "최고예요"):
            self.assertFalse(doubted(text), text)
        self.assertTrue(doubted("최고예요", "아니에요"))


class Build(unittest.TestCase):
    def test_rule_version_follows_the_lists(self) -> None:
        changed = copy.deepcopy(CRITERIA)
        changed[0]["rule_words"].append("새 단어")
        now = events.rule_version(CRITERIA, ["아니"])
        self.assertEqual(now, events.rule_version(copy.deepcopy(CRITERIA), ["아니"]))
        self.assertNotEqual(now, events.rule_version(changed, ["아니"]))
        self.assertNotEqual(now, events.rule_version(CRITERIA, ["아니", "않"]))

    def test_time_is_utc_milliseconds(self) -> None:
        kst = dt.timezone(dt.timedelta(hours=9))
        self.assertEqual(
            events.utc(dt.datetime(2027, 1, 5, 20, 0, 1, 234567, kst)), "2027-01-05T11:00:01.234Z"
        )
        with self.assertRaises(ValueError):
            events.utc(dt.datetime(2027, 1, 5))

    def test_position_is_in_milliseconds(self) -> None:
        self.assertEqual([events.position_ms(s, None) for s in (0, 12.4, 4.35)], [0, 12400, 4350])
        for n in range(200_000):  # 순번 × 0.1초가 부동소수점 때문에 1ms 작아지지 않는다
            if events.position_ms(n * 0.1, None) != n * 100:
                self.fail(n)
        self.assertEqual(events.position_ms(12.4, 3000), 12400)
        self.assertEqual(events.position_ms(12.4, 12399), 12400)
        self.assertEqual(events.position_ms(12.4, 12400), 12401)
        self.assertEqual(events.position_ms(12.4, 13000), 13001)

    def test_event_ids(self) -> None:
        """같은 방송, 세션, 발언, 단계면 같고 하나라도 다르면 다르다."""

        def made(broadcast: str, p: events.Judgment) -> str:
            return events.judgment_event(broadcast, p, start=p.spokenAt).id

        base = events.Judgment(**TEAM_RESULT)
        seen = [made("42", base), made("43", base)]
        for change in (
            {"broadcastSessionId": "x"},
            {"utteranceId": "utt-42-1"},
            {"stage": "LLM_RAG"},
        ):
            seen.append(made("42", base.model_copy(update=change)))
        self.assertEqual(len(set(seen)), 5)
        later = base.model_copy(update={"judgedAt": "2026-12-22T04:31:05.520Z"})
        self.assertEqual(made("42", later), seen[0])
        # 값이 바뀌면 이미 나간 이벤트와 같은 것인지 알 수 없게 된다
        self.assertEqual(seen[0], "32a0915d-90ff-5540-b769-88468bec5f7a")

    def test_gap_event_ids(self) -> None:
        """LC-64: 버린 구간은 시작이 같아도 끝이 다르면 다른 알림이다. 다른 구간의 ID는 그대로다."""
        gap = events.gap_event("42", events.AnalysisGap(**TEAM_GAP))
        self.assertEqual(gap.id, "7ef8cf24-ead6-51aa-94e8-38c76c4ef9ff")
        times = [f"2026-12-22T04:30:0{n}.000Z" for n in (1, 2, 3)]
        ids = [events.dropped_event("42", "s", times[0], end).id for end in times[1:] * 2]
        self.assertEqual((ids[:2], len(set(ids))), (ids[2:], 2))
        short = events.dropped_event("42", "s", times[0], times[0])  # 1ms보다 짧은 발언
        self.assertEqual((short.start, short.end), (times[0], "2026-12-22T04:30:01.001Z"))
        for wrong in (("", "s", *times[:2]), ("42", "", *times[:2]), ("42", "s", "", times[1])):
            with self.assertRaises(ValidationError):
                events.dropped_event(*wrong)

    def test_stream_entry_keeps_the_id_and_the_payload(self) -> None:
        event = events.gap_event("42", events.AnalysisGap(**TEAM_GAP))
        one, two = events.entry(event), events.entry(event)
        self.assertEqual((one["eventId"], one["payload"]), (two["eventId"], two["payload"]))
        self.assertEqual((one["eventType"], one["broadcastId"]), ("ANALYSIS_GAP", "42"))
        self.assertEqual(json.loads(one["payload"]), TEAM_GAP)


if __name__ == "__main__":
    unittest.main()
