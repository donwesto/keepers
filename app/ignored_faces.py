"""The Ignored tab: what the user ignored, what it takes up, and freeing that space.

Every group the user ignores is a nameless person of its own (face_labels.ignore_groups),
recognised again by its faces. free_space() keeps the pictures of EXAMPLES_PER_PERSON of
them and deletes the crop files of the others, only on the user's confirmed click.

Only the picture goes. The face's row and descriptor stay, so recognition is unchanged:
without the descriptors, clearly fewer look-alikes were ignored again on a real library.
Face.crop_removed marks such a face. If the user stops ignoring it, the next face search
cuts it out of its photo again (face_job.waiting_for_search).
"""

from __future__ import annotations

import logging
from collections import defaultdict
from pathlib import Path

import numpy as np
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.config import AppConfig
from app.db.crud import photo_in_library
from app.db.models import Face, Person, Photo
from app.safe_file_operations import remove_cached_image
from app.scanner import face_grouping, face_job
from app.scanner import faces as fd

logger = logging.getLogger("keepers.app")

EXAMPLES_PER_PERSON = 5  # faces kept per ignored person
GROUPS_SHOWN = 5  # ignored people listed in the tab, biggest first
_CHUNK = 500


class ListChanged(ValueError):
    """There is not the same number of faces to remove as the user confirmed."""


def choose_examples(faces: list, keep: int = EXAMPLES_PER_PERSON) -> list:
    """The faces that stand for an ignored person, good and bad ones: the sharpest and
    biggest, the weakest that can still be compared, and then those that leave the most
    of the person's faces recognisable, so a different-looking part of the group (a
    profile, sunglasses) gets its own example. faces: rows with id, descriptor, size_px,
    score and sharpness."""
    if len(faces) <= keep:
        return list(faces)
    usable = [f for f in faces if face_job.comparable(f.size_px, f.score, f.sharpness)]
    if len(usable) < keep:
        usable = list(faces)
    usable.sort(key=lambda f: (-f.size_px * (f.sharpness or 0.0), f.id))
    everyone = np.stack([fd.descriptor_from(f.descriptor) for f in faces])
    sims = everyone @ np.stack([fd.descriptor_from(f.descriptor) for f in usable]).T
    # Matching takes the mean of the MATCH_TOP closest examples: being well above its
    # threshold counts no more than being safely above it.
    enough = face_grouping.MATCH_THRESHOLD + face_grouping.MATCH_MARGIN
    picks = [0, len(usable) - 1]

    def recognised(candidate: int) -> float:
        closest = np.sort(sims[:, [*picks, candidate]], axis=1)[:, -face_grouping.MATCH_TOP:]
        return float(np.minimum(closest.mean(axis=1), enough).sum())

    while len(picks) < keep:
        picks.append(max((c for c in range(len(usable)) if c not in picks), key=recognised))
    return [usable[p] for p in picks]


def _library_faces(session: Session, scope: list[str] | None) -> dict[int, list]:
    """Faces of the library by ignored person."""
    by_person = defaultdict(list)
    for row in session.execute(
        select(Face.id, Face.sha256, Face.number, Face.person_id, Face.person_source, Face.size_px, Face.score,
               Face.sharpness, Face.descriptor, Face.crop_removed)
        .join(Person, Person.id == Face.person_id)
        .where(Person.ignored.is_(True), Face.sha256.in_(select(Photo.sha256).where(photo_in_library(scope))))
        .order_by(Face.id)
    ):
        by_person[row.person_id].append(row)
    return by_person


def _examples(faces: list) -> list:
    # Look-alikes matched since ("auto") are never what others are matched to.
    return choose_examples([f for f in faces if f.person_source == "user" and f.descriptor is not None and not f.crop_removed])


def _surplus(by_person: dict[int, list]) -> list:
    result = []
    for faces in by_person.values():
        kept = {f.id for f in _examples(faces)}
        if kept:  # else there would be no picture left of this person
            result += [f for f in faces if f.id not in kept]
    return result


def _crop_bytes(config: AppConfig, face) -> int:
    try:
        return fd.crop_path(config.face_crops_dir, face.sha256, face.number).stat().st_size
    except OSError:
        return 0


def ignored_groups(by_person: dict[int, list], limit: int = GROUPS_SHOWN) -> list[dict]:
    """The biggest ignored groups, each with its examples."""
    biggest = sorted(by_person.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:limit]
    return [{
        "id": person_id,
        "size": len(faces),
        "faces": [{"id": f.id, "crop_url": f"/api/faces/{f.id}/crop"} for f in _examples(faces)],
    } for person_id, faces in biggest]


def overview(session: Session, config: AppConfig, scope: list[str] | None) -> dict:
    by_person = _library_faces(session, scope)
    crops = {f.id: _crop_bytes(config, f) for faces in by_person.values() for f in faces}
    # A crop file left over from an interrupted clean-up counts as still to remove.
    removable = [f for f in _surplus(by_person) if not f.crop_removed or crops[f.id]]
    return {
        "ignored": ignored_groups(by_person),
        "people": len(by_person),
        "faces": len(crops),
        "bytes": sum(crops.values()),
        "examples_per_person": EXAMPLES_PER_PERSON,
        "removable": {"faces": len(removable), "bytes": sum(crops[f.id] for f in removable)},
    }


def free_space(session: Session, config: AppConfig, scope: list[str] | None, confirmed_faces: int) -> dict:
    """Permanently deletes the crop files of the ignored faces that aren't an
    example. The database is committed first, then the files go: interrupted in between,
    some crops are left behind, are listed as still to remove, and go the next time."""
    surplus = [f for f in _surplus(_library_faces(session, scope))
               if not f.crop_removed or _crop_bytes(config, f)]
    if len(surplus) != confirmed_faces:
        raise ListChanged("The ignored faces have changed. Look at the new numbers and try again.")
    ignored = select(Person.id).where(Person.ignored.is_(True))
    ids = [f.id for f in surplus]
    for start in range(0, len(ids), _CHUNK):
        session.execute(
            update(Face).where(Face.id.in_(ids[start:start + _CHUNK]), Face.person_id.in_(ignored))
            .values(crop_removed=True).execution_options(synchronize_session=False))
    session.commit()

    freed = failed = 0
    crops_dir = Path(config.face_crops_dir)
    for face in surplus:
        try:
            freed += remove_cached_image(fd.crop_path(crops_dir, face.sha256, face.number), (crops_dir,))
        except (OSError, ValueError) as exc:
            failed += 1
            logger.warning("Couldn't remove the picture of ignored face %s: %s", face.id, exc)
    logger.info("Freed %s bytes of %s ignored faces (%s files left)", freed, len(surplus), failed)
    return {"faces": len(surplus), "bytes": freed, "failed": failed}
