"""Renaming photos: templates, a read-only preview, collisions left for the user to
check, RAW+JPEG pairs and sidecars kept together, the database kept in sync, undo."""

from __future__ import annotations

import datetime
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db.models import Photo, RenameAudit
from app.db.session import session_scope
from app.renaming import RenameSource, TemplateError, plan, render
from app.safe_file_operations import rename_file
from app.scanner.discovery import discover_images
from app.scanner.pipeline import process_file
from tests.conftest import make_sharp_image

TAKEN = datetime.datetime(2011, 4, 1, 18, 5, 9)


def test_template_parts():
    source = RenameSource(1, "/Fotos/Sommerfest/P1234567.JPG", TAKEN)
    assert render("{date}_{seq}", source, 7) == "2011-04-01_007"
    assert render("{date:YYYYMMDD_hhmmss}-{name}", source, 1) == "20110401_180509-P1234567"
    assert render("{folder} {num} {seq:2}", source, 3) == "Sommerfest 1234567 03"
    with pytest.raises(TemplateError):
        plan([source], {}, "{camera}")


def _plan(files: dict[str, datetime.datetime | None], template: str, existing=(), pairs=None, selected=None):
    sources = [RenameSource(i, f"/F/{name}", taken, (pairs or {}).get(name)) for i, (name, taken) in enumerate(files.items())]
    partners = {}
    for s in sources:
        if s.raw_pair_id:
            partners.setdefault(s.raw_pair_id, []).append(s)
    chosen = [s for s in sources if selected is None or os.path.basename(s.path) in selected]
    listing = list(files) + list(existing)
    return {os.path.basename(p.old_path): (os.path.basename(p.new_path), p.status, p.reason)
            for p in plan(chosen, partners, template, listdir=lambda d: listing)}


def test_plan_numbers_by_capture_time_and_flags_what_needs_a_look():
    result = _plan({"b.jpg": TAKEN, "a.jpg": TAKEN - datetime.timedelta(days=1), "c.jpg": None,
                    "d.jpg": TAKEN + datetime.timedelta(days=1)},
                   "{date}_{seq}", existing=["2011-04-02_003.jpg"])
    assert result["a.jpg"][:2] == ("2011-03-31_001.jpg", "rename")
    assert result["b.jpg"][:2] == ("2011-04-01_002.jpg", "rename")
    assert result["c.jpg"][1:] == ("check", "No capture date")
    assert result["d.jpg"][1:] == ("check", "A file with this name already exists")


def test_two_photos_heading_for_one_name_are_both_held_back():
    result = _plan({"a.jpg": TAKEN, "b.jpg": TAKEN}, "{date}")
    assert {v[1] for v in result.values()} == {"check"}
    assert result["a.jpg"][2] == "Another photo would get the same name"


def test_raw_pair_and_sidecars_move_together():
    files = {"IMG_1.CR2": TAKEN, "IMG_1.JPG": TAKEN, "IMG_1.xmp": None}
    result = _plan(files, "trip_{seq}", pairs={"IMG_1.CR2": "pair:1", "IMG_1.JPG": "pair:1"}, selected={"IMG_1.JPG"})
    assert result["IMG_1.CR2"][:2] == ("trip_001.CR2", "rename")  # the partner came along
    assert result["IMG_1.JPG"][:2] == ("trip_001.JPG", "rename")
    assert result["IMG_1.xmp"][:2] == ("trip_001.xmp", "rename")


def test_a_shot_is_renamed_whole_or_not_at_all():
    files = {"IMG_1.CR2": TAKEN, "IMG_1.JPG": TAKEN}
    result = _plan(files, "x", existing=["x.JPG"], pairs={"IMG_1.CR2": "pair:1", "IMG_1.JPG": "pair:1"})
    assert result["IMG_1.CR2"][1:] == ("check", "Part of a shot that can't be renamed as a whole")


def test_rename_file_never_replaces_or_moves(tmp_path: Path):
    (tmp_path / "a.jpg").write_bytes(b"a")
    (tmp_path / "b.jpg").write_bytes(b"b")
    (tmp_path / "sub").mkdir()
    assert not rename_file(str(tmp_path / "a.jpg"), str(tmp_path / "b.jpg")).success
    assert not rename_file(str(tmp_path / "a.jpg"), str(tmp_path / "sub" / "a.jpg")).success
    assert (tmp_path / "b.jpg").read_bytes() == b"b"
    assert rename_file(str(tmp_path / "a.jpg"), str(tmp_path / "A.jpg")).success  # only the case changes
    assert os.listdir(tmp_path).count("A.jpg") == 1


@pytest.fixture
def library(tmp_path: Path, monkeypatch):
    folder = tmp_path / "Fotos" / "Trip"
    folder.mkdir(parents=True)
    for name in ("P1.jpg", "P2.jpg", "P3.jpg"):
        make_sharp_image(folder / name, size=64)
    (folder / "P2.xmp").write_text("<x:xmpmeta/>")
    outside = tmp_path / "Elsewhere"
    outside.mkdir()
    make_sharp_image(outside / "O1.jpg", size=64)
    monkeypatch.setenv("KEEPERS_APP_SUPPORT_DIR", str(tmp_path / "app_support"))
    from app.main import app

    with TestClient(app) as client:
        config = client.app.state.config
        config.source_directories = [str(folder.parent.resolve())]
        for root in (folder, outside):
            for discovered in discover_images(str(root.resolve())):
                with session_scope() as session:
                    process_file(session, config, discovered)
        yield client, folder.resolve()


def _ids(*names: str) -> list[int]:
    with session_scope() as session:
        return [session.execute(select(Photo.id).where(Photo.filename == n)).scalar_one() for n in names]


def _rename(client, ids, template, expected=None):
    preview = client.post("/api/rename/plan", json={"photo_ids": ids, "template": template}).json()
    expected = expected or {i["old_path"]: i["new_path"] for i in preview["items"] if i["status"] == "rename"}
    return preview, client.post("/api/rename/execute", json={"photo_ids": ids, "template": template, "expected": expected}).json()


def test_rename_renames_files_updates_the_library_and_can_be_undone(library):
    client, folder = library
    preview, result = _rename(client, _ids("P1.jpg", "P2.jpg", "O1.jpg"), "trip_{seq}")

    assert preview["counts"] == {"rename": 3, "check": 1, "unchanged": 0}  # O1 is outside the sources
    assert result["renamed"] == 3 and not result["failed"]
    assert sorted(os.listdir(folder)) == ["P3.jpg", "trip_001.jpg", "trip_002.jpg", "trip_002.xmp"]
    with session_scope() as session:
        paths = {p.filename: p.path for p in session.execute(select(Photo)).scalars()}
        assert paths["trip_002.jpg"] == str(folder / "trip_002.jpg") and "P2.jpg" not in paths
        assert session.execute(select(RenameAudit)).scalars().all()[0].batch_id == result["batch_id"]

    assert client.post("/api/rename/undo", json={"batch_id": result["batch_id"]}).json() == {"undone": 3, "failed": []}
    assert sorted(os.listdir(folder)) == ["P1.jpg", "P2.jpg", "P2.xmp", "P3.jpg"]
    assert _ids("P1.jpg", "P2.jpg")


def test_only_what_the_preview_showed_is_renamed(library):
    client, folder = library
    _, result = _rename(client, _ids("P1.jpg"), "new", expected={str(folder / "P1.jpg"): str(folder / "other.jpg")})
    assert result["renamed"] == 0 and result["skipped"] == ["P1.jpg"]
    assert (folder / "P1.jpg").exists()


def test_undo_leaves_a_file_alone_whose_old_name_was_taken_since(library):
    client, folder = library
    _, result = _rename(client, _ids("P1.jpg"), "renamed")
    make_sharp_image(folder / "P1.jpg", size=32)  # a new file appears under the old name
    undo = client.post("/api/rename/undo", json={"batch_id": result["batch_id"]}).json()
    assert undo["undone"] == 0 and "already exists" in undo["failed"][0]["error"]
    assert (folder / "renamed.jpg").exists()
