"""Still from video, step 2: what moves, found by comparing the lined-up frames with
each other (see __init__.py)."""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from app.video_still.align import _usable
from app.video_still.params import (
    AGREE,
    COMMON,
    COMPARE_LONG_SIDE,
    FOREGROUND_AREA,
    FOREGROUND_HEIGHT,
    FOREGROUND_NEAR,
    MIN_FRAMES,
    MIN_REGION,
    PATCH,
    TOLERANCE_PX,
    Prepared,
)


# --- 2. what moves, and where each part comes from ------------------------------------------

def _base_to(prepared: Prepared, base: int, i: int) -> np.ndarray:
    """3x3: base frame coordinates -> frame i's."""
    return prepared.to_frame[i] @ np.linalg.inv(prepared.to_frame[base])


def _lined_up(prepared: Prepared, base: int) -> tuple[np.ndarray, np.ndarray]:
    """Every frame lined up with the base (n, h, w, 3) float32, and where each has
    picture (n, h, w) bool: a frame shifted against the base leaves an edge empty.
    Frames that couldn't be lined up have no picture anywhere."""
    w, h = prepared.work_size
    n = len(prepared.frames)
    usable = _usable(prepared)
    stack = np.empty((n, h, w, 3), np.float32)
    valid = np.zeros((n, h, w), bool)
    ones = np.full((h, w), 255, np.uint8)
    flags = cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP
    for i, frame in enumerate(prepared.frames):
        matrix = _base_to(prepared, base, i)
        stack[i] = cv2.warpPerspective(frame, matrix, (w, h), flags=flags, borderMode=cv2.BORDER_REPLICATE)
        if usable[i] or i == base:
            inside = cv2.warpPerspective(ones, matrix, (w, h), flags=cv2.INTER_NEAREST | cv2.WARP_INVERSE_MAP,
                                         borderValue=0)
            valid[i] = cv2.erode(inside, np.ones((5, 5), np.uint8)) == 255
    return stack, valid


def _people_lined_up(prepared: Prepared, base: int) -> np.ndarray:
    """Where each frame shows a person, lined up with the base (n, h, w) bool; nowhere
    when people aren't outlined."""
    w, h = prepared.work_size
    n = len(prepared.frames)
    out = np.zeros((n, h, w), bool)
    if prepared.people is None:
        return out
    flags = cv2.INTER_NEAREST | cv2.WARP_INVERSE_MAP
    for i, mask in enumerate(prepared.people):
        out[i] = cv2.warpPerspective(mask.astype(np.uint8), _base_to(prepared, base, i), (w, h), flags=flags,
                                     borderValue=0) > 0
    return out


def _to_size(mask: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    return cv2.resize(mask.astype(np.uint8), size, interpolation=cv2.INTER_NEAREST) > 0


def _compare_stack(stack: np.ndarray, valid: np.ndarray, base: int) -> tuple[np.ndarray, np.ndarray]:
    """The lined-up frames at compare size, slightly blurred (noise, compression), each
    brought to the base's brightness (the camera adjusts exposure as it goes)."""
    h, w = stack.shape[1:3]
    f = COMPARE_LONG_SIDE / max(h, w)
    size = (max(1, round(w * f)), max(1, round(h * f)))
    small = np.stack([cv2.GaussianBlur(cv2.resize(x, size, interpolation=cv2.INTER_AREA), (3, 3), 0) for x in stack])
    small_valid = np.stack([cv2.resize(v.astype(np.uint8), size, interpolation=cv2.INTER_NEAREST) > 0 for v in valid])
    for i in range(len(small)):
        both = small_valid[i] & small_valid[base]
        if i != base and both.sum() > 100:
            for c in range(3):
                gain = np.median(small[base][..., c][both] + 1) / np.median(small[i][..., c][both] + 1)
                small[i][..., c] *= float(np.clip(gain, 0.8, 1.25))
    return small, small_valid


@dataclass
class Agreement:
    """How the lined-up frames agree with each other, pixel by pixel (compare size)."""
    same: np.ndarray         # (n, n, h, w) bool: frames i and j show the same there
    support: np.ndarray      # (n, h, w): weighted share of the other frames agreeing with i
    judged: np.ndarray       # (n, h, w): enough other frames there to judge it
    best: np.ndarray         # (h, w): the frame agreed with best, showing the background
    share: np.ndarray        # (h, w): that frame's support

    def clean(self, i: int) -> np.ndarray:
        """Where frame i shows the background: it agrees with the best-agreed frame."""
        n, _, h, w = self.same.shape
        agrees = np.take_along_axis(self.same[i], self.best[None], axis=0)[0]
        return (agrees | (self.best == i)) & self.judged[i]

    def moving(self, i: int) -> np.ndarray:
        """Where frame i shows something else than the background, clearly less agreed."""
        return ~self.clean(i) & (self.support[i] < COMMON * self.share) & self.judged[i]


def _agreement(small: np.ndarray, valid: np.ndarray) -> Agreement:
    """Compares every lined-up frame with every other. Two frames agree at a pixel when
    they differ by less than AGREE there, a neighbouring pixel allowed (TOLERANCE_PX):
    strict, as the background matches itself closely and different cars only roughly.
    (Someone walking along with the camera stays at the same spot for much of the clip;
    from a frame near either end, where they are elsewhere, they show clearly.)"""
    n = len(small)
    kernel = np.ones((2 * TOLERANCE_PX + 1, 2 * TOLERANCE_PX + 1), np.uint8)
    low = np.stack([cv2.erode(x, kernel) for x in small])
    high = np.stack([cv2.dilate(x, kernel) for x in small])
    same = np.zeros((n, n) + valid.shape[1:], bool)
    for i in range(n):
        same[i, i] = valid[i]
        if not valid[i].any():
            continue
        for j in range(i + 1, n):
            both = valid[i] & valid[j]
            if not both.any():
                continue
            outside_j = np.maximum(low[j] - small[i], small[i] - high[j]).max(axis=-1)
            outside_i = np.maximum(low[i] - small[j], small[j] - high[i]).max(axis=-1)
            apart = cv2.blur(np.minimum(outside_i, outside_j), (PATCH, PATCH))
            same[i, j] = same[j, i] = (apart < AGREE) & both
    support = np.zeros(valid.shape, np.float32)
    count = np.zeros(valid.shape, np.int16)
    for i in range(n):
        for j in range(n):
            if i != j:
                support[i] += same[i, j]
                count[i] += valid[i] & valid[j]
    support /= np.maximum(count, 1)
    judged = (count >= MIN_FRAMES) & valid
    ranked = np.where(judged, support, -1)
    best = ranked.argmax(axis=0)
    share = np.take_along_axis(ranked, best[None], axis=0)[0].clip(0)
    return Agreement(same=same, support=support, judged=judged, best=best, share=share)


def _clean_mark(raw: np.ndarray, area: int) -> np.ndarray:
    """Specks out, holes closed, small regions dropped."""
    raw = cv2.morphologyEx(raw, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    raw = cv2.morphologyEx(raw, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7)))
    count, labels, stats, _ = cv2.connectedComponentsWithStats(raw, connectivity=8)
    keep = np.zeros(count, bool)
    keep[1:] = stats[1:, cv2.CC_STAT_AREA] >= MIN_REGION * area
    return keep[labels]


def _foreground(mark: np.ndarray) -> np.ndarray:
    """The regions of a mark large enough to be in front: someone walking past the camera,
    a car close by. People and cars further off are left alone. Pieces of the mark close
    to such a region belong to it (a car's wheels, a bag), and the gaps between them are
    closed."""
    h, w = mark.shape
    mark = mark.astype(np.uint8)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mark, connectivity=8)
    keep = (stats[:, cv2.CC_STAT_HEIGHT] >= FOREGROUND_HEIGHT * h) | (stats[:, cv2.CC_STAT_AREA] >= FOREGROUND_AREA * h * w)
    keep[0] = False
    front = keep[labels]
    if not front.any():
        return front
    near = cv2.dilate(front.astype(np.uint8), _disk(max(2, round(FOREGROUND_NEAR * max(h, w))))).astype(bool)
    joined = np.unique(labels[near & (mark > 0)])
    front = np.isin(labels, joined[joined > 0])
    close = _disk(max(2, round(FOREGROUND_NEAR * max(h, w) / 2)))
    return cv2.morphologyEx(front.astype(np.uint8), cv2.MORPH_CLOSE, close).astype(bool)


def _ring_mismatch(base_frame: np.ndarray, frame: np.ndarray, band: np.ndarray) -> float:
    """How far a frame is from the base in a band, brightness matched (0-255)."""
    if band.sum() < 20:
        return 255.0
    b, f = base_frame[band], frame[band]
    gain = np.clip(b.mean(axis=0) / np.maximum(f.mean(axis=0), 1.0), 0.8, 1.25)
    return float(np.abs(b - f * gain).max(axis=1).mean())


def _to_work(small_mask: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    return cv2.resize(small_mask.astype(np.float32), size, interpolation=cv2.INTER_LINEAR) > 0.5


def _difference(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Largest difference of the three colours, per pixel."""
    return np.abs(a - b).max(axis=-1)


def _disk(radius: int) -> np.ndarray:
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * radius + 1, 2 * radius + 1))


def _largest_rectangle(free: np.ndarray) -> tuple[int, int, int, int]:
    """(x, y, w, h) of the largest axis-aligned rectangle where `free` is True."""
    h, w = free.shape
    heights = np.zeros(w, int)
    best = (0, 0, 0, 0, 0)
    for y in range(h):
        heights = np.where(free[y], heights + 1, 0)
        stack: list[int] = []
        for x in range(w + 1):
            current_h = heights[x] if x < w else 0
            while stack and heights[stack[-1]] >= current_h:
                top = heights[stack.pop()]
                left = stack[-1] + 1 if stack else 0
                area = top * (x - left)
                if area > best[0]:
                    best = (area, left, y - top + 1, x - left, top)
            stack.append(x)
    return best[1], best[2], best[3], best[4]
