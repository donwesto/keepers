"""Still from video, step 3: the full-size image, its patches lined up and their light
matched, and the files written (see __init__.py)."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

from app.video_still.align import _plausible
from app.video_still.compare import _disk
from app.video_still.params import (
    LIGHT_MAX,
    LIGHT_OUTLIER,
    LOCAL_AREA,
    LOCAL_CONTEXT,
    LOCAL_GAIN,
    LOCAL_MAX,
    LOCAL_MIN,
    LOCAL_POINTS,
    REFINE_MAX,
    RING_PX,
    StillError,
)
from app.video_still.planning import Plan


# --- 3. the full-size image -----------------------------------------------------------------

PALETTE = [(73, 91, 123), (34, 110, 245), (253, 136, 25), (16, 160, 110), (170, 80, 220),
           (230, 60, 60), (20, 170, 200), (200, 170, 20), (240, 110, 170)]  # RGB; [0] = base
UNCOVERED_RGB = (226, 21, 102)


def _write_png(path: Path, rgb_or_rgba: np.ndarray) -> int:
    channels = rgb_or_rgba.shape[-1]
    bgr = cv2.cvtColor(rgb_or_rgba, cv2.COLOR_RGBA2BGRA if channels == 4 else cv2.COLOR_RGB2BGR)
    if not cv2.imwrite(str(path), bgr, [cv2.IMWRITE_PNG_COMPRESSION, 3]):
        raise StillError(f"Couldn't write {path.name}")
    return path.stat().st_size


def _write_jpeg(path: Path, rgb: np.ndarray, quality: int = 88) -> None:
    if not cv2.imwrite(str(path), cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR), [cv2.IMWRITE_JPEG_QUALITY, quality]):
        raise StillError(f"Couldn't write {path.name}")


def _mask_overlay(plan_: Plan) -> np.ndarray:
    """The mark at working size, for drawing over the base while painting: automatic in
    amber, painted in red; transparent elsewhere."""
    h, w = plan_.auto.shape
    out = np.zeros((h, w, 4), np.uint8)
    out[plan_.auto] = (250, 188, 2, 150)
    out[plan_.painted] = (226, 21, 102, 150)
    return out


def _match_light(patch: np.ndarray, base: np.ndarray, ring: np.ndarray) -> np.ndarray:
    """The patch with a smooth change of light, so it meets the picture around it: the
    donor frame may be a little brighter or warmer (the camera adjusts as it goes). The
    change is measured on the ring (pixels that disagree a lot, something else there,
    are left out) and spread inside, slowly varying."""
    diff = base.astype(np.float32) - patch.astype(np.float32)
    good = ring & (np.abs(diff).max(axis=2) < LIGHT_OUTLIER)
    if np.count_nonzero(good) < 100:
        return patch
    mean = diff[good].mean(axis=0)
    f = 4  # a smooth field: worked out at a quarter of the size
    small = (max(1, patch.shape[1] // f), max(1, patch.shape[0] // f))
    weight = cv2.resize(good.astype(np.float32), small, interpolation=cv2.INTER_AREA)
    total = cv2.resize(diff * good[..., None], small, interpolation=cv2.INTER_AREA)
    sigma = max(3.0, max(small) / 6)
    weight = cv2.GaussianBlur(weight, (0, 0), sigma)
    total = cv2.GaussianBlur(total, (0, 0), sigma)
    # Far from the ring the field turns into the mean change.
    lean = 0.02
    offset = (total + lean * mean) / (weight + lean)[..., None]
    offset = cv2.resize(offset, (patch.shape[1], patch.shape[0]), interpolation=cv2.INTER_LINEAR)
    offset = np.clip(offset, -LIGHT_MAX, LIGHT_MAX)
    return np.clip(patch.astype(np.float32) + offset, 0, 255).round().astype(np.uint8)


def _shift(dx: float, dy: float) -> np.ndarray:
    return np.array([[1, 0, dx], [0, 1, dy], [0, 0, 1]], np.float64)


def _detail(gray: np.ndarray) -> np.ndarray:
    """The fine structure of a picture: edges and texture, without its light."""
    gray = gray.astype(np.float32)
    return gray - cv2.GaussianBlur(gray, (0, 0), 4)


def _fit_score(detail_base: np.ndarray, patch: np.ndarray, ring: np.ndarray) -> float:
    """How well a patch's structure continues the picture's on the ring around it (the
    correlation of fine detail: light differences don't count, a paving joint that
    jumps does)."""
    a = detail_base[ring]
    b = _detail(cv2.cvtColor(patch, cv2.COLOR_RGB2GRAY))[ring]
    norm = float(np.sqrt((a * a).sum() * (b * b).sum()))
    return float((a * b).sum()) / norm if norm > 0 else 0.0


def _local_fit(rgb: np.ndarray, to_box: np.ndarray, size: tuple[int, int], around: np.ndarray,
               base_gray: np.ndarray) -> np.ndarray | None:
    """A homography for one patch from the picture right around it. The frames were lined
    up on the whole picture, but when the camera moved, the near ground and far walls
    shift by different amounts. The motion between base and donor is followed pixel by
    pixel (optical flow, at half size) on `around`, and a plane is fitted to it. Returns
    the matrix taking box coordinates in the base to the donor frame, or None."""
    w, h = size
    donor = cv2.warpPerspective(rgb, to_box, (w, h), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
                                borderMode=cv2.BORDER_REPLICATE)
    half = (max(8, w // 2), max(8, h // 2))
    a = cv2.resize(base_gray.astype(np.uint8), half, interpolation=cv2.INTER_AREA)
    b = cv2.resize(cv2.cvtColor(donor, cv2.COLOR_RGB2GRAY), half, interpolation=cv2.INTER_AREA)
    flow = cv2.calcOpticalFlowFarneback(a, b, None, 0.5, 5, 15, 5, 7, 1.5, 0) * 2
    ys, xs = np.nonzero(around)
    if len(xs) < 4 * LOCAL_MIN:
        return None
    step = max(1, len(xs) // LOCAL_POINTS)
    ys, xs = ys[::step], xs[::step]
    src = np.float32(np.stack([xs, ys], 1))
    hy, hx = np.minimum(ys // 2, half[1] - 1), np.minimum(xs // 2, half[0] - 1)
    dst = src + flow[hy, hx]
    local, inliers = cv2.findHomography(src, dst, cv2.RANSAC, 2.0)
    if local is None or int(inliers.sum()) < max(LOCAL_MIN, len(src) // 5) or not _plausible(local):
        return None
    # Only a correction: the box's corners may move some, not jump.
    corners = np.float32([[0, 0], [w, 0], [w, h], [0, h]]).reshape(-1, 1, 2)
    if np.abs(cv2.perspectiveTransform(corners, local) - corners).max() > LOCAL_MAX * max(rgb.shape[:2]):
        return None
    return to_box @ local


def _copy_patches(rgb: np.ndarray, matrix: np.ndarray, where: np.ndarray, marked: np.ndarray,
                  base_rgb: np.ndarray, base_gray: np.ndarray, out: np.ndarray, scale: float) -> None:
    """Copies the donor frame's pixels into `out` where `where` says, patch by patch.
    Each patch is lined up once more on the picture around it: first on the plane right
    around it, then by a shift at full size (the lining up was only as exact as the
    working size). Each step is kept only when the patch's structure then continues the
    picture's better. Last its light is matched to the picture around it."""
    H, W = where.shape
    pad = int(round(2 * RING_PX * scale))
    count, pieces, stats, _ = cv2.connectedComponentsWithStats(where.astype(np.uint8), connectivity=8)
    flags = cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP
    limit = REFINE_MAX * W
    for k in range(1, count):
        x, y, bw, bh, area = stats[k]
        x0, y0, x1, y1 = max(0, x - pad), max(0, y - pad), min(W, x + bw + pad), min(H, y + bh + pad)
        piece = pieces[y0:y1, x0:x1] == k
        to_patch = matrix @ _shift(x0, y0)

        def warp(m: np.ndarray) -> np.ndarray:
            return cv2.warpPerspective(rgb, m, (x1 - x0, y1 - y0), flags=flags, borderMode=cv2.BORDER_REPLICATE)

        patch = warp(to_patch)
        ring = cv2.dilate(piece.astype(np.uint8), _disk(pad // 2)).astype(bool) & ~marked[y0:y1, x0:x1]
        if area >= 400 and ring.sum() >= 200:
            target = base_gray[y0:y1, x0:x1]
            detail = _detail(target)
            best = _fit_score(detail, patch, ring)
            if area >= LOCAL_AREA * scale * scale:
                reach = max(pad, int(LOCAL_CONTEXT * max(bw, bh)))
                cx0, cy0 = max(0, x - reach), max(0, y - reach)
                cx1, cy1 = min(W, x + bw + reach), min(H, y + bh + reach)
                whole = (pieces[cy0:cy1, cx0:cx1] == k).astype(np.uint8)
                around = cv2.dilate(whole, _disk(pad)).astype(bool) & ~marked[cy0:cy1, cx0:cx1]
                fitted = _local_fit(rgb, matrix @ _shift(cx0, cy0), (cx1 - cx0, cy1 - cy0), around,
                                    base_gray[cy0:cy1, cx0:cx1])
                if fitted is not None:
                    m = fitted @ _shift(x0 - cx0, y0 - cy0)
                    candidate = warp(m)
                    score = _fit_score(detail, candidate, ring)
                    if score > best + LOCAL_GAIN:
                        patch, best, to_patch = candidate, score, m
            try:
                _, t = cv2.findTransformECC(target, cv2.cvtColor(patch, cv2.COLOR_RGB2GRAY).astype(np.float32),
                                            np.eye(2, 3, dtype=np.float32), cv2.MOTION_TRANSLATION,
                                            (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 40, 1e-4),
                                            ring.astype(np.uint8), 5)
                dx, dy = float(t[0, 2]), float(t[1, 2])
                if abs(dx) <= limit and abs(dy) <= limit and (dx or dy):
                    moved = warp(to_patch @ _shift(dx, dy))
                    if _fit_score(detail, moved, ring) > best:
                        patch = moved
            except cv2.error:
                pass
        patch = _match_light(patch, base_rgb[y0:y1, x0:x1], ring)
        out[y0:y1, x0:x1][piece] = patch[piece]
