"""The edge blur check and the event clean-up's "Sort out blur" step."""

from __future__ import annotations

import datetime

import cv2
import numpy as np
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select

from app import event_cleanup
from app.api.routes_photos import bad_blur_clause
from app.db.models import Photo, QualityAnalysis
from app.db.session import session_scope
from app.main import create_app
from app.scanner import edge_blur_job, face_job
from app.scanner.quality_technical import (EDGE_BLUR_VERSION, compute_edge_blur, compute_technical_metrics,
                                           edge_blur_of_gray)
from tests.test_faces import library  # noqa: F401 (fixture)


def _scene(size: int = 1024) -> np.ndarray:
    """Hard-edged rectangles in all sizes: edges in every direction, like a real photo's."""
    rng = np.random.default_rng(7)
    gray = np.full((size * 3 // 4, size), 128, np.uint8)
    for _ in range(300):
        x, y = int(rng.integers(0, size)), int(rng.integers(0, size * 3 // 4))
        w, h = int(rng.integers(8, 120)), int(rng.integers(8, 120))
        angle = float(rng.uniform(0, 180))
        box = cv2.boxPoints(((x, y), (w, h), angle)).astype(np.int32)
        cv2.fillPoly(gray, [box], int(rng.integers(0, 255)))
    return gray


def _motion(gray: np.ndarray, length: int) -> np.ndarray:
    return cv2.filter2D(gray, -1, np.ones((1, length), np.float32) / length)


def test_a_blurred_photo_has_wider_edges_than_a_sharp_one():
    sharp, _ = edge_blur_of_gray(_scene())
    soft, _ = edge_blur_of_gray(cv2.GaussianBlur(_scene(), (0, 0), 2))
    hard, _ = edge_blur_of_gray(cv2.GaussianBlur(_scene(), (0, 0), 5))
    assert sharp < soft < hard


def test_shake_widens_the_edges_across_the_movement_more_than_the_crispest_ones():
    blur, shake = edge_blur_of_gray(_motion(_scene(), 25))
    _, sharp_shake = edge_blur_of_gray(_scene())
    assert shake > 2 * sharp_shake
    assert shake > 1.5 * blur


def test_a_sharp_subject_against_a_blurred_background_is_sharp():
    scene = _scene()
    with_bokeh = cv2.GaussianBlur(scene, (0, 0), 8)
    with_bokeh[200:560, 300:720] = scene[200:560, 300:720]
    all_soft, _ = edge_blur_of_gray(cv2.GaussianBlur(scene, (0, 0), 8))
    subject, _ = edge_blur_of_gray(with_bokeh)
    assert subject < all_soft / 2


def test_a_hopelessly_defocused_photo_is_very_blurred_not_unknown():
    bright = np.clip(_scene().astype(np.int16) + 70, 0, 255).astype(np.uint8)  # high median: high Canny thresholds
    blur, shake = edge_blur_of_gray(cv2.GaussianBlur(bright, (0, 0), 10))
    assert blur is not None and shake is not None
    assert blur > edge_blur_of_gray(bright)[0] + 2


def test_a_plain_sky_with_a_soft_gradient_cannot_be_told():
    sky = np.tile(np.linspace(90, 200, 800, dtype=np.float32), (600, 1)).astype(np.uint8)
    assert edge_blur_of_gray(sky) == (None, None)


def test_contrast_does_not_change_the_width():
    scene = _scene()
    fainter = (scene * 0.5 + 64).astype(np.uint8)
    assert abs(edge_blur_of_gray(fainter)[0] - edge_blur_of_gray(scene)[0]) < 0.3


def test_a_flat_or_black_photo_cannot_be_told():
    assert edge_blur_of_gray(np.full((600, 800), 120, np.uint8)) == (None, None)
    assert edge_blur_of_gray(np.zeros((600, 800), np.uint8)) == (None, None)


def test_a_photo_scores_alike_at_every_size_above_the_measured_one():
    big = cv2.resize(_scene(), None, fx=3, fy=3, interpolation=cv2.INTER_NEAREST)
    medium = cv2.resize(big, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)
    a, b = compute_edge_blur(Image.fromarray(big)), compute_edge_blur(Image.fromarray(medium))
    assert abs(a[0] - b[0]) < 0.3 and abs(a[1] - b[1]) < 0.3


def test_technical_metrics_carry_it():
    metrics = compute_technical_metrics(Image.fromarray(_scene()).convert("RGB"))
    assert metrics.edge_blur_px is not None and metrics.edge_shake_px is not None


# --- the job ------------------------------------------------------------------------------

def _folder() -> str:
    with session_scope() as session:
        return session.execute(select(Photo.directory)).scalars().first()


def _forget_edges() -> None:
    with session_scope() as session:
        for qa in session.execute(select(QualityAnalysis)).scalars():
            qa.edge_blur_px, qa.edge_shake_px, qa.edge_blur_version = 9.9, 9.9, None


def test_a_scan_measures_it_so_a_new_folder_needs_no_job(library):  # noqa: F811
    with session_scope() as session:
        versions = set(session.execute(select(QualityAnalysis.edge_blur_version)).scalars())
    assert versions == {EDGE_BLUR_VERSION}


def test_the_job_measures_photos_from_before_the_measure_and_only_those(library, monkeypatch):  # noqa: F811
    _forget_edges()
    folder = _folder()
    summary = edge_blur_job.measure_folder(library, None, folder)
    assert summary["measured"] == 7 and summary["unreadable"] == 0
    with session_scope() as session:
        rows = session.execute(select(QualityAnalysis)).scalars().all()
        assert all(q.edge_blur_version == EDGE_BLUR_VERSION for q in rows)
        assert all(q.edge_blur_px is None for q in rows)  # the fixture's photos are one flat colour

    def not_again(*args):
        raise AssertionError("measured again")
    monkeypatch.setattr(edge_blur_job, "compute_edge_blur", not_again)
    assert edge_blur_job.measure_folder(library, None, folder)["measured"] == 0


def test_the_job_stays_in_the_folder_and_retries_what_it_cannot_read(library, monkeypatch):  # noqa: F811
    _forget_edges()
    assert edge_blur_job.measure_folder(library, None, _folder() + "/other")["measured"] == 0
    monkeypatch.setattr(edge_blur_job, "open_image_reduced", lambda *a: (_ for _ in ()).throw(OSError("gone")))
    summary = edge_blur_job.measure_folder(library, None, _folder())
    assert summary["measured"] == 0 and summary["unreadable"] == 7
    with session_scope() as session:
        assert session.execute(select(QualityAnalysis.edge_blur_version)).scalars().first() is None


# --- the step ------------------------------------------------------------------------------

def _photo_ids() -> dict[str, int]:
    with session_scope() as session:
        return {p.filename.split(".")[0]: p.id for p in session.execute(select(Photo)).scalars()}


def test_review_lists_only_values_of_the_current_version(library):  # noqa: F811
    _forget_edges()
    with session_scope() as session:
        review = event_cleanup.blur_review(session, None, _folder())
    assert (review["total"], review["measured"]) == (7, 0)
    assert all(p["blur_px"] is None and p["shake_px"] is None for p in review["photos"])  # not the old 9.9


def test_marking_leaves_a_keep_alone_and_says_what_to_take_back(library):  # noqa: F811
    ids = _photo_ids()
    with session_scope() as session:
        session.get(Photo, ids["alice1"]).review_mark = "KEEP"
    with session_scope() as session:
        marked = event_cleanup.mark_for_deletion(session, [ids["alice1"], ids["alice2"], ids["ben1"]])
    assert sorted(marked) == sorted([ids["alice2"], ids["ben1"]])
    with session_scope() as session:
        assert session.get(Photo, ids["alice1"]).review_mark == "KEEP"
        assert session.get(Photo, ids["alice2"]).review_mark == "DELETE"
        event_cleanup.clear_marks(session, marked)
    with session_scope() as session:
        assert session.get(Photo, ids["alice2"]).review_mark is None


def test_marking_only_marks_and_leaves_the_file_where_it_is(library):  # noqa: F811
    ids = _photo_ids()
    with session_scope() as session:
        path = session.get(Photo, ids["nobody"]).path
    with open(path, "rb") as f:
        before = f.read()
    with session_scope() as session:
        event_cleanup.mark_for_deletion(session, [ids["nobody"]])
    with open(path, "rb") as f:
        assert f.read() == before


def test_marked_photos_skip_the_face_search_and_people_until_unmarked(library):  # noqa: F811
    ids = _photo_ids()
    folder = _folder()
    with session_scope() as session:
        event_cleanup.mark_for_deletion(session, [ids["alice1"]])
    face_job.run_face_search(library, None, folder=folder)
    with session_scope() as session:
        status = event_cleanup.status(library, session, None, folder, bad_blur_clause(0.8))
        assert (status["faces"]["total"], status["faces"]["checked"]) == (6, 6)  # done, with one left out
        queue = event_cleanup.faces_to_answer(session, None, folder)
        every = queue["unknown"] + [i for g in queue["groups"] for i in g["suggested"] + g["maybe"]]
        assert ids["alice1"] not in {i["photo_id"] for i in every}
        event_cleanup.clear_marks(session, [ids["alice1"]])
    with session_scope() as session:
        status = event_cleanup.status(library, session, None, folder, bad_blur_clause(0.8))
        assert (status["faces"]["total"], status["faces"]["checked"]) == (7, 6)  # to look at after all


def test_faces_found_before_marking_stop_being_asked_about(library):  # noqa: F811
    face_job.run_face_search(library, None, everything=True)
    ids = _photo_ids()
    folder = _folder()
    with session_scope() as session:
        event_cleanup.mark_for_deletion(session, [ids["alice1"]])
    with session_scope() as session:
        assert event_cleanup.status(library, session, None, folder, bad_blur_clause(0.8))["faces"]["to_answer"] == 6


def _dated(names: list[str], minutes: list[int]) -> None:
    ids = _photo_ids()
    with session_scope() as session:
        for name, minute in zip(names, minutes):
            session.get(Photo, ids[name]).capture_date = datetime.datetime(2012, 5, 1, 10, 0) + datetime.timedelta(minutes=minute)


def test_moments_hide_marked_photos_without_being_cut_differently(library):  # noqa: F811
    names = ["alice1", "alice2", "alice3", "ben1", "ben2", "both", "nobody"]
    _dated(names, [0, 3, 6, 100, 200, 203, 300])  # the middle one of 0-3-6 holds nothing together at gap 300
    ids = _photo_ids()
    folder = _folder()
    with session_scope() as session:
        event_cleanup.mark_for_deletion(session, [ids["ben1"], ids["alice2"]])
    with session_scope() as session:
        shown = event_cleanup.moments(session, None, folder, bad_blur_clause(0.8), hide_marked=False)
        hidden = event_cleanup.moments(session, None, folder, bad_blur_clause(0.8), gap=240, hide_marked=True)
        same_cut = event_cleanup.moments(session, None, folder, bad_blur_clause(0.8), gap=240, hide_marked=False)
    assert shown["marked_hidden"] == 0 and sum(len(m["photos"]) for m in shown["moments"]) == 7
    assert hidden["marked_hidden"] == 2
    assert [[p["filename"] for p in m["photos"]] for m in hidden["moments"]] == [
        ["alice1.jpg", "alice3.jpg"], ["ben2.jpg", "both.jpg"], ["nobody.jpg"]]
    assert len(same_cut["moments"]) == 4  # alice1-2-3 stays one moment although alice2 bridged it
    assert [m["number"] for m in hidden["moments"]] == [1, 2, 3]  # ben1's moment is gone altogether


def test_the_routes(library, monkeypatch):  # noqa: F811
    monkeypatch.setenv("KEEPERS_APP_SUPPORT_DIR", library.app_support_dir)  # never the real app data
    _forget_edges()
    folder = _folder()
    library.source_directories = [folder]
    library.save()
    ids = _photo_ids()
    with TestClient(create_app()) as client:
        review = client.get("/api/event/blur", params={"folder": folder}).json()
        assert (review["total"], review["measured"]) == (7, 0)
        assert client.get("/api/event/status", params={"folder": folder}).json()["edge_blur"] == {"measured": 0, "total": 7}
        assert client.post("/api/event/blur/measure", json={"folder": folder}).status_code == 200
        edge_blur_job.edge_blur_controller._thread.join(30)
        status = client.get("/api/event/status", params={"folder": folder}).json()
        assert status["edge_blur"] == {"measured": 7, "total": 7}
        assert status["jobs"]["edge_blur"]["state"] == "DONE"
        marked = client.post("/api/event/blur/mark", json={"photo_ids": [ids["ben2"]]}).json()["photo_ids"]
        assert marked == [ids["ben2"]]
        moments = client.get("/api/event/moments", params={"folder": folder}).json()
        assert moments["marked_hidden"] == 1
        assert client.get("/api/event/moments", params={"folder": folder, "show_marked": True}).json()["marked_hidden"] == 0
