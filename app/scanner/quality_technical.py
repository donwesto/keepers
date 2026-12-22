"""Stage 1 technical quality metrics: blur, exposure, contrast, resolution.

Pure, read-only, operates on an already-decoded PIL Image. No file I/O here.

Two blur measures exist side by side while the new one is being evaluated against
the user's own sharp/blurry verdicts (app/scanner/blur_evaluation.py):
- blur_laplacian_variance: one number for the whole frame. It mostly measures how
  much fine texture a photo has, so plain skies, snow, shallow depth of field and
  dark scenes read as "blurry" and sensor noise reads as "sharp".
- sharpness (compute_sharpness): "is anything in this photo in focus?"
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np
from PIL import Image

# Analysis is done on a resized copy so blur/contrast measurements are comparable
# across photos of wildly different resolutions (a raw Laplacian variance scales
# with image detail/resolution, not just genuine sharpness).
_ANALYSIS_MAX_EDGE = 1024


@dataclass
class TechnicalMetrics:
    width: int
    height: int
    blur_laplacian_variance: float
    dark_clip_pct: float
    bright_clip_pct: float
    mean_brightness: float
    contrast_stddev: float
    sharpness: float | None = None  # see compute_sharpness(); None = can't tell
    edge_blur_px: float | None = None  # see compute_edge_blur(); None = can't tell
    edge_shake_px: float | None = None


def _to_analysis_grayscale(image: Image.Image) -> np.ndarray:
    w, h = image.size
    scale = min(1.0, _ANALYSIS_MAX_EDGE / max(w, h))
    if scale < 1.0:
        image = image.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.BILINEAR)
    gray = np.array(image.convert("L"), dtype=np.uint8)
    return gray


def compute_technical_metrics(image: Image.Image) -> TechnicalMetrics:
    width, height = image.size
    gray = _to_analysis_grayscale(image)

    laplacian = cv2.Laplacian(gray, cv2.CV_64F)
    blur_variance = float(laplacian.var())

    total_pixels = gray.size
    dark_clip_pct = float(np.count_nonzero(gray <= 5)) / total_pixels
    bright_clip_pct = float(np.count_nonzero(gray >= 250)) / total_pixels
    mean_brightness = float(gray.mean())
    contrast_stddev = float(gray.std())
    edge_blur_px, edge_shake_px = compute_edge_blur(image)

    return TechnicalMetrics(
        width=width,
        height=height,
        blur_laplacian_variance=blur_variance,
        dark_clip_pct=dark_clip_pct,
        bright_clip_pct=bright_clip_pct,
        mean_brightness=mean_brightness,
        contrast_stddev=contrast_stddev,
        sharpness=compute_sharpness(image),
        edge_blur_px=edge_blur_px,
        edge_shake_px=edge_shake_px,
    )


# --- Sharpness: "is anything in focus?" ------------------------------------------
#
# The photo is measured at one fixed size, so a photo and its preview score alike, and
# split into tiles. Per tile, the measure is the one by Crete et al. (2007, "The blur
# effect"): blur the tile a little more and see how much of its edge strength that
# removes. A sharp edge loses most of it, an already-blurred edge hardly changes. It
# is a ratio, so it doesn't depend on brightness or contrast.
#
# Only the tiles with the strongest edges count -- where the subject and the most
# detail are, so a sharp face against a soft background is sharp. Edge strength is
# the sum of *squared* neighbour differences: a blurred edge spreads the same step
# over more pixels, which a plain sum wouldn't notice, so soft bokeh doesn't outrank
# the sharp subject; the strongest tiles are weighted by it too. (Picking the tiles
# that *scored* sharpest instead was the first version's flaw: on the user's verdicts
# it chose flat walls and sky, where only grain and JPEG ripple are left, and was no
# better than chance.)
#
# Horizontal and vertical edges are scored separately, each over its own strongest
# tiles, and the weaker direction wins: motion blur only softens the edges across the
# movement. (Taking the weaker direction per tile instead punished every tile whose
# detail runs one way, like a door frame.)
#
# Noise: neighbouring-pixel differences below a floor set by the photo's own noise
# level are ignored, so grain counts neither as detail nor as edges.

SHARPNESS_VERSION = 2  # bump when the measure changes; older stored values get re-measured
_SHARPNESS_MAX_EDGE = 2048
_SHARPNESS_TILES = 16  # along the long edge
_SHARPNESS_TOP_FRACTION = 0.1  # per direction: the 10% of tiles with the strongest edges
_SHARPNESS_MIN_EDGE_PER_PIXEL = 0.1  # weaker than this everywhere: too little detail to tell
_SHARPNESS_REBLUR = 9  # box filter length used to blur again
_NOISE_KERNEL = np.array([[1, -2, 1], [-2, 4, -2], [1, -2, 1]], np.float32)


def _percentile(values: np.ndarray, q: float) -> float:
    """np.percentile(values, q) (its default, linear method), by partitioning for just
    the two values around it instead of np.percentile's general path: the same number
    (numpy's own index and interpolation arithmetic) in half the time on a photo."""
    flat = values.ravel()
    n = flat.size
    position = np.float64((n - 1) * (q / 100))
    low = min(max(int(np.floor(position)), 0), n - 1)
    high = min(low + 1, n - 1)
    gamma = position - np.float64(low)
    part = np.partition(flat, [low, high]) if n > 1 else flat
    a, b = part[low], part[high]
    diff = b - a
    return float(b - diff * (1 - gamma) if gamma >= 0.5 else a + diff * gamma)


def estimate_noise_sigma(gray: np.ndarray) -> float:
    """Standard deviation of the photo's noise (Immerkaer 1996), measured on its
    flattest 30% so real detail isn't mistaken for noise."""
    f = gray.astype(np.float32)
    response = np.abs(cv2.filter2D(f, -1, _NOISE_KERNEL))[1:-1, 1:-1]
    gradient = np.hypot(cv2.Sobel(f, cv2.CV_32F, 1, 0), cv2.Sobel(f, cv2.CV_32F, 0, 1))[1:-1, 1:-1]
    flat = gradient <= _percentile(gradient, 30)
    if not flat.any():
        return 0.0
    return float(np.sqrt(np.pi / 2) * response[flat].mean() / 6)


def _tile_edges(tile: np.ndarray, noise_floor: float) -> list[tuple[float, float]]:
    """(edge strength, squared edge strength) across rows and across columns of one
    tile: the cheap half of _tile_sharpness, which picks the tiles that count."""
    per_direction = []
    for axis in (0, 1):
        edges = np.maximum(0, np.abs(np.diff(tile, axis=axis)) - noise_floor)
        per_direction.append((float(edges.sum()), float((edges ** 2).sum())))
    return per_direction


def _tile_sharpness(tile: np.ndarray, noise_floor: float) -> list[tuple[float, float, float]]:
    """(sharpness, edge strength, squared edge strength) across rows and across
    columns of one tile."""
    per_direction = []
    for axis in (0, 1):
        kernel = np.ones((_SHARPNESS_REBLUR, 1) if axis == 0 else (1, _SHARPNESS_REBLUR), np.float32)
        reblurred = cv2.filter2D(tile, -1, kernel / _SHARPNESS_REBLUR)
        edges = np.maximum(0, np.abs(np.diff(tile, axis=axis)) - noise_floor)
        edges_after = np.maximum(0, np.abs(np.diff(reblurred, axis=axis)) - noise_floor / 3)
        total = float(edges.sum())
        sharpness = float(np.maximum(0, edges - edges_after).sum() / total) if total > 0 else 0.0
        per_direction.append((sharpness, total, float((edges ** 2).sum())))
    return per_direction


def sharpness_of_gray(gray: np.ndarray) -> float | None:
    """0 (completely blurred) .. 1 (crisp) for an 8-bit greyscale array already at
    analysis size; None when no part of the photo has enough detail to tell."""
    noise = estimate_noise_sigma(gray)
    f = cv2.GaussianBlur(gray.astype(np.float32), (0, 0), 0.6)
    noise_floor = 3.0 * noise
    h, w = f.shape
    size = max(16, max(h, w) // _SHARPNESS_TILES)
    corners = [(y, x) for y in range(0, h - size + 1, size) for x in range(0, w - size + 1, size)]
    tiles = np.array([
        [value for direction in _tile_edges(f[y:y + size, x:x + size], noise_floor) for value in direction]
        for y, x in corners
    ])  # per tile: edges, squared edges -- across rows, then across columns
    if len(tiles) < 2:
        return None
    count = max(2, int(len(tiles) * _SHARPNESS_TOP_FRACTION))
    strongest = np.argsort(-(tiles[:, 1] + tiles[:, 3]))[:count]
    if (tiles[strongest, 0] + tiles[strongest, 2]).mean() < _SHARPNESS_MIN_EDGE_PER_PIXEL * size * size:
        return None
    # Re-blurring is the expensive part: only for the tiles that count.
    tops = [np.argsort(-tiles[:, column])[:count] for column in (1, 3)]
    sharp = {i: _tile_sharpness(f[y:y + size, x:x + size], noise_floor)
             for i in set(np.concatenate(tops).tolist()) for y, x in [corners[i]]}
    per_direction = []
    for direction, top in enumerate(tops):
        squared = tiles[top, 1 + 2 * direction]
        values = np.array([sharp[i][direction][0] for i in top])
        per_direction.append(float((values * squared).sum() / squared.sum()) if squared.sum() > 0 else 0.0)
    return min(per_direction)


def strongest_detail_center(gray: np.ndarray) -> tuple[int, int]:
    """(y, x) centre of the tile with the strongest edges -- where a photo's most
    detailed part is, and so where focus can best be judged."""
    noise_floor = 3.0 * estimate_noise_sigma(gray)
    f = cv2.GaussianBlur(gray.astype(np.float32), (0, 0), 0.6)
    h, w = f.shape
    size = max(16, max(h, w) // _SHARPNESS_TILES)
    best, center = -1.0, (h // 2, w // 2)
    for y in range(0, h - size + 1, size):
        for x in range(0, w - size + 1, size):
            (_, squared_0), (_, squared_1) = _tile_edges(f[y:y + size, x:x + size], noise_floor)
            if squared_0 + squared_1 > best:
                best, center = squared_0 + squared_1, (y + size // 2, x + size // 2)
    return center


def sharpness_gray(image: Image.Image) -> np.ndarray:
    """The photo as greyscale at the size sharpness is measured at."""
    w, h = image.size
    scale = min(1.0, _SHARPNESS_MAX_EDGE / max(w, h))
    if scale < 1.0:
        # BOX = area averaging, which also averages out sensor noise like a preview does.
        image = image.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.BOX)
    return np.array(image.convert("L"), dtype=np.uint8)


def compute_sharpness(image: Image.Image) -> float | None:
    return sharpness_of_gray(sharpness_gray(image))


# --- Edge blur: "how wide are this photo's crispest edges?" -----------------------------
#
# Finds hard blur and shake without any training, in plain pixels, so a threshold means
# the same on every photo. The edges come from Canny; at each one, the rise in brightness
# around it divided by its steepest slope (Scharr) is its width. A crisp edge is narrow
# however bright or contrasty it is.
#
# Two values, both at one fixed size, since hard blur shows at screen size and softness
# only visible at 100% is deliberately not what this is after:
# - blur: the narrowest 10% of all edges. Whatever is in focus keeps it low, so a sharp
#   subject against bokeh isn't blurry, while a light painting or a bird in a plain sky
#   doesn't count against a photo as it would with the Laplacian's "how much texture".
# - shake: the same per edge direction, the worst direction. Motion only widens the edges
#   across the movement, so it can stay sharp in the other direction.
# On the user's 11,000 previews, about 9-10 of the worst 12 by either value were really
# blurred, against about 1 of 12 for the Laplacian. It holds up for roughly the worst 5%;
# below that it can't tell sharp from soft, so it makes a list to look through, no verdict.

EDGE_BLUR_VERSION = 1  # bump when the measure changes; older stored values get re-measured
_EDGE_MAX_EDGE = 1024
_EDGE_MIN_RANGE = 30  # brightness range below this (flat, nearly black): can't tell
_EDGE_RISE_WINDOW = 21
_EDGE_MIN_SLOPE = 2.0  # per pixel; what's flatter isn't an edge but a gradient
_EDGE_MIN_RISE = 20.0
_EDGE_MIN_EDGES = 100
_EDGE_FAINT_CANNY = (10.0, 25.0)
_EDGE_DIRECTIONS = 6
_EDGE_MIN_PER_DIRECTION = 30
_EDGE_MIN_DIRECTIONS = 3  # with fewer, a photo's edges all run one way: nothing to compare


def edge_blur_of_gray(gray: np.ndarray) -> tuple[float | None, float | None]:
    """(blur, shake) as edge widths in pixels for an 8-bit greyscale array already at
    analysis size. Higher is blurrier; None when the photo doesn't have the edges to tell."""
    f = gray.astype(np.float32)
    low, high = _percentile(f, 1), _percentile(f, 99)
    if high - low < _EDGE_MIN_RANGE:
        return None, None
    smooth = cv2.GaussianBlur(f, (0, 0), 0.7)
    gx = cv2.Scharr(smooth, cv2.CV_32F, 1, 0) / 16
    gy = cv2.Scharr(smooth, cv2.CV_32F, 0, 1) / 16
    slope = np.hypot(gx, gy)
    median = float(np.median(gray))
    window = np.ones((_EDGE_RISE_WINDOW, _EDGE_RISE_WINDOW), np.uint8)
    rise = cv2.dilate(smooth, window) - cv2.erode(smooth, window)
    candidates = (slope > _EDGE_MIN_SLOPE) & (rise > _EDGE_MIN_RISE)
    strong = (cv2.Canny(gray, max(20.0, 0.66 * median), max(50.0, 1.33 * median)) > 0) & candidates
    if np.count_nonzero(strong) < _EDGE_MIN_EDGES:
        # Thresholds this high find nothing in a badly defocused photo, the very thing to
        # catch: look again for faint edges, so it comes out wide rather than "can't tell".
        strong = (cv2.Canny(gray, _EDGE_FAINT_CANNY[0], _EDGE_FAINT_CANNY[1]) > 0) & candidates
    if np.count_nonzero(strong) < _EDGE_MIN_EDGES:
        return None, None
    width = rise[strong] / slope[strong]
    blur = _percentile(width, 10)
    angle = (np.arctan2(gy[strong], gx[strong]) % np.pi) / np.pi
    direction = np.minimum((angle * _EDGE_DIRECTIONS).astype(int), _EDGE_DIRECTIONS - 1)
    per_direction = [_percentile(width[direction == d], 10) for d in range(_EDGE_DIRECTIONS)
                     if np.count_nonzero(direction == d) >= _EDGE_MIN_PER_DIRECTION]
    return blur, max(per_direction) if len(per_direction) >= _EDGE_MIN_DIRECTIONS else None


def compute_edge_blur(image: Image.Image) -> tuple[float | None, float | None]:
    gray = np.array(image.convert("L"), dtype=np.uint8)
    scale = _EDGE_MAX_EDGE / max(gray.shape)
    if scale < 1:
        gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    return edge_blur_of_gray(gray)
