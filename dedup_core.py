"""
dedup_core.py - Best-shot photo de-duplication engine.
Part of "Photo Deduplicator" by beloncfy - https://github.com/beloncfy

Pipeline
  1. Scan a folder for JPG / JPEG / PNG / HEIC / HEIF images.
  2. Analyse every image (in parallel):
       - perceptual hashes (pHash + dHash) and a tiny colour thumbnail for similarity
       - capture time (EXIF DateTimeOriginal, falls back to file time) for burst detection
       - quality metrics: global sharpness, subject (peak) sharpness, exposure,
         contrast, resolution, faces (count, eyes open, smile, face sharpness,
         face cut off at the border), composition (subject position vs. rule of thirds,
         subject cut off at the border).
  3. Group visually similar / duplicated / sequential (burst) shots.
  4. In each group pick the Best Shot by a weighted score that is normalised
     *within the group*, so only the differences between the alternatives matter.
     Every photo marked for removal is directly similar to the photo that is kept
     (no "chain" grouping of unrelated pictures).
  5. Apply: move the others to a "_Duplicates" folder, send to Recycle Bin, or delete.

Analysis results (hashes, quality metrics, a small thumbnail) are stored in a SQLite
cache keyed by file path + size + modified time, so re-scanning only analyses new or
changed photos.

Can also be used from the command line:
    python dedup_core.py <folder> [--recursive] [--level strict] [--action report|move|recycle|delete]
                                  [--no-cache] [--cache PATH]
"""

from __future__ import annotations

import csv
import io
import json
import math
import os
import re
import shutil
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Dict, List, Optional, Tuple

import cv2
import numpy as np
from PIL import Image, ImageOps

try:
    from pillow_heif import register_heif_opener

    register_heif_opener()
    HEIF_SUPPORTED = True
except Exception:  # pragma: no cover
    HEIF_SUPPORTED = False

Image.MAX_IMAGE_PIXELS = None  # allow very large photos

SUPPORTED_EXT = {".jpg", ".jpeg", ".jpe", ".png", ".heic", ".heif"}
DUPLICATES_DIR_NAME = "_Duplicates"
REPORT_NAME = "dedup_report.csv"
ANALYSIS_SIZE = 1024  # long side (px) used for quality analysis
THUMB_SIZE = 256  # long side (px) of the thumbnail stored in the cache
# Bump when the analysis changes so stale cache entries are recomputed.
ANALYSIS_VERSION = 3

# Similarity presets: (max pHash distance, max dHash distance, max colour diff,
#                      burst extra hash tolerance, burst window seconds)
LEVELS = {
    "strict": (6, 8, 0.20, 4, 3.0),
    "normal": (10, 13, 0.35, 6, 5.0),
    "loose": (14, 18, 0.45, 8, 8.0),
}

# --------------------------------------------------------------------------- #
#  Face detector (OpenCV Haar cascades, bundled with opencv-python 4.x)
# --------------------------------------------------------------------------- #


def _cascade_dir() -> str:
    candidates = []
    if getattr(sys, "frozen", False):  # PyInstaller
        base = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
        candidates.append(os.path.join(base, "cv2", "data"))
    try:
        candidates.append(cv2.data.haarcascades)
    except Exception:
        pass
    for c in candidates:
        if c and os.path.isfile(os.path.join(c, "haarcascade_frontalface_default.xml")):
            return c
    return ""


_CASCADE_DIR = _cascade_dir()


def _load_cascade(name: str) -> Optional[cv2.CascadeClassifier]:
    if not _CASCADE_DIR:
        return None
    c = cv2.CascadeClassifier(os.path.join(_CASCADE_DIR, name))
    return None if c.empty() else c


# Cascade objects are not guaranteed thread-safe -> one set per thread.
_tls = threading.local()


def _cascades():
    if not hasattr(_tls, "face"):
        _tls.face = _load_cascade("haarcascade_frontalface_default.xml")
        _tls.eye = _load_cascade("haarcascade_eye.xml")
        _tls.smile = _load_cascade("haarcascade_smile.xml")
    return _tls.face, _tls.eye, _tls.smile


# --------------------------------------------------------------------------- #
#  Data structures
# --------------------------------------------------------------------------- #


@dataclass
class PhotoInfo:
    path: str
    width: int = 0
    height: int = 0
    file_size: int = 0
    timestamp: float = 0.0
    phash: int = 0
    dhash: int = 0
    color: Optional[np.ndarray] = None  # normalised 8x8 colour layout (64x3)
    metrics: Dict[str, float] = field(default_factory=dict)
    score: float = 0.0
    reasons: str = ""                 # English text (used by the CSV report / command line)
    reason_keys: List[str] = field(default_factory=list)   # language-neutral keys, translated by the UI
    error: str = ""
    remove: bool = True  # for duplicates: the user can untick to keep it as well
    thumb: Optional[bytes] = None  # JPEG thumbnail (only kept in memory if no cache)


@dataclass
class Group:
    best: PhotoInfo
    others: List[PhotoInfo]

    @property
    def members(self) -> List[PhotoInfo]:
        return [self.best] + self.others


# --------------------------------------------------------------------------- #
#  Loading
# --------------------------------------------------------------------------- #


def find_images(folder: str, recursive: bool) -> List[str]:
    out = []
    if recursive:
        for root, dirs, files in os.walk(folder):
            dirs[:] = [d for d in dirs if d != DUPLICATES_DIR_NAME and not d.startswith(".")]
            for f in files:
                if os.path.splitext(f)[1].lower() in SUPPORTED_EXT:
                    out.append(os.path.join(root, f))
    else:
        for f in os.listdir(folder):
            p = os.path.join(folder, f)
            if os.path.isfile(p) and os.path.splitext(f)[1].lower() in SUPPORTED_EXT:
                out.append(p)
    out.sort(key=lambda p: p.lower())
    return out


def _exif_time(img: Image.Image) -> Optional[float]:
    try:
        exif = img.getexif()
        val = None
        try:
            val = exif.get_ifd(0x8769).get(36867)  # DateTimeOriginal
        except Exception:
            pass
        val = val or exif.get(306)  # DateTime
        if val:
            val = str(val).strip("\x00 ")
            return datetime.strptime(val[:19], "%Y:%m:%d %H:%M:%S").timestamp()
    except Exception:
        pass
    return None


def load_for_analysis(path: str) -> Tuple[np.ndarray, int, int, Optional[float]]:
    """Return (RGB uint8 array with long side <= ANALYSIS_SIZE, orig_w, orig_h, exif_ts)."""
    with Image.open(path) as img:
        ts = _exif_time(img)
        w0, h0 = img.size
        if img.format == "JPEG":
            img.draft("RGB", (ANALYSIS_SIZE, ANALYSIS_SIZE))  # fast DCT downscale
        img = ImageOps.exif_transpose(img)
        if img.mode not in ("RGB", "L"):
            if "A" in img.getbands() or img.mode == "P":
                img = img.convert("RGBA")
                bg = Image.new("RGBA", img.size, (255, 255, 255, 255))
                img = Image.alpha_composite(bg, img)
            img = img.convert("RGB")
        elif img.mode == "L":
            img = img.convert("RGB")
        img.thumbnail((ANALYSIS_SIZE, ANALYSIS_SIZE), Image.LANCZOS)
        arr = np.asarray(img, dtype=np.uint8).copy()
    # Orientation-corrected original dimensions
    if arr.shape[0] > arr.shape[1] and w0 > h0 or arr.shape[0] < arr.shape[1] and w0 < h0:
        w0, h0 = h0, w0
    return arr, w0, h0, ts


def make_thumb_bytes(rgb: np.ndarray) -> bytes:
    im = Image.fromarray(rgb)
    im.thumbnail((THUMB_SIZE, THUMB_SIZE), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=82)
    return buf.getvalue()


def thumb_from_file(path: str) -> Image.Image:
    """Slow path: build a thumbnail directly from the photo file."""
    with Image.open(path) as im:
        if im.format == "JPEG":
            im.draft("RGB", (THUMB_SIZE * 2, THUMB_SIZE * 2))
        im = ImageOps.exif_transpose(im).convert("RGB")
        im.thumbnail((THUMB_SIZE, THUMB_SIZE), Image.LANCZOS)
        return im.copy()


# --------------------------------------------------------------------------- #
#  SQLite cache
# --------------------------------------------------------------------------- #


def default_cache_path() -> str:
    env = os.environ.get("PHOTO_DEDUP_CACHE")
    if env:
        return env
    if sys.platform.startswith("win"):
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        return os.path.join(base, "PhotoDeduplicator", "cache.db")
    return os.path.join(os.path.expanduser("~"), ".cache", "photo_deduplicator", "cache.db")


def _key(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def _u64_to_i64(v: int) -> int:
    return v - (1 << 64) if v >= (1 << 63) else v


def _i64_to_u64(v: int) -> int:
    return v + (1 << 64) if v < 0 else v


class PhotoCache:
    """SQLite store of per-photo analysis results. One connection per thread."""

    def __init__(self, db_path: Optional[str] = None):
        self.db_path = db_path or default_cache_path()
        os.makedirs(os.path.dirname(os.path.abspath(self.db_path)), exist_ok=True)
        self._local = threading.local()
        self._create_schema()

    def _create_schema(self) -> None:
        con = self._con()
        con.executescript("""
            CREATE TABLE IF NOT EXISTS photos (
                path      TEXT PRIMARY KEY,   -- normalised absolute path
                size      INTEGER NOT NULL,
                mtime_ns  INTEGER NOT NULL,
                version   INTEGER NOT NULL,
                width     INTEGER, height INTEGER,
                taken_ts  REAL,
                phash     INTEGER, dhash INTEGER,
                color     BLOB,
                metrics   TEXT,
                error     TEXT,
                thumb     BLOB,
                scanned_at REAL
            );
        """)
        con.commit()

    def _con(self) -> sqlite3.Connection:
        con = getattr(self._local, "con", None)
        if con is None:
            con = sqlite3.connect(self.db_path, timeout=30)
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("PRAGMA synchronous=NORMAL")
            self._local.con = con
        return con

    def lookup(self, path: str, size: int, mtime_ns: int) -> Optional[PhotoInfo]:
        row = self._con().execute(
            "SELECT width, height, taken_ts, phash, dhash, color, metrics, error FROM photos "
            "WHERE path=? AND size=? AND mtime_ns=? AND version=?",
            (_key(path), size, mtime_ns, ANALYSIS_VERSION)).fetchone()
        if row is None:
            return None
        w, h, ts, ph, dh, color, metrics, error = row
        info = PhotoInfo(path=path, width=w or 0, height=h or 0, file_size=size, timestamp=ts or 0.0,
                         phash=_i64_to_u64(ph or 0), dhash=_i64_to_u64(dh or 0), error=error or "")
        if color is not None:
            info.color = np.frombuffer(color, dtype=np.float32).reshape(-1, 3).copy()
        info.metrics = json.loads(metrics) if metrics else {}
        return info

    def store(self, info: PhotoInfo, mtime_ns: int) -> None:
        self._con().execute(
            "INSERT OR REPLACE INTO photos VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (_key(info.path), info.file_size, mtime_ns, ANALYSIS_VERSION, info.width, info.height,
             info.timestamp, _u64_to_i64(info.phash), _u64_to_i64(info.dhash),
             None if info.color is None else np.asarray(info.color, dtype=np.float32).tobytes(),
             json.dumps(info.metrics), info.error or None, info.thumb, time.time()))

    def commit(self) -> None:
        self._con().commit()

    def get_thumb(self, path: str) -> Optional[bytes]:
        row = self._con().execute("SELECT thumb FROM photos WHERE path=?", (_key(path),)).fetchone()
        return row[0] if row and row[0] else None

    def forget(self, paths: List[str]) -> None:
        con = self._con()
        con.executemany("DELETE FROM photos WHERE path=?", [(_key(p),) for p in paths])
        con.commit()

    def prune_missing(self, folder: str, recursive: bool) -> int:
        """Drop cache rows for photos inside the scanned folder that no longer exist."""
        prefix = _key(folder).rstrip(os.sep) + os.sep
        con = self._con()
        rows = con.execute("SELECT path FROM photos WHERE substr(path, 1, ?) = ?",
                           (len(prefix), prefix)).fetchall()
        gone = [r[0] for r in rows
                if (recursive or os.sep not in r[0][len(prefix):]) and not os.path.exists(r[0])]
        con.executemany("DELETE FROM photos WHERE path=?", [(g,) for g in gone])
        con.commit()
        return len(gone)

    def stats(self) -> Tuple[int, int]:
        n = self._con().execute("SELECT COUNT(*) FROM photos").fetchone()[0]
        try:
            size = os.path.getsize(self.db_path)
        except OSError:
            size = 0
        return n, size

    def clear(self) -> None:
        con = self._con()
        con.execute("DELETE FROM photos")
        con.commit()
        con.execute("VACUUM")

    def close(self) -> None:
        con = getattr(self._local, "con", None)
        if con is not None:
            con.close()
            self._local.con = None

    def reset(self) -> None:
        """Start a fresh database: delete the SQLite file (and its WAL/SHM files) and recreate it.
        Call only when no other thread has the cache open."""
        self.close()
        deleted = True
        for suffix in ("", "-wal", "-shm"):
            f = self.db_path + suffix
            try:
                if os.path.exists(f):
                    os.remove(f)
            except OSError:
                deleted = False  # e.g. file locked by another program
        self._create_schema()
        if not deleted:  # could not delete the file -> empty it instead
            self.clear()


# --------------------------------------------------------------------------- #
#  Hashes
# --------------------------------------------------------------------------- #


def _bits_to_int(bits: np.ndarray) -> int:
    v = 0
    for b in bits.flatten():
        v = (v << 1) | int(bool(b))
    return v


def compute_hashes(gray: np.ndarray) -> Tuple[int, int]:
    small = cv2.resize(gray, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)
    dct = cv2.dct(small)[:8, :8]
    med = np.median(dct.flatten()[1:])
    phash = _bits_to_int(dct > med)
    d = cv2.resize(gray, (9, 8), interpolation=cv2.INTER_AREA).astype(np.int16)
    dhash = _bits_to_int(d[:, 1:] > d[:, :-1])
    return phash, dhash


# --------------------------------------------------------------------------- #
#  Quality metrics
# --------------------------------------------------------------------------- #


def _lap_var(gray: np.ndarray) -> float:
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def _contrast_normalised(gray: np.ndarray) -> np.ndarray:
    """Remove global brightness/contrast so brightening a photo does not look 'sharper'."""
    g = gray.astype(np.float64)
    return (g - g.mean()) / (g.std() + 1.0) * 50.0


def _spectral_saliency(gray: np.ndarray) -> np.ndarray:
    """Spectral-residual saliency map (Hou & Zhang 2007), 64x64, normalised to sum 1."""
    s = cv2.resize(gray, (64, 64), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0
    f = np.fft.fft2(s)
    log_amp = np.log(np.abs(f) + 1e-8)
    phase = np.angle(f)
    residual = log_amp - cv2.blur(log_amp.astype(np.float32), (3, 3))
    sal = np.abs(np.fft.ifft2(np.exp(residual + 1j * phase))) ** 2
    sal = cv2.GaussianBlur(sal.astype(np.float32), (0, 0), 2.5)
    sal = np.maximum(sal - sal.mean(), 0)  # keep only clearly salient parts
    total = sal.sum()
    return sal / total if total > 0 else np.full_like(sal, 1.0 / sal.size)


_THIRDS = [(1 / 3, 1 / 3), (2 / 3, 1 / 3), (1 / 3, 2 / 3), (2 / 3, 2 / 3), (0.5, 0.5)]


def _placement_score(cx: float, cy: float) -> float:
    d = min(math.hypot(cx - x, cy - y) for x, y in _THIRDS)
    return float(max(0.0, 1.0 - d / 0.35))


def analyse_image(path: str) -> PhotoInfo:
    info = PhotoInfo(path=path)
    try:
        info.file_size = os.path.getsize(path)
        rgb, w0, h0, ts = load_for_analysis(path)
        info.width, info.height = w0, h0
        info.timestamp = ts if ts is not None else os.path.getmtime(path)
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        h, w = gray.shape

        info.phash, info.dhash = compute_hashes(gray)
        info.thumb = make_thumb_bytes(rgb)
        # 8x8 colour layout, normalised per channel -> insensitive to exposure / white-balance shifts
        col = cv2.resize(rgb, (8, 8), interpolation=cv2.INTER_AREA).astype(np.float32).reshape(-1, 3) / 255.0
        info.color = (col - col.mean(axis=0)) / (col.std(axis=0) + 0.03)

        m: Dict[str, float] = {}
        # Normalise to a fixed working size so sharpness is comparable inside a group
        scale = 800.0 / max(h, w)
        g = cv2.resize(gray, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA)
        gh, gw = g.shape

        # --- sharpness (on a contrast-normalised copy) ------------------------
        gn = _contrast_normalised(g)
        m["sharpness"] = math.log1p(_lap_var(gn))
        # peak/subject sharpness: 90th percentile of tile sharpness (allows bokeh backgrounds)
        tiles = []
        ty, tx = gh // 6, gw // 6
        if ty > 8 and tx > 8:
            for yy in range(6):
                for xx in range(6):
                    tiles.append(_lap_var(gn[yy * ty:(yy + 1) * ty, xx * tx:(xx + 1) * tx]))
            m["subject_sharpness"] = math.log1p(float(np.percentile(tiles, 90)))
        else:
            m["subject_sharpness"] = m["sharpness"]

        # --- exposure / contrast ------------------------------------------------
        hist = cv2.calcHist([g], [0], None, [256], [0, 256]).flatten() / g.size
        mean = float((hist * np.arange(256)).sum()) / 255.0
        clip_hi = float(hist[250:].sum())
        clip_lo = float(hist[:6].sum())
        cdf = np.cumsum(hist)
        p2 = int(np.searchsorted(cdf, 0.02))
        p98 = int(np.searchsorted(cdf, 0.98))
        dyn = (p98 - p2) / 255.0
        exposure = 1.0 - min(1.0, abs(mean - 0.48) / 0.48)
        exposure -= 2.5 * max(0.0, clip_hi - 0.01) + 2.0 * max(0.0, clip_lo - 0.02)
        m["exposure"] = exposure
        m["contrast"] = 0.6 * dyn + 0.4 * min(1.0, float(g.std()) / 64.0)

        # --- noise (high-frequency residual in flat areas) ---------------------
        blur = cv2.GaussianBlur(g, (3, 3), 0)
        resid = cv2.absdiff(g, blur).astype(np.float32)
        edges = cv2.Canny(g, 60, 160)
        flat = cv2.dilate(edges, np.ones((5, 5), np.uint8)) == 0
        m["noise"] = -float(resid[flat].mean()) if flat.any() else 0.0

        # --- resolution -------------------------------------------------------
        m["resolution"] = math.log(max(1, w0 * h0))
        m["filesize"] = math.log(max(1, info.file_size))

        # --- faces ----------------------------------------------------------
        face_c, eye_c, smile_c = _cascades()
        faces = []
        if face_c is not None:
            geq = cv2.equalizeHist(gray)
            min_side = max(24, int(min(h, w) * 0.05))
            det = face_c.detectMultiScale(geq, scaleFactor=1.1, minNeighbors=6, minSize=(min_side, min_side))
            faces = sorted([tuple(map(int, f)) for f in det], key=lambda f: -f[2] * f[3])[:8]
        m["face_count"] = float(len(faces))
        eyes_scores, smile_scores, fsharp, cut = [], [], [], 0
        cxs, cys, ws = [], [], []
        for (fx, fy, fw, fh) in faces:
            roi = gray[fy:fy + fh, fx:fx + fw]
            if eye_c is not None:
                upper = roi[: int(fh * 0.55), :]
                eyes = eye_c.detectMultiScale(upper, scaleFactor=1.1, minNeighbors=5,
                                              minSize=(max(8, fw // 10), max(8, fw // 10)))
                eyes_scores.append(min(len(eyes), 2) / 2.0)
            if smile_c is not None:
                lower = roi[int(fh * 0.55):, :]
                sm = smile_c.detectMultiScale(lower, scaleFactor=1.15, minNeighbors=18,
                                              minSize=(max(10, fw // 5), max(6, fh // 10)))
                smile_scores.append(1.0 if len(sm) else 0.0)
            fr = cv2.resize(roi, (128, 128), interpolation=cv2.INTER_AREA)
            fsharp.append(math.log1p(_lap_var(_contrast_normalised(fr))))
            mx, my = w * 0.01, h * 0.01
            if fx <= mx or fy <= my or fx + fw >= w - mx or fy + fh >= h - my:
                cut += 1
            cxs.append((fx + fw / 2) / w)
            cys.append((fy + fh / 2) / h)
            ws.append(fw * fh)
        m["eyes_open"] = float(np.mean(eyes_scores)) if eyes_scores else 0.0
        m["smile"] = float(np.mean(smile_scores)) if smile_scores else 0.0
        m["face_sharpness"] = float(np.mean(fsharp)) if fsharp else 0.0
        m["face_not_cut"] = 1.0 - (cut / len(faces)) if faces else 0.0

        # --- composition ------------------------------------------------------
        sal = _spectral_saliency(gray)
        ys, xs = np.mgrid[0:64, 0:64]
        if faces:
            wsum = float(sum(ws))
            cx = sum(c * a for c, a in zip(cxs, ws)) / wsum
            cy = sum(c * a for c, a in zip(cys, ws)) / wsum
        else:
            cx = float((sal * (xs + 0.5)).sum() / 64.0)
            cy = float((sal * (ys + 0.5)).sum() / 64.0)
        border = np.ones_like(sal, dtype=bool)
        border[3:-3, 3:-3] = False
        edge_mass = float(sal[border].sum())  # ~0.18 for uniform saliency
        m["composition"] = 0.6 * _placement_score(cx, cy) + 0.4 * max(0.0, 1.0 - edge_mass / 0.35)

        # --- file name sanity (copies like "IMG_1 (1).jpg", "x - Copy.jpg") ----------
        name = os.path.basename(path).lower()
        m["original_name"] = 0.0 if re.search(r"(copy|\(\d+\)|副本|복사본)", name) else 1.0

        info.metrics = m
    except Exception as e:  # unreadable / corrupt file
        info.error = f"{type(e).__name__}: {e}"
    return info


# --------------------------------------------------------------------------- #
#  Similarity grouping
# --------------------------------------------------------------------------- #

_POPCOUNT = np.array([bin(i).count("1") for i in range(256)], dtype=np.uint8)


def _hamming_rows(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    x = np.bitwise_xor(a[:, None], b[None, :])
    return _POPCOUNT[x.view(np.uint8).reshape(x.shape + (8,))].sum(axis=-1, dtype=np.int16)


def similar_pairs(photos: List[PhotoInfo], level: str) -> Dict[int, set]:
    """Return adjacency: index -> set of indices that are near-duplicates."""
    pmax, dmax, cmax, burst_extra, burst_sec = LEVELS[level]
    n = len(photos)
    adj: Dict[int, set] = {i: set() for i in range(n)}
    if n < 2:
        return adj
    ph = np.array([p.phash for p in photos], dtype=np.uint64)
    dh = np.array([p.dhash for p in photos], dtype=np.uint64)
    ts = np.array([p.timestamp for p in photos], dtype=np.float64)
    col = np.stack([p.color.reshape(-1) for p in photos])
    chunk = 512
    for s in range(0, n, chunk):
        e = min(n, s + chunk)
        pd = _hamming_rows(ph[s:e], ph)
        dd = _hamming_rows(dh[s:e], dh)
        dt = np.abs(ts[s:e, None] - ts[None, :])
        burst = dt <= burst_sec
        cand = ((pd <= pmax) & (dd <= dmax)) | (burst & (pd <= pmax + burst_extra) & (dd <= dmax + burst_extra))
        ii, jj = np.nonzero(cand)
        for i, j in zip(ii + s, jj):
            if j <= i:
                continue
            cdiff = float(np.abs(col[i] - col[j]).mean())
            climit = cmax + (0.10 if abs(ts[i] - ts[j]) <= burst_sec else 0.0)
            if cdiff <= climit:
                adj[i].add(int(j))
                adj[int(j)].add(i)
    return adj


def connected_components(adj: Dict[int, set]) -> List[List[int]]:
    seen, comps = set(), []
    for start in adj:
        if start in seen or not adj[start]:
            continue
        stack, comp = [start], []
        seen.add(start)
        while stack:
            v = stack.pop()
            comp.append(v)
            for u in adj[v]:
                if u not in seen:
                    seen.add(u)
                    stack.append(u)
        comps.append(sorted(comp))
    return comps


# --------------------------------------------------------------------------- #
#  Best-shot scoring
# --------------------------------------------------------------------------- #

WEIGHTS = {
    "sharpness": 0.20,
    "subject_sharpness": 0.16,
    "exposure": 0.13,
    "contrast": 0.05,
    "noise": 0.04,
    "composition": 0.07,
    "resolution": 0.08,
    "filesize": 0.02,
    "original_name": 0.02,
}
FACE_WEIGHTS = {
    "eyes_open": 0.14,
    "smile": 0.06,
    "face_sharpness": 0.10,
    "face_count": 0.05,
    "face_not_cut": 0.04,
}
# Size of a clearly meaningful difference for each metric. Differences smaller than
# this earn only a proportional share of the metric's weight, so a trivial sharpness
# edge can never outweigh a badly over-exposed photo.
SCALES = {
    "sharpness": 0.8,          # log units  (~2.2x Laplacian variance)
    "subject_sharpness": 0.8,
    "exposure": 0.3,
    "contrast": 0.2,
    "noise": 0.5,
    "composition": 0.3,
    "resolution": 1.4,         # log units  (~4x pixel count)
    "filesize": 0.7,
    "original_name": 1.0,
    "eyes_open": 0.5,
    "smile": 1.0,
    "face_sharpness": 0.8,
    "face_count": 1.0,
    "face_not_cut": 0.5,
}
LABELS = {
    "sharpness": "sharp",
    "subject_sharpness": "subject in focus",
    "exposure": "good exposure",
    "contrast": "contrast",
    "noise": "low noise",
    "composition": "composition",
    "resolution": "resolution",
    "filesize": "detail/quality",
    "original_name": "original file",
    "eyes_open": "eyes open",
    "smile": "smiling",
    "face_sharpness": "faces sharp",
    "face_count": "all faces visible",
    "face_not_cut": "faces not cut off",
}


def score_group(members: List[PhotoInfo]) -> None:
    """Compute group-relative scores (0..100) in place."""
    with_faces = sum(1 for p in members if p.metrics.get("face_count", 0) > 0)
    weights = dict(WEIGHTS)
    if with_faces >= max(1, math.ceil(len(members) / 2)):
        weights.update(FACE_WEIGHTS)
    total_w = sum(weights.values())
    contrib: Dict[str, List[float]] = {}
    for key, wgt in weights.items():
        vals = np.array([p.metrics.get(key, 0.0) for p in members], dtype=np.float64)
        lo, hi = vals.min(), vals.max()
        rng = hi - lo
        if rng <= 1e-9:
            norm = np.full_like(vals, 0.5)
        else:
            # best photo gets 1.0; others lose points in proportion to how meaningful
            # their shortfall is (full loss only for a difference >= SCALES[key])
            norm = 1.0 - np.clip((hi - vals) / max(rng, SCALES.get(key, rng)), 0.0, 1.0)
        contrib[key] = list(norm * wgt / total_w)
    for idx, p in enumerate(members):
        p.score = 100.0 * sum(contrib[k][idx] for k in weights)
        top = sorted(weights, key=lambda k: contrib[k][idx] - weights[k] / total_w * 0.5, reverse=True)
        p.reason_keys = [k for k in top[:3] if contrib[k][idx] > weights[k] / total_w * 0.5]
        p.reasons = ", ".join(LABELS[k] for k in p.reason_keys)


def _sort_key(p: PhotoInfo):
    # score, then resolution, then file size, then oldest file
    return (-round(p.score, 6), -(p.width * p.height), -p.file_size, p.timestamp, p.path.lower())


def build_groups(photos: List[PhotoInfo], adj: Dict[int, set]) -> List[Group]:
    groups: List[Group] = []
    for comp in connected_components(adj):
        members = [photos[i] for i in comp]
        score_group(members)
        remaining = set(comp)
        # Every removed photo must be *directly* similar to the one kept.
        while len(remaining) > 1:
            ordered = sorted(remaining, key=lambda i: _sort_key(photos[i]))
            best = ordered[0]
            dups = [i for i in ordered[1:] if i in adj[best]]
            if not dups:
                remaining.discard(best)
                continue
            groups.append(Group(best=photos[best], others=[photos[i] for i in dups]))
            remaining -= {best, *dups}
    groups.sort(key=lambda g: g.best.path.lower())
    return groups


# --------------------------------------------------------------------------- #
#  High-level API
# --------------------------------------------------------------------------- #

ProgressCB = Callable[[int, int, str], None]


def scan(folder: str, recursive: bool = False, level: str = "strict",
         progress: Optional[ProgressCB] = None,
         cancel: Optional[Callable[[], bool]] = None,
         cache: Optional[PhotoCache] = None) -> Tuple[List[Group], List[PhotoInfo], List[PhotoInfo]]:
    """Returns (groups, all_ok_photos, failed_photos).

    With a cache, unchanged photos are loaded from it and only new/changed photos are analysed.
    The cache is used only from the calling thread.
    """
    paths = find_images(folder, recursive)
    total = len(paths)
    results: List[PhotoInfo] = []
    if progress:
        progress(0, total, f"Found {total} photos")

    todo: List[Tuple[str, int]] = []  # (path, mtime_ns) to analyse
    for p in paths:
        try:
            st = os.stat(p)
        except OSError as e:
            results.append(PhotoInfo(path=p, error=f"{type(e).__name__}: {e}"))
            continue
        hit = cache.lookup(p, st.st_size, st.st_mtime_ns) if cache else None
        if hit is not None:
            results.append(hit)
        else:
            todo.append((p, st.st_mtime_ns))
    cached = len(results)
    if progress:
        progress(cached, total, f"{cached} photos loaded from cache, analysing {len(todo)}...")

    workers = max(2, min(8, (os.cpu_count() or 4)))
    cv2.setNumThreads(1)
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(analyse_image, p): (p, mt) for p, mt in todo}
        for k, f in enumerate(as_completed(futs), 1):
            if cancel and cancel():
                for ff in futs:
                    ff.cancel()
                if cache:
                    cache.commit()  # keep what was analysed so far
                raise RuntimeError("Cancelled")
            info = f.result()
            p, mt = futs[f]
            if cache:
                try:
                    cache.store(info, mt)
                    info.thumb = None  # served from the cache instead of memory
                    if k % 50 == 0:
                        cache.commit()
                except sqlite3.Error:
                    pass
            results.append(info)
            if progress:
                progress(cached + k, total, os.path.basename(p))
    if cache:
        cache.commit()
        try:
            cache.prune_missing(folder, recursive)
        except sqlite3.Error:
            pass
    results.sort(key=lambda p: p.path.lower())
    ok = [p for p in results if not p.error]
    failed = [p for p in results if p.error]
    if progress:
        progress(total, total, "Grouping similar photos...")
    adj = similar_pairs(ok, level)
    groups = build_groups(ok, adj)
    return groups, ok, failed


def _unique_dest(dest: str) -> str:
    if not os.path.exists(dest):
        return dest
    base, ext = os.path.splitext(dest)
    k = 1
    while os.path.exists(f"{base}_{k}{ext}"):
        k += 1
    return f"{base}_{k}{ext}"


def apply_action(groups: List[Group], folder: str, action: str,
                 progress: Optional[ProgressCB] = None,
                 cache: Optional[PhotoCache] = None) -> Tuple[List[PhotoInfo], List[str]]:
    """Remove every duplicate still ticked for removal (p.remove).
    action: 'move' | 'recycle' | 'delete'. Returns (photos_done, errors)."""
    todo = [p for g in groups for p in g.others if p.remove]
    done: List[PhotoInfo] = []
    errors: List[str] = []
    if action == "recycle":
        from send2trash import send2trash
    dup_root = os.path.join(folder, DUPLICATES_DIR_NAME)
    for k, p in enumerate(todo, 1):
        try:
            if action == "move":
                rel = os.path.relpath(p.path, folder)
                dest = _unique_dest(os.path.join(dup_root, rel))
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                shutil.move(p.path, dest)
            elif action == "recycle":
                send2trash(os.path.abspath(p.path))
            elif action == "delete":
                os.remove(p.path)
            else:
                raise ValueError(action)
            done.append(p)
        except Exception as e:
            errors.append(f"{p.path}: {e}")
        if progress:
            progress(k, len(todo), os.path.basename(p.path))
    if cache and done:
        try:
            cache.forget([p.path for p in done])
        except sqlite3.Error:
            pass
    return done, errors


def write_report(groups: List[Group], failed: List[PhotoInfo], out_path: str, action: str = "") -> str:
    with open(out_path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["group", "decision", "score", "file", "width", "height", "size_kb",
                    "sharpness", "exposure", "faces", "eyes_open", "smile", "why_best", "action"])
        for gi, g in enumerate(groups, 1):
            for p in g.members:
                keep = p is g.best
                m = p.metrics
                decision = "BEST SHOT" if keep else ("REMOVE" if p.remove else "KEEP (user)")
                w.writerow([gi, decision, f"{p.score:.1f}", p.path, p.width, p.height,
                            p.file_size // 1024, f"{m.get('sharpness', 0):.2f}", f"{m.get('exposure', 0):.2f}",
                            int(m.get("face_count", 0)), f"{m.get('eyes_open', 0):.2f}",
                            f"{m.get('smile', 0):.2f}", p.reasons if keep else "",
                            action if (not keep and p.remove) else ""])
        for p in failed:
            w.writerow(["", "ERROR", "", p.path, "", "", "", "", "", "", "", "", p.error, ""])
    return out_path


# --------------------------------------------------------------------------- #
#  CLI
# --------------------------------------------------------------------------- #

def _cli():
    import argparse

    ap = argparse.ArgumentParser(description="Keep the best shot of similar photos, remove the rest.")
    ap.add_argument("folder")
    ap.add_argument("--recursive", action="store_true")
    ap.add_argument("--level", choices=list(LEVELS), default="strict")
    ap.add_argument("--action", choices=["report", "move", "recycle", "delete"], default="report")
    ap.add_argument("--no-cache", action="store_true", help="do not use the SQLite cache")
    ap.add_argument("--cache", help=f"cache file (default: {default_cache_path()})")
    a = ap.parse_args()
    cache = None if a.no_cache else PhotoCache(a.cache)
    t0 = time.time()

    def prog(k, n, msg):
        print(f"\r[{k}/{n}] {msg[:60]:<60}", end="", flush=True)

    groups, ok, failed = scan(a.folder, a.recursive, a.level, prog, cache=cache)
    print()
    for gi, g in enumerate(groups, 1):
        print(f"Group {gi}:")
        for p in g.members:
            tag = "KEEP  " if p is g.best else "remove"
            print(f"   {tag} {p.score:5.1f}  {os.path.relpath(p.path, a.folder)}   {p.reasons if p is g.best else ''}")
    n_rm = sum(len(g.others) for g in groups)
    print(f"\n{len(ok)} photos, {len(groups)} groups, {n_rm} to remove, {len(failed)} unreadable "
          f"({time.time() - t0:.1f}s)")
    for p in failed:
        print("  unreadable:", p.path, p.error)
    rep = write_report(groups, failed, os.path.join(a.folder, REPORT_NAME), a.action)
    print("Report:", rep)
    if a.action != "report" and n_rm:
        done, errs = apply_action(groups, a.folder, a.action, cache=cache)
        print(f"{a.action}: {len(done)} done, {len(errs)} errors")
        for e in errs:
            print("  ", e)


if __name__ == "__main__":
    _cli()
