"""
widgets.py - custom UI widgets for Photo Deduplicator.

Dropdown: a modern replacement for the native-looking option menu. The list is a rounded card
drawn inside the app window, with an icon, a title, an optional description and a check mark.

The application window must forward clicks and Escape once:
    root.bind_all("<Button-1>", Dropdown.handle_click, add="+")
    root.bind_all("<Escape>", Dropdown.handle_escape, add="+")
"""

from __future__ import annotations

from typing import Callable, List, NamedTuple, Optional

import customtkinter as ctk
from PIL import Image, ImageDraw


class Option(NamedTuple):
    key: str
    title: str
    description: str = ""
    icon: Optional[str] = None      # "folder" | "restore" | "trash" | "globe"
    color: tuple = ("#4f46e5", "#6366f1")   # icon colour (light, dark)


# ---- icons: drawn here so they never depend on fonts --------------------------------------------
_S = 96  # drawing canvas; downscaled to the display size


def _draw(name: str, color: str) -> Image.Image:
    img = Image.new("RGBA", (_S, _S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    w = 8

    def line(*pts, width=w):
        d.line(pts, fill=color, width=width, joint="curve")
        r = width / 2
        for x, y in (pts[0], pts[-1]):
            d.ellipse((x - r, y - r, x + r, y + r), fill=color)

    if name == "folder":
        line((12, 74), (12, 24), (38, 24), (48, 34), (84, 34), (84, 74), (12, 74))
    elif name == "trash":
        line((16, 26), (80, 26))
        line((36, 24), (38, 14), (58, 14), (60, 24))
        line((24, 30), (29, 82), (67, 82), (72, 30))
        line((40, 44), (41, 68))
        line((56, 44), (55, 68))
    elif name == "restore":      # circular arrow: "can be restored"
        d.arc((18, 18, 78, 78), start=-60, end=240, fill=color, width=w)
        line((33, 6), (34, 23), (51, 25))
    elif name == "globe":
        d.ellipse((12, 12, 84, 84), outline=color, width=w)
        d.ellipse((32, 12, 64, 84), outline=color, width=w - 2)
        line((14, 48), (82, 48), width=w - 2)
    elif name == "chevron":
        line((26, 38), (48, 60), (70, 38), width=9)
    elif name == "check":
        line((18, 50), (40, 70), (78, 28), width=10)
    return img


_cache: dict = {}


def icon(name: str, color: tuple, size: int = 20) -> ctk.CTkImage:
    key = (name, color, size)
    if key not in _cache:
        _cache[key] = ctk.CTkImage(light_image=_draw(name, color[0]), dark_image=_draw(name, color[1]),
                                   size=(size, size))
    return _cache[key]


# =================================================================================================
class Dropdown(ctk.CTkFrame):
    """A rounded select box. get() / set() work with option keys; command(key) on a new choice."""

    _open: Optional["Dropdown"] = None

    def __init__(self, master, options: List[Option], value: str, command: Optional[Callable[[str], None]] = None,
                 *, font, small_font, colors: dict, width: int = 0, height: int = 42):
        self.c = colors   # card, tile, border, text, muted, accent, selected
        super().__init__(master, fg_color=colors["card"], corner_radius=12, border_width=1,
                         border_color=colors["border"], height=height, width=width or 140)
        self.options = list(options)
        self.value = value
        self.command = command
        self.font, self.small_font = font, small_font
        self.enabled = True
        self.popup: Optional[ctk.CTkFrame] = None

        self.pack_propagate(False)
        self.grid_propagate(False)
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)
        self._icon = ctk.CTkLabel(self, text="", width=20)
        self._icon.grid(row=0, column=0, padx=(12, 0), pady=2)
        self._label = ctk.CTkLabel(self, text="", font=font, text_color=colors["text"], anchor="w", height=20)
        self._label.grid(row=0, column=1, sticky="ew", padx=(10, 4), pady=2)
        self._chevron = ctk.CTkLabel(self, text="", width=16, image=icon("chevron", colors["muted"], 16))
        self._chevron.grid(row=0, column=2, padx=(0, 10), pady=2)
        for w in (self, self._icon, self._label, self._chevron):
            w.bind("<Button-1>", self._toggle)
            w.bind("<Enter>", lambda e: self._hover(True))
            w.bind("<Leave>", lambda e: self._hover(False))
        self._show_value()

    # ---- public
    def get(self) -> str:
        return self.value

    def set(self, key: str):
        self.value = key
        self._show_value()

    def set_enabled(self, enabled: bool):
        self.enabled = enabled
        self._label.configure(text_color=self.c["text"] if enabled else self.c["muted"])
        if not enabled:
            self.close()

    def select(self, key: str):
        """Choose an option as if the user had clicked it."""
        changed = key != self.value
        self.close()
        self.set(key)
        if changed and self.command:
            self.command(key)

    # ---- internals
    def _option(self) -> Option:
        return next((o for o in self.options if o.key == self.value), self.options[0])

    def _show_value(self):
        o = self._option()
        self._label.configure(text=o.title)
        if o.icon:
            self._icon.configure(image=icon(o.icon, o.color))

    def _hover(self, inside: bool):
        if inside and self.enabled:
            self.configure(fg_color=self.c["tile"], border_color=self.c["accent"])
        elif self.popup is None:
            self.configure(fg_color=self.c["card"], border_color=self.c["border"])

    def _toggle(self, _e=None):
        if not self.enabled:
            return
        if self.popup is not None:
            self.close()
        else:
            self.open()

    def open(self):
        if Dropdown._open is not None:
            Dropdown._open.close()
        top = self.winfo_toplevel()
        # bg_color = what surrounds the box, so the rounded corners of the list blend in
        pop = self.popup = ctk.CTkFrame(top, fg_color=self.c["card"], bg_color=self.cget("bg_color"),
                                        corner_radius=14, border_width=1, border_color=self.c["border"])
        Dropdown._open = self
        scale = ctk.ScalingTracker.get_widget_scaling(pop)
        # at least as wide as the box itself
        ctk.CTkFrame(pop, fg_color="transparent", height=1, width=max(1, int(self.winfo_width() / scale) - 16)
                     ).pack(padx=8, pady=(6, 0))
        for o in self.options:
            self._row(pop, o)
        ctk.CTkFrame(pop, fg_color="transparent", height=1, width=1).pack(pady=(0, 6))

        # place it under the box, or above it when there is no room below
        pop.update_idletasks()
        pw, ph = pop.winfo_reqwidth(), pop.winfo_reqheight()
        x = self.winfo_rootx() - top.winfo_rootx()
        y = self.winfo_rooty() - top.winfo_rooty() + self.winfo_height() + 6
        if y + ph > top.winfo_height() - 4:
            y = self.winfo_rooty() - top.winfo_rooty() - ph - 6
        x = max(4, min(x, top.winfo_width() - pw - 8))
        pop.place(x=x / scale, y=max(4, y) / scale)
        pop.lift()

    def _row(self, pop, o: Option):
        selected = o.key == self.value
        base = self.c["selected"] if selected else self.c["card"]
        row = ctk.CTkFrame(pop, fg_color=base, corner_radius=10)
        row.pack(fill="x", padx=6, pady=2)
        row.grid_columnconfigure(1, weight=1)
        parts = [row]
        if o.icon:
            ic = ctk.CTkLabel(row, text="", width=22, image=icon(o.icon, o.color, 22))
            ic.grid(row=0, column=0, rowspan=2, padx=(12, 0), pady=8)
            parts.append(ic)
        title = ctk.CTkLabel(row, text=o.title, font=self.font, text_color=self.c["text"], anchor="w", height=18)
        title.grid(row=0, column=1, sticky="sw" if o.description else "w", padx=(12, 8),
                   pady=(8, 0) if o.description else 9)
        parts.append(title)
        if o.description:
            desc = ctk.CTkLabel(row, text=o.description, font=self.small_font, text_color=self.c["muted"],
                                anchor="w", height=16)
            desc.grid(row=1, column=1, sticky="nw", padx=(12, 8), pady=(0, 8))
            parts.append(desc)
        mark = ctk.CTkLabel(row, text="", width=16,
                            image=icon("check", self.c["accent"], 16) if selected else None)
        mark.grid(row=0, column=2, rowspan=2, padx=(0, 12))
        parts.append(mark)

        def hover(inside):
            row.configure(fg_color=self.c["tile"] if inside else base)

        for w in parts:
            w.bind("<Button-1>", lambda e, k=o.key: self.select(k))
            w.bind("<Enter>", lambda e: hover(True))
            w.bind("<Leave>", lambda e: hover(False))

    def close(self):
        pop, self.popup = self.popup, None
        if Dropdown._open is self:
            Dropdown._open = None
        if pop is not None:
            try:
                pop.destroy()
                self.configure(fg_color=self.c["card"], border_color=self.c["border"])
            except Exception:
                pass

    def destroy(self):
        self.close()
        super().destroy()

    # ---- application-wide handlers
    @classmethod
    def handle_click(cls, event):
        """Close the open list when the user clicks anywhere outside it."""
        d = cls._open
        if d is None:
            return
        path = str(event.widget)
        for inside in (d, d.popup):
            if inside is not None and (path == str(inside) or path.startswith(str(inside) + ".")):
                return
        d.close()

    @classmethod
    def handle_escape(cls, _event=None):
        if cls._open is not None:
            cls._open.close()

    @classmethod
    def close_all(cls):
        if cls._open is not None:
            cls._open.close()
