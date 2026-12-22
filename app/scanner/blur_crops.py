"""Detail crops for the learned blur check (optional, config.blur_detail_crops).

The thumbnail is too small to show whether a photo is in focus, so the image model
also looks at two squares cut from the photo at up to 3000 px: around its most
detailed area (quality_technical.strongest_detail_center) and around its largest
face. On the user's verdicts these made the check clearly better than the thumbnail
(cross-validated AUC 0.84 vs 0.78).

Read-only like the rest of app/scanner: crops come from the
original, and only their features are cached (per content hash, ~5 KB).
"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from app.scanner.face_detection import face_boxes
from app.scanner.quality_technical import strongest_detail_center

MAX_EDGE = 3000  # the size crops are cut at (previews are this big)
CROP_SIZE = 448  # a detail square; the model sees it at 224 px
FEATURES = 1280


def _square(img: np.ndarray, cy: int, cx: int, size: int) -> np.ndarray:
    h, w = img.shape[:2]
    size = max(1, min(size, h, w))
    y0 = int(np.clip(cy - size // 2, 0, h - size))
    x0 = int(np.clip(cx - size // 2, 0, w - size))
    return img[y0:y0 + size, x0:x0 + size]


def crops_of(image: Image.Image) -> tuple[np.ndarray, np.ndarray | None]:
    """(detail crop, face crop or None) as BGR arrays."""
    bgr = cv2.cvtColor(np.array(image.convert("RGB")), cv2.COLOR_RGB2BGR)
    h, w = bgr.shape[:2]
    if max(h, w) > MAX_EDGE:
        scale = MAX_EDGE / max(h, w)
        bgr = cv2.resize(bgr, (round(w * scale), round(h * scale)), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    detail = _square(bgr, *strongest_detail_center(gray), CROP_SIZE).copy()
    faces = face_boxes(gray)
    if not faces:
        return detail, None
    x, y, fw, fh = faces[0]
    return detail, _square(bgr, y + fh // 2, x + fw // 2, int(1.1 * max(fw, fh))).copy()


def features_path(features_dir: Path, sha256: str) -> Path:
    return features_dir / f"{sha256}.npy"


def load_features(features_dir: Path, sha256: str) -> np.ndarray | None:
    """(2, 1280): detail crop, face crop (all NaN without a face)."""
    try:
        return np.load(features_path(features_dir, sha256)).astype(np.float32)
    except (FileNotFoundError, ValueError, OSError):
        return None


def save_features(features_dir: Path, sha256: str, detail: np.ndarray, face: np.ndarray | None) -> None:
    features_dir.mkdir(parents=True, exist_ok=True)
    face = np.full(FEATURES, np.nan, np.float32) if face is None else face
    np.save(features_path(features_dir, sha256), np.stack([detail, face]).astype(np.float16))
