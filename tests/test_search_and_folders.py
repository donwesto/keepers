from __future__ import annotations

from pathlib import Path

from app.api.routes_photos import list_photos, photo_facets
from app.config import AppConfig
from app.db.session import session_scope
from app.scanner.discovery import discover_images
from app.scanner.pipeline import process_file
from tests.conftest import make_sharp_image


def _scan(root: Path, app_config: AppConfig) -> None:
    for discovered in discover_images(str(root)):
        with session_scope() as session:
            process_file(session, app_config, discovered)


def _listed(**filters) -> set[str]:
    args = dict(
        quality=None, reason=None, manual=None, directory=None, year=None, file_type=None,
        analyzed=None, error=None, duplicate_status=None, duplicate_group=None, needs_rotation=None,
        sort="filename", page=1, page_size=500,
    )
    args.update(filters)
    with session_scope() as session:
        result = list_photos(session=session, **args)
    return {p["filename"] for p in result["photos"]}


def _make_tree(tmp_path: Path) -> Path:
    root = tmp_path / "library"
    for rel in ["trip/a.jpg", "trip/day_2/b.jpg", "tripod/c.jpg", "Wohnung_X/d.jpg", "WohnungYX/e.jpg"]:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        make_sharp_image(path, size=64)
    return root.resolve()


def test_folder_filter_includes_subfolders_but_not_lookalike_siblings(tmp_path: Path, app_config: AppConfig):
    root = _make_tree(tmp_path)
    _scan(root, app_config)

    assert _listed(directory=str(root / "trip")) == {"a.jpg", "b.jpg"}  # not tripod/c.jpg
    assert _listed(directory=str(root / "trip") + "/") == {"a.jpg", "b.jpg"}
    assert _listed(directory=str(root / "trip" / "day_2")) == {"b.jpg"}
    # "_" must be literal, not a LIKE wildcard matching "WohnungYX".
    assert _listed(directory=str(root / "Wohnung_X")) == {"d.jpg"}
    assert _listed(directory=str(root)) == {"a.jpg", "b.jpg", "c.jpg", "d.jpg", "e.jpg"}


def test_folder_filter_without_subfolders_shows_only_the_folders_own_photos(tmp_path: Path, app_config: AppConfig):
    root = _make_tree(tmp_path)
    make_sharp_image(root / "loose.jpg", size=64)  # directly in the top folder, next to subfolders
    _scan(root, app_config)

    assert _listed(directory=str(root), subfolders=False) == {"loose.jpg"}
    assert _listed(directory=str(root) + "/", subfolders=False) == {"loose.jpg"}
    assert _listed(directory=str(root / "trip"), subfolders=False) == {"a.jpg"}  # not day_2/b.jpg
    assert "loose.jpg" in _listed(directory=str(root))  # with subfolders: everything below too


def test_search_matches_filename_and_folder_case_insensitively(tmp_path: Path, app_config: AppConfig):
    root = _make_tree(tmp_path)
    _scan(root, app_config)

    assert _listed(search="B.JPG") == {"b.jpg"}
    assert _listed(search="day_2") == {"b.jpg"}
    assert _listed(search="tripod") == {"c.jpg"}
    assert _listed(search="ung_") == {"d.jpg"}  # literal underscore
    assert _listed(search="   ") == {"a.jpg", "b.jpg", "c.jpg", "d.jpg", "e.jpg"}
    assert _listed(search="nothing-like-this") == set()


def test_facets_report_photo_counts_per_folder(tmp_path: Path, app_config: AppConfig):
    root = _make_tree(tmp_path)
    _scan(root, app_config)

    with session_scope() as session:
        counts = photo_facets(session=session)["directory_counts"]
    assert counts[str(root / "trip")] == 1
    assert counts[str(root / "trip" / "day_2")] == 1
    assert sum(counts.values()) == 5


def test_search_dates_use_capture_date_or_file_date(tmp_path: Path, app_config: AppConfig):
    import datetime

    from app.db.models import Face, Person, Photo

    root = tmp_path / "library"
    root.mkdir()
    names = ["a_may26", "b_oct26", "c_2023_photo_2026", "d_filedate27", "e_may27", "f_oct26_alice"]
    for i, name in enumerate(names):
        make_sharp_image(root / f"{name}.jpg", size=64 + i * 8)
    _scan(root.resolve(), app_config)
    dates = {
        "a_may26": datetime.datetime(2026, 5, 3), "b_oct26": datetime.datetime(2026, 10, 9),
        "c_2023_photo_2026": datetime.datetime(2023, 4, 1), "d_filedate27": None,
        "e_may27": datetime.datetime(2027, 5, 3), "f_oct26_alice": datetime.datetime(2026, 10, 20),
    }
    with session_scope() as session:
        person = Person(name="Alice")
        session.add(person)
        session.flush()
        for photo in session.query(Photo).all():
            stem = photo.filename.rsplit(".", 1)[0]
            photo.capture_date = dates[stem]
            if stem == "d_filedate27":
                photo.filesystem_modified_date = datetime.datetime(2027, 8, 1)
            if stem in ("a_may26", "f_oct26_alice", "c_2023_photo_2026"):
                session.add(Face(sha256=photo.sha256, number=0, x=0.4, y=0.3, w=0.2, h=0.3, score=0.95,
                                 size_px=120, turned=0, person_id=person.id, person_source="user"))

    def found(search, **kw):
        return {n.rsplit(".", 1)[0] for n in _listed(search=search, **kw)}

    assert found("2026") == {"a_may26", "b_oct26", "f_oct26_alice"}  # not the 2023 photo named photo_2026
    assert found("#Alice AND 2026") == {"a_may26", "f_oct26_alice"}
    assert found("#Alice 2026") == {"a_may26", "f_oct26_alice"}
    assert found("2026 OR 2027") == {"a_may26", "b_oct26", "f_oct26_alice", "e_may27"}
    assert found("2027") == {"e_may27"}  # the file date of a photo without capture date does not count
    assert found("NOT 2026") == {"c_2023_photo_2026", "d_filedate27", "e_may27"}
    assert found("2026-05") == found("2026/5") == found("May 2026") == found("Mai 2026") == {"a_may26"}
    assert found("October 2026") == found("Oktober 2026") == found("Okt 2026") == found("2026 October") \
        == {"b_oct26", "f_oct26_alice"}
    assert found("#Alice AND October 2026") == {"f_oct26_alice"}
    assert found("#Alice NOT 2026-10") == {"a_may26", "c_2023_photo_2026"}
    assert found("2026", year=2026) == {"a_may26", "b_oct26", "f_oct26_alice"}
    assert found("2026", year=2027) == set()
    assert found("", year=2027) == {"e_may27"}  # the Year filter ignores the file date too
    assert found("October") == set()  # a month word alone stays ordinary text
    assert found("photo_2026") == {"c_2023_photo_2026"}  # not a lone year: file-name match as before
