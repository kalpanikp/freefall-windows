"""Microphone in (push to talk) and spoken replies out.

The brain wants PCM16, 24 kHz, mono. sounddevice (PortAudio, WASAPI on
Windows) resamples from the device rate when we ask for 24 kHz.
"""

from __future__ import annotations

import queue
import threading
from typing import Callable

RATE = 24000
CHUNK = RATE // 10  # 100 ms


class Mic:
    def __init__(self, on_pcm: Callable[[bytes], None]):
        self.on_pcm = on_pcm
        self.stream = None
        self.level = 0.0

    def start(self) -> None:
        import sounddevice as sd  # noqa: PLC0415 (PortAudio loads only when talking)

        def cb(indata, frames, t, status):  # noqa: ARG001
            data = bytes(indata)
            self.level = rms16(data)
            self.on_pcm(data)

        self.stream = sd.RawInputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=CHUNK, callback=cb)
        self.stream.start()

    def stop(self) -> None:
        s, self.stream = self.stream, None
        if s is not None:
            s.stop()
            s.close()


def rms16(data: bytes) -> float:
    """0..1 loudness of PCM16 little endian, for the level meter."""
    import array  # noqa: PLC0415

    a = array.array("h")
    a.frombytes(data[: len(data) - len(data) % 2])
    if not a:
        return 0.0
    step = max(1, len(a) // 400)
    sample = a[::step]
    return min(1.0, (sum(x * x for x in sample) / len(sample)) ** 0.5 / 8000)


def mic_test(seconds: float = 2.0) -> dict:
    """Record briefly and report the loudest level, for onboarding."""
    import time  # noqa: PLC0415

    peak = 0.0
    chunks = 0

    def on(pcm: bytes) -> None:
        nonlocal peak, chunks
        chunks += 1
        peak = max(peak, rms16(pcm))

    m = Mic(on)
    try:
        m.start()
        time.sleep(seconds)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}
    finally:
        m.stop()
    return {"ok": chunks > 0, "peak": round(peak, 3), "heard": peak > 0.04}


class Speaker:
    """Windows' own voices (SAPI through pyttsx3): offline, no key. Talking
    or Stop cuts a reply short."""

    def __init__(self):
        self.q: queue.Queue[str | None] = queue.Queue()
        self.engine = None
        self._t = threading.Thread(target=self._run, daemon=True, name="speaker")
        self._t.start()

    def _run(self) -> None:
        try:
            import pyttsx3  # noqa: PLC0415

            self.engine = pyttsx3.init()
            self.engine.setProperty("rate", 185)
        except Exception:  # noqa: BLE001
            self.engine = None
        while True:
            text = self.q.get()
            if text is None:
                return
            if self.engine is None:
                continue
            try:
                self.engine.say(text)
                self.engine.runAndWait()
            except Exception:  # noqa: BLE001
                pass

    def say(self, text: str) -> None:
        if text.strip():
            self.q.put(text)

    def stop(self) -> None:
        try:
            while True:
                self.q.get_nowait()
        except queue.Empty:
            pass
        if self.engine is not None:
            try:
                self.engine.stop()
            except Exception:  # noqa: BLE001
                pass
