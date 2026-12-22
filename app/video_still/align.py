"""Still from video, step 1: reading and lining up the frames (see __init__.py)."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

from app.video_still.params import DEFAULT_SPAN_S, MIN_ALIGNMENT, Prepared


# --- 1. reading and lining up ---------------------------------------------------------------

def _stamp(path: str) -> tuple[int, float]:
    st = Path(path).stat()
    return st.st_size, st.st_mtime


def _gray(frame: np.ndarray) -> np.ndarray:
    return cv2.GaussianBlur(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (5, 5), 0).astype(np.float32)


def _features(frame: np.ndarray):
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    return cv2.SIFT_create(nfeatures=2000).detectAndCompute(gray, None)


def _homography(features_a, features_b) -> tuple[np.ndarray | None, int]:
    """3x3 taking a's coordinates to b's, from matched feature points (RANSAC leaves out
    what moves), and the number of points that agree with it."""
    (points_a, desc_a), (points_b, desc_b) = features_a, features_b
    if desc_a is None or desc_b is None or len(points_a) < 8 or len(points_b) < 8:
        return None, 0
    pairs = cv2.BFMatcher(cv2.NORM_L2).knnMatch(desc_a, desc_b, k=2)
    good = [p[0] for p in pairs if len(p) == 2 and p[0].distance < 0.75 * p[1].distance]
    if len(good) < 8:
        return None, 0
    src = np.float32([points_a[m.queryIdx].pt for m in good])
    dst = np.float32([points_b[m.trainIdx].pt for m in good])
    matrix, inliers = cv2.findHomography(src, dst, cv2.RANSAC, 3.0)
    if matrix is None or not _plausible(matrix):
        return None, 0
    return matrix, int(inliers.sum())


def _plausible(matrix: np.ndarray) -> bool:
    """A hand-held camera between two frames of a short clip: no flips, no wild scaling or
    perspective."""
    det = np.linalg.det(matrix[:2, :2])
    return 0.5 < det < 2.0 and abs(matrix[2, 0]) < 2e-3 and abs(matrix[2, 1]) < 2e-3


def _align_ecc(reference: np.ndarray, gray: np.ndarray) -> np.ndarray:
    """Fallback without feature points: rotation and shift by intensity (ECC)."""
    criteria = (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 60, 1e-5)
    try:
        (dx, dy), _ = cv2.phaseCorrelate(reference, gray)
        warp = np.array([[1, 0, dx], [0, 1, dy]], np.float32)
        _, warp = cv2.findTransformECC(reference, gray, warp, cv2.MOTION_EUCLIDEAN, criteria, None, 1)
    except cv2.error:
        (dx, dy), _ = cv2.phaseCorrelate(reference, gray)
        warp = np.array([[1, 0, dx], [0, 1, dy]], np.float32)
    return np.vstack([warp.astype(np.float64), [0, 0, 1]])


def _correlation(reference: np.ndarray, gray: np.ndarray, matrix: np.ndarray) -> float:
    """How alike reference and frame are once lined up, where the frame has picture."""
    h, w = reference.shape
    lined = cv2.warpPerspective(gray, matrix, (w, h), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP)
    inside = cv2.warpPerspective(np.ones((h, w), np.uint8), matrix, (w, h),
                                 flags=cv2.INTER_NEAREST | cv2.WARP_INVERSE_MAP) > 0
    if inside.sum() < 0.3 * h * w:
        return 0.0
    return float(np.corrcoef(reference[inside], lined[inside])[0, 1])


def default_span(duration: float) -> tuple[float, float]:
    return 0.0, min(duration, DEFAULT_SPAN_S)


def _at_edge(mark: np.ndarray) -> np.ndarray:
    """The regions of a mark that touch the left, right or top edge of the picture: coming
    in or going out. (Someone close to the camera is cut off at the bottom anyway.)"""
    count, labels = cv2.connectedComponents(mark.astype(np.uint8), connectivity=8)
    edge = np.zeros(count, bool)
    for side in (labels[:2], labels[:, :2], labels[:, -2:]):
        edge[np.unique(side)] = True
    edge[0] = False
    return edge[labels]


def _usable(prepared: Prepared) -> list[bool]:
    return [score >= MIN_ALIGNMENT for score in prepared.alignment]
