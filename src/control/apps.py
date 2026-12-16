import ctypes
import os
import subprocess
import time
import win32con
import win32gui
import win32process

from src.config import Settings, settings
from src.privacy.guard import get_foreground_window, get_hwnd_process_name, is_window_allowed


DWMWA_CLOAKED = 14

# canonical_name: (window_title_keyword, target, aliases)
APP_REGISTRY: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "calculator": ("calculator", "calc.exe", ("calc", "calculator", "windows calculator")),
    "notepad": ("notepad", "notepad.exe", ("notepad", "notes", "text editor")),
    "chrome": ("chrome", "chrome.exe", ("chrome", "google chrome")),
    "edge": ("edge", "msedge.exe", ("edge", "microsoft edge")),
    "visual studio code": ("visual studio code", "code", ("vscode", "vs code", "visual studio code", "code")),
    "file explorer": ("file explorer", "explorer.exe", ("explorer", "file explorer", "files")),
    "telegram": (
        "telegram",
        r"%APPDATA%\Telegram Desktop\Telegram.exe",
        ("telegram", "telegram desktop", "tg"),
    ),
    "whatsapp": (
        "whatsapp",
        "https://web.whatsapp.com",
        ("whatsapp", "whatsapp web", "wa"),
    ),
    "spotify": (
        "spotify",
        r"%APPDATA%\Spotify\Spotify.exe",
        ("spotify", "spotify app", "music"),
    ),
}


def resolve_allowed_app(
    app_name: str,
    cfg: Settings = settings,
) -> tuple[bool, str, str, str]:
    """Validates an app request against APP_REGISTRY and the privacy window allowlist."""
    query = app_name.strip().lower()
    if not query:
        return False, "", "", "No application name provided"

    matched_canonical = ""
    title_kw = ""
    launch_cmd = ""

    for canonical, (kw, target, aliases) in APP_REGISTRY.items():
        if query == canonical or query in aliases or any(alias in query for alias in aliases):
            matched_canonical = canonical
            title_kw = kw
            launch_cmd = target
            break

    if not matched_canonical:
        return (
            False,
            "",
            "",
            f"App '{app_name}' is not in the safe app registry ({', '.join(APP_REGISTRY.keys())})",
        )

    allowed, reason = is_window_allowed(title_kw, cfg.allowed_windows, cfg.blocked_windows)
    if not allowed:
        return False, matched_canonical, launch_cmd, f"Blocked by privacy policy: {reason}"

    return True, matched_canonical, launch_cmd, "Allowed"


def _is_window_cloaked(hwnd: int) -> bool:
    try:
        cloaked = ctypes.c_int(0)
        res = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            hwnd,
            DWMWA_CLOAKED,
            ctypes.byref(cloaked),
            ctypes.sizeof(cloaked),
        )
        return res == 0 and cloaked.value != 0
    except Exception:
        return False


def _force_foreground(hwnd: int) -> bool:
    """Reliably brings a window to the foreground on Windows 11."""
    try:
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        else:
            win32gui.ShowWindow(hwnd, win32con.SW_SHOW)

        fg_hwnd = win32gui.GetForegroundWindow()
        fg_tid = win32process.GetWindowThreadProcessId(fg_hwnd)[0] if fg_hwnd else 0
        cur_tid = ctypes.windll.kernel32.GetCurrentThreadId()

        attached = False
        if fg_tid and fg_tid != cur_tid:
            attached = bool(ctypes.windll.user32.AttachThreadInput(cur_tid, fg_tid, True))
        try:
            win32gui.BringWindowToTop(hwnd)
            win32gui.SetForegroundWindow(hwnd)
        finally:
            if attached:
                ctypes.windll.user32.AttachThreadInput(cur_tid, fg_tid, False)
        return True
    except Exception:
        return False


def focus_existing_window(title_keyword: str) -> bool:
    """Finds a visible, non-cloaked window matching title_keyword or process name and brings it to front."""
    target_kw = title_keyword.lower()
    found_hwnd: list[int] = []

    def _enum_cb(hwnd: int, _: object) -> bool:
        if not win32gui.IsWindowVisible(hwnd) or _is_window_cloaked(hwnd):
            return True
        title = (win32gui.GetWindowText(hwnd) or "").lower()
        proc = get_hwnd_process_name(hwnd).lower()
        if target_kw in title or target_kw in proc:
            found_hwnd.append(hwnd)
            return False
        return True

    try:
        win32gui.EnumWindows(_enum_cb, None)
    except Exception:
        pass

    if not found_hwnd:
        return False

    return _force_foreground(found_hwnd[0])


def _wait_until_focused(title_keyword: str, timeout_sec: float = 3.5) -> bool:
    deadline = time.monotonic() + timeout_sec
    kw = title_keyword.lower()
    while time.monotonic() < deadline:
        fg = get_foreground_window()
        if fg:
            proc = get_hwnd_process_name(fg.hwnd).lower()
            if kw in fg.title.lower() or kw in proc:
                return True
        focus_existing_window(kw)
        time.sleep(0.2)
    return False


def _start_target(canonical: str, launch_cmd: str) -> None:
    expanded = os.path.expandvars(launch_cmd)
    if canonical == "telegram":
        candidates = (
            expanded,
            os.path.expandvars(r"%LOCALAPPDATA%\Programs\Telegram Desktop\Telegram.exe"),
        )
        for path in candidates:
            if os.path.exists(path):
                os.startfile(path)
                return
        os.startfile("tg://")
        return

    if canonical == "spotify":
        if os.path.exists(expanded):
            os.startfile(expanded)
            return
        os.startfile("spotify:")
        return

    if hasattr(os, "startfile"):
        os.startfile(expanded)
    else:
        subprocess.Popen([expanded], shell=False)


def launch_and_focus_app(
    app_name: str,
    cfg: Settings = settings,
    wait_sec: float = 3.5,
) -> tuple[bool, str, str]:
    """Opens or focuses an allowlisted app/web app and waits until it is active."""
    ok, canonical, launch_cmd, reason = resolve_allowed_app(app_name, cfg)
    if not ok:
        return False, canonical, reason

    if not focus_existing_window(canonical):
        try:
            _start_target(canonical, launch_cmd)
        except Exception as exc:
            return False, canonical, f"Failed to launch '{canonical}': {exc}"

    focused = _wait_until_focused(canonical, timeout_sec=wait_sec)
    if focused:
        return True, canonical, f"Opened and focused '{canonical}'"
    return True, canonical, f"Launched '{canonical}' (focus pending)"