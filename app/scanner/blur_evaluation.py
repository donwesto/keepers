"""How well do the blur checks agree with the user? (sharp/blurry verdicts)

Read-only towards photos: the new sharpness measure is computed from the cached
large preview (generated from the original on first use, which only reads it), and
only the measured value is stored on the photo's quality_analysis row.

Two checks are compared on every photo the user judged:
- old: the whole-frame texture check (Laplacian variance below its limit)
- new: quality_technical.compute_sharpness() below the configured threshold
Plus the threshold that would have matched the verdicts best, so the defaults can be
tuned on the user's own photos before the new check replaces the old one.
"""

from __future__ import annotations

import datetime
import logging

from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.config import AppConfig, QualityThresholds
from app.db.crud import photo_in_library, photo_is_present
from app.db.models import Photo, QualityAnalysis
from app.scanner.quality_technical import SHARPNESS_VERSION, compute_sharpness
from app.scanner.thumbnails import preview_image
from app.volumes import connected_sources

logger = logging.getLogger("keepers.app")


def texture_blur_limit(t: QualityThresholds) -> float:
    """Laplacian variance below which the original texture check calls a photo blurry."""
    return t.blur_variance_poor + (t.blur_variance_good - t.blur_variance_poor) * t.component_flag_max / 100.0


def new_blur_threshold(t: QualityThresholds) -> float:
    """Sharpness below which the new check calls a photo blurry -- the same rule as
    every other reason: its 0-100 score is under component_flag_max."""
    return t.sharpness_poor + (t.sharpness_good - t.sharpness_poor) * t.component_flag_max / 100.0


def measure_sharpness(session: Session, config: AppConfig, photo: Photo) -> bool:
    """Fills in the new sharpness measure for a photo scanned before it existed (or
    measured by an older version of it).
    Returns False when the photo can't be read right now (e.g. drive unplugged)."""
    qa = photo.quality_analysis
    if qa is None or not photo.sha256:
        return False
    if qa.sharpness_version == SHARPNESS_VERSION:
        return True
    try:
        qa.sharpness = compute_sharpness(preview_image(photo.path, config.preview_max_edge))
    except Exception as exc:  # noqa: BLE001 - one unreadable photo must not stop the evaluation
        logger.info("Couldn't measure sharpness of %s: %s", photo.path, exc)
        return False
    qa.sharpness_measured_at = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    qa.sharpness_version = SHARPNESS_VERSION
    return True


def _counts(rows: list[tuple[bool, bool]]) -> dict:
    """rows: (user says blurry, check says blurry)."""
    wrongly_flagged = sum(1 for truth, said in rows if said and not truth)
    missed = sum(1 for truth, said in rows if truth and not said)
    blurry_total = sum(1 for truth, _ in rows if truth)
    sharp_total = len(rows) - blurry_total
    return {
        "correct": len(rows) - wrongly_flagged - missed,
        "wrongly_flagged": wrongly_flagged,  # sharp photos the check calls blurry
        "missed": missed,  # blurry photos the check lets through
        "accuracy": (len(rows) - wrongly_flagged - missed) / len(rows) if rows else None,
        # Share of each kind the check gets right; their mean doesn't reward a check
        # for simply calling everything "sharp" when most verdicts are "sharp".
        "blurry_found": (blurry_total - missed) / blurry_total if blurry_total else None,
        "sharp_kept": (sharp_total - wrongly_flagged) / sharp_total if sharp_total else None,
    }


def _best_threshold(samples: list[tuple[bool, float | None]]) -> float | None:
    values = sorted({s for _, s in samples if s is not None})
    if len(values) < 2 or len({truth for truth, _ in samples}) < 2:
        return None
    candidates = [(a + b) / 2 for a, b in zip(values, values[1:])]

    def balanced(threshold: float) -> float:
        c = _counts([(truth, s is not None and s < threshold) for truth, s in samples])
        return (c["blurry_found"] + c["sharp_kept"]) / 2

    return max(candidates, key=balanced)


def evaluate_blur_checks(session: Session, config: AppConfig) -> dict:
    t = config.quality_thresholds
    threshold = new_blur_threshold(t)
    photos = session.execute(
        select(Photo)
        .where(Photo.blur_verdict.is_not(None), photo_is_present(), Photo.scan_status == "ANALYZED")
        .options(selectinload(Photo.quality_analysis), selectinload(Photo.reasons))
        .order_by(Photo.id)
    ).scalars().all()

    samples, unavailable = [], 0
    for photo in photos:
        if not measure_sharpness(session, config, photo):
            unavailable += 1
            continue
        # From its stored value, not the BLUR reason: once the user switches to the
        # learned check, the reason comes from that one.
        lap = photo.quality_analysis.blur_laplacian_variance
        old_flag = lap is not None and lap < texture_blur_limit(t)
        # Bad blur, or the earlier unsorted "blurry" verdict; "soft but keep" counts as sharp.
        samples.append((photo, photo.blur_verdict in ("BAD", "BLURRY"), old_flag, photo.quality_analysis.sharpness))
    session.flush()

    old = _counts([(truth, old_flag) for _, truth, old_flag, _ in samples])
    new = _counts([(truth, s is not None and s < threshold) for _, truth, _, s in samples])
    best_threshold = _best_threshold([(truth, s) for _, truth, _, s in samples])
    best = None
    if best_threshold is not None:
        best = _counts([(truth, s is not None and s < best_threshold) for _, truth, _, s in samples])
        best["threshold"] = best_threshold

    in_library = photo_in_library(connected_sources(config.source_directories))
    analyzed = session.execute(
        select(Photo.id).where(in_library, Photo.scan_status == "ANALYZED")
    ).all()
    old_flagged = session.execute(
        select(QualityAnalysis.photo_id).join(Photo).where(
            in_library, QualityAnalysis.blur_laplacian_variance < texture_blur_limit(t)
        )
    ).all()
    measured = session.execute(
        select(QualityAnalysis.sharpness).join(Photo).where(
            in_library, QualityAnalysis.sharpness_version == SHARPNESS_VERSION
        )
    ).scalars().all()

    return {
        "judged": len(samples),
        "judged_blurry": sum(1 for _, truth, _, _ in samples if truth),
        "judged_sharp": sum(1 for _, truth, _, _ in samples if not truth),
        "unavailable": unavailable,  # judged, but the photo can't be read right now
        "old": old,
        "new": {**new, "threshold": threshold},
        "best": best,
        # How much of the library each check flags (the new one only where measured).
        "library": {
            "analyzed": len(analyzed),
            "old_flagged": len(old_flagged),
            "new_measured": len(measured),
            "new_flagged": sum(1 for s in measured if s is not None and s < threshold),
        },
        "photos": [
            {
                "id": photo.id,
                "filename": photo.filename,
                "verdict": photo.blur_verdict,
                "old_flag": old_flag,
                "sharpness": s,
                "old_right": old_flag == truth,
                "new_right": (s is not None and s < threshold) == truth,
            }
            for photo, truth, old_flag, s in samples
        ],
    }
