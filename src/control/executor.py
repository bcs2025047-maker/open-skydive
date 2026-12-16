from dataclasses import dataclass
import time
import pyautogui

from src.config import Settings, settings
from src.control.kill_switch import DoubleEscKillSwitch
from src.control.risk import (
    ActionRequest,
    ApprovalCallback,
    RiskAssessment,
    RiskLevel,
    assess_action_risk,
    cli_approval_prompt,
)
from src.grounding.som import GroundedFrame, SetOfMarkGrounder, UIElement
from src.privacy.audit import AuditLogger
from src.privacy.guard import (
    enable_dpi_awareness,
    get_foreground_window,
    is_window_allowed,
    scrub_text,
)


@dataclass(frozen=True)
class ExecutionResult:
    ok: bool
    status: str  # executed, dry_run, teach_highlight, denied_by_user, blocked_risk, blocked_window, aborted_kill_switch, invalid_target
    message: str
    risk: RiskAssessment | None = None
    target: UIElement | None = None


class SafeOSExecutor:
    def __init__(
        self,
        kill_switch: DoubleEscKillSwitch | None = None,
        audit: AuditLogger | None = None,
        approval_callback: ApprovalCallback | None = cli_approval_prompt,
        cfg: Settings = settings,
        mode: str = "act",  # "act" or "teach"
        dry_run: bool = False,
    ) -> None:
        enable_dpi_awareness()
        pyautogui.FAILSAFE = True
        pyautogui.PAUSE = 0.08

        self.cfg = cfg
        self.kill_switch = kill_switch or DoubleEscKillSwitch()
        self.audit = audit or AuditLogger(cfg.audit_dir, enabled=cfg.audit_enabled)
        self.approval_callback = approval_callback
        self.mode = mode
        self.dry_run = dry_run

    def _verify_live_window(self, expected_hwnd: int | None) -> tuple[bool, str]:
        win = get_foreground_window()
        if not win:
            return False, "No active foreground window"

        allowed, reason = is_window_allowed(
            win.title, self.cfg.allowed_windows, self.cfg.blocked_windows
        )
        if not allowed:
            return False, f"Active window blocked at execution time: {reason}"

        if expected_hwnd and win.hwnd != expected_hwnd:
            return (
                False,
                f"Focus changed before execution (expected hwnd={expected_hwnd}, got '{win.title}')",
            )
        return True, win.title

    def _log(self, event_type: str, req: ActionRequest, extra: dict) -> None:
        safe_text = scrub_text(req.text) if req.text else None
        self.audit.log_event(
            event_type,
            {
                "action": req.action,
                "element_id": req.element_id,
                "keys": list(req.keys),
                "text": safe_text,
                "mode": self.mode,
                "dry_run": self.dry_run,
                **extra,
            },
        )

    def execute(
        self,
        req: ActionRequest,
        frame: GroundedFrame | None = None,
        skip_window_check: bool = False,
    ) -> ExecutionResult:
        # 1. Global kill switch check
        if self.kill_switch.is_triggered:
            self._log("action_aborted", req, {"reason": "kill_switch_active"})
            return ExecutionResult(False, "aborted_kill_switch", "Execution halted: double-Esc kill switch active")

        # 2. Resolve Set-of-Mark target element
        target: UIElement | None = None
        if req.action in ("click_element", "double_click_element"):
            if frame is None or not frame.elements or req.element_id not in frame.elements:
                msg = f"Element ID {req.element_id} not found in current grounded frame"
                self._log("action_invalid", req, {"reason": msg})
                return ExecutionResult(False, "invalid_target", msg)
            target = frame.elements[req.element_id]

        # 3. Re-verify active window (prevents TOCTOU focus-steal clicks)
        if not skip_window_check:
            expected_hwnd = frame.window_hwnd if frame and frame.window_hwnd else None
            win_ok, win_info = self._verify_live_window(expected_hwnd)
            if not win_ok:
                self._log("action_blocked_window", req, {"reason": win_info})
                return ExecutionResult(False, "blocked_window", win_info, target=target)

        # 4. Risk assessment & approval gate
        assessment = assess_action_risk(req, target)
        if assessment.level == RiskLevel.BLOCKED:
            self._log("action_blocked_risk", req, {"risk_reason": assessment.reason})
            return ExecutionResult(False, "blocked_risk", assessment.reason, risk=assessment, target=target)

        if assessment.level == RiskLevel.CONFIRM:
            approved = False
            if self.approval_callback is not None:
                approved = bool(self.approval_callback(req, assessment, target))
            if not approved:
                self._log("action_denied", req, {"risk_reason": assessment.reason})
                return ExecutionResult(
                    False,
                    "denied_by_user",
                    f"Action denied at safety gate: {assessment.reason}",
                    risk=assessment,
                    target=target,
                )

        # 5. Teach Mode: return target without touching mouse or keyboard
        if self.mode == "teach":
            self._log("action_teach_highlight", req, {"target": target.name if target else None})
            return ExecutionResult(
                True,
                "teach_highlight",
                f"Teach Mode highlight ready for {target.name if target else req.action}",
                risk=assessment,
                target=target,
            )

        # 6. Dry-run mode (for tests and safe simulations)
        if self.dry_run:
            self._log("action_dry_run", req, {"target_center": target.center if target else None})
            return ExecutionResult(
                True,
                "dry_run",
                f"Dry-run succeeded for {req.action}",
                risk=assessment,
                target=target,
            )

        # 7. Final kill-switch check immediately before OS input
        if self.kill_switch.is_triggered:
            self._log("action_aborted", req, {"reason": "kill_switch_triggered_before_dispatch"})
            return ExecutionResult(False, "aborted_kill_switch", "Execution halted right before OS input")

        try:
            if req.action == "click_element" and target is not None:
                pyautogui.click(target.center[0], target.center[1])
            elif req.action == "double_click_element" and target is not None:
                pyautogui.doubleClick(target.center[0], target.center[1])
            elif req.action == "type_text":
                pyautogui.write(req.text or "", interval=0.02)
            elif req.action == "hotkey":
                pyautogui.hotkey(*req.keys)
            elif req.action == "scroll":
                pyautogui.scroll(req.scroll_amount)
            elif req.action == "wait":
                time.sleep(0.5)
            else:
                return ExecutionResult(False, "invalid_target", f"Unsupported action '{req.action}'")
        except pyautogui.FailSafeException:
            self.kill_switch.trigger()
            self._log("action_aborted", req, {"reason": "pyautogui_corner_failsafe"})
            return ExecutionResult(False, "aborted_kill_switch", "PyAutoGUI corner failsafe triggered")

        self._log(
            "action_executed",
            req,
            {
                "risk": assessment.level.value,
                "target": target.name if target else None,
                "center": target.center if target else None,
            },
        )
        return ExecutionResult(
            True,
            "executed",
            f"Executed {req.action}" + (f" on [{target.element_id}] {target.name}" if target else ""),
            risk=assessment,
            target=target,
        )


if __name__ == "__main__":
    print("Safe OS Executor Live Smoke Test")
    print("Tip: Double-tap Esc at any moment to trigger the emergency kill switch.")
    print("Focus Calculator within 3 seconds...")
    for sec in range(3, 0, -1):
        print(f"  Starting in {sec}...")
        time.sleep(1)

    with DoubleEscKillSwitch(on_trigger=lambda: print("\n[KILL SWITCH] Double-Esc detected! Halted.")) as ks:
        grounder = SetOfMarkGrounder()
        executor = SafeOSExecutor(kill_switch=ks, audit=grounder.capture.audit)

        frame = grounder.capture_grounded_frame(force=True)
        if not frame.allowed or not frame.elements:
            print(f"PAUSED: {frame.reason}")
        else:
            print(f"Grounded '{frame.window_title}' with {len(frame.elements)} elements.")
            # Pick a safe Calculator digit button if present (e.g., "Seven" or "Five")
            target_id = next(
                (
                    eid
                    for eid, el in frame.elements.items()
                    if el.name.lower() in ("seven", "five", "seven 7", "5", "7")
                ),
                None,
            )
            if target_id is not None:
                res = executor.execute(ActionRequest(action="click_element", element_id=target_id), frame)
                print(f"Live click result: {res.status} -> {res.message}")
            else:
                print("No digit button found; skipping live click.")

            # Demonstrate the safety gate on a simulated destructive click
            fake_delete = UIElement(999, "ButtonControl", "Delete Permanently", (0, 0, 10, 10), (5, 5))
            demo_frame = GroundedFrame(
                allowed=True,
                reason="demo",
                window_title=frame.window_title,
                window_hwnd=frame.window_hwnd,
                elements={999: fake_delete},
            )
            gate_res = executor.execute(
                ActionRequest(
                    action="click_element",
                    element_id=999,
                    reason="Safety gate demonstration",
                ),
                demo_frame,
                skip_window_check=True,
            )
            print(f"Safety gate result: {gate_res.status} -> {gate_res.message}")