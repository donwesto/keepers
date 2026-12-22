"""SQLAlchemy ORM models.

This module only ever describes application-owned metadata (SQLite rows,
thumbnails-by-reference). It never contains code that touches a source photo
file on disk beyond read-only access performed elsewhere in app/scanner/.
"""

from __future__ import annotations

import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


def _now() -> datetime.datetime:
    # Naive UTC: SQLite has no real timezone-aware storage, and round-tripping an
    # aware datetime through it comes back naive, so every stored datetime in this
    # app is naive-UTC by convention to keep comparisons consistent.
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


# Quality labels (spec section 10)
QUALITY_LABELS = ("EXCELLENT", "GOOD", "REVIEW", "POOR", "UNUSABLE", "UNCLASSIFIED")


class Photo(Base):
    __tablename__ = "photos"
    __table_args__ = (UniqueConstraint("path", name="uq_photos_path"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    path: Mapped[str] = mapped_column(String, index=True)
    filename: Mapped[str] = mapped_column(String)
    directory: Mapped[str] = mapped_column(String, index=True)
    extension: Mapped[str] = mapped_column(String, index=True)
    file_size: Mapped[int] = mapped_column(Integer)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    capture_date: Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)
    filesystem_modified_date: Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)
    sha256: Mapped[str | None] = mapped_column(String, index=True, nullable=True)
    perceptual_hash: Mapped[str | None] = mapped_column(String, index=True, nullable=True)
    scan_status: Mapped[str] = mapped_column(String, default="PENDING", index=True)
    error_message: Mapped[str | None] = mapped_column(String, nullable=True)
    thumbnail_path: Mapped[str | None] = mapped_column(String, nullable=True)

    # Denormalized effective-label columns (see plan: "Effective quality label" design note).
    # Kept in sync transactionally by app/scanner/labeling.py and the manual-override API route
    # whenever quality_analysis or manual_labels changes, so list/filter/stats queries stay simple.
    effective_quality_label: Mapped[str] = mapped_column(String, default="UNCLASSIFIED", index=True)
    is_manual_override: Mapped[bool] = mapped_column(Boolean, default=False, index=True)

    # Set only by the confirmed move-to-Trash flow (app/safe_file_operations.py via
    # POST /api/photos/{id}/confirm-delete). A deleted photo's row and history are kept
    # for audit purposes; it is just excluded from the default grid listing.
    is_deleted: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    deleted_at: Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)

    # Set only by app/scanner/reconcile.py when a completed rescan of this photo's root
    # no longer finds the file (removed or moved outside the app). Purely a DB flag --
    # hides the row like is_deleted does, but clears itself if the file shows up again.
    # Nullable in older databases (added by the additive migration), so filter with
    # is_not(True) rather than is_(False).
    is_missing: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    missing_since: Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)

    # Set only by app/scanner/duplicate_detection.py -- informational, never a basis
    # for automated deletion (spec section 8). duplicate_group_id is shared by every
    # member of the same group ("exact:<sha256>" or "visual:<lowest photo id>").
    duplicate_status: Mapped[str] = mapped_column(String, default="UNIQUE", index=True)
    duplicate_group_id: Mapped[str | None] = mapped_column(String, index=True, nullable=True)
    duplicate_group_size: Mapped[int] = mapped_column(Integer, default=1)
    # The visual-similarity group a photo belongs to, even when its displayed status is
    # EXACT_DUPLICATE (exact wins for the badge). Without it, "show this group" for a
    # photo similar to an exact pair would find only itself.
    visual_group_id: Mapped[str | None] = mapped_column(String, index=True, nullable=True)
    # RAW + JPEG files of the same shot (same folder and name) share this id
    # ("pair:<lowest photo id>"); they are one photo, never duplicates of each other.
    raw_pair_id: Mapped[str | None] = mapped_column(String, index=True, nullable=True)
    # The editable metadata (title, caption, keywords, location, ...) as last read from or
    # written to the file, as JSON (app/file_metadata.normalize) -- for display and search.
    file_metadata: Mapped[str | None] = mapped_column(String, nullable=True)
    metadata_text: Mapped[str | None] = mapped_column(String, nullable=True)  # its words, for the search bar
    # Black-and-white vs colour versions of the same photo ("bw:<lowest photo id>").
    # Like visual_group_id it is kept even when the badge shows another status
    # (exact > visual > bw): a colour photo can have a re-saved copy AND a B&W version.
    bw_group_id: Mapped[str | None] = mapped_column(String, index=True, nullable=True)
    bw_group_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Colour signals read from the thumbnail (app/scanner/hashing.py colour_signals):
    # whether the photo is black and white, and its colour-independent hashes. None =
    # not computed yet (filled in by the next duplicate detection).
    is_greyscale: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    mono_hashes: Mapped[str | None] = mapped_column(String, nullable=True)

    # A rotation SUGGESTION only. Nothing ever rotates a file automatically; only an
    # explicit user action (POST /api/photos/{id}/rotate or the bulk equivalent) does,
    # via app/safe_file_operations.py. Degrees is how far to rotate clockwise to fix it
    # (90/180/270); None means no suggestion. Set by the rotation check
    # (app/scanner/rotation_job.py); earlier versions set it from face detection.
    # The user can remove it (recorded in tag_decisions).
    suggested_rotation: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    # How sure the rotation classifier is about suggested_rotation (0-1). None for
    # no suggestion, or one left over from the old face-based detection.
    rotation_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Why it's suggested, in words ("faces sideways · camera often wrong"); see rotation_evidence.
    rotation_reason: Mapped[str | None] = mapped_column(String, nullable=True)
    # "Make Model" from EXIF; "" = no camera data (screenshots, messengers); None = not read yet.
    camera: Mapped[str | None] = mapped_column(String, nullable=True)
    # Videos only (scan_status "VIDEO"): their length in seconds.
    video_duration: Mapped[float | None] = mapped_column(Float, nullable=True)

    # Faces found in the photo. During a scan by the quick check in
    # app/scanner/face_detection.py (the most found in any of the four orientations, so
    # a sideways photo still counts); replaced by the face search's own count
    # (app/scanner/face_job.py, faces the user called "not a face" left out) once that
    # has looked at the photo. None = not checked yet.
    face_count: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)

    # Human review state, set only by the keyboard/API review workflow
    # (PATCH /api/photos/{id}/mark and /rating). Pure metadata: a DELETE mark is
    # a to-do flag for the user, never authorization to delete -- files only ever
    # leave their folder via the explicit review-and-confirm delete flows. Scans
    # never touch these columns, so they survive rescans.
    review_mark: Mapped[str | None] = mapped_column(String, nullable=True, index=True)  # "DELETE" | "KEEP" | None
    rating: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)  # 1-5, 5 = best; None = unrated
    # The user's own judgement of focus ("SHARP" | "BLURRY" | None), used to measure and
    # tune the automatic blur check (app/scanner/blur_evaluation.py). Every change is
    # also recorded in tag_decisions with what the automatic checks said at the time.
    blur_verdict: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    # The learned blur check's P(blurry) (app/scanner/blur_job.py), None until it has
    # checked this photo; cleared when the file's content changes.
    blur_probability: Mapped[float | None] = mapped_column(Float, nullable=True, index=True)

    created_at: Mapped[datetime.datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime.datetime] = mapped_column(DateTime, default=_now, onupdate=_now)

    quality_analysis: Mapped["QualityAnalysis | None"] = relationship(
        back_populates="photo", uselist=False, cascade="all, delete-orphan"
    )
    manual_label: Mapped["ManualLabel | None"] = relationship(
        back_populates="photo", uselist=False, cascade="all, delete-orphan"
    )
    reasons: Mapped[list["QualityReason"]] = relationship(
        back_populates="photo", cascade="all, delete-orphan"
    )
    people: Mapped[list["PhotoPerson"]] = relationship(
        back_populates="photo", cascade="all, delete-orphan"
    )
    album_links: Mapped[list["AlbumPhoto"]] = relationship(
        back_populates="photo", cascade="all, delete-orphan"
    )


class QualityAnalysis(Base):
    __tablename__ = "quality_analysis"

    photo_id: Mapped[int] = mapped_column(ForeignKey("photos.id"), primary_key=True)
    blur_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    exposure_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    contrast_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    resolution_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    perceptual_quality_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    overall_quality_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    quality_label: Mapped[str] = mapped_column(String, default="UNCLASSIFIED")
    quality_reason: Mapped[str | None] = mapped_column(String, nullable=True)  # legacy comma-summary, display only
    model_name: Mapped[str] = mapped_column(String, default="technical-only")
    model_version: Mapped[str] = mapped_column(String, default="v1")
    analysis_timestamp: Mapped[datetime.datetime] = mapped_column(DateTime, default=_now)

    # Raw metric values behind the 0-100 scores above, kept for the detail view / debugging.
    blur_laplacian_variance: Mapped[float | None] = mapped_column(Float, nullable=True)
    dark_clip_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    bright_clip_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    mean_brightness: Mapped[float | None] = mapped_column(Float, nullable=True)
    contrast_stddev: Mapped[float | None] = mapped_column(Float, nullable=True)
    # The newer "is anything in focus?" measure (0-1, see quality_technical.compute_sharpness).
    # Only valid while sharpness_version is quality_technical.SHARPNESS_VERSION; anything
    # else (None: older scans) still has to be measured. None with the current version
    # means "no part has enough detail to tell".
    sharpness: Mapped[float | None] = mapped_column(Float, nullable=True)
    sharpness_measured_at: Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)
    sharpness_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Edge widths in pixels, higher is blurrier (quality_technical.compute_edge_blur). Same
    # rules as sharpness: only valid at the current edge_blur_version; None with it means
    # the photo doesn't have the edges to tell.
    edge_blur_px: Mapped[float | None] = mapped_column(Float, nullable=True)
    edge_shake_px: Mapped[float | None] = mapped_column(Float, nullable=True)
    edge_blur_version: Mapped[int | None] = mapped_column(Integer, nullable=True)

    photo: Mapped["Photo"] = relationship(back_populates="quality_analysis")


class ManualLabel(Base):
    __tablename__ = "manual_labels"

    photo_id: Mapped[int] = mapped_column(ForeignKey("photos.id"), primary_key=True)
    quality_label: Mapped[str] = mapped_column(String)
    notes: Mapped[str | None] = mapped_column(String, nullable=True)
    updated_at: Mapped[datetime.datetime] = mapped_column(DateTime, default=_now, onupdate=_now)

    photo: Mapped["Photo"] = relationship(back_populates="manual_label")


class QualityReason(Base):
    __tablename__ = "quality_reasons"
    __table_args__ = (UniqueConstraint("photo_id", "reason", "source", name="uq_photo_reason_source"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    photo_id: Mapped[int] = mapped_column(ForeignKey("photos.id"), index=True)
    reason: Mapped[str] = mapped_column(String, index=True)
    source: Mapped[str] = mapped_column(String, default="AUTOMATED")  # AUTOMATED | MANUAL

    photo: Mapped["Photo"] = relationship(back_populates="reasons")


class Person(Base):
    __tablename__ = "people"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String, unique=True, index=True)
    # Marked by the user: listed first in the People section (None on older rows = no).
    favorite: Mapped[bool | None] = mapped_column(Boolean, default=False, nullable=True)
    # A face the user doesn't care about (e.g. a stranger seen at a few events), kept as
    # a nameless person so its look-alikes are matched to it -- and stay out of the
    # groups to name -- instead of being suggested again. Never listed or searched.
    ignored: Mapped[bool | None] = mapped_column(Boolean, default=False, nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(DateTime, default=_now)

    photos: Mapped[list["PhotoPerson"]] = relationship(back_populates="person", cascade="all, delete-orphan")


class PhotoPerson(Base):
    __tablename__ = "photo_people"
    __table_args__ = (UniqueConstraint("photo_id", "person_id", name="uq_photo_person"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    photo_id: Mapped[int] = mapped_column(ForeignKey("photos.id"), index=True)
    person_id: Mapped[int] = mapped_column(ForeignKey("people.id"), index=True)
    created_at: Mapped[datetime.datetime] = mapped_column(DateTime, default=_now)

    photo: Mapped["Photo"] = relationship(back_populates="people")
    person: Mapped["Person"] = relationship(back_populates="photos")


class Album(Base):
    """A named set of photos the user puts together across folders. Lives only in this
    database: nothing is written into the photo files, and deleting an album removes
    only the album and its list, never a photo or a file."""

    __tablename__ = "albums"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String, unique=True, index=True)
    created_at: Mapped[datetime.datetime] = mapped_column(DateTime, default=_now)

    photos: Mapped[list["AlbumPhoto"]] = relationship(back_populates="album", cascade="all, delete-orphan")


class AlbumPhoto(Base):
    """A photo in an album. Hangs on the photo's row like marks, ratings and people do,
    so it survives rescans, and follows the photo when it is moved or renamed (the row
    follows its file: app/scanner/moved.py) or its file is rewritten (rotation, metadata)."""

    __tablename__ = "album_photos"
    __table_args__ = (UniqueConstraint("album_id", "photo_id", name="uq_album_photo"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    album_id: Mapped[int] = mapped_column(ForeignKey("albums.id", ondelete="CASCADE"), index=True)
    photo_id: Mapped[int] = mapped_column(ForeignKey("photos.id", ondelete="CASCADE"), index=True)
    added_at: Mapped[datetime.datetime] = mapped_column(DateTime, default=_now)

    album: Mapped["Album"] = relationship(back_populates="photos")
    photo: Mapped["Photo"] = relationship(back_populates="album_links")


class Face(Base):
    """A face found in a picture (app/scanner/face_job.py), and who it is.

    Keyed by content hash like tag_decisions, not by photo row: the face belongs to the
    picture, so it -- and the name the user gave it -- survives rescans and moves, and
    exact copies share it. A metadata edit (new hash, same picture) carries it over
    (routes_metadata._content_changed). photo_people (photo-id keyed) is not used.

    person_source: "user" = named by the user (one face, or a group they named);
    "auto" = matched to a named person by similarity, not confirmed yet;
    "not_face" = the user said this isn't a face (left out of counts and groups).
    """

    __tablename__ = "faces"
    __table_args__ = (UniqueConstraint("sha256", "number", name="uq_face_sha_number"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sha256: Mapped[str] = mapped_column(String, index=True)
    number: Mapped[int] = mapped_column(Integer)  # 0, 1, ... within the picture; names the crop file
    # Box as fractions (0-1) of the upright picture's width/height, so it fits any size shown.
    x: Mapped[float] = mapped_column(Float)
    y: Mapped[float] = mapped_column(Float)
    w: Mapped[float] = mapped_column(Float)
    h: Mapped[float] = mapped_column(Float)
    score: Mapped[float] = mapped_column(Float)  # detector confidence
    size_px: Mapped[int] = mapped_column(Integer)  # shorter box side in the image looked at
    turned: Mapped[int] = mapped_column(Integer, default=0)  # degrees the picture was turned to find it
    descriptor: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)  # 128 float32, unit length
    person_id: Mapped[int | None] = mapped_column(ForeignKey("people.id", ondelete="SET NULL"), index=True, nullable=True)
    person_source: Mapped[str | None] = mapped_column(String, nullable=True)
    match_score: Mapped[float | None] = mapped_column(Float, nullable=True)  # similarity behind an "auto" match
    # JSON list of person ids the user said this face is NOT (never matched to them again).
    rejected: Mapped[str | None] = mapped_column(String, nullable=True)
    # True = the crop file was deleted while the face was ignored (app/ignored_faces.py).
    crop_removed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    group_key: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)  # unnamed look-alikes
    # JSON of the five landmarks and the sharpness (scanner/faces.face_measures); "" = none
    # could be read (found turned, or not found again); None = not looked at yet.
    measures: Mapped[str | None] = mapped_column(String, nullable=True)
    # Sharpness of the stored crop (scanner/faces.crop_sharpness); None = not measured yet
    # (faces from before it was kept get it from their crop in the next face search).
    sharpness: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(DateTime, default=_now)


class FaceScan(Base):
    """Pictures the face search has looked at (also those without faces), by content hash."""

    __tablename__ = "face_scans"

    sha256: Mapped[str] = mapped_column(String, primary_key=True)
    faces: Mapped[int] = mapped_column(Integer, default=0)
    source: Mapped[str] = mapped_column(String)  # "preview" | "original"
    scanned_at: Mapped[datetime.datetime] = mapped_column(DateTime, default=_now)


class ScanJob(Base):
    """Persisted scan progress so state survives an app restart (spec section 7/23)."""

    __tablename__ = "scan_jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    root_path: Mapped[str] = mapped_column(String)
    status: Mapped[str] = mapped_column(String, default="PENDING")  # PENDING|RUNNING|PAUSED|CANCELLED|COMPLETED|ERROR
    total_discovered: Mapped[int] = mapped_column(Integer, default=0)
    total_processed: Mapped[int] = mapped_column(Integer, default=0)
    total_errors: Mapped[int] = mapped_column(Integer, default=0)
    current_file: Mapped[str | None] = mapped_column(String, nullable=True)
    started_at: Mapped[datetime.datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime.datetime] = mapped_column(DateTime, default=_now, onupdate=_now)
    error_message: Mapped[str | None] = mapped_column(String, nullable=True)


class DeletionAudit(Base):
    """Record of every requested/confirmed deletion, per spec section 19/20/31.

    Rows are written ONLY by app/safe_file_operations.py. This table exists to make
    every original-file deletion this app ever performs traceable after the fact,
    independent of whether it succeeded.
    """

    __tablename__ = "deletion_audit"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # Emptied (SET NULL) when "Sync library" removes the photo's row: the audit record
    # itself is kept, and original_path still says which file it was.
    photo_id: Mapped[int | None] = mapped_column(ForeignKey("photos.id", ondelete="SET NULL"), index=True, nullable=True)
    original_path: Mapped[str] = mapped_column(String)
    requested_at: Mapped[datetime.datetime] = mapped_column(DateTime, default=_now)
    confirmed_at: Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)
    result: Mapped[str] = mapped_column(String, default="PENDING")  # PENDING | SUCCESS | FAILED
    error_message: Mapped[str | None] = mapped_column(String, nullable=True)
    # Set only for a mass-delete (spec section 19: batch delete needs its own review
    # screen + one final confirmation); groups the per-photo audit rows of one batch.
    # None for a single-photo delete.
    batch_id: Mapped[str | None] = mapped_column(String, index=True, nullable=True)


class RenameAudit(Base):
    """Every file rename this app does (photos and their .xmp sidecars), one row per
    file, grouped by batch -- so each batch can be undone, also after a restart.
    Rows are written by app/api/routes_rename.py around app/safe_file_operations.rename_file."""

    __tablename__ = "rename_audit"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    batch_id: Mapped[str] = mapped_column(String, index=True)
    # None for a sidecar file, or once "Sync library" removed the photo's row.
    photo_id: Mapped[int | None] = mapped_column(ForeignKey("photos.id", ondelete="SET NULL"), index=True, nullable=True)
    old_path: Mapped[str] = mapped_column(String)
    new_path: Mapped[str] = mapped_column(String)
    template: Mapped[str | None] = mapped_column(String, nullable=True)
    # RENAMED | FAILED | UNDONE | UNDO_FAILED
    status: Mapped[str] = mapped_column(String, default="RENAMED")
    error_message: Mapped[str | None] = mapped_column(String, nullable=True)
    renamed_at: Mapped[datetime.datetime] = mapped_column(DateTime, default=_now)
    undone_at: Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)


class MetadataAudit(Base):
    """Every metadata edit written to a file (one row per file), with the values before,
    so a batch can be undone. Written by app/api/routes_metadata.py around
    app/safe_file_operations.write_metadata."""

    __tablename__ = "metadata_audit"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    batch_id: Mapped[str] = mapped_column(String, index=True)
    photo_id: Mapped[int | None] = mapped_column(ForeignKey("photos.id", ondelete="SET NULL"), index=True, nullable=True)
    target_path: Mapped[str] = mapped_column(String)  # the photo, or its .xmp sidecar
    change: Mapped[str] = mapped_column(String)  # JSON: what was asked
    before: Mapped[str] = mapped_column(String)  # JSON: the fields' values before
    sidecar_created: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String, default="WRITTEN")  # WRITTEN | FAILED | UNDONE | UNDO_FAILED
    error_message: Mapped[str | None] = mapped_column(String, nullable=True)
    written_at: Mapped[datetime.datetime] = mapped_column(DateTime, default=_now)
    undone_at: Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)


class RotationAudit(Base):
    """Record of every applied (or attempted) real file rotation.

    Rotation is a real, mostly-permanent modification of the original file, so
    -- like deletion -- every attempt is logged here, success or failure. Rows
    are written ONLY by app/safe_file_operations.py.
    """

    __tablename__ = "rotation_audit"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # Emptied (SET NULL) when "Sync library" removes the photo's row: the audit record
    # itself is kept, and original_path still says which file it was.
    photo_id: Mapped[int | None] = mapped_column(ForeignKey("photos.id", ondelete="SET NULL"), index=True, nullable=True)
    original_path: Mapped[str] = mapped_column(String)
    direction: Mapped[str] = mapped_column(String)  # LEFT | RIGHT
    requested_at: Mapped[datetime.datetime] = mapped_column(DateTime, default=_now)
    applied_at: Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)
    result: Mapped[str] = mapped_column(String, default="PENDING")  # PENDING | SUCCESS | FAILED | UNSUPPORTED_FORMAT
    error_message: Mapped[str | None] = mapped_column(String, nullable=True)
    old_sha256: Mapped[str | None] = mapped_column(String, nullable=True)
    new_sha256: Mapped[str | None] = mapped_column(String, nullable=True)
    batch_id: Mapped[str | None] = mapped_column(String, index=True, nullable=True)


class TagDecision(Base):
    """The user's verdict on an automatic tag -- remembered so detection doesn't put a
    dismissed tag back, and kept with the signal behind the tag so thresholds (or a
    model) can later be tuned on these decisions.

    Photos are identified by content hash, not row id: the decision is about the
    picture, survives rescans and moves, and a changed file (e.g. rotated) is
    rightly a new question. kind/decision values:
      - duplicate / dismissed: sha256 and other_sha256 are "not duplicates". For an
        exact duplicate both are the same hash: "keeping these copies is intended".
      - rotation / dismissed: the suggestion for sha256 is wrong.
      - rotation / accepted: the user applied the suggestion.
      - blur / sharp, blurry, cleared: the user's own judgement of focus, with what
        the old and new blur checks said at that moment.
    """

    __tablename__ = "tag_decisions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String, index=True)  # "duplicate" | "rotation"
    decision: Mapped[str] = mapped_column(String)  # "dismissed" | "accepted"
    sha256: Mapped[str] = mapped_column(String, index=True)
    other_sha256: Mapped[str | None] = mapped_column(String, index=True, nullable=True)
    photo_id: Mapped[int | None] = mapped_column(ForeignKey("photos.id", ondelete="SET NULL"), nullable=True)
    other_photo_id: Mapped[int | None] = mapped_column(ForeignKey("photos.id", ondelete="SET NULL"), nullable=True)
    # JSON: what the tag was based on, e.g. {"status": "POSSIBLE_VISUAL_DUPLICATE",
    # "hamming": 5} or {"degrees": 90, "source": "faces"}.
    signal: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(DateTime, default=_now)
