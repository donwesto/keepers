"""PeopleLapse (app/peoplelapse.py): choosing faces, lining them up, writing the video."""

from __future__ import annotations

import datetime
import json
from pathlib import Path

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import peoplelapse as pl
from app.db.models import Face, Person, Photo
from app.db.session import session_scope
from app.scanner.discovery import discover_images
from app.scanner.pipeline import process_file


def _points(w=800, h=600, yaw=0.0, pitch=0.57, roll=0.0, eye=100.0, cx=400.0, cy=250.0):
    """Five landmarks as fractions, for a head with this pose."""
    rad = np.radians(roll)
    def place(x, y):
        return cx + x * np.cos(rad) - y * np.sin(rad), cy + x * np.sin(rad) + y * np.cos(rad)
    mouth = eye * 0.9
    pts = [place(-eye / 2, 0), place(eye / 2, 0), place(yaw * eye / 2, pitch * mouth),
           place(-eye * 0.4, mouth), place(eye * 0.4, mouth)]
    return [round(v, 5) for x, y in pts for v in (x / w, y / h)]


def _measures(sharp=500.0, **pose) -> str:
    return json.dumps({"points": _points(**pose), "w": 800, "h": 600, "sharp": sharp})


def test_the_pose_is_read_from_the_landmarks():
    def pose(**kw):
        p = _points(**kw)
        return pl.pose_of([(p[i] * 800, p[i + 1] * 600) for i in range(0, 10, 2)])
    straight = pose()
    assert abs(straight.yaw) < 0.01 and abs(straight.pitch - 0.57) < 0.01 and abs(straight.roll) < 0.01
    assert straight.eye_distance == pytest.approx(100, abs=0.1)
    assert pose(yaw=0.5).yaw == pytest.approx(0.5, abs=0.01)
    tilted = pose(roll=20, yaw=0.3)  # tilting the head doesn't change the rest
    assert tilted.roll == pytest.approx(20, abs=0.1) and tilted.yaw == pytest.approx(0.3, abs=0.01)


@pytest.mark.parametrize("roll", [0, 18, -25])
def test_the_eyes_land_in_the_same_place_in_every_frame(roll):
    p = _points(roll=roll, cx=500, cy=200, eye=80)
    matrix, scale = pl.frame_transform((p[0] * 800, p[1] * 600), (p[2] * 800, p[3] * 600), (1920, 1080), "medium")
    eyes = cv2.transform(np.array([[[p[0] * 800, p[1] * 600], [p[2] * 800, p[3] * 600]]], np.float64), matrix)[0]
    target = pl.FRAMINGS["medium"] * 1080
    assert eyes[0] == pytest.approx([960 - target / 2, 1080 * pl.EYE_LINE], abs=0.01)
    assert eyes[1] == pytest.approx([960 + target / 2, 1080 * pl.EYE_LINE], abs=0.01)
    assert scale == pytest.approx(target / 80, abs=0.01)


def test_how_much_of_the_frame_the_photo_fills():
    p = _points(cx=400, cy=250, eye=100)
    size = (540, 540)
    matrix, _ = pl.frame_transform((p[0] * 800, p[1] * 600), (p[2] * 800, p[3] * 600), size, "medium")
    assert pl.covered_share(matrix, (800, 600), size) == pytest.approx(1.0, abs=0.01)
    corner = _points(cx=10, cy=10, eye=100)
    matrix, _ = pl.frame_transform((corner[0] * 800, corner[1] * 600), (corner[2] * 800, corner[3] * 600), size, "medium")
    assert pl.covered_share(matrix, (800, 600), size) < 0.5


def _item(i, day, quality=1.0):
    return {"id": i, "taken": (datetime.datetime(2012, 1, 1) + datetime.timedelta(days=day)).isoformat(), "quality": quality}


def test_photos_are_spread_evenly_over_the_time_and_the_best_of_a_stretch_wins():
    items = [_item(i, i, 1.0) for i in range(100)]  # one per day ...
    items += [_item(100, 1000), _item(101, 2000)]  # ... and two far later
    chosen = pl.spread_evenly(items, 4)
    assert 101 in {c["id"] for c in chosen} and 100 in {c["id"] for c in chosen}  # not all from the busy days
    assert [c["taken"] for c in chosen] == sorted(c["taken"] for c in chosen)
    best = pl.spread_evenly([_item(1, 0, 1.0), _item(2, 0, 3.0), _item(3, 100, 1.0)], 2)
    assert {c["id"] for c in best} == {2, 3}
    assert {c["id"] for c in pl.spread_evenly([_item(1, 0), _item(2, 50), _item(3, 100)], 2, keep={2})} >= {2}
    assert len(pl.spread_evenly([_item(1, 0)], 50)) == 1  # limited by what there is


@pytest.fixture
def library(tmp_path: Path, app_config):
    root = tmp_path / "Fotos"
    root.mkdir()
    rng = np.random.default_rng(1)
    for i in range(12):
        noise = rng.integers(0, 255, (600, 800, 3), dtype=np.uint8)
        Image.fromarray(noise).save(root / f"p{i:02d}.jpg", quality=80)
    for discovered in discover_images(str(root)):
        with session_scope() as session:
            process_file(session, app_config, discovered)
    with session_scope() as session:
        person = Person(name="Alice")
        session.add(person)
        session.flush()
        pid = person.id
        photos = session.query(Photo).order_by(Photo.filename).all()
        for i, photo in enumerate(photos):
            photo.capture_date = datetime.datetime(2012 + i % 4, 1 + i % 6, 1 + i)
            photo.width, photo.height = 800, 600
            kinds = {9: {"yaw": 0.8}, 10: {"sharp": 5.0}}  # looking away; blurred
            measures = None if i == 11 else _measures(**kinds.get(i, {}))
            session.add(Face(sha256=photo.sha256, number=0, x=0.4, y=0.3, w=0.2, h=0.3, score=0.95, size_px=120, turned=0,
                             person_id=pid, person_source="user", measures=measures))
    app_config.source_directories = [str(root)]
    return app_config, pid


def test_a_plan_keeps_clear_frontal_faces_in_time_order(library):
    config, pid = library
    with session_scope() as session:
        result = pl.plan(session, None, pl.Params(person_id=pid, seconds_per_photo=1, total_seconds=6))
        assert result["wanted"] == 6 and len(result["selected"]) == 6 and result["seconds"] == 6
        assert result["missing"] == 1  # not looked at yet
        assert result["left_out"]["not at this angle"] == 1 and result["left_out"]["not clear enough"] == 1
        assert len(result["candidates"]) == 9
        by_id = {c["id"]: c["taken"] for c in result["candidates"]}
        dates = [by_id[i] for i in result["selected"]]
        assert dates == sorted(dates)
        backwards = pl.plan(session, None, pl.Params(person_id=pid, seconds_per_photo=1, total_seconds=6, newest_first=True))
        assert backwards["selected"] == result["selected"][::-1] or [by_id[i] for i in backwards["selected"]] == sorted(dates, reverse=True)

        window = pl.plan(session, None, pl.Params(person_id=pid, start=2013, end=2014, seconds_per_photo=1, total_seconds=99))
        assert {c["taken"][:4] for c in window["candidates"]} == {"2013", "2014"}
        assert len(window["selected"]) == len(window["candidates"])  # limited by what there is

        leave_out = result["selected"][0]
        without = pl.plan(session, None, pl.Params(person_id=pid, seconds_per_photo=1, total_seconds=6, exclude=[leave_out]))
        assert leave_out not in without["selected"] and len(without["selected"]) == 6


def test_the_video_has_a_frame_per_time_shown(library, tmp_path, monkeypatch):
    config, pid = library
    monkeypatch.setattr(pl.tempfile, "gettempdir", lambda: str(tmp_path))
    params = pl.Params(person_id=pid, seconds_per_photo=0.2, total_seconds=0.6, format="square", start=2012, end=2015)
    job = pl._Job()
    result = pl.render_video(config, None, params, job)
    assert result["photos"] == 3 and job.processed == 3
    assert not config.peoplelapse_dir.exists()  # nothing goes into the app's data
    video = cv2.VideoCapture(str(pl.video_path(result["video"])))
    assert int(video.get(cv2.CAP_PROP_FRAME_COUNT)) == 18  # 3 photos x 0.2 s x 30 fps
    assert (int(video.get(cv2.CAP_PROP_FRAME_WIDTH)), int(video.get(cv2.CAP_PROP_FRAME_HEIGHT))) == (1080, 1080)
    video.release()
    # Only the latest video is kept (temporarily): the next one replaces it, closing the app clears it.
    again = pl.render_video(config, None, params, pl._Job())
    assert len(list(pl.temp_dir().glob("PeopleLapse_*.mp4"))) == 1 and pl.video_path(again["video"]) is not None
    pl.clear_temp()
    assert pl.video_path(again["video"]) is None


def test_the_page_and_its_endpoints(library, monkeypatch):
    config, pid = library
    config.save()
    monkeypatch.setenv("KEEPERS_APP_SUPPORT_DIR", config.app_support_dir)  # never the real app data
    from app.main import create_app
    with TestClient(create_app()) as client:
        assert client.get("/peoplelapse").status_code == 200
        assert client.get("/api/peoplelapse/people").json()["people"][0]["name"] == "Alice"
        result = client.post("/api/peoplelapse/plan", json={"person_id": pid, "total_seconds": 2, "seconds_per_photo": 1}).json()
        assert len(result["selected"]) == 2
        frame = client.get(f"/api/peoplelapse/frame/{result['selected'][0]}?format=square")
        assert frame.status_code == 200 and frame.headers["content-type"] == "image/jpeg"
        assert client.get("/api/peoplelapse/videos/..%2Fconfig.json").status_code == 404
        assert client.get("/api/peoplelapse/videos/PeopleLapse_none.mp4").status_code == 404
