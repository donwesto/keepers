from __future__ import annotations

import shutil
import time
from pathlib import Path

from app.api.routes_photos import list_photos, photo_stats
from app.config import AppConfig
from app.db.crud import get_photo_by_path
from app.db.session import session_scope
from app.scanner.discovery import discover_images
from app.scanner.duplicate_detection import detect_duplicates
from app.scanner.job_manager import scan_controller
from app.scanner.pipeline import process_file
from app.scanner.reconcile import mark_missing_photos
from tests.conftest import make_sharp_image


def _scan(source_dir: Path, app_config: AppConfig) -> set[str]:
    seen = set()
    for discovered in discover_images(str(source_dir)):
        seen.add(discovered.path)
        with session_scope() as session:
            process_file(session, app_config, discovered)
    return seen


def _rescan(source_dir: Path, app_config: AppConfig) -> int:
    seen = _scan(source_dir, app_config)
    with session_scope() as session:
        return mark_missing_photos(session, str(source_dir.resolve()), seen)


def _listed_filenames() -> set[str]:
    with session_scope() as session:
        result = list_photos(
            session=session, quality=None, reason=None, manual=None, directory=None, year=None,
            file_type=None, analyzed=None, error=None, duplicate_status=None, duplicate_group=None,
            needs_rotation=None, sort="score_asc", page=1, page_size=500,
        )
    return {p["filename"] for p in result["photos"]}


def test_removed_file_is_hidden_after_rescan(source_dir: Path, app_config: AppConfig):
    _scan(source_dir, app_config)
    assert "dark.jpg" in _listed_filenames()

    (source_dir / "dark.jpg").unlink()
    assert _rescan(source_dir, app_config) == 1

    assert "dark.jpg" not in _listed_filenames()
    assert "sharp.jpg" in _listed_filenames()
    with session_scope() as session:
        photo = get_photo_by_path(session, str(source_dir.resolve() / "dark.jpg"))
        assert photo.is_missing is True
        assert photo.is_deleted is False  # never confused with an app-confirmed deletion
        assert photo_stats(session=session)["total"] == 7


def test_removed_subdirectory_is_hidden_after_rescan(source_dir: Path, app_config: AppConfig):
    _scan(source_dir, app_config)
    shutil.rmtree(source_dir / "subdir")
    assert _rescan(source_dir, app_config) == 1
    assert "nested.png" not in _listed_filenames()


def test_file_that_comes_back_is_shown_again(source_dir: Path, app_config: AppConfig, tmp_path: Path):
    _scan(source_dir, app_config)
    parked = tmp_path / "parked.jpg"
    shutil.move(source_dir / "dark.jpg", parked)
    _rescan(source_dir, app_config)
    assert "dark.jpg" not in _listed_filenames()

    shutil.move(parked, source_dir / "dark.jpg")
    assert _rescan(source_dir, app_config) == 0
    assert "dark.jpg" in _listed_filenames()


def test_unmounted_root_flags_nothing(source_dir: Path, app_config: AppConfig, tmp_path: Path):
    _scan(source_dir, app_config)
    resolved = str(source_dir.resolve())
    shutil.move(source_dir, tmp_path / "unplugged")  # simulates the external drive being gone
    with session_scope() as session:
        assert mark_missing_photos(session, resolved, set()) == 0
    assert len(_listed_filenames()) == 8


def test_sibling_directory_with_common_prefix_is_untouched(tmp_path: Path, app_config: AppConfig):
    a = tmp_path / "2007"
    b = tmp_path / "2007_extra"
    a.mkdir()
    b.mkdir()
    make_sharp_image(a / "one.jpg")
    make_sharp_image(b / "two.jpg", size=601)
    _scan(a, app_config)
    _scan(b, app_config)

    (a / "one.jpg").unlink()
    assert _rescan(a, app_config) == 1
    assert _listed_filenames() == {"two.jpg"}


def test_remaining_duplicate_reverts_to_unique(tmp_path: Path, app_config: AppConfig):
    d = tmp_path / "photos"
    d.mkdir()
    make_sharp_image(d / "a.jpg")
    shutil.copyfile(d / "a.jpg", d / "a_copy.jpg")
    _scan(d, app_config)
    with session_scope() as session:
        detect_duplicates(session, app_config.duplicate_hamming_threshold)

    (d / "a_copy.jpg").unlink()
    _rescan(d, app_config)
    with session_scope() as session:
        detect_duplicates(session, app_config.duplicate_hamming_threshold)
        survivor = get_photo_by_path(session, str(d.resolve() / "a.jpg"))
        assert survivor.duplicate_status == "UNIQUE"
        assert survivor.duplicate_group_id is None
        assert photo_stats(session=session)["exact_duplicates"] == 0


def test_full_scan_job_marks_removed_files(source_dir: Path, app_config: AppConfig, snapshot_dir):
    def run_scan():
        scan_controller.start(app_config, str(source_dir.resolve()))
        deadline = time.time() + 60
        while scan_controller.is_running() and time.time() < deadline:
            time.sleep(0.05)
        assert scan_controller.status()["status"] == "COMPLETED"

    run_scan()
    (source_dir / "blurred.jpg").unlink()
    before = snapshot_dir(source_dir)
    run_scan()

    assert snapshot_dir(source_dir) == before  # reconciling never touches source files
    assert "blurred.jpg" not in _listed_filenames()
    assert len(_listed_filenames()) == 7


def test_a_catalogue_only_scan_starts_no_check(source_dir: Path, app_config: AppConfig, monkeypatch):
    from app.scanner.job_manager import ScanController

    started = []
    for name in ("_start_rotation_check", "_start_blur_check", "_start_content_indexing"):
        monkeypatch.setattr(ScanController, name, staticmethod(lambda config, n=name: started.append(n)))
    monkeypatch.setattr(ScanController, "_start_face_search", staticmethod(lambda config, root: started.append("faces")))

    def run_scan(checks):
        scan_controller.start(app_config, str(source_dir.resolve()), checks=checks)
        deadline = time.time() + 60
        while scan_controller.is_running() and time.time() < deadline:
            time.sleep(0.05)
        assert scan_controller.status()["status"] == "COMPLETED"
        assert scan_controller.status()["checks"] is checks

    run_scan(checks=False)
    assert started == [] and len(_listed_filenames()) == 8  # catalogued, nothing checked
    shutil.copyfile(source_dir / "sharp.jpg", source_dir / "new.jpg")  # something new to scan
    run_scan(checks=True)
    assert len(started) == 4  # an ordinary scan still starts them
