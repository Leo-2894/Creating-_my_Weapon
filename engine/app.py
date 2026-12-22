"""AI 엔진 서버의 뼈대(LC-44). 지금은 켜졌는지만 답한다. 음성 받기와 판정은 LC-46에서 넣는다."""
import platform

from fastapi import FastAPI

app = FastAPI(title="AI 엔진")


@app.get("/health")
def health():
    return {"python": platform.python_version(), "analysis": "NOT_IMPLEMENTED"}
