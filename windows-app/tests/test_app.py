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
    s = Settings(provider="anthropic:claude-haiku-5-5", decider="openai:gpt-6-luna", stt="parakeet:v3")
    assert s.keys_needed() == ["anthropic", "openai"]
    assert Settings(provider="fake:demo", decider="local").keys_needed() == []


def test_demo_brain_needs_no_key(tmp_path):
    b = procs.Brain(Settings(provider="fake:demo", decider="openai:gpt-6-luna", stt="openai:x"), Secrets(backend=MemKeyring()))
    cmd = b.command()
    assert cmd[cmd.index("--decider") + 1] == "local"
    assert cmd[cmd.index("--stt") + 1].startswith("fake:")
    assert cmd[cmd.index("--host") + 1] == "127.0.0.1"


def test_engine_command_carries_consent_only_for_drive():
    s = Settings(mode="background", private_app="notepad")
    e = procs.Engine("ws://x", s, lambda e: None, path="eng")
    assert e.command() == ["eng", "--app", "--brain", "ws://x", "--mode", "background", "--private", "notepad"]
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


def make_controller(tmp_path, **kw):
    FakeEngine.made = []
    pushed = []
    c = Controller(store(tmp_path, **kw), push=pushed.append, mic_factory=FakeMic,
                   brain_factory=FakeBrain, engine_factory=FakeEngine)
    c.start()
    return c, pushed


def test_push_to_talk_sends_audio_then_end(tmp_path):
    c, _ = make_controller(tmp_path)
    e = FakeEngine.made[-1]
    c.talk_start()
    assert c.talking and c.status == "listening"
    c.talk_started -= 1  # held for a second
    c.talk_end()
    assert ("audio", 4800) in e.sent and e.sent[-1] == "audio_end"
    assert c.status == "working"


def test_a_tap_is_not_a_request(tmp_path):
    c, _ = make_controller(tmp_path)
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
    c, _ = make_controller(tmp_path)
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
    st = store(tmp_path, provider="fake:demo", mode=mode, private_app="FixtureApp" if mode == "background" else "")

    class Overlay:
        points: list = []

        def point(self, x, y, m):
            self.points.append((x, y, m))

        def status(self, *a): ...
        def done(self): ...
        def stopped(self): ...

    ov = Overlay()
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


