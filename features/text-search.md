# Design note: search by what a photo shows

Status: built. Written before building it.

## Goal

Typing "bike" or "Fahrrad" in the search bar shows every photo with a bike in it, best
matches first. German and English both have to work.

## Decisions

- A one-time model download of about 0.5 GB is acceptable, and so is adding
  `onnxruntime` as a dependency. The download happens only on an explicit click, with a
  size and SHA-256 check (like `app/rotation_model.py`), into the app data's `models`
  folder. After that everything runs offline.

## Starting point

- OpenCV's DNN module already runs the CNNs (MobileNetV2 for rotation and blur), but
  transformer text encoders are better served by `onnxruntime`.
- Candidate models: a multilingual CLIP-type model whose text encoder understands
  German, for example the sentence-transformers `clip-ViT-B-32-multilingual-v1` text
  encoder paired with OpenAI's CLIP ViT-B/32 image encoder, or a multilingual SigLIP.
  It needs ONNX exports and a license that allows local use, and should be compared on
  a few real photos before committing to it.
- Image embeddings come from the cached 512 px thumbnails (keyed by content hash), so
  the photo drive is never read. Embeddings are cached per content hash, one small
  `.npy` per photo, like `rotation_classifier.py: save_features`.
- The search bar matched file name, folder and metadata words (`Photo.metadata_text`:
  title, caption, keywords, place). Content search is added to it, ranked by similarity,
  with a clear cut-off so unrelated photos don't show.
- Editing metadata changes a file's SHA-256; `routes_metadata.py: _content_changed`
  carries hash-keyed caches to the new hash and needs to cover embeddings too.
- The same model can suggest keywords from a fixed vocabulary (zero-shot) for the
  training center (see `training-center.md`). Confirmed or removed suggestions are
  remembered in `tag_decisions` like other automatic tags.

## Plan

1. Model download on an explicit click, and an embedding job for the library that
   also runs after scans.
2. Query text → text embedding → cosine similarity against all photo embeddings
   (numpy, in memory) → ranked results in the grid, combined with the existing filters,
   with a visible "content matches" mode in the search bar.
3. Optional: suggested keywords per photo, shown as removable tags and filterable.

## Constraints

- Search never writes to photos. Only `app/safe_file_operations.py` may change files.
- Removed automatic tags are remembered by content hash and must stay removed.
- Tests must not download models; they use stand-ins, as
  `tests/test_rotation_classifier.py` does.

## Open questions before building

- Mix content matches into the normal results, or show them as a separate mode?
- Write confirmed keyword suggestions into the files' metadata, or keep them in the app?
