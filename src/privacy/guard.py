import ctypes
from dataclasses import dataclass
import os
import re
import uiautomation as auto
import win32gui
import win32process


SENSITIVE_FIELD_KEYWORDS: tuple[str, ...] = (
    "password",
    "passcode",
    "secret",
    "api key",
    "apikey",
    "token",
    "cvv",
    "pin",
    "ssn",
    "otp",
    "private key",
    "seed phrase",
)

SECRET_TEXT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bAIza[0-9A-Za-z\-_]{20,}\b"), "[REDACTED_GOOGLE_KEY]"),
    (re.compile(r"\bsk-[0-9A-Za-z\-_]{20,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bgh[pousr]_[0-9A-Za-z]{20,}\b"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"(?i)\b(?:otp|pin|code|passcode)\s*[:=\-]?\s*\d{4,8}\b"), "[REDACTED_OTP]"),
    (re.compile(r"(?i)\b(?:password|passwd|pwd|secret|api[_\s-]?key|token)\s*[:=]\s*\S+"), "[REDACTED_SECRET]"),
    (re.compile(r"\b(?:\d[ -]*?){13,16}\b"), "[REDACTED_CARD]"),
    (re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), "[REDACTED_SSN]"),
)
@dataclass(frozen=True)
class WindowInfo:
    hwnd: int
    title: str
    rect: tuple[int, int, int, int]


def enable_dpi_awareness() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def get_foreground_window() -> WindowInfo | None:
    hwnd = win32gui.GetForegroundWindow()
    if not hwnd:
        return None
    title = (win32gui.GetWindowText(hwnd) or "").strip()
    try:
        rect = win32gui.GetWindowRect(hwnd)
    except Exception:
        rect = (0, 0, 0, 0)
    return WindowInfo(hwnd=hwnd, title=title, rect=rect)


def get_hwnd_process_name(hwnd: int) -> str:
    """Returns the executable basename (e.g., 'Spotify.exe') for a window handle."""
    try:
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        if not pid:
            return ""
        import psutil  # type: ignore

        return os.path.basename(psutil.Process(pid).exe())
    except Exception:
        return ""


def is_window_allowed(
    title: str,
    allowed_windows: tuple[str, ...],
    blocked_windows: tuple[str, ...],
    process_name: str = "",
) -> tuple[bool, str]:
    clean_title = (title or "").strip()
    clean_proc = (process_name or "").strip().lower()
    if not clean_title and not clean_proc:
        return False, "Empty window title"

    title_lower = clean_title.lower()
    haystack = f"{title_lower} {clean_proc}".strip()

    for blocked in blocked_windows:
        if blocked and blocked in haystack:
            return False, f"Window '{clean_title or clean_proc}' matched deny rule '{blocked}'"

    if "*" in allowed_windows or "all" in allowed_windows:
        return True, "Matched wildcard allow rule '*'"

    for allowed in allowed_windows:
        if allowed and allowed in haystack:
            return True, f"Matched allow rule '{allowed}'"

    return False, f"Window '{clean_title or clean_proc}' is not in allowlist"


def scrub_text(text: str) -> str:
    scrubbed = text
    for pat, replacement in SECRET_TEXT_PATTERNS:
        scrubbed = pat.sub(replacement, scrubbed)
    return scrubbed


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