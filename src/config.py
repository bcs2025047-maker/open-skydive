from dataclasses import dataclass
from pathlib import Path
import os
from dotenv import load_dotenv

load_dotenv()


def _parse_csv(value: str) -> tuple[str, ...]:
    return tuple(item.strip().lower() for item in value.split(",") if item.strip())


@dataclass(frozen=True)
class Settings:
    gemini_api_key: str = os.getenv("GEMINI_API_KEY", "")
    gemini_live_model: str = os.getenv("GEMINI_LIVE_MODEL", "gemini-4-live")
    allowed_windows: tuple[str, ...] = _parse_csv(
        os.getenv("ALLOWED_WINDOWS", "notepad,calculator,chrome,visual studio code,file explorer")
    )
    blocked_windows: tuple[str, ...] = _parse_csv(
        os.getenv(
            "BLOCKED_WINDOWS",
            "incognito,inprivate,password,1password,bitwarden,keepass,bank,whatsapp,telegram,.env,credentials",
        )
    )
    frame_diff_threshold: float = float(os.getenv("FRAME_DIFF_THRESHOLD", "0.02"))
    max_image_width: int = 1280
    jpeg_quality: int = 70
    audit_enabled: bool = os.getenv("AUDIT_ENABLED", "true").lower() == "true"
    audit_dir: Path = Path("audit_log")
    ollama_base_url: str = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
    ollama_model: str = os.getenv("OLLAMA_MODEL", "qwen2.5vl:7b")
    whisper_model_size: str = os.getenv("WHISPER_MODEL_SIZE", "base.en")
    local_tts_enabled: bool = os.getenv("LOCAL_TTS_ENABLED", "true").lower() in ("1", "true", "yes")

settings = Settings()
