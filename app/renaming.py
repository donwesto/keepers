"""Filename templates for renaming photos -- planning only, never touches a file.

A template is text with tokens in braces, like Lightroom's filename template editor:

    {name}          the original name without extension     P1234567
    {num}           the number in the original name          1234567
    {seq} {seq:4}   a sequence number (default 3 digits)    001
    {date}          capture date, YYYY-MM-DD                 2011-04-01
    {date:FORMAT}   capture date/time with YYYY YY MM DD hh mm ss, e.g. {date:YYYYMMDD_hhmmss}
    {folder}        the name of the photo's folder           Sommerfest am See

The extension always stays as it is. Photos are numbered in capture-time order. A RAW
file and the JPEG of the same shot (raw_pair_id) are one photo: they get the same
new name and one sequence number, and the partner comes along even when only one of
them was selected. .xmp sidecars next to a renamed file are renamed with it.

Anything that can't simply be renamed -- the name is taken, two photos would get the
same name, the template gives an invalid name -- is listed with a reason for the user
to look at, and is left alone.
"""

from __future__ import annotations

import datetime
import os
import re
from collections import defaultdict
from dataclasses import dataclass, field

_TOKEN = re.compile(r"\{([a-z]+)(?::([^{}]*))?\}")
_DATE_PARTS = (("YYYY", "%Y"), ("YY", "%y"), ("MM", "%m"), ("DD", "%d"), ("hh", "%H"), ("mm", "%M"), ("ss", "%S"))
_UNSAFE = re.compile(r'[/:\\\x00-\x1f]')
SIDECAR_EXTENSIONS = (".xmp", ".XMP")

PRESETS = {
    "Date – sequence": "{date}_{seq}",
    "Date and time – original name": "{date:YYYYMMDD_hhmmss}_{name}",
    "Folder – sequence": "{folder}_{seq}",
    "Date – folder – sequence": "{date}_{folder}_{seq}",
    "Original name": "{name}",
}


class TemplateError(ValueError):
    pass


@dataclass
class RenameSource:
    photo_id: int
    path: str
    taken_at: datetime.datetime | None  # capture date, else file modified time
    raw_pair_id: str | None = None


@dataclass
class PlannedRename:
    photo_id: int | None  # None for a sidecar
    old_path: str
    new_path: str
    status: str  # "rename" | "unchanged" | "check"
    reason: str | None = None
    sidecar: bool = False
    shot: int = 0  # which renamed photo (pair members and sidecars share it)
    companions: list[str] = field(default_factory=list)


def _format_date(taken: datetime.datetime | None, pattern: str | None) -> str:
    if taken is None:
        raise TemplateError("no date")
    fmt = pattern or "YYYY-MM-DD"
    for part, code in _DATE_PARTS:
        fmt = fmt.replace(part, code)
    return taken.strftime(fmt)


def render(template: str, source: RenameSource, seq: int) -> str:
    """The new name without extension. Raises TemplateError for unknown tokens."""
    stem = os.path.splitext(os.path.basename(source.path))[0]

    def token(match: re.Match) -> str:
        name, arg = match.group(1), match.group(2)
        if name == "name":
            return stem
        if name == "num":
            digits = re.findall(r"\d+", stem)
            return digits[-1] if digits else ""
        if name == "seq":
            width = int(arg) if arg and arg.isdigit() else 3
            return str(seq).zfill(width)
        if name == "date":
            return _format_date(source.taken_at, arg)
        if name == "folder":
            return os.path.basename(os.path.dirname(source.path))
        raise TemplateError(f"Unknown part {{{name}}}")

    return _TOKEN.sub(token, template)


def check_template(template: str) -> None:
    if not template.strip():
        raise TemplateError("The template is empty")
    for match in _TOKEN.finditer(template):
        if match.group(1) not in {"name", "num", "seq", "date", "folder"}:
            raise TemplateError(f"Unknown part {{{match.group(1)}}}")
    if "{" in _TOKEN.sub("", template) or "}" in _TOKEN.sub("", template):
        raise TemplateError("Unmatched { or } in the template")


def _clean(name: str) -> str:
    return re.sub(r"\s+", " ", _UNSAFE.sub("-", name)).strip(" .")


def plan(sources: list[RenameSource], partners: dict[str, list[RenameSource]], template: str,
         start: int = 1, listdir=os.listdir) -> list[PlannedRename]:
    """`sources`: the selected photos. `partners`: every library photo of each raw pair
    involved, by raw_pair_id. `listdir` is how folder contents are looked up."""
    check_template(template)
    # One entry per shot: a lone photo, or every file of a RAW+JPEG pair.
    shots: list[list[RenameSource]] = []
    seen_pairs: set[str] = set()
    for source in sources:
        if source.raw_pair_id:
            if source.raw_pair_id in seen_pairs:
                continue
            seen_pairs.add(source.raw_pair_id)
            shots.append(partners.get(source.raw_pair_id) or [source])
        else:
            shots.append([source])
    def order(shot: list[RenameSource]):  # by capture time; photos without a date last
        dates = [s.taken_at for s in shot if s.taken_at is not None]
        return (not dates, min(dates) if dates else datetime.datetime.min, os.path.basename(shot[0].path).lower())

    shots.sort(key=order)

    listings: dict[str, list[str]] = {}

    def folder(path: str) -> list[str]:
        directory = os.path.dirname(path)
        if directory not in listings:
            try:
                listings[directory] = listdir(directory)
            except OSError:
                listings[directory] = []
        return listings[directory]

    planned: list[PlannedRename] = []
    sidecars_planned: set[str] = set()  # IMG_1.CR2 and IMG_1.JPG share IMG_1.xmp
    for number, shot in enumerate(shots):
        lead = min(shot, key=lambda s: (s.taken_at is None, s.path))
        try:
            new_stem = _clean(render(template, lead, start + number))
            problem = None if new_stem else "The template gives an empty name"
        except TemplateError as exc:
            new_stem, problem = None, ("No capture date" if str(exc) == "no date" else str(exc))
        for source in shot:
            old_name = os.path.basename(source.path)
            old_stem, ext = os.path.splitext(old_name)
            directory = os.path.dirname(source.path)
            new_path = os.path.join(directory, f"{new_stem}{ext}") if new_stem else source.path
            status = "check" if problem else ("unchanged" if new_path == source.path else "rename")
            companions = [p.path for p in shot if p is not source]
            planned.append(PlannedRename(source.photo_id, source.path, new_path, status, problem, shot=number,
                                         companions=companions))
            for sidecar in (f"{old_stem}{e}" for e in SIDECAR_EXTENSIONS):
                if sidecar in folder(source.path) and new_stem and os.path.join(directory, sidecar) not in sidecars_planned:
                    sidecars_planned.add(os.path.join(directory, sidecar))
                    sidecar_ext = os.path.splitext(sidecar)[1]
                    planned.append(PlannedRename(None, os.path.join(directory, sidecar),
                                                 os.path.join(directory, f"{new_stem}{sidecar_ext}"),
                                                 status, problem, sidecar=True, shot=number))

    # --- collisions: a taken name, or two files heading for the same name -------------
    moving_away = {p.old_path.lower() for p in planned if p.status == "rename"}
    targets: dict[str, list[PlannedRename]] = defaultdict(list)
    for p in planned:
        if p.status == "rename":
            targets[p.new_path.lower()].append(p)
    for target, wanting in targets.items():
        if len(wanting) > 1:
            for p in wanting:
                p.status, p.reason = "check", "Another photo would get the same name"
            continue
        p = wanting[0]
        taken = os.path.basename(p.new_path).lower() in {n.lower() for n in folder(p.old_path)}
        if taken and p.new_path.lower() != p.old_path.lower():
            reason = ("A file with this name exists and is renamed in this batch too -- rename in two steps"
                      if target in moving_away else "A file with this name already exists")
            p.status, p.reason = "check", reason
    # A shot is renamed completely or not at all (RAW, JPEG and sidecars keep matching names).
    blocked = {p.shot for p in planned if p.status == "check"}
    for p in planned:
        if p.shot in blocked and p.status == "rename":
            p.status, p.reason = "check", "Part of a shot that can't be renamed as a whole"
    return planned
