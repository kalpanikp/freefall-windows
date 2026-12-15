"""Settings (a JSON file) and API keys (Windows Credential Manager).

Keys never go in the settings file. They live in the Windows Credential
Manager through `keyring` (service "Freefall"), and reach the brain only as
environment variables of its own process.
"""

from __future__ import annotations

import json
import os
import sys
import threading
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

SERVICE = "Freefall"

# The env var the brain reads for each key the app stores.
KEY_ENV = {
    "openrouter": "OPENROUTER_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "openai": "OPENAI_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
}

# Planner presets: label -> provider spec. "custom" lets the person type any
# `vendor:model` the brain knows (ollama:..., lmstudio:..., vercel:...).
MODELS = [
    {"id": "gemini:gemini-3.1-flash-lite", "label": "Gemini 3.1 Flash Lite (Google key)", "key": "gemini", "note": "Fast and cheap. One Google key also runs Live."},
    {"id": "openrouter:google/gemini-3.1-flash-lite", "label": "Gemini 3.1 Flash Lite via OpenRouter", "key": "openrouter", "note": "Fast and cheap. The brain's default."},
    {"id": "openrouter:anthropic/claude-haiku-5.5", "label": "Claude Haiku 5.5 via OpenRouter", "key": "openrouter", "note": "Fast, careful clicker."},
    {"id": "anthropic:claude-haiku-5-5", "label": "Claude Haiku 5.5 (Anthropic key)", "key": "anthropic", "note": "Direct to Anthropic."},
    {"id": "anthropic:claude-sonnet-5-5", "label": "Claude Sonnet 5.5 (Anthropic key)", "key": "anthropic", "note": "Stronger planner, slower."},
    {"id": "chatgpt:", "label": "Your ChatGPT plan (Codex CLI sign-in)", "key": None, "note": "No API key: uses the Codex CLI you already signed in with."},
    {"id": "fake:demo", "label": "Demo (no key, scripted)", "key": None, "note": "Plans a scripted dry run. Nothing is sent anywhere."},
]

DECIDERS = [
    {"id": "local", "label": "On this PC (heuristic, no key)", "key": None},
    {"id": "openai:gpt-6-luna", "label": "OpenAI Decisions, gpt-6-luna", "key": "openai"},
]

SPEECH = [
    {"id": "parakeet:v3", "label": "On this PC (Parakeet, free, private)", "key": None, "local": True},
    {"id": "whisper:turbo", "label": "On this PC (Whisper turbo, larger)", "key": None, "local": True},
    {"id": "openai:gpt-4o-mini-transcribe", "label": "OpenAI transcribe", "key": "openai", "local": False},
    {"id": "gemini:gemini-3.1-flash-lite", "label": "Gemini (audio to text)", "key": "gemini", "local": False},
]

LIVE_MODELS = [
    {"id": "gemini-live:gemini-4-live", "label": "Gemini Live (Google key)", "key": "gemini",
     "note": "Hears you and watches the screen at once, so it acts while you talk."},
    {"id": "openai-realtime:gpt-realtime-2.1", "label": "OpenAI Realtime (OpenAI key)", "key": "openai",
     "note": "Sees fewer frames (one every 2 s)."},
]
ACTION_SPEEDS = ["deliberate", "balanced", "fast"]
VOICE_MODES = ["live", "push"]

HOTKEYS = ["ctrl+space", "ctrl+shift+space", "alt+space", "ctrl+alt+space", "f8", "f9"]
MODES = ["dry-run", "background", "guide", "drive"]


@dataclass
class Settings:
    provider: str = "gemini:gemini-3.1-flash-lite"
    decider: str = "local"
    stt: str = "parakeet:v3"
    stt_language: str = "auto"
    hotkey: str = "ctrl+space"
    mode: str = "dry-run"
    private_app: str = ""  # executable name, e.g. "notepad"; empty = full screen
    speak_replies: bool = False
    start_with_windows: bool = False
    show_companion: bool = True
    onboarded: bool = False
    # Skydive-style: "live" = press the shortcut once and just talk (a
    # realtime model hears and watches continuously); "push" = hold to talk.
    voice_mode: str = "live"
    live_model: str = "gemini-live:gemini-4-live"
    action_speed: str = "balanced"
    instructions: str = ""  # custom instructions, sent as planner context
    # The person accepted the drive-mode consent screen (asked again each
    # time drive is switched on; never carried over by a settings file).
    drive_consent: bool = field(default=False, metadata={"transient": True})

    @classmethod
    def from_dict(cls, d: dict) -> "Settings":
        s = cls()
        for f in fields(cls):
            if f.metadata.get("transient") or f.name not in d:
                continue
            v = d[f.name]
            if isinstance(getattr(s, f.name), bool):
                v = bool(v)
            elif isinstance(getattr(s, f.name), str):
                v = str(v).strip()
            setattr(s, f.name, v)
        s.validate()
        return s

    def validate(self) -> None:
        if self.mode not in MODES:
            self.mode = "dry-run"
        if self.mode == "drive" and not self.drive_consent:
            self.mode = "dry-run"  # drive is never restored without consent
        if self.hotkey not in HOTKEYS:
            self.hotkey = "ctrl+space"
        if ":" not in self.provider:
            self.provider = Settings.provider
        if not self.decider:
            self.decider = "local"
        if not self.stt:
            self.stt = Settings.stt
        if self.voice_mode not in VOICE_MODES:
            self.voice_mode = "live"
        if self.action_speed not in ACTION_SPEEDS:
            self.action_speed = "balanced"
        if ":" not in self.live_model:
            self.live_model = Settings.live_model
        self.instructions = self.instructions[:2000]
        self.private_app = self.private_app.removesuffix(".exe").strip()

    def to_dict(self) -> dict:
        d = asdict(self)
        for f in fields(self):
            if f.metadata.get("transient"):
                d.pop(f.name, None)
        return d

    def keys_needed(self) -> list[str]:
        """Which stored keys this configuration uses."""
        need = []
        vendor = self.provider.split(":", 1)[0]
        if vendor in KEY_ENV:
            need.append(vendor)
        specs = [self.decider, self.stt]
        if self.voice_mode == "live":
            specs.append(self.live_model)
        for spec in specs:
            v = spec.split(":", 1)[0]
            v = {"gemini-live": "gemini", "openai-realtime": "openai"}.get(v, v)
            if v in KEY_ENV and v not in need:
                need.append(v)
        return need


def app_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home() / ".config")
    p = Path(base) / "Freefall"
    p.mkdir(parents=True, exist_ok=True)
    return p


def log_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".cache")
    p = Path(base) / "Freefall" / "logs"
    p.mkdir(parents=True, exist_ok=True)
    return p


class Store:
    """Loads and saves settings; keys go through `Secrets`."""

    def __init__(self, path: Path | None = None, secrets: "Secrets | None" = None):
        self.path = path or app_dir() / "settings.json"
        self.secrets = secrets or Secrets()
        self._lock = threading.Lock()

    def load(self) -> Settings:
        try:
            return Settings.from_dict(json.loads(self.path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return Settings()

    def save(self, s: Settings) -> None:
        s.validate()
        with self._lock:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(s.to_dict(), indent=2), encoding="utf-8")
            os.replace(tmp, self.path)


class Secrets:
    """API keys in the Windows Credential Manager. Falls back to memory only
    (never to a file) when no keyring backend works, and says so."""

    def __init__(self, backend=None):
        self._mem: dict[str, str] = {}
        self.persistent = True
        if backend is not None:
            self._kr = backend
            return
        try:
            import keyring  # noqa: PLC0415

            keyring.get_keyring()
            self._kr = keyring
        except Exception:
            self._kr = None
            self.persistent = False

    def get(self, vendor: str) -> str:
        if self._kr is not None:
            try:
                return self._kr.get_password(SERVICE, vendor) or ""
            except Exception:
                pass
        return self._mem.get(vendor, "")

    def set(self, vendor: str, value: str) -> bool:
        """Store (or with an empty value, delete) a key. True when it persists."""
        value = value.strip()
        if vendor not in KEY_ENV:
            raise ValueError(f"unknown key {vendor}")
        if self._kr is not None:
            try:
                if value:
                    self._kr.set_password(SERVICE, vendor, value)
                else:
                    try:
                        self._kr.delete_password(SERVICE, vendor)
                    except Exception:
                        pass
                self._mem.pop(vendor, None)
                return True
            except Exception:
                pass
        if value:
            self._mem[vendor] = value
        else:
            self._mem.pop(vendor, None)
        return False

    def have(self) -> dict[str, bool]:
        """Which keys are set (names only, never values). The environment counts."""
        return {v: bool(self.get(v) or os.environ.get(env)) for v, env in KEY_ENV.items()}

    def env(self) -> dict[str, str]:
        out = {}
        for vendor, env in KEY_ENV.items():
            val = self.get(vendor)
            if val:
                out[env] = val
        return out


def frozen() -> bool:
    return bool(getattr(sys, "frozen", False))
