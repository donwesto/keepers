"""Weighing the rotation model against faces and the camera (app/scanner/rotation_evidence.py)."""

from __future__ import annotations

import numpy as np

from app.db.models import Photo
from app.db.session import session_scope
from app.scanner import rotation_evidence as re_
from app.scanner import rotation_job
from tests.test_rotation_classifier import _photo, library  # noqa: F401 (fixture)


def test_faces_count_only_when_detected_well_and_say_which_way():
    faces = re_.faces_by_sha([
        ("a", 0, 0.95, None), ("b", 90, 0.9, None), ("b", 90, 0.85, None), ("c", 90, 0.5, None),
        ("d", 270, 0.9, "not_face"), ("e", None, None, None),
    ])
    assert faces["a"].upright and faces["a"].looked
    assert not faces["b"].upright and faces["b"].turned == {90: 2}
    assert not faces["c"].turned and not faces["d"].turned  # unsure, or "not a face"
    assert faces["e"].looked and not faces["e"].turned  # looked, found nothing
    probs = np.array([0.1, 0.1, 0.1, 0.7])  # the model: turned 3 quarters
    assert re_.direction(probs, faces["b"]) == 90  # the faces decide the way
    assert re_.direction(probs, faces["a"]) == 90  # the model: state 3 -> turn 90 clockwise


def test_a_camera_is_judged_by_its_own_answers_smoothed_towards_the_rest():
    answers = [("Old compact", True)] * 5 + [("Old compact", False)] * 5 + [("Good camera", False)] * 100 + [("", False)] * 10
    cameras = re_.Cameras.from_answers(answers)
    assert cameras.rate("Old compact") > cameras.base_rate > cameras.rate("Good camera")
    assert cameras.rate("Never answered") == cameras.base_rate
    # Leaving out the photo being predicted: its own answer doesn't vouch for itself.
    assert cameras.rate("Old compact", leave_out=True) < cameras.rate("Old compact")


def test_the_threshold_is_where_unseen_answers_reach_the_target_precision():
    probability = np.array([0.95, 0.9, 0.9, 0.85, 0.82, 0.6, 0.55, 0.5, 0.4, 0.3])
    truth = np.array([1, 1, 1, 1, 1, 0, 1, 0, 0, 0], bool)
    steps = re_.precision_steps(probability, truth)
    assert re_.choose_threshold(steps) == 0.55  # 6 tagged, 5 right: 83%
    assert re_.choose_threshold(re_.precision_steps(probability, ~truth)) is None  # never good enough


def test_with_nothing_good_enough_learned_nothing_is_tagged(library):  # noqa: F811
    rotation_job.run_rotation_check(library, None)
    assert _photo("sideways.jpg").suggested_rotation == 270  # nothing learned yet: the model's own threshold
    re_.save(library.models_dir, _combiner(), {"key": {}, "threshold": None, "weights": {"model": 1.0}},
             re_.Cameras({}, 0.05))
    with session_scope() as session:
        shas = [p.sha256 for p in session.query(Photo).all()]
    rotation_job.update_suggestions(library, shas)
    assert _photo("sideways.jpg").suggested_rotation is None  # can't be right often enough: ask, don't tag


def _combiner():
    from app.scanner import blur_classifier as bc
    x = np.random.default_rng(0).normal(size=(40, len(re_.NAMES))).astype(np.float32)
    return bc.BlurHead.train(x, x[:, 0] > 0, n_measured=0)
