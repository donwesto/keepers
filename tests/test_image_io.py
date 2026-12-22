"""Opening a photo must not fail just because some unrelated EXIF field is malformed.

Real case: a SANYO S50 writes BrightnessValue as -1/0 (EXIF's "unknown"). Pillow reads that fine, but
ImageOps.exif_transpose re-serializes the EXIF whenever the Orientation tag isn't 1
(e.g. after this app rotated the photo) and crashes on it with
"'L' format requires 0 <= number <= 4294967295" -- which made intact photos show
up as "corrupt / unusable" with no preview.
"""

from __future__ import annotations

import struct
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from app.scanner.image_io import open_image_readonly
from app.scanner.metadata import extract_metadata

ORIENTATION, EXIF_IFD, BRIGHTNESS, DATETIME_ORIGINAL = 0x0112, 0x8769, 0x9203, 0x9003
SHORT, LONG, ASCII, SRATIONAL = 3, 4, 2, 10


def _exif_with_nan_brightness(orientation: int) -> bytes:
    """Big-endian TIFF/EXIF block: IFD0 {Orientation, ExifIFD}, ExifIFD
    {BrightnessValue = -1/0 ("unknown"), DateTimeOriginal} -- byte-for-byte what the
    SANYO S50 files contain."""
    date = b"2008:09:12 14:30:00\x00"  # 20 bytes
    ifd0_at, exif_at = 8, 8 + 2 + 2 * 12 + 4  # 38
    data_at = exif_at + 2 + 2 * 12 + 4  # 68
    tiff = b"MM\x00\x2a" + struct.pack(">I", ifd0_at)
    tiff += struct.pack(">H", 2)
    tiff += struct.pack(">HHI", ORIENTATION, SHORT, 1) + struct.pack(">HH", orientation, 0)
    tiff += struct.pack(">HHII", EXIF_IFD, LONG, 1, exif_at)
    tiff += struct.pack(">I", 0)
    tiff += struct.pack(">H", 2)
    tiff += struct.pack(">HHII", DATETIME_ORIGINAL, ASCII, len(date), data_at)
    tiff += struct.pack(">HHII", BRIGHTNESS, SRATIONAL, 1, data_at + len(date))
    tiff += struct.pack(">I", 0)
    tiff += date + struct.pack(">ii", -1, 0)  # EXIF's own "unknown" (FFFFFFFF/0)
    return b"Exif\x00\x00" + tiff


def _landscape_jpeg(path: Path, exif: bytes) -> np.ndarray:
    """300x200 stored pixels: left half dark, right half bright (so rotation is visible)."""
    arr = np.zeros((200, 300, 3), dtype=np.uint8)
    arr[:, 150:] = 230
    Image.fromarray(arr).save(path, "JPEG", quality=95, exif=exif)
    return arr


@pytest.mark.parametrize("orientation, size, bright_side", [
    (1, (300, 200), "right"),   # untouched
    (6, (200, 300), "bottom"),  # rotated 90° clockwise for display: right half ends up at the bottom
    (8, (200, 300), "top"),     # rotated 90° counter-clockwise: right half ends up at the top
    (3, (300, 200), "left"),    # 180°
])
def test_photo_with_nan_exif_value_opens_upright(tmp_path: Path, orientation, size, bright_side):
    path = tmp_path / "sanyo.jpg"
    _landscape_jpeg(path, _exif_with_nan_brightness(orientation))

    image = open_image_readonly(str(path))

    assert image.size == size
    pixels = np.asarray(image.convert("L"), dtype=float)
    h, w = pixels.shape
    halves = {
        "right": (pixels[:, w // 2:], pixels[:, : w // 2]),
        "left": (pixels[:, : w // 2], pixels[:, w // 2:]),
        "bottom": (pixels[h // 2:, :], pixels[: h // 2, :]),
        "top": (pixels[: h // 2, :], pixels[h // 2:, :]),
    }[bright_side]
    assert halves[0].mean() > 200 and halves[1].mean() < 30


def test_capture_date_survives_the_fallback(tmp_path: Path):
    path = tmp_path / "sanyo.jpg"
    _landscape_jpeg(path, _exif_with_nan_brightness(6))
    meta = extract_metadata(open_image_readonly(str(path)))
    assert meta.capture_date is not None and meta.capture_date.year == 2008


def test_genuinely_corrupt_file_still_raises(tmp_path: Path):
    path = tmp_path / "broken.jpg"
    path.write_bytes(b"\xff\xd8\xff\xe0 not really a jpeg" * 10)
    with pytest.raises(Exception):
        open_image_readonly(str(path))


def test_backfill_fills_capture_dates_from_the_exif_header(tmp_path: Path, app_config):
    from sqlalchemy import select

    from app.capture_dates import backfill_capture_dates
    from app.db.models import Photo
    from app.db.session import session_scope

    dated, undated = tmp_path / "dated.jpg", tmp_path / "undated.jpg"
    _landscape_jpeg(dated, _exif_with_nan_brightness(1))
    Image.new("RGB", (40, 30)).save(undated, "JPEG")
    with session_scope() as session:
        for path in (dated, undated, tmp_path / "gone.jpg"):
            session.add(Photo(path=str(path), filename=path.name, directory=str(tmp_path), extension=".jpg", file_size=1))

    with session_scope() as session:
        assert backfill_capture_dates(session, dry_run=True)["filled"] == 1
    with session_scope() as session:  # a dry run writes nothing
        assert session.execute(select(Photo.capture_date).where(Photo.filename == "dated.jpg")).scalar_one() is None

    with session_scope() as session:
        counts = backfill_capture_dates(session)
    assert counts == {"checked": 3, "filled": 1, "no_date_in_file": 1, "unreadable": 1, "drive_not_connected": 0}
    with session_scope() as session:
        assert str(session.execute(select(Photo.capture_date).where(Photo.filename == "dated.jpg")).scalar_one()) == "2008-09-12 14:30:00"
