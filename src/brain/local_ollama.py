import asyncio
import base64
import json
import threading
from typing import Any
import httpx
import numpy as np

from src.brain.base import BrainProvider, DesktopToolDispatcher, SYSTEM_INSTRUCTION, TOOL_SCHEMAS
from src.config import Settings, settings
from src.voice.audio import PCMMicRecorder, PushToTalkGate


def _lowercase_schema_types(node: Any) -> Any:
    """Converts Gemini uppercase schema types (OBJECT/STRING) to standard JSON Schema lowercase."""
    if isinstance(node, dict):
        out: dict[str, Any] = {}
        for k, v in node.items():
            if k == "type" and isinstance(v, str):
                out[k] = v.lower()
            else:
                out[k] = _lowercase_schema_types(v)
        return out
    if isinstance(node, list):
        return [_lowercase_schema_types(item) for item in node]
    return node


def to_ollama_tools(schemas: list[dict[str, Any]] = TOOL_SCHEMAS) -> list[dict[str, Any]]:
    """Formats TOOL_SCHEMAS for Ollama's /api/chat tool-calling specification."""
    tools: list[dict[str, Any]] = []
    for item in schemas:
        tools.append(
            {
                "type": "function",
                "function": {
                    "name": item["name"],
                    "description": item.get("description", ""),
                    "parameters": _lowercase_schema_types(item.get("parameters", {"type": "object", "properties": {}})),
                },
            }
        )
    return tools


def pcm16_to_float32(pcm_bytes: bytes) -> np.ndarray:
    """Converts 16-bit mono PCM bytes to normalized [-1.0, 1.0] float32 audio for Faster-Whisper."""
    if len(pcm_bytes) < 2:
        return np.zeros(0, dtype=np.float32)
    usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
    samples = np.frombuffer(pcm_bytes[:usable], dtype=np.int16).astype(np.float32)
    return samples / 32768.0


def speak_local_sapi(text: str) -> None:
    """Speaks text offline using Windows built-in SAPI.SpVoice COM interface."""
    clean = text.strip()
    if not clean:
        return
    try:
        import win32com.client  # type: ignore

        speaker = win32com.client.Dispatch("SAPI.SpVoice")
        speaker.Speak(clean)
    except Exception:
        pass


class LocalOllamaBrain(BrainProvider):
    """100% offline desktop agent powered by local Ollama + optional Faster-Whisper + Windows SAPI."""

    def __init__(
        self,
        dispatcher: DesktopToolDispatcher,
        cfg: Settings = settings,
        model: str | None = None,
        voice_enabled: bool = True,
        tts_enabled: bool | None = None,
        max_tool_steps: int = 8,
    ) -> None:
        self.cfg = cfg
        self.dispatcher = dispatcher
        self.base_url = cfg.ollama_base_url.rstrip("/")
        self.model = model or cfg.ollama_model
        self.voice_enabled = voice_enabled
        self.tts_enabled = cfg.local_tts_enabled if tts_enabled is None else tts_enabled
        self.max_tool_steps = max_tool_steps

        self._stop_evt = asyncio.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._input_queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()
        self._audio_chunks: list[bytes] = []
        self._audio_lock = threading.Lock()
        self._recorder: PCMMicRecorder | None = None
        self._ptt: PushToTalkGate | None = None
        self._whisper_model: Any = None
        self._supports_vision: bool = True
        self._tools = to_ollama_tools(TOOL_SCHEMAS)

        mode_note = (
            "Current mode is TEACH: use highlight_element to guide the user visually without clicking."
            if self.dispatcher.executor.mode == "teach"
            else "Current mode is ACT: execute safe actions via element_id; risky actions trigger the Safety Gate."
        )
        self._history: list[dict[str, Any]] = [
            {"role": "system", "content": f"{SYSTEM_INSTRUCTION}\n\n{mode_note}"}
        ]

    def stop(self) -> None:
        if self._loop is not None and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._stop_evt.set)
        else:
            self._stop_evt.set()

    def _load_whisper_if_available(self) -> bool:
        if self._whisper_model is not None:
            return True
        try:
            from faster_whisper import WhisperModel  # type: ignore

            print(f"[LOCAL VOICE] Loading Faster-Whisper ({self.cfg.whisper_model_size})...")
            self._whisper_model = WhisperModel(
                self.cfg.whisper_model_size,
                device="cpu",
                compute_type="int8",
            )
            return True
        except ImportError:
            print("[LOCAL VOICE] faster-whisper not installed; mic transcription disabled (typed commands work).")
            return False
        except Exception as exc:
            print(f"[LOCAL VOICE] Faster-Whisper unavailable ({exc}); using typed commands.")
            return False

    def _transcribe_pcm(self, pcm_bytes: bytes) -> str:
        audio = pcm16_to_float32(pcm_bytes)
        if audio.size < 1600:  # < 0.1s of audio
            return ""
        if not self._load_whisper_if_available():
            return ""
        segments, _ = self._whisper_model.transcribe(audio, language="en", vad_filter=True)
        return " ".join(seg.text.strip() for seg in segments if seg.text.strip()).strip()

    def _start_io(self) -> None:
        if self._loop is None:
            return
        loop = self._loop

        def _stdin_reader() -> None:
            while not self._stop_evt.is_set():
                try:
                    line = input("\nYou (local) > ")
                except EOFError:
                    break
                if self._stop_evt.is_set():
                    break
                loop.call_soon_threadsafe(self._input_queue.put_nowait, ("text", line))
                if line.strip().lower() in ("quit", "exit"):
                    break

        threading.Thread(target=_stdin_reader, daemon=True).start()

        if self.voice_enabled and self._load_whisper_if_available():
            def _on_chunk(chunk: bytes) -> None:
                with self._audio_lock:
                    self._audio_chunks.append(chunk)

            def _on_ptt_start() -> None:
                with self._audio_lock:
                    self._audio_chunks.clear()
                if self._recorder is not None:
                    self._recorder.set_listening(True)
                print("\n[MIC] Listening offline... (release Right-Ctrl or F8)")
                if self.dispatcher.overlay:
                    self.dispatcher.overlay.set_status("ACT", "Offline Listening...")

            def _on_ptt_end() -> None:
                if self._recorder is not None:
                    self._recorder.set_listening(False)
                with self._audio_lock:
                    blob = b"".join(self._audio_chunks)
                    self._audio_chunks.clear()
                print("[MIC] Transcribing locally with Faster-Whisper...")
                loop.call_soon_threadsafe(self._input_queue.put_nowait, ("audio", blob))

            self._recorder = PCMMicRecorder(sample_rate=16000, chunk_ms=100, on_chunk=_on_chunk)
            self._recorder.start()
            self._ptt = PushToTalkGate(on_start=_on_ptt_start, on_end=_on_ptt_end)
            self._ptt.start()
            print(f"[LOCAL VOICE] Ready (mic={self._recorder.backend}) — HOLD Right-Ctrl/F8 or type 'v'.")

    def _stop_io(self) -> None:
        if self._ptt is not None:
            self._ptt.stop()
        if self._recorder is not None:
            self._recorder.stop()

    async def _check_ollama_server(self, client: httpx.AsyncClient) -> bool:
        try:
            resp = await client.get(f"{self.base_url}/api/tags", timeout=5.0)
            resp.raise_for_status()
            models = [m.get("name", "") for m in resp.json().get("models", [])]
            if models and not any(self.model.split(":")[0] in m for m in models):
                print(
                    f"[OLLAMA] Warning: '{self.model}' not found in local tags ({', '.join(models)}). "
                    f"Run: ollama pull {self.model}"
                )
            return True
        except Exception as exc:
            print(
                f"[OLLAMA] Cannot reach Ollama at {self.base_url} ({exc}).\n"
                f"Start Ollama Desktop or run 'ollama serve' and 'ollama pull {self.model}' first."
            )
            return False

    async def _chat_once(self, client: httpx.AsyncClient) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": self._history,
            "tools": self._tools,
            "stream": False,
        }
        resp = await client.post(f"{self.base_url}/api/chat", json=payload, timeout=90.0)
        # If local model is text-only and rejects image payloads, strip images and retry automatically
        if resp.status_code == 400 and self._supports_vision:
            self._supports_vision = False
            for msg in self._history:
                msg.pop("images", None)
            resp = await client.post(f"{self.base_url}/api/chat", json=payload, timeout=90.0)
        resp.raise_for_status()
        return resp.json()

    async def process_user_prompt(self, client: httpx.AsyncClient, user_text: str) -> str:
        """Runs a full grounded tool-calling turn against local Ollama and returns the assistant reply."""
        needs_app_launch = any(w in user_text.lower() for w in ("open ", "launch ", "start "))
        if not needs_app_launch:
            await asyncio.sleep(1.5)

        frame = await asyncio.to_thread(self.dispatcher.refresh_frame, True)
        user_msg: dict[str, Any] = {"role": "user", "content": user_text}
        if frame.allowed:
            user_msg["content"] = f"{user_text}\n\n[Active Window: {frame.window_title}]\n{frame.prompt_catalog}"
            if self._supports_vision and frame.annotated_jpeg:
                user_msg["images"] = [base64.b64encode(frame.annotated_jpeg).decode("ascii")]

        self._history.append(user_msg)
        # Keep conversation window compact for fast local inference
        if len(self._history) > 15:
            self._history = [self._history[0]] + self._history[-14:]

        final_reply = ""
        for _step in range(self.max_tool_steps):
            if self._stop_evt.is_set() or self.dispatcher.executor.kill_switch.is_triggered:
                break

            data = await self._chat_once(client)
            message = data.get("message", {})
            self._history.append(message)

            tool_calls = message.get("tool_calls") or []
            if not tool_calls:
                final_reply = (message.get("content") or "").strip()
                break

            for tc in tool_calls:
                fn = tc.get("function", {})
                fn_name = fn.get("name", "")
                raw_args = fn.get("arguments", {})
                if isinstance(raw_args, str):
                    try:
                        raw_args = json.loads(raw_args)
                    except json.JSONDecodeError:
                        raw_args = {}

                print(f"[LOCAL TOOL] {fn_name}({raw_args})")
                outcome = await asyncio.to_thread(self.dispatcher.dispatch, fn_name, raw_args)
                print(f"[LOCAL RESULT] {outcome.response}")

                tool_msg: dict[str, Any] = {
                    "role": "tool",
                    "content": json.dumps(outcome.response),
                }
                if self._supports_vision and outcome.new_frame and outcome.new_frame.annotated_jpeg:
                    tool_msg["images"] = [base64.b64encode(outcome.new_frame.annotated_jpeg).decode("ascii")]
                self._history.append(tool_msg)

        if final_reply:
            print(f"[SKYDIVE (local)] {final_reply}")
            if self.tts_enabled:
                await asyncio.to_thread(speak_local_sapi, final_reply)

        return final_reply

    async def run(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._start_io()

        try:
            async with httpx.AsyncClient() as client:
                if not await self._check_ollama_server(client):
                    return

                print(f"[LOCAL] Air-gapped mode ready ({self.model} @ {self.base_url}).")
                print("[TEXT] Type a command anytime (or 'v' for 4.5s offline voice, 'mode teach'/'mode act', 'quit'):")

                while not self._stop_evt.is_set():
                    if self.dispatcher.executor.kill_switch.is_triggered:
                        break
                    try:
                        kind, payload = await asyncio.wait_for(self._input_queue.get(), timeout=0.25)
                    except asyncio.TimeoutError:
                        continue

                    if kind == "audio":
                        transcript = await asyncio.to_thread(self._transcribe_pcm, payload)
                        if not transcript:
                            print("[LOCAL VOICE] No speech detected.")
                            continue
                        print(f"[YOU (offline voice)] {transcript}")
                        await self.process_user_prompt(client, transcript)
                        continue

                    cmd = str(payload).strip()
                    if not cmd:
                        continue
                    if cmd.lower() in ("quit", "exit"):
                        self._stop_evt.set()
                        break
                    if cmd.lower() in ("mode teach", "mode act"):
                        new_mode = cmd.lower().split()[1]
                        self.dispatcher.executor.mode = new_mode
                        print(f"[MODE] Switched to {new_mode.upper()} mode.")
                        if self.dispatcher.overlay:
                            self.dispatcher.overlay.set_status(new_mode.upper(), "Local Mode Updated")
                        continue
                    if cmd.lower() in ("v", "voice"):
                        if self._recorder is None:
                            print("[LOCAL VOICE] Install faster-whisper to enable offline mic transcription.")
                            continue
                        with self._audio_lock:
                            self._audio_chunks.clear()
                        print("[MIC] Recording 4.5s offline voice command... Speak now!")
                        self._recorder.set_listening(True)
                        await asyncio.sleep(4.5)
                        self._recorder.set_listening(False)
                        with self._audio_lock:
                            blob = b"".join(self._audio_chunks)
                            self._audio_chunks.clear()
                        transcript = await asyncio.to_thread(self._transcribe_pcm, blob)
                        if transcript:
                            print(f"[YOU (offline voice)] {transcript}")
                            await self.process_user_prompt(client, transcript)
                        else:
                            print("[LOCAL VOICE] No speech detected.")
                        continue

                    await self.process_user_prompt(client, cmd)
        finally:
            self._stop_io()
            print("[LOCAL] Offline session closed.")