"""Thumbnail generation and the large view.

Thumbnails are written ONLY into the app's own cache directory
(app-support/thumbnails/), never beside the source file. They are fully derived from
source images plus their sha256, so they can be safely deleted and regenerated.
The large view is not stored at all (see preview_jpeg below).

The source image is only ever opened for reading. EXIF orientation is applied
before resizing (app.scanner.image_io does this), so a photo that has been
rotated -- by an EXIF tag or by physically rotated pixels -- always comes out
the right way up.
"""

from __future__ import annotations

import io
import os
import threading
from collections import OrderedDict
from pathlib import Path

from PIL import Image

from app.scanner.image_io import open_image_readonly


def thumbnail_path_for(thumbnails_dir: Path, sha256: str) -> Path:
    return thumbnails_dir / f"{sha256}.jpg"


def preview_path_for(previews_dir: Path, sha256: str) -> Path:
    return previews_dir / f"{sha256}.jpg"


def generate_thumbnail(image: Image.Image, thumbnails_dir: Path, sha256: str, max_edge: int) -> Path:
    """Create (or overwrite) the cached thumbnail for this image's content hash.

    `image` should already have EXIF orientation applied (app.scanner.image_io does this).
    """
    thumbnails_dir.mkdir(parents=True, exist_ok=True)
    out_path = thumbnail_path_for(thumbnails_dir, sha256)

    thumb = image.convert("RGB") if image.mode not in ("RGB", "L") else image.copy()
    thumb.thumbnail((max_edge, max_edge), Image.LANCZOS)
    thumb.save(out_path, "JPEG", quality=85, optimize=True)
    return out_path


# Decoding a full-size photo can take 100+ MB of RAM. Holding the arrow key in the
# large view fires one preview request per photo, so cap how many decode at once
# (spec section 22: don't exhaust memory) instead of letting the whole thread pool
# decode simultaneously.
_PREVIEW_SLOTS = threading.BoundedSemaphore(4)

# The large view is not stored anywhere. It is rendered from the original when a photo is
# opened, and the last few stay in memory so stepping back and forth, and the pictures
# next to the current one, don't read the original (maybe on a slow drive) again. The
# browser keeps the ones it has seen as well (see _cache_headers in routes_photos).
_MEMORY_BUDGET = 96 * 1024 * 1024
_memory: "OrderedDict[tuple[str, int], bytes]" = OrderedDict()
_memory_bytes = 0
_memory_lock = threading.Lock()


def preview_image(source_path: str, max_edge: int) -> Image.Image:
    """The photo, upright, at most max_edge on its longest side, in memory only.
    Raises if the source can't be decoded (corrupt file, drive unplugged, ...); the
    caller decides how to report that."""
    with _PREVIEW_SLOTS:
        image = open_image_readonly(source_path)
        preview = image.convert("RGB") if image.mode not in ("RGB", "L") else image
        preview.thumbnail((max_edge, max_edge), Image.LANCZOS)
        return preview


def preview_jpeg(source_path: str, sha256: str, max_edge: int) -> bytes:
    """The large view as JPEG bytes, from memory when it was rendered recently."""
    global _memory_bytes
    if not os.path.exists(source_path):  # a remembered view must not outlive its file / drive
        raise FileNotFoundError(source_path)
    key = (sha256, max_edge)
    with _memory_lock:
        if key in _memory:
            _memory.move_to_end(key)
            return _memory[key]
    buffer = io.BytesIO()
    preview_image(source_path, max_edge).save(buffer, "JPEG", quality=90)
    data = buffer.getvalue()
    with _memory_lock:
        if key not in _memory:
            _memory[key] = data
            _memory_bytes += len(data)
        while _memory_bytes > _MEMORY_BUDGET and len(_memory) > 1:
            _, dropped = _memory.popitem(last=False)
            _memory_bytes -= len(dropped)
    return data
