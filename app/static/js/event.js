// Event clean-up: one folder from cataloguing to deciding what to keep, in time order
// (app/event_cleanup.py). Nothing is deleted here: photos are only marked.

const STEPS = {
    catalogue: {
        title: "1 · Catalogue",
        desc: "Read the folder's photos into the database with what they already carry (dates, camera, place). Nothing is edited and nothing is checked yet. New files in the folder are picked up by cataloguing it again.",
    },
    blur: {
        title: "2 · Sort out blur",
        desc: "The photos with hard blur or shake, worst first, measured from how wide their crispest edges are — no training involved. Set the thresholds, look through what's ticked, and mark it: the slower steps then skip those photos. It finds the hopeless ones, it can't tell sharp from a little soft.",
        keys: [["← →", "Move between photos"], ["event.tick", "Tick / untick"], ["event.markTicked", "Mark the ticked ones"], ["event.undo", "Take the marks back"], ["event.view", "Large view"], ["Esc", "Close it"]],
    },
    checks: {
        title: "3 · Checks",
        desc: "Rotation, the trained blur check and faces for this event's photos only, with the models as they are (they learn in the training center). Photos marked for deletion aren't searched for faces.",
    },
    people: {
        title: "4 · People",
        desc: "First the suggestions, one screen per person: everything that's probably them at once. Then the unknown faces: name them, or mark them “not a face” or “stranger”.",
    },
    moments: {
        title: "5 · Moments",
        desc: "The photos in the order they were taken, in moments: shots close together in time. Decide within the moment, so the event's story stays — a soft or dark photo can be the only one of its moment. The hints are hints, nothing more.",
        keys: [["← →", "Previous / next photo"], ["event.prevMoment", "Previous moment"], ["event.nextMoment", "Next moment"], ["event.keep", "Keep"], ["event.markDelete", "Mark for deletion"], ["event.clearMark", "Clear the mark"], ["event.view", "Large view"], ["Esc", "Close it"]],
    },
    finish: {
        title: "6 · Finish",
        desc: "What you decided. An event counts as picked once every photo has a decision. Deleting happens on the photos page, after a last look at the marked photos.",
    },
};

// The stops of the "Moments split after" slider, in seconds: every half minute up to
// 10 min, then coarser up to 1 hour. (tests/test_gap_slider.py runs this block.)
const GAP_STOPS = [...Array.from({ length: 19 }, (_, i) => 60 + i * 30),
    ...[12, 15, 20, 25, 30, 40, 50, 60].map((minutes) => minutes * 60)];
// The stop closest to a number of seconds: the remembered value needn't be one.
function gapStop(seconds) {
    return GAP_STOPS.reduce((best, v, i) => (Math.abs(v - seconds) < Math.abs(GAP_STOPS[best] - seconds) ? i : best), 0);
}
function gapLabel(seconds) {
    if (seconds === 3600) return "1 hour";
    const rest = seconds % 60;
    return `${Math.floor(seconds / 60)} min${rest ? ` ${rest} s` : ""}`;
}
// end of the gap slider's stops
// Where the footer's button leads from each step, and what it says.
const NEXT_STEPS = {
    catalogue: ["blur", "Next: sort out blur →"],
    blur: ["checks", "Next: checks →"],
    checks: ["people", "Next: people →"],
    people: ["moments", "Next: moments →"],
    moments: ["finish", "Next: finish →"],
};
const SURE_LABELS = { suggested: "suggested", likely: "likely", maybe: "maybe", guess: "guess" };
const HINT_LABELS = { bad_blur: "Bad blur", exposure: "Exposure", duplicate: "Duplicate", rotation: "Turned" };

const CHECK_JOBS = ["rotation", "blur", "faces", "edge_blur"];

const ev = {
    showMarked: loadPref("showMarked", false), markedHidden: 0,
    folder: loadPref("folder", null), folderView: loadPref("folderView", "tiles"), openYears: new Set(), step: loadPref("step", "catalogue"), status: null, folders: [],
    kept: new Map(), statusFolder: null, // kept: folder -> what "keep the undecided" marked there
    moments: [], momentIndex: 0, photoIndex: 0, gap: loadPref("momentGap", 300), viewOpen: false,
    polling: false,
};

function qs(id) { return document.getElementById(id); }
function esc(v) { return String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])); }
function pct(v) { return v === null || v === undefined ? "–" : `${Math.round(v * 100)}%`; }
function plural(n, word, many = `${word}s`) { return `${Number(n).toLocaleString()} ${n === 1 ? word : many}`; }
function loadPref(key, fallback) { try { const v = localStorage.getItem(`sb.event.${key}`); return v === null ? fallback : JSON.parse(v); } catch (e) { return fallback; } }
function savePref(key, value) { try { localStorage.setItem(`sb.event.${key}`, JSON.stringify(value)); } catch (e) { /* private mode */ } }

function api(path, options) { return sb.apiJSON(path, options); } // js/common.js: readable errors, retries reads
const post = (path, body) => api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });

let flashTimer = null;
function flash(text) {
    qs("ev-flash").textContent = text;
    clearTimeout(flashTimer);
    flashTimer = setTimeout(() => { qs("ev-flash").textContent = ""; }, 4000);
}

function shortPath(path) {
    const parts = (path || "").split("/").filter(Boolean);
    return parts.slice(-2).join(" / ") || path;
}

function day(iso) {
    return iso ? new Date(iso).toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short", year: "numeric" }) : "";
}
function time(iso) {
    return iso ? new Date(iso).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" }) : "";
}

// All the descriptions lie on top of each other and only one shows, so what's below starts at
// the same height in every step, at any window width.
function renderDesc(current) {
    const texts = [["folder", "Pick the event's folder, e.g. “2012 / Trip to Rome”. A folder that isn't in the library yet can be picked in the Finder; cataloguing adds it."],
        ...Object.entries(STEPS).map(([step, s]) => [step, s.desc])];
    qs("ev-desc").innerHTML = texts.map(([key, text]) => `<span${key === current ? "" : ' class="ev-desc-other" aria-hidden="true"'}>${esc(text)}</span>`).join("");
}

// --- the folder ------------------------------------------------------------------------------

async function showChooser() {
    qs("ev-chooser").hidden = false;
    qs("ev-step").hidden = true;
    qs("ev-title").textContent = "Pick keepers";
    renderDesc("folder");
    renderNext(null);
    renderKeepAll();
    try { ev.folders = (await api("/api/event/folders")).folders; } catch (e) { flash(e.message); }
    renderFolderList();
    qs("ev-folder-filter").focus();
}

function folderMeta(f) {
    return `${plural(f.photos, "photo")}${f.first ? ` · ${day(f.first)}${day(f.last) !== day(f.first) ? ` – ${day(f.last)}` : ""}` : ""}`;
}

// "picked" = every photo has a keep/delete mark (as in the Finish step); nothing when none has.
function folderStatus(f) {
    if (!f.decided || !f.photos) return "";
    return f.decided >= f.photos ? '<span class="ev-folder-done">picked</span>'
        : `<span class="ev-folder-part">partly picked (${f.decided.toLocaleString()} of ${f.photos.toLocaleString()} decided)</span>`;
}

function renderFolderList() {
    const wanted = qs("ev-folder-filter").value.trim().toLowerCase();
    const matching = ev.folders.filter((f) => !wanted || f.path.toLowerCase().includes(wanted));
    document.querySelectorAll("[data-folder-view]").forEach((b) => b.classList.toggle("active", b.dataset.folderView === ev.folderView));
    const box = qs("ev-folder-list");
    box.classList.toggle("ev-folder-years", ev.folderView === "list");
    if (!matching.length) { box.innerHTML = '<p class="tr-empty">No folder matches.</p>'; return; }
    if (ev.folderView === "list") { box.innerHTML = folderYearsHtml(matching, !!wanted); return; }
    box.innerHTML = matching.slice(0, 200).map((f) => `
        <button class="ev-folder" data-folder="${esc(f.path)}">
            <span class="ev-folder-head"><span class="ev-folder-name">${esc(shortPath(f.path))}</span>${folderStatus(f)}</span>
            <span class="ev-folder-meta">${folderMeta(f)}</span>
            <span class="ev-folder-path">${esc(f.path)}</span>
        </button>`).join("")
        + (matching.length > 200 ? `<p class="tr-empty">${(matching.length - 200).toLocaleString()} more: narrow the filter, or switch to the list by year.</p>` : "");
}

// List by year, newest first; a year is the year of a folder's first photo. The newest year is
// open at the start, a filter opens every year that has a match.
function folderYearsHtml(folders, filtering) {
    const years = new Map();
    for (const f of folders) {
        const y = f.first ? String(new Date(f.first).getFullYear()) : "Undated";
        if (!years.has(y)) years.set(y, []);
        years.get(y).push(f);
    }
    const order = [...years.keys()].sort((a, b) => (a === "Undated") - (b === "Undated") || b.localeCompare(a));
    if (!ev.openYears.size && order.length) ev.openYears.add(order[0]);
    return order.map((y) => {
        const list = years.get(y).sort((a, b) => (a.first || "").localeCompare(b.first || "") || a.path.localeCompare(b.path));
        const photos = list.reduce((n, f) => n + f.photos, 0);
        return `<details class="ev-year" data-year="${esc(y)}"${filtering || ev.openYears.has(y) ? " open" : ""}>
            <summary><span class="ev-year-name">${esc(y)}</span><span class="ev-folder-meta">${plural(list.length, "folder")} · ${plural(photos, "photo")}</span></summary>
            ${list.map((f) => `<button class="ev-folder-row" data-folder="${esc(f.path)}" title="${esc(f.path)}">
                <span class="ev-folder-name">${esc(shortPath(f.path))}</span>
                <span class="ev-folder-meta">${folderMeta(f)}</span>
                ${folderStatus(f) || "<span></span>"}
            </button>`).join("")}
        </details>`;
    }).join("");
}

async function chooseInFinder() {
    try {
        const { path } = await post("/api/folders/choose", { start: ev.folder });
        if (path) setFolder(path, "catalogue");
    } catch (e) { flash(e.message); }
}

function setFolder(path, step) {
    ev.folder = path;
    savePref("folder", path);
    ev.moments = [];
    Object.assign(f2, { photos: [], total: 0, measured: 0, listed: [], next: [], ticks: new Map(), cursor: 0, hover: null, limit: BLUR_PAGE, history: [] });
    Object.assign(f3, { groups: [], unknown: [], who: [], view: null, ticked: new Set(), cursor: 0, hover: null, done: new Set(), answered: new Set(), history: [], count: 0, lookalike: null, later: new Set(), small: [], showSmall: false });
    qs("ev-chooser").hidden = true;
    selectStep(step || "catalogue", true);
}

// --- status -----------------------------------------------------------------------------------

async function loadStatus() {
    const folder = ev.folder;
    if (!folder) return;
    let status;
    try { status = await api(`/api/event/status?folder=${encodeURIComponent(folder)}`); } catch (e) { flash(e.message); return; }
    if (folder !== ev.folder) return; // another folder was picked meanwhile
    ev.status = status;
    ev.statusFolder = folder;
    renderNav();
    const running = ev.status.jobs.scan.status === "RUNNING" || CHECK_JOBS.some((j) => ev.status.jobs[j].state === "RUNNING");
    if (running) pollStatus();
}

async function pollStatus() {
    if (ev.polling) return;
    ev.polling = true;
    try {
        while (true) {
            await new Promise((r) => setTimeout(r, 1500));
            const before = ev.status;
            const folder = ev.folder;
            const status = await api(`/api/event/status?folder=${encodeURIComponent(folder)}`);
            if (folder !== ev.folder) continue;
            ev.status = status;
            ev.statusFolder = folder;
            renderNav();
            if (ev.step === "catalogue" || ev.step === "checks" || ev.step === "finish") renderStep();
            const jobs = ev.status.jobs;
            if (ev.step === "blur") {
                if (before && before.jobs.edge_blur.state === "RUNNING" && jobs.edge_blur.state !== "RUNNING") loadBlur().then(loadStatus);
                else renderBlurJob();
            }
            const running = jobs.scan.status === "RUNNING" || CHECK_JOBS.some((j) => jobs[j].state === "RUNNING");
            if (!running) {
                if (before && before.jobs.faces.state === "RUNNING" && ev.step === "people") loadFaces();
                break;
            }
        }
    } catch (e) {
        /* tried again on the next step change */
    } finally {
        ev.polling = false;
    }
}

// On the last step and in the folder list there is nothing to go on to: the slot stays empty.
function renderNext(step) {
    const next = NEXT_STEPS[step];
    const button = qs("ev-next");
    button.hidden = !next;
    if (!next) return;
    button.dataset.goto = next[0];
    button.textContent = next[1];
    button.disabled = step === "catalogue" && !(ev.status && ev.status.photos);
}

function undecidedCount(s) { return s.photos - s.marked_delete - s.marked_keep; }

// Next to the folder's name, for a folder that was gone through before: keep the rest without
// the steps. Finish has its own buttons. Only catalogued photos count: nothing to keep, no button.
function renderKeepAll() {
    const known = !qs("ev-step").hidden && ev.step !== "finish" && ev.statusFolder === ev.folder && ev.status;
    const undecided = known ? undecidedCount(ev.status) : 0;
    const kept = known ? ev.kept.get(ev.folder) : null;
    qs("ev-keep-all").hidden = !undecided;
    qs("ev-keep-all").textContent = `Keep all ${undecided.toLocaleString()} undecided`;
    qs("ev-keep-all-back").hidden = !kept;
    qs("ev-keep-all-back").textContent = kept ? `Take back (${kept.length.toLocaleString()})` : "";
}

function renderNav() {
    const s = ev.status;
    if (!s) return;
    if (!qs("ev-step").hidden) renderNext(ev.step);
    renderKeepAll();
    const sub = {
        catalogue: s.photos ? `${plural(s.photos, "photo")}` : "not catalogued yet",
        blur: !s.analyzed ? "" : s.edge_blur.measured < s.edge_blur.total ? `${(s.edge_blur.total - s.edge_blur.measured).toLocaleString()} to measure` : s.marked_delete ? `${s.marked_delete.toLocaleString()} marked` : "",
        checks: s.analyzed ? checksSummary(s) : "",
        people: s.faces.checked ? `${plural(s.faces.to_answer, "face")} to name` : "",
        moments: s.photos ? `${(s.photos - s.marked_delete - s.marked_keep).toLocaleString()} without a decision` : "",
        finish: !s.photos ? "" : s.photos === s.marked_delete + s.marked_keep ? "picked ✓" : s.marked_delete ? `${s.marked_delete} to delete` : "",
    };
    for (const [step, text] of Object.entries(sub)) document.querySelector(`[data-sub="${step}"]`).textContent = text;
}

function checksSummary(s) {
    const done = [s.rotation, s.blur, s.faces].filter((c) => c.ready && c.checked >= (c.total ?? s.pictures)).length;
    const ready = [s.rotation, s.blur, s.faces].filter((c) => c.ready).length;
    return `${done} of ${ready} done`;
}

// --- steps ------------------------------------------------------------------------------------

async function selectStep(step, force = false) {
    if (!ev.folder) { showChooser(); return; }
    if (ev.step === step && !force && !qs("ev-step").hidden) return;
    closeView();
    ev.step = step;
    savePref("step", step);
    document.querySelectorAll("[data-step]").forEach((b) => b.classList.toggle("active", b.dataset.step === step));
    qs("ev-chooser").hidden = true;
    qs("ev-step").hidden = false;
    qs("ev-title").textContent = STEPS[step].title; // the folder is named by the button next to it
    qs("ev-folder-btn").textContent = `${shortPath(ev.folder)} ▾`;
    renderDesc(step);
    renderNext(step);
    renderKeepAll();
    qs("ev-keys").innerHTML = sb.keys.legend(STEPS[step].keys || []); // js/keymap.js: the user's keys
    qs("ev-step").innerHTML = '<p class="tr-empty">Loading…</p>';
    await loadStatus();
    if (step === "blur") await loadBlur();
    else if (step === "people") await loadFaces();
    else if (step === "moments") await loadMoments();
    else renderStep();
}

function renderStep() {
    if (ev.step === "catalogue") renderCatalogue();
    else if (ev.step === "checks") renderChecks();
    else if (ev.step === "finish") renderFinish();
}

function tile(label, value, note = "") {
    return `<div class="tr-tile"><div class="tr-tile-label">${label}</div><div class="tr-tile-value">${value}</div>${note ? `<div class="tr-tile-note">${note}</div>` : ""}</div>`;
}

function renderCatalogue() {
    const s = ev.status;
    if (!s) return;
    const scan = s.jobs.scan;
    const scanning = scan.status === "RUNNING" && scan.root_path && (ev.folder === scan.root_path || ev.folder.startsWith(`${scan.root_path}/`) || scan.root_path.startsWith(`${ev.folder}/`));
    qs("ev-step").innerHTML = `
        <div class="tr-stats">
            ${tile("Photos catalogued", s.photos.toLocaleString(), s.errors ? `${plural(s.errors, "file")} couldn't be read` : "")}
            ${tile("Without a capture date", s.without_date.toLocaleString(), s.without_date ? "placed by their file date" : "")}
            ${tile("In the library", s.in_library ? "Yes" : "Not yet", s.in_library ? "" : "cataloguing adds the folder")}
        </div>
        <div class="ev-actions">
            ${scanning
                ? `<div class="ev-progress"><div class="ev-bar"><span style="width:${scan.total_discovered ? Math.round(100 * scan.total_processed / scan.total_discovered) : 0}%"></span></div>
                   Cataloguing… ${scan.total_processed.toLocaleString()} of ${scan.total_discovered.toLocaleString()}${scan.current_file ? ` · ${esc(scan.current_file.split("/").pop())}` : ""}</div>`
                : `<button class="btn btn-primary" data-action="catalogue" ${s.exists ? "" : "disabled"}>${s.photos ? "Catalogue again" : "Catalogue this folder"}</button>
                   ${s.exists ? "" : '<span class="ev-note">The folder isn\'t reachable (drive not connected?).</span>'}`}
        </div>`;
}

function checkRow(name, label, c, s, extra) {
    const job = s.jobs[name];
    const total = c.total ?? s.pictures;
    const state = c.off ? "Turned off" : !c.ready ? "Not set up" : job.state === "RUNNING"
        ? `Running · ${esc(job.phase || "")}${job.total ? ` ${job.processed.toLocaleString()} / ${job.total.toLocaleString()}` : ""}`
        : c.checked >= total ? "Done" : `${(total - c.checked).toLocaleString()} still to check`;
    return `<tr><td>${label}</td><td>${c.ready ? `${c.checked.toLocaleString()} / ${total.toLocaleString()}` : "–"}</td><td>${state}</td><td>${c.ready ? extra : ""}</td></tr>`;
}

function renderChecks() {
    const s = ev.status;
    if (!s) return;
    const anyToDo = [s.rotation, s.blur, s.faces].some((c) => c.ready && c.checked < (c.total ?? s.pictures));
    const running = ["rotation", "blur", "faces"].some((j) => s.jobs[j].state === "RUNNING") || s.jobs.scan.status === "RUNNING";
    qs("ev-step").innerHTML = s.analyzed ? `
        <table class="tr-version-table ev-checks">
            <tr><th>Check</th><th>Photos checked</th><th>State</th><th>Found</th></tr>
            ${checkRow("rotation", "Rotation", s.rotation, s, `${plural(s.rotation.needs_rotation, "photo")} to turn`)}
            ${checkRow("blur", "Trained blur check", s.blur, s, `${plural(s.blur.bad_blur, "photo")} with bad blur`)}
            ${checkRow("faces", "Faces", s.faces, s, `${plural(s.faces.faces, "face")}: ${s.faces.named} named, ${s.faces.suggested} suggested, ${s.faces.unnamed} without a name`)}
        </table>
        <div class="ev-actions">
            <button class="btn ${anyToDo ? "btn-primary" : ""}" data-action="checks" ${running || !anyToDo ? "disabled" : ""}>${running ? "Checking…" : anyToDo ? "Run the checks" : "All checked"}</button>
            ${[s.rotation, s.blur, s.faces].some((c) => !c.ready && !c.off) ? '<span class="ev-note">Set up a missing check on the photos page (Check rotation, Check blur, People).</span>' : ""}
        </div>` : '<p class="tr-empty">Catalogue the folder first.</p>';
}

function renderFinish() {
    const s = ev.status;
    if (!s) return;
    const open = `/?folder=${encodeURIComponent(ev.folder)}&mark=DELETE`;
    const undecided = undecidedCount(s);
    const kept = ev.kept.get(ev.folder);
    qs("ev-step").innerHTML = `
        <div class="tr-stats">
            ${tile("Without a decision", undecided.toLocaleString(), undecided ? "the event counts as picked once every photo has one" : "this event is picked")}
            ${tile("Marked for deletion", s.marked_delete.toLocaleString())}
            ${tile("Marked keep", s.marked_keep.toLocaleString())}
            ${tile("Faces still without a name", s.faces.to_answer.toLocaleString())}
            ${tile("Photos to turn", s.rotation.needs_rotation.toLocaleString())}
        </div>
        <div class="ev-actions ev-finish-actions">
            ${undecided ? `<button class="btn btn-primary ev-finish-main" data-keep-undecided title="Everything you didn't mark for deletion stays">Keep the ${plural(undecided, "undecided photo")}: event done</button>`
            : kept ? `<button class="btn ev-finish-main" data-take-back-kept>Take back (${kept.length.toLocaleString()})</button>`
            : '<button class="btn ev-finish-main" disabled>Every photo has a decision</button>'}
            <a class="btn ${undecided ? "" : "btn-primary"}" href="${open}" ${s.marked_delete ? "" : 'aria-disabled="true"'}>Review the ${plural(s.marked_delete, "marked photo")} on the photos page</a>
            <a class="btn" href="/?folder=${encodeURIComponent(ev.folder)}">Open the folder</a>
            ${undecided && kept ? `<button class="btn" data-take-back-kept>Take back (${kept.length.toLocaleString()})</button>` : ""}
        </div>`;
}

// --- 2: sorting out blur ------------------------------------------------------------------------
//
// The sliders work on values the page already has, so the list follows them at once. What
// passes a threshold starts ticked, like suggestions in People: untick what's fine, then
// mark the rest. A photo you judged sharp or soft, or marked keep, is never listed.

const BLUR_DEFAULTS = { blur: 2.4, shake: 2.7, trained: 0.8 }; // about the worst 3.5% of the library
const BLUR_PAGE = 300;
const BLUR_NEXT = 12; // the photos just past the line, to see what lowering it would add

const f2 = {
    photos: [], total: 0, measured: 0, mode: loadPref("blurMode", "edge"),
    blur: loadPref("blurPx", BLUR_DEFAULTS.blur), shake: loadPref("shakePx", BLUR_DEFAULTS.shake), trained: loadPref("blurTrained", BLUR_DEFAULTS.trained),
    ticks: new Map(), // what the user changed; everything else follows the sliders
    cursor: 0, hover: null, hoverTimer: null, limit: BLUR_PAGE, history: [], started: new Set(), frame: null, listed: [], next: [],
};

async function loadBlur() {
    try {
        Object.assign(f2, await api(`/api/event/blur?folder=${encodeURIComponent(ev.folder)}`));
    } catch (e) { flash(e.message); return; }
    if (f2.measured < f2.total && !edgeJobRunning() && !f2.started.has(ev.folder)) {
        f2.started.add(ev.folder); // once: what can't be read now won't be readable a moment later
        await measureEdges();
    }
    renderBlur();
}

function edgeJobRunning() { return !!ev.status && ev.status.jobs.edge_blur.state === "RUNNING"; }

async function measureEdges() {
    try {
        await post("/api/event/blur/measure", { folder: ev.folder });
        await loadStatus();
    } catch (e) { flash(e.message); }
}

function leftOut(p) { return p.review_mark === "KEEP" || p.verdict === "SHARP" || p.verdict === "SOFT"; }

// 1 and up: past the line. Comparable across the two sliders, so both can share one order.
function severity(p) {
    if (f2.mode === "trained") return (p.trained || 0) / f2.trained;
    return Math.max((p.blur_px || 0) / f2.blur, (p.shake_px || 0) / f2.shake);
}

function isFlagged(p) { return !leftOut(p) && (p.verdict === "BAD" || severity(p) >= 1); }
function isMarked(p) { return p.review_mark === "DELETE"; }
function isTicked(p) { return !isMarked(p) && (f2.ticks.has(p.id) ? f2.ticks.get(p.id) : isFlagged(p)); }

function sortBlurList() {
    const worstFirst = (a, b) => severity(b) - severity(a);
    const listed = (p) => isMarked(p) || isFlagged(p) || f2.ticks.get(p.id) === true;
    f2.listed = f2.photos.filter(listed).sort(worstFirst);
    f2.next = f2.photos.filter((p) => !listed(p) && !leftOut(p)).sort(worstFirst).slice(0, BLUR_NEXT);
}

function shownBlurPhotos() { return [...f2.listed.slice(0, f2.limit), ...f2.next]; }

function sliderRow(id, label, min, max, step, value, title, shown) {
    return `<label class="tr-control" title="${title}">${label}
        <input type="range" id="${id}" min="${min}" max="${max}" step="${step}" value="${value}">
        <strong id="${id}-value" class="ev-blur-value">${shown}</strong></label>`;
}

function renderBlur() {
    if (ev.step !== "blur") return;
    if (!f2.total) {
        qs("ev-step").innerHTML = '<p class="tr-empty">Catalogue the folder first.</p>';
        return;
    }
    const sliders = f2.mode === "trained"
        ? sliderRow("ev-blur-trained", "Likely blurred from", 0.5, 0.99, 0.01, f2.trained, "How sure the trained check has to be", pct(f2.trained))
        : sliderRow("ev-blur-px", "Blur", 1.8, 4, 0.01, f2.blur, "Flag a photo when even its crispest edges are at least this wide", `${f2.blur.toFixed(2)} px`)
          + sliderRow("ev-shake-px", "Shake", 2, 4, 0.01, f2.shake, "Flag a photo when its edges in the worst direction are at least this wide", `${f2.shake.toFixed(2)} px`);
    qs("ev-step").innerHTML = `
        <div class="tr-controls ev-blur-controls">
            <label class="tr-control">Check
                <select id="ev-blur-mode">
                    <option value="edge" ${f2.mode === "edge" ? "selected" : ""}>Edge check</option>
                    <option value="trained" ${f2.mode === "trained" ? "selected" : ""}>Trained check (back-up)</option>
                </select></label>
            ${sliders}
            <button class="link-btn" data-blur-do="defaults">Defaults</button>
        </div>
        <div id="ev-blur-count" class="ev-blur-count"></div>
        <div id="ev-blur-job"></div>
        <section class="ev-faces">
            <div id="ev-blur-list" class="ev-faces-main"></div>
            <aside class="ev-faces-side">
                <button class="btn btn-primary tr-answer" id="ev-blur-mark" data-blur-do="mark"></button>
                <button class="btn" data-blur-do="undo">Take back ${sb.keys.kbd("event.undo")}</button>
                <div id="ev-blur-preview" class="ev-face-preview"></div>
                <div class="ev-detail-meta">Marked photos are only marked: they skip the face search, People and Moments. Deleting stays on the photos page.</div>
            </aside>
        </section>`;
    renderBlurJob();
    updateBlurResults();
}

function renderBlurJob() {
    const box = qs("ev-blur-job");
    if (!box) return;
    const job = ev.status && ev.status.jobs.edge_blur;
    const left = f2.total - f2.measured;
    if (job && job.state === "RUNNING") {
        box.innerHTML = `<div class="ev-progress"><div class="ev-bar"><span style="width:${job.total ? Math.round(100 * job.processed / job.total) : 0}%"></span></div>
            Measuring edges… ${job.processed.toLocaleString()} of ${job.total.toLocaleString()}</div>`;
    } else if (left > 0) {
        box.innerHTML = `<span class="ev-note">${plural(left, "photo")} not measured yet${job && job.state === "ERROR" ? `: ${esc(job.message)}` : " (drive not connected?)"}.</span>
            <button class="link-btn" data-blur-do="measure">Try again</button>`;
    } else box.innerHTML = "";
}

function blurTile(p, kind) {
    const label = f2.mode === "trained"
        ? (p.trained === null ? "not checked" : pct(p.trained))
        : (!p.measured ? "–" : p.blur_px === null ? "can't tell" : `${p.blur_px.toFixed(1)} · ${p.shake_px === null ? "–" : p.shake_px.toFixed(1)}`);
    return `<button class="ev-face ev-blur-tile${kind === "next" ? " ev-blur-next" : ""}" data-blur-tile="${p.id}" title="${esc(p.filename)}">
        <img src="${p.thumbnail_url}" alt="" loading="lazy"><span class="ev-face-score">${label}</span></button>`;
}

// The list follows the sliders; rebuilt at most once per frame while dragging.
function updateBlurResults() {
    f2.frame = null;
    const list = qs("ev-blur-list");
    if (!list) return;
    const atCursor = shownBlurPhotos()[f2.cursor];
    sortBlurList();
    const more = f2.listed.length - f2.limit;
    list.innerHTML = `
        <div class="ev-face-head">${f2.mode === "trained" ? "Most likely blurred first" : "Blurriest first; the numbers are blur · shake in pixels"} — untick the ones that are fine
            <button class="link-btn" data-blur-do="tick-all">Tick all</button> <button class="link-btn" data-blur-do="untick-all">Untick all</button></div>
        ${f2.listed.length ? `<div class="ev-blur-grid">${f2.listed.slice(0, f2.limit).map((p) => blurTile(p, "listed")).join("")}</div>` : '<p class="tr-empty">Nothing past these thresholds in this event.</p>'}
        ${more > 0 ? `<button class="btn" data-blur-do="more">Show ${Math.min(more, BLUR_PAGE).toLocaleString()} more of ${more.toLocaleString()}</button>` : ""}
        ${f2.next.length ? `<div class="ev-face-head">Next in line, just below the thresholds</div>
            <div class="ev-blur-grid">${f2.next.map((p) => blurTile(p, "next")).join("")}</div>` : ""}`;
    // The highlight stays on its photo while the order changes.
    const found = atCursor ? shownBlurPhotos().indexOf(atCursor) : -1;
    f2.cursor = found >= 0 ? found : Math.max(0, Math.min(f2.cursor, shownBlurPhotos().length - 1));
    updateBlurTiles();
}

function scheduleBlurResults() {
    if (!f2.frame) f2.frame = requestAnimationFrame(updateBlurResults);
}

// Ticks and the highlight change in place, so the page doesn't jump while clicking through.
function updateBlurTiles() {
    const shown = shownBlurPhotos();
    const byId = new Map(shown.map((p) => [p.id, p]));
    const current = shown[f2.cursor];
    document.querySelectorAll("[data-blur-tile]").forEach((el) => {
        const p = byId.get(Number(el.dataset.blurTile));
        if (!p) return;
        el.classList.toggle("ticked", isTicked(p));
        el.classList.toggle("crossed", isMarked(p));
        el.classList.toggle("cursor", p === current);
    });
    renderBlurPreview(f2.hover || current);
    const ticked = f2.photos.filter(isTicked).length;
    const button = qs("ev-blur-mark");
    if (button) {
        button.innerHTML = ticked ? `${sb.keys.kbd("event.markTicked")} Mark ${plural(ticked, "photo")} for deletion` : "Nothing ticked";
        button.disabled = !ticked;
    }
    const box = qs("ev-blur-count");
    if (!box) return;
    const open = f2.photos.filter((p) => !leftOut(p) && !isMarked(p));
    const flagged = open.filter(isFlagged).length;
    const parts = [`<b>${flagged.toLocaleString()}</b> of ${plural(f2.total, "photo")} past the thresholds`];
    if (f2.mode === "edge") {
        parts.push(`${open.filter((p) => (p.blur_px || 0) >= f2.blur).length.toLocaleString()} by blur`, `${open.filter((p) => (p.shake_px || 0) >= f2.shake).length.toLocaleString()} by shake`);
        const unknown = f2.photos.filter((p) => p.measured && p.blur_px === null).length;
        if (unknown) parts.push(`${unknown.toLocaleString()} can't be told (too flat or dark)`);
    } else {
        const unchecked = f2.photos.filter((p) => p.trained === null).length;
        if (unchecked) parts.push(`${unchecked.toLocaleString()} not checked by it yet (Check blur in step 3)`);
    }
    const marked = f2.photos.filter(isMarked).length;
    if (marked) parts.push(`${marked.toLocaleString()} marked for deletion`);
    const out = f2.photos.filter(leftOut).length;
    if (out) parts.push(`${out.toLocaleString()} left out: you judged them sharp or soft, or marked them keep`);
    box.innerHTML = parts.join(" · ");
}

function renderBlurPreview(p) {
    const box = qs("ev-blur-preview");
    if (!box) return;
    if (!p) { box.innerHTML = ""; return; }
    const trained = p.trained === null ? "not checked" : pct(p.trained);
    const edge = !p.measured ? "not measured yet" : p.blur_px === null ? "can't tell" : `blur ${p.blur_px.toFixed(2)} px · shake ${p.shake_px === null ? "–" : `${p.shake_px.toFixed(2)} px`}`;
    box.innerHTML = `<img class="ev-blur-large" src="${p.preview_url}" alt="" data-blur-do="view" title="${esc(sb.keys.fill("Large view ({event.view})"))}" data-key-title="Large view ({event.view})">
        <div class="ev-detail-name">${esc(p.filename)}</div>
        <div class="ev-detail-meta">${edge}<br>trained check: ${trained}${p.taken ? `<br>${day(p.taken)} ${time(p.taken)}` : ""}</div>`;
}

function setBlurMode(mode) {
    f2.mode = mode;
    savePref("blurMode", mode);
    f2.ticks.clear();
    f2.limit = BLUR_PAGE;
    renderBlur();
}

function onBlurSlider(input) {
    const value = Number(input.value);
    if (input.id === "ev-blur-px") { f2.blur = value; savePref("blurPx", value); qs(`${input.id}-value`).textContent = `${value.toFixed(2)} px`; }
    else if (input.id === "ev-shake-px") { f2.shake = value; savePref("shakePx", value); qs(`${input.id}-value`).textContent = `${value.toFixed(2)} px`; }
    else { f2.trained = value; savePref("blurTrained", value); qs(`${input.id}-value`).textContent = pct(value); }
    scheduleBlurResults();
}

function resetBlurSliders() {
    Object.assign(f2, BLUR_DEFAULTS);
    savePref("blurPx", f2.blur);
    savePref("shakePx", f2.shake);
    savePref("blurTrained", f2.trained);
    renderBlur();
}

async function clickBlurTile(id) {
    const shown = shownBlurPhotos();
    const at = shown.findIndex((p) => p.id === id);
    if (at < 0) return;
    f2.cursor = at;
    const p = shown[at];
    if (!isMarked(p)) { f2.ticks.set(id, !isTicked(p)); updateBlurTiles(); return; }
    try { // a cross takes the mark back
        await post("/api/event/clear-marks", { photo_ids: [id] });
        p.review_mark = null;
        f2.ticks.set(id, false);
        updateBlurTiles();
        loadStatus();
    } catch (e) { flash(e.message); }
}

function tickAllBlur(on) {
    f2.listed.filter((p) => !isMarked(p)).forEach((p) => f2.ticks.set(p.id, on));
    updateBlurTiles();
}

async function markTickedBlur() {
    const ticked = f2.photos.filter(isTicked);
    if (!ticked.length) return;
    try {
        const { photo_ids: ids } = await post("/api/event/blur/mark", { photo_ids: ticked.map((p) => p.id) });
        const marked = new Set(ids);
        ticked.forEach((p) => { if (marked.has(p.id)) p.review_mark = "DELETE"; });
        f2.history.push(ids);
        flash(`${plural(ids.length, "photo")} marked for deletion. Z takes it back.`);
        updateBlurResults();
        loadStatus();
    } catch (e) { flash(e.message); }
}

async function undoBlurMarks() {
    const ids = f2.history.pop();
    if (!ids) { flash("Nothing to take back"); return; }
    try {
        await post("/api/event/clear-marks", { photo_ids: ids });
        const back = new Set(ids);
        f2.photos.forEach((p) => { if (back.has(p.id)) p.review_mark = null; });
        flash("Taken back");
        updateBlurResults();
        loadStatus();
    } catch (e) { flash(e.message); }
}

function moveBlurCursor(delta) {
    const shown = shownBlurPhotos();
    if (!shown.length) return;
    f2.cursor = Math.max(0, Math.min(shown.length - 1, f2.cursor + delta));
    f2.hover = null;
    updateBlurTiles();
    const el = document.querySelector("[data-blur-tile].cursor");
    if (el) el.scrollIntoView({ block: "nearest" });
    if (ev.viewOpen) openBlurView();
}

function openBlurView() {
    const p = f2.hover || shownBlurPhotos()[f2.cursor];
    if (!p) return;
    ev.viewOpen = true;
    qs("ev-view-img").src = p.preview_url;
    qs("ev-view-caption").textContent = `${p.filename}${p.blur_px === null ? "" : ` · blur ${p.blur_px.toFixed(2)} px`}${p.shake_px === null ? "" : ` · shake ${p.shake_px.toFixed(2)} px`}${isTicked(p) ? " · ticked" : ""}${isMarked(p) ? " · marked for deletion" : ""}`;
    qs("ev-view").hidden = false;
}

function blurKey(e, key) {
    const current = shownBlurPhotos()[f2.cursor];
    const k = sb.keys; // js/keymap.js: the user's keys
    const action = keyAction([
        [key === "ArrowLeft", () => moveBlurCursor(-1)], [key === "ArrowRight", () => moveBlurCursor(1)],
        [k.is("event.tick", e), () => { if (current) clickBlurTile(current.id); }],
        [k.is("event.markTicked", e), () => markTickedBlur()], [k.is("event.undo", e), () => undoBlurMarks()],
        [k.is("event.view", e), () => (ev.viewOpen ? closeView() : openBlurView())],
        [key === "Escape", () => closeView()],
    ]);
    if (action) { e.preventDefault(); action(); }
}

// The first action whose key was pressed.
function keyAction(pairs) { const hit = pairs.find(([pressed]) => pressed); return hit ? hit[1] : null; }

function blurAction(what) {
    if (what === "mark") markTickedBlur();
    else if (what === "undo") undoBlurMarks();
    else if (what === "defaults") resetBlurSliders();
    else if (what === "measure") measureEdges().then(loadBlur);
    else if (what === "tick-all") tickAllBlur(true);
    else if (what === "untick-all") tickAllBlur(false);
    else if (what === "more") { f2.limit += BLUR_PAGE; updateBlurResults(); }
    else if (what === "view") openBlurView();
}

// --- 4: people -------------------------------------------------------------------------------
//
// One screen per person with everything suggested for them, like People on the photos
// page; then the unknown faces, to name, mark "not a face" or "stranger".

const f3 = {
    groups: [], unknown: [], who: [], view: null, ticked: new Set(), cursor: 0, hover: null,
    done: new Set(), answered: new Set(), history: [], count: 0, busy: false, allPeople: null,
    lookalike: null, // the unknown screen: a look-alike number, or "once"
    screen: "", // what's shown: a person, a look-alike group, "once" or "all"
    later: new Set(), // faces put off: their groups come last
    small: [], showSmall: false, // unknown faces too small or blurred to compare: their ids, and whether they are listed
};

async function loadFaces(showSmall = f3.showSmall) {
    try {
        const data = await api(`/api/event/faces?folder=${encodeURIComponent(ev.folder)}${showSmall ? "&show_small=true" : ""}`);
        f3.showSmall = showSmall;
        const open = (i) => !f3.answered.has(i.id);
        f3.groups = data.groups.map((g) => ({ ...g, suggested: g.suggested.filter(open), maybe: g.maybe.filter(open) }))
            .filter((g) => g.suggested.length || g.maybe.length);
        f3.unknown = data.unknown.filter(open);
        f3.small = data.small;
        f3.who = data.people;
        if (!f3.allPeople) f3.allPeople = (await api("/api/faces/people")).people;
    } catch (e) { flash(e.message); }
    chooseFaceView();
    renderPeople();
}

function currentGroup() { return f3.groups.find((g) => g.person.id === f3.view) || null; }

// The unknown faces, and the "maybe"s of people already answered: nobody said who those are yet.
function unknownFaces() {
    const left = f3.groups.filter((g) => f3.done.has(g.person.id)).flatMap((g) => g.maybe);
    return [...f3.unknown, ...left].sort((a, b) => (a.taken || "").localeCompare(b.taken || ""));
}

function peopleToDo() { return f3.groups.filter((g) => !f3.done.has(g.person.id) && (g.suggested.length || g.maybe.length)); }

// Faces of probably the same person (by the server's "lookalike" number), biggest group
// first, those put off last; faces seen only once together at the very end.
function lookalikeGroups() {
    const by = new Map();
    const once = [];
    for (const face of unknownFaces()) {
        if (face.lookalike === undefined) { once.push(face); continue; }
        if (!by.has(face.lookalike)) by.set(face.lookalike, []);
        by.get(face.lookalike).push(face);
    }
    const groups = [];
    for (const [key, faces] of by) {
        if (faces.length > 1) groups.push({ key, faces });
        else once.push(faces[0]);
    }
    const putOff = (g) => (g.faces.some((i) => f3.later.has(i.id)) ? 1 : 0);
    groups.sort((a, b) => putOff(a) - putOff(b) || b.faces.length - a.faces.length || (a.faces[0].taken || "").localeCompare(b.faces[0].taken || ""));
    if (once.length) groups.push({ key: "once", faces: once.sort((a, b) => (a.taken || "").localeCompare(b.taken || "")) });
    return groups;
}

// "all": every unknown face on one screen, look-alikes next to each other.
function allUnknownScreen() {
    return { key: "all", faces: lookalikeGroups().flatMap((g) => g.faces) };
}

function currentLookalike() {
    if (f3.lookalike === "all") return unknownFaces().length ? allUnknownScreen() : null;
    return lookalikeGroups().find((g) => g.key === f3.lookalike) || null;
}

function chooseFaceView() {
    if (f3.view === "unknown" && unknownFaces().length) {
        // Look-alike numbers change with every reload: on from the top of the list.
        f3.lookalike = f3.lookalike === "once" || f3.lookalike === "all" ? f3.lookalike : null;
        setLookalike();
        return;
    }
    if (f3.view !== "unknown" && peopleToDo().some((g) => g.person.id === f3.view)) { setFaceView(f3.view); return; }
    const next = peopleToDo()[0];
    setFaceView(next ? next.person.id : "unknown");
}

function setFaceView(view) {
    f3.view = view;
    f3.cursor = 0;
    f3.hover = null;
    const group = currentGroup();
    if (group) f3.ticked = new Set(group.suggested.map((i) => i.id)); // suggestions start ticked, "maybe"s don't
    else { f3.lookalike = null; setLookalike(); }
}

// A look-alike group starts ticked: they're probably one person. Seen once: nothing is.
function setLookalike(key) {
    const groups = lookalikeGroups();
    const all = key === "all" || (key === undefined && f3.lookalike === "all");
    const group = all ? allUnknownScreen() : groups.find((g) => g.key === key) || groups.find((g) => g.key === f3.lookalike) || groups[0] || null;
    f3.lookalike = group ? group.key : null;
    f3.cursor = 0;
    f3.hover = null;
    f3.ticked = new Set(group && group.key !== "once" ? group.faces.map((i) => i.id) : []);
}

function moveLookalike(delta) {
    const groups = lookalikeGroups();
    const at = groups.findIndex((g) => g.key === f3.lookalike);
    const next = groups[Math.max(0, Math.min(groups.length - 1, at + delta))];
    if (next) { setLookalike(next.key); renderPeople(); }
}

function screenFaces() {
    const group = currentGroup();
    if (group) return [...group.suggested, ...group.maybe];
    const lookalike = currentLookalike();
    return lookalike ? lookalike.faces : [];
}

function faceTile(item, kind) {
    const score = item.candidates[0] && item.candidates[0].score;
    return `<button class="ev-face" data-face-tile="${item.id}" data-kind="${kind}" title="${esc(item.filename)}">
        <img src="${item.crop_url}" alt="" loading="lazy">
        ${(kind === "suggested" || kind === "maybe") && score ? `<span class="ev-face-score">${pct(score)}</span>` : ""}
    </button>`;
}

// The way to the faces that aren't listed (app/event_cleanup.py faces_to_answer), and back.
function smallFacesLink() {
    const n = f3.small.filter((id) => !f3.answered.has(id)).length;
    return n ? `<button class="link-btn" data-small-faces title="Mostly people in the background: they look like nobody you named">${f3.showSmall ? "Hide" : "Show"} ${plural(n, "small or blurred face")}</button>` : "";
}

async function toggleSmallFaces() {
    const show = !f3.showSmall;
    if (show && f3.view !== "unknown") setFaceView("unknown"); // where they are
    await loadFaces(show);
}

function renderPeople() {
    const hasFaces = f3.groups.length || f3.unknown.length;
    const who = `<div class="ev-who-line">In this event: ${f3.who.length ? `${f3.who.slice(0, 12).map((p) => `${p.favorite ? "★ " : ""}${esc(p.name)} ${p.photos}`).join(" · ")}${f3.who.length > 12 ? " · …" : ""}` : "nobody named yet"}</div>`;
    if (!hasFaces) {
        qs("ev-keys").innerHTML = "";
        qs("ev-step").innerHTML = `${who}<p class="tr-empty">${ev.status && !ev.status.faces.checked ? "The faces haven't been looked for yet (step 3)." : `Every ${f3.small.some((id) => !f3.answered.has(id)) ? "other " : ""}face in this event has an answer.`} ${smallFacesLink()}</p>
            ${f3.history.length ? `<div class="ev-actions"><button class="btn" data-face-do="undo">Take back ${sb.keys.kbd("event.undo")}</button></div>` : ""}`;
        return;
    }
    const chips = f3.groups.map((g) => `<button class="ev-chip ev-nav-chip${g.person.id === f3.view ? " current" : ""}${f3.done.has(g.person.id) ? " done" : ""}" data-face-view="${g.person.id}">${g.person.favorite ? "★ " : ""}${esc(g.person.name)} <b>${g.suggested.length + g.maybe.length}</b></button>`).join("");
    const unknownCount = unknownFaces().length;
    const nav = `<div class="ev-who ev-who-nav">${chips}<button class="ev-chip ev-nav-chip${f3.view === "unknown" ? " current" : ""}" data-face-view="unknown">Unknown <b>${unknownCount}</b></button>${smallFacesLink()}</div>`;
    qs("ev-step").innerHTML = `${who}${nav}${currentGroup() ? personScreen(currentGroup()) : unknownScreen()}`;
    qs("ev-keys").innerHTML = sb.keys.legend(currentGroup()
        ? [["event.confirm", "Confirm the ticked ones"], ["← →", "Move between faces"], ["event.tick", "Tick / untick"], ["event.later", "Later: on to the next"], ["event.undo", "Take the last answer back"]]
        : [["event.name", "Type a name"], ["1–3", "It's that guess"], ["event.notFace", "Not a face"], ["event.stranger", "Stranger, never ask again"], ["event.later", "Later: the next group"], ["↑ ↓", "Previous / next group"], ["← →", "Move between faces"], ["event.tick", "Tick / untick"], ["event.undo", "Take the last answer back"]]);
    updateFaceTiles();
    const chip = document.querySelector(".ev-nav-chip.current"); // the chips are one row that scrolls
    if (chip && chip.parentElement) chip.parentElement.scrollLeft = Math.max(0, chip.offsetLeft - chip.parentElement.offsetLeft - 40);
    // Another group starts at the top: its answers where the last ones were, its first faces in sight.
    const group = currentLookalike();
    const screen = currentGroup() ? `person ${f3.view}` : !group ? "" : typeof group.key === "string" ? group.key : `group ${group.faces[0].id}`;
    if (screen !== f3.screen) document.querySelector(".training-main").scrollTop = 0;
    f3.screen = screen;
}

// The answers, on top of the faces they are for. Every group has the same three rows of the
// same height -- the question; who it may be; the buttons -- so a button stays where it is
// however many faces and guesses there are. The column beside them has no controls.
function answerBar(question, who, buttons) {
    return `<div class="ev-answer-bar">
            <div class="ev-answer-question">${question}</div>
            <div class="ev-answer-who">${who}</div>
            <div class="ev-answer-buttons">${buttons}
                <button class="btn tr-answer" data-face-do="undo">${sb.keys.kbd("event.undo")} Take back</button></div>
        </div>`;
}

function personScreen(group) {
    const name = esc(group.person.name);
    return `<section class="ev-faces ev-faces-answer">
        <div class="ev-faces-main">
            ${answerBar(
        `<div class="tr-question">Which of these are ${name}?</div><div id="ev-confirm-note" class="ev-detail-meta"></div>`,
        group.references.length ? `<span class="ev-detail-meta">Confirmed:</span>
                <div class="ev-face-refs">${group.references.map((f) => `<img src="${f.crop_url}" alt="">`).join("")}</div>` : "",
        `<button class="btn btn-primary tr-answer" id="ev-confirm" data-face-do="confirm"></button>
                <button class="btn tr-answer" data-face-do="later">${sb.keys.kbd("event.later")} Later</button>`)}
            ${group.suggested.length ? `<div class="ev-face-head">Suggested as ${name} — untick the ones that aren't
                <button class="link-btn" data-tick-all="none">Untick all</button> <button class="link-btn" data-tick-all="all">Tick all</button></div>
                <div class="ev-face-grid">${group.suggested.map((i) => faceTile(i, "suggested")).join("")}</div>` : ""}
            ${group.maybe.length ? `<div class="ev-face-head">Maybe ${name} — tick the ones that are; the others stay open</div>
                <div class="ev-face-grid">${group.maybe.map((i) => faceTile(i, "maybe")).join("")}</div>` : ""}
        </div>
        <aside class="ev-faces-side">
            <div id="ev-face-preview" class="ev-face-preview"></div>
            <div class="tr-progress">${plural(f3.count, "face")} answered here</div>
        </aside>
    </section>`;
}

function unknownScreen() {
    const groups = lookalikeGroups();
    const group = currentLookalike();
    if (!group) return '<p class="tr-empty">No unknown faces left.</p>';
    const once = group.key === "once";
    const all = group.key === "all";
    const lookalikes = groups.filter((g) => g.key !== "once").length;
    const heading = all
        ? `All ${group.faces.length.toLocaleString()} unknown faces, look-alikes next to each other — untick the ones you know; those stay open`
        : once
        ? "Seen only once in this event, in the order the photos were taken — click to select several, or use the buttons for the highlighted one"
        : `Look-alikes ${groups.findIndex((g) => g.key === group.key) + 1} of ${lookalikes}: ${plural(group.faces.length, "face")} that are probably one person — untick any that aren't; those stay open`;
    return `<section class="ev-faces ev-faces-answer">
        <div class="ev-faces-main">
            ${answerBar(
        `<div id="ev-unknown-target" class="tr-question"></div>
            ${all ? "" : `<form id="ev-name-form" class="ev-name-form"><input id="ev-name" list="ev-people-names" placeholder="Type a name (${esc(sb.keys.label("event.name"))})" autocomplete="off" spellcheck="false"><button class="btn" type="submit">Name</button></form>
            <datalist id="ev-people-names">${(f3.allPeople || []).map((p) => `<option value="${esc(p.name)}">`).join("")}</datalist>`}`,
        '<div id="ev-guesses" class="ev-guesses"></div>',
        `<button class="btn tr-answer" data-face-do="not_face">${sb.keys.kbd("event.notFace")} Not a face</button>
                <button class="btn tr-answer" data-face-do="ignore">${sb.keys.kbd("event.stranger")} Stranger — never ask again</button>
                <button class="btn tr-answer" data-face-do="later-group" ${once || all ? "disabled" : ""}>${sb.keys.kbd("event.later")} Later</button>`)}
            <div class="ev-face-head">${heading}
                <button class="link-btn" data-tick-all="all">${once ? "Select all" : "Tick all"}</button> <button class="link-btn" data-tick-all="none">${once ? "Select none" : "Untick all"}</button>
                ${all ? '<button class="link-btn" data-face-do="back-to-groups">Back to the groups</button>'
                    : `<button class="btn btn-small ev-select-all" data-face-do="select-all-unknown">Select all unknown (${unknownFaces().length.toLocaleString()})</button>`}</div>
            <div class="ev-face-grid">${group.faces.map((i) => faceTile(i, once ? "unknown" : "lookalike")).join("")}</div>
        </div>
        <aside class="ev-faces-side">
            <div id="ev-face-preview" class="ev-face-preview"></div>
            <div class="tr-progress">${plural(f3.count, "face")} answered here · ${plural(unknownFaces().length, "unknown face")} left: ${plural(lookalikes, "group")}${groups.some((g) => g.key === "once") ? " + seen once" : ""}</div>
        </aside>
    </section>`;
}

// Who a look-alike group may be: the people closest to most of its faces.
function groupGuesses(faces) {
    const by = new Map();
    for (const face of faces) {
        face.candidates.forEach((c, rank) => {
            const entry = by.get(c.id) || { id: c.id, name: c.name, closest: 0, sum: 0, n: 0 };
            if (rank === 0) entry.closest += 1;
            entry.sum += c.score || 0;
            entry.n += 1;
            by.set(c.id, entry);
        });
    }
    return [...by.values()].sort((a, b) => b.closest - a.closest || b.sum - a.sum).slice(0, 3).map((e) => {
        const score = e.sum / e.n;
        return { id: e.id, name: e.name, score, sure: score >= 0.5 ? "likely" : score >= 0.42 ? "maybe" : "guess",
                 note: `closest for ${e.closest} of ${faces.length}` };
    });
}

function currentGuesses() {
    const lookalike = currentLookalike();
    if (!lookalike || lookalike.key === "all") return [];
    if (lookalike.key !== "once") return groupGuesses(lookalike.faces.filter((i) => f3.ticked.has(i.id)));
    const current = screenFaces()[f3.cursor];
    return !f3.ticked.size && current ? current.candidates : [];
}

// Selection and highlight change in place, so the page doesn't jump while clicking through.
function updateFaceTiles() {
    const faces = screenFaces();
    const current = faces[f3.cursor];
    document.querySelectorAll("[data-face-tile]").forEach((el) => {
        const id = Number(el.dataset.faceTile);
        const on = f3.ticked.has(id);
        el.classList.toggle("ticked", on);
        el.classList.toggle("crossed", (el.dataset.kind === "suggested" || el.dataset.kind === "lookalike") && !on);
        el.classList.toggle("cursor", !!current && current.id === id);
    });
    renderFacePreview(f3.hover || current);
    const group = currentGroup();
    if (group && qs("ev-confirm")) {
        const yes = faces.filter((i) => f3.ticked.has(i.id)).length;
        const no = group.suggested.filter((i) => !f3.ticked.has(i.id)).length;
        const enter = sb.keys.kbd("event.confirm");
        qs("ev-confirm").innerHTML = yes ? `${enter} Confirm ${yes} as ${esc(group.person.name)}` : (no ? `${enter} None of these is ${esc(group.person.name)}` : `${enter} On to the next`);
        qs("ev-confirm-note").textContent = no ? `${plural(no, "unticked face")} will be remembered as not ${group.person.name}.` : "";
    } else if (qs("ev-unknown-target")) {
        const n = f3.ticked.size;
        const screen = currentLookalike();
        const isGroup = screen && screen.key !== "once" && screen.key !== "all";
        qs("ev-unknown-target").textContent = screen && screen.key === "all" ? `${plural(n, "face")} selected` : isGroup ? (n ? `Who are these ${n}?` : "Tick the faces to answer for") : n ? `${plural(n, "face")} selected` : "Who is this?";
        qs("ev-guesses").innerHTML = currentGuesses().map((c, i) => `<button class="btn tr-answer ev-sure-${c.sure}" data-guess="${c.id}" title="${esc(c.name)}"><kbd>${i + 1}</kbd> <span class="ev-guess-name">${esc(c.name)}</span>
            <span class="ev-score">${c.note ? `${c.note} · ` : ""}${c.score ? `${pct(c.score)} · ` : ""}${SURE_LABELS[c.sure]}</span></button>`).join("");
    }
    const el = document.querySelector("[data-face-tile].cursor");
    if (el && f3.moved) { el.scrollIntoView({ block: "nearest" }); f3.moved = false; }
}

function renderFacePreview(item) {
    const box = qs("ev-face-preview");
    if (!box) return;
    if (!item) { box.innerHTML = ""; return; }
    const [x, y, w, h] = item.box;
    box.innerHTML = `<div class="tr-context-img"><img src="${item.thumbnail_url}" alt="">
            <div class="tr-face-mark" style="left:${x * 100}%;top:${y * 100}%;width:${w * 100}%;height:${h * 100}%"></div></div>
        <div class="ev-detail-meta">${esc(item.filename)} · ${day(item.taken)} ${time(item.taken)}${item.with.length ? ` · with ${esc(item.with.join(", "))}` : ""}</div>`;
}

function faceById(id) { return screenFaces().find((i) => i.id === id) || null; }

function toggleFace(id) {
    if (f3.ticked.has(id)) f3.ticked.delete(id); else f3.ticked.add(id);
    updateFaceTiles();
}

function moveFaceCursor(delta) {
    const n = screenFaces().length;
    if (!n) return;
    f3.cursor = Math.max(0, Math.min(n - 1, f3.cursor + delta));
    f3.hover = null;
    f3.moved = true;
    updateFaceTiles();
}

async function sendFaceAnswers(answers) {
    if (!answers.length || f3.busy) return false;
    f3.busy = true;
    try {
        const { undo } = await post("/api/event/faces/answer", { answers });
        answers.forEach((a) => f3.answered.add(a.face_id));
        const counted = answers.filter((a) => a.action !== "not").length;
        f3.history.push({ undo, counted, view: f3.view, screen: f3.lookalike === "once" || f3.lookalike === "all" ? f3.lookalike : null });
        f3.count += counted;
        return true;
    } catch (e) {
        flash(e.message);
        return false;
    } finally {
        f3.busy = false;
    }
}

async function confirmPerson() {
    const group = currentGroup();
    if (!group) return;
    const person_id = group.person.id;
    const answers = [
        ...[...group.suggested, ...group.maybe].filter((i) => f3.ticked.has(i.id)).map((i) => ({ face_id: i.id, action: "person", person_id })),
        ...group.suggested.filter((i) => !f3.ticked.has(i.id)).map((i) => ({ face_id: i.id, action: "not", person_id })),
    ];
    if (answers.length && !await sendFaceAnswers(answers)) return;
    f3.done.add(person_id);
    await loadFaces(); // the new answers also sharpen what's suggested for the others
    loadStatus();
}

function laterPerson() {
    const group = currentGroup();
    if (!group) return;
    f3.done.add(group.person.id);
    chooseFaceView();
    renderPeople();
}

// Answers the ticked faces of the screen -- on the "seen once" screen, or else the
// highlighted one. The rest of a look-alike group stays open, for later.
async function answerUnknown(action, extra = {}) {
    const group = currentLookalike();
    if (!group) return;
    const once = group.key === "once";
    const all = group.key === "all";
    const ticked = group.faces.filter((i) => f3.ticked.has(i.id));
    const targets = ticked.length || !once ? ticked : group.faces.slice(f3.cursor, f3.cursor + 1);
    if (!targets.length) { flash("Tick the faces to answer for"); return; }
    // Strangers: a look-alike group is one stranger, a face seen once its own.
    const groupOf = new Map(lookalikeGroups().filter((g) => g.key !== "once").flatMap((g) => g.faces.map((i) => [i.id, g.key])));
    const together = (i) => (action === "ignore" && groupOf.has(i.id) ? { together: groupOf.get(i.id) } : {});
    if (all && !confirm(action === "ignore"
        ? `Mark these ${plural(targets.length, "face")} as strangers, never to be asked about again? Z takes it back.`
        : `Mark these ${plural(targets.length, "face")} as not a face? Z takes it back.`)) return;
    if (!await sendFaceAnswers(targets.map((i) => ({ face_id: i.id, action, ...extra, ...together(i) })))) return;
    if (extra.name && !f3.allPeople.some((p) => p.name.toLowerCase() === extra.name.toLowerCase())) f3.allPeople = null;
    const gone = new Set(targets.map((i) => i.id));
    const open = (i) => !gone.has(i.id);
    f3.unknown = f3.unknown.filter(open);
    f3.groups.forEach((g) => { g.maybe = g.maybe.filter(open); });
    if (!once && !all) group.faces.filter(open).forEach((i) => f3.later.add(i.id)); // the unticked ones: not now
    const cursor = f3.cursor;
    f3.lookalike = null;
    setLookalike(once ? "once" : undefined);
    if (once) f3.cursor = Math.min(cursor, Math.max(0, screenFaces().length - 1));
    if (unknownFaces().length) renderPeople();
    // Naming teaches the matching: the others may now have better suggestions.
    if (action === "person" || action === "name" || !unknownFaces().length) await loadFaces();
    loadStatus();
}

function laterLookalike() {
    const group = currentLookalike();
    if (!group || group.key === "once") return;
    group.faces.forEach((i) => f3.later.add(i.id));
    f3.lookalike = null;
    setLookalike();
    renderPeople();
}

async function undoFaces() {
    const last = f3.history.pop();
    if (!last) { flash("Nothing to take back"); return; }
    try {
        await post("/api/event/faces/undo", { undo: last.undo });
        last.undo.forEach((t) => { f3.answered.delete(t.face_id); f3.later.delete(t.face_id); });
        f3.count = Math.max(0, f3.count - last.counted);
        flash("Answer taken back");
        f3.done.delete(last.view); // back where it was answered
        f3.view = last.view;
        f3.lookalike = last.screen;
        await loadFaces();
        loadStatus();
    } catch (e) { flash(e.message); }
}

function peopleKey(e, key) {
    const k = sb.keys; // js/keymap.js: the user's keys
    if (k.is("event.undo", e)) { e.preventDefault(); undoFaces(); return; }
    if (!screenFaces().length) return;
    const current = screenFaces()[f3.cursor];
    if (key === "ArrowLeft" || key === "ArrowRight") { e.preventDefault(); moveFaceCursor(key === "ArrowLeft" ? -1 : 1); }
    else if (k.is("event.tick", e) && current) { e.preventDefault(); toggleFace(current.id); }
    else if (currentGroup()) {
        if (k.is("event.confirm", e)) { e.preventDefault(); confirmPerson(); }
        else if (k.is("event.later", e)) { e.preventDefault(); laterPerson(); }
    } else if (k.is("event.name", e)) { e.preventDefault(); if (qs("ev-name")) qs("ev-name").focus(); }
    else if (k.is("event.notFace", e)) { e.preventDefault(); answerUnknown("not_face"); }
    else if (k.is("event.stranger", e)) { e.preventDefault(); answerUnknown("ignore"); }
    else if (k.is("event.later", e)) { e.preventDefault(); laterLookalike(); }
    else if (key === "ArrowUp" || key === "ArrowDown") { e.preventDefault(); moveLookalike(key === "ArrowUp" ? -1 : 1); }
    else if (/^[1-3]$/.test(key) && currentGuesses()[Number(key) - 1]) {
        e.preventDefault();
        answerUnknown("person", { person_id: currentGuesses()[Number(key) - 1].id });
    }
}

// --- 5: moments ------------------------------------------------------------------------------

let momentsRequest = 0; // the slider's arrow keys can ask again before an answer is in

async function loadMoments() {
    const request = ++momentsRequest;
    try {
        const data = await api(`/api/event/moments?folder=${encodeURIComponent(ev.folder)}&gap=${ev.gap}${ev.showMarked ? "&show_marked=true" : ""}`);
        if (request !== momentsRequest) return;
        ev.moments = data.moments;
        ev.markedHidden = data.marked_hidden;
        const saved = loadPref(`moment:${ev.folder}`, 0);
        ev.momentIndex = Math.min(saved, Math.max(0, ev.moments.length - 1));
        ev.photoIndex = 0;
    } catch (e) { flash(e.message); }
    renderMoments();
}

function currentMoment() { return ev.moments[ev.momentIndex] || null; }
function currentPhoto() { const m = currentMoment(); return m ? m.photos[ev.photoIndex] || null : null; }

function renderMoments() {
    const m = currentMoment();
    if (!m) {
        qs("ev-step").innerHTML = ev.markedHidden
            ? `<p class="tr-empty">Every photo here is marked for deletion. <button class="link-btn" data-toggle-marked>Show them</button></p>`
            : '<p class="tr-empty">No photos in this folder yet: catalogue it first.</p>';
        return;
    }
    const p = currentPhoto();
    const span = m.start && m.end && time(m.start) !== time(m.end) ? `${time(m.start)}–${time(m.end)}` : time(m.start);
    const left = m.photos.filter((x) => x.review_mark !== "DELETE").length;
    const sliderHadFocus = document.activeElement && document.activeElement.id === "ev-gap";
    qs("ev-step").innerHTML = `
        <div class="ev-moment-bar">
            <button class="btn btn-small" data-moment="-1" title="Previous moment (↑)">↑</button>
            <button class="btn btn-small" data-moment="1" title="Next moment (↓)">↓</button>
            <div class="ev-moment-title"><b>Moment ${m.number} of ${ev.moments.length}</b> · ${day(m.start)} ${span}
                · ${plural(m.photos.length, "photo")}${m.people.length ? ` · ${esc(m.people.join(", "))}` : ""}</div>
            ${ev.markedHidden || ev.showMarked ? `<button class="link-btn" data-toggle-marked>${ev.showMarked ? "Hide photos marked for deletion" : `Show the ${plural(ev.markedHidden, "hidden photo")} marked for deletion`}</button>` : ""}
            <label class="tr-control">Moments split after <input type="range" id="ev-gap" min="0" max="${GAP_STOPS.length - 1}" step="1" value="${gapStop(ev.gap)}" aria-valuetext="${gapLabel(ev.gap)}">
                <strong id="ev-gap-value" class="ev-gap-value">${gapLabel(ev.gap)}</strong></label>
        </div>
        <div class="ev-moment-photos">${m.photos.map((x, i) => photoCard(x, i, m, left)).join("")}</div>
        ${p ? `<section class="ev-detail">
            <div class="ev-answer-buttons">
                <button class="btn tr-answer ${p.review_mark === "KEEP" ? "active" : ""}" data-mark="KEEP">${sb.keys.kbd("event.keep")} Keep</button>
                <button class="btn tr-answer ${p.review_mark === "DELETE" ? "active" : ""}" data-mark="DELETE">${sb.keys.kbd("event.markDelete")} Mark for deletion</button>
                <button class="btn tr-answer" data-mark="" ${p.review_mark ? "" : "disabled"}>${sb.keys.kbd("event.clearMark")} Clear the mark</button>
            </div>
            <div class="ev-detail-img"><img src="${p.preview_url}" alt="" data-open-view></div>
            <div class="ev-detail-side">
                <div class="ev-detail-name">${esc(p.filename)}</div>
                <div class="ev-detail-meta">${p.taken ? `${day(p.taken)} ${time(p.taken)}${p.dated ? "" : " (file date)"}` : "no date"}${p.score !== null ? ` · quality ${Math.round(p.score)}` : ""}</div>
                ${p.people.length ? `<div class="ev-detail-meta">${esc(p.people.join(", "))}</div>` : ""}
                <div class="ev-hints">${p.hints.map((h) => `<span class="ev-hint ev-hint-${h}">${HINT_LABELS[h]}</span>`).join("")}
                    ${p.id === m.best && m.photos.length > 1 ? '<span class="ev-hint ev-hint-best">★ Best of the moment</span>' : ""}
                    ${m.photos.length === 1 ? '<span class="ev-hint ev-hint-only">Only photo of this moment</span>' : ""}</div>
                ${p.reasons.length ? `<div class="ev-detail-meta">Quality notes: ${esc(p.reasons.join(", ").toLowerCase().replaceAll("_", " "))}</div>` : ""}
                <div class="tr-progress">${moreToDecide()}</div>
            </div>
        </section>` : ""}
        <div class="ev-timeline" title="The event's moments: click one to go there">${ev.moments.map((x, i) => `<button class="ev-tick${i === ev.momentIndex ? " current" : ""}${x.photos.some((y) => y.hints.length) ? " hinted" : ""}${x.photos.some((y) => y.review_mark === "DELETE") ? " marked" : ""}"
            data-go-moment="${i}" title="Moment ${x.number}: ${time(x.start)} · ${plural(x.photos.length, "photo")}" style="flex-grow:${Math.min(6, x.photos.length)}"></button>`).join("")}</div>`;
    // A keyboard user is still on the slider: the redraw must not drop them off it.
    if (sliderHadFocus) qs("ev-gap").focus({ preventScroll: true });
    // Keep the selected photo in sight in its row (sideways only, the page stays put).
    const row = qs("ev-step").querySelector(".ev-moment-photos");
    const selected = row && row.querySelector(".ev-card.current");
    if (selected) {
        const left = selected.offsetLeft - row.offsetLeft, right = left + selected.offsetWidth;
        if (left < row.scrollLeft) row.scrollLeft = left - 8;
        else if (right > row.scrollLeft + row.clientWidth) row.scrollLeft = right - row.clientWidth + 8;
    }
    const next = m.photos[ev.photoIndex + 1] || (ev.moments[ev.momentIndex + 1] || { photos: [] }).photos[0];
    if (next) new Image().src = next.preview_url;
    if (ev.viewOpen) openView();
}

// Known before the thumbnail loads, so the row can be scrolled to the selected photo at once.
function cardWidth(x) {
    return x.width && x.height ? Math.min(220, Math.max(60, Math.round(120 * x.width / x.height))) : 160;
}

function photoCard(x, i, m, left) {
    return `<button class="ev-card${i === ev.photoIndex ? " current" : ""}${x.review_mark === "DELETE" ? " to-delete" : ""}${x.review_mark === "KEEP" ? " to-keep" : ""}" data-photo="${i}">
        <img src="${x.thumbnail_url}" alt="" loading="lazy" style="width:${cardWidth(x)}px">
        <span class="ev-card-time">${time(x.taken)}</span>
        ${x.id === m.best && m.photos.length > 1 ? '<span class="ev-card-best" title="Best of the moment">★</span>' : ""}
        ${x.hints.length ? `<span class="ev-card-hints">${x.hints.map((h) => HINT_LABELS[h]).join(" · ")}</span>` : ""}
        ${x.review_mark === "DELETE" ? '<span class="ev-card-mark">✕</span>' : x.review_mark === "KEEP" ? '<span class="ev-card-mark keep">✓</span>' : ""}
    </button>`;
}

function moreToDecide() {
    const marked = ev.moments.reduce((n, m) => n + m.photos.filter((p) => p.review_mark === "DELETE").length, 0);
    return `${plural(marked + ev.markedHidden, "photo")} marked for deletion in this event`;
}

function moveMoment(delta) {
    const target = ev.momentIndex + delta;
    if (target < 0 || target >= ev.moments.length) return;
    ev.momentIndex = target;
    ev.photoIndex = 0;
    savePref(`moment:${ev.folder}`, ev.momentIndex);
    renderMoments();
}

function movePhoto(delta) {
    const m = currentMoment();
    if (!m) return;
    const target = ev.photoIndex + delta;
    if (target >= 0 && target < m.photos.length) { ev.photoIndex = target; renderMoments(); return; }
    if (delta > 0 && ev.momentIndex < ev.moments.length - 1) moveMoment(1);
    else if (delta < 0 && ev.momentIndex > 0) { moveMoment(-1); ev.photoIndex = currentMoment().photos.length - 1; renderMoments(); }
}

async function markPhoto(mark) {
    const p = currentPhoto();
    if (!p) return;
    const value = mark || null;
    const before = p.review_mark;
    p.review_mark = value;
    renderMoments();
    try {
        await api(`/api/photos/${p.id}/mark`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ mark: value }) });
        loadStatus(); // the counts in the steps and on "keep all"
        if (value) setTimeout(() => { if (currentPhoto() === p) movePhoto(1); }, 120); // on to the next one
    } catch (e) {
        p.review_mark = before;
        renderMoments();
        flash(e.message);
    }
}

function openView() {
    const p = currentPhoto();
    if (!p) return;
    ev.viewOpen = true;
    qs("ev-view-img").src = p.preview_url;
    qs("ev-view-caption").textContent = `${p.filename} · ${time(p.taken)}${p.hints.length ? ` · ${p.hints.map((h) => HINT_LABELS[h]).join(", ")}` : ""}${p.review_mark === "DELETE" ? " · marked for deletion" : p.review_mark === "KEEP" ? " · keep" : ""}`;
    qs("ev-view").hidden = false;
}

function closeView() {
    ev.viewOpen = false;
    qs("ev-view").hidden = true;
}

// --- input ------------------------------------------------------------------------------------

function onKeyDown(e) {
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    const t = e.target;
    if (t && (t.tagName === "INPUT" || t.tagName === "SELECT" || t.tagName === "TEXTAREA")) {
        if (e.key === "Escape") t.blur();
        return;
    }
    if (e.repeat && !["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(e.key)) return;
    const key = e.key.length === 1 ? e.key.toLowerCase() : e.key;
    if (ev.step === "blur") blurKey(e, key);
    else if (ev.step === "people") peopleKey(e, key);
    else if (ev.step === "moments" && ev.moments.length) {
        const k = sb.keys;
        const action = keyAction([
            [key === "ArrowLeft", () => movePhoto(-1)], [key === "ArrowRight", () => movePhoto(1)],
            [k.is("event.prevMoment", e), () => moveMoment(-1)], [k.is("event.nextMoment", e), () => moveMoment(1)],
            [k.is("event.keep", e), () => markPhoto("KEEP")], [k.is("event.markDelete", e), () => markPhoto("DELETE")],
            [k.is("event.clearMark", e), () => markPhoto("")],
            [k.is("event.view", e), () => (ev.viewOpen ? closeView() : openView())],
            [key === "Escape", () => closeView()],
        ]);
        if (action) { e.preventDefault(); action(); }
    }
}

function onClick(e) {
    const el = e.target.closest("[data-blur-tile],[data-blur-do],[data-toggle-marked],[data-step],[data-folder],[data-goto],[data-action],[data-keep-undecided],[data-take-back-kept],[data-face-view],[data-face-tile],[data-face-do],[data-guess],[data-tick-all],[data-small-faces],[data-moment],[data-go-moment],[data-photo],[data-mark],[data-open-view]");
    if (!el) return;
    if (el.tagName === "BUTTON") el.blur();
    if (el.dataset.blurTile) clickBlurTile(Number(el.dataset.blurTile));
    else if (el.dataset.blurDo) blurAction(el.dataset.blurDo);
    else if ("toggleMarked" in el.dataset) { ev.showMarked = !ev.showMarked; savePref("showMarked", ev.showMarked); loadMoments(); }
    else if (el.dataset.step) selectStep(el.dataset.step);
    else if (el.dataset.folder) setFolder(el.dataset.folder, "catalogue");
    else if (el.dataset.goto) selectStep(el.dataset.goto);
    else if ("keepUndecided" in el.dataset) keepUndecided(el.dataset.keepUndecided === "ask");
    else if ("takeBackKept" in el.dataset) takeBackKept();
    else if (el.dataset.action === "catalogue") startCatalogue();
    else if (el.dataset.action === "checks") startChecks();
    else if (el.dataset.faceView) { f3.done.delete(Number(el.dataset.faceView)); setFaceView(el.dataset.faceView === "unknown" ? "unknown" : Number(el.dataset.faceView)); renderPeople(); }
    else if (el.dataset.faceTile) {
        const id = Number(el.dataset.faceTile);
        f3.cursor = Math.max(0, screenFaces().findIndex((i) => i.id === id));
        toggleFace(id);
    }
    else if (el.dataset.faceDo === "confirm") confirmPerson();
    else if (el.dataset.faceDo === "later") laterPerson();
    else if (el.dataset.faceDo === "later-group") laterLookalike();
    else if (el.dataset.faceDo === "select-all-unknown") { setLookalike("all"); renderPeople(); }
    else if (el.dataset.faceDo === "back-to-groups") { f3.lookalike = null; setLookalike(); renderPeople(); }
    else if (el.dataset.faceDo === "undo") undoFaces();
    else if (el.dataset.faceDo) answerUnknown(el.dataset.faceDo);
    else if (el.dataset.guess) answerUnknown("person", { person_id: Number(el.dataset.guess) });
    else if (el.dataset.tickAll) { f3.ticked = new Set(el.dataset.tickAll === "all" ? screenFaces().map((i) => i.id) : []); updateFaceTiles(); }
    else if ("smallFaces" in el.dataset) toggleSmallFaces();
    else if (el.dataset.moment) moveMoment(Number(el.dataset.moment));
    else if (el.dataset.goMoment) { ev.momentIndex = Number(el.dataset.goMoment); ev.photoIndex = 0; savePref(`moment:${ev.folder}`, ev.momentIndex); renderMoments(); }
    else if (el.dataset.photo) { ev.photoIndex = Number(el.dataset.photo); renderMoments(); }
    else if ("mark" in el.dataset) markPhoto(el.dataset.mark);
    else if ("openView" in el.dataset) openView();
}

async function keepUndecided(ask) {
    const folder = ev.folder;
    if (ask) {
        await loadStatus(); // marks set since the last look count
        if (folder !== ev.folder || ev.statusFolder !== folder) return;
        const undecided = undecidedCount(ev.status), marked = ev.status.marked_delete;
        if (!undecided) return;
        if (!confirm(`Keep ${plural(undecided, "undecided photo")} in “${shortPath(folder)}” and its subfolders?\n\n`
            + `${marked ? `${plural(marked, "photo")} marked for deletion ${marked === 1 ? "stays" : "stay"} marked. ` : ""}No file is changed. `
            + "Only catalogued photos count: files added since cataloguing are not included.")) return;
    }
    try {
        const ids = (await post("/api/event/keep-undecided", { folder })).photo_ids;
        // Added to what an earlier click here kept, so one "take back" covers both.
        if (ids.length) ev.kept.set(folder, [...new Set([...(ev.kept.get(folder) || []), ...ids])]);
        flash(`${plural(ids.length, "photo")} marked keep`);
        await refreshAfterKeep();
    } catch (e) { flash(e.message); }
}

async function takeBackKept() {
    const folder = ev.folder;
    const ids = ev.kept.get(folder);
    if (!ids) return;
    try {
        // only "keep": a photo marked for deletion since then stays marked
        await post("/api/event/clear-marks", { photo_ids: ids, only: "KEEP" });
        ev.kept.delete(folder);
        flash("Taken back");
        await refreshAfterKeep();
    } catch (e) { flash(e.message); }
}

// The marks show in the open step too.
async function refreshAfterKeep() {
    await loadStatus();
    if (qs("ev-step").hidden) return;
    if (ev.step === "blur") await loadBlur();
    else if (ev.step === "moments") await loadMoments();
    else renderStep();
}

async function startCatalogue() {
    try {
        await post("/api/event/catalogue", { folder: ev.folder });
        flash("Cataloguing…");
        await loadStatus();
        renderStep();
    } catch (e) { flash(e.message); }
}

async function startChecks() {
    try {
        const result = await post("/api/event/checks", { folder: ev.folder });
        flash(result.started.length ? `Started: ${result.started.join(", ")}` : "Nothing to start");
        await loadStatus();
        renderStep();
    } catch (e) { flash(e.message); }
}

function init() {
    document.addEventListener("click", onClick);
    document.addEventListener("keydown", onKeyDown);
    document.addEventListener("submit", (e) => {
        if (e.target.id !== "ev-name-form") return;
        e.preventDefault();
        const name = qs("ev-name").value.trim();
        qs("ev-name").blur();
        if (!name) return;
        const known = (f3.allPeople || []).find((p) => p.name.toLowerCase() === name.toLowerCase());
        if (known) answerUnknown("person", { person_id: known.id });
        else answerUnknown("name", { name });
    });
    document.addEventListener("change", (e) => {
        if (e.target.id === "ev-gap") { ev.gap = GAP_STOPS[Number(e.target.value)]; savePref("momentGap", ev.gap); loadMoments(); }
        if (e.target.id === "ev-blur-mode") { const mode = e.target.value; e.target.blur(); setBlurMode(mode); }
    });
    document.addEventListener("input", (e) => {
        if (["ev-blur-px", "ev-shake-px", "ev-blur-trained"].includes(e.target.id)) onBlurSlider(e.target);
        if (e.target.id === "ev-gap") { // the value only; the photos regroup on release
            const label = gapLabel(GAP_STOPS[Number(e.target.value)]);
            qs("ev-gap-value").textContent = label;
            e.target.setAttribute("aria-valuetext", label);
        }
    });
    // Letting go of a slider hands the keys back to the photos.
    document.addEventListener("pointerup", (e) => {
        if (["ev-blur-px", "ev-shake-px", "ev-blur-trained", "ev-gap"].includes(e.target.id)) e.target.blur();
    });
    qs("ev-folder-btn").addEventListener("click", (e) => { e.currentTarget.blur(); showChooser(); });
    qs("ev-finder-btn").addEventListener("click", (e) => { e.currentTarget.blur(); chooseInFinder(); });
    qs("ev-folder-filter").addEventListener("input", renderFolderList);
    document.querySelectorAll("[data-folder-view]").forEach((b) => b.addEventListener("click", () => {
        ev.folderView = b.dataset.folderView;
        savePref("folderView", ev.folderView);
        renderFolderList();
    }));
    qs("ev-folder-list").addEventListener("toggle", (e) => {
        const y = e.target.dataset && e.target.dataset.year;
        if (y) { if (e.target.open) ev.openYears.add(y); else ev.openYears.delete(y); }
    }, true);
    // The photo around a face, while pointing at it.
    document.addEventListener("mouseover", (e) => {
        const tile = e.target.closest && e.target.closest("[data-face-tile]");
        if (tile) { f3.hover = faceById(Number(tile.dataset.faceTile)); renderFacePreview(f3.hover); }
        // After a moment: passing over the grid shouldn't load a large preview per photo.
        const blurTileEl = e.target.closest && e.target.closest("[data-blur-tile]");
        clearTimeout(f2.hoverTimer);
        if (blurTileEl) {
            f2.hoverTimer = setTimeout(() => {
                f2.hover = shownBlurPhotos().find((p) => p.id === Number(blurTileEl.dataset.blurTile)) || null;
                if (f2.hover) renderBlurPreview(f2.hover);
            }, 150);
        } else f2.hover = null;
    });
    qs("ev-view").addEventListener("click", closeView);
    const params = new URLSearchParams(location.search);
    if (params.get("folder")) { ev.folder = params.get("folder"); savePref("folder", ev.folder); }
    if (STEPS[params.get("step")]) ev.step = params.get("step"); // from the photos page's "not checked yet"
    if (ev.folder) selectStep(STEPS[ev.step] ? ev.step : "catalogue", true);
    else showChooser();
    sb.onReconnect(loadStatus); // follow jobs again after the app was unreachable
}

init();
