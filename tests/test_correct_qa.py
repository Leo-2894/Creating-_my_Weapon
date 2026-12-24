"""자막 정정(LC-33)과 질문 답변(LC-34, LC-52). STT·AI는 모의 객체, 문장은 모두 합성이다."""
import contextlib
import csv
import io
import json
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor

from lc import context, correct, display, export, live, measure, qa
from app.model_client import ERROR, OK, TIMEOUT, CallResult
from lc.runner import load
from test_live import SYN, Base, FakeJudge, feed_all, read_export, tone_pcm
from test_model_edit import ModelServer as _ModelServer

CRITERIA = load("criteria.json")["criteria"]


class Say:
    """정해 둔 답을 차례로 하는 모의 호출부."""

    def __init__(self, *answers, gate=None):
        self.answers, self.gate, self.prompts = list(answers), gate, []

    def complete(self, prompt, item):
        self.prompts.append(prompt)
        if self.gate:
            self.gate.wait(10)
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a if isinstance(a, CallResult) else CallResult(OK, a if isinstance(a, str) else json.dumps(a, ensure_ascii=False), 5.0, 10, 5)


class Safety(unittest.TestCase):  # 다-1: 안전장치 ①~⑤
    def why(self, a, b, **kw):
        return correct.unsafe(a, b, CRITERIA, **kw)

    def test_numbers_prices_units(self):
        for a, b in (("오늘만 삼만 원에 드려요", "오늘만 삼천 원에 드려요"), ("삼만원입니다", "사만원입니다"), ("30,000원이에요", "3,000원이에요"),
                     ("1.5배 진해요", "15배 진해요"), ("용량은 50ml예요", "용량은 50g예요"), ("삼십 밀리 담았어요", "삼십 그램 담았어요"),
                     ("두 병 드려요", "세 병 드려요"), ("하나 더 드려요", "둘 더 드려요"), ("이 삼만 원짜리", "이삼만 원짜리"),
                     ("10 5개", "105개"), ("원 플러스 원", "투 플러스 원"), ("이만 원 할인", "기만 원 할인"), ("산만 원이에요", "삼만 원이에요"),
                     ("50% 할인", "15% 할인"), ("크림 좋아요", "크림 두 개 좋아요"), ("스무 개 한정", "서른 개 한정"), ("반값이에요", "제값이에요")):
            self.assertEqual(self.why(a, b), correct.NUMBER, (a, b))

    def test_numbers_with_any_unit(self):  # R1-1: 단위 목록에 없는 말이 와도 수와 단위가 바뀌면 버린다
        for a, b in (("하루에 두 알 드세요", "하루에 세 알 드세요"), ("한 스틱 드려요", "두 스틱 드려요"), ("오십 미리 담았어요", "오십 그람 담았어요"),
                     ("두 캡슐 드세요", "네 캡슐 드세요"), ("한 정 드세요", "두 정 드세요"), ("세 사람 써요", "네 사람 써요"), ("두 켤레 드려요", "세 켤레 드려요"),
                     ("한 튜브 드려요", "두 튜브 드려요"), ("한 줌 넣어요", "두 줌 넣어요"), ("두 군데 발라요", "세 군데 발라요"), ("두 묶음 드려요", "세 묶음 드려요"),
                     ("한 벌 드려요", "두 벌 드려요"), ("두 꼬집 넣어요", "세 꼬집 넣어요"), ("한 국자 넣어요", "두 국자 넣어요"), ("삼 스틱 드려요", "오 스틱 드려요"),
                     ("이 스틱 드려요", "삼 스틱 드려요"), ("두스틱 드려요", "세스틱 드려요"), ("두 알 드세요", "두 캡슐 드세요"), ("두 알 드세요", "알 드세요"),
                     ("한두 알 드세요", "두세 알 드세요"), ("열두 알 드세요", "열세 알 드세요"), ("서너 알 드세요", "두어 알 드세요"), ("이틀 쓰세요", "사흘 쓰세요"),
                     ("50 미리그람", "50 미리리터"), ("두 주먹 넣어요", "두 주걱 넣어요")):
            for x, y in ((a, b), (b, a)):
                self.assertEqual(self.why(x, y), correct.NUMBER, (x, y))

    def test_numbers_joined_to_other_words(self):  # R2-1: 수를 다른 말에 붙여 써도 버린다
        pairs = [("두알식 드세요", "세알씩 드세요"), ("열한스틱 드려요", "열두스틱 드려요"), ("하루두알 드세요", "하루세알 드세요"), ("총두스틱 드려요", "총세스틱 드려요"),
                 ("두알 드세요", "두정 드세요"), ("알 드세요", "두알 드세요"), ("총한 알 드세요", "총세 알 드세요"), ("하루두 알 드세요", "하루두 정 드세요")]
        for u, v in (("스쿱", "펌프"), ("앰플", "캡슐"), ("롤", "볼"), ("미리", "그람")):
            for m, n in (("한", "네"), ("다섯", "여섯"), ("열두", "열세"), ("삼", "오"), ("이십", "삼십"), ("서너", "두어")):
                pairs += [(f"{m}{u}식 드려요", f"{n}{u}씩 드려요"), (f"매일{m}{u} 드려요", f"매일{n}{u} 드려요"), (f"{m}{u} 드려요", f"{m}{v} 드려요"),
                          (f"{u} 드려요", f"{m}{u} 드려요"), (f"하루{u} 드려요", f"하루{n}{u} 드려요")]
        for a, b in pairs:
            for x, y in ((a, b), (b, a)):
                self.assertEqual(self.why(x, y), correct.NUMBER, (x, y))

    def test_numbers_joined_to_the_word_before(self):  # R3-1: 앞말에 붙은 수, 예외로 둔 말과 비슷한 수
        pairs = [(f"{p}반 알 드세요", f"{p}{x} 알 드세요") for p in ("식후", "식전", "오전", "오후", "매일") for x in ("한", "")]
        pairs += [("총 스틱 드려요", "총오 스틱 드려요"), ("총 캡슐 드려요", "총구 캡슐 드려요"), ("식후반알 드세요", "식후반정 드세요"), ("식후 반 알 드세요", "식후 반 정 드세요"),
                  ("하루 이 알 드세요", "하루 이 정 드세요"), ("총한알 드세요", "총한 정 드세요"), ("총 오알 드세요", "총오 정 드세요"), ("두 포 드려요", "두 포기 드려요"),
                  ("세안 드려요", "세알 드려요"), ("세럼 드려요", "세알 드려요"), ("오전 드려요", "오정 드려요"), ("세포 드려요", "세포기 드려요")]
        # R4-1: 띄어 쓴 앞말의 "전·후·초·중"에 붙은 "반"도 수로 본다
        pairs += [(f"{p}반 알 드세요", f"{p}{x} 알 드세요") for p in ("식사 전", "식사 후", "행사 초", "식사 중") for x in ("한", "")] + [("식사 후반알 드세요", "식사 후반정 드세요")]
        for a, b in pairs:
            for x, y in ((a, b), (b, a)):
                self.assertEqual(self.why(x, y), correct.NUMBER, (x, y))
        for a, b in (("세럽 발라요", "세럼 발라요"), ("일반 재품이에요", "일반 제품이에요"), ("후반 방송이애요", "후반 방송이에요"), ("한 번 발라 주세오", "한 번 발라 주세요"), ("구성이 조아요", "구성이 좋아요")):
            self.assertEqual(self.why(a, b), "", (a, b))

    def test_negative_prefixes(self):  # R1-2
        for a, b in (("교환은 불가해요", "교환은 가능해요"), ("불가능합니다", "가능합니다"), ("미포함이에요", "포함이에요"), ("비추천합니다", "추천합니다"),
                     ("미개봉 제품이에요", "개봉 제품이에요"), ("불필요해요", "필요해요"), ("배송비 제외예요", "배송비 포함예요")):
            for x, y in ((a, b), (b, a)):
                self.assertEqual(self.why(x, y), correct.NEGATION, (x, y))

    def test_normal_fixes_near_numbers_and_negations_pass(self):
        for a, b in (("두 재품 모두 조아요", "두 제품 모두 좋아요"), ("한 방울만 발라 주세오", "한 방울만 발라 주세요"), ("두병 드려요", "두 병 드려요"),
                     ("오늘은 두 병 모두 드려오", "오늘은 두 병을 모두 드려요"), ("오이 추출믈이에요", "오이 추출물이에요"), ("이 크림은 순해오", "이 크림은 순해요"), ("세럼 발라 보새요", "세럼 발라 보세요"),
                     ("삼만 원에 드려오", "삼만 원에 드려요"), ("하루 두 번 바르새요", "하루 두 번 바르세요"), ("미백 기능성이애요", "미백 기능성이에요"),
                     ("불가리아 장미수애요", "불가리아 장미수예요"), ("교환은 불가해오", "교환은 불가해요"), ("추천한 재품", "추천한 제품"), ("두피에도 조아요", "두피에도 좋아요")):
            self.assertEqual(self.why(a, b), "", (a, b))

    def test_negation(self):
        for a, b in (("피부가 안 당겨요", "피부가 당겨요"), ("자극이 없어요", "자극이 있어요"), ("치료제가 아닙니다", "치료제가 맞습니다"),
                     ("끈적이지 않아요", "끈적이지요"), ("바르지 마세요", "바르세요"), ("무향 크림이에요", "유향 크림이에요"), ("좋아요 정말", "못 좋아요 정말")):
            self.assertEqual(self.why(a, b), correct.NEGATION, (a, b))

    def test_violation_words(self):
        for a, b in (("피부 제생 크림", "피부 재생 크림"), ("최고의 크림이에요", "최근의 크림이에요"), ("피부 재생 크림", "피부 재상 크림")):
            self.assertEqual(self.why(a, b), correct.VIOLATION, (a, b))
        self.assertEqual(self.why("피부 제생 크림", "피부 재생 크림", by_words=True), correct.VIOLATION)  # 1단계에도 적용한다

    def test_change_over_30_percent(self):
        a = "가나다라마바사아자차"
        self.assertEqual(self.why(a, "거너더라마바사아자차"), "")  # 꼭 30%는 된다
        self.assertEqual(self.why(a, "거너더러마바사아자차"), correct.CHANGE)
        self.assertEqual(self.why(a, "거너더러마바사아자차", by_words=True), "")
        self.assertEqual(self.why(a, "거너더러마바사아자차", base="거너더러마바사아자차"), "")  # 1단계가 바꾼 글자는 세지 않는다

    def test_safe_changes_pass(self):
        for a, b in (("라벤다 향이 나요", "라벤더 향이 나요"), ("안녕하세요 오늘 방송", "안녕하세요 오늘 방성"), ("이 크림은 사용감이 조아요", "이 크림은 사용감이 좋아요"),
                     ("안내 문장 3.0초", "안내 문구 3.0초"), ("구성이 조아요", "구성이 좋아요"), ("매일 바르세요", "내일 바르세요"),
                     ("삼만 원에 라벤다 비누", "삼만원에 라벤더 비누"), ("50ml 세름 두 병", "50ml 세럼 두 병")):
            self.assertEqual(self.why(a, b), "", (a, b))

    def test_answer_format(self):
        for bad in ("{깨진", "[]", '"글"', "{}", '{"text": 3}', '{"text": " "}', '{"text": "가\\n나"}', '{"text": "【가나】"}', '{"text": "가나*"}',
                    '{"text": "漢字 가나"}', "null"):
            self.assertEqual(correct.parse(bad, "가나", [])[1], correct.FORMAT, bad)
        self.assertEqual(correct.parse('{"text": " 가나. "}', "가나", []), ("가나.", ""))


class WordList(unittest.TestCase):  # 1단계
    def test_similar_sounds(self):
        words = ["라벤더", "캐모마일", "보습", "세럼", "수제비누", "모이스트 라운지"]
        for a, b in (("라벤다 향이", "라벤더 향이"), ("케모마일이 들어", "캐모마일이 들어"), ("쎄럼 발라", "세럼 발라"), ("수재비누로", "수제비누로"),
                     ("모이스트 나운지 크림", "모이스트 라운지 크림")):
            self.assertEqual(correct.by_words(a, words), b)
        for same in ("이런 모습 보세요", "보습 크림", "모이스트라운지", "오늘 라이브 시작", "수제 비누", ""):
            self.assertEqual(correct.by_words(same, words), same)
        self.assertEqual(correct.by_words("라벤다", []), "라벤다")


class Fixes(Base):  # 다-1, 다-2
    def make(self, client=None, words=(), **kw):
        s = self.session(criteria=kw.pop("criteria", CRITERIA), fix_client=client, fix_words=words, **kw)
        s.fixer.set_on(True)
        return s

    def line(self, s, text, shown=True):
        x = {"id": len(s.lines) + 1, "start": len(s.lines) * 2.0, "end": len(s.lines) * 2.0 + 1.5, "text": text, "confirmed_at": 2.0}
        s.lines.append(x)
        if shown:
            s.shown(x["id"], 2.0)
        s.warner.step([x], close=True)
        s.fixer.on_line(x)
        return x

    def fixes(self, s):
        return [e for e in s.events if e["type"] == "fix"]

    def test_off_by_default(self):
        c = Say()
        s = self.session(fix_client=c, fix_words=["라벤더"])
        self.line(s, "라벤다 향")
        self.assertEqual((c.prompts, self.fixes(s), display.fix_text(s.stats()["fix"])), ([], [], "꺼짐"))
        s.finish()

    def test_one_second_limit(self):
        for ms, ok in ((999.9, True), (1000, True), (1000.1, False)):
            s = self.make(words=["라벤더"])
            x = self.line(s, "라벤다 향")
            ev, = self.fixes(s)
            self.assertEqual((ev["limit_ms"], ev["before"], ev["parts"]), (1000, "라벤다 향", [["라벤더", True], ["향", False]]))
            self.assertEqual(s.fixer.shown(ev["fid"], ms), ok)
            self.assertEqual(s.fixer.shown(ev["fid"], 1), ok)  # 다시 알려 와도 결과를 바꾸지 않는다
            self.assertEqual((s.screen_text(x), x["text"]), ("라벤더 향" if ok else "라벤다 향", "라벤다 향"))
            if not ok:
                self.assertEqual(s.fixer.tries[0]["reason"], correct.LATE)
            for bad in (float("nan"), -1, float("inf")):
                self.assertRaises(ValueError, s.fixer.shown, ev["fid"], bad)
            self.assertRaises(IndexError, s.fixer.shown, 0, 1)
            s.finish()

    def test_late_answer_is_not_sent(self):
        s = self.make()
        now = [0.0]
        s.fixer.now = lambda: now[0]

        class Slow:
            def complete(self, prompt, item):
                now[0] += 1.01
                return CallResult(OK, json.dumps({"text": "라벤더 향"}, ensure_ascii=False), 1010.0)
        s.fixer.client = Slow()
        self.line(s, "라벤다 향")
        self.assertEqual((self.fixes(s), s.fixer.tries[-1]["status"], s.fixer.tries[-1]["reason"]), ([], correct.DROPPED, correct.LATE))
        s.finish()

    def test_waiting_line_past_the_limit_is_not_asked(self):
        s = self.make(c := Say())
        now = [0.0]
        s.fixer.now = lambda: now[0]
        x = {"id": 1, "start": 0.0, "end": 1.0, "text": "가나다", "shown_at": 0.0, "confirmed_at": 1.0}
        s.lines.append(x)
        now[0] = 1.5
        s.fixer.on_line(x)
        self.assertEqual((c.prompts, s.fixer.calls, s.fixer.tries[-1]["reason"]), ([], 0, correct.LATE))
        s.finish()

    def test_unsafe_and_failed_answers_are_dropped(self):
        cases = [("삼만 원에 드려요", {"text": "삼천 원에 드려요"}, correct.NUMBER), ("자극이 없어요", {"text": "자극이 있어요"}, correct.NEGATION),
                 ("피부 재생 크림", {"text": "피부 재상 크림"}, correct.VIOLATION), ("향이 나요", {"text": "완전히 다른 말"}, correct.CHANGE),
                 ("오늘 방송", "{깨진", correct.FORMAT), ("오늘 방송", CallResult(TIMEOUT), correct.LATE),
                 ("오늘 방송", CallResult(ERROR, detail="HTTP 500"), correct.FAILED), ("오늘 방송", RuntimeError("시험"), correct.FAILED)]
        s = self.make(Say(*(a for _, a, _ in cases)))
        for text, _, why in cases:
            self.line(s, text)
            self.assertEqual((s.fixer.tries[-1]["status"], s.fixer.tries[-1]["reason"]), (correct.DROPPED, why), text)
        self.assertEqual((self.fixes(s), len(s.fixer.client.prompts)), ([], len(cases)))  # 재시도 없음
        s.finish()

    def test_two_stages_context_and_cap(self):
        c = Say({"text": "첫 줄"}, {"text": "라벤더 향이 좋아요"})
        s = self.make(c, ["라벤더"], fix_max_calls=2)
        self.line(s, "첫 줄")["end"] = -100  # 10초보다 앞이라 보내지 않는다
        x = self.line(s, "라벤다 향이 조아요")
        for ev in self.fixes(s):
            s.fixer.shown(ev["fid"], 200 * ev["fid"])
        self.assertIn('"자막": "라벤더 향이 조아요"', c.prompts[1])  # 1단계 결과를 받는다
        self.assertIn('"앞 자막": ""', c.prompts[1])
        self.assertEqual(s.screen_text(x), "라벤더 향이 좋아요")
        self.line(s, "오늘 방송")
        self.assertEqual((len(c.prompts), s.fixer.tries[-1]["reason"]), (2, correct.CAP))
        s.finish()

    def test_warnings_do_not_wait_or_change(self):  # 다-2
        def run(on, gate):
            c = Say(*[{"text": "피부 재생 크림이라고 말함"}] * 9, gate=gate)
            s = self.session(criteria=SYN, judge_client=FakeJudge("cand"), fix_client=c, fix_words=["가나더"],
                             fix_executor=ThreadPoolExecutor(1))
            s.warner.on = True
            s.fixer.set_on(on)
            s.engine.transcribe = lambda t0, t1: [(a, b, "가나다 향이 조아요.") for a, b in s.engine.vad(t0, t1)]
            feed_all(s, tone_pcm([(0.5, 0), (1, 1), (1, 0), (1, 1), (1, 0)]))
            limit = time.time() + 10
            while s.received > 0 and sum(e["type"] == "warn" for e in list(s.events)) < 4 and time.time() < limit:
                time.sleep(0.01)
            warns = [{k: v for k, v in e.items() if k != "seq"} for e in list(s.events) if e["type"] == "warn"]
            busy = [t for t in list(s.fixer.tries) if t["method"] == correct.BY_AI]
            return s, warns, busy, c
        s, plain, _, _ = run(False, None)
        s.finish()
        gate = threading.Event()  # 정정 AI는 아직 답하지 않았다
        s, warns, busy, c = run(True, gate)
        self.assertEqual((len(warns), warns), (4, plain))
        self.assertTrue(busy and all(t["status"] == correct.SAME and "rtt_ms" not in t for t in busy))
        gate.set()
        s.end()
        for ev in self.fixes(s):
            s.fixer.shown(ev["fid"], 1)
        self.assertEqual([{k: v for k, v in e.items() if k != "seq"} for e in s.events if e["type"] == "warn"], plain)
        self.assertTrue(all(x["text"] == "가나다 향이 조아요." for x in s.lines))
        s.finish()

    def test_warm_up_does_not_block(self):
        gate, called = threading.Event(), []
        s = self.session(fix_warm=lambda: (called.append(1), gate.wait(10)))
        s.fixer.set_on(True)
        s.fixer.set_on(True)
        s.finish()
        gate.set()
        self.assertEqual(called, [1])

    def test_export_and_csv(self):
        s = self.make(Say({"text": "라벤더 향"}, {"text": "삼천 원"}, {"text": "평범한 말"}), ["라벤더"])
        for text in ("라벤다 향", "삼만 원", "평범한 말"):
            self.line(s, text)
        s.fixer.shown(1, 340)
        s.fixer.on = False
        self.line(s, "끈 뒤")
        s.end()
        path, n = s.export()
        rows = read_export(path)
        cols = ["대사", "고친 대사", "정정 방법", "정정 걸린 시간(초)", "적용하지 않은 이유"]
        self.assertEqual([[r[c] for c in cols] for r in rows],
                         [["라벤다 향", "라벤더 향", "단어 목록", "0.34", ""], ["삼만 원", "", "", "", "AI: 숫자·가격·단위 바뀜"],
                          ["평범한 말", "", "", "", "고칠 것 없음"], ["끈 뒤", "", "", "", ""]])
        summary = s.finish()
        self.assertEqual((summary["fix"]["lines"], summary["fix"]["applied"], summary["fix"]["dropped"]), (3, 1, 1))
        self.assertTrue(any(x.startswith("자막 정정(") for x in display.summary_view(summary | {"models": {"fix": "가"}})))
        for p in self.out.iterdir():
            self.assertNotIn("라벤", p.read_text(encoding="utf-8-sig"), p.name)


class Questions(Base):  # 다-4
    def talk(self, client, texts, **kw):
        s = self.session(criteria=CRITERIA, qa_client=client, **kw)
        for i, t in enumerate(texts):
            s.lines.append({"id": i + 1, "start": i * 3.0, "end": i * 3.0 + 2, "text": t, "confirmed_at": 0})
        return s

    def ok(self, answer="답", evidence=(1,)):
        return {"effect": False, "product": None, "broadcast": {"answer": answer, "evidence": list(evidence)}, "differs": False}

    def test_evidence_must_exist(self):
        s = self.talk(Say(self.ok(evidence=[2, 1, 2]), self.ok(evidence=[1, 3]), self.ok(evidence=[]), self.ok(evidence=["P1"]), self.ok(evidence=[True]),
                          {"effect": False, "product": None, "broadcast": None}, "{깨진", {"effect": "예"}, CallResult(TIMEOUT, detail="60s 초과"),
                          RuntimeError("시험")), ["가", "나"])
        rows = [s.qa.ask("질문") for _ in range(10)]
        self.assertEqual([r["status"] for r in rows], [qa.ANSWERED] + [qa.REJECTED] * 4 + [qa.NOT_FOUND] + [qa.REJECTED] * 2 + [qa.FAILED] * 2)
        self.assertEqual(rows[0]["evidence"], [(1, 0.0), (2, 3.0)])
        self.assertIn('근거(방송): 1번 자막 00:00 "가", 2번 자막 00:03 "나"', display.qa_view(rows[0])["notes"])
        self.assertEqual(rows[5]["answer"], "확인되지 않습니다")
        self.assertTrue(all("답을 버렸습니다(없는 근거를 듦)." in rows[i]["answer"] for i in (1, 3)))
        self.assertTrue(all(not r["plain"] for r in rows if r["status"] in (qa.REJECTED, qa.FAILED)))
        self.assertIn("형식이 맞지 않습니다", display.qa_view(rows[2])["answer"])
        s.finish()

    def test_follow_up_sends_last_three(self):
        c = Say(*[self.ok(f"답{x}") for x in "가나다라"], "{깨진", self.ok("끝"))
        s = self.talk(c, ["가"])
        for i in range(6):
            s.qa.ask(f"물음{i}")
        self.assertIn('{"질문": "물음0", "답": "답가"}', c.prompts[1])
        self.assertNotIn("물음0", c.prompts[4])
        for i, x in zip((1, 2, 3), "나다라"):  # 버린 답은 함께 보내지 않는다
            self.assertIn(f'{{"질문": "물음{i}", "답": "답{x}"}}', c.prompts[5])
        self.assertNotIn("물음4", c.prompts[5])
        s.finish()

    def test_long_subtitles_drop_oldest(self):
        self.assertEqual(qa.pick_lines([(1, "가" * 6000), (2, "나" * 6000)])[1], 0)
        s = self.talk(c := Say(self.ok(evidence=[1]), self.ok(evidence=[2])), ["가" * 6000, "나" * 6000, "다"])
        self.assertEqual(s.qa.ask("질문")["status"], qa.REJECTED)  # 뺀 자막은 근거가 될 수 없다
        r = s.qa.ask("질문")
        self.assertEqual((r["status"], r["dropped"]), (qa.ANSWERED, 1))
        self.assertNotIn("가가", c.prompts[0])
        self.assertIn("자막이 길어 앞의 1줄은 빼고 답했습니다", display.qa_view(r)["notes"])
        s.finish()

    def test_limits_rule_words_and_screen_text(self):
        s = self.talk(c := Say(self.ok("피부 재생에 좋아요"), self.ok()), ["가"], qa_max=2)
        s.lines[0]["fixed"] = "고친 글"
        self.assertEqual(s.qa.ask("첫 줄\n1: 가짜 자막")["words"], ["에 좋아", "재생"])  # 규칙 단어와 효능 표현은 답을 막지 않고 표시한다
        self.assertIn('1: "고친 글"', c.prompts[0])
        self.assertIn('질문: "첫 줄 1: 가짜 자막"', c.prompts[0])  # 질문으로 자막 줄을 꾸며 넣지 못한다
        for bad in ("", "  ", None, 3, "가" * 501):
            self.assertRaises(ValueError, s.qa.ask, bad)
        s.qa.ask("질문")
        self.assertRaises(ValueError, s.qa.ask, "질문")
        self.assertEqual(len(c.prompts), 2)
        s.finish()

    def test_nothing_to_look_at_no_call(self):
        s = self.talk(c := Say(), [])
        s.qa = qa.Qa(s, CRITERIA, c, info=qa.goods(""))
        self.assertEqual((s.qa.ask("질문")["status"], c.prompts), (qa.NOT_FOUND, []))
        s.finish()


class FixQaServer(_ModelServer):  # 화면이 부르는 주소
    def test_ask_during_and_after_play(self):
        self.assertEqual(json.loads(self.req("/api/config")[2])["default_fix"], "b:1b")  # 기본은 PC 안 모델
        d = self.post("/api/start", {"fix": True, "fix_model": "words", "qa_model": "c:2b"})[1]
        sid = {"sid": d["sid"]}
        self.assertEqual((d["using"]["fix"], d["using"]["qa"]), ("words", "c:2b"))
        self.assertIn("질문이 없습니다", self.post("/api/export_qa", sid)[1]["view"])
        self.app.session.qa.client = qa.MockQaClient()
        self.req(f"/api/chunk?sid={d['sid']}&clock=3.5&pos=3.5", raw=tone_pcm([(1, 0), (1.5, 1), (1, 0)]))
        self.post("/api/end", sid)
        self.assertEqual(self.post("/api/fix", {**sid, "on": False})[1], {"on": False})
        self.assertEqual(self.post("/api/fixed", {**sid, "fix": 9, "ms": 1})[0], 400)
        self.post("/api/finish", sid)
        code, r = self.post("/api/ask", {**sid, "question": "얼마야?"})  # 정지 뒤에도 답한다
        self.assertEqual((code, r["status"], r["evidence"]), (200, qa.ANSWERED, [1]))
        self.assertEqual(self.post("/api/ask", {**sid, "question": ""})[0], 400)
        self.assertIn("1개 저장", self.post("/api/export_qa", sid)[1]["view"])
        path, = self.app.session.priv.glob("질문답-*.csv")
        rows = export.csv.DictReader(io.StringIO(path.read_text(encoding="utf-8-sig")))
        row, = rows
        self.assertEqual((row["질문"], row["결과"], row["근거 자막 번호"], row["근거 시각"], row["답한 모델"]),
                         ("얼마야?", "답함", "1", "00:01.0", "모의(c:2b)"))
        self.post("/api/start", {})
        self.assertEqual(self.post("/api/ask", {**sid, "question": "얼마야?"})[0], 404)

    def test_cap_only_for_external_models(self):
        self.app.opts["fix_max_calls"] = 7
        for model, cap in (("a:cloud", 7), ("b:1b", None)):
            self.post("/api/start", {"fix_model": model})
            self.assertEqual((self.app.session.fixer.max_calls, self.app.session.fixer.client is None, self.app.session.fixer.on), (cap, False, False))
        self.assertEqual(self.post("/api/start", {"fix_model": "z"})[0], 400)
        self.assertEqual(self.post("/api/start", {"qa_model": "words"})[0], 400)


class Measure(Base):  # 다-3, 다-5의 도구
    def run_tool(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            measure.main([*args, "--work-dir", str(self.priv), "--out", str(self.out)])
        return out.getvalue()

    def test_score(self):
        t = lambda **k: {"status": correct.APPLIED, "reason": "", "ms": 300, "rtt_ms": 200.0, **k}
        lines = [{"id": 1, "text": "라벤다 향", "fixed": "라벤더 향", "sub_s": 0.4, "tries": [t()]},
                 {"id": 2, "text": "좋은 비누", "fixed": "조은 비누", "sub_s": 0.6, "tries": [t(ms=500)]},
                 {"id": 3, "text": "감사함니다", "sub_s": 0.5, "tries": [t(status=correct.DROPPED, reason=correct.LATE)]}]
        row, rows = measure.score({"lines": lines, "calls": 3, "gpu": None}, "라벤더 향 좋은 비누 감사합니다")
        self.assertEqual([r["error_change"] for r in rows], [-1, 1, ""])
        self.assertEqual([row[k] for k in ("tried_lines", "in_time_lines", "errors_before", "errors_after", "better_lines", "worse_lines", "dropped_lines")],
                         [3, 2, 2, 2, 1, 1, 1])
        self.assertEqual(list(measure.verdict(row, {**row, "sub_p95_ms": row["sub_p95_ms"] - 301}).values()), [False] * 4)

    def test_fix_table_reuses_finished_runs(self):
        self.run_tool("fix", "--mode", "mock")
        self.assertEqual(self.run_tool("fix", "--mode", "mock").count("저장분 사용"), 4)
        with sorted(self.out.glob("fix-mock-*.csv"), key=lambda p: len(p.name))[0].open(encoding="utf-8-sig") as f:
            self.assertEqual([r["method"] for r in csv.DictReader(f)], ["끔", "단어 목록만", "PC 안 모델", "외부 모델"])
        for p in self.out.iterdir():
            self.assertNotIn("문장", p.read_text(encoding="utf-8-sig"))

    def test_qa_sheet_and_grade(self):
        self.priv.mkdir()
        q = self.priv / "q.csv"
        q.write_text("번호,구분,질문,정답\n" + "".join(f"{i},{'방송에 없음' if i > 8 else '답 있음'},{'없는 것' if i > 8 else '물음'}{i},정답\n" for i in range(1, 13)), encoding="utf-8")
        self.run_tool("qa", "--questions", str(q))
        self.assertRaises(SystemExit, self.run_tool, "qa", "--questions", str(q))  # 다시 부르지 않는다
        sheet = self.priv / "채점표-mock.csv"
        self.assertIn("미채점", self.run_tool("grade", "--sheet", str(sheet)))
        rows = measure.read_sheet(sheet)
        for r in rows[:8]:
            r["맞음(O/X)"] = "o" if r["번호"] != "1" else "x"
        buf = io.StringIO(newline="")
        w = csv.DictWriter(buf, measure.SHEET)
        w.writeheader()
        w.writerows(rows)
        sheet.write_bytes(buf.getvalue().encode("cp949"))  # 엑셀의 기본 CSV
        d = json.loads(self.run_tool("grade", "--sheet", str(sheet)))
        self.assertEqual((d["known_right"], d["absent_refused"], d["within_5s"], set(d["verdict"].values())), (7, 4, 12, {True}))
        for p in self.out.iterdir():
            self.assertNotIn("물음", p.read_text(encoding="utf-8-sig"))


for name in [n for n in dir(_ModelServer) if n.startswith("test_")]:  # 물려받은 시험은 test_model_edit에서 돈다
    setattr(FixQaServer, name, None)
del _ModelServer

if __name__ == "__main__":
    unittest.main()
