"""이미지와 모션 데이터를 만드는 모델(LC-99). 이 컴퓨터에 깔린 Codex를 ChatGPT로 로그인된 상태로 부른다.

로그인 파일은 읽지 않는다. 모델이 쓴 코드는 돌리지 않고, 그림과 JSON만 받는다.
"""
import asyncio
import json
import logging
import os
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

log = logging.getLogger("ailive")
ROOT = Path(__file__).resolve().parent.parent
BOOK = Path(os.environ.get("AILIVE_IMAGES") or ROOT / "private/ailive/images.jsonl")


class AstraDown(Exception):
    """부르지 못했다. 이미 만든 그림이나 기본 그림으로 이어 간다."""


def codex():
    """codex 실행 파일. 앱이 업데이트되면 폴더 이름이 바뀌므로 가장 새 것을 찾는다."""
    if own := os.environ.get("AILIVE_CODEX"):
        return own
    found = sorted(Path(os.environ.get("LOCALAPPDATA") or "/none").glob("OpenAI/Codex/bin/*/codex.exe"), key=lambda p: p.stat().st_mtime)
    return str(found[-1]) if found else shutil.which("codex")


class Astra:
    def __init__(self, cfg, book=BOOK, call=None):
        """call(args, folder, timeout) → 끝난 번호. 시험에서는 가짜를 넣는다."""
        self.cfg, self.book, self.call = cfg["astra"], book, call or self._run
        self.most = int(os.environ.get("AILIVE_MAX_IMAGES") or self.cfg["max_images"])
        self.gate = asyncio.Semaphore(self.cfg["parallel"])
        self.own = 0  # 장부 없이 돌릴 때(시험) 센 장수

    @property
    def used(self):
        """오늘 그리라고 시킨 장수. 실패한 것도 센다."""
        if not self.book:
            return self.own
        today = time.strftime('{"at": "%Y-%m-%dT')
        return sum(line.startswith(today) for line in self.book.read_text("utf-8").splitlines()) if self.book.exists() else 0

    def _count(self, name):
        if self.used >= self.most:
            raise AstraDown(f"그림을 하루에 {self.most}장까지만 만들 수 있습니다. 오늘의 한도에 닿았습니다.")
        self.own += 1
        if self.book:
            self.book.parent.mkdir(parents=True, exist_ok=True)
            with self.book.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "what": name}, ensure_ascii=False) + "\n")

    async def _run(self, args, folder, timeout):
        exe = codex()
        if not exe:
            raise AstraDown("Codex가 깔려 있지 않습니다.")
        with open(folder / "log.txt" if folder else os.devnull, "wb") as out:
            p = await asyncio.create_subprocess_exec(exe, *args, cwd=folder, stdin=subprocess.DEVNULL, stdout=out, stderr=out, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            return await asyncio.wait_for(p.wait(), timeout)
        finally:
            if p.returncode is None:  # 시간이 지났거나 취소됐다. 자식까지 끈다
                if os.name == "nt":
                    subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True, check=False)
                else:
                    p.kill()

    async def ready(self):
        """로그인되어 있는가."""
        try:
            return await self.call(["login", "status"], None, 20) == 0
        except (AstraDown, OSError, TimeoutError):
            return False

    def login(self):
        """로그인 창을 연다. 로그인은 사용자가 한다."""
        exe = codex()
        if not exe:
            raise AstraDown("Codex가 깔려 있지 않습니다.")
        subprocess.Popen([exe, "login"], creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))

    async def _ask(self, model, sandbox, prompt, images, read, extra=()):
        """빈 폴더에 필요한 그림만 넣고 부른다. read(폴더)가 결과를 읽는다."""
        async with self.gate:
            folder = Path(tempfile.gettempdir()) / f"ailive-{uuid.uuid4().hex[:12]}"
            folder.mkdir()  # tempfile의 폴더는 Windows에서 나만 읽게 되어 있어 Codex의 샌드박스가 쓴 파일을 읽지 못한다
            try:
                for name, data in images.items():
                    (folder / name).write_bytes(data)
                args = ["exec", "-m", model, "-s", sandbox, "--skip-git-repo-check", "-C", str(folder), *extra(folder)]
                for name in images:
                    args += ["-i", name]
                try:
                    code = await self.call([*args, "--", prompt], folder, self.cfg["timeout_s"])
                    if code == 0:
                        return read(folder)
                    said = folder / "log.txt"
                    why = said.read_text("utf-8", "replace") if said.exists() else ""
                    if "hit your usage limit" in why:
                        raise AstraDown("ChatGPT 요금제의 사용량 한도에 닿았습니다. 한도가 풀린 뒤에 다시 만들어 주세요.")
                    log.warning("Codex가 %s로 끝남: %s", code, why[-300:].strip())
                except TimeoutError as e:
                    raise AstraDown("Codex가 제시간에 답하지 않았습니다.") from e
                except (OSError, ValueError) as e:
                    said = folder / "said.txt"
                    log.warning("Codex의 결과를 읽지 못함(%s): %s", type(e).__name__, said.read_text("utf-8", "replace")[:300] if said.exists() else "")
                    raise AstraDown("Codex가 쓸 수 있는 것을 만들지 못했습니다.") from e
            finally:
                shutil.rmtree(folder, ignore_errors=True)
        raise AstraDown("Codex를 부르지 못했습니다." if await self.ready() else "로그인 필요")

    async def draw(self, name, base, prompt):
        """그림 한 장(PNG)."""
        self._count(name)
        return await self._ask(self.cfg["draw_model"], "workspace-write", prompt + "\n만든 파일을 현재 폴더에 out.png로 저장하고, 저장한 경로만 답하라.", {"base.png": base},
                               lambda folder: (folder / "out.png").read_bytes(), lambda folder: ("-o", "said.txt"))

    async def write(self, prompt, schema, images=None):
        """정해진 모양의 JSON. 값의 범위는 부른 쪽이 다시 확인한다."""
        def extra(folder):
            (folder / "schema.json").write_text(json.dumps(schema), "utf-8")
            return ["--output-schema", "schema.json", "-o", "answer.json"]
        return await self._ask(self.cfg["model"], "read-only", prompt, images or {}, lambda folder: json.loads((folder / "answer.json").read_text("utf-8")), extra)
