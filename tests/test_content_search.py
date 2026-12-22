"""Content search: tokenizer, the describing job, and search results in the grid.

The real models are never downloaded here: stand-in encoders put pictures and words
into a tiny space by colour ("red" pictures are near the word "red"), the way
tests/test_rotation_classifier.py uses a stand-in featurizer.
"""

from __future__ import annotations

import hashlib
import io
import json
import struct
from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from sqlalchemy import select

from app import content_models as cm
from app import content_search
from app.api.routes_metadata import _content_changed
from app.api.routes_photos import list_photos
from app.db.models import Photo
from app.db.session import session_scope
from app.scanner import clip_model, content_job
from app.scanner.discovery import discover_images
from app.scanner.pipeline import process_file

# --- the tokenizer and the projection file --------------------------------------------------


@pytest.fixture
def vocab(tmp_path: Path) -> Path:
    tokens = ["[PAD]", "[UNK]", "[CLS]", "[SEP]", "fahr", "##rad", "hochzeit", "##s", "##torte", "!", ",", "café",
              "über", "东", "京", "bike"]
    path = tmp_path / "vocab.txt"
    path.write_text("\n".join(tokens) + "\n", encoding="utf-8")
    return path


def test_wordpiece_splits_words_into_known_pieces_like_bert(vocab):
    wp = clip_model.WordPiece(vocab)
    ids = {t: i for t, i in wp.vocab.items()}
    assert wp.encode("Fahrrad") == [ids["[CLS]"], ids["[UNK]"], ids["[SEP]"]]  # cased: "F" isn't "f"
    assert wp.encode("fahrrad, hochzeitstorte!") == [
        ids["[CLS]"], ids["fahr"], ids["##rad"], ids[","], ids["hochzeit"], ids["##s"], ids["##torte"], ids["!"], ids["[SEP]"]]
    assert wp.encode("café  über\tbike") == [ids["[CLS]"], ids["café"], ids["über"], ids["bike"], ids["[SEP]"]]
    assert wp.encode("东京") == [ids["[CLS]"], ids["东"], ids["京"], ids["[SEP]"]]  # CJK characters stand alone
    assert len(wp.encode("bike " * 500)) == clip_model.MAX_TOKENS


def test_safetensors_reader(tmp_path: Path):
    weights = np.arange(6, dtype=np.float32).reshape(2, 3)
    header = json.dumps({"weight": {"dtype": "F32", "shape": [2, 3], "data_offsets": [0, 24]}}).encode()
    path = tmp_path / "w.safetensors"
    path.write_bytes(struct.pack("<Q", len(header)) + header + weights.tobytes())
    assert np.array_equal(clip_model.read_safetensors(path)["weight"], weights)


# --- the job and the search, with stand-in encoders -----------------------------------------

_COLOURS = {"red": (220, 30, 30), "green": (30, 200, 40), "blue": (30, 40, 220)}


def _direction(rgb) -> np.ndarray:
    v = np.zeros(clip_model.EMBEDDING_SIZE, np.float32)
    v[:3] = np.asarray(rgb, np.float32) / 255
    v[3] = 0.6  # what every picture has in common
    return v / np.linalg.norm(v)


class _Pictures:
    def embed(self, images):
        return np.stack([_direction(np.asarray(im, np.float32).reshape(-1, 3).mean(0)) for im in images])


class _Words:
    def embed(self, text):
        for name, rgb in _COLOURS.items():
            if name in text.lower() or {"rot": "red", "grün": "green", "blau": "blue"}.get(text.lower()) == name:
                return _direction(rgb)
        return _direction((0, 0, 0))  # a word for nothing in particular


@pytest.fixture
def library(tmp_path: Path, app_config, monkeypatch):
    root = tmp_path / "Fotos"
    root.mkdir()
    for name, colour in (("IMG_1", "red"), ("IMG_2", "red"), ("IMG_3", "green"), ("IMG_4", "blue"), ("Sunset", "red")):
        Image.new("RGB", (120, 90), _COLOURS[colour]).save(root / f"{name}.jpg", "JPEG", quality=95)
    Image.new("RGB", (120, 90), (40, 40, 40)).save(root / "words_about_green.jpg", "JPEG")  # name matches, picture doesn't
    for discovered in discover_images(str(root)):
        with session_scope() as session:
            process_file(session, app_config, discovered)

    app_config.source_directories = [str(root)]
    monkeypatch.setattr(cm, "is_ready", lambda config: True)
    monkeypatch.setattr(clip_model, "shared", lambda kind, *paths: _Pictures() if kind is clip_model.ImageEncoder else _Words())
    monkeypatch.setattr(content_search, "text_encoder", lambda config: _Words())
    monkeypatch.setattr(content_search, "_WORD_BANK", ["thing"])
    content_search.content_index.forget()
    content_search.content_index._bank = None
    content_search.content_index._queries.clear()
    return app_config


def _search(config, text: str, content: bool = True) -> tuple[list[str], dict]:
    args = dict(quality=None, reason=None, manual=None, directory=None, year=None, file_type=None, analyzed=None,
                error=None, duplicate_status=None, duplicate_group=None, needs_rotation=None,
                sort="filename", page=1, page_size=500, search=text, content=content)
    with session_scope() as session:
        result = list_photos(session=session, config=config, **args)
    return [p["filename"].removesuffix(".jpg") for p in result["photos"]], result


def test_describing_the_library_is_done_once(library):
    summary = content_job.run_content_indexing(library, None)
    assert summary["described"] == 4  # the three red pictures are one (same bytes)
    assert content_job.missing(library, None) == []
    assert content_job.run_content_indexing(library, None)["described"] == 0


def test_search_finds_what_the_photos_show_after_the_word_matches(library):
    content_job.run_content_indexing(library, None)
    names, result = _search(library, "green")
    # The file named "green" first (words match), then the green picture by content;
    # red and blue pictures are below the cut-off.
    assert names == ["words_about_green", "IMG_3"]
    assert result["content_matches"] == 1
    assert result["photos"][1]["content_score"] > content_search.MIN_SCORE

    assert set(_search(library, "rot")[0]) == {"IMG_1", "IMG_2", "Sunset"}  # German
    assert _search(library, "green", content=False)[0] == ["words_about_green"]  # the toggle off: words only
    assert _search(library, "elephant")[0] == []  # nothing in the library looks like it


def test_photo_vectors_survive_a_metadata_edit(library):
    content_job.run_content_indexing(library, None)
    with session_scope() as session:
        photo = session.execute(select(Photo).where(Photo.filename == "IMG_4.jpg")).scalar_one()
        with open(photo.path, "ab") as f:  # stand-in for a metadata write: new bytes, same picture
            f.write(b"\x00")
        _content_changed(session, library, photo)
        new_sha = photo.sha256
    assert clip_model.embedding_path(library.content_embeddings_dir, new_sha).exists()
    assert content_job.missing(library, None) == []


def test_models_are_only_installed_if_their_fingerprints_match(app_config, monkeypatch):
    payloads = {}
    files = []
    for model in cm.MODELS:
        data = f"bytes of {model.filename}".encode()
        payloads[model.url] = data
        files.append(cm.ModelFile(model.filename, hashlib.sha256(data).hexdigest(), len(data), model.url))
    monkeypatch.setattr(cm, "MODELS", tuple(files))

    monkeypatch.setattr(cm.urllib.request, "urlopen", lambda url, timeout: io.BytesIO(b"tampered"))
    with pytest.raises(ValueError):
        cm.download(app_config)
    assert not cm.is_ready(app_config)

    seen = []
    monkeypatch.setattr(cm.urllib.request, "urlopen", lambda url, timeout: io.BytesIO(payloads[url]))
    cm.download(app_config, progress=lambda done, total: seen.append((done, total)))
    assert cm.is_ready(app_config)
    assert seen[-1][0] == seen[-1][1] == cm.total_size()


def test_words_match_folders_only_from_the_library_folder_on(library, tmp_path: Path):
    content_job.run_content_indexing(library, None)
    everything = {"IMG_1", "IMG_2", "IMG_3", "IMG_4", "Sunset", "words_about_green"}
    assert set(_search(library, "Fotos", content=False)[0]) == everything  # the library folder's own name
    assert _search(library, tmp_path.name, content=False)[0] == []  # not the path above it
    # Combined: words and what the picture shows, without the content toggle's ranking.
    assert set(_search(library, "green OR Sunset")[0]) == {"IMG_3", "words_about_green", "Sunset"}
    assert set(_search(library, "IMG NOT red")[0]) == {"IMG_3", "IMG_4"}
