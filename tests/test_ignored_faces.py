"""The Ignored tab's numbers, the examples kept per ignored person, and freeing the space
the others take (app/ignored_faces.py): only ignored faces, only files in face_crops."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import func, select

from app import face_labels, face_models, ignored_faces
from app.db.models import Face, FaceScan, Person, Photo
from app.db.session import session_scope
from app.main import create_app
from app.scanner import face_job
from app.scanner import faces as fd
from app.scanner.discovery import discover_images
from app.scanner.face_job import face_controller
from app.scanner.pipeline import process_file

STRANGER, BEN = 0, 1


def _face_of(person: int, rng) -> np.ndarray:
    v = np.zeros(128, np.float32)
    v[person] = 1.0
    v += 0.04 * rng.standard_normal(128).astype(np.float32)
    return v / np.linalg.norm(v)


@pytest.fixture
def library(tmp_path: Path, app_config, monkeypatch):
    """Nine photos (and an exact copy of the first) of a stranger next to Ben. The user
    named Ben and ignored seven of the stranger's faces; the other two were matched."""
    root = tmp_path / "Fotos"
    root.mkdir()
    for i in range(9):
        Image.new("RGB", (200, 150), (i * 25, 90, 160)).save(root / f"p{i}.jpg", "JPEG", quality=90)
    (root / "copy.jpg").write_bytes((root / "p0.jpg").read_bytes())
    app_config.source_directories = [str(root)]
    app_config.save()
    for discovered in discover_images(str(root)):
        with session_scope() as session:
            process_file(session, app_config, discovered)
    rng = np.random.default_rng(3)

    def stand_in(image, detector_path, recognizer_path):
        return [fd.FoundFace(
            box=(0.1 + 0.4 * n, 0.2, 0.3, 0.4), score=0.95, size_px=80, turned=0, descriptor=_face_of(person, rng),
            crop=rng.integers(0, 256, (fd.CROP_PX, fd.CROP_PX, 3), dtype=np.uint8), measures="{}",
        ) for n, person in enumerate((STRANGER, BEN))]

    monkeypatch.setattr(fd, "find_faces", stand_in)
    monkeypatch.setattr(face_models, "is_ready", lambda config: True)
    face_job.run_face_search(app_config, None, everything=True)
    with session_scope() as session:
        by_number = {n: list(session.execute(select(Face.id).where(Face.number == n).order_by(Face.id)).scalars())
                     for n in (STRANGER, BEN)}
        face_labels.name_faces(session, None, by_number[BEN], "Ben")
        face_labels.ignore_faces(session, None, by_number[STRANGER][:7])
    return app_config


def _overview(config) -> dict:
    with session_scope() as session:
        return ignored_faces.overview(session, config, None)


def _free(config, faces: int) -> dict:
    with session_scope() as session:
        return ignored_faces.free_space(session, config, None, faces)


def _rows(*where) -> list[Face]:
    with session_scope() as session:
        return list(session.execute(select(Face).where(*where).order_by(Face.id)).scalars())


def _crop(config, face: Face) -> Path:
    return fd.crop_path(config.face_crops_dir, face.sha256, face.number)


def test_examples_cover_good_weak_and_different_faces():
    rng = np.random.default_rng(1)

    def face(i, look, size, sharpness):
        v = np.zeros(128, np.float32)
        v[0], v[look] = 1.0, 1.2
        v += 0.02 * rng.standard_normal(128).astype(np.float32)
        return SimpleNamespace(id=i, descriptor=fd.descriptor_bytes(v / np.linalg.norm(v)), size_px=size, score=0.95,
                               sharpness=sharpness)

    faces = [face(i, 1, 100 + i, 200.0) for i in range(20)] + [face(20 + i, 2, 90, 150.0) for i in range(4)]
    faces += [face(30, 1, 300, 900.0), face(31, 1, 45, 31.0), face(32, 1, 20, 5.0)]
    ids = {f.id for f in ignored_faces.choose_examples(faces)}
    assert len(ids) == ignored_faces.EXAMPLES_PER_PERSON
    assert 30 in ids and 31 in ids  # the best one, and the weakest that can still be compared
    assert 32 not in ids  # too small and blurred to compare
    assert ids & {20, 21, 22, 23}  # the different look has its own example
    assert ignored_faces.choose_examples(faces[:3]) == faces[:3]


def test_the_overview_counts_everything_and_lists_the_biggest_groups(library):
    data = _overview(library)
    assert (data["people"], data["faces"]) == (1, 9)
    assert data["bytes"] == sum(_crop(library, f).stat().st_size for f in _rows(Face.number == STRANGER))
    assert [(g["size"], len(g["faces"])) for g in data["ignored"]] == [(9, 5)]
    assert data["removable"]["faces"] == 4  # nine less five examples, the matched ones first to go
    many = {i: _rows(Face.number == STRANGER)[: i + 1] for i in range(7)}
    assert [g["id"] for g in ignored_faces.ignored_groups(many)] == [6, 5, 4, 3, 2]


def test_only_surplus_ignored_faces_are_removed(library, snapshot_dir):
    photos = Path(library.source_directories[0])
    before = snapshot_dir(photos)
    other = library.app_support_path / "face_crops_other.jpg"
    other.write_bytes(b"not a crop")
    ben = _rows(Face.number == BEN)
    with session_scope() as session:
        counts = session.execute(select(Photo.path, Photo.face_count).order_by(Photo.path)).all()

    planned = _overview(library)["removable"]
    result = _free(library, planned["faces"])
    assert result == {"faces": 4, "bytes": planned["bytes"], "failed": 0}

    stranger = _rows(Face.number == STRANGER)
    kept, removed = [f for f in stranger if not f.crop_removed], [f for f in stranger if f.crop_removed]
    assert all(f.descriptor and f.measures for f in stranger)  # recognition is untouched
    assert (len(kept), len(removed)) == (5, 4)
    assert all(f.person_source == "user" and _crop(library, f).exists() for f in kept)
    assert not any(_crop(library, f).exists() for f in removed)
    assert all(f.person_id == stranger[0].person_id for f in stranger)  # still ignored
    assert [(f.id, f.person_id, f.person_source, f.descriptor, f.measures) for f in _rows(Face.number == BEN)] == \
        [(f.id, f.person_id, f.person_source, f.descriptor, f.measures) for f in ben]
    assert all(_crop(library, f).exists() for f in ben)
    assert other.exists() and snapshot_dir(photos) == before
    with session_scope() as session:
        face_job.sync_face_counts(session)
        assert session.execute(select(Photo.path, Photo.face_count).order_by(Photo.path)).all() == counts
    assert _overview(library)["removable"] == {"faces": 0, "bytes": 0}


def test_named_people_from_before_ignoring_existed_are_never_ignored(library):
    with session_scope() as session:  # older rows have no value in the ignored column
        session.execute(select(Person).where(Person.name == "Ben")).scalar_one().ignored = None
    _free(library, 4)
    assert all(not f.crop_removed and _crop(library, f).exists() for f in _rows(Face.number == BEN))


def test_a_crop_that_leads_outside_the_folder_is_left_alone(library, tmp_path: Path):
    outside = tmp_path / "holiday.jpg"
    outside.write_bytes(b"a photo")
    with session_scope() as session:
        surplus = ignored_faces._surplus(ignored_faces._library_faces(session, None))
    link = _crop(library, surplus[0])
    link.unlink()
    link.symlink_to(outside)
    result = _free(library, 4)
    assert result["failed"] == 1 and outside.read_bytes() == b"a photo"


def test_nothing_is_removed_when_the_numbers_changed_since_the_user_confirmed(library):
    with pytest.raises(ignored_faces.ListChanged):
        _free(library, 3)
    assert all(not f.crop_removed and _crop(library, f).exists() for f in _rows())


def test_the_database_comes_first_and_an_interrupted_removal_is_finished_later(library, monkeypatch):
    def committed_then_fails(path, cache_dirs):
        with session_scope() as other:
            assert other.execute(select(func.count()).where(Face.crop_removed.is_(True))).scalar_one() == 4
        raise PermissionError("no")

    with monkeypatch.context() as patch:
        patch.setattr(ignored_faces, "remove_cached_image", committed_then_fails)
        assert _free(library, 4) == {"faces": 4, "bytes": 0, "failed": 4}
    left = _overview(library)["removable"]
    assert left["faces"] == 4 and left["bytes"] > 0
    assert _free(library, 4)["bytes"] == left["bytes"]
    assert _overview(library)["removable"]["faces"] == 0


def test_look_alikes_are_still_ignored_and_removed_faces_are_not_searched_again(library):
    _free(library, 4)
    assert face_job._todo(library, None, everything=True) == []
    with session_scope() as session:
        face_job.regroup(session, None)
        ignored_id = session.execute(select(Person.id).where(Person.ignored.is_(True))).scalar_one()
        face = session.execute(select(Face).where(Face.number == STRANGER, Face.crop_removed.is_(None))).scalars().first()
        looks = fd.descriptor_from(face.descriptor)
        new = Face(sha256=face.sha256, number=9, x=0, y=0, w=0.1, h=0.1, score=0.95, size_px=80, turned=0,
                   descriptor=fd.descriptor_bytes(looks), sharpness=100.0)
        session.add(new)
        session.flush()
        face_job.regroup(session, None)
        session.refresh(new)
        assert (new.person_id, new.person_source) == (ignored_id, "auto")


def test_brought_back_faces_are_found_again_by_the_next_search(library):
    _free(library, 4)
    ben = [(f.id, f.person_id, f.descriptor) for f in _rows(Face.number == BEN)]
    removed = {f.id: f.number for f in _rows(Face.crop_removed.is_(True))}
    with session_scope() as session:
        person = session.execute(select(Person.id).where(Person.ignored.is_(True))).scalar_one()
        face_labels.remove_person(session, None, person)
        info = face_labels.faces_of_photo(session, session.get(Face, next(iter(removed))).sha256)
        assert [f["crop_url"] is None for f in info] == [True, False]
        # Not offered for naming without a picture: only the five that kept theirs.
        assert [g["size"] for g in face_labels.groups(session, None)["groups"]] == [5]
    summary = face_job.run_face_search(library, None, everything=True)
    assert (summary["looked_at"], summary["faces_found"], summary["unreadable"]) == (4, 4, 0)
    rows = _rows()
    assert len(rows) == 18 and all(not f.crop_removed and _crop(library, f).exists() for f in rows)
    assert {f.id: f.number for f in rows if f.id in removed} == removed
    assert [(f.id, f.person_id, f.descriptor) for f in rows if f.number == BEN] == ben  # untouched
    assert face_job._todo(library, None, everything=True) == []
    with session_scope() as session:
        assert session.execute(select(func.count()).select_from(FaceScan)).scalar_one() == 9
        assert [g["size"] for g in face_labels.groups(session, None)["groups"]] == [9]


def test_the_button_asks_for_the_confirmed_number_and_waits_for_a_search(library, monkeypatch):
    monkeypatch.setenv("KEEPERS_APP_SUPPORT_DIR", library.app_support_dir)
    with TestClient(create_app()) as client:
        assert client.get("/api/faces/ignored").json()["removable"]["faces"] == 4
        assert client.post("/api/faces/ignored/free-space", json={}).status_code == 422
        assert client.post("/api/faces/ignored/free-space", json={"faces": 5}).status_code == 409
        with monkeypatch.context() as patch:
            patch.setattr(face_controller, "is_running", lambda: True)
            assert client.post("/api/faces/ignored/free-space", json={"faces": 4}).status_code == 409
        assert client.post("/api/faces/ignored/free-space", json={"faces": 4}).json()["faces"] == 4
        person = _rows(Face.number == STRANGER)[0].person_id
        assert client.get("/api/faces/status").json()["not_looked_at"] == 0
        assert client.delete(f"/api/faces/people/{person}").status_code == 200
        assert client.get("/api/faces/status").json()["not_looked_at"] == 4  # offered by "Find faces"
