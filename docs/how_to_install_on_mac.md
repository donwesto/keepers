# How to install Keepers on a Mac

You don't need to know how to program. You'll copy a few commands into the Terminal, an app
that is already on your Mac. Most of the time is spent waiting for downloads.

You only do this once. After that, you start Keepers with a double-click.

## Before you start

Click the **Apple menu** (top-left corner) → **About This Mac** and check two things:

| | You need |
| --- | --- |
| **Chip** | Apple M1, M2, M3 or newer. If it says *Intel*, Keepers can't be installed. |
| **macOS** | 14 (Sonoma) or newer |

You also need an internet connection and about 2 GB of free space.

## 1. Open the Terminal

Press **⌘ Space**, type `Terminal` and press **Return**. A window with a line of text
opens.

For each command below: copy it, click into the Terminal window, paste it with **⌘ V** and
press **Return**. Wait until the command has finished and the line with your name is back
before you go on.

## 2. Install Homebrew

Homebrew is a free tool that installs other programs. To see if you already have it, run:

```bash
brew --version
```

If you see a version number, go to step 3. If you see `command not found`, install it with
the command from [brew.sh](https://brew.sh):

```bash
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
```

- It asks for your Mac password. **You won't see anything while you type it.** That's
  normal. Press **Return** when you're done.
- At the end, it shows **Next steps** with a few commands. Copy and run those too.
  Otherwise, the Terminal won't find `brew`.

## 3. Install Python and ExifTool

```bash
brew install python@3.12 exiftool
```

Keepers is written in Python. It uses ExifTool to write titles, keywords and places into
your photos.

## 4. Download Keepers

1. On the Keepers page on GitHub, click the green **Code** button, then **Download ZIP**.
2. Open your **Downloads** folder. If you see a ZIP file, double-click it to unpack it.
3. Move the unpacked folder to where it should stay, for example your home folder (the one
   with your name). Do this now, because moving it later means repeating step 5.

## 5. Install Keepers

First, tell the Terminal where the folder is. Type `cd` and a space, **drag the Keepers
folder from the Finder into the Terminal window**, and press **Return**.

Then run these two commands, one after the other:

```bash
python3.12 -m venv .venv
```

```bash
.venv/bin/pip install -r requirements.txt
```

The first one shows nothing. The second one downloads the parts Keepers needs, which can
take a few minutes. Everything goes into the Keepers folder, about 500 MB.

## 6. Start Keepers

```bash
.venv/bin/python scripts/run.py
```

Keepers opens in your browser. It runs only on your Mac, even though it looks like a
website. **Leave the Terminal window open** while you use it.

A short setup asks three things. You can skip each one and change it later:

1. **Data folder:** where Keepers keeps its own notes and small previews. The default is
   fine. Your photos aren't copied there.
2. **Features:** extras that need a one-time download. Tick what you want:

   | Extra | Download |
   | --- | --- |
   | Rotation detection | 14 MB |
   | Face recognition | 39 MB |
   | Search by what photos show | 490 MB |
   | People in video stills | 6 MB |

3. **Photos:** your first photo folder. Start with a small one to try things out.

If macOS asks whether Terminal may access a folder, click **Allow**. Otherwise, Keepers can't
see the photos in it.

That's it. The [feature guide](GUIDE.md#four-common-jobs) shows what to do next.

## Starting and stopping from now on

- **Start:** double-click **Keepers.command** in the Keepers folder.
- **Stop:** close the Terminal window that opened with it.

**The first time, macOS may block Keepers.command**, because it was downloaded from the
internet and doesn't come from the App Store. If you trust it:

1. Close the message.
2. Open **System Settings → Privacy & Security** and scroll down to **Security**.
3. Click **Open Anyway** next to Keepers.command and confirm.

You only have to do this once.

**To give Keepers its own window and Dock icon**, open it in Chrome and choose
**⋮ → Install page as app**. From then on, Keepers.command opens that app.

## If something doesn't work

| What you see | What to do |
| --- | --- |
| `command not found: brew` | Run the commands under **Next steps** from step 2, or close the Terminal and open it again. |
| `command not found: python3.12` | Repeat step 3. |
| `No such file or directory: 'requirements.txt'` | The Terminal is in the wrong folder. Repeat step 5, starting with `cd`. |
| `no such file or directory: .venv/bin/pip` | Keepers isn't installed in this folder yet. Do step 5. |
| `No matching distribution found for onnxruntime` | Your Mac has an Intel chip or a macOS older than 14. Keepers can't run on it. |
| `address already in use` | Keepers is already running. Open [localhost:8000](http://localhost:8000) in your browser. |
| Keepers stopped working after you moved its folder | Go to the new folder with `cd` as in step 5, run `python3.12 -m venv --clear .venv`, then the second command of step 5. |
| A photo folder looks empty | Open **System Settings → Privacy & Security → Files and Folders** and allow access for Terminal. |

## Updating

1. Stop Keepers.
2. Download the new version as in step 4, and put it in place of the old folder.
3. Repeat step 5.

Your marks, names and albums are kept, because they're in the data folder and not in the
Keepers folder. If you chose a data folder *inside* the Keepers folder, move it out first
under **Tools → Storage & backup…**.

## Removing Keepers

1. Stop Keepers and move its folder to the Trash.
2. To remove its data too, open the Finder, choose **Go → Go to Folder…** and enter
   `~/Library/Application Support/Keepers`. Move that folder to the Trash. If you chose
   another data folder during setup, remove that one as well.

This deletes the marks, names and albums you made in Keepers. **Your photos stay where they
are.**
