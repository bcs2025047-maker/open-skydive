import time
import win32clipboard
import win32con

from src.privacy.guard import scrub_text


def read_clipboard_text(scrub: bool = True, max_chars: int = 4000) -> tuple[bool, str]:
    """Reads Unicode text from the Windows clipboard and redacts secrets before returning."""
    for _ in range(3):
        try:
            win32clipboard.OpenClipboard()
            try:
                if not win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
                    return True, ""
                data = win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT) or ""
            finally:
                win32clipboard.CloseClipboard()

            text = str(data)
            if scrub:
                text = scrub_text(text)
            if len(text) > max_chars:
                text = text[:max_chars] + "\n...[truncated]"
            return True, text
        except Exception:
            time.sleep(0.05)
    return False, "Clipboard is busy or locked by another application"


def write_clipboard_text(text: str) -> tuple[bool, str]:
    """Copies plain text into the Windows clipboard for fast pasting (Ctrl+V)."""
    for _ in range(3):
        try:
            win32clipboard.OpenClipboard()
            try:
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text)
            finally:
                win32clipboard.CloseClipboard()
            return True, f"Copied {len(text)} characters to clipboard"
        except Exception:
            time.sleep(0.05)
    return False, "Failed to write to clipboard"