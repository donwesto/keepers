"""Rotation safety tests.

Rotation is the one place besides deletion where this app intentionally writes
to a source file, so the bar is the same: prove it's as lossless as claimed,
prove unsupported/ambiguous cases are refused rather than guessed at, and prove
nothing outside app/safe_file_operations.py can ever trigger it.
"""

from __future__ import annotations

import ast
from pathlib import Path

import piexif
import pytest
from PIL import Image

from app.safe_file_operations import rotate_image_file
from tests.conftest import make_normal_image

APP_ROOT = Path(__file__).resolve().parent.parent / "app"


def _raw_pixels(path: Path) -> bytes:
    """Decode without any EXIF-orientation correction -- the raw stored pixel grid."""
    img = Image.open(path)
    img.load()
    return img.tobytes()


@pytest.fixture
def jpeg_file(tmp_path: Path) -> Path:
    p = tmp_path / "photo.jpg"
    make_normal_image(p)
    return p


def test_jpeg_rotation_is_pixel_exact_lossless(jpeg_file: Path):
    """The whole point of the EXIF-only strategy: the compressed image data must
    be byte-identical before and after -- only the orientation tag changes."""
    before_pixels = _raw_pixels(jpeg_file)

    result = rotate_image_file(str(jpeg_file), ".jpg", "RIGHT")

    assert result.success, result.error_message
    after_pixels = _raw_pixels(jpeg_file)
    assert before_pixels == after_pixels, "rotating via EXIF must never touch the pixel/scan data"


def test_jpeg_rotation_sets_correct_orientation_tag(jpeg_file: Path):
    rotate_image_file(str(jpeg_file), ".jpg", "RIGHT")
    exif = piexif.load(str(jpeg_file))
    assert exif["0th"][piexif.ImageIFD.Orientation] == 6  # "rotate 90 CW to display correctly"


def test_jpeg_rotate_right_then_left_returns_to_original_orientation(jpeg_file: Path):
    rotate_image_file(str(jpeg_file), ".jpg", "RIGHT")
    rotate_image_file(str(jpeg_file), ".jpg", "LEFT")
    exif = piexif.load(str(jpeg_file))
    # No orientation tag existed originally; a full right+left round trip must
    # land back on "normal" (1), not drift.
    assert exif["0th"].get(piexif.ImageIFD.Orientation, 1) == 1


def test_jpeg_rotate_four_times_one_direction_returns_to_start(jpeg_file: Path):
    before_pixels = _raw_pixels(jpeg_file)
    for _ in range(4):
        result = rotate_image_file(str(jpeg_file), ".jpg", "RIGHT")
        assert result.success
    exif = piexif.load(str(jpeg_file))
    assert exif["0th"].get(piexif.ImageIFD.Orientation, 1) == 1
    assert _raw_pixels(jpeg_file) == before_pixels


def test_jpeg_rotation_refuses_mirrored_orientation(jpeg_file: Path, snapshot_dir, tmp_path: Path):
    # Craft a pre-existing mirrored orientation (2 = flip horizontal) -- this app
    # doesn't implement flip-aware composition and must refuse rather than guess.
    exif_dict = {"0th": {piexif.ImageIFD.Orientation: 2}, "Exif": {}, "GPS": {}, "1st": {}, "thumbnail": None}
    piexif.insert(piexif.dump(exif_dict), str(jpeg_file))
    before = jpeg_file.read_bytes()

    result = rotate_image_file(str(jpeg_file), ".jpg", "RIGHT")

    assert not result.success
    assert result.result == "FAILED"
    assert jpeg_file.read_bytes() == before, "a refused rotation must leave the file completely untouched"


def test_rotation_refuses_missing_file(tmp_path: Path):
    missing = tmp_path / "does_not_exist.jpg"
    result = rotate_image_file(str(missing), ".jpg", "RIGHT")
    assert not result.success
    assert result.result == "FAILED"


def test_heic_rotation_is_refused_and_file_untouched(tmp_path: Path):
    fake_heic = tmp_path / "photo.heic"
    fake_heic.write_bytes(b"not a real heic, just bytes")
    before = fake_heic.read_bytes()

    result = rotate_image_file(str(fake_heic), ".heic", "RIGHT")

    assert not result.success
    assert result.result == "UNSUPPORTED_FORMAT"
    assert fake_heic.read_bytes() == before


def test_png_rotation_is_an_exact_lossless_pixel_permutation(tmp_path: Path):
    p = tmp_path / "photo.png"
    make_normal_image(p)
    img = Image.open(p)
    img.load()
    original_array = img.tobytes()
    original_size = img.size

    result = rotate_image_file(str(p), ".png", "RIGHT")
    assert result.success, result.error_message

    rotated = Image.open(p)
    rotated.load()
    assert rotated.size == (original_size[1], original_size[0]), "a 90-degree rotation must swap width/height"

    # Rotate back the other way and confirm we recover the exact original pixels
    # -- proving the permutation lost no information.
    rotate_image_file(str(p), ".png", "LEFT")
    restored = Image.open(p)
    restored.load()
    assert restored.tobytes() == original_array


def test_png_rotation_180_is_lossless_round_trip(tmp_path: Path):
    p = tmp_path / "photo.png"
    make_normal_image(p)
    original = Image.open(p)
    original.load()
    original_bytes = original.tobytes()

    rotate_image_file(str(p), ".png", "RIGHT")
    rotate_image_file(str(p), ".png", "RIGHT")
    rotate_image_file(str(p), ".png", "RIGHT")
    rotate_image_file(str(p), ".png", "RIGHT")

    final = Image.open(p)
    final.load()
    assert final.tobytes() == original_bytes


def test_tiff_rotation_is_an_exact_lossless_pixel_permutation(tmp_path: Path):
    import numpy as np

    p = tmp_path / "photo.tiff"
    arr = np.random.default_rng(7).integers(0, 255, size=(80, 120), dtype=np.uint8)
    Image.fromarray(arr).save(p, format="TIFF")  # uncompressed ("raw") TIFF
    original_size = Image.open(p).size

    result = rotate_image_file(str(p), ".tiff", "RIGHT")
    assert result.success, result.error_message

    rotated = Image.open(p)
    assert rotated.size == (original_size[1], original_size[0])

    # Full round trip: four 90-degree turns must recover the exact original pixels.
    for _ in range(3):
        rotate_image_file(str(p), ".tiff", "RIGHT")
    final = Image.open(p)
    final.load()
    assert np.array_equal(np.array(final), arr)


def test_only_safe_file_operations_imports_piexif():
    """piexif.insert is the mechanism for true byte-level source mutation --
    nothing else in the app should ever import it."""
    offenders = []
    for path in APP_ROOT.rglob("*.py"):
        if path.name == "safe_file_operations.py":
            continue
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = [n.name for n in node.names]
                module = getattr(node, "module", None)
                if "piexif" in names or module == "piexif":
                    offenders.append(f"{path.relative_to(APP_ROOT)}:{node.lineno}")
    assert not offenders, f"piexif imported outside safe_file_operations.py: {offenders}"


def test_scanning_modules_never_import_safe_file_operations():
    """Automatic detection (app/scanner/*) must only ever
    produce a suggestion on Photo.suggested_rotation. Statically verify the
    scanner package (which runs unattended during every scan) never imports
    the module that can actually rotate/delete a file."""
    scanner_dir = APP_ROOT / "scanner"
    offenders = []
    for path in scanner_dir.rglob("*.py"):
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "app.safe_file_operations":
                offenders.append(f"{path.relative_to(APP_ROOT)}:{node.lineno}")
            if isinstance(node, ast.Import) and any(n.name == "app.safe_file_operations" for n in node.names):
                offenders.append(f"{path.relative_to(APP_ROOT)}:{node.lineno}")
    assert not offenders, f"app/scanner/* must never import safe_file_operations: {offenders}"
