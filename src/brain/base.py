from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from src.control.apps import launch_and_focus_app
from src.control.executor import ExecutionResult, SafeOSExecutor
from src.control.risk import ActionRequest
from src.grounding.som import GroundedFrame, SetOfMarkGrounder
from src.overlay.hud import OverlayController


SYSTEM_INSTRUCTION = """You are Open-Skydive, a privacy-first real-time Windows desktop assistant.
You receive Set-of-Mark annotated screenshots where clickable elements are tagged [1], [2], [3] along with an element catalog.

Strict rules:
1. NEVER guess raw pixel coordinates. Always act using element_id from the latest grounded frame.
2. If the user asks to work with an application (such as Calculator, Notepad, Chrome, Edge, VS Code, File Explorer, Telegram, WhatsApp Web, or Spotify) and it is not currently active or visible, call `open_app(app_name=...)` FIRST, then act on the returned element catalog. Otherwise call `observe_screen` before acting.
3. In TEACH mode, use `highlight_element` to guide the user visually without clicking.
4. Respect privacy pauses and safety gate denials immediately—never attempt to bypass a blocked window or denied action.
5. Keep spoken or written responses concise, direct, and grounded in what is actually visible on screen.
"""


TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "observe_screen",
        "description": "Captures the active allowlisted window with Set-of-Mark numbered boxes and returns the interactive element catalog.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "reason": {"type": "STRING", "description": "Why you need a fresh screen observation."}
            },
        },
    },
    {
        "name": "open_app",
        "description": "Opens or brings to the foreground an allowlisted Windows app or logged-in web app (calculator, notepad, chrome, edge, visual studio code, file explorer, telegram, whatsapp, or spotify).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "app_name": {
                    "type": "STRING",
                    "description": "App to open, e.g., 'calculator', 'notepad', 'chrome', 'edge', 'vs code', 'file explorer', 'telegram', 'whatsapp web', 'spotify'.",
                },
                "reason": {"type": "STRING", "description": "Why this app is being opened."},
            },
            "required": ["app_name"],
        },
    },
    {
        "name": "click_element",
        "description": "Clicks an interactive UI element by its Set-of-Mark integer element_id.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "element_id": {"type": "INTEGER", "description": "Numbered Set-of-Mark element ID."},
                "double_click": {"type": "BOOLEAN", "description": "True to double-click instead of single-click."},
                "reason": {"type": "STRING", "description": "Short explanation of why you are clicking this element."},
            },
            "required": ["element_id"],
        },
    },
    {
        "name": "highlight_element",
        "description": "Draws a glowing Teach Mode circle/callout around an element without moving the mouse.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "element_id": {"type": "INTEGER", "description": "Numbered Set-of-Mark element ID to highlight."},
                "label": {"type": "STRING", "description": "Short instruction label shown on the overlay."},
                "duration_sec": {"type": "NUMBER", "description": "How many seconds to display the highlight."},
            },
            "required": ["element_id", "label"],
        },
    },
    {
        "name": "type_text",
        "description": "Types plain text into the currently focused allowlisted input control.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "text": {"type": "STRING", "description": "Plain text to type (never credentials or destructive shell commands)."},
                "reason": {"type": "STRING", "description": "Short explanation of what is being typed."},
            },
            "required": ["text"],
        },
    },
    {
        "name": "press_hotkey",
        "description": "Presses a keyboard shortcut such as ['ctrl', 'c'] or ['enter'].",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "keys": {
                    "type": "ARRAY",
                    "items": {"type": "STRING"},
                    "description": "Ordered list of key names for pyautogui.hotkey.",
                },
                "reason": {"type": "STRING", "description": "Short explanation for pressing the hotkey."},
            },
            "required": ["keys"],
        },
    },
    {
        "name": "scroll_screen",
        "description": "Scrolls vertically inside the focused allowlisted window (positive=up, negative=down).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "amount": {"type": "INTEGER", "description": "Scroll ticks; positive scrolls up, negative scrolls down."},
                "reason": {"type": "STRING", "description": "Why scrolling is needed."},
            },
            "required": ["amount"],
        },
    },
]


@dataclass
class ToolDispatchOutcome:
    response: dict[str, Any]
    new_frame: GroundedFrame | None = None


class DesktopToolDispatcher:
    """Executes model tool calls safely through SetOfMarkGrounder, SafeOSExecutor, and OverlayController."""

    def __init__(
        self,
        grounder: SetOfMarkGrounder,
        executor: SafeOSExecutor,
        overlay: OverlayController | None = None,
    ) -> None:
        self.grounder = grounder
        self.executor = executor
        self.overlay = overlay
        self.latest_frame: GroundedFrame | None = None

    def _set_hud(self, state: str, detail: str = "") -> None:
        if self.overlay is not None:
            self.overlay.set_status(state, detail)

    def refresh_frame(self, force: bool = True) -> GroundedFrame:
        frame = self.grounder.capture_grounded_frame(force=force)
        if frame.allowed:
            self.latest_frame = frame
            mode_tag = "TEACH" if self.executor.mode == "teach" else "ACT"
            self._set_hud(mode_tag, frame.window_title)
        else:
            self._set_hud("PAUSED", frame.reason)
        return frame

    def dispatch(self, name: str, args: dict[str, Any] | None = None) -> ToolDispatchOutcome:
        args = args or {}

        if self.executor.kill_switch.is_triggered:
            self._set_hud("KILLED", "Double-Esc kill switch active")
            return ToolDispatchOutcome(
                response={"ok": False, "status": "aborted_kill_switch", "message": "Halted by double-Esc kill switch"}
            )

        if name == "observe_screen":
            frame = self.refresh_frame(force=True)
            if not frame.allowed:
                return ToolDispatchOutcome(
                    response={"ok": False, "status": "paused_privacy", "message": frame.reason, "window": frame.window_title}
                )
            return ToolDispatchOutcome(
                response={
                    "ok": True,
                    "status": "observed",
                    "window": frame.window_title,
                    "element_count": len(frame.elements or {}),
                    "redacted_fields": frame.redacted_count,
                    "catalog": frame.prompt_catalog,
                },
                new_frame=frame,
            )

        if name == "open_app":
            app_name = str(args.get("app_name", "")).strip()
            ok, canonical, msg = launch_and_focus_app(app_name, cfg=self.executor.cfg)
            self.executor.audit.log_event(
                "open_app",
                {"requested": app_name, "canonical": canonical, "ok": ok, "message": msg},
            )
            if not ok:
                self._set_hud("PAUSED", msg)
                return ToolDispatchOutcome(response={"ok": False, "status": "blocked_app", "message": msg})

            frame = self.refresh_frame(force=True)
            return ToolDispatchOutcome(
                response={
                    "ok": True,
                    "status": "opened",
                    "app": canonical,
                    "message": msg,
                    "window": frame.window_title,
                    "element_count": len(frame.elements or {}),
                    "catalog": frame.prompt_catalog,
                },
                new_frame=frame if frame.allowed else None,
            )

        if name == "highlight_element":
            eid = int(args.get("element_id", -1))
            label = str(args.get("label", "")).strip() or f"Element [{eid}]"
            duration = float(args.get("duration_sec", 4.5))
            if self.latest_frame is None or not self.latest_frame.elements or eid not in self.latest_frame.elements:
                return ToolDispatchOutcome(
                    response={"ok": False, "status": "invalid_target", "message": f"Element {eid} not found; call observe_screen first."}
                )
            el = self.latest_frame.elements[eid]
            if self.overlay is not None:
                self.overlay.set_status("TEACH", f"Guiding: {el.name or el.short_type}")
                self.overlay.highlight_element(el, label=label, color="#38BDF8", style="circle", duration_sec=duration)
            return ToolDispatchOutcome(
                response={"ok": True, "status": "highlighted", "element_id": eid, "name": el.name, "label": label}
            )

        if name == "click_element":
            eid = int(args.get("element_id", -1))
            act = "double_click_element" if args.get("double_click") else "click_element"
            req = ActionRequest(action=act, element_id=eid, reason=str(args.get("reason", "")))
            res = self.executor.execute(req, self.latest_frame)
            return self._wrap_exec_result(res)

        if name == "type_text":
            req = ActionRequest(action="type_text", text=str(args.get("text", "")), reason=str(args.get("reason", "")))
            res = self.executor.execute(req, self.latest_frame)
            return self._wrap_exec_result(res)

        if name == "press_hotkey":
            raw_keys = args.get("keys", [])
            keys = tuple(str(k) for k in raw_keys) if isinstance(raw_keys, list) else (str(raw_keys),)
            req = ActionRequest(action="hotkey", keys=keys, reason=str(args.get("reason", "")))
            res = self.executor.execute(req, self.latest_frame)
            return self._wrap_exec_result(res)

        if name == "scroll_screen":
            amount = int(args.get("amount", 0))
            req = ActionRequest(action="scroll", scroll_amount=amount, reason=str(args.get("reason", "")))
            res = self.executor.execute(req, self.latest_frame)
            return self._wrap_exec_result(res)

        return ToolDispatchOutcome(
            response={"ok": False, "status": "unknown_tool", "message": f"Unsupported tool '{name}'"}
        )

    def _wrap_exec_result(self, res: ExecutionResult) -> ToolDispatchOutcome:
        if res.status == "teach_highlight" and res.target is not None and self.overlay is not None:
            self.overlay.set_status("TEACH", f"Click '{res.target.name or res.target.short_type}'")
            self.overlay.highlight_element(
                res.target,
                label=f"TEACH: {res.target.name or res.target.short_type}",
                color="#38BDF8",
                style="circle",
                duration_sec=4.5,
            )
        elif res.status == "aborted_kill_switch":
            self._set_hud("KILLED", "Double-Esc kill switch active")
        elif res.status in ("blocked_window", "blocked_risk", "denied_by_user"):
            self._set_hud("PAUSED", res.message)
        elif res.ok and res.target is not None and self.overlay is not None:
            self.overlay.highlight_element(
                res.target,
                label=f"ACT: {res.target.name or res.target.short_type}",
                color="#10B981",
                style="box",
                duration_sec=1.2,
            )

        return ToolDispatchOutcome(
            response={"ok": res.ok, "status": res.status, "message": res.message}
        )


class BrainProvider(ABC):
    """Common async contract shared by Gemini Live (cloud) and Ollama+Whisper (offline)."""

    @abstractmethod
    async def run(self) -> None:
        raise NotImplementedError

    @abstractmethod
    def stop(self) -> None:
        raise NotImplementedError