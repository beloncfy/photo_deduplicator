"""
windows.py - window sizes that fit every screen, and a scroll area for their contents.

CustomTkinter sizes windows in "units" that Windows display scaling (125 %, 150 % ...) multiplies,
while positions and screen sizes are in real pixels. fit() converts between the two and keeps a
window inside the visible part of the monitor (without the taskbar) that the app is on.
"""

from __future__ import annotations

import sys
from typing import Tuple

import customtkinter as ctk

FRAME_W, FRAME_H = 18, 42       # window border and title bar, in units


def work_area(win) -> Tuple[int, int, int, int]:
    """Usable part of the monitor showing `win`, in real pixels: x0, y0, x1, y1."""
    if sys.platform.startswith("win"):
        try:
            import ctypes
            from ctypes import wintypes

            class Info(ctypes.Structure):
                _fields_ = [("size", wintypes.DWORD), ("monitor", wintypes.RECT),
                            ("work", wintypes.RECT), ("flags", wintypes.DWORD)]

            user32 = ctypes.WinDLL("user32")        # own copy: leaves other users' settings alone
            user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
            user32.MonitorFromWindow.restype = ctypes.c_void_p
            user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(Info)]
            info = Info(size=ctypes.sizeof(Info))
            if user32.GetMonitorInfoW(user32.MonitorFromWindow(win.winfo_id(), 2), ctypes.byref(info)):
                r = info.work
                return r.left, r.top, r.right, r.bottom
        except Exception:
            pass
    return 0, 0, win.winfo_screenwidth(), win.winfo_screenheight() - 48


def available(win, near=None) -> Tuple[int, int]:
    """Largest window content that fits the screen, in units."""
    x0, y0, x1, y1 = work_area(near or win)
    s = win._get_window_scaling()
    return int((x1 - x0) / s) - FRAME_W, int((y1 - y0) / s) - FRAME_H


def fit(win, w: int, h: int, parent=None, min_size: Tuple[int, int] = None) -> Tuple[int, int]:
    """Size (units) and place a window: never larger than the screen, never partly outside it.
    Centred over `parent`, or on the screen. Returns the size used."""
    x0, y0, x1, y1 = work_area(parent or win)
    s = win._get_window_scaling()
    aw, ah = available(win, parent)
    w, h = min(w, aw), min(h, ah)
    full_w, full_h = int((w + FRAME_W) * s), int((h + FRAME_H) * s)
    if parent is not None:
        x = parent.winfo_rootx() + (parent.winfo_width() - full_w) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - full_h) // 3
    else:
        x, y = x0 + (x1 - x0 - full_w) // 2, y0 + (y1 - y0 - full_h) // 2
    x, y = max(x0, min(x, x1 - full_w)), max(y0, min(y, y1 - full_h))
    if min_size:
        win.minsize(min(min_size[0], aw), min(min_size[1], ah))
    win.geometry(f"{w}x{h}+{x}+{y}")
    return w, h


class ScrollBody(ctk.CTkScrollableFrame):
    """Scroll area whose bar only shows when the content does not fit."""

    def __init__(self, master, **kw):
        super().__init__(master, corner_radius=0, fg_color="transparent", **kw)
        self._wrapped = []                 # (label, units to leave free beside the text)
        self._bar_on = True
        self._scrollbar.configure(height=0)
        self._parent_canvas.configure(yscrollincrement=3)     # Windows: 60 px per wheel notch
        self.bind("<Configure>", lambda e: self._check(), add="+")
        self._parent_canvas.bind("<Configure>", lambda e: (self._wrap(), self._check()), add="+")

    def _check(self):
        need = self.winfo_reqheight() > self._parent_canvas.winfo_height() + 1
        if need != self._bar_on and self._parent_canvas.winfo_height() > 1:
            self._bar_on = need
            if need:
                self._scrollbar.grid()
            else:
                self._scrollbar.grid_remove()
                self._parent_canvas.yview_moveto(0)

    def _wrap(self):
        width = self._parent_canvas.winfo_width() / self._get_widget_scaling()
        if width < 50:
            return
        self._wrapped = [(lb, m) for lb, m in self._wrapped if lb.winfo_exists()]
        for label, margin in self._wrapped:
            wrap = max(120, int(width - margin))
            if label.cget("wraplength") != wrap:
                label.configure(wraplength=wrap)

    def wrap(self, label, margin: int):
        """Keep this label's text wrapped to the width of the area."""
        self._wrapped.append((label, margin))
        return label

    def natural_height(self) -> int:
        """Height of the content in units."""
        self.update_idletasks()
        self._wrap()
        self.update_idletasks()
        return int(self.winfo_reqheight() / self._get_widget_scaling()) + 2

    def top(self):
        self._parent_canvas.yview_moveto(0)

    def bottom(self):
        """Scroll to the end, after the newest content has been laid out."""
        self.update_idletasks()
        c = self._parent_canvas
        c.configure(scrollregion=c.bbox("all"))
        self._check()
        if self._bar_on:
            c.yview_moveto(1)

    def bind_keys(self, win):
        """Up / Down / PageUp / PageDown / Home / End scroll this area while `win` has the focus."""
        c = self._parent_canvas

        def on(key, fn):
            def run(_e):
                if self._bar_on:
                    fn()
                return "break"
            win.bind(f"<{key}>", run)

        on("Up", lambda: c.yview_scroll(-16, "units"))
        on("Down", lambda: c.yview_scroll(16, "units"))
        on("Prior", lambda: c.yview_scroll(-1, "pages"))
        on("Next", lambda: c.yview_scroll(1, "pages"))
        on("Home", lambda: c.yview_moveto(0))
        on("End", lambda: c.yview_moveto(1))


def fit_to_content(win, body: ScrollBody, w: int, parent, min_size: Tuple[int, int], h_max: int = 10000):
    """Open `win` just tall enough for its scroll area; if the screen is too small, the area scrolls."""
    win.geometry(f"{w}x400")
    win.update_idletasks()
    body.configure(height=body.natural_height())
    win.update_idletasks()
    natural = int(win.winfo_reqheight() / win._get_window_scaling()) + 1
    return fit(win, w, min(natural, h_max), parent, min_size)
