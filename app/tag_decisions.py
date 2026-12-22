"""Remove an automatic tag (duplicate, rotation) and remember that decision.

Only database fields change -- no file is touched. Each decision is stored in
tag_decisions with the signal the tag was based on, so detection won't put a
dismissed tag back, and thresholds (or a model) can later be tuned on them.
"""

from __future__ import annotations

import json

import imagehash
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.crud import photo_is_present
from app.db.models import Photo, TagDecision
from app.scanner.hashing import mono_distance

DUPLICATE, ROTATION = "duplicate", "rotation"
# The B&W/colour tag. Its decisions are stored as "duplicate" pairs too: a pair the
# user says isn't the same photo shouldn't come back as any kind of duplicate.
BW_DUPLICATE = "bw_duplicate"
KINDS = (DUPLICATE, BW_DUPLICATE, ROTATION)
# Not a removable tag: the user's verdict on focus, recorded to train and measure the
# blur check. SOFT: a little soft but worth keeping; BAD: badly blurred, to delete.
# BLURRY is the earlier single "blurry" verdict, kept as "blurry, not sorted yet" until
# the user re-checks it as SOFT or BAD.
BLUR = "blur"
BLUR_VERDICTS = ("SHARP", "SOFT", "BAD", "BLURRY")


def _record(session: Session, kind: str, decision: str, photo: Photo, other: Photo | None = None, **signal) -> None:
    session.add(TagDecision(
        kind=kind,
        decision=decision,
        sha256=photo.sha256,
        other_sha256=other.sha256 if other is not None else None,
        photo_id=photo.id,
        other_photo_id=other.id if other is not None else None,
        signal=json.dumps(signal) if signal else None,
    ))


def _hamming(a: Photo, b: Photo) -> int | None:
    if not (a.perceptual_hash and b.perceptual_hash):
        return None
    return int(imagehash.hex_to_hash(a.perceptual_hash) - imagehash.hex_to_hash(b.perceptual_hash))


def _set_unique(photo: Photo) -> None:
    photo.duplicate_status = "UNIQUE"
    photo.duplicate_group_id = None
    photo.duplicate_group_size = 1
    photo.visual_group_id = None


def dismiss_duplicate(session: Session, photo: Photo) -> list[Photo]:
    """Mark as "not a duplicate": takes the photo out of its group. For an exact duplicate
    the decision covers every copy of that content (they're identical, so "keep
    these copies" applies to all). Returns every photo whose tag changed."""
    group_id = photo.duplicate_group_id
    if photo.duplicate_status == "UNIQUE" or not group_id or not photo.sha256:
        return []
    if photo.duplicate_status == "BW_COLOUR_DUPLICATE":
        return dismiss_bw_duplicate(session, photo)

    if photo.duplicate_status == "EXACT_DUPLICATE":
        members = session.execute(
            select(Photo).where(Photo.duplicate_group_id == group_id, photo_is_present())
        ).scalars().all()
        _record(session, DUPLICATE, "dismissed", photo, photo, status="EXACT_DUPLICATE", group_size=len(members))
        for member in members:
            _set_unique(member)
        return list(members)

    # A visual group can include photos whose own badge says "exact duplicate" (they
    # are similar to this one AND identical to each other): those keep their exact tag.
    members = session.execute(
        select(Photo).where((Photo.duplicate_group_id == group_id) | (Photo.visual_group_id == group_id), photo_is_present())
    ).scalars().all()
    others = [m for m in members if m.id != photo.id]
    for other in others:
        _record(session, DUPLICATE, "dismissed", photo, other,
                status=photo.duplicate_status, hamming=_hamming(photo, other), group_size=len(members))
    _set_unique(photo)
    dissolved = len(others) < 2  # a group of one isn't a group
    for other in others:
        if dissolved:
            other.visual_group_id = None
        if other.duplicate_group_id == group_id:
            if dissolved:
                _set_unique(other)
            else:
                other.duplicate_group_size = len(others)
    return [photo, *others]


def dismiss_bw_duplicate(session: Session, photo: Photo) -> list[Photo]:
    """Mark as "not a B&W/colour version": takes the photo out of its bw group,
    remembering it against every member on the other side of the colour divide."""
    group_id = photo.bw_group_id
    if not group_id or not photo.sha256:
        return []
    members = session.execute(
        select(Photo).where(Photo.bw_group_id == group_id, photo_is_present())
    ).scalars().all()
    others = [m for m in members if m.id != photo.id]
    for other in others:
        if other.is_greyscale != photo.is_greyscale and other.sha256:
            _record(session, DUPLICATE, "dismissed", photo, other, status="BW_COLOUR_DUPLICATE",
                    hamming=mono_distance(photo.mono_hashes, other.mono_hashes), group_size=len(members))

    photo.bw_group_id = None
    photo.bw_group_size = None
    if photo.duplicate_group_id == group_id:
        photo.duplicate_status = "UNIQUE"
        photo.duplicate_group_id = None
        photo.duplicate_group_size = 1
    # What's left is still a B&W/colour group only while it has both kinds.
    dissolved = len({o.is_greyscale for o in others}) < 2
    for other in others:
        if dissolved:
            other.bw_group_id = None
            other.bw_group_size = None
        else:
            other.bw_group_size = len(others)
        if other.duplicate_group_id == group_id:
            if dissolved:
                other.duplicate_status = "UNIQUE"
                other.duplicate_group_id = None
                other.duplicate_group_size = 1
            else:
                other.duplicate_group_size = len(others)
    return [photo, *others]


def _rotation_signal(photo: Photo) -> dict:
    if photo.rotation_confidence is None:
        return {"degrees": photo.suggested_rotation, "source": "faces"}
    return {"degrees": photo.suggested_rotation, "source": "classifier", "confidence": photo.rotation_confidence}


def dismiss_rotation(session: Session, photo: Photo) -> list[Photo]:
    if photo.suggested_rotation is None or not photo.sha256:
        return []
    _record(session, ROTATION, "dismissed", photo, **_rotation_signal(photo))
    photo.suggested_rotation = None
    photo.rotation_confidence = None
    return [photo]


def accept_rotation(session: Session, photo: Photo) -> None:
    """The user applied the suggestion -- call before the file is rotated (the
    content hash changes with it)."""
    if photo.suggested_rotation is not None and photo.sha256:
        _record(session, ROTATION, "accepted", photo, **_rotation_signal(photo))


def set_blur_verdict(session: Session, photo: Photo, verdict: str | None, source: str | None = None) -> None:
    """The user says this photo is sharp or blurry (None takes the verdict back).
    Stored on the photo for filtering, and in tag_decisions with what both blur checks
    said, so the evaluation still works after a rescan changes the numbers. source
    "training": given in the training center, where the hard cases are asked (measured
    apart from the others, see blur_job)."""
    if verdict is not None and verdict not in BLUR_VERDICTS:
        raise ValueError(f"verdict must be one of {BLUR_VERDICTS} or None")
    if verdict == photo.blur_verdict:
        return
    photo.blur_verdict = verdict
    if not photo.sha256:
        return
    qa = photo.quality_analysis
    automated = sorted(r.reason for r in photo.reasons if r.source == "AUTOMATED")
    _record(session, BLUR, verdict.lower() if verdict else "cleared", photo,
            old_flag="BLUR" in automated,
            laplacian_variance=qa.blur_laplacian_variance if qa else None,
            sharpness=qa.sharpness if qa else None,
            **({"source": source} if source else {}))


def latest_blur_verdict(session: Session, sha256: str | None) -> str | None:
    """The user's latest blur verdict on this picture, whichever row it was given on."""
    if not sha256:
        return None
    decision = session.execute(
        select(TagDecision.decision).where(TagDecision.kind == BLUR, TagDecision.sha256 == sha256)
        .order_by(TagDecision.id.desc()).limit(1)
    ).scalar_one_or_none()
    verdict = decision.upper() if decision else None
    return verdict if verdict in BLUR_VERDICTS else None


def dismiss(session: Session, photo: Photo, kind: str) -> list[Photo]:
    if kind == DUPLICATE:
        return dismiss_duplicate(session, photo)
    if kind == BW_DUPLICATE:
        return dismiss_bw_duplicate(session, photo)
    if kind == ROTATION:
        return dismiss_rotation(session, photo)
    raise ValueError(f"Unknown tag kind {kind!r}; expected one of {KINDS}")
