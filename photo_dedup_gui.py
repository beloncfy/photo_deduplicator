"""
Photo Deduplicator - keeps the best shot of similar photos (Windows GUI).
Created by beloncfy - https://github.com/beloncfy

Choose a folder -> Scan photos -> review the gallery (best shot marked green, duplicates
red) -> Remove duplicates.

Analysis results are kept in a SQLite file managed automatically: a new folder starts
a fresh database, while re-scans of the same folder (e.g. after changing the similarity
level) reuse it and finish in seconds.
"""

from __future__ import annotations

import io
import os
import queue
import re
import subprocess
import sys
import threading
import webbrowser
from tkinter import filedialog
from collections import OrderedDict
from types import SimpleNamespace
from typing import Dict, List, Optional, Tuple

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageFont, ImageOps

import gpu
gpu.prepare()   # chooses the graphics card; must run before OpenCV is loaded by dedup_core

import changelog
import dedup_core as core
import i18n
from i18n import tr, trn
from widgets import Dropdown, Option
from windows import ScrollBody, fit, fit_to_content

APP_AUTHOR = "beloncfy"
APP_URL = "https://github.com/beloncfy"                              # author's GitHub profile
APP_REPO_URL = "https://github.com/beloncfy/photo_deduplicator"      # this project
APP_VERSION = changelog.LATEST["version"]          # edit changelog.py, not this line
APP_YEAR = 2026
APP_LIBS = "OpenCV, Pillow, pillow-heif, CustomTkinter, Send2Trash"

# ---- design tokens: (light, dark) ---------------------------------------------------------
BG = ("#f4f5f7", "#0e1014")
SIDEBAR = ("#ffffff", "#15181e")
CARD = ("#ffffff", "#181b22")
TILE = ("#f4f5f7", "#20242d")
BORDER = ("#e4e6eb", "#2a2f3a")
TEXT = ("#111827", "#f3f4f6")
MUTED = ("#6b7280", "#9aa3b2")
ACCENT = ("#4f46e5", "#6366f1")
ACCENT_HOVER = ("#4338ca", "#4f46e5")
GREEN = ("#16a34a", "#22c55e")
RED = ("#dc2626", "#ef4444")
RED_HOVER = ("#b91c1c", "#dc2626")
SELECTED = ("#eef2ff", "#262b45")   # highlighted row in a drop-down
BADGE_RGB = {"best": (22, 163, 74), "remove": (220, 38, 38)}

THUMB_W, THUMB_H = 224, 168  # default; tiles grow/shrink so each row fills the window
THUMB_MIN, THUMB_MAX = 190, 320
TILE_EXTRA = 34  # tile padding + border + grid gap around the thumbnail
# --- paging: the list is split into pages but shown as one continuous scroll ---------------------
PAGE_PHOTOS = 60        # photos per page (a group or unique chunk is never split across pages)
UNIQUE_CHUNK = 12       # unique photos per gallery card
LOAD_CHUNK = 6          # photos built per step while loading (keeps the window responsive)
LOAD_MARGIN = 1.5       # start loading the next/previous page when this many screens of content are left
RELEASE_MARGIN = 2.0    # release a page only when it is at least this many screens beyond the view
BASE_CACHE_MAX = 200    # rendered thumbnails kept in memory (LRU)
CARD_PAD_Y = 14         # gap below every gallery card
# Mouse-wheel speed: CustomTkinter moves 20 "units" per wheel notch and, on Windows, a unit is
# only 1 pixel (so a notch scrolled just 20 px). 12 px per unit = 240 px per notch, about one row.
SCROLL_PX_PER_UNIT = 12
LEVEL_KEYS = ("strict", "normal", "loose")
ACTION_KEYS = ("move", "recycle", "delete")
# Fonts with Chinese glyphs for the Chinese interface (the default UI font has none)
ZH_FONT_WIN, ZH_FONT_OTHER = "Microsoft YaHei UI", "Noto Sans CJK SC"
# Engine progress messages (English) -> translated
_RE_FOUND = re.compile(r"^Found (\d+) photos$")
_RE_CACHED = re.compile(r"^(\d+) photos loaded from cache, analysing (\d+)\.\.\.$")


def human_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def _badge_font(size: int):
    names = []
    if i18n.get_language() == "zh":
        names += ["msyhbd.ttc", "msyh.ttc", "simhei.ttf", "NotoSansCJK-Bold.ttc", "NotoSansCJK-Medium.ttc",
                  "NotoSansCJKsc-Bold.otf", "wqy-microhei.ttc"]
    names += ["segoeuib.ttf", "seguisym.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"]
    for name in names:
        try:
            return ImageFont.truetype(name, size)
        except Exception:
            continue
    return ImageFont.load_default()


_BADGE_FONT = None


def _get_badge_font():
    global _BADGE_FONT
    if _BADGE_FONT is None:
        _BADGE_FONT = _badge_font(13)
    return _BADGE_FONT


def reset_badge_font():
    global _BADGE_FONT
    _BADGE_FONT = None


def compose_tile_image(base: Image.Image, state: str) -> Image.Image:
    """Rounded thumbnail with a status pill drawn on top."""
    font = _get_badge_font()
    img = base.copy()
    if state in BADGE_RGB:
        text = tr("badge." + state)
        d = ImageDraw.Draw(img)
        try:
            l, t, r, b = d.textbbox((0, 0), text, font=font)
        except Exception:
            l, t, r, b = 0, 0, 7 * len(text), 12
        star = 18 if state == "best" else 0
        w, h = r - l + 22 + star, 26
        d.rounded_rectangle((10, 10, 10 + w, 10 + h), radius=13, fill=BADGE_RGB[state] + (240,))
        if star:  # draw the star as a polygon so it never depends on font glyphs
            import math
            cx, cy, ro, ri = 24, 23, 7, 3
            pts = [(cx + (ro if i % 2 == 0 else ri) * math.sin(i * math.pi / 5),
                    cy - (ro if i % 2 == 0 else ri) * math.cos(i * math.pi / 5)) for i in range(10)]
            d.polygon(pts, fill="white")
        d.text((21 + star - l, 10 + (h - (b - t)) // 2 - t), text, font=font, fill="white")
    return img


def rounded_thumb(src: Optional[Image.Image], w: int = THUMB_W, h: int = THUMB_H) -> Image.Image:
    """Cover-crop to w x h with rounded corners (transparent outside)."""
    if src is None:
        img = Image.new("RGBA", (w, h), (128, 128, 128, 60))
        ImageDraw.Draw(img).text((w // 2 - 30, h // 2 - 6), tr("tile.nopreview"), fill=(140, 140, 140),
                                 font=_get_badge_font())
    else:
        img = ImageOps.fit(src.convert("RGB"), (w, h), Image.LANCZOS).convert("RGBA")
    mask = Image.new("L", (w * 2, h * 2), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w * 2 - 1, h * 2 - 1), radius=22, fill=255)
    img.putalpha(mask.resize((w, h), Image.LANCZOS))
    return img


# =========================================================================================
class App(ctk.CTk):
    def __init__(self):
        ctk.set_appearance_mode("system")
        ctk.set_default_color_theme("blue")
        i18n.set_language(i18n.initial_language())
        super().__init__(fg_color=BG)
        self._set_title()
        fit(self, 1360, 860, min_size=(1000, 560))

        self._default_family = ctk.CTkFont().cget("family")
        self._make_fonts()

        self.q: "queue.Queue" = queue.Queue()
        self.folder = ""
        self.groups: List[core.Group] = []
        self.uniques: List[core.PhotoInfo] = []
        self.failed: List[core.PhotoInfo] = []
        self.n_scanned = 0
        # --- sliding window over the paged list (see "gallery" below)
        self._secs: List[tuple] = []             # every gallery section (card) of the list, in order
        self._pages: List[Tuple[int, int]] = []  # page -> [first, last+1) section index
        self._sec_page: List[int] = []           # section -> page
        self._page_first: List[int] = []         # page -> number of the first photo on it - 1
        self._page_count: List[int] = []         # page -> photos on it
        self._total_photos = 0
        self._s_lo = self._s_hi = 0              # sections [_s_lo, _s_hi) are currently built
        self._sec_widgets: Dict[int, ctk.CTkFrame] = {}
        self._sec_imgs: Dict[int, list] = {}     # image references of each built section
        self._sec_gid: Dict[int, int] = {}       # section -> id(group) (for _group_views)
        self._cur_page = 0
        self._cur_card = None
        self._cur_imgs: list = []
        self._cur_gid: Optional[int] = None
        self._want_bottom = False
        self._working = False
        self._pager_key = None
        self._end_lbl: Optional[ctk.CTkLabel] = None
        self.busy = False
        self.cancel_flag = False
        self.sidebar: Optional[ctk.CTkFrame] = None
        self._status_spec = None          # (text key or function, kwargs) of the status line
        self._status_progress = 0.0
        self._banner_spec = None          # (text key or function, kind, kwargs) of the banner
        self._cancelled_view = False
        # (folder, include-subfolders) of the last scan. Same values -> "rescan" that reuses
        # the SQLite data; anything else -> new scan with a fresh database file.
        self._scan_ctx: Optional[Tuple[str, bool]] = None
        self._bases: "OrderedDict[Tuple[str, int], Image.Image]" = OrderedDict()
        self._tw, self._th = THUMB_W, THUMB_H
        self._cols = 0
        self._resize_job = None
        self._preview: Optional[ctk.CTkToplevel] = None
        self._group_views: Dict[int, tuple] = {}   # id(group) -> (grid, subtitle label) of its card

        self.cache: Optional[core.PhotoCache] = None
        try:
            self.cache = core.PhotoCache()
        except Exception as e:  # unwritable profile -> work without the cache
            print("cache disabled:", e, file=sys.stderr)

        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)
        self.bind_all("<Button-1>", Dropdown.handle_click, add="+")
        self.bind_all("<Escape>", Dropdown.handle_escape, add="+")
        self._win_size = None
        self.bind("<Configure>", self._on_window_configure, add="+")
        self._build_sidebar()
        self._build_main()
        self._refresh()
        self.after(100, self._poll)
        self.after(300, self._pump)

    # ============================================================ fonts / title / language
    def _font_family(self) -> str:
        if i18n.get_language() == "zh":
            return ZH_FONT_WIN if sys.platform.startswith("win") else ZH_FONT_OTHER
        return self._default_family

    def _make_fonts(self):
        fam = self._font_family()
        self.f_logo = ctk.CTkFont(family=fam, size=21, weight="bold")
        self.f_h1 = ctk.CTkFont(family=fam, size=22, weight="bold")
        self.f_h2 = ctk.CTkFont(family=fam, size=15, weight="bold")
        self.f_step = ctk.CTkFont(family=fam, size=12, weight="bold")
        self.f_body = ctk.CTkFont(family=fam, size=13)
        self.f_small = ctk.CTkFont(family=fam, size=11)
        self.f_stat = ctk.CTkFont(family=fam, size=24, weight="bold")
        self.f_btn = ctk.CTkFont(family=fam, size=14, weight="bold")

    def _apply_font_family(self):
        fam = self._font_family()
        for f in (self.f_logo, self.f_h1, self.f_h2, self.f_step, self.f_body, self.f_small, self.f_stat,
                  self.f_btn):
            f.configure(family=fam)

    def _set_title(self):
        self.title(tr("app.name"))

    def _change_language(self, code: str):
        """Switch the interface language: the sidebar is rebuilt, everything else is refreshed in place."""
        if code not in i18n.LANGUAGES or code == i18n.get_language():
            return
        if self.busy:  # do not change texts under a running scan / removal
            self.opt_lang.set(i18n.get_language())
            return
        level, action, sub = self._level_key(), self._action_key(), bool(self.sw_sub.get())
        i18n.set_language(code)
        i18n.save_language(code)
        self._close_preview()
        self._close_about()
        reset_badge_font()
        self._bases.clear()
        self._apply_font_family()
        self._set_title()
        self.sidebar.destroy()
        self._build_sidebar(level=level, action=action, sub=sub)
        for key, lbl in self.stat_lbls.items():
            lbl.configure(text=tr("stat." + key))
        self._reshow_status_and_banner()
        self._refresh()
        if self.groups or self.uniques or self.failed:
            self._rebuild(page=self._cur_page)
        elif self._cancelled_view:
            self._empty_state(*self._cancelled_texts())
        elif self._scan_ctx is not None:
            self._rebuild(0)
        else:
            self._show_start_state()

    # ================================================================= sidebar
    def _build_sidebar(self, level: str = "strict", action: str = "move", sub: bool = False):
        sb = self.sidebar = ctk.CTkFrame(self, width=320, corner_radius=0, fg_color=SIDEBAR, border_width=0)
        sb.grid(row=0, column=0, sticky="nsw")
        sb.pack_propagate(False)
        px = 26

        # --- bottom: step 3 + theme
        bottom = ctk.CTkFrame(sb, fg_color="transparent")
        bottom.pack(side="bottom", fill="x", padx=px, pady=(0, 16))
        foot = ctk.CTkFrame(bottom, fg_color="transparent")
        foot.pack(side="bottom", fill="x", pady=(14, 0))
        self.sw_dark = ctk.CTkSwitch(foot, text=tr("dark"), font=self.f_small, progress_color=ACCENT,
                                     command=lambda: ctk.set_appearance_mode(
                                         "dark" if self.sw_dark.get() else "light"))
        if ctk.get_appearance_mode() == "Dark":
            self.sw_dark.select()
        self.sw_dark.pack(side="left")
        ctk.CTkButton(foot, text=tr("about.button"), width=64, height=26, corner_radius=8, font=self.f_small,
                      fg_color="transparent", hover_color=TILE, text_color=MUTED, border_width=1,
                      border_color=BORDER, command=self._open_about).pack(side="right")
        self.btn_settings = ctk.CTkButton(foot, text=tr("set.button"), width=70, height=26, corner_radius=8,
                                          font=self.f_small, fg_color="transparent", hover_color=TILE,
                                          text_color=MUTED, border_width=1, border_color=BORDER,
                                          command=self._open_settings)
        self.btn_settings.pack(side="right", padx=(0, 6))
        self.btn_remove = ctk.CTkButton(bottom, text=tr("btn.remove"), height=50, corner_radius=12,
                                        font=self.f_btn, fg_color=RED, hover_color=RED_HOVER,
                                        command=self._remove_clicked)
        self.btn_remove.pack(side="bottom", fill="x")
        looks = {"move": ("folder", ACCENT), "recycle": ("restore", GREEN), "delete": ("trash", RED)}
        options = [Option(k, tr(f"action.{k}", folder=core.DUPLICATES_DIR_NAME), tr(f"action.desc.{k}"), *looks[k])
                   for k in ACTION_KEYS]
        self.opt_action = Dropdown(bottom, options, action, font=self.f_body, small_font=self.f_small,
                                   colors=self._dropdown_colors(), height=42)
        self.opt_action.pack(side="bottom", fill="x", pady=(6, 10))
        ctk.CTkLabel(bottom, text=tr("action.label"), font=self.f_small, text_color=MUTED,
                     anchor="w").pack(side="bottom", fill="x")
        step3 = ctk.CTkFrame(bottom, fg_color="transparent")
        step3.pack(side="bottom", fill="x", pady=(0, 6))
        self._step(step3, "3", tr("step3"), 0)

        # --- top: steps 1 and 2; scrolls when the window is too short for everything
        top = self._side_top = ScrollBody(sb)
        top.pack(side="top", fill="both", expand=True)
        logo = ctk.CTkFrame(top, fg_color="transparent")
        logo.pack(fill="x", padx=px, pady=(22, 0))
        ctk.CTkLabel(logo, text="◆", font=self.f_logo, text_color=ACCENT).pack(side="left")
        ctk.CTkLabel(logo, text=f"  {tr('app.name')}", font=self.f_logo, text_color=TEXT).pack(side="left")
        ctk.CTkLabel(top, text=tr("app.tagline"), font=self.f_body, text_color=MUTED, anchor="w").pack(
            fill="x", padx=px, pady=(0, 18))

        # --- step 1: folder
        self._step(top, "1", tr("step1"), px)
        self.btn_folder = ctk.CTkButton(top, text=tr("btn.folder"), height=40, corner_radius=10,
                                        font=self.f_btn, fg_color=TILE, hover_color=BORDER,
                                        text_color=TEXT, border_width=1, border_color=BORDER,
                                        command=self._choose_folder)
        self.btn_folder.pack(fill="x", padx=px, pady=(8, 6))
        self.lbl_folder = ctk.CTkLabel(top, text=self.folder or tr("folder.none"), font=self.f_small,
                                       text_color=TEXT if self.folder else MUTED,
                                       anchor="w", justify="left", wraplength=260)
        self.lbl_folder.pack(fill="x", padx=px)
        self.sw_sub = ctk.CTkSwitch(top, text=tr("sw.sub"), font=self.f_body, progress_color=ACCENT)
        if sub:
            self.sw_sub.select()
        self.sw_sub.pack(anchor="w", padx=px, pady=(8, 16))

        # --- step 2: similarity + scan
        self._step(top, "2", tr("step2"), px)
        self._level_labels = {tr(f"level.{k}"): k for k in LEVEL_KEYS}
        self.seg_level = ctk.CTkSegmentedButton(top, values=list(self._level_labels), height=34, font=self.f_body,
                                                selected_color=ACCENT, selected_hover_color=ACCENT_HOVER,
                                                command=self._on_level_change)
        self.seg_level.set(tr(f"level.{level}"))
        self.seg_level.pack(fill="x", padx=px, pady=(8, 4))
        self.lbl_hint = ctk.CTkLabel(top, text=tr(f"level.hint.{level}"), font=self.f_small, text_color=MUTED,
                                     anchor="w", justify="left", wraplength=260)
        self.lbl_hint.pack(fill="x", padx=px, pady=(0, 12))

        self.btn_scan = ctk.CTkButton(top, text=tr("btn.scan"), height=46, corner_radius=12, font=self.f_btn,
                                      fg_color=ACCENT, hover_color=ACCENT_HOVER, command=self._scan_clicked)
        self.btn_scan.pack(fill="x", padx=px)
        self.pb = ctk.CTkProgressBar(top, height=6, corner_radius=3, progress_color=ACCENT)
        self.pb.set(0)
        self.lbl_status = ctk.CTkLabel(top, text="", font=self.f_small, text_color=MUTED, anchor="w",
                                       justify="left", wraplength=260)

    def _level_key(self) -> str:
        return self._level_labels.get(self.seg_level.get(), "strict")

    def _action_key(self) -> str:
        return self.opt_action.get()

    @staticmethod
    def _dropdown_colors() -> dict:
        return {"card": CARD, "tile": TILE, "border": BORDER, "text": TEXT, "muted": MUTED, "accent": ACCENT,
                "selected": SELECTED}

    def _on_window_configure(self, e):
        """An open drop-down would be left floating if the window is resized."""
        if e.widget is self and (e.width, e.height) != self._win_size:
            self._win_size = (e.width, e.height)
            Dropdown.close_all()

    def _step(self, parent, num, title, px):
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", padx=px)
        ctk.CTkLabel(row, text=num, width=22, height=22, corner_radius=11, fg_color=ACCENT,
                     text_color="white", font=self.f_step).pack(side="left")
        ctk.CTkLabel(row, text=f"  {title}", font=self.f_h2, text_color=TEXT).pack(side="left")

    # ==================================================================== main
    def _build_main(self):
        main = ctk.CTkFrame(self, fg_color="transparent")
        main.grid(row=0, column=1, sticky="nsew", padx=28, pady=(24, 16))
        main.grid_columnconfigure(0, weight=1)
        main.grid_rowconfigure(3, weight=1)

        head = ctk.CTkFrame(main, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew")
        self.lbl_title = ctk.CTkLabel(head, text=tr("header.review"), font=self.f_h1, text_color=TEXT)
        self.lbl_title.pack(side="left")
        self.opt_lang = Dropdown(head, [Option(c, n, icon="globe", color=MUTED) for c, n in i18n.LANGUAGES.items()],
                                 i18n.get_language(), command=self._change_language, font=self.f_body,
                                 small_font=self.f_small, colors=self._dropdown_colors(), width=156, height=36)
        self.opt_lang.pack(side="right")

        stats = ctk.CTkFrame(main, fg_color="transparent")
        stats.grid(row=1, column=0, sticky="ew", pady=(16, 12))
        self.stat_vals, self.stat_lbls = {}, {}
        for i, (key, color) in enumerate((("photos", TEXT), ("groups", ACCENT), ("remove", RED), ("space", GREEN))):
            stats.grid_columnconfigure(i, weight=1, uniform="s")
            c = ctk.CTkFrame(stats, fg_color=CARD, corner_radius=14, border_width=1, border_color=BORDER)
            c.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else 6, 0 if i == 3 else 6))
            v = ctk.CTkLabel(c, text="–", font=self.f_stat, text_color=color, anchor="w")
            v.pack(fill="x", padx=18, pady=(14, 0))
            lbl = ctk.CTkLabel(c, text=tr("stat." + key), font=self.f_small, text_color=MUTED, anchor="w")
            lbl.pack(fill="x", padx=18, pady=(0, 14))
            self.stat_lbls[key] = lbl
            self.stat_vals[key] = v

        self.banner = ctk.CTkFrame(main, fg_color=CARD, corner_radius=12, border_width=1, border_color=BORDER)
        self.banner_lbl = ctk.CTkLabel(self.banner, text="", font=self.f_body, anchor="w", justify="left")
        self.banner_lbl.pack(side="left", fill="x", expand=True, padx=16, pady=10)
        ctk.CTkButton(self.banner, text="✕", width=30, height=30, fg_color="transparent", hover_color=TILE,
                      text_color=MUTED, command=self._hide_banner).pack(side="right", padx=8)

        self.gallery = ctk.CTkScrollableFrame(main, fg_color="transparent", corner_radius=0,
                                              scrollbar_button_color=BORDER)
        self.gallery.grid(row=3, column=0, sticky="nsew")
        self.gallery._parent_canvas.bind("<Configure>", self._on_resize, add="+")
        self.gallery._parent_canvas.configure(yscrollincrement=SCROLL_PX_PER_UNIT)
        self.bind_all("<MouseWheel>", lambda e: self._nudge(), add="+")
        for key in ("Prior", "Next", "Home", "End", "Up", "Down"):
            self.bind_all(f"<{key}>", self._on_nav_key, add="+")

        # --- page bar under the gallery
        self.pager = ctk.CTkFrame(main, fg_color=CARD, corner_radius=14, border_width=1, border_color=BORDER)
        self.pager.grid(row=4, column=0, sticky="ew", pady=(10, 0))
        self.lbl_range = ctk.CTkLabel(self.pager, text="", font=self.f_small, text_color=MUTED, width=190,
                                      anchor="w")
        self.lbl_range.pack(side="left", padx=(16, 0), pady=8)
        self.lbl_loaded = ctk.CTkLabel(self.pager, text="", font=self.f_small, text_color=MUTED, width=190,
                                       anchor="e")
        self.lbl_loaded.pack(side="right", padx=(0, 16))
        self.chips = ctk.CTkFrame(self.pager, fg_color="transparent")
        self.chips.pack(side="left", expand=True, pady=3)
        self.pager.grid_remove()

        self._show_start_state()

    def _show_start_state(self):
        self._empty_state(tr("empty.start.title"), tr("empty.start.text"))

    def _cancelled_texts(self):
        return tr("empty.cancelled.title"), tr("empty.cancelled.text")

    def _empty_state(self, title, text):
        self._clear_gallery()
        box = ctk.CTkFrame(self.gallery, fg_color="transparent")
        box.pack(expand=True, fill="both", pady=110)
        ctk.CTkLabel(box, text="◆", font=ctk.CTkFont(size=56), text_color=BORDER).pack()
        ctk.CTkLabel(box, text=title, font=self.f_h1, text_color=TEXT).pack(pady=(8, 6))
        ctk.CTkLabel(box, text=text, font=self.f_body, text_color=MUTED, justify="center").pack()
        self._secs, self._pages, self._sec_page = [], [], []
        self.pager.grid_remove()
        self._pager_key = None

    def _clear_gallery(self):
        for w in self.gallery.winfo_children():
            w.destroy()
        self._sec_widgets.clear()
        self._sec_imgs.clear()
        self._sec_gid.clear()
        self._group_views.clear()
        self._s_lo = self._s_hi = 0
        self._end_lbl = None

    @staticmethod
    def _text(spec, kw) -> str:
        return spec(**kw) if callable(spec) else tr(spec, **kw)

    def _show_banner(self, spec, kind="info", **kw):
        """spec: a translation key ("=text" for a literal) or a function returning the text."""
        self._banner_spec = (spec, kind, kw)
        color = {"info": TEXT, "ok": GREEN, "error": RED}[kind]
        self.banner_lbl.configure(text=self._text(spec, kw), text_color=color)
        self.banner.grid(row=2, column=0, sticky="ew", pady=(0, 12))

    def _hide_banner(self):
        self._banner_spec = None
        self.banner.grid_remove()

    def _reshow_status_and_banner(self):
        """After a language change: show the same status / banner again in the new language."""
        if self._status_spec:
            spec, kw = self._status_spec
            self._set_status(spec, self._status_progress, **kw)
        if self._banner_spec:
            spec, kind, kw = self._banner_spec
            self._show_banner(spec, kind, **kw)

    # ================================================================== state
    def _marked(self) -> List[core.PhotoInfo]:
        return [p for g in self.groups for p in g.members if p.remove]

    def _refresh(self):
        """Update stats, title and button states."""
        marked = self._marked()
        size = sum(p.file_size for p in marked)
        has = bool(self.n_scanned)
        self.stat_vals["photos"].configure(text=str(self.n_scanned) if has else "–")
        self.stat_vals["groups"].configure(text=str(len(self.groups)) if has else "–")
        self.stat_vals["remove"].configure(text=str(len(marked)) if has else "–")
        self.stat_vals["space"].configure(text=human_size(size) if has else "–")
        if not has:
            self.lbl_title.configure(text=tr("header.review"))
        elif self.groups:
            self.lbl_title.configure(text=trn("title.groups", len(self.groups)))
        else:
            self.lbl_title.configure(text=tr("title.none"))
        if marked and not self.busy:
            self.btn_remove.configure(state="normal", fg_color=RED,
                                      text=trn("btn.remove_n", len(marked), size=human_size(size)))
        else:
            self.btn_remove.configure(state="disabled", fg_color=TILE, text_color_disabled=MUTED,
                                      text=tr("btn.remove"))
        st = "disabled" if self.busy else "normal"
        self.btn_folder.configure(state=st)
        self.seg_level.configure(state=st)
        self.sw_sub.configure(state=st)
        self.opt_lang.set_enabled(not self.busy)
        self.opt_action.set_enabled(not self.busy)
        self.btn_settings.configure(state=st)
        self.btn_scan.configure(text=tr("btn.cancel") if self.busy else tr("btn.scan"),
                                fg_color=MUTED if self.busy else ACCENT)

    def _set_status(self, spec, progress: Optional[float] = None, **kw):
        """spec: a translation key ("=text" for a literal) or a function returning the text."""
        self._status_spec = (spec, kw)
        if progress is not None:
            self._status_progress = progress
        self.lbl_status.configure(text=self._text(spec, kw))
        if not self.lbl_status.winfo_manager():
            self.pb.pack(fill="x", padx=26, pady=(10, 4))
            self.lbl_status.pack(fill="x", padx=26)
            # short window: bring the progress into view
            self.after_idle(lambda: self._side_top.winfo_exists() and self._side_top.bottom())
        if progress is not None:
            self.pb.set(progress)

    @staticmethod
    def _progress_text(msg: str) -> str:
        """The engine reports progress in English; translate its few fixed messages."""
        m = _RE_FOUND.match(msg)
        if m:
            return tr("prog.found", n=m.group(1))
        m = _RE_CACHED.match(msg)
        if m:
            return tr("prog.cached", cached=m.group(1), todo=m.group(2))
        if msg == "Checking the graphics card...":
            return tr("prog.gpu")
        if msg == "Grouping similar photos...":
            return tr("prog.grouping")
        return msg  # a file name

    @staticmethod
    def _reasons_text(p) -> str:
        return tr("reason.sep").join(tr("reason." + k) for k in p.reason_keys)

    # =================================================================== scan
    def _choose_folder(self):
        d = filedialog.askdirectory(title=tr("folder.dialog"))
        if d:
            self.set_folder(d)

    def set_folder(self, path: str):
        self.folder = os.path.normpath(path)
        self.lbl_folder.configure(text=self.folder, text_color=TEXT)

    def _scan_clicked(self):
        if self.busy:
            self.cancel_flag = True
            self._set_status("status.cancelling")
        else:
            self._scan()

    def _on_level_change(self, value):
        self.lbl_hint.configure(text=tr("level.hint." + self._level_labels[value]))
        # Already scanned this folder: regroup right away (fast, the analysis is reused).
        if not self.busy and self.n_scanned and self._ctx() == self._scan_ctx:
            self._scan()

    def _ctx(self) -> Tuple[str, bool]:
        return os.path.normcase(os.path.abspath(self.folder)), bool(self.sw_sub.get())

    def _scan(self):
        if not self.folder or not os.path.isdir(self.folder):
            self._show_banner("banner.choose_folder", "error")
            return
        self._hide_banner()
        self._close_preview()
        self._cancelled_view = False
        level = self._level_key()
        rec = bool(self.sw_sub.get())
        ctx = self._ctx()
        rescan = ctx == self._scan_ctx
        self._scan_ctx = ctx
        cache_path = None
        if self.cache:
            if not rescan:  # new scan: start with a fresh database file
                try:
                    self.cache.reset()
                except Exception as e:
                    print("cache reset failed:", e, file=sys.stderr)
            cache_path = self.cache.db_path
        if not rescan:
            self._bases.clear()
        self.groups, self.uniques, self.failed = [], [], []
        self.n_scanned = 0
        self.cancel_flag = False
        self.busy = True
        self._refresh()
        if rescan:
            self._empty_state(tr("empty.regroup.title"),
                              tr("empty.regroup.text", level=self.seg_level.get()))
        else:
            self._empty_state(tr("empty.scanning.title"), tr("empty.scanning.text"))
        self._set_status("status.starting", 0)
        folder = self.folder

        def work():
            cache = None
            try:
                cache = core.PhotoCache(cache_path) if cache_path else None
                res = core.scan(folder, rec, level, self._progress, lambda: self.cancel_flag, cache=cache)
                self.q.put(("scan_done",) + tuple(res))
            except Exception as e:
                self.q.put(("error", str(e)))
            finally:
                if cache:
                    cache.close()

        threading.Thread(target=work, daemon=True).start()

    def _progress(self, k, n, msg):
        self.q.put(("progress", k, n, msg))

    def _poll(self):
        try:
            while True:
                item = self.q.get_nowait()
                if item[0] == "progress":
                    _, k, n, msg = item
                    self._set_status("status.progress", k / n if n else 1, k=k, n=n,
                                     msg=self._progress_text(msg))
                elif item[0] == "scan_done":
                    self._scan_done(*item[1:])
                elif item[0] == "apply_done":
                    self._apply_done(*item[1:])
                elif item[0] == "error":
                    self.busy = False
                    self._refresh()
                    if item[1] == "Cancelled":
                        self._cancelled_view = True
                        self._set_status("status.cancelled")
                        self._empty_state(*self._cancelled_texts())
                    else:
                        self._set_status("status.error")
                        self._show_banner("=" + item[1], "error")
        except Exception as e:
            if not isinstance(e, queue.Empty):
                print("ui error:", e, file=sys.stderr)
        self.after(80, self._poll)

    def _scan_done(self, groups, ok, failed):
        self.busy = False
        self.groups, self.failed = groups, failed
        members = {id(p) for g in groups for p in g.members}
        self.uniques = [p for p in ok if id(p) not in members]
        self.n_scanned = len(ok)
        n_ok, n_failed = len(ok), len(failed)
        self._set_status(lambda: trn("status.done", n_ok) + (
            "  " + tr("status.failed", f=n_failed) if n_failed else ""), 1)
        self._refresh()
        self._rebuild()

    # ============================================================= gallery
    # The list is split into pages of about PAGE_PHOTOS photos but is shown as ONE continuous scroll.
    # Only a sliding window of neighbouring pages is ever built (normally two), so memory stays flat
    # however many photos there are:
    #   * near the bottom of what is built  -> the next page is built below, a few photos at a time;
    #     once a third page exists, the page far above the view is released.
    #   * near the top -> the previous page is built above, and the page far below is released.
    # Whenever content is added or removed above the view, the scroll position is corrected in the
    # same step, so the photos you are looking at never move. The bar under the list shows the
    # current page and jumps to any page.
    def _sections(self) -> List[tuple]:
        """Similar-photo groups first, then every unique photo, then unreadable files."""
        secs = [("group", i) for i in range(len(self.groups))]
        for s in range(0, len(self.uniques), UNIQUE_CHUNK):
            secs.append(("unique", s, min(len(self.uniques), s + UNIQUE_CHUNK)))
        if self.failed:
            secs.append(("failed",))
        return secs

    def _section_size(self, sec) -> int:
        """Weight of a section for page building (photos it shows)."""
        if sec[0] == "group":
            return len(self.groups[sec[1]].members)
        return sec[2] - sec[1] if sec[0] == "unique" else 1

    def _section_photos(self, sec) -> int:
        return 0 if sec[0] == "failed" else self._section_size(sec)

    def _compute_pages(self):
        self._pages, self._sec_page, self._page_first, self._page_count = [], [], [], []
        start = weight = shown = first = 0
        for i, sec in enumerate(self._secs):
            weight += self._section_size(sec)
            shown += self._section_photos(sec)
            self._sec_page.append(len(self._pages))
            if weight >= PAGE_PHOTOS:
                self._pages.append((start, i + 1))
                self._page_first.append(first)
                self._page_count.append(shown)
                start, weight, first, shown = i + 1, 0, first + shown, 0
        if start < len(self._secs):
            self._pages.append((start, len(self._secs)))
            self._page_first.append(first)
            self._page_count.append(shown)
            first += shown
        self._total_photos = first

    def _layout(self) -> Tuple[int, int]:
        """Columns and thumbnail width that fill the available width."""
        # visible width of the scroll area, in CustomTkinter (DPI-independent) units
        try:
            px = self.gallery._parent_canvas.winfo_width()
            scale = ctk.ScalingTracker.get_widget_scaling(self.gallery)
        except Exception:
            px, scale = self.gallery.winfo_width(), 1.0
        avail = max(1, int(px / scale) - 50)  # card padding + right margin
        cols = max(1, avail // (THUMB_MIN + TILE_EXTRA))
        tw = min(THUMB_MAX, avail // cols - TILE_EXTRA)
        return cols, max(THUMB_MIN, tw)

    def _on_resize(self, _e=None):
        if self._secs and self._layout() != (self._cols, self._tw):
            if self._resize_job:
                self.after_cancel(self._resize_job)
            self._resize_job = self.after(250, lambda: self._rebuild(page=self._cur_page))

    # ---- canvas helpers
    @property
    def _canvas(self):
        return self.gallery._parent_canvas

    def _total_height(self) -> int:
        bb = self._canvas.bbox("all")
        return int(bb[3]) if bb else 0

    def _set_view(self, y: float, total: float):
        """Set the scroll-region height and the top edge of the view in exact pixels."""
        c = self._canvas
        bb = c.bbox("all")
        x0, x1 = (bb[0], bb[2]) if bb else (0, max(1, c.winfo_width()))
        total = max(1, int(total))
        c.configure(scrollregion=(x0, 0, x1, total), yscrollincrement=1)
        c.yview_moveto(max(0.0, y) / total)
        c.configure(yscrollincrement=SCROLL_PX_PER_UNIT)

    # ---- building / dropping sections
    def _make_section(self, i: int):
        """Create (but do not show) the card of section i."""
        sec = self._secs[i]
        self._cur_card, self._cur_imgs, self._cur_gid = None, [], None
        if sec[0] == "group":
            self._group_card(sec[1])
        elif sec[0] == "unique":
            self._unique_card(sec[1], sec[2])
        else:
            self._failed_card()
        self._sec_widgets[i] = self._cur_card
        self._sec_imgs[i] = self._cur_imgs
        if self._cur_gid is not None:
            self._sec_gid[i] = self._cur_gid
        return self._cur_card

    @staticmethod
    def _show_card(card, before=None):
        opts = {"fill": "x", "pady": (0, CARD_PAD_Y), "padx": (0, 6)}
        if before is not None:
            opts["before"] = before
        card.pack(**opts)

    def _drop_section(self, i: int):
        w = self._sec_widgets.pop(i, None)
        if w is not None:
            w.destroy()
        self._sec_imgs.pop(i, None)
        gid = self._sec_gid.pop(i, None)
        if gid is not None:
            self._group_views.pop(gid, None)

    def _build_down(self) -> int:
        """Append the next section below. Returns the photos it shows."""
        i = self._s_hi
        self._show_card(self._make_section(i))
        self._s_hi = i + 1
        if self._s_hi >= len(self._secs):
            self._end_marker()
        return self._section_size(self._secs[i])

    def _build_up(self) -> int:
        """Insert the previous section above, keeping the photos in view exactly where they are."""
        i = self._s_lo - 1
        c = self._canvas
        self.gallery.update_idletasks()
        y0, t0 = c.canvasy(0), self._total_height()
        first = self._sec_widgets[self._s_lo]
        card = self._make_section(i)
        card.update_idletasks()                      # lay the (not yet shown) card out to learn its height
        h = card.winfo_reqheight() + CARD_PAD_Y
        self._set_view(y0 + h, t0 + h)               # correct the view first ...
        self._show_card(card, before=first)          # ... then show the card: nothing visibly moves
        self._s_lo = i
        return self._section_size(self._secs[i])

    def _release_top(self, upto: int):
        """Release built sections [_s_lo, upto), which are far above the view."""
        c = self._canvas
        self.gallery.update_idletasks()
        y0, t0 = c.canvasy(0), self._total_height()
        h = self._sec_widgets[upto].winfo_y() - self._sec_widgets[self._s_lo].winfo_y()
        self._set_view(y0 - h, t0 - h)
        for i in range(self._s_lo, upto):
            self._drop_section(i)
        self._s_lo = upto

    def _release_bottom(self, frm: int):
        """Release built sections [frm, _s_hi), which are far below the view."""
        for i in range(frm, self._s_hi):
            self._drop_section(i)
        self._s_hi = frm
        if self._end_lbl is not None:
            self._end_lbl.destroy()
            self._end_lbl = None

    def _end_marker(self):
        if self._end_lbl is None:
            self._end_lbl = ctk.CTkLabel(self.gallery, text=tr("list.end"), font=self.f_small,
                                         text_color=MUTED)
            self._end_lbl.pack(pady=(4, 16))

    # ---- (re)building the window
    def _rebuild(self, page: int = 0, bottom: bool = False):
        """Start the window at `page` (the list is rebuilt: new scan, removal, window resize, page jump)."""
        self._clear_gallery()
        self._secs = self._sections()
        self._compute_pages()
        if not self._secs:
            self._empty_state(tr("empty.nophotos.title"), tr("empty.nophotos.text"))
            return
        page = max(0, min(page, len(self._pages) - 1))
        self._cur_page = page
        self.update_idletasks()
        self._cols, self._tw = self._layout()
        self._th = int(self._tw * 0.75)
        self._s_lo = self._s_hi = self._pages[page][0]
        self._want_bottom = bottom
        vh = self._canvas.winfo_height()
        vh = vh if vh > 50 else 700
        while self._s_hi < len(self._secs):          # first paint: just enough to fill the view
            self._build_down()
            self.gallery.update_idletasks()
            if self._total_height() >= vh * 1.3:
                break
        self._canvas.yview_moveto(0)
        self._update_pager()
        self._nudge()

    def _goto_page(self, k: int, bottom: bool = False):
        if not self._pages:
            return
        k = max(0, min(k, len(self._pages) - 1))
        start = self._pages[k][0]
        if not bottom and self._s_lo <= start < self._s_hi:      # already built: just scroll there
            self.gallery.update_idletasks()
            y = self._sec_widgets[start].winfo_y() - self._sec_widgets[self._s_lo].winfo_y()
            self._canvas.yview_moveto(y / max(1, self._total_height()))
            self._cur_page = k
            self._update_pager()
            self._nudge()
        else:
            self._rebuild(page=k, bottom=bottom)

    def _goto_home(self):
        if self._s_lo == 0 and self._sec_widgets:
            self._canvas.yview_moveto(0)
            self._nudge()
        else:
            self._rebuild(0)

    def _goto_end(self):
        if not self._pages:
            return
        if self._s_hi >= len(self._secs):
            self._canvas.yview_moveto(1)
            self._nudge()
        else:
            self._rebuild(page=len(self._pages) - 1, bottom=True)

    # ---- the loader: runs continuously, and right after every scroll / key press
    def _nudge(self):
        self.after_idle(self._work_once)

    def _pump(self):
        busy = False
        try:
            busy = self._work_once()
        except Exception as e:  # never let the loader stop
            print("loader error:", e, file=sys.stderr)
        self.after(15 if busy else 100, self._pump)

    def _work_once(self) -> bool:
        """One loader step. Returns True while there is more to do."""
        if self._working or not self._secs or self._s_hi <= self._s_lo:
            return False
        self._working = True
        busy = False
        try:
            self.update_idletasks()          # measure a settled layout, never a stale one
            c = self._canvas
            vh = max(1, c.winfo_height())
            y_top = c.canvasy(0)
            total = self._total_height()
            if self._want_bottom:                    # End key / "last page": keep going down until the end
                if self._s_hi >= len(self._secs) and total - (y_top + vh) <= 2:
                    self._want_bottom = False
                else:
                    c.yview_moveto(1)
                    y_top = c.canvasy(0)
            space_below = total - (y_top + vh)
            need_down = self._s_hi < len(self._secs) and space_below < LOAD_MARGIN * vh
            need_up = self._s_lo > 0 and y_top < LOAD_MARGIN * vh
            if need_up and (not need_down or y_top <= space_below):
                got = 0
                while self._s_lo > 0 and got < LOAD_CHUNK:
                    got += self._build_up()
                busy = True
            elif need_down:
                got = 0
                while self._s_hi < len(self._secs) and got < LOAD_CHUNK:
                    got += self._build_down()
                busy = True
            else:
                self._release_far_pages(vh)
            self.update_idletasks()          # draw what was just built before the next step
            self._update_cur_page()
        finally:
            self._working = False
        return busy

    def _release_far_pages(self, vh: int):
        """With three or more pages built, release the end that is far outside the view."""
        lo_p, hi_p = self._sec_page[self._s_lo], self._sec_page[self._s_hi - 1]
        if hi_p - lo_p < 2:
            return
        c = self._canvas
        y_top = c.canvasy(0)
        y_bot = y_top + vh
        # first page: its built sections end at the page's end
        upto = min(self._pages[lo_p][1], self._s_hi)
        last = self._sec_widgets[upto - 1]
        if last.winfo_y() + last.winfo_height() <= y_top - RELEASE_MARGIN * vh:
            self._release_top(upto)
            self._update_pager()
            return
        frm = max(self._pages[hi_p][0], self._s_lo)
        if self._sec_widgets[frm].winfo_y() >= y_bot + RELEASE_MARGIN * vh:
            self._release_bottom(frm)
            self._update_pager()

    def _update_cur_page(self):
        """The current page is the one under the upper part of the view."""
        c = self._canvas
        mark = c.canvasy(0) + c.winfo_height() * 0.4
        cur = self._s_lo
        for i in range(self._s_lo, self._s_hi):
            w = self._sec_widgets.get(i)
            if w is None or w.winfo_y() > mark:
                break
            cur = i
        page = self._sec_page[cur]
        if page != self._cur_page:
            self._cur_page = page
        self._update_pager()

    # ---- page bar
    @staticmethod
    def _pager_items(n: int, cur: int) -> list:
        keep = {0, n - 1, cur - 1, cur, cur + 1}
        if cur <= 2:
            keep |= {1, 2, 3}
        if cur >= n - 3:
            keep |= {n - 2, n - 3, n - 4}
        items, out, prev = sorted(k for k in keep if 0 <= k < n), [], None
        for k in items:
            if prev is not None and k - prev > 1:
                out.append(None)  # ellipsis
            out.append(k)
            prev = k
        return out

    def _update_pager(self):
        n = len(self._pages)
        if n <= 1 or self._s_hi <= self._s_lo:
            self.pager.grid_remove()
            self._pager_key = None
            return
        lo, hi = self._sec_page[self._s_lo], self._sec_page[self._s_hi - 1]
        key = (n, self._cur_page, lo, hi, i18n.get_language())
        if key == self._pager_key:
            return
        self._pager_key = key
        self.pager.grid()
        cur = self._cur_page
        a = self._page_first[cur]
        self.lbl_range.configure(text=tr("pager.range", a=a + 1, b=a + self._page_count[cur],
                                         total=self._total_photos))
        self.lbl_loaded.configure(text=tr("pager.loaded_many", lo=lo + 1, hi=hi + 1) if hi > lo
                                  else tr("pager.loaded_one", lo=lo + 1))
        for w in self.chips.winfo_children():
            w.destroy()

        def chip(text, cmd, active=False, enabled=True, width=38):
            ctk.CTkButton(self.chips, text=text, width=width, height=32, corner_radius=10, font=self.f_body,
                          fg_color=ACCENT if active else "transparent",
                          hover_color=ACCENT_HOVER if active else TILE,
                          text_color="white" if active else TEXT, text_color_disabled=BORDER,
                          border_width=1, border_color=ACCENT if active else BORDER, command=cmd,
                          state="normal" if enabled else "disabled").pack(side="left", padx=2, pady=6)

        chip("‹", lambda: self._goto_page(self._cur_page - 1), enabled=cur > 0, width=36)
        for k in self._pager_items(n, cur):
            if k is None:
                ctk.CTkLabel(self.chips, text="…", text_color=MUTED, width=22).pack(side="left", pady=6)
            else:
                chip(str(k + 1), (lambda kk=k: self._goto_page(kk)), active=(k == cur),
                     width=38 if k < 99 else 46)
        chip("›", lambda: self._goto_page(self._cur_page + 1), enabled=cur < n - 1, width=36)

    def _on_nav_key(self, e):
        """PageUp / PageDown / Home / End / arrow keys scroll the list (main window only).
        The loader brings in the next or previous page automatically while you scroll."""
        try:
            if e.widget.winfo_toplevel() is not self or not self._sec_widgets:
                return
            c = self._canvas
            if e.keysym == "Prior":
                c.yview_scroll(-1, "pages")
            elif e.keysym == "Next":
                c.yview_scroll(1, "pages")
            elif e.keysym == "Up":
                c.yview_scroll(-10, "units")
            elif e.keysym == "Down":
                c.yview_scroll(10, "units")
            elif e.keysym == "Home":
                self._goto_home()
            elif e.keysym == "End":
                self._goto_end()
            self._nudge()
        except Exception:
            pass

    def _card(self, title, subtitle):
        card = ctk.CTkFrame(self.gallery, fg_color=CARD, corner_radius=16, border_width=1, border_color=BORDER)
        self._cur_head = None
        self._cur_card = card   # shown by the caller (_show_card) once it is complete
        head = ctk.CTkFrame(card, fg_color="transparent")
        head.pack(fill="x", padx=18, pady=(14, 8))
        self._cur_head = head
        ctk.CTkLabel(head, text=title, font=self.f_h2, text_color=TEXT).pack(side="left")
        sub = ctk.CTkLabel(head, text=subtitle, font=self.f_small, text_color=MUTED)
        sub.pack(side="left", padx=12)
        grid = ctk.CTkFrame(card, fg_color="transparent")
        grid.pack(fill="x", padx=12, pady=(0, 14))
        return card, grid, sub

    @staticmethod
    def _group_subtitle(g: core.Group) -> str:
        n_rm = sum(1 for p in g.members if p.remove)
        s = tr("group.sub", total=len(g.members)) + tr("group.sub.keep", n=len(g.members) - n_rm)
        if n_rm:
            s += tr("group.sub.rm", n=n_rm)
        return s

    def _group_card(self, gi: int):
        g = self.groups[gi]
        _, grid, sub = self._card(tr("group.title", n=gi + 1), self._group_subtitle(g))
        reset = ctk.CTkButton(self._cur_head, text=tr("group.reset"), width=70, height=26, corner_radius=8,
                              font=self.f_small, fg_color="transparent", hover_color=TILE, text_color=ACCENT,
                              border_width=1, border_color=BORDER, command=lambda: self._reset_group(g))
        self._group_views[id(g)] = (grid, sub, reset)
        self._cur_gid = id(g)
        self._fill_group(grid, sub, reset, g)

    def _refresh_group(self, g: Optional[core.Group]):
        """Redraw the gallery card of one group (the rest of the list is left alone)."""
        view = self._group_views.get(id(g)) if g is not None else None
        if view:
            try:
                if view[0].winfo_exists():
                    self._fill_group(*view, g)
            except Exception:
                pass

    def _fill_group(self, grid, sub, reset, g: core.Group):
        if self._is_changed(g):          # only when the marks differ from the automatic choice
            reset.pack(side="right")
        else:
            reset.pack_forget()
        for w in grid.winfo_children():
            w.destroy()
        sub.configure(text=self._group_subtitle(g))
        for k, p in enumerate(g.members):
            self._tile(grid, p, k, g)

    def _unique_card(self, a, b):
        _, grid, _ = self._card(tr("unique.title"),
                                tr("unique.sub", a=a + 1, b=b, total=len(self.uniques)))
        for k, p in enumerate(self.uniques[a:b]):
            self._tile(grid, p, k, None)

    def _failed_card(self):
        _, grid, _ = self._card(tr("failed.title", n=len(self.failed)), tr("failed.sub"))
        for p in self.failed[:200]:
            ctk.CTkLabel(grid, text=f"{os.path.relpath(p.path, self.folder)}   —   {p.error}",
                         font=self.f_small, text_color=MUTED, anchor="w").pack(fill="x", padx=6)

    @staticmethod
    def _state(p, g) -> str:
        if g is None:
            return "best"          # nothing similar: always a best shot, always kept
        return "remove" if p.remove else "best"

    @staticmethod
    def _is_only_best(p, g) -> bool:
        return g is not None and not p.remove and sum(1 for q in g.members if not q.remove) <= 1

    def _tile(self, grid, p: core.PhotoInfo, k: int, g: Optional[core.Group]):
        state = self._state(p, g)
        border = {"best": GREEN, "remove": RED}[state]
        tile = ctk.CTkFrame(grid, fg_color=TILE, corner_radius=14, border_width=2, border_color=border)
        tile.grid(row=k // self._cols, column=k % self._cols, padx=6, pady=6, sticky="n")

        img = ctk.CTkImage(light_image=compose_tile_image(self._base(p), state), size=(self._tw, self._th))
        self._cur_imgs.append(img)
        pic = ctk.CTkLabel(tile, image=img, text="", cursor="hand2")
        pic.pack(padx=8, pady=(8, 6))
        pic.bind("<Button-1>", lambda e: self._open_preview(p, g))

        name = os.path.relpath(p.path, self.folder)
        if len(name) > 30:
            name = "…" + name[-29:]
        ctk.CTkLabel(tile, text=name, font=self.f_body, text_color=TEXT, anchor="w").pack(fill="x", padx=12)
        meta = f"{p.width}×{p.height}  ·  {human_size(p.file_size)}"
        if g is not None:
            meta = tr("tile.score", s=f"{p.score:.0f}") + "  ·  " + meta
        ctk.CTkLabel(tile, text=meta, font=self.f_small, text_color=MUTED, anchor="w").pack(fill="x", padx=12)

        if state == "best":
            why = tr("tile.unique") if g is None else (self._reasons_text(p) or tr("tile.best_overall"))
            ctk.CTkLabel(tile, text=why, font=self.f_small, text_color=GREEN, anchor="w", justify="left",
                         wraplength=self._tw).pack(fill="x", padx=12, pady=(0, 4 if g is not None else 10))
        if g is None:
            return
        if state == "best":
            only = self._is_only_best(p, g)
            ctk.CTkButton(tile, text=tr("tile.unmark"), height=28, corner_radius=8, font=self.f_small,
                          fg_color="transparent", hover_color=BORDER, text_color=TEXT, border_width=1,
                          border_color=BORDER, text_color_disabled=MUTED, state="disabled" if only else "normal",
                          command=lambda: self._set_best(g, p, False)).pack(fill="x", padx=10, pady=(0, 10))
        else:
            ctk.CTkButton(tile, text=tr("tile.markbest"), height=28, corner_radius=8, font=self.f_small,
                          fg_color="transparent", hover_color=BORDER, text_color=GREEN, border_width=1,
                          border_color=GREEN, command=lambda: self._set_best(g, p, True)
                          ).pack(fill="x", padx=10, pady=(4, 10))

    def _base(self, p: core.PhotoInfo) -> Image.Image:
        key = (p.path, self._tw)
        b = self._bases.get(key)
        if b is not None:
            self._bases.move_to_end(key)
        else:
            src = None
            try:
                data = p.thumb or (self.cache.get_thumb(p.path) if self.cache else None)
                src = Image.open(io.BytesIO(data)) if data else core.thumb_from_file(p.path)
            except Exception:
                src = None
            b = self._bases[key] = rounded_thumb(src, self._tw, self._th)
            while len(self._bases) > BASE_CACHE_MAX:
                self._bases.popitem(last=False)
        return b

    # ======================================================= user decisions
    def _set_best(self, g: core.Group, p: core.PhotoInfo, value: bool):
        """Mark or unmark a photo of a group as best shot. Marked photos are kept, the rest removed."""
        if g is None or value == (not p.remove):
            return
        if not value and self._is_only_best(p, g):
            return                     # every group keeps at least one photo
        p.remove = not value
        if value and p is not g.best:
            p.reasons, p.reason_keys = "chosen by you", ["manual"]
        self._refresh_group(g)
        self._refresh()

    @staticmethod
    def _is_changed(g: core.Group) -> bool:
        return any(p.remove == (p is g.best) for p in g.members)

    def _reset_group(self, g: core.Group):
        """Back to the automatic choice: only the app's own best shot is kept."""
        self._close_preview()
        for p in g.members:
            p.remove = p is not g.best
        self._refresh_group(g)
        self._refresh()

    # ============================================================= preview
    def _close_preview(self):
        win, self._preview = self._preview, None
        try:
            if win is not None and win.winfo_exists():
                win.destroy()
        except Exception:
            pass

    @staticmethod
    def _load_large(path: str, max_w: int, max_h: int) -> Image.Image:
        with Image.open(path) as im:
            if im.format == "JPEG":
                im.draft("RGB", (max_w, max_h))
            im = ImageOps.exif_transpose(im).convert("RGB")
            im.thumbnail((max_w, max_h), Image.LANCZOS)
            return im.copy()

    def _open_preview(self, p, g):
        """Large view of a photo. For a duplicate group: Back / Next (or the arrow keys) step through
        every photo of the group, and each one can be set as best or ticked for removal right here."""
        self._close_preview()
        photos = list(g.members) if g is not None else [p]
        pv = SimpleNamespace(idx=next(i for i, x in enumerate(photos) if x is p), cache={}, img=None)
        multi = len(photos) > 1

        win = ctk.CTkToplevel(self, fg_color=BG)
        w, h = fit(win, 1120, 860, self)
        img_w, img_h = w - 200, h - 250
        self._preview = win
        win.resizable(False, False)
        win.transient(self)

        # --- header: where we are + status
        top = ctk.CTkFrame(win, fg_color="transparent")
        top.pack(fill="x", padx=28, pady=(18, 4))
        lbl_pos = ctk.CTkLabel(top, text="", font=self.f_h2, text_color=TEXT)
        lbl_pos.pack(side="left")
        lbl_state = ctk.CTkLabel(top, text="", font=self.f_step, text_color="white", corner_radius=12,
                                 height=26, width=190)
        lbl_state.pack(side="right")

        # --- image with Back / Next on both sides
        mid = ctk.CTkFrame(win, fg_color="transparent")
        mid.pack(fill="both", expand=True, padx=16)
        mid.grid_columnconfigure(1, weight=1)
        mid.grid_rowconfigure(0, weight=1)
        nav_font = ctk.CTkFont(size=38)
        btn_back = ctk.CTkButton(mid, text="‹", width=64, height=140, corner_radius=16, font=nav_font,
                                 fg_color=CARD, hover_color=TILE, text_color=TEXT, border_width=1,
                                 border_color=BORDER, text_color_disabled=BORDER,
                                 command=lambda: go(pv.idx - 1))
        btn_next = ctk.CTkButton(mid, text="›", width=64, height=140, corner_radius=16, font=nav_font,
                                 fg_color=CARD, hover_color=TILE, text_color=TEXT, border_width=1,
                                 border_color=BORDER, text_color_disabled=BORDER,
                                 command=lambda: go(pv.idx + 1))
        pic = ctk.CTkLabel(mid, text="", width=img_w, height=img_h)
        pic.grid(row=0, column=1, sticky="nsew")
        if multi:
            btn_back.grid(row=0, column=0, padx=(0, 6))
            btn_next.grid(row=0, column=2, padx=(6, 0))

        lbl_info = ctk.CTkLabel(win, text="", font=self.f_small, text_color=MUTED)
        lbl_info.pack(pady=(6, 8))

        # --- actions for the photo being shown
        bar = ctk.CTkFrame(win, fg_color="transparent")
        bar.pack(pady=(0, 6))
        btn_best = ctk.CTkButton(bar, height=38, width=210, corner_radius=10, font=self.f_btn,
                                 command=lambda: toggle_best())
        btn_view = ctk.CTkButton(bar, text=tr("pv.viewer"), height=38, corner_radius=10, font=self.f_body,
                                 fg_color=CARD, hover_color=TILE, text_color=TEXT, border_width=1,
                                 border_color=BORDER, command=lambda: self._open_path(photos[pv.idx].path))
        btn_close = ctk.CTkButton(bar, text=tr("pv.close"), height=38, width=90, corner_radius=10, font=self.f_body,
                                  fg_color=CARD, hover_color=TILE, text_color=TEXT, border_width=1,
                                  border_color=BORDER, command=self._close_preview)
        ctk.CTkLabel(win, text=tr("pv.hint") if multi else tr("pv.hint1"),
                     font=self.f_small, text_color=MUTED).pack(pady=(0, 12))

        def show():
            ph = photos[pv.idx]
            state = self._state(ph, g)
            win.title(tr("pv.title", file=os.path.basename(ph.path), app=tr("app.name")))
            gi = next((i for i, x in enumerate(self.groups) if x is g), None)
            if g is not None:
                lbl_pos.configure(text=tr("pv.pos", g=gi + 1 if gi is not None else "", i=pv.idx + 1,
                                          n=len(photos)))
            else:
                lbl_pos.configure(text=tr("pv.unique"))
            tag = {"best": ("pv.tag.best", GREEN), "remove": ("pv.tag.remove", RED)}[state]
            lbl_state.configure(text=tr(tag[0]), fg_color=tag[1])
            try:
                im = pv.cache.get(ph.path)
                if im is None:
                    im = pv.cache[ph.path] = self._load_large(ph.path, img_w, img_h)
                pv.img = ctk.CTkImage(light_image=im, size=im.size)
                pic.configure(image=pv.img, text="")
            except Exception as e:
                pv.img = None
                pic.configure(image=None, text=tr("pv.cannot", e=e), text_color=MUTED)
            m = ph.metrics
            info = (f"{os.path.basename(ph.path)}   ·   {ph.width}×{ph.height}   ·   {human_size(ph.file_size)}   ·   "
                    f"{tr('pv.sharp', s=format(m.get('sharpness', 0), '.1f'))}   ·   "
                    f"{tr('pv.faces', n=int(m.get('face_count', 0)))}")
            if g is not None:
                info = tr("tile.score", s=f"{ph.score:.0f}") + "   ·   " + info
                if state == "best" and ph.reason_keys:
                    info += f"   ·   {self._reasons_text(ph)}"
            lbl_info.configure(text=info)
            btn_back.configure(state="normal" if pv.idx > 0 else "disabled")
            btn_next.configure(state="normal" if pv.idx < len(photos) - 1 else "disabled")
            for wdg in (btn_best, btn_view, btn_close):
                wdg.pack_forget()
            if g is not None:
                if state == "best":
                    btn_best.configure(text=tr("pv.unmark"), fg_color=CARD, hover_color=TILE, text_color=TEXT,
                                       border_width=1, border_color=BORDER, text_color_disabled=MUTED,
                                       state="disabled" if self._is_only_best(ph, g) else "normal")
                else:
                    btn_best.configure(text=tr("pv.markbest"), fg_color=GREEN, hover_color=GREEN,
                                       text_color="white", border_width=0, state="normal")
                btn_best.pack(side="left", padx=6)
            btn_view.pack(side="left", padx=6)
            btn_close.pack(side="left", padx=6)

        def go(i):
            if 0 <= i < len(photos):
                pv.idx = i
                show()

        def toggle_best():
            ph = photos[pv.idx]
            self._set_best(g, ph, ph.remove)
            show()

        win.bind("<Left>", lambda e: go(pv.idx - 1))
        win.bind("<Right>", lambda e: go(pv.idx + 1))
        win.bind("<Escape>", lambda e: self._close_preview())
        win.protocol("WM_DELETE_WINDOW", self._close_preview)
        show()
        win.after(150, lambda: (win.lift(), win.focus_force()))

    # =============================================================== remove
    def _confirm(self, title: str, message: str, ok_text: str, danger: bool) -> bool:
        win = ctk.CTkToplevel(self, fg_color=CARD)
        win.title(title)
        fit(win, 480, 240, self)
        win.resizable(False, False)
        win.transient(self)
        result = {"ok": False}

        def done(v):
            result["ok"] = v
            win.destroy()

        ctk.CTkLabel(win, text=title, font=self.f_h2, text_color=TEXT, anchor="w").pack(
            fill="x", padx=26, pady=(24, 8))
        ctk.CTkLabel(win, text=message, font=self.f_body, text_color=MUTED, anchor="w", justify="left",
                     wraplength=420).pack(fill="x", padx=26)
        bar = ctk.CTkFrame(win, fg_color="transparent")
        bar.pack(side="bottom", fill="x", padx=26, pady=22)
        ctk.CTkButton(bar, text=ok_text, height=40, corner_radius=10, font=self.f_btn,
                      fg_color=RED if danger else ACCENT, hover_color=RED_HOVER if danger else ACCENT_HOVER,
                      command=lambda: done(True)).pack(side="right")
        ctk.CTkButton(bar, text=tr("confirm.cancel"), height=40, width=100, corner_radius=10, font=self.f_body,
                      fg_color="transparent", hover_color=TILE, text_color=TEXT, border_width=1,
                      border_color=BORDER, command=lambda: done(False)).pack(side="right", padx=10)
        win.bind("<Escape>", lambda e: done(False))
        win.protocol("WM_DELETE_WINDOW", lambda: done(False))

        def modal():
            try:
                win.lift()
                win.grab_set()
            except Exception:
                pass

        win.after(150, modal)
        self.wait_window(win)
        return result["ok"]

    def _remove_clicked(self):
        marked = self._marked()
        if not marked or self.busy:
            return
        self._close_preview()
        action = self._action_key()
        n, size = len(marked), human_size(sum(p.file_size for p in marked))
        if not self._confirm(trn("confirm.title", n),
                             trn(f"confirm.msg.{action}", n, size=size, folder=core.DUPLICATES_DIR_NAME),
                             trn("confirm.ok", n), danger=(action == "delete")):
            return
        self.busy = True
        self._refresh()
        self._set_status("status.removing", 0)
        groups, folder = self.groups, self.folder
        cache_path = self.cache.db_path if self.cache else None
        try:  # record of what was removed
            core.write_report(groups, self.failed, os.path.join(folder, core.REPORT_NAME), action)
        except Exception:
            pass

        def work():
            cache = None
            try:
                cache = core.PhotoCache(cache_path) if cache_path else None
                done, errs = core.apply_action(groups, folder, action, self._progress, cache=cache)
                self.q.put(("apply_done", done, errs, action))
            except Exception as e:
                self.q.put(("error", str(e)))
            finally:
                if cache:
                    cache.close()

        threading.Thread(target=work, daemon=True).start()

    def _apply_done(self, done, errs, action):
        self._close_preview()
        gone = {id(p) for p in done}
        kept = []
        for g in self.groups:
            left = [p for p in g.members if id(p) not in gone]
            if len(left) > 1:
                if left[0] is not g.best:        # the automatic best shot was removed: choose again
                    core.score_group(left)
                    left.sort(key=core._sort_key)
                g.best, g.others = left[0], left[1:]
                kept.append(g)
            else:
                self.uniques.extend(left)
        self.uniques.sort(key=lambda p: p.path.lower())
        self.groups = kept
        self.n_scanned -= len(done)
        gone_paths = {p.path for p in done}
        self._bases = OrderedDict((k, v) for k, v in self._bases.items() if k[0] not in gone_paths)
        self.busy = False
        n_done, freed = len(done), sum(p.file_size for p in done)

        def removed_text():
            msg = trn("banner.removed", n_done, size=human_size(freed),
                      verb=tr("verb." + action, folder=core.DUPLICATES_DIR_NAME))
            if errs:
                msg += "\n" + tr("banner.errors", n=len(errs), list=";  ".join(errs[:3]))
            return msg

        self._set_status("status.cleanup_done", 1)
        self._show_banner(removed_text, "error" if errs else "ok")
        self._refresh()
        self._rebuild(page=self._cur_page)

    # ============================================================== settings
    def _open_settings(self):
        """Settings window: which graphics card may be used."""
        old = getattr(self, "_settings", None)
        try:
            if old is not None and old.winfo_exists():
                old.lift()
                return
        except Exception:
            pass
        w = 500
        win = self._settings = ctk.CTkToplevel(self, fg_color=BG)
        win.title(tr("set.title"))
        win.transient(self)
        ctk.CTkLabel(win, text=tr("set.title"), font=self.f_h1, text_color=TEXT, anchor="w").pack(
            fill="x", padx=28, pady=(20, 8))
        ctk.CTkButton(win, text=tr("about.close"), height=36, width=96, corner_radius=10, font=self.f_body,
                      fg_color=CARD, hover_color=TILE, text_color=TEXT, border_width=1, border_color=BORDER,
                      command=win.destroy).pack(side="bottom", pady=(12, 18))
        body = ScrollBody(win)
        body.pack(fill="both", expand=True, padx=(28, 12))
        card = ctk.CTkFrame(body, fg_color=CARD, corner_radius=16, border_width=1, border_color=BORDER)
        card.pack(fill="x", padx=(0, 16))
        ctk.CTkLabel(card, text=tr("set.gpu"), font=self.f_h2, text_color=TEXT, anchor="w").pack(
            fill="x", padx=18, pady=(12, 0))
        body.wrap(ctk.CTkLabel(card, text=tr("set.gpu.text"), font=self.f_small, text_color=MUTED, anchor="w",
                               height=0, justify="left", wraplength=w - 100), 60).pack(fill="x", padx=18, pady=(2, 6))
        cards = gpu.devices()
        found = tr("set.found", name=", ".join(dict.fromkeys(d.name for d in cards))) if cards else tr("set.notfound")
        body.wrap(ctk.CTkLabel(card, text=found, font=self.f_small, text_color=GREEN if cards else MUTED,
                               anchor="w", height=0, justify="left", wraplength=w - 100), 60).pack(fill="x", padx=18, pady=(0, 8))
        rows = ctk.CTkFrame(card, fg_color="transparent")
        rows.pack(fill="x", padx=12, pady=(0, 12))
        note = ctk.CTkLabel(body, text="", font=self.f_small, height=0, justify="left", anchor="w",
                            wraplength=w - 60)
        body.wrap(note, 24).pack(fill="x", padx=2, pady=(10, 0))

        def choose(m):
            gpu.set_mode(m)
            show()

        def show():
            for ch in rows.winfo_children():
                ch.destroy()
            for m in gpu.MODES:
                usable = m in ("auto", "off") or gpu.pick(m) is not None
                on = m == gpu.mode
                row = ctk.CTkFrame(rows, fg_color=SELECTED if on else TILE, corner_radius=10, border_width=1,
                                   border_color=ACCENT if on else TILE)
                row.pack(fill="x", pady=2)
                dot = ctk.CTkFrame(row, width=16, height=16, corner_radius=8, border_width=5 if on else 2,
                                   fg_color=CARD, border_color=ACCENT if on else BORDER)
                dot.pack(side="left", padx=(14, 0), pady=14)
                texts = ctk.CTkFrame(row, fg_color="transparent")
                texts.pack(side="left", fill="x", expand=True, padx=12, pady=6)
                a = ctk.CTkLabel(texts, text=tr("set." + m), font=self.f_body, height=18, anchor="w",
                                 text_color=TEXT if usable else MUTED)
                b = ctk.CTkLabel(texts, text=tr(f"set.{m}.d") if usable else tr("set.missing"),
                                 font=self.f_small, height=16, anchor="w", text_color=MUTED)
                a.pack(fill="x")
                b.pack(fill="x")
                if usable:
                    for part in (row, dot, texts, a, b):
                        part.bind("<Button-1>", lambda e, k=m: choose(k))
            if gpu.crashed:
                note.configure(text=tr("set.crashed"), text_color=RED)
            elif gpu.needs_restart():
                note.configure(text=tr("set.restart", name=gpu.pick(gpu.mode).name), text_color=ACCENT)
            elif gpu.last_used:
                note.configure(text=tr("set.last.gpu", name=gpu.last_used), text_color=MUTED)
            elif gpu.last_reason != "none":
                note.configure(text=tr("set.last.cpu", why=tr("set.why." + gpu.last_reason)), text_color=MUTED)

        show()
        if not note.cget("text"):
            note.configure(text=" \n ")          # room for a message that appears after a click
        fit_to_content(win, body, w, self, (400, 300))
        body.bind_keys(win)
        win.bind("<Escape>", lambda e: win.destroy())
        win.after(150, lambda: (win.lift(), win.focus_force()))

    # ================================================================= about
    def _open_about(self):
        """About window: name, version, author, project link."""
        old = getattr(self, "_about", None)
        try:
            if old is not None and old.winfo_exists():
                old.lift()
                return
        except Exception:
            pass
        w = 460
        win = self._about = ctk.CTkToplevel(self, fg_color=CARD)
        win.title(tr("about.title", name=tr("app.name")))
        win.transient(self)
        bar = ctk.CTkFrame(win, fg_color="transparent")
        bar.pack(side="bottom", pady=(16, 24))
        ctk.CTkButton(bar, text=tr("about.github"), height=38, corner_radius=10, font=self.f_btn,
                      fg_color=ACCENT, hover_color=ACCENT_HOVER,
                      command=lambda: webbrowser.open(APP_REPO_URL)).pack(side="left", padx=6)
        ctk.CTkButton(bar, text=tr("about.close"), height=38, width=96, corner_radius=10, font=self.f_body,
                      fg_color="transparent", hover_color=TILE, text_color=TEXT, border_width=1,
                      border_color=BORDER, command=win.destroy).pack(side="left", padx=6)
        body = ScrollBody(win)
        body.pack(fill="both", expand=True)

        ctk.CTkLabel(body, text="◆", font=ctk.CTkFont(size=54), text_color=ACCENT).pack(pady=(30, 0))
        ctk.CTkLabel(body, text=tr("app.name"), font=self.f_h1, text_color=TEXT).pack(pady=(4, 0))
        ctk.CTkLabel(body, text=tr("about.version", v=APP_VERSION), font=self.f_body,
                     text_color=TEXT).pack(pady=(4, 0))
        ctk.CTkLabel(body, text=tr("about.released", date=changelog.format_date(changelog.LATEST["date"],
                                                                                 i18n.get_language())),
                     font=self.f_small, text_color=MUTED).pack(pady=(1, 0))
        ctk.CTkButton(body, text=tr("about.changelog"), width=92, height=26, corner_radius=8, font=self.f_small,
                      fg_color="transparent", hover_color=TILE, text_color=ACCENT, border_width=1,
                      border_color=BORDER, command=self._open_changelog).pack(pady=(10, 0))
        ctk.CTkLabel(body, text=tr("app.tagline"), font=self.f_body, text_color=TEXT).pack(pady=(16, 0))
        ctk.CTkFrame(body, height=1, fg_color=BORDER).pack(fill="x", padx=40, pady=18)

        ctk.CTkLabel(body, text=tr("about.desc"), font=self.f_body, text_color=MUTED, justify="center",
                     wraplength=w - 90).pack(padx=40)
        who = ctk.CTkLabel(body, text=tr("about.created", author=APP_AUTHOR), font=self.f_h2, text_color=ACCENT,
                           cursor="hand2")
        who.pack(pady=(20, 0))
        who.bind("<Button-1>", lambda e: webbrowser.open(APP_URL))
        ctk.CTkLabel(body, text=tr("about.built", libs=APP_LIBS), font=self.f_small, text_color=MUTED,
                     justify="center", wraplength=w - 90).pack(pady=(14, 0))
        ctk.CTkLabel(body, text=tr("about.copyright", year=APP_YEAR, author=APP_AUTHOR), font=self.f_small,
                     text_color=MUTED).pack(pady=(6, 0))

        fit_to_content(win, body, w, self, (380, 300))
        body.bind_keys(win)
        win.bind("<Escape>", lambda e: win.destroy())
        win.after(150, lambda: (win.lift(), win.focus_force()))

    def _close_about(self):
        for name in ("_changelog", "_about", "_settings"):
            win = getattr(self, name, None)
            setattr(self, name, None)
            try:
                if win is not None and win.winfo_exists():
                    win.destroy()
            except Exception:
                pass

    # ============================================================= changelog
    def _open_changelog(self):
        """Changelog window: every version's changes, one page per PER_PAGE versions."""
        old = getattr(self, "_changelog", None)
        try:
            if old is not None and old.winfo_exists():
                old.lift()
                return
        except Exception:
            pass
        lang = i18n.get_language()
        entries = changelog.CHANGELOG
        per = max(1, changelog.PER_PAGE)
        n_pages = max(1, -(-len(entries) // per))
        w = 700
        win = self._changelog = ctk.CTkToplevel(self, fg_color=BG)
        win.title(f"{tr('cl.title')}  —  {tr('app.name')}")
        win.transient(self)
        st = SimpleNamespace(page=0)

        ctk.CTkLabel(win, text=tr("cl.title"), font=self.f_h1, text_color=TEXT, anchor="w").pack(
            fill="x", padx=30, pady=(20, 0))
        ctk.CTkLabel(win, text=tr("cl.subtitle"), font=self.f_body, text_color=MUTED, anchor="w").pack(
            fill="x", padx=30, pady=(2, 10))

        # bottom rows first, so they stay visible when the window is small
        ctk.CTkLabel(win, text=tr("cl.hint"), font=self.f_small, text_color=MUTED).pack(side="bottom", pady=(0, 12))
        ctk.CTkButton(win, text=tr("about.close"), height=36, width=96, corner_radius=10, font=self.f_body,
                      fg_color=CARD, hover_color=TILE, text_color=TEXT, border_width=1, border_color=BORDER,
                      command=win.destroy).pack(side="bottom", pady=(8, 6))
        pager = ctk.CTkFrame(win, fg_color="transparent")
        pager.pack(side="bottom", pady=(12, 0))
        body = ScrollBody(win)
        body.pack(fill="both", expand=True, padx=(30, 12))

        def render():
            for ch in body.winfo_children():
                ch.destroy()
            first = st.page * per
            for idx in range(first, min(first + per, len(entries))):
                e = entries[idx]
                card = ctk.CTkFrame(body, fg_color=CARD, corner_radius=16, border_width=1, border_color=BORDER)
                card.pack(fill="x", padx=(0, 18), pady=(0, 12))
                head = ctk.CTkFrame(card, fg_color="transparent")
                head.pack(fill="x", padx=22, pady=(14, 0))
                ctk.CTkLabel(head, text=tr("cl.version", v=e["version"]), font=self.f_h1,
                             text_color=TEXT).pack(side="left")
                if idx == 0:
                    ctk.CTkLabel(head, text=tr("cl.latest"), font=self.f_step, text_color="white",
                                 fg_color=GREEN, corner_radius=10, width=58, height=22).pack(side="left", padx=12)
                ctk.CTkLabel(card, text=tr("about.released", date=changelog.format_date(e["date"], lang)),
                             font=self.f_small, text_color=MUTED, anchor="w").pack(fill="x", padx=22, pady=(2, 0))
                title = changelog.pick(e.get("title", {}), lang)
                if title:
                    body.wrap(ctk.CTkLabel(card, text=title, font=self.f_h2, text_color=ACCENT, anchor="w",
                                           justify="left", wraplength=w - 120), 70).pack(
                        fill="x", padx=22, pady=(8, 2))
                items = changelog.pick(e.get("changes", {}), lang)
                lines = ctk.CTkFrame(card, fg_color="transparent")
                lines.pack(fill="x", padx=22, pady=(4, 14))
                for text in items:
                    row = ctk.CTkFrame(lines, fg_color="transparent")
                    row.pack(fill="x", pady=3)
                    ctk.CTkLabel(row, text="•", font=self.f_body, text_color=ACCENT, width=16, height=0,
                                 anchor="n").pack(side="left", anchor="n")
                    body.wrap(ctk.CTkLabel(row, text=text, font=self.f_body, text_color=TEXT, anchor="w", height=0,
                                           justify="left", wraplength=w - 140), 90).pack(side="left", fill="x", expand=True)
            for ch in pager.winfo_children():
                ch.destroy()

            def chip(label, cmd, active=False, enabled=True, width=38):
                ctk.CTkButton(pager, text=label, width=width, height=32, corner_radius=10, font=self.f_body,
                              fg_color=ACCENT if active else "transparent",
                              hover_color=ACCENT_HOVER if active else TILE,
                              text_color="white" if active else TEXT, text_color_disabled=BORDER,
                              border_width=1, border_color=ACCENT if active else BORDER, command=cmd,
                              state="normal" if enabled else "disabled").pack(side="left", padx=2)

            chip("‹", lambda: go(st.page - 1), enabled=st.page > 0, width=36)
            for k in self._pager_items(n_pages, st.page):
                if k is None:
                    ctk.CTkLabel(pager, text="…", text_color=MUTED, width=22).pack(side="left")
                else:
                    chip(str(k + 1), (lambda kk=k: go(kk)), active=(k == st.page))
            chip("›", lambda: go(st.page + 1), enabled=st.page < n_pages - 1, width=36)
            body.natural_height()          # wrap the new texts
            body.top()

        def go(page):
            if 0 <= page < n_pages and page != st.page:
                st.page = page
                render()

        render()
        fit_to_content(win, body, w, self, (440, 320), 760)
        body.bind_keys(win)
        win.bind("<Left>", lambda e: go(st.page - 1))
        win.bind("<Right>", lambda e: go(st.page + 1))
        win.bind("<Escape>", lambda e: win.destroy())
        win.after(150, lambda: (win.lift(), win.focus_force()))

    # ================================================================ misc
    @staticmethod
    def _open_path(path):
        try:
            if sys.platform.startswith("win"):
                os.startfile(path)  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path])
        except Exception:
            pass


def main():
    App().mainloop()


if __name__ == "__main__":
    main()
