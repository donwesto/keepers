"""The user's names for faces: naming a group, renaming or merging people, correcting
one face -- and the lists the People views show.

Names live only in the app's database (faces / people tables), by content hash, never
in the photos. After every change the unnamed faces are matched and grouped again
(app/scanner/face_job.regroup), so one named face can name its look-alikes too.
"""

from __future__ import annotations

import datetime
import json
import uuid
from collections import defaultdict

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session

from app.db.crud import photo_in_library
from app.db.models import Face, Person, Photo
from app.scanner import face_job

MIN_GROUP_SIZE = 3  # smaller groups (faces seen once or twice) are hidden unless asked for
FACES_PER_GROUP = 24  # shown per group in the "Name faces" dialog


def clean_name(name: str) -> str:
    name = " ".join(name.split())
    if not name:
        raise ValueError("A name can't be empty")
    if len(name) > 80:
        raise ValueError("That name is too long")
    return name


def person_named(session: Session, name: str, create: bool = True) -> Person | None:
    """The person with this name (letter case ignored), created if new."""
    name = clean_name(name)
    person = session.execute(select(Person).where(
        func.lower(Person.name) == name.lower(), Person.ignored.is_not(True))).scalar_one_or_none()
    if person is None and create:
        person = Person(name=name)
        session.add(person)
        session.flush()
    return person


def _rejected(face: Face) -> set[int]:
    return set(json.loads(face.rejected or "[]"))


def _reject(face: Face, person_id: int) -> None:
    face.rejected = json.dumps(sorted(_rejected(face) | {person_id}))


def name_faces(session: Session, scope: list[str] | None, face_ids: list[int], name: str,
               not_them: list[int] = (), regroup: bool = True) -> dict:
    """Gives `face_ids` the name (a new or an existing person: naming two groups the
    same merges them). `not_them`: faces shown with them that the user unticked -- they
    are never matched to this person again. regroup=False: the caller has it done."""
    person = person_named(session, name)
    regrouped = _assign(session, scope, face_ids, person, not_them, regroup)
    return {"person": {"id": person.id, "name": person.name}, **regrouped}


def ignore_faces(session: Session, scope: list[str] | None, face_ids: list[int], not_them: list[int] = (),
                 regroup: bool = True) -> dict:
    """These faces don't matter to the user: they leave the groups to name, and faces
    that look like them are matched to them (and so ignored too) instead of being
    suggested again. undo with remove_person on the returned id."""
    return ignore_groups(session, scope, [(face_ids, not_them)], regroup=regroup)


def ignore_groups(session: Session, scope: list[str] | None, groups: list[tuple[list[int], list[int]]],
                  regroup: bool = True) -> dict:
    """Ignores several groups at once: each becomes its own nameless person (they are
    different strangers, so their look-alikes stay apart); one regrouping at the end."""
    ids = []
    for face_ids, not_them in groups:
        person = Person(name=f"(ignored) {uuid.uuid4().hex[:12]}", ignored=True)
        session.add(person)
        session.flush()
        _assign(session, scope, face_ids, person, not_them, regroup=False)
        ids.append(person.id)
    # A repeated or outdated request moves faces that were ignored already: never keep
    # an ignored "person" that has no faces left.
    session.execute(delete(Person).where(Person.ignored.is_(True), Person.id.not_in(
        select(Face.person_id).where(Face.person_id.is_not(None)))))
    ids = [i for i in ids if session.get(Person, i) is not None]
    return {"ignored_id": ids[0] if ids else None, "ignored_ids": ids,
            **(face_job.regroup(session, scope) if regroup else {})}


def _assign(session: Session, scope: list[str] | None, face_ids: list[int], person: Person,
            not_them: list[int] = (), regroup: bool = True) -> dict:
    for face in session.execute(select(Face).where(Face.id.in_(face_ids))).scalars():
        face.person_id, face.person_source, face.match_score, face.group_key = person.id, "user", None, None
        face.rejected = json.dumps(sorted(_rejected(face) - {person.id})) if face.rejected else None
    for face in session.execute(select(Face).where(Face.id.in_(list(not_them)))).scalars():
        _reject(face, person.id)
        if face.person_id == person.id:
            face.person_id, face.person_source, face.match_score = None, None, None
    session.flush()
    return face_job.regroup(session, scope) if regroup else {}


def correct_face(session: Session, scope: list[str] | None, face_id: int, action: str, name: str | None = None,
                 regroup: bool = True) -> dict:
    """One face: "name" it, "confirm" its suggested name, say it is "not" the person
    it was given (also takes back "ignore"), "ignore" it, or "not_face" (not a face at
    all; "face" takes that back). regroup=False: the caller has the other faces matched
    again itself (face_job.regroup_controller), as that takes seconds in a big library."""
    face = session.get(Face, face_id)
    if face is None:
        raise LookupError("No such face")
    if action == "name":
        return name_faces(session, scope, [face_id], name or "", regroup=regroup)
    if action == "ignore":
        return ignore_groups(session, scope, [([face_id], [])], regroup=regroup)
    if action == "confirm":
        if face.person_id is None:
            raise ValueError("This face has no name to confirm")
        face.person_source, face.match_score = "user", None
    elif action == "not":
        if face.person_id is not None:
            _reject(face, face.person_id)
        face.person_id, face.person_source, face.match_score = None, None, None
    elif action == "not_face":
        face.person_id, face.person_source, face.match_score, face.group_key = None, "not_face", None, None
    elif action == "face":
        if face.person_source == "not_face":
            face.person_source = None
    else:
        raise ValueError(f"Unknown action {action!r}")
    session.flush()
    face_job.sync_face_counts(session, [face.sha256])
    return face_job.regroup(session, scope) if regroup else {}


def reject_faces(session: Session, scope: list[str] | None, face_ids: list[int], person_id: int,
                 regroup: bool = True) -> dict:
    """These faces are not this person: they lose the name and never get it suggested again."""
    for face in session.execute(select(Face).where(Face.id.in_(face_ids))).scalars():
        _reject(face, person_id)
        if face.person_id == person_id:
            face.person_id, face.person_source, face.match_score = None, None, None
    session.flush()
    return face_job.regroup(session, scope) if regroup else {}


def rename_person(session: Session, scope: list[str] | None, person_id: int, name: str) -> dict:
    """Renames a person; to the name of another person, it merges the two."""
    person = session.get(Person, person_id)
    if person is None:
        raise LookupError("No such person")
    other = person_named(session, name, create=False)
    if other is not None and other.id != person.id:
        session.execute(update(Face).where(Face.person_id == person.id).values(person_id=other.id))
        for face in session.execute(select(Face).where(Face.rejected.like(f"%{person.id}%"))).scalars():
            ids = _rejected(face)
            if person.id in ids:
                face.rejected = json.dumps(sorted((ids - {person.id}) | {other.id}))
        other.favorite = bool(other.favorite or person.favorite)
        session.execute(delete(Person).where(Person.id == person.id))
        session.flush()
        face_job.regroup(session, scope)
        return {"person": {"id": other.id, "name": other.name}, "merged": True}
    person.name = clean_name(name)
    return {"person": {"id": person.id, "name": person.name}, "merged": False}


def set_favorite(session: Session, person_id: int, favorite: bool) -> None:
    person = session.get(Person, person_id)
    if person is None:
        raise LookupError("No such person")
    person.favorite = favorite


def remove_person(session: Session, scope: list[str] | None, person_id: int) -> None:
    """Forgets a name; its faces become unnamed again (and can be grouped and named anew)."""
    session.execute(update(Face).where(Face.person_id == person_id)
                    .values(person_id=None, person_source=None, match_score=None))
    session.execute(delete(Person).where(Person.id == person_id))
    session.flush()
    face_job.regroup(session, scope)


# --- lists for the UI -------------------------------------------------------------------

def face_info(face: Face, names: dict[int, str], ignored: set[int] = frozenset()) -> dict:
    is_ignored = face.person_id in ignored
    return {
        "id": face.id,
        "box": [round(face.x, 4), round(face.y, 4), round(face.w, 4), round(face.h, 4)],
        "person_id": face.person_id,
        "name": names.get(face.person_id) if face.person_id and not is_ignored else None,
        "source": "ignored" if is_ignored else face.person_source,
        "match_score": face.match_score,
        "comparable": face_job.comparable(face.size_px, face.score, face.sharpness),
        # None: removed to free space (app/ignored_faces.py), until a face search finds it again.
        "crop_url": None if face.crop_removed else f"/api/faces/{face.id}/crop",
    }


def faces_of_photo(session: Session, sha256: str | None) -> list[dict]:
    if not sha256:
        return []
    faces = session.execute(select(Face).where(Face.sha256 == sha256).order_by(Face.number)).scalars().all()
    names = dict(session.execute(select(Person.id, Person.name)).all())
    ignored = set(session.execute(select(Person.id).where(Person.ignored.is_(True))).scalars())
    return [face_info(f, names, ignored) for f in faces]


def people(session: Session, scope: list[str] | None) -> list[dict]:
    """Named people with how many library photos show them (confirmed and suggested)."""
    library = select(Photo.sha256).where(photo_in_library(scope))
    rows = session.execute(
        select(Face.person_id, Face.person_source, Face.sha256, Face.id, Face.size_px)
        .where(Face.person_id.is_not(None), Face.sha256.in_(library))
    ).all()
    photo_counts = dict(session.execute(
        select(Photo.sha256, func.count()).where(photo_in_library(scope)).group_by(Photo.sha256)
    ).all())
    pictures, confirmed, cover = defaultdict(set), defaultdict(int), {}
    for person_id, source, sha, face_id, size in rows:
        pictures[person_id].add(sha)
        if source == "user":
            confirmed[person_id] += 1
            if person_id not in cover or size > cover[person_id][1]:
                cover[person_id] = (face_id, size)
    result = []
    for person in session.execute(
            select(Person).where(Person.ignored.is_not(True)).order_by(func.lower(Person.name))).scalars():
        if person.id not in pictures and not session.execute(
                select(Face.id).where(Face.person_id == person.id).limit(1)).first():
            continue  # a leftover name without any face (e.g. all its faces were corrected)
        result.append({
            "id": person.id,
            "name": person.name,
            "favorite": bool(person.favorite),
            "photos": sum(photo_counts.get(sha, 0) for sha in pictures[person.id]),
            "confirmed_faces": confirmed[person.id],
            "suggested_faces": sum(1 for r in rows if r[0] == person.id and r[1] == "auto"),
            "cover_url": f"/api/faces/{cover[person.id][0]}/crop" if person.id in cover else None,
        })
    return result


def person_faces(session: Session, scope: list[str] | None, person_id: int, limit: int = 300) -> dict:
    """A person's faces in the library: suggestions (least sure first, the ones to check)
    and confirmed ones (biggest first)."""
    person = session.get(Person, person_id)
    if person is None:
        raise LookupError("No such person")
    library = select(Photo.sha256).where(photo_in_library(scope))
    faces = session.execute(
        select(Face).where(Face.person_id == person_id, Face.sha256.in_(library))
    ).scalars().all()
    photo_ids = dict(session.execute(
        select(Photo.sha256, func.min(Photo.id)).where(photo_in_library(scope)).group_by(Photo.sha256)
    ).all())

    def listed(items):
        return [{"id": f.id, "crop_url": f"/api/faces/{f.id}/crop", "photo_id": photo_ids.get(f.sha256),
                 "match_score": f.match_score,
                 "box": [round(f.x, 4), round(f.y, 4), round(f.w, 4), round(f.h, 4)]} for f in items[:limit]]

    suggested = sorted((f for f in faces if f.person_source == "auto"), key=lambda f: f.match_score or 0)
    confirmed = sorted((f for f in faces if f.person_source == "user"), key=lambda f: -f.size_px)
    return {
        "person": {"id": person.id, "name": person.name},
        "suggested": listed(suggested), "suggested_total": len(suggested),
        "confirmed": listed(confirmed), "confirmed_total": len(confirmed),
    }


def group_count(session: Session, scope: list[str] | None) -> int:
    """How many unnamed groups the "Name faces" dialog shows by default."""
    library = select(Photo.sha256).where(photo_in_library(scope))
    sizes = select(func.count()).where(
        Face.group_key.is_not(None), Face.person_id.is_(None), Face.sha256.in_(library)
    ).group_by(Face.group_key).having(func.count() >= MIN_GROUP_SIZE).subquery()
    return session.execute(select(func.count()).select_from(sizes)).scalar_one()


def groups(session: Session, scope: list[str] | None, include_small: bool = False) -> dict:
    """Unnamed look-alike groups in the library, biggest first."""
    library = select(Photo.sha256).where(photo_in_library(scope))
    faces = session.execute(
        select(Face).where(Face.group_key.is_not(None), Face.person_id.is_(None), Face.sha256.in_(library))
    ).scalars().all()
    by_key = defaultdict(list)
    for face in faces:
        by_key[face.group_key].append(face)
    photo_ids = dict(session.execute(
        select(Photo.sha256, func.min(Photo.id)).where(photo_in_library(scope)).group_by(Photo.sha256)
    ).all())
    shown, small = [], 0
    for key, members in sorted(by_key.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        if len(members) < MIN_GROUP_SIZE and not include_small:
            small += 1
            continue
        members.sort(key=lambda f: -f.size_px)
        shown.append({
            "key": key,
            "size": len(members),
            "face_ids": [f.id for f in members],
            "faces": [{"id": f.id, "crop_url": f"/api/faces/{f.id}/crop", "photo_id": photo_ids.get(f.sha256)}
                      for f in members[:FACES_PER_GROUP]],
        })
    return {"groups": shown, "hidden_small_groups": small, "min_group_size": MIN_GROUP_SIZE,
            "hidden_background_faces": background_count(session, scope)}


def background_count(session: Session, scope: list[str] | None) -> int:
    """Unnamed faces in the library left out of grouping and matching as too small,
    uncertain or blurred (face_job.comparable): counted, never listed."""
    library = select(Photo.sha256).where(photo_in_library(scope))
    return session.execute(select(func.count()).where(
        Face.person_id.is_(None), Face.person_source.is_(None), Face.descriptor.is_not(None),
        Face.sha256.in_(library),
        or_(Face.size_px < face_job.MIN_COMPARE_PX, Face.score < face_job.MIN_COMPARE_SCORE,
            Face.sharpness < face_job.MIN_COMPARE_SHARPNESS),
    )).scalar_one()


def news(session: Session, scope: list[str] | None, since: datetime.datetime) -> dict:
    """Faces found in the library since `since` (naive UTC): how many, in how many photos,
    which got a name suggestion (by person) and how many are still without a name."""
    library = select(Photo.sha256).where(photo_in_library(scope))
    rows = session.execute(
        select(Face.sha256, Face.person_id, Face.person_source, Person.name, Person.ignored)
        .outerjoin(Person, Person.id == Face.person_id)
        .where(Face.created_at > since, Face.sha256.in_(library))
    ).all()
    suggested = defaultdict(int)
    for row in rows:
        if row.person_source == "auto" and not row.ignored:
            suggested[row.name] += 1
    return {
        "faces": len(rows),
        "photos": len({r.sha256 for r in rows}),
        "suggested": sum(suggested.values()),
        "suggested_people": sorted(({"name": n, "faces": c} for n, c in suggested.items()), key=lambda p: -p["faces"]),
        "unnamed": sum(1 for r in rows if r.person_id is None),
        "named": sum(1 for r in rows if r.person_source == "user" and not r.ignored),
        "now": datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None).isoformat(),
    }
