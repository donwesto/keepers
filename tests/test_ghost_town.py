"""The "More features" menu and the Ghost Town page: which clips it offers."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.db.models import Photo
from app.db.session import session_scope


def _add(folder: Path, name: str, seconds: float | None, **fields) -> None:
    fields = {"scan_status": "VIDEO", **fields}
    with session_scope() as session:
        session.add(Photo(path=str(folder / name), directory=str(folder), filename=name, extension=".mp4",
                          file_size=1, video_duration=seconds, **fields))


def test_ghost_town_lists_only_short_library_clips(app_config, tmp_path, monkeypatch):
    library, elsewhere = tmp_path / "library", tmp_path / "elsewhere"
    library.mkdir(), elsewhere.mkdir()
    app_config.source_directories = [str(library)]
    app_config.save()
    monkeypatch.setenv("KEEPERS_APP_SUPPORT_DIR", app_config.app_support_dir)  # never the real app data
    from app.main import create_app
    with TestClient(create_app()) as client:
        assert "No clips under 15 seconds" in client.get("/ghost-town").text
        _add(library, "short.mp4", 14.9)
        _add(library, "limit.mp4", 15.0)
        _add(library, "long.mp4", 60.0)
        _add(library, "unknown.mp4", None)
        _add(library, "deleted.mp4", 3.0, is_deleted=True)
        _add(library, "missing.mp4", 3.0, is_missing=True)
        _add(elsewhere, "outside.mp4", 3.0)
        _add(library, "broken.mp4", 3.0, scan_status="ERROR")
        page = client.get("/ghost-town").text
        assert "short.mp4" in page and 'href="/video-still/' in page
        for name in ("limit", "long", "unknown", "deleted", "missing", "outside", "broken"):
            assert f"{name}.mp4" not in page


def test_more_features_menu_hides_only_people_lapse_without_face_search():
    nav = (Path(__file__).resolve().parents[1] / "app/templates/_nav.html").read_text()
    assert [line.strip().split('"')[1] for line in nav.splitlines() if 'data-needs-model' in line] == ["/peoplelapse"]
    assert 'href="/ghost-town"' in nav and 'aria-expanded="false"' in nav


def test_training_sits_in_more_features_and_marks_its_page(app_config, monkeypatch):
    monkeypatch.setenv("KEEPERS_APP_SUPPORT_DIR", app_config.app_support_dir)  # never the real app data
    from app.main import create_app
    with TestClient(create_app()) as client:
        page = client.get("/training").text
    header, menu = page.split('id="more-menu"')
    header, menu = header.split('class="main-nav"')[1], menu.split("</div>")[0]
    assert 'href="/training"' not in header
    assert 'id="more-btn" class="nav-link active"' in header
    assert menu.index('href="/peoplelapse"') < menu.index('href="/ghost-town"') < menu.index('href="/training"')
    assert 'tabindex="-1" aria-current="page"><span>Training</span>' in menu
