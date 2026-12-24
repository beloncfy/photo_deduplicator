"""
gpu.py - optional graphics-card acceleration of the face search, through OpenCL.

Nvidia, AMD and Intel cards are all used through OpenCL, which the bundled OpenCV supports
(CUDA would need a special OpenCV build). Only the face search runs on the card: opening the
photo files and all other checks stay on the processor.

Modes:  auto    use the card only when a short test shows it is faster than the processor
        nvidia  use an Nvidia card        amd  use an AMD card
        opencl  use the best supported card, whatever the brand
        off     processor only

prepare() must run BEFORE cv2 is imported: OpenCV reads the chosen device only once, when it
starts. So changing to a different card, or switching a card on when the app was started with
"off", needs a restart. Switching it off works at once.

A faulty graphics driver can crash the whole program. A marker file is written before the risky
steps and removed afterwards; if it is still there at the next start, the card is switched off.
"""

from __future__ import annotations

import ctypes
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, List, NamedTuple, Optional

import settings

MODES = ("auto", "nvidia", "amd", "opencl", "off")
MIN_PHOTOS = 40      # auto: for fewer photos the start-up of the card costs more than it saves


class Device(NamedTuple):
    name: str
    vendor: str          # "nvidia" | "amd" | "intel"
    platform: str
    discrete: bool
    memory: int


mode = "off"                          # chosen mode (prepare() loads it)
active = False                        # True while a scan uses the card
crashed = False                       # the last start-up of the card crashed the program
prepared: Optional[Device] = None     # the card OpenCV was told to use
last_used = ""                        # card name used by the last analysis, "" = processor
last_reason = "none"                  # why the processor was used: none|off|missing|restart|few|slower|failed
_devices: Optional[List[Device]] = None
_auto_result: Optional[bool] = None


# ---- crash marker -------------------------------------------------------------------------------
class _Guard:
    path = property(lambda self: os.path.join(settings.folder(), "gpu_check.tmp"))

    def __enter__(self):
        try:
            os.makedirs(settings.folder(), exist_ok=True)
            open(self.path, "w").close()
        except OSError:
            pass

    def __exit__(self, *exc):
        try:
            os.remove(self.path)
        except OSError:
            pass
        return False


# ---- finding cards ------------------------------------------------------------------------------
def _query() -> List[Device]:
    name = os.environ.get("OPENCV_OPENCL_RUNTIME") or (
        "OpenCL.dll" if sys.platform.startswith("win") else "libOpenCL.so.1")
    cl = ctypes.CDLL(name)
    P, U, S = ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t
    cl.clGetPlatformIDs.argtypes = [U, P, P]
    cl.clGetPlatformInfo.argtypes = [P, U, S, P, P]
    cl.clGetDeviceIDs.argtypes = [P, ctypes.c_ulonglong, U, P, P]
    cl.clGetDeviceInfo.argtypes = [P, U, S, P, P]

    def text(fn, handle, key):
        buf = ctypes.create_string_buffer(1024)
        return buf.value.decode("utf-8", "replace").strip() if fn(handle, key, 1024, buf, None) == 0 else ""

    def number(handle, key, ctype):
        v = ctype()
        return v.value if cl.clGetDeviceInfo(handle, key, ctypes.sizeof(v), ctypes.byref(v), None) == 0 else 0

    found, n = [], U()
    if cl.clGetPlatformIDs(0, None, ctypes.byref(n)) != 0 or not n.value:
        return []
    platforms = (P * n.value)()
    cl.clGetPlatformIDs(n.value, platforms, None)
    for pl in platforms:
        k = U()
        if cl.clGetDeviceIDs(pl, 4, 0, None, ctypes.byref(k)) != 0 or not k.value:     # 4 = GPU
            continue
        ids = (P * k.value)()
        cl.clGetDeviceIDs(pl, 4, k.value, ids, None)
        for d in ids:
            v = text(cl.clGetDeviceInfo, d, 0x102C).lower()
            vendor = ("nvidia" if "nvidia" in v else "amd" if "advanced micro" in v or "amd" in v
                      else "intel" if "intel" in v else "")
            if vendor and number(d, 0x1027, U):                                        # available
                found.append(Device(text(cl.clGetDeviceInfo, d, 0x102B), vendor,
                                    text(cl.clGetPlatformInfo, pl, 0x0902),
                                    not number(d, 0x1035, U), number(d, 0x101F, ctypes.c_ulonglong)))
    # separate cards before built-in graphics, then by memory
    return sorted(found, key=lambda x: (x.discrete, x.memory), reverse=True)


def devices() -> List[Device]:
    """Supported graphics cards, best first (looked up once)."""
    global _devices
    if _devices is None:
        with _Guard():
            try:
                _devices = _query()
            except Exception:      # no OpenCL driver installed
                _devices = []
    return _devices


def pick(m: str) -> Optional[Device]:
    if m == "off":
        return None
    return next((d for d in devices() if m in ("auto", "opencl") or d.vendor == m), None)


# ---- set-up -------------------------------------------------------------------------------------
def prepare() -> None:
    """Load the setting and choose the card. Call before cv2 is imported."""
    global mode, prepared, crashed
    mode = settings.load().get("gpu", "auto")
    if mode not in MODES:
        mode = "auto"
    if os.path.exists(_Guard().path):
        crashed, mode = True, "off"
        settings.save(gpu="off")
        try:
            os.remove(_Guard().path)
        except OSError:
            pass
    prepared = pick(mode)
    if prepared:
        os.environ["OPENCV_OPENCL_DEVICE"] = f"{prepared.platform}:GPU:{prepared.name}"


def set_mode(m: str) -> None:
    global mode, _auto_result, crashed
    mode, _auto_result, crashed = m, None, False
    settings.save(gpu=m)


def needs_restart() -> bool:
    want = pick(mode)
    return want is not None and want != prepared


def fail() -> None:
    """The card reported an error: continue on the processor."""
    global active, last_used, last_reason, _auto_result
    active, last_used, last_reason, _auto_result = False, "", "failed", False


# ---- deciding for a scan ------------------------------------------------------------------------
def start_scan(n_photos: int, workers: int, make_test: Callable[[], Optional[Callable[[], object]]],
               progress: Callable[[], None] = lambda: None) -> None:
    """Decide whether this scan uses the card. make_test() returns a function that runs one face
    search on a real photo with the current `active` setting and returns the faces found."""
    global active, last_used, last_reason, _auto_result
    active, last_used = False, ""
    want = pick(mode)
    last_reason = ("off" if mode == "off" else "missing" if want is None else
                   "restart" if want != prepared else
                   "few" if mode == "auto" and n_photos < MIN_PHOTOS else "")
    if last_reason:
        return
    if mode == "auto" and _auto_result is False:
        last_reason = "slower"
        return
    progress()
    try:
        import cv2
        test = make_test()
        if test is None:
            last_reason = "failed"
            return
        with _Guard():
            if not cv2.ocl.haveOpenCL():
                last_reason = "failed"
                return

            def run(on_card: bool):
                """Time of 2 searches per worker, all workers busy, as in a real scan."""
                global active
                active = on_card
                with ThreadPoolExecutor(workers) as ex:
                    faces = list(ex.map(lambda _i: test(), range(workers)))    # warm-up
                    t = time.perf_counter()
                    faces += list(ex.map(lambda _i: test(), range(2 * workers)))
                return time.perf_counter() - t, faces

            def same(a, b):
                """Did the card find the same faces (position and size within 2 pixels)?"""
                return len(a) == len(b) and (len(a) == 0 or bool(abs(a[:, :4] - b[:, :4]).max() <= 2))

            active = False
            expected = test()
            card_time, card_faces = run(True)
            if not active:                 # fail() was called
                last_reason = "failed"
                return
            if not all(same(f, expected) for f in card_faces):
                fail()                     # the card or its driver gives wrong results
                return
            if mode == "auto" and _auto_result is None:
                cpu_time = run(False)[0]
                _auto_result = card_time < cpu_time * 0.9
                active = _auto_result
                last_reason = "" if active else "slower"
    except Exception:
        fail()
    if active:
        last_used = prepared.name
