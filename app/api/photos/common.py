"""Shared by the /api/photos route modules: the limits, the photo's JSON shape and the
checks every change goes through."""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.config import AppConfig
from app.db.models import Photo
from app.scanner.quality_technical import SHARPNESS_VERSION

logger = logging.getLogger("keepers.app")

MIN_CONFIRM_DELAY_SECONDS = 0.3  # shared cooldown floor for any request-then-confirm flow

MANUAL_ASSIGNABLE_LABELS = {"EXCELLENT", "GOOD", "REVIEW", "POOR", "UNUSABLE"}

# Largest selection one bulk label change / delete review will accept. Big enough for
# "select everything marked for deletion", small enough that "select all" with no
# filter can't be trashed in a single confirmation. Both limits are sent to the UI
# via /api/photos/stats so it never hardcodes them.
MAX_BULK_PHOTOS = 2000
# Rotating rewrites and re-analyzes every file inside one request, which is far
# slower per photo than the others, so it keeps a much lower cap.
MAX_BULK_ROTATE = 500


def _asset_version(photo: Photo) -> str | None:
    """Changes exactly when the photo's content changes (e.g. after a rotation),
    so the URLs below change too and the browser can't keep showing a stale image."""
    return photo.sha256[:16] if photo.sha256 else None


def _versioned(photo: Photo, path: str) -> str:
    version = _asset_version(photo)
    return f"{path}?v={version}" if version else path


def _thumbnail_url(photo: Photo) -> str | None:
    return _versioned(photo, f"/api/photos/{photo.id}/thumbnail") if photo.thumbnail_path else None


def _preview_url(photo: Photo) -> str | None:
    if photo.scan_status != "ANALYZED" or not photo.sha256:
        return None  # nothing decodable to show (corrupt/unreadable or not analyzed yet)
    return _versioned(photo, f"/api/photos/{photo.id}/preview")


# A versioned URL's content never changes, so the browser may keep it forever. A
# request with a missing or outdated version must always revalidate instead.
_CACHE_FOREVER = {"Cache-Control": "public, max-age=31536000, immutable"}
_CACHE_REVALIDATE = {"Cache-Control": "no-cache"}


def _cache_headers(photo: Photo, requested_version: str | None) -> dict[str, str]:
    current = _asset_version(photo)
    return _CACHE_FOREVER if current and requested_version == current else _CACHE_REVALIDATE


def _reasons_for(photo: Photo) -> list[str]:
    return sorted({r.reason for r in photo.reasons})


def _summary(photo: Photo) -> dict:
    qa = photo.quality_analysis
    return {
        "id": photo.id,
        "filename": photo.filename,
        "directory": photo.directory,
        "extension": photo.extension,
        "thumbnail_url": _thumbnail_url(photo),
        "preview_url": _preview_url(photo),
        "effective_quality_label": photo.effective_quality_label,
        "is_manual_override": photo.is_manual_override,
        "overall_quality_score": qa.overall_quality_score if qa else None,
        "reasons": _reasons_for(photo),
        "capture_date": photo.capture_date.isoformat() if photo.capture_date else None,
        "scan_status": photo.scan_status,
        "error_message": photo.error_message,
        "width": photo.width,
        "height": photo.height,
        "is_deleted": photo.is_deleted,
        "duplicate_status": photo.duplicate_status,
        "duplicate_group_id": photo.duplicate_group_id,
        "duplicate_group_size": photo.duplicate_group_size,
        "bw_group_id": photo.bw_group_id,
        "raw_pair_id": photo.raw_pair_id,
        "bw_group_size": photo.bw_group_size,
        "is_greyscale": photo.is_greyscale,
        "suggested_rotation": photo.suggested_rotation,
        "rotation_confidence": photo.rotation_confidence,
        "rotation_reason": photo.rotation_reason,
        "face_count": photo.face_count,
        "review_mark": photo.review_mark,
        "rating": photo.rating,
        "blur_verdict": photo.blur_verdict,
        "blur_probability": photo.blur_probability,
        "file_size": photo.file_size,
        "is_video": photo.scan_status == "VIDEO",
        "video_duration": photo.video_duration,
        "video_url": f"/api/photos/{photo.id}/video" if photo.scan_status == "VIDEO" else None,
    }


def _detail(photo: Photo) -> dict:
    qa = photo.quality_analysis
    return {
        **_summary(photo),
        "path": photo.path,
        "file_size": photo.file_size,
        "deleted_at": photo.deleted_at.isoformat() if photo.deleted_at else None,
        "filesystem_modified_date": photo.filesystem_modified_date.isoformat() if photo.filesystem_modified_date else None,
        "sha256": photo.sha256,
        "perceptual_hash": photo.perceptual_hash,
        "created_at": photo.created_at.isoformat() if photo.created_at else None,
        "updated_at": photo.updated_at.isoformat() if photo.updated_at else None,
        "automated_quality_label": qa.quality_label if qa else "UNCLASSIFIED",
        "manual_quality_label": photo.manual_label.quality_label if photo.manual_label else None,
        "manual_notes": photo.manual_label.notes if photo.manual_label else None,
        "quality_analysis": None
        if qa is None
        else {
            "blur_score": qa.blur_score,
            "exposure_score": qa.exposure_score,
            "contrast_score": qa.contrast_score,
            "resolution_score": qa.resolution_score,
            "perceptual_quality_score": qa.perceptual_quality_score,
            "overall_quality_score": qa.overall_quality_score,
            "model_name": qa.model_name,
            "model_version": qa.model_version,
            "analysis_timestamp": qa.analysis_timestamp.isoformat() if qa.analysis_timestamp else None,
            "blur_laplacian_variance": qa.blur_laplacian_variance,
            "dark_clip_pct": qa.dark_clip_pct,
            "bright_clip_pct": qa.bright_clip_pct,
            "mean_brightness": qa.mean_brightness,
            "contrast_stddev": qa.contrast_stddev,
            "sharpness": qa.sharpness,
            "sharpness_measured": qa.sharpness_version == SHARPNESS_VERSION,
        },
    }


def _get_present_photo(session: Session, photo_id: int) -> Photo:
    photo = session.get(Photo, photo_id)
    if photo is None:
        raise HTTPException(404, "Photo not found")
    if photo.is_deleted or photo.is_missing:
        raise HTTPException(409, "Photo is no longer available")
    return photo


def _assert_within_configured_roots(photo: Photo, config: AppConfig) -> None:
    """Deletion is only ever allowed on a database-known photo inside a currently
    configured source root (spec section 31) -- never an arbitrary filesystem path."""
    photo_path = Path(photo.path).resolve()
    for root in config.source_directories:
        try:
            photo_path.relative_to(Path(root).resolve())
            return
        except ValueError:
            continue
    raise HTTPException(
        400,
        "This photo's directory is no longer a configured source directory; "
        "re-add it before requesting deletion.",
    )


class BulkIdsRequest(BaseModel):
    photo_ids: list[int]
