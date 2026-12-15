"""Freefall for Windows, tested on any OS.

The end-to-end tests run the real brain (scripted `fake:demo` model) and the
real Rust engine with fake OS backends (`--fake`): nothing on this machine is
captured or touched. They need the engine built (`cargo build -p
freefall-windows`) and the brain installed in this Python.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "windows-app"))

from freefall_win import procs  # noqa: E402
from freefall_win.controller import Controller, friendly_error  # noqa: E402
from freefall_win.settings import Secrets, Settings, Store  # noqa: E402

ENGINE = ROOT / "clients" / "target" / "debug" / ("freefall-windows.exe" if os.name == "nt" else "freefall-windows")


class MemKeyring:
    def __init__(self):
        self.d = {}

    def get_password(self, s, k):
        return self.d.get((s, k))

    def set_password(self, s, k, v):
        self.d[(s, k)] = v

    def delete_password(self, s, k):
        self.d.pop((s, k), None)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("PYTHONPATH", str(ROOT / "windows-app"))
    for v in ("OPENAI_API_KEY", "OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(v, raising=False)
    return tmp_path


def store(tmp_path, **kw) -> Store:
    st = Store(tmp_path / "settings.json", Secrets(backend=MemKeyring()))
    st.save(Settings(**kw))
    return st


# ------------------------------------------------------------------ settings
def test_drive_is_never_restored_from_a_file(tmp_path):
    st = store(tmp_path)
    st.path.write_text('{"mode": "drive", "drive_consent": true, "hotkey": "nope", "private_app": "Notepad.exe"}')
    s = st.load()
    assert s.mode == "dry-run" and not s.drive_consent
    assert s.hotkey == "ctrl+space"
    assert s.private_app == "Notepad"
    assert "drive_consent" not in s.to_dict()


def test_keys_go_to_the_keyring_not_the_file(tmp_path):
    st = store(tmp_path)
    assert st.secrets.set("openrouter", " sk-or-123 ")
    st.save(st.load())
    assert "sk-or" not in st.path.read_text()
    assert st.secrets.env() == {"OPENROUTER_API_KEY": "sk-or-123"}
    assert st.secrets.have()["openrouter"] and not st.secrets.have()["openai"]
    st.secrets.set("openrouter", "")
    assert st.secrets.env() == {}
    with pytest.raises(ValueError):
        st.secrets.set("evil", "x")


def test_keys_needed():
    s = Settings(provider="anthropic:claude-haiku-5-5", decider="openai:gpt-6-luna", stt="parakeet:v3", voice_mode="push")
    assert s.keys_needed() == ["anthropic", "openai"]
    assert Settings(provider="fake:demo", decider="local", voice_mode="push").keys_needed() == []
    # Live runs on Gemini; one Google key covers the default planner too.
    assert Settings(provider="fake:demo").keys_needed() == ["gemini"]
    assert Settings().keys_needed() == ["gemini"]


def test_demo_brain_needs_no_key(tmp_path):
    b = procs.Brain(Settings(provider="fake:demo", decider="openai:gpt-6-luna", stt="openai:x"), Secrets(backend=MemKeyring()))
    cmd = b.command()
    assert cmd[cmd.index("--decider") + 1] == "local"
    assert cmd[cmd.index("--stt") + 1].startswith("fake:")
    assert cmd[cmd.index("--host") + 1] == "127.0.0.1"


def test_engine_command_carries_consent_only_for_drive():
    s = Settings(mode="background", private_app="notepad")
    e = procs.Engine("ws://x", s, lambda e: None, path="eng")
    assert e.command() == ["eng", "--app", "--brain", "ws://x", "--mode", "background", "--pace", "balanced",
                           "--private", "notepad"]
    s.mode, s.drive_consent = "drive", True
    assert "--drive-consent" in procs.Engine("ws://x", s, lambda e: None, path="eng").command()


def test_friendly_errors():
    assert "outside the app" in friendly_error("off_target")
    assert friendly_error("bad_command: weird") == "weird"


# ------------------------------------------------------------------ controller with fake processes
class FakeBrain:
    def __init__(self, settings, secrets, on_exit=None):
        self.settings, self.url, self.started, self.stopped = settings, "ws://fake", False, False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True


class FakeEngine:
    made: list = []

    def __init__(self, url, settings, on_event, fake=False):
        self.settings, self.on_event, self.sent = settings, on_event, []
        FakeEngine.made.append(self)

    def start(self):
        self.on_event({"ev": "ready", "session": "s1", "brain": "b"})

    def stop(self):
        self.sent.append("quit")

    def text(self, t):
        self.sent.append(("text", t))
        return True

    def audio(self, pcm):
        self.sent.append(("audio", len(pcm)))
        return True

    def audio_end(self):
        self.sent.append("audio_end")
        return True

    def confirm(self, i, a):
        self.sent.append(("confirm", i, a))
        return True

    def stop_task(self):
        self.sent.append("stop")
        return True

    def live_start(self, provider):
        self.sent.append(("live_start", provider))
        return True

    def live_stop(self):
        self.sent.append("live_stop")
        return True

    def memory(self, text):
        self.sent.append(("memory", text))
        return True


def tone(ms: int = 600) -> bytes:
    """A 220 Hz tone, loud enough to count as speech."""
    import array
    import math

    n = 24 * ms
    return array.array("h", (int(9000 * math.sin(2 * math.pi * 220 * i / 24000)) for i in range(n))).tobytes()


class FakeMic:
    def __init__(self, on_pcm):
        self.on_pcm = on_pcm

    def start(self):
        pcm = tone()
        for i in range(0, len(pcm), 4800):
            self.on_pcm(pcm[i : i + 4800])

    def stop(self):
        pass


class StreamMic:
    """Live microphone: a spoken burst, then quiet, until stopped."""

    def __init__(self, on_pcm):
        import threading

        self.on_pcm, self.stop_ev = on_pcm, threading.Event()
        self.t = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        pcm = tone(800) + b"\0\0" * 12000
        for i in range(0, len(pcm), 2400):
            if self.stop_ev.is_set():
                return
            self.on_pcm(pcm[i : i + 2400])
            time.sleep(0.1)
        while not self.stop_ev.wait(0.1):
            self.on_pcm(b"\0\0" * 2400)

    def start(self):
        self.t.start()

    def stop(self):
        self.stop_ev.set()


class RecOverlay:
    def __init__(self):
        self.draws, self.live_on, self.points = [], [], []

    def draw(self, d):
        self.draws.append(d)

    def live(self, on):
        self.live_on.append(on)

    def point(self, x, y, m):
        self.points.append((x, y, m))

    def status(self, *a): ...
    def done(self): ...
    def stopped(self): ...
    def clear_drawings(self): ...


def make_controller(tmp_path, **kw):
    FakeEngine.made = []
    pushed = []
    c = Controller(store(tmp_path, **kw), push=pushed.append, mic_factory=FakeMic,
                   brain_factory=FakeBrain, engine_factory=FakeEngine)
    c.start()
    return c, pushed


def test_push_to_talk_sends_audio_then_end(tmp_path):
    c, _ = make_controller(tmp_path, voice_mode="push")
    e = FakeEngine.made[-1]
    c.talk_start()
    assert c.talking and c.status == "listening"
    c.talk_started -= 1  # held for a second
    c.talk_end()
    assert ("audio", 4800) in e.sent and e.sent[-1] == "audio_end"
    assert c.status == "working"


def test_a_tap_is_not_a_request(tmp_path):
    c, _ = make_controller(tmp_path, voice_mode="push")
    e = FakeEngine.made[-1]
    c.talk_start()
    c.talk_end()
    assert "audio_end" not in e.sent and c.status == "ready"


def test_confirm_round_trip_and_blocks_new_requests(tmp_path):
    c, _ = make_controller(tmp_path)
    e = FakeEngine.made[-1]
    c._on_event({"ev": "confirm", "id": "k1", "summary": "send the email", "countdown_s": 30})
    assert c.state()["confirm"]["summary"] == "send the email"
    assert not c.send_text("something else")  # answer first
    c.answer_confirm("wrong", True)
    assert c.confirm is not None
    c.answer_confirm("k1", False)
    assert ("confirm", "k1", False) in e.sent and c.confirm is None


def test_drive_needs_consent_and_mode_switch_restarts_engine(tmp_path):
    c, _ = make_controller(tmp_path)
    c.set_mode("drive")
    assert c.settings.mode == "dry-run" and len(FakeEngine.made) == 1
    c.set_mode("drive", consent=True)
    assert c.settings.mode == "drive" and c.settings.drive_consent
    assert len(FakeEngine.made) == 2 and FakeEngine.made[0].sent[-1] == "quit"
    # Leaving drive drops the consent; it is asked for again next time.
    c.set_mode("guide")
    assert not c.settings.drive_consent


def test_model_change_restarts_brain_but_toggles_do_not(tmp_path):
    c, _ = make_controller(tmp_path, voice_mode="push")
    brain = c.brain
    c.apply({"speak_replies": True})
    assert c.brain is brain and len(FakeEngine.made) == 1
    c.apply({"provider": "anthropic:claude-sonnet-5-5"})
    assert c.brain is not brain and brain.stopped
    assert c.state()["keys_missing"] == ["anthropic"]


def test_stop_and_events(tmp_path):
    c, pushed = make_controller(tmp_path)
    e = FakeEngine.made[-1]
    c.send_text("open notepad")
    for ev in [
        {"ev": "label", "text": "Thinking"},
        {"ev": "commands", "lines": ["say \"ok\"", "click 10 20"]},
        {"ev": "say", "text": "On it"},
        {"ev": "result", "cmd_id": "c1", "ok": False, "error": "off_target"},
        {"ev": "task", "state": "done", "title": "open notepad"},
    ]:
        c._on_event(ev)
    whos = [(m["who"], m["text"]) for m in c.feed]
    assert ("you", "open notepad") in whos and ("action", "click 10 20") in whos
    assert ("agent", "On it") in whos and not any(t.startswith("say ") for _, t in whos)
    assert c.status == "ready"
    c.stop()
    assert e.sent[-1] == "stop"
    c._on_event({"ev": "stopped"})
    assert c.status == "stopped"
    assert pushed and pushed[-1]["status"] == "stopped"


# ------------------------------------------------------------------ end to end: real brain + real engine (fake OS)
needs_engine = pytest.mark.skipif(not ENGINE.exists(), reason="build the engine: cargo build -p freefall-windows")


def wait(pred, timeout=25.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.05)
    return False


@needs_engine
@pytest.mark.parametrize("mode", ["dry-run", "background"])
def test_end_to_end_typed_request(home, tmp_path, monkeypatch, mode):
    monkeypatch.setenv("FREEFALL_ENGINE", str(ENGINE))
    st = store(tmp_path, provider="fake:demo", voice_mode="push", mode=mode,
               private_app="FixtureApp" if mode == "background" else "")

    ov = RecOverlay()
    c = Controller(st, overlay=ov, mic_factory=FakeMic, engine_fake=True)
    # The confirmation dialog: approve whatever the demo asks.
    orig = c._on_event

    def on_event(ev):
        orig(ev)
        if ev.get("ev") == "confirm":
            c.answer_confirm(ev["id"], True)

    c._on_event = on_event
    try:
        c.start()
        assert wait(lambda: c.status == "ready"), c.state()
        assert c.send_text("show me a dry run")
        assert wait(lambda: c.task and c.task["state"] == "done"), c.state()
        whos = [m["who"] for m in c.feed]
        assert "agent" in whos and "action" in whos
        assert ov.points and ov.points[0][2] == mode
        assert not [m for m in c.feed if m["who"] == "error"], c.state()["feed"]
        # Push to talk reaches the brain (fake speech hears the demo request).
        c.talk_start()
        c.talk_started -= 1
        c.talk_end()
        assert wait(lambda: sum(1 for m in c.feed if m["text"] == "Done.") >= 2), c.state()["feed"]
        # Stop ends the session and a new one comes up by itself.
        c.stop()
        assert wait(lambda: c.status == "stopped" or any("Stopped" in m["text"] for m in c.feed))
        assert wait(lambda: c.status == "ready")
    finally:
        c.shutdown()


@needs_engine
def test_drive_without_consent_is_refused_by_the_engine(home):
    import subprocess

    r = subprocess.run([str(ENGINE), "--app", "--fake", "--mode", "drive"], input="", capture_output=True, text=True, timeout=10)
    assert r.returncode == 2 and "consent" in r.stdout




# ------------------------------------------------------------------ live mode
def test_live_toggles_with_one_press_and_needs_the_google_key(tmp_path):
    c, _ = make_controller(tmp_path, provider="fake:demo")
    e = FakeEngine.made[-1]
    c.hotkey_down()
    assert ("live_start", "gemini-live:gemini-4-live") not in e.sent
    assert "Gemini" in c.notice["text"]
    c.store.secrets.set("gemini", "g-key")
    c.hotkey_down()
    c.hotkey_up()  # releasing does nothing in Live
    assert ("live_start", "gemini-live:gemini-4-live") in e.sent and c.live_pending
    c._on_event({"ev": "live_state", "on": True, "fps": 1.0})
    assert c.live and c.status == "listening" and c.mic is not None
    c.toggle_typing()
    assert c.typing and c.mic is None
    c.toggle_typing()
    assert not c.typing and c.mic is not None
    c.hotkey_down()
    assert not c.live and e.sent[-1] == "live_stop" and c.mic is None


def test_live_transcripts_partials_merge_and_timing(tmp_path):
    c, _ = make_controller(tmp_path, provider="fake:demo")
    for ev in [
        {"ev": "live_transcript", "role": "user", "text": "open", "final": False},
        {"ev": "live_transcript", "role": "user", "text": "open notepad", "final": True},
        {"ev": "live_transcript", "role": "agent", "text": "Opening it.", "final": True},
        {"ev": "timing", "first_action_ms": 640},
    ]:
        c._on_event(ev)
    texts = [(m["who"], m["text"]) for m in c.feed]
    assert texts == [("you", "open notepad"), ("agent", "Opening it.")]
    assert c.state()["timing_ms"] == 640


def test_instructions_reach_the_engine_and_live_dies_with_stop(tmp_path):
    c, _ = make_controller(tmp_path, provider="fake:demo", instructions="Prefer shortcuts")
    e = FakeEngine.made[-1]
    assert ("memory", "Prefer shortcuts") in e.sent
    c.apply({"instructions": "Use Chrome"})
    assert ("memory", "Use Chrome") in e.sent and len(FakeEngine.made) == 1
    c.apply({"action_speed": "deliberate"})
    assert len(FakeEngine.made) == 2  # pacing is an engine setting
    c.live, c.mic = True, FakeMic(lambda p: None)
    c.stop()
    assert not c.live and c.mic is None


@needs_engine
def test_end_to_end_live(home, tmp_path, monkeypatch):
    """Live: mic stream -> scripted live model -> drawing on the overlay,
    a spoken answer, and the first-action time."""
    import subprocess

    monkeypatch.setenv("FREEFALL_ENGINE", str(ENGINE))
    data = tmp_path / "brain"
    data.mkdir()

    class LiveBrain:
        def __init__(self, settings, secrets, on_exit=None):
            self.proc = None

        def start(self):
            self.proc = subprocess.Popen(
                [sys.executable, str(ROOT / "windows-app" / "tests" / "live_brain.py"), "--data-dir", str(data)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, cwd=str(ROOT),
            )
            port = self.proc.stdout.readline().split()[1]
            self.url = f"ws://127.0.0.1:{port}/v1/session"

        def stop(self):
            self.proc.stdin.close()
            self.proc.wait(5)

    ov = RecOverlay()
    st = store(tmp_path, provider="fake:demo", live_model="fake:fixture", mode="background", private_app="FixtureApp")
    c = Controller(st, overlay=ov, mic_factory=StreamMic, engine_fake=True, brain_factory=LiveBrain)
    try:
        c.start()
        assert wait(lambda: c.status == "ready"), c.state()
        c.hotkey_down()
        assert wait(lambda: c.live), c.state()
        assert wait(lambda: len(ov.draws) >= 2), c.state()["feed"]
        shapes = [d["shape"] for d in ov.draws]
        assert shapes[:2] == ["circle", "arrow"] and ov.draws[0]["text"] == "Settings is here"
        assert wait(lambda: any(m["who"] == "agent" and "gear" in m["text"] for m in c.feed)), c.state()["feed"]
        assert c.timing_ms is not None and c.timing_ms < 5000
        assert ov.live_on[-1] is True
        c.stop()
        assert wait(lambda: c.status == "ready") and not c.live
    finally:
        c.shutdown()
