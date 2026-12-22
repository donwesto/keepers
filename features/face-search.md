# Design note: search by face

Status: built. Written before building it.

## Goal

Find every photo of a person by name, and filter by "photos with Alice" or "with Alice
and Ben".

## Decisions

- Face data (boxes, descriptors, names) is stored in the local database. Nothing leaves
  the machine.
- Labelling belongs in the training center (see `training-center.md`): the app detects
  faces, asks for a name, suggests up to 50 faces per name to check, and trains on the
  answers. This feature builds what the training center needs (detection, descriptors,
  grouping, names, search); a simple "name this group" flow covers the gap until then.

## Starting point

- OpenCV 4.10 already ships a modern face detector (`cv2.FaceDetectorYN`, YuNet) and
  recognizer (`cv2.FaceRecognizerSF`, SFace). No new Python library is needed, only two
  ONNX files from the OpenCV model zoo (YuNet ~0.3 MB, SFace ~37 MB). They are
  downloaded only on an explicit click, with a size and SHA-256 check, the same way
  `app/rotation_model.py` fetches MobileNetV2.
- `app/scanner/face_detection.py` only counted faces with a Haar cascade
  (`Photo.face_count`, a faces yes/no filter), one cascade per thread because sharing
  one OpenCV object across threads corrupted memory. YuNet replaces it, and
  `face_count` gets filled in for older photos from cached thumbnails or previews.
- The database already had unused `people` and `photo_people` tables.
- Background jobs follow `app/scanner/rotation_job.py` and `blur_job.py`: a controller
  thread, progress in the sidebar, results written per batch, nothing written to photos.
- Faces are found on the cached 3000 px preview (`thumbnails.py: ensure_preview`) or the
  original. The 512 px thumbnail is too small. RAW files go through
  `app/scanner/image_io.py` (embedded JPEG).
- Verdicts are remembered by content hash in `tag_decisions`, so face labels survive
  rescans the same way. Editing metadata changes a file's SHA-256;
  `routes_metadata.py: _content_changed` carries hash-keyed data to the new hash and
  needs to cover face data too.

## Plan

1. Detection (YuNet) and 128-d descriptors (SFace) per photo, in a background job and
   after scans.
2. Group similar faces by cosine similarity into suggestions; names attached by the
   user; groups can be merged and split.
3. Search: a People section in the left pane (names with counts), a person filter,
   "with A and B", optional face boxes in the large view, names matched by the search
   bar.
4. The info pane lists the faces in the current photo with their names, and each can
   be corrected.

## Constraints

- Only `app/safe_file_operations.py` may change, move or delete files (tests enforce
  this), and nothing in `app/scanner/` may import it. Face work never writes to photos.
- The library is the photos inside the configured source folders whose drive is
  connected (`app/volumes.py`). Grid, filters and counts show only the library.

## Open questions before building

- Process the whole library or only new scans first? Is a one-time background run of
  about one second per photo acceptable?
- Hide groups of strangers (faces seen only once or twice) by default?
- Write names into the files (XMP `Iptc4xmpExt:PersonInImage` / MWG regions, as
  Lightroom does), or keep them in the app?
