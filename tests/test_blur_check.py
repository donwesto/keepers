"""The new sharpness measure, the user's sharp/blurry verdicts, and the evaluation
that compares the old and the new blur check on them.

- "Is anything in focus?": a sharp subject on a soft background is sharp; defocus,
  motion blur and noise on a blurred photo are blurry; a featureless photo is "can't tell".
- Verdicts are metadata only, recorded in tag_decisions with what both checks said.
- The evaluation measures photos scanned before the new measure from their preview.
"""

from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select

from app.config import QualityThresholds
from app.db.models import Photo, QualityAnalysis, TagDecision
from app.db.session import session_scope
from app.scanner.blur_evaluation import new_blur_threshold
from app.scanner.discovery import discover_images
from app.scanner.pipeline import process_file
from app.scanner.quality_technical import SHARPNESS_VERSION, compute_sharpness, compute_technical_metrics

THRESHOLD = new_blur_threshold(QualityThresholds())


def _scene(width: int = 1600, height: int = 1200, seed: int = 0) -> np.ndarray:
    """Solid shapes on a plain background, like objects in a photo."""
    rng = np.random.default_rng(seed)
    img = np.full((height, width, 3), 110, np.uint8)
    for _ in range(60):
        colour = tuple(int(v) for v in rng.integers(0, 255, 3))
        x, y, r = int(rng.integers(0, width)), int(rng.integers(0, height)), int(rng.integers(15, 120))
        if rng.random() < 0.5:
            cv2.circle(img, (x, y), r, colour, -1)
        else:
            cv2.rectangle(img, (x, y), (x + r, y + r), colour, -1)
    return img


def _sharpness(array: np.ndarray) -> float | None:
    return compute_sharpness(Image.fromarray(array))


def _motion_blur(array: np.ndarray, length: int = 15) -> np.ndarray:
    kernel = np.zeros((length, length), np.float32)
    kernel[length // 2, :] = 1.0 / length
    return cv2.filter2D(array, -1, kernel)


def test_sharp_photo_scores_above_the_threshold():
    assert _sharpness(_scene()) > THRESHOLD + 0.05


@pytest.mark.parametrize("sigma", [2.0, 4.0])
def test_out_of_focus_photo_scores_below_the_threshold(sigma):
    assert _sharpness(cv2.GaussianBlur(_scene(), (0, 0), sigma)) < THRESHOLD


def test_motion_blur_scores_below_the_threshold():
    assert _sharpness(_motion_blur(_scene())) < THRESHOLD


def test_sharp_subject_on_soft_background_counts_as_sharp():
    # The old whole-frame check flags this kind of photo (portrait, shallow depth of field).
    sharp = _scene()
    photo = cv2.GaussianBlur(sharp, (0, 0), 8)
    photo[400:800, 600:1050] = sharp[400:800, 600:1050]
    metrics = compute_technical_metrics(Image.fromarray(photo))
    assert metrics.sharpness > THRESHOLD
    assert metrics.blur_laplacian_variance < QualityThresholds().blur_variance_poor * 3


def test_noise_does_not_make_a_blurred_photo_look_sharp():
    rng = np.random.default_rng(1)
    blurred = cv2.GaussianBlur(_scene(), (0, 0), 3.0).astype(np.float32)
    noisy = np.clip(blurred + rng.normal(0, 4, blurred.shape), 0, 255).astype(np.uint8)
    assert _sharpness(noisy) < THRESHOLD


def test_noise_does_not_make_a_sharp_photo_look_blurry():
    rng = np.random.default_rng(2)
    noisy = np.clip(_scene().astype(np.float32) + rng.normal(0, 4, (1200, 1600, 3)), 0, 255).astype(np.uint8)
    assert _sharpness(noisy) > THRESHOLD


def test_photo_without_detail_is_unknown_not_blurry():
    sky = np.zeros((1200, 1600, 3), np.uint8)
    sky[:] = np.linspace(170, 230, 1200, dtype=np.uint8)[:, None, None]
    assert _sharpness(sky) is None


def test_original_and_preview_size_score_alike():
    original = _scene(4000, 3000)
    preview = cv2.resize(original, (3000, 2250), interpolation=cv2.INTER_AREA)
    assert abs(_sharpness(original) - _sharpness(preview)) < 0.05


# --- Verdicts and evaluation through the API ---------------------------------------

@pytest.fixture
def library(tmp_path: Path, monkeypatch):
    folder = tmp_path / "Fotos"
    folder.mkdir()
    sharp = _scene(800, 600)
    Image.fromarray(sharp).save(folder / "sharp.jpg", quality=92)
    Image.fromarray(cv2.GaussianBlur(sharp, (0, 0), 4)).save(folder / "soft.jpg", quality=92)
    Image.fromarray(_scene(800, 600, seed=5)).save(folder / "also_sharp.jpg", quality=92)

    monkeypatch.setenv("KEEPERS_APP_SUPPORT_DIR", str(tmp_path / "app_support"))
    from app.main import app

    with TestClient(app) as client:
        config = client.app.state.config
        config.source_directories = [str(folder.resolve())]
        for discovered in discover_images(str(folder)):
            with session_scope() as session:
                process_file(session, config, discovered)
        yield client


def _photo(name: str) -> Photo:
    with session_scope() as session:
        return session.execute(select(Photo).where(Photo.filename == name)).scalar_one()


def _judge(client: TestClient, name: str, verdict: str | None) -> dict:
    response = client.patch(f"/api/photos/{_photo(name).id}/blur-verdict", json={"verdict": verdict})
    assert response.status_code == 200
    return response.json()


def test_scan_stores_the_new_measure(library):
    with session_scope() as session:
        qa = session.execute(
            select(QualityAnalysis).join(Photo).where(Photo.filename == "soft.jpg")
        ).scalar_one()
        assert qa.sharpness_version == SHARPNESS_VERSION
        assert qa.sharpness < THRESHOLD


def test_verdict_is_stored_and_recorded_with_both_signals(library):
    client = library
    assert _judge(client, "soft.jpg", "BLURRY")["blur_verdict"] == "BLURRY"
    assert _judge(client, "soft.jpg", None)["blur_verdict"] is None
    with session_scope() as session:
        decisions = session.execute(
            select(TagDecision).where(TagDecision.kind == "blur").order_by(TagDecision.id)
        ).scalars().all()
        assert [d.decision for d in decisions] == ["blurry", "cleared"]
        signal = json.loads(decisions[0].signal)
        assert set(signal) == {"old_flag", "laplacian_variance", "sharpness"}
        assert signal["sharpness"] < THRESHOLD


def test_verdict_rejects_unknown_values(library):
    response = library.patch(f"/api/photos/{_photo('soft.jpg').id}/blur-verdict", json={"verdict": "MEH"})
    assert response.status_code == 422


def test_bulk_verdict_filter_and_count(library):
    client = library
    ids = [_photo("sharp.jpg").id, _photo("also_sharp.jpg").id]
    assert client.post("/api/photos/bulk-blur-verdict", json={"photo_ids": ids, "verdict": "SHARP"}).json() == {"changed": 2}
    judged = client.get("/api/photos", params={"blur_verdict": "SHARP"}).json()
    assert sorted(p["filename"] for p in judged["photos"]) == ["also_sharp.jpg", "sharp.jpg"]
    assert [p["filename"] for p in client.get("/api/photos", params={"blur_verdict": "none"}).json()["photos"]] == ["soft.jpg"]
    assert client.get("/api/photos/stats").json()["blur_judged"] == 2


def test_evaluation_compares_both_checks_and_measures_old_scans(library):
    client = library
    _judge(client, "sharp.jpg", "SHARP")
    _judge(client, "also_sharp.jpg", "SHARP")
    _judge(client, "soft.jpg", "BLURRY")
    with session_scope() as session:  # as if scanned before / with an older version of the measure
        for i, qa in enumerate(session.execute(select(QualityAnalysis)).scalars()):
            qa.sharpness = 0.99
            qa.sharpness_version = None if i % 2 else SHARPNESS_VERSION - 1

    report = client.post("/api/blur/evaluate").json()
    assert (report["judged"], report["judged_sharp"], report["judged_blurry"]) == (3, 2, 1)
    assert report["new"]["correct"] == 3
    assert report["best"] is not None
    assert all(p["new_right"] for p in report["photos"])
    with session_scope() as session:
        assert all(qa.sharpness_version == SHARPNESS_VERSION for qa in session.execute(select(QualityAnalysis)).scalars())


def test_shuffled_sort_is_stable_across_pages(library):
    client = library
    first = [p["id"] for p in client.get("/api/photos", params={"sort": "shuffled", "page_size": 2}).json()["photos"]]
    rest = [p["id"] for p in client.get("/api/photos", params={"sort": "shuffled", "page_size": 2, "page": 2}).json()["photos"]]
    assert len(set(first + rest)) == 3
