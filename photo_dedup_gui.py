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
import subprocess
import sys
import threading
from tkinter import filedialog
from collections import OrderedDict
from types import SimpleNamespace
from typing import Dict, List, Optional, Tuple

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageFont, ImageOps

import dedup_core as core

APP_NAME = "Photo Deduplicator"
APP_TAGLINE = "Keep the best photo. Remove the rest."
APP_AUTHOR = "beloncfy"
APP_URL = "https://github.com/beloncfy"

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
AMBER = ("#d97706", "#f59e0b")
BADGE_RGB = {"best": (22, 163, 74), "remove": (220, 38, 38), "keep": (217, 119, 6)}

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
LEVEL_NAMES = {"Strict": "strict", "Normal": "normal", "Loose": "loose"}
LEVEL_HINTS = {
    "Strict": "Only exact or near-identical copies.",
    "Normal": "Copies, resized and re-saved versions, small exposure changes.",
    "Loose": "Also burst shots with small pose or framing changes.",
}
ACTIONS = {
    f"Moved to {core.DUPLICATES_DIR_NAME} folder": "move",
    "Sent to Recycle Bin": "recycle",
    "Deleted permanently": "delete",
}


def human_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def _badge_font(size: int):
    for name in ("segoeuib.ttf", "seguisym.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except Exception:
            continue
    return ImageFont.load_default()


_BADGE_FONT = None


def compose_tile_image(base: Image.Image, state: str) -> Image.Image:
    """Rounded thumbnail with a status pill drawn on top."""
    global _BADGE_FONT
    if _BADGE_FONT is None:
        _BADGE_FONT = _badge_font(13)
    img = base.copy()
    if state in BADGE_RGB:
        text = {"best": "BEST SHOT", "remove": "REMOVE", "keep": "KEEP"}[state]
        d = ImageDraw.Draw(img)
        try:
            l, t, r, b = d.textbbox((0, 0), text, font=_BADGE_FONT)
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
        d.text((21 + star - l, 10 + (h - (b - t)) // 2 - t), text, font=_BADGE_FONT, fill="white")
    return img


def rounded_thumb(src: Optional[Image.Image], w: int = THUMB_W, h: int = THUMB_H) -> Image.Image:
    """Cover-crop to w x h with rounded corners (transparent outside)."""
    if src is None:
        img = Image.new("RGBA", (w, h), (128, 128, 128, 60))
        ImageDraw.Draw(img).text((w // 2 - 30, h // 2 - 6), "no preview", fill=(140, 140, 140))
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
        super().__init__(fg_color=BG)
        self.title(f"{APP_NAME}  —  by {APP_AUTHOR}")
        self.geometry("1360x860")
        self.minsize(1000, 660)

        self.f_logo = ctk.CTkFont(size=21, weight="bold")
        self.f_h1 = ctk.CTkFont(size=22, weight="bold")
        self.f_h2 = ctk.CTkFont(size=15, weight="bold")
        self.f_step = ctk.CTkFont(size=12, weight="bold")
        self.f_body = ctk.CTkFont(size=13)
        self.f_small = ctk.CTkFont(size=11)
        self.f_stat = ctk.CTkFont(size=24, weight="bold")
        self.f_btn = ctk.CTkFont(size=14, weight="bold")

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
        self._build_sidebar()
        self._build_main()
        self._refresh()
        self.after(100, self._poll)
        self.after(300, self._pump)

    # ================================================================= sidebar
    def _build_sidebar(self):
        sb = ctk.CTkFrame(self, width=320, corner_radius=0, fg_color=SIDEBAR, border_width=0)
        sb.grid(row=0, column=0, sticky="nsw")
        sb.pack_propagate(False)
        px = 26

        logo = ctk.CTkFrame(sb, fg_color="transparent")
        logo.pack(fill="x", padx=px, pady=(22, 0))
        ctk.CTkLabel(logo, text="◆", font=self.f_logo, text_color=ACCENT).pack(side="left")
        ctk.CTkLabel(logo, text=f"  {APP_NAME}", font=self.f_logo, text_color=TEXT).pack(side="left")
        ctk.CTkLabel(sb, text=APP_TAGLINE, font=self.f_body, text_color=MUTED, anchor="w").pack(
            fill="x", padx=px, pady=(0, 18))

        # --- step 1: folder
        self._step(sb, "1", "Choose a folder", px)
        self.btn_folder = ctk.CTkButton(sb, text="Choose folder…", height=40, corner_radius=10,
                                        font=self.f_btn, fg_color=TILE, hover_color=BORDER,
                                        text_color=TEXT, border_width=1, border_color=BORDER,
                                        command=self._choose_folder)
        self.btn_folder.pack(fill="x", padx=px, pady=(8, 6))
        self.lbl_folder = ctk.CTkLabel(sb, text="No folder selected", font=self.f_small, text_color=MUTED,
                                       anchor="w", justify="left", wraplength=260)
        self.lbl_folder.pack(fill="x", padx=px)
        self.sw_sub = ctk.CTkSwitch(sb, text="Include subfolders", font=self.f_body, progress_color=ACCENT)
        self.sw_sub.pack(anchor="w", padx=px, pady=(8, 16))

        # --- step 2: similarity + scan
        self._step(sb, "2", "How similar?", px)
        self.seg_level = ctk.CTkSegmentedButton(sb, values=list(LEVEL_NAMES), height=34, font=self.f_body,
                                                selected_color=ACCENT, selected_hover_color=ACCENT_HOVER,
                                                command=self._on_level_change)
        self.seg_level.set("Normal")
        self.seg_level.pack(fill="x", padx=px, pady=(8, 4))
        self.lbl_hint = ctk.CTkLabel(sb, text=LEVEL_HINTS["Normal"], font=self.f_small, text_color=MUTED,
                                     anchor="w", justify="left", wraplength=260)
        self.lbl_hint.pack(fill="x", padx=px, pady=(0, 12))

        self.btn_scan = ctk.CTkButton(sb, text="Scan photos", height=46, corner_radius=12, font=self.f_btn,
                                      fg_color=ACCENT, hover_color=ACCENT_HOVER, command=self._scan_clicked)
        self.btn_scan.pack(fill="x", padx=px)
        self.pb = ctk.CTkProgressBar(sb, height=6, corner_radius=3, progress_color=ACCENT)
        self.pb.set(0)
        self.lbl_status = ctk.CTkLabel(sb, text="", font=self.f_small, text_color=MUTED, anchor="w",
                                       justify="left", wraplength=260)

        # --- bottom: step 3 + theme
        bottom = ctk.CTkFrame(sb, fg_color="transparent")
        bottom.pack(side="bottom", fill="x", padx=px, pady=(0, 16))
        foot = ctk.CTkFrame(bottom, fg_color="transparent")
        foot.pack(side="bottom", fill="x", pady=(14, 0))
        self.sw_dark = ctk.CTkSwitch(foot, text="Dark mode", font=self.f_small, progress_color=ACCENT,
                                     command=lambda: ctk.set_appearance_mode(
                                         "dark" if self.sw_dark.get() else "light"))
        if ctk.get_appearance_mode() == "Dark":
            self.sw_dark.select()
        self.sw_dark.pack(side="left")
        credit = ctk.CTkLabel(foot, text=f"Made by {APP_AUTHOR}", font=self.f_small,
                              text_color=MUTED, cursor="hand2")
        credit.pack(side="right")
        credit.bind("<Button-1>", lambda e: self._open_path(APP_URL))
        self.btn_remove = ctk.CTkButton(bottom, text="Remove duplicates", height=50, corner_radius=12,
                                        font=self.f_btn, fg_color=RED, hover_color=RED_HOVER,
                                        command=self._remove_clicked)
        self.btn_remove.pack(side="bottom", fill="x")
        self.opt_action = ctk.CTkOptionMenu(bottom, values=list(ACTIONS), height=36, corner_radius=10,
                                            font=self.f_body, fg_color=TILE, button_color=BORDER,
                                            button_hover_color=MUTED, text_color=TEXT,
                                            dropdown_font=self.f_body)
        self.opt_action.pack(side="bottom", fill="x", pady=(6, 10))
        ctk.CTkLabel(bottom, text="Duplicates will be", font=self.f_small, text_color=MUTED,
                     anchor="w").pack(side="bottom", fill="x")
        step3 = ctk.CTkFrame(bottom, fg_color="transparent")
        step3.pack(side="bottom", fill="x", pady=(0, 6))
        self._step(step3, "3", "Clean up", 0)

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
        self.lbl_title = ctk.CTkLabel(head, text="Review", font=self.f_h1, text_color=TEXT)
        self.lbl_title.pack(side="left")
        ctk.CTkLabel(head, text="Scroll  ·  PageUp / PageDown  ·  Home / End", font=self.f_small,
                     text_color=MUTED).pack(side="right")

        stats = ctk.CTkFrame(main, fg_color="transparent")
        stats.grid(row=1, column=0, sticky="ew", pady=(16, 12))
        self.stat_vals = {}
        for i, (key, label, color) in enumerate((("photos", "Photos scanned", TEXT),
                                                 ("groups", "Similar groups", ACCENT),
                                                 ("remove", "Duplicates to remove", RED),
                                                 ("space", "Space to free", GREEN))):
            stats.grid_columnconfigure(i, weight=1, uniform="s")
            c = ctk.CTkFrame(stats, fg_color=CARD, corner_radius=14, border_width=1, border_color=BORDER)
            c.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else 6, 0 if i == 3 else 6))
            v = ctk.CTkLabel(c, text="–", font=self.f_stat, text_color=color, anchor="w")
            v.pack(fill="x", padx=18, pady=(14, 0))
            ctk.CTkLabel(c, text=label, font=self.f_small, text_color=MUTED, anchor="w").pack(
                fill="x", padx=18, pady=(0, 14))
            self.stat_vals[key] = v

        self.banner = ctk.CTkFrame(main, fg_color=CARD, corner_radius=12, border_width=1, border_color=BORDER)
        self.banner_lbl = ctk.CTkLabel(self.banner, text="", font=self.f_body, anchor="w", justify="left")
        self.banner_lbl.pack(side="left", fill="x", expand=True, padx=16, pady=10)
        ctk.CTkButton(self.banner, text="✕", width=30, height=30, fg_color="transparent", hover_color=TILE,
                      text_color=MUTED, command=lambda: self.banner.grid_remove()).pack(side="right", padx=8)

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

        self._empty_state("Find your best shots",
                          "Choose a folder on the left and press  Scan photos.\n"
                          "The best photo of every group is marked green, duplicates red.")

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

    def _show_banner(self, text, kind="info"):
        color = {"info": TEXT, "ok": GREEN, "error": RED}[kind]
        self.banner_lbl.configure(text=text, text_color=color)
        self.banner.grid(row=2, column=0, sticky="ew", pady=(0, 12))

    # ================================================================== state
    def _marked(self) -> List[core.PhotoInfo]:
        return [p for g in self.groups for p in g.others if p.remove]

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
            self.lbl_title.configure(text="Review")
        elif self.groups:
            self.lbl_title.configure(text=f"{len(self.groups)} groups of similar photos")
        else:
            self.lbl_title.configure(text="No duplicates found")
        if marked and not self.busy:
            self.btn_remove.configure(state="normal", fg_color=RED,
                                      text=f"Remove {len(marked)} duplicates  ·  {human_size(size)}")
        else:
            self.btn_remove.configure(state="disabled", fg_color=TILE, text_color_disabled=MUTED,
                                      text="Remove duplicates")
        st = "disabled" if self.busy else "normal"
        self.btn_folder.configure(state=st)
        self.seg_level.configure(state=st)
        self.sw_sub.configure(state=st)
        self.btn_scan.configure(text="Cancel scan" if self.busy else "Scan photos",
                                fg_color=MUTED if self.busy else ACCENT)

    def _set_status(self, text, progress: Optional[float] = None):
        self.lbl_status.configure(text=text)
        if not self.lbl_status.winfo_ismapped():
            self.pb.pack(fill="x", padx=26, pady=(10, 4))
            self.lbl_status.pack(fill="x", padx=26)
        if progress is not None:
            self.pb.set(progress)

    # =================================================================== scan
    def _choose_folder(self):
        d = filedialog.askdirectory(title="Choose a photo folder")
        if d:
            self.set_folder(d)

    def set_folder(self, path: str):
        self.folder = os.path.normpath(path)
        self.lbl_folder.configure(text=self.folder, text_color=TEXT)

    def _scan_clicked(self):
        if self.busy:
            self.cancel_flag = True
            self._set_status("Cancelling…")
        else:
            self._scan()

    def _on_level_change(self, value):
        self.lbl_hint.configure(text=LEVEL_HINTS[value])
        # Already scanned this folder: regroup right away (fast, the analysis is reused).
        if not self.busy and self.n_scanned and self._ctx() == self._scan_ctx:
            self._scan()

    def _ctx(self) -> Tuple[str, bool]:
        return os.path.normcase(os.path.abspath(self.folder)), bool(self.sw_sub.get())

    def _scan(self):
        if not self.folder or not os.path.isdir(self.folder):
            self._show_banner("Choose a photo folder first.", "error")
            return
        self.banner.grid_remove()
        self._close_preview()
        level = LEVEL_NAMES[self.seg_level.get()]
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
            self._empty_state("Regrouping…", f"Using “{self.seg_level.get()}” similarity with the saved analysis.")
        else:
            self._empty_state("Scanning…", "Checking sharpness, exposure, faces and composition of every photo.")
        self._set_status("Starting…", 0)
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
                    self._set_status(f"{k} of {n}  ·  {msg}", k / n if n else 1)
                elif item[0] == "scan_done":
                    self._scan_done(*item[1:])
                elif item[0] == "apply_done":
                    self._apply_done(*item[1:])
                elif item[0] == "error":
                    self.busy = False
                    self._refresh()
                    if item[1] == "Cancelled":
                        self._set_status("Scan cancelled.")
                        self._empty_state("Scan cancelled",
                                          "Press  Scan photos  to continue where you left off.")
                    else:
                        self._set_status("Something went wrong.")
                        self._show_banner(item[1], "error")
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
        status = f"Done. {len(ok)} photos scanned."
        if failed:
            status += f" {len(failed)} could not be read and were skipped."
        self._set_status(status, 1)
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
            self._end_lbl = ctk.CTkLabel(self.gallery, text="—  end of list  —", font=self.f_small,
                                         text_color=MUTED)
            self._end_lbl.pack(pady=(4, 16))

    # ---- (re)building the window
    def _rebuild(self, page: int = 0, bottom: bool = False):
        """Start the window at `page` (the list is rebuilt: new scan, removal, window resize, page jump)."""
        self._clear_gallery()
        self._secs = self._sections()
        self._compute_pages()
        if not self._secs:
            if self.n_scanned:
                self._empty_state("No photos found",
                                  "This folder has no JPG, PNG or HEIC photos.\n"
                                  "Tick  Include subfolders  to search inside folders too.")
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
        key = (n, self._cur_page, lo, hi)
        if key == self._pager_key:
            return
        self._pager_key = key
        self.pager.grid()
        cur = self._cur_page
        a = self._page_first[cur]
        self.lbl_range.configure(text=f"Photos {a + 1}–{a + self._page_count[cur]} of {self._total_photos}")
        self.lbl_loaded.configure(text=f"Pages {lo + 1}–{hi + 1} loaded" if hi > lo else f"Page {lo + 1} loaded")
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
        self._cur_card = card   # shown by the caller (_show_card) once it is complete
        head = ctk.CTkFrame(card, fg_color="transparent")
        head.pack(fill="x", padx=18, pady=(14, 8))
        ctk.CTkLabel(head, text=title, font=self.f_h2, text_color=TEXT).pack(side="left")
        sub = ctk.CTkLabel(head, text=subtitle, font=self.f_small, text_color=MUTED)
        sub.pack(side="left", padx=12)
        grid = ctk.CTkFrame(card, fg_color="transparent")
        grid.pack(fill="x", padx=12, pady=(0, 14))
        return card, grid, sub

    @staticmethod
    def _group_subtitle(g: core.Group) -> str:
        n_rm = sum(1 for p in g.others if p.remove)
        s = f"{len(g.members)} similar photos  ·  keeping the best"
        if n_rm:
            s += f"  ·  removing {n_rm}"
        if n_rm < len(g.others):
            s += f"  ·  also keeping {len(g.others) - n_rm}"
        return s

    def _group_card(self, gi: int):
        g = self.groups[gi]
        _, grid, sub = self._card(f"Group {gi + 1}", self._group_subtitle(g))
        self._group_views[id(g)] = (grid, sub)
        self._cur_gid = id(g)
        self._fill_group(grid, sub, g)

    def _refresh_group(self, g: Optional[core.Group]):
        """Redraw the gallery card of one group (the rest of the list is left alone)."""
        view = self._group_views.get(id(g)) if g is not None else None
        if view:
            try:
                if view[0].winfo_exists():
                    self._fill_group(view[0], view[1], g)
            except Exception:
                pass

    def _fill_group(self, grid, sub, g: core.Group):
        for w in grid.winfo_children():
            w.destroy()
        sub.configure(text=self._group_subtitle(g))
        for k, p in enumerate(g.members):
            self._tile(grid, p, k, g)

    def _unique_card(self, a, b):
        _, grid, _ = self._card("Unique photos", f"no similar photo found  ·  always kept  ·  {a + 1}–{b} of "
                                                 f"{len(self.uniques)}")
        for k, p in enumerate(self.uniques[a:b]):
            self._tile(grid, p, k, None)

    def _failed_card(self):
        _, grid, _ = self._card(f"Unreadable files ({len(self.failed)})", "skipped and left untouched")
        for p in self.failed[:200]:
            ctk.CTkLabel(grid, text=f"{os.path.relpath(p.path, self.folder)}   —   {p.error}",
                         font=self.f_small, text_color=MUTED, anchor="w").pack(fill="x", padx=6)

    @staticmethod
    def _state(p, g) -> str:
        if g is None:
            return "unique"
        if p is g.best:
            return "best"
        return "remove" if p.remove else "keep"

    def _tile(self, grid, p: core.PhotoInfo, k: int, g: Optional[core.Group]):
        state = self._state(p, g)
        border = {"best": GREEN, "remove": RED, "keep": AMBER, "unique": TILE}[state]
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
            meta = f"Score {p.score:.0f}  ·  " + meta
        ctk.CTkLabel(tile, text=meta, font=self.f_small, text_color=MUTED, anchor="w").pack(fill="x", padx=12)

        if state == "best":
            ctk.CTkLabel(tile, text=p.reasons or "best overall", font=self.f_small, text_color=GREEN,
                         anchor="w", justify="left", wraplength=self._tw).pack(fill="x", padx=12, pady=(0, 10))
        elif state in ("remove", "keep"):
            row = ctk.CTkFrame(tile, fg_color="transparent")
            row.pack(fill="x", padx=10, pady=(4, 10))
            cb = ctk.CTkCheckBox(row, text="Remove", font=self.f_small, width=20, checkbox_width=18,
                                 checkbox_height=18, corner_radius=5, fg_color=RED, hover_color=RED_HOVER,
                                 command=lambda: self._toggle(p, bool(cb.get()), g))
            if p.remove:
                cb.select()
            cb.pack(side="left")
            ctk.CTkButton(row, text="Set as best", width=96, height=28, corner_radius=8, font=self.f_small,
                          fg_color="transparent", hover_color=BORDER, text_color=TEXT, border_width=1,
                          border_color=BORDER, command=lambda: self._make_best(g, p)).pack(side="right")
        else:
            ctk.CTkFrame(tile, fg_color="transparent", height=8).pack()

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
    def _toggle(self, p, value, g):
        p.remove = value
        self._refresh_group(g)
        self._refresh()

    def _make_best(self, g: core.Group, p: core.PhotoInfo):
        if g is None or p is g.best:
            return
        old = g.best
        g.others = [old] + [o for o in g.others if o is not p]
        old.remove, old.reasons = True, ""
        g.best, p.remove, p.reasons = p, False, "chosen by you"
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

        w = 1120
        h = max(640, min(860, self.winfo_screenheight() - 110))
        img_w, img_h = w - 200, h - 250
        win = self._preview = ctk.CTkToplevel(self, fg_color=BG)
        win.geometry(f"{w}x{h}+{max(0, self.winfo_rootx() + 60)}+{max(0, self.winfo_rooty() + 20)}")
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
        chk_var = ctk.BooleanVar(value=True)
        chk = ctk.CTkCheckBox(bar, text="Remove this photo", variable=chk_var, font=self.f_body,
                              checkbox_width=22, checkbox_height=22, corner_radius=6, fg_color=RED,
                              hover_color=RED_HOVER, command=lambda: toggle())
        btn_best = ctk.CTkButton(bar, text="★  Set as best shot", height=38, corner_radius=10, font=self.f_btn,
                                 fg_color=GREEN, hover_color=GREEN, command=lambda: make_best())
        btn_view = ctk.CTkButton(bar, text="Open in photo viewer", height=38, corner_radius=10, font=self.f_body,
                                 fg_color=CARD, hover_color=TILE, text_color=TEXT, border_width=1,
                                 border_color=BORDER, command=lambda: self._open_path(photos[pv.idx].path))
        btn_close = ctk.CTkButton(bar, text="Close", height=38, width=90, corner_radius=10, font=self.f_body,
                                  fg_color=CARD, hover_color=TILE, text_color=TEXT, border_width=1,
                                  border_color=BORDER, command=self._close_preview)
        ctk.CTkLabel(win, text="←  →  switch photo   ·   Esc  close" if multi else "Esc  close",
                     font=self.f_small, text_color=MUTED).pack(pady=(0, 12))

        def show():
            ph = photos[pv.idx]
            state = self._state(ph, g)
            win.title(f"{os.path.basename(ph.path)}  —  {APP_NAME}")
            gi = next((i for i, x in enumerate(self.groups) if x is g), None)
            if g is not None:
                lbl_pos.configure(text=f"Group {gi + 1 if gi is not None else ''}   ·   photo {pv.idx + 1} of "
                                       f"{len(photos)}")
            else:
                lbl_pos.configure(text="Unique photo")
            tag = {"best": ("★  BEST SHOT", GREEN), "remove": ("DUPLICATE · will be removed", RED),
                   "keep": ("DUPLICATE · keeping", AMBER), "unique": ("UNIQUE · kept", MUTED)}[state]
            lbl_state.configure(text=tag[0], fg_color=tag[1])
            try:
                im = pv.cache.get(ph.path)
                if im is None:
                    im = pv.cache[ph.path] = self._load_large(ph.path, img_w, img_h)
                pv.img = ctk.CTkImage(light_image=im, size=im.size)
                pic.configure(image=pv.img, text="")
            except Exception as e:
                pv.img = None
                pic.configure(image=None, text=f"Cannot display this photo\n{e}", text_color=MUTED)
            m = ph.metrics
            info = (f"{os.path.basename(ph.path)}   ·   {ph.width}×{ph.height}   ·   {human_size(ph.file_size)}   ·   "
                    f"sharpness {m.get('sharpness', 0):.1f}   ·   faces {int(m.get('face_count', 0))}")
            if g is not None:
                info = f"Score {ph.score:.0f}   ·   " + info
                if state == "best" and ph.reasons:
                    info += f"   ·   {ph.reasons}"
            lbl_info.configure(text=info)
            btn_back.configure(state="normal" if pv.idx > 0 else "disabled")
            btn_next.configure(state="normal" if pv.idx < len(photos) - 1 else "disabled")
            for wdg in (chk, btn_best, btn_view, btn_close):
                wdg.pack_forget()
            if g is not None and state != "best":
                chk_var.set(ph.remove)
                chk.pack(side="left", padx=(0, 18))
                btn_best.pack(side="left", padx=6)
            btn_view.pack(side="left", padx=6)
            btn_close.pack(side="left", padx=6)

        def go(i):
            if 0 <= i < len(photos):
                pv.idx = i
                show()

        def toggle():
            self._toggle(photos[pv.idx], bool(chk_var.get()), g)
            show()

        def make_best():
            self._make_best(g, photos[pv.idx])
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
        win.geometry("480x240")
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
        ctk.CTkButton(bar, text="Cancel", height=40, width=100, corner_radius=10, font=self.f_body,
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
        action = ACTIONS[self.opt_action.get()]
        n, size = len(marked), human_size(sum(p.file_size for p in marked))
        where = {"move": f"moved into the “{core.DUPLICATES_DIR_NAME}” folder inside your photo folder. "
                         f"Nothing is deleted.",
                 "recycle": "sent to the Recycle Bin. You can restore them from there.",
                 "delete": "permanently deleted. This cannot be undone."}[action]
        if not self._confirm(f"Remove {n} duplicates?",
                             f"{n} photos ({size}) will be {where}\n\nAll best shots are kept.",
                             f"Remove {n} photos", danger=(action == "delete")):
            return
        self.busy = True
        self._refresh()
        self._set_status("Removing duplicates…", 0)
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
            g.others = [p for p in g.others if id(p) not in gone]
            if g.others:
                kept.append(g)
            else:
                self.uniques.append(g.best)
        self.uniques.sort(key=lambda p: p.path.lower())
        self.groups = kept
        self.n_scanned -= len(done)
        gone_paths = {p.path for p in done}
        self._bases = OrderedDict((k, v) for k, v in self._bases.items() if k[0] not in gone_paths)
        self.busy = False
        freed = human_size(sum(p.file_size for p in done))
        verb = {"move": f"moved to “{core.DUPLICATES_DIR_NAME}”", "recycle": "sent to the Recycle Bin",
                "delete": "deleted"}[action]
        msg = f"✓  {len(done)} duplicates {verb} ({freed}). All best shots were kept."
        self._set_status("Clean-up finished.", 1)
        if errs:
            self._show_banner(msg + f"\n{len(errs)} could not be removed:  " + ";  ".join(errs[:3]), "error")
        else:
            self._show_banner(msg, "ok")
        self._refresh()
        self._rebuild(page=self._cur_page)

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
