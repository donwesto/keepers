"""Does this photo show faces? (yes/no, and how many)

Purely informational: reads an already-decoded image, never touches a file. Uses
OpenCV's bundled frontal-face Haar cascade -- no extra dependencies.

It used to double as rotation detection (suggest the turn that reveals the most
upright faces). That only ever worked for photos with faces, so rotation is now
being evaluated with a general classifier instead (experiments/rotation/), and this
module only answers "are there faces". It still looks in all four orientations, so a
sideways or upside-down photo with people in it still counts as having faces.
"""

from __future__ import annotations

import logging
import threading

import cv2
import numpy as np
from PIL import Image

logger = logging.getLogger("keepers.app")

_DETECTION_MAX_EDGE = 500  # keep face detection cheap; run during normal scanning
_ROTATIONS_CW = (0, 90, 180, 270)  # degrees clockwise to test
_MIN_FACE_SIZE_FRACTION = 0.06  # ignore tiny false-positive detections


_per_thread = threading.local()


def _face_cascade() -> cv2.CascadeClassifier:
    """One detector per thread: OpenCV's classifier must not be used by two threads at
    once (the blur check measures photos in a thread pool; sharing it crashed the app)."""
    cascade = getattr(_per_thread, "cascade", None)
    if cascade is None:
        path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
        cascade = cv2.CascadeClassifier(path)
        if cascade.empty():
            raise RuntimeError(f"Failed to load face cascade from {path}")
        _per_thread.cascade = cascade
    return cascade


def _count_faces(gray: np.ndarray) -> int:
    cascade = _face_cascade()
    min_size = max(20, int(min(gray.shape[:2]) * _MIN_FACE_SIZE_FRACTION))
    faces = cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5, minSize=(min_size, min_size))
    return len(faces)


def _to_detection_grayscale(image: Image.Image) -> np.ndarray:
    w, h = image.size
    scale = min(1.0, _DETECTION_MAX_EDGE / max(w, h))
    if scale < 1.0:
        image = image.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.BILINEAR)
    return np.array(image.convert("L"), dtype=np.uint8)


def face_boxes(gray: np.ndarray) -> list[tuple[int, int, int, int]]:
    """Upright faces as (x, y, w, h) in `gray`'s own pixels, largest first. Detection
    runs on a small copy, like count_faces."""
    scale = min(1.0, _DETECTION_MAX_EDGE / max(gray.shape[:2]))
    small = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else gray
    min_size = max(20, int(min(small.shape[:2]) * _MIN_FACE_SIZE_FRACTION))
    found = _face_cascade().detectMultiScale(small, scaleFactor=1.1, minNeighbors=5, minSize=(min_size, min_size))
    boxes = [tuple(int(v / scale) for v in box) for box in found]
    return sorted(boxes, key=lambda b: -b[2] * b[3])


def count_faces(image: Image.Image) -> int:
    """Most faces found in any of the four orientations (0 = no faces)."""
    base_gray = _to_detection_grayscale(image)
    return max(_count_faces(np.rot90(base_gray, k=-(degrees // 90))) for degrees in _ROTATIONS_CW)
