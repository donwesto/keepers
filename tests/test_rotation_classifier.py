"""Rotation checking: the classifier's decision rules, the background job end to end
(with a tiny stand-in for the 14 MB model), and the offline model handling."""

from __future__ import annotations

import io
import json
from pathlib import Path

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select

from app import rotation_model
from app.db.models import Photo, TagDecision
from app.db.session import session_scope
from app.scanner import rotation_classifier as rc
from app.scanner import rotation_job
from app.scanner.discovery import discover_images
from app.scanner.pipeline import process_file

# --- decision rules ------------------------------------------------------------------


def test_suggest_needs_more_confidence_for_upside_down():
    assert rc.suggest(np.array([0.05, 0.92, 0.01, 0.02]), 0.9, 0.99).degrees == 270  # state 1 -> turn 270
    assert rc.suggest(np.array([0.05, 0.01, 0.94, 0.0]), 0.9, 0.99).degrees is None  # 180 needs 0.99
    assert rc.suggest(np.array([0.0, 0.0, 0.995, 0.005]), 0.9, 0.99).degrees == 180
    assert rc.suggest(np.array([0.1, 0.0, 0.0, 0.85]), 0.9, 0.99).degrees is None  # not sure enough
    assert rc.suggest(np.array([0.97, 0.01, 0.01, 0.01]), 0.9, 0.99).degrees is None  # upright


def test_fix_degrees_and_state_are_inverse():
    for state in range(4):
        assert rc.state_for_fix(rc.fix_cw_degrees(state)) == state


class _HalfSureHead(rc.RotationHead):
    """Each view of an upright photo recognises its own turn (view j: 'state j') at p."""

    def __init__(self, p: float) -> None:
        self.p = p

    def proba(self, x):
        rest = (1 - self.p) / 3
        out = np.full((len(x), 4), rest)
        out[np.arange(len(x)), x[:, 0].astype(int)] = self.p
        return out


def test_combining_four_views_is_not_overconfident():
    # Four consistent views, each 70% sure, must not add up to ~99%.
    views = np.arange(4, dtype=float).reshape(1, 4, 1)  # view j carries its turn j
    probs = rc.predict(_HalfSureHead(0.7), views)
    assert probs.argmax() == 0
    assert probs.max() == pytest.approx(0.7, abs=1e-6)  # stays 70%, not ~99%


# --- the job, with a tiny stand-in model -------------------------------------------------


class _TinyFeaturizer:
    """8x8 grayscale of each orientation: enough to tell 'bright sky on top'."""

    def views(self, img_bgr):
        gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
        return np.stack([cv2.resize(rc.rotate_cw(gray, k), (8, 8), interpolation=cv2.INTER_AREA).astype(np.float32).ravel()
                         for k in range(4)])


def _landscape(path: Path, seed: int, turned_cw: int = 0) -> None:
    """Bright sky above dark ground, with some variety."""
    rng = np.random.default_rng(seed)
    h, w = (200, 300) if seed % 3 else (300, 200)
    horizon = int(h * rng.uniform(0.35, 0.6))
    img = np.empty((h, w, 3), np.uint8)
    img[:horizon] = rng.integers(170, 240)
    img[horizon:] = rng.integers(20, 90)
    img = np.clip(img.astype(int) + rng.integers(-25, 25, img.shape), 0, 255).astype(np.uint8)
    Image.fromarray(np.rot90(img, k=-turned_cw)).save(path, "JPEG", quality=90)


@pytest.fixture
def library(tmp_path: Path, app_config, monkeypatch):
    for f in range(8):  # folders, so training and validation get different ones
        folder = tmp_path / "Fotos" / f"event{f}"
        folder.mkdir(parents=True)
        for i in range(10):
            _landscape(folder / f"p{i}.jpg", seed=f * 100 + i)
    _landscape(tmp_path / "Fotos" / "event0" / "sideways.jpg", seed=999, turned_cw=1)
    for discovered in discover_images(str(tmp_path / "Fotos")):
        with session_scope() as session:
            process_file(session, app_config, discovered)

    monkeypatch.setattr(rotation_model, "is_ready", lambda config: True)
    monkeypatch.setattr(rc, "featurizer_for", lambda model_path: _TinyFeaturizer())
    return app_config


def _photo(name: str) -> Photo:
    with session_scope() as session:
        return session.execute(select(Photo).where(Photo.filename == name)).scalar_one()


def test_check_trains_on_the_library_and_flags_the_sideways_photo(library):
    summary = rotation_job.run_rotation_check(library, None)

    sideways = _photo("sideways.jpg")
    assert sideways.suggested_rotation == 270  # turned 90 clockwise -> 270 more puts it back
    assert sideways.rotation_confidence >= library.rotation_threshold
    assert summary["retrained"] and summary["model_version"] == 1
    assert summary["suggestions"] <= 3  # upright photos stay (almost entirely) untagged
    meta = json.loads((library.models_dir / rotation_job.META_FILE).read_text())
    assert meta["validation_accuracy"] > 0.9
    assert (library.models_dir / "rotation_head_v1.npz").exists()
    assert len(list(library.rotation_features_dir.glob("*.npy"))) == 81


def test_second_check_reuses_features_and_model(library, monkeypatch):
    rotation_job.run_rotation_check(library, None)

    def no_more_features(model_path):
        raise AssertionError("features should come from the cache")

    monkeypatch.setattr(rc, "featurizer_for", no_more_features)
    summary = rotation_job.run_rotation_check(library, None)
    assert not summary["retrained"] and summary["model_version"] == 1
    assert rotation_job.run_rotation_check(library, None, retrain=True)["model_version"] == 2


def test_removed_suggestion_is_not_suggested_again(library):
    rotation_job.run_rotation_check(library, None)
    from app import tag_decisions

    with session_scope() as session:
        photo = session.get(Photo, _photo("sideways.jpg").id)
        tag_decisions.dismiss(session, photo, "rotation")
    with session_scope() as session:
        decision = session.execute(select(TagDecision)).scalar_one()
        assert json.loads(decision.signal)["source"] == "classifier"

    rotation_job.run_rotation_check(library, None)
    assert _photo("sideways.jpg").suggested_rotation is None


# --- the model file: offline, fingerprint-checked -----------------------------------------


def test_model_is_only_installed_if_the_fingerprint_matches(app_config, monkeypatch, tmp_path: Path):
    assert rotation_model.status(app_config)["installed"] is False
    monkeypatch.setattr(rotation_model.urllib.request, "urlopen", lambda url, timeout: io.BytesIO(b"not the model"))
    with pytest.raises(ValueError):
        rotation_model.download(app_config)
    assert not rotation_model.is_ready(app_config)

    good = tmp_path / "model.onnx"
    good.write_bytes(b"pretend model bytes")
    import hashlib

    monkeypatch.setattr(rotation_model, "MODEL_SHA256", hashlib.sha256(good.read_bytes()).hexdigest())
    monkeypatch.setattr(rotation_model, "MODEL_SIZE", good.stat().st_size)
    rotation_model.install_from_file(app_config, good)
    assert rotation_model.is_ready(app_config)
    assert rotation_model.model_path(app_config).read_bytes() == b"pretend model bytes"


def test_check_is_refused_without_the_model(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("KEEPERS_APP_SUPPORT_DIR", str(tmp_path / "app_support"))
    from app.main import app

    with TestClient(app) as client:
        status = client.get("/api/rotation/status").json()
        assert status["model"]["installed"] is False and status["trained"] is None
        response = client.post("/api/rotation/check", json={})
        assert response.status_code == 409 and "model" in response.json()["detail"]


def test_a_folder_check_looks_at_that_folder_only_with_the_model_as_it_is(library, tmp_path: Path):
    rotation_job.run_rotation_check(library, None)  # trained once on the library
    with session_scope() as session:
        for photo in session.execute(select(Photo)).scalars():
            photo.suggested_rotation, photo.rotation_confidence = 90, 0.99  # stale everywhere
    summary = rotation_job.run_rotation_check(library, None, folder=str(tmp_path / "Fotos" / "event0"))
    assert summary["checked"] == 11 and not summary["retrained"]
    assert _photo("sideways.jpg").suggested_rotation == 270  # rechecked
    with session_scope() as session:
        elsewhere = session.execute(select(Photo).where(Photo.directory.like("%event1"))).scalars().all()
        assert elsewhere and all(p.suggested_rotation == 90 for p in elsewhere)  # left alone
