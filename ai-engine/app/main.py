"""AI 엔진 서버의 뼈대(LC-44, LC-47). 지금은 켜졌는지만 답한다.

음성 받기와 판정은 LC-46에서 넣는다.
"""

import os
import platform

import uvicorn
from fastapi import FastAPI

app = FastAPI(title="AI 엔진")


@app.get("/health")
@app.get("/stt-health")
def build_health_payload() -> dict[str, str]:
    """로드밸런서와 컨테이너의 헬스체크. analysis는 판정 기능의 상태다."""
    return {
        "status": "ok",
        "service": "ai-engine",
        "python": platform.python_version(),
        "analysis": "NOT_IMPLEMENTED",
    }


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("AI_ENGINE_PORT", "8000")))
