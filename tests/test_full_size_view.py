"""Full-resolution view and focus point (training center's zoom viewer). Read-only."""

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
from tests.conftest import make_normal_image, make_sharp_image


def test_full_size_and_focus_point(tmp_path: Path, app_config, monkeypatch, snapshot_dir):
    root = tmp_path / "Fotos"
    root.mkdir()
    make_sharp_image(root / "big.jpg", size=1200)
    make_normal_image(root / "scan.png", size=900)
    Image.open(root / "big.jpg").save(root / "film.tif")  # browsers can't show TIFF
    before = snapshot_dir(root)
    for discovered in discover_images(str(root)):
        with session_scope() as session:
            process_file(session, app_config, discovered)
    with session_scope() as session:
        ids = {p.filename: p.id for p in session.execute(select(Photo)).scalars()}

    monkeypatch.setenv("KEEPERS_APP_SUPPORT_DIR", app_config.app_support_dir)
    from app.main import create_app

    with TestClient(create_app()) as client:
        original = client.get(f"/api/photos/{ids['big.jpg']}/full")
        assert original.status_code == 200 and original.content == (root / "big.jpg").read_bytes()  # sent as it is
        converted = client.get(f"/api/photos/{ids['film.tif']}/full")
        assert converted.headers["content-type"] == "image/jpeg"
        assert Image.open(io.BytesIO(converted.content)).size == (1200, 1200)  # full size, not the preview
        point = client.get(f"/api/photos/{ids['scan.png']}/focus-point").json()
        assert 0 <= point["detail"]["x"] <= 1 and 0 <= point["detail"]["y"] <= 1
        assert client.get("/api/photos/999999/full").status_code == 404
    assert snapshot_dir(root) == before  # nothing written next to the photos
