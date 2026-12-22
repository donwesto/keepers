"""The UI works on the active library only: photos inside source folders whose drive is
connected. Grid, filters, counts and filter options must all ignore everything else
(inactive folders from earlier scans, unplugged drives), while the folder pane still
learns about those folders so it can offer to bring them back."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import volumes
from app.db.session import session_scope
from app.scanner.discovery import discover_images
from app.scanner.pipeline import process_file
from tests.conftest import make_dark_image, make_sharp_image


@pytest.fixture
def library(tmp_path: Path, monkeypatch):
    """Two scanned folders; only "active" is a source folder."""
    active, inactive = tmp_path / "Fotos" / "2009", tmp_path / "Fotos" / "2008"
    for folder in (active, inactive):
        folder.mkdir(parents=True)
    make_sharp_image(active / "a.jpg", size=64)
    make_dark_image(active / "b.jpg", size=64)
    make_sharp_image(inactive / "c.jpg", size=96)
    make_dark_image(inactive / "d.jpg", size=96)

    monkeypatch.setenv("KEEPERS_APP_SUPPORT_DIR", str(tmp_path / "app_support"))
    from app.main import app

    with TestClient(app) as client:
        config = client.app.state.config
        for folder in (active, inactive):
            for discovered in discover_images(str(folder)):
                with session_scope() as session:
                    process_file(session, config, discovered)
        config.source_directories = [str(active.resolve())]
        yield client, active.resolve(), inactive.resolve()


def _names(client: TestClient, **params) -> set[str]:
    return {p["filename"] for p in client.get("/api/photos", params={"page_size": 500, **params}).json()["photos"]}


def test_grid_filters_and_search_only_see_source_folders(library):
    client, active, inactive = library
    assert _names(client) == {"a.jpg", "b.jpg"}
    assert _names(client, search=".jpg") == {"a.jpg", "b.jpg"}
    assert _names(client, file_type="jpg") == {"a.jpg", "b.jpg"}
    # Even asking for the inactive folder explicitly finds nothing.
    assert _names(client, directory=str(inactive)) == set()


def test_counts_and_filter_options_only_come_from_source_folders(library):
    client, active, inactive = library
    assert client.get("/api/photos/stats").json()["total"] == 2

    facets = client.get("/api/photos/facets").json()
    assert facets["directory_counts"] == {str(active): 2}
    assert facets["other_directory_counts"] == {str(inactive): 2}  # for the folder pane only


def test_unplugged_drive_drops_out_of_the_library(library, monkeypatch):
    client, active, inactive = library
    monkeypatch.setattr(volumes, "volume_connected", lambda path: False)

    assert _names(client) == set()
    assert client.get("/api/photos/stats").json()["total"] == 0
    sources = client.get("/api/source-directories").json()
    assert sources["directories"] == [str(active)]
    assert sources["connected"] == []
    assert client.get("/api/photos/facets").json()["other_directory_counts"] == {str(active): 2, str(inactive): 2}


def test_adding_a_parent_folder_brings_inactive_photos_back(library):
    client, active, inactive = library
    client.post("/api/source-directories", json={"path": str(active.parent)})
    assert _names(client) == {"a.jpg", "b.jpg", "c.jpg", "d.jpg"}
