from dataclasses import dataclass
import ctypes
import queue
import threading
import time
import tkinter as tk
from typing import Callable

from src.control.risk import ActionRequest, RiskAssessment, RiskLevel
from src.grounding.som import SetOfMarkGrounder, UIElement
from src.privacy.guard import enable_dpi_awareness


# Win32 constants for click-through overlay & capture exclusion
GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
WDA_EXCLUDEFROMCAPTURE = 0x00000011

CHROMA_KEY = "#010203"  # Treated as 100% transparent by Windows

STATUS_COLORS: dict[str, str] = {
    "IDLE": "#64748B",      # slate
    "ACT": "#10B981",       # emerald
    "TEACH": "#38BDF8",     # sky blue
    "PAUSED": "#F59E0B",    # amber
    "CONFIRM": "#F97316",   # orange
    "KILLED": "#EF4444",    # red
}


@dataclass(frozen=True)
class HighlightAnnotation:
    rect: tuple[int, int, int, int]  # Physical screen coords: left, top, right, bottom
    label: str
    color: str = "#38BDF8"
    style: str = "box"               # "box" or "circle"
    expires_at: float = 0.0          # monotonic timestamp; 0 means persistent


def physical_to_canvas_rect(
    phys_rect: tuple[int, int, int, int],
    origin: tuple[int, int] = (0, 0),
) -> tuple[int, int, int, int]:
    """Converts physical screen coordinates (UIA/win32) to overlay canvas coordinates."""
    l, t, r, b = phys_rect
    ox, oy = origin
    x1 = l - ox
    y1 = t - oy
    x2 = max(x1 + 4, r - ox)
    y2 = max(y1 + 4, b - oy)
    return (x1, y1, x2, y2)


def filter_active_annotations(
    annotations: list[HighlightAnnotation],
    now: float | None = None,
) -> list[HighlightAnnotation]:
    ts = time.monotonic() if now is None else now
    return [a for a in annotations if a.expires_at == 0.0 or a.expires_at > ts]


def _get_top_hwnd(widget: tk.Misc) -> int:
    wid = int(widget.winfo_id())
    parent = int(ctypes.windll.user32.GetParent(wid))
    return parent if parent else wid


def _apply_click_through(widget: tk.Misc) -> None:
    try:
        hwnd = _get_top_hwnd(widget)
        user32 = ctypes.windll.user32
        ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        user32.SetWindowLongW(
            hwnd,
            GWL_EXSTYLE,
            ex_style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
        )
    except Exception:
        pass


def exclude_window_from_capture(widget: tk.Misc) -> bool:
    """Hides the overlay from mss screenshots while keeping it visible on your monitor."""
    try:
        hwnd = _get_top_hwnd(widget)
        res = ctypes.windll.user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
        return bool(res)
    except Exception:
        return False


class TransparentHUD:
    """Frameless, always-on-top, click-through overlay using signed built-in Tkinter + Win32."""

    def __init__(self, root: tk.Tk, hidden: bool = False) -> None:
        self.root = root
        self._status_state = "IDLE"
        self._status_detail = "Privacy Shield Active"
        self._annotations: list[HighlightAnnotation] = []

        self.screen_w = self.root.winfo_screenwidth()
        self.screen_h = self.root.winfo_screenheight()

        self.root.withdraw()
        self.root.overrideredirect(True)
        self.root.geometry(f"{self.screen_w}x{self.screen_h}+0+0")
        self.root.configure(bg=CHROMA_KEY)
        self.root.attributes("-topmost", True)
        self.root.attributes("-transparentcolor", CHROMA_KEY)

        self.canvas = tk.Canvas(
            self.root,
            width=self.screen_w,
            height=self.screen_h,
            bg=CHROMA_KEY,
            highlightthickness=0,
            bd=0,
        )
        self.canvas.pack(fill="both", expand=True)

        self.root.update_idletasks()
        _apply_click_through(self.root)
        exclude_window_from_capture(self.root)
        if not hidden:
            ctypes.windll.user32.ShowWindow(_get_top_hwnd(self.root), 4)  # SW_SHOWNOACTIVATE
        self.redraw()

    def set_status(self, state: str, detail: str = "") -> None:
        self._status_state = state.upper()
        self._status_detail = detail
        self.redraw()

    def add_highlight(
        self,
        rect: tuple[int, int, int, int],
        label: str,
        color: str = "#38BDF8",
        style: str = "box",
        duration_sec: float = 4.0,
    ) -> None:
        expires = time.monotonic() + duration_sec if duration_sec > 0 else 0.0
        self._annotations.append(
            HighlightAnnotation(
                rect=rect,
                label=label,
                color=color,
                style=style,
                expires_at=expires,
            )
        )
        self.redraw()

    def clear_highlights(self) -> None:
        self._annotations.clear()
        self.redraw()

    def prune_expired(self) -> None:
        if not self._annotations:
            return
        remaining = filter_active_annotations(self._annotations)
        if len(remaining) != len(self._annotations):
            self._annotations = remaining
            self.redraw()

    def redraw(self) -> None:
        self.canvas.delete("all")
        self._draw_status_badge()
        self._draw_annotations()

    def _draw_status_badge(self) -> None:
        accent = STATUS_COLORS.get(self._status_state, "#64748B")
        text = f"OPEN-SKYDIVE  |  {self._status_state}"
        if self._status_detail:
            text += f"  ·  {self._status_detail[:42]}"

        pill_h = 34
        margin = 18
        pill_w = max(220, len(text) * 8 + 42)
        x2 = self.screen_w - margin
        x1 = max(margin, x2 - pill_w)
        y1 = margin
        y2 = y1 + pill_h

        self.canvas.create_rectangle(
            x1, y1, x2, y2, fill="#0F172A", outline=accent, width=2
        )
        self.canvas.create_oval(
            x1 + 12, y1 + 11, x1 + 22, y1 + 21, fill=accent, outline=""
        )
        self.canvas.create_text(
            x1 + 30,
            (y1 + y2) // 2,
            text=text,
            anchor="w",
            fill="#F8FAFC",
            font=("Segoe UI", 10, "bold"),
        )

    def _draw_annotations(self) -> None:
        for ann in filter_active_annotations(self._annotations):
            x1, y1, x2, y2 = physical_to_canvas_rect(ann.rect)

            if ann.style == "circle":
                pad = 10
                # Soft outer halo + crisp inner ring (transparent interior keeps UI readable)
                self.canvas.create_oval(
                    x1 - pad - 3, y1 - pad - 3, x2 + pad + 3, y2 + pad + 3,
                    outline="#0EA5E9", width=2, fill="",
                )
                self.canvas.create_oval(
                    x1 - pad, y1 - pad, x2 + pad, y2 + pad,
                    outline=ann.color, width=4, fill="",
                )
            else:
                self.canvas.create_rectangle(
                    x1 - 3, y1 - 3, x2 + 3, y2 + 3,
                    outline="#0F172A", width=2, fill="",
                )
                self.canvas.create_rectangle(
                    x1, y1, x2, y2,
                    outline=ann.color, width=3, fill="",
                )

            if ann.label:
                tag_w = max(80, len(ann.label) * 8 + 18)
                tag_h = 24
                tag_x1 = max(8, min(self.screen_w - tag_w - 8, x1))
                tag_y1 = y1 - tag_h - 8 if y1 > tag_h + 14 else y2 + 8

                self.canvas.create_rectangle(
                    tag_x1, tag_y1, tag_x1 + tag_w, tag_y1 + tag_h,
                    fill=ann.color, outline="#0F172A", width=1,
                )
                self.canvas.create_text(
                    tag_x1 + 9,
                    tag_y1 + tag_h // 2,
                    text=ann.label,
                    anchor="w",
                    fill="#0F172A",
                    font=("Segoe UI", 9, "bold"),
                )


class SafetyGatePopup:
    """Interactive always-on-top Approve/Deny card (fail-closed on Esc or timeout)."""

    def __init__(
        self,
        root: tk.Tk,
        on_decision: Callable[[bool], None],
        timeout_sec: int = 30,
    ) -> None:
        self.root = root
        self._on_decision = on_decision
        self._timeout_sec = timeout_sec
        self._remaining = timeout_sec
        self._resolved = True
        self._countdown_job: str | None = None

        self.win = tk.Toplevel(root)
        self.win.withdraw()
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.configure(bg="#F97316")

        card = tk.Frame(self.win, bg="#0F172A", padx=16, pady=14)
        card.pack(padx=2, pady=2, fill="both", expand=True)

        tk.Label(
            card,
            text="SAFETY GATE  ·  APPROVAL REQUIRED",
            bg="#0F172A",
            fg="#FB923C",
            font=("Segoe UI", 10, "bold"),
            anchor="w",
        ).pack(fill="x", pady=(0, 6))

        self._body_lbl = tk.Label(
            card,
            text="",
            bg="#0F172A",
            fg="#E2E8F0",
            font=("Segoe UI", 9),
            justify="left",
            wraplength=390,
            anchor="w",
        )
        self._body_lbl.pack(fill="x", pady=(0, 12))

        btn_row = tk.Frame(card, bg="#0F172A")
        btn_row.pack(fill="x")

        self._deny_btn = tk.Button(
            btn_row,
            text="Deny (Esc)",
            command=lambda: self._finish(False),
            bg="#334155",
            fg="#F8FAFC",
            activebackground="#475569",
            activeforeground="#FFFFFF",
            relief="flat",
            padx=14,
            pady=7,
            font=("Segoe UI", 9, "bold"),
            cursor="hand2",
        )
        self._deny_btn.pack(side="left", expand=True, fill="x", padx=(0, 6))

        self._approve_btn = tk.Button(
            btn_row,
            text="Approve Action",
            command=lambda: self._finish(True),
            bg="#EA580C",
            fg="#FFFFFF",
            activebackground="#F97316",
            activeforeground="#FFFFFF",
            relief="flat",
            padx=14,
            pady=7,
            font=("Segoe UI", 9, "bold"),
            cursor="hand2",
        )
        self._approve_btn.pack(side="left", expand=True, fill="x", padx=(6, 0))

        self.win.bind("<Escape>", lambda _e: self._finish(False))

    @property
    def is_visible(self) -> bool:
        return self.win.state() == "normal"

    def prompt(self, summary: str) -> None:
        self._resolved = False
        self._remaining = self._timeout_sec
        self._body_lbl.config(text=summary)
        self._deny_btn.config(text=f"Deny ({self._remaining}s)")

        self.win.update_idletasks()
        w = max(420, self.win.winfo_reqwidth())
        h = self.win.winfo_reqheight()
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        x = sw - w - 24
        y = sh - h - 72
        self.win.geometry(f"{w}x{h}+{x}+{y}")

        self.win.deiconify()
        self.win.lift()
        self.win.focus_force()
        exclude_window_from_capture(self.win)
        self._schedule_tick()

    def _schedule_tick(self) -> None:
        if self._countdown_job is not None:
            self.win.after_cancel(self._countdown_job)
        self._countdown_job = self.win.after(1000, self._on_tick)

    def _on_tick(self) -> None:
        self._countdown_job = None
        self._remaining -= 1
        if self._remaining <= 0:
            self._finish(False)
        else:
            self._deny_btn.config(text=f"Deny ({self._remaining}s)")
            self._schedule_tick()

    def _finish(self, approved: bool) -> None:
        if self._resolved:
            return
        self._resolved = True
        if self._countdown_job is not None:
            self.win.after_cancel(self._countdown_job)
            self._countdown_job = None
        self.win.withdraw()
        self._on_decision(approved)


class OverlayController:
    """Thread-safe controller bridging worker threads (agent/executor) and the Tkinter main loop."""

    def __init__(self, timeout_sec: int = 30, hidden: bool = False) -> None:
        enable_dpi_awareness()
        self._timeout_sec = timeout_sec
        self._queue: queue.Queue[tuple[str, tuple]] = queue.Queue()
        self._approval_lock = threading.Lock()
        self._approval_event = threading.Event()
        self._approval_result = False
        self._closed = False

        self.root = tk.Tk()
        if hidden:
            self.root.withdraw()

        self.hud = TransparentHUD(self.root, hidden=hidden)
        self.popup = SafetyGatePopup(self.root, on_decision=self._on_decision, timeout_sec=timeout_sec)

        self._poll_job: str | None = None
        self._schedule_poll()

    def _schedule_poll(self) -> None:
        if self._closed:
            return
        self._poll_job = self.root.after(40, self._poll_queue)

    def _poll_queue(self) -> None:
        self._poll_job = None
        self.drain_events()
        self.hud.prune_expired()
        self._schedule_poll()

    def drain_events(self) -> None:
        """Executes all queued UI commands on the Tk main thread."""
        while True:
            try:
                cmd, args = self._queue.get_nowait()
            except queue.Empty:
                break

            if cmd == "status":
                self.hud.set_status(*args)
            elif cmd == "highlight":
                self.hud.add_highlight(*args)
            elif cmd == "clear":
                self.hud.clear_highlights()
            elif cmd == "prompt":
                self.popup.prompt(*args)
            elif cmd == "quit":
                self.destroy()
                return

    def run(self) -> None:
        self.root.mainloop()

    def process_events(self) -> None:
        """Single-step event pump useful for automated tests."""
        self.drain_events()
        if not self._closed:
            self.root.update()

    def quit(self) -> None:
        self._queue.put(("quit", ()))

    def destroy(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._poll_job is not None:
            try:
                self.root.after_cancel(self._poll_job)
            except Exception:
                pass
            self._poll_job = None
        try:
            self.root.quit()
            self.root.destroy()
        except Exception:
            pass

    def set_status(self, state: str, detail: str = "") -> None:
        self._queue.put(("status", (state, detail)))

    def highlight_element(
        self,
        element: UIElement,
        label: str | None = None,
        color: str = "#38BDF8",
        style: str = "box",
        duration_sec: float = 4.0,
    ) -> None:
        tag = label or f"[{element.element_id}] {element.name or element.short_type}"
        self._queue.put(("highlight", (element.rect, tag, color, style, duration_sec)))

    def clear_highlights(self) -> None:
        self._queue.put(("clear", ()))

    def _on_decision(self, approved: bool) -> None:
        self._approval_result = approved
        self._approval_event.set()

    def approval_callback(
        self,
        req: ActionRequest,
        assessment: RiskAssessment,
        target: UIElement | None,
    ) -> bool:
        """Drop-in SafeOSExecutor approval_callback safe to invoke from any worker thread."""
        with self._approval_lock:
            self._approval_event.clear()
            self._approval_result = False

            target_desc = (
                f"[{target.element_id}] {target.short_type}: {target.name}"
                if target
                else "N/A"
            )
            lines = [
                f"Action : {req.action}",
                f"Target : {target_desc}",
                f"Risk   : {assessment.reason}",
            ]
            if req.reason:
                lines.append(f"Intent : {req.reason}")

            self.set_status("CONFIRM", "Waiting for approval")
            if target is not None:
                self.highlight_element(
                    target,
                    label=f"CONFIRM: {target.name or req.action}",
                    color="#F97316",
                    style="box",
                    duration_sec=float(self._timeout_sec),
                )

            self._queue.put(("prompt", ("\n".join(lines),)))
            answered = self._approval_event.wait(timeout=self._timeout_sec + 2)
            self.clear_highlights()
            return bool(answered and self._approval_result)


def _run_smoke_test() -> None:
    print("Tkinter + Win32 Transparent HUD & Safety Gate Smoke Test")
    print("Focus Calculator within 3 seconds...")

    controller = OverlayController(timeout_sec=15)
    controller.set_status("TEACH", "Waiting for allowed window...")

    def worker() -> None:
        time.sleep(3.0)
        grounder = SetOfMarkGrounder()
        frame = grounder.capture_grounded_frame(force=True)

        if not frame.allowed or not frame.elements:
            controller.set_status("PAUSED", frame.reason)
            print(f"PAUSED: {frame.reason}")
        else:
            controller.set_status("TEACH", frame.window_title)
            sample_el = next(
                (
                    el
                    for el in frame.elements.values()
                    if el.name.lower() in ("seven", "five", "equals", "clear", "7", "5")
                ),
                next(iter(frame.elements.values())),
            )
            print(f"Highlighting [{sample_el.element_id}] {sample_el.name} in Teach Mode (cursor untouched)...")
            controller.highlight_element(
                sample_el,
                label=f"TEACH: Click '{sample_el.name}'",
                color="#38BDF8",
                style="circle",
                duration_sec=3.5,
            )
            time.sleep(3.5)

        fake_target = UIElement(99, "ButtonControl", "Send Invoice ($5,000)", (200, 200, 360, 245), (280, 222))
        approved = controller.approval_callback(
            ActionRequest(action="click_element", element_id=99, reason="HUD Safety Gate smoke test"),
            RiskAssessment(level=RiskLevel.CONFIRM, reason="Target matches high-impact keyword 'send'"),
            fake_target,
        )
        print(f"Safety Gate decision from HUD popup: {'APPROVED' if approved else 'DENIED'}")
        controller.set_status("ACT" if approved else "PAUSED", "Smoke test complete")
        time.sleep(1.2)
        controller.quit()

    threading.Thread(target=worker, daemon=True).start()
    controller.run()


if __name__ == "__main__":
    _run_smoke_test()