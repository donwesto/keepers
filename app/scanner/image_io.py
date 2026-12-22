"""Shared, read-only image-opening helper.

Registers the pillow-heif plugin (if available) exactly once so HEIC/HEIF files
open transparently through Pillow everywhere else in the scanner. If the plugin
fails to load (e.g. missing native libheif), HEIC/HEIF files simply fail to
decode later and are recorded as scan errors rather than crashing startup.
"""

from __future__ import annotations

import datetime
import io
import logging
from pathlib import Path
from typing import BinaryIO

import exifread
import rawpy
from PIL import Image, ImageOps

from app.config import RAW_EXTENSIONS

logger = logging.getLogger("keepers.app")

_heif_registered = False
try:
    import pillow_heif

    pillow_heif.register_heif_opener()
    _heif_registered = True
except Exception as exc:  # pragma: no cover - environment dependent
    logger.warning("pillow-heif unavailable, HEIC/HEIF files will be unsupported: %s", exc)


_ORIENTATION_TAG = 0x0112
_TRANSPOSE_FOR_ORIENTATION = {
    2: Image.Transpose.FLIP_LEFT_RIGHT,
    3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_270,
    7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,
}


def _upright(img: Image.Image) -> Image.Image:
    """Apply the EXIF orientation so the pixels are the way up the photo is meant to be seen.

    ImageOps.exif_transpose also re-serializes the EXIF block (to drop the tag), which
    crashes on some perfectly valid values -- e.g. BrightnessValue = -1/0, EXIF's own
    "unknown", which some cameras write. That only happens when the orientation isn't 1,
    so it typically appeared right after this app rotated such a photo. Then we turn the
    pixels ourselves and leave the EXIF bytes as they are (still readable for the date)."""
    try:
        return ImageOps.exif_transpose(img)
    except Exception as exc:  # noqa: BLE001 - only the EXIF rewrite can fail here; pixels are already decoded
        method = _TRANSPOSE_FOR_ORIENTATION.get(img.getexif().get(_ORIENTATION_TAG, 1))
        logger.info("EXIF rewrite failed (%s); applied orientation directly", exc)
        return img.transpose(method) if method is not None else img


# --- RAW files -------------------------------------------------------------------
#
# A RAW file is read through the JPEG preview the camera embeds in it: fast, already
# developed the way the camera showed it, and needs no RAW conversion. Canon CR2
# embeds a full-size one; Sony ARW about 1600 px; some DNGs (e.g. phone panoramas)
# only ~1000 px -- below _RAW_MIN_PREVIEW_EDGE the RAW data is developed at half
# size instead (slower, but sharp enough to judge). The photo's own size and capture
# date come from the RAW file, not from the preview.

_RAW_MIN_PREVIEW_EDGE = 1200
# LibRaw's orientation flag -> how to turn the sensor-oriented preview upright.
_TRANSPOSE_FOR_RAW_FLIP = {3: Image.Transpose.ROTATE_180, 5: Image.Transpose.ROTATE_90, 6: Image.Transpose.ROTATE_270}


def is_raw(path: str | Path) -> bool:
    return Path(path).suffix.lower() in RAW_EXTENSIONS


def _raw_capture_date(source: str | BinaryIO) -> datetime.datetime | None:
    try:
        if isinstance(source, str):
            with open(source, "rb") as f:
                tags = exifread.process_file(f, details=False, stop_tag="DateTimeOriginal")
        else:
            source.seek(0)
            tags = exifread.process_file(source, details=False, stop_tag="DateTimeOriginal")
    except Exception:  # noqa: BLE001 - no readable date is not an error
        return None
    for key in ("EXIF DateTimeOriginal", "EXIF DateTimeDigitized", "Image DateTime"):
        try:
            return datetime.datetime.strptime(str(tags[key]).strip("\x00 ")[:19], "%Y:%m:%d %H:%M:%S")
        except (KeyError, ValueError):
            continue
    return None


def _open_raw(source: str | BinaryIO) -> Image.Image:
    with rawpy.imread(source) as raw:
        flip, width, height = raw.sizes.flip, raw.sizes.width, raw.sizes.height
        image = None
        try:
            thumb = raw.extract_thumb()
            if thumb.format == rawpy.ThumbFormat.JPEG:
                image = Image.open(io.BytesIO(thumb.data))
                image.load()
            else:
                image = Image.fromarray(thumb.data)
        except (rawpy.LibRawNoThumbnailError, rawpy.LibRawUnsupportedThumbnailError):
            pass
        if image is None or max(image.size) < _RAW_MIN_PREVIEW_EDGE:
            # LibRaw turns developed pixels upright itself.
            image = Image.fromarray(raw.postprocess(half_size=True, use_camera_wb=True, output_bps=8))
        elif image.getexif().get(_ORIENTATION_TAG, 1) != 1:
            image = _upright(image)
        elif flip in _TRANSPOSE_FOR_RAW_FLIP:
            image = image.transpose(_TRANSPOSE_FOR_RAW_FLIP[flip])
    if flip in (5, 6):
        width, height = height, width
    image.info["raw_size"] = (width, height)
    image.info["capture_date"] = _raw_capture_date(source)
    return image


def open_image_reduced(path: str, max_edge: int) -> Image.Image:
    """Like open_image_readonly, but a JPEG is decoded at reduced size straight from
    its compressed data (1/2, 1/4 or 1/8, never below max_edge) -- several times
    faster than a full decode when only a smaller copy is needed. A RAW file gives its
    embedded preview, which is small already."""
    if is_raw(path):
        return _open_raw(path)
    img = Image.open(path)
    if img.format == "JPEG":
        # draft() keeps both sides at least as big as asked, so ask for the reduced shape.
        scale = min(1.0, max_edge / max(img.size))
        img.draft("RGB", (max(1, int(img.size[0] * scale)), max(1, int(img.size[1] * scale))))
    img.load()
    return _upright(img)


def open_image_readonly(path: str | BinaryIO, raw: bool | None = None) -> Image.Image:
    """Open and fully decode an image for read-only analysis.

    `path` may also be an in-memory file object (the scanner reads each file's
    bytes once and both hashes and decodes them, to avoid reading it twice); then
    `raw` says whether it holds a RAW file (a path's extension says so by itself).

    Raises on corrupt/unreadable/unsupported files; callers are responsible for
    catching and recording the failure rather than letting it abort a whole scan.
    """
    if raw if raw is not None else (isinstance(path, (str, Path)) and is_raw(path)):
        return _open_raw(str(path) if isinstance(path, Path) else path)
    img = Image.open(path)
    img.load()  # force full decode now so corruption surfaces here, not later
    return _upright(img)
