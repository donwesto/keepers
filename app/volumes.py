"""Is the drive a path lives on plugged in? Read-only helpers shared by the scanner
(duplicate detection) and the API, so neither needs the other's modules."""

from __future__ import annotations

import os
from pathlib import Path


def volume_root(path: str) -> str | None:
    """The mount point a path depends on, for external disks (/Volumes/<name>);
    None for the startup disk, which is always there."""
    parts = Path(path).parts
    if len(parts) >= 3 and parts[0] == "/" and parts[1] == "Volumes":
        return str(Path("/", "Volumes", parts[2]))
    return None


def volume_connected(path: str) -> bool:
    root = volume_root(path)
    # ismount, not exists: macOS can leave an empty /Volumes/<name> folder behind.
    return root is None or os.path.ismount(root)


def connected_sources(source_directories: list[str]) -> list[str]:
    """The source folders that can be reached right now (their drive is plugged in)."""
    return [d for d in source_directories if volume_connected(d) and os.path.isdir(d)]
