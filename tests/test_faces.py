"""Face search: boxes, grouping, matching, the background job, naming and searching.

The real models are never downloaded here: the job runs with a stand-in for
faces.find_faces that "recognises" people from the test picture's width, the way
tests/test_rotation_classifier.py uses a tiny stand-in featurizer.
"""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image
from sqlalchemy import select

from app import face_labels, face_models, ignored_faces
from app.api.routes_metadata import _content_changed
from app.api.routes_photos import list_photos
from app.db.models import Face, FaceScan, Person, Photo
from app.db.session import session_scope
from app.scanner import face_grouping, face_job
from app.scanner import faces as fd
from app.scanner.discovery import discover_images
from app.scanner.pipeline import process_file


def _unit(v: np.ndarray) -> np.ndarray:
    return (v / np.linalg.norm(v)).astype(np.float32)


def _person(index: int, rng: np.random.Generator) -> np.ndarray:
    """A face of person `index`: their own direction plus a little noise."""
    base = np.zeros(128, np.float32)
    base[index] = 1.0
    return _unit(base + 0.04 * rng.standard_normal(128).astype(np.float32))


# --- boxes ------------------------------------------------------------------------------

@pytest.mark.parametrize("degrees", [0, 90, 180, 270])
def test_box_found_in_a_turned_picture_maps_back_to_the_upright_one(degrees):
    upright = np.zeros((300, 400), np.uint8)  # 400 wide, 300 high
    upright[50:110, 260:300] = 255  # the "face": x 260-300, y 50-110
    turned = np.ascontiguousarray(np.rot90(upright, k=-(degrees // 90)))
    ys, xs = np.nonzero(turned)
    box = (xs.min(), ys.min(), xs.max() + 1 - xs.min(), ys.max() + 1 - ys.min())
    x, y, w, h = fd.box_in_upright(box, turned.shape, degrees)
    assert (round(x * 400), round(y * 300), round(w * 400), round(h * 300)) == (260, 50, 40, 60)


# --- grouping and matching --------------------------------------------------------------

def test_faces_of_the_same_person_are_grouped_together():
    rng = np.random.default_rng(1)
    people_of = [0] * 6 + [1] * 4 + [2]
    x = np.stack([_person(p, rng) for p in people_of])
    groups = face_grouping.group_faces(x)
    assert len(set(groups[:6])) == 1 and len(set(groups[6:10])) == 1
    assert len({groups[0], groups[6], groups[10]}) == 3
    assert groups[0] == 0  # biggest group first
    assert face_grouping.group_faces(np.empty((0, 128), np.float32)).shape == (0,)


def test_a_face_is_matched_to_the_person_it_looks_like_unless_the_user_said_no():
    rng = np.random.default_rng(2)
    named = np.stack([_person(0, rng) for _ in range(3)] + [_person(1, rng) for _ in range(3)])
    named_people = np.array([10, 10, 10, 20, 20, 20])
    candidates = np.stack([_person(0, rng), _person(1, rng), _person(5, rng), _person(0, rng)])
    results = face_grouping.match_people(candidates, named, named_people, [set(), set(), set(), {10}])
    assert [person for person, _ in results] == [10, 20, None, None]


def test_ranking_scores_each_person_by_their_three_closest_named_faces():
    # People's named faces in any order, one person with fewer than three faces.
    rng = np.random.default_rng(4)
    named_people = np.array([20, 10, 30, 10, 20, 10, 20, 10, 20, 30])
    named = np.stack([_person(int(p) // 10, rng) for p in named_people])
    candidates = np.stack([_person(1, rng), _person(2, rng), _person(3, rng)])
    rejected = [set(), {20}, set()]
    sims = candidates @ named.T
    for i, ranked in enumerate(face_grouping.ranked_people(candidates, named, named_people, rejected, top=3)):
        expected = {int(p): float(np.sort(sims[i, named_people == p])[::-1][:3].mean())
                    for p in np.unique(named_people) if int(p) not in rejected[i]}
        best = sorted(expected.items(), key=lambda kv: -kv[1])
        assert [p for p, _ in ranked] == [p for p, _ in best]
        assert np.allclose([s for _, s in ranked], [s for _, s in best], atol=1e-6)


def test_matching_again_without_changes_writes_nothing(library):
    # A correction re-matches every face; only the faces whose name or group really
    # change are written (rewriting them all made each "It's X" / "Not X" click slow).
    from sqlalchemy import event

    face_job.run_face_search(library, None, everything=True)
    with session_scope() as session:
        alice = next(g for g in face_labels.groups(session, None)["groups"] if g["size"] == 4)
        face_labels.name_faces(session, None, alice["face_ids"][:2], "Alice")
    updates = []
    with session_scope() as session:
        engine = session.get_bind()
        listen = lambda conn, cursor, statement, *args: updates.append(statement) if statement.startswith("UPDATE faces") else None  # noqa: E731
        event.listen(engine, "before_cursor_execute", listen)
        try:
            before = face_job.regroup(session, None)
            after = face_job.regroup(session, None)
        finally:
            event.remove(engine, "before_cursor_execute", listen)
    assert updates == [] and before == after


# --- the job, with a stand-in for the models ---------------------------------------------

# Test pictures are told apart by width: who the stand-in "finds" in them.
_WHO = {200: [0], 210: [1], 220: [0, 1], 230: [], 240: [0]}


@pytest.fixture
def library(tmp_path: Path, app_config, monkeypatch):
    root = tmp_path / "Fotos"
    root.mkdir()
    sizes = {"alice1": 200, "alice2": 200, "alice3": 240, "ben1": 210, "ben2": 210, "both": 220, "nobody": 230}
    for i, (name, width) in enumerate(sizes.items()):
        colour = (i * 30 % 255, 90, 160)
        Image.new("RGB", (width, 150), colour).save(root / f"{name}.jpg", "JPEG", quality=90)
    for discovered in discover_images(str(root)):
        with session_scope() as session:
            process_file(session, app_config, discovered)

    rng = np.random.default_rng(3)

    def stand_in(image, detector_path, recognizer_path):
        found = []
        for n, person in enumerate(_WHO[image.size[0]]):
            found.append(fd.FoundFace(
                box=(0.1 + 0.4 * n, 0.2, 0.3, 0.4), score=0.95, size_px=80, turned=0,
                descriptor=_person(person, rng),
                crop=rng.integers(0, 256, (fd.CROP_PX, fd.CROP_PX, 3), dtype=np.uint8),  # detailed = sharp
            ))
        return found

    monkeypatch.setattr(fd, "find_faces", stand_in)
    monkeypatch.setattr(face_models, "is_ready", lambda config: True)
    return app_config


def _photo(name: str) -> Photo:
    with session_scope() as session:
        return session.execute(select(Photo).where(Photo.filename == f"{name}.jpg")).scalar_one()


def _listed(**filters) -> set[str]:
    args = dict(quality=None, reason=None, manual=None, directory=None, year=None, file_type=None, analyzed=None,
                error=None, duplicate_status=None, duplicate_group=None, needs_rotation=None,
                sort="filename", page=1, page_size=500)
    args.update(filters)
    with session_scope() as session:
        return {p["filename"].removesuffix(".jpg") for p in list_photos(session=session, **args)["photos"]}


def test_finding_faces_stores_them_counts_them_and_groups_look_alikes(library):
    summary = face_job.run_face_search(library, None, everything=True)
    assert summary["looked_at"] == 7 and summary["faces_found"] == 7
    assert _photo("both").face_count == 2 and _photo("nobody").face_count == 0
    with session_scope() as session:
        faces = session.execute(select(Face)).scalars().all()
        assert {f.sha256 for f in faces} <= {s for (s,) in session.execute(select(FaceScan.sha256))}
        assert all(fd.crop_path(library.face_crops_dir, f.sha256, f.number).exists() for f in faces)
        groups = face_labels.groups(session, None, include_small=True)["groups"]
    assert sorted(g["size"] for g in groups) == [3, 4]  # Alice 4 times, Ben 3 times

    def nothing_new(*args):
        raise AssertionError("a picture was looked at twice")

    library_find = fd.find_faces
    try:
        fd.find_faces = nothing_new
        assert face_job.run_face_search(library, None, everything=True)["looked_at"] == 0
    finally:
        fd.find_faces = library_find


def test_after_a_scan_only_photos_scanned_since_setup_are_looked_at(library):
    (library.models_dir).mkdir(parents=True, exist_ok=True)
    (library.models_dir / face_models.STATE_FILE).write_text(json.dumps({"enabled_at": "2999-01-01T00:00:00"}))
    assert face_job.run_face_search(library, None)["looked_at"] == 0  # all scanned "before" setup
    assert _photo("alice1").face_count is not None  # still the scan's own quick count
    assert face_job.run_face_search(library, None, everything=True)["looked_at"] == 7


def test_naming_a_group_names_its_look_alikes_and_finds_the_photos(library):
    face_job.run_face_search(library, None, everything=True)
    with session_scope() as session:
        alice = next(g for g in face_labels.groups(session, None)["groups"] if g["size"] == 4)
        face_labels.name_faces(session, None, alice["face_ids"][:2], "Alice")
        sources = [f.person_source for f in session.execute(select(Face).where(Face.id.in_(alice["face_ids"]))).scalars()]
        alice_id = face_labels.person_named(session, "alice", create=False).id
    assert sorted(sources) == ["auto", "auto", "user", "user"]  # the other two were matched to her
    assert _listed(people=str(alice_id)) == {"alice1", "alice2", "alice3", "both"}
    assert _listed(search="ali") == {"alice1", "alice2", "alice3", "both"}

    with session_scope() as session:
        ben = face_labels.groups(session, None)["groups"][0]
        face_labels.name_faces(session, None, ben["face_ids"], "Ben")
        ben_id = face_labels.person_named(session, "Ben", create=False).id
        listed = {p["name"]: p["photos"] for p in face_labels.people(session, None)}
    assert listed == {"Alice": 4, "Ben": 3}
    assert _listed(people=f"{alice_id},{ben_id}") == {"both"}  # with Alice AND Ben


def test_correcting_one_face_is_remembered(library):
    face_job.run_face_search(library, None, everything=True)
    with session_scope() as session:
        alice = next(g for g in face_labels.groups(session, None)["groups"] if g["size"] == 4)
        face_labels.name_faces(session, None, alice["face_ids"][:2], "Alice")
        auto = session.execute(select(Face).where(Face.person_source == "auto")).scalars().first()
        face_labels.correct_face(session, None, auto.id, "not")
    with session_scope() as session:
        face = session.get(Face, auto.id)
        alice_id = face_labels.person_named(session, "Alice", create=False).id
        assert face.person_id is None and alice_id in json.loads(face.rejected)
        face_job.regroup(session, None)  # still not her after matching again
        assert session.get(Face, auto.id).person_id is None

        face_labels.correct_face(session, None, auto.id, "not_face")
        sha = session.get(Face, auto.id).sha256
    with session_scope() as session:
        photo = session.execute(select(Photo).where(Photo.sha256 == sha)).scalars().first()
        assert photo.face_count == len(_WHO[photo.width]) - 1


def test_renaming_to_an_existing_name_merges_the_two_people(library):
    face_job.run_face_search(library, None, everything=True)
    with session_scope() as session:
        groups = face_labels.groups(session, None)["groups"]
        face_labels.name_faces(session, None, groups[0]["face_ids"], "Alice")
        face_labels.name_faces(session, None, groups[1]["face_ids"], "Alice B")
        b = face_labels.person_named(session, "Alice B", create=False)
        result = face_labels.rename_person(session, None, b.id, "alice")
        assert result["merged"] and result["person"]["name"] == "Alice"
        assert [p["name"] for p in face_labels.people(session, None)] == ["Alice"]
        with pytest.raises(ValueError):
            face_labels.person_named(session, "   ")


def test_faces_and_names_survive_a_metadata_edit(library):
    face_job.run_face_search(library, None, everything=True)
    with session_scope() as session:
        photo = session.execute(select(Photo).where(Photo.filename == "ben1.jpg")).scalar_one()
        old_sha = photo.sha256
        face_ids = [f.id for f in session.execute(select(Face).where(Face.sha256 == old_sha)).scalars()]
        face_labels.name_faces(session, None, face_ids, "Ben")
        # Stand-in for a metadata write: the bytes change, the picture doesn't.
        with open(photo.path, "ab") as f:
            f.write(b"\x00")
        _content_changed(session, library, photo)
        new_sha = photo.sha256
    assert new_sha != old_sha
    with session_scope() as session:
        faces = session.execute(select(Face).where(Face.sha256 == new_sha)).scalars().all()
        assert [f.person_source for f in faces] == ["user"]
        assert session.get(FaceScan, new_sha) is not None
        assert fd.crop_path(library.face_crops_dir, new_sha, 0).exists()
    assert "ben1" in _listed(search="Ben")


def test_models_are_only_installed_if_their_fingerprints_match(app_config, monkeypatch, tmp_path: Path):
    payload = {face_models.DETECTOR.url: b"detector bytes", face_models.RECOGNIZER.url: b"recognizer bytes"}
    for name, model in (("DETECTOR", face_models.DETECTOR), ("RECOGNIZER", face_models.RECOGNIZER)):
        data = payload[model.url]
        monkeypatch.setattr(face_models, name, face_models.ModelFile(
            model.filename, hashlib.sha256(data).hexdigest(), len(data), model.url))
    monkeypatch.setattr(face_models, "MODELS", (face_models.DETECTOR, face_models.RECOGNIZER))

    monkeypatch.setattr(face_models.urllib.request, "urlopen", lambda url, timeout: io.BytesIO(b"tampered"))
    with pytest.raises(ValueError):
        face_models.download(app_config)
    assert not face_models.is_ready(app_config) and face_models.enabled_at(app_config) is None

    monkeypatch.setattr(face_models.urllib.request, "urlopen", lambda url, timeout: io.BytesIO(payload[url]))
    face_models.download(app_config)
    assert face_models.is_ready(app_config) and face_models.enabled_at(app_config) is not None


def test_a_persons_faces_can_be_checked_moved_and_rejected(library):
    face_job.run_face_search(library, None, everything=True)
    with session_scope() as session:
        alice = next(g for g in face_labels.groups(session, None)["groups"] if g["size"] == 4)
        face_labels.name_faces(session, None, alice["face_ids"][:2], "Alice")
        alice_id = face_labels.person_named(session, "Alice", create=False).id
        listed = face_labels.person_faces(session, None, alice_id)
        assert (listed["confirmed_total"], listed["suggested_total"]) == (2, 2)

        suggested = [f["id"] for f in listed["suggested"]]
        face_labels.reject_faces(session, None, suggested[:1], alice_id)
        face_labels.name_faces(session, None, suggested[1:], "Hanna")  # moved to someone else
        listed = face_labels.person_faces(session, None, alice_id)
        assert (listed["confirmed_total"], listed["suggested_total"]) == (2, 0)
        rejected = session.get(Face, suggested[0])
        assert rejected.person_id != alice_id and alice_id in json.loads(rejected.rejected)
        assert session.get(Face, suggested[1]).person_source == "user"
        with pytest.raises(LookupError):
            face_labels.person_faces(session, None, 9999)


def test_a_scan_finds_faces_in_its_folder_even_in_old_photos(library, tmp_path: Path):
    # Face search was set up after these photos were scanned, e.g. a folder that was
    # removed and is now back: a scan of it skips the unchanged files, but face search
    # still looks at them.
    (library.models_dir).mkdir(parents=True, exist_ok=True)
    (library.models_dir / face_models.STATE_FILE).write_text(json.dumps({"enabled_at": "2999-01-01T00:00:00"}))
    assert face_job.run_face_search(library, None, folder=str(tmp_path / "elsewhere"))["looked_at"] == 0
    assert face_job.run_face_search(library, None, folder=str(tmp_path / "Fotos"))["looked_at"] == 7


def test_favorites_are_kept_and_survive_a_merge(library):
    face_job.run_face_search(library, None, everything=True)
    with session_scope() as session:
        groups = face_labels.groups(session, None)["groups"]
        face_labels.name_faces(session, None, groups[0]["face_ids"], "Alice")
        face_labels.name_faces(session, None, groups[1]["face_ids"], "Alice B")
        b = face_labels.person_named(session, "Alice B", create=False)
        face_labels.set_favorite(session, b.id, True)
        assert {p["name"]: p["favorite"] for p in face_labels.people(session, None)} == {"Alice": False, "Alice B": True}
        face_labels.rename_person(session, None, b.id, "Alice")
        assert [(p["name"], p["favorite"]) for p in face_labels.people(session, None)] == [("Alice", True)]


def _ignored_groups(session) -> list[dict]:
    return ignored_faces.ignored_groups(ignored_faces._library_faces(session, None))


def test_ignored_faces_and_their_look_alikes_are_never_offered_again(library):
    face_job.run_face_search(library, None, everything=True)
    with session_scope() as session:
        ben = next(g for g in face_labels.groups(session, None)["groups"] if g["size"] == 3)
        result = face_labels.ignore_faces(session, None, ben["face_ids"][:2])
        ignored_id = result["ignored_id"]
        # The third Ben face looks like the ignored ones: matched to them, not offered.
        assert [g["size"] for g in face_labels.groups(session, None, include_small=True)["groups"]] == [4]
        assert [g["size"] for g in _ignored_groups(session)] == [3]
        assert face_labels.people(session, None) == []  # never listed as a person
        both = session.execute(select(Photo).where(Photo.filename == "both.jpg")).scalar_one()
        assert sorted(f["source"] or "" for f in face_labels.faces_of_photo(session, both.sha256)) == ["", "ignored"]
    assert _listed(search="(ignored)") == set()  # its internal name is never searched

    with session_scope() as session:
        face_labels.remove_person(session, None, ignored_id)  # "Bring back"
        assert sorted(g["size"] for g in face_labels.groups(session, None)["groups"]) == [3, 4]
        assert _ignored_groups(session) == []


def test_several_groups_are_ignored_at_once_each_on_its_own(library):
    face_job.run_face_search(library, None, everything=True)
    with session_scope() as session:
        groups = face_labels.groups(session, None)["groups"]
        result = face_labels.ignore_groups(session, None, [(g["face_ids"], []) for g in groups])
        assert len(result["ignored_ids"]) == 2 and result["groups"] == 0
        assert sorted(g["size"] for g in _ignored_groups(session)) == [3, 4]
        assert face_labels.groups(session, None, include_small=True)["groups"] == []


def test_ignoring_the_same_group_twice_leaves_no_empty_entries(library):
    face_job.run_face_search(library, None, everything=True)
    with session_scope() as session:
        group = face_labels.groups(session, None)["groups"][0]
        face_labels.ignore_groups(session, None, [(group["face_ids"], [])])
        face_labels.ignore_groups(session, None, [(group["face_ids"], [])])  # e.g. two clicks
        ignored = session.execute(select(Person).where(Person.ignored.is_(True))).scalars().all()
        assert len(ignored) == 1


def test_news_counts_the_faces_found_since_a_time(library):
    import datetime
    before = datetime.datetime(2000, 1, 1)
    face_job.run_face_search(library, None, everything=True)
    with session_scope() as session:
        alice = next(g for g in face_labels.groups(session, None)["groups"] if g["size"] == 4)
        face_labels.name_faces(session, None, alice["face_ids"][:2], "Alice")
        news = face_labels.news(session, None, before)
        assert (news["faces"], news["photos"], news["suggested"], news["unnamed"], news["named"]) == (7, 6, 2, 3, 2)
        assert news["suggested_people"] == [{"name": "Alice", "faces": 2}]
        later = face_labels.news(session, None, datetime.datetime.fromisoformat(news["now"]))
        assert later["faces"] == 0


def test_people_are_found_by_name_and_tag_and_combined(library):
    face_job.run_face_search(library, None, everything=True)
    with session_scope() as session:
        groups = {g["size"]: g["face_ids"] for g in face_labels.groups(session, None)["groups"]}
        face_labels.name_faces(session, None, groups[4], "Alice")
        face_labels.name_faces(session, None, groups[3], "Möö")
    alice, moo = {"alice1", "alice2", "alice3", "both"}, {"ben1", "ben2", "both"}
    assert _listed(search="alice") == alice  # an exact name: that person
    assert _listed(search="#Alice") == _listed(search="#ali") == alice
    assert _listed(search="#MÖÖ") == moo  # any case, also beyond ASCII
    assert _listed(search="#Alice AND #Möö") == _listed(search="#Alice #Möö") == {"both"}
    assert _listed(search="#Alice OR #Möö") == alice | moo
    assert _listed(search="#Alice NOT #Möö") == _listed(search="#Alice -#Möö") == alice - {"both"}
    # Neither a person nor a keyword: plain words (here the file name).
    assert _listed(search="#Alice AND #Möö OR #nobody") == {"both", "nobody"}
    assert _listed(search="#Alice AND #Möö AND #nobody") == set()


# --- step 2 of "good enough to compare": blurred background faces -------------------------

def test_a_blurred_face_is_less_sharp_and_fails_the_second_step():
    rng = np.random.default_rng(5)
    detailed = rng.integers(0, 256, (fd.CROP_PX, fd.CROP_PX, 3), dtype=np.uint8)
    blurred = cv2.GaussianBlur(detailed, (0, 0), 6)
    assert fd.crop_sharpness(blurred) < face_job.MIN_COMPARE_SHARPNESS <= fd.crop_sharpness(detailed)
    assert face_job.comparable(80, 0.95, fd.crop_sharpness(detailed))
    assert not face_job.comparable(80, 0.95, fd.crop_sharpness(blurred))
    assert not face_job.comparable(20, 0.95, fd.crop_sharpness(detailed))  # step 1 still applies
    assert face_job.comparable(80, 0.95, None)  # not measured yet


def _blur_crop(config, face: Face) -> None:
    Image.new("RGB", (fd.CROP_PX, fd.CROP_PX), (120, 110, 100)).save(
        fd.crop_path(config.face_crops_dir, face.sha256, face.number), "JPEG")


def test_blurred_faces_are_left_out_of_groups_and_matching_but_counted(library):
    face_job.run_face_search(library, None, everything=True)
    with session_scope() as session:
        assert all(f.sharpness >= face_job.MIN_COMPARE_SHARPNESS for f in session.execute(select(Face)).scalars())
        assert face_labels.groups(session, None)["hidden_background_faces"] == 0
        alice = next(g for g in face_labels.groups(session, None)["groups"] if g["size"] == 4)
        # Faces stored before sharpness was kept: one of Alice's is blurred in its crop.
        session.execute(Face.__table__.update().values(sharpness=None))
        _blur_crop(library, session.get(Face, alice["face_ids"][3]))
    face_job.run_face_search(library, None, everything=True)  # measures them from their crops
    with session_scope() as session:
        assert session.execute(select(Face).where(Face.sharpness.is_(None))).first() is None
        listed = face_labels.groups(session, None, include_small=True)
        assert sorted(g["size"] for g in listed["groups"]) == [3, 3]
        assert listed["hidden_background_faces"] == 1
        # Naming Alice does not suggest her name for the blurred face.
        face_labels.name_faces(session, None, listed["groups"][0]["face_ids"], "Alice")
        blurred = session.get(Face, alice["face_ids"][3])
        assert blurred.person_id is None and blurred.group_key is None


def test_a_named_blurry_face_stays_named_and_old_suggestions_are_taken_back(library):
    face_job.run_face_search(library, None, everything=True)
    with session_scope() as session:
        alice = next(g for g in face_labels.groups(session, None)["groups"] if g["size"] == 4)
        face_labels.name_faces(session, None, alice["face_ids"][:2], "Alice")
        auto = session.execute(select(Face).where(Face.person_source == "auto")).scalars().all()
        assert len(auto) == 2
        # One face the user named and one suggestion turn out to be blurry.
        named, suggested = session.get(Face, alice["face_ids"][0]), auto[0]
        named.sharpness = suggested.sharpness = 1.0
        session.flush()
        face_job.regroup(session, None)
        assert (named.person_source, named.person_id) == ("user", face_labels.person_named(session, "Alice").id)
        assert suggested.person_id is None and suggested.person_source is None
        # The named face isn't counted as left out; the blurry unnamed one is.
        assert face_labels.groups(session, None)["hidden_background_faces"] == 1
