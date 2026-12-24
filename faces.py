"""
faces.py - finds faces and reads their expression: eyes open, looking at the camera, smile, pucker.

Three small neural networks (folder models/) run inside OpenCV, on this computer:
    face_detection_yunet.onnx   finds the faces                        (YuNet, OpenCV Zoo, MIT)
    face_landmarks.tflite       478 points on one face                 (MediaPipe, Apache 2.0)
    face_expression.tflite      52 expression values from the points   (MediaPipe, Apache 2.0)
"""

from __future__ import annotations

import math
import os
import sys
import threading
from dataclasses import dataclass
from typing import List, Tuple

import cv2
import numpy as np

import gpu

DETECT_SIZE = 960     # longest side of the copy used to find faces
MAX_FACES = 8         # largest faces that are examined

# the landmark points the expression network was trained on (order matters)
_POINTS = [
    0, 1, 4, 5, 6, 7, 8, 10, 13, 14, 17, 21, 33, 37, 39, 40, 46, 52, 53, 54, 55, 58, 61, 63, 65, 66, 67,
    70, 78, 80, 81, 82, 84, 87, 88, 91, 93, 95, 103, 105, 107, 109, 127, 132, 133, 136, 144, 145, 146,
    148, 149, 150, 152, 153, 154, 155, 157, 158, 159, 160, 161, 162, 163, 168, 172, 173, 176, 178, 181,
    185, 191, 195, 197, 234, 246, 249, 251, 263, 267, 269, 270, 276, 282, 283, 284, 285, 288, 291, 293,
    295, 296, 297, 300, 308, 310, 311, 312, 314, 317, 318, 321, 323, 324, 332, 334, 336, 338, 356, 361,
    362, 365, 373, 374, 375, 377, 378, 379, 380, 381, 382, 384, 385, 386, 387, 388, 389, 390, 397, 398,
    400, 402, 405, 409, 415, 454, 466, 468, 469, 470, 471, 472, 473, 474, 475, 476, 477]
# positions in the expression output
_BLINK, _LOOK, _JAW, _SMILE = (9, 10), (13, 14, 15, 16), 25, (44, 45)
_PUCKER = (32, 38)    # mouthFunnel, mouthPucker


@dataclass
class Face:
    box: Tuple[int, int, int, int]          # x, y, w, h in the photo
    found: bool = False                     # False = no face points: covered, turned away or not a face
    eyes_open: float = 0.0                  # 1 = both eyes open, 0 = an eye closed
    facing: float = 0.0                     # 1 = head and eyes towards the camera
    smile: float = 0.0                      # 0..1
    odd: float = 0.0                        # 0..1 puckered lips, mouth open without a smile
    forehead: Tuple[int, int, int, int] = (0, 0, 0, 0)     # x0, y0, x1, y1: skin to compare with
    lower: Tuple[int, int, int, int] = (0, 0, 0, 0)        # below the nose to the chin
    blink: float = 1.0                      # raw values, for tests
    yaw: float = 0.0
    pitch: float = 0.0


def _ramp(v: float, lo: float, hi: float) -> float:
    return float(np.clip((v - lo) / (hi - lo), 0.0, 1.0))


def _model(name: str) -> bytes:
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    # read here, not in OpenCV: it cannot open paths with Chinese or accented letters on Windows
    with open(os.path.join(base, "models", name), "rb") as f:
        return f.read()


_tls = threading.local()      # OpenCV networks must not be shared between threads


_card_lock = threading.Lock()       # OpenCV mixes up results when several threads use the card at once
_card_detectors: dict = {}          # one per photo size: after a size change it can return old faces


def _new_detector(size: Tuple[int, int], target: int):
    return cv2.FaceDetectorYN.create("onnx", np.frombuffer(_model("face_detection_yunet.onnx"), np.uint8),
                                     np.empty(0, np.uint8), size, 0.7, 0.3, 50,
                                     cv2.dnn.DNN_BACKEND_OPENCV, target)


def _search_card(img: np.ndarray, size: Tuple[int, int]):
    with _card_lock:
        cv2.ocl.setUseOpenCL(True)          # OpenCV keeps this switch per thread
        try:
            if size not in _card_detectors:
                if len(_card_detectors) >= 6:
                    _card_detectors.clear()
                _card_detectors[size] = _new_detector(size, cv2.dnn.DNN_TARGET_OPENCL)
            return _card_detectors[size].detect(img)[1]
        finally:
            cv2.ocl.setUseOpenCL(False)


def _search_cpu(img: np.ndarray, size: Tuple[int, int]):
    if not hasattr(_tls, "detector"):
        cv2.ocl.setUseOpenCL(False)
        _tls.detector = _new_detector(size, cv2.dnn.DNN_TARGET_CPU)
    _tls.detector.setInputSize(size)
    return _tls.detector.detect(img)[1]


def _networks():
    if not hasattr(_tls, "mesh"):
        _tls.mesh = cv2.dnn.readNetFromTFLite(np.frombuffer(_model("face_landmarks.tflite"), np.uint8))
        _tls.expr = cv2.dnn.readNetFromTFLite(np.frombuffer(_model("face_expression.tflite"), np.uint8))
    return _tls.mesh, _tls.expr


def search(small_bgr: np.ndarray) -> np.ndarray:
    """Face search (rows: x, y, w, h, 5 points, confidence), on the graphics card when it is on."""
    img = np.ascontiguousarray(small_bgr)
    size = (img.shape[1], img.shape[0])
    out = None
    if gpu.active:
        try:
            out = _search_card(img, size)
        except cv2.error:
            gpu.fail()          # continue on the processor
    if not gpu.active:
        out = _search_cpu(img, size)
    return np.empty((0, 15), np.float32) if out is None else out


def shrink(rgb: np.ndarray) -> Tuple[np.ndarray, float]:
    h, w = rgb.shape[:2]
    k = min(1.0, DETECT_SIZE / max(h, w))
    small = cv2.resize(rgb, (max(1, round(w * k)), max(1, round(h * k))),
                       interpolation=cv2.INTER_AREA) if k < 1.0 else rgb
    return cv2.cvtColor(small, cv2.COLOR_RGB2BGR), k


def _points(mesh, rgb, cx, cy, side, angle) -> Tuple[np.ndarray, float]:
    """478 points (x, y in the photo; z in the same scale) for one turned square of the photo."""
    s = side / 256.0
    c, n = math.cos(angle) * s, math.sin(angle) * s
    M = np.array([[c, -n, cx - 128 * c + 128 * n], [n, c, cy - 128 * n - 128 * c]], np.float32)
    flags = (cv2.INTER_LINEAR if s <= 1.5 else cv2.INTER_AREA) | cv2.WARP_INVERSE_MAP
    src = rgb
    if s > 1.5:                 # shrink first, so that fine detail does not turn into noise
        x0, y0 = max(0, int(cx - side)), max(0, int(cy - side))
        part = rgb[y0:int(cy + side) + 1, x0:int(cx + side) + 1]
        src = cv2.resize(part, None, fx=1 / s, fy=1 / s, interpolation=cv2.INTER_AREA)
        fx, fy = src.shape[1] / part.shape[1], src.shape[0] / part.shape[0]
        W = np.array([[M[0, 0] * fx, M[0, 1] * fx, (M[0, 2] - x0) * fx],
                      [M[1, 0] * fy, M[1, 1] * fy, (M[1, 2] - y0) * fy]], np.float32)
    else:
        W = M
    crop = cv2.warpAffine(src, W, (256, 256), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP)
    mesh.setInput(cv2.dnn.blobFromImage(crop, 1 / 255.0))
    out = mesh.forward(["Identity", "Identity_1"])
    p = np.asarray(out[0], np.float32).reshape(478, 3)
    xy = p[:, :2] @ M[:, :2].T + M[:, 2]
    return np.column_stack([xy, p[:, 2] * s]), 1.0 / (1.0 + math.exp(-float(np.clip(np.ravel(out[1])[0], -50, 50))))


def _examine(rgb: np.ndarray, row: np.ndarray, k: float) -> Face:
    x, y, w, h = (float(v) / k for v in row[:4])
    H, W = rgb.shape[:2]
    face = Face(box=(int(x), int(y), int(w), int(h)))
    mesh, expr = _networks()
    eyes = row[4:8].reshape(2, 2) / k
    angle = math.atan2(eyes[1, 1] - eyes[0, 1], eyes[1, 0] - eyes[0, 0])
    p, seen = _points(mesh, rgb, x + w / 2, y + h / 2, 1.5 * max(w, h), angle)
    if seen < 0.5:
        return face
    # second look with a square fitted to the points themselves: more accurate
    angle = math.atan2(p[263, 1] - p[33, 1], p[263, 0] - p[33, 0])
    c, n = math.cos(-angle), math.sin(-angle)
    turned = p[:, :2] @ np.array([[c, n], [-n, c]], np.float32)
    lo, hi = turned.min(axis=0), turned.max(axis=0)
    mid = (lo + hi) / 2 @ np.array([[c, -n], [n, c]], np.float32)
    p, seen = _points(mesh, rgb, float(mid[0]), float(mid[1]), 1.5 * float((hi - lo).max()), angle)
    if seen < 0.5:
        return face
    face.found = True

    def area(*points):
        q = p[list(points), :2]
        (x0, y0), (x1, y1) = q.min(axis=0), q.max(axis=0)
        return (int(np.clip(x0, 0, W - 1)), int(np.clip(y0, 0, H - 1)),
                int(np.clip(x1 + 1, 1, W)), int(np.clip(y1 + 1, 1, H)))

    face.forehead = area(108, 337, 107, 336, 151)
    face.lower = area(2, 57, 287, 175)
    expr.setInput(p[_POINTS, :2].reshape(1, 146, 2).astype(np.float32))
    e = np.ravel(expr.forward())
    # head direction from the 3-D points: across the cheeks, and forehead to chin
    across, down = p[454] - p[234], p[152] - p[10]
    face.yaw = math.degrees(math.atan2(across[2], math.hypot(across[0], across[1])))
    face.pitch = math.degrees(math.atan2(down[2], math.hypot(down[0], down[1])))
    face.blink = float(max(e[list(_BLINK)]))
    face.eyes_open = 1.0 - _ramp(face.blink, 0.30, 0.50)
    gaze = float(max(e[list(_LOOK)]))
    face.facing = (1.0 - _ramp(abs(face.yaw), 20, 50)) * (1.0 - _ramp(abs(face.pitch), 25, 50)) \
        * (1.0 - 0.4 * _ramp(gaze, 0.5, 0.9))
    face.smile = _ramp(float(np.mean(e[list(_SMILE)])), 0.1, 0.5)
    face.odd = max(_ramp(float(max(e[list(_PUCKER)])), 0.4, 0.8),
                   _ramp(float(e[_JAW]), 0.3, 0.6) * (1.0 - face.smile))
    return face


def find(rgb: np.ndarray) -> List[Face]:
    """The faces of a photo, largest first."""
    small, k = shrink(rgb)
    rows = sorted(search(small), key=lambda r: -float(r[2] * r[3]))[:MAX_FACES]
    return [_examine(rgb, r, k) for r in rows]
