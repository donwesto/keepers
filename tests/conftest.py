from __future__ import annotations

import shutil
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageFilter

from app.config import AppConfig
from app.db.session import init_engine


def _save(array: np.ndarray, path: Path) -> None:
    Image.fromarray(array).convert("RGB").save(path, "JPEG", quality=90)


def make_sharp_image(path: Path, size: int = 600) -> None:
    rng = np.random.default_rng(42)
    arr = rng.integers(0, 255, size=(size, size), dtype=np.uint8)
    _save(arr, path)


def make_blurred_image(path: Path, size: int = 600) -> None:
    rng = np.random.default_rng(42)
    arr = rng.integers(0, 255, size=(size, size), dtype=np.uint8)
    img = Image.fromarray(arr).convert("RGB").filter(ImageFilter.GaussianBlur(radius=10))
    img.save(path, "JPEG", quality=90)


def make_dark_image(path: Path, size: int = 600) -> None:
    rng = np.random.default_rng(1)
    arr = rng.integers(0, 8, size=(size, size), dtype=np.uint8)
    _save(arr, path)


def make_bright_image(path: Path, size: int = 600) -> None:
    rng = np.random.default_rng(2)
    arr = rng.integers(248, 255, size=(size, size), dtype=np.uint8)
    _save(arr, path)


def make_flat_image(path: Path, size: int = 600) -> None:
    rng = np.random.default_rng(3)
    arr = (128 + rng.integers(-1, 2, size=(size, size))).astype(np.uint8)
    _save(arr, path)


def make_normal_image(path: Path, size: int = 600) -> None:
    x = np.linspace(0, 255, size, dtype=np.uint8)
    arr = np.tile(x, (size, 1))
    rng = np.random.default_rng(4)
    noise = rng.integers(-15, 15, size=(size, size))
    arr = np.clip(arr.astype(int) + noise, 0, 255).astype(np.uint8)
    _save(arr, path)


def make_corrupt_file(path: Path) -> None:
    path.write_bytes(b"not a real image, just garbage bytes \x00\x01\x02" * 20)


@pytest.fixture
def source_dir(tmp_path: Path) -> Path:
    d = tmp_path / "source_photos"
    d.mkdir()
    make_sharp_image(d / "sharp.jpg")
    make_blurred_image(d / "blurred.jpg")
    make_dark_image(d / "dark.jpg")
    make_bright_image(d / "bright.jpg")
    make_flat_image(d / "flat.jpg")
    make_normal_image(d / "normal.jpg")
    make_corrupt_file(d / "corrupt.jpg")
    sub = d / "subdir"
    sub.mkdir()
    make_normal_image(sub / "nested.png")
    return d


@pytest.fixture
def app_config(tmp_path: Path) -> AppConfig:
    app_support = tmp_path / "app_support"
    config = AppConfig(app_support_dir=str(app_support))
    config.ensure_dirs()
    init_engine(config.db_path)
    return config


@pytest.fixture
def snapshot_dir():
    """Returns a function that snapshots (relative_path -> sha256) for every file under a dir."""
    import hashlib

    def _snapshot(root: Path) -> dict[str, str]:
        result = {}
        for path in sorted(root.rglob("*")):
            if path.is_file():
                result[str(path.relative_to(root))] = hashlib.sha256(path.read_bytes()).hexdigest()
        return result

    return _snapshot
