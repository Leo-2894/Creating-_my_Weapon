"""문장 시험(LC-58): 붙여 넣은 문장을 하나씩 규칙, 분류기, LLM으로 판정해 나란히 견준다.

문장은 서로 이어진 말로 보지 않는다. 문장은 메모리와 사용자가 저장한 표(저장소 밖)에만 있고, 로그와 results/에는 남기지 않는다.
LLM의 답은 정답이 아니라 비교 기준이다.
"""
import datetime as dt
import re
import secrets
import threading
from concurrent.futures import ThreadPoolExecutor

from app import judge
from . import display, export, packs, versus

MAX_SENTENCES, MAX_CHARS = 50, 300
FIELDS = ["번호", "문장", "규칙", "규칙 기준", "걸린 단어", "분류기", "분류기가 건 유형", *(f"점수: {c}" for c in packs.CLAIMS), "분류기 실패 이유",
          "LLM", "LLM 기준", "LLM 이유", "의견이 다른가", "분류기 이름", "LLM 모델", "상품군", "상품"]


def parse(text):
    """한 줄에 한 문장. 빈 줄은 뺀다. 엑셀은 줄바꿈이 든 칸을 큰따옴표로 감싸 복사하므로 그런 칸은 한 문장으로 되돌린다.
    한도를 넘으면 ValueError. 이유에 문장을 옮겨 적지 않는다."""
    if not isinstance(text, str):
        raise ValueError("문장은 글로 적어 주세요")
    text = re.sub(r"\r\n?", "\n", display.clean(text))
    text = re.sub(r'(?m)^"((?:[^"]|"")*)"$', lambda m: m[1].replace("\n", " ").replace('""', '"') if "\n" in m[1] else m[0], text)
    out = [" ".join(x.split()) for x in text.split("\n") if x.strip()]
    if len(out) > MAX_SENTENCES:
        raise ValueError(f"문장이 {len(out)}개입니다. 한 번에 {MAX_SENTENCES}개까지 시험할 수 있습니다")
    if long := [f"{i}번째({len(x)}자)" for i, x in enumerate(out, 1) if len(x) > MAX_CHARS]:
        raise ValueError(f"문장 하나는 {MAX_CHARS}자까지입니다. 넘은 문장: {', '.join(long[:5])}" + (f" 외 {len(long) - 5}개" if len(long) > 5 else ""))
    return out


class TextRun:
    """붙여 넣은 문장 한 묶음. client가 None이면 LLM을 부를 길이 없다. classifier가 None이면 분류기에도 보내지 않는다."""

    def __init__(self, sentences, about, criteria, client, model, classifier, private_dir, label, parallel=3, time_limit=5.0):
        self.id, self.about, self.criteria = secrets.token_hex(8), about, criteria
        self.client, self.model, self.classifier, self.time_limit = client, model if client else "", classifier, time_limit
        self.dir, self.run_id = private_dir, f"{label}-{dt.datetime.now():%Y%m%d-%H%M%S}"
        self.names = {c["id"]: c["name"] for c in criteria}
        self.stopped, self.calls, self.lock = threading.Event(), 0, threading.Lock()
        self.rows = []
        for i, text in enumerate(sentences, 1):
            hits = judge.rule_hits(text, criteria)
            self.rows.append(versus.row(i, text, list(dict.fromkeys(c for c, _ in hits)), list(dict.fromkeys(w for _, w in hits)), classifier, client))
        # 분류기는 한 번에 하나씩 묻는다. LLM을 기다리지 않게 따로 둔다
        for on, workers, work in ((classifier, 1, self._classify), (client, parallel, self._ask)):
            if on:
                pool = ThreadPoolExecutor(workers)
                for row in self.rows:
                    pool.submit(work, row)
                pool.shutdown(wait=False)

    def _classify(self, row):
        if self.stopped.is_set():
            row.update(cls=versus.NOT_ASKED)
        else:
            versus.classify(self.classifier, row)

    def _ask(self, row):
        with self.lock:
            stopped = self.stopped.is_set()
            self.calls += not stopped
        if stopped:
            row.update(llm=versus.UNJUDGED, llm_why="멈춰서 묻지 않음")
            return
        try:
            call, status, data, reason = judge.judge({"id": f"L{row['id']}", "text": row["text"]}, self.client, self.criteria, "",
                                                     self.about["category"], self.about["approved"])
            if call.rtt_ms is not None and call.rtt_ms > self.time_limit * 1000:
                status, reason = None, "시간 제한 초과"
            if status == judge.VALID:
                ids = data["criterion_ids"]
                row.update(llm=versus.BAD if ids else versus.GOOD, llm_ids=ids, llm_why=display.clean(data["explanation"]))
            else:
                row.update(llm=versus.UNJUDGED, llm_why=display.gap_reason(reason or call.status))
        except Exception:
            row.update(llm=versus.UNJUDGED, llm_why="예상 밖 오류")

    def stop(self):
        """아직 묻지 않은 문장은 묻지 않는다. 묻고 있던 것은 답을 받는다."""
        with self.lock:
            self.stopped.set()

    def done(self):
        return not any(map(versus.waiting, self.rows))

    def view(self):
        """화면의 표. 글자는 여기서 모두 만든다."""
        rows = [dict(r) for r in self.rows]
        n, c, left = len(rows), versus.count(rows), sum(map(versus.waiting, rows))
        asked, on = bool(self.client), bool(self.classifier)
        no_llm, no_cls = "AI에 묻지 않음", "분류기 꺼짐"
        counts = [
            f"LLM이 위반이라고 한 문장: {c['llm_bad']}개" if asked else f"LLM이 위반이라고 한 문장: {no_llm}",
            "그 가운데 " + (f"규칙이 잡은 문장 {c['rule_caught']}개, 분류기가 잡은 문장 " + (f"{c['cls_caught']}개" if on else f"({no_cls})") if asked else f"잡은 문장: {no_llm}"),
            "분류기가 놓친 문장(LLM은 위반, 규칙과 분류기는 안 걸림): " + (no_llm if not asked else f"{c['cls_missed']}개" if on else no_cls),
            "줄일 수 있는 LLM 호출(규칙과 분류기가 모두 안 걸린 문장): " + (f"{c['can_skip']}개" if on else no_cls)]
        state = "끝" if not left else "멈추는 중" if self.stopped.is_set() else "시험 중"
        notes = [f"{state} · {n - left}/{n}문장 · AI 호출 {self.calls}번"]
        notes += [f"LLM이 판정 못 한 문장 {c['unjudged']}개는 위반이나 정상으로 세지 않았습니다"] * bool(c["unjudged"])
        notes += [f"분류기가 답하지 못한 문장 {c['cls_failed']}개는 놓친 문장과 줄일 수 있는 호출에 세지 않았습니다"] * bool(c["cls_failed"])
        return {"done": not left, "rows": [versus.cells(r, self.names, self.classifier, self.about["claim_types"]) for r in rows], "counts": counts, "notes": notes,
                "about": f"{self.about['category']} · {display.product_text(self.about)}",
                "classifier": f"분류기: {self.classifier.label}" if on else no_cls, "model": f"LLM: {self.model}" if asked else no_llm}

    def table(self):
        name = self.classifier.label if self.classifier else ""
        out = []
        for r in [dict(x) for x in self.rows]:
            hit = self.classifier.flagged(r["scores"]) if r["scores"] else []
            points = [r["scores"][c] if r["scores"] else "" for c in packs.CLAIMS]
            out.append([r["id"], export.safe(r["text"]), r["rule"], export.safe(display.criteria_text(r["rule_ids"], self.names)), export.safe(", ".join(r["words"])),
                        r["cls"], ", ".join(hit), *points, r["cls_why"], r["llm"], export.safe(display.criteria_text(r["llm_ids"], self.names)),
                        export.safe(r["llm_why"]), "다름" if versus.differs(r) else "", export.safe(name), export.safe(self.model),
                        self.about["category"], export.safe(display.product_text(self.about))])
        return out

    def export(self):
        """표를 저장소 밖 폴더의 새 CSV로 쓴다. 폴더는 저장할 때 만든다."""
        folder = self.dir / self.run_id
        folder.mkdir(parents=True, exist_ok=True)
        return export.save(folder, self.run_id, self.table(), "문장시험", FIELDS)
