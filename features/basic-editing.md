# Design note: crop and straighten

Status: planned, not built yet.

## Goal

Basic, non-destructive editing: crop (free, or with aspect ratios such as 3:2, 4:3, 1:1
and 16:9) and straighten, including an automatic "level the horizon" suggestion.

## Decisions

- Edits are stored as XMP so other tools can pick them up. The original image data is
  never changed.

## Starting point

- The app does crop and straighten itself, rendering previews with Pillow and OpenCV.
  For RAW development later, `rawtherapee-cli` could be an optional extra.
- Metadata is already written with ExifTool through `app/file_metadata.py` and
  `safe_file_operations.write_metadata`: embedded in JPEG/TIFF/DNG/HEIC/PNG/WebP, and in
  `.xmp` sidecars next to proprietary RAW files, which are never written. Every write
  goes through an allowlist of tags (ExifTool could otherwise rename or move files via
  `FileName`/`Directory`) and is logged in `metadata_audit` with the previous values for
  undo. The crop tags extend that allowlist instead of adding a second writer.
- Lightroom and Camera Raw store a crop as `crs:HasCrop`, `crs:CropTop/Left/Bottom/Right`
  (0–1, relative to the unrotated image), `crs:CropAngle` (degrees) and
  `crs:CropConstrainToWarp`. Lightroom reads `.xmp` sidecars only for proprietary RAWs;
  for JPEG/TIFF/DNG it reads XMP embedded in the file. darktable keeps its own history
  in `<file>.<ext>.xmp` and ignores `crs:` crops.
- RAW and JPEG of the same shot are linked (`Photo.raw_pair_id`).
- Thumbnails and previews are cached per content hash. Embedding XMP changes a file's
  SHA-256, and `_content_changed` already carries caches and decisions to the new hash.
  Cropped previews are rendered from the original plus the crop values, cached by hash
  and edit version.
- Auto-straighten: find the dominant near-horizontal and near-vertical lines (Canny +
  Hough) and suggest an angle within ±10°, which the user accepts or dismisses.
  Dismissals are remembered like rotation suggestions.

## Plan

1. Crop and straighten in the large view: an overlay with handles, aspect-ratio
   presets, an angle slider and Reset.
2. Stored as `crs:` XMP tags through the existing metadata writer, logged and undoable.
3. Grid thumbnails and the large view show the cropped, straightened result.
4. The auto-straighten suggestion.
5. Later, optionally: "Export…" writes a new cropped JPEG next to the original, through
   `safe_file_operations` and never overwriting.

## Constraints

- Only `app/safe_file_operations.py` may change files. Every change is logged and needs
  an explicit, confirmed user action.

## Open questions

- Which other tools must understand the crops: Lightroom, darktable, or only this app?
- For JPEGs, embed the XMP in the file (image data untouched) or use a sidecar, which
  Lightroom would ignore?
- Should a crop apply to both files of a RAW + JPEG pair?
