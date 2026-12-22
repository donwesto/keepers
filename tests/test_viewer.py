"""The viewer (slide show): its list covers everything the grid shows, on all pages,
without the photos marked for deletion."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db.session import session_scope
from app.scanner.discovery import discover_images
from app.scanner.pipeline import process_file

APP = Path(__file__).resolve().parents[1] / "app"


@pytest.fixture
def api(tmp_path: Path, monkeypatch, source_dir: Path):
    monkeypatch.setenv("KEEPERS_APP_SUPPORT_DIR", str(tmp_path / "app_support"))
    from app.main import app

    with TestClient(app) as client:
        config = client.app.state.config
        config.source_directories = [str(source_dir)]
        for discovered in discover_images(str(source_dir)):
            with session_scope() as session:
                process_file(session, config, discovered)
        yield client


def _grid(client, **params) -> list[dict]:
    return client.get("/api/photos", params={"page_size": 500, "sort": "filename", **params}).json()["photos"]


def _show(client, **params) -> list[dict]:
    response = client.get("/api/photos", params={"show": "true", "sort": "filename", **params})
    assert response.status_code == 200, response.text
    return response.json()["photos"]


def test_show_lists_all_pages_in_the_grid_order(api, source_dir):
    grid = _grid(api)
    shown = _show(api, page_size=2)  # paging doesn't apply
    assert [p["id"] for p in shown] == [p["id"] for p in grid]
    assert [p["url"] for p in shown] == [p["preview_url"] for p in grid]


@pytest.mark.parametrize("params", [{"search": "nested"}, {"search": "subdir OR dark"}, {"file_type": "png"}])
def test_show_follows_search_and_filters(api, params):
    assert [p["id"] for p in _show(api, **params)] == [p["id"] for p in _grid(api, **params)] != []


def test_show_follows_folder_and_album(api, source_dir):
    folder = str(source_dir / "subdir")
    assert [p["filename"] for p in _show(api, directory=folder)] == ["nested.png"]
    assert "nested.png" not in [p["filename"] for p in _show(api, directory=str(source_dir), subfolders="false")]
    album = api.post("/api/albums", json={"name": "Best"}).json()["id"]
    ids = [p["id"] for p in _grid(api)][:3]
    api.post(f"/api/albums/{album}/photos", json={"photo_ids": ids})
    assert [p["id"] for p in _show(api, album=album)] == ids


def test_photos_marked_for_deletion_are_left_out(api):
    grid = [p["id"] for p in _grid(api)]
    api.patch(f"/api/photos/{grid[0]}/mark", json={"mark": "DELETE"})
    api.patch(f"/api/photos/{grid[1]}/mark", json={"mark": "KEEP"})
    assert [p["id"] for p in _show(api)] == grid[1:]
    assert _show(api, mark="DELETE") == []
    selected = api.post("/api/photos/show", json={"photo_ids": grid[:3], "sort": "filename"}).json()["photos"]
    assert [p["id"] for p in selected] == grid[1:3]


def test_a_selection_plays_exactly_those_in_the_sort_order(api):
    grid = [p["id"] for p in _grid(api)]
    body = {"photo_ids": [grid[4], grid[1], grid[2]], "sort": "filename"}
    assert [p["id"] for p in api.post("/api/photos/show", json=body).json()["photos"]] == [grid[1], grid[2], grid[4]]
    assert api.post("/api/photos/show", json={"photo_ids": [1], "sort": "nonsense"}).status_code == 400


def test_the_header_has_a_viewer_tab_beside_the_menu():
    nav = (APP / "templates" / "_nav.html").read_text()
    tabs, menu = nav.split('id="more-menu"')
    assert ">Viewer</a>" in tabs and "Viewer" not in menu


def test_viewer_keys_have_their_own_place_in_the_keyboard_map():
    keymap = (APP / "static" / "js" / "keymap.js").read_text()
    assert '{ id: "viewer", title: "Viewer" }' in keymap
    assert '["viewer"],' in keymap
