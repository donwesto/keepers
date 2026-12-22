"""Correcting one face answers at once; the other faces are matched again in the background."""

from __future__ import annotations

import json
import threading
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import face_labels
from app.db.models import Face, FaceScan, Person, Photo
from app.db.session import session_scope
from app.main import create_app
from app.scanner import face_job
from app.scanner import faces as fd
from app.scanner.face_job import regroup_controller


def _looks(person: int, rng) -> np.ndarray:
    v = 0.04 * rng.standard_normal(128).astype(np.float32)
    v[person] += 1.0
    return v / np.linalg.norm(v)


@pytest.fixture
def faces(tmp_path, app_config, monkeypatch) -> dict[int, list[int]]:
    """Ten photos with two faces each: person 0 (number 0) and person 1 (number 1)."""
    root = tmp_path / "Fotos"
    root.mkdir()
    app_config.source_directories = [str(root)]
    app_config.save()
    monkeypatch.setenv("KEEPERS_APP_SUPPORT_DIR", app_config.app_support_dir)
    rng = np.random.default_rng(5)
    with session_scope() as session:
        for i in range(10):
            sha = f"{i:064x}"
            session.add(Photo(path=str(root / f"{i}.jpg"), filename=f"{i}.jpg", directory=str(root), extension=".jpg",
                              file_size=1, sha256=sha, scan_status="ANALYZED", face_count=2))
            session.add(FaceScan(sha256=sha, faces=2, source="original"))
            for person in (0, 1):
                session.add(Face(sha256=sha, number=person, x=0.4 * person, y=0.1, w=0.3, h=0.3, score=0.95, size_px=80,
                                 turned=0, descriptor=fd.descriptor_bytes(_looks(person, rng)), sharpness=100.0))
        session.flush()
        face_job.regroup(session, None)
        return {p: list(session.execute(select(Face.id).where(Face.number == p).order_by(Face.id)).scalars())
                for p in (0, 1)}


def _settle() -> None:
    deadline = time.monotonic() + 20
    while regroup_controller.is_running():
        assert time.monotonic() < deadline, "the background work never finished"
        time.sleep(0.01)


def _state() -> dict[int, tuple]:
    with session_scope() as session:
        return {row[0]: tuple(row[1:]) for row in session.execute(
            select(Face.id, Face.person_id, Face.person_source, Face.rejected, Face.match_score, Face.group_key))}


@pytest.fixture
def slow_plan(monkeypatch):
    """Holds the background work after it has read the faces, until `release` is set."""
    read, release = threading.Event(), threading.Event()
    plan = face_job._plan_regroup

    def held(session, scope):
        result = plan(session, scope)
        read.set()
        assert release.wait(20)
        return result

    monkeypatch.setattr(face_job, "_plan_regroup", held)
    yield read, release
    release.set()
    _settle()


def _correct(client, face_id, action, name=None):
    response = client.post(f"/api/faces/{face_id}/correct", json={"action": action, "name": name})
    assert response.status_code == 200, response.text
    return next(f for f in response.json()["faces"] if f["id"] == face_id)


def test_the_answer_does_not_wait_for_the_other_faces(faces, slow_plan):
    read, release = slow_plan
    with TestClient(create_app()) as client:
        assert client.get("/api/faces/regrouping").json() == {"pending": False}
        face = _correct(client, faces[0][0], "name", "Alice")
        assert (face["name"], face["source"]) == ("Alice", "user")
        assert read.wait(20)
        assert client.get("/api/faces/regrouping").json() == {"pending": True}
        # More answers are saved meanwhile: the database isn't locked by the matching.
        started = time.monotonic()
        assert _correct(client, faces[1][0], "name", "Ben")["name"] == "Ben"
        assert _correct(client, faces[1][1], "not_face")["source"] == "not_face"
        assert time.monotonic() - started < 5
        release.set()
        _settle()
        names = {p["name"]: (p["confirmed_faces"], p["suggested_faces"]) for p in client.get("/api/faces/people").json()["people"]}
    assert names == {"Alice": (1, 9), "Ben": (1, 8)}


def test_answers_in_the_people_dialog_do_not_wait_either(faces, slow_plan):
    read, release = slow_plan
    with TestClient(create_app()) as client:
        def post(url, **body):
            response = client.post(f"/api/faces/{url}", json=body)
            assert response.status_code == 200, response.text
            return response.json()

        started = time.monotonic()
        alice = post("name", face_ids=faces[0][:2], name="Alice", not_them=[])["person"]["id"]
        assert read.wait(20)
        post("ignore", face_ids=faces[1][:1], not_them=[])
        post("ignore-groups", groups=[{"face_ids": faces[1][1:2]}])
        post("reject", face_ids=faces[0][1:2], person_id=alice)
        assert time.monotonic() - started < 5
        assert client.get("/api/faces/regrouping").json() == {"pending": True}
        # The answered faces are out of the groups already.
        listed = {i for g in client.get("/api/faces/groups?all=true").json()["groups"] for i in g["face_ids"]}
        assert not listed & {faces[0][0], faces[1][0], faces[1][1]}
        release.set()
        _settle()
    background = _state()
    with session_scope() as session:
        face_job.regroup(session, None)
    assert _state() == background


def test_an_answer_given_while_matching_is_not_undone_by_the_older_result(faces, slow_plan):
    read, release = slow_plan
    with TestClient(create_app()) as client:
        _correct(client, faces[0][0], "name", "Alice")
        assert read.wait(20)
        # Changed without asking for another round, as the event clean-up does.
        with session_scope() as session:
            alice = face_labels.person_named(session, "Alice", create=False).id
            face = session.get(Face, faces[0][1])
            face.rejected = json.dumps([alice])
        release.set()
        _settle()
    state = _state()
    assert state[faces[0][1]][:3] == (None, None, json.dumps([alice]))
    assert all(state[i][:2] == (alice, "auto") for i in faces[0][2:])


def test_many_quick_answers_end_as_if_given_one_by_one(faces):
    with TestClient(create_app()) as client:
        for face_id, action, name in [
            (faces[0][0], "name", "Alice"), (faces[1][0], "name", "Ben"), (faces[0][1], "name", "Alice"),
            (faces[0][1], "not", None), (faces[1][1], "ignore", None), (faces[0][2], "name", "Ben"),
            (faces[0][2], "name", "Alice"),
        ]:
            _correct(client, face_id, action, name)
        _settle()
    background = _state()
    with session_scope() as session:
        face_job.regroup(session, None)
    assert _state() == background  # nothing left to catch up with
    assert background[faces[0][2]][1] == "user" and background[faces[0][1]][0] is None


def test_constant_changes_cannot_keep_it_from_finishing(faces, monkeypatch):
    # e.g. a face search storing new faces all the time.
    plan, scores = face_job._plan_regroup, iter(range(1, 100))

    def disturbed(session, scope):
        result = plan(session, scope)
        if not session.connection().connection.driver_connection.in_transaction:
            with session_scope() as other:
                other.get(Face, faces[1][0]).match_score = float(next(scores))
        return result

    monkeypatch.setattr(face_job, "_plan_regroup", disturbed)
    with TestClient(create_app()) as client:
        _correct(client, faces[0][0], "name", "Alice")
        _settle()
    assert next(scores) == face_job.RegroupController.TRIES + 1
    assert sum(s[1] == "auto" for s in _state().values()) == 9


def test_a_failure_is_logged_and_the_next_answer_tries_again(faces, monkeypatch):
    with TestClient(create_app()) as client:
        with monkeypatch.context() as patch:
            patch.setattr(face_job, "_plan_regroup", lambda *a: 1 / 0)
            assert _correct(client, faces[0][0], "name", "Alice")["name"] == "Alice"
            _settle()
        assert sum(s[1] == "auto" for s in _state().values()) == 0
        _correct(client, faces[0][1], "name", "Alice")
        _settle()
    assert sum(s[1] == "auto" for s in _state().values()) == 8


def test_a_wrong_request_changes_nothing(faces):
    before = _state()
    with TestClient(create_app()) as client:
        assert client.post(f"/api/faces/{faces[0][0]}/correct", json={"action": "name", "name": " "}).status_code == 400
        assert client.post("/api/faces/99999/correct", json={"action": "confirm"}).status_code == 404
        assert not regroup_controller.is_running()
    assert _state() == before
    with session_scope() as session:
        assert session.execute(select(Person)).first() is None
