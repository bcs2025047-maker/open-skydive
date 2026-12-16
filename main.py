import argparse
import asyncio
import threading

from src.brain.base import BrainProvider, DesktopToolDispatcher
from src.brain.gemini_live import GeminiLiveBrain
from src.brain.local_ollama import LocalOllamaBrain
from src.config import settings
from src.control.executor import SafeOSExecutor
from src.control.kill_switch import DoubleEscKillSwitch
from src.grounding.som import SetOfMarkGrounder
from src.overlay.hud import OverlayController


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Open-Skydive: Open-source, privacy-first Windows voice & vision desktop agent."
    )
    parser.add_argument("--provider", choices=("gemini", "local"), default="gemini", help="Cloud Gemini Live or air-gapped local Ollama.")
    parser.add_argument("--ollama-model", default=None, help="Override local Ollama model (e.g., qwen2.5vl:7b or qwen2.5:7b).")
    parser.add_argument("--mode", choices=("act", "teach"), default="act", help="Start in ACT or TEACH mode.")
    parser.add_argument("--text-only", action="store_true", help="Disable microphone/speaker and use typed commands only.")
    parser.add_argument("--no-hud", action="store_true", help="Run without the transparent overlay HUD.")
    parser.add_argument("--dry-run", action="store_true", help="Simulate actions without moving mouse or typing.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    overlay = None if args.no_hud else OverlayController(timeout_sec=30)

    brain_holder: dict[str, BrainProvider | None] = {"brain": None}

    def _on_kill() -> None:
        print("\n[KILL SWITCH] Double-Esc detected! Halting Open-Skydive immediately.")
        if overlay is not None:
            overlay.set_status("KILLED", "Halted via Double-Esc")
        if brain_holder["brain"] is not None:
            brain_holder["brain"].stop()

    kill_switch = DoubleEscKillSwitch(on_trigger=_on_kill)
    kill_switch.start()

    grounder = SetOfMarkGrounder(cfg=settings)
    executor = SafeOSExecutor(
        kill_switch=kill_switch,
        audit=grounder.capture.audit,
        approval_callback=overlay.approval_callback if overlay is not None else None,
        cfg=settings,
        mode=args.mode,
        dry_run=args.dry_run,
    )
    dispatcher = DesktopToolDispatcher(grounder=grounder, executor=executor, overlay=overlay)

    if args.provider == "local":
        active_model = args.ollama_model or settings.ollama_model
        brain: BrainProvider = LocalOllamaBrain(
            dispatcher=dispatcher,
            cfg=settings,
            model=active_model,
            voice_enabled=not args.text_only,
            tts_enabled=not args.text_only,
        )
    else:
        active_model = settings.gemini_live_model
        brain = GeminiLiveBrain(
            dispatcher=dispatcher,
            cfg=settings,
            voice_enabled=not args.text_only,
            text_enabled=True,
        )
    brain_holder["brain"] = brain

    print("=" * 60)
    print(f"OPEN-SKYDIVE  |  Provider: {args.provider.upper()}  |  Mode: {args.mode.upper()}  |  Model: {active_model}")
    print(f"Allowed windows : {', '.join(settings.allowed_windows)}")
    print(f"Audit log dir   : {grounder.capture.audit.session_dir}")
    print("Emergency stop  : Double-tap Esc at any time")
    print("=" * 60)

    def _run_agent_loop() -> None:
        try:
            asyncio.run(brain.run())
        except Exception as exc:
            print(f"[FATAL] Agent loop stopped: {exc}")
        finally:
            kill_switch.stop()
            if overlay is not None:
                overlay.quit()

    if overlay is not None:
        overlay.set_status(args.mode.upper(), f"Starting ({args.provider})...")
        threading.Thread(target=_run_agent_loop, daemon=True).start()
        try:
            overlay.run()
        except KeyboardInterrupt:
            print("\n[EXIT] Ctrl+C detected. Shutting down cleanly...")
        finally:
            brain.stop()
            kill_switch.stop()
            overlay.destroy()
    else:
        try:
            _run_agent_loop()
        except KeyboardInterrupt:
            print("\n[EXIT] Ctrl+C detected. Shutting down cleanly...")
            brain.stop()
            kill_switch.stop()


if __name__ == "__main__":
    main()