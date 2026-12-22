from __future__ import annotations

import shutil
import time
from pathlib import Path

from app.api.routes_photos import ConfirmDeleteRequest, confirm_delete, request_delete
from app.config import AppConfig
from app.db.crud import get_photo_by_path
from app.db.session import session_scope
from app.scanner.discovery import discover_images
from app.scanner.duplicate_detection import detect_duplicates, refresh_group_after_removal
from app.scanner.pipeline import process_file
from tests.conftest import make_blurred_image, make_sharp_image

CONFIRM_COOLDOWN = 0.35


def _scan(source_dir: Path, app_config: AppConfig) -> None:
    for discovered in discover_images(str(source_dir)):
        with session_scope() as session:
            process_file(session, app_config, discovered)


def test_byte_identical_files_are_exact_duplicates(tmp_path: Path, app_config: AppConfig):
    d = tmp_path / "photos"
    d.mkdir()
    make_sharp_image(d / "a.jpg")
    shutil.copyfile(d / "a.jpg", d / "a_copy.jpg")
    make_sharp_image(d / "unrelated.jpg", size=601)  # different pixel data -> different hash

    _scan(d, app_config)
    with session_scope() as session:
        summary = detect_duplicates(session, app_config.duplicate_hamming_threshold)
        assert summary.exact_duplicate_groups == 1
        assert summary.exact_duplicate_photos == 2

        a = get_photo_by_path(session, str(d / "a.jpg"))
        a_copy = get_photo_by_path(session, str(d / "a_copy.jpg"))
        unrelated = get_photo_by_path(session, str(d / "unrelated.jpg"))

        assert a.duplicate_status == "EXACT_DUPLICATE"
        assert a_copy.duplicate_status == "EXACT_DUPLICATE"
        assert a.duplicate_group_id == a_copy.duplicate_group_id
        assert a.duplicate_group_size == 2
        assert unrelated.duplicate_status == "UNIQUE"
        assert unrelated.duplicate_group_id is None


def test_near_identical_images_are_possible_visual_duplicates(tmp_path: Path, app_config: AppConfig):
    d = tmp_path / "photos"
    d.mkdir()
    # Same underlying noise pattern, one blurred -- different bytes and different
    # sha256, but a similar enough perceptual hash to be flagged as visually related.
    make_sharp_image(d / "sharp.jpg")
    make_blurred_image(d / "blurred.jpg")

    _scan(d, app_config)
    with session_scope() as session:
        sharp = get_photo_by_path(session, str(d / "sharp.jpg"))
        blurred = get_photo_by_path(session, str(d / "blurred.jpg"))
        assert sharp.sha256 != blurred.sha256  # not byte-identical

    # Use a generous threshold for this test -- the point is exercising the
    # grouping logic, not tuning the "real" default threshold.
    with session_scope() as session:
        detect_duplicates(session, hamming_threshold=32)
        sharp = get_photo_by_path(session, str(d / "sharp.jpg"))
        blurred = get_photo_by_path(session, str(d / "blurred.jpg"))
        assert sharp.duplicate_status == "POSSIBLE_VISUAL_DUPLICATE"
        assert blurred.duplicate_status == "POSSIBLE_VISUAL_DUPLICATE"
        assert sharp.duplicate_group_id == blurred.duplicate_group_id


def test_photo_can_be_exact_duplicate_of_one_and_visually_similar_to_another(tmp_path: Path, app_config: AppConfig):
    """a.jpg is byte-identical to a_copy.jpg AND a re-compressed (blurred) near-copy
    of a_blurred.jpg. The exact relationship must win for a.jpg's own displayed
    status, but that must not swallow the separate near-duplicate relationship --
    a_blurred.jpg still needs to come back flagged as a possible duplicate of a.jpg."""
    d = tmp_path / "photos"
    d.mkdir()
    make_sharp_image(d / "a.jpg")
    shutil.copyfile(d / "a.jpg", d / "a_copy.jpg")
    make_blurred_image(d / "a_blurred.jpg")  # same seed as a.jpg -> visually related, not byte-identical
    _scan(d, app_config)

    with session_scope() as session:
        detect_duplicates(session, hamming_threshold=32)
        a = get_photo_by_path(session, str(d / "a.jpg"))
        a_copy = get_photo_by_path(session, str(d / "a_copy.jpg"))
        a_blurred = get_photo_by_path(session, str(d / "a_blurred.jpg"))

        assert a.duplicate_status == "EXACT_DUPLICATE"
        assert a_copy.duplicate_status == "EXACT_DUPLICATE"
        assert a.duplicate_group_id == a_copy.duplicate_group_id

        assert a_blurred.duplicate_status == "POSSIBLE_VISUAL_DUPLICATE"
        assert a_blurred.duplicate_group_size >= 2, "a_blurred's group must still count a.jpg as a member"


def test_recompute_clears_stale_groups(tmp_path: Path, app_config: AppConfig):
    """If a duplicate is later modified so it's no longer identical, a recompute
    must clear its stale duplicate_status rather than leaving it flagged forever."""
    d = tmp_path / "photos"
    d.mkdir()
    make_sharp_image(d / "a.jpg")
    shutil.copyfile(d / "a.jpg", d / "a_copy.jpg")
    _scan(d, app_config)

    with session_scope() as session:
        detect_duplicates(session, app_config.duplicate_hamming_threshold)
        a = get_photo_by_path(session, str(d / "a.jpg"))
        assert a.duplicate_status == "EXACT_DUPLICATE"

    # Replace the copy with unrelated content and rescan.
    make_blurred_image(d / "a_copy.jpg")
    _scan(d, app_config)

    with session_scope() as session:
        detect_duplicates(session, hamming_threshold=0)
        a = get_photo_by_path(session, str(d / "a.jpg"))
        assert a.duplicate_status == "UNIQUE"
        assert a.duplicate_group_id is None


def test_refresh_group_after_removal_reverts_lone_survivor_to_unique(tmp_path: Path, app_config: AppConfig):
    """Deleting one member of a 2-photo exact-duplicate group must clear the
    survivor's stale duplicate flag -- a single photo can't be a 'duplicate'."""
    d = tmp_path / "photos"
    d.mkdir()
    make_sharp_image(d / "a.jpg")
    shutil.copyfile(d / "a.jpg", d / "a_copy.jpg")
    _scan(d, app_config)

    with session_scope() as session:
        detect_duplicates(session, app_config.duplicate_hamming_threshold)
        a = get_photo_by_path(session, str(d / "a.jpg"))
        a_copy = get_photo_by_path(session, str(d / "a_copy.jpg"))
        assert a.duplicate_status == "EXACT_DUPLICATE"
        group_id = a_copy.duplicate_group_id

        # Simulate a_copy having just been deleted.
        a_copy.is_deleted = True
        refresh_group_after_removal(session, group_id)

    with session_scope() as session:
        a = get_photo_by_path(session, str(d / "a.jpg"))
        assert a.duplicate_status == "UNIQUE"
        assert a.duplicate_group_id is None
        assert a.duplicate_group_size == 1


def test_refresh_group_after_removal_shrinks_larger_group_size(tmp_path: Path, app_config: AppConfig):
    """Deleting one member of a 3-photo group leaves the other two correctly
    flagged as duplicates of each other, with an updated group size."""
    d = tmp_path / "photos"
    d.mkdir()
    make_sharp_image(d / "a.jpg")
    shutil.copyfile(d / "a.jpg", d / "b.jpg")
    shutil.copyfile(d / "a.jpg", d / "c.jpg")
    _scan(d, app_config)

    with session_scope() as session:
        detect_duplicates(session, app_config.duplicate_hamming_threshold)
        b = get_photo_by_path(session, str(d / "b.jpg"))
        group_id = b.duplicate_group_id
        assert b.duplicate_group_size == 3

        a = get_photo_by_path(session, str(d / "a.jpg"))
        a.is_deleted = True
        refresh_group_after_removal(session, group_id)

    with session_scope() as session:
        b = get_photo_by_path(session, str(d / "b.jpg"))
        c = get_photo_by_path(session, str(d / "c.jpg"))
        assert b.duplicate_status == "EXACT_DUPLICATE"
        assert b.duplicate_group_size == 2
        assert c.duplicate_group_size == 2


def test_duplicate_detection_does_not_modify_source_files(source_dir: Path, app_config: AppConfig, snapshot_dir):
    """Spec section 8/20: duplicate detection is purely informational and must
    never delete or otherwise touch a source file."""
    before = snapshot_dir(source_dir)
    _scan(source_dir, app_config)
    with session_scope() as session:
        detect_duplicates(session, app_config.duplicate_hamming_threshold)
    after = snapshot_dir(source_dir)
    assert before == after


def test_deleting_a_duplicate_through_the_real_api_updates_its_survivor(tmp_path: Path, app_config: AppConfig):
    """End-to-end: actually deleting one half of a duplicate pair through the
    real request-delete/confirm-delete endpoints must leave the survivor
    showing UNIQUE, not still flagged as a duplicate of a photo that's gone."""
    d = tmp_path / "photos"
    d.mkdir()
    make_sharp_image(d / "a.jpg")
    shutil.copyfile(d / "a.jpg", d / "a_copy.jpg")
    app_config.source_directories = [str(d)]
    _scan(d, app_config)

    with session_scope() as session:
        detect_duplicates(session, app_config.duplicate_hamming_threshold)
        a_copy = get_photo_by_path(session, str(d / "a_copy.jpg"))
        assert a_copy.duplicate_status == "EXACT_DUPLICATE"
        req = request_delete(a_copy.id, session=session, config=app_config)
        audit_id = req["audit_id"]
        photo_id = a_copy.id

    time.sleep(CONFIRM_COOLDOWN)
    with session_scope() as session:
        confirm_delete(photo_id, ConfirmDeleteRequest(audit_id=audit_id), session=session, config=app_config)

    with session_scope() as session:
        a = get_photo_by_path(session, str(d / "a.jpg"))
        assert a.duplicate_status == "UNIQUE", "the survivor must no longer show as a duplicate"
        assert a.duplicate_group_id is None
