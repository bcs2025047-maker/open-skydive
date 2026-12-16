from dataclasses import dataclass
import io
import time
from PIL import Image, ImageDraw
import uiautomation as auto

from src.capture.screen import CaptureResult, PrivacyScreenCapture
from src.config import Settings, settings
from src.privacy.guard import SENSITIVE_FIELD_KEYWORDS, scrub_text


INTERACTIVE_CONTROL_TYPES = frozenset(
    {
        "ButtonControl",
        "EditControl",
        "HyperlinkControl",
        "MenuItemControl",
        "TabItemControl",
        "CheckBoxControl",
        "RadioButtonControl",
        "ComboBoxControl",
        "ListItemControl",
        "TreeItemControl",
        "SplitButtonControl",
        "SliderControl",
    }
)

# High-contrast tag palette (RGB)
TAG_COLORS = (
    (220, 38, 38),   # red
    (37, 99, 235),   # blue
    (5, 150, 105),   # emerald
    (217, 119, 6),   # amber
    (124, 58, 237),  # violet
)


@dataclass(frozen=True)
class UIElement:
    element_id: int
    control_type: str
    name: str
    rect: tuple[int, int, int, int]  # Real screen coords: left, top, right, bottom
    center: tuple[int, int]          # Exact real screen click point (x, y)

    @property
    def short_type(self) -> str:
        return self.control_type.replace("Control", "")


@dataclass
class GroundedFrame:
    allowed: bool
    reason: str
    window_title: str = ""
    window_hwnd: int = 0
    elements: dict[int, UIElement] | None = None
    annotated_jpeg: bytes | None = None
    annotated_image: Image.Image | None = None
    prompt_catalog: str = ""
    redacted_count: int = 0


def deduplicate_candidates(
    candidates: list[tuple[str, str, tuple[int, int, int, int]]],
    center_tolerance: int = 10,
) -> list[tuple[str, str, tuple[int, int, int, int]]]:
    """Removes duplicate/nested controls sharing almost the exact same center point."""
    kept: list[tuple[str, str, tuple[int, int, int, int]]] = []
    seen_centers: list[tuple[int, int]] = []

    for ctrl_type, name, rect in candidates:
        cx = (rect[0] + rect[2]) // 2
        cy = (rect[1] + rect[3]) // 2
        if any(
            abs(cx - sx) <= center_tolerance and abs(cy - sy) <= center_tolerance
            for sx, sy in seen_centers
        ):
            continue
        seen_centers.append((cx, cy))
        kept.append((ctrl_type, name, rect))

    return kept


def build_prompt_catalog(elements: dict[int, UIElement]) -> str:
    """Compact text table sent alongside the SoM image so the model knows exact element roles."""
    lines = []
    for eid, el in elements.items():
        label = el.name if el.name else "(unlabeled)"
        lines.append(f"[{eid}] {el.short_type}: {label}")
    return "\n".join(lines)


def render_som_overlay(
    base_image: Image.Image,
    win_rect: tuple[int, int, int, int],
    elements: dict[int, UIElement],
) -> Image.Image:
    """Draws numbered [1], [2], [3] bounding boxes scaled accurately onto the redacted image."""
    img = base_image.copy()
    draw = ImageDraw.Draw(img)

    win_left, win_top, win_right, win_bottom = win_rect
    win_w = max(1, win_right - win_left)
    win_h = max(1, win_bottom - win_top)
    scale_x = img.width / win_w
    scale_y = img.height / win_h

    for eid, el in elements.items():
        color = TAG_COLORS[(eid - 1) % len(TAG_COLORS)]
        l, t, r, b = el.rect
        x1 = max(0, min(img.width - 1, int((l - win_left) * scale_x)))
        y1 = max(0, min(img.height - 1, int((t - win_top) * scale_y)))
        x2 = max(x1 + 1, min(img.width - 1, int((r - win_left) * scale_x)))
        y2 = max(y1 + 1, min(img.height - 1, int((b - win_top) * scale_y)))

        draw.rectangle((x1, y1, x2, y2), outline=color, width=2)

        tag = str(eid)
        tag_w = max(18, len(tag) * 7 + 8)
        tag_h = 15
        tag_y1 = max(0, y1 - tag_h)
        tag_x2 = min(img.width - 1, x1 + tag_w)
        draw.rectangle((x1, tag_y1, tag_x2, tag_y1 + tag_h), fill=color)
        draw.text((x1 + 4, tag_y1 + 2), tag, fill=(255, 255, 255))

    return img


class SetOfMarkGrounder:
    def __init__(
        self,
        capture: PrivacyScreenCapture | None = None,
        cfg: Settings = settings,
        max_elements: int = 60,
        max_nodes: int = 400,
        max_depth: int = 10,
    ) -> None:
        self.cfg = cfg
        self.capture = capture or PrivacyScreenCapture(cfg)
        self.max_elements = max_elements
        self.max_nodes = max_nodes
        self.max_depth = max_depth

    def _scan_interactive_elements(
        self, hwnd: int, win_rect: tuple[int, int, int, int]
    ) -> dict[int, UIElement]:
        win_left, win_top, win_right, win_bottom = win_rect
        win_area = max(1, (win_right - win_left) * (win_bottom - win_top))
        raw_candidates: list[tuple[str, str, tuple[int, int, int, int]]] = []

        try:
            root = auto.ControlFromHandle(hwnd)
            if not root:
                return {}

            stack: list[tuple[auto.Control, int]] = [(root, 0)]
            visited = 0

            while stack and visited < self.max_nodes:
                ctrl, depth = stack.pop()
                visited += 1

                # Push children first (reverse so top-to-bottom visual order is preserved)
                if depth < self.max_depth:
                    try:
                        children = ctrl.GetChildren()
                        for child in reversed(children):
                            stack.append((child, depth + 1))
                    except Exception:
                        pass

                ctrl_type = ctrl.ControlTypeName or ""
                if ctrl_type not in INTERACTIVE_CONTROL_TYPES:
                    continue

                # Skip disabled or offscreen controls
                try:
                    if not ctrl.IsEnabled or ctrl.IsOffscreen:
                        continue
                except Exception:
                    continue

                # Privacy check: never expose password/secret fields as clickable targets
                try:
                    if bool(ctrl.GetPropertyValue(auto.PropertyId.IsPasswordProperty)):
                        continue
                except Exception:
                    pass

                raw_name = (ctrl.Name or "").strip()
                if ctrl_type == "EditControl" and any(
                    kw in raw_name.lower() for kw in SENSITIVE_FIELD_KEYWORDS
                ):
                    continue

                box = ctrl.BoundingRectangle
                if not box or box.width() < 8 or box.height() < 8:
                    continue

                # Clip to visible window bounds
                cl = max(win_left, box.left)
                ct = max(win_top, box.top)
                cr = min(win_right, box.right)
                cb = min(win_bottom, box.bottom)
                w, h = cr - cl, cb - ct
                if w < 8 or h < 8:
                    continue

                # Skip giant container boxes (>65% of window) that obscure smaller buttons
                if (w * h) > (0.65 * win_area):
                    continue

                safe_name = scrub_text(raw_name)[:60]
                raw_candidates.append((ctrl_type, safe_name, (cl, ct, cr, cb)))
        except Exception:
            return {}

        deduped = deduplicate_candidates(raw_candidates)[: self.max_elements]
        elements: dict[int, UIElement] = {}
        for idx, (ctrl_type, safe_name, rect) in enumerate(deduped, start=1):
            center = ((rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2)
            elements[idx] = UIElement(
                element_id=idx,
                control_type=ctrl_type,
                name=safe_name,
                rect=rect,
                center=center,
            )
        return elements

    def capture_grounded_frame(self, force: bool = True) -> GroundedFrame:
        cap_res: CaptureResult = self.capture.capture_if_allowed(force=force)
        if not cap_res.allowed or not cap_res.window or cap_res.image is None:
            return GroundedFrame(
                allowed=False,
                reason=cap_res.reason,
                window_title=cap_res.window.title if cap_res.window else "",
            )

        elements = self._scan_interactive_elements(cap_res.window.hwnd, cap_res.window.rect)
        som_img = render_som_overlay(cap_res.image, cap_res.window.rect, elements)

        buf = io.BytesIO()
        som_img.save(buf, format="JPEG", quality=self.cfg.jpeg_quality, optimize=True)
        som_jpeg = buf.getvalue()

        catalog = build_prompt_catalog(elements)
        self.capture.audit.log_frame(
            som_jpeg,
            {
                "kind": "som_annotated",
                "window": cap_res.window.title,
                "element_count": len(elements),
                "redacted_boxes": cap_res.redacted_count,
            },
        )

        return GroundedFrame(
            allowed=True,
            reason=cap_res.reason,
            window_title=cap_res.window.title,
            window_hwnd=cap_res.window.hwnd,
            elements=elements,
            annotated_jpeg=som_jpeg,
            annotated_image=som_img,
            prompt_catalog=catalog,
            redacted_count=cap_res.redacted_count,
        )


if __name__ == "__main__":
    print("Set-of-Mark Grounding Smoke Test")
    print("Switch focus to Notepad, Calculator, or Chrome within 4 seconds...")
    for sec in range(4, 0, -1):
        print(f"  Capturing in {sec}...")
        time.sleep(1)

    grounder = SetOfMarkGrounder()
    frame = grounder.capture_grounded_frame(force=True)
    if not frame.allowed:
        print(f"PAUSED: {frame.reason} (window='{frame.window_title}')")
    else:
        count = len(frame.elements or {})
        print(f"\nGROUNDED WINDOW: {frame.window_title}")
        print(f"Interactive elements detected: {count}")
        print("-" * 50)
        print(frame.prompt_catalog or "(No interactive UIA elements found)")
        print("-" * 50)
        print(f"Open the latest JPEG in: {grounder.capture.audit.session_dir}")