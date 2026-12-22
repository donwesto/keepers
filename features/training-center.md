# Design note: training center

Status: built. Written before building it.

## Goal

One place to improve the app's models (rotation, blur, faces and content keywords)
quickly, with the keyboard, and to see whether each model is getting better.

## Decisions

- Faces: the training center detects faces and asks for a name, then suggests up to 50
  faces per name to confirm or reject, and trains on the answers.
- Build on what exists. Models whose feature isn't built yet (faces: `face-search.md`,
  content search: `text-search.md`) get their section once they are.

## Starting point

- **Rotation** (`rotation_job.py`, `rotation_classifier.py`, `routes_rotation.py`):
  MobileNetV2 features from thumbnails and a 4-way softmax head trained on the library
  (photos assumed upright) plus the user's rotation decisions, weighted 5×. It retrains
  only when worthwhile, keeps model versions and validates on held-out folders. Known
  weakness: few, partly wrong suggestions; photos taken straight down fool it. Wanted:
  candidates from about 60% confidence, to teach it faster, and a "Retrain now" button.
- **Blur** (`blur_job.py`, `blur_classifier.py`, `blur_evaluation.py`): a logistic
  regression on image features (the thumbnail, or optional detail crops of the sharpest
  area and the largest face) plus measured values, trained on sharp/blurry verdicts.
  It already has cross-validated numbers, model versions and a "least sure first" sort.
  This is the pattern to generalise.
- Every model should show its accuracy on examples it didn't train on, how many
  examples it has, its version history with a way back, and a queue of the photos it is
  least sure about (active learning), judged with single keys.
- Judgements are stored by content hash, so they survive rescans and metadata edits.

## Plan

1. One section per model in a shared layout: status (examples, accuracy, version),
   Retrain now, roll back a version, and a judging queue.
2. Rotation: candidates from about 60% (configurable), judged with keys (fine / rotate
   left / right / 180°).
3. Blur: the existing verdicts and least-sure queue, moved into the shared layout.
4. Faces: unnamed face groups → ask for a name → up to 50 suggested faces to confirm or
   reject → retrain.
5. Content keywords: suggestions to confirm or reject → per-keyword corrections.

## Constraints

- Training never writes to photos. Rotating a photo stays an explicit, confirmed
  action through `app/safe_file_operations.py`.
- Accuracy is measured honestly: cross-validation or held-out folders, never the
  training examples themselves.

## Open questions before building

- A separate page, or a panel inside the main window?
- Which judging keys, so they don't clash with the grid's X/W/1–5/S/B/D/R?
- Retrain automatically after N new answers, or only on a click?
