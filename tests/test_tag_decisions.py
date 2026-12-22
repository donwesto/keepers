"""Removing automatic tags by hand, and duplicate detection respecting reality.

- A dismissed tag is remembered (tag_decisions, with the signal behind it) and the
  next detection run doesn't put it back.
- Detection only counts library photos whose file still exists: a tag whose twin was
  deleted or left the library disappears when detection runs again.
- Only database fields change; no file is touched.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from sqlalchemy import select

from app.db.models import Photo, TagDecision
from app.db.session import session_scope
from app.scanner.discovery import discover_images
from app.scanner.pipeline import process_file
from tests.conftest import make_sharp_image


def _shapes_image(path: Path, size: tuple[int, int] = (400, 300)) -> None:
    """Large shapes, like a real photo: a resized, re-compressed copy keeps the same
    perceptual hash (pixel noise would not)."""
    img = Image.new("RGB", (400, 300), (40, 60, 90))
    draw = ImageDraw.Draw(img)
    draw.ellipse((40, 40, 200, 200), fill=(230, 200, 60))
    draw.rectangle((220, 120, 380, 280), fill=(200, 50, 50))
    draw.line((0, 290, 400, 150), fill=(250, 250, 250), width=12)
    img.resize(size).save(path, "JPEG", quality=85 if size == (400, 300) else 70)


def _scan(client: TestClient, folder: Path) -> None:
    config = client.app.state.config
    for discovered in discover_images(str(folder)):
        with session_scope() as session:
            process_file(session, config, discovered)


@pytest.fixture
def library(tmp_path: Path, monkeypatch):
    """A source folder with an exact-duplicate pair (a.jpg + a_copy.jpg), a visual
    near-duplicate pair (b.jpg + b_resaved.jpg) and an unrelated photo."""
    folder = tmp_path / "Fotos" / "2010"
    folder.mkdir(parents=True)
    make_sharp_image(folder / "a.jpg", size=200)
    shutil.copy(folder / "a.jpg", folder / "a_copy.jpg")
    _shapes_image(folder / "b.jpg")
    _shapes_image(folder / "b_resaved.jpg", size=(200, 150))  # resized, re-compressed copy
    Image.new("RGB", (200, 200), (30, 120, 200)).save(folder / "c.jpg", "JPEG")

    monkeypatch.setenv("KEEPERS_APP_SUPPORT_DIR", str(tmp_path / "app_support"))
    from app.main import app

    with TestClient(app) as client:
        client.app.state.config.source_directories = [str(folder.resolve())]
        _scan(client, folder)
        assert client.post("/api/duplicates/detect").status_code == 200
        yield client, folder.resolve()


def _photo(name: str) -> Photo:
    with session_scope() as session:
        return session.execute(select(Photo).where(Photo.filename == name)).scalar_one()


def _status(name: str) -> str:
    return _photo(name).duplicate_status


def _decisions() -> list[TagDecision]:
    with session_scope() as session:
        return session.execute(select(TagDecision).order_by(TagDecision.id)).scalars().all()


def _dismiss(client: TestClient, name: str, kind: str) -> dict:
    response = client.post(f"/api/photos/{_photo(name).id}/dismiss-tag", json={"kind": kind})
    assert response.status_code == 200
    return response.json()


def test_fixture_has_the_expected_duplicates(library):
    assert _status("a.jpg") == _status("a_copy.jpg") == "EXACT_DUPLICATE"
    assert _status("b.jpg") == _status("b_resaved.jpg") == "POSSIBLE_VISUAL_DUPLICATE"
    assert _status("c.jpg") == "UNIQUE"


def test_dismissing_a_possible_duplicate_sticks_after_detection(library):
    client, folder = library
    changed = _dismiss(client, "b_resaved.jpg", "duplicate")
    assert {p["filename"]: p["duplicate_status"] for p in changed["photos"]} == {
        "b_resaved.jpg": "UNIQUE", "b.jpg": "UNIQUE"  # a group of one isn't a group
    }

    client.post("/api/duplicates/detect")
    assert _status("b.jpg") == _status("b_resaved.jpg") == "UNIQUE"

    (decision,) = _decisions()
    assert (decision.kind, decision.decision) == ("duplicate", "dismissed")
    assert {decision.sha256, decision.other_sha256} == {_photo("b.jpg").sha256, _photo("b_resaved.jpg").sha256}
    assert json.loads(decision.signal)["status"] == "POSSIBLE_VISUAL_DUPLICATE"
    assert isinstance(json.loads(decision.signal)["hamming"], int)
    assert (folder / "b_resaved.jpg").exists()


def test_dismissing_an_exact_duplicate_covers_every_copy(library):
    client, _ = library
    _dismiss(client, "a.jpg", "duplicate")
    assert _status("a.jpg") == _status("a_copy.jpg") == "UNIQUE"

    client.post("/api/duplicates/detect")
    # Identical copies are not regrouped as exact NOR as visual duplicates.
    assert _status("a.jpg") == _status("a_copy.jpg") == "UNIQUE"
    assert _status("b.jpg") == "POSSIBLE_VISUAL_DUPLICATE"  # other groups unaffected


def test_photo_similar_to_an_exact_pair(library):
    """b_small resembles b, which exists twice: the group shows all three, and
    dismissing b_small leaves the exact pair's own tag alone."""
    client, folder = library
    shutil.copy(folder / "b.jpg", folder / "b_twin.jpg")  # b + b_twin: exact; b_resaved: similar
    _scan(client, folder)
    client.post("/api/duplicates/detect")
    assert _status("b.jpg") == _status("b_twin.jpg") == "EXACT_DUPLICATE"
    resaved = _photo("b_resaved.jpg")
    assert resaved.duplicate_status == "POSSIBLE_VISUAL_DUPLICATE"

    group = client.get("/api/photos", params={"duplicate_group": resaved.duplicate_group_id}).json()
    assert {p["filename"] for p in group["photos"]} == {"b.jpg", "b_twin.jpg", "b_resaved.jpg"}

    _dismiss(client, "b_resaved.jpg", "duplicate")
    assert _status("b_resaved.jpg") == "UNIQUE"
    assert _status("b.jpg") == _status("b_twin.jpg") == "EXACT_DUPLICATE"
    assert len(_decisions()) == 2  # b_resaved vs b, b_resaved vs b_twin (same hash: one pair, twice)

    client.post("/api/duplicates/detect")
    assert _status("b_resaved.jpg") == "UNIQUE"
    assert _status("b.jpg") == "EXACT_DUPLICATE"


def test_detection_drops_a_tag_whose_twin_was_deleted_outside_the_app(library):
    client, folder = library
    (folder / "a_copy.jpg").unlink()  # e.g. in Finder; no rescan
    client.post("/api/duplicates/detect")
    assert _status("a.jpg") == "UNIQUE"


def test_detection_drops_a_tag_whose_twin_left_the_library(library, tmp_path: Path):
    client, folder = library
    archive = tmp_path / "Fotos" / "2007"
    archive.mkdir()
    shutil.copy(folder / "c.jpg", archive / "c_old.jpg")
    _scan(client, archive)  # scanned once, but not a source folder
    client.post("/api/duplicates/detect")
    assert _status("c.jpg") == "UNIQUE"

    client.app.state.config.source_directories.append(str(archive.resolve()))
    client.post("/api/duplicates/detect")
    assert _status("c.jpg") == "EXACT_DUPLICATE"


def test_rotation_tag_can_be_dismissed_and_applying_it_is_recorded(library, monkeypatch):
    client, folder = library
    with session_scope() as session:
        for name in ("c.jpg", "b.jpg"):
            session.execute(select(Photo).where(Photo.filename == name)).scalar_one().suggested_rotation = 90

    changed = _dismiss(client, "c.jpg", "rotation")
    assert changed["photos"][0]["suggested_rotation"] is None

    b = _photo("b.jpg")
    response = client.post(f"/api/photos/{b.id}/rotate", json={"direction": "RIGHT", "from_suggestion": True})
    assert response.status_code == 200

    dismissed, accepted = _decisions()
    assert (dismissed.kind, dismissed.decision, json.loads(dismissed.signal)) == (
        "rotation", "dismissed", {"degrees": 90, "source": "faces"}
    )
    assert (accepted.decision, accepted.sha256) == ("accepted", b.sha256)  # hash from before the rotation


def test_bulk_dismiss(library):
    client, _ = library
    ids = [_photo(n).id for n in ("a.jpg", "a_copy.jpg", "b.jpg", "c.jpg")]
    response = client.post("/api/photos/bulk-dismiss-tag", json={"photo_ids": ids, "kind": "duplicate"})
    assert response.json() == {"changed": 4}  # a + a_copy (one exact decision), b + b_resaved
    assert all(_status(n) == "UNIQUE" for n in ("a.jpg", "a_copy.jpg", "b.jpg", "b_resaved.jpg"))
    assert len(_decisions()) == 2


def test_dismissing_a_photo_without_that_tag_changes_nothing(library):
    client, _ = library
    assert _dismiss(client, "c.jpg", "duplicate") == {"photos": []}
    assert _dismiss(client, "c.jpg", "rotation") == {"photos": []}
    assert _decisions() == []
    assert client.post(f"/api/photos/{_photo('c.jpg').id}/dismiss-tag", json={"kind": "colour"}).status_code == 422


def test_scan_records_faces_and_no_longer_suggests_rotations(library):
    client, _ = library
    photo = _photo("c.jpg")
    assert photo.face_count == 0  # a flat blue square
    assert photo.suggested_rotation is None
    listed = client.get("/api/photos", params={"faces": "no", "page_size": 50}).json()
    assert "c.jpg" in {p["filename"] for p in listed["photos"]}
    assert client.get("/api/photos", params={"faces": "yes"}).json()["total"] == 0
    assert client.get("/api/photos", params={"faces": "maybe"}).status_code == 400
