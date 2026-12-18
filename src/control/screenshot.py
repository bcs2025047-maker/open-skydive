from datetime import datetime
from pathlib import Path
import re
import mss
from PIL import Image

from src.config import Settings, settings
from src.control.clipboard import write_clipboard_image
from src.privacy.guard import enable_dpi_awareness, get_foreground_window


def capture_and_save_screenshot(
    scope: str = "full",
    filename: str = "",
    copy_to_clipboard: bool = True,
    cfg: Settings = settings,
) -> tuple[bool, dict]:
    """Takes a full-screen or active-window screenshot, saves PNG, and optionally copies it to clipboard."""
    enable_dpi_awareness()
    out_dir: Path = cfg.screenshots_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    clean_name = re.sub(r"[^A-Za-z0-9_\-]", "_", filename.strip()) if filename else ""
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    file_path = out_dir / f"{clean_name or 'screenshot'}_{stamp}.png"

    try:
        with mss.mss() as sct:
            if scope.lower() == "window":
                win = get_foreground_window()
                if not win:
                    return False, {"message": "No active foreground window to capture"}
                left, top, right, bottom = win.rect
                virtual = sct.monitors[0]
                c_left = max(left, virtual["left"])
                c_top = max(top, virtual["top"])
                c_right = min(right, virtual["left"] + virtual["width"])
                c_bottom = min(bottom, virtual["top"] + virtual["height"])
                if c_right <= c_left or c_bottom <= c_top:
                    return False, {"message": "Active window is minimized or off-screen"}
                region = {
                    "left": c_left,
                    "top": c_top,
                    "width": c_right - c_left,
                    "height": c_bottom - c_top,
                }
            else:
                # Primary monitor (falls back to virtual desktop if needed)
                region = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]

            raw = sct.grab(region)
            img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")

        img.save(file_path, format="PNG")
        copied = False
        if copy_to_clipboard:
            copied, _ = write_clipboard_image(img)

        return True, {
            "path": str(file_path.resolve()),
            "scope": scope.lower(),
            "size": [img.width, img.height],
            "copied_to_clipboard": copied,
        }
    except Exception as exc:
        return False, {"message": f"Screenshot failed: {exc}"}