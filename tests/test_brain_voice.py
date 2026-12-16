from pynput import keyboard

from src.brain.base import DesktopToolDispatcher, TOOL_SCHEMAS
from src.control.apps import resolve_allowed_app
from src.control.executor import SafeOSExecutor
from src.control.kill_switch import DoubleEscKillSwitch
from src.control.risk import ActionRequest, RiskLevel, assess_action_risk
from src.grounding.som import GroundedFrame, UIElement
from src.privacy.audit import AuditLogger
from src.privacy.guard import is_window_allowed
from src.voice.audio import PCMPlayer, PushToTalkGate


class _StubGrounder:
    def __init__(self, frame: GroundedFrame) -> None:
        self._frame = frame

    def capture_grounded_frame(self, force: bool = True) -> GroundedFrame:
        return self._frame


class _StubOverlay:
    def __init__(self) -> None:
        self.statuses: list[tuple[str, str]] = []
        self.highlights: list[tuple[int, str]] = []

    def set_status(self, state: str, detail: str = "") -> None:
        self.statuses.append((state, detail))

    def highlight_element(self, element: UIElement, label: str = "", **_: object) -> None:
        self.highlights.append((element.element_id, label))


def _sample_frame() -> GroundedFrame:
    return GroundedFrame(
        allowed=True,
        reason="Allowed",
        window_title="Calculator",
        window_hwnd=42,
        elements={
            1: UIElement(1, "ButtonControl", "Seven", (10, 10, 60, 60), (35, 35)),
            2: UIElement(2, "ButtonControl", "Delete All", (70, 10, 150, 60), (110, 35)),
        },
        prompt_catalog="[1] Button: Seven\n[2] Button: Delete All",
    )


def test_tool_schemas_define_core_actions():
    names = {t["name"] for t in TOOL_SCHEMAS}
    assert {
        "observe_screen",
        "open_app",
        "click_element",
        "highlight_element",
        "type_text",
        "press_hotkey",
        "scroll_screen",
    } <= names


def test_dispatcher_observe_and_teach_highlight(tmp_path):
    frame = _sample_frame()
    overlay = _StubOverlay()
    ks = DoubleEscKillSwitch()
    executor = SafeOSExecutor(kill_switch=ks, audit=AuditLogger(tmp_path, enabled=False), mode="teach", dry_run=True)
    dispatcher = DesktopToolDispatcher(grounder=_StubGrounder(frame), executor=executor, overlay=overlay)  # type: ignore[arg-type]

    obs = dispatcher.dispatch("observe_screen")
    assert obs.response["ok"] is True
    assert "[1] Button: Seven" in obs.response["catalog"]

    hl = dispatcher.dispatch("highlight_element", {"element_id": 1, "label": "Press 7"})
    assert hl.response["ok"] is True
    assert overlay.highlights == [(1, "Press 7")]


def test_dispatcher_respects_kill_switch_and_safety_gate(tmp_path, monkeypatch):
    frame = _sample_frame()
    ks = DoubleEscKillSwitch()
    executor = SafeOSExecutor(
        kill_switch=ks,
        audit=AuditLogger(tmp_path, enabled=False),
        approval_callback=lambda *_: False,
        dry_run=True,
    )
    monkeypatch.setattr(executor, "_verify_live_window", lambda _hwnd: (True, "Calculator"))
    dispatcher = DesktopToolDispatcher(grounder=_StubGrounder(frame), executor=executor)  # type: ignore[arg-type]
    dispatcher.latest_frame = frame

    denied = dispatcher.dispatch("click_element", {"element_id": 2})
    assert denied.response["ok"] is False
    assert denied.response["status"] == "denied_by_user"

    ks.trigger()
    aborted = dispatcher.dispatch("observe_screen")
    assert aborted.response["ok"] is False
    assert aborted.response["status"] == "aborted_kill_switch"


def test_pcm_player_flush_and_ptt_gate():
    player = PCMPlayer(prefer_winmm=True)
    player.enqueue(b"\x00\x01" * 100)
    player.enqueue(b"\x00\x02" * 100)
    assert player.flush() == 2
    assert player.flush() == 0

    events: list[str] = []
    ptt = PushToTalkGate(
        keys=(keyboard.Key.f8,),
        on_start=lambda: events.append("start"),
        on_end=lambda: events.append("end"),
    )
    ptt._handle_press(keyboard.Key.f8)
    ptt._handle_press(keyboard.Key.f8)
    ptt._handle_release(keyboard.Key.f8)
    assert events == ["start", "end"]


def test_resolve_allowed_app_enforces_registry_and_privacy():
    ok, canonical, exe, _ = resolve_allowed_app("calc")
    assert ok is True
    assert canonical == "calculator"
    assert exe == "calc.exe"

    ok_bad, _, _, _ = resolve_allowed_app("powershell")
    assert ok_bad is False

    assert assess_action_risk(ActionRequest("open_app", text="calculator")).level == RiskLevel.SAFE
    assert assess_action_risk(ActionRequest("open_app", text="powershell")).level == RiskLevel.BLOCKED


def test_ptt_gate_accepts_right_ctrl_and_f8():
    events: list[str] = []
    ptt = PushToTalkGate(
        on_start=lambda: events.append("start"),
        on_end=lambda: events.append("end"),
    )
    ptt._handle_press(keyboard.Key.ctrl_r)
    ptt._handle_release(keyboard.Key.ctrl_r)
    ptt._handle_press(keyboard.Key.f8)
    ptt._handle_release(keyboard.Key.f8)
    assert events == ["start", "end", "start", "end"]


def test_telegram_and_whatsapp_web_allowed_with_send_gate():
    ok_tg, canon_tg, _, _ = resolve_allowed_app("telegram")
    assert ok_tg is True
    assert canon_tg == "telegram"

    ok_wa, canon_wa, target_wa, _ = resolve_allowed_app("whatsapp web")
    assert ok_wa is True
    assert canon_wa == "whatsapp"
    assert target_wa == "https://web.whatsapp.com"

    assert (
        assess_action_risk(
            ActionRequest("hotkey", keys=("enter",)),
            window_title="WhatsApp - Google Chrome",
        ).level
        == RiskLevel.CONFIRM
    )
    assert (
        assess_action_risk(
            ActionRequest("hotkey", keys=("enter",)),
            window_title="Telegram",
        ).level
        == RiskLevel.CONFIRM
    )


def test_spotify_allowed_and_playing_title_supported():
    ok_sp, canon_sp, _, _ = resolve_allowed_app("spotify")
    assert ok_sp is True
    assert canon_sp == "spotify"

    allowed, _ = is_window_allowed(
        "Arijit Singh - Tum Hi Ho",
        ("spotify",),
        ("password",),
        process_name="Spotify.exe",
    )
    assert allowed is True