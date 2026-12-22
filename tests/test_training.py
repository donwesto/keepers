"""The training center: answers, taking them back, retraining, versions and going back.

Uses the stand-in models of the rotation, face and content search tests -- no model is
downloaded here.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select

from app import content_models as cm
from app import content_search, face_labels, keywords, training
from app.config import AppConfig
from app.db.models import Face, Photo, TagDecision
from app.db.session import session_scope
from app.scanner import clip_model, content_job, face_job, rotation_job
from app.scanner.discovery import discover_images
from app.scanner.pipeline import process_file
from tests.test_faces import library as faces_library  # noqa: F401 (fixture)
from tests.test_rotation_classifier import library as rotation_library  # noqa: F401 (fixture)


def _photo(name: str) -> Photo:
    with session_scope() as session:
        return session.execute(select(Photo).where(Photo.filename == name)).scalar_one()


# --- rotation ---------------------------------------------------------------------------

def test_rotation_answers_teach_the_check_and_can_be_taken_back(rotation_library):  # noqa: F811
    config = rotation_library
    rotation_job.run_rotation_check(config, None)
    with session_scope() as session:
        queue = training.rotation_queue(config, session, None, min_confidence=0.3)
    assert any(item["filename"] == "sideways.jpg" for item in queue)
    suggested_before = _photo("sideways.jpg").rotation_confidence

    with session_scope() as session:
        token = training.rotation_answer(session, _photo("sideways.jpg").id, "left", 0.95)
    assert _photo("sideways.jpg").suggested_rotation == 270  # listed under "Needs rotation"

    # Later checks keep the user's answer and count it as a decision to learn from.
    rotation_job.run_rotation_check(config, None, retrain=True)
    assert (_photo("sideways.jpg").suggested_rotation, _photo("sideways.jpg").rotation_confidence) == (270, 1.0)
    with session_scope() as session:
        status = training.rotation_status(config, session, None)
        assert status["examples"]["your answers"] == 1
        assert [v["version"] for v in status["versions"]] == [2, 1]
        assert "sideways.jpg" not in {i["filename"] for i in training.rotation_queue(config, session, None, 0.3)}

        training.undo(session, "rotation", token)
    assert _photo("sideways.jpg").rotation_confidence == suggested_before  # the model's own suggestion again
    with session_scope() as session:
        assert session.execute(select(TagDecision).where(TagDecision.kind == "rotation")).first() is None


def test_rotation_details_score_the_model_on_your_answers(rotation_library):  # noqa: F811
    config = rotation_library
    rotation_job.run_rotation_check(config, None)
    with session_scope() as session:
        training.rotation_answer(session, _photo("sideways.jpg").id, "left", 0.95)
    with session_scope() as session:
        details = training.rotation_details(config, session, None)
    metrics = {m["label"]: m["value"] for m in details["metrics"]}
    assert metrics["Turned photos it finds"] == 1.0  # it suggests the turn the user asked for
    assert metrics["Agrees with your answers"] == 1.0
    thresholds = {m["label"]: m["value"] for m in details["thresholds"]}
    assert thresholds["Suggest a quarter turn from"] == config.rotation_threshold


def test_rotation_can_go_back_to_an_earlier_version(rotation_library):  # noqa: F811
    config = rotation_library
    rotation_job.run_rotation_check(config, None)
    rotation_job.run_rotation_check(config, None, retrain=True)
    with session_scope() as session:
        training.roll_back(config, session, None, "rotation", 1)
    rotation_job.rotation_controller._thread.join(30)
    meta = json.loads((config.models_dir / rotation_job.META_FILE).read_text())
    assert meta["version"] == 1 and meta["rolled_back_at"]
    assert (config.models_dir / "rotation_head.npz").read_bytes() == (config.models_dir / "rotation_head_v1.npz").read_bytes()
    with session_scope() as session:
        status = training.rotation_status(config, session, None)
        assert next(v for v in status["versions"] if v["current"])["version"] == 1
        with pytest.raises(LookupError):
            training.roll_back(config, session, None, "rotation", 9)


# --- blur ---------------------------------------------------------------------------------

def test_blur_queues_and_answers_record_only_the_verdict(rotation_library):  # noqa: F811
    config = rotation_library
    with session_scope() as session:
        photos = session.execute(select(Photo).order_by(Photo.id).limit(4)).scalars().all()
        for photo, p in zip(photos, (0.9, 0.82, 0.3, 0.95)):
            photo.blur_probability = p
        photos[3].blur_verdict = "BLURRY"  # an earlier, unsorted "blurry" verdict
        photos[1].review_mark = "KEEP"
        ids = [p.id for p in photos]
    with session_scope() as session:
        assert [i["photo_id"] for i in training.blur_queue(config, session, None, "find")][:3] == [ids[0], ids[1], ids[2]]
        assert training.blur_queue(config, session, None, "unsure")[0]["photo_id"] == ids[1]  # nearest the 80% threshold
        assert [i["photo_id"] for i in training.blur_queue(config, session, None, "recheck")] == [ids[3]]

        token = training.blur_answer(session, ids[0], "bad")
        training.blur_answer(session, ids[1], "bad")
        training.blur_answer(session, ids[2], "soft")
    with session_scope() as session:
        # Bad blur is a verdict, not a decision to delete: marks stay as they were.
        assert (session.get(Photo, ids[0]).blur_verdict, session.get(Photo, ids[0]).review_mark) == ("BAD", None)
        assert session.get(Photo, ids[1]).review_mark == "KEEP"
        assert session.get(Photo, ids[2]).blur_verdict == "SOFT"
        training.undo(session, "blur", token)
    with session_scope() as session:
        assert (session.get(Photo, ids[0]).blur_verdict, session.get(Photo, ids[0]).review_mark) == (None, None)


def test_bad_blur_filter_follows_the_threshold(rotation_library):  # noqa: F811
    config = rotation_library
    with session_scope() as session:
        photos = session.execute(select(Photo).order_by(Photo.id).limit(4)).scalars().all()
        for photo, p, verdict in zip(photos, (0.9, 0.7, 0.95, 0.2), (None, None, "SOFT", "BAD")):
            photo.blur_probability, photo.blur_verdict = p, verdict
        ids = [p.id for p in photos]
    args = dict(quality=None, reason=None, manual=None, directory=None, year=None, file_type=None, analyzed=None,
                error=None, duplicate_status=None, duplicate_group=None, needs_rotation=None,
                sort="blur_desc", page=1, page_size=500, bad_blur=True)
    from app.api.routes_photos import list_photos

    with session_scope() as session:
        found = [p["id"] for p in list_photos(session=session, **args)["photos"]]
    assert found == [ids[0], ids[3]]  # 0.9 and the one judged bad; not the soft one, not 0.7
    with session_scope() as session:
        result = training.set_bad_blur_threshold(config, session, None, 0.6)
        assert result == {"threshold": 0.6, "flagged_in_library": 3}  # now the 0.7 one too
    assert AppConfig.load(config.app_support_path).bad_blur_threshold == 0.6  # saved


# --- faces --------------------------------------------------------------------------------

def test_checking_suggested_faces(faces_library):  # noqa: F811
    config = faces_library
    face_job.run_face_search(config, None, everything=True)
    with session_scope() as session:
        alice = next(g for g in face_labels.groups(session, None)["groups"] if g["size"] == 4)
        alice_id = face_labels.name_faces(session, None, alice["face_ids"][:2], "Alice")["person"]["id"]
        queue = training.faces_queue(session, None, alice_id)
        assert len(queue["items"]) == 2 and len(queue["references"]) == 2
        yes = training.faces_answer(session, queue["items"][0]["id"], alice_id, "yes")
        no = training.faces_answer(session, queue["items"][1]["id"], alice_id, "no")
    with session_scope() as session:
        assert session.get(Face, yes["face_id"]).person_source == "user"
        rejected = session.get(Face, no["face_id"])
        assert rejected.person_id is None and alice_id in json.loads(rejected.rejected)
        # Only people with suggestions left are listed to check.
        assert training.faces_people(session, None) == {"people": [], "named": 1}
        training.undo(session, "faces", no)
    with session_scope() as session:
        assert [p["name"] for p in training.faces_people(session, None)["people"]] == ["Alice"]
    with session_scope() as session:
        assert session.get(Face, no["face_id"]).person_source == "auto"
        ben = next(g for g in face_labels.groups(session, None)["groups"] if g["size"] == 3)
        face_labels.name_faces(session, None, ben["face_ids"], "Ben")
        entry = training.faces_retrain(config, session, None)
        # Every confirmed face, matched against the others as if new, gets the right name.
        assert entry["version"] == 1 and entry["tested"] == 6 and entry["precision"] == 1.0
        status = training.faces_status(config, session, None)
        assert status["examples"]["confirmed faces"] == 6 and status["new_answers"] == 0



def test_unsure_faces_are_asked_about_with_their_closest_people(faces_library):  # noqa: F811
    face_job.run_face_search(faces_library, None, everything=True)
    with session_scope() as session:
        groups = {g["size"]: g["face_ids"] for g in face_labels.groups(session, None)["groups"]}
        alice = face_labels.name_faces(session, None, groups[4][:3], "Alice")["person"]["id"]
        ben = face_labels.name_faces(session, None, groups[3][:2], "Ben")["person"]["id"]
        mean = {p: np.mean([np.frombuffer(f.descriptor, np.float32) for f in session.execute(
            select(Face).where(Face.person_id == p, Face.person_source == "user")).scalars()], axis=0) for p in (alice, ben)}
        # One face about as much like Alice as like Ben, one like nobody.
        both, stranger = session.get(Face, groups[4][3]), session.get(Face, groups[3][2])
        mix = mean[alice] / np.linalg.norm(mean[alice]) + mean[ben] / np.linalg.norm(mean[ben])
        far = np.random.default_rng(9).normal(size=128)
        for face, vector in ((both, mix), (stranger, far)):
            face.descriptor = (vector / np.linalg.norm(vector)).astype(np.float32).tobytes()
            face.person_id = face.person_source = face.match_score = None
        both_id = both.id
    with session_scope() as session:
        queue = training.faces_unsure(session, None)
        assert queue["total"] == 1 and queue["items"][0]["id"] == both_id
        assert {c["id"] for c in queue["items"][0]["candidates"]} == {alice, ben}
        assert all(c["references"] for c in queue["items"][0]["candidates"])
        neither = training.faces_answer(session, both_id, None, "no", [alice, ben])
    with session_scope() as session:
        assert sorted(json.loads(session.get(Face, both_id).rejected)) == sorted([alice, ben])
        assert training.faces_unsure(session, None)["total"] == 0
        training.undo(session, "faces", neither)
    with session_scope() as session:
        assert training.faces_unsure(session, None)["total"] == 1
        training.faces_answer(session, both_id, ben, "yes")
    with session_scope() as session:
        face = session.get(Face, both_id)
        assert (face.person_id, face.person_source) == (ben, "user")
        assert training.faces_unsure(session, None)["total"] == 0

# --- keywords -------------------------------------------------------------------------------

class _Pictures:
    def embed(self, images):
        out = []
        for im in images:
            v = np.zeros(clip_model.EMBEDDING_SIZE, np.float32)
            v[:3] = np.asarray(im, np.float32).reshape(-1, 3).mean(0) / 255
            v[3] = 0.5
            out.append(v / np.linalg.norm(v))
        return np.stack(out)


class _Words:
    def embed(self, text):
        v = np.zeros(clip_model.EMBEDDING_SIZE, np.float32)
        v[2 if "beach" in text else 3] = 1.0  # "a beach" is blue-ish, everything else neutral
        return v


@pytest.fixture
def keyword_library(tmp_path: Path, app_config, monkeypatch):
    root = tmp_path / "Fotos"
    root.mkdir()
    for i in range(12):
        blue = i < 6
        colour = (20 + 9 * i, 40 + 5 * i, 200 - 3 * i) if blue else (200 - 5 * i, 120 + 4 * i, 30 + 6 * i)
        Image.new("RGB", (80, 60), colour).save(root / f"p{i:02d}.jpg", "JPEG", quality=95)
    for discovered in discover_images(str(root)):
        with session_scope() as session:
            process_file(session, app_config, discovered)
    app_config.source_directories = [str(root)]
    monkeypatch.setattr(cm, "is_ready", lambda config: True)
    monkeypatch.setattr(clip_model, "shared", lambda kind, *paths: _Pictures())
    monkeypatch.setattr(content_search, "text_encoder", lambda config: _Words())
    monkeypatch.setattr(content_search, "_WORD_BANK", ["thing"])
    content_search.content_index.forget()
    content_search.content_index._bank = None
    content_search.content_index._queries.clear()
    content_job.run_content_indexing(app_config, None)
    return app_config


def test_keyword_answers_train_a_model_and_decide_search_results(keyword_library):
    config = keyword_library
    with session_scope() as session:
        photos = {p.filename: p for p in session.execute(select(Photo)).scalars()}
        tokens = []
        for name, photo in sorted(photos.items()):
            yes = int(name[1:3]) < 6
            tokens.append(keywords.answer(session, photo.id, photo.sha256, "beach", yes, None))
        assert keywords.keyword_for_text("Strand").key == "beach" and keywords.keyword_for_text("beach").key == "beach"

        meta = keywords.train(config, session)
        assert meta["version"] == 1 and meta["keywords_trained"] == 1
        assert meta["keywords"]["beach"]["accuracy"] >= 0.75
        library = content_job.library_shas(None)
        found = keywords.photos_with(config, session, "beach", library)
        assert {photos[n].sha256 for n in photos if int(n[1:3]) < 6} == set(found)

        # Taking a "yes" back: that photo is now up to the model again.
        training.undo(session, "keywords", {"decision_id": tokens[0]})
        status = training.keywords_status(config, session, None)
        assert status["examples"]["your answers"] == 11 and status["version"] == 1

        keywords.train(config, session)
        assert [v["version"] for v in training.keywords_status(config, session, None)["versions"]] == [2, 1]
        training.roll_back(config, session, None, "keywords", 1)
        assert keywords.read_meta(config)["version"] == 1


# --- the page -------------------------------------------------------------------------------

def test_training_page_and_status_endpoints(app_config, monkeypatch):
    monkeypatch.setenv("KEEPERS_APP_SUPPORT_DIR", app_config.app_support_dir)
    from app.main import create_app

    with TestClient(create_app()) as client:
        assert client.get("/training").status_code == 200
        for model in ("rotation", "blur", "faces", "keywords"):
            body = client.get(f"/api/training/{model}/status").json()
            assert {"accuracy", "examples", "versions", "new_answers"} <= set(body)
            details = client.get(f"/api/training/{model}/details").json()
            assert details["metrics"] and details["thresholds"]
        assert client.get("/api/training/unknown/status").status_code == 404
        assert client.get("/api/training/keywords/list").json()["keywords"][0]["key"] == "beach"


def test_a_rejected_retraining_counts_as_trained_on_those_answers(rotation_library, monkeypatch):  # noqa: F811
    config = rotation_library
    rotation_job.run_rotation_check(config, None)
    with session_scope() as session:
        training.rotation_answer(session, _photo("sideways.jpg").id, "left", 0.95)
    monkeypatch.setattr(rotation_job.rc, "accuracy_on_views", lambda head, views: 0.5 if head is not None and getattr(head, "_new", False) else 0.9)
    original_train = rotation_job.rc.RotationHead.train

    def worse(*args, **kwargs):
        head = original_train(*args, **kwargs)
        head._new = True
        return head

    monkeypatch.setattr(rotation_job.rc.RotationHead, "train", worse)
    summary = rotation_job.run_rotation_check(config, None, retrain=True)
    assert not summary["retrained"] and summary["model_version"] == 1
    with session_scope() as session:
        assert training.rotation_status(config, session, None)["new_answers"] == 0
        labels = [m["label"] for m in training.rotation_details(config, session, None)["metrics"]]
    assert "Last retraining" in labels
