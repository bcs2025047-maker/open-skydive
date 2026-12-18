from dataclasses import dataclass
import time
import mss
import numpy as np
from PIL import Image, ImageDraw

from src.config import Settings, settings
from src.privacy.audit import AuditLogger
from src.privacy.guard import (
    enable_dpi_awareness,
    find_sensitive_rects,
    get_foreground_window,
    get_hwnd_process_name,
    is_window_allowed,
)


@dataclass
class CaptureResult:
    allowed: bool
    reason: str
    window_title: str = ""
    window_hwnd: int = 0
    image: Image.Image | None = None
    changed: bool = True
    redacted_count: int = 0


class ScreenCaptureGuard:
    """Deny-first window capture with local PII/password masking and frame diff gating."""

    def __init__(self, cfg: Settings = settings, audit: AuditLogger | None = None) -> None:
        enable_dpi_awareness()
        self.cfg = cfg
        self.audit = audit or AuditLogger(cfg.audit_dir, enabled=cfg.audit_enabled)
        self._last_thumb: np.ndarray | None = None
        self._last_capture_ts: float = 0.0

    def capture_if_allowed(self, force: bool = False) -> CaptureResult:
        win = get_foreground_window()
        if not win:
            return CaptureResult(allowed=False, reason="No active foreground window")

        proc_name = get_hwnd_process_name(win.hwnd)
        allowed, reason = is_window_allowed(
            win.title,
            self.cfg.allowed_windows,
            self.cfg.blocked_windows,
            process_name=proc_name,
        )
        if not allowed:
            self.audit.log_event(
                "capture_blocked",
                {"window": win.title, "process": proc_name, "reason": reason},
            )
            return CaptureResult(
                allowed=False,
                reason=reason,
                window_title=win.title,
                window_hwnd=win.hwnd,
            )

        now = time.monotonic()
        if not force and (now - self._last_capture_ts) < self.cfg.min_capture_interval_sec:
            return CaptureResult(
                allowed=True,
                reason="Throttled",
                window_title=win.title,
                window_hwnd=win.hwnd,
                changed=False,
            )

        left, top, right, bottom = win.rect
        if right <= left or bottom <= top:
            return CaptureResult(
                allowed=False,
                reason="Minimized or zero-size window",
                window_title=win.title,
                window_hwnd=win.hwnd,
            )

        with mss.mss() as sct:
            virtual = sct.monitors[0]
            v_left, v_top = virtual["left"], virtual["top"]
            v_right = v_left + virtual["width"]
            v_bottom = v_top + virtual["height"]

            c_left = max(left, v_left)
            c_top = max(top, v_top)
            c_right = min(right, v_right)
            c_bottom = min(bottom, v_bottom)
            if c_right <= c_left or c_bottom <= c_top:
                return CaptureResult(
                    allowed=False,
                    reason="Window outside visible screen bounds",
                    window_title=win.title,
                    window_hwnd=win.hwnd,
                )

            raw = sct.grab(
                {
                    "left": c_left,
                    "top": c_top,
                    "width": c_right - c_left,
                    "height": c_bottom - c_top,
                }
            )
            img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")

        # Locally redact password and secret fields before resizing or transmitting
        secret_rects = find_sensitive_rects(win.hwnd) if self.cfg.redact_sensitive_fields else []
        if secret_rects:
            draw = ImageDraw.Draw(img)
            for s_left, s_top, s_right, s_bottom in secret_rects:
                draw.rectangle(
                    [
                        max(0, s_left - c_left),
                        max(0, s_top - c_top),
                        min(img.width, s_right - c_left),
                        min(img.height, s_bottom - c_top),
                    ],
                    fill=(0, 0, 0),
                )

        if img.width > self.cfg.max_image_width:
            ratio = self.cfg.max_image_width / float(img.width)
            new_h = max(1, int(img.height * ratio))
            img = img.resize((self.cfg.max_image_width, new_h), Image.Resampling.LANCZOS)

        thumb = np.asarray(img.resize((64, 36)).convert("L"), dtype=np.float32) / 255.0
        changed = True
        if self._last_thumb is not None and not force:
            diff = float(np.mean(np.abs(thumb - self._last_thumb)))
            changed = diff >= self.cfg.frame_diff_threshold

        self._last_thumb = thumb
        self._last_capture_ts = now

        if changed:
            self.audit.log_event(
                "frame_captured",
                {
                    "window": win.title,
                    "process": proc_name,
                    "size": [img.width, img.height],
                    "redacted_fields": len(secret_rects),
                },
            )

        return CaptureResult(
            allowed=True,
            reason=reason,
            window_title=win.title,
            window_hwnd=win.hwnd,
            image=img if changed else None,
            changed=changed,
            redacted_count=len(secret_rects),
        )
    