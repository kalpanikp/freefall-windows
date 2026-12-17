"""Thin Windows API calls (ctypes). Importable anywhere; does nothing off
Windows so the rest of the app can be tested on any OS."""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path
from typing import Callable

WINDOWS = os.name == "nt"

if WINDOWS:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.GetAncestor.restype = wintypes.HWND
    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]

# Virtual-key codes for the talk shortcut presets.
VK = {"space": 0x20, "f8": 0x77, "f9": 0x78, "d": 0x44}
MOD = {"alt": 0x0001, "ctrl": 0x0002, "shift": 0x0004, "win": 0x0008}
MOD_NOREPEAT = 0x4000
VK_MOD = {"ctrl": 0x11, "shift": 0x10, "alt": 0x12}
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012


def parse_hotkey(spec: str) -> tuple[int, int, list[int]]:
    """'ctrl+shift+space' -> (modifiers, vk, [vk of every key to watch for release])."""
    parts = [p.strip().lower() for p in spec.split("+") if p.strip()]
    if not parts or parts[-1] not in VK:
        raise ValueError(f"unsupported shortcut {spec!r}")
    mods = 0
    watch = []
    for p in parts[:-1]:
        if p not in MOD:
            raise ValueError(f"unsupported modifier {p!r}")
        mods |= MOD[p]
        if p in VK_MOD:
            watch.append(VK_MOD[p])
    vk = VK[parts[-1]]
    return mods, vk, [vk, *watch]


def pretty_hotkey(spec: str) -> str:
    return "+".join(p.capitalize() if len(p) > 2 else p.upper() for p in spec.split("+"))


def dpi_aware() -> None:
    """Per-monitor DPI aware (v2): screen coordinates are physical pixels,
    matching the engine's."""
    if not WINDOWS:
        return
    try:
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:  # noqa: BLE001
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:  # noqa: BLE001
            pass


class PushToTalk:
    """Hold the shortcut to talk. RegisterHotKey reports the press (and keeps
    the keys from reaching the app in front); release is seen by polling the
    keys, since Windows sends no hotkey-up."""

    def __init__(self, spec: str, on_down: Callable[[], None], on_up: Callable[[], None] | None = None):
        self.spec = spec
        self.on_down = on_down
        self.on_up = on_up
        self._thread: threading.Thread | None = None
        self._tid = 0
        self.error = ""

    def start(self) -> bool:
        if not WINDOWS:
            self.error = "push to talk needs Windows"
            return False
        ready = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(ready,), daemon=True, name="ptt")
        self._thread.start()
        ready.wait(2)
        return not self.error

    def _run(self, ready: threading.Event) -> None:
        mods, vk, watch = parse_hotkey(self.spec)
        self._tid = kernel32.GetCurrentThreadId()
        if not user32.RegisterHotKey(None, 1, mods | MOD_NOREPEAT, vk):
            self.error = f"{pretty_hotkey(self.spec)} is taken by another app. Pick another shortcut in Settings."
            ready.set()
            return
        ready.set()
        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY:
                    self.on_down()
                    # Held: wait for any key of the combo to come up.
                    while all(user32.GetAsyncKeyState(k) & 0x8000 for k in watch):
                        time.sleep(0.015)
                    if self.on_up:
                        self.on_up()
        finally:
            user32.UnregisterHotKey(None, 1)

    def stop(self) -> None:
        if WINDOWS and self._tid:
            user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
            self._tid = 0


def exclude_from_capture(hwnd: int) -> bool:
    """Keep a window of ours (overlay, popover) out of screen capture, so the
    model never sees Freefall's own UI. Windows 10 2004 and later."""
    if not WINDOWS or not hwnd:
        return False
    WDA_EXCLUDEFROMCAPTURE = 0x11
    return bool(user32.SetWindowDisplayAffinity(wintypes.HWND(hwnd), WDA_EXCLUDEFROMCAPTURE))


def make_click_through(hwnd: int) -> None:
    """Layered, transparent to the mouse, never activated, not in Alt+Tab."""
    if not WINDOWS or not hwnd:
        return
    GWL_EXSTYLE = -20
    WS_EX_LAYERED, WS_EX_TRANSPARENT = 0x80000, 0x20
    WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE, WS_EX_TOPMOST = 0x80, 0x08000000, 0x8
    get = user32.GetWindowLongPtrW if hasattr(user32, "GetWindowLongPtrW") else user32.GetWindowLongW
    put = user32.SetWindowLongPtrW if hasattr(user32, "SetWindowLongPtrW") else user32.SetWindowLongW
    get.restype = ctypes.c_ssize_t
    get.argtypes = [wintypes.HWND, ctypes.c_int]
    put.restype = ctypes.c_ssize_t
    put.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    style = get(hwnd, GWL_EXSTYLE)
    put(hwnd, GWL_EXSTYLE, style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_TOPMOST)


def virtual_screen() -> tuple[int, int, int, int]:
    """x, y, w, h of all monitors together, physical pixels."""
    if not WINDOWS:
        return 0, 0, 1920, 1080
    g = user32.GetSystemMetrics
    return g(76), g(77), g(78), g(79)


def work_area() -> tuple[int, int, int, int]:
    """Primary monitor minus the taskbar: left, top, right, bottom."""
    if not WINDOWS:
        return 0, 0, 1920, 1040
    r = wintypes.RECT()
    user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0)  # SPI_GETWORKAREA
    return r.left, r.top, r.right, r.bottom


def running_apps() -> list[dict]:
    """Visible top-level windows with their executable name, for Private mode."""
    if not WINDOWS:
        return []
    out: dict[str, dict] = {}
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    own = os.getpid()

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        if n == 0:
            return True
        title = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, title, n + 1)
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == own:
            return True
        h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not h:
            return True
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(1024)
            if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                exe = Path(buf.value).stem
                if exe.lower() not in SKIP_APPS and exe.lower() not in out:
                    out[exe.lower()] = {"name": exe, "title": title.value[:80]}
        finally:
            kernel32.CloseHandle(h)
        return True

    user32.EnumWindows(each, 0)
    return sorted(out.values(), key=lambda a: a["name"].lower())


SKIP_APPS = {"explorer", "textinputhost", "applicationframehost", "shellexperiencehost", "searchhost",
             "startmenuexperiencehost", "systemsettings", "lockapp", "freefall", "freefall-windows"}


RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def set_autostart(enabled: bool) -> None:
    if not WINDOWS:
        return
    import winreg  # noqa: PLC0415

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if enabled:
            cmd = f'"{sys.executable}" --minimized' if getattr(sys, "frozen", False) else f'"{sys.executable}" -m freefall_win --minimized'
            winreg.SetValueEx(k, "Freefall", 0, winreg.REG_SZ, cmd)
        else:
            try:
                winreg.DeleteValue(k, "Freefall")
            except FileNotFoundError:
                pass


def single_instance(name: str = "Local\\FreefallForWindows") -> bool:
    """False when another Freefall is already running."""
    if not WINDOWS:
        return True
    kernel32.CreateMutexW(None, False, name)
    return ctypes.get_last_error() != 183  # ERROR_ALREADY_EXISTS


def message(text: str, title: str = "Freefall", error: bool = False) -> None:
    """A plain Windows message box (works even when the window can't open)."""
    if not WINDOWS:
        print(text)
        return
    MB_ICONERROR, MB_ICONINFORMATION, MB_SETFOREGROUND = 0x10, 0x40, 0x10000
    user32.MessageBoxW(None, text, title, (MB_ICONERROR if error else MB_ICONINFORMATION) | MB_SETFOREGROUND)
