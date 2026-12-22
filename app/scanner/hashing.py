"""Read-only hashing utilities: SHA-256 (exact-duplicate detection), a
perceptual hash (informational visual-similarity signal, used from Phase 4 UI) and
colour-independent hashes for black-and-white vs colour versions of a photo.
"""

from __future__ import annotations

import hashlib

import imagehash
import numpy as np
from PIL import Image, ImageOps


def sha256_of_file(path: str, chunk_size: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(chunk_size):
            h.update(chunk)
    return h.hexdigest()


def sha256_of_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def perceptual_hash_of_image(image: Image.Image) -> str:
    return str(imagehash.phash(image))


# --- Black-and-white vs colour versions of the same photo ---------------------
# phash only looks at brightness, but a B&W conversion rarely keeps the colour
# photo's brightness: it mixes the channels (a "red filter" darkens a blue sky) and
# changes the tone curve. So both sides are histogram-equalized (removes the tone
# curve), and a colour photo is hashed per channel too: a channel-mixed B&W version
# is close to one of luminance, red, green or blue.

# A photo is black and white when 99.9% of its pixels are within this distance of
# neutral grey in YCbCr (0-~181). On a real library, B&W photos (JPEG noise, a
# light tone) stayed at or below ~7, while a snowy scene with a small red jacket
# reached 14 and more -- a looser 99% test called that black and white.
GREYSCALE_MAX_CHROMA = 8.0
GREYSCALE_PERCENTILE = 99.9


def colour_signals(image: Image.Image) -> tuple[bool, str]:
    """(is_greyscale, mono_hashes) for an image -- meant for the small cached
    thumbnail. mono_hashes is one hex hash for a B&W photo, and "l,r,g,b" for a
    colour one; compare them with mono_distance()."""
    rgb = image.convert("RGB")
    if image.mode in ("1", "L", "LA", "I", "I;16", "F"):
        greyscale = True
    else:
        ycc = np.asarray(rgb.convert("YCbCr"), dtype=np.float32)
        chroma = np.hypot(ycc[..., 1] - 128.0, ycc[..., 2] - 128.0)
        greyscale = float(np.percentile(chroma, GREYSCALE_PERCENTILE)) <= GREYSCALE_MAX_CHROMA
    channels = [rgb.convert("L")] if greyscale else [rgb.convert("L"), *rgb.split()]
    return greyscale, ",".join(str(imagehash.phash(ImageOps.equalize(c))) for c in channels)


def parse_mono_hashes(value: str | None) -> list[imagehash.ImageHash]:
    return [imagehash.hex_to_hash(h) for h in value.split(",")] if value else []


def mono_distance(a: str | None, b: str | None) -> int | None:
    """Smallest Hamming distance between any of two photos' colour-independent hashes."""
    ha, hb = parse_mono_hashes(a), parse_mono_hashes(b)
    if not (ha and hb):
        return None
    return min(int(x - y) for x in ha for y in hb)
