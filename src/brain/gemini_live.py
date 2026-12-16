import asyncio
import threading
from google import genai
from google.genai import types

from src.brain.base import BrainProvider, DesktopToolDispatcher, SYSTEM_INSTRUCTION, TOOL_SCHEMAS
from src.config import Settings, settings
from src.voice.audio import PCMMicRecorder, PCMPlayer, PushToTalkGate


class GeminiLiveBrain(BrainProvider):
    """Real-time voice + vision desktop agent powered by Gemini Live API (v1beta)."""

    def __init__(
        self,
        dispatcher: DesktopToolDispatcher,
        cfg: Settings = settings,
        voice_enabled: bool = True,
        text_enabled: bool = True,
        frame_interval_sec: float = 2.0,
    ) -> None:
        if not cfg.gemini_api_key or cfg.gemini_api_key.startswith("your_"):
            raise ValueError(
                "GEMINI_API_KEY is missing in .env. Get a free key from Google AI Studio and paste it into .env."
            )
        self.cfg = cfg
        self.dispatcher = dispatcher
        self.voice_enabled = voice_enabled
        self.text_enabled = text_enabled
        self.frame_interval_sec = frame_interval_sec

        self.client = genai.Client(
            api_key=cfg.gemini_api_key,
            http_options={"api_version": "v1beta"},
        )
        self._stop_evt = asyncio.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._audio_in_queue: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._text_queue: asyncio.Queue[str] = asyncio.Queue()
        self._player = PCMPlayer(sample_rate=24000) if voice_enabled else None
        self._recorder: PCMMicRecorder | None = None
        self._ptt: PushToTalkGate | None = None

    def stop(self) -> None:
        if self._loop is not None and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._stop_evt.set)
        else:
            self._stop_evt.set()

    def _build_config(self) -> types.LiveConnectConfig:
        mode_note = (
            "Current mode is TEACH: prefer highlight_element to guide the user visually without moving the cursor."
            if self.dispatcher.executor.mode == "teach"
            else "Current mode is ACT: execute safe steps directly via element_id; risky actions trigger the Safety Gate."
        )
        return types.LiveConnectConfig(
            response_modalities=["AUDIO"],
            system_instruction=f"{SYSTEM_INSTRUCTION}\n\n{mode_note}",
            tools=[types.Tool(function_declarations=TOOL_SCHEMAS)],
            input_audio_transcription=types.AudioTranscriptionConfig() if self.voice_enabled else None,
            output_audio_transcription=types.AudioTranscriptionConfig(),
            thinking_config=types.ThinkingConfig(thinking_level="MINIMAL"),
        )

    def _finalize_mic_turn(self) -> None:
        if self._recorder is None:
            return
        self._recorder.set_listening(False)
        print("[MIC] Sent voice command.")
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._audio_in_queue.put_nowait, None)

    def _start_audio_io(self) -> None:
        if not self.voice_enabled or self._loop is None:
            return

        loop = self._loop

        def _on_chunk(chunk: bytes) -> None:
            if not self._stop_evt.is_set():
                loop.call_soon_threadsafe(self._audio_in_queue.put_nowait, chunk)

        self._recorder = PCMMicRecorder(sample_rate=16000, chunk_ms=100, on_chunk=_on_chunk)
        self._recorder.start()
        if self._player is not None:
            self._player.start()

        def _on_ptt_start() -> None:
            if self._player is not None:
                self._player.flush()
            if self._recorder is not None:
                self._recorder.set_listening(True)
            print("\n[MIC] Listening... (release Right-Ctrl or F8 to send)")
            if self.dispatcher.overlay:
                self.dispatcher.overlay.set_status("ACT", "Listening (PTT held)...")

        self._ptt = PushToTalkGate(on_start=_on_ptt_start, on_end=self._finalize_mic_turn)
        self._ptt.start()
        print(
            f"[VOICE] Ready (mic={self._recorder.backend}, speaker={self._player.backend if self._player else 'off'}) — HOLD Right-Ctrl (or F8) to talk, or type 'v' + Enter."
        )

    def _stop_audio_io(self) -> None:
        if self._ptt is not None:
            self._ptt.stop()
        if self._recorder is not None:
            self._recorder.stop()
        if self._player is not None:
            self._player.stop()

    def _start_stdin_reader(self) -> None:
        if not self.text_enabled or self._loop is None:
            return
        loop = self._loop

        def _reader() -> None:
            while not self._stop_evt.is_set():
                try:
                    line = input("\nYou > ")
                except EOFError:
                    break
                if self._stop_evt.is_set():
                    break
                loop.call_soon_threadsafe(self._text_queue.put_nowait, line)
                if line.strip().lower() in ("quit", "exit"):
                    break

        threading.Thread(target=_reader, daemon=True).start()

    async def _send_grounded_frame(self, session, force: bool = False) -> None:
        cap_res = await asyncio.to_thread(self.dispatcher.grounder.capture.capture_if_allowed, force)
        if not cap_res.allowed:
            if self.dispatcher.overlay:
                self.dispatcher.overlay.set_status("PAUSED", cap_res.reason)
            return
        if not cap_res.changed and not force:
            return

        frame = await asyncio.to_thread(self.dispatcher.refresh_frame, True)
        if frame.allowed and frame.annotated_jpeg:
            await session.send_realtime_input(
                video=types.Blob(data=frame.annotated_jpeg, mime_type="image/jpeg")
            )

    async def _screen_loop(self, session) -> None:
        first = True
        while not self._stop_evt.is_set():
            if self.dispatcher.executor.kill_switch.is_triggered:
                self._stop_evt.set()
                break
            try:
                await self._send_grounded_frame(session, force=first)
                first = False
            except RuntimeError as exc:
                if "shutdown" in str(exc).lower():
                    self._stop_evt.set()
                    break
                print(f"[SCREEN] Capture/send warning: {exc}")
            except Exception as exc:
                msg = str(exc)
                if any(code in msg.lower() for code in ("1011", "1008", "1006", "closed", "inactivity")):
                    raise
                print(f"[SCREEN] Capture/send warning: {msg}")

            await asyncio.sleep(self.frame_interval_sec)

    async def _audio_send_loop(self, session) -> None:
        while not self._stop_evt.is_set():
            try:
                item = await asyncio.wait_for(self._audio_in_queue.get(), timeout=0.2)
            except asyncio.TimeoutError:
                continue

            if item is None:
                await session.send_realtime_input(audio_stream_end=True)
            else:
                await session.send_realtime_input(
                    audio=types.Blob(data=item, mime_type="audio/pcm;rate=16000")
                )

    async def _text_input_loop(self, session) -> None:
        while not self._stop_evt.is_set():
            try:
                line = await asyncio.wait_for(self._text_queue.get(), timeout=0.2)
            except asyncio.TimeoutError:
                continue

            cmd = line.strip()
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
                    self.dispatcher.overlay.set_status(new_mode.upper(), "Mode updated")
                continue
            if cmd.lower() in ("v", "voice"):
                if self._recorder is None:
                    print("[VOICE] Voice is disabled (--text-only was passed).")
                    continue
                if self._player is not None:
                    self._player.flush()
                print("[MIC] Recording 4.5s voice command... Speak now!")
                self._recorder.set_listening(True)
                await asyncio.sleep(4.5)
                self._finalize_mic_turn()
                continue

            needs_app_launch = any(w in cmd.lower() for w in ("open ", "launch ", "start "))
            if not needs_app_launch:
                print("[TEXT] Focus your target app within 2.0s (or say 'open calculator' to auto-launch)...")
                await asyncio.sleep(2.0)

            await self._send_grounded_frame(session, force=True)
            frame = self.dispatcher.latest_frame
            if frame and frame.allowed:
                print(f"[TEXT] Grounded '{frame.window_title}' ({len(frame.elements or {})} elements).")
                catalog = frame.prompt_catalog
            else:
                catalog = ""

            prompt = f"{cmd}\n\n[Current Window Elements]\n{catalog}" if catalog else cmd
            await session.send_realtime_input(text=prompt)

    async def _receive_loop(self, session) -> None:
        # Keep receiving across multiple turns so tool calls (e.g., open_app -> click_element) chain seamlessly
        while not self._stop_evt.is_set():
            async for response in session.receive():
                if self._stop_evt.is_set():
                    break

                server_content = getattr(response, "server_content", None)
                if server_content is not None:
                    if getattr(server_content, "interrupted", False) and self._player is not None:
                        self._player.flush()

                    in_tr = getattr(server_content, "input_transcription", None)
                    if in_tr and getattr(in_tr, "text", None):
                        print(f"[YOU (voice)] {in_tr.text}")

                    out_tr = getattr(server_content, "output_transcription", None)
                    if out_tr and getattr(out_tr, "text", None):
                        print(f"[SKYDIVE] {out_tr.text}")

                    model_turn = getattr(server_content, "model_turn", None)
                    if model_turn and getattr(model_turn, "parts", None):
                        for part in model_turn.parts:
                            if getattr(part, "text", None):
                                print(f"[SKYDIVE] {part.text}")
                            inline = getattr(part, "inline_data", None)
                            if inline and getattr(inline, "data", None) and self._player is not None:
                                self._player.enqueue(inline.data)

                tool_call = getattr(response, "tool_call", None)
                if tool_call and getattr(tool_call, "function_calls", None):
                    responses = []
                    for fc in tool_call.function_calls:
                        fc_args = dict(fc.args) if fc.args else {}
                        print(f"[TOOL] {fc.name}({fc_args})")
                        outcome = await asyncio.to_thread(self.dispatcher.dispatch, fc.name, fc_args)
                        print(f"[TOOL RESULT] {outcome.response}")

                        if outcome.new_frame and outcome.new_frame.annotated_jpeg:
                            await session.send_realtime_input(
                                video=types.Blob(data=outcome.new_frame.annotated_jpeg, mime_type="image/jpeg")
                            )

                        responses.append(
                            types.FunctionResponse(
                                name=fc.name,
                                id=fc.id,
                                response=outcome.response,
                            )
                        )
                    await session.send_tool_response(function_responses=responses)

    async def run(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._start_audio_io()
        self._start_stdin_reader()
        config = self._build_config()

        if self.text_enabled:
            print("[TEXT] Type a command anytime (or 'v' for 4.5s voice, 'mode teach'/'mode act', 'quit'):")

        max_reconnects = 3
        attempt = 0
        try:
            while not self._stop_evt.is_set() and attempt <= max_reconnects:
                if self.dispatcher.executor.kill_switch.is_triggered:
                    break
                attempt += 1
                suffix = f" (reconnect {attempt - 1}/{max_reconnects})" if attempt > 1 else ""
                print(f"[LIVE] Connecting to Gemini Live API ({self.cfg.gemini_live_model}){suffix}...")
                try:
                    async with self.client.aio.live.connect(
                        model=self.cfg.gemini_live_model, config=config
                    ) as session:
                        attempt = 0
                        print("[LIVE] Connected! Hold Right-Ctrl (or type 'v') and ask to open an app.")
                        tasks = [
                            asyncio.create_task(self._receive_loop(session)),
                            asyncio.create_task(self._screen_loop(session)),
                        ]
                        if self.voice_enabled:
                            tasks.append(asyncio.create_task(self._audio_send_loop(session)))
                        if self.text_enabled:
                            tasks.append(asyncio.create_task(self._text_input_loop(session)))

                        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                        for t in pending:
                            t.cancel()
                        await asyncio.gather(*pending, return_exceptions=True)

                        for t in done:
                            exc = t.exception()
                            if exc is not None and not isinstance(exc, asyncio.CancelledError):
                                raise exc
                except Exception as exc:
                    if self._stop_evt.is_set() or self.dispatcher.executor.kill_switch.is_triggered:
                        break
                    msg = str(exc)
                    if (
                        any(k in msg.lower() for k in ("1011", "1008", "1006", "keepalive", "inactivity"))
                        and attempt <= max_reconnects
                    ):
                        print("[LIVE] Transient WebSocket timeout — reconnecting in 1.5s...")
                        await asyncio.sleep(1.5)
                        continue
                    raise
        finally:
            self._stop_audio_io()
            print("[LIVE] Session closed.")