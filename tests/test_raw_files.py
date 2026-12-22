"""RAW files: read through their embedded JPEG preview, never written to.

LibRaw itself is exercised on real CR2/ARW/DNG files during development; here a
stand-in for rawpy hands out the embedded preview, so the tests need no RAW samples.
"""

from __future__ import annotations

import datetime
import io
from pathlib import Path

import numpy as np
import pytest
import rawpy
from PIL import Image
from sqlalchemy import select

from app.db.models import Photo
from app.db.session import session_scope
from app.safe_file_operations import rotate_image_file
from app.scanner import image_io
from app.scanner.discovery import discover_images
from app.scanner.duplicate_detection import detect_duplicates
from app.scanner.pipeline import process_file
from tests.test_blur_check import _scene


def _jpeg_bytes(array: np.ndarray, orientation: int | None = None) -> bytes:
    image = Image.fromarray(array)
    out = io.BytesIO()
    if orientation:
        exif = image.getexif()
        exif[0x0112] = orientation
        image.save(out, "JPEG", quality=90, exif=exif)
    else:
        image.save(out, "JPEG", quality=90)
    return out.getvalue()


class _FakeRaw:
    """What rawpy.imread returns, for one made-up RAW file."""

    def __init__(self, preview: np.ndarray, flip: int = 0, sensor=(6000, 4000), thumb_orientation=None):
        self._jpeg = _jpeg_bytes(preview, thumb_orientation)
        self._preview = preview
        self.sizes = type("Sizes", (), {"flip": flip, "width": sensor[0], "height": sensor[1]})()
        self.developed = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def extract_thumb(self):
        return type("Thumb", (), {"format": rawpy.ThumbFormat.JPEG, "data": self._jpeg})()

    def postprocess(self, **kwargs):
        self.developed = True
        return np.asarray(Image.fromarray(self._preview).resize((3000, 2000)))


@pytest.fixture
def fake_raw(monkeypatch):
    raws: dict[str, _FakeRaw] = {}

    def imread(source):
        data = source.getvalue() if isinstance(source, io.BytesIO) else Path(source).read_bytes()
        return raws[data.decode()]

    monkeypatch.setattr(image_io.rawpy, "imread", imread)

    def make(path: Path, raw: _FakeRaw) -> Path:
        key = f"fake raw {len(raws)}"
        path.write_bytes(key.encode())
        raws[key] = raw
        return path

    return make


def test_raw_opens_upright_with_the_sensor_size(tmp_path: Path, fake_raw):
    preview = _scene(1800, 1200)
    path = fake_raw(tmp_path / "IMG_1.CR2", _FakeRaw(preview, flip=6, sensor=(6000, 4000)))

    image = image_io.open_image_readonly(str(path))
    assert image.size == (1200, 1800)  # flip 6: turned 90 degrees clockwise
    assert image.info["raw_size"] == (4000, 6000)


def test_preview_orientation_is_not_applied_twice(tmp_path: Path, fake_raw):
    path = fake_raw(tmp_path / "IMG_2.CR2", _FakeRaw(_scene(1800, 1200), flip=6, thumb_orientation=6))
    assert image_io.open_image_readonly(str(path)).size == (1200, 1800)


def test_tiny_preview_is_replaced_by_a_half_size_development(tmp_path: Path, fake_raw):
    raw = _FakeRaw(_scene(1000, 500))
    path = fake_raw(tmp_path / "pano.dng", raw)
    assert image_io.open_image_readonly(str(path)).size == (3000, 2000) and raw.developed


def test_capture_date_comes_from_the_raw_file(tmp_path: Path, fake_raw, monkeypatch):
    path = fake_raw(tmp_path / "DSC1.ARW", _FakeRaw(_scene(1800, 1200)))
    monkeypatch.setattr(image_io.exifread, "process_file",
                        lambda f, **kw: {"EXIF DateTimeOriginal": "2021:08:19 14:14:23"})
    image = image_io.open_image_readonly(str(path))
    assert image.info["capture_date"] == datetime.datetime(2021, 8, 19, 14, 14, 23)


def test_scan_finds_raws_and_pairs_them_with_their_jpeg(tmp_path: Path, fake_raw, app_config):
    folder = tmp_path / "Fotos"
    folder.mkdir()
    shot = _scene(1800, 1200, seed=3)
    fake_raw(folder / "IMG_7.CR2", _FakeRaw(shot, sensor=(5184, 3456)))
    Image.fromarray(shot).save(folder / "IMG_7.JPG", quality=90)  # the camera's JPEG of the same shot
    fake_raw(folder / "IMG_8.CR2", _FakeRaw(_scene(1800, 1200, seed=4)))
    for discovered in discover_images(str(folder)):
        with session_scope() as session:
            assert process_file(session, app_config, discovered) == "analyzed"
    with session_scope() as session:
        detect_duplicates(session, app_config.duplicate_hamming_threshold)

    with session_scope() as session:
        photos = {p.filename: p for p in session.execute(select(Photo)).scalars()}
        raw, jpeg, single = photos["IMG_7.CR2"], photos["IMG_7.JPG"], photos["IMG_8.CR2"]
        assert (raw.width, raw.height) == (5184, 3456)
        assert raw.raw_pair_id == jpeg.raw_pair_id is not None and single.raw_pair_id is None
        # Identical pictures, but one shot -- not duplicates of each other.
        assert raw.duplicate_status == jpeg.duplicate_status == "UNIQUE"


def test_raw_files_are_never_rotated(tmp_path: Path):
    path = tmp_path / "IMG_9.NEF"
    path.write_bytes(b"raw bytes")
    result = rotate_image_file(str(path), ".nef", "RIGHT")
    assert result.result == "UNSUPPORTED_FORMAT" and path.read_bytes() == b"raw bytes"
