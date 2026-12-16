from datetime import datetime, timezone
from pathlib import Path
import json


class AuditLogger:
    """Saves every outgoing frame and payload locally so privacy can be verified byte-for-byte."""

    def __init__(self, base_dir: Path, enabled: bool = True) -> None:
        self.enabled = enabled
        self._frame_seq = 0
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.session_dir = base_dir / f"session_{ts}"
        self.log_file = self.session_dir / "events.jsonl"
        if self.enabled:
            self.session_dir.mkdir(parents=True, exist_ok=True)

    def log_event(self, event_type: str, payload: dict) -> None:
        if not self.enabled:
            return
        record = {
            "ts_utc": datetime.now(timezone.utc).isoformat(),
            "type": event_type,
            **payload,
        }
        with self.log_file.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

    def log_frame(self, jpeg_bytes: bytes, meta: dict) -> Path | None:
        if not self.enabled:
            return None
        self._frame_seq += 1
        frame_path = self.session_dir / f"frame_{self._frame_seq:04d}.jpg"
        frame_path.write_bytes(jpeg_bytes)
        self.log_event(
            "outgoing_frame",
            {
                "file": frame_path.name,
                "bytes": len(jpeg_bytes),
                **meta,
            },
        )
        return frame_path