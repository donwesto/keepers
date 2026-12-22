"""Source folders decide which photos the app may modify (delete/rotate), so adding a
folder must unlock photos already in the library without a rescan, and the list
should never hold a folder twice (directly and via a parent)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db.models import Photo
from app.db.session import session_scope
from app.scanner.discovery import discover_images
from app.scanner.pipeline import process_file
from tests.conftest import make_sharp_image


@pytest.fixture
def client(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("KEEPERS_APP_SUPPORT_DIR", str(tmp_path / "app_support"))
    from app.main import app

    with TestClient(app) as c:
        c.app.state.config.source_directories = []
        yield c


def _add(client: TestClient, path: Path) -> list[str]:
    response = client.post("/api/source-directories", json={"path": str(path)})
    assert response.status_code == 200
    return response.json()["directories"]


def test_parent_folder_replaces_the_sources_inside_it(client: TestClient, tmp_path: Path):
    library = tmp_path / "Fotos"
    (library / "2008").mkdir(parents=True)
    (library / "2009").mkdir()

    assert _add(client, library / "2009") == [str((library / "2009").resolve())]
    assert _add(client, library) == [str(library.resolve())]
    # A folder inside an existing source is already covered: no duplicate entry.
    assert _add(client, library / "2008") == [str(library.resolve())]


def test_adding_a_folder_unlocks_photos_already_in_the_library(client: TestClient, tmp_path: Path):
    folder = tmp_path / "Fotos" / "2008"
    folder.mkdir(parents=True)
    make_sharp_image(folder / "a.jpg", size=64)
    config = client.app.state.config
    for discovered in discover_images(str(folder)):
        with session_scope() as session:
            process_file(session, config, discovered)
    with session_scope() as session:
        photo_id = session.execute(select(Photo.id)).scalar_one()

    # Scanned earlier, but its folder is no longer a source: not in the library, and
    # deletion is refused.
    assert client.get("/api/photos").json()["total"] == 0
    assert client.post(f"/api/photos/{photo_id}/request-delete").status_code == 400

    _add(client, tmp_path / "Fotos")  # no rescan
    assert [p["id"] for p in client.get("/api/photos").json()["photos"]] == [photo_id]
    assert client.post(f"/api/photos/{photo_id}/request-delete").status_code == 200
    assert (folder / "a.jpg").exists()  # requesting is not deleting
