"""Recursive, read-only discovery of image files under a source root.

This module only ever calls os.walk / Path.stat / open(..., 'rb') for reading.
It never renames, moves, writes to, or deletes anything under the source root.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from app.config import LIBRARY_EXTENSIONS


# macOS packages: shown by Finder as one file, their insides are an app's own (Lightroom's
# originals and 1080p proxies, Photos' masters), not folders a person sorts photos into.
PACKAGE_SUFFIXES = (".app", ".bundle", ".photoslibrary", ".photolibrary", ".migratedphotolibrary",
                    ".aplibrary", ".lrlibrary", ".lrdata")


def is_package(path: str | Path) -> bool:
    """Whether the folder at `path` is a macOS package. Most are known by their
    extension; some have none (Photo Booth's library, named in the system language),
    so a Contents/PkgInfo or Contents/Info.plist inside counts as well."""
    path = Path(path)
    if path.name.lower().endswith(PACKAGE_SUFFIXES):
        return True
    return (path / "Contents" / "PkgInfo").is_file() or (path / "Contents" / "Info.plist").is_file()


@dataclass
class DiscoveredFile:
    path: str
    filename: str
    directory: str
    extension: str
    file_size: int
    filesystem_modified_time: float


def discover_images(root: str, follow_symlinks: bool = False) -> Iterator[DiscoveredFile]:
    """Walk `root` recursively, yielding supported image and video files.

    Tolerates permission errors and unreadable directories by skipping them
    (via os.walk's onerror callback) rather than aborting the whole scan.
    """
    root_path = Path(root).resolve()

    def _on_error(err: OSError) -> None:
        pass  # permission/IO errors on a directory are skipped, not fatal

    for dirpath, dirnames, filenames in os.walk(root_path, onerror=_on_error, followlinks=follow_symlinks):
        current_dir = Path(dirpath)

        if not follow_symlinks:
            # Prevent os.walk from descending into symlinked directories.
            dirnames[:] = [d for d in dirnames if not (current_dir / d).is_symlink()]

        for name in filenames:
            file_path = current_dir / name
            if not follow_symlinks and file_path.is_symlink():
                continue
            ext = file_path.suffix.lower()
            if ext not in LIBRARY_EXTENSIONS:
                continue
            try:
                stat = file_path.stat()
            except OSError:
                continue  # unreadable/vanished file; skip, don't abort the scan
            yield DiscoveredFile(
                path=str(file_path),
                filename=file_path.name,
                directory=str(current_dir),
                extension=ext,
                file_size=stat.st_size,
                filesystem_modified_time=stat.st_mtime,
            )
