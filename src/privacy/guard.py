from dataclasses import dataclass
import ctypes
import re
import win32gui
import uiautomation as auto


SENSITIVE_FIELD_KEYWORDS = (
    "password",
    "passcode",
    "pin",
    "secret",
    "api key",
    "token",
    "cvv",
    "otp",
)

SECRET_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bAIza[0-9A-Za-z\-_]{20,}\b"), "[REDACTED_GOOGLE_KEY]"),
    (re.compile(r"\bsk-[0-9A-Za-z\-_]{16,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bgh[pousr]_[0-9A-Za-z]{20,}\b"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"), "[REDACTED_JWT]"),
    (re.compile(r"(?i)(password|passwd|secret|token|api[_-]?key)\s*[:=]\s*\S+"), r"\1=[REDACTED]"),
    (re.compile(r"(?i)\b(otp|code|pin)\s*[:\-]?\s*\d{4,8}\b"), r"\1 [REDACTED_OTP]"),
    (re.compile(r"\b(?:\d[ -]*?){13,19}\b"), "[REDACTED_CARD]"),
]


@dataclass(frozen=True)
class WindowInfo:
    hwnd: int
    title: str
    rect: tuple[int, int, int, int]  # left, top, right, bottom


def enable_dpi_awareness() -> None:
    """Prevents 125%/150% Windows scaling coordinate drift between mss, win32gui, and UIA."""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # Per-monitor DPI aware
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def get_foreground_window() -> WindowInfo | None:
    hwnd = win32gui.GetForegroundWindow()
    if not hwnd or not win32gui.IsWindowVisible(hwnd):
        return None

    title = win32gui.GetWindowText(hwnd) or ""
    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    if right <= left or bottom <= top:
        return None

    return WindowInfo(hwnd=hwnd, title=title, rect=(left, top, right, bottom))


def is_window_allowed(
    title: str,
    allowed: tuple[str, ...],
    blocked: tuple[str, ...],
) -> tuple[bool, str]:
    """Deny-first window check: blocked keywords always override allowlist."""
    lower = title.lower().strip()
    if not lower:
        return False, "Untitled or system window"

    for kw in blocked:
        if kw in lower:
            return False, f"Blocked by keyword '{kw}'"

    if not allowed:
        return False, "Allowlist is empty"

    for kw in allowed:
        if kw in lower:
            return True, f"Allowed by keyword '{kw}'"

    return False, f"Window '{title}' is not in allowlist"


def scrub_text(text: str) -> str:
    """Masks credentials, tokens, OTPs, and card numbers before text leaves localhost."""
    cleaned = text
    for pattern, replacement in SECRET_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


def find_sensitive_rects(hwnd: int, max_nodes: int = 250, max_depth: int = 8) -> list[tuple[int, int, int, int]]:
    """Scans active window UIA tree and returns screen bounding boxes for password/secret fields."""
    rects: list[tuple[int, int, int, int]] = []
    try:
        with auto.UIAutomationInitializerInThread(debug=False):
            root = auto.ControlFromHandle(hwnd)
            if not root:
                return rects

            stack: list[tuple[auto.Control, int]] = [(root, 0)]
            visited = 0

            while stack and visited < max_nodes:
                ctrl, depth = stack.pop()
                visited += 1

                is_pwd = False
                try:
                    is_pwd = bool(ctrl.GetPropertyValue(auto.PropertyId.IsPasswordProperty))
                except Exception:
                    is_pwd = False

                name_lower = (ctrl.Name or "").lower()
                is_named_secret = ctrl.ControlTypeName == "EditControl" and any(
                    kw in name_lower for kw in SENSITIVE_FIELD_KEYWORDS
                )

                if is_pwd or is_named_secret:
                    box = ctrl.BoundingRectangle
                    if box and box.width() > 0 and box.height() > 0:
                        rects.append((box.left, box.top, box.right, box.bottom))

                if depth < max_depth:
                    try:
                        for child in ctrl.GetChildren():
                            stack.append((child, depth + 1))
                    except Exception:
                        continue
    except Exception:
        return rects

    return rects