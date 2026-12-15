"""The on-screen companion: a dot that flies to where the agent is about to
act, and a status pill at the bottom of the screen.

A borderless, topmost, click-through tkinter window over every monitor. It
is kept out of screen capture, so the model never sees it, and it never takes
focus or a click. Runs on its own thread; other threads only queue calls.
"""

from __future__ import annotations

import queue
import threading
import time

from . import winsys

KEY = "#010203"  # transparent color key
MODE_COLOR = {
    "dry-run": "#8b7cf6",  # plans only
    "guide": "#f5c542",  # points, never acts
    "background": "#2dd4bf",  # acts inside one app
    "drive": "#fb7a3c",  # real mouse and keyboard
}
PILL = {"listening": "#ef4444", "thinking": "#8b7cf6", "working": "#2dd4bf", "say": "#e5e7eb",
        "confirm": "#f59e0b", "stopped": "#ef4444", "idle": "#9ca3af"}


class Overlay:
    def __init__(self):
        self.q: queue.Queue = queue.Queue()
        self.ok = False
        self._t = threading.Thread(target=self._run, daemon=True, name="overlay")
        self._t.start()

    # ---- called from any thread
    def point(self, x: float, y: float, mode: str) -> None:
        self.q.put(("point", x, y, mode))

    def status(self, text: str, kind: str) -> None:
        self.q.put(("status", text, kind))

    def done(self) -> None:
        self.q.put(("done",))

    def stopped(self) -> None:
        self.q.put(("status", "Stopped", "stopped"))
        self.q.put(("done",))

    def close(self) -> None:
        self.q.put(("quit",))

    # ---- overlay thread
    def _run(self) -> None:
        try:
            import tkinter as tk  # noqa: PLC0415
        except ImportError:
            return
        try:
            root = tk.Tk()
        except Exception:  # noqa: BLE001 (no display)
            return
        self.ok = True
        vx, vy, vw, vh = winsys.virtual_screen()
        self.origin = (vx, vy)
        root.overrideredirect(True)
        root.geometry(f"{vw}x{vh}+{vx}+{vy}")
        root.configure(bg=KEY)
        try:
            root.attributes("-transparentcolor", KEY)
        except tk.TclError:
            pass
        root.attributes("-topmost", True)
        c = tk.Canvas(root, bg=KEY, highlightthickness=0, width=vw, height=vh)
        c.pack(fill="both", expand=True)
        root.update_idletasks()
        if winsys.WINDOWS:
            hwnd = winsys.user32.GetAncestor(root.winfo_id(), 2)  # GA_ROOT
            winsys.make_click_through(hwnd)
            winsys.exclude_from_capture(hwnd)

        self.c = c
        self.root = root
        self.pos = None  # (x, y) canvas coords, current
        self.anim = None  # (from, to, t0, dur)
        self.color = MODE_COLOR["dry-run"]
        self.mode = "dry-run"
        self.last_point = 0.0
        self.pill_until = 0.0
        self.items: dict[str, int] = {}
        self._build()
        self._hide_companion()
        self._hide_pill()
        self._tick()
        root.mainloop()

    def _build(self) -> None:
        c = self.c
        self.items["halo"] = c.create_oval(0, 0, 0, 0, outline=self.color, width=3)
        self.items["dot"] = c.create_oval(0, 0, 0, 0, fill=self.color, outline="#ffffff", width=2)
        self.items["tag_bg"] = c.create_rectangle(0, 0, 0, 0, fill="#111318", outline="")
        self.items["tag"] = c.create_text(0, 0, text="", fill="#ffffff", font=("Segoe UI", 9, "bold"), anchor="w")
        self.items["pill_bg"] = c.create_polygon(0, 0, 0, 0, smooth=True, fill="#111318", outline="")
        self.items["pill_dot"] = c.create_oval(0, 0, 0, 0, fill="#ef4444", outline="")
        self.items["pill"] = c.create_text(0, 0, text="", fill="#f3f4f6", font=("Segoe UI", 11), anchor="w")

    def _tick(self) -> None:
        try:
            while True:
                msg = self.q.get_nowait()
                self._handle(msg)
        except queue.Empty:
            pass
        now = time.monotonic()
        if self.anim:
            (x0, y0), (x1, y1), t0, dur = self.anim
            k = min(1.0, (now - t0) / dur)
            e = 1 - (1 - k) ** 3  # ease out
            self.pos = (x0 + (x1 - x0) * e, y0 + (y1 - y0) * e)
            self._draw_companion(pulse=k)
            if k >= 1:
                self.anim = None
        elif self.pos and now - self.last_point > 6:
            self._hide_companion()
            self.pos = None
        if self.pill_until and now > self.pill_until:
            self._hide_pill()
            self.pill_until = 0.0
        self.root.after(16, self._tick)

    def _handle(self, msg) -> None:
        kind = msg[0]
        if kind == "quit":
            self.root.destroy()
            return
        if kind == "point":
            _, x, y, mode = msg
            to = (x - self.origin[0], y - self.origin[1])
            self.mode = mode
            self.color = MODE_COLOR.get(mode, MODE_COLOR["dry-run"])
            start = self.pos or (to[0] - 60, to[1] + 60)
            dist = ((to[0] - start[0]) ** 2 + (to[1] - start[1]) ** 2) ** 0.5
            self.anim = (start, to, time.monotonic(), min(0.45, 0.12 + dist / 4000))
            self.last_point = time.monotonic()
            self.pos = start
            for k in ("halo", "dot"):
                self.c.itemconfigure(self.items[k], state="normal")
            self.c.itemconfigure(self.items["halo"], outline=self.color)
            self.c.itemconfigure(self.items["dot"], fill=self.color)
            label = {"dry-run": "would click here", "guide": "here", "background": "", "drive": ""}.get(mode, "")
            self.c.itemconfigure(self.items["tag"], text=label)
        elif kind == "status":
            _, text, k = msg
            if not text:
                self._hide_pill()
                return
            self._show_pill(text, k)
        elif kind == "done":
            self.pill_until = time.monotonic() + 2.5
            self.last_point = min(self.last_point, time.monotonic() - 4)

    def _draw_companion(self, pulse: float) -> None:
        if not self.pos:
            return
        x, y = self.pos
        r = 9
        h = 16 + 10 * (1 - pulse)
        c = self.c
        c.coords(self.items["dot"], x - r, y - r, x + r, y + r)
        c.coords(self.items["halo"], x - h, y - h, x + h, y + h)
        tag = c.itemcget(self.items["tag"], "text")
        if tag:
            c.coords(self.items["tag"], x + 22, y + 20)
            bx = c.bbox(self.items["tag"])
            if bx:
                c.coords(self.items["tag_bg"], bx[0] - 7, bx[1] - 4, bx[2] + 7, bx[3] + 4)
            c.itemconfigure(self.items["tag_bg"], state="normal")
            c.itemconfigure(self.items["tag"], state="normal")
        else:
            c.itemconfigure(self.items["tag_bg"], state="hidden")
            c.itemconfigure(self.items["tag"], state="hidden")
        c.tag_raise(self.items["halo"])
        c.tag_raise(self.items["dot"])

    def _hide_companion(self) -> None:
        for k in ("halo", "dot", "tag", "tag_bg"):
            self.c.itemconfigure(self.items[k], state="hidden")

    def _show_pill(self, text: str, kind: str) -> None:
        c = self.c
        text = text if len(text) <= 110 else text[:107] + "…"
        left, top, right, bottom = winsys.work_area()
        cx = (left + right) / 2 - self.origin[0]
        y = bottom - self.origin[1] - 46
        c.itemconfigure(self.items["pill"], text=text, state="normal")
        c.coords(self.items["pill"], 0, y)
        bx = c.bbox(self.items["pill"])
        w = (bx[2] - bx[0]) if bx else 100
        x0 = cx - (w + 34) / 2
        c.coords(self.items["pill"], x0 + 30, y)
        x1, h = x0 + w + 46, 20
        c.coords(self.items["pill_bg"], *rounded(x0, y - h, x1, y + h, 20))
        c.coords(self.items["pill_dot"], x0 + 13, y - 5, x0 + 23, y + 5)
        c.itemconfigure(self.items["pill_dot"], fill=PILL.get(kind, "#9ca3af"), state="normal")
        c.itemconfigure(self.items["pill_bg"], state="normal")
        c.tag_raise(self.items["pill_bg"])
        c.tag_raise(self.items["pill_dot"])
        c.tag_raise(self.items["pill"])
        # A reply stays up long enough to read; working states stay until the
        # next status or the end of the task.
        hold = {"say": 12.0, "stopped": 2.5}.get(kind)
        self.pill_until = time.monotonic() + hold if hold else 0.0

    def _hide_pill(self) -> None:
        for k in ("pill", "pill_bg", "pill_dot"):
            self.c.itemconfigure(self.items[k], state="hidden")


def rounded(x0, y0, x1, y1, r):
    """Points of a rounded rectangle for a smooth polygon."""
    return [x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1,
            x1 - r, y1, x0 + r, y1, x0, y1, x0, y1 - r, x0, y0 + r, x0, y0]


class NoOverlay:
    def point(self, *a): ...
    def status(self, *a): ...
    def done(self): ...
    def stopped(self): ...
    def close(self): ...
