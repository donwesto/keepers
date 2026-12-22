"""Black-and-white vs colour versions of the same photo (BW_COLOUR_DUPLICATE).

- A plain greyscale conversion and a channel-mixed B&W version (red filter + tone
  curve) are both found, whichever of the two you look at.
- Two colour photos (or two B&W ones) are never this category, and unrelated
  photos aren't matched.
- The tag can be removed and stays removed; deleting the twin removes it.
- Photos scanned before this existed get their colour signals from the thumbnail.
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
from app.scanner.duplicate_detection import detect_duplicates, refresh_group_after_removal
from app.scanner.hashing import colour_signals
from app.scanner.pipeline import process_file


def _scene(layout: int = 0) -> Image.Image:
    """Large coloured shapes, like a real photo. Each layout is a different picture."""
    img = Image.new("RGB", (400, 300), (40, 70, 160))  # blue sky
    draw = ImageDraw.Draw(img)
    if layout == 0:
        draw.ellipse((40, 40, 200, 200), fill=(230, 200, 60))
        draw.rectangle((220, 120, 380, 280), fill=(200, 40, 40))
        draw.polygon([(0, 300), (150, 180), (300, 300)], fill=(40, 150, 60))
    elif layout == 1:
        draw.rectangle((0, 0, 140, 300), fill=(220, 220, 210))
        draw.ellipse((200, 30, 380, 210), fill=(150, 30, 120))
        draw.line((0, 280, 400, 20), fill=(250, 140, 20), width=20)
    else:
        draw.rectangle((0, 180, 400, 300), fill=(120, 80, 40))
        draw.ellipse((150, 20, 260, 130), fill=(250, 250, 250))
        draw.rectangle((30, 60, 110, 300), fill=(20, 20, 20))
    return img


def _red_filter(img: Image.Image) -> Image.Image:
    """A B&W conversion that isn't plain luminance: red channel, contrast boosted."""
    return img.split()[0].point(lambda v: max(0, min(255, int((v - 40) * 1.4))))


def _scan(client: TestClient, folder: Path) -> None:
    config = client.app.state.config
    for discovered in discover_images(str(folder)):
        with session_scope() as session:
            process_file(session, config, discovered)


@pytest.fixture
def library(tmp_path: Path, monkeypatch):
    folder = tmp_path / "Fotos"
    folder.mkdir()
    colour = _scene(0)
    colour.save(folder / "beach.jpg", "JPEG", quality=90)
    colour.convert("L").save(folder / "beach_sw.jpg", "JPEG", quality=90)
    _red_filter(colour).save(folder / "beach_redfilter.jpg", "JPEG", quality=85)
    # A B&W export stored as RGB (R=G=B) is still black and white.
    _scene(1).convert("L").convert("RGB").save(folder / "tower_sw.jpg", "JPEG", quality=90)
    _scene(1).save(folder / "tower.jpg", "JPEG", quality=90)
    _scene(2).save(folder / "unrelated.jpg", "JPEG", quality=90)
    _scene(2).convert("L").rotate(90, expand=True).save(folder / "unrelated_bw.jpg", "JPEG", quality=90)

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


def test_greyscale_check():
    assert colour_signals(_scene(0))[0] is False
    assert colour_signals(_scene(0).convert("L"))[0] is True
    assert colour_signals(_scene(0).convert("L").convert("RGB"))[0] is True
    # Snow with a small red jacket is a colour photo, however little colour it has.
    snow = Image.new("RGB", (400, 300), (235, 236, 238))
    ImageDraw.Draw(snow).ellipse((200, 120, 214, 140), fill=(200, 30, 30))  # ~0.2% of the picture
    assert colour_signals(snow)[0] is False
    grey, hashes = colour_signals(_scene(0))
    assert len(hashes.split(",")) == 4  # luminance + R, G, B for a colour photo
    assert len(colour_signals(_scene(0).convert("L"))[1].split(",")) == 1


def test_bw_and_colour_versions_are_found_both_ways(library):
    client, _ = library
    beach, sw, red = _photo("beach.jpg"), _photo("beach_sw.jpg"), _photo("beach_redfilter.jpg")
    assert (beach.is_greyscale, sw.is_greyscale, red.is_greyscale) == (False, True, True)
    for p in (beach, sw, red):
        assert p.duplicate_status == "BW_COLOUR_DUPLICATE"
        assert p.bw_group_id == beach.bw_group_id
        assert p.bw_group_size == 3

    tower, tower_sw = _photo("tower.jpg"), _photo("tower_sw.jpg")
    assert tower.duplicate_status == tower_sw.duplicate_status == "BW_COLOUR_DUPLICATE"
    assert tower.bw_group_id == tower_sw.bw_group_id != beach.bw_group_id

    # A B&W version of a different picture (also turned) isn't matched.
    unrelated, unrelated_bw = _photo("unrelated.jpg"), _photo("unrelated_bw.jpg")
    assert unrelated.bw_group_id is None and unrelated_bw.bw_group_id is None
    assert unrelated.duplicate_status == "UNIQUE"

    listed = client.get("/api/photos", params={"duplicate_status": "BW_COLOUR_DUPLICATE"}).json()
    assert {p["filename"] for p in listed["photos"]} == {
        "beach.jpg", "beach_sw.jpg", "beach_redfilter.jpg", "tower.jpg", "tower_sw.jpg"
    }
    group = client.get("/api/photos", params={"duplicate_group": beach.bw_group_id}).json()
    assert group["total"] == 3
    assert client.get("/api/photos/stats").json()["bw_colour_duplicates"] == 5


def test_exact_copy_keeps_its_badge_and_its_bw_group(library, tmp_path):
    client, folder = library
    shutil.copy(folder / "tower.jpg", folder / "tower_copy.jpg")
    _scan(client, folder)
    assert client.post("/api/duplicates/detect").status_code == 200
    tower, copy, tower_sw = _photo("tower.jpg"), _photo("tower_copy.jpg"), _photo("tower_sw.jpg")
    assert tower.duplicate_status == copy.duplicate_status == "EXACT_DUPLICATE"
    assert tower.bw_group_id == copy.bw_group_id == tower_sw.bw_group_id
    assert tower_sw.duplicate_status == "BW_COLOUR_DUPLICATE"
    assert tower_sw.bw_group_size == 3


def test_dismissed_bw_tag_is_remembered(library):
    client, _ = library
    tower_sw = _photo("tower_sw.jpg")
    response = client.post(f"/api/photos/{tower_sw.id}/dismiss-tag", json={"kind": "bw_duplicate"})
    assert response.status_code == 200
    assert {p["filename"] for p in response.json()["photos"]} == {"tower.jpg", "tower_sw.jpg"}
    # A group of only colour photos isn't a B&W/colour group: both lose the tag.
    assert _photo("tower.jpg").duplicate_status == _photo("tower_sw.jpg").duplicate_status == "UNIQUE"
    assert _photo("tower.jpg").bw_group_id is None

    with session_scope() as session:
        decision = session.execute(select(TagDecision)).scalar_one()
    assert decision.kind == "duplicate"
    signal = json.loads(decision.signal)
    assert signal["status"] == "BW_COLOUR_DUPLICATE" and signal["hamming"] is not None

    assert client.post("/api/duplicates/detect").status_code == 200
    assert _photo("tower_sw.jpg").duplicate_status == "UNIQUE"
    assert _photo("beach.jpg").duplicate_status == "BW_COLOUR_DUPLICATE"  # other groups unaffected


def test_dismissing_one_bw_version_keeps_the_rest_of_the_group(library):
    client, _ = library
    red = _photo("beach_redfilter.jpg")
    assert client.post(f"/api/photos/{red.id}/dismiss-tag", json={"kind": "duplicate"}).status_code == 200
    assert _photo("beach_redfilter.jpg").duplicate_status == "UNIQUE"
    assert _photo("beach.jpg").bw_group_size == _photo("beach_sw.jpg").bw_group_size == 2
    assert client.post("/api/duplicates/detect").status_code == 200
    assert _photo("beach_redfilter.jpg").bw_group_id is None
    assert _photo("beach_sw.jpg").duplicate_status == "BW_COLOUR_DUPLICATE"


def test_removed_twin_dissolves_the_group(library):
    _client, _ = library
    with session_scope() as session:
        tower_sw = session.execute(select(Photo).where(Photo.filename == "tower_sw.jpg")).scalar_one()
        tower_sw.is_deleted = True
        session.flush()
        refresh_group_after_removal(session, tower_sw.bw_group_id)
    tower = _photo("tower.jpg")
    assert tower.duplicate_status == "UNIQUE" and tower.bw_group_id is None


def test_photos_scanned_before_get_signals_from_their_thumbnail(library):
    _client, folder = library
    with session_scope() as session:
        for photo in session.execute(select(Photo)).scalars():
            photo.is_greyscale = None
            photo.mono_hashes = None
            photo.bw_group_id = None
            photo.duplicate_status = "UNIQUE"
    with session_scope() as session:
        summary = detect_duplicates(session, 6, scope_roots=[str(folder)])
    assert summary.bw_duplicate_groups == 2
    assert _photo("beach_sw.jpg").is_greyscale is True
    assert _photo("beach_sw.jpg").duplicate_status == "BW_COLOUR_DUPLICATE"
