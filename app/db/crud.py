"""Small query/mutation helpers shared between the scanner and the API routes.

Effective-label recomputation lives here (not in app/scanner/labeling.py, which
only knows about automated technical scoring) because it also has to account for
manual overrides, which the scanner never touches.
"""

from __future__ import annotations

from sqlalchemy import and_, false, or_, select
from sqlalchemy.orm import Session

from app.db.models import ManualLabel, Photo, QualityReason, TagDecision


def photo_is_present():
    """WHERE clause for photos that should appear anywhere in the UI: not moved
    to Trash by this app, and still found on disk by the last scan of their root."""
    return and_(Photo.is_deleted.is_(False), Photo.is_missing.is_not(True))


def like_escape(text: str) -> str:
    """Make LIKE treat %, _ and \\ in folder names / search text literally."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def directory_within(folder: str):
    """WHERE clause: the photo is in `folder` or any folder below it -- but not in a
    sibling that merely starts with the same name ("/a/bc" for "/a/b")."""
    folder = folder.rstrip("/") or "/"
    return or_(
        Photo.directory == folder,
        Photo.directory.like(f"{like_escape(folder.rstrip('/'))}/%", escape="\\"),
    )


def photo_in_library(roots: list[str] | None):
    """WHERE clause for the active library: present photos inside one of `roots`
    (the connected source folders). None means no folder restriction at all."""
    if roots is None:
        return photo_is_present()
    if not roots:
        return false()
    return and_(photo_is_present(), or_(*(directory_within(root) for root in roots)))


def dismissed_duplicates(session: Session) -> tuple[set[str], set[frozenset[str]]]:
    """The user's "not a duplicate" decisions: content hashes whose identical copies
    are intended, and pairs of hashes that aren't duplicates of each other."""
    rows = session.execute(
        select(TagDecision.sha256, TagDecision.other_sha256).where(
            TagDecision.kind == "duplicate", TagDecision.decision == "dismissed"
        )
    ).all()
    exact = {a for a, b in rows if a == b}
    pairs = {frozenset((a, b)) for a, b in rows if b and a != b}
    return exact, pairs


def recompute_effective_label(photo: Photo) -> None:
    if photo.manual_label is not None:
        photo.effective_quality_label = photo.manual_label.quality_label
        photo.is_manual_override = True
    elif photo.quality_analysis is not None:
        photo.effective_quality_label = photo.quality_analysis.quality_label
        photo.is_manual_override = False
    else:
        photo.effective_quality_label = "UNCLASSIFIED"
        photo.is_manual_override = False


def get_photo_by_path(session: Session, path: str) -> Photo | None:
    return session.execute(select(Photo).where(Photo.path == path)).scalar_one_or_none()


def set_manual_label(session: Session, photo: Photo, quality_label: str, notes: str | None = None) -> Photo:
    if photo.manual_label is None:
        photo.manual_label = ManualLabel(photo_id=photo.id, quality_label=quality_label, notes=notes)
    else:
        photo.manual_label.quality_label = quality_label
        photo.manual_label.notes = notes

    session.query(QualityReason).filter(
        QualityReason.photo_id == photo.id, QualityReason.source == "MANUAL"
    ).delete()
    session.add(QualityReason(photo_id=photo.id, reason="MANUAL", source="MANUAL"))

    recompute_effective_label(photo)
    return photo


def reset_manual_label(session: Session, photo: Photo) -> Photo:
    if photo.manual_label is not None:
        session.delete(photo.manual_label)
        photo.manual_label = None
    session.query(QualityReason).filter(
        QualityReason.photo_id == photo.id, QualityReason.source == "MANUAL"
    ).delete()
    recompute_effective_label(photo)
    return photo
