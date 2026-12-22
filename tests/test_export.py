"""Viewer → Export: copies of the shown photos in a new folder.

File safety: originals are only read, nothing that exists is ever overwritten, and a copy
that didn't finish never sits under its final name.
"""

from __future__ import annotations

import errno
import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import photo_export, safe_file_operations as safe
from app.api.photos import export as export_routes
from app.db.models import Photo
from app.db.session import session_scope
from app.scanner.discovery import discover_images
from app.scanner.pipeline import process_file


@pytest.fixture
def target(tmp_path: Path) -> Path:
    folder = tmp_path / "target"
    folder.mkdir()
    return folder


@pytest.fixture
def original(tmp_path: Path) -> Path:
    path = tmp_path / "one.jpg"
    path.write_bytes(b"original" * 1000)
    os.utime(path, (1_000_000_000, 1_000_000_000))
    return path


# --- The copy itself ------------------------------------------------------------------


def test_copy_is_identical_and_keeps_the_file_date(original, target):
    copy = safe.copy_to_new_file(original, target)
    assert copy == target / "one.jpg"
    assert copy.read_bytes() == original.read_bytes()
    assert int(copy.stat().st_mtime) == 1_000_000_000
    assert [p.name for p in target.iterdir()] == ["one.jpg"]


@pytest.mark.parametrize("hard_links", [True, False])
def test_a_taken_name_gets_a_number_and_is_never_overwritten(original, target, monkeypatch, hard_links):
    if not hard_links:  # exFAT and some network drives
        def no_links(*args, **kwargs):
            raise OSError(errno.ENOTSUP, "Operation not supported")
        monkeypatch.setattr(safe.os, "link", no_links)
    (target / "one.jpg").write_bytes(b"someone else's")
    assert safe.copy_to_new_file(original, target).name == "one 2.jpg"
    assert safe.copy_to_new_file(original, target).name == "one 3.jpg"
    assert (target / "one.jpg").read_bytes() == b"someone else's"
    assert (target / "one 3.jpg").read_bytes() == original.read_bytes()
    assert sorted(p.name for p in target.iterdir()) == ["one 2.jpg", "one 3.jpg", "one.jpg"]


def test_names_differing_only_in_case_do_not_overwrite_each_other(tmp_path, target):
    for folder, name, data in (("a", "one.jpg", b"lower"), ("b", "ONE.JPG", b"upper")):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / name).write_bytes(data)
        safe.copy_to_new_file(tmp_path / folder / name, target)
    assert sorted(p.read_bytes() for p in target.iterdir()) == [b"lower", b"upper"]


def test_an_interrupted_copy_leaves_nothing_behind(original, target, monkeypatch):
    def full(*args):
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(safe.os, "fsync", full)  # everything written, not yet safely on disk
    with pytest.raises(OSError):
        safe.copy_to_new_file(original, target)
    assert list(target.iterdir()) == []
    assert original.read_bytes() == b"original" * 1000


def test_while_copying_the_final_name_does_not_exist_yet(original, target):
    original.write_bytes(b"x" * 9_000_000)  # more than one piece
    seen = []

    def stop():
        seen.append([p.name for p in target.iterdir()])
        return len(seen) > 1

    with pytest.raises(safe.CopyStopped):
        safe.copy_to_new_file(original, target, stop=stop)
    assert seen and all("one.jpg" not in names for names in seen)
    assert list(target.iterdir()) == []


def test_a_failed_claim_on_a_drive_without_hard_links_leaves_nothing(original, target, monkeypatch):
    def fail(*args, **kwargs):
        raise OSError(errno.EIO, "Input/output error")
    monkeypatch.setattr(safe.os, "link", fail)
    monkeypatch.setattr(safe.os, "replace", fail)
    with pytest.raises(OSError):
        safe.copy_to_new_file(original, target)
    assert list(target.iterdir()) == []


def test_new_folder_never_reuses_an_existing_one(target):
    (target / "Export").mkdir()
    (target / "Export" / "mine.txt").write_text("mine")
    assert safe.make_new_folder(target, "Export").name == "Export 2"
    assert safe.make_new_folder(target, "Export").name == "Export 3"
    assert (target / "Export" / "mine.txt").read_text() == "mine"


# --- The export -----------------------------------------------------------------------


@pytest.fixture
def api(tmp_path: Path, monkeypatch, source_dir: Path, target: Path):
    monkeypatch.setenv("KEEPERS_APP_SUPPORT_DIR", str(tmp_path / "app_support"))
    from app.main import app

    # The same file name in two folders.
    (source_dir / "subdir" / "sharp.jpg").write_bytes((source_dir / "normal.jpg").read_bytes())
    prompts: list[str] = []
    monkeypatch.setattr(export_routes, "choose_folder", lambda prompt, start: prompts.append(prompt) or str(target))
    with TestClient(app) as client:
        config = client.app.state.config
        config.source_directories = [str(source_dir)]
        for discovered in discover_images(str(source_dir)):
            with session_scope() as session:
                process_file(session, config, discovered)
        client.prompts = prompts
        yield client


def _paths() -> dict[int, str]:
    with session_scope() as session:
        return {p.id: p.path for p in session.query(Photo).all()}


def _finish(client) -> dict:
    for _ in range(500):
        status = client.get("/api/photos/export/status").json()
        if status["state"] != "RUNNING":
            return status
        time.sleep(0.01)
    raise AssertionError("the export never finished")


def _export(client, ids) -> dict:
    response = client.post("/api/photos/export", json={"photo_ids": list(ids)})
    assert response.status_code == 200, response.text
    return _finish(client)


def test_export_copies_exactly_the_photos_and_only_reads_the_originals(api, source_dir, target, snapshot_dir):
    before = snapshot_dir(source_dir)
    paths = _paths()
    status = _export(api, paths)
    assert (status["state"], status["copied"], status["failed_count"]) == ("DONE", len(paths), 0)
    folder = Path(status["folder"])
    assert folder.parent == target
    assert sorted(snapshot_dir(folder).values()) == sorted(before.values())
    assert {"sharp.jpg", "sharp 2.jpg"} <= {p.name for p in folder.iterdir()}
    assert snapshot_dir(source_dir) == before
    assert f"{len(paths)} files" in api.prompts[0]


def test_export_leaves_out_photos_marked_for_deletion(api, source_dir):
    paths = _paths()
    marked = next(i for i, p in paths.items() if p.endswith("dark.jpg"))
    assert api.patch(f"/api/photos/{marked}/mark", json={"mark": "DELETE"}).status_code == 200
    status = _export(api, paths)
    names = {p.name for p in Path(status["folder"]).iterdir()}
    assert "dark.jpg" not in names and len(names) == len(paths) - 1
    # Nothing but marked photos: no dialog, no folder.
    assert api.post("/api/photos/export", json={"photo_ids": [marked]}).status_code == 400
    assert len(api.prompts) == 1


def test_export_reports_missing_originals_and_copies_the_rest(api, source_dir):
    paths = _paths()
    (source_dir / "flat.jpg").unlink()
    status = _export(api, paths)
    assert (status["state"], status["copied"], status["failed_count"]) == ("DONE", len(paths) - 1, 1)
    assert status["failed"][0]["filename"] == "flat.jpg"
    assert "wasn't found" in status["failed"][0]["error"]


def test_nothing_copied_leaves_no_empty_folder(api, source_dir, target):
    paths = _paths()
    flat = next(i for i, p in paths.items() if p.endswith("flat.jpg"))
    (source_dir / "flat.jpg").unlink()
    status = _export(api, [flat])
    assert (status["copied"], status["folder"]) == (0, None)
    assert list(target.iterdir()) == []


def test_cancelled_dialog_copies_nothing(api, monkeypatch, target):
    monkeypatch.setattr(export_routes, "choose_folder", lambda prompt, start: None)
    response = api.post("/api/photos/export", json={"photo_ids": list(_paths())})
    assert response.status_code == 200 and response.json()["state"] == "CANCELLED"
    assert list(target.iterdir()) == []


@pytest.mark.parametrize("inside", ["source_photos", "source_photos/subdir", "SOURCE_PHOTOS", "app_support"])
def test_a_place_inside_the_library_or_the_app_data_is_refused(api, monkeypatch, tmp_path, inside, snapshot_dir):
    chosen = tmp_path / inside
    if not chosen.is_dir():
        pytest.skip("this disk tells upper and lower case apart")
    before = snapshot_dir(tmp_path / "source_photos")
    monkeypatch.setattr(export_routes, "choose_folder", lambda prompt, start: str(chosen))
    response = api.post("/api/photos/export", json={"photo_ids": list(_paths())})
    assert response.status_code == 400 and "Choose another place" in response.json()["detail"]
    assert snapshot_dir(tmp_path / "source_photos") == before


def test_too_little_space_is_refused_before_anything_is_written(api, monkeypatch, target):
    monkeypatch.setattr(photo_export, "free_space", lambda folder: 10)
    response = api.post("/api/photos/export", json={"photo_ids": list(_paths())})
    assert response.status_code == 400 and "space" in response.json()["detail"]
    assert list(target.iterdir()) == []


def test_disk_full_midway_stops_and_keeps_only_whole_copies(api, monkeypatch, source_dir, target, snapshot_dir):
    real, calls = os.fsync, []

    def fills_up(fd):
        calls.append(fd)
        if len(calls) > 2:
            raise OSError(errno.ENOSPC, "No space left on device")
        real(fd)

    monkeypatch.setattr(safe.os, "fsync", fills_up)
    paths = _paths()
    status = _export(api, paths)
    assert (status["state"], status["copied"]) == ("ERROR", 2)
    assert "full" in status["message"]
    assert len(calls) == 3  # it doesn't try all the others
    copies = snapshot_dir(Path(status["folder"]))
    assert len(copies) == 2 and set(copies.values()) <= set(snapshot_dir(source_dir).values())


def test_cancel_stops_the_copying(api, monkeypatch):
    real = safe.copy_to_new_file

    def copy_then_cancel(source, folder, stop):
        result = real(source, folder, stop)
        assert api.post("/api/photos/export/cancel").status_code == 200
        return result

    monkeypatch.setattr(photo_export, "copy_to_new_file", copy_then_cancel)
    status = _export(api, _paths())
    assert (status["state"], status["copied"]) == ("CANCELLED", 1)
    assert len(list(Path(status["folder"]).iterdir())) == 1
