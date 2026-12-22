<img src="app/static/img/keepers-icon.svg" width="100" alt="Keepers logo: a K whose stem is a stack of three photos, the middle one amber, with a chevron looking back at it">

# Keepers

Keepers helps you clean up and organise a photo library, and it runs entirely on your own
computer. It finds blurred shots, duplicates and photos that are turned the wrong way. It
recognises the people in your photos and lets you search by what a photo shows. No
photo, face or name leaves the machine, and the app never changes or deletes an original
on its own.

> **Keepers runs on macOS.** It uses the Finder, the macOS Trash and Mac folder paths.
> Windows and Linux are untested, and on Windows some features won't work yet.

![Cleaning up in Keepers: possible duplicates side by side, one key keeps the good photo and another marks the copy, a blurred shot is compared with the sharp one at full size, and a review lists every file before anything is deleted](docs/screenshots/clean-up.gif)

## Why I built it

I wanted to clean up years of family photos: thousands of files across folders and old
drives, with many near-identical shots, blurred ones and photos turned on their side.
I didn't want to upload them to one more third-party cloud just for that, and none of
the local tools I tried did it well.

Four things mattered to me:

- **The photos stay where they are.** Keepers works on your folders as they are. It
  doesn't import photos into a library of its own. Everything it learns goes into a
  local database, and the files stay plain files you can open with any other program.
- **I make the decisions.** The app points things out and suggests. Deleting, rotating
  and renaming only happen when you click, after a review.
- **It learns from my answers.** A generic "is this blurry?" model doesn't know that a
  slightly soft photo of my grandmother is a keeper. Keepers asks short yes/no questions
  and gets better at the photos you actually have.
- **There are no licences to pay for.** The code is MIT-licensed and the models are
  open-weight. They run on the computer I already have, so there is no subscription and
  no charge per photo.

## Where it helps

- **After a trip or a party.** Hundreds of new photos, many of them shots of the same
  moment. *Pick keepers*, on the **Events** page, takes one folder through blur, faces and
  moments, and leaves you with the best shots.
- **An old archive nobody has looked at in years.** Exact copies from repeated
  imports, near-duplicates, black-and-white and colour versions of the same scan,
  photos turned the wrong way by old cameras. Keepers finds them across the whole
  library.
- **Finding photos again.** Search for one person, several people together, a year
  or a month, or what a photo shows ("bike", "Strand"), in English or German.
- **Getting the library in order before you back it up or share it.** Rename files
  with a template, write titles, keywords and places into the files, and collect
  photos in albums across folders.
- **Getting a still from a Live Photo.** Pick a frame and let the app remove the people
  walking through it.

It is made for one person's library on a Mac. It isn't a photo editor (cropping is
[planned](features/basic-editing.md)), it doesn't sync or share, and it doesn't replace
your backup. It can keep a second copy of its own data on another drive, though.

## What's in the app

The [feature guide](docs/GUIDE.md) follows the same order and explains each part: what it's
for, how to use it, and how it works.


### Library: find, sort and clean up

| Feature | What you do |
| --- | --- |
| [**Keyboard review**](docs/GUIDE.md#review-with-the-keyboard) | Arrow through the grid, `X` to mark for deletion, `W` to keep, `1`–`5` to rate. |
| [**People**](docs/GUIDE.md#people) | Name a group of look-alike faces once; search `#Alice AND #Ben`. |
| [**Search**](docs/GUIDE.md#search) | Names, folders, dates (`2019-07`), keywords and what a photo shows. |
| [**Duplicates**](docs/GUIDE.md#duplicates) | Click a `=2` or `≈2` badge to see the group; keep the best one. |
| [**Blur and shake**](docs/GUIDE.md#blur-and-shake) | Look at **Bad blur** in the left pane; teach the check with `S` / `K` / `B`. |
| [**Wrong rotation**](docs/GUIDE.md#wrong-rotation) | Look at **Needs rotation**; rotate with one click. |
| [**Albums**](docs/GUIDE.md#albums), [**renaming**](docs/GUIDE.md#rename-files), [**metadata**](docs/GUIDE.md#edit-metadata) | Select photos, then **Album**, **Rename…** or **Metadata…** in the toolbar. |

<table>
<tr>
<td width="50%"><img src="docs/screenshots/duplicates.png" alt="A duplicate group: a blurred and a sharp version of the same photo"></td>
<td width="50%"><img src="docs/screenshots/rename.png" alt="The Rename dialog with a preview of old and new names"></td>
</tr>
<tr>
<td><b>Duplicates.</b> A blurred near-copy next to the sharp original. Mark the weaker one.</td>
<td><b>Rename with a template.</b> Every new name is previewed before a file changes.</td>
</tr>
</table>


### Events: pick the keepers of one folder

[**Pick keepers**](docs/GUIDE.md#events-pick-keepers) takes a folder through six steps:
catalogue, blur, checks, people, moments, finish.

<table>
<tr>
<td width="50%"><img src="docs/screenshots/events-blur.png" alt="Pick keepers, step 2: the blurred photo ticked, measured in pixels"></td>
<td width="50%"><img src="docs/screenshots/events-moments.png" alt="Pick keepers, step 5: one moment of three photos, the best one starred"></td>
</tr>
<tr>
<td><b>Sort out blur.</b> Blur and shake measured in pixels. The hopeless photo is ticked, the rest wait just below the threshold.</td>
<td><b>Decide by moment.</b> Shots close together in time, side by side. The best one gets a ★.</td>
</tr>
</table>


### Viewer: sit back

[**Play**](docs/GUIDE.md#viewer) shows any folder, album, person or search as a slide show.
**Export…** copies the same photos into a new folder, for example to hand them on.


### More features

| Feature | What you do |
| --- | --- |
| [**Ghost Town**](docs/GUIDE.md#ghost-town) | Pick a clip and get a frame from it with the passers-by gone. |
| [**Training**](docs/GUIDE.md#training) | Answer the models' questions with single keys and see how accurate they are. |
| [**People Lapse**](docs/GUIDE.md#people-lapse-experimental) (experimental) | One person through the years, as a video. |

![Ghost Town: the divider moves across a Paris street and the passer-by disappears](docs/screenshots/ghost-town.gif)

*Ghost Town on a three-second phone clip. The face and number plates were blurred for this page.*


### Tools: make it yours

Switch off [models](docs/GUIDE.md#models) you don't need, pick your own
[colours](docs/GUIDE.md#colours) and [keyboard shortcuts](docs/GUIDE.md#keyboard-shortcuts),
and keep a [second copy](docs/GUIDE.md#storage-and-backup) of the app's data on another drive.

<table>
<tr>
<td width="50%"><img src="docs/screenshots/colours.gif" alt="Picking colours: a point is dragged around the colour wheel and the whole app changes with it, first in dark mode, then in light mode"></td>
<td width="50%"><img src="docs/screenshots/models.png" alt="The Models dialog: six models, each with a switch"></td>
</tr>
<tr>
<td><b>Colours.</b> Four colours, and every other shade is mixed from them.</td>
<td><b>Models.</b> What you switch off disappears from the app. What it found is kept.</td>
</tr>
</table>


## Your photos stay yours

- **Nothing leaves the computer.** The models are downloaded once, when you ask for
  them, and run on the CPU. Names, faces and labels stay in a local SQLite database.
- **A mark is only a to-do.** Marking, rating, naming, albums and keywords live in the
  database and change no file.
- **Changing a file always takes a click.** Only five actions touch your folders, and
  only when you confirm them:

  | Action | What happens to the file |
  | --- | --- |
  | Delete | Moved to the macOS Trash after a review screen that lists every file. Never erased. |
  | Rotate | JPEG: only the orientation tag changes. PNG, TIFF, WebP: turned by exactly 90°, without loss. RAW and HEIC are never rotated. |
  | Edit metadata | Written into the file, or into an `.xmp` file next to a RAW file. Can be undone. |
  | Rename | Shown as a preview first. Can be undone. |
  | Save a still from a video | A new PNG next to the video. Nothing is replaced. |

All of these go through one module, `app/safe_file_operations.py`, and every change is
logged. `tests/test_data_safety.py` checks byte for byte that scanning, analysing,
labelling and restarting never change a source file.

![The delete review: every file listed with its full path and size, and one button that moves them to the Trash](docs/screenshots/delete-review.png)

## Run it

New to the Terminal? Follow [How to install Keepers on a Mac](docs/how_to_install_on_mac.md),
step by step.

The short version, for a Mac with Apple silicon, macOS 14 or newer and Python 3.12:

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python scripts/run.py      # opens http://localhost:8000, or the installed Keepers app
```

Or double-click **Keepers.command**. On first start, a short setup asks where to keep the
app's data, which models to download (all optional) and for a first photo folder. The
[guide](docs/GUIDE.md#get-started) has the details.

To try it without your own photos:

```bash
.venv/bin/python scripts/run.py --demo
```

The demo keeps a separate library in `~/Library/Application Support/Keepers Demo` and runs
on port 8001. To edit metadata you also need `brew install exiftool`.

## Under the hood

Python 3.12, FastAPI, SQLAlchemy and SQLite, OpenCV, ONNX Runtime and plain JavaScript,
without a front-end framework. The models are open-weight, downloaded from their original
sources and checked against a SHA-256 fingerprint:

| Task | Model | Source |
| --- | --- | --- |
| Rotation, learned blur check | MobileNetV2 features, with small heads trained on your answers | ONNX Model Zoo |
| Face detection and description | YuNet and SFace | OpenCV Model Zoo |
| Search by content | CLIP ViT-B/32 and a multilingual CLIP text encoder | OpenAI via Xenova; sentence-transformers |
| People in stills from video | PP-HumanSeg | OpenCV Model Zoo |

The [rotation check](docs/GUIDE.md#wrong-rotation) is a good example of how the app is
built. The image model alone was right about only one in sixteen of its suggestions.
Combined with the faces in the photo and the camera's track record, it tags a photo only
where at least 80% of tags were right on answers it didn't learn from. Otherwise, it asks
instead.

`features/` holds the design notes I wrote before building the larger parts.
`scripts/privacy_check.py` runs as a git hook and stops photos, databases, models and
private names from being committed. Tests: `.venv/bin/pytest`.

## License

MIT for the code (see `LICENSE`). The models are not part of this repository and keep
their own licenses.
