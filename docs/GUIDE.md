# Keepers: feature guide

What each feature is for, how to use it, and how it works, in the order you find it in the
app. The [README](../README.md) has the short version.

**Contents**

- **[Get started](#get-started)**
- **[The app at a glance](#the-app-at-a-glance)**
- **[Four common jobs](#four-common-jobs)**
- **[Library](#library)**: [Browse and filter](#browse-and-filter),
  [Review with the keyboard](#review-with-the-keyboard), [Select many photos](#select-many-photos),
  [People](#people), [Search](#search), [Albums](#albums), [Duplicates](#duplicates),
  [Blur and shake](#blur-and-shake), [Wrong rotation](#wrong-rotation), [Quality labels](#quality-labels),
  [Rename files](#rename-files), [Edit metadata](#edit-metadata), [Videos](#videos),
  [Delete photos](#delete-photos)
- **[Events: pick keepers](#events-pick-keepers)**: [1 · Catalogue](#1--catalogue),
  [2 · Sort out blur](#2--sort-out-blur), [3 · Checks](#3--checks), [4 · People](#4--people),
  [5 · Moments](#5--moments), [6 · Finish](#6--finish)
- **[Viewer](#viewer)**: [Play a slide show](#play-a-slide-show), [Export a selection](#export-a-selection)
- **[More features](#more-features)**: [People Lapse (experimental)](#people-lapse-experimental),
  [Ghost Town](#ghost-town), [Training](#training)
- **[Tools](#tools)**: [Checks](#checks), [Models](#models), [Sync library](#sync-library),
  [Storage and backup](#storage-and-backup), [Setup](#setup), [Colours](#colours),
  [Keyboard shortcuts](#keyboard-shortcuts)
- **[When something goes wrong](#when-something-goes-wrong)**
- **[For developers](#for-developers)**
- **[License and credits](#license-and-credits)**


## Get started

### Install and start

New to the Terminal? Follow [How to install Keepers on a Mac](how_to_install_on_mac.md) step by
step. This is the short version.

Keepers runs on Macs with Apple silicon, macOS 14 or newer and Python 3.12. Windows and Linux
are untested, and on Windows some features won't work yet.

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python scripts/run.py
```

This starts the app at `http://localhost:8000` and opens it in your default browser. If
you installed the page as an app from Chrome (**⋮ → Install page as app**), it opens that
instead.

You can also double-click **Keepers.command** in the project folder. It does the same in
a Terminal window (closing the window stops the app), installs new dependencies after an
update, and only opens Keepers if it is already running. `sh launcher/build.sh`
gives it the Keepers icon. Run it again after a fresh clone, because git doesn't store
Finder icons.

To edit metadata in your files, you also need ExifTool:

```bash
brew install exiftool
```

### First start

On first start, a short setup asks three things. You can skip each of them and change
them later under **Tools → Setup…**:

1. **Where to keep the app's data**: the database, thumbnails, models, settings and
   logs. Your photos stay where they are.
2. **Which extras you want**: rotation detection, face recognition, search by what photos
   show, and people in video stills. Each needs a model, which is downloaded once from its
   original source and checked against a fingerprint. All of them are optional.
3. **A first photo folder.** The app catalogues it and runs the checks you set up. A small
   folder opens with its photos right away.

### Add your folders

Click **+** next to **Folders** in the left pane to add a folder to the library. Adding a
folder, or clicking **Scan** on one, only *catalogues* it: the app reads the photos and
videos, makes thumbnails, and looks for duplicates.

The slower checks come later, when you want them. Rotation, the learned blur check and
faces run in the [Checks step](#3--checks) of an event, or for the whole library from the
[Tools menu](#checks). Content search has its own entry there.

### Try it with sample photos

```bash
.venv/bin/python scripts/run.py --demo
```

This starts a second, separate library at `http://localhost:8001`, with its data in
`~/Library/Application Support/Keepers Demo`. Your own library isn't touched, and both can
run at the same time. Any data folder works the same way:

```bash
KEEPERS_APP_SUPPORT_DIR=/some/folder .venv/bin/python scripts/run.py
```

## The app at a glance

![The library page: the header with Library, Events, Viewer and More features; the left pane with marks, findings, people and albums; the grid of sample photos; the info pane with the selected photo's details](screenshots/library.png)

| In the header | What it's for |
| --- | --- |
| [**Library**](#library) | All your photos: browse, search, mark, organise, delete |
| [**Events**](#events-pick-keepers) | *Pick keepers*: one folder, step by step, down to the photos worth keeping |
| [**Viewer**](#viewer) | A slide show, and copying a selection into a new folder |
| [**More features**](#more-features) | People Lapse, Ghost Town and Training |
| [**Tools**](#tools) (the sliders icon, on the library page) | Checks, models, sync, backup, colours and keyboard shortcuts |

The round icon at the right end switches between light, dark and the system setting.

## Four common jobs

**After a trip or a party.** Open [**Events**](#events-pick-keepers), pick the folder and go
through the six steps. You end up with the bad shots marked and the best shot of each
moment starred. Then delete what you marked from the library page.

**Clean up an old archive.** Add the top folder and let it catalogue. Then work through
the left pane, one finding at a time:

1. **Exact duplicates**: keep one of each.
2. **Bad blur**: photos that are clearly lost.
3. **Needs rotation**: photos turned the wrong way.
4. **Possible duplicates** and **B&W / colour versions**: near-identical shots, where
   you choose.

Mark as you go (`X` for delete, `W` for keep), then delete all marked photos in one
reviewed step. For a big archive, going folder by folder in
[Events](#events-pick-keepers) is often quicker.

**Find photos.** Type in the search bar: a name, `#Alice AND #Ben`, a year or month, or
what the photo shows ("bike", "Fahrrad"). See [Search](#search).

**Get the library in order.** Give files readable names ([Rename files](#rename-files)), write
titles, keywords and places into them ([Edit metadata](#edit-metadata)), and collect
photos across folders in [albums](#albums).

## Library

The page you start on. Everything here works on what the grid shows, so narrow it down
first, then act.

### Browse and filter

**The left pane** chooses what the grid shows:

- **Your marks**: photos you marked *Keep* or *To delete*.
- **To check**: what the app found. *Exact duplicates*, *Possible duplicates*, *B&W / colour
  versions*, *Needs rotation*, *Bad blur*, *Judge focus* and *Errors*.
- **People**, **Albums** and **Quality**.
- **Folders**: a folder shows its subfolders' photos too. The button next to the heading
  switches that off. Pointing at a folder shows its actions, such as **Pick keepers** and
  **Scan**.
- **Not in library**: photos scanned before whose folder is no longer part of the library, or
  whose drive isn't connected.

Drag the pane's right edge to make it wider or narrower, and double-click the edge to go
back to the usual width. With the edge selected by `Tab`, the arrow keys do the same.

**The filter bar** (the funnel, or `F`) narrows it down further: by rating, year, file type,
faces, quality and more. The funnel shows how many filters are on.

**The grid** shows the photos, newest first unless you choose another order. Click a
thumbnail for the large view. Click the rest of a card to see that photo's details in the
info pane. Right-click a photo for a slide show or to add it to an album. The slider at the
bottom right changes the thumbnail size.

**The info pane** on the right shows the current photo's file, faces, findings and metadata,
with buttons to rename it, edit its metadata, rotate it or delete it.

`\` hides or shows the left pane, and `I` the info pane.

### Review with the keyboard

**What it's for:** going through many photos quickly without the mouse.

**How to use it:** click a thumbnail, or press `Enter` or `Space`, to open the large
view. The same keys work in the grid and in the large view:

| Key | Action |
| --- | --- |
| `←` `→` `↑` `↓` | Move between photos. `↑`/`↓` jump a row; moving past the end loads the next page. |
| `Enter` / `Space` | Open or close the large view (`Esc` also closes it) |
| `X` | Mark for deletion |
| `W` | Mark keep |
| `1`–`5` | Rate (5 is best); `0` clears the rating |
| `D` | Delete… (opens the confirmation; never deletes by itself) |
| `S` / `K` / `B` | Judge the focus: sharp, soft but keep, bad blur |
| `R` | Reset the quality label to automatic |

Pressing the same key again undoes it. Marks and ratings are saved instantly, shown on
the card, and can be filtered. You can [change the keys](#keyboard-shortcuts).

![The large view: the photo across the window, its size and folder below, and a line of the keys that work here](screenshots/large-view.png)

**How it works:** the large view is rendered from the original when you open it, also
for TIFF, HEIC and RAW files. Nothing is stored. The last few stay in memory, so paging
back and forth doesn't read a slow USB drive again. Thumbnails are versioned by file
content, so after rotating a photo you never see the old image.

### Select many photos

Tick the box on a card to select it, ⇧-click for a range, ⌘-click to add one, or use
**Select all N** above the grid to select *every* photo that matches the current filters,
not just the ones loaded. A toolbar then offers quality labels, rotating, albums, renaming,
metadata and **Delete selected…**.

There are limits per action: 2,000 photos for labels, renaming, metadata and the delete
review, and 500 for rotating. If more photos match, the button selects the first 2,000
and says so. That way "select all, then delete" can never send a whole library to the
Trash in one confirmation.

### People

**What it's for:** finding everyone in your photos, naming them once, and then
searching for them.

**Setting it up:** click **Set up face search…** in the People section. It downloads two
face models once (39 MB, from the OpenCV model zoo): YuNet finds faces and SFace describes
them. Then click **Find faces in N more photos** in the People section, or use **Tools →
Detect faces**. It takes about 60–80 ms per photo. Later, the [Checks step](#3--checks) of
an event looks for faces in one folder at a time.

**Naming faces:** click **Name faces…**. It shows groups of faces that look alike,
biggest first. Faces seen only once or twice are hidden unless you ask for them.

- Type a name and press `Enter`. Click a face that isn't them to leave it out.
- A name that already exists adds the group to that person.
- Faces that clearly look like someone you named get that name as a suggestion, shown
  with a "?". Confirm or correct it in the info pane by clicking the face.
- Tiny, uncertain or blurred faces (mostly people in the background) are left out of the
  groups and never get a suggestion. The dialog only says how many there are. A face you
  named yourself stays named, however small it is.

**Ignoring people:** **Ignore** on a group, or on one face in the info pane, means "never
ask me about this person". Their faces leave the groups to name, and look-alikes found
later go with them instead of being offered again. To ignore several groups at once, tick
them (Shift-click for a range, or **Select all shown**) and click **Ignore N groups**. The
**Ignored** tab in the People dialog shows how many people and faces you ignored and how
much space their pictures take. Click the line to see the five biggest groups and bring one
back. For anyone else, click their face in the info pane and choose **Don't ignore**.

**Free up … MB** in that tab deletes pictures of ignored faces the app doesn't need. Up to
five per person stay as examples, good and bad ones. What the faces are recognized by is
kept, so look-alikes are ignored as before. It only happens after you confirm it, and it
can't be undone. Your photos and the people you named are not touched, and photos keep their
number of faces. To get a deleted picture back, stop ignoring the face and click
**Find faces**.

**Favorites:** mark people with the ☆ on their row. Favorites are listed first, and
everyone else folds away under **All people**.

**The People dialog** opens from the people icon next to the People heading, or from a
person's "⋯". Here you can:

- rename someone (an existing name merges the two people),
- see each person's confirmed faces and suggestions,
- select faces and say "It's Ben", "Not Ben", or move them to someone else.

**Finding someone's photos:** click a person to see their photos. ⌘-click more people to
see the photos with all of them, or type a name in the search bar. **Faces** in the large
view draws the boxes.

**How it works:** names are stored in the app's database by content fingerprint, so
they survive rescans and metadata edits. Nothing is written into the photos.
[Training](#training) has a Faces queue for the suggestions and an *Unsure faces* queue for
close calls.

### Search

#### Words, people, keywords and dates

The search bar takes plain words: file names, folders inside the library, metadata and
people's names. It also understands a few extras:

| Type | Finds |
|---|---|
| `Alice` | A person's exact name: that person's photos |
| `#Alice` | The person, or, if there's nobody of that name, everyone whose name contains it |
| `#Strand` / `#beach` | A keyword from [Training](#training) |
| `#Alice AND #Ben` (or `#Alice #Ben`) | Photos with both |
| `#Alice OR #Ben` | Photos with either |
| `#Alice NOT #Ben` (or `#Alice -#Ben`) | Alice without Ben |
| `2026`, `2026-05`, `October 2026` | Photos of that year or month |

Some details:

- `AND` binds tighter than `OR`. Operators are written in capitals, so "rock and roll"
  stays plain words. German `UND`, `ODER` and `NICHT` work too.
- Dates go by capture date only, so photos without one never match a date search. Month
  names work in English or German (`Okt 2026`, `März 2026`), in either order, and with
  the operators: `#Alice AND 2026`, `NOT 2026-05`. A month name on its own stays an
  ordinary word.
- Typing `#` suggests people (names starting with what you typed first, then favorites)
  and keywords. Use the arrow keys to choose, and `Enter` or `Tab` to take one.

#### What photos show

**What it's for:** finding a photo when you remember what's in it, but not when or where
you took it.

**How to use it:** click **Content** in the search field once to set it up. Then typing
"bike" or "Fahrrad" also finds photos that show a bike. Photos whose name, folder,
metadata or people match come first, followed by the ones found by content, best match
first. Click **Content** again to search words only.

**How it works:** setup downloads two models once (about 490 MB, fingerprint-checked): CLIP
ViT-B/32 for the pictures, and a multilingual CLIP text model, so English, German and other
languages work. Every photo is described from its thumbnail, which takes about 30 ms per
photo. When you've added photos since, **Describe N photos for content search** in the Tools
menu catches up. Everything runs offline, and nothing is written into the photos.

**Limits:** compound German words are its weak side ("Eheringe" finds little). A subject
that isn't in the library at all can still bring up a few unrelated photos at the end.

### Albums

**What it's for:** your own sets of photos across folders, such as "Best of 2019" or
"For the wedding slideshow".

**How to use it:**

- Create an album with **+** next to the Albums heading.
- Select photos and choose the album under **Album → Add to…** in the toolbar, or create
  a new one there with **New album…**. Right-clicking a photo works too.
- Click an album to see its photos. While it's open, **Remove from album** takes the
  selected photos out.
- Hover an album to rename it (✎) or delete it (✕).

**How it works:** albums live in the app's database. Adding a photo to an album changes
no file, deleting an album never deletes a photo, and a photo keeps its albums through
rescans and moves.

![An album open in the library: "Best of the day" selected in the left pane, its five photos in the grid](screenshots/albums.png)

### Duplicates

**What it's for:** finding copies, so you keep one of each.

**How to use it:** duplicates are flagged on the cards with a badge: `=2` for an exact
copy, `≈2` for a similar photo. Click a badge to show only that group. The left pane lists
**Exact duplicates**, **Possible duplicates** and **B&W / colour versions**. Keep the best
photo of a group, and mark the others for deletion.

![A duplicate group: a blurred and a sharp version of the same photo side by side, the blurred one marked for deletion, its low sharpness score in the info pane](screenshots/duplicates.png)

**How it works:** detection runs at the end of every scan, and on demand under **Tools →
Detect duplicates**. It only flags photos and never deletes anything. There are three
kinds:

- **Exact duplicates**: byte-identical files (the same SHA-256 fingerprint).
- **Possible duplicates**: visually similar photos, found by comparing perceptual hashes.
  The hashes are sorted into bands, so the check stays fast at tens of thousands of
  photos instead of comparing every pair.
- **B&W / colour versions**: a black-and-white and a colour version of the same photo,
  compared with hashes that ignore colour.

### Blur and shake

**What it's for:** finding the photos that are really lost, without throwing away the
ones that are only a little soft.

**How to use it:**

- **Bad blur** in the left pane lists the photos you judged badly blurred, and the ones
  the learned check rates at least as likely as the threshold, most likely first. Select
  all, then **Delete selected…**.
- **Judge focus** in the left pane shows photos you haven't judged yet, in shuffled
  order. Press `S` (sharp), `K` (a little soft, but keep) or `B` (badly blurred) on each.
  The same keys work in the info pane and in [Training](#training).
- The threshold for **Bad blur** is set in [Training](#training). For each threshold, it
  shows how precise the filter is and how much of the bad blur it finds, measured on your
  verdicts.

**How it works:** there are two checks.

1. **A measurement, with no model and no training.** Each photo gets two values in
   pixels, at 1024 px: how wide even its crispest edges are (blur), and how wide they are
   in the worst direction (shake). Both are measured with OpenCV (Canny edges, Scharr
   slopes). The [blur step](#2--sort-out-blur) of an event uses this. It finds the
   hopeless photos, roughly the worst 5%, but can't tell sharp from a little soft.
2. **A learned check**, trained on your verdicts. Until there are 30 bad-blur verdicts, it
   learns any blur. From then on, it learns bad blur against everything else, because
   light softness is fine to keep. It only does so while that ranks your bad-blur photos
   at least as well as learning any blur does, which it measures at every training.
   Older "blurry" verdicts count as unsorted until you re-check them (Training →
   Blur → Re-check my "blurry" verdicts).

### Wrong rotation

**What it's for:** finding photos that are turned on their side or upside down.

**How to use it:** **Needs rotation** in the left pane lists the photos the app is sure
enough about. The tag's tooltip says why a photo was tagged. Rotate a photo with **Left**
or **Right** in the info pane, or select several and use the arrows in the toolbar. To
teach the check, answer [Training](#training)'s Rotation queue with the arrow keys.

**How it works:** the rotation model alone was right about only one in sixteen of its
suggestions. Wrongly rotated photos are rare, and the model's confidence barely separates
them from the rest. So its score is weighed with two other signals, learned from your
rotation answers:

- **Faces.** A face the right way up speaks against turning. Faces found only with the
  photo turned speak for it, and say which way. People lying down look the same, though.
- **The camera.** How often this camera's flagged photos really needed turning in your
  answers. Modern cameras record the way up reliably; old compacts, and phones pointed at
  a table, less so. Photos without any camera data (screenshots, messenger copies) almost
  never need it.

A small logistic regression combines the three. Only photos the model leans towards
"turned", and that face search has looked at, are weighed.

The combination's accuracy is measured on answers it didn't learn from (10-fold
cross-validation). The rotation model's own score for each photo also comes from a model
trained without that photo's folder, so similar shots can't leak in. A photo is only
tagged above the lowest threshold where at least 80% of tags were right. If no threshold
gets there, nothing is tagged. The Rotation queue in Training asks about the likeliest
photos instead, and every answer improves the measurement. **Performance** in
Training shows the numbers. One limitation: the queue asks about the likeliest candidates
first, so the answers aren't a random sample of the library.

**What rotating does to the file:** for a JPEG, only the orientation tag changes and the
image data stays as it is. PNG, TIFF and WebP files are turned by exactly 90°, without
loss. RAW and HEIC files are never rotated. Every rotation is written to a temporary file
first and then swapped in, so an interruption can't leave a half-written photo.

### Quality labels

Every photo gets an automatic label: *Excellent*, *Good*, *Review*, *Poor* or
*Unusable*. It's based on sharpness, exposure and contrast. Resolution doesn't count, so an
old low-resolution family photo isn't marked down for its age. The **Quality** section in
the left pane filters by label. You can set a label yourself, for one photo or a
selection; your label always wins. `R` sets it back to automatic.

### Rename files

**What it's for:** replacing camera names like `IMG_1234.JPG` with names that say
something, such as `2019-07-14_Rome_001.jpg`.

**How to use it:** select photos and click **Rename…** in the toolbar, or click
**Rename…** in the info pane for one photo. Choose a preset or write a template, check the
preview, and confirm.

| Token | Gives | Example |
| --- | --- | --- |
| `{name}` | The original name without extension | `P1234567` |
| `{num}` | The number in the original name | `1234567` |
| `{seq}`, `{seq:4}` | A sequence number (3 digits unless you say otherwise) | `001` |
| `{date}` | The capture date | `2011-04-01` |
| `{date:FORMAT}` | Capture date and time with `YYYY YY MM DD hh mm ss` | `{date:YYYYMMDD_hhmmss}` |
| `{folder}` | The name of the photo's folder | `Summer party` |

Presets include *Date – sequence* (`{date}_{seq}`), *Date and time – original name*, and
*Folder – sequence*.

![The Rename dialog for four selected photos: the Date – sequence preset, buttons to insert tokens, and a preview of each old name next to its new one](screenshots/rename.png)

**How it works:**

- The extension always stays the same. Photos are numbered in the order they were taken.
- A RAW file and the JPEG of the same shot count as one photo. They get the same new
  name, and the partner comes along even if you selected only one. `.xmp` files next to a
  photo are renamed with it.
- The preview lists anything that can't simply be renamed, with the reason: the name is
  taken, two photos would get the same name, or the template gives an invalid name. Those
  photos are left alone.
- Only the files shown in the preview are renamed. A file that changed since the preview
  is skipped. Files are never moved to another folder, and an existing file is never
  replaced.
- **Undo** renames the batch back, as long as the old names are still free.

### Edit metadata

**What it's for:** writing a title, caption, keywords, creator, copyright, place,
capture time or GPS position into your photos, so other programs (Lightroom, Apple
Photos, a file browser) see them too.

**How to use it:** click **Edit metadata…** in the info pane for one photo, or select
photos and click **Metadata…** in the toolbar. Only the fields you change are written;
an empty text field clears that field. Camera, lens and exposure are shown but can't be
edited. After writing, **Undo** puts the previous values back. This needs ExifTool
(`brew install exiftool`).

![The Edit metadata dialog: a title and keywords filled in, the capture time, and empty place fields, with a note on where the values are written](screenshots/metadata.png)

**How it works:**

- JPEG, TIFF, DNG, PNG, HEIC and WebP files get the metadata written into them.
- RAW files (CR2, ARW, NEF and others) are never written to. Their metadata goes into an
  `.xmp` file next to them, with the same name, which is how Lightroom does it. The app
  creates that file when needed.
- A RAW file and the JPEG of the same shot are edited together.
- ExifTool rewrites only the metadata, never the image data. Only a fixed list of fields
  can be written, and the previous values are logged for undo.

### Videos

MOV and MP4 files are catalogued with the photos. They get a thumbnail and a recording date,
and play in the large view. For clips from an iPhone the date is the one the camera stored,
even if the clip was saved again later.

Videos added by an earlier version may carry the date they were last saved. A rescan leaves
them as they are. To correct them, run this once in the app's folder:

```
.venv/bin/python scripts/repair_video_dates.py          # only reports what would change
.venv/bin/python scripts/repair_video_dates.py --apply  # changes the dates in the library
```

Only the date in the library changes, never a video file. Videos on a drive that isn't
connected are skipped, so connect it first or run this again later.

To make a still from a video, see [Ghost Town](#ghost-town).

### Delete photos

**A mark is only a to-do flag.** Marking a photo for deletion never touches the file. To
act on your marks, filter by **To delete**, click **Select all**, and use **Delete
selected…**.

**Deleting one photo:** click **Delete…** in the info pane, or press `D`. A dialog shows
the thumbnail, file name, full path and size. Nothing happens until you click **Delete
this original image**.

**Deleting several:** a review screen lists every file with its path and size, followed
by one confirmation.

![The delete review: every file listed with its path and size before anything moves to the Trash](screenshots/delete-review.png)

**Safeguards:**

- Deleted files go to the macOS Trash. They're never erased.
- The confirm button starts disabled for a moment, and the server refuses a confirmation
  that arrives implausibly fast. A double-click or a stray key can't delete anything.
- Photos you marked *keep* get a warning in both dialogs.
- Every request is logged, whether it succeeded or failed.

## Events: pick keepers

**What it's for:** taking one event folder, such as "2012 / Trip to Rome", from a pile
of photos to a decided set, step by step.

**How to use it:** click **Events** in the header, or **Pick keepers** on any folder
in the left pane. Selecting a folder with photos nobody has decided on yet also shows a
banner that leads there. **Not now** hides the banner until the page is reloaded. A folder
counts as picked once every photo has a decision, keep or delete. On the last step,
you can keep all undecided photos in one click.

For a folder you went through before, you don't need the steps: **Keep all … undecided**,
next to the folder's name, keeps every photo without a decision in that folder and its
subfolders, after asking. Photos marked for deletion stay marked and no file is changed.
It covers catalogued photos only, so catalogue the folder first if it has new files.
**Take back** undoes it until the page is reloaded.

A bar at the bottom always leads on to the next step. The steps on the left can be opened in
any order, with their keys listed below them.

### 1 · Catalogue

Scans the folder into the library with what the photos already carry. A folder outside the
library is added first. Nothing is edited or checked yet.

### 2 · Sort out blur

Lists the photos with hard blur or shake, worst first, so you can mark them before the
slower steps spend time on them. Photos past either slider start ticked. Untick what's fine,
then press `X` to mark the rest. `Z` takes it back, and clicking a cross takes one photo
back. Photos you judged sharp or soft, or marked keep, are left out. The sliders are
remembered. ([How the measurement works](#blur-and-shake).)

![Pick keepers, step 2: blur and shake measured in pixels, the hopeless photo ticked](screenshots/events-blur.png)

### 3 · Checks

Runs rotation, the learned blur check and faces on this folder only, with the models as they
are, and shows how far they are. Photos marked for deletion aren't searched for faces,
unless you unmark them. A model you turned off under [Tools → Models](#models) is skipped.

### 4 · People

First the suggestions, one screen per person. You see every face that's
probably them, with their confirmed faces for comparison. The answers sit in a bar on
top of the faces, in the same place for every person and group.

- Suggested faces (at least 50% similar, and clearly closer than anyone else) start
  ticked. Untick the ones that aren't them. `Enter` confirms the rest and remembers the
  unticked ones as "not them".
- "Maybe" faces (a close call, or 42–50% similar) start unticked. Tick the ones that
  are them; the others stay open.
- Pointing at a face shows it in its photo.

Then the unknown faces: one screen per group of look-alikes, biggest group first, all
ticked. Untick any that don't belong; they stay open. For the group, you can:

- type a name (`N`),
- take one of the closest people (`1`–`3`),
- mark them as not a face (`X`),
- or mark them as a stranger, who is never asked about again (`I`). A group counts as
  one stranger, so look-alikes in later scans follow.

`Space` puts a group off, and `↑`/`↓` move between groups. Faces seen only once come
last, in the order the photos were taken: select several, or answer the highlighted
one. **Select all unknown** puts every unknown face on one screen, all ticked: untick
the ones you know, and mark the rest as strangers or as not a face in one go. `Z`
takes the last answer back.

Unknown faces that are too small, uncertain or blurred to compare (mostly people in the
background) are not listed or counted. **Show … small or blurred faces** brings them
in, and the same link hides them again. One that looks like somebody you named is
always offered.

### 5 · Moments

Shows the photos in time order, cut into moments wherever more than 5 minutes pass between
two shots. The slider changes that, from 1 minute to 1 hour. Decide within each moment, so
the event's story stays. Blur, exposure, duplicates and rotation are shown as hints. The
best photo of each moment gets a ★, and marking the last photo of a moment for deletion asks
first.

| Key | Action |
| --- | --- |
| `←` `→` | Previous or next photo |
| `↑` `↓` or `K` `J` | Previous or next moment |
| `P` | Keep |
| `X` | Mark for deletion |
| `U` | Clear the mark |
| `Enter` | Large view |

![Pick keepers, step 5: one moment of three photos in time order, the best one starred, with the large photo and its Keep and Mark for deletion buttons](screenshots/events-moments.png)

### 6 · Finish

Sums up what you decided and links to the marked photos on the library
page. Deleting them is the usual [review-and-confirm step](#delete-photos).

## Viewer

**What it's for:** sitting back and looking at your pictures without the sorting tools
around them, and handing a selection on.

### Play a slide show

Choose in the library what you want to see, then start the show:

- **Play** above the grid plays what the grid shows: the folder, album, person, search and
  filters you chose, in the grid's order and including what isn't loaded yet. With two or
  more photos selected, it plays just those.
- **Slideshow** in a photo's right-click menu does the same, starting at that photo.
- **Slideshow** in the right-click menu of a folder, album or person plays that one,
  whatever the grid shows.
- **Viewer** in the header plays the whole library, shuffled.

Photos marked for deletion are left out. Videos play to their end. A file that can't be
shown is named for a moment and skipped. After the last photo, the show starts again.

Move the mouse or press a key to see the controls: previous, play / pause, next, shuffle,
seconds per photo (1 to 30, remembered in this browser), export, fullscreen and close.

![The viewer: one photo filling the window, with the controls along the bottom](screenshots/viewer.png)

| Key | Action |
| --- | --- |
| `Space` | Play / pause |
| `←` `→` | Previous / next |
| `F` | Fullscreen on / off |
| `Esc` | Leave fullscreen, then close the viewer |

### Export a selection

**Export…** copies the same photos and videos into a new folder. Choose a place in the Finder
dialog; the folder is called "Keepers export" with today's date. The viewer and the left
pane show the progress, and **Stop export** ends it. You can close the viewer meanwhile.

- The originals are only read, and nothing that exists is overwritten. Two files with the
  same name become `name.jpg` and `name 2.jpg`.
- Exactly the files in the show are copied. The other half of a RAW + JPEG pair comes along
  only if it is in the show too, and `.xmp` files stay behind.
- Files that couldn't be copied, for example because their drive isn't connected, are listed
  at the end.
- A place inside a library folder is refused, because the next scan would add the copies as
  duplicates.

## More features

Three pages behind **More features** in the header.

### People Lapse (experimental)

**What it's for:** a video of one person through the years, with their face in the same
place in every frame.

**How to use it:** click **More features → People Lapse** in the header. Choose:

- the person and the years,
- the seconds per photo, and the video's length (which sets the number of photos, if
  there are enough),
- oldest or newest first,
- at most one photo per day, week or month,
- how strictly the head must face the camera: strict, normal, loose, or **Match this
  angle** of a photo you pick.

Click a photo to leave it out or put it back in. The video plays in the page; click
**Download** to keep it.

**How it works:** it uses confirmed faces that have a capture date, face the camera, and
are clear and large enough, and spreads them evenly over the time. In every frame, the eyes
are level, at the same place and the same distance apart. Where a frame reaches past the
photo's edge, it's filled with a blurred copy. Where the eyes themselves look can't be
measured, which is why you can leave photos out by hand. The first time you pick a person,
their faces are looked at once more (about 20 per second). The video is made in a
temporary folder, which the next video or closing the app clears. Photos are only read.

### Ghost Town

**What it's for:** a frame from your video with the passers-by gone, for example a street
scene without the people walking through it.

**Try it first:** open [`ghost-town-demo.html`](ghost-town-demo.html) in a browser. It's one
file with results Keepers computed from a short clip, and it works without the app. On
GitHub, download the file first; GitHub only shows its source.

![Ghost Town: the divider moves across a Paris street and the passer-by disappears; in Select, one click brings the passer-by back and another removes them again](screenshots/ghost-town.gif)

**How to use it:**

1. Click **More features → Ghost Town** in the header and pick a clip (the list shows videos
   under 15 seconds). For a video of any length, right-click it in the grid and choose
   **Ghost Town…**; a new tab opens.
2. The page reads frames from the video and lines them up, which takes a moment. For a
   longer clip it uses a 12-second part. To use another part, set **From** and **to**
   (in seconds) and click **Use this part**.
3. It suggests a base frame and removes what passes in front of the camera. To start from
   a different moment, click a frame in the **Base frame** strip.
4. Check the result. **Result** shows the still, **Compare** puts it next to the base
   frame, and **Pixel map** shows which frame each part came from.
5. To change what goes, click **Select**. Everything found in front is outlined: red is
   removed, amber is kept. Click something to switch it, and the still is built again.
   **Back to automatic** undoes your choices.
6. Click **Save PNG**. The still is saved next to the video as a new file (for example
   `IMG_1234_still.png`) and added to the library. Nothing is replaced.

If no frame shows what's behind something you clicked, it stays as recorded and is outlined
in grey. If only a small part of it can't be filled, that part becomes a transparent gap and
the page offers two ways to save: **Save cropped PNG** saves the largest rectangle without a
gap (as `…_crop.png`), and **Save full PNG with gap** saves the whole frame (as
`…_partial.png`).

**People walking along with the camera:** someone who walks with the camera stays at
about the same place in most frames, so they look like background. **People walking
along → Download** sets up a small model (PP-HumanSeg, 6 MB) that outlines people, so
they're removed too.

**How it works:**

1. The page reads 24 frames spread over the chosen part and lines each one up with a
   reference frame. That way, a camera that turns, shakes or moves forward is followed.
   Frames that can't be lined up are left out.
2. Frames are compared pixel by pixel. Something passing by is seen in only a few frames
   at any one spot, so what most frames agree on is background. A median wouldn't work
   here: where a different car passes in most frames, the median is a mix of cars.
3. Only what's large in the picture is removed: someone walking past close by, a car,
   and what moves right next to it. People further off stay as they are.
4. Each region is filled as a whole from the frame that shows the background there and
   fits in best around it. At full size, each patch is lined up again on its
   surroundings, and its light is matched to them.

While you work, results stay in a temporary folder. Only **Save** writes a file.

### Training

**What it's for:** teaching the app's models about your photos with quick answers, and
seeing how good each model is.

**How to use it:** click **More features → Training** in the header. Each section asks
questions you answer with single keys:

| Section | Asks about | Keys |
| --- | --- | --- |
| Rotation | Photos that may be turned, likeliest first, from 30% likely (adjustable) | `↑` fine · `←` left · `→` right · `↓` upside down |
| Blur | Most likely bad blur first (or least sure, or your earlier "blurry" verdicts to sort) | `S` sharp · `K` soft, keep · `B` bad blur |
| Faces | Suggested faces of a person, favorites first, up to 50 at a time | `Y` yes · `N` no |
| Faces → Unsure faces | Unnamed faces just under the suggestion bar, or about as close to two people | `1`/`2` that person · `N` neither |
| Keywords | Does the photo show "Strand", "Fahrrad", …? (about 50 keywords, English and German) | `Y` yes · `N` no |

`Space` skips, and `Z` takes the last answer back.

**Looking closer:** `Enter`, or clicking the photo, shows it at full resolution. For
blur, it opens at 100% (one photo pixel per screen pixel) on the most detailed area, so
you can tell noise from blur. The answer keys work there too, and the next photo opens at
the same zoom.

| Key | Action |
| --- | --- |
| `0` | Whole photo |
| `1` / `2` | 100% / 200% |
| `+` `−` or scrolling | Zoom |
| Dragging | Pan |
| `F` | Sharpest area |
| `G` | Face |

**Retraining:** the models learn when you click **Retrain now**. The "New answers" tile
shows how many answers are waiting. **Automatic retraining** (off by default) retrains
after every 20, 40 or 60 new answers instead.

**How good is a model?** Each section shows:

- its accuracy on examples it didn't train on,
- what it learned from, its version, and earlier versions (**Use this version** goes
  back to one),
- **Performance**: how the model in use does on your answers and on unseen examples, and
  the thresholds behind its suggestions.

Nothing is turned or written here. A photo you say needs turning is listed under **Needs
rotation**. Keywords stay in the app; searching for a keyword's name finds the photos it
has, with your yes answers first and never your no's.

## Tools

The sliders icon in the header of the library page.

### Checks

Runs a check for the whole library, instead of one event at a time:

- **Detect duplicates**: also runs at the end of every scan.
- **Detect faces**: photos that haven't been searched for faces yet.
- **Check rotation**: photos that are sideways or upside down.
- **Check blur**: learns from your sharp and blurry verdicts, then rates the library. With
  **Detail crops for the blur check** ticked, it also looks at each photo's most detailed area
  and largest face at full resolution. That's more accurate, but the next check reads every
  photo once more.
- **Blur accuracy…**: how well the blur checks agree with your verdicts.
- **Describe N photos for content search**: shows up when there are photos that
  [content search](#what-photos-show) doesn't know yet.

### Models

**What it's for:** using only the parts you want. If you never search for people, turn face
search off, and everything about faces disappears from the app.

**How to use it:** open **Tools → Models…** and switch a model on or off: rotation check,
learned blur check, face search, content search, keywords, and people outlines (used by
[Ghost Town](#ghost-town)). Keywords work on the results of content search, so they're off
while that is off.

![The Models dialog: six models, each with a short description and a switch](screenshots/models.png)

**How it works:** a model that is off never runs, neither after a scan nor from a button. Its
entries in the left pane, menus and filters are hidden. What it found before is kept and
comes back when you turn it on again. The choice belongs to this library and survives a
restart. Turning a model on doesn't download it; that stays with **Setup…** or the
feature's own button.

### Sync library

You can move and rename photos in the Finder. A photo keeps everything you did with it
(marks, ratings, labels, verdicts, its analysis and faces) when its file is moved or
renamed within the library.

- **Tools → Sync library…** looks through the library's folders for files that seem to
  be gone, and lets their entries follow. It only removes entries of photos that are
  really gone, after showing you which.
- A **Scan** recognises moved files too, without analysing them again.

**How it works:** a file counts as the same photo when its size and modification time
match and its name does too, or otherwise when its content fingerprint does. A copy next
to the original stays separate, and so does a copy made while the original's drive is
unplugged.

### Storage and backup

**Tools → Storage & backup…** shows where the app's data lives: the database,
thumbnails, models, settings and logs. Everything except your photos. It offers two
things:

**Move…** moves the data to another folder. The dialog shows what will be moved and how
much space is free there, and **Move database** starts it. Everything is copied and
checked at the new place before the app switches over, and only then is the old copy
removed. A failed or cancelled move leaves the data where it was. The default folder keeps
a small `location.json` that points to the new place. If that place can't be reached at
start (a drive isn't connected), the app shows a notice and waits instead of starting
empty.

**Backup location** keeps a second copy on another drive. The app keeps working with the
local data and brings the backup up to date: when you click **Back up now**, and once a
day while the app runs and the drive is connected.

- The backup is a mirror: files gone from the data folder are removed from it too, but
  only inside a folder the app marked as its own backup.
- While it syncs, the dialog shows files and MB done, the current speed and a rough time
  left. A stopped or interrupted sync continues where it left off.
- The first sync to a slow external drive can take a while. It's limited by the number of
  small files, not by the MB.

Keeping the data on a network drive or in a cloud-synced folder is slower, and a sync
program copying the database while the app writes to it can damage it. For those places,
use the backup location instead.

### Setup

**Tools → Setup…** opens the [first-start screens](#first-start) again: where the data lives,
optional models, and adding a photo folder.

### Colours

**What it's for:** giving the app your own look.

**How to use it:** open **Tools → Colours…**. The app has four colours: charcoal, mustard,
rust and cream white. Drag a colour's point on the wheel, set its brightness, or type its hex
code. Every other shade is mixed from these four, in light and dark mode, so the page changes
as you pick. **Harmony** turns the other colours along with mustard by a colour-wheel rule,
such as complementary or triad. **Save** keeps the colours in this browser, and **Reset all to
the original colours** goes back.

![The Colours dialog: a colour wheel, the four colours with their hex codes, and a preview in light and dark mode](screenshots/colours.png)

In motion: two colours picked one by one, then **Analogous** turning all four together, saved,
and the same colours in light mode.

![Picking colours: points are dragged around the colour wheel and the whole app changes with them, first in dark mode, then in light mode](screenshots/colours.gif)

### Keyboard shortcuts

**What it's for:** using the keys your fingers already know.

**How to use it:** open **Tools → Keyboard shortcuts…**, or click **Change the keys…** under
the list of keys on the library, Events and Training pages. Click a key, then press the new
one (`Esc` cancels). If the key is already used in the same place, the app offers to swap
the two. **Default** next to a changed key brings the old one back, and **Reset all to
defaults** does it for all.

![The Keyboard shortcuts dialog: every command with its key, grouped by page](screenshots/shortcuts.png)

The arrow keys, `Esc` and numbered choices are fixed. Your keys are saved in this browser, and
the hints on the pages show them. This guide names the default keys.

## When something goes wrong

- **The app stopped while a page is open** (closed terminal, Mac asleep): a red notice
  at the top says so. Once the app runs again, the notice goes away by itself and
  progress displays carry on, with no reload needed.
- **Messages and errors** appear in the bottom-right corner instead of dialogs, so the
  keyboard keeps working. Click one to dismiss it.
- **A damaged `config.json`:** the app still starts. It keeps the damaged file as
  `config_damaged_<date>.json` and starts with the default settings. Add your library
  folders again; labels, marks and faces live in the database and are kept.
- **A photo outside the library's folders** (for example, after you removed a folder)
  can't be deleted or rotated. Labels, marks and ratings still work.

## For developers

### Tests

```bash
.venv/bin/pytest
```

The most important tests are in `tests/test_data_safety.py`. They check byte for byte
that source files are never changed by scanning, thumbnails, analysis, labelling,
filtering and sorting, reanalysis, or a restart. All changes to photo folders go through
`app/safe_file_operations.py`; no other module may delete, move or write a photo.

### Privacy check before commits and pushes

Personal data must never reach the repository. `scripts/privacy_check.py` runs before
every commit and push (hooks in `scripts/git-hooks`) and stops it if it finds:

- a database, model, photo, sidecar or data export,
- a file over 2 MB,
- a camera-style file name (`IMG_…`, `DSC…`),
- or one of your own private patterns: names, paths or old email addresses, one regular
  expression per line in `.git/info/private-patterns`. That file is inside `.git`, so it
  is never committed itself.

After cloning, switch it on with:

```bash
git config core.hooksPath scripts/git-hooks
```

`python3 scripts/privacy_check.py history` checks every commit on every local branch. For
a real exception, `--no-verify` skips the check once.

### Logo files

`logo/` holds the logos for use outside the app, as SVG and PNG:

- `keepers-app-icon`: the app icon, on its dark tile.
- `keepers-header-on-dark`: the logo from the header, for dark backgrounds.
- `keepers-header-on-light`: the same, for light backgrounds.

`scripts/make_logo.py` draws every logo from one set of measurements. It writes the SVGs here
and the copies the app itself uses, so change the drawing there and run it again. The PNGs are
exports of the SVGs. Git ignores them, like every image outside `docs/screenshots/`.

### Design notes

`features/` holds the design notes written before the larger parts were built: the goal,
decisions, starting point, plan and open questions.

## License and credits

The code is under the MIT License (see `LICENSE`). The models aren't part of this
repository. The app downloads them on request from their original sources, under their
own licenses:

- YuNet and SFace (OpenCV model zoo) for faces,
- MobileNetV2 (ONNX model zoo) for rotation and blur,
- CLIP ViT-B/32 (OpenAI, via Xenova) with `clip-ViT-B-32-multilingual-v1`
  (sentence-transformers) for content search,
- PP-HumanSeg (OpenCV model zoo) for people in stills from video.
