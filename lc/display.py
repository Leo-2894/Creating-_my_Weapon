"""화면·종료 요약·서버 시작 안내에 보일 쉬운 한국어(LC-21). CSV·JSON의 이름·단위·상태 값은 여기서 바꾸지 않는다."""
NONE, UNKNOWN = "아직 없음", "확인 불가"
# 파일의 상태 값 → 화면 표시
KINDS = {"규칙": "규칙", "AI": "AI", "AI 공백": "AI 답 없음", "상한 초과": "AI 호출 한도 도달", "정지 취소": "정지해서 판정 안 함"}


def number(v):
    return isinstance(v, (int, float)) and v == v and abs(v) != float("inf")


def secs(ms, expected=False):
    """밀리초 → '0.4초'. 값이 아직 없으면 '아직 없음', 있어야 하는데(expected) 못 쟀으면 '확인 불가'."""
    if ms is None:
        return UNKNOWN if expected else NONE
    return f"{ms / 1000:.1f}초" if number(ms) else UNKNOWN


def after_speech(ms):
    return f"말한 뒤 {secs(ms)}" if number(ms) else f"말한 뒤 걸린 시간 {UNKNOWN}"


def usual_slow(p50, p95, expected=False):
    if p50 is None:
        return secs(None, expected)
    return f"보통 {secs(p50)} · 느릴 때 {secs(p95)}"


def speed(rtf):
    if rtf is None:
        return NONE
    if not number(rtf):
        return UNKNOWN
    s = round(rtf * 60)
    if rtf > 1:
        return f"1분 음성에 {s}초 걸림 · 실시간보다 느림"
    return f"1분 음성을 약 {s}초에 처리" if s else "1분 음성을 1초 안에 처리"


def memory(mib):
    return f"{mib / 1024:.1f}GB" if number(mib) else UNKNOWN


def device(name):
    if name.startswith("cuda"):
        return "그래픽카드로 처리"
    return "CPU로 처리, 느릴 수 있음" if name.startswith("cpu") else f"{name} 처리"


def settings(max_buffer, min_silence, hint):
    return f"{min_silence:g}초 쉬거나 {max_buffer:g}초가 차면 자막 확정 · 단어 힌트 {hint}"


TRANSCRIBE_SETTINGS = "Transcribe: AWS가 확정하거나, 안정된 말이 문장 끝까지 오거나, 줄이 3초 차면 자막 완성"


def stt_settings(s):
    """시작 안내의 자막 설정. Transcribe는 줄 나누기 규칙을 적는다."""
    if s.streaming:
        return TRANSCRIBE_SETTINGS
    return settings(s.max_buffer, s.min_silence, "켬" if s.engine.hotwords else "끔")


def stt_text(t):
    """음성 인식 한 줄: 방식, 보낸 음성, 추정 금액, 빠진 구간."""
    if not t:
        return NONE
    if t["engine"] == "Whisper":
        return "Whisper(PC 안) · AWS로 보낸 음성 없음"
    gaps = ", ".join(f"{s:g}~{e:g}초" for s, e in t["gaps"]) or "없음"
    return (f"Transcribe · 보낸 음성 {duration(t['sent_s'])} · 추정 ${t['usd']:.2f} · 다시 연결 {t['reconnects']}회 · "
            f"자막이 빠진 구간 {gaps} · AWS가 나중에 고친 줄 {t['revised_lines']}줄" + ("" if t["error"] == "없음" else f" · 멈춘 이유: {t['error']}"))


def duration(sec):
    m, s = divmod(round(sec), 60)
    return f"{m}분 {s}초" if m else f"{s}초"


def usage(prompt, completion):
    ok = number(prompt) and number(completion)
    return f"AI 사용량: 입력 {prompt} · 출력 {completion}토큰" if ok else f"AI 사용량: {UNKNOWN}"


def gap_reason(detail):
    """파일의 detail(기술 용어) → 화면에 보일 이유."""
    if detail.startswith("예상 밖 오류"):
        return "예상 밖 오류"
    if "초과" in detail:
        return "시간 초과"
    if detail.startswith("HTTP"):
        return f"AI 서버 오류 {detail[5:]}번"
    if any(k in detail for k in ("JSON", "형식", "불일치", "목록에 없는")):
        return "답 형식이 맞지 않음"
    return "AI에 연결하지 못함"


def criteria_text(ids, names):
    return ", ".join(f"{names.get(i, '기준')} ({i})" for i in ids)


def warn_text(kind, line_id, ids=(), names=None, words=(), reason="", explanation="", joined=()):
    parts = [f"[{KINDS[kind]}] {line_id}번 자막" + (f" ({gap_reason(reason)})" if reason else "")]
    if ids:
        parts.append(criteria_text(ids, names or {}))
    own = [w for w in words if w not in joined]
    if own:
        parts.append("걸린 단어: " + ", ".join(own))
    if joined:
        parts.append("앞줄과 이어진 표현: " + ", ".join(joined))
    if explanation:
        parts.append(explanation)
    return " · ".join(parts)


def edit_text(e):
    """편집 설정 → '구간 10~40초 · 속도 1.2배'. 바꾼 것이 없으면 '없음'."""
    parts = []
    if e["start"] or e["end"] is not None:
        parts.append(f"구간 {e['start']:g}~" + ("끝" if e["end"] is None else f"{e['end']:g}초"))
    if e["speed"] != 1:
        parts.append(f"속도 {e['speed']:g}배")
    if e["volume"] != 1:
        parts.append(f"크기 {e['volume']:g}배")
    if e["noise"]:
        parts.append(f"잡음 {e['noise']:g}%")
    return " · ".join(parts) or "없음"


def model_option(m):
    return f"{m['name']} ({m['place']})"


def model_notice(m, mock):
    if mock:
        return "모의 모드: 정해진 예시로 답하고 외부로 보내지 않습니다"
    return "쓰면 자막이 이 PC 밖(Ollama Cloud)으로 나갑니다" if m["place"] == "외부 전송" else "이 PC 안에서 답합니다. 자막이 밖으로 나가지 않습니다"


def classifier_text(c):
    """Warner.classifier_stats() → 화면 글자."""
    if not c or not c["on"]:
        return "꺼짐"
    share = "" if c["to_ai_ratio"] is None else f" ({c['to_ai_ratio'] * 100:.0f}%)"
    failed = f" · 분류기 실패 {c['failed']}줄(AI로 넘김)" if c["failed"] else ""
    ms = c["time_ms"]["p50"]
    took = "" if ms is None else f" · 한 줄 처리 보통 {ms:g}밀리초"
    return f"{c['label']} · {c['lines']}줄 중 AI로 {c['to_ai']}줄{share} · 분류기 통과 {c['skipped']}줄{failed}{took}"


def fix_text(f):
    """Session._fix_stats() → 화면 글자."""
    if not f or not (f["on"] or f["lines"]):
        return "꺼짐"
    took = f" · 자막이 뜬 뒤 {usual_slow(f['p50_ms'], f['p95_ms'])}" if f["applied"] else ""
    return f"{f['lines']}줄 확인 · {f['applied']}줄 고침 · {f['dropped']}줄에서 정정 버림{took}"


def qa_view(r):
    """Qa.ask()의 한 줄 → {"answer": 답, "notes": [덧붙일 말]}."""
    if r["status"] == "버림":
        answer = "답을 버렸습니다: " + ("없는 자막을 근거로 들었습니다" if "없는 자막" in r["reason"] else "답 형식이 맞지 않습니다")
    elif r["status"] == "실패":
        answer = f"답을 받지 못했습니다: {gap_reason(r['reason'])}"
    else:
        answer = r["answer"]
    notes = []
    if r["evidence"]:
        notes.append("근거: " + ", ".join(f"{i}번 자막({duration(t)})" for i, t in r["evidence"]))
    if r["words"]:
        notes.append("답에 규칙 단어가 있습니다: " + ", ".join(r["words"]))
    if r["dropped"]:
        notes.append(f"자막이 길어 앞의 {r['dropped']}줄은 빼고 답했습니다")
    return {"answer": answer, "notes": notes + [f"걸린 시간 {secs(r['took_ms'])}"]}


def state_text(tick_s, s):
    v = lambda k: s.get(k) or "없음"
    return (f"{duration(tick_s)} 지점 · 상품: {v('current_product')} / {s['summary']} / "
            f"가격 {v('price')} · 용량 {v('volume')} · 구성 {v('bundle')}")


def stats_view(s):
    """Session.stats() → {페이지 요소 id: 글자}."""
    c = s["context_last"]
    last = ""
    if c:
        state = "" if c["state_status"] == "유효" else f" ({c['state_status']})"
        last = (f"최근 {duration(c['tick_s'])} 지점 · {c['call_status']}{state} · 답까지 {secs(c['update_latency_ms'], True)} · "
                + usage(c["prompt_tokens"], c["completion_tokens"]))
    return {"lines": f"{s['lines']}줄 (화면 표시 {s['shown']}줄)", "sub_lat": usual_slow(s["p50_ms"], s["p95_ms"]),
            "audio_s": duration(s["audio_s"]), "speed": speed(s["rtf"]), "gpu": memory(s["gpu_mem_peak_mib"]),
            "rule_n": f"{s['rule_warns']}건", "rule_lat": usual_slow(s["rule_p50_ms"], s["rule_p95_ms"]),
            "ai_n": f"{s['ai_warns']}건", "ai_lat": usual_slow(s["ai_p50_ms"], s["ai_p95_ms"]),
            "gap_n": f"{s['ai_gaps']}줄", "cap_n": f"{s['ai_caps']}줄", "stop_n": f"{s['ai_stops']}줄",
            "ai_calls": f"{s['ai_calls']}회 (최대 {s['ai_max']}회)", "ai_pending": f"{s['ai_pending']}줄",
            "calls": f"{s['context_calls']}회 (최대 {s['context_max']}회)", "clast": last,
            "cls_n": classifier_text(s.get("classifier")), "fix_n": fix_text(s.get("fix")), "stt_n": stt_text(s.get("stt"))}


def summary_view(s):
    """요약 JSON → 종료 요약 목록(한국어 문장)."""
    w, st, c = s["warnings"], s["settings"], s["context"]

    def warned(name, d):
        rate = f" (1분에 {d['per_min']}건)" if d["count"] else ""
        lat = d["latency_ms"]
        return f"{name} {d['count']}건{rate}" + (f" · 말한 뒤 {usual_slow(lat['p50'], lat['p95'], True)}" if d["count"] else "")

    def tokens(t):
        return usage(t["prompt"], t["completion"]) if isinstance(t, dict) else usage(None, None)

    reasons = {}
    for d, n in w["ai_gap"]["reasons"].items():
        reasons[gap_reason(d)] = reasons.get(gap_reason(d), 0) + n
    out = [
        f"처리 방식: {device(s['device'])}",
        f"음성 인식: {stt_text(s['stt'])}",
        f"재생한 음성: {duration(s['audio_s'])}",
        f"완성된 자막: {s['lines']}줄 (화면 표시 {s['lines_shown']}줄)",
        f"말한 뒤 자막까지: {usual_slow(s['latency_ms']['p50'], s['latency_ms']['p95'], s['lines'] > 0)}",
        f"처리 속도: {speed(s['rtf'])}",
        f"그래픽카드 메모리 최대: {memory(s['gpu_mem_peak_mib'])}",
        f"자막 설정: {settings(st['max_buffer_s'], st['min_silence_s'], st['hint'])}" if s["stt"]["engine"] == "Whisper" else "자막 설정: Transcribe 줄 나누기(확정, 문장 끝, 3초)",
        warned("규칙 경고", w["rule"]),
        warned("AI 경고", w["ai"]),
        f"AI 답 없음: {w['ai_gap']['count']}줄" + (" (" + ", ".join(f"{k} {n}줄" for k, n in reasons.items()) + ")" if reasons else ""),
        f"AI 호출 한도 도달: {w['ai_cap_lines']}줄",
        f"정지해서 판정 안 함: {w['ai_stop_lines']}줄",
        f"AI 호출: {w['ai_calls']}회 (최대 {w['ai_max_calls']}회, 동시에 {w['ai_parallel']}건까지)",
    ]
    if s["classifier"]["on"]:
        out.append(f"분류기: {classifier_text(s['classifier'])}")
    if s["fix"]["lines"]:
        out.append(f"자막 정정({s['models']['fix']}): {fix_text(s['fix'])}")
    if edit_text(s["edit"]) != "없음":
        out.append(f"음원 편집: {edit_text(s['edit'])}")
    if w["ai_calls"]:
        out.append(f"AI 판정 모델: {s['models']['judge']}")
        rtt = w["judge_rtt_ms"]
        out += [f"AI가 한 번 답하는 시간: {usual_slow(rtt['p50'], rtt['p95'], True)}", tokens(w["tokens"])]
    if c["calls"]:
        u = c["update_latency_ms"]
        out.append(f"방송 상태 모델: {s['models']['context']}")
        out.append(f"방송 상태: 호출 {c['calls']}회 (최대 {c['max_calls']}회) · 답까지 {usual_slow(u['p50'], u['p95'], True)} · {tokens(c['tokens'])}")
    return out + ["경고는 검토 후보이며 법적 위반 판정이 아닙니다."]
