#!/bin/zsh
# Double-click in Finder: starts Keepers and opens it (the installed app, else the browser).
# Close this window (or press Ctrl+C) to stop it. The icon comes from launcher/build.sh.
cd "${0:A:h}"
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$PATH"  # exiftool from Homebrew

if curl -sf --max-time 1 -o /dev/null http://127.0.0.1:8000/api/health; then
  echo "Already running: opening http://127.0.0.1:8000"
  .venv/bin/python scripts/run.py --open-only
  exit 0
fi

# Picks up new dependencies after an update; skipped while requirements.txt is unchanged.
if [[ ! .venv/.requirements-installed -nt requirements.txt ]]; then
  .venv/bin/pip install --quiet -r requirements.txt || exit 1
  touch .venv/.requirements-installed
fi
exec .venv/bin/python scripts/run.py  # runs directly, so closing the window stops it
