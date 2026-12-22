"""Event clean-up (app/event_cleanup.py): a folder's status, its faces to name, and its
photos in moments -- with the stand-in face models of the face search tests."""

from __future__ import annotations

import datetime
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select

from app import event_cleanup, face_labels
from app.api.routes_photos import bad_blur_clause
from app.db.models import Face, Person, Photo
from app.db.session import session_scope
from app.main import create_app
from app.scanner import face_job
from tests.test_faces import library  # noqa: F401 (fixture)


def _folder(config) -> str:
    with session_scope() as session:
        return session.execute(select(Photo.directory)).scalars().first()


def test_status_counts_the_folder_and_its_checks(library):  # noqa: F811
    face_job.run_face_search(library, None, everything=True)
    folder = _folder(library)
    with session_scope() as session:
        status = event_cleanup.status(library, session, None, folder, bad_blur_clause(0.8))
        assert (status["photos"], status["analyzed"], status["pictures"]) == (7, 7, 7)
        assert status["faces"]["checked"] == 7 and status["faces"]["faces"] == 7
        assert status["faces"]["to_answer"] == 7  # nobody named yet
        elsewhere = event_cleanup.status(library, session, None, folder + "/other", bad_blur_clause(0.8))
        assert elsewhere["photos"] == 0


def _item(queue, face_id):
    every = queue["unknown"] + [i for g in queue["groups"] for i in g["suggested"] + g["maybe"]]
    return next((i for i in every if i["id"] == face_id), None)


def test_the_events_faces_are_grouped_by_person_and_the_rest_is_unknown(library):  # noqa: F811
    face_job.run_face_search(library, None, everything=True)
    folder = _folder(library)
    with session_scope() as session:
        for i, photo in enumerate(session.execute(select(Photo).order_by(Photo.filename.desc())).scalars()):
            photo.capture_date = datetime.datetime(2012, 5, 1, 10, 0) + datetime.timedelta(minutes=i)
        groups = {g["size"]: g["face_ids"] for g in face_labels.groups(session, None)["groups"]}
        alice = face_labels.name_faces(session, None, groups[4][:2], "Alice")["person"]["id"]  # the other two: suggested
    with session_scope() as session:
        queue = event_cleanup.faces_to_answer(session, None, folder)
        assert queue["total"] == 5  # 7 faces, 2 confirmed
        assert [g["person"]["name"] for g in queue["groups"]] == ["Alice"]
        group = queue["groups"][0]
        assert {i["id"] for i in group["suggested"]} == set(groups[4][2:])
        assert len(group["references"]) == 2
        taken = [i["taken"] for i in queue["unknown"]]
        assert len(taken) == 3 and taken == sorted(taken)  # Ben isn't saved yet: unknown, in time order
        assert [p["name"] for p in queue["people"]] == ["Alice"]

        # A person's screen in one go: one is them, one isn't.
        yes, no = group["suggested"][0]["id"], group["suggested"][1]["id"]
        screen = event_cleanup.answer_faces(session, [
            {"face_id": yes, "action": "person", "person_id": alice}, {"face_id": no, "action": "not", "person_id": alice}])
        # The unknown ones: name one, a stranger, not a face.
        first, second, third = (i["id"] for i in queue["unknown"])
        rest = event_cleanup.answer_faces(session, [
            {"face_id": first, "action": "name", "name": "Ben"}, {"face_id": second, "action": "ignore"},
            {"face_id": third, "action": "not_face"}])
    with session_scope() as session:
        assert session.get(Face, yes).person_source == "user"
        rejected = session.get(Face, no)
        assert rejected.person_id is None and rejected.rejected == f"[{alice}]"
        assert session.get(Person, rest[0]["created"]).name == "Ben"
        assert session.get(Person, rest[1]["created"]).ignored
        assert session.get(Face, third).person_source == "not_face"
        after = event_cleanup.faces_to_answer(session, None, folder)
        assert after["total"] == 1
        assert not any(c["id"] == alice for c in _item(after, no)["candidates"])  # never offered again
        for token in reversed(screen + rest):
            event_cleanup.undo_face(session, token)
    with session_scope() as session:
        assert event_cleanup.faces_to_answer(session, None, folder)["total"] == 5
        # The people created by the answers went with them.
        assert session.get(Person, rest[0]["created"]) is None and session.get(Person, rest[1]["created"]) is None


def test_how_sure_a_match_is_decides_how_it_is_offered():
    face = Face(person_source=None)
    assert event_cleanup._bucket(face, [(1, 0.7), (2, 0.4)], set()) == "suggested"  # similar and clear
    assert event_cleanup._bucket(face, [(1, 0.7), (2, 0.68)], set()) == "maybe"  # a close call
    assert event_cleanup._bucket(face, [(1, 0.46), (2, 0.3)], set()) == "maybe"  # less similar, but clear
    assert event_cleanup._bucket(face, [(1, 0.46), (2, 0.44)], set()) == "unknown"
    assert event_cleanup._bucket(face, [(1, 0.3)], set()) == "unknown"
    assert event_cleanup._bucket(face, [(1, 0.7), (2, 0.4)], {1}) == "unknown"  # most like an ignored stranger
    assert event_cleanup._bucket(face, [], set()) == "unknown"
    assert event_cleanup._bucket(Face(person_source="auto"), [], set()) == "suggested"


def test_photos_are_cut_into_moments_by_the_time_between_them(library):  # noqa: F811
    folder = _folder(library)
    start = datetime.datetime(2012, 5, 1, 10, 0)
    offsets = {"alice1": 0, "alice2": 30, "alice3": 60, "ben1": 600, "ben2": 630, "both": 4000}  # seconds
    with session_scope() as session:
        for photo in session.execute(select(Photo)).scalars():
            name = photo.filename.removesuffix(".jpg")
            photo.capture_date = start + datetime.timedelta(seconds=offsets[name]) if name in offsets else None
    with session_scope() as session:
        result = event_cleanup.moments(session, None, folder, bad_blur_clause(0.8), gap=120)
    names = [[p["filename"].removesuffix(".jpg") for p in m["photos"]] for m in result["moments"]]
    # "nobody" has no capture date: placed by its file date (today), after the others.
    assert names == [["alice1", "alice2", "alice3"], ["ben1", "ben2"], ["both"], ["nobody"]]
    assert all(m["best"] in {p["id"] for p in m["photos"]} for m in result["moments"])
    with session_scope() as session:
        wider = event_cleanup.moments(session, None, folder, bad_blur_clause(0.8), gap=900)
    assert [len(m["photos"]) for m in wider["moments"]] == [5, 1, 1]


def test_the_page_and_its_endpoints_answer(library, monkeypatch):  # noqa: F811
    folder = _folder(library)
    library.source_directories = [folder]
    library.save()
    monkeypatch.setenv("KEEPERS_APP_SUPPORT_DIR", library.app_support_dir)  # never the real app data
    with TestClient(create_app()) as client:
        assert client.get("/event").status_code == 200
        assert any(f["path"] == folder for f in client.get("/api/event/folders").json()["folders"])
        status = client.get("/api/event/status", params={"folder": folder}).json()
        assert status["photos"] == 7 and status["exists"]
        assert len(client.get("/api/event/moments", params={"folder": folder}).json()["moments"]) >= 1


def test_a_folder_is_cleaned_up_once_every_photo_has_a_decision(library):  # noqa: F811
    folder = _folder(library)
    parent = folder.rsplit("/", 1)[0]
    with session_scope() as session:
        assert event_cleanup.open_events(session, None, parent) == {
            "photos": 7, "folders": [{"path": folder, "photos": 7, "total": 7}], "done_folders": 0}
        photos = session.execute(select(Photo).order_by(Photo.id)).scalars().all()
        ids = [p.id for p in photos]
        photos[0].review_mark, photos[1].review_mark = "KEEP", "DELETE"
    with session_scope() as session:
        assert event_cleanup.open_events(session, None, folder)["folders"] == [{"path": folder, "photos": 5, "total": 7}]
        kept = event_cleanup.keep_undecided(session, None, folder)
        assert len(kept) == 5
    with session_scope() as session:
        assert event_cleanup.open_events(session, None, parent) == {"photos": 0, "folders": [], "done_folders": 1}
        assert session.get(Photo, ids[1]).review_mark == "DELETE"  # decisions stay
        event_cleanup.clear_marks(session, kept)
    with session_scope() as session:
        assert event_cleanup.open_events(session, None, folder)["photos"] == 5


def test_unknown_look_alikes_get_one_number_and_one_stranger(library):  # noqa: F811
    face_job.run_face_search(library, None, everything=True)
    folder = _folder(library)
    with session_scope() as session:
        queue = event_cleanup.faces_to_answer(session, None, folder)
        assert not queue["groups"] and len(queue["unknown"]) == 7  # nobody saved yet
        numbers = {}
        for item in queue["unknown"]:
            numbers.setdefault(item["lookalike"], []).append(item["id"])
        assert sorted(len(ids) for ids in numbers.values()) == [3, 4]  # Ben 3 times, Alice 4 times
        ben = next(ids for ids in numbers.values() if len(ids) == 3)
        tokens = event_cleanup.answer_faces(session, [{"face_id": i, "action": "ignore", "together": 0} for i in ben])
    with session_scope() as session:
        people = {session.get(Face, i).person_id for i in ben}
        assert len(people) == 1 and session.get(Person, people.pop()).ignored  # one stranger, not three
        assert event_cleanup.faces_to_answer(session, None, folder)["total"] == 4
        for token in reversed(tokens):
            event_cleanup.undo_face(session, token)
    with session_scope() as session:
        assert event_cleanup.faces_to_answer(session, None, folder)["total"] == 7
        assert session.get(Person, tokens[0]["created"]) is None  # the stranger went with the answers


def test_a_parents_loose_photos_come_after_its_events(library):  # noqa: F811
    folder = _folder(library)
    with session_scope() as session:
        photos = session.execute(select(Photo).order_by(Photo.id)).scalars().all()
        photos[0].directory = f"{folder}/2013_05_Spring_Fair"
        photos[1].directory = f"{folder}/2013_02_Lisbon"
    with session_scope() as session:
        opened = event_cleanup.open_events(session, None, folder)
    assert [f["path"] for f in opened["folders"]] == [f"{folder}/2013_02_Lisbon", f"{folder}/2013_05_Spring_Fair", folder]


def test_all_unknown_faces_as_strangers_one_per_look_alike_group(library):  # noqa: F811
    face_job.run_face_search(library, None, everything=True)
    folder = _folder(library)
    with session_scope() as session:
        unknown = event_cleanup.faces_to_answer(session, None, folder)["unknown"]
        lone = unknown[0]["id"]  # as if seen only once: a stranger of its own
        tokens = event_cleanup.answer_faces(session, [
            {"face_id": i["id"], "action": "ignore", **({} if i["id"] == lone else {"together": i["lookalike"]})}
            for i in unknown])
    with session_scope() as session:
        people = {i["id"]: session.get(Face, i["id"]).person_id for i in unknown}
        assert len(set(people.values())) == 3  # two look-alike groups + the lone face
        assert all(session.get(Person, p).ignored for p in people.values())
        assert event_cleanup.faces_to_answer(session, None, folder)["total"] == 0
        event_cleanup.undo_faces(session, tokens)
    with session_scope() as session:
        assert event_cleanup.faces_to_answer(session, None, folder)["total"] == 7
        assert not session.query(Person).filter(Person.ignored.is_(True)).count()  # the strangers went too


def test_the_folder_list_counts_decided_photos_up_into_parents(library):  # noqa: F811
    folder = _folder(library)
    with session_scope() as session:
        photos = session.execute(select(Photo).order_by(Photo.id)).scalars().all()
        for p in photos[:2]:  # fully decided
            p.directory, p.review_mark = f"{folder}/done", "KEEP"
        photos[1].review_mark = "DELETE"
        for p in photos[2:5]:  # partly decided
            p.directory = f"{folder}/part"
        photos[2].review_mark = "KEEP"
        for p in photos[5:]:  # undecided
            p.directory = f"{folder}/none"
    with session_scope() as session:
        listed = {f["path"]: (f["photos"], f["decided"]) for f in event_cleanup.folders(session, [folder])}
    assert listed[f"{folder}/done"] == (2, 2)
    assert listed[f"{folder}/part"] == (3, 1)
    assert listed[f"{folder}/none"] == (len(photos) - 5, 0)
    assert listed[folder] == (len(photos), 3)  # the parent totals its subfolders


def test_the_folder_list_leaves_out_packages_and_their_insides(library):  # noqa: F811
    folder = _folder(library)
    booth = Path(folder) / "Photo Booth Library"  # a package without an extension
    (booth / "Contents").mkdir(parents=True)
    (booth / "Contents" / "PkgInfo").write_text("APPL????")
    with session_scope() as session:
        photos = session.execute(select(Photo).order_by(Photo.id)).scalars().all()
        photos[0].directory = f"{folder}/Lightroom Library.lrlibrary/abc/proxies/1080p/617"
        photos[1].directory = f"{folder}/Lightroom Library.lrlibrary/abc/originals/2026/2026-01-01"
        photos[2].directory = f"{booth}/Pictures"
        photos[3].directory = f"{folder}/Rome"
    with session_scope() as session:
        listed = {f["path"]: f["photos"] for f in event_cleanup.folders(session, [folder])}
    assert set(listed) == {folder, f"{folder}/Rome"}
    assert listed[folder] == len(photos)  # their photos still count in the folder above


def _to_answer(config, folder) -> int:
    with session_scope() as session:
        return event_cleanup.status(config, session, None, folder, bad_blur_clause(0.8))["faces"]["to_answer"]


def test_small_and_blurred_faces_of_nobody_known_are_left_out_until_asked_for(library):  # noqa: F811
    face_job.run_face_search(library, None, everything=True)
    folder = _folder(library)
    with session_scope() as session:
        groups = {g["size"]: g["face_ids"] for g in face_labels.groups(session, None)["groups"]}
        alice, ben = groups[4], groups[3]
        # One face failing each part of face_job.comparable; Ben's third face passes.
        session.get(Face, ben[0]).size_px = face_job.MIN_COMPARE_PX - 1
        session.get(Face, ben[1]).sharpness = face_job.MIN_COMPARE_SHARPNESS - 1
        session.get(Face, alice[0]).score = face_job.MIN_COMPARE_SCORE - 0.01
    with session_scope() as session:
        queue = event_cleanup.faces_to_answer(session, None, folder)
        assert {i["id"] for i in queue["unknown"]} == {ben[2], *alice[1:]}
        assert set(queue["small"]) == {ben[0], ben[1], alice[0]}
        # Not in the look-alikes either: Ben's face that's left is one seen only once.
        numbers = [i["lookalike"] for i in queue["unknown"]]
        assert numbers.count(_item(queue, ben[2])["lookalike"]) == 1
        every = event_cleanup.faces_to_answer(session, None, folder, show_small=True)
        assert len(every["unknown"]) == every["total"] == 7 and set(every["small"]) == set(queue["small"])
        assert len({_item(every, i)["lookalike"] for i in ben}) == 1
    assert _to_answer(library, folder) == queue["total"] == 4


def test_a_small_face_that_looks_like_somebody_is_still_offered_and_counted(library):  # noqa: F811
    face_job.run_face_search(library, None, everything=True)
    folder = _folder(library)
    with session_scope() as session:
        alice = next(g for g in face_labels.groups(session, None)["groups"] if g["size"] == 4)["face_ids"]
        for face_id in alice[2:]:
            session.get(Face, face_id).size_px = 20
    assert _to_answer(library, folder) == 5  # nobody is named yet: they look like nobody
    with session_scope() as session:
        person = event_cleanup.answer_faces(session, [
            {"face_id": i, "action": "name", "name": "Alice"} for i in alice[:2]])[0]["person"]["id"]
    # The count is kept between polls, but not past a new name, or a "not her" and its undo.
    assert _to_answer(library, folder) == 5  # her two small faces and Ben's three
    with session_scope() as session:
        queue = event_cleanup.faces_to_answer(session, None, folder)
        assert {i["id"] for i in queue["groups"][0]["suggested"]} == set(alice[2:]) and not queue["small"]
        tokens = event_cleanup.answer_faces(session, [{"face_id": alice[2], "action": "not", "person_id": person}])
    with session_scope() as session:
        queue = event_cleanup.faces_to_answer(session, None, folder)
        assert queue["small"] == [alice[2]] and queue["total"] == 4
    assert _to_answer(library, folder) == 4
    with session_scope() as session:
        event_cleanup.undo_faces(session, tokens)
        session.get(Face, alice[0]).size_px = 20  # a named face is never affected
    assert _to_answer(library, folder) == 5


def test_taking_back_keep_all_leaves_a_later_delete_mark(library, monkeypatch):  # noqa: F811
    folder = _folder(library)
    library.source_directories = [folder]
    library.save()
    monkeypatch.setenv("KEEPERS_APP_SUPPORT_DIR", library.app_support_dir)  # never the real app data
    with TestClient(create_app()) as client:
        kept = client.post("/api/event/keep-undecided", json={"folder": folder}).json()["photo_ids"]
        assert len(kept) == 7
        with session_scope() as session:
            session.get(Photo, kept[0]).review_mark = "DELETE"  # decided again afterwards
        assert client.post("/api/event/clear-marks", json={"photo_ids": kept, "only": "KEEP"}).status_code == 200
    with session_scope() as session:
        marks = [session.get(Photo, i).review_mark for i in kept]
    assert marks == ["DELETE"] + [None] * 6
