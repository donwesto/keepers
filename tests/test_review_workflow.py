"""Review workflow: delete/keep marks, 1-5 ratings, the large preview, and
content-versioned thumbnails.

These run against the real FastAPI app over HTTP (TestClient), so route wiring,
request validation and response headers are covered, not just the functions.

Safety theme, same as the rest of the suite: marking and rating are metadata
only. A "delete" mark must never touch a file or create a deletion record, and
previews are read-only views that live in the app's cache, never beside the
originals.
"""

from __future__ import annotations

import io
from pathlib import Path

import numpy as np
import piexif
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.db.models import DeletionAudit, Photo
from app.db.session import session_scope
from app.scanner.discovery import discover_images
from app.scanner.pipeline import process_file


def make_landscape_jpeg(path: Path, w: int = 300, h: int = 200, seed: int = 1) -> None:
    """A deliberately NON-square photo, so orientation changes are visible as swapped sides."""
    arr = np.random.default_rng(seed).integers(0, 255, size=(h, w, 3), dtype=np.uint8)
    Image.fromarray(arr).save(path, "JPEG", quality=90)


@pytest.fixture
def api(tmp_path: Path, monkeypatch, source_dir: Path):
    """(client, config, source_dir) with the fixture photos plus a few extras scanned in."""
    make_landscape_jpeg(source_dir / "landscape.jpg", seed=11)

    make_landscape_jpeg(source_dir / "exif_rotated.jpg", seed=12)  # stored 300x200, displays 200x300
    piexif.insert(
        piexif.dump({"0th": {piexif.ImageIFD.Orientation: 6}, "Exif": {}, "GPS": {}, "1st": {}, "thumbnail": None}),
        str(source_dir / "exif_rotated.jpg"),
    )

    tiff_arr = np.random.default_rng(13).integers(0, 255, size=(120, 200), dtype=np.uint8)
    Image.fromarray(tiff_arr).save(source_dir / "scan.tiff", format="TIFF")  # browsers can't show TIFF

    monkeypatch.setenv("KEEPERS_APP_SUPPORT_DIR", str(tmp_path / "app_support"))
    from app.main import app

    with TestClient(app) as client:
        config = client.app.state.config
        config.source_directories = [str(source_dir)]
        for discovered in discover_images(str(source_dir)):
            with session_scope() as session:
                process_file(session, config, discovered)
        yield client, config, source_dir


def _all(client: TestClient) -> list[dict]:
    return client.get("/api/photos", params={"page_size": 500}).json()["photos"]


def _by_name(client: TestClient, name: str) -> dict:
    return next(p for p in _all(client) if p["filename"] == name)


def _image_size(response) -> tuple[int, int]:
    return Image.open(io.BytesIO(response.content)).size


# --- marks -------------------------------------------------------------------


def test_mark_set_and_clear_roundtrip(api):
    client, _, _ = api
    pid = _by_name(client, "sharp.jpg")["id"]

    r = client.patch(f"/api/photos/{pid}/mark", json={"mark": "DELETE"})
    assert r.status_code == 200 and r.json()["review_mark"] == "DELETE"
    assert _by_name(client, "sharp.jpg")["review_mark"] == "DELETE"

    r = client.patch(f"/api/photos/{pid}/mark", json={"mark": "KEEP"})
    assert r.json()["review_mark"] == "KEEP"

    r = client.patch(f"/api/photos/{pid}/mark", json={"mark": None})
    assert r.json()["review_mark"] is None


def test_bulk_unmark_delete_clears_only_delete_marks(api):
    client, _, _ = api
    names = ["sharp.jpg", "landscape.jpg"]
    ids = [_by_name(client, n)["id"] for n in names]
    others = [p["id"] for p in _all(client) if p["id"] not in ids]
    keep_id = others[0]
    plain_id = others[1]
    client.patch(f"/api/photos/{ids[0]}/mark", json={"mark": "DELETE"})
    client.patch(f"/api/photos/{ids[1]}/mark", json={"mark": "DELETE"})
    client.patch(f"/api/photos/{keep_id}/mark", json={"mark": "KEEP"})

    r = client.post("/api/photos/bulk-unmark-delete", json={"photo_ids": ids + [keep_id, plain_id, 999999]})
    assert r.status_code == 200 and r.json() == {"changed": 2}

    def mark(pid):
        return next(p for p in _all(client) if p["id"] == pid)["review_mark"]

    assert [mark(i) for i in ids] == [None, None]
    assert mark(keep_id) == "KEEP"  # KEEP marks stay
    assert mark(plain_id) is None
    assert client.post("/api/photos/bulk-unmark-delete", json={"photo_ids": ids}).json() == {"changed": 0}


def test_mark_rejects_bad_or_missing_value(api):
    client, _, _ = api
    pid = _by_name(client, "sharp.jpg")["id"]
    assert client.patch(f"/api/photos/{pid}/mark", json={"mark": "TRASH"}).status_code == 422
    # An empty body must not be read as "clear the mark".
    assert client.patch(f"/api/photos/{pid}/mark", json={}).status_code == 422


def test_rating_set_and_clear_roundtrip(api):
    client, _, _ = api
    pid = _by_name(client, "normal.jpg")["id"]
    for stars in (1, 3, 5):
        r = client.patch(f"/api/photos/{pid}/rating", json={"rating": stars})
        assert r.status_code == 200 and r.json()["rating"] == stars
    assert client.patch(f"/api/photos/{pid}/rating", json={"rating": None}).json()["rating"] is None


@pytest.mark.parametrize("bad", [0, 6, -1, "five", 2.5])
def test_rating_rejects_values_outside_1_to_5(api, bad):
    client, _, _ = api
    pid = _by_name(client, "normal.jpg")["id"]
    assert client.patch(f"/api/photos/{pid}/rating", json={"rating": bad}).status_code == 422


def test_cannot_mark_or_rate_a_trashed_photo(api):
    client, _, _ = api
    pid = _by_name(client, "dark.jpg")["id"]
    with session_scope() as session:
        session.get(Photo, pid).is_deleted = True  # simulate "already moved to Trash"
    assert client.patch(f"/api/photos/{pid}/mark", json={"mark": "KEEP"}).status_code == 409
    assert client.patch(f"/api/photos/{pid}/rating", json={"rating": 3}).status_code == 409


def test_unknown_photo_is_404(api):
    client, _, _ = api
    assert client.patch("/api/photos/999999/mark", json={"mark": "KEEP"}).status_code == 404
    assert client.patch("/api/photos/999999/rating", json={"rating": 3}).status_code == 404


def test_filter_by_mark_and_rating(api):
    client, _, _ = api
    total = len(_all(client))
    sharp, dark, normal = (_by_name(client, n)["id"] for n in ("sharp.jpg", "dark.jpg", "normal.jpg"))
    client.patch(f"/api/photos/{sharp}/mark", json={"mark": "DELETE"})
    client.patch(f"/api/photos/{dark}/mark", json={"mark": "KEEP"})
    client.patch(f"/api/photos/{normal}/rating", json={"rating": 4})

    def names(**params):
        return {p["filename"] for p in client.get("/api/photos", params={"page_size": 500, **params}).json()["photos"]}

    assert names(mark="DELETE") == {"sharp.jpg"}
    assert names(mark="delete") == {"sharp.jpg"}  # case-insensitive
    assert names(mark="KEEP") == {"dark.jpg"}
    assert len(names(mark="NONE")) == total - 2
    assert names(rating="4") == {"normal.jpg"}
    assert len(names(rating="none")) == total - 1
    assert names(mark="DELETE", rating="4") == set()  # filters combine with AND

    assert client.get("/api/photos", params={"mark": "bogus"}).status_code == 400
    assert client.get("/api/photos", params={"rating": "9"}).status_code == 400


def test_stats_count_marks(api):
    client, _, _ = api
    before = client.get("/api/photos/stats").json()
    assert before["marked_delete"] == 0 and before["marked_keep"] == 0

    ids = [_by_name(client, n)["id"] for n in ("sharp.jpg", "dark.jpg", "normal.jpg")]
    client.patch(f"/api/photos/{ids[0]}/mark", json={"mark": "DELETE"})
    client.patch(f"/api/photos/{ids[1]}/mark", json={"mark": "DELETE"})
    client.patch(f"/api/photos/{ids[2]}/mark", json={"mark": "KEEP"})

    after = client.get("/api/photos/stats").json()
    assert after["marked_delete"] == 2 and after["marked_keep"] == 1


def test_marking_and_rating_never_touch_files_or_create_deletion_records(api, snapshot_dir):
    """The central safety property: a DELETE mark is a to-do flag, not authorization."""
    client, _, source_dir = api
    before = snapshot_dir(source_dir)

    for photo in _all(client):
        client.patch(f"/api/photos/{photo['id']}/mark", json={"mark": "DELETE"})
        client.patch(f"/api/photos/{photo['id']}/rating", json={"rating": 1})

    assert snapshot_dir(source_dir) == before, "marks/ratings must never modify the source folder"
    with session_scope() as session:
        assert session.query(DeletionAudit).count() == 0, "marking must not start any deletion"
        assert session.query(Photo).filter(Photo.is_deleted.is_(True)).count() == 0


def test_marks_and_ratings_survive_a_rescan(api):
    client, config, source_dir = api
    pid = _by_name(client, "sharp.jpg")["id"]
    client.patch(f"/api/photos/{pid}/mark", json={"mark": "KEEP"})
    client.patch(f"/api/photos/{pid}/rating", json={"rating": 5})

    with session_scope() as session:
        session.get(Photo, pid).scan_status = "PENDING"  # force a full re-analysis of this file
    for discovered in discover_images(str(source_dir)):
        with session_scope() as session:
            process_file(session, config, discovered)

    photo = _by_name(client, "sharp.jpg")
    assert photo["review_mark"] == "KEEP" and photo["rating"] == 5


def test_delete_review_flags_photos_marked_keep(api, snapshot_dir):
    """A KEEP mark doesn't block deletion, but the review screen must make it
    impossible to miss that a photo you marked KEEP is about to be trashed."""
    client, _, source_dir = api
    sharp, dark = (_by_name(client, n)["id"] for n in ("sharp.jpg", "dark.jpg"))
    client.patch(f"/api/photos/{sharp}/mark", json={"mark": "KEEP"})
    before = snapshot_dir(source_dir)

    review = client.post("/api/photos/bulk-delete/request", json={"photo_ids": [sharp, dark]}).json()

    assert review["keep_marked_count"] == 1
    marks = {item["photo_id"]: item["review_mark"] for item in review["items"]}
    assert marks == {sharp: "KEEP", dark: None}
    assert snapshot_dir(source_dir) == before, "the review step is read-only"

    single = client.post(f"/api/photos/{sharp}/request-delete").json()
    assert single["review_mark"] == "KEEP"


# --- paging order (arrow-key navigation steps through this order) -------------


def test_paging_never_skips_or_repeats_photos_with_equal_scores(api):
    client, _, _ = api
    total = client.get("/api/photos").json()["total"]
    seen: list[int] = []
    page = 1
    while True:
        batch = client.get("/api/photos", params={"page_size": 2, "page": page}).json()["photos"]
        if not batch:
            break
        seen += [p["id"] for p in batch]
        page += 1
    assert len(seen) == total
    assert len(set(seen)) == total, "a photo appeared on two pages"


# --- large preview ---------------------------------------------------------------


def test_preview_is_rendered_on_demand_and_stores_nothing(api, snapshot_dir):
    client, config, source_dir = api
    before = snapshot_dir(source_dir)
    photo = _by_name(client, "landscape.jpg")

    r = client.get(photo["preview_url"])

    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert _image_size(r) == (300, 200)  # smaller than the max edge: never upscaled
    assert not config.previews_dir.exists()  # nothing is written for the large view
    assert client.get(photo["preview_url"]).content == r.content  # the second look comes from memory
    assert snapshot_dir(source_dir) == before


def test_preview_is_downscaled_to_the_configured_edge(api):
    client, config, _ = api
    config.preview_max_edge = 150
    r = client.get(_by_name(client, "landscape.jpg")["preview_url"])
    assert max(_image_size(r)) == 150 and _image_size(r) == (150, 100)


def test_preview_applies_exif_orientation(api):
    client, _, _ = api
    photo = _by_name(client, "exif_rotated.jpg")
    # Stored as 300x200 with an EXIF "rotate 90" tag: the preview must be upright.
    assert (photo["width"], photo["height"]) == (200, 300)
    assert _image_size(client.get(photo["preview_url"])) == (200, 300)


def test_preview_works_for_formats_browsers_cannot_show(api):
    client, _, _ = api
    r = client.get(_by_name(client, "scan.tiff")["preview_url"])
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert _image_size(r) == (200, 120)


def test_unreadable_file_has_no_preview(api):
    client, _, _ = api
    corrupt = _by_name(client, "corrupt.jpg")
    assert corrupt["preview_url"] is None
    assert client.get(f"/api/photos/{corrupt['id']}/preview").status_code == 404


def test_preview_reports_a_missing_original_instead_of_crashing(api):
    client, _, source_dir = api
    photo = _by_name(client, "landscape.jpg")
    (source_dir / "landscape.jpg").unlink()  # e.g. the USB drive was unplugged / file removed in Finder
    r = client.get(photo["preview_url"])
    assert r.status_code == 404 and "drive" in r.json()["detail"]


def test_preview_is_not_served_for_trashed_photos(api):
    client, _, _ = api
    photo = _by_name(client, "landscape.jpg")
    with session_scope() as session:
        session.get(Photo, photo["id"]).is_deleted = True
    assert client.get(photo["preview_url"]).status_code == 404


def test_images_are_cacheable_only_when_the_url_is_versioned(api):
    client, _, _ = api
    photo = _by_name(client, "landscape.jpg")
    for url in (photo["thumbnail_url"], photo["preview_url"]):
        assert "immutable" in client.get(url).headers["cache-control"]

        bare = url.split("?")[0]
        assert client.get(bare).headers["cache-control"] == "no-cache"
        assert client.get(bare + "?v=stale").headers["cache-control"] == "no-cache"


# --- thumbnails turn together with the photo --------------------------------------


def test_thumbnail_and_preview_urls_change_after_a_rotation(api):
    """Regression: the server regenerated the thumbnail on rotate, but its URL never
    changed, so the browser kept showing the old, un-turned image."""
    client, _, _ = api
    before = _by_name(client, "landscape.jpg")
    assert _image_size(client.get(before["thumbnail_url"])) == (300, 200)

    assert client.post(f"/api/photos/{before['id']}/rotate", json={"direction": "RIGHT"}).status_code == 200

    after = _by_name(client, "landscape.jpg")
    assert after["thumbnail_url"] != before["thumbnail_url"]
    assert after["preview_url"] != before["preview_url"]
    assert _image_size(client.get(after["thumbnail_url"])) == (200, 300)
    assert _image_size(client.get(after["preview_url"])) == (200, 300)


def test_rotating_left_then_right_turns_the_thumbnail_back(api):
    client, _, _ = api
    pid = _by_name(client, "landscape.jpg")["id"]
    client.post(f"/api/photos/{pid}/rotate", json={"direction": "LEFT"})
    assert _image_size(client.get(_by_name(client, "landscape.jpg")["thumbnail_url"])) == (200, 300)
    client.post(f"/api/photos/{pid}/rotate", json={"direction": "RIGHT"})
    assert _image_size(client.get(_by_name(client, "landscape.jpg")["thumbnail_url"])) == (300, 200)


# --- bulk limits (what "select all matching" can hand to a bulk action) ----------------


def test_stats_report_the_bulk_limits_the_ui_relies_on(api):
    from app.api.routes_photos import MAX_BULK_PHOTOS, MAX_BULK_ROTATE

    stats = api[0].get("/api/photos/stats").json()
    assert stats["bulk_limit"] == MAX_BULK_PHOTOS
    assert stats["bulk_rotate_limit"] == MAX_BULK_ROTATE
    assert MAX_BULK_ROTATE < MAX_BULK_PHOTOS, "rotating rewrites files, so it must stay the tighter cap"


def test_label_changes_accept_a_big_select_all_but_not_an_unbounded_one(api):
    """Selecting everything marked for deletion can easily exceed the old 500 cap."""
    from app.api.routes_photos import MAX_BULK_PHOTOS

    client, _, _ = api
    real_id = _by_name(client, "sharp.jpg")["id"]
    ids = [real_id] + list(range(900_000, 900_000 + 799))  # 800 ids; all but one are unknown
    r = client.patch("/api/photos/bulk-quality", json={"photo_ids": ids, "quality_label": "GOOD"})
    assert r.status_code == 200 and r.json()["updated"] == [real_id] and len(r.json()["skipped"]) == 799

    too_many = list(range(1, MAX_BULK_PHOTOS + 2))
    assert client.patch("/api/photos/bulk-quality", json={"photo_ids": too_many, "quality_label": "GOOD"}).status_code == 400
    assert client.post("/api/photos/bulk-quality/reset", json={"photo_ids": too_many}).status_code == 400
    assert client.post("/api/photos/bulk-delete/request", json={"photo_ids": too_many}).status_code == 400


def test_rotation_keeps_its_lower_cap(api, snapshot_dir):
    from app.api.routes_photos import MAX_BULK_ROTATE

    client, _, source_dir = api
    before = snapshot_dir(source_dir)
    ids = list(range(1, MAX_BULK_ROTATE + 2))
    r = client.post("/api/photos/bulk-rotate", json={"photo_ids": ids, "direction": "RIGHT"})
    assert r.status_code == 400 and str(MAX_BULK_ROTATE) in r.json()["detail"]
    assert snapshot_dir(source_dir) == before


def test_select_all_matching_walks_the_same_query_the_grid_shows(api):
    """The UI's "Select all N" pages through GET /api/photos with the grid's own
    filters, 500 at a time. Prove that walk returns exactly the matching photos."""
    client, _, _ = api
    names = ["sharp.jpg", "dark.jpg", "normal.jpg", "landscape.jpg"]
    for name in names:
        client.patch(f"/api/photos/{_by_name(client, name)['id']}/mark", json={"mark": "DELETE"})

    collected: list[int] = []
    page = 1
    while True:
        data = client.get("/api/photos", params={"mark": "DELETE", "page": page, "page_size": 500, "sort": "score_asc"}).json()
        if not data["photos"]:
            break
        collected += [p["id"] for p in data["photos"]]
        page += 1
    assert data["total"] == 4 and len(collected) == 4 == len(set(collected))
    assert set(collected) == {_by_name(client, n)["id"] for n in names}


# --- show in Finder ------------------------------------------------------------


def test_show_in_finder_reveals_the_original_file(api, monkeypatch):
    from app.api.photos import media

    client, _, source_dir = api
    calls = []
    monkeypatch.setattr(media, "reveal_in_finder", calls.append)
    photo = _by_name(client, "landscape.jpg")

    response = client.post(f"/api/photos/{photo['id']}/reveal")
    assert response.status_code == 200
    assert calls == [str(source_dir.resolve() / "landscape.jpg")]


def test_show_in_finder_reports_a_missing_file(api, monkeypatch):
    from app.api.photos import media

    client, _, source_dir = api
    monkeypatch.setattr(media, "reveal_in_finder", lambda path: pytest.fail("must not be called"))
    photo = _by_name(client, "landscape.jpg")
    (source_dir / "landscape.jpg").unlink()

    response = client.post(f"/api/photos/{photo['id']}/reveal")
    assert response.status_code == 404
    assert "drive connected" in response.json()["detail"]
    assert client.post("/api/photos/999999/reveal").status_code == 404
