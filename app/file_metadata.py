"""Photo metadata the user can edit, like Lightroom's metadata panel -- reading, and
turning an edit into ExifTool arguments. Writing happens only in
app/safe_file_operations.write_metadata.

Fields: title, caption, keywords, creator, copyright, sublocation, city, state,
country, capture time, GPS. Camera, lens and exposure are shown read-only.

Where they live, as Lightroom does it: embedded in JPEG, TIFF, DNG, PNG, HEIC and
WebP files; for proprietary RAW files (CR2, ARW, NEF, ...) in an .xmp sidecar next
to the file (same name, .xmp), which this app creates when needed -- RAW files are
never written to. ExifTool's MWG tags keep EXIF, IPTC and XMP consistent.
"""

from __future__ import annotations

import datetime
import json
import os
import shutil
import subprocess
from pathlib import Path

from app.config import RAW_EXTENSIONS

EMBED_EXTENSIONS = {".jpg", ".jpeg", ".tif", ".tiff", ".dng", ".png", ".heic", ".heif", ".webp"}
TEXT_FIELDS = ("title", "caption", "creator", "copyright", "sublocation", "city", "state", "country")
FIELDS = TEXT_FIELDS + ("keywords", "capture_time", "gps")

# field -> (tags to write, tag to read)
_TEXT_TAGS = {
    "title": (("XMP-dc:Title", "IPTC:ObjectName"), "Title"),
    "caption": (("MWG:Description",), "Description"),
    "creator": (("MWG:Creator",), "Creator"),
    "copyright": (("MWG:Copyright",), "Copyright"),
    "sublocation": (("MWG:Location",), "Location"),
    "city": (("MWG:City",), "City"),
    "state": (("MWG:State",), "State"),
    "country": (("MWG:Country",), "Country"),
}
_READ_ARGS = ["-j", "-n", "-use", "MWG", "-XMP-dc:Title", "-IPTC:ObjectName", "-MWG:Description", "-MWG:Creator",
              "-MWG:Copyright", "-MWG:Location", "-MWG:City", "-MWG:State", "-MWG:Country", "-MWG:Keywords",
              "-MWG:DateTimeOriginal", "-GPSLatitude", "-GPSLongitude", "-Make", "-Model", "-LensModel",
              "-ExposureTime", "-FNumber", "-ISO", "-FocalLength"]
EXIF_DATE = "%Y:%m:%d %H:%M:%S"


class MetadataUnavailable(RuntimeError):
    pass


def exiftool_path() -> str:
    path = shutil.which("exiftool") or next((p for p in ("/opt/homebrew/bin/exiftool", "/usr/local/bin/exiftool")
                                             if os.path.exists(p)), None)
    if path is None:
        raise MetadataUnavailable("Editing metadata needs ExifTool: brew install exiftool")
    return path


def is_raw_needing_sidecar(path: str) -> bool:
    ext = Path(path).suffix.lower()
    return ext in RAW_EXTENSIONS and ext not in EMBED_EXTENSIONS  # DNG takes embedded metadata


def target_for(path: str) -> tuple[str, str] | None:
    """(file the metadata goes into, "embedded" | "sidecar"), or None if unsupported."""
    ext = Path(path).suffix.lower()
    if is_raw_needing_sidecar(path):
        return str(Path(path).with_suffix(".xmp")), "sidecar"
    if ext in EMBED_EXTENSIONS:
        return path, "embedded"
    return None


def _as_list(value) -> list[str]:
    if value in (None, ""):
        return []
    return [str(v) for v in value] if isinstance(value, list) else [str(value)]


def _parse_date(value) -> str | None:
    if not value:
        return None
    try:
        return datetime.datetime.strptime(str(value)[:19], EXIF_DATE).isoformat()
    except ValueError:
        return None


def normalize(raw: dict) -> dict:
    """ExifTool's JSON for one file -> our fields (+ read-only camera info)."""
    out = {"title": str(raw.get("Title") or raw.get("ObjectName") or "")}
    for field, (_tags, read_tag) in _TEXT_TAGS.items():
        if field != "title":
            out[field] = str(raw.get(read_tag) or "")
    out["keywords"] = _as_list(raw.get("Keywords"))
    out["capture_time"] = _parse_date(raw.get("DateTimeOriginal"))
    lat, lon = raw.get("GPSLatitude"), raw.get("GPSLongitude")
    out["gps"] = [float(lat), float(lon)] if isinstance(lat, (int, float)) and isinstance(lon, (int, float)) else None
    out["camera"] = {k: raw.get(k) for k in ("Make", "Model", "LensModel", "ExposureTime", "FNumber", "ISO", "FocalLength")
                     if raw.get(k) not in (None, "")}
    return out


def read(paths: list[str]) -> dict[str, dict]:
    """Raw ExifTool values per existing file (read-only)."""
    existing = [p for p in paths if os.path.exists(p)]
    if not existing:
        return {}
    result = subprocess.run([exiftool_path(), "-charset", "filename=utf8", *_READ_ARGS, *existing],
                            capture_output=True, text=True, timeout=120)
    try:
        rows = json.loads(result.stdout or "[]")
    except ValueError:
        rows = []
    return {row["SourceFile"]: row for row in rows}


def read_photo(path: str) -> dict:
    """A photo's metadata as the user sees it: for a RAW file its own values, with the
    sidecar's on top."""
    target = target_for(path)
    paths = [path] + ([target[0]] if target and target[1] == "sidecar" else [])
    raws = read(paths)
    merged = dict(raws.get(path, {}))
    if len(paths) > 1:
        merged.update({k: v for k, v in raws.get(paths[1], {}).items() if k != "SourceFile"})
    return normalize(merged)


def args_for(change: dict, current: dict, kind: str) -> list[str]:
    """ExifTool arguments for one file. `change` holds only fields to change:
    text fields (str, "" clears), keywords (list: replace), keywords_add / keywords_remove,
    capture_time (ISO string), capture_shift_minutes (int), gps ([lat, lon] or None)."""
    args: list[str] = []
    for field in TEXT_FIELDS:
        if field in change:
            value = " ".join(str(change[field] or "").split())  # one line: argument files are line-based
            args += [f"-{tag}={value}" for tag in _TEXT_TAGS[field][0]]
    if "keywords" in change:
        words = [w for w in (" ".join(str(k).split()) for k in change["keywords"]) if w]
        args += [f"-MWG:Keywords={w}" for w in words] or ["-MWG:Keywords="]
    for word in change.get("keywords_remove") or []:
        args.append(f"-MWG:Keywords-={' '.join(str(word).split())}")
    for word in change.get("keywords_add") or []:
        word = " ".join(str(word).split())
        if word:
            args += [f"-MWG:Keywords-={word}", f"-MWG:Keywords+={word}"]  # no duplicates
    new_time = None
    if change.get("capture_time"):
        new_time = datetime.datetime.fromisoformat(change["capture_time"])
    elif change.get("capture_shift_minutes"):
        if current.get("capture_time"):
            new_time = datetime.datetime.fromisoformat(current["capture_time"]) + datetime.timedelta(
                minutes=int(change["capture_shift_minutes"]))
    if new_time is not None:
        stamp = new_time.strftime(EXIF_DATE)
        args += [f"-MWG:DateTimeOriginal={stamp}", f"-MWG:CreateDate={stamp}"]
    if "gps" in change:
        if change["gps"]:
            lat, lon = (float(v) for v in change["gps"])
            args += [f"-GPSLatitude*={lat}", f"-GPSLongitude*={lon}"]
        else:
            args += ["-GPSLatitude*=", "-GPSLongitude*="]
    return args


def restore_change(before: dict, change: dict) -> dict:
    """The change that puts back what `before` had, for every field `change` touched."""
    restore: dict = {}
    for field in TEXT_FIELDS:
        if field in change:
            restore[field] = before.get(field) or ""
    if any(k in change for k in ("keywords", "keywords_add", "keywords_remove")):
        restore["keywords"] = before.get("keywords") or []
    if change.get("capture_time") or change.get("capture_shift_minutes"):
        if before.get("capture_time"):
            restore["capture_time"] = before["capture_time"]
    if "gps" in change:
        restore["gps"] = before.get("gps")
    return restore
