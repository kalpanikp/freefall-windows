"""The two child processes: the brain (Python, `freefall serve`) and the
engine (`freefall-windows.exe --app`, Rust: capture, UI Automation, input,
Esc twice).

Both are started hidden (no console window) and stopped with the app. The
brain listens on a free loopback port only.
"""

from __future__ import annotations

import base64
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable

from .settings import Secrets, Settings, frozen, log_dir

NO_WINDOW = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def self_command(*args: str) -> list[str]:
    """Run this app's own entry point with extra arguments (frozen or not)."""
    if frozen():
        return [sys.executable, *args]
    return [sys.executable, "-m", "freefall_win", *args]


def engine_path() -> str:
    env = os.environ.get("FREEFALL_ENGINE")
    if env:
        return env
    exe = "freefall-windows.exe" if os.name == "nt" else "freefall-windows"
    here = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent if frozen() else Path(__file__).parent))
    for candidate in (
        here / exe,
        Path(sys.executable).parent / exe,
        Path(__file__).resolve().parents[2] / "clients" / "target" / "release" / exe,
        Path(__file__).resolve().parents[2] / "clients" / "target" / "debug" / exe,
    ):
        if candidate.exists():
            return str(candidate)
    raise FileNotFoundError(f"{exe} not found next to the app")


class Brain:
    """`freefall serve` on 127.0.0.1:<free port> with the chosen models."""

    def __init__(self, settings: Settings, secrets: Secrets, on_exit: Callable[[int, str], None] | None = None):
        self.settings = settings
        self.secrets = secrets
        self.port = free_port()
        self.proc: subprocess.Popen | None = None
        self.on_exit = on_exit
        self._stopping = False

    @property
    def url(self) -> str:
        return f"ws://127.0.0.1:{self.port}/v1/session"

    def command(self) -> list[str]:
        s = self.settings
        decider = s.decider
        stt = s.stt
        if s.provider.startswith("fake:"):
            # The demo needs no key anywhere: scripted planner, offline
            # decisions, and speech that always hears the demo request.
            decider, stt = "local", "fake:show me a dry run"
        cmd = self_command(
            "--brain-serve",
            "--host", "127.0.0.1",
            "--port", str(self.port),
            "--provider", s.provider,
            "--decider", decider,
            "--stt", stt,
        )
        if s.stt_language and s.stt_language != "auto":
            cmd += ["--stt-language", s.stt_language]
        return cmd

    def start(self) -> None:
        env = {**os.environ, **self.secrets.env(), "PYTHONIOENCODING": "utf-8"}
        log = open(log_dir() / "brain.log", "ab")  # noqa: SIM115 (lives with the process)
        self.proc = subprocess.Popen(
            self.command(),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            env=env,
            creationflags=NO_WINDOW,
        )
        threading.Thread(target=self._watch, args=(self.proc, log), daemon=True).start()

    def _watch(self, proc: subprocess.Popen, log) -> None:
        code = proc.wait()
        log.close()
        if not self._stopping and self.on_exit:
            self.on_exit(code, tail(log_dir() / "brain.log"))

    def stop(self) -> None:
        self._stopping = True
        stop_process(self.proc)


class Engine:
    """`freefall-windows --app`: JSON lines in and out."""

    def __init__(
        self,
        brain_url: str,
        settings: Settings,
        on_event: Callable[[dict], None],
        fake: bool = False,
        path: str | None = None,
    ):
        self.brain_url = brain_url
        self.settings = settings
        self.on_event = on_event
        self.fake = fake
        self.path = path
        self.proc: subprocess.Popen | None = None
        self._wlock = threading.Lock()
        self._stopping = False

    def command(self) -> list[str]:
        s = self.settings
        cmd = [self.path or engine_path(), "--app", "--brain", self.brain_url, "--mode", s.mode,
               "--pace", s.action_speed]
        if s.private_app:
            cmd += ["--private", s.private_app]
        if s.mode == "drive" and s.drive_consent:
            cmd.append("--drive-consent")
        if self.fake:
            cmd.append("--fake")
        return cmd

    def start(self) -> None:
        self.proc = subprocess.Popen(
            self.command(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=open(log_dir() / "engine.log", "ab"),  # noqa: SIM115
            creationflags=NO_WINDOW,
        )
        threading.Thread(target=self._read, args=(self.proc,), daemon=True).start()

    def _read(self, proc: subprocess.Popen) -> None:
        assert proc.stdout is not None
        for raw in proc.stdout:
            try:
                ev = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                continue
            if isinstance(ev, dict) and "ev" in ev:
                self.on_event(ev)
        code = proc.wait()
        if not self._stopping:
            self.on_event({"ev": "engine_exit", "code": code, "log": tail(log_dir() / "engine.log")})

    def _send(self, obj: dict) -> bool:
        p = self.proc
        if p is None or p.stdin is None or p.poll() is not None:
            return False
        data = (json.dumps(obj) + "\n").encode("utf-8")
        with self._wlock:
            try:
                p.stdin.write(data)
                p.stdin.flush()
                return True
            except OSError:
                return False

    def text(self, text: str) -> bool:
        return self._send({"cmd": "text", "text": text})

    def audio(self, pcm16: bytes) -> bool:
        return self._send({"cmd": "audio", "pcm": base64.b64encode(pcm16).decode("ascii")})

    def audio_end(self) -> bool:
        return self._send({"cmd": "audio_end"})

    def confirm(self, confirm_id: str, approved: bool) -> bool:
        return self._send({"cmd": "confirm", "id": confirm_id, "approved": bool(approved)})

    def live_start(self, provider: str) -> bool:
        return self._send({"cmd": "live_start", "provider": provider})

    def live_stop(self) -> bool:
        return self._send({"cmd": "live_stop"})

    def memory(self, text: str) -> bool:
        return self._send({"cmd": "memory", "text": text})

    def stop_task(self) -> bool:
        return self._send({"cmd": "stop"})

    def stop(self) -> None:
        self._stopping = True
        if self._send({"cmd": "quit"}) and self.proc is not None:
            try:
                self.proc.wait(timeout=3)  # it lets go of any held key on the way out
                return
            except subprocess.TimeoutExpired:
                pass
        stop_process(self.proc)


def stop_process(proc: subprocess.Popen | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        proc.kill()


def tail(path: Path, lines: int = 12) -> str:
    try:
        data = path.read_bytes()[-8000:].decode("utf-8", "replace")
    except OSError:
        return ""
    return "\n".join(data.splitlines()[-lines:])


def wait_port(port: int, timeout: float) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                return True
        except OSError:
            time.sleep(0.2)
    return False
