"""Scan shortcuts that must not change what is stored."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from app.db.crud import get_photo_by_path
from app.db.session import session_scope
from app.scanner import quality_technical as qt
from app.scanner.discovery import discover_images
from app.scanner.pipeline import analyze_file, store_analysis


def test_without_the_quick_face_count_an_existing_count_stays(source_dir: Path, app_config):
    discovered = next(d for d in discover_images(str(source_dir)) if d.filename == "normal.jpg")
    with session_scope() as session:
        store_analysis(session, discovered, analyze_file(app_config, discovered.path))
        get_photo_by_path(session, discovered.path).face_count = 3  # as face search counted them
    analysis = analyze_file(app_config, discovered.path, count_faces_too=False)
    assert analysis.face_count is None and analysis.error is None
    with session_scope() as session:
        photo = get_photo_by_path(session, discovered.path)
        photo.scan_status = "PENDING"
        store_analysis(session, discovered, analysis)
        assert photo.face_count == 3


def test_the_fast_percentile_is_numpys():
    rng = np.random.default_rng(1)
    for size in (1, 2, 7, 1000, 12345):
        values = rng.normal(size=size).astype(np.float32)
        for q in (0, 30, 50, 99.9, 100):
            assert qt._percentile(values, q) == np.percentile(values, q)
