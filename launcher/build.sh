#!/bin/sh
# Give Keepers.command (double-click starter in the project folder) its icon: the
# app icon, app/static/img/keepers-icon.svg.
#   sh launcher/build.sh
# Finder keeps custom icons outside the file's contents, so git does not carry
# them: run this again after a fresh clone.
set -e
cd "$(dirname "$0")/.."
osascript -l JavaScript -e '
function run(argv) {
  ObjC.import("AppKit");
  const image = $.NSImage.alloc.initWithContentsOfFile(argv[0]);
  if (image.isNil()) throw new Error("could not read " + argv[0]);
  if (!$.NSWorkspace.sharedWorkspace.setIconForFileOptions(image, argv[1], 0)) throw new Error("could not set the icon");
}' "$PWD/app/static/img/keepers-icon.svg" "$PWD/Keepers.command"
echo "Icon set on $PWD/Keepers.command"
