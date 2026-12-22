"""시연 페이지. 판정, Transcribe, 금액 한도의 코드는 ai-engine/app에 한 벌만 있고 여기서 불러 쓴다(LC-47)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "ai-engine"))
