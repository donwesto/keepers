"""The answers of the event clean-up (static/js/event.js) sit on top of the pictures they
are for, in the same order for every group, however many faces and guesses it has."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

EVENT_JS = Path(__file__).resolve().parents[1] / "app" / "static" / "js" / "event.js"

SCRIPT = r"""
const fs = require("fs"), vm = require("vm");
const boxes = {};
const box = () => ({ innerHTML: "", hidden: false, addEventListener() {}, querySelector: () => null });
const document = {
    getElementById: (id) => (id === "ev-step" || id === "ev-keys" ? (boxes[id] ||= box()) : null),
    querySelectorAll: () => [], addEventListener() {}, activeElement: null,
    querySelector: () => box(),
};
const sb = { keys: { kbd: (a) => `<kbd>${a}</kbd>`, label: (a) => a, legend: () => "" } };
const context = vm.createContext({ document, sb, console, setTimeout, clearTimeout, localStorage: { getItem: () => null, setItem() {} }, Image: class {} });
const source = fs.readFileSync(process.argv[1], "utf8").replace(/^init\(\);\s*$/m, "");
vm.runInContext(source, context);
const out = vm.runInContext(`(() => {
    const face = (id, lookalike) => ({ id, lookalike, crop_url: "c", thumbnail_url: "t", box: [0, 0, 1, 1], filename: "f", taken: "2012-05-01T10:00:00", candidates: [], with: [] });
    const html = () => document.getElementById("ev-step").innerHTML;
    const out = {};
    const person = (id, suggested, references) => ({ person: { id, name: "P" + id }, suggested, maybe: [], references });
    f3.allPeople = [];
    f3.groups = [person(1, [face(1), face(2), face(3)], [{ crop_url: "r" }]), person(2, [face(4)], [])];
    f3.unknown = [face(10, 1), face(11, 1), face(12, 1), face(13, 2), face(14, 2), face(15, 3)];
    for (const id of [1, 2]) { setFaceView(id); renderPeople(); out["person" + id] = html(); }
    setFaceView("unknown");
    for (const key of [1, 2, "once", "all"]) { setLookalike(key); renderPeople(); out["unknown" + key] = html(); }
    const photo = (id) => ({ ...face(id), preview_url: "p", people: [], hints: [], reasons: [], score: null, review_mark: null });
    ev.moments = [{ number: 1, start: null, end: null, people: [], best: 1, photos: [photo(1), photo(2)] }];
    renderMoments();
    out.moments = html();
    return out;
})()`, context);
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def screens():
    if shutil.which("node") is None:
        pytest.skip("needs node")
    run = subprocess.run(["node", "-e", SCRIPT, str(EVENT_JS)], capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


def _answers(html):
    return re.findall(r'data-face-do="(confirm|later|later-group|undo|not_face|ignore)"', html)


@pytest.mark.parametrize("names, answers", [
    (("person1", "person2"), ["confirm", "later", "undo"]),
    (("unknown1", "unknown2", "unknownonce", "unknownall"), ["not_face", "ignore", "later-group", "undo"]),
])
def test_every_group_has_the_same_answers_right_above_its_faces(screens, names, answers):
    for name in names:
        html = screens[name]
        bar, faces, side = (html.index(part) for part in ('class="ev-answer-bar"', "data-face-tile", "<aside"))
        assert bar < faces < side
        assert _answers(html[bar:faces]) == answers, name
        assert "<button" not in html[side:], name  # nothing to press in the far column
        for row in ("ev-answer-question", "ev-answer-who", "ev-answer-buttons"):  # empty or not: it keeps its height
            assert html.count(f'class="{row}"') == 1, (name, row)


def test_putting_off_is_only_for_look_alike_groups(screens):
    later = {name: re.search(r'data-face-do="later-group" *(disabled)?', screens[name]).group(1)
             for name in ("unknown1", "unknownonce", "unknownall")}
    assert later == {"unknown1": None, "unknownonce": "disabled", "unknownall": "disabled"}


def test_a_moments_answers_are_right_above_its_photo(screens):
    html = screens["moments"]
    marks = [m.start() for m in re.finditer("data-mark=", html)]
    assert len(marks) == 3
    assert html.index('class="ev-moment-photos"') < marks[0] and marks[-1] < html.index("data-open-view") < html.index("ev-detail-side")
