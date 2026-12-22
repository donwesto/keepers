"""The learned blur check: trained on the user's sharp/blurry verdicts, it writes
P(blurry) for the library and -- only once the user chooses it -- sets the BLUR
reason and the quality labels. Labels set by hand always stay."""

from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select

from app import rotation_model, tag_decisions
from app.db.crud import set_manual_label
from app.db.models import Photo
from app.db.session import session_scope
from app.scanner import blur_classifier as bc
from app.scanner import blur_crops, blur_job
from app.scanner import rotation_classifier as rc
from app.scanner.discovery import discover_images
from app.scanner.pipeline import process_file
from tests.test_blur_check import _scene


class _TinyFeaturizer:
    """Stand-in for the image model: 8x8 grey thumbnails, which say nothing about blur --
    the measured values have to carry the signal."""

    def views(self, img_bgr):
        gray = cv2.resize(cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY), (8, 8), interpolation=cv2.INTER_AREA)
        return np.stack([gray.astype(np.float32).ravel()] * 4)

    def embed(self, crop_bgr):
        """A crop's edge strength at full detail, padded to the real feature size --
        something only a full-resolution look can tell."""
        gray = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)
        out = np.zeros(blur_crops.FEATURES, np.float32)
        out[0] = np.abs(np.diff(gray, axis=1)).mean()
        return out


def test_head_learns_and_survives_save_and_load(tmp_path: Path):
    rng = np.random.default_rng(0)
    blurry = rng.random(120) < 0.4
    image_part = rng.normal(size=(120, 32)).astype(np.float32)
    measured = np.stack([bc.measured_features(0.3 if b else 0.7, 50.0, 100.0, 40.0) for b in blurry])
    measured[:, 0] += rng.normal(0, 0.08, 120)
    measured[5, 0] = np.nan  # missing values are filled in, not fatal
    x = np.hstack([image_part, measured])

    assert bc.auc(bc.cross_validate(x, blurry), blurry) > 0.9
    head = bc.BlurHead.train(x, blurry)
    head.save(tmp_path / "head.npz")
    assert np.allclose(bc.BlurHead.load(tmp_path / "head.npz").proba(x), head.proba(x))


@pytest.fixture
def library(tmp_path: Path, app_config, monkeypatch):
    folder = tmp_path / "Fotos"
    folder.mkdir()
    for i in range(12):
        sharp = _scene(800, 600, seed=i)
        Image.fromarray(sharp).save(folder / f"sharp{i}.jpg", quality=92)
        Image.fromarray(cv2.GaussianBlur(sharp, (0, 0), 3)).save(folder / f"soft{i}.jpg", quality=92)
    Image.fromarray(cv2.GaussianBlur(_scene(800, 600, seed=50), (0, 0), 3)).save(folder / "unjudged_soft.jpg", quality=92)
    Image.fromarray(_scene(800, 600, seed=51)).save(folder / "unjudged_sharp.jpg", quality=92)
    for discovered in discover_images(str(folder)):
        with session_scope() as session:
            process_file(session, app_config, discovered)
    with session_scope() as session:
        for photo in session.execute(select(Photo)).scalars():
            if not photo.filename.startswith("unjudged"):
                tag_decisions.set_blur_verdict(session, photo, "BLURRY" if photo.filename.startswith("soft") else "SHARP")

    monkeypatch.setattr(rotation_model, "is_ready", lambda config: True)
    monkeypatch.setattr(rc, "featurizer_for", lambda model_path: _TinyFeaturizer())
    return app_config


def _photo(name: str) -> Photo:
    with session_scope() as session:
        photo = session.execute(select(Photo).where(Photo.filename == name)).scalar_one()
        photo.reasons, photo.quality_analysis  # load before the session closes
        return photo


def _automated_reasons(name: str) -> set[str]:
    return {r.reason for r in _photo(name).reasons if r.source == "AUTOMATED"}


def test_check_trains_on_verdicts_and_rates_the_library(library):
    summary = blur_job.run_blur_check(library, None)

    assert summary["retrained"] and summary["model_version"] == 1 and summary["checked"] == 26
    assert _photo("unjudged_soft.jpg").blur_probability > 0.5 > _photo("unjudged_sharp.jpg").blur_probability
    meta = json.loads((library.models_dir / blur_job.META_FILE).read_text())
    assert (meta["judged_sharp"], meta["judged_blurry"]) == (12, 12)
    assert meta["learned"]["auc"] > 0.9  # cross-validated
    assert set(meta) >= {"texture", "measure"}
    assert (library.models_dir / "blur_head_v1.npz").exists()
    # Labels don't change until the user chooses the learned check.
    assert summary["relabeled"] == 0


def test_same_verdicts_reuse_the_model(library):
    blur_job.run_blur_check(library, None)
    assert not blur_job.run_blur_check(library, None)["retrained"]
    with session_scope() as session:
        photo = session.execute(select(Photo).where(Photo.filename == "unjudged_soft.jpg")).scalar_one()
        tag_decisions.set_blur_verdict(session, photo, "BLURRY")
    # Automatic retraining is off by default: a new verdict waits for "Retrain now".
    assert not blur_job.run_blur_check(library, None)["retrained"]
    library.auto_retrain_after = 20
    assert blur_job.run_blur_check(library, None)["model_version"] == 2  # switched on: a new verdict retrains


def test_too_few_verdicts_explain_what_is_missing(library):
    with session_scope() as session:
        for photo in session.execute(select(Photo).where(Photo.filename.like("soft%"))).scalars():
            tag_decisions.set_blur_verdict(session, photo, None)
    with pytest.raises(RuntimeError, match="Judge at least 10"):
        blur_job.run_blur_check(library, None)


def test_choosing_the_learned_check_relabels_but_keeps_manual_labels(library):
    blur_job.run_blur_check(library, None)
    with session_scope() as session:
        photo = session.execute(select(Photo).where(Photo.filename == "unjudged_soft.jpg")).scalar_one()
        set_manual_label(session, photo, "EXCELLENT")
        sharp = session.execute(select(Photo).where(Photo.filename == "unjudged_sharp.jpg")).scalar_one()
        sharp.blur_probability = 0.9  # pretend the learned check calls it blurry

    library.blur_check = "learned"
    with session_scope() as session:
        assert blur_job.relabel(session, library) > 0
    assert "BLUR" in _automated_reasons("unjudged_sharp.jpg")
    manual = _photo("unjudged_soft.jpg")
    assert manual.effective_quality_label == "EXCELLENT" and manual.is_manual_override

    library.blur_check = "texture"
    with session_scope() as session:
        blur_job.relabel(session, library)
    assert ("BLUR" in _automated_reasons("unjudged_sharp.jpg")) == (
        _photo("unjudged_sharp.jpg").quality_analysis.blur_laplacian_variance < 120
    )


def test_detail_crops_retrain_on_them_and_keep_a_thumbnail_comparison(library):
    blur_job.run_blur_check(library, None)
    library.blur_detail_crops = True
    summary = blur_job.run_blur_check(library, None)

    assert summary["retrained"] and summary["inputs"] == "detail_crops"  # other input: new model
    assert len(list(library.blur_crop_features_dir.glob("*.npy"))) == 26
    meta = json.loads((library.models_dir / blur_job.META_FILE).read_text())
    assert meta["inputs"] == "detail_crops" and meta["learned"]["auc"] > 0.9
    assert "learned_thumbnail" in meta
    assert _photo("unjudged_soft.jpg").blur_probability > 0.5 > _photo("unjudged_sharp.jpg").blur_probability
    crops = blur_crops.load_features(library.blur_crop_features_dir, _photo("sharp0.jpg").sha256)
    assert crops.shape == (2, blur_crops.FEATURES) and np.isnan(crops[1]).all()  # no face in the scene

    assert not blur_job.run_blur_check(library, None)["retrained"]  # crops are cached, model kept
    library.blur_detail_crops = False
    assert blur_job.run_blur_check(library, None)["inputs"] == "thumbnail"


def test_face_crop_is_cut_around_the_largest_face(monkeypatch):
    monkeypatch.setattr(blur_crops, "face_boxes", lambda gray: [(1000, 500, 300, 300), (100, 100, 50, 50)])
    detail, face = blur_crops.crops_of(Image.fromarray(_scene(2000, 1500)))
    assert detail.shape == (blur_crops.CROP_SIZE, blur_crops.CROP_SIZE, 3)
    assert face.shape == (330, 330, 3)


def test_api_refuses_learned_labels_before_training(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("KEEPERS_APP_SUPPORT_DIR", str(tmp_path / "app_support"))
    from app.main import app

    with TestClient(app) as client:
        response = client.post("/api/blur/use", json={"blur_check": "learned"})
        assert response.status_code == 409
        assert client.get("/api/blur/status").json()["used_for_labels"] == "texture"
        assert client.post("/api/blur/check").status_code == 409  # no image model installed
        assert client.post("/api/blur/settings", json={"detail_crops": True}).json() == {"detail_crops": True}
        assert client.get("/api/blur/status").json()["detail_crops"] is True


def test_face_detection_can_run_in_several_threads_at_once():
    # The blur check measures photos in a thread pool; one shared OpenCV face detector
    # corrupted memory there and crashed the app.
    from concurrent.futures import ThreadPoolExecutor

    from app.scanner.face_detection import face_boxes

    images = [cv2.cvtColor(_scene(900, 700, seed=i), cv2.COLOR_RGB2GRAY) for i in range(24)]
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(face_boxes, images * 3))
    assert len(results) == 72


def test_training_center_verdicts_are_measured_apart_from_the_grids(library):
    # The two unjudged photos are answered in the training center: the hard cases.
    with session_scope() as session:
        for name, verdict in (("unjudged_soft.jpg", "BLURRY"), ("unjudged_sharp.jpg", "SHARP")):
            photo = session.execute(select(Photo).where(Photo.filename == name)).scalar_one()
            tag_decisions.set_blur_verdict(session, photo, verdict, source="training")
    blur_job.run_blur_check(library, None)
    meta = blur_job.read_meta(library)
    assert meta["typical"]["verdicts"] == 24 and meta["hard"]["verdicts"] == 2
    assert meta["learned"]["blurry_total"] + meta["learned"]["sharp_total"] == 26
    assert len(blur_job.training_center_verdicts()) == 2


def test_it_learns_bad_blur_only_with_enough_verdicts_and_when_that_is_better(library, monkeypatch):
    blur_job.run_blur_check(library, None)
    assert blur_job.read_meta(library)["target"] == "blurry"  # no "bad blur" verdicts yet
    with session_scope() as session:
        softs = session.execute(select(Photo).where(Photo.filename.like("soft%")).order_by(Photo.id)).scalars().all()
        for photo in softs[:10]:
            tag_decisions.set_blur_verdict(session, photo, "BAD")
        tag_decisions.set_blur_verdict(session, softs[10], "SOFT")  # one stays "BLURRY" (unsorted)
    library.auto_retrain_after = 20  # new verdicts retrain at the next check
    blur_job.run_blur_check(library, None)
    meta = blur_job.read_meta(library)
    # 10 bad-blur verdicts aren't enough to learn from: it keeps learning any blur.
    assert meta["target"] == "blurry" and meta["target_choice"] == {"bad_verdicts": 10, "needed": 30}
    assert meta["judged_blurry"] == 11  # 10 bad + 1 unsorted

    monkeypatch.setattr(blur_job, "MIN_BAD_TO_LEARN_BAD", 10)
    blur_job.run_blur_check(library, None, retrain=True)
    meta = blur_job.read_meta(library)
    assert meta["target"] == "bad"  # here bad blur is told apart at least as well
    assert meta["target_choice"]["auc_learning_bad"] >= meta["target_choice"]["auc_learning_any"]
    assert meta["judged_blurry"] == 10 and meta["judged_sharp"] == 13  # 12 sharp + 1 soft; unsorted left out
    assert meta["verdicts_total"] == 24
    assert [s["threshold"] for s in meta["filter"]][:2] == [0.5, 0.55] and meta["filter"][0]["recall"] is not None
    assert not blur_job.run_blur_check(library, None)["retrained"]  # nothing changed: no retraining


def test_learning_bad_blur_is_not_chosen_when_it_ranks_bad_blur_worse(monkeypatch):
    verdicts = np.array(["BAD"] * 30 + ["SOFT"] * 30 + ["SHARP"] * 30 + ["BLURRY"] * 10)
    truth_all = np.isin(verdicts, ("BAD",))

    def fake_cross_validate(x, positive, **kwargs):
        if len(positive) == len(verdicts):  # learning any blur: ranks bad blur first
            return np.where(truth_all, 0.9, 0.2).astype(np.float32)
        return np.random.default_rng(0).random(len(positive)).astype(np.float32)  # bad only: no better than chance

    monkeypatch.setattr(blur_job.bc, "cross_validate", fake_cross_validate)
    target, choice = blur_job.choose_target(np.zeros((len(verdicts), 3), np.float32), verdicts)
    assert target == "blurry" and choice["auc_learning_any"] > choice["auc_learning_bad"]


def test_a_folder_check_rates_that_folder_only(library, tmp_path: Path):
    blur_job.run_blur_check(library, None)
    other = tmp_path / "Fotos" / "event"
    other.mkdir()
    Image.fromarray(cv2.GaussianBlur(_scene(800, 600, seed=60), (0, 0), 3)).save(other / "new_soft.jpg", quality=92)
    for discovered in discover_images(str(tmp_path / "Fotos")):
        with session_scope() as session:
            process_file(session, library, discovered)
    with session_scope() as session:
        before = session.execute(select(Photo).where(Photo.filename == "sharp0.jpg")).scalar_one()
        before.blur_probability = None  # pretend it wasn't rated
    summary = blur_job.run_blur_check(library, None, folder=str(other))
    assert summary["checked"] == 1 and not summary["retrained"]
    assert _photo("new_soft.jpg").blur_probability > 0.5
    assert _photo("sharp0.jpg").blur_probability is None  # outside the folder: not rated now
