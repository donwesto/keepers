"""Albums: named sets of photos kept in the app database only.

Safety theme, as in the rest of the suite: an album is metadata. Creating, filling,
emptying or deleting one never touches a photo file or removes a photo row.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db.models import AlbumPhoto, Photo
from app.db.session import session_scope
from app.scanner.discovery import discover_images
from app.scanner.moved import relink
from app.scanner.pipeline import process_file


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
        yield client, source_dir


def _ids(client: TestClient, **params) -> list[int]:
    return [p["id"] for p in client.get("/api/photos", params={"page_size": 500, **params}).json()["photos"]]


def _albums(client: TestClient) -> dict[str, dict]:
    return {a["name"]: a for a in client.get("/api/albums").json()["albums"]}


def _create(client: TestClient, name: str) -> int:
    response = client.post("/api/albums", json={"name": name})
    assert response.status_code == 200, response.text
    return response.json()["id"]


def _add(client: TestClient, album_id: int, ids: list[int]) -> dict:
    response = client.post(f"/api/albums/{album_id}/photos", json={"photo_ids": ids})
    assert response.status_code == 200, response.text
    return response.json()


def test_create_rename_delete(api):
    client, _ = api
    album_id = _create(client, "  Summer   trip ")
    assert _albums(client) == {"Summer trip": {"id": album_id, "name": "Summer trip", "count": 0}}

    assert client.post("/api/albums", json={"name": "summer TRIP"}).status_code == 409
    assert client.post("/api/albums", json={"name": "   "}).status_code == 400

    assert client.patch(f"/api/albums/{album_id}", json={"name": "Holidays"}).status_code == 200
    assert list(_albums(client)) == ["Holidays"]
    other = _create(client, "Family")
    assert client.patch(f"/api/albums/{other}", json={"name": "holidays"}).status_code == 409
    assert client.patch(f"/api/albums/{album_id}", json={"name": "HOLIDAYS"}).status_code == 200  # own name, new case

    assert client.delete(f"/api/albums/{album_id}").status_code == 200
    assert list(_albums(client)) == ["Family"]
    assert client.delete(f"/api/albums/{album_id}").status_code == 404
    assert client.patch("/api/albums/9999", json={"name": "x"}).status_code == 404


def test_add_twice_remove_and_counts(api):
    client, _ = api
    ids = _ids(client)
    a, b = _create(client, "A"), _create(client, "B")

    assert _add(client, a, ids[:3]) == {"added": 3, "already": 0, "skipped": 0}
    assert _add(client, a, ids[:4]) == {"added": 1, "already": 3, "skipped": 0}
    assert _add(client, b, ids[:2]) == {"added": 2, "already": 0, "skipped": 0}  # a photo can be in several
    counts = {name: album["count"] for name, album in _albums(client).items()}
    assert counts == {"A": 4, "B": 2}

    removed = client.post(f"/api/albums/{a}/photos/remove", json={"photo_ids": [ids[0], ids[5]]}).json()
    assert removed == {"removed": 1}
    assert _albums(client)["A"]["count"] == 3
    assert _albums(client)["B"]["count"] == 2  # the other album is untouched

    too_many = client.post(f"/api/albums/{a}/photos", json={"photo_ids": list(range(1, 3000))})
    assert too_many.status_code == 400


def test_collection_filter_shows_the_album(api):
    client, _ = api
    ids = _ids(client)
    a, b = _create(client, "A"), _create(client, "B")
    _add(client, a, ids[1:4])
    _add(client, b, ids[3:5])
    assert sorted(_ids(client, album=a)) == sorted(ids[1:4])
    assert sorted(_ids(client, album=b)) == sorted(ids[3:5])
    assert _ids(client, album=9999) == []
    # Combines with the other filters like any collection.
    with session_scope() as session:
        session.get(Photo, ids[2]).review_mark = "KEEP"
    assert _ids(client, album=a, mark="KEEP") == [ids[2]]


def test_deleting_an_album_keeps_photos_and_files(api, snapshot_dir):
    client, source_dir = api
    before = snapshot_dir(source_dir)
    ids = _ids(client)
    album_id = _create(client, "A")
    _add(client, album_id, ids)
    client.post(f"/api/albums/{album_id}/photos/remove", json={"photo_ids": ids[:2]})
    assert client.delete(f"/api/albums/{album_id}").status_code == 200

    assert sorted(_ids(client)) == sorted(ids)
    with session_scope() as session:
        assert session.query(AlbumPhoto).count() == 0
        assert all(not p.is_deleted for p in session.query(Photo).all())
    assert snapshot_dir(source_dir) == before


def test_missing_deleted_and_unknown_photos_are_skipped(api):
    client, _ = api
    ids = _ids(client)
    with session_scope() as session:
        session.get(Photo, ids[0]).is_deleted = True
        session.get(Photo, ids[1]).is_missing = True
    album_id = _create(client, "A")
    assert _add(client, album_id, [ids[0], ids[1], ids[2], 99999]) == {"added": 1, "already": 0, "skipped": 3}
    assert _albums(client)["A"]["count"] == 1
    assert client.post("/api/albums/9999/photos", json={"photo_ids": ids[:1]}).status_code == 404

    # A photo that goes missing after it was added stays in the album but isn't counted or shown.
    with session_scope() as session:
        session.get(Photo, ids[2]).is_missing = True
    assert _albums(client)["A"]["count"] == 0
    assert _ids(client, album=album_id) == []
    with session_scope() as session:
        session.get(Photo, ids[2]).is_missing = False
    assert _ids(client, album=album_id) == [ids[2]]


def test_membership_survives_rescan_and_move(api):
    client, source_dir = api
    photo_id = next(p["id"] for p in client.get("/api/photos", params={"page_size": 500}).json()["photos"]
                    if p["filename"] == "sharp.jpg")
    album_id = _create(client, "A")
    _add(client, album_id, [photo_id])

    config = client.app.state.config
    for discovered in discover_images(str(source_dir)):  # a rescan
        with session_scope() as session:
            process_file(session, config, discovered)
    assert _ids(client, album=album_id) == [photo_id]

    moved = source_dir / "subdir" / "sharp_moved.jpg"
    (source_dir / "sharp.jpg").rename(moved)
    with session_scope() as session:  # what a scan does once it recognises the moved file
        relink(session.get(Photo, photo_id), str(moved))
    assert _ids(client, album=album_id) == [photo_id]


def test_removing_a_photo_row_drops_its_album_entries(api):
    """"Sync library" deletes rows of photos that are gone: their album entries go with them."""
    client, _ = api
    ids = _ids(client)
    album_id = _create(client, "A")
    _add(client, album_id, ids[:2])
    with session_scope() as session:
        session.delete(session.get(Photo, ids[0]))
    with session_scope() as session:
        assert [link.photo_id for link in session.query(AlbumPhoto).all()] == [ids[1]]
    assert _albums(client)["A"]["count"] == 1


def test_database_copy_for_move_and_backup_includes_albums(api, tmp_path):
    """The storage move and backup copy the whole database file, albums included."""
    import sqlite3

    from app import storage

    client, _ = api
    album_id = _create(client, "A")
    _add(client, album_id, _ids(client)[:2])
    copy = tmp_path / "copy" / "keepers.db"
    storage._copy_database(client.app.state.config.db_path, copy)
    with sqlite3.connect(copy) as db:
        assert db.execute("SELECT name FROM albums").fetchall() == [("A",)]
        assert db.execute("SELECT count(*) FROM album_photos").fetchone() == (2,)
