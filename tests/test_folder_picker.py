"""Choosing a folder to add: the in-app folder browser and the Finder dialog route."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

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


@pytest.fixture
def drive(tmp_path: Path) -> Path:
    root = tmp_path / "Fotos"
    for name in ("2008", "2009", "2010", ".hidden", "Photos Library.photoslibrary"):
        (root / name).mkdir(parents=True)
    (root / "2009" / "sub").mkdir()
    make_sharp_image(root / "loose.jpg", size=32)
    (root / "notes.txt").write_text("not a photo")
    make_sharp_image(root / "2008" / "a.jpg", size=32)
    return root.resolve()


def test_browse_lists_visible_subfolders_and_counts_photos(client: TestClient, drive: Path):
    data = client.get("/api/folders/browse", params={"path": str(drive)}).json()
    assert data["path"] == str(drive)
    assert data["parent"] == str(drive.parent)
    assert [f["name"] for f in data["folders"]] == ["2008", "2009", "2010"]  # no hidden folders, no packages
    assert data["image_count"] == 1  # loose.jpg only
    assert any(p["kind"] == "home" for p in data["places"])


def test_browse_marks_library_and_previously_scanned_folders(client: TestClient, drive: Path):
    config = client.app.state.config
    for discovered in discover_images(str(drive / "2008")):
        with session_scope() as session:
            process_file(session, config, discovered)
    config.source_directories = [str(drive / "2009")]

    data = client.get("/api/folders/browse", params={"path": str(drive)}).json()
    assert {f["name"]: f["status"] for f in data["folders"]} == {"2008": "scanned", "2009": "library", "2010": None}
    inside = client.get("/api/folders/browse", params={"path": str(drive / "2009")}).json()
    assert inside["status"] == "library"
    assert [f["status"] for f in inside["folders"]] == ["library"]


def test_browse_rejects_missing_paths(client: TestClient, drive: Path):
    assert client.get("/api/folders/browse", params={"path": str(drive / "nope")}).status_code == 404
    assert client.get("/api/folders/browse", params={"path": str(drive / "loose.jpg")}).status_code == 400


def test_choose_returns_the_folder_picked_in_the_finder(client: TestClient, drive: Path, monkeypatch):
    from app.api import routes_folders

    seen = []
    monkeypatch.setattr(routes_folders, "choose_folder", lambda prompt, start: seen.append(start) or str(drive / "2010"))
    response = client.post("/api/folders/choose", json={"start": str(drive)})
    assert response.json() == {"path": str(drive / "2010")}
    assert seen == [str(drive)]

    monkeypatch.setattr(routes_folders, "choose_folder", lambda prompt, start: None)  # cancelled
    assert client.post("/api/folders/choose", json={"start": "/does/not/exist"}).json() == {"path": None}
