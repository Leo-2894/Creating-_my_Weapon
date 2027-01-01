"""팀 저장소의 정한 커밋에서 받아쓰기 코드, 견주는 코드, 욕설 목록을 읽어 그대로 돌린다. 우리 저장소에는 복사하지 않는다."""
import base64
import os
import subprocess
import tempfile
import time
import types
import zipfile
from pathlib import Path

JAVA = "backend/src/main/java/com/tcomuse/"
LISTS = "backend/src/main/resources/"
SOURCES = {
    JAVA + "chat/ProfanityFilter.java": "ProfanityFilter.java",
    JAVA + "speech/SpeechProfanity.java": "SpeechProfanity.java",
    LISTS + "chat/profanity.yml": "out/chat/profanity.yml",
    LISTS + "speech/profanity.yml": "out/speech/profanity.yml",
}
# 견주는 코드가 쓰는 라이브러리. 팀이 빌드해 둔 jar 안에 있다
LIBRARIES = ("snakeyaml-", "spring-core-", "spring-context-", "spring-beans-", "spring-jcl-")
TAIL_S = 20  # 팀 백엔드(SpeechService)가 앞줄을 두는 시간


def show(repo, sha, path):
    return subprocess.run(["git", "-C", str(repo), "show", f"{sha}:{path}"], capture_output=True, check=True).stdout


def transcribe(repo, sha):
    """팀 AI 서버의 app/transcribe.py: 연결(TranscribeStream)과 줄 나누기(Lines)."""
    module = types.ModuleType("team_transcribe")
    exec(compile(show(repo, sha, "ai-engine/app/transcribe.py"), "team/transcribe.py", "exec"), module.__dict__)
    return module


class Matcher:
    """팀 백엔드의 자바 코드를 돌리는 프로그램 하나."""

    def __init__(self, repo, sha):
        self.dir = tempfile.TemporaryDirectory()
        root = Path(self.dir.name)
        for path, name in SOURCES.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_bytes(show(repo, sha, path))
        jar = next((Path(repo) / "backend/build/libs").glob("*-SNAPSHOT.jar"), None)
        if not jar:
            raise FileNotFoundError("팀 저장소의 backend에서 gradlew bootJar를 먼저 실행해야 합니다")
        with zipfile.ZipFile(jar) as z:
            for name in z.namelist():
                if Path(name).name.startswith(LIBRARIES):
                    (root / Path(name).name).write_bytes(z.read(name))
        path = os.pathsep.join([str(root / "out"), str(root / "*")])
        java = Path(os.environ["JAVA_HOME"], "bin") if os.environ.get("JAVA_HOME") else Path()
        subprocess.run([str(java / "javac"), "-proc:none", "-encoding", "UTF-8", "-cp", path, "-d", str(root / "out"),
                        *(str(root / n) for n in SOURCES.values() if n.endswith(".java")),
                        str(Path(__file__).with_name("Match.java"))], check=True)
        self.process = subprocess.Popen([str(java / "java"), "-cp", path, "com.tcomuse.speech.Match"],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="ascii")
        if self.process.stdout.readline().strip() != "ready":
            raise RuntimeError("견주는 프로그램이 켜지지 않았습니다")

    def __call__(self, before, text):
        """(방송을 끝내는 말, 채팅에서 막는 말). 없으면 빈 글."""
        said = " ".join(base64.b64encode(t.encode()).decode() for t in (before, text))
        self.process.stdin.write(said + "\n")
        self.process.stdin.flush()
        ends, warns = self.process.stdout.readline().rstrip("\n").split(" ")  # 꺼졌으면 여기서 오류가 난다
        return base64.b64decode(ends).decode(), base64.b64decode(warns).decode()

    def close(self):
        self.process.stdin.close()
        self.process.wait(5)
        self.process.stdout.close()
        self.dir.cleanup()


class Checker:
    """줄을 차례로 견준다. 앞줄을 잇는 법은 팀 백엔드의 SpeechService와 같다."""

    def __init__(self, match, clock=time.monotonic):
        self.match, self.clock = match, clock
        self.before, self.at = "", 0.0

    def __call__(self, text):
        """(종류, 걸린 말). 종류는 end(방송 끝남), warn(경고만), 없으면 빈 글."""
        now = self.clock()
        ends, warns = self.match(self.before if now - self.at < TAIL_S else "", text)
        # 방송이 끝나면 백엔드는 앞줄을 지운다. 시험은 이어서 듣는다
        self.before, self.at = "" if ends else text, now
        return ("end", ends) if ends else ("warn", warns) if warns else ("", "")
