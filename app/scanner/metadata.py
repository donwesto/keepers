from __future__ import annotations

import datetime
from dataclasses import dataclass

from PIL import ExifTags, Image

_EXIF_IFD = ExifTags.IFD.Exif
_DATETIME_ORIGINAL = ExifTags.Base.DateTimeOriginal  # when the shutter fired (Exif sub-IFD)
_DATETIME_DIGITIZED = ExifTags.Base.DateTimeDigitized
_DATETIME = ExifTags.Base.DateTime  # IFD0: when the file was last written (camera or editor)

_EXIF_DATE_FORMAT = "%Y:%m:%d %H:%M:%S"


@dataclass
class ImageMetadata:
    width: int
    height: int
    capture_date: datetime.datetime | None
    camera: str | None = None  # see camera_of


def extract_metadata(image: Image.Image) -> ImageMetadata:
    # A RAW file's preview carries the RAW's own size and date (see image_io._open_raw).
    width, height = image.info.get("raw_size") or image.size
    capture_date = image.info.get("capture_date") or _extract_capture_date(image)
    return ImageMetadata(width=width, height=height, capture_date=capture_date, camera=camera_of(image))


_MAKE, _MODEL = 0x010F, 0x0110


def camera_of(image: Image.Image) -> str:
    """The camera as "Make Model" ("Canon EOS 600D", not "Canon Canon EOS 600D"), or ""
    without camera data -- screenshots, messenger copies, edited exports. Cameras
    differ a lot in how reliably they record which way up a photo was taken."""
    try:
        exif = image.getexif()
    except Exception:
        return ""
    make = " ".join(str(exif.get(_MAKE, "")).replace("\x00", "").split())
    model = " ".join(str(exif.get(_MODEL, "")).replace("\x00", "").split())
    first = make.split(" ")[0] if make else ""
    if first and model.lower().startswith(first.lower()):
        return model
    return f"{make} {model}".strip()


def _extract_capture_date(image: Image.Image) -> datetime.datetime | None:
    """Cameras put DateTimeOriginal in the Exif sub-IFD, which Pillow's getexif() does
    NOT include at the top level -- it has to be fetched with get_ifd()."""
    try:
        exif = image.getexif()
        sub = exif.get_ifd(_EXIF_IFD) if exif else {}
    except Exception:
        return None
    if not exif:
        return None
    for raw in (sub.get(_DATETIME_ORIGINAL), sub.get(_DATETIME_DIGITIZED), exif.get(_DATETIME_ORIGINAL), exif.get(_DATETIME)):
        parsed = _parse_exif_date(raw)
        if parsed is not None:
            return parsed
    return None


def _parse_exif_date(raw) -> datetime.datetime | None:
    if not raw:
        return None
    try:
        # Some cameras pad with NULs or write "0000:00:00 00:00:00" for "not set".
        return datetime.datetime.strptime(str(raw).strip("\x00 ")[:19], _EXIF_DATE_FORMAT)
    except ValueError:
        return None
