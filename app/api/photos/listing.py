"""Listing, searching and counting photos: GET /api/photos, /stats and /facets."""

from __future__ import annotations

import os
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.api.photos.common import MAX_BULK_PHOTOS, MAX_BULK_ROTATE, BulkIdsRequest, _preview_url, _summary, logger
from app.config import AppConfig
from app.db.crud import directory_within, like_escape, photo_in_library, photo_is_present
from app.db.models import (
    QUALITY_LABELS,
    AlbumPhoto,
    Face,
    ManualLabel,
    Person,
    Photo,
    QualityAnalysis,
    QualityReason,
)
from app.deps import get_config, get_session
from app import content_models, keywords, model_switches, search_query
from app.content_search import content_index
from app.tag_decisions import BLUR_VERDICTS
from app.volumes import connected_sources

router = APIRouter(prefix="/api/photos", tags=["photos"])

_SORT_OPTIONS = {
    "score_asc": lambda: (QualityAnalysis.overall_quality_score.asc().nulls_first()),
    "score_desc": lambda: (QualityAnalysis.overall_quality_score.desc().nulls_last()),
    "capture_date_desc": lambda: (Photo.capture_date.desc().nulls_last()),
    "capture_date_asc": lambda: (Photo.capture_date.asc().nulls_first()),
    "filename": lambda: (Photo.filename.asc()),
    "file_size_desc": lambda: (Photo.file_size.desc()),
    "file_size_asc": lambda: (Photo.file_size.asc()),
    "resolution_desc": lambda: ((Photo.width * Photo.height).desc().nulls_last()),
    "resolution_asc": lambda: ((Photo.width * Photo.height).asc().nulls_first()),
    "recently_analyzed": lambda: (QualityAnalysis.analysis_timestamp.desc().nulls_last()),
    "recently_manual": lambda: (ManualLabel.updated_at.desc().nulls_last()),
    # A fixed pseudo-random order (stable across pages): an unbiased sample to judge,
    # e.g. sharp/blurry verdicts for measuring the blur check.
    "shuffled": lambda: ((Photo.id * 2654435761) % 4294967291),
    "blur_desc": lambda: (Photo.blur_probability.desc().nulls_last()),
    # Where the learned blur check is least sure: the verdicts that teach it the most.
    "blur_unsure": lambda: (func.abs(Photo.blur_probability - 0.5).asc().nulls_last()),
}


def bad_blur_clause(threshold: float):
    """WHERE clause for the bad-blur filter: judged bad blur, or rated at least
    `threshold` likely badly blurred and not judged sharp or soft-but-keep."""
    return (Photo.blur_verdict == "BAD") | (
        (Photo.blur_probability >= threshold)
        & (Photo.blur_verdict.is_(None) | Photo.blur_verdict.in_(("BAD", "BLURRY")))
    )


def _searchable_directory(roots: list[str] | None):
    """The photo's folder from its library folder's name on ("Pictures/2024/Holiday" of
    "/Users/me/Pictures/2024/Holiday"), so words don't match the path above it."""
    whens = []
    for root in sorted((r.rstrip("/") for r in roots or [] if r.rstrip("/")), key=len, reverse=True):
        parent = os.path.dirname(root)
        whens.append((directory_within(root), func.substr(Photo.directory, len(parent.rstrip("/")) + 2)))
    return case(*whens, else_=Photo.directory) if whens else Photo.directory


def _words_match(search: str, roots: list[str] | None = None):
    """WHERE clause: the search text is in the photo's name, folder (within the
    library), metadata or people."""
    pattern = f"%{like_escape(search.strip())}%"
    return (
        Photo.filename.ilike(pattern, escape="\\") | _searchable_directory(roots).ilike(pattern, escape="\\")
        | Photo.metadata_text.ilike(pattern, escape="\\")  # title, caption, keywords, place, ...
        | Photo.sha256.in_(  # the names of the people in it
            select(Face.sha256).join(Person, Face.person_id == Person.id)
            .where(Person.name.ilike(pattern, escape="\\"), Person.ignored.is_not(True))
        )
    )


def _photo_date():
    """The date a photo counts by (year filter, date search, years offered): its capture date only.
    The file date is not used: for copied, downloaded or messaged photos it is the day they
    arrived, not the day they were taken. Photos without a capture date have no date."""
    return Photo.capture_date


def _date_clause(date: tuple[int, int | None]):
    year, month = date
    if month is None:
        return func.strftime("%Y", _photo_date()) == f"{year:04d}"
    return func.strftime("%Y-%m", _photo_date()) == f"{year:04d}-{month:02d}"


def _person_photos(session: Session, name: str, exact: bool):
    """Photos with a (not ignored) person of that name, or whose name contains it --
    None without such a person. Compared in Python: SQLite only ignores the case of
    ASCII letters (Möö, Ölaf)."""
    wanted = " ".join(name.split()).casefold()
    people = session.execute(select(Person.id, Person.name).where(Person.ignored.is_not(True))).all()
    ids = [i for i, n in people if (n.casefold() == wanted if exact else wanted in n.casefold())]
    if not ids:
        return None
    return Photo.sha256.in_(select(Face.sha256).where(Face.person_id.in_(ids)))


def _search_clause(session: Session, config: AppConfig | None, search: str | None,
                   content: bool) -> tuple[object | None, dict[str, float]]:
    """(WHERE clause, {sha256: score} of the content matches to sort by) for the search
    text, see app/search_query.py. Plain words search as before; a person's exact name,
    or a #tag, finds that person's photos."""
    query = search_query.parse(search or "")
    if not query:
        return None, {}
    roots = config.source_directories if config is not None else None
    if search_query.is_plain(query):
        text = query[0][0].text
        person = _person_photos(session, text, exact=True)
        if person is not None:  # "Alice": the person, not every folder under /Users/alice
            return person, {}
        scores = _content_matches(session, config, text, content)
        clause = _words_match(text, roots)
        return (clause | Photo.sha256.in_(list(scores)) if scores else clause), scores

    def term_clause(term: search_query.Term):
        if term.date is not None:
            return _date_clause(term.date)
        if term.tag:
            person = _person_photos(session, term.text, exact=True)
            if person is None:
                person = _person_photos(session, term.text, exact=False)
            if person is not None:
                return person
        scores = _content_matches(session, config, term.text, content)  # also a #keyword
        if term.tag and model_switches.enabled(config, "keywords") and keywords.keyword_for_text(term.text) is not None:
            return Photo.sha256.in_(list(scores))
        clause = _words_match(term.text, roots)
        return clause | Photo.sha256.in_(list(scores)) if scores else clause

    groups = []
    for group in query:
        parts = [term_clause(t) for t in group]
        # NOT: a CASE, since NOT of a NULL (no metadata, say) is NULL and would drop the photo.
        parts = [case((p, False), else_=True) if t.negated else p for t, p in zip(group, parts)]
        groups.append(and_(*parts))
    return or_(*groups), {}


def _content_matches(session: Session, config: AppConfig | None, search: str | None, enabled: bool) -> dict[str, float]:
    """{sha256: score} of the library photos that show what the search text says (best
    first); empty without search text, with content search off or not set up yet."""
    if not (enabled and config is not None and search and search.strip()
            and model_switches.enabled(config, "content") and content_models.is_ready(config)):
        return {}
    shas = select(Photo.sha256).where(photo_in_library(_library_scope(config)), Photo.sha256.is_not(None)).distinct()
    library = list(session.execute(shas).scalars())
    try:
        keyword = keywords.keyword_for_text(search) if model_switches.enabled(config, "keywords") else None
        if keyword is not None:  # a trained keyword: the user's answers and its own model
            return keywords.photos_with(config, session, keyword.key, library)
        return content_index.search(config, search, library)
    except Exception:  # noqa: BLE001 - a broken model must not break the word search
        logger.exception("Content search failed for %r", search)
        return {}


def _apply_filters(
    stmt,
    quality: str | None,
    reason: str | None,
    manual: bool | None,
    directory: str | None,
    year: int | None,
    file_type: str | None,
    analyzed: bool | None,
    error: bool | None,
    duplicate_status: str | None = None,
    duplicate_group: str | None = None,
    needs_rotation: bool | None = None,
    mark: str | None = None,
    rating: str | None = None,
    search_clause=None,
    scope: list[str] | None = None,
    faces: str | None = None,
    blur_verdict: str | None = None,
    include_subfolders: bool = True,
    people: str | None = None,
    bad_blur: bool | None = None,
    bad_blur_threshold: float = 0.8,
    album: int | None = None,
):
    stmt = stmt.where(photo_in_library(scope))
    if album is not None:  # the photos the user put in this album (app/api/routes_albums.py)
        stmt = stmt.where(Photo.id.in_(select(AlbumPhoto.photo_id).where(AlbumPhoto.album_id == album)))
    if quality:
        stmt = stmt.where(Photo.effective_quality_label == quality.upper())
    if manual is not None:
        stmt = stmt.where(Photo.is_manual_override == manual)
    if directory:
        # Like Lightroom's "Show photos in subfolders": off, only the photos lying
        # directly in the folder (e.g. a year folder's loose photos, not its events).
        stmt = stmt.where(directory_within(directory) if include_subfolders else Photo.directory == directory.rstrip("/"))
    if search_clause is not None:  # see _search_clause
        stmt = stmt.where(search_clause)
    if file_type:
        stmt = stmt.where(Photo.extension == (file_type if file_type.startswith(".") else f".{file_type}").lower())
    if analyzed is True:  # a video counts as read: it is never analysed further
        stmt = stmt.where(Photo.scan_status.in_(("ANALYZED", "VIDEO")))
    elif analyzed is False:
        stmt = stmt.where(Photo.scan_status.not_in(("ANALYZED", "VIDEO")))
    if error is True:
        stmt = stmt.where(Photo.scan_status == "ERROR")
    if year:
        stmt = stmt.where(func.strftime("%Y", _photo_date()) == str(year))
    if reason:
        stmt = stmt.where(
            Photo.id.in_(select(QualityReason.photo_id).where(QualityReason.reason == reason.upper()))
        )
    if duplicate_status and duplicate_status.upper() == "BW_COLOUR_DUPLICATE":
        # Every photo with a B&W/colour twin, also when its badge shows exact/visual.
        stmt = stmt.where(Photo.bw_group_id.is_not(None))
    elif duplicate_status:
        stmt = stmt.where(Photo.duplicate_status == duplicate_status.upper())
    if duplicate_group:
        # A visual group also holds photos whose own badge says "exact duplicate".
        stmt = stmt.where(
            (Photo.duplicate_group_id == duplicate_group) | (Photo.visual_group_id == duplicate_group)
            | (Photo.bw_group_id == duplicate_group) | (Photo.raw_pair_id == duplicate_group)
        )
    if needs_rotation is True:
        stmt = stmt.where(Photo.suggested_rotation.is_not(None))
    elif needs_rotation is False:
        stmt = stmt.where(Photo.suggested_rotation.is_(None))
    if faces:
        if faces == "yes":
            stmt = stmt.where(Photo.face_count > 0)
        elif faces == "no":
            stmt = stmt.where(Photo.face_count == 0)
        elif faces == "unknown":
            stmt = stmt.where(Photo.face_count.is_(None))
        else:
            raise HTTPException(400, "faces must be one of yes, no, unknown")
    if people:
        # "With Alice and Ben": every person listed is in the photo (named or suggested).
        try:
            person_ids = {int(v) for v in people.split(",") if v.strip()}
        except ValueError:
            raise HTTPException(400, "people must be a comma-separated list of person ids") from None
        for person_id in person_ids:
            stmt = stmt.where(Photo.sha256.in_(select(Face.sha256).where(Face.person_id == person_id)))
    if mark:
        wanted = mark.upper()
        if wanted == "NONE":
            stmt = stmt.where(Photo.review_mark.is_(None))
        elif wanted in ("DELETE", "KEEP"):
            stmt = stmt.where(Photo.review_mark == wanted)
        else:
            raise HTTPException(400, "mark must be one of DELETE, KEEP, NONE")
    if rating:
        wanted_rating = rating.lower()
        if wanted_rating == "none":
            stmt = stmt.where(Photo.rating.is_(None))
        elif wanted_rating in ("1", "2", "3", "4", "5"):
            stmt = stmt.where(Photo.rating == int(wanted_rating))
        else:
            raise HTTPException(400, "rating must be 1-5 or 'none'")
    if bad_blur:
        stmt = stmt.where(bad_blur_clause(bad_blur_threshold))
    if blur_verdict:
        wanted = blur_verdict.upper()
        if wanted == "NONE":
            stmt = stmt.where(Photo.blur_verdict.is_(None))
        elif wanted in BLUR_VERDICTS:
            stmt = stmt.where(Photo.blur_verdict == wanted)
        else:
            raise HTTPException(400, f"blur_verdict must be one of {', '.join(BLUR_VERDICTS)}, NONE")
    return stmt


def _library_scope(config: AppConfig | None) -> list[str] | None:
    """The folders the UI works on: connected source folders. None (no restriction)
    when called directly without a config, e.g. from scripts and tests."""
    return connected_sources(config.source_directories) if config is not None else None


def _search_order(search: str | None, content_scores: dict[str, float], roots: list[str] | None = None) -> list:
    """With content matches: photos whose words match first (in the chosen order), then
    the ones that only show it, best match first."""
    if not content_scores:
        return []
    rank = {sha: i for i, sha in enumerate(content_scores)}
    return [case((_words_match(search, roots), 0), else_=1), case(rank, value=Photo.sha256, else_=len(rank))]


def _show_list(session: Session, stmt, order: list) -> dict:
    """The photos of `stmt` for the viewer: all of them (no pages) with just what it needs,
    without the ones marked for deletion."""
    rows = session.execute(
        stmt.with_only_columns(Photo.id, Photo.filename, Photo.sha256, Photo.scan_status)
        .where(Photo.review_mark.is_distinct_from("DELETE")).order_by(*order)
    ).all()
    return {"photos": [
        {"id": r.id, "filename": r.filename, "is_video": r.scan_status == "VIDEO",
         "url": f"/api/photos/{r.id}/video" if r.scan_status == "VIDEO" else _preview_url(r)} for r in rows
    ]}


class ShowRequest(BulkIdsRequest):
    sort: str = "score_asc"


@router.post("/show")
def show_photos(
    body: ShowRequest,
    session: Session = Depends(get_session),
    config: Annotated[AppConfig | None, Depends(get_config)] = None,
):
    """The viewer's list for selected photos. For what the grid shows: GET ?show=true."""
    if body.sort not in _SORT_OPTIONS:
        raise HTTPException(400, f"Unknown sort option '{body.sort}'. Valid: {sorted(_SORT_OPTIONS)}")
    stmt = select(Photo).outerjoin(QualityAnalysis).outerjoin(ManualLabel).where(photo_in_library(_library_scope(config)))
    wanted = set(body.photo_ids)
    shown = _show_list(session, stmt, [_SORT_OPTIONS[body.sort](), Photo.id])
    return {"photos": [p for p in shown["photos"] if p["id"] in wanted]}


@router.get("")
def list_photos(
    session: Session = Depends(get_session),
    config: Annotated[AppConfig | None, Depends(get_config)] = None,
    quality: str | None = Query(None),
    reason: str | None = Query(None),
    manual: bool | None = Query(None),
    directory: str | None = Query(None),
    year: int | None = Query(None),
    file_type: str | None = Query(None),
    analyzed: bool | None = Query(None),
    error: bool | None = Query(None),
    duplicate_status: str | None = Query(None),
    duplicate_group: str | None = Query(None),
    needs_rotation: bool | None = Query(None),
    # Annotated style (not `= Query(None)`) so code that calls list_photos() directly,
    # without HTTP, and doesn't pass these gets a plain None rather than a Query marker.
    mark: Annotated[str | None, Query()] = None,
    rating: Annotated[str | None, Query()] = None,
    search: Annotated[str | None, Query()] = None,
    faces: Annotated[str | None, Query()] = None,
    blur_verdict: Annotated[str | None, Query()] = None,
    people: Annotated[str | None, Query()] = None,
    album: Annotated[int | None, Query()] = None,
    content: Annotated[bool, Query()] = True,  # with search text: also photos that show it
    bad_blur: Annotated[bool | None, Query()] = None,
    subfolders: Annotated[bool, Query()] = True,
    show: Annotated[bool, Query()] = False,  # the viewer's list instead of a page, see _show_list
    sort: str = Query("score_asc"),
    page: int = Query(1, ge=1),
    page_size: int = Query(60, ge=1, le=500),
):
    if sort not in _SORT_OPTIONS:
        raise HTTPException(400, f"Unknown sort option '{sort}'. Valid: {sorted(_SORT_OPTIONS)}")

    search_clause, content_scores = _search_clause(session, config, search, content)
    base = select(Photo).outerjoin(QualityAnalysis).outerjoin(ManualLabel)
    base = _apply_filters(
        base, quality, reason, manual, directory, year, file_type, analyzed, error,
        duplicate_status=duplicate_status, duplicate_group=duplicate_group, needs_rotation=needs_rotation,
        mark=mark, rating=rating, search_clause=search_clause, scope=_library_scope(config), faces=faces,
        blur_verdict=blur_verdict, include_subfolders=subfolders, people=people,
        bad_blur=bad_blur,
        bad_blur_threshold=(config or AppConfig()).bad_blur_threshold,
        album=album,
    )

    order = [*_search_order(search, content_scores, config.source_directories if config else None), _SORT_OPTIONS[sort](), Photo.id]  # id: stable paging
    if show:
        return _show_list(session, base, order)

    count_stmt = select(func.count()).select_from(base.subquery())
    total = session.execute(count_stmt).scalar_one()

    stmt = (
        base.options(selectinload(Photo.quality_analysis), selectinload(Photo.manual_label), selectinload(Photo.reasons))
        .order_by(*order)
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    photos = session.execute(stmt).scalars().unique().all()

    summaries = [_summary(p) for p in photos]
    for summary, photo in zip(summaries, photos):
        summary["content_score"] = content_scores.get(photo.sha256)
    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "photos": summaries,
        "content_matches": len(content_scores),
    }


@router.get("/stats")
def photo_stats(
    session: Session = Depends(get_session),
    config: Annotated[AppConfig | None, Depends(get_config)] = None,
):
    not_deleted = photo_in_library(_library_scope(config))
    total = session.execute(select(func.count()).select_from(Photo).where(not_deleted)).scalar_one()
    by_label_rows = session.execute(
        select(Photo.effective_quality_label, func.count()).where(not_deleted).group_by(Photo.effective_quality_label)
    ).all()
    by_label = {label: count for label, count in by_label_rows}
    analyzed = session.execute(  # videos count as done: nothing more is read from them
        select(func.count()).where(not_deleted, Photo.scan_status.in_(("ANALYZED", "VIDEO")))).scalar_one()
    errors = session.execute(select(func.count()).where(not_deleted, Photo.scan_status == "ERROR")).scalar_one()
    pending = total - analyzed - errors
    exact_duplicates = session.execute(
        select(func.count()).where(not_deleted, Photo.duplicate_status == "EXACT_DUPLICATE")
    ).scalar_one()
    visual_duplicates = session.execute(
        select(func.count()).where(not_deleted, Photo.duplicate_status == "POSSIBLE_VISUAL_DUPLICATE")
    ).scalar_one()
    bw_colour_duplicates = session.execute(
        select(func.count()).where(not_deleted, Photo.bw_group_id.is_not(None))
    ).scalar_one()
    needs_rotation = session.execute(
        select(func.count()).where(not_deleted, Photo.suggested_rotation.is_not(None))
    ).scalar_one()
    marked_delete = session.execute(
        select(func.count()).where(not_deleted, Photo.review_mark == "DELETE")
    ).scalar_one()
    marked_keep = session.execute(
        select(func.count()).where(not_deleted, Photo.review_mark == "KEEP")
    ).scalar_one()
    blur_judged = session.execute(
        select(func.count()).where(not_deleted, Photo.blur_verdict.is_not(None))
    ).scalar_one()
    bad_blur = session.execute(
        select(func.count()).where(not_deleted, bad_blur_clause((config or AppConfig()).bad_blur_threshold))
    ).scalar_one()
    return {
        "total": total,
        "analyzed": analyzed,
        "errors": errors,
        "pending": max(0, pending),
        "exact_duplicates": exact_duplicates,
        "possible_visual_duplicates": visual_duplicates,
        "bw_colour_duplicates": bw_colour_duplicates,
        "needs_rotation": needs_rotation,
        "marked_delete": marked_delete,
        "marked_keep": marked_keep,
        "blur_judged": blur_judged,
        "bad_blur": bad_blur,
        "bulk_limit": MAX_BULK_PHOTOS,
        "bulk_rotate_limit": MAX_BULK_ROTATE,
        "by_quality_label": {label: by_label.get(label, 0) for label in QUALITY_LABELS},
    }


@router.get("/facets")
def photo_facets(
    session: Session = Depends(get_session),
    config: Annotated[AppConfig | None, Depends(get_config)] = None,
):
    # Filter options only come from the active library (connected source folders):
    # deleted photos and inactive/unplugged folders must not offer a year, reason or
    # file type that then matches nothing.
    not_deleted = photo_in_library(_library_scope(config))
    directory_rows = session.execute(
        select(Photo.directory, func.count()).where(not_deleted).group_by(Photo.directory)
    ).all()
    directories = [d for d, _ in directory_rows]
    # Present photos outside the library (inactive folders, unplugged drives), so the
    # folder pane can still offer to bring them back.
    all_rows = session.execute(
        select(Photo.directory, func.count()).where(photo_is_present()).group_by(Photo.directory)
    ).all()
    in_library = dict(directory_rows)
    other_directory_counts = {d: n - in_library.get(d, 0) for d, n in all_rows if d and n - in_library.get(d, 0) > 0}
    extensions = session.execute(select(Photo.extension).where(not_deleted).distinct()).scalars().all()
    years = session.execute(
        select(func.strftime("%Y", _photo_date()))
        .where(not_deleted)
        .distinct()
    ).scalars().all()
    reasons = session.execute(
        select(QualityReason.reason).join(Photo, QualityReason.photo_id == Photo.id).where(not_deleted).distinct()
    ).scalars().all()
    return {
        "directories": sorted(d for d in directories if d),
        # Photos directly in each folder; the folder tree sums these up its branches.
        "directory_counts": {d: n for d, n in directory_rows if d},
        "other_directory_counts": other_directory_counts,
        "extensions": sorted(e for e in extensions if e),
        "years": sorted((y for y in years if y), reverse=True),
        "reasons": sorted(r for r in reasons if r),
    }
