"""Per-file scan orchestration.

The work for one file is split in two so a scan can use every CPU core:

- analyze_file() does all the expensive, read-only work (hashing, decoding,
  thumbnailing, technical analysis, face detection). It never touches the
  database and returns plain, picklable data, so job_manager runs it in a pool
  of worker processes.
- store_analysis() writes that result to the DB. It is cheap and runs on the
  scan thread, so SQLite only ever has one writer during a scan.

process_file() ties both together in-process (used by single-photo reprocessing
and tests). Neither step raises for a single bad file: any failure is recorded on
the Photo row (scan_status=ERROR) and the caller moves on to the next file, per
spec section 6 ("do not abort an entire scan because one image fails").

Resumability: a photo is skipped (no re-hash/re-thumbnail/re-analysis) when its
size and mtime match what's already recorded and it was previously ANALYZED --
see spec section 7 ("do not repeat expensive analysis unnecessarily").
"""

from __future__ import annotations

import datetime
import io
import logging
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from sqlalchemy.orm import Session

from app import tag_decisions
from app.scanner.moved import MovedPhotos, moved_by_content, relink
from app.config import AppConfig
from app.db.crud import get_photo_by_path, recompute_effective_label
from app.db.models import Photo, QualityAnalysis, QualityReason
from app.scanner.discovery import DiscoveredFile
from app.scanner.hashing import colour_signals, perceptual_hash_of_image, sha256_of_bytes, sha256_of_file
from app.scanner.image_io import is_raw, open_image_readonly
from app.scanner.labeling import AutomatedLabelResult, corrupt_result, label_from_metrics
from app.scanner.metadata import extract_metadata
from app.scanner.quality_technical import EDGE_BLUR_VERSION, SHARPNESS_VERSION, TechnicalMetrics, compute_technical_metrics
from app.scanner.face_detection import count_faces
from app.scanner.thumbnails import generate_thumbnail
from app.video import is_video, recorded_at, thumbnail_image, video_info

logger = logging.getLogger("keepers.app")

# Files up to this size are read into memory once and both hashed and decoded
# from that copy, halving disk reads (which matters on a USB HDD). Bigger files
# (e.g. huge TIFF scans) are streamed twice instead, to bound worker memory.
_READ_ONCE_MAX_BYTES = 64 * 1024 * 1024


@dataclass
class FileAnalysis:
    """Everything store_analysis() needs, computed without the database."""

    result: AutomatedLabelResult | None  # None for a video: it gets no quality analysis
    technical: TechnicalMetrics | None = None
    sha256: str | None = None
    width: int | None = None
    height: int | None = None
    capture_date: datetime.datetime | None = None
    perceptual_hash: str | None = None
    thumbnail_path: str | None = None
    is_greyscale: bool | None = None
    mono_hashes: str | None = None
    face_count: int | None = None
    camera: str | None = None
    error: str | None = None
    is_video: bool = False
    video_duration: float | None = None


def _mtime_to_dt(mtime: float) -> datetime.datetime:
    # Naive UTC, to match how datetimes come back out of SQLite (see app.db.models._now).
    return datetime.datetime.fromtimestamp(mtime, tz=datetime.timezone.utc).replace(tzinfo=None)


def needs_processing(photo: Photo | None, discovered: DiscoveredFile) -> bool:
    if photo is None:
        return True
    if photo.scan_status not in ("ANALYZED", "VIDEO"):
        return True
    if photo.file_size != discovered.file_size:
        return True
    recorded_mtime = photo.filesystem_modified_date
    new_mtime = _mtime_to_dt(discovered.filesystem_modified_time)
    if recorded_mtime is None or abs((recorded_mtime - new_mtime).total_seconds()) > 1:
        return True
    return False


def check_needs_processing(session: Session, discovered: DiscoveredFile, moved: MovedPhotos | None = None) -> bool:
    """Cheap DB-only pre-check, run before deciding whether to analyze a file.
    Also clears a stale "missing" flag on a file that is back on disk, and with `moved`
    recognises a known photo that was moved here: its row follows the file."""
    photo = get_photo_by_path(session, discovered.path)
    if photo is None and moved is not None:
        photo = moved.take(session, discovered)
    if photo is not None and photo.is_missing:
        # Flagged missing by an earlier rescan, but it's back on disk.
        photo.is_missing = False
        photo.missing_since = None
    return needs_processing(photo, discovered)


def analyze_file(config: AppConfig, path: str, count_faces_too: bool = True) -> FileAnalysis:
    """The expensive, read-only part of scanning one file. Safe to run in a
    worker process: it touches no database and never raises. count_faces_too=False
    skips the quick face count (a fifth of the time), for when face search is set up
    and counts the faces itself."""
    if is_video(path):
        return _analyze_video(config, path)
    try:
        if Path(path).stat().st_size <= _READ_ONCE_MAX_BYTES:
            data = Path(path).read_bytes()
            sha256 = sha256_of_bytes(data)
            image = open_image_readonly(io.BytesIO(data), raw=is_raw(path))
            del data
        else:
            sha256 = sha256_of_file(path)
            image = open_image_readonly(path)
        meta = extract_metadata(image)
        phash = perceptual_hash_of_image(image)
        thumb_path = generate_thumbnail(image, config.thumbnails_dir, sha256, config.thumbnail_max_edge)
        # From the thumbnail, exactly like duplicate detection fills them in for photos
        # scanned before these existed -- so both give the same hashes.
        with Image.open(thumb_path) as thumb:
            is_greyscale, mono_hashes = colour_signals(thumb)
        technical = compute_technical_metrics(image)
        result = label_from_metrics(technical, config.quality_thresholds, config.blur_check)
        face_count = count_faces(image) if count_faces_too else None
    except Exception as exc:  # noqa: BLE001 - intentionally broad: one bad file must not abort the scan
        return FileAnalysis(result=corrupt_result(), error=str(exc)[:2000] or type(exc).__name__)

    return FileAnalysis(
        result=result,
        technical=technical,
        sha256=sha256,
        width=meta.width,
        height=meta.height,
        capture_date=meta.capture_date,
        perceptual_hash=phash,
        thumbnail_path=str(thumb_path),
        is_greyscale=is_greyscale,
        mono_hashes=mono_hashes,
        face_count=face_count,
        camera=meta.camera,
    )


def _analyze_video(config: AppConfig, path: str) -> FileAnalysis:
    """A video is only read for the library: its hash, size, length, recording time and
    a frame as thumbnail. None of the photo checks run on it."""
    try:
        sha256 = sha256_of_file(path)
        info = video_info(path)
        frame = thumbnail_image(path)
        thumb_path = generate_thumbnail(frame, config.thumbnails_dir, sha256, config.thumbnail_max_edge)
    except Exception as exc:  # noqa: BLE001 - one bad file must not abort the scan
        return FileAnalysis(result=corrupt_result(), error=str(exc)[:2000] or type(exc).__name__)
    return FileAnalysis(
        result=None, sha256=sha256, width=info.width, height=info.height,
        capture_date=recorded_at(path), thumbnail_path=str(thumb_path),
        is_video=True, video_duration=round(info.duration, 3),
    )


def store_analysis(session: Session, discovered: DiscoveredFile, analysis: FileAnalysis) -> str:
    """Writes an analyze_file() result to the DB. Returns "analyzed" or "error"."""
    photo = get_photo_by_path(session, discovered.path)
    if photo is None and analysis.sha256:  # moved here, and its modification time changed
        photo = moved_by_content(session, analysis.sha256, discovered.path)
        if photo is not None:
            relink(photo, discovered.path)
    if photo is None:
        # A verdict is about the picture: it survives the row (removed by Sync library, say).
        verdict = tag_decisions.latest_blur_verdict(session, analysis.sha256)
        photo = Photo(path=discovered.path, blur_verdict=verdict)
        session.add(photo)

    photo.filename = discovered.filename
    photo.directory = discovered.directory
    photo.extension = discovered.extension
    photo.file_size = discovered.file_size
    photo.filesystem_modified_date = _mtime_to_dt(discovered.filesystem_modified_time)
    photo.is_missing = False
    photo.missing_since = None
    session.flush()  # ensure photo.id is assigned for FK use below

    if analysis.error is None and analysis.is_video:
        photo.width, photo.height = analysis.width, analysis.height
        photo.capture_date = analysis.capture_date
        photo.sha256 = analysis.sha256
        photo.thumbnail_path = analysis.thumbnail_path
        photo.video_duration = analysis.video_duration
        photo.scan_status = "VIDEO"
        photo.error_message = None
        recompute_effective_label(photo)
        return "analyzed"

    if analysis.error is None:
        photo.width = analysis.width
        photo.height = analysis.height
        photo.capture_date = analysis.capture_date
        photo.camera = analysis.camera
        photo.sha256 = analysis.sha256
        photo.perceptual_hash = analysis.perceptual_hash
        photo.thumbnail_path = analysis.thumbnail_path
        photo.is_greyscale = analysis.is_greyscale
        photo.mono_hashes = analysis.mono_hashes
        photo.scan_status = "ANALYZED"
        photo.error_message = None
        if analysis.face_count is not None:  # else face search counts them
            photo.face_count = analysis.face_count
        # The file changed (or is new), so any earlier rotation suggestion no longer applies.
        photo.suggested_rotation = None
        photo.rotation_confidence = None
        photo.rotation_reason = None
        photo.blur_probability = None
        outcome = "analyzed"
    else:
        logger.warning("Failed to analyze %s: %s", discovered.path, analysis.error)
        photo.scan_status = "ERROR"
        photo.error_message = analysis.error
        photo.suggested_rotation = None
        photo.rotation_confidence = None
        photo.face_count = None
        outcome = "error"

    _upsert_quality_analysis(
        session, photo, analysis.technical, analysis.result, model_name="technical-only", model_version="v1"
    )
    recompute_effective_label(photo)
    return outcome


def process_file(session: Session, config: AppConfig, discovered: DiscoveredFile) -> str:
    """Returns one of "skipped", "analyzed", "error"."""
    if not check_needs_processing(session, discovered):
        return "skipped"
    return store_analysis(session, discovered, analyze_file(config, discovered.path))


def reprocess_photo_by_path(session: Session, config: AppConfig, path: str) -> str:
    """Re-runs the full per-file pipeline for one already-known photo, forcing
    the "changed on disk" path regardless of size/mtime matching.

    Used after an explicit, confirmed file mutation (currently: rotation) so the
    thumbnail, dimensions, technical scores, and hash reflect the file's new
    content immediately, instead of waiting for the next full rescan. This does
    not itself touch the source file -- it only re-reads it.
    """
    stat = Path(path).stat()
    discovered = DiscoveredFile(
        path=path,
        filename=Path(path).name,
        directory=str(Path(path).parent),
        extension=Path(path).suffix.lower(),
        file_size=stat.st_size,
        filesystem_modified_time=stat.st_mtime,
    )
    photo = get_photo_by_path(session, path)
    if photo is not None:
        photo.scan_status = "PENDING"  # force needs_processing() to re-run despite matching size/mtime being unlikely anyway
    return process_file(session, config, discovered)


def _upsert_quality_analysis(session: Session, photo: Photo, technical, result, model_name: str, model_version: str) -> None:
    qa = photo.quality_analysis
    if qa is None:
        qa = QualityAnalysis(photo_id=photo.id)
        photo.quality_analysis = qa

    qa.blur_score = result.blur_score
    qa.exposure_score = result.exposure_score
    qa.contrast_score = result.contrast_score
    qa.resolution_score = result.resolution_score
    qa.overall_quality_score = result.overall_quality_score
    qa.quality_label = result.quality_label
    qa.quality_reason = ",".join(result.reasons) if result.reasons else None
    qa.model_name = model_name
    qa.model_version = model_version
    qa.analysis_timestamp = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)

    if technical is not None:
        qa.blur_laplacian_variance = technical.blur_laplacian_variance
        qa.dark_clip_pct = technical.dark_clip_pct
        qa.bright_clip_pct = technical.bright_clip_pct
        qa.mean_brightness = technical.mean_brightness
        qa.contrast_stddev = technical.contrast_stddev
        qa.sharpness = technical.sharpness
        qa.sharpness_measured_at = qa.analysis_timestamp
        qa.sharpness_version = SHARPNESS_VERSION
        qa.edge_blur_px = technical.edge_blur_px
        qa.edge_shake_px = technical.edge_shake_px
        qa.edge_blur_version = EDGE_BLUR_VERSION

    session.query(QualityReason).filter(
        QualityReason.photo_id == photo.id, QualityReason.source == "AUTOMATED"
    ).delete()
    for reason in result.reasons:
        session.add(QualityReason(photo_id=photo.id, reason=reason, source="AUTOMATED"))
