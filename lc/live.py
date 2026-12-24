"""로컬 시연 페이지(LC-13~LC-22, LC-31~LC-34): 브라우저가 재생 중인 소리를 받아 실시간 자막·지연을 보여 준다.

    python -m lc.live --mode mock
    .venv/Scripts/python -m lc.live --mode real

서버는 127.0.0.1에만 연다. 표준 라이브러리 HTTP만 쓴다: 브라우저가 0.5초 PCM 조각을 순서대로 POST하고,
자막·집계는 0.2초마다 GET으로 가져간다. 음성·파일은 메모리에만 두고 디스크에 쓰지 않는다.
자막·방송 상태 원문은 화면과 --private-dir(저장소 밖)에만, CSV·요약에는 시간·수치만 쓴다.
"""
import argparse
import array
import datetime as dt
import json
import math
import secrets
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from app import judge, transcribe, usage
from app.model_client import ERROR, OK, TIMEOUT, CallResult, MockClient, OllamaClient
from app.units import Units
from . import aws, classifier, context, correct, display, edit, export, models, packs, qa, stt, text_test, versus
from .bench import CTX_FIELDS, ContextLoop, SyncExecutor, pct, write_csv
from .runner import UNKNOWN

HOST = "127.0.0.1"
SR = stt.SR
PAGE = Path(__file__).with_name("live_page.html")
EDIT_JS = Path(__file__).with_name("edit.js")
RULE, AI, AI_GAP, AI_CAP, AI_PASS, AI_STOP = "규칙", "AI", "AI 공백", "상한 초과", "AI 통과", "정지 취소"
AI_OFF = "AI 꺼짐"
# 카드 상태(LC-50)
CHECKING, SUSPECT, CLEARED, UNJUDGED = "확인 중", "위반 의심", "해제", "판정 못 함"
STATES = {RULE: CHECKING, AI: SUSPECT, AI_PASS: CLEARED, AI_GAP: UNJUDGED, AI_CAP: UNJUDGED, AI_STOP: UNJUDGED, AI_OFF: UNJUDGED}
LLM_SAID = {AI: versus.BAD, AI_PASS: versus.GOOD}  # 비교 표의 LLM 칸. 나머지는 판정 못 함
MODES = {"off": "끄기", "compare": "비교"}  # 분류기 모드
QUIET_S = 3.0  # 이만큼 음성이 오지 않으면 이어질 줄이 없다고 본다(엔진의 broadcast.QUIET_S와 같다. 그 파일은 pydantic이 필요해 가져오지 않는다)
WARN_FIELDS = ["mode", "warn_id", "kind", "line_id", "line_end_s", "criterion_ids", "shown_clock_s", "latency_ms",
               "card_id", "card_state"]
AI_FIELDS = ["mode", "line_id", "line_end_s", "status", "call_status", "detail", "queued_at_s", "done_at_s", "queue_wait_ms",
             "judge_rtt_ms", "criterion_ids", "prompt_tokens", "completion_tokens", "line_ids", "stt_ms", "wait_ms", "ai_ms", "cls_result", "cls_claims", "cls_name"]
FIX_FIELDS = ["mode", "line_id", "try_id", "method", "status", "reason", "chars", "fix_ms", "ai_rtt_ms", "prompt_tokens", "completion_tokens"]
LINE_FIELDS = ["mode", "idx", "start_s", "end_s", "chars", "confirmed_at_s", "played_end_clock_s", "shown_clock_s", "latency_ms"]
MAX_CHUNK_BYTES = 2 * SR * 10  # 10초 분량. 0.5초 조각이 기본이다


def played_at(marks, pos):
    """음성 위치 pos(초)를 브라우저가 재생한 재생 시계 값. marks: [(지금까지 보낸 음성 길이, 그 끝을 재생한 재생 시계)].
    재생 시계는 일시정지 동안 멈추므로(브라우저 AudioContext를 멈춘다) 일시정지는 지연에 들어가지 않는다."""
    for end, clock in marks:
        if end >= pos - 1e-9:
            return clock - (end - pos)
    return None


def line_latency(marks, pos, shown_clock):
    """말 끝(재생 시각) → 화면 표시(재생 시계) 지연(초). 모르는 위치면 None."""
    p = played_at(marks, pos)
    return None if p is None else shown_clock - p


class MockLiveEngine:
    """모의 STT(Whisper 없음): 0.1초 단위 소리 크기로 말 구간을 찾고 정해진 자막을 돌려준다."""

    label, device, model_name, fallback = "모의", "모의", "모의", ""

    def __init__(self, threshold=500):
        self.threshold, self.hotwords = threshold, None
        self.reset()

    def reset(self):
        self.pcm = array.array("h")

    def append(self, pcm):
        self.pcm.frombytes(pcm[: len(pcm) // 2 * 2])

    def set_min_silence(self, sec):
        pass

    def vad(self, t0, t1):
        f = SR // 10
        out, cur = [], None
        for i in range(int(t0 * 10), int(t1 * 10)):
            seg = self.pcm[i * f:(i + 1) * f]
            loud = len(seg) == f and math.sqrt(sum(x * x for x in seg) / f) > self.threshold
            if loud and cur is None:
                cur = i / 10
            elif not loud and cur is not None:
                out.append((cur, i / 10))
                cur = None
        if cur is not None:
            out.append((cur, int(t1 * 10) / 10))
        return out

    # 합성 문장. 모의 AI의 답(MockLiveJudge)과 만나면 차례로 위반 의심, 카드 없음, 해제, 판정 못 함(카드), 판정 못 함(카드 없음)
    PHRASES = ("피부 재생 문장", "평범한 안내 문장", "치료 아니라는 문장", "답이 늦는 치료 문장", "답이 늦는 주문 문장")

    def transcribe(self, t0, t1):
        return [(s, e, f"[모의] {self.PHRASES[int(s) // 3 % len(self.PHRASES)]} {s:.1f}~{e:.1f}초.") for s, e in self.vad(t0, t1)]


class MockLiveJudge(MockClient):
    """모의 AI 판정: 기존 mock_keywords 대조. "아니라"가 있으면 문제없다고 하고, "늦는"이 있으면 시간 초과를 흉내 낸다. 외부 호출 없음.
    delay(초)를 주면 줄마다 그만큼 늦게 답해 대기·동시 처리·정지 취소를 화면에서 볼 수 있다."""

    def __init__(self, criteria, delay=0.0):
        super().__init__(criteria)
        self.delay = delay

    def complete(self, prompt, utterance):
        time.sleep(self.delay)
        if "늦는" in utterance["text"]:
            return CallResult(TIMEOUT, rtt_ms=self.delay * 1000, detail="모의 시간 초과")
        r = super().complete(prompt, {**utterance, "text": ""} if "아니라" in utterance["text"] else utterance)
        r.rtt_ms += self.delay * 1000
        return r


@dataclass(eq=False)
class Said:
    """완성된 줄 하나. 엔진과 함께 쓰는 문장 묶기(units.py)에 넣는다."""

    id: int
    start: float
    end: float
    text: str
    ids: list  # 규칙에 걸린 기준
    words: list
    joined: list  # words 가운데 앞줄과 이어서 찾은 표현
    at: float  # 줄이 완성된 때(재생 중인 음성 위치)


class Warner:
    """완성된 줄은 규칙을 바로 대조하고, 문장으로 묶어 AI에 묻는다(켬일 때, 재시도 없음, 상한). 경고 이벤트를 낸다.
    발언(묶음) 하나에 카드가 하나고, 카드 번호는 첫 줄의 번호다(LC-50). 규칙이 걸린 카드는 묶음이 닫힌 뒤 반드시 한 번 결론이 난다.
    동시 판정 수는 executor의 스레드 수(parallel)다. lock은 경고 번호, 카드, 호출 수, 대기 수를 지킨다."""

    def __init__(self, session, criteria, client, on=False, max_calls=300, time_limit=5.0, executor=None,
                 classifier=None, parallel=1):
        self.s, self.criteria, self.client = session, criteria, client
        # 비교 모드(LC-58): 분류기의 답은 옆에 적기만 한다. 따로 도는 스레드 하나가 물어 자막, 규칙 경고, AI 판정이 기다리지 않는다
        self.classifier, self.compared, self.cls_ms = classifier, {}, []  # compared: 카드 번호 → (줄 번호들, versus.row)
        self.cls_pool = ThreadPoolExecutor(1) if classifier else None
        self.names = {c["id"]: c["name"] for c in criteria}
        self.on, self.max_calls, self.time_limit = on, max_calls, time_limit
        self.executor, self.parallel = executor or SyncExecutor(), parallel
        self.warns, self.ai_rows, self.calls, self.pending, self.stopping = [], [], 0, 0, False
        self.cards, self.failing = {}, ""  # failing: 가장 최근 판정이 실패했으면 그 이유
        self.lock = threading.RLock()
        self.units = Units()
        self.prev = None  # 앞줄: 두 줄에 걸친 규칙 표현을 찾는다. Warner는 재생마다 새로 만들어 다른 재생과 이어지지 않는다

    def _warn(self, kind, unit, line=None, ids=(), **extra):
        """line: 규칙이 걸린 줄. 없으면 묶음 전체의 결론이다. 규칙도 AI도 위반이라고 하지 않은 발언은 카드 없이 이벤트만 낸다."""
        ruled = [x for x in unit if x.ids]
        with self.lock:  # 번호 매기기와 이벤트 내기를 묶는다: 동시에 끝난 판정이 같은 번호를 받지 않게
            w = {"id": len(self.warns) + 1, "kind": kind, "line_id": (line or unit[0]).id, "line_ids": [x.id for x in unit],
                 "line_end": line.end if line else max(x.end for x in unit), "criteria": list(ids), "card": None, **extra}
            view = None
            if ruled or ids:
                uid, state = unit[0].id, STATES[kind]
                w.update(card=uid, state=state, first=uid not in self.cards)
                card = self.cards.setdefault(uid, {"log": []})
                card.update(state=state, line_ids=w["line_ids"])
                if not card["log"] or card["log"][-1][0] != state:
                    card["log"].append((state, self.s.at()))
                view = {"id": uid, **display.card_view(
                    kind, state, unit[0].start, " ".join(x.text for x in unit), ids or sorted({i for x in ruled for i in x.ids}), self.names,
                    sorted({v for x in ruled for v in x.words}), sorted({v for x in ruled for v in x.joined}),
                    extra.get("reason", ""), extra.get("explanation", ""))}
            self.warns.append(w)
            self.s._emit(type="warn", wid=w["id"], kind=kind, line_id=w["line_id"], criteria=w["criteria"], card=view, **extra)

    def _said(self, line):
        joined = judge.joined_hits(self.prev, line, self.criteria)
        self.prev = line
        hits = judge.rule_hits(line["text"], self.criteria) + joined
        return Said(line["id"], line["start"], line["end"], line["text"], sorted({c for c, _ in hits}), sorted({w for _, w in hits}),
                    sorted({w for _, w in joined}), self.s.at())

    def step(self, lines, cuts=(), now=0.0, coming=None, close=False):
        """새로 완성된 줄을 받는다. 줄이 없어도 시간이 가면 부른다. cuts, now, coming은 Units.step에 그대로 넘긴다. close: 이어질 줄이 없다."""
        new = [self._said(x) for x in lines]
        closed = self.units.step(new, cuts, now, coming) + (self.units.close() if close else [])
        for unit in (*closed, self.units.open):  # 규칙 경고는 문장이 끝나기를 기다리지 않는다
            for x in unit:
                if x in new and x.ids:  # 규칙 단어는 기준 목록의 표현이라 화면에만 보이고 CSV에는 기준 ID만 쓴다
                    self._warn(RULE, unit, x, x.ids, words=x.words, **({"joined": x.joined} if x.joined else {}))
        for unit in closed:
            self._send(unit)

    def _send(self, unit):
        """닫힌 묶음을 AI에 맡긴다. 묻지 않으면 그 자리에서 결론을 낸다."""
        ruled, on = any(x.ids for x in unit), self.on
        self._compare(unit, on)
        if not on:
            if ruled:
                self._warn(AI_OFF, unit)
            return
        now, done, end = self.s.at(), max(x.at for x in unit), max(x.end for x in unit)
        row = {"mode": self.s.engine.label, "line_id": unit[0].id, "line_end_s": round(end, 3), "queued_at_s": round(now, 3),
               "prompt_tokens": UNKNOWN, "completion_tokens": UNKNOWN, "line_ids": "|".join(str(x.id) for x in unit),
               "stt_ms": round((done - end) * 1000, 1), "wait_ms": round((now - done) * 1000, 1)}
        self.ai_rows.append(row)
        with self.lock:
            capped = self.calls >= self.max_calls
            if not capped:
                self.calls += 1
                self.pending += 1
            free = self.pending <= self.parallel  # 바로 시작한다: 정지해도 취소하지 않는다(마지막 문장)
        if capped:
            self._settle(row, unit, AI_CAP, detail=f"상한 {self.max_calls}")
            return
        # 순서를 기다리는 시간까지 넣어 기한을 잰다(엔진과 같다). 호출이 멈춰도 카드는 '확인 중'에 남지 않는다
        timer = threading.Timer(self.time_limit, self._settle, (row, unit, AI_GAP), {"call_status": TIMEOUT, "detail": "시간 제한 초과"})
        timer.daemon = True
        timer.start()
        self.executor.submit(self._judge, unit, self.units.before(unit), row, free, timer)

    def _settle(self, row, unit, status, ids=(), explanation="", call_status="", detail=""):
        """발언 하나의 결론을 낸다. 먼저 온 결론만 남는다: 기한이 지난 뒤에 온 답은 버린다."""
        with self.lock:
            if "status" in row:
                return
            now = self.s.at()
            row.update(status=status, call_status=call_status, detail=detail, criterion_ids="|".join(ids), done_at_s=round(now, 3),
                       ai_ms=round((now - row["queued_at_s"]) * 1000, 1))
            self.failing = "" if status in (AI, AI_PASS) else self.failing if status == AI_STOP else detail
            self._versus(unit[0].id, llm=LLM_SAID.get(status, versus.UNJUDGED), llm_ids=list(ids),
                         llm_why=explanation or (display.gap_reason(detail) if status == AI_GAP else "" if status in LLM_SAID else export.AI_RESULTS[status]))
            if status != AI_PASS or any(x.ids for x in unit):
                self._warn(status, unit, ids=ids, **({"explanation": explanation} if explanation else {}),
                           **({"reason": detail} if status == AI_GAP else {}))

    def _compare(self, unit, asked):
        """닫힌 발언을 분류기에 맡긴다. AI 판정을 껐어도 묻는다: 분류기는 PC 안에서 돈다."""
        if not self.classifier:
            return
        r = versus.row(unit[0].id, " ".join(x.text for x in unit), sorted({i for x in unit for i in x.ids}), sorted({w for x in unit for w in x.words}),
                       self.classifier, asked)
        with self.lock:
            self.compared[r["id"]] = [x.id for x in unit], r
            self._versus(r["id"])
        self.cls_pool.submit(self._classify, r)

    def _classify(self, r):
        t0, got = time.perf_counter(), dict(r)
        versus.classify(self.classifier, got)
        with self.lock:
            self.cls_ms.append((time.perf_counter() - t0) * 1000)
            self._versus(r["id"], cls=got["cls"], scores=got["scores"], cls_why=got["cls_why"])

    def _versus(self, uid, **said):
        """비교 표의 한 줄에 새 답을 적고 화면에 다시 보낸다. 비교 모드가 아니면 하는 일이 없다."""
        if uid in self.compared:
            r = self.compared[uid][1]
            r.update(said)
            self.s._emit(type="versus", id=uid, cells=versus.cells(r, self.names, self.classifier, self.s.about["claim_types"]))

    def classifier_stats(self):
        if not self.classifier:
            return {"on": False}
        with self.lock:
            rows, took = [dict(r) for _, r in self.compared.values()], [t / 1000 for t in self.cls_ms]
        count = lambda k: sum(r["cls"] == k for r in rows)
        return {"on": True, "mode": MODES["compare"], "label": self.classifier.label, "mock": self.classifier.mock, "lines": len(rows), "flagged": count(versus.HIT),
                "failed": count(versus.FAILED), "differs": sum(map(versus.differs, rows)), "time_ms": {"p50": pct(took, 50), "p95": pct(took, 95)}}

    def _judge(self, unit, before, row, free, timer):
        try:
            with self.lock:
                late, stop = "status" in row, self.stopping and not free
                if late or stop:  # 순서를 기다리다 기한이 지났거나 정지했다: 부르지 않는다
                    self.calls -= 1
            if late or stop:
                self._settle(row, unit, AI_STOP, detail="정지 전 미시작")
                return
            try:
                result = self._ask(unit, before, row)
            except Exception as e:  # 무엇이 잘못돼도 그 발언은 조용히 사라지지 않고 AI 공백으로 남는다
                result = {"status": AI_GAP, "call_status": ERROR, "detail": f"예상 밖 오류: {type(e).__name__}"}
            self._settle(row, unit, **result)
        finally:
            timer.cancel()
            with self.lock:
                self.pending -= 1

    def _ask(self, unit, before, row):
        """판정기를 한 번 부른다. 반환: _settle에 넘길 결론. 걸린 시간과 토큰은 답이 늦었어도 row에 남긴다."""
        start = self.s.at()
        call, status, data, reason = judge.judge({"id": f"L{unit[0].id}", "text": " ".join(x.text for x in unit)}, self.client, self.criteria, before,
                                                 self.s.about["category"], self.s.about["approved"])
        late = call.rtt_ms is not None and call.rtt_ms > self.time_limit * 1000
        row.update(queue_wait_ms=round((start - row["queued_at_s"]) * 1000, 1),
                   judge_rtt_ms="" if call.rtt_ms is None else round(call.rtt_ms, 1),
                   prompt_tokens=UNKNOWN if call.prompt_tokens is None else call.prompt_tokens,
                   completion_tokens=UNKNOWN if call.completion_tokens is None else call.completion_tokens)
        if status != judge.VALID or late:
            return {"status": AI_GAP, "call_status": call.status, "detail": "시간 제한 초과" if late else reason or call.status}
        ids, said = data["criterion_ids"], display.clean(data["explanation"])  # 설명은 화면 이벤트와 private 파일에만
        if ids:
            self.s._private(judgments={"line_id": unit[0].id, "criterion_ids": ids, "explanation": said})
        return {"status": AI if ids else AI_PASS, "call_status": call.status, "ids": ids, "explanation": said}

    def shown(self, wid, clock):
        if not 1 <= wid <= len(self.warns):
            raise IndexError("경고 번호")
        w = self.warns[wid - 1]
        if "latency_s" not in w:
            w["shown_clock"], w["latency_s"] = clock, line_latency(self.s.marks, w["line_end"], clock)
        return w["latency_s"]

    def stats(self):
        with self.lock:
            warns, rows, states = list(self.warns), list(self.ai_rows), [c["state"] for c in self.cards.values()]
        lat = lambda ok: [w["latency_s"] for w in warns if w.get("latency_s") is not None and ok(w)]
        count = lambda k: sum(w["kind"] == k for w in warns)
        rule, ai = lat(lambda w: w["kind"] == RULE), lat(lambda w: w["kind"] == AI)
        first, final = lat(lambda w: w.get("first")), lat(lambda w: w["card"] and w["kind"] != RULE)
        part = lambda k: [r[k] / 1000 for r in rows if r.get("status") in (AI, AI_PASS)]
        both = lambda xs: {"n": len(xs), "p50": pct(xs, 50), "p95": pct(xs, 95)}
        return {"ai_on": self.on, "ai_calls": self.calls, "ai_max": self.max_calls, "ai_pending": self.pending,
                "rule_warns": count(RULE), "rule_p50_ms": pct(rule, 50), "rule_p95_ms": pct(rule, 95),
                "ai_warns": count(AI), "ai_p50_ms": pct(ai, 50), "ai_p95_ms": pct(ai, 95),
                "rule_shown": len(rule), "ai_shown": len(ai),
                "ai_gaps": count(AI_GAP), "ai_caps": count(AI_CAP), "ai_stops": count(AI_STOP),
                "cards": {**{s: states.count(s) for s in (SUSPECT, CHECKING, CLEARED)}, UNJUDGED: sum(STATES[w["kind"]] == UNJUDGED for w in warns)},
                "no_card": sum(STATES[w["kind"]] == UNJUDGED and not w["card"] for w in warns), "ai_failing": self.failing if self.on else "",
                "first_ms": both(first), "final_ms": both(final), "parts_ms": {k: both(part(k)) for k in ("stt_ms", "wait_ms", "ai_ms")},
                "classifier": self.classifier_stats()}

    def drain(self):
        """정지: 시작 못 한 판정은 취소하고, 처리 중인 판정(최대 시간 제한)이 끝날 때까지 기다린다."""
        self.stopping = True
        self.executor.shutdown(wait=True)
        if self.cls_pool:
            self.cls_pool.shutdown(wait=True)
            for row in self.ai_rows:
                r = self.compared[row["line_id"]][1]
                row.update(cls_result=r["cls"], cls_claims="|".join(self.classifier.flagged(r["scores"])) if r["scores"] else r["cls_why"],
                           cls_name=export.safe(self.classifier.label))  # mode 칸은 음성 인식의 것이라 분류기가 모의인지 알리지 못한다

    def finish(self):
        self.drain()


class Session:
    """재생 1회. feed()로 소리를 받고 작업 스레드가 확정 전·확정 자막을 만든다. 이벤트는 events에 쌓인다."""

    def __init__(self, engine, client, out_dir, private_dir, max_buffer=2.0, min_silence=0.3, partial_interval=1.0,
                 period=10.0, window=60.0, max_calls=30, executor=None, gpu=None, ctx_out=None,
                 criteria=None, judge_client=None, ai_max_calls=300, ai_time_limit=5.0, ai_parallel=1, ai_executor=None,
                 classifier=None, model_names=None, edits=None,
                 fix_words=(), fix_client=None, fix_max_calls=None, fix_executor=None, fix_warm=None, qa_client=None, qa_max=30,
                 about=None):
        """about: 이 재생을 판정할 상품군, 상품, 인정 문구, 기준(packs.pick). 재생하는 동안 바뀌지 않는다. criteria는 시험에서 기준만 바꿀 때 준다."""
        self.engine, self.out_dir = engine, Path(out_dir)
        self.max_buffer, self.min_silence, self.partial_interval = max_buffer, min_silence, partial_interval
        self.id = secrets.token_hex(8)
        self.run_id = f"{'real' if engine.label == '실제' else 'mock'}-{dt.datetime.now():%Y%m%d-%H%M%S}"
        self.priv = Path(private_dir) / self.run_id
        self.priv.mkdir(parents=True, exist_ok=True)
        self._subs_f = (self.priv / "subtitles.jsonl").open("w", encoding="utf-8")
        self._states_f = (self.priv / "states.jsonl").open("w", encoding="utf-8")
        self._judg_f = (self.priv / "judgments.jsonl").open("w", encoding="utf-8")
        self._elock = threading.Lock()
        self._line_lock = threading.Lock()  # 줄 추가와 그 줄의 경고 검사를 묶는다: 추출이 그 사이를 읽지 않게
        engine.reset()
        engine.set_min_silence(min_silence)
        self.cond = threading.Condition()
        self.received, self.marks, self.events, self.lines = 0.0, [], [], []
        self._fed, self._inbox, self._rest = (0.0, None), [], b""  # (받은 음성 길이, 받은 때. 멈췄으면 None), 엔진에 아직 넣지 않은 0.1초 조각, 0.1초가 안 된 나머지
        self.busy, self.ended, self.finished, self.ctx_on = 0.0, False, False, False
        self.gpu = gpu
        self.ctx = ContextLoop(client, self.lines, self, period, window, max_calls, executor or SyncExecutor(),
                               _StateTap(self), ctx_out)
        self.about = about or packs.pick()
        criteria = criteria if criteria is not None else self.about["criteria"]
        self.models = {"stt": engine.model_name, "judge": "", "context": "", **(model_names or {})}
        self.edit, self.positions = edits or edit.check(), []  # positions: [(지금까지 받은 음성 길이, 그 끝의 재생 위치)]
        self.ai_parallel = ai_parallel  # ai_executor의 스레드 수와 같아야 한다
        self.warner = Warner(self, criteria, judge_client or MockLiveJudge(criteria), False, ai_max_calls, ai_time_limit, ai_executor,
                             classifier, ai_parallel)
        self.fixer = correct.Fixer(self, criteria, fix_words, fix_client, self.models.get("fix", ""), fix_max_calls,
                                   fix_executor or SyncExecutor(), fix_warm)
        self.qa = qa.Qa(self, criteria, qa_client, self.models.get("qa", ""), qa_max)
        self.streaming, self._pause_req = getattr(engine, "streaming", False), False
        self._worker = threading.Thread(target=self._run_stream if self.streaming else self._run, daemon=True)
        self._worker.start()

    def now(self):  # 문맥 파악의 시계: 지금까지 받은 음성 길이(일시정지 동안 멈춘다)
        return self.received

    def at(self):
        """지금 재생 중인 음성 위치(초). 마지막으로 받은 조각의 끝에 그 뒤 흐른 시간을 더한다. 일시정지 동안 멈춘다."""
        pos, wall = self._fed
        return pos if wall is None else pos + time.monotonic() - wall

    def _quiet(self):
        """일시정지했거나 음성이 오지 않는다."""
        wall = self._fed[1]
        return wall is None or time.monotonic() - wall > QUIET_S

    def feed(self, pcm, play_clock, position=None):
        with self.cond:
            if self.ended:
                return False
            if self.streaming:
                sound = self._rest + pcm  # 화면은 0.512초씩 보낸다. 엔진처럼 0.1초마다 묶으려고 나머지는 다음 소리와 합친다
                whole = len(sound) // transcribe.PIECE * transcribe.PIECE
                self._inbox += [sound[i:i + transcribe.PIECE] for i in range(0, whole, transcribe.PIECE)]
                self._rest = sound[whole:]
            else:
                self.engine.append(pcm)
            self.received += len(pcm) // 2 / SR
            self._fed = self.received, time.monotonic()
            self.marks.append((self.received, play_clock))
            if position is not None:
                self.positions.append((self.received, position))
            self.cond.notify_all()
        return True

    def source(self, t):
        """받은 음성의 위치 t → 원본 파일의 시각(초). 재생을 시작하거나 다시 시작할 때 빠진 소리는 재생 위치로 바로잡는다."""
        pos = played_at(self.positions, t)
        if pos is None:
            pos = t + (self.positions[-1][1] - self.positions[-1][0] if self.positions else 0.0)
        return edit.source_time(self.edit, max(0.0, pos))

    def _emit(self, **ev):  # 작업 스레드와 AI 판정 스레드가 함께 부른다
        with self._elock:
            ev["seq"] = len(self.events)
            self.events.append(ev)

    def _private(self, **rec):
        with self._elock:
            self._judg_f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def _timed(self, fn, *a):
        c0 = time.perf_counter()
        r = fn(*a)
        self.busy += time.perf_counter() - c0
        return r

    def _run(self):
        committed = done = last_partial = 0.0
        while True:
            with self.cond:
                self.cond.wait_for(lambda: self.ended or self.received >= done + 0.5, timeout=0.5)
                t, final = self.received, self.ended
            if t <= done and not final:
                if self._quiet():
                    self._add_lines([], t, close=True)
                continue
            done = t
            speech = self._timed(self.engine.vad, committed, t)
            closed = [e for s, e in speech if e <= t - self.min_silence]
            segs = []
            cut = t if final else closed[-1] if closed else t if t - committed >= self.max_buffer else None
            if cut is not None and cut > committed:
                # Whisper 시각이 받아쓴 구간 밖으로 나가면 잘라 재생 시각을 찾게 한다
                segs = [(max(s, committed), min(e, cut), x) for s, e, x in self._timed(self.engine.transcribe, committed, cut) if x]
                committed = cut
                self._emit(type="partial", text="")
            elif not speech:
                committed = max(committed, t - self.min_silence)  # 무음만 쌓이면 버린다
            self._add_lines(segs, t, coming=next((max(s, committed) for s, e in speech if e > committed), None), close=final)
            backlog = self.received - t
            if (not final and t - last_partial >= self.partial_interval and t - committed > 0.3
                    and backlog < self.partial_interval):  # 밀려 있으면 확정 전 자막은 건너뛴다
                last_partial = t
                text = " ".join(x for _, _, x in self._timed(self.engine.transcribe, committed, t) if x)
                self._emit(type="partial", text=text)
            if self.ctx_on:
                self.ctx.tick(t)
            if final:
                self._emit(type="ended")
                return

    def _add_lines(self, segs, now, cuts=(), coming=None, close=False):
        """완성된 줄 [(시작, 끝, 글)]을 내고 경고를 검사한다. 줄이 없어도 부른다: 시간이 가면 문장 묶음이 닫힌다. now부터는 Warner.step 참고."""
        with self._line_lock:
            new = []
            for s, e, x in segs:
                line = {"id": len(self.lines) + 1, "start": s, "end": e, "text": display.clean(x), "confirmed_at": self.received if self.streaming else now}
                new.append(line)
                self.lines.append(line)
                self._subs_f.write(json.dumps(line, ensure_ascii=False) + "\n")
                self._emit(type="line", id=line["id"], start=round(s, 3), end=round(e, 3), text=line["text"])
            self.warner.step(new, cuts, now, coming, close)  # 확정 줄만 검사한다(확정 전 자막은 검사하지 않는다)
            for line in new:
                self.fixer.on_line(line)  # 경고 검사 뒤에 맡기기만 한다. 경고는 원래 자막으로 하고 정정을 기다리지 않는다(LC-33)

    def _take(self, close=False):
        """Transcribe의 완성된 줄을 꺼낸다. 묶는 데 필요한 시각과 마침표는 엔진(broadcast._lines)과 같은 방법, 같은 순서로 넘긴다."""
        eng = self.engine
        cuts = [*eng.lines.take_stops(), *(end - 1e-3 for _, end in list(eng.gaps))]
        coming = min((a for a, _ in eng.lines.pending_spans()), default=None)
        self._add_lines(eng.lines.take(), eng.pos, cuts, coming, close)

    def _run_stream(self):
        """Transcribe(LC-35): 쌓인 음성을 보내고, 완성된 줄을 받아 Whisper와 같은 길로 낸다."""
        eng, shown, told, samples = self.engine, "", False, 0
        while True:
            with self.cond:
                self.cond.wait_for(lambda: self.ended or self._inbox or self._pause_req, timeout=0.1)
                final, pause, t = self.ended, self._pause_req, self.received
                pieces, self._inbox, self._pause_req = self._inbox, [], False
            for pcm in pieces or [None]:  # 엔진처럼 0.1초 조각마다 보내고 묶는다: 6초를 넘긴 때를 똑같이 안다
                if pcm:
                    eng.pos = samples / SR  # 엔진(Broadcast._piece)과 같은 순서: 시작 위치를 정하고 append가 길이를 더한다. 끝 위치의 오차까지 같아야 6초에서 갈리지 않는다
                    eng.append(pcm)
                    samples += len(pcm) // 2
                for n in eng.pump(eng.pos):
                    self._emit(type="stt", text=n)
                self._take()
            if final:
                eng.finish()
            elif pause:
                eng.pause()
            self._take(close=final or self._quiet() and not eng.closing)  # 닫는 중인 연결에서 올 마지막 말은 기다린다
            if eng.error and not told:  # 화면이 이것을 받으면 소리도 멈춘다(LC-40)
                told = True
                self._emit(type="stt_stop", lines=aws.guide(eng.error))
            now = "" if final else eng.lines.partial()
            if now != shown:
                shown = now
                self._emit(type="partial", text=now)
            if self.ctx_on:
                self.ctx.tick(t)
            if final:
                self._emit(type="ended")
                return

    def _flush(self):  # cond를 쥐고 부른다
        """더 올 소리가 없다. 0.1초가 안 된 나머지도 보낸다."""
        if self._rest:
            self._inbox.append(self._rest)
            self._rest = b""

    def pause(self):
        """일시정지(LC-35): Transcribe 연결을 닫는다. 다음 음성이 오면 새로 연다."""
        with self.cond:
            self._flush()
            self._pause_req = True
            self._fed = self.at(), None
            self.cond.notify_all()

    def stt_stats(self):
        if self.streaming:
            return self.engine.stats()
        return {"engine": "Whisper", "sent_s": 0.0, "usd": 0.0, "revised_lines": 0, "reconnects": 0, "error": "없음", "gaps": [], "gap_s": 0.0}

    def set_context(self, on):
        with self.cond:
            if on and not self.ctx_on:
                self.ctx.next = self.received + self.ctx.period  # 켠 시각부터 주기를 센다(밀린 주기를 몰아 부르지 않는다)
            self.ctx_on = on

    def shown(self, line_id, shown_clock):
        if not 1 <= line_id <= len(self.lines):
            raise IndexError("줄 번호")
        line = self.lines[line_id - 1]
        if "latency_s" not in line:
            line["shown_clock"], line["shown_at"] = shown_clock, self.fixer.now()
            line["played_end_clock"] = played_at(self.marks, line["end"])
            line["latency_s"] = line_latency(self.marks, line["end"], shown_clock)
        return line["latency_s"]

    @staticmethod
    def screen_text(line):
        """화면에 보이는 글: 적용한 정정이 있으면 고친 것."""
        return line.get("fixed", line["text"])

    def end(self):
        """더 받을 소리가 없다. 남은 음성을 확정하고 작업 스레드가 끝날 때까지 기다린다."""
        with self.cond:
            self._flush()
            self.ended = True
            self.cond.notify_all()
        self._worker.join()
        self.warner.drain()  # 끝난 판정의 경고가 /api/end 응답 전에 이벤트로 나와야 페이지의 마지막 조회가 그린다
        self.fixer.drain()

    def export(self):
        """대사 추출: 지금까지 확정된 줄을 비공개 재생 폴더의 새 CSV로 쓴다. 반환: (경로, 줄 수). 줄이 없으면 (None, 0)."""
        with self._line_lock, self.warner.lock:
            waiting = {x.id for x in self.warner.units.open} if self.warner.on else ()
            table = export.rows(self.lines, self.warner.warns, self.warner.ai_rows, self.warner.names, self.source,
                                {**self.models, "context": self.models["context"] if self.ctx.calls else ""}, display.edit_text(self.edit), self.fixer.by_line(),
                                self.warner.cards, waiting, self.about, list(self.warner.compared.values()), self.warner.classifier)
        return (export.save(self.priv, self.run_id, table) if table else None), len(table)  # 디스크 쓰기는 잠금 밖에서 한다

    def export_qa(self):
        """질문·답 추출(LC-34). 반환: (경로, 질문 수)."""
        table = export.qa_rows(list(self.qa.rows))
        return (export.save(self.priv, self.run_id, table, "질문답", export.QA_FIELDS) if table else None), len(table)

    def _fix_stats(self):
        by = self.fixer.by_line().values()
        ms = [[t["ms"] / 1000 for t in ts if t["status"] == correct.APPLIED] for ts in by]
        last = [x[-1] for x in ms if x]  # 한 줄을 두 번 고쳤으면 나중 것의 시간이다
        return {"on": self.fixer.on, "lines": len(by), "applied": len(last), "calls": self.fixer.calls,
                "dropped": sum(any(t["status"] == correct.DROPPED for t in ts) for ts in by), "p50_ms": pct(last, 50), "p95_ms": pct(last, 95)}

    def stats(self):
        lat = [x["latency_s"] for x in self.lines if x.get("latency_s") is not None]
        done = [r for r in self.ctx.rows if "output_at_s" in r]
        return {**self.warner.stats(), "lines": len(self.lines), "shown": len(lat), "p50_ms": pct(lat, 50), "p95_ms": pct(lat, 95),
                "audio_s": round(self.received, 1), "rtf": round(self.busy / self.received, 3) if self.received and not self.streaming else None,
                "stt": self.stt_stats(),
                "gpu_mem_peak_mib": getattr(self.gpu, "peak", None), "context_on": self.ctx_on,
                "fix": self._fix_stats(), "context_calls": self.ctx.calls, "context_max": self.ctx.max_calls,
                "context_last": {k: done[-1].get(k) for k in ("tick_s", "call_status", "state_status", "update_latency_ms",
                                                              "prompt_tokens", "completion_tokens")} if done else None}

    def finish(self):
        """CSV·요약(시간·수치만)을 쓰고 요약을 돌려준다."""
        if not self.ended:
            self.end()
        if self.finished:
            return self.summary
        self.finished = True
        self.ctx.finish()
        self.warner.finish()
        self._subs_f.close()
        self._states_f.close()
        self._judg_f.close()
        mode = self.engine.label
        rows = [{"mode": mode, "idx": x["id"], "start_s": round(x["start"], 3), "end_s": round(x["end"], 3),
                 "chars": len(x["text"]), "confirmed_at_s": round(x["confirmed_at"], 3),
                 "played_end_clock_s": "" if x.get("played_end_clock") is None else round(x["played_end_clock"], 3),
                 "shown_clock_s": "" if "shown_clock" not in x else round(x["shown_clock"], 3),
                 "latency_ms": "" if x.get("latency_s") is None else round(x["latency_s"] * 1000, 1)} for x in self.lines]
        self.out_dir.mkdir(parents=True, exist_ok=True)
        write_csv(self.out_dir / f"live-{self.run_id}.csv", LINE_FIELDS, rows)
        write_csv(self.out_dir / f"live-context-{self.run_id}.csv", CTX_FIELDS, self.ctx.rows)
        wrows = [{"mode": mode, "warn_id": w["id"], "kind": w["kind"], "line_id": w["line_id"], "line_end_s": round(w["line_end"], 3),
                  "criterion_ids": "|".join(w["criteria"]), "shown_clock_s": "" if "shown_clock" not in w else round(w["shown_clock"], 3),
                  "latency_ms": "" if w.get("latency_s") is None else round(w["latency_s"] * 1000, 1),
                  "card_id": w["card"] or "", "card_state": w.get("state", "")} for w in self.warner.warns]
        write_csv(self.out_dir / f"live-warnings-{self.run_id}.csv", WARN_FIELDS, wrows)
        write_csv(self.out_dir / f"live-ai-{self.run_id}.csv", AI_FIELDS, self.warner.ai_rows)
        blank = lambda v: "" if v is None else round(v, 1)
        write_csv(self.out_dir / f"live-fix-{self.run_id}.csv", FIX_FIELDS, [
            {"mode": mode, "line_id": t["line_id"], "try_id": t["id"], "method": t["method"], "status": t["status"], "reason": t["reason"],
             "chars": len(self.lines[t["line_id"] - 1]["text"]), "fix_ms": blank(t.get("ms")), "ai_rtt_ms": blank(t.get("rtt_ms")),
             "prompt_tokens": blank(t.get("prompt_tokens")), "completion_tokens": blank(t.get("completion_tokens"))} for t in self.fixer.tries])
        s = self.stats()
        ok = [r for r in self.ctx.rows if r.get("call_status") == OK]
        upd = [r["update_latency_ms"] / 1000 for r in ok]
        toks = [r for r in ok if isinstance(r["prompt_tokens"], int) and isinstance(r["completion_tokens"], int)]
        self.summary = {
            "mode": mode, "device": self.engine.device, "model": self.engine.model_name,
            "fallback": self.engine.fallback or "없음",
            "settings": {"max_buffer_s": self.max_buffer, "min_silence_s": self.min_silence,
                         "partial_interval_s": self.partial_interval, "hint": "켬" if self.engine.hotwords else "끔"},
            "audio_s": s["audio_s"], "lines": s["lines"], "lines_shown": s["shown"],
            "latency_ms": {"p50": s["p50_ms"], "p95": s["p95_ms"], "n": s["shown"],
                           "note": "재생 시각 기준 말 끝 → 브라우저 화면 표시, 일시정지 제외"},
            "rtf": s["rtf"], "gpu_mem_peak_mib": s["gpu_mem_peak_mib"] if s["gpu_mem_peak_mib"] is not None else UNKNOWN,
            "gpu_mem_baseline_mib": getattr(self.gpu, "baseline", None) or UNKNOWN,
            "context": {"ticks": len(self.ctx.rows), "calls": self.ctx.calls, "max_calls": self.ctx.max_calls,
                        "valid": sum(r.get("state_status") == context.VALID for r in self.ctx.rows),
                        "invalid": sum(r.get("state_status") == context.INVALID for r in self.ctx.rows),
                        "update_latency_ms": {"n": len(upd), "p50": pct(upd, 50), "p95": pct(upd, 95)},
                        "tokens": {"prompt": sum(r["prompt_tokens"] for r in toks),
                                   "completion": sum(r["completion_tokens"] for r in toks)} if toks else UNKNOWN},
            "warnings": self._warn_summary(s),
            "pack": {"category": self.about["category"], "product": self.about["product"], "approved": self.about["approved_kind"]},  # 직접 적은 문구는 여기에 남기지 않는다
            "models": self.models, "edit": self.edit, "classifier": s["classifier"], "fix": s["fix"], "stt": s["stt"],
            "note": "재생 1회 기준. 경고는 검토 후보이며 법적 위반 판정이 아니다. 원문은 private 경로에만 있다.",
        }
        (self.out_dir / f"live-summary-{self.run_id}.json").write_text(
            json.dumps(self.summary, ensure_ascii=False, indent=2), encoding="utf-8")
        return self.summary


    def _warn_summary(self, s):
        w = self.warner
        per_min = lambda n: round(n / (self.received / 60), 2) if self.received else None
        rtt = [r["judge_rtt_ms"] / 1000 for r in w.ai_rows if isinstance(r.get("judge_rtt_ms"), float)]
        toks = [r for r in w.ai_rows if isinstance(r["prompt_tokens"], int) and isinstance(r["completion_tokens"], int)]
        status = {k: sum(r.get("status") == k for r in w.ai_rows) for k in (AI, AI_PASS, AI_GAP, AI_CAP, AI_STOP)}
        return {"rule": {"count": s["rule_warns"], "per_min": per_min(s["rule_warns"]),
                         "latency_ms": {"p50": s["rule_p50_ms"], "p95": s["rule_p95_ms"], "n": s["rule_shown"]}},
                "ai": {"count": s["ai_warns"], "per_min": per_min(s["ai_warns"]),
                       "latency_ms": {"p50": s["ai_p50_ms"], "p95": s["ai_p95_ms"], "n": s["ai_shown"]}},
                "ai_gap": {"count": s["ai_gaps"], "per_min": per_min(s["ai_gaps"]),
                           "reasons": {d: sum(r.get("detail") == d for r in w.ai_rows if r.get("status") == AI_GAP)
                                       for d in sorted({r.get("detail") for r in w.ai_rows if r.get("status") == AI_GAP})}},
                "cards": s["cards"], "no_card": s["no_card"], "first_ms": s["first_ms"], "final_ms": s["final_ms"], "parts_ms": s["parts_ms"],
                "ai_cap_lines": s["ai_caps"], "ai_stop_lines": s["ai_stops"], "ai_calls": w.calls, "ai_max_calls": w.max_calls, "ai_parallel": self.ai_parallel, "ai_time_limit_s": w.time_limit,
                "ai_status": status, "judge_rtt_ms": {"n": len(rtt), "p50": pct(rtt, 50), "p95": pct(rtt, 95)},
                "tokens": {"prompt": sum(r["prompt_tokens"] for r in toks),
                           "completion": sum(r["completion_tokens"] for r in toks)} if toks else UNKNOWN,
                "note": "경고 지연 = 말 끝(재생 시각) → 브라우저 카드 표시. 규칙은 걸린 줄의 끝, 결론은 묶은 발언의 끝부터. "
                        "first: 카드가 처음 뜰 때, final: 카드의 결론이 뜰 때, parts: AI가 답한 모든 발언의 받아쓰기, 문장 기다림, AI 답(대기 포함)"}


class _StateTap:
    """ContextLoop가 원문 파일에 쓰는 유효 상태를 화면 이벤트로도 낸다."""

    def __init__(self, session):
        self.s = session

    def write(self, line):
        self.s._states_f.write(line)
        d = json.loads(line)
        self.s._emit(type="state", tick_s=d["tick_s"], state=d["state"], view=display.state_text(d["tick_s"], d["state"]))


class SttBlocked(ValueError):
    """음성 인식을 쓸 수 없어 재생을 시작하지 않는다. lines: 화면에 크게 보일 [제목, 이유, 할 일]."""

    def __init__(self, lines):
        super().__init__(" · ".join(lines))
        self.lines = lines


class ClassifierGone(ValueError):
    """비교 모드를 골랐는데 분류기에 연결되지 않는다. now: 화면의 분류기 칸에 보일 지금 상태(classifier_now)."""

    def __init__(self, reason):
        self.now = classifier_now(reason=reason)
        super().__init__(f"분류기 연결 안 됨: {reason}. 분류기를 끄기로 바꿨습니다. 그대로 다시 누르면 분류기 없이 시작하고, 비교하려면 연결 확인을 먼저 눌러 주세요")


def classifier_now(cls=None, reason=""):
    """방금 확인한 분류기의 상태. 화면의 분류기 칸과 비교 표 위의 이름은 이것을 쓴다. 프로그램은 언제든 바뀌거나 꺼질 수 있어 확인한 시각을 함께 적는다."""
    text = f"분류기 연결됨: {cls.label}" if cls else f"분류기 연결 안 됨: {reason}"
    return {"connected": bool(cls), "label": cls.label if cls else "", "text": f"{text} · {dt.datetime.now():%H:%M:%S}에 확인"}


class App:
    """서버 상태: 엔진·모델 호출부는 한 번 만들고, 재생마다 Session을 새로 만든다(한 번에 하나).
    음성 인식은 서버를 켤 때 정한다. engine(Whisper)을 주면 그것을, None이면 재생마다 새 Transcribe 엔진을 쓴다."""

    def __init__(self, engine, client, executor_factory, out_dir, private_dir, gpu_factory=None, ctx_out=None,
                 ai_executor_factory=None, make_client=None, model_list=None, default_model=None, classifier=None,
                 transcribe_service=None, aws_usage=None, **opts):
        """make_client(용도 "judge"·"context", 모델 줄, 기준 목록)을 주면 재생마다 고른 모델로 호출부를 만든다. 안 주면 client와 judge_client를 쓴다.
        classifier: 분류기 프로그램의 포트(이 PC 안). None이면 연결하지 않는다."""
        self.make_client, self.classifier, self.text_run, self.using = make_client, classifier, None, {}  # using: 지금 재생이 쓰는 모델(용도별)
        self.models = model_list or models.read()
        self.default_model = models.pick(self.models, default_model or self.models[0]["model"])["model"]
        self.default_fix = next((m["model"] for m in self.models if m["place"] == models.LOCAL), models.WORDS_ONLY["model"])
        self.ai_executor_factory = ai_executor_factory or executor_factory
        self.engine, self.client, self.executor_factory = engine, client, executor_factory
        self.out_dir, self.private_dir, self.gpu_factory, self.ctx_out, self.opts = out_dir, private_dir, gpu_factory, ctx_out, opts
        self.session, self.lock = None, threading.Lock()
        self.transcribe, self.usage = transcribe_service, aws_usage
        self.mock = getattr(engine or transcribe_service, "label", "") == "모의"

    def stt_block(self):
        """재생을 시작할 수 없으면 [제목, 이유, 할 일], 시작할 수 있으면 []. AWS 로그인은 부를 때마다 확인해 다시 로그인하면 서버를 끄지 않아도 된다."""
        if self.engine:
            return []
        kind = self.usage.blocked() if self.transcribe else aws.NO_PROFILE
        if not kind:
            try:
                self.transcribe.login()
            except transcribe.AwsError as e:
                kind = e.kind
        return aws.guide(kind, aws.CANNOT) if kind else []

    def stt_view(self):
        """화면의 음성 인식 줄."""
        if self.engine:
            return {"name": "whisper", "text": "Whisper (PC 안)", "notice": "음성이 이 PC 밖으로 나가지 않습니다(AWS 연결 없음)", "block": []}
        return {"name": "transcribe", "text": "Transcribe (외부 전송)", "notice": (self.transcribe or aws.Service).notice, "block": self.stt_block()}

    def usage_view(self):
        s = self.session
        return self.usage.view(s.engine.sent_s if s and s.streaming else 0.0)

    def connect(self):
        """분류기에 연결해 본다. 안 되면 Failed."""
        if self.classifier is None:
            raise classifier.Failed("분류기 주소를 주지 않음(--classifier)")
        return classifier.connect(self.classifier)

    def classifier_view(self):
        try:
            return classifier_now(self.connect())
        except classifier.Failed as e:
            return classifier_now(reason=e)

    def pick_classifier(self, mode):
        """모드에 맞는 분류기. 끄기면 None. 시작할 때마다 연결을 확인한다: 프로그램이 바뀌었거나 꺼졌을 수 있다."""
        if mode not in (None, *MODES):
            raise ValueError("목록에 없는 분류기 모드입니다")
        if mode != "compare":
            return None
        try:
            return self.connect()
        except classifier.Failed as e:
            raise ClassifierGone(e) from None

    def text_start(self, text, ask=False, judge_model=None, mode=None, category=None, product=None, approved=None):
        """문장 시험을 시작한다(LC-58). ask가 True일 때만 AI 호출부를 만든다."""
        sentences, m, about = text_test.parse(text), models.pick(self.models, judge_model or self.default_model), packs.pick(category, product, approved)
        if not sentences:
            raise ValueError("시험할 문장을 적어 주세요")
        with self.lock:
            if self.text_run and not self.text_run.done():
                raise ValueError("앞의 문장 시험이 아직 끝나지 않았습니다. 끝나거나 멈춘 뒤에 다시 눌러 주세요")
            criteria, cls = self.opts.get("criteria", about["criteria"]), self.pick_classifier(mode)
            client = self.make_client("judge", m, criteria) if ask is True else None
            self.text_run = text_test.TextRun(sentences, about, criteria, client, f"모의({m['model']})" if self.mock else m["model"], cls, Path(self.private_dir),
                                              "mock" if self.mock else "real", self.opts.get("ai_parallel", 1), self.opts.get("ai_time_limit", 5.0))
            return self.text_run

    def get_text(self, run_id):
        if not self.text_run or self.text_run.id != run_id:
            raise KeyError(run_id)
        return self.text_run

    def start(self, context_on=False, ai_on=True, judge_model=None, context_model=None, mode=None, edits=None,
              fix_on=False, fix_model=None, qa_model=None, category=None, product=None, approved=None):
        # 잘못된 값은 지금 재생을 건드리기 전에 거절한다
        picked = {"judge": models.pick(self.models, judge_model or self.default_model),
                  "context": models.pick(self.models, context_model or self.default_model),
                  "fix": models.pick([models.WORDS_ONLY, *self.models], fix_model or self.default_fix), "qa": models.pick(self.models, qa_model or self.default_model)}
        edits, about = edit.check(edits), packs.pick(category, product, approved)
        if block := self.stt_block():
            raise SttBlocked(block)
        cls = self.pick_classifier(mode)
        opts, client = dict(self.opts), self.client
        criteria = opts.setdefault("criteria", about["criteria"])
        make = lambda use, m: self.make_client(use, m, criteria)
        if self.make_client:
            client, opts["judge_client"] = make("context", picked["context"]), make("judge", picked["judge"])
            opts["qa_client"] = make("qa", picked["qa"])
            if picked["fix"] is not models.WORDS_ONLY:
                opts["fix_client"] = make("fix", picked["fix"])
                if picked["fix"]["place"] == models.LOCAL:  # 호출 한도는 외부로 나가는 모델에만 둔다
                    opts["fix_max_calls"], opts["fix_warm"] = None, lambda m=picked["fix"]: make("warm", m).complete("가", {"text": "가"})
        with self.lock:
            if self.session and not self.session.finished:
                self._close(self.session)
            gpu = self.gpu_factory() if self.gpu_factory else None
            if gpu:
                gpu.__enter__()
            engine = self.engine or aws.Engine(self.transcribe, self.usage)
            self.session = Session(engine, client, self.out_dir, self.private_dir,
                                   executor=self.executor_factory(), ai_executor=self.ai_executor_factory(), fix_executor=self.ai_executor_factory(), gpu=gpu,
                                   ctx_out=self.ctx_out, classifier=cls, about=about,
                                   model_names={k: m["name"] if m is models.WORDS_ONLY else f"모의({m['model']})" if self.mock else m["model"] for k, m in picked.items()}, edits=edits, **opts)
            self.using = {k: m["model"] for k, m in picked.items()}
            self.session.set_context(context_on)
            self.session.warner.on = ai_on
            self.session.fixer.set_on(fix_on)
            return self.session

    def _close(self, s):
        s.end()
        summary = s.finish()
        if s.gpu:
            s.gpu.__exit__(None, None, None)
            summary["gpu_mem_peak_mib"] = s.gpu.peak if s.gpu.peak is not None else UNKNOWN
            (s.out_dir / f"live-summary-{s.run_id}.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        return summary

    def get(self, sid):
        s = self.session
        if not s or s.id != sid:
            raise KeyError(sid)
        return s


def make_handler(app, port_check=True):
    page = PAGE.read_text(encoding="utf-8").replace("/*EDIT_JS*/", EDIT_JS.read_text(encoding="utf-8")).encode("utf-8")  # 켤 때 한 번만 읽는다: 켜져 있는 동안 파일이 바뀌어도 화면과 서버가 어긋나지 않게

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):  # 요청 로그는 남기지 않는다
            pass

        def _send(self, code, body, ctype="application/json; charset=utf-8"):
            data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8", "replace")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            # 외부 주소를 못 불러오게 막는다(AC-3)
            self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                             "connect-src 'self'; media-src blob:; img-src 'none'; form-action 'none'; base-uri 'none'")
            self.end_headers()
            self.wfile.write(data)

        def _host_ok(self):  # 다른 이름으로 들어온 요청(DNS 재바인딩)을 거절한다
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
            return host in ("127.0.0.1", "localhost")

        def _body(self, limit):
            n = int(self.headers.get("Content-Length") or 0)
            if n < 0 or n > limit:
                if 0 < n <= 4 * limit:  # 읽고 버린 뒤 거절한다. 안 읽고 답하면 보내던 쪽 연결이 끊긴다(Windows 10053)
                    self.rfile.read(n)
                else:
                    self.close_connection = True
                raise ValueError("본문 크기 초과")
            return self.rfile.read(n)

        def do_GET(self):
            if not self._host_ok():
                return self._send(403, {"error": "host"})
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            if u.path == "/":
                return self._send(200, page, "text/html; charset=utf-8")
            if u.path == "/api/config":
                shown = [{"model": m["model"], "text": display.model_option(m), "notice": display.model_notice(m, app.mock)} for m in app.models]
                packs_view = [{"category": c, "needs_approved": p["needs_approved"], "products": p["products"],
                               "notice": "" if c == judge.COSMETIC else packs.NOT_MEASURED, "no_approved": packs.NO_APPROVED} for c, p in packs.read().items()]
                words = {**models.WORDS_ONLY, "text": "단어 목록만", "notice": "이 PC 안에서 단어 목록만으로 고칩니다. 자막이 밖으로 나가지 않습니다"}
                return self._send(200, {"models": shown, "default": app.default_model, "fix_models": [words, *shown],
                                        "default_fix": app.default_fix, "limits": edit.LIMITS, "packs": packs_view,
                                        "goods": {x["name"]: [f"{k}: {v}" for k, v in qa.goods(x["name"])["facts"]] for p in packs.read().values() for x in p["products"]},
                                        "stt": app.stt_view(), "classifier": app.classifier_view()})
            if u.path == "/api/classifier":
                return self._send(200, app.classifier_view())
            if u.path == "/api/text":
                try:
                    return self._send(200, app.get_text(q.get("id", "")).view())
                except KeyError:
                    return self._send(404, {"error": "session"})
            if u.path == "/api/usage":  # 금액 줄은 재생하지 않을 때도 1초마다 가져간다(LC-36)
                return self._send(200, app.usage_view() if app.usage else {"text": "AWS 사용 금액(추정) · 확인 불가", "level": "broken"})
            if u.path == "/api/events":
                try:
                    s = app.get(q.get("sid", ""))
                    since = int(q.get("since", 0))
                except (KeyError, ValueError):
                    return self._send(404, {"error": "session"})
                stats = s.stats()
                return self._send(200, {"events": s.events[since:], "stats": stats, "view": display.stats_view(stats)})
            self._send(404, {"error": "not found"})

        def do_POST(self):
            if not self._host_ok():
                return self._send(403, {"error": "host"})
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            try:
                if u.path == "/api/chunk":
                    pcm = self._body(MAX_CHUNK_BYTES)  # 본문을 먼저 읽는다: 모르는 재생이면 안 읽은 채 404를 보내 연결이 끊겼다(10053)
                    s = app.get(q.get("sid", ""))
                    clock, pos = float(q["clock"]), float(q["pos"]) if "pos" in q else None
                    if not math.isfinite(clock) or not math.isfinite(pos or 0):
                        raise ValueError("재생 시각")
                    return self._send(200, {"ok": s.feed(pcm, clock, pos), "received_s": round(s.received, 3)})
                body = json.loads(self._body(1 << 21 if u.path.startswith("/api/text/") else 65536) or b"{}")
                if u.path == "/api/text/check":  # 누르기 전에 문장 수와 AI에 몇 번 묻는지 알린다. 문장은 남기지 않는다
                    n, m = len(text_test.parse(body.get("text"))), models.pick(app.models, body.get("judge_model") or app.default_model)
                    return self._send(200, {"count": n, "ask": display.text_notice(n, m, app.mock)})
                if u.path == "/api/text/start":
                    run = app.text_start(body.get("text"), body.get("ask"), body.get("judge_model"), body.get("classifier"),
                                         body.get("category"), body.get("product"), body.get("approved"))
                    return self._send(200, {"id": run.id, "classifier_now": run.classifier and classifier_now(run.classifier), **run.view()})
                if u.path == "/api/text/stop":
                    app.get_text(body.get("id", "")).stop()
                    return self._send(200, {"ok": True})
                if u.path == "/api/text/export":  # 저장 위치는 서버가 정한다
                    run = app.get_text(body.get("id", ""))
                    try:
                        return self._send(200, {"view": f"{len(run.rows)}문장 저장: {run.export()}"})
                    except OSError as e:
                        return self._send(500, {"error": "export", "view": export.error_text(e)})
                if u.path == "/api/edit":  # 소리를 고치기 전에 값부터 검사한다
                    e = edit.check(body.get("edit"))
                    return self._send(200, {"edit": e, "edited": e != edit.NONE, "view": display.edit_text(e)})
                if u.path == "/api/start":
                    s = app.start(bool(body.get("context")), bool(body.get("ai", True)), body.get("judge_model"), body.get("context_model"),
                                  body.get("classifier"), body.get("edit"),
                                  bool(body.get("fix")), body.get("fix_model"), body.get("qa_model"),
                                  body.get("category"), body.get("product"), body.get("approved"))
                    return self._send(200, {"sid": s.id, "mode": s.engine.label, "device": s.engine.device,
                                            "model": s.engine.model_name, "using": app.using, "classifier": MODES["compare" if s.warner.classifier else "off"],
                                            "classifier_now": s.warner.classifier and classifier_now(s.warner.classifier), "pack": f"{s.about['category']} · {display.product_text(s.about)}", "settings": {
                                                "max_buffer_s": s.max_buffer, "min_silence_s": s.min_silence,
                                                "partial_interval_s": s.partial_interval, "hint": "켬" if s.engine.hotwords else "끔",
                                                "period_s": s.ctx.period, "max_calls": s.ctx.max_calls,
                                                "ai_max_calls": s.warner.max_calls, "ai_time_limit_s": s.warner.time_limit},
                                            "view": " · ".join([s.engine.label, display.device(s.engine.device), display.stt_settings(s)])})
                s = app.get(body.get("sid", ""))
                if u.path == "/api/fixed":  # 고친 줄을 1초 안에 그렸는지 화면이 잰 시간
                    return self._send(200, {"applied": s.fixer.shown(int(body["fix"]), float(body["ms"]))})
                if u.path == "/api/pause":
                    s.pause()
                    return self._send(200, {"ok": True})
                if u.path == "/api/fix":
                    s.fixer.set_on(bool(body.get("on")))
                    return self._send(200, {"on": s.fixer.on})
                if u.path == "/api/ask":
                    row = s.qa.ask(body.get("question"))
                    return self._send(200, {"status": row["status"], "evidence": [i for i, _ in row["evidence"]], "view": display.qa_view(row)})
                if u.path == "/api/shown":
                    lat = (s.warner.shown(int(body["warn"]), float(body["clock"])) if "warn" in body
                           else s.shown(int(body["id"]), float(body["clock"])))
                    return self._send(200, {"latency_ms": None if lat is None else round(lat * 1000, 1),
                                            "view": display.after_speech(None if lat is None else lat * 1000)})
                if u.path == "/api/context":
                    s.set_context(bool(body.get("on")))
                    return self._send(200, {"on": s.ctx_on})
                if u.path == "/api/ai":
                    s.warner.on = bool(body.get("on"))
                    return self._send(200, {"on": s.warner.on})
                if u.path == "/api/end":
                    s.end()
                    return self._send(200, {"ok": True})
                if u.path in ("/api/export", "/api/export_qa"):  # 저장 위치는 서버가 정한다. 요청에서는 sid만 읽는다
                    about = u.path == "/api/export_qa"
                    try:
                        path, n = s.export_qa() if about else s.export()
                    except OSError as e:
                        return self._send(500, {"error": "export", "view": export.error_text(e)})
                    return self._send(200, {"lines": n, "view": f"{n}{'개' if about else '줄'} 저장: {path}" if n else f"추출할 {'질문이' if about else '대사가'} 없습니다"})
                if u.path == "/api/finish":
                    with app.lock:
                        summary = app._close(s)
                    return self._send(200, {**summary, "view": display.summary_view(summary)})
            except KeyError:
                return self._send(404, {"error": "session"})
            except ClassifierGone as e:
                return self._send(400, {"error": str(e), "classifier_now": e.now})
            except SttBlocked as e:
                return self._send(400, {"error": str(e), "stt_stop": e.lines})
            except (ValueError, TypeError, IndexError) as e:
                return self._send(400, {"error": str(e)[:100]})
            self._send(404, {"error": "not found"})

    return Handler


def read_words(path):
    """한 줄에 한 단어. 빈 줄과 #으로 시작하는 줄은 뺀다."""
    return [w.strip() for w in Path(path).read_text(encoding="utf-8-sig").splitlines() if w.strip() and not w.startswith("#")]


def serve(app, port):
    return ThreadingHTTPServer((HOST, port), make_handler(app))


def main(argv=None):
    ap = argparse.ArgumentParser(description="로컬 시연 페이지: 재생 중인 소리를 실시간 자막으로")
    ap.add_argument("--mode", choices=["mock", "real"], default="mock")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--stt", choices=["transcribe", "whisper"], default="transcribe", help="음성 인식. whisper는 이 인자로만 쓸 수 있고, 그때만 모델을 불러온다")
    ap.add_argument("--max-buffer", type=float, default=2.0, help="강제 받아쓰기 버퍼(초). PR #6 결과 기본 2")
    ap.add_argument("--min-silence", type=float, default=0.3, help="발화를 닫는 무음 길이(초). PR #6 결과 기본 0.3")
    ap.add_argument("--partial-interval", type=float, default=1.0, help="확정 전 자막 갱신 간격(초)")
    ap.add_argument("--words", help="단어 힌트 목록 파일(한 줄에 한 단어, 저장소 밖). 주면 힌트 켬")
    ap.add_argument("--fix-words", help="자막 정정에 쓸 단어 목록 파일(형식은 --words와 같음). 안 주면 --words의 목록을 쓴다")
    ap.add_argument("--fix-max-calls", type=int, default=120, help="재생 1회당 자막 정정의 외부 모델 호출 상한")
    ap.add_argument("--qa-max", type=int, default=30, help="재생 1회당 질문 상한")
    ap.add_argument("--period", type=float, default=10.0, help="방송 상태 주기(초)")
    ap.add_argument("--window", type=float, default=60.0, help="방송 상태 자막 창(초)")
    ap.add_argument("--max-calls", type=int, default=30, help="재생 1회당 방송 상태 호출 상한")
    ap.add_argument("--ai-max-calls", type=int, default=300, help="재생 1회당 AI 판정 호출 상한")
    ap.add_argument("--ai-parallel", type=int, default=3, help="동시에 하는 AI 판정 수")
    ap.add_argument("--mock-judge-delay", type=float, default=0.0, help="모의 모드에서 AI 판정이 답하는 데 걸리는 시간(초)")
    ap.add_argument("--mock-fix-delay", type=float, default=0.0, help="모의 모드에서 자막 정정이 답하는 데 걸리는 시간(초)")
    ap.add_argument("--ai-time-limit", type=float, default=5.0, help="AI 판정 시간 제한(초). 넘으면 AI 공백")
    ap.add_argument("--timeout", type=float, default=60.0)
    ap.add_argument("--model", help="처음에 골라 둘 AI 모델. lc/data/models.json에 있는 이름만 된다(기본: 목록의 첫 줄)")
    ap.add_argument("--stt-model", default="large-v3-turbo")
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--compute-type", default="float16")
    ap.add_argument("--cpu-model", default="small")
    ap.add_argument("--classifier", help="분류기 프로그램의 주소. 이 PC 안의 127.0.0.1:포트 만 된다(예: 127.0.0.1:8766). 안 주면 분류기를 쓰지 않는다")
    ap.add_argument("--out", default="results")
    ap.add_argument("--private-dir", default=str(Path.home() / ".lc-private" / "live"), help="자막·방송 상태 원문 폴더(저장소 밖)")
    ap.add_argument("--aws-profile", help="Transcribe에 쓸 이 PC의 AWS 로그인 프로필 이름. 실제 모드의 Transcribe에 필요하다")
    ap.add_argument("--aws-daily-limit", type=float, default=1.0, help="하루 Transcribe 금액 한도(달러). 닿으면 Transcribe를 멈춘다")
    ap.add_argument("--aws-usage-file", help="금액 기록 파일(저장소 밖). 기본: 실제 ~/.lc-private/aws-usage.json, 모의 aws-usage-mock.json")
    args = ap.parse_args(argv)
    if not args.aws_daily_limit > 0:
        ap.error("--aws-daily-limit은 0보다 커야 한다")
    if args.ai_parallel < 1:
        ap.error("--ai-parallel은 1 이상이어야 한다")
    private = Path(args.private_dir).resolve()
    if any((d / ".git").exists() for d in (private, *private.parents)):
        ap.error("--private-dir은 git 저장소 밖의 폴더여야 한다. 자막과 시험한 문장의 원문이 들어간다")
    try:
        cls_port = classifier.port_of(args.classifier) if args.classifier is not None else None
    except ValueError as e:
        ap.error(str(e))

    try:
        model_list = models.read()
        default = models.pick(model_list, args.model or model_list[0]["model"])
    except ValueError as e:
        ap.error(f"모델 목록(lc/data/models.json): {e}")
    whisper = args.stt == "whisper"
    if args.mode == "real":
        engine = stt.WhisperEngine(None, 0, 0, args.stt_model, args.device, args.compute_type, args.cpu_model) if whisper else None
        executor_factory, gpu_factory = lambda: ThreadPoolExecutor(1), stt.GpuMemPeak
        limits = {"judge": args.ai_time_limit, "fix": correct.LIMIT_S}
        make_client = lambda use, m, criteria: OllamaClient(m["model"], timeout=limits.get(use, args.timeout), think=m.get("think"),
                                                  options={"temperature": 0} if use == "fix" else None)
        if whisper:
            print(f"자막: {display.device(engine.device)} · 모델 {engine.model_name}. 음성을 외부로 전송하지 않습니다.")
        print(f"AI 판정(처음부터 켜짐)과 방송 상태(처음에는 꺼짐): {display.model_option(default)}. {display.model_notice(default, False)}. 화면에서 바꿀 수 있습니다.")
        print(f"방송 상태는 한 번 재생에 최대 {args.max_calls}회 호출합니다.")
        service = aws.Service(args.aws_profile) if args.aws_profile and not whisper else None
        if not whisper:
            print("음성 인식: Amazon Transcribe. 재생하면 음성이 AWS(서울)로 전송됩니다.")
    else:
        engine, executor_factory, gpu_factory = MockLiveEngine() if whisper else None, SyncExecutor, None
        mocks = {"judge": lambda c: MockLiveJudge(c, args.mock_judge_delay), "fix": lambda c: correct.MockFixClient(args.mock_fix_delay),
                 "warm": lambda c: correct.MockFixClient(), "qa": lambda c: qa.MockQaClient(), "context": lambda c: context.MockContextClient()}
        make_client = lambda use, m, criteria: mocks[use](criteria)
        service = aws.MockService(words=[w for x in MockLiveEngine.PHRASES for w in (x + ".").split()])
        print("모의 모드: 자막과 AI 답은 정해진 예시입니다. 외부로 보내는 것은 없습니다. 음성 인식도 모의입니다.")
    rate = usage.price()["usd_per_second"]
    ledger = aws.Usage(args.aws_usage_file or Path.home() / ".lc-private" / ("aws-usage.json" if args.mode == "real" else "aws-usage-mock.json"),
                         rate, args.aws_daily_limit)
    print(f"AWS 사용 금액(추정): 하루 한도 ${args.aws_daily_limit:.2f}" + (" · 기록 파일을 읽지 못해 확인 불가, Transcribe를 막습니다" if ledger.broken else ""))
    print(f"AI 판정: 동시에 {args.ai_parallel}건까지, 한 번 재생에 최대 {args.ai_max_calls}회. {args.ai_time_limit:g}초 안에 답이 없으면 "
          "'판정 못 함'으로 표시하고 다시 묻지 않습니다.")
    if args.words and engine:
        engine.hotwords = " ".join(read_words(args.words)) or None
    fix_words = read_words(args.fix_words or args.words) if args.fix_words or args.words else []
    print(f"자막 정정(처음에는 꺼짐): 단어 목록 {len(fix_words)}개. 화면에서 켭니다." + ("" if fix_words else " 목록은 --fix-words로 줍니다."))
    app = App(engine, None, executor_factory, args.out, args.private_dir, gpu_factory,
              ai_executor_factory=lambda: ThreadPoolExecutor(args.ai_parallel), ai_parallel=args.ai_parallel,
              max_buffer=args.max_buffer, min_silence=args.min_silence, partial_interval=args.partial_interval,
              period=args.period, window=args.window, max_calls=args.max_calls,
              make_client=make_client, model_list=model_list, default_model=default["model"], classifier=cls_port,
              ai_max_calls=args.ai_max_calls, ai_time_limit=args.ai_time_limit,
              fix_words=fix_words, fix_max_calls=args.fix_max_calls, qa_max=args.qa_max, transcribe_service=service, aws_usage=ledger)
    httpd = serve(app, args.port)
    print(f"자막 설정: {display.settings(args.max_buffer, args.min_silence, '켬' if engine.hotwords else '끔') if engine else display.TRANSCRIBE_SETTINGS}")
    for x in app.stt_block():
        print(f"[확인 필요] {x}")
    print(app.classifier_view()["text"] + ". 처음에는 끄기입니다. 화면에서 비교로 바꿉니다.")
    print(f"브라우저에서 열기: http://{HOST}:{httpd.server_address[1]}/  (끝내려면 Ctrl+C)", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if app.text_run:
            app.text_run.stop()  # 남은 문장을 묻느라 끝나지 않는 일이 없게 한다
        if app.session and not app.session.finished:
            app._close(app.session)
        ledger.flush()
        httpd.server_close()


if __name__ == "__main__":
    main()
