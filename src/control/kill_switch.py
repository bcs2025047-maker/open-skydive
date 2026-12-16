from typing import Callable
import threading
import time
from pynput import keyboard


class DoubleEscKillSwitch:
    """Global emergency stop triggered by pressing Esc twice within window_seconds."""

    def __init__(
        self,
        window_seconds: float = 0.6,
        on_trigger: Callable[[], None] | None = None,
    ) -> None:
        self.window_seconds = window_seconds
        self.on_trigger = on_trigger
        self._triggered = threading.Event()
        self._lock = threading.Lock()
        self._last_esc_ts: float = 0.0
        self._listener: keyboard.Listener | None = None

    @property
    def is_triggered(self) -> bool:
        return self._triggered.is_set()

    def trigger(self) -> None:
        with self._lock:
            already = self._triggered.is_set()
            self._triggered.set()
        if not already and self.on_trigger:
            try:
                self.on_trigger()
            except Exception:
                pass

    def reset(self) -> None:
        with self._lock:
            self._triggered.clear()
            self._last_esc_ts = 0.0

    def register_esc_press(self, now: float | None = None) -> bool:
        """Records an Esc press and returns True if it triggered the kill switch."""
        ts = time.monotonic() if now is None else now
        should_fire = False
        with self._lock:
            if self._last_esc_ts > 0.0 and (ts - self._last_esc_ts) <= self.window_seconds:
                should_fire = True
                self._last_esc_ts = 0.0
            else:
                self._last_esc_ts = ts

        if should_fire:
            self.trigger()
        return should_fire

    def _on_press(self, key: keyboard.Key | keyboard.KeyCode | None) -> None:
        if key == keyboard.Key.esc:
            self.register_esc_press()

    def start(self) -> None:
        if self._listener is not None:
            return
        self._listener = keyboard.Listener(on_press=self._on_press)
        self._listener.daemon = True
        self._listener.start()

    def stop(self) -> None:
        if self._listener is not None:
            self._listener.stop()
            self._listener = None

    def __enter__(self) -> "DoubleEscKillSwitch":
        self.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.stop()