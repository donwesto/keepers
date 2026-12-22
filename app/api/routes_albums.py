"""Albums: the user's own named sets of photos, across folders.

Database only: no photo file, sidecar or folder is ever written, moved or deleted
here. Deleting an album removes the album and its list of photos, nothing else.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.routes_photos import MAX_BULK_PHOTOS, BulkIdsRequest
from app.config import AppConfig
from app.db.crud import photo_in_library
from app.db.models import Album, AlbumPhoto, Photo
from app.deps import get_config, get_session
from app.volumes import connected_sources

router = APIRouter(prefix="/api/albums", tags=["albums"])

MAX_NAME_LENGTH = 100


class AlbumNameRequest(BaseModel):
    name: str


def _clean_name(session: Session, name: str, album_id: int | None = None) -> str:
    name = " ".join(name.split())
    if not name:
        raise HTTPException(400, "The album needs a name")
    if len(name) > MAX_NAME_LENGTH:
        raise HTTPException(400, f"Album names can be up to {MAX_NAME_LENGTH} characters")
    clash = session.execute(
        select(Album.id).where(func.lower(Album.name) == name.lower(), Album.id != (album_id or 0))
    ).first()
    if clash:
        raise HTTPException(409, f"There is already an album called “{name}”")
    return name


def _get_album(session: Session, album_id: int) -> Album:
    album = session.get(Album, album_id)
    if album is None:
        raise HTTPException(404, "Album not found")
    return album


def _check_ids(body: BulkIdsRequest) -> list[int]:
    if len(body.photo_ids) > MAX_BULK_PHOTOS:
        raise HTTPException(400, f"At most {MAX_BULK_PHOTOS} photos per request")
    return list(dict.fromkeys(body.photo_ids))


@router.get("")
def list_albums(
    session: Session = Depends(get_session),
    config: Annotated[AppConfig | None, Depends(get_config)] = None,
):
    """Every album, A-Z, with how many of its photos are in the library now (what
    opening it shows)."""
    scope = connected_sources(config.source_directories) if config is not None else None
    counts = dict(session.execute(
        select(AlbumPhoto.album_id, func.count())
        .join(Photo, Photo.id == AlbumPhoto.photo_id)
        .where(photo_in_library(scope))
        .group_by(AlbumPhoto.album_id)
    ).all())
    albums = session.execute(select(Album).order_by(func.lower(Album.name))).scalars().all()
    return {"albums": [{"id": a.id, "name": a.name, "count": counts.get(a.id, 0)} for a in albums]}


@router.post("")
def create_album(body: AlbumNameRequest, session: Session = Depends(get_session)):
    album = Album(name=_clean_name(session, body.name))
    session.add(album)
    session.flush()
    return {"id": album.id, "name": album.name, "count": 0}


@router.patch("/{album_id}")
def rename_album(album_id: int, body: AlbumNameRequest, session: Session = Depends(get_session)):
    album = _get_album(session, album_id)
    album.name = _clean_name(session, body.name, album_id)
    session.flush()
    return {"id": album.id, "name": album.name}


@router.delete("/{album_id}")
def delete_album(album_id: int, session: Session = Depends(get_session)):
    """Removes the album and its list. The photos (rows and files) stay untouched."""
    album = _get_album(session, album_id)
    session.delete(album)
    session.flush()
    return {"deleted": album_id}


@router.post("/{album_id}/photos")
def add_photos(album_id: int, body: BulkIdsRequest, session: Session = Depends(get_session)):
    """Adds photos to the album. Photos already in it, and unknown, deleted or missing
    ones, are skipped."""
    _get_album(session, album_id)
    ids = _check_ids(body)
    present = set(session.execute(
        select(Photo.id).where(Photo.id.in_(ids), Photo.is_deleted.is_(False), Photo.is_missing.is_not(True))
    ).scalars()) if ids else set()
    already = set(session.execute(
        select(AlbumPhoto.photo_id).where(AlbumPhoto.album_id == album_id, AlbumPhoto.photo_id.in_(ids))
    ).scalars()) if ids else set()
    added = [pid for pid in ids if pid in present and pid not in already]
    session.add_all(AlbumPhoto(album_id=album_id, photo_id=pid) for pid in added)
    session.flush()
    return {"added": len(added), "already": len(present & already), "skipped": len(ids) - len(present)}


@router.post("/{album_id}/photos/remove")
def remove_photos(album_id: int, body: BulkIdsRequest, session: Session = Depends(get_session)):
    """Takes photos out of the album. Only the album's list changes."""
    _get_album(session, album_id)
    ids = _check_ids(body)
    links = session.execute(
        select(AlbumPhoto).where(AlbumPhoto.album_id == album_id, AlbumPhoto.photo_id.in_(ids))
    ).scalars().all() if ids else []
    for link in links:
        session.delete(link)
    session.flush()
    return {"removed": len(links)}
