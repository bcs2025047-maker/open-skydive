from dataclasses import dataclass
import io
import time
import mss
import numpy as np
from PIL import Image, ImageDraw

from src.config import Settings, settings
from src.privacy.audit import AuditLogger
from src.privacy.guard import (
    WindowInfo,
    enable_dpi_awareness,
    find_sensitive_rects,
    get_foreground_window,
    is_window_allowed,
)


@dataclass
class CaptureResult:
    allowed: bool
    changed: bool
    reason: str
    window: WindowInfo | None = None
    jpeg_bytes: bytes | None = None
    image: Image.Image | None = None
    diff_score: float = 0.0
    redacted_count: int = 0


class PrivacyScreenCapture:
    def __init__(self, cfg: Settings = settings) -> None:
        enable_dpi_awareness()
        self.cfg = cfg
        self.sct = mss.MSS()
        self.audit = AuditLogger(cfg.audit_dir, enabled=cfg.audit_enabled)
        self._prev_thumb: np.ndarray | None = None
        self._prev_hwnd: int | None = None

    def _compute_diff(self, img: Image.Image) -> float:
        thumb = np.asarray(img.convert("L").resize((160, 90)), dtype=np.float32) / 255.0
        if self._prev_thumb is None or self._prev_thumb.shape != thumb.shape:
            self._prev_thumb = thumb
            return 1.0
        diff = float(np.mean(np.abs(thumb - self._prev_thumb)))
        return diff

    def _redact_image(
        self,
        img: Image.Image,
        win_rect: tuple[int, int, int, int],
        sensitive_rects: list[tuple[int, int, int, int]],
    ) -> int:
        if not sensitive_rects:
            return 0
        draw = ImageDraw.Draw(img)
        win_left, win_top, _, _ = win_rect
        count = 0
        for left, top, right, bottom in sensitive_rects:
            rel = (
                max(0, left - win_left),
                max(0, top - win_top),
                min(img.width, right - win_left),
                min(img.height, bottom - win_top),
            )
            if rel[2] > rel[0] and rel[3] > rel[1]:
                draw.rectangle(rel, fill=(0, 0, 0), outline=(220, 38, 38), width=2)
                draw.text((rel[0] + 4, rel[1] + 2), "REDACTED", fill=(255, 255, 255))
                count += 1
        return count

    def capture_if_allowed(self, force: bool = False) -> CaptureResult:
        win = get_foreground_window()
        if not win:
            self.audit.log_event("capture_paused", {"reason": "No active foreground window"})
            return CaptureResult(allowed=False, changed=False, reason="No active foreground window")

        allowed, reason = is_window_allowed(
            win.title, self.cfg.allowed_windows, self.cfg.blocked_windows
        )
        if not allowed:
            self.audit.log_event("capture_paused", {"window": win.title, "reason": reason})
            return CaptureResult(allowed=False, changed=False, reason=reason, window=win)

        left, top, right, bottom = win.rect
        region = {"left": left, "top": top, "width": right - left, "height": bottom - top}
        raw = self.sct.grab(region)
        img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")

        # Local pre-flight password/secret redaction BEFORE diffing or encoding
        sensitive_rects = find_sensitive_rects(win.hwnd)
        redacted_count = self._redact_image(img, win.rect, sensitive_rects)

        # Force frame on window switch; otherwise throttle via pixel diff
        switched = self._prev_hwnd != win.hwnd
        diff_score = 1.0 if switched else self._compute_diff(img)
        if not force and not switched and diff_score < self.cfg.frame_diff_threshold:
            return CaptureResult(
                allowed=True,
                changed=False,
                reason="Below diff threshold (token saved)",
                window=win,
                diff_score=diff_score,
                redacted_count=redacted_count,
            )

        self._prev_hwnd = win.hwnd
        self._prev_thumb = np.asarray(img.convert("L").resize((160, 90)), dtype=np.float32) / 255.0

        # Downscale to 720p cap and compress to JPEG
        if img.width > self.cfg.max_image_width:
            ratio = self.cfg.max_image_width / img.width
            img = img.resize((self.cfg.max_image_width, int(img.height * ratio)), Image.LANCZOS)

        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=self.cfg.jpeg_quality, optimize=True)
        jpeg_bytes = buf.getvalue()

        self.audit.log_frame(
            jpeg_bytes,
            {
                "window": win.title,
                "diff_score": round(diff_score, 4),
                "redacted_boxes": redacted_count,
            },
        )
        return CaptureResult(
            allowed=True,
            changed=True,
            reason=reason,
            window=win,
            jpeg_bytes=jpeg_bytes,
            image=img,
            diff_score=diff_score,
            redacted_count=redacted_count,
        )


if __name__ == "__main__":
    print("Privacy Capture Smoke Test (running for 12s)...")
    print("Switch between Notepad/Chrome and a blocked/unlisted window to test.")
    cap = PrivacyScreenCapture()
    for i in range(12):
        res = cap.capture_if_allowed()
        title = res.window.title if res.window else "None"
        if not res.allowed:
            print(f"[{i+1:02d}] PAUSED   | {title} | {res.reason}")
        elif not res.changed:
            print(f"[{i+1:02d}] SKIPPED  | {title} | diff={res.diff_score:.4f} (tokens saved)")
        else:
            kb = len(res.jpeg_bytes or b"") / 1024
            print(
                f"[{i+1:02d}] CAPTURED | {title} | {kb:.1f} KB | "
                f"diff={res.diff_score:.4f} | redacted={res.redacted_count}"
            )
        time.sleep(1.0)
    print(f"Inspect exact outgoing frames in: {cap.audit.session_dir}")