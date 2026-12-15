"""The app's brain-side logic, with no GUI code (tested on any OS).

Owns the brain and engine processes, turns engine events into one state the
UI renders, runs push to talk (hotkey -> microphone -> engine), and keeps the
safety rules of the app:

- Dry-run is the default mode. Drive needs the consent screen every time.
- A confirmation the person does not answer is a no (the engine enforces the
  timeout too).
- Stop (button, tray, Esc twice) ends everything the agent is doing at once.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import replace
from typing import Any, Callable

from . import procs
from .settings import KEY_ENV, MODES, Settings, Store

FEED_MAX = 200


class Controller:
    def __init__(
        self,
        store: Store,
        push: Callable[[dict], None] = lambda s: None,
        overlay: Any = None,
        speaker: Any = None,
        mic_factory: Callable[[Callable[[bytes], None]], Any] | None = None,
        engine_fake: bool = False,
        brain_factory=procs.Brain,
        engine_factory=procs.Engine,
    ):
        self.store = store
        self.settings = store.load()
        self.push_ui = push
        self.overlay = overlay
        self.speaker = speaker
        self.mic_factory = mic_factory
        self.engine_fake = engine_fake
        self.brain_factory = brain_factory
        self.engine_factory = engine_factory
        self.brain: procs.Brain | None = None
        self.engine: procs.Engine | None = None
        self.mic = None
        self._lock = threading.RLock()
        self.feed: deque[dict] = deque(maxlen=FEED_MAX)
        self.status = "starting"  # starting | connecting | ready | listening | working | stopped | error
        self.label = ""
        self.task: dict | None = None
        self.confirm: dict | None = None
        self.notice: dict | None = None
        self.talking = False
        self.talk_started = 0.0
        self.session_ready = False
        # Live mode (Skydive-style): one press starts it; the mic streams
        # until it is stopped. `typing` mutes the mic (Ctrl+D).
        self.live = False
        self.live_pending = False
        self.typing = False
        self.timing_ms: int | None = None

    # ------------------------------------------------------------ lifecycle
    def start(self) -> None:
        self._start_brain()
        self._start_engine()
        self._push()

    def shutdown(self) -> None:
        self._stop_mic()
        with self._lock:
            if self.engine:
                self.engine.stop()
            if self.brain:
                self.brain.stop()
            self.engine = self.brain = None

    def _start_brain(self) -> None:
        self.brain = self.brain_factory(self.settings, self.store.secrets, on_exit=self._brain_exit)
        self.brain.start()

    def _start_engine(self) -> None:
        assert self.brain is not None
        self.session_ready = False
        self.status = "connecting"
        self.engine = self.engine_factory(self.brain.url, self.settings, self._on_event, fake=self.engine_fake)
        try:
            self.engine.start()
        except (OSError, FileNotFoundError) as e:
            self.status = "error"
            self._notice("error", f"Could not start the Freefall engine: {e}")

    def _restart(self, brain: bool) -> None:
        """Apply new settings: a new engine session, and a new brain when the
        models or keys changed. Live ends; the person starts it again."""
        self._stop_mic()
        if self.live or self.live_pending:
            self._feed("system", "Live ended to apply the change.")
        self.live = self.live_pending = self.typing = False
        if self.overlay:
            self.overlay.live(False)
        with self._lock:
            if self.engine:
                self.engine.stop()
            if brain and self.brain:
                self.brain.stop()
            if brain or self.brain is None:
                self._start_brain()
            self._start_engine()
            self.confirm = None
        self._push()

    def _brain_exit(self, code: int, log: str) -> None:
        self.status = "error"
        last = log.strip().splitlines()[-1] if log.strip() else ""
        self._notice("error", f"The brain stopped (exit {code}). {last}".strip())
        self._push()

    # ------------------------------------------------------------ settings
    def apply(self, changes: dict) -> dict:
        """Change settings from the UI. Returns the new state."""
        with self._lock:
            old = self.settings
            merged = {**old.to_dict(), **changes}
            new = Settings.from_dict(merged)
            new.drive_consent = old.drive_consent and new.mode == "drive"
            new.validate()
            self.store.save(new)
            self.settings = new
            brain = (old.provider, old.decider, old.stt, old.stt_language) != (
                new.provider,
                new.decider,
                new.stt,
                new.stt_language,
            )
            engine = (old.mode, old.private_app, old.action_speed) != (new.mode, new.private_app, new.action_speed)
            live_change = (old.voice_mode, old.live_model) != (new.voice_mode, new.live_model)
        if new.instructions != old.instructions and self.engine:
            self.engine.memory(new.instructions)
        if live_change and (self.live or self.live_pending) and not (brain or engine):
            self.live_stop()
            if new.voice_mode == "live":
                self.live_start()
        if brain or engine:
            self._restart(brain=brain)
        else:
            self._push()
        return self.state()

    def set_mode(self, mode: str, consent: bool = False, private_app: str | None = None) -> dict:
        if mode not in MODES:
            raise ValueError(f"unknown mode {mode}")
        if mode == "drive" and not consent:
            self._notice("warn", "Drive mode needs your consent first.")
            return self.state()
        with self._lock:
            s = replace(self.settings, mode=mode, drive_consent=(mode == "drive" and consent))
            if private_app is not None:
                s.private_app = private_app.removesuffix(".exe").strip()
            s.validate()
            self.settings = s
            self.store.save(s)
        self._restart(brain=False)
        return self.state()

    def set_key(self, vendor: str, value: str) -> dict:
        if vendor not in KEY_ENV:
            raise ValueError(f"unknown key {vendor}")
        persisted = self.store.secrets.set(vendor, value)
        if value and not persisted:
            self._notice("warn", "Windows Credential Manager is unavailable: the key is kept until Freefall quits.")
        if vendor in self.settings.keys_needed():
            self._restart(brain=True)
        return self.state()

    # ------------------------------------------------------------ hotkeys
    def hotkey_down(self) -> None:
        """The talk shortcut went down: Live toggles, push to talk starts."""
        if self.settings.voice_mode == "live":
            self.toggle_live()
        else:
            self.talk_start()

    def hotkey_up(self) -> None:
        if self.settings.voice_mode != "live":
            self.talk_end()

    # ------------------------------------------------------------ live mode
    def toggle_live(self) -> None:
        if self.live or self.live_pending:
            self.live_stop()
        else:
            self.live_start()

    def live_start(self) -> None:
        if not self._can_act():
            return
        missing = [k for k in self.settings.keys_needed() if not self.store.secrets.have().get(k)]
        if missing:
            self._notice("error", f"Live needs your {missing[0].capitalize()} API key (Settings → API keys).")
            self._push()
            return
        if self.speaker:
            self.speaker.stop()
        self.live_pending = True
        self.typing = False
        self.status = "connecting"
        if self.engine:
            self.engine.live_start(self.settings.live_model)
        if self.overlay:
            self.overlay.status("Starting Live…", "thinking")
        self._push()

    def live_stop(self) -> None:
        self._stop_mic()
        was = self.live or self.live_pending
        self.live = self.live_pending = False
        self.typing = False
        if was and self.engine:
            self.engine.live_stop()
        self.status = "ready" if self.session_ready else self.status
        if self.overlay:
            self.overlay.status("", "idle")
            self.overlay.live(False)
        self._push()

    def toggle_typing(self) -> None:
        """Ctrl+D: switch between talking and typing while Live is on."""
        if not self.live:
            return
        self.typing = not self.typing
        if self.typing:
            self._stop_mic()
        else:
            self._start_live_mic()
        if self.overlay:
            self.overlay.status("Typing… (Ctrl+D to talk)" if self.typing else "Listening…", "idle" if self.typing else "listening")
        self._push()

    def _start_live_mic(self) -> None:
        engine = self.engine
        try:
            if self.mic_factory is None:
                raise RuntimeError("no microphone support in this build")
            self.mic = self.mic_factory(lambda pcm: engine and engine.audio(pcm))
            self.mic.start()
        except Exception as e:  # noqa: BLE001
            self._notice("error", f"Microphone: {e}")
            self.live_stop()

    # ------------------------------------------------------------ actions
    def send_text(self, text: str) -> bool:
        text = text.strip()
        if not text:
            return False
        if not self._can_act():
            return False
        self._feed("you", text)
        self.status = "working"
        ok = bool(self.engine and self.engine.text(text))
        self._push()
        return ok

    def talk_start(self) -> None:
        with self._lock:
            if self.talking:
                return
            if not self._can_act():
                return
            if self.speaker:
                self.speaker.stop()
            self.talking = True
            self.talk_started = time.monotonic()
            self.status = "listening"
            engine = self.engine
        try:
            if self.mic_factory is None:
                raise RuntimeError("no microphone support in this build")
            self.mic = self.mic_factory(lambda pcm: engine and engine.audio(pcm))
            self.mic.start()
        except Exception as e:  # noqa: BLE001 (any audio failure is shown, never fatal)
            self.talking = False
            self.status = "ready"
            self._notice("error", f"Microphone: {e}")
        if self.overlay:
            self.overlay.status("Listening…", "listening")
        self._push()

    def talk_end(self) -> None:
        with self._lock:
            if not self.talking:
                return
            self.talking = False
            held = time.monotonic() - self.talk_started
        self._stop_mic()
        if held < 0.25:
            # A tap, not a talk: nothing worth transcribing.
            self.status = "ready"
            if self.overlay:
                self.overlay.status("", "idle")
        else:
            if self.engine:
                self.engine.audio_end()
            self.status = "working"
            if self.overlay:
                self.overlay.status("Thinking…", "thinking")
        self._push()

    def stop(self) -> None:
        """Stop button / tray Stop: same as Esc twice. Ends Live too."""
        self._stop_mic()
        self.talking = False
        self.live = self.live_pending = self.typing = False
        if self.overlay:
            self.overlay.live(False)
            self.overlay.clear_drawings()
        if self.speaker:
            self.speaker.stop()
        if self.engine:
            self.engine.stop_task()
        self._push()

    def answer_confirm(self, confirm_id: str, approved: bool) -> None:
        with self._lock:
            if not self.confirm or self.confirm["id"] != confirm_id:
                return
            self.confirm = None
        if self.engine:
            self.engine.confirm(confirm_id, approved)
        self._feed("system", "Approved." if approved else "Denied.")
        self._push()

    def dismiss_notice(self) -> None:
        self.notice = None
        self._push()

    # ------------------------------------------------------------ engine events
    def _on_event(self, ev: dict) -> None:
        kind = ev.get("ev")
        o = self.overlay
        if kind == "connecting":
            self.status = "connecting"
        elif kind == "ready":
            self.session_ready = True
            self.status = "ready"
            if self.settings.instructions and self.engine:
                self.engine.memory(self.settings.instructions)
            if self.notice and self.notice.get("kind") == "error":
                self.notice = None
        elif kind == "label":
            self.label = ev.get("text") or ""
            if o and self.label:
                o.status(self.label, "thinking" if self.label.lower().startswith("think") else "working")
        elif kind == "say":
            text = ev.get("text") or ""
            self._feed("agent", text)
            if o:
                o.status(text, "say")
            if self.speaker and self.settings.speak_replies:
                self.speaker.say(text)
        elif kind == "commands":
            for line in ev.get("lines") or []:
                if not line.startswith(("say ", "done ", "note ", "task ")):
                    self._feed("action", line)
        elif kind == "point":
            if o and self.settings.show_companion:
                o.point(float(ev["x"]), float(ev["y"]), self.settings.mode)
        elif kind == "result":
            if not ev.get("ok"):
                err = ev.get("error") or "failed"
                self._feed("error", friendly_error(err))
        elif kind == "task":
            self.task = {"state": ev.get("state"), "title": ev.get("title")}
            state = ev.get("state")
            if state in ("done", "stopped", "failed", "dismissed"):
                self.status = "listening" if self.live else "ready"
                self.label = ""
                if o:
                    o.done()
                if state == "done":
                    self._feed("system", "Done.")
            else:
                self.status = "working"
        elif kind == "confirm":
            self.confirm = {
                "id": ev.get("id"),
                "summary": ev.get("summary") or "",
                "deadline": time.time() + float(ev.get("countdown_s") or 30),
            }
            if o:
                o.status("Needs your OK", "confirm")
        elif kind == "confirm_done":
            if self.confirm and self.confirm.get("id") == ev.get("id"):
                self.confirm = None
                if ev.get("timed_out"):
                    self._feed("system", "No answer in time, so I did not do it.")
        elif kind == "safety":
            pass
        elif kind == "live_state":
            if ev.get("on"):
                self.live, self.live_pending = True, False
                self.status = "listening"
                self._feed("system", "Live: just talk. Ctrl+D to type, Esc twice to stop.")
                self._start_live_mic()
                if o:
                    o.live(True)
                    o.status("Listening…", "listening")
            else:
                self._stop_mic()
                was = self.live or self.live_pending
                self.live = self.live_pending = self.typing = False
                if self.status in ("listening", "connecting"):
                    self.status = "ready"
                if ev.get("error"):
                    self._notice("error", f"Live stopped: {ev['error']}")
                elif was:
                    self._feed("system", "Live ended.")
                if o:
                    o.live(False)
                    o.status("", "idle")
        elif kind == "live_transcript":
            who = "you" if ev.get("role") == "user" else "agent"
            text = (ev.get("text") or "").strip()
            if text and not text.startswith("(utterance"):
                last = self.feed[-1] if self.feed else None
                if last and last["who"] == who and last.get("partial"):
                    last["text"], last["partial"] = text, not ev.get("final", True)
                else:
                    self.feed.append({"who": who, "text": text, "t": time.time(), "partial": not ev.get("final", True)})
                if who == "agent" and ev.get("final", True):
                    if o:
                        o.status(text, "say")
                    if self.speaker and self.settings.speak_replies:
                        self.speaker.say(text)
        elif kind == "live_activity":
            if ev.get("who") == "user" and ev.get("active"):
                self.status = "listening"
                if self.speaker:
                    self.speaker.stop()  # you talk, it stops talking
            elif ev.get("who") == "agent":
                self.status = "working" if ev.get("active") else ("listening" if self.live else "ready")
        elif kind == "timing":
            self.timing_ms = int(ev.get("first_action_ms") or 0)
        elif kind == "draw":
            if o and self.settings.show_companion:
                o.draw(ev.get("draw") or {})
        elif kind == "stopped":
            self.live = self.live_pending = self.typing = False
            self._stop_mic()
            self.status = "stopped"
            self.confirm = None
            self.label = ""
            self._feed("system", "Stopped. Nothing else will run.")
            if o:
                o.stopped()
        elif kind == "brain_error":
            msg = ev.get("message") or ev.get("code") or "error"
            self._feed("error", msg)
            if self.status in ("working", "listening"):
                self.status = "ready"
            if o:
                o.done()
        elif kind in ("error", "fatal"):
            self._notice("error", ev.get("message") or "engine error")
            if kind == "fatal":
                self.status = "error"
        elif kind == "engine_exit":
            self.status = "error"
            log = (ev.get("log") or "").strip().splitlines()
            self._notice("error", f"The engine stopped (exit {ev.get('code')}). {log[-1] if log else ''}".strip())
        self._push()

    # ------------------------------------------------------------ helpers
    def _can_act(self) -> bool:
        if self.confirm:
            self._notice("warn", "Answer the pending confirmation first.")
            return False
        if not self.session_ready:
            self._notice("warn", "Still connecting to the brain. Try again in a moment.")
            self._push()
            return False
        return True

    def _stop_mic(self) -> None:
        mic, self.mic = self.mic, None
        if mic is not None:
            try:
                mic.stop()
            except Exception:  # noqa: BLE001
                pass

    def _feed(self, who: str, text: str) -> None:
        self.feed.append({"who": who, "text": text, "t": time.time()})

    def _notice(self, kind: str, text: str) -> None:
        self.notice = {"kind": kind, "text": text, "t": time.time()}

    def _push(self) -> None:
        try:
            self.push_ui(self.state())
        except Exception:  # noqa: BLE001 (the UI may be closing)
            pass

    def state(self) -> dict:
        s = self.settings
        return {
            "status": self.status,
            "label": self.label,
            "talking": self.talking,
            "live": self.live,
            "live_pending": self.live_pending,
            "typing": self.typing,
            "timing_ms": self.timing_ms,
            "task": self.task,
            "confirm": self.confirm,
            "notice": self.notice,
            "feed": list(self.feed),
            "settings": s.to_dict(),
            "drive_consent": s.drive_consent,
            "keys": self.store.secrets.have(),
            "keys_persistent": self.store.secrets.persistent,
            "keys_missing": [k for k in s.keys_needed() if not self.store.secrets.have().get(k)],
        }


ERRORS = {
    "off_target": "That spot is outside the app you shared, so I did not touch it.",
    "off_target_app": "That would open a different app than the one you shared.",
    "stale_target": "The screen changed before I could act. Trying again helps.",
    "no_target_app": "Pick an app in Private mode to let me press buttons directly.",
    "mode_forbidden": "Not allowed in this mode.",
    "element_disabled": "That control is disabled.",
    "no_frame_mapping": "I lost track of the screen. Trying again helps.",
    "interrupted by the user": "You took over, so I stopped.",
    "stopped by the user": "Stopped.",
    "modifier": "You are holding a key (Shift, Ctrl, Alt or Win). Let go and try again.",
}


def friendly_error(err: str) -> str:
    for needle, text in ERRORS.items():
        if needle in err:
            return text
    return err.removeprefix("bad_command: ")
