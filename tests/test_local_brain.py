import httpx
import numpy as np

from src.brain.base import DesktopToolDispatcher
from src.brain.local_ollama import LocalOllamaBrain, pcm16_to_float32, to_ollama_tools
from src.control.executor import SafeOSExecutor
from src.control.kill_switch import DoubleEscKillSwitch
from src.grounding.som import GroundedFrame, UIElement
from src.privacy.audit import AuditLogger


class _StubGrounder:
    def __init__(self, frame: GroundedFrame) -> None:
        self._frame = frame

    def capture_grounded_frame(self, force: bool = True) -> GroundedFrame:
        return self._frame


def test_to_ollama_tools_normalizes_json_schema_types():
    tools = to_ollama_tools()
    assert len(tools) >= 6
    first = tools[0]
    assert first["type"] == "function"
    assert first["function"]["parameters"]["type"] == "object"


def test_pcm16_to_float32_normalizes_samples():
    raw = np.array([-32768, 0, 16384], dtype=np.int16).tobytes()
    arr = pcm16_to_float32(raw)
    assert arr.dtype == np.float32
    assert np.isclose(arr[0], -1.0)
    assert np.isclose(arr[1], 0.0)
    assert np.isclose(arr[2], 0.5)


def test_local_ollama_brain_executes_tool_loop(tmp_path, monkeypatch):
    frame = GroundedFrame(
        allowed=True,
        reason="Allowed",
        window_title="Calculator",
        window_hwnd=77,
        elements={1: UIElement(1, "ButtonControl", "Seven", (10, 10, 50, 50), (30, 30))},
        prompt_catalog="[1] Button: Seven",
    )
    ks = DoubleEscKillSwitch()
    executor = SafeOSExecutor(kill_switch=ks, audit=AuditLogger(tmp_path, enabled=False), dry_run=True)
    monkeypatch.setattr(executor, "_verify_live_window", lambda _hwnd: (True, "Calculator"))
    dispatcher = DesktopToolDispatcher(grounder=_StubGrounder(frame), executor=executor)  # type: ignore[arg-type]

    brain = LocalOllamaBrain(dispatcher=dispatcher, voice_enabled=False, tts_enabled=False)

    turns = [
        {
            "message": {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"function": {"name": "click_element", "arguments": {"element_id": 1}}}
                ],
            }
        },
        {
            "message": {
                "role": "assistant",
                "content": "Clicked Seven on Calculator.",
            }
        },
    ]

    async def _fake_chat(_client):
        return turns.pop(0)

    monkeypatch.setattr(brain, "_chat_once", _fake_chat)

    import asyncio

    async def _run():
        async with httpx.AsyncClient() as client:
            return await brain.process_user_prompt(client, "open calculator and press 7")

    reply = asyncio.run(_run())
    assert reply == "Clicked Seven on Calculator."