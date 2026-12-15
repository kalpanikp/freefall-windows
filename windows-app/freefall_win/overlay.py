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

    def draw(self, d: dict) -> None:
        self.q.put(("draw", d))

    def clear_drawings(self) -> None:
        self.q.put(("draw", {"shape": "clear"}))

    def live(self, on: bool) -> None:
        self.q.put(("live", on))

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
        self.drawings: list[dict] = []  # {"id", "items", "t", "keep"}
        self.esc_down = False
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
        self.items["live_bg"] = c.create_polygon(0, 0, 0, 0, smooth=True, fill="#111318", outline="")
        self.items["live_dot"] = c.create_oval(0, 0, 0, 0, fill="#ef4444", outline="")
        self.items["live"] = c.create_text(0, 0, text="Live  ·  Ctrl+D to type  ·  Esc twice to stop",
                                           fill="#f3f4f6", font=("Segoe UI", 9, "bold"), anchor="w")
        for k in ("live_bg", "live_dot", "live"):
            c.itemconfigure(self.items[k], state="hidden")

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
        self._age_drawings(now)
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
        elif kind == "draw":
            try:
                self._draw(msg[1])
            except Exception:  # noqa: BLE001 (a bad drawing never takes the overlay down)
                pass
        elif kind == "live":
            self._show_live(msg[1])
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


    # ------------------------------------------------------------ drawings
    def _draw(self, d: dict) -> None:
        shape = d.get("shape")
        if shape == "clear":
            self._erase(lambda _: True)
            return
        if shape == "erase":
            if d.get("id"):
                self._erase(lambda x: x["id"] == d["id"])
            elif len(d.get("pts") or []) == 2:
                (x0, y0), (x1, y1) = [self._local(p) for p in d["pts"]]
                self._erase(lambda x: x["box"] and x0 <= x["box"][0] <= x1 and y0 <= x["box"][1] <= y1)
            return
        if d.get("id"):
            self._erase(lambda x: x["id"] == d["id"])  # same id replaces
        c = self.c
        col = DRAW_COLORS.get(d.get("color") or "", d.get("color") or DRAW_DEFAULT)
        if col.startswith("#") and len(col) == 9:
            col = col[:7]  # tk has no alpha
        w = float(d.get("width") or 3)
        pts = [self._local(p) for p in d.get("pts") or []]
        text = d.get("text")
        items: list[int] = []
        anchor = pts[0] if pts else None
        if shape in ("box", "ellipse") and len(pts) == 2:
            (x0, y0), (x1, y1) = pts
            make = c.create_rectangle if shape == "box" else c.create_oval
            items.append(make(x0 - 3, y0 - 3, x1 + 3, y1 + 3, outline=col, width=w))
            anchor = (x0, y0 - 26)
        elif shape == "circle" and pts:
            (x, y), r = pts[0], float(d.get("r") or 20)
            items.append(c.create_oval(x - r, y - r, x + r, y + r, outline=col, width=w))
            anchor = (x + r + 8, y - r)
        elif shape in ("line", "arrow") and len(pts) == 2:
            (x0, y0), (x1, y1) = pts
            if shape == "arrow" and not d.get("straight"):
                mx, my = (x0 + x1) / 2, (y0 + y1) / 2
                nx, ny = -(y1 - y0) * 0.18, (x1 - x0) * 0.18  # bow to one side
                coords = [x0, y0, mx + nx, my + ny, x1, y1]
                items.append(c.create_line(*coords, fill=col, width=w, smooth=True, arrow="last",
                                           arrowshape=(16, 18, 6), capstyle="round"))
            else:
                items.append(c.create_line(x0, y0, x1, y1, fill=col, width=w,
                                           arrow="last" if shape == "arrow" else None, arrowshape=(16, 18, 6)))
            anchor = (x0 + 6, y0 + 6)
        elif shape in ("stroke", "pen", "marker") and len(pts) >= 2:
            flat = [v for p in pts for v in p]
            if shape == "marker":
                items.append(c.create_line(*flat, fill=DRAW_COLORS.get(d.get("color") or "", "#fde047"),
                                           width=max(w, 14), smooth=True, capstyle="round", joinstyle="round"))
            else:
                items.append(c.create_line(*flat, fill=col, width=w, smooth=True, capstyle="round", joinstyle="round"))
            anchor = pts[-1]
        elif shape == "step" and pts:
            x, y = pts[0]
            items.append(c.create_oval(x - 14, y - 14, x + 14, y + 14, fill=col, outline="#ffffff", width=2))
            items.append(c.create_text(x, y, text=str(d.get("k") or ""), fill="#ffffff", font=("Segoe UI", 11, "bold")))
            anchor = (x + 20, y - 12)
        elif shape in ("card", "answer"):
            if not pts:
                left, top, right, bottom = winsys.work_area()
                anchor = (right - self.origin[0] - 460, top - self.origin[1] + 40)
            items += self._card(anchor, plain(text or ""), 420 if shape == "answer" else 320, col)
            text = None
        elif shape in ("label", "text") and pts:
            pass  # the text below is the whole drawing
        else:
            return
        if text and anchor:
            items += self._label(anchor, text, col)
        box = None
        if pts:
            xs, ys = [p[0] for p in pts], [p[1] for p in pts]
            box = (min(xs), min(ys), max(xs), max(ys))
        self.drawings.append({"id": d.get("id"), "items": items, "t": time.monotonic(),
                              "keep": bool(d.get("keep")), "box": box})
        # At most 24 on screen and 8 kept: the oldest go first.
        while len(self.drawings) > 24:
            self._remove(next((x for x in self.drawings if not x["keep"]), self.drawings[0]))
        kept = [x for x in self.drawings if x["keep"]]
        while len(kept) > 8:
            self._remove(kept.pop(0))

    def _label(self, at, text: str, col: str) -> list[int]:
        c = self.c
        t = c.create_text(at[0] + 10, at[1] + 4, text=text[:120], fill="#ffffff", font=("Segoe UI", 10, "bold"), anchor="nw")
        bx = c.bbox(t)
        bg = c.create_polygon(*rounded(bx[0] - 8, bx[1] - 5, bx[2] + 8, bx[3] + 5, 8), smooth=True, fill=col, outline="")
        c.tag_raise(t)
        return [bg, t]

    def _card(self, at, text: str, width: int, col: str) -> list[int]:
        c = self.c
        t = c.create_text(at[0] + 16, at[1] + 14, text=text[:4000], fill="#f3f4f6", font=("Segoe UI", 11),
                          anchor="nw", width=width - 32)
        bx = c.bbox(t)
        bg = c.create_polygon(*rounded(at[0], at[1], at[0] + width, bx[3] + 14, 14), smooth=True, fill="#15171d", outline=col, width=2)
        c.tag_raise(t)
        return [bg, t]

    def _local(self, p):
        return (float(p[0]) - self.origin[0], float(p[1]) - self.origin[1])

    def _erase(self, pred) -> None:
        for x in [x for x in self.drawings if pred(x)]:
            self._remove(x)

    def _remove(self, x: dict) -> None:
        for i in x["items"]:
            self.c.delete(i)
        if x in self.drawings:
            self.drawings.remove(x)

    def _age_drawings(self, now: float) -> None:
        if not self.drawings:
            self.esc_down = False
            return
        for x in [x for x in self.drawings if not x["keep"] and now - x["t"] > 6.0]:
            self._remove(x)
        # One Esc clears every drawing (Esc twice still stops everything).
        if winsys.WINDOWS:
            down = bool(winsys.user32.GetAsyncKeyState(0x1B) & 0x8000)
            if down and not self.esc_down:
                self._erase(lambda _: True)
            self.esc_down = down

    def _show_live(self, on: bool) -> None:
        c = self.c
        keys = ("live_bg", "live_dot", "live")
        if not on:
            for k in keys:
                c.itemconfigure(self.items[k], state="hidden")
            return
        left, top, right, bottom = winsys.work_area()
        cx = (left + right) / 2 - self.origin[0]
        y = top - self.origin[1] + 22
        c.itemconfigure(self.items["live"], state="normal")
        c.coords(self.items["live"], 0, y)
        bx = c.bbox(self.items["live"])
        w = bx[2] - bx[0]
        x0 = cx - (w + 40) / 2
        c.coords(self.items["live"], x0 + 28, y)
        c.coords(self.items["live_bg"], *rounded(x0, y - 14, x0 + w + 40, y + 14, 14))
        c.coords(self.items["live_dot"], x0 + 11, y - 5, x0 + 21, y + 5)
        for k in keys:
            c.itemconfigure(self.items[k], state="normal")
            c.tag_raise(self.items[k])


DRAW_DEFAULT = "#ff5a5f"
DRAW_COLORS = {
    "red": "#ef4444", "orange": "#f97316", "yellow": "#facc15", "green": "#22c55e", "mint": "#34d399",
    "teal": "#14b8a6", "cyan": "#06b6d4", "blue": "#3b82f6", "indigo": "#6366f1", "purple": "#a855f7",
    "pink": "#ec4899", "brown": "#a16207", "gray": "#9ca3af", "grey": "#9ca3af", "white": "#ffffff", "black": "#111111",
}


def plain(md: str) -> str:
    """Markdown to plain text for the answer card (tk draws no markup)."""
    import re  # noqa: PLC0415

    t = re.sub(r"\*\*(.+?)\*\*|__(.+?)__", lambda m: m.group(1) or m.group(2), md)
    t = re.sub(r"`([^`]+)`", r"\1", t)
    t = re.sub(r"^#{1,6}\s*", "", t, flags=re.M)
    t = re.sub(r"^\s*[-*]\s+", "• ", t, flags=re.M)
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)
    return t.strip()


def rounded(x0, y0, x1, y1, r):
    """Points of a rounded rectangle for a smooth polygon."""
    return [x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1,
            x1 - r, y1, x0 + r, y1, x0, y1, x0, y1 - r, x0, y0 + r, x0, y0]


class NoOverlay:
    def draw(self, *a): ...
    def clear_drawings(self): ...
    def live(self, *a): ...
    def point(self, *a): ...
    def status(self, *a): ...
    def done(self): ...
    def stopped(self): ...
    def close(self): ...
