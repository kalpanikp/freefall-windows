"""Freefall for Windows: tray app, window, push to talk, companion.

Threads: pywebview owns the main thread (WebView2 window). The tray icon,
the push-to-talk hotkey, the overlay, the speaker, the microphone and the
two child processes each have their own. The Controller is the only place
state changes.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

from . import winsys
from .audio import Mic, Speaker, mic_test
from .controller import Controller
from .overlay import NoOverlay, Overlay
from .procs import self_command
from .settings import ACTION_SPEEDS, DECIDERS, HOTKEYS, LIVE_MODELS, MODELS, SPEECH, Store, frozen, log_dir

UI = Path(getattr(sys, "_MEIPASS", Path(__file__).parent)) / ("freefall_win/ui" if frozen() else "ui")
W, H = 400, 660


class Bridge:
    """Pushes state to the window, coalesced to at most ~25 renders a second."""

    def __init__(self):
        self.window = None
        self._pending: dict | None = None
        self._lock = threading.Lock()
        self._wake = threading.Event()
        threading.Thread(target=self._loop, daemon=True, name="ui-push").start()

    def push(self, state: dict) -> None:
        with self._lock:
            self._pending = state
        self._wake.set()

    def _loop(self) -> None:
        while True:
            self._wake.wait()
            self._wake.clear()
            with self._lock:
                state, self._pending = self._pending, None
            if state is not None and self.window is not None:
                try:
                    self.window.evaluate_js(f"window.ff && ff.update({json.dumps(state)})")
                except Exception:  # noqa: BLE001 (window closing or not loaded yet)
                    pass
            time.sleep(0.04)

    def js(self, code: str) -> None:
        if self.window is not None:
            try:
                self.window.evaluate_js(code)
            except Exception:  # noqa: BLE001
                pass


class Api:
    """What the page can call (window.pywebview.api.*). Every method returns
    plain JSON values."""

    def __init__(self, app: "App"):
        self._app = app

    @property
    def _c(self) -> Controller:
        return self._app.controller

    def state(self):
        return self._c.state()

    def options(self):
        return {"models": MODELS, "deciders": DECIDERS, "speech": SPEECH, "hotkeys": HOTKEYS,
                "live_models": LIVE_MODELS, "action_speeds": ACTION_SPEEDS}

    def send_text(self, text):
        return self._c.send_text(str(text))

    def toggle_live(self):
        self._c.toggle_live()

    def toggle_typing(self):
        self._c.toggle_typing()

    def talk_start(self):
        self._c.talk_start()

    def talk_end(self):
        self._c.talk_end()

    def stop(self):
        self._c.stop()

    def confirm(self, confirm_id, approved):
        self._c.answer_confirm(str(confirm_id), bool(approved))

    def set_mode(self, mode, consent=False, private_app=None):
        return self._c.set_mode(str(mode), bool(consent), private_app)

    def apply(self, changes):
        old = self._c.settings
        state = self._c.apply(dict(changes))
        new = self._c.settings
        if new.hotkey != old.hotkey:
            self._app.restart_hotkey()
        if new.start_with_windows != old.start_with_windows:
            try:
                winsys.set_autostart(new.start_with_windows)
            except OSError as e:
                self._c._notice("error", f"Start with Windows: {e}")
        return state

    def set_key(self, vendor, value):
        return self._c.set_key(str(vendor), str(value))

    def dismiss_notice(self):
        self._c.dismiss_notice()

    def apps(self):
        return winsys.running_apps()

    def mic_test(self):
        return mic_test(2.0)

    def install_speech(self, model):
        try:
            r = subprocess.run(
                self_command("--speech-model", "install", str(model)),
                capture_output=True, text=True, timeout=1800,
                creationflags=0x08000000 if os.name == "nt" else 0,
            )
        except (OSError, subprocess.TimeoutExpired) as e:
            return {"ok": False, "error": str(e)}
        if r.returncode == 0:
            self._c.apply({})  # restart nothing; refresh state
            return {"ok": True}
        lines = (r.stderr or r.stdout or "").strip().splitlines()
        return {"ok": False, "error": lines[-1] if lines else f"exit {r.returncode}"}

    def open_logs(self):
        if os.name == "nt":
            os.startfile(log_dir())  # noqa: S606

    def open_url(self, url):
        if str(url).startswith("https://"):
            webbrowser.open(url)

    def hide(self):
        self._app.hide()


class App:
    def __init__(self, minimized: bool):
        self.minimized = minimized
        self.bridge = Bridge()
        self.store = Store()
        self.overlay = Overlay() if winsys.WINDOWS else NoOverlay()
        self.speaker = Speaker() if winsys.WINDOWS else None
        self.controller = Controller(
            self.store,
            push=self._on_state,
            overlay=self.overlay,
            speaker=self.speaker,
            mic_factory=Mic,
        )
        self.ptt: winsys.PushToTalk | None = None
        self.typing_key: winsys.PushToTalk | None = None
        self.tray = None
        self.window = None
        self.quitting = False

    # ---- state and hotkeys
    def _on_state(self, state: dict) -> None:
        self.bridge.push(state)
        # Ctrl+D belongs to Freefall only while Live is on.
        live = bool(state.get("live"))
        if live and self.typing_key is None:
            self.typing_key = winsys.PushToTalk("ctrl+d", self._typing_toggled)
            if not self.typing_key.start():
                self.typing_key = None
        elif not live and self.typing_key is not None:
            self.typing_key.stop()
            self.typing_key = None

    def _typing_toggled(self) -> None:
        self.controller.toggle_typing()
        if self.controller.typing:
            self.show()  # typing goes into the window's box

    def restart_hotkey(self) -> None:
        if self.ptt:
            self.ptt.stop()
        c = self.controller
        self.ptt = winsys.PushToTalk(c.settings.hotkey, c.hotkey_down, c.hotkey_up)
        if not self.ptt.start() and winsys.WINDOWS:
            c._notice("error", self.ptt.error)
            c._push()

    # ---- window
    def show(self) -> None:
        if self.window is None:
            return
        # No manual placement: with display scaling (125-150%) raw pixel
        # positions put the window off-screen. Windows centres it.
        self.window.show()
        self.window.restore()
        try:
            # Bring it in front of whatever has focus, then let go of on-top.
            self.window.on_top = True
            self.window.on_top = False
        except Exception:  # noqa: BLE001
            pass
        self.bridge.js("window.ff && ff.shown && ff.shown()")

    def hide(self) -> None:
        if self.window is not None:
            self.window.hide()

    def _on_closing(self):
        if self.quitting:
            return True
        self.hide()  # the window's X hides to the tray; Quit is in the tray menu
        return False

    def _on_shown(self):
        # Keep Freefall's own window out of the model's screen frames.
        try:
            hwnd = int(self.window.native.Handle.ToInt64())
            winsys.exclude_from_capture(hwnd)
        except Exception:  # noqa: BLE001
            pass

    # ---- tray
    def _tray(self) -> None:
        try:
            import pystray  # noqa: PLC0415
            from PIL import Image  # noqa: PLC0415
        except ImportError:
            return
        icon_path = UI.parent / "assets" / "icon.png" if not frozen() else Path(sys._MEIPASS) / "assets" / "icon.png"
        if not icon_path.exists():
            icon_path = Path(__file__).resolve().parents[1] / "assets" / "icon.png"
        image = Image.open(icon_path)
        c = self.controller

        def mode_item(mode, label):
            def act(icon, item):
                if mode == "drive":
                    self.show()
                    self.bridge.js("document.querySelector('[data-mode=drive]').click()")
                else:
                    c.set_mode(mode)
            return pystray.MenuItem(label, act, checked=lambda item: c.settings.mode == mode, radio=True)

        menu = pystray.Menu(
            pystray.MenuItem("Open Freefall", lambda: self.show(), default=True),
            pystray.MenuItem(lambda item: "Stop Live" if c.live else "Start Live", lambda: c.toggle_live()),
            pystray.MenuItem("Stop everything", lambda: c.stop()),
            pystray.Menu.SEPARATOR,
            mode_item("dry-run", "Dry run (plans only)"),
            mode_item("guide", "Guide (points, never acts)"),
            mode_item("background", "Background (one app)"),
            mode_item("drive", "Drive (mouse and keyboard)…"),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit Freefall", lambda: self.quit()),
        )
        self.tray = pystray.Icon("Freefall", image, "Freefall", menu)
        self.tray.run_detached()

    def quit(self) -> None:
        self.quitting = True
        try:
            self.controller.shutdown()
        finally:
            if self.ptt:
                self.ptt.stop()
            if self.typing_key:
                self.typing_key.stop()
            self.overlay.close()
            if self.tray:
                self.tray.stop()
            if self.window:
                self.window.destroy()

    # ---- run
    def run(self) -> None:
        import webview  # noqa: PLC0415

        self.window = webview.create_window(
            "Freefall",
            url=str(UI / "index.html"),
            js_api=Api(self),
            width=W,
            height=H,
            min_size=(360, 520),
            hidden=self.minimized and self.store.load().onboarded,
            background_color="#0d0e12",
            on_top=False,
        )
        self.bridge.window = self.window
        self.window.events.closing += self._on_closing
        self.window.events.shown += self._on_shown

        def started():
            self._tray()
            self.controller.start()
            self.restart_hotkey()

        webview.start(started, private_mode=False, storage_path=str(log_dir().parent / "webview"))
        # The window closed for good (Quit): make sure everything stops.
        if not self.quitting:
            self.quit()


def main(argv: list[str]) -> int:
    winsys.dpi_aware()
    if not winsys.single_instance():
        winsys.message(
            "Freefall is already running.\n\nLook for the drop icon in the system tray "
            "(click ^ at the bottom right of the taskbar), or press Ctrl+Space to start Live.",
        )
        return 0
    App(minimized="--minimized" in argv).run()
    return 0
