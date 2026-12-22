"""Editing metadata in the files: embedded in JPEGs, .xmp sidecars for RAW files
(never the RAW itself), image data untouched, library kept in sync, undo."""

from __future__ import annotations

import datetime
import json
import os
import shutil
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select

from app import file_metadata as fm
from app.db.models import MetadataAudit, Photo
from app.db.session import session_scope
from app.safe_file_operations import write_metadata
from app.scanner.discovery import discover_images
from app.scanner.pipeline import process_file
from tests.test_blur_check import _scene

pytestmark = pytest.mark.skipif(shutil.which("exiftool") is None and not os.path.exists("/opt/homebrew/bin/exiftool"),
                                reason="needs ExifTool")


def _jpeg(path: Path, seed: int, taken: str = "2011:04:01 18:05:09") -> None:
    image = Image.fromarray(_scene(400, 300, seed=seed))
    exif = image.getexif()
    exif.get_ifd(0x8769)[36867] = taken  # DateTimeOriginal
    image.save(path, "JPEG", quality=90, exif=exif)


def _pixels(path: Path) -> np.ndarray:
    with Image.open(path) as image:
        return np.asarray(image.convert("RGB"))


@pytest.fixture
def library(tmp_path: Path, monkeypatch):
    folder = tmp_path / "Fotos"
    folder.mkdir()
    _jpeg(folder / "a.jpg", 1)
    _jpeg(folder / "b.jpg", 2)
    (folder / "IMG_1.CR2").write_bytes(b"not really raw")  # stays an ERROR row; enough for a sidecar
    outside = tmp_path / "Elsewhere"
    outside.mkdir()
    _jpeg(outside / "o.jpg", 3)
    monkeypatch.setenv("KEEPERS_APP_SUPPORT_DIR", str(tmp_path / "app_support"))
    from app.main import app

    with TestClient(app) as client:
        config = client.app.state.config
        config.source_directories = [str(folder.resolve())]
        for root in (folder, outside):
            for discovered in discover_images(str(root.resolve())):
                with session_scope() as session:
                    process_file(session, config, discovered)
        yield client, folder.resolve()


def _photo(name: str) -> Photo:
    with session_scope() as session:
        return session.execute(select(Photo).where(Photo.filename == name)).scalar_one()


def _apply(client, names, **change):
    response = client.post("/api/metadata/apply", json={"photo_ids": [_photo(n).id for n in names], "change": change})
    assert response.status_code == 200, response.text
    return response.json()


def test_edit_is_written_into_the_jpeg_without_touching_the_picture(library):
    client, folder = library
    pixels, old_sha = _pixels(folder / "a.jpg"), _photo("a.jpg").sha256

    result = _apply(client, ["a.jpg"], title="Geburtstag", caption="Mit Kerzen", keywords=["Familie", "Fest"],
                    city="Ulm", country="Deutschland", creator="Alice Beispiel", copyright="© Alice Beispiel", gps=[48.4, 9.99])
    assert result["written"] == 1 and not result["failed"]

    values = fm.read_photo(str(folder / "a.jpg"))
    assert (values["title"], values["caption"], values["keywords"], values["city"]) == ("Geburtstag", "Mit Kerzen", ["Familie", "Fest"], "Ulm")
    assert values["gps"] == pytest.approx([48.4, 9.99], abs=1e-4)
    assert np.array_equal(_pixels(folder / "a.jpg"), pixels)
    assert not list(folder.glob("*_original"))  # no backup copies left in the photo folder

    photo = _photo("a.jpg")
    assert photo.sha256 != old_sha and photo.sha256 is not None
    assert photo.thumbnail_path and Path(photo.thumbnail_path).exists() and photo.sha256 in photo.thumbnail_path
    assert photo.file_size == (folder / "a.jpg").stat().st_size
    found = client.get("/api/photos", params={"search": "familie"}).json()["photos"]
    assert [p["filename"] for p in found] == ["a.jpg"]


def test_capture_time_can_be_set_or_shifted(library):
    client, _folder = library
    _apply(client, ["a.jpg"], capture_time="2012-05-06T07:08:09")
    _apply(client, ["b.jpg"], capture_shift_minutes=-90)
    assert _photo("a.jpg").capture_date == datetime.datetime(2012, 5, 6, 7, 8, 9)
    assert _photo("b.jpg").capture_date == datetime.datetime(2011, 4, 1, 16, 35, 9)


def test_bulk_keywords_are_added_and_removed(library):
    client, folder = library
    _apply(client, ["a.jpg"], keywords=["Alt", "Bleibt"])
    _apply(client, ["a.jpg", "b.jpg"], keywords_add=["Urlaub"], keywords_remove=["Alt"])
    assert sorted(fm.read_photo(str(folder / "a.jpg"))["keywords"]) == ["Bleibt", "Urlaub"]
    assert fm.read_photo(str(folder / "b.jpg"))["keywords"] == ["Urlaub"]


def test_raw_files_get_a_sidecar_and_stay_untouched(library):
    client, folder = library
    raw_before = (folder / "IMG_1.CR2").read_bytes()
    result = _apply(client, ["IMG_1.CR2"], title="Roh", keywords=["RAW"])
    assert result["written"] == 1
    assert (folder / "IMG_1.CR2").read_bytes() == raw_before
    assert fm.read([str(folder / "IMG_1.xmp")])[str(folder / "IMG_1.xmp")]["Title"] == "Roh"
    assert fm.read_photo(str(folder / "IMG_1.CR2"))["keywords"] == ["RAW"]


def test_photos_outside_the_sources_are_left_alone(library):
    client, _folder = library
    before = Path(_photo("o.jpg").path).read_bytes()
    result = _apply(client, ["o.jpg"], title="x")
    assert result["written"] == 0 and result["skipped"][0]["reason"].startswith("Not inside a source folder")
    assert Path(_photo("o.jpg").path).read_bytes() == before


def test_undo_puts_the_previous_values_back(library):
    client, folder = library
    _apply(client, ["a.jpg"], title="Vorher", keywords=["Eins"])
    result = _apply(client, ["a.jpg", "b.jpg"], title="Nachher", keywords_add=["Zwei"], capture_shift_minutes=60)

    undo = client.post("/api/metadata/undo", json={"batch_id": result["batch_id"]}).json()
    assert undo == {"undone": 2, "failed": []}
    a, b = fm.read_photo(str(folder / "a.jpg")), fm.read_photo(str(folder / "b.jpg"))
    assert (a["title"], a["keywords"], a["capture_time"]) == ("Vorher", ["Eins"], "2011-04-01T18:05:09")
    assert (b["title"], b["keywords"]) == ("", [])
    with session_scope() as session:
        rows = session.execute(select(MetadataAudit).where(MetadataAudit.batch_id == result["batch_id"])).scalars().all()
        assert {r.status for r in rows} == {"UNDONE"}
        assert json.loads(rows[0].before)["keywords"] in (["Eins"], [])


def test_writer_only_accepts_metadata_tags(tmp_path: Path):
    _jpeg(tmp_path / "a.jpg", 1)
    exiftool = fm.exiftool_path()
    results = write_metadata([
        (str(tmp_path / "a.jpg"), ["-FileName=moved.jpg"]),  # ExifTool could rename/move files this way
        (str(tmp_path / "missing.jpg"), ["-XMP-dc:Title=x"]),
        (str(tmp_path / "a.jpg"), ["-XMP-dc:Title=ok"]),
    ], exiftool)
    assert [r.success for r in results] == [False, False, True]
    assert sorted(os.listdir(tmp_path)) == ["a.jpg"]
