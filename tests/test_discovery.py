from __future__ import annotations

from pathlib import Path

from app.scanner.discovery import discover_images


def test_discovers_supported_extensions_recursively(source_dir: Path):
    found = {Path(f.path).name for f in discover_images(str(source_dir))}
    assert "sharp.jpg" in found
    assert "nested.png" in found  # found inside subdir/
    assert "corrupt.jpg" in found  # discovery doesn't validate content, just extension


def test_ignores_unsupported_extensions(source_dir: Path):
    (source_dir / "notes.txt").write_text("hello")
    (source_dir / "clip.avi").write_bytes(b"\x00")
    (source_dir / "video.mov").write_bytes(b"\x00")
    found = {Path(f.path).name for f in discover_images(str(source_dir))}
    assert "notes.txt" not in found
    assert "clip.avi" not in found
    assert "video.mov" in found  # MOV/MP4 are listed in the library (as videos)


def test_does_not_follow_symlinked_directories_by_default(source_dir: Path, tmp_path: Path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "should_not_appear.jpg").write_bytes(b"fake")
    link = source_dir / "linked_outside"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        return  # symlink creation not permitted in this environment; skip

    found = {Path(f.path).name for f in discover_images(str(source_dir))}
    assert "should_not_appear.jpg" not in found


def test_tolerates_unreadable_file(source_dir: Path):
    # A corrupt file should still be *discovered* (extension-based); only decoding fails later.
    files = list(discover_images(str(source_dir)))
    assert len(files) >= 7
