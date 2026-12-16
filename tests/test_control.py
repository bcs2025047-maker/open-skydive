from src.control.executor import SafeOSExecutor
from src.control.kill_switch import DoubleEscKillSwitch
from src.control.risk import ActionRequest, RiskLevel, assess_action_risk
from src.grounding.som import GroundedFrame, UIElement
from src.privacy.audit import AuditLogger


def _make_frame() -> GroundedFrame:
    return GroundedFrame(
        allowed=True,
        reason="Allowed",
        window_title="Calculator",
        window_hwnd=12345,
        elements={
            1: UIElement(1, "ButtonControl", "Seven", (100, 100, 150, 150), (125, 125)),
            2: UIElement(2, "ButtonControl", "Send Email", (200, 100, 300, 150), (250, 125)),
        },
    )


def test_double_esc_kill_switch_timing():
    fired = []
    ks = DoubleEscKillSwitch(window_seconds=0.5, on_trigger=lambda: fired.append(True))

    assert ks.register_esc_press(now=1.0) is False
    assert ks.is_triggered is False

    # Outside window -> should not fire
    assert ks.register_esc_press(now=2.0) is False
    assert ks.is_triggered is False

    # Inside window -> should fire
    assert ks.register_esc_press(now=2.3) is True
    assert ks.is_triggered is True
    assert len(fired) == 1

    ks.reset()
    assert ks.is_triggered is False


def test_risk_classifier_levels():
    frame = _make_frame()
    assert assess_action_risk(ActionRequest("click_element", element_id=1), frame.elements[1]).level == RiskLevel.SAFE
    assert assess_action_risk(ActionRequest("click_element", element_id=2), frame.elements[2]).level == RiskLevel.CONFIRM
    assert assess_action_risk(ActionRequest("hotkey", keys=("alt", "f4"))).level == RiskLevel.BLOCKED
    assert assess_action_risk(ActionRequest("hotkey", keys=("ctrl", "enter"))).level == RiskLevel.CONFIRM
    assert assess_action_risk(ActionRequest("type_text", text="rm -rf /tmp/test")).level == RiskLevel.BLOCKED
    assert assess_action_risk(ActionRequest("type_text", text="AIzaSyDummySecretKey123456789012345")).level == RiskLevel.BLOCKED
    assert assess_action_risk(ActionRequest("type_text", text="hello world")).level == RiskLevel.SAFE


def test_executor_honors_kill_switch_and_safety_gate(tmp_path):
    frame = _make_frame()
    ks = DoubleEscKillSwitch()
    audit = AuditLogger(tmp_path, enabled=True)

    # Deny callback -> CONFIRM action must fail closed
    exec_deny = SafeOSExecutor(kill_switch=ks, audit=audit, approval_callback=lambda *_: False, dry_run=True)
    res_denied = exec_deny.execute(ActionRequest("click_element", element_id=2), frame, skip_window_check=True)
    assert res_denied.ok is False
    assert res_denied.status == "denied_by_user"

    # Safe action succeeds in dry_run
    res_ok = exec_deny.execute(ActionRequest("click_element", element_id=1), frame, skip_window_check=True)
    assert res_ok.ok is True
    assert res_ok.status == "dry_run"

    # Trigger kill switch -> even safe action is aborted
    ks.trigger()
    res_abort = exec_deny.execute(ActionRequest("click_element", element_id=1), frame, skip_window_check=True)
    assert res_abort.ok is False
    assert res_abort.status == "aborted_kill_switch"


def test_executor_teach_mode_does_not_click(tmp_path):
    frame = _make_frame()
    audit = AuditLogger(tmp_path, enabled=False)
    executor = SafeOSExecutor(audit=audit, mode="teach", dry_run=False)
    res = executor.execute(ActionRequest("click_element", element_id=1), frame, skip_window_check=True)
    assert res.ok is True
    assert res.status == "teach_highlight"
    assert res.target is not None
    assert res.target.center == (125, 125)