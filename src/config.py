from dataclasses import dataclass
import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Settings:
    gemini_api_key: str = os.getenv("GEMINI_API_KEY", "")
    gemini_live_model: str = os.getenv("GEMINI_LIVE_MODEL", "gemini-4-live")
    allowed_windows: tuple[str, ...] = tuple(
        w.strip().lower()
        for w in os.getenv(
            "ALLOWED_WINDOWS",
            "notepad,calculator,chrome,edge,visual studio code,file explorer,telegram,whatsapp,spotify",
        ).split(",")
        if w.strip()
    )
    blocked_windows: tuple[str, ...] = tuple(
        w.strip().lower()
        for w in os.getenv(
            "BLOCKED_WINDOWS",
            "password,1password,bitwarden,keepass,credential,bank,wallet,metamask,incognito,private browsing,settings,control panel,registry editor,task manager",
        ).split(",")
        if w.strip()
    )
    redact_sensitive_fields: bool = os.getenv("REDACT_SENSITIVE_FIELDS", "true").lower() in ("1", "true", "yes")
    scrub_clipboard: bool = os.getenv("SCRUB_CLIPBOARD", "true").lower() in ("1", "true", "yes")
    screenshots_dir: Path = Path(os.getenv("SCREENSHOTS_DIR", "screenshots"))
    max_image_width: int = int(os.getenv("MAX_IMAGE_WIDTH", "1280"))
    jpeg_quality: int = int(os.getenv("JPEG_QUALITY", "75"))
    frame_diff_threshold: float = float(os.getenv("FRAME_DIFF_THRESHOLD", "0.02"))
    min_capture_interval_sec: float = float(os.getenv("MIN_CAPTURE_INTERVAL_SEC", "1.0"))
    max_elements: int = int(os.getenv("MAX_ELEMENTS", "60"))
    audit_dir: Path = Path(os.getenv("AUDIT_DIR", "audit_log"))
    audit_enabled: bool = os.getenv("AUDIT_ENABLED", "true").lower() in ("1", "true", "yes")
    ollama_base_url: str = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
    ollama_model: str = os.getenv("OLLAMA_MODEL", "qwen2.5vl:7b")
    whisper_model_size: str = os.getenv("WHISPER_MODEL_SIZE", "base.en")
    local_tts_enabled: bool = os.getenv("LOCAL_TTS_ENABLED", "true").lower() in ("1", "true", "yes")

    @property
    def diff_threshold(self) -> float:
        return self.frame_diff_threshold


settings = Settings()