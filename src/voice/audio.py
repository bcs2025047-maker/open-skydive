from typing import Callable
import ctypes
import queue
import threading
import time
from pynput import keyboard


# Windows WinMM constants (Microsoft-signed System32\winmm.dll)
WAVE_MAPPER = 0xFFFFFFFF
WAVE_FORMAT_PCM = 1
CALLBACK_NULL = 0
WHDR_DONE = 0x00000001


class WAVEFORMATEX(ctypes.Structure):
    _fields_ = [
        ("wFormatTag", ctypes.c_uint16),
        ("nChannels", ctypes.c_uint16),
        ("nSamplesPerSec", ctypes.c_uint32),
        ("nAvgBytesPerSec", ctypes.c_uint32),
        ("nBlockAlign", ctypes.c_uint16),
        ("wBitsPerSample", ctypes.c_uint16),
        ("cbSize", ctypes.c_uint16),
    ]


class WAVEHDR(ctypes.Structure):
    _fields_ = [
        ("lpData", ctypes.c_void_p),
        ("dwBufferLength", ctypes.c_uint32),
        ("dwBytesRecorded", ctypes.c_uint32),
        ("dwUser", ctypes.c_size_t),
        ("dwFlags", ctypes.c_uint32),
        ("dwLoops", ctypes.c_uint32),
        ("lpNext", ctypes.c_void_p),
        ("reserved", ctypes.c_size_t),
    ]


def _make_pcm_format(sample_rate: int, channels: int = 1) -> WAVEFORMATEX:
    block_align = channels * 2  # 16-bit PCM = 2 bytes/sample
    return WAVEFORMATEX(
        wFormatTag=WAVE_FORMAT_PCM,
        nChannels=channels,
        nSamplesPerSec=sample_rate,
        nAvgBytesPerSec=sample_rate * block_align,
        nBlockAlign=block_align,
        wBitsPerSample=16,
        cbSize=0,
    )


def _try_import_sounddevice():
    try:
        import sounddevice as sd  # type: ignore

        sd.query_devices()
        return sd
    except Exception:
        return None


class PCMMicRecorder:
    """Streams 16kHz mono 16-bit PCM mic chunks using sounddevice or signed Windows winmm.dll."""

    def __init__(
        self,
        sample_rate: int = 16000,
        chunk_ms: int = 100,
        on_chunk: Callable[[bytes], None] | None = None,
        prefer_winmm: bool = False,
    ) -> None:
        self.sample_rate = sample_rate
        self.chunk_frames = int(sample_rate * chunk_ms / 1000)
        self.chunk_bytes = self.chunk_frames * 2
        self.on_chunk = on_chunk
        self._sd = None if prefer_winmm else _try_import_sounddevice()
        self.backend = "sounddevice" if self._sd is not None else "winmm"

        self._active = threading.Event()
        self._stop_evt = threading.Event()
        self._thread: threading.Thread | None = None
        self._sd_stream = None

    @property
    def is_listening(self) -> bool:
        return self._active.is_set()

    def set_listening(self, active: bool) -> None:
        if active:
            self._active.set()
        else:
            self._active.clear()

    def start(self) -> None:
        self._stop_evt.clear()
        if self._sd is not None:
            def _cb(indata, _frames, _time_info, _status) -> None:
                if self._active.is_set() and self.on_chunk:
                    self.on_chunk(bytes(indata))

            self._sd_stream = self._sd.RawInputStream(
                samplerate=self.sample_rate,
                channels=1,
                dtype="int16",
                blocksize=self.chunk_frames,
                callback=_cb,
            )
            self._sd_stream.start()
        else:
            self._thread = threading.Thread(target=self._winmm_loop, daemon=True)
            self._thread.start()

    def _winmm_loop(self) -> None:
        winmm = ctypes.windll.winmm
        hwi = ctypes.c_void_p()
        fmt = _make_pcm_format(self.sample_rate, channels=1)

        if winmm.waveInOpen(ctypes.byref(hwi), WAVE_MAPPER, ctypes.byref(fmt), 0, 0, CALLBACK_NULL) != 0:
            return

        buffers = [ctypes.create_string_buffer(self.chunk_bytes) for _ in range(4)]
        headers = []
        for buf in buffers:
            hdr = WAVEHDR(lpData=ctypes.addressof(buf), dwBufferLength=self.chunk_bytes)
            winmm.waveInPrepareHeader(hwi, ctypes.byref(hdr), ctypes.sizeof(WAVEHDR))
            winmm.waveInAddBuffer(hwi, ctypes.byref(hdr), ctypes.sizeof(WAVEHDR))
            headers.append(hdr)

        winmm.waveInStart(hwi)
        try:
            while not self._stop_evt.is_set():
                any_ready = False
                for buf, hdr in zip(buffers, headers):
                    if hdr.dwFlags & WHDR_DONE:
                        any_ready = True
                        recorded = hdr.dwBytesRecorded
                        if recorded > 0 and self._active.is_set() and self.on_chunk:
                            self.on_chunk(buf.raw[:recorded])
                        winmm.waveInUnprepareHeader(hwi, ctypes.byref(hdr), ctypes.sizeof(WAVEHDR))
                        hdr.dwFlags = 0
                        hdr.dwBytesRecorded = 0
                        winmm.waveInPrepareHeader(hwi, ctypes.byref(hdr), ctypes.sizeof(WAVEHDR))
                        winmm.waveInAddBuffer(hwi, ctypes.byref(hdr), ctypes.sizeof(WAVEHDR))
                if not any_ready:
                    time.sleep(0.015)
        finally:
            winmm.waveInStop(hwi)
            winmm.waveInReset(hwi)
            for hdr in headers:
                winmm.waveInUnprepareHeader(hwi, ctypes.byref(hdr), ctypes.sizeof(WAVEHDR))
            winmm.waveInClose(hwi)

    def stop(self) -> None:
        self._active.clear()
        self._stop_evt.set()
        if self._sd_stream is not None:
            try:
                self._sd_stream.stop()
                self._sd_stream.close()
            except Exception:
                pass
            self._sd_stream = None
        if self._thread is not None:
            self._thread.join(timeout=1.5)
            self._thread = None


class PCMPlayer:
    """Plays 24kHz mono 16-bit PCM audio from Gemini Live with instant barge-in flush."""

    def __init__(self, sample_rate: int = 24000, prefer_winmm: bool = False) -> None:
        self.sample_rate = sample_rate
        self._sd = None if prefer_winmm else _try_import_sounddevice()
        self.backend = "sounddevice" if self._sd is not None else "winmm"
        self._queue: queue.Queue[bytes] = queue.Queue()
        self._stop_evt = threading.Event()
        self._thread: threading.Thread | None = None
        self._hwo = ctypes.c_void_p()

    def enqueue(self, pcm_bytes: bytes) -> None:
        if pcm_bytes:
            self._queue.put(pcm_bytes)

    def flush(self) -> int:
        """Drops queued audio immediately on user barge-in and returns flushed chunk count."""
        dropped = 0
        while True:
            try:
                self._queue.get_nowait()
                dropped += 1
            except queue.Empty:
                break
        if self._hwo.value:
            try:
                ctypes.windll.winmm.waveOutReset(self._hwo)
            except Exception:
                pass
        return dropped

    def start(self) -> None:
        self._stop_evt.clear()
        target = self._sd_loop if self._sd is not None else self._winmm_loop
        self._thread = threading.Thread(target=target, daemon=True)
        self._thread.start()

    def _sd_loop(self) -> None:
        with self._sd.RawOutputStream(samplerate=self.sample_rate, channels=1, dtype="int16") as stream:
            while not self._stop_evt.is_set():
                try:
                    chunk = self._queue.get(timeout=0.1)
                except queue.Empty:
                    continue
                stream.write(chunk)

    def _winmm_loop(self) -> None:
        winmm = ctypes.windll.winmm
        fmt = _make_pcm_format(self.sample_rate, channels=1)
        if winmm.waveOutOpen(ctypes.byref(self._hwo), WAVE_MAPPER, ctypes.byref(fmt), 0, 0, CALLBACK_NULL) != 0:
            return
        try:
            while not self._stop_evt.is_set():
                try:
                    chunk = self._queue.get(timeout=0.1)
                except queue.Empty:
                    continue
                buf = ctypes.create_string_buffer(chunk)
                hdr = WAVEHDR(lpData=ctypes.addressof(buf), dwBufferLength=len(chunk))
                winmm.waveOutPrepareHeader(self._hwo, ctypes.byref(hdr), ctypes.sizeof(WAVEHDR))
                winmm.waveOutWrite(self._hwo, ctypes.byref(hdr), ctypes.sizeof(WAVEHDR))
                while not (hdr.dwFlags & WHDR_DONE) and not self._stop_evt.is_set():
                    time.sleep(0.01)
                winmm.waveOutUnprepareHeader(self._hwo, ctypes.byref(hdr), ctypes.sizeof(WAVEHDR))
        finally:
            winmm.waveOutReset(self._hwo)
            winmm.waveOutClose(self._hwo)
            self._hwo = ctypes.c_void_p()

    def stop(self) -> None:
        self._stop_evt.set()
        self.flush()
        if self._thread is not None:
            self._thread.join(timeout=1.5)
            self._thread = None


class PushToTalkGate:
    """Hold Right-Ctrl or F8 to speak; release to end speech turn."""

    def __init__(
        self,
        keys: tuple[keyboard.Key, ...] = (keyboard.Key.ctrl_r, keyboard.Key.f8),
        on_start: Callable[[], None] | None = None,
        on_end: Callable[[], None] | None = None,
    ) -> None:
        self.keys = keys
        self._active_key: keyboard.Key | None = None
        self._lock = threading.Lock()
        self.on_start = on_start
        self.on_end = on_end
        self._listener: keyboard.Listener | None = None

    def _handle_press(self, k: keyboard.Key | keyboard.KeyCode | None) -> None:
        if k not in self.keys:
            return
        fire = False
        with self._lock:
            if self._active_key is None:
                self._active_key = k
                fire = True
        if fire and self.on_start:
            self.on_start()

    def _handle_release(self, k: keyboard.Key | keyboard.KeyCode | None) -> None:
        if k not in self.keys:
            return
        fire = False
        with self._lock:
            if self._active_key == k:
                self._active_key = None
                fire = True
        if fire and self.on_end:
            self.on_end()

    def start(self) -> None:
        if self._listener is not None:
            return
        self._listener = keyboard.Listener(
            on_press=self._handle_press,
            on_release=self._handle_release,
        )
        self._listener.daemon = True
        self._listener.start()

    def stop(self) -> None:
        if self._listener is not None:
            self._listener.stop()
            self._listener = None