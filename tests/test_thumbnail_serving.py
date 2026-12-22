"""Thumbnails in the library grid always load from the current data folder (bug B4).

The row's stored thumbnail_path is absolute. When the database has been used from
another data folder (a copy, a moved or a temporary one), that path can point at a
folder that no longer exists although the thumbnail sits in the current thumbnails
folder under its content hash; the grid then showed a broken-image icon.
"""

from __future__ import annotations

import io
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select

from app.db.models import Photo
from app.db.session import session_scope
from app.scanner.discovery import discover_images
from app.scanner.pipeline import process_file
from tests.conftest import make_normal_image

APP_JS = Path(__file__).resolve().parents[1] / "app" / "static" / "js" / "app.js"


def _scan(root: Path, app_config) -> dict[str, int]:
    for discovered in discover_images(str(root)):
        with session_scope() as session:
            process_file(session, app_config, discovered)
    with session_scope() as session:
        return {p.filename: p.id for p in session.execute(select(Photo)).scalars()}


def _client(app_config, monkeypatch) -> TestClient:
    monkeypatch.setenv("KEEPERS_APP_SUPPORT_DIR", app_config.app_support_dir)
    from app.main import create_app

    return TestClient(create_app())


def test_thumbnail_found_when_stored_path_points_at_another_data_folder(tmp_path: Path, app_config, monkeypatch, snapshot_dir):
    root = tmp_path / "Fotos"
    root.mkdir()
    make_normal_image(root / "sample_0001.JPG")
    ids = _scan(root, app_config)
    photo_id = ids["sample_0001.JPG"]
    with session_scope() as session:
        photo = session.get(Photo, photo_id)
        expected = Path(photo.thumbnail_path).read_bytes()
        # As left behind by a database that was used from a temporary data folder.
        photo.thumbnail_path = str(tmp_path / "gone-data-folder" / "thumbnails" / f"{photo.sha256}.jpg")
    before = snapshot_dir(Path(app_config.app_support_dir) / "thumbnails")

    with _client(app_config, monkeypatch) as client:
        response = client.get(f"/api/photos/{photo_id}/thumbnail")
        assert response.status_code == 200
        assert response.headers["content-type"] == "image/jpeg"
        assert response.content == expected
        Image.open(io.BytesIO(response.content)).verify()

    assert snapshot_dir(Path(app_config.app_support_dir) / "thumbnails") == before  # nothing written or removed


def test_missing_or_empty_thumbnail_is_a_clean_404(tmp_path: Path, app_config, monkeypatch):
    root = tmp_path / "Fotos"
    root.mkdir()
    make_normal_image(root / "a.jpg")
    make_normal_image(root / "b.jpg", size=300)
    ids = _scan(root, app_config)
    with session_scope() as session:
        gone = session.get(Photo, ids["a.jpg"])
        Path(gone.thumbnail_path).unlink()  # cache file deleted
        empty = session.get(Photo, ids["b.jpg"])
        Path(empty.thumbnail_path).write_bytes(b"")  # a zero-byte cache file

    with _client(app_config, monkeypatch) as client:
        assert client.get(f"/api/photos/{ids['a.jpg']}/thumbnail").status_code == 404
        assert client.get(f"/api/photos/{ids['b.jpg']}/thumbnail").status_code == 404


def test_unusual_names_and_images_get_thumbnails(tmp_path: Path, app_config, monkeypatch):
    root = tmp_path / "Fotos"
    root.mkdir()
    names = ["with space.jpg", "Grüße.jpg", "hash#1.jpg", "per%20cent.jpg", "what?.jpg", "UPPER.JPG"]
    for i, name in enumerate(names):
        make_normal_image(root / name, size=200 + i)
    Image.new("CMYK", (300, 200), (10, 80, 30, 0)).save(root / "cmyk.jpg")
    rotated = Image.new("RGB", (300, 200), (200, 50, 50))
    exif = rotated.getexif()
    exif[0x0112] = 6  # stored sideways, shown upright
    rotated.save(root / "exif6.jpg", exif=exif)
    ids = _scan(root, app_config)

    with _client(app_config, monkeypatch) as client:
        for name in [*names, "cmyk.jpg", "exif6.jpg"]:
            response = client.get(f"/api/photos/{ids[name]}/thumbnail")
            assert response.status_code == 200, name
            Image.open(io.BytesIO(response.content)).verify()
        upright = client.get(f"/api/photos/{ids['exif6.jpg']}/thumbnail").content
        assert Image.open(io.BytesIO(upright)).size == (200, 300)


def test_grid_replaces_a_failed_thumbnail_with_a_placeholder_and_retry():
    js = APP_JS.read_text()
    assert 'addEventListener("error", onGridImageError, true)' in js  # image errors don't bubble
    assert "data-thumb-retry" in js and "function retryThumbnail" in js
    assert "<img src=\"${photo.thumbnail_url}\" loading=\"lazy\"" in js and "data-thumb>" in js


def test_tools_menu_has_detect_faces_wired_to_the_face_search():
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent / "app"
    html = (root / "templates" / "index.html").read_text()
    js = (root / "static" / "js" / "app.js").read_text()
    assert 'id="detect-faces-btn"' in html
    assert 'qs("detect-faces-btn").addEventListener("click"' in js
    assert "setUpFaceSearch()" in js and "findFacesEverywhere()" in js
