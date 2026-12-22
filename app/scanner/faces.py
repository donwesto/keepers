"""Find the faces in one picture and describe each one (face search).

YuNet finds faces with five landmarks; SFace turns each face, aligned by its landmarks,
into 128 numbers (unit length) -- the same person's faces point in similar directions,
so their dot product ("similarity") is high. Models: app/face_models.py.

Reads an already-decoded image (the original decoded at
reduced size); never touches a file except writing small face crops into the app's own
cache. When no face is found upright, the picture is also looked at turned by 90, 270
and 180 degrees, so a sideways photo with people in it still gets its faces.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

DETECT_MAX_EDGE = 1600  # faces of ~20 px and up at this size; the preview is 3000 px
SCORE_THRESHOLD = 0.8
NMS_THRESHOLD = 0.3
MIN_FACE_PX = 16  # smaller detections are mostly noise
CROP_PX = 128  # the stored square picture of a face
CROP_MARGIN = 0.35  # extra room around the box on each side, so the crop shows the head
_TURNS = (90, 270, 180)  # degrees clockwise, tried only when nothing is found upright


@dataclass
class FoundFace:
    box: tuple[float, float, float, float]  # x, y, w, h as fractions of the upright picture
    score: float
    size_px: int
    turned: int
    descriptor: np.ndarray  # (128,) float32, unit length
    crop: np.ndarray  # BGR, CROP_PX square, upright as the face was found
    measures: str | None = None  # see face_measures


_per_thread = threading.local()


def _models(detector_path: str, recognizer_path: str):
    """One detector and recognizer per thread: an OpenCV net must not be used by two
    threads at once (sharing the Haar cascade that way crashed the app)."""
    key = (detector_path, recognizer_path)
    if getattr(_per_thread, "key", None) != key:
        _per_thread.detector = cv2.FaceDetectorYN.create(detector_path, "", (320, 320), SCORE_THRESHOLD, NMS_THRESHOLD, 5000)
        _per_thread.recognizer = cv2.FaceRecognizerSF.create(recognizer_path, "")
        _per_thread.key = key
    return _per_thread.detector, _per_thread.recognizer


def to_detection_bgr(image: Image.Image) -> np.ndarray:
    w, h = image.size
    scale = min(1.0, DETECT_MAX_EDGE / max(w, h))
    rgb = image.convert("RGB")
    if scale < 1.0:
        rgb = rgb.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.BILINEAR)
    return cv2.cvtColor(np.asarray(rgb), cv2.COLOR_RGB2BGR)


def _turn(img: np.ndarray, degrees_cw: int) -> np.ndarray:
    return np.ascontiguousarray(np.rot90(img, k=-(degrees_cw // 90)))


def box_in_upright(box: tuple[float, float, float, float], turned_shape: tuple[int, int], degrees_cw: int):
    """A box (x, y, w, h in pixels) found in the picture turned `degrees_cw` clockwise,
    as fractions of the upright picture."""
    th, tw = turned_shape
    x, y, w, h = box
    corners = [(x, y), (x + w, y + h)]
    # Turned point (u, v) back to the upright picture (which is th wide and tw high when
    # it was turned a quarter).
    if degrees_cw == 90:
        pts = [(v, tw - u) for u, v in corners]
        width, height = th, tw
    elif degrees_cw == 270:
        pts = [(th - v, u) for u, v in corners]
        width, height = th, tw
    elif degrees_cw == 180:
        pts = [(tw - u, th - v) for u, v in corners]
        width, height = tw, th
    else:
        pts, width, height = corners, tw, th
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    left, top = max(0.0, min(xs)), max(0.0, min(ys))
    right, bottom = min(float(width), max(xs)), min(float(height), max(ys))
    return (left / width, top / height, (right - left) / width, (bottom - top) / height)


def _crop(img: np.ndarray, x: float, y: float, w: float, h: float) -> np.ndarray:
    side = max(w, h) * (1 + 2 * CROP_MARGIN)
    cx, cy = x + w / 2, y + h / 2
    left, top = int(round(cx - side / 2)), int(round(cy - side / 2))
    size = max(1, int(round(side)))
    padded = cv2.copyMakeBorder(img, size, size, size, size, cv2.BORDER_CONSTANT, value=(40, 40, 40))
    square = padded[top + size:top + 2 * size, left + size:left + 2 * size]
    return cv2.resize(square, (CROP_PX, CROP_PX), interpolation=cv2.INTER_AREA)


def _detect(detector, img: np.ndarray) -> np.ndarray:
    detector.setInputSize((img.shape[1], img.shape[0]))
    _, rows = detector.detect(img)
    if rows is None:
        return np.empty((0, 15), np.float32)
    return rows[np.minimum(rows[:, 2], rows[:, 3]) >= MIN_FACE_PX]


def crop_sharpness(crop: np.ndarray) -> float:
    """How sharp a face is: Laplacian variance of its CROP_PX square crop (BGR, or gray
    as read back from the stored crop file). Blurred and distant background faces score low."""
    gray = crop if crop.ndim == 2 else cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    return round(float(cv2.Laplacian(gray, cv2.CV_64F).var()), 1)


def face_measures(img: np.ndarray, row: np.ndarray) -> str:
    """JSON of a detector row in an upright picture: the five landmarks (right eye, left
    eye, nose, right and left mouth corner, as fractions of the picture), the size it was
    looked at in, and the sharpness of the face at a fixed size. For choosing faces that
    look straight ahead and lining them up (app/peoplelapse.py)."""
    h, w = img.shape[:2]
    crop = _crop(img, *(float(v) for v in row[:4]))
    points = [round(float(row[4 + i]) / (w if i % 2 == 0 else h), 5) for i in range(10)]
    return json.dumps({"points": points, "w": w, "h": h, "sharp": crop_sharpness(crop)})


def measures_again(image: Image.Image, boxes: dict[int, tuple[float, float, float, float]], detector_path: str,
                   recognizer_path: str) -> dict[int, str]:
    """Faces stored before their measures were kept: finds them again in the upright
    picture. boxes: {face id: stored box}; a face not found again gets ""."""
    detector, _ = _models(detector_path, recognizer_path)
    img = to_detection_bgr(image)
    rows = _detect(detector, img)
    h, w = img.shape[:2]
    result = {}
    for face_id, (x, y, bw, bh) in boxes.items():
        best, best_overlap = None, 0.5
        for row in rows:
            rx, ry, rw, rh = float(row[0]) / w, float(row[1]) / h, float(row[2]) / w, float(row[3]) / h
            ix = max(0.0, min(x + bw, rx + rw) - max(x, rx))
            iy = max(0.0, min(y + bh, ry + rh) - max(y, ry))
            union = bw * bh + rw * rh - ix * iy
            overlap = ix * iy / union if union > 0 else 0.0
            if overlap > best_overlap:
                best, best_overlap = row, overlap
        result[face_id] = face_measures(img, best) if best is not None else ""
    return result


def find_faces(image: Image.Image, detector_path: str, recognizer_path: str) -> list[FoundFace]:
    """Faces in an upright picture, biggest first."""
    detector, recognizer = _models(detector_path, recognizer_path)
    upright = to_detection_bgr(image)
    turned, img, rows = 0, upright, _detect(detector, upright)
    if len(rows) == 0:
        for degrees in _TURNS:
            candidate = _turn(upright, degrees)
            found = _detect(detector, candidate)
            if len(found):
                turned, img, rows = degrees, candidate, found
                break
    faces = []
    for row in rows:
        x, y, w, h = (float(v) for v in row[:4])
        descriptor = recognizer.feature(recognizer.alignCrop(img, row)).reshape(-1).astype(np.float32)
        descriptor /= max(float(np.linalg.norm(descriptor)), 1e-6)
        faces.append(FoundFace(
            box=box_in_upright((x, y, w, h), img.shape[:2], turned),
            score=float(row[14]),
            size_px=int(min(w, h)),
            turned=turned,
            descriptor=descriptor,
            measures=face_measures(img, row) if turned == 0 else "",
            crop=_crop(img, x, y, w, h),
        ))
    return sorted(faces, key=lambda f: -f.box[2] * f.box[3])


def crop_path(crops_dir: Path, sha256: str, number: int) -> Path:
    return crops_dir / f"{sha256}_{number}.jpg"


def save_crop(crops_dir: Path, sha256: str, number: int, crop: np.ndarray) -> None:
    crops_dir.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(crop_path(crops_dir, sha256, number)), crop, [cv2.IMWRITE_JPEG_QUALITY, 85])


def stored_crop_sharpness(crops_dir: Path, sha256: str, number: int) -> float | None:
    """crop_sharpness of a face's stored crop; None when the crop file can't be read."""
    crop = cv2.imread(str(crop_path(crops_dir, sha256, number)), cv2.IMREAD_GRAYSCALE)
    return None if crop is None else crop_sharpness(crop)


def descriptor_bytes(descriptor: np.ndarray) -> bytes:
    return descriptor.astype(np.float32).tobytes()


def descriptor_from(blob: bytes) -> np.ndarray:
    return np.frombuffer(blob, dtype=np.float32)
