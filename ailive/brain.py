"""AI를 부르는 곳. 메인이 늦거나 고장 나면 예비로 바꾸고, 금액이 한도에 닿으면 부르지 않는다(LC-98)."""
import asyncio
import json
import logging
import os
import time
from pathlib import Path

import httpx

log = logging.getLogger("ailive")
ROOT = Path(__file__).resolve().parent.parent
USAGE = Path(os.environ.get("AILIVE_USAGE") or ROOT / "private/ailive/usage.jsonl")


SPARE_USD = 0.1  # 이미 부른 것까지 더해도 한도를 넘지 않게 조금 앞에서 멈춘다


def reason(e):
    if isinstance(e, TimeoutError):
        return "4초 안에 답하지 않음"
    code = getattr(getattr(e, "response", None), "status_code", None)
    if code in (401, 402, 403, 429):
        return f"Ollama 로그인이나 크레딧, 사용량을 확인하세요({code})"
    return f"오류({code or type(e).__name__})"


class BrainDown(Exception):
    """메인과 예비를 모두 쓸 수 없다. 승인된 시나리오 문장으로 이어 간다."""


class Money:
    """쓴 금액. 모델이 돌려준 토큰 수와 설정의 요금으로 센다. 글은 적지 않는다."""

    def __init__(self, cfg, path=None, stop_usd=None):
        self.cfg, self.path = cfg, path
        self.stop_usd = stop_usd  # 개발과 평가에 쓸 수 있는 금액의 끝(파일에 쌓인 합계로 본다)
        self.total, self.size = 0.0, 0
        self._count()
        self.reset()

    def _count(self):
        """파일에 쌓인 합계. 다른 서버가 함께 적었을 수 있으므로 커졌으면 다시 센다."""
        if self.path and self.path.exists() and (size := self.path.stat().st_size) != self.size:
            self.size = size
            self.total = sum(json.loads(line)["usd"] for line in self.path.read_text("utf-8").splitlines() if line)

    def reset(self):
        self.usd, self.calls, self.tokens, self.started, self.at_start = 0.0, {}, {}, None, 0.0

    def start(self, now):
        self.started, self.at_start = now, self.usd

    def add(self, role, took, tokens_in, cached, out, note=""):
        p = self.cfg["models"][role]
        usd = ((tokens_in - cached) * p["in"] + cached * p["cached"] + out * p["out"]) / 1e6
        self.usd += usd
        self.calls[role] = self.calls.get(role, 0) + 1
        t = self.tokens.setdefault(role, [0, 0, 0])
        for i, n in enumerate((tokens_in, cached, out)):
            t[i] += n
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "model": p["name"], "in": tokens_in, "cached": cached,
                                    "out": out, "usd": round(usd, 7), "s": round(took, 2), "note": note}, ensure_ascii=False) + "\n")
            self._count()
        else:
            self.total += usd
        return usd

    def per_hour(self, now):
        """방송을 켠 뒤의 속도(1시간 환산). 처음 2분은 2분으로 나눠, 몇 번 부른 것만으로 크게 나오지 않게 한다."""
        if self.started is None:
            return 0.0
        return (self.usd - self.at_start) / max(120, now - self.started) * 3600

    def spent(self):
        """더 부르면 안 되는가."""
        self._count()
        return self.usd >= self.cfg["usd_per_show"] - SPARE_USD or self.stop_usd is not None and self.total >= self.stop_usd


class Ollama:
    """이 컴퓨터에 로그인된 Ollama. 키를 읽거나 적지 않는다."""

    def __init__(self, url):
        self.http = httpx.AsyncClient(base_url=url, timeout=90)

    async def __call__(self, model, messages, limit):
        r = await self.http.post("/api/chat", json={"model": model, "messages": messages, "stream": False, "think": False,
                                                    "format": "json", "options": {"num_predict": limit}})
        r.raise_for_status()
        d = r.json()
        return d["message"]["content"], (d.get("prompt_eval_count") or 0, d.get("prompt_eval_cached_count") or 0, d.get("eval_count") or 0)


class Brain:
    def __init__(self, cfg, money, call=None):
        self.cfg, self.money = cfg, money
        self.call = call or Ollama(cfg["ollama"])
        self.gate = asyncio.Semaphore(cfg["parallel"])
        self.main_down_until = 0.0
        self.why = ""  # 예비를 쓰는 까닭
        self.missed = 0  # 메인의 답이 연달아 확인에 걸린 수

    def role(self):
        now = asyncio.get_running_loop().time()
        if now < self.main_down_until:
            return "backup"
        if self.money.per_hour(now) > self.cfg["usd_per_hour"]:
            self.why = "3달러 속도를 넘음"
            return "backup"
        self.why = ""
        return "main"

    def main_down(self, why):
        self.main_down_until = asyncio.get_running_loop().time() + self.cfg["retry_main_s"]
        self.why, self.missed = why, 0
        log.warning("예비 모델로 바꾼다: %s", why)

    def checked(self, role, ok):
        """답이 확인에 걸렸는지 알려 준다. 메인이 연달아 두 번 걸리면 예비로 바꾼다."""
        if role == "main":
            self.missed = 0 if ok else self.missed + 1
            if self.missed >= 2:
                self.main_down("연달아 두 번 확인에 걸림")

    async def _once(self, role, messages, limit, timeout, note):
        loop, began = asyncio.get_running_loop(), asyncio.get_running_loop().time()
        if self.money.spent():
            raise BrainDown("금액 한도")
        called = False
        try:
            async with self.gate, asyncio.timeout(timeout):  # 차례를 기다린 시간은 고장으로 세지 않는다
                called = True
                text, used = await self.call(self.cfg["models"][role]["name"], messages, limit)
        except BaseException as e:  # 취소한 것도 센다. 차례를 기다리다 취소된 것은 부르지 않았으므로 빼놓는다
            if isinstance(e, asyncio.CancelledError) and not called:
                raise
            # 답을 받지 못해도 요금은 나올 수 있으므로 넉넉히 센다: 넣은 글 두 글자에 한 토큰, 답은 한도의 절반
            self.money.add(role, loop.time() - began, sum(len(m["content"]) for m in messages) // 2, 0, limit // 2, note + " 실패")
            raise
        self.money.add(role, loop.time() - began, *used, note)
        answer = json.loads(text)
        if not isinstance(answer, dict):
            raise ValueError("JSON 객체가 아니다")
        return answer

    async def ask(self, system, user, limit=260, note="", role=None, slow=False):
        """(답의 JSON, 쓴 모델). slow: 방송 전에 대본을 만들 때처럼 오래 기다려도 되는 일."""
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        role = role or self.role()
        if role == "main":
            try:
                return await self._once("main", messages, limit, 90 if slow else self.cfg["main_timeout_s"], note), "main"
            except BrainDown:
                raise
            except ValueError:  # JSON이 아니다. 고장은 아니므로 이번만 예비에 묻는다
                self.checked("main", False)
            except Exception as e:  # noqa: BLE001
                self.main_down(reason(e))
        try:
            return await self._once("backup", messages, limit, 90 if slow else self.cfg["backup_timeout_s"], note), "backup"
        except BrainDown:
            raise
        except Exception as e:
            raise BrainDown(type(e).__name__) from e
