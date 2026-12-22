"""Face search: model setup, finding faces, naming people, and face crops."""

from __future__ import annotations

import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import face_labels, face_models, ignored_faces, model_switches
from app.config import AppConfig
from app.db.crud import photo_in_library
from app.db.models import Face, FaceScan, Person, Photo
from app.deps import get_config, get_session, require_model
from app.scanner.face_job import face_controller, regroup_controller, waiting_for_search
from app.scanner.faces import crop_path
from app.scanner.job_manager import scan_controller
from app.volumes import connected_sources

router = APIRouter(prefix="/api/faces", tags=["faces"])


def _scope(config: AppConfig) -> list[str]:
    return connected_sources(config.source_directories)


@router.get("/status")
def faces_status(session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    library = photo_in_library(_scope(config))
    analyzed = select(Photo.sha256).where(library, Photo.scan_status == "ANALYZED", Photo.sha256.is_not(None))
    pictures = session.execute(select(func.count(func.distinct(Photo.sha256))).where(
        library, Photo.scan_status == "ANALYZED", Photo.sha256.is_not(None))).scalar_one()
    looked_at = session.execute(select(func.count()).select_from(FaceScan).where(
        FaceScan.sha256.in_(analyzed), FaceScan.sha256.not_in(waiting_for_search()))).scalar_one()
    faces = session.execute(select(func.count()).select_from(Face).where(Face.sha256.in_(analyzed))).scalar_one()
    return {
        "model": face_models.status(config),
        "enabled": model_switches.enabled(config, "faces"),
        "job": face_controller.status(),
        "library_pictures": pictures,
        "looked_at": looked_at,
        "not_looked_at": max(0, pictures - looked_at),
        "faces": faces,
        "unnamed_groups": face_labels.group_count(session, _scope(config)),
        # As many as the Ignored tab counts: those with faces in the library.
        "ignored": session.execute(select(func.count(func.distinct(Face.person_id))).join(Person, Face.person_id == Person.id)
                                   .where(Person.ignored.is_(True), Face.sha256.in_(analyzed))).scalar_one(),
    }


@router.get("/news")
def faces_news(since: datetime.datetime | None = None, session: Session = Depends(get_session),
               config: AppConfig = Depends(get_config)):
    """Faces found since `since` (UTC, as `now` of an earlier answer); none without it."""
    if since is None:
        return {**face_labels.news(session, _scope(config), datetime.datetime.max), "faces": 0}
    return face_labels.news(session, _scope(config), since.replace(tzinfo=None))


@router.post("/model/download")
def download_models(config: AppConfig = Depends(get_config)):
    """Fetch the two models (39 MB) once -- only ever on the user's explicit click."""
    if face_models.is_ready(config):
        return face_models.status(config)
    try:
        face_models.download(config)
    except Exception as exc:  # noqa: BLE001 - network or fingerprint problem, shown to the user
        raise HTTPException(502, f"Couldn't download the face models: {exc}") from exc
    return face_models.status(config)


class FindRequest(BaseModel):
    everything: bool = False  # the whole library, not only photos scanned since setup


@router.post("/find")
def find_faces(body: FindRequest | None = None, config: AppConfig = Depends(get_config)):
    if scan_controller.is_running():
        raise HTTPException(409, "A scan is running; face search starts by itself when it's done.")
    require_model(config, "faces")
    if not face_models.is_ready(config):
        raise HTTPException(409, "The face models aren't installed yet.")
    try:
        face_controller.start(config, _scope(config), everything=bool(body and body.everything))
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    return face_controller.status()


@router.get("/people")
def list_people(session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    return {"people": face_labels.people(session, _scope(config))}


@router.get("/groups")
def list_groups(all: bool = Query(False), session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    return face_labels.groups(session, _scope(config), include_small=all)


class NameRequest(BaseModel):
    face_ids: list[int] = Field(min_length=1, max_length=5000)
    name: str
    not_them: list[int] = Field(default_factory=list, max_length=5000)


def _match_later(session: Session, config: AppConfig) -> None:
    """Saves the answer now and has all other faces matched again in the background
    (see /regrouping), which takes seconds in a big library."""
    session.commit()  # before the background work reads it
    regroup_controller.request(_scope(config))


@router.post("/name")
def name_faces(body: NameRequest, session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    try:
        result = face_labels.name_faces(session, _scope(config), body.face_ids, body.name, body.not_them, regroup=False)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    _match_later(session, config)
    return result


class IgnoreRequest(BaseModel):
    face_ids: list[int] = Field(min_length=1, max_length=5000)
    not_them: list[int] = Field(default_factory=list, max_length=5000)


@router.post("/ignore")
def ignore_faces(body: IgnoreRequest, session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    """Never suggest these faces again, nor faces that look like them (undo: DELETE
    /people/{ignored_id})."""
    result = face_labels.ignore_faces(session, _scope(config), body.face_ids, body.not_them, regroup=False)
    _match_later(session, config)
    return result


class IgnoreGroupsRequest(BaseModel):
    groups: list[IgnoreRequest] = Field(min_length=1, max_length=500)


@router.post("/ignore-groups")
def ignore_groups(body: IgnoreGroupsRequest, session: Session = Depends(get_session),
                  config: AppConfig = Depends(get_config)):
    """Ignores several groups in one go (each one separately, see face_labels)."""
    result = face_labels.ignore_groups(session, _scope(config), [(g.face_ids, g.not_them) for g in body.groups],
                                       regroup=False)
    _match_later(session, config)
    return result


@router.get("/ignored")
def list_ignored(session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    """How many people and faces are ignored, what their pictures take up, how much of
    that can go, and the biggest groups."""
    return ignored_faces.overview(session, config, _scope(config))


class FreeSpaceRequest(BaseModel):
    faces: int = Field(ge=1)  # as many as the user confirmed; anything else is refused


@router.post("/ignored/free-space")
def free_ignored_space(body: FreeSpaceRequest, session: Session = Depends(get_session),
                       config: AppConfig = Depends(get_config)):
    """Permanently deletes the pictures of ignored faces that aren't kept as examples.
    Only ever on the user's confirmed click."""
    if scan_controller.is_running() or face_controller.is_running():
        raise HTTPException(409, "A scan or face search is running. Try again when it's done.")
    try:
        return ignored_faces.free_space(session, config, _scope(config), body.faces)
    except ignored_faces.ListChanged as exc:
        raise HTTPException(409, str(exc)) from exc


class CorrectRequest(BaseModel):
    action: Literal["name", "confirm", "not", "not_face", "face", "ignore"]
    name: str | None = None


@router.post("/{face_id}/correct")
def correct_face(face_id: int, body: CorrectRequest, session: Session = Depends(get_session),
                 config: AppConfig = Depends(get_config)):
    """Answers as soon as this face is saved (see _match_later)."""
    try:
        face_labels.correct_face(session, _scope(config), face_id, body.action, body.name, regroup=False)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    _match_later(session, config)
    sha = session.get(Face, face_id).sha256
    return {"faces": face_labels.faces_of_photo(session, sha),
            "face_count": session.execute(select(Photo.face_count).where(Photo.sha256 == sha).limit(1)).scalar()}


@router.get("/regrouping")
def regrouping():
    """Whether other faces' suggestions are still being brought up to date after an answer."""
    return {"pending": regroup_controller.is_running()}


class RenameRequest(BaseModel):
    name: str


@router.get("/people/{person_id}/faces")
def person_faces(person_id: int, session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    try:
        return face_labels.person_faces(session, _scope(config), person_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


class RejectRequest(BaseModel):
    face_ids: list[int] = Field(min_length=1, max_length=5000)
    person_id: int


@router.post("/reject")
def reject_faces(body: RejectRequest, session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    """These faces are not that person (remembered: never suggested for them again)."""
    result = face_labels.reject_faces(session, _scope(config), body.face_ids, body.person_id, regroup=False)
    _match_later(session, config)
    return result


@router.patch("/people/{person_id}")
def rename_person(person_id: int, body: RenameRequest, session: Session = Depends(get_session),
                  config: AppConfig = Depends(get_config)):
    try:
        return face_labels.rename_person(session, _scope(config), person_id, body.name)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


class FavoriteRequest(BaseModel):
    favorite: bool


@router.post("/people/{person_id}/favorite")
def set_favorite(person_id: int, body: FavoriteRequest, session: Session = Depends(get_session)):
    try:
        face_labels.set_favorite(session, person_id, body.favorite)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {"ok": True}


@router.delete("/people/{person_id}")
def remove_person(person_id: int, session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    """Forgets a name (only in the app); its faces become unnamed again."""
    face_labels.remove_person(session, _scope(config), person_id)
    return {"ok": True}


# Crops are named by content hash and face number, so a face's picture never changes.
_CACHE_FOREVER = {"Cache-Control": "public, max-age=31536000, immutable"}


@router.get("/{face_id}/crop")
def face_crop(face_id: int, session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    face = session.get(Face, face_id)
    if face is None:
        raise HTTPException(404, "No such face")
    path = crop_path(config.face_crops_dir, face.sha256, face.number)
    if not path.exists():
        raise HTTPException(404, "This face's picture isn't cached")
    return FileResponse(path, media_type="image/jpeg", headers=_CACHE_FOREVER)
