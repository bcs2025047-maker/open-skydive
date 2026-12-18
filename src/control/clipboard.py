import io
import time
from PIL import Image
import win32clipboard
import win32con

from src.privacy.guard import scrub_text


def read_clipboard_text(scrub: bool = True, max_chars: int = 8000) -> tuple[bool, str]:
    """Reads Unicode text from the Windows clipboard, optionally scrubbing secrets."""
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
    """Copies Unicode text into the Windows clipboard for reliable Ctrl+V pasting."""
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
    return False, "Failed to write text to clipboard"


def write_clipboard_image(image: Image.Image) -> tuple[bool, str]:
    """Copies a PIL Image to the Windows clipboard (CF_DIB) so it can be pasted via Ctrl+V."""
    output = io.BytesIO()
    image.convert("RGB").save(output, "BMP")
    dib_data = output.getvalue()[14:]  # Strip 14-byte BMP file header
    output.close()

    for _ in range(3):
        try:
            win32clipboard.OpenClipboard()
            try:
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardData(win32con.CF_DIB, dib_data)
            finally:
                win32clipboard.CloseClipboard()
            return True, "Copied screenshot to clipboard"
        except Exception:
            time.sleep(0.05)
    return False, "Failed to copy screenshot to clipboard"