"""The ONLY module in this application permitted to mutate a source photo file.

Every other module in app/ is read-only with respect to files under a user's
configured source directories: it may open, hash, decode, and stat them, but it
must never rename, move, overwrite, or delete them.

This module provides exactly four such operations, each only ever invoked from an
explicit, individually-authorized user action -- never from scanning, analysis,
or any background process:

1. move_file_to_trash() -- moves a confirmed file to the macOS Trash. No
   permanent-delete fallback exists anywhere in this codebase (spec section 19);
   if Trash fails, the caller must surface the failure, never unlink instead.

2. rotate_image_file() -- applies a real, physical 90-degree rotation to the
   file on disk. This is the one place in the app that intentionally rewrites
   original pixel/metadata bytes, and it is done as losslessly as each format
   allows:
     - JPEG: only the EXIF Orientation tag is patched (via piexif, at the byte
       level) -- the compressed image data is never touched, so this is exactly
       as lossless as it's possible to be.
     - PNG / WebP / TIFF: no reliable byte-level, tag-only path for these in
       the libraries available here (Pillow's TIFF tag-rewrite path was tried
       and rejected -- it corrupted pixel data in testing), so the pixels are
       physically permuted instead (an exact 90-degree transpose -- no
       resampling/interpolation is possible or needed for a right-angle
       rotation) and re-saved lossless.
     - HEIC/HEIF and anything else: refused outright (UNSUPPORTED_FORMAT).
       Rather than risk a lossy re-encode this codebase can't verify, these
       photos simply aren't rotated by this app.
   Every write goes to a temp file in the same directory first, then an atomic
   os.replace() swaps it into place, so an interruption mid-write can never
   leave a half-written/corrupted original behind.

3. rename_file() -- renames a file within its folder (photos and their .xmp
   sidecars, from the user's confirmed rename). Never moves a file to another
   folder and never replaces an existing file.

4. write_metadata() -- writes the user's confirmed metadata edits (title, caption,
   keywords, ..., see app/file_metadata.py) with ExifTool: into JPEG/TIFF/DNG/...
   files, or into an .xmp sidecar next to a RAW file (created if missing; RAW files
   themselves are never written). ExifTool rewrites only the metadata, never the
   image data, via a temporary file. Only an allowlist of tags can be written --
   ExifTool could otherwise also rename or move files (FileName/Directory tags).

It also holds the one deletion that is NOT about a source file:

5. remove_cached_image() -- deletes one of this app's own cached thumbnails or
   previews (used by "Sync library" once no library entry needs it any more). It
   refuses any path outside the cache directories it is handed, so it can never
   reach a photo.

And the one write that creates a file in a photo folder:

6. save_new_file() -- puts a picture the app made (a still from a video) next to the
   video it came from, on the user's click on Save. Always a new file: a name that is
   taken gets " 2", " 3", ... added, so nothing is ever replaced.

And the ones that copy photos out, for the viewer's Export:

7. make_new_folder() / copy_to_new_file() -- a new folder, and copies of photos in it.
   The original is only read. A copy is written under a temporary name and gets its final
   one when it is complete, never the name of a file that exists.

Do not import `os.remove`, `os.unlink`, or `shutil.rmtree` anywhere else in this
codebase, and do not import `piexif` anywhere else either. tests/test_deletion_safety.py
and tests/test_rotation.py enforce this by scanning the source tree.
"""

from __future__ import annotations

import logging
import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

import piexif
from PIL import Image
from send2trash import send2trash

from app.config import RAW_EXTENSIONS
from app.scanner.hashing import sha256_of_file

destructive_logger = logging.getLogger("keepers.destructive")

JPEG_EXTENSIONS = {".jpg", ".jpeg"}
# PNG/WebP/TIFF: rotated by physically permuting pixels (exact 90-degree
# transpose, no resampling) and re-saving lossless. Pillow's TIFF tag-writing
# path (tiffinfo=) was tried for an EXIF-style orientation-tag-only rotation
# and rejected: it silently corrupted pixel data in testing, so TIFF gets the
# same safe physical-rotation treatment as PNG/WebP instead of a byte-patch.
PIXEL_ROTATE_EXTENSIONS = {".png", ".webp", ".tif", ".tiff"}
UNSUPPORTED_ROTATE_EXTENSIONS = {".heic", ".heif"}

# The four EXIF/TIFF orientation values this app is willing to reason about --
# pure 0/90/180/270 rotations, no mirroring. Real cameras only ever write these
# four for their own captures. A photo carrying a mirrored value (2, 4, 5, 7) is
# refused rather than guessed at (see _compose_orientation).
_ORIENTATION_TO_CW_STEPS = {1: 0, 6: 1, 3: 2, 8: 3}
_CW_STEPS_TO_ORIENTATION = {0: 1, 1: 6, 2: 3, 3: 8}
_MIRRORED_ORIENTATIONS = {2, 4, 5, 7}


@dataclass
class TrashMoveResult:
    success: bool
    error_message: str | None = None


def remove_cached_image(path: Path, cache_dirs: tuple[Path, ...]) -> int:
    """Delete one of this app's cached thumbnail/preview JPEGs; returns the bytes
    freed (0 if it was already gone). Raises ValueError for anything that isn't a
    .jpg directly inside one of `cache_dirs` -- never a source photo."""
    resolved = Path(path).resolve()
    if resolved.suffix.lower() != ".jpg" or not any(resolved.parent == Path(d).resolve() for d in cache_dirs):
        raise ValueError(f"Refusing to remove {path}: not a cached image of this app")
    try:
        size = resolved.stat().st_size
        resolved.unlink()
    except FileNotFoundError:
        return 0
    return size


def remove_app_data_file(path: Path, data_root: Path, source_roots: tuple[str, ...] = ()) -> bool:
    """Delete one file of this app's own data (its data folder, a backup mirror of it,
    or a partial copy made while moving it); True if it was there. Used only by
    app/storage.py. Raises ValueError unless the file lies inside `data_root`, and for
    anything inside (or containing) one of the user's photo folders -- never a source
    photo."""
    root = Path(data_root).resolve()
    target = Path(path).parent.resolve() / Path(path).name
    if root not in target.parents:
        raise ValueError(f"Refusing to remove {path}: not inside {data_root}")
    for source in source_roots:
        source_root = Path(source).resolve()
        if target == source_root or source_root in target.parents or root == source_root or root in source_root.parents:
            raise ValueError(f"Refusing to remove {path}: {data_root} overlaps the photo folder {source}")
    try:
        target.unlink()
    except FileNotFoundError:
        return False
    return True


def rename_app_data_folder(old: Path, new: Path) -> None:
    """Give this app's own data folder a new name (once, when the app was renamed; used
    only by app/legacy_name.py). Both must be in the same folder, and `new` must not
    exist yet: nothing is ever overwritten or merged."""
    old, new = Path(old), Path(new)
    if old.parent.resolve() != new.parent.resolve():
        raise ValueError(f"Refusing to rename {old} to {new}: not in the same folder")
    if new.exists():
        raise ValueError(f"Refusing to rename {old}: {new} already exists")
    os.rename(old, new)
    destructive_logger.info("Renamed the app's data folder %s to %s", old, new)


def move_file_to_trash(path: str) -> TrashMoveResult:
    """Moves a single file to the system Trash. Read-only up to the point of the
    actual move: callers are responsible for verifying `path` corresponds to a
    known, confirmed database record and lies within a configured source root
    *before* calling this.
    """
    target = Path(path)
    destructive_logger.info("Deletion requested: moving to Trash: %s", target)

    if not target.exists():
        msg = f"File no longer exists at expected path: {target}"
        destructive_logger.warning("Deletion failed: %s", msg)
        return TrashMoveResult(success=False, error_message=msg)
    if not target.is_file():
        msg = f"Target is not a regular file: {target}"
        destructive_logger.warning("Deletion failed: %s", msg)
        return TrashMoveResult(success=False, error_message=msg)

    try:
        send2trash(str(target))
    except Exception as exc:  # noqa: BLE001 - any Trash failure must be reported, never swallowed into a hard delete
        destructive_logger.error("Deletion failed for %s: %s", target, exc)
        return TrashMoveResult(success=False, error_message=str(exc))

    destructive_logger.info("Deletion succeeded: moved to Trash: %s", target)
    return TrashMoveResult(success=True)


class UnsupportedOrientationError(ValueError):
    """The file's existing orientation isn't one this app knows how to safely
    compose a new rotation from (see _MIRRORED_ORIENTATIONS)."""


@dataclass
class RotateResult:
    success: bool
    result: str  # SUCCESS | FAILED | UNSUPPORTED_FORMAT
    error_message: str | None = None
    old_sha256: str | None = None
    new_sha256: str | None = None


def _compose_orientation(current: int, direction: str) -> int:
    if current in _MIRRORED_ORIENTATIONS:
        raise UnsupportedOrientationError(
            f"Existing orientation {current} is mirrored; refusing to guess a safe rotation"
        )
    steps = _ORIENTATION_TO_CW_STEPS.get(current, 0)  # unknown/invalid values treated as "normal"
    delta = 1 if direction == "RIGHT" else -1
    new_steps = (steps + delta) % 4
    return _CW_STEPS_TO_ORIENTATION[new_steps]


def _atomic_replace_via(path: Path, writer) -> None:
    """Writes to a temp file in the same directory (so the final os.replace() is
    an atomic same-filesystem rename), then swaps it into place. `writer` is
    called with the temp path and must create that file."""
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        writer(tmp_path)
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink()


def _rotate_jpeg(path: Path, direction: str) -> None:
    try:
        exif_dict = piexif.load(str(path))
    except Exception:
        exif_dict = {"0th": {}, "Exif": {}, "GPS": {}, "1st": {}, "thumbnail": None}

    current = exif_dict.get("0th", {}).get(piexif.ImageIFD.Orientation, 1)
    new_orientation = _compose_orientation(current, direction)
    exif_dict.setdefault("0th", {})[piexif.ImageIFD.Orientation] = new_orientation
    exif_bytes = piexif.dump(exif_dict)

    def writer(tmp_path: Path) -> None:
        piexif.insert(exif_bytes, str(path), new_file=str(tmp_path))

    _atomic_replace_via(path, writer)


def _rotate_pixels(path: Path, direction: str, save_format: str) -> None:
    image = Image.open(path)
    image.load()
    transpose = Image.Transpose.ROTATE_270 if direction == "RIGHT" else Image.Transpose.ROTATE_90
    rotated = image.transpose(transpose)

    # The pixels are now physically correct; any stale orientation tag carried
    # over from the source would cause a double-rotation in EXIF-aware viewers.
    exif = rotated.getexif()
    if 274 in exif:
        exif[274] = 1

    def writer(tmp_path: Path) -> None:
        save_kwargs = {"exif": exif} if len(exif) else {}
        if save_format == "WEBP":
            rotated.save(tmp_path, format="WEBP", lossless=True, quality=100, **save_kwargs)
        else:
            rotated.save(tmp_path, format=save_format, **save_kwargs)

    _atomic_replace_via(path, writer)


@dataclass
class RenameResult:
    success: bool
    error_message: str | None = None


def rename_file(old_path: str, new_path: str) -> RenameResult:
    """Renames one file in place. Callers check that it's a known photo (or its
    sidecar) inside a configured source root and that the user confirmed this name.
    Refuses another folder, a missing source, and any existing target -- except the
    file itself (a change of upper/lower case only, on macOS's case-insensitive disks)."""
    old, new = Path(old_path), Path(new_path)
    destructive_logger.info("Rename requested: %s -> %s", old, new.name)
    if old.parent != new.parent:
        msg = "A rename may not move a file to another folder"
    elif not old.is_file():
        msg = f"File no longer exists at expected path: {old}"
    elif new.exists() and not (old.name.lower() == new.name.lower() and os.path.samefile(old, new)):
        msg = f"A file named {new.name} already exists"
    else:
        try:
            os.rename(old, new)
        except OSError as exc:
            msg = f"Couldn't rename: {exc}"
        else:
            destructive_logger.info("Rename succeeded: %s -> %s", old, new.name)
            return RenameResult(success=True)
    destructive_logger.warning("Rename failed for %s: %s", old, msg)
    return RenameResult(success=False, error_message=msg)


# Every tag write_metadata may set (prefix of the argument up to and including "=").
_METADATA_TAGS = (
    "-XMP-dc:Title=", "-IPTC:ObjectName=", "-MWG:Description=", "-MWG:Creator=", "-MWG:Copyright=",
    "-MWG:Location=", "-MWG:City=", "-MWG:State=", "-MWG:Country=",
    "-MWG:Keywords=", "-MWG:Keywords+=", "-MWG:Keywords-=",
    "-MWG:DateTimeOriginal=", "-MWG:CreateDate=", "-GPSLatitude*=", "-GPSLongitude*=",
)


@dataclass
class MetadataWriteResult:
    path: str
    success: bool
    changed: bool = False
    created: bool = False
    error_message: str | None = None


def _metadata_job_problem(target: Path, args: list[str]) -> str | None:
    for arg in args:
        if "\n" in arg or "\r" in arg or not any(arg.startswith(prefix) for prefix in _METADATA_TAGS):
            return f"Refusing metadata argument {arg[:60]!r}"
    if target.is_file():
        return None
    # A missing file may only be an .xmp sidecar for a RAW file right next to it.
    if target.suffix.lower() == ".xmp" and target.parent.is_dir():
        if any(p.stem == target.stem and p.suffix.lower() in RAW_EXTENSIONS for p in target.parent.iterdir()):
            return None
    return f"File no longer exists at expected path: {target}"


def write_metadata(jobs: list[tuple[str, list[str]]], exiftool: str) -> list[MetadataWriteResult]:
    """Writes each job's tags into its file, all in one ExifTool run. Callers check
    that every file belongs to a known photo inside a source root and that the user
    confirmed the edit."""
    results: dict[int, MetadataWriteResult] = {}
    lines: list[str] = []
    executed: list[int] = []
    for index, (path, args) in enumerate(jobs):
        target = Path(path)
        problem = _metadata_job_problem(target, args)
        if problem:
            destructive_logger.warning("Metadata write refused for %s: %s", target, problem)
            results[index] = MetadataWriteResult(path, success=False, error_message=problem)
            continue
        destructive_logger.info("Metadata write requested: %s (%s)", target, ", ".join(a.split("=")[0] for a in args))
        lines += [*args, "-echo3", f"@@DONE {index}", str(target), "-execute"]
        executed.append(index)
    if executed:
        with tempfile.TemporaryDirectory() as tmp:
            argfile = Path(tmp) / "args.txt"
            argfile.write_text("\n".join(lines) + "\n", encoding="utf-8")
            try:
                output = subprocess.run(
                    [exiftool, "-charset", "filename=utf8", "-@", str(argfile),
                     "-common_args", "-overwrite_original_in_place", "-P", "-use", "MWG"],
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=1800,
                ).stdout
            except (OSError, subprocess.SubprocessError) as exc:
                output = f"ExifTool failed: {exc}"
        # Each file's report comes before its "@@DONE <index>" marker.
        reports = output.split("@@DONE ")
        for position, index in enumerate(executed):
            text = reports[position] if position < len(reports) else ""
            if position:
                text = text.partition("\n")[2]  # drop the previous marker's index
            path = jobs[index][0]
            created = "1 image files created" in text
            changed = created or "1 image files updated" in text
            ok = changed or "1 image files unchanged" in text
            error = None if ok else (" ".join(l.strip() for l in text.splitlines() if l.strip()) or "ExifTool reported nothing")
            if ok:
                destructive_logger.info("Metadata write %s: %s", "succeeded" if changed else "made no change", path)
            else:
                destructive_logger.warning("Metadata write failed for %s: %s", path, error)
            results[index] = MetadataWriteResult(path, success=ok, changed=changed, created=created, error_message=error)
    return [results[i] for i in range(len(jobs))]


def rotate_image_file(path: str, extension: str, direction: str) -> RotateResult:
    """Applies a real 90-degree rotation to a single file, as losslessly as the
    format allows (see module docstring). `direction` is "LEFT" (counter-
    clockwise) or "RIGHT" (clockwise). Callers are responsible for verifying
    `path` corresponds to a known, confirmed database record within a
    configured source root *before* calling this.
    """
    if direction not in ("LEFT", "RIGHT"):
        return RotateResult(success=False, result="FAILED", error_message=f"Invalid direction: {direction}")

    target = Path(path)
    destructive_logger.info("Rotation requested (%s): %s", direction, target)

    if not target.exists() or not target.is_file():
        msg = f"File no longer exists at expected path: {target}"
        destructive_logger.warning("Rotation failed: %s", msg)
        return RotateResult(success=False, result="FAILED", error_message=msg)

    ext = extension.lower()
    if ext in RAW_EXTENSIONS:
        msg = "RAW files are never written to; rotating them isn't supported"
        destructive_logger.info("Rotation skipped (RAW file): %s", target)
        return RotateResult(success=False, result="UNSUPPORTED_FORMAT", error_message=msg)
    if ext in UNSUPPORTED_ROTATE_EXTENSIONS:
        msg = f"{ext} cannot be safely rotated without risking a lossy re-encode; not supported"
        destructive_logger.info("Rotation skipped (unsupported format): %s", target)
        return RotateResult(success=False, result="UNSUPPORTED_FORMAT", error_message=msg)
    if ext not in JPEG_EXTENSIONS | PIXEL_ROTATE_EXTENSIONS:
        msg = f"Unrecognized/unsupported extension for rotation: {ext}"
        destructive_logger.info("Rotation skipped (unsupported format): %s", target)
        return RotateResult(success=False, result="UNSUPPORTED_FORMAT", error_message=msg)

    old_sha256 = sha256_of_file(str(target))
    try:
        if ext in JPEG_EXTENSIONS:
            _rotate_jpeg(target, direction)
        elif ext == ".png":
            _rotate_pixels(target, direction, "PNG")
        elif ext == ".webp":
            _rotate_pixels(target, direction, "WEBP")
        else:
            _rotate_pixels(target, direction, "TIFF")
    except UnsupportedOrientationError as exc:
        destructive_logger.warning("Rotation failed for %s: %s", target, exc)
        return RotateResult(success=False, result="FAILED", error_message=str(exc), old_sha256=old_sha256)
    except Exception as exc:  # noqa: BLE001 - any failure must be reported, original must be left untouched
        destructive_logger.error("Rotation failed for %s: %s", target, exc)
        return RotateResult(success=False, result="FAILED", error_message=str(exc), old_sha256=old_sha256)

    new_sha256 = sha256_of_file(str(target))
    destructive_logger.info("Rotation succeeded (%s): %s", direction, target)
    return RotateResult(success=True, result="SUCCESS", old_sha256=old_sha256, new_sha256=new_sha256)


@dataclass
class SaveResult:
    success: bool
    path: str | None = None
    error_message: str | None = None


def save_new_file(data_path: Path, folder: Path, stem: str, suffix: str) -> SaveResult:
    """Copies a file the app made into `folder` as `stem + suffix`, or `stem 2 + suffix`
    and so on if that name is taken. Never replaces or changes an existing file: the
    name is claimed with O_EXCL, and only a file this call created is removed again
    when writing it fails."""
    folder = Path(folder)
    destructive_logger.info("Save requested: %s into %s", Path(data_path).name, folder)
    if not folder.is_dir():
        return SaveResult(False, error_message=f"The folder isn't there (any more): {folder}")
    try:
        data = Path(data_path).read_bytes()
    except OSError as exc:
        return SaveResult(False, error_message=f"Couldn't read the picture to save: {exc}")
    for n in range(1, 1000):
        target = folder / (f"{stem}{suffix}" if n == 1 else f"{stem} {n}{suffix}")
        try:
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        except FileExistsError:
            continue
        except OSError as exc:
            destructive_logger.warning("Save failed in %s: %s", folder, exc)
            return SaveResult(False, error_message=f"Couldn't save in {folder}: {exc}")
        try:
            with os.fdopen(fd, "wb") as out:
                out.write(data)
                out.flush()
                os.fsync(out.fileno())
        except OSError as exc:
            os.unlink(target)  # the half-written file this call just created, nothing else
            destructive_logger.warning("Save failed for %s: %s", target, exc)
            return SaveResult(False, error_message=f"Couldn't save {target.name}: {exc}")
        destructive_logger.info("Saved new file %s", target)
        return SaveResult(True, path=str(target))
    return SaveResult(False, error_message=f"Too many files named {stem}… in {folder}")


class CopyStopped(Exception):
    """copy_to_new_file was told to stop; nothing of that copy is left."""


def _numbered(name: str, n: int) -> str:
    stem, suffix = os.path.splitext(name)
    return name if n == 1 else f"{stem} {n}{suffix}"


def make_new_folder(parent: Path, name: str) -> Path:
    """Creates the folder `name` in `parent`, or `name 2`, `name 3`, ... if that is taken.
    Always a new, empty folder."""
    n = 1
    while True:
        folder = Path(parent) / (name if n == 1 else f"{name} {n}")
        try:
            folder.mkdir()
        except FileExistsError:
            n += 1
            continue
        destructive_logger.info("Created folder %s", folder)
        return folder


def remove_empty_folder(folder: Path) -> None:
    """Takes back a folder from make_new_folder that nothing was put in. rmdir refuses a
    folder with anything in it."""
    try:
        os.rmdir(folder)
    except OSError as exc:
        destructive_logger.warning("Left the folder %s: %s", folder, exc)


def _claim_name(part: Path, folder: Path, name: str) -> Path:
    """Gives the finished temporary file its final name, or the next free one."""
    n = 1
    while True:
        target = folder / _numbered(name, n)
        try:
            os.link(part, target)  # fails if the name is taken, so it can't replace anything
            return target
        except FileExistsError:
            n += 1
            continue
        except OSError:
            pass  # no hard links on this drive (exFAT, some network drives)
        try:
            os.close(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644))
        except FileExistsError:
            n += 1
            continue
        try:
            os.replace(part, target)  # replaces only the empty file made a line above
        except OSError:
            os.unlink(target)
            raise
        return target


def copy_to_new_file(source: Path, folder: Path, stop=lambda: False) -> Path:
    """Copies `source` into `folder` under its own name (or "name 2", ... if taken), with
    its file date; returns the copy's path. Raises OSError when it fails and CopyStopped
    when `stop()` turns true; either way nothing of the copy is left."""
    source, folder = Path(source), Path(folder)
    with open(source, "rb") as original:
        fd, part_name = tempfile.mkstemp(dir=str(folder), prefix=".copying-", suffix=".part")
        part = Path(part_name)
        try:
            with os.fdopen(fd, "wb") as out:
                while chunk := original.read(4 * 1024 * 1024):
                    if stop():
                        raise CopyStopped()
                    out.write(chunk)
                out.flush()
                os.fsync(out.fileno())
                info = os.fstat(original.fileno())
                if out.tell() != info.st_size:
                    raise OSError(f"{source.name} changed while it was copied")
            os.chmod(part, 0o644)
            os.utime(part, ns=(info.st_atime_ns, info.st_mtime_ns))
            return _claim_name(part, folder, source.name)
        finally:
            part.unlink(missing_ok=True)
