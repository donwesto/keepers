"""Tests for the face yes/no check.

We don't test OpenCV's face-detection accuracy here -- that's a third-party
library's job, and generating a synthetic image reliable enough for a real Haar
cascade to detect is brittle. We test that all four orientations are looked at and
the best one counts.
"""

from __future__ import annotations

from unittest.mock import patch

from PIL import Image

from app.scanner import face_detection


def _count_with(per_rotation: list[int]) -> tuple[int, list[tuple[int, int]]]:
    """Run count_faces() with _count_faces returning per_rotation in call order
    (0, 90, 180, 270 degrees); also returns the shapes it was called with."""
    calls = iter(per_rotation)
    shapes = []

    def counts_fn(gray):
        shapes.append(gray.shape)
        return next(calls)

    image = Image.new("RGB", (200, 100), color="white")
    with patch.object(face_detection, "_count_faces", side_effect=counts_fn):
        return face_detection.count_faces(image), shapes


def test_upright_faces_are_counted():
    assert _count_with([2, 0, 0, 1])[0] == 2


def test_sideways_photo_still_counts_its_faces():
    count, shapes = _count_with([0, 3, 0, 0])
    assert count == 3
    assert shapes == [(100, 200), (200, 100), (100, 200), (200, 100)]  # all four orientations


def test_no_faces_anywhere_is_zero():
    assert _count_with([0, 0, 0, 0])[0] == 0


def test_real_face_cascade_loads_without_error():
    """Smoke test: the bundled Haar cascade actually loads and runs against a real
    (blank) image, exercising the OpenCV code path the mocked tests bypass."""
    assert face_detection.count_faces(Image.new("RGB", (300, 200), color="gray")) == 0
