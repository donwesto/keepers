const LABELS = ["EXCELLENT", "GOOD", "REVIEW", "POOR", "UNUSABLE"];

const state = {
    page: 1,
    pageSize: 60,
    photos: [],
    total: 0,
    scanning: false,
    pendingDelete: null, // { photoId, auditId }
    pendingBulkDelete: null, // { batchId }
    selectedIds: new Set(),
    duplicateGroupFilter: null, // { groupId, status, size } or null
    currentId: null, // the photo the keyboard acts on (outlined in the grid)
    lightboxOpen: false,
    bulkLimit: 500, // replaced by the server's real limits as soon as /stats arrives
    bulkRotateLimit: 500,
    rotationText: "", // top-bar text while a rotation check runs
    allMatchingSelected: false, // set by "Select all"; any manual change or new filter clears it
    selectionAnchor: null, // where a Shift-click / Shift+arrow range starts (last plain or Cmd click)
    shiftRange: new Set(), // ids the current Shift range added, so moving its end can take them back
    search: "",
    directory: "", // folder chosen in the left pane ("" = all folders)
    sourceDirectories: [],
    connectedSources: [], // source folders whose drive is plugged in: together they ARE the library
    directoryCounts: {}, // photos directly in each library folder, from /facets
    otherDirectoryCounts: {}, // present photos outside the library (inactive folders, unplugged drives)
    openFolders: new Set(loadPref("openFolders", [])),
    includeSubfolders: loadPref("includeSubfolders", true), // a folder shows its subfolders' photos too (Lightroom's default)
    stats: null,
    people: [], // person ids picked in the People section: photos showing all of them
    album: null, // id of the album opened in the Albums section, or null
    albums: [], // [{ id, name, count }] from /api/albums
    showFaceBoxes: loadPref("showFaceBoxes", false), // face boxes over the large view
    showAllPeople: loadPref("showAllPeople", false), // with favorites: everyone else listed too
    faceGroupMinSize: loadPref("faceGroupMinSize", 3), // "Name faces": smallest group shown
    contentSearch: loadPref("contentSearch", true), // search text also finds photos that show it
    contentMatches: 0, // how many of the shown photos were found by content
    contentStatus: null, // /api/content/status
};

// Small per-browser UI preferences (pane visibility, thumbnail size, open folders).
function loadPref(key, fallback) {
    try {
        const raw = localStorage.getItem(`sb.${key}`);
        return raw === null ? fallback : JSON.parse(raw);
    } catch (e) {
        return fallback;
    }
}

function savePref(key, value) {
    try { localStorage.setItem(`sb.${key}`, JSON.stringify(value)); } catch (e) { /* private mode etc. */ }
}

// Verdicts on focus: the card's letter and how it reads. BLURRY is the earlier single
// "blurry" verdict, until re-checked as soft or bad blur.
const BLUR_VERDICT_LABELS = { SHARP: ["S", "sharp"], SOFT: ["K", "soft but worth keeping"], BAD: ["B", "badly blurred"], BLURRY: ["B?", "blurry"] };

const FILTER_SELECTS = ["filter-quality", "filter-reason", "filter-manual", "filter-year", "filter-type", "filter-status", "filter-duplicate", "filter-rotation", "filter-faces", "filter-mark", "filter-rating", "filter-blur", "filter-badblur"];

// Left-pane collections are saved filter presets: picking one clears the folder and the
// filter bar, then applies its preset. A collection is "active" while the filters match it.
const COLLECTIONS = {
    "all": { title: "All Photos", filters: {} },
    "mark-delete": { title: "Marked for deletion", filters: { "filter-mark": "DELETE" } },
    "mark-keep": { title: "Marked keep", filters: { "filter-mark": "KEEP" } },
    "exact-dup": { title: "Exact duplicates", filters: { "filter-duplicate": "EXACT_DUPLICATE" } },
    "similar": { title: "Possible duplicates", filters: { "filter-duplicate": "POSSIBLE_VISUAL_DUPLICATE" } },
    "bw-colour": { title: "B&W / colour versions", filters: { "filter-duplicate": "BW_COLOUR_DUPLICATE" } },
    "rotation": { title: "Needs rotation", filters: { "filter-rotation": "true" } },
    "errors": { title: "Errors", filters: { "filter-status": "error" } },
    // An unbiased sample to judge sharp/blurry (S / B), for measuring the blur check.
    "judge-focus": { title: "Judge focus", filters: { "filter-blur": "NONE" }, sort: "shuffled" },
    // Badly blurred photos to delete, most likely first (threshold set in the training center).
    "bad-blur": { title: "Bad blur", filters: { "filter-badblur": "true" }, sort: "blur_desc" },
};
["EXCELLENT", "GOOD", "REVIEW", "POOR", "UNUSABLE", "UNCLASSIFIED"].forEach((l) => {
    COLLECTIONS[`q-${l}`] = { title: `${l.charAt(0)}${l.slice(1).toLowerCase()} quality`, filters: { "filter-quality": l } };
});

function qs(id) { return document.getElementById(id); }

function api(path, options) { return sb.apiJSON(path, options); } // js/common.js: readable errors, retries reads

function currentFilters() {
    const params = new URLSearchParams();
    const quality = qs("filter-quality").value;
    const reason = qs("filter-reason").value;
    const manual = qs("filter-manual").value;
    const directory = state.directory;
    const year = qs("filter-year").value;
    const type = qs("filter-type").value;
    const status = qs("filter-status").value;
    const duplicateStatus = qs("filter-duplicate").value;
    const rotationFilter = qs("filter-rotation").value;
    const markFilter = qs("filter-mark").value;
    const ratingFilter = qs("filter-rating").value;
    const sort = qs("sort-select").value;

    if (quality) params.set("quality", quality);
    if (reason) params.set("reason", reason);
    if (manual) params.set("manual", manual);
    if (directory) params.set("directory", directory);
    if (directory && !state.includeSubfolders) params.set("subfolders", "false");
    if (year) params.set("year", year);
    if (type) params.set("file_type", type);
    if (status === "analyzed") params.set("analyzed", "true");
    if (status === "error") params.set("error", "true");
    if (duplicateStatus) params.set("duplicate_status", duplicateStatus);
    if (rotationFilter) params.set("needs_rotation", rotationFilter);
    if (markFilter) params.set("mark", markFilter);
    if (ratingFilter) params.set("rating", ratingFilter);
    if (state.duplicateGroupFilter) params.set("duplicate_group", state.duplicateGroupFilter.groupId);
    if (state.search) params.set("search", state.search);
    if (state.search && !state.contentSearch) params.set("content", "false");
    if (state.people.length) params.set("people", state.people.join(","));
    if (state.album !== null) params.set("album", state.album);
    if (qs("filter-faces").value) params.set("faces", qs("filter-faces").value);
    if (qs("filter-blur").value) params.set("blur_verdict", qs("filter-blur").value);
    if (qs("filter-badblur").value) params.set("bad_blur", "true");
    params.set("sort", sort);
    return params;
}

async function refreshStats() {
    const stats = await api("/api/photos/stats");
    state.bulkLimit = stats.bulk_limit;
    state.bulkRotateLimit = stats.bulk_rotate_limit;
    state.stats = stats;
    refreshAlbums().catch(() => {}); // their counts change with the library too
    updateSelectBar();
    document.querySelectorAll("[data-count]").forEach((el) => {
        const key = el.dataset.count;
        const value = key.startsWith("q-") ? stats.by_quality_label[key.slice(2)] : stats[key];
        el.textContent = (value || 0).toLocaleString();
    });
}

async function refreshFacets() {
    const facets = await api("/api/photos/facets");
    fillSelect(qs("filter-reason"), facets.reasons, "Any");
    fillSelect(qs("filter-year"), facets.years, "Any");
    fillSelect(qs("filter-type"), facets.extensions.map((e) => e.replace(".", "")), "Any");
    state.directoryCounts = facets.directory_counts || {};
    state.otherDirectoryCounts = facets.other_directory_counts || {};
    renderFolderTree();
}

function fillSelect(select, values, placeholder) {
    const current = select.value;
    select.innerHTML = `<option value="">${placeholder}</option>` + values.map((v) => `<option value="${v}">${v}</option>`).join("");
    if (values.includes(current)) select.value = current;
}

async function refreshDirectories() {
    const data = await api("/api/source-directories");
    state.sourceDirectories = data.directories;
    state.connectedSources = data.connected;
    renderFolderTree();
}

// --- Folder tree (left pane) ---
// Works like a file browser: every folder that holds photos is placed under its real
// parent folders, so a year folder like "2009" folds away everything inside it. That
// includes folders outside today's source folders (left over from earlier scans). Each
// folder's count includes everything beneath it.

function newFolderNode(path, name) {
    return { path, name, children: new Map(), own: 0, isSource: false };
}

function buildFolderTree(counts = state.directoryCounts, sources = state.connectedSources) {
    const top = newFolderNode("/", "/");
    const place = (path) => {
        let node = top;
        let current = "";
        for (const part of path.split("/").filter(Boolean)) {
            current += "/" + part;
            if (!node.children.has(part)) node.children.set(part, newFolderNode(current, part));
            node = node.children.get(part);
        }
        return node;
    };
    for (const [dir, count] of Object.entries(counts)) place(dir).own += count;
    for (const dir of sources) place(dir.replace(/\/$/, "") || "/").isSource = true;

    const total = (node) => {
        node.total = node.own;
        for (const child of node.children.values()) node.total += total(child);
        return node.total;
    };
    total(top);

    // Fold chains of empty in-between folders into one root row, e.g. "/Volumes/Fotos/Fotos"
    // instead of three nested rows with nothing in them but each other.
    const collapse = (node) => {
        while (node.children.size === 1 && node.own === 0 && !node.isSource) {
            node = node.children.values().next().value;
        }
        return { ...node, name: node.path };
    };
    if (top.own > 0 || top.isSource) return [top];
    return Array.from(top.children.values()).map(collapse).filter((n) => n.total > 0 || n.isSource)
        .sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }));
}

const FOLDER_ICON = '<svg class="tree-icon" viewBox="0 0 20 20" aria-hidden="true"><path d="M2.5 5.5a1 1 0 0 1 1-1h4l1.5 1.5h7.5a1 1 0 0 1 1 1v8.5a1 1 0 0 1-1 1h-13a1 1 0 0 1-1-1z"/></svg>';
const SOURCE_ICON = '<svg class="tree-icon" viewBox="0 0 20 20" aria-hidden="true"><rect x="2.5" y="5" width="15" height="10" rx="1.5"/><line x1="5.5" y1="12" x2="9" y2="12"/><circle cx="14" cy="12" r=".6" class="fill"/></svg>';

// Photos may only be deleted/rotated inside a source folder (server-enforced). Folders
// scanned earlier but no longer a source stay in the library, read-only, until re-added.
function isManagedPath(path) {
    return underAny(path, state.sourceDirectories);
}

// mode "library": the folders the grid shows (inside connected source folders).
// mode "inactive": scanned earlier but outside every source folder -- not browsable here,
// only offered back with "Add as source".
function renderTreeNode(node, depth, mode = "library") {
    const children = Array.from(node.children.values()).sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }));
    const open = depth === 0 ? !state.openFolders.has(`!${node.path}`) : state.openFolders.has(node.path);
    const cleanUp = `<button class="tree-action" data-cleanup="${esc(node.path)}" title="Go through this folder as an event: checks, people, then its moments in time order">Pick keepers</button>`;
    let actions = mode === "library" ? `<span class="tree-actions">${cleanUp}</span>` : "";
    if (node.isSource) {
        actions = `<span class="tree-actions">
               ${cleanUp}
               <button class="tree-action" data-scan="${esc(node.path)}" title="Catalogue this folder's new and changed photos, and recognise moved ones. The checks come later, in Events.">Scan</button>
               <button class="tree-action" data-remove="${esc(node.path)}" title="Stop using this as a source folder (no files are touched)">Remove</button>
           </span>`;
    } else if (mode === "inactive") {
        actions = `<span class="tree-actions">
               <button class="tree-action" data-add-source="${esc(node.path)}" title="Make this a source folder, so its photos join the library">Add as source</button>
           </span>`;
    }
    const active = mode === "library" && state.directory === node.path;
    return `
        <div class="tree-node${open ? " open" : ""}${node.isSource ? " tree-root" : ""}${mode === "inactive" ? " locked" : ""}">
            <div class="tree-row${active ? " active" : ""}" data-folder="${esc(node.path)}" style="padding-left:${4 + depth * 14}px" title="${esc(node.path)}">
                <button class="tree-twisty${children.length ? "" : " empty"}" data-twisty tabindex="-1"><span class="chev"></span></button>
                ${node.isSource ? SOURCE_ICON : FOLDER_ICON}
                <span class="tree-name">${esc(node.name)}</span>
                <span class="tree-count">${folderCount(node, mode)}</span>
                ${actions}
            </div>
            ${children.length ? `<div class="tree-children">${children.map((c) => renderTreeNode(c, depth + 1, mode)).join("")}</div>` : ""}
        </div>`;
}

// Without subfolders, a folder row counts only the photos lying directly in it -- what
// clicking it shows. Folders with none of their own then show no number.
function folderCount(node, mode) {
    const n = mode === "library" && !state.includeSubfolders ? node.own : node.total;
    return n ? n.toLocaleString() : "";
}

function setIncludeSubfolders(on) {
    state.includeSubfolders = on;
    savePref("includeSubfolders", on);
    renderSubfoldersButton();
    renderFolderTree();
    if (state.directory) onFiltersChanged();
}

function renderSubfoldersButton() {
    const btn = qs("subfolders-btn");
    btn.setAttribute("aria-pressed", String(state.includeSubfolders));
    btn.title = state.includeSubfolders
        ? "Showing photos in subfolders too. Click to show only the photos directly in the chosen folder"
        : "Showing only the photos directly in the chosen folder. Click to include its subfolders";
}

function underAny(path, roots) {
    return roots.some((d) => {
        const root = d.replace(/\/$/, "");
        return path === root || path.startsWith(root + "/");
    });
}

// "Not in library": source folders on an unplugged drive, then inactive folders.
function renderOutsideLibrary() {
    const offline = state.sourceDirectories.filter((d) => !state.connectedSources.includes(d));
    const offlineCount = (root) => Object.entries(state.otherDirectoryCounts)
        .filter(([dir]) => underAny(dir, [root])).reduce((sum, [, n]) => sum + n, 0);
    qs("offline-list").innerHTML = offline.map((root) => `
        <div class="tree-node locked"><div class="tree-row offline-row" title="${esc(root)}">
            <span class="tree-twisty empty"></span>${SOURCE_ICON}
            <span class="tree-name">${esc(root)}</span>
            <span class="offline-badge">not connected</span>
            <span class="tree-count">${offlineCount(root).toLocaleString()}</span>
            <span class="tree-actions">
                <button class="tree-action" data-remove="${esc(root)}" title="Stop using this as a source folder (no files are touched)">Remove</button>
            </span>
        </div></div>`).join("");

    const inactiveCounts = Object.fromEntries(Object.entries(state.otherDirectoryCounts)
        .filter(([dir]) => !underAny(dir, state.sourceDirectories)));
    const inactive = buildFolderTree(inactiveCounts, []);
    qs("inactive-list").innerHTML = inactive.map((n) => renderTreeNode(n, 0, "inactive")).join("");

    const hidden = Object.values(state.otherDirectoryCounts).reduce((a, b) => a + b, 0);
    qs("outside-section").hidden = offline.length === 0 && inactive.length === 0;
    qs("outside-count").textContent = hidden ? hidden.toLocaleString() : "";
}

function renderFolderTree() {
    const tree = buildFolderTree();
    qs("directory-list").innerHTML = tree.length
        ? tree.map((n) => renderTreeNode(n, 0)).join("")
        : `<div class="tree-empty">No folders in the library. Use <strong>+</strong> above to add one (e.g. /Volumes/Photos), then scan it.</div>`;
    renderOutsideLibrary();
}

function onFolderTreeClick(e) {
    const t = e.target;
    let el;
    if ((el = t.closest("[data-cleanup]"))) {
        location.href = `/event?folder=${encodeURIComponent(el.dataset.cleanup)}&step=blur`;
    } else if ((el = t.closest("[data-scan]"))) {
        startScan(el.dataset.scan, false); // catalogue only: the checks come with the event clean-up
    } else if ((el = t.closest("[data-add-source]"))) {
        addSourceFolder(el.dataset.addSource).catch((err) => sb.notify(err.message, { error: true }));
    } else if ((el = t.closest("[data-remove]"))) {
        if (confirm(`Remove ${el.dataset.remove} from the library?\n\nNo files are touched. Its photos move to “Not in library”, keeping their labels, marks and ratings, and come back if you add the folder again.\n\nSync library opens next, so you can clean up entries of photos that no longer exist on disk.`)) {
            removeDirectory(el.dataset.remove).catch((err) => sb.notify(`Couldn't remove the folder: ${err.message}`, { error: true }));
        }
    } else if (t.closest("[data-twisty]")) {
        toggleFolderOpen(t.closest("[data-folder]"));
    } else if ((el = t.closest("[data-folder]")) && e.currentTarget === qs("directory-list")) {
        if (el.dataset.folder !== state.directory) selectFolder(el.dataset.folder);
    }
    const button = t.closest("button");
    if (button) button.blur();
}

function toggleFolderOpen(row) {
    if (!row || !row.parentElement.querySelector(".tree-children")) return; // no subfolders
    // Roots are open by default, so for them we remember the collapse ("!path") instead.
    const isRoot = row.parentElement.parentElement.classList.contains("folder-tree");
    const key = isRoot ? `!${row.dataset.folder}` : row.dataset.folder;
    if (state.openFolders.has(key)) state.openFolders.delete(key); else state.openFolders.add(key);
    savePref("openFolders", Array.from(state.openFolders));
    row.parentElement.classList.toggle("open");
}

function selectFolder(path) {
    // Collections and folders are both "sources" in the left pane: picking a folder leaves
    // the collection (its preset filters), but filters set by hand in the filter bar stay.
    const collection = activeCollection();
    if (collection && collection !== "all") FILTER_SELECTS.forEach((id) => { qs(id).value = ""; });
    state.directory = path;
    state.album = null;
    renderAlbums();
    if (state.duplicateGroupFilter) clearDuplicateGroup(false);
    renderFolderTree();
    onFiltersChanged();
    checkEventBanner(path);
}

// "Clean it up as an event": shown for a folder with photos nobody decided on yet (keep or
// delete), until that's done. "Not now" lasts until the page is reloaded.
const eventsLater = new Set();

async function checkEventBanner(folder) {
    const banner = qs("event-banner");
    if (!folder) { banner.hidden = true; return; }
    try {
        const data = await api(`/api/event/open?folder=${encodeURIComponent(folder)}`);
        const events = data.folders.filter((f) => !eventsLater.has(f.path));
        if (state.directory && folder !== state.directory && !folder.startsWith(`${state.directory}/`) && !state.directory.startsWith(`${folder}/`)) return; // moved on meanwhile
        if (!events.length) { banner.hidden = true; return; }
        const name = (p) => p.split("/").filter(Boolean).slice(-2).join(" / ");
        const label = (f) => (f.path === folder.replace(/\/$/, "") && events.length > 1 ? "loose photos here" : f.path.split("/").pop());
        const link = (f) => `<a href="/event?folder=${encodeURIComponent(f.path)}&step=blur">${esc(label(f))}</a> (${f.photos.toLocaleString()})`;
        const one = events[0];
        qs("event-banner-text").innerHTML = events.length === 1
            ? `<b>${esc(name(one.path))}</b>: ${one.photos === one.total ? `${plural(one.photos, "photo")} not yet picked` : `${one.photos.toLocaleString()} of ${plural(one.total, "photo")} without a decision yet`}. Go through it as an event — checks, people, then its moments in time order.`
            : `<b>${events.length.toLocaleString()} folders here are not yet picked</b>${data.done_folders ? ` (${data.done_folders.toLocaleString()} picked)` : ""}: ${events.slice(0, 4).map(link).join(", ")}${events.length > 4 ? ", …" : ""}`;
        qs("event-banner-go").href = `/event?folder=${encodeURIComponent(one.path)}&step=blur`;
        qs("event-banner-go").textContent = events.length === 1 ? "Pick keepers →" : `Start with ${label(one)} →`;
        banner.dataset.folders = JSON.stringify(events.map((f) => f.path));
        banner.hidden = false;
    } catch (e) {
        banner.hidden = true;
    }
}

function eventBannerLater() {
    const banner = qs("event-banner");
    JSON.parse(banner.dataset.folders || "[]").forEach((p) => eventsLater.add(p));
    banner.hidden = true;
}

async function addSourceFolder(path) {
    const data = await api("/api/source-directories", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path }),
    });
    state.sourceDirectories = data.directories;
    state.connectedSources = data.connected;
    await libraryChanged();
}

// The set of source folders defines the library, so everything shown depends on it.
async function libraryChanged() {
    renderFolderTree();
    await Promise.all([refreshStats(), refreshFacets(), loadPhotos(true)]);
    renderInfo();
}

async function removeDirectory(path) {
    const data = await api("/api/source-directories", {
        method: "DELETE",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path }),
    });
    state.sourceDirectories = data.directories;
    state.connectedSources = data.connected;
    if (underAny(state.directory, [path])) state.directory = "";
    updateChrome();
    await libraryChanged();
    // Offer the cleanup right away; it only checks -- removing entries still needs a click.
    openSyncModal(`${path} was removed from the library. Its photos are now under “Not in library”.`);
}

// checks=false only catalogues: the rotation, blur, face and content checks are left
// for the event clean-up.
async function startScan(rootPath, checks = true) {
    try {
        await api("/api/scan", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ root_path: rootPath, checks }),
        });
        state.scanning = true;
        pollScanStatus();
    } catch (e) {
        sb.notify(e.message, { error: true });
    }
}

async function pollScanStatus() {
    let status;
    try {
        status = await api("/api/scan/status");
    } catch (e) {
        return; // can't reach the app: restarted by sb.onReconnect
    }
    renderScanStatus(status);
    if (status.status === "RUNNING" || status.status === "PAUSED") {
        state.scanning = true;
        setTimeout(pollScanStatus, 1200);
    } else {
        if (state.scanning) {
            state.scanning = false;
            await Promise.all([refreshStats(), refreshFacets(), loadPhotos(true)]);
            if (status.checks === false && status.status === "COMPLETED") checkEventBanner(status.root_path); // catalogued: on to the clean-up
            pollRotationStatus(); // the scan starts a rotation check when it's done
            pollBlurStatus(); // ... and, once trained, a blur check
            pollFaceStatus(); // ... and, once set up, face search
            pollContentStatus(); // ... and content search
        }
        state.scanning = false;
    }
}

function renderScanStatus(status) {
    const panel = qs("scan-progress");
    const indicator = qs("scan-indicator");
    if (!status || status.status === "IDLE") {
        panel.hidden = true;
        indicator.hidden = !state.rotationText;
        if (state.rotationText) qs("scan-indicator-text").textContent = state.rotationText;
        return;
    }
    panel.hidden = false;
    // A finished scan leaves only its one-line summary: no bar, no buttons to press.
    panel.classList.toggle("finished", status.status === "COMPLETED");
    const active = status.status === "RUNNING" || status.status === "PAUSED";
    indicator.hidden = !active && !state.rotationText;
    if (!active && state.rotationText) qs("scan-indicator-text").textContent = state.rotationText;
    if (active) {
        qs("scan-indicator-text").textContent = status.status === "PAUSED"
            ? "Scan paused"
            : `Scanning ${status.total_processed.toLocaleString()} / ${status.total_discovered.toLocaleString()}`;
    }
    const pct = status.total_discovered ? Math.min(100, (status.total_processed / status.total_discovered) * 100) : 0;
    qs("progress-fill").style.width = `${pct}%`;
    qs("progress-text").textContent =
        `${status.status} — ${status.total_processed.toLocaleString()} / ${status.total_discovered.toLocaleString()} analyzed` +
        (status.total_errors ? `, ${status.total_errors} errors` : "") +
        ` — ${status.recent_per_second ?? status.images_per_second} img/s` +
        (status.current_file ? ` — ${status.current_file}` : "");

    qs("pause-btn").disabled = status.status !== "RUNNING";
    qs("resume-btn").disabled = status.status !== "PAUSED";
    qs("cancel-btn").disabled = !(status.status === "RUNNING" || status.status === "PAUSED");
}

function labelDisplay(label) {
    return label.charAt(0) + label.slice(1).toLowerCase();
}

function esc(value) {
    return String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

// Automatic tags (duplicate / rotation) with a small "x" to remove them. Removing is
// remembered on the server, so detection won't put the tag back.
function tagChips(photo, { long = false } = {}) {
    const chips = [];
    if (photo.duplicate_status === "EXACT_DUPLICATE" || photo.duplicate_status === "POSSIBLE_VISUAL_DUPLICATE") {
        const exact = photo.duplicate_status === "EXACT_DUPLICATE";
        const label = long ? `${exact ? "Exact duplicate" : "Possible duplicate"} ×${photo.duplicate_group_size}`
            : `${exact ? "Exact dup" : "Similar"} ×${photo.duplicate_group_size}`;
        chips.push(`<span class="tag-chip">
            <span class="duplicate-flag ${photo.duplicate_status}" data-dup-group="${esc(photo.duplicate_group_id)}" data-dup-status="${photo.duplicate_status}" data-dup-size="${photo.duplicate_group_size}" title="Show this duplicate group">${label}</span>
            <button class="tag-x" data-dismiss="duplicate" data-photo="${photo.id}" title="${exact ? "Keep these copies: remove the tag from all of them" : "Not a duplicate: remove this tag"} (remembered, Detect duplicates won't add it back)">&#10005;</button>
        </span>`);
    }
    // Shown next to an exact/similar tag too: a photo can have a copy AND a B&W version.
    if (photo.bw_group_id) {
        const label = `${long ? "B&W / colour versions" : "B&W / colour"} ×${photo.bw_group_size}`;
        chips.push(`<span class="tag-chip">
            <span class="duplicate-flag BW_COLOUR_DUPLICATE" data-dup-group="${esc(photo.bw_group_id)}" data-dup-status="BW_COLOUR_DUPLICATE" data-dup-size="${photo.bw_group_size}" title="${photo.is_greyscale ? "A colour version of this photo exists" : "A black-and-white version of this photo exists"} — show them">${label}</span>
            <button class="tag-x" data-dismiss="bw_duplicate" data-photo="${photo.id}" title="Not a version of the same photo: remove this tag (remembered, Detect duplicates won't add it back)">&#10005;</button>
        </span>`);
    }
    if (photo.raw_pair_id && long) {
        chips.push(`<span class="tag-chip"><span class="duplicate-flag raw-pair" data-dup-group="${esc(photo.raw_pair_id)}" data-dup-status="RAW_PAIR" data-dup-size="2" title="Show both files">RAW + JPEG of one shot</span></span>`);
    }
    if (photo.suggested_rotation && !sb.modelOff("rotation")) {
        chips.push(`<span class="tag-chip">
            <span class="rotation-flag" data-apply-rotation="${photo.id}" data-degrees="${photo.suggested_rotation}" title="${rotationReason(photo)} — click to rotate">Rotate ${photo.suggested_rotation}°?${long && photo.rotation_confidence ? ` · ${Math.round(photo.rotation_confidence * 100)}%` : ""}</span>
            <button class="tag-x" data-dismiss="rotation" data-photo="${photo.id}" title="It's fine as it is: remove this suggestion (remembered)">&#10005;</button>
        </span>`);
    }
    return chips.join("");
}

function rotationReason(photo) {
    if (!photo.rotation_confidence) return "Suspected sideways/upside-down (older face-based check)";
    return `${Math.round(photo.rotation_confidence * 100)}% likely to need turning` + (photo.rotation_reason ? `: ${photo.rotation_reason}` : "");
}

async function dismissTag(id, kind) {
    try {
        const { photos } = await api(`/api/photos/${id}/dismiss-tag`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ kind }),
        });
        photos.forEach((p) => updatePhotoFields(p.id, p)); // group-mates change too
        refreshStatsSoon();
    } catch (e) {
        sb.notify(e.message, { error: true });
    }
}

async function bulkBlurVerdict(verdict) {
    if (state.selectedIds.size === 0) return;
    const ids = Array.from(state.selectedIds);
    try {
        await api("/api/photos/bulk-blur-verdict", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ photo_ids: ids, verdict }),
        });
        // Updated in place, not reloaded: while judging, the grid shouldn't jump to the top.
        ids.forEach((id) => updatePhotoFields(id, { blur_verdict: verdict }));
        clearSelection();
        refreshStats();
    } catch (e) {
        sb.notify(e.message, { error: true });
    }
}

// --- Metadata (Lightroom's fields, written into the files / .xmp sidecars) ---

const META_TEXT = [["title", "Title"], ["caption", "Caption"], ["creator", "Creator"], ["copyright", "Copyright"]];
const META_PLACE = [["sublocation", "Sublocation"], ["city", "City"], ["state", "State / Province"], ["country", "Country"]];
const metaCache = new Map(); // photo id -> values read from the file
const meta = { ids: [], bulk: false, values: null, batchId: null };
let metaTimer = null;

function loadFileMetaSoon(id) {
    clearTimeout(metaTimer);
    if (metaCache.has(id)) { renderFileMeta(metaCache.get(id)); return; }
    qs("info-meta").innerHTML = '<dd class="muted">Reading…</dd>';
    metaTimer = setTimeout(async () => {
        try {
            const values = await api(`/api/metadata/photo/${id}`);
            metaCache.set(id, values);
            if (metaCache.size > 200) metaCache.delete(metaCache.keys().next().value);
            if (state.currentId === id) renderFileMeta(values);
        } catch (e) {
            if (state.currentId === id) qs("info-meta").innerHTML = `<dd class="muted">${esc(e.message)}</dd>`;
        }
    }, 300);
}

function cameraLine(c) {
    if (!c) return "";
    const parts = [[c.Make, c.Model].filter(Boolean).join(" "), c.LensModel,
        c.ExposureTime ? (c.ExposureTime < 1 ? `1/${Math.round(1 / c.ExposureTime)} s` : `${c.ExposureTime} s`) : "",
        c.FNumber ? `f/${c.FNumber}` : "", c.ISO ? `ISO ${c.ISO}` : "", c.FocalLength ? `${c.FocalLength} mm` : ""];
    return parts.filter(Boolean).join(" · ");
}

function renderFileMeta(v) {
    const rows = [
        ["Title", v.title], ["Caption", v.caption], ["Keywords", (v.keywords || []).join(", ")],
        ["Creator", v.creator], ["Copyright", v.copyright],
        ["Place", [v.sublocation, v.city, v.state, v.country].filter(Boolean).join(", ")],
        ["GPS", v.gps ? `${v.gps[0].toFixed(5)}, ${v.gps[1].toFixed(5)}` : ""],
        ["Captured", v.capture_time ? new Date(v.capture_time).toLocaleString() : ""],
        ["Camera", cameraLine(v.camera)],
    ].filter(([, value]) => value);
    qs("info-meta").innerHTML = rows.length
        ? rows.map(([k, value]) => `<dt>${k}</dt><dd>${esc(value)}</dd>`).join("")
        : '<dd class="muted">No title, caption or keywords yet.</dd>';
}

function metaRow(field, label, inputs) {
    return `<div class="meta-row" data-row="${field}"><input type="checkbox" class="meta-check" data-check="${field}" title="Change this field">
        <span>${label}</span><span class="meta-inputs">${inputs}</span></div>`;
}

function buildMetaForm(values, bulk) {
    const text = (f, l) => metaRow(f, l, `<input type="text" data-field="${f}" value="${esc(values[f] || "")}"${bulk ? ' placeholder="(leave as it is)"' : ""}>`);
    const keywords = bulk
        ? metaRow("keywords_add", "Add keywords", '<input type="text" data-field="keywords_add" placeholder="comma separated">')
            + metaRow("keywords_remove", "Remove keywords", '<input type="text" data-field="keywords_remove" placeholder="comma separated">')
        : metaRow("keywords", "Keywords", `<input type="text" data-field="keywords" value="${esc((values.keywords || []).join(", "))}" placeholder="comma separated">`);
    const when = values.capture_time ? values.capture_time.slice(0, 19) : "";
    const capture = metaRow("capture", "Capture time", `<select data-field="capture_mode">
            <option value="set">Set to</option><option value="shift"${bulk ? " selected" : ""}>Shift by</option></select>
        <input type="datetime-local" step="1" data-field="capture_time" value="${when}">
        <span data-shift><input type="number" class="short" data-field="shift_days" value="0" title="days"> d
        <input type="number" class="short" data-field="shift_hours" value="0" title="hours"> h
        <input type="number" class="short" data-field="shift_minutes" value="0" title="minutes"> min</span>`);
    const gps = metaRow("gps", "GPS", `<input type="text" data-field="gps" value="${values.gps ? `${values.gps[0]}, ${values.gps[1]}` : ""}" placeholder="latitude, longitude (empty removes it)">`);
    qs("meta-form").innerHTML = META_TEXT.map(([f, l]) => text(f, l)).join("") + keywords
        + '<div class="meta-section">When and where</div>' + capture + META_PLACE.map(([f, l]) => text(f, l)).join("") + gps;
    qs("meta-form").classList.toggle("bulk", bulk);
    syncCaptureMode();
}

function syncCaptureMode() {
    const shift = qs("meta-form").querySelector('[data-field="capture_mode"]').value === "shift";
    qs("meta-form").querySelector('[data-field="capture_time"]').hidden = shift;
    qs("meta-form").querySelector("[data-shift]").hidden = !shift;
}

async function openMetaModal(ids) {
    if (!ids.length) return;
    meta.ids = ids;
    meta.bulk = ids.length > 1;
    meta.batchId = null;
    meta.values = {};
    ["meta-error", "meta-undo"].forEach((id) => { qs(id).hidden = true; });
    qs("meta-result").innerHTML = "";
    qs("meta-hint").hidden = !meta.bulk;
    qs("meta-confirm").hidden = false;
    qs("meta-confirm").disabled = false;
    qs("meta-cancel").textContent = "Cancel";
    qs("meta-modal-title").textContent = meta.bulk ? `Edit metadata of ${ids.length.toLocaleString()} photos` : "Edit metadata";
    qs("meta-summary").textContent = "";
    qs("meta-form").innerHTML = '<p class="side-note">Reading…</p>';
    qs("meta-modal-backdrop").hidden = false;
    try {
        if (!meta.bulk) meta.values = metaCache.get(ids[0]) || await api(`/api/metadata/photo/${ids[0]}`);
        buildMetaForm(meta.values, meta.bulk);
        const plan = await api("/api/metadata/plan", {
            method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ photo_ids: ids }),
        });
        const parts = [];
        if (plan.embedded) parts.push(`into ${plural(plan.embedded, "file")}`);
        if (plan.sidecars) parts.push(`into ${plural(plan.sidecars, ".xmp sidecar")} for RAW files${plan.new_sidecars ? ` (${plan.new_sidecars} new)` : ""}`);
        qs("meta-summary").textContent = (parts.length ? `Writes ${parts.join(" and ")}.` : "Nothing can be written here.")
            + (plan.partners_added ? ` Includes ${plural(plan.partners_added, "partner file")} (RAW/JPEG of the same shot).` : "")
            + (plan.skipped.length ? ` Left out: ${plan.skipped.map((s) => `${s.name} (${s.reason})`).join(", ")}.` : "");
        qs("meta-form").querySelector('[data-field="title"]').focus();
    } catch (e) {
        qs("meta-form").innerHTML = "";
        qs("meta-error").textContent = e.message;
        qs("meta-error").hidden = false;
        qs("meta-confirm").disabled = true;
    }
}

function closeMetaModal() {
    qs("meta-modal-backdrop").hidden = true;
}

function metaInput(field) { return qs("meta-form").querySelector(`[data-field="${field}"]`); }
function metaChecked(field) { return qs("meta-form").querySelector(`[data-check="${field}"]`).checked; }
const splitWords = (text) => text.split(",").map((w) => w.trim()).filter(Boolean);

// What to send: in bulk mode the ticked fields; for one photo the fields that differ.
function collectMetaChange() {
    const change = {};
    const v = meta.values;
    const wanted = (field, differs) => (meta.bulk ? metaChecked(field) : differs);
    for (const [f] of META_TEXT.concat(META_PLACE)) {
        const value = metaInput(f).value.trim();
        if (wanted(f, value !== (v[f] || ""))) change[f] = value;
    }
    if (meta.bulk) {
        if (metaChecked("keywords_add")) change.keywords_add = splitWords(metaInput("keywords_add").value);
        if (metaChecked("keywords_remove")) change.keywords_remove = splitWords(metaInput("keywords_remove").value);
    } else {
        const words = splitWords(metaInput("keywords").value);
        if (words.join("\u0000") !== (v.keywords || []).join("\u0000")) change.keywords = words;
    }
    const shift = metaInput("capture_mode").value === "shift";
    const minutes = (Number(metaInput("shift_days").value) || 0) * 1440 + (Number(metaInput("shift_hours").value) || 0) * 60
        + (Number(metaInput("shift_minutes").value) || 0);
    const setTo = metaInput("capture_time").value;
    if (wanted("capture", shift ? minutes !== 0 : (setTo && setTo !== (v.capture_time || "").slice(0, 19)))) {
        if (shift) change.capture_shift_minutes = minutes;
        else if (setTo) change.capture_time = setTo.length === 16 ? `${setTo}:00` : setTo;
    }
    const gpsText = metaInput("gps").value.trim();
    const gpsWas = v.gps ? `${v.gps[0]}, ${v.gps[1]}` : "";
    if (wanted("gps", gpsText !== gpsWas)) {
        if (!gpsText) change.gps = null;
        else {
            const nums = gpsText.split(/[,; ]+/).map(Number).filter((n) => !Number.isNaN(n));
            if (nums.length !== 2) throw new Error("GPS: enter latitude and longitude, e.g. 48.40, 9.99");
            change.gps = nums;
        }
    }
    return change;
}

async function confirmMeta() {
    let change;
    try {
        change = collectMetaChange();
    } catch (e) {
        qs("meta-error").textContent = e.message;
        qs("meta-error").hidden = false;
        return;
    }
    if (Object.keys(change).length === 0) {
        qs("meta-error").textContent = meta.bulk ? "Tick the fields you want to change." : "Nothing was changed.";
        qs("meta-error").hidden = false;
        return;
    }
    const btn = qs("meta-confirm");
    btn.disabled = true;
    qs("meta-error").hidden = true;
    qs("meta-summary").textContent = "Writing…";
    try {
        const result = await api("/api/metadata/apply", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ photo_ids: meta.ids, change }),
        });
        meta.batchId = result.batch_id;
        const problems = result.failed.map((f) => `${f.name}: ${f.error}`).concat(result.skipped.map((s) => `${s.name}: ${s.reason}`));
        qs("meta-summary").textContent = `Metadata written to ${plural(result.written, "file")}.`;
        qs("meta-result").innerHTML = problems.length
            ? `<details class="rename-group check" open><summary>Not written (${problems.length})</summary>${problems.map((p) => `<div class="rename-row"><span class="why">${esc(p)}</span></div>`).join("")}</details>` : "";
        btn.hidden = true;
        qs("meta-undo").hidden = result.written === 0;
        qs("meta-cancel").textContent = "Close";
        qs("meta-form").querySelectorAll("input, select").forEach((el) => { el.disabled = true; });
        showMetaUndo(result.batch_id, result.written);
        afterMetaWrite();
    } catch (e) {
        qs("meta-summary").textContent = "";
        qs("meta-error").textContent = e.message;
        qs("meta-error").hidden = false;
        btn.disabled = false;
    }
}

function afterMetaWrite() {
    meta.ids.forEach((id) => metaCache.delete(id));
    metaCache.clear(); // partners and changed content hashes too
    detailCache.clear();
    reloadLoadedPhotos();
}

function showMetaUndo(batchId, count) {
    const note = qs("meta-status");
    note.hidden = count === 0;
    note.innerHTML = `Metadata written to ${plural(count, "file")} · <button class="link-btn" id="meta-status-undo">Undo</button>`;
    qs("meta-status-undo").addEventListener("click", () => undoMeta(batchId));
}

async function undoMeta(batchId) {
    try {
        const result = await api("/api/metadata/undo", {
            method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ batch_id: batchId }),
        });
        const failed = result.failed.length ? ` ${plural(result.failed.length, "file")} couldn't be restored: ${result.failed.map((f) => `${f.name} (${f.error})`).join("; ")}` : "";
        qs("meta-status").textContent = `Undone: previous metadata of ${plural(result.undone, "file")} restored.${failed}`;
        if (!qs("meta-modal-backdrop").hidden) {
            qs("meta-summary").textContent = qs("meta-status").textContent;
            qs("meta-undo").hidden = true;
        }
        afterMetaWrite();
    } catch (e) {
        sb.notify(e.message, { error: true });
    }
}

// --- Rename (preview -> one confirmation -> undo) ---

const rename = { ids: [], plan: null, batchId: null, timer: null, presets: null };

async function openRenameModal(ids) {
    if (!ids.length) return;
    rename.ids = ids;
    rename.plan = null;
    rename.batchId = null;
    if (!rename.presets) {
        try { rename.presets = (await api("/api/rename/presets")).presets; } catch (e) { rename.presets = {}; }
    }
    const preset = qs("rename-preset");
    preset.innerHTML = Object.entries(rename.presets).map(([name, t]) => `<option value="${esc(t)}">${esc(name)}</option>`).join("")
        + '<option value="">Custom</option>';
    qs("rename-template").value = loadPref("renameTemplate", "{date}_{seq}");
    syncRenamePreset();
    qs("rename-modal-title").textContent = ids.length === 1 ? "Rename photo" : `Rename ${ids.length.toLocaleString()} photos`;
    ["rename-error", "rename-undo"].forEach((id) => { qs(id).hidden = true; });
    qs("rename-confirm").hidden = false;
    qs("rename-cancel").textContent = "Cancel";
    setRenameFormEnabled(true);
    qs("rename-modal-backdrop").hidden = false;
    qs("rename-template").focus();
    planRename();
}

function setRenameFormEnabled(on) {
    ["rename-preset", "rename-template", "rename-start"].forEach((id) => { qs(id).disabled = !on; });
    qs("rename-tokens").querySelectorAll("button").forEach((b) => { b.disabled = !on; });
}

function syncRenamePreset() {
    const value = qs("rename-template").value;
    const preset = qs("rename-preset");
    preset.value = Array.from(preset.options).some((o) => o.value === value) ? value : "";
}

function closeRenameModal() {
    clearTimeout(rename.timer);
    qs("rename-modal-backdrop").hidden = true;
}

function planRenameSoon() {
    clearTimeout(rename.timer);
    qs("rename-confirm").disabled = true;
    rename.timer = setTimeout(planRename, 250);
}

function renameBody() {
    return { photo_ids: rename.ids, template: qs("rename-template").value, start: Number(qs("rename-start").value) || 0 };
}

async function planRename() {
    const body = renameBody();
    try {
        const result = await api("/api/rename/plan", {
            method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
        });
        if (JSON.stringify(body) !== JSON.stringify(renameBody())) return; // typed on meanwhile
        rename.plan = result;
        qs("rename-error").hidden = true;
        renderRenamePlan(result);
    } catch (e) {
        rename.plan = null;
        qs("rename-summary").textContent = "";
        qs("rename-lists").innerHTML = "";
        qs("rename-error").textContent = e.message;
        qs("rename-error").hidden = false;
        qs("rename-confirm").disabled = true;
    }
}

function renameRows(items) {
    return items.map((i) => `<div class="rename-row${i.sidecar ? " sidecar" : ""}" title="${esc(i.old_path)}">
        <span>${esc(i.old_name)}</span><span class="arrow">→</span><span>${esc(i.new_name)}</span>
        ${i.reason ? `<span class="why">${esc(i.reason)}</span>` : ""}</div>`).join("");
}

function renderRenamePlan(result) {
    const by = (status) => result.items.filter((i) => i.status === status);
    const files = (n) => plural(n, "file");
    const groups = [
        ["check", "Needs a closer look — left as it is", by("check"), true],
        ["rename", "Will be renamed", by("rename"), by("check").length === 0],
        ["unchanged", "Already named like this", by("unchanged"), false],
    ];
    qs("rename-lists").innerHTML = groups.filter(([, , items]) => items.length).map(([cls, title, items, open]) =>
        `<details class="rename-group ${cls}"${open ? " open" : ""}><summary>${title} (${items.length.toLocaleString()})</summary>${renameRows(items)}</details>`).join("");
    const c = result.counts;
    qs("rename-summary").textContent = `${files(c.rename)} will be renamed`
        + (c.check ? `, ${files(c.check)} need a closer look and stay as they are` : "")
        + (c.unchanged ? `, ${files(c.unchanged)} already named like this` : "") + ".";
    const btn = qs("rename-confirm");
    btn.disabled = c.rename === 0;
    btn.textContent = c.rename ? `Rename ${files(c.rename)}` : "Rename";
}

async function confirmRename() {
    if (!rename.plan) return;
    const expected = Object.fromEntries(rename.plan.items.filter((i) => i.status === "rename").map((i) => [i.old_path, i.new_path]));
    const btn = qs("rename-confirm");
    btn.disabled = true;
    savePref("renameTemplate", qs("rename-template").value);
    try {
        const result = await api("/api/rename/execute", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ ...renameBody(), expected }),
        });
        rename.batchId = result.batch_id;
        const problems = result.failed.map((f) => `${f.name}: ${f.error}`).concat(result.skipped.map((n) => `${n}: changed since the preview, left as it is`));
        qs("rename-summary").textContent = `Renamed ${plural(result.renamed, "file")}.`;
        qs("rename-lists").innerHTML = problems.length
            ? `<details class="rename-group check" open><summary>Not renamed (${problems.length})</summary>${problems.map((p) => `<div class="rename-row"><span class="why">${esc(p)}</span></div>`).join("")}</details>` : "";
        btn.hidden = true;
        qs("rename-undo").hidden = result.renamed === 0;
        qs("rename-cancel").textContent = "Close";
        setRenameFormEnabled(false);
        showRenameUndo(result.batch_id, result.renamed);
        detailCache.clear();
        await refreshFacets();
        reloadLoadedPhotos();
    } catch (e) {
        qs("rename-error").textContent = e.message;
        qs("rename-error").hidden = false;
        btn.disabled = false;
    }
}

// The grid holds pages already loaded; reload them all so renamed names show in place.
async function reloadLoadedPhotos() {
    const params = currentFilters();
    params.set("page", 1);
    params.set("page_size", Math.min(500, Math.max(state.pageSize, state.photos.length)));
    const data = await api(`/api/photos?${params.toString()}`);
    state.photos = data.photos;
    state.total = data.total;
    renderGrid();
    renderInfo();
}

function showRenameUndo(batchId, count) {
    const note = qs("rename-status");
    note.hidden = count === 0;
    note.innerHTML = `Renamed ${plural(count, "file")} · <button class="link-btn" id="rename-status-undo">Undo</button>`;
    qs("rename-status-undo").addEventListener("click", () => undoRename(batchId));
}

async function undoRename(batchId) {
    try {
        const result = await api("/api/rename/undo", {
            method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ batch_id: batchId }),
        });
        const failed = result.failed.length ? ` ${plural(result.failed.length, "file")} couldn't be renamed back: ${result.failed.map((f) => `${f.name} (${f.error})`).join("; ")}` : "";
        qs("rename-status").textContent = `Undone: ${plural(result.undone, "file")} renamed back.${failed}`;
        if (!qs("rename-modal-backdrop").hidden) {
            qs("rename-summary").textContent = `Undone: ${plural(result.undone, "file")} renamed back.${failed}`;
            qs("rename-undo").hidden = true;
        }
        detailCache.clear();
        await refreshFacets();
        reloadLoadedPhotos();
    } catch (e) {
        sb.notify(e.message, { error: true });
    }
}

function renameTargets() {
    if (state.selectedIds.size > 0) return Array.from(state.selectedIds);
    return state.currentId !== null ? [state.currentId] : [];
}

// --- Blur check accuracy (old vs new check, measured on the user's verdicts) ---

async function openBlurModal() {
    ["blur-report", "blur-error"].forEach((id) => { qs(id).hidden = true; });
    qs("blur-checking").hidden = false;
    qs("blur-modal-backdrop").hidden = false;
    qs("blur-close").focus();
    try {
        const [report, status] = await Promise.all([api("/api/blur/evaluate", { method: "POST" }), api("/api/blur/status")]);
        if (qs("blur-modal-backdrop").hidden) return; // closed while measuring
        state.blurStatus = status;
        renderBlurReport({ ...report, learned: status.trained, usedForLabels: status.used_for_labels });
        renderLearnedBlur(status);
    } catch (e) {
        qs("blur-error").textContent = e.message;
        qs("blur-error").hidden = false;
    } finally {
        qs("blur-checking").hidden = true;
    }
}

function closeBlurModal() {
    qs("blur-modal-backdrop").hidden = true;
}

function pct(value) { return value === null || value === undefined ? "–" : `${Math.round(value * 100)}%`; }

function renderBlurReport(r) {
    qs("blur-summary").textContent = r.judged
        ? `You judged ${plural(r.judged, "photo")}: ${r.judged_sharp.toLocaleString()} sharp, ${r.judged_blurry.toLocaleString()} blurry.`
            + (r.unavailable ? ` ${plural(r.unavailable, "more photo")} can't be read right now (drive not connected?).` : "")
        : "You haven't judged any photos yet.";
    const row = (name, c, note) => `<tr><th>${name}${note ? `<span class="blur-note">${note}</span>` : ""}</th>
        <td>${c.correct.toLocaleString()} <span class="blur-note">${pct(c.accuracy)}</span></td>
        <td>${c.wrongly_flagged.toLocaleString()} <span class="blur-note">${pct(1 - (c.sharp_kept ?? 1))}</span></td>
        <td>${c.missed.toLocaleString()} <span class="blur-note">${pct(1 - (c.blurry_found ?? 1))}</span></td></tr>`;
    qs("blur-rows").innerHTML = r.judged ? [
        row("Old check", r.old, `whole-photo texture${r.usedForLabels === "texture" ? " (used for labels)" : ""}`),
        row("New check", r.new, `sharpest parts, below ${Math.round(r.new.threshold * 100)}`),
        r.best && Math.abs(r.best.threshold - r.new.threshold) > 0.005
            ? row("New check, tuned", r.best, `best limit for your verdicts: below ${Math.round(r.best.threshold * 100)}`) : "",
    ].join("") : "";
    if (r.learned) {
        const crops = r.learned.inputs === "detail_crops";
        if (crops && r.learned.learned_thumbnail) {
            qs("blur-rows").insertAdjacentHTML("beforeend", learnedRow(r.learned.learned_thumbnail, "Learned, thumbnail only", false));
        }
        qs("blur-rows").insertAdjacentHTML("beforeend", learnedRow(r.learned.learned, crops ? "Learned, detail crops" : "Learned check", true));
    }
    const lib = r.library;
    qs("blur-library").textContent = `Across the library the old check flags ${lib.old_flagged.toLocaleString()} of ${lib.analyzed.toLocaleString()} photos (${pct(lib.old_flagged / Math.max(1, lib.analyzed))}).`
        + (lib.new_measured ? ` The new one flags ${lib.new_flagged.toLocaleString()} of the ${lib.new_measured.toLocaleString()} measured so far (${pct(lib.new_flagged / lib.new_measured)}).` : "");
    const few = Math.min(r.judged_sharp, r.judged_blurry) < 30;
    qs("blur-hint").textContent = `For a reliable comparison, judge at least 30 sharp and 30 blurry photos: open "Judge focus" (a shuffled sample) and press ${sb.keys.label("blur.sharp")} or ${sb.keys.label("blur.bad")} on each. To find blurry ones faster, also judge some under Reason: Blur.`;
    qs("blur-hint").hidden = !few;
    qs("blur-report").hidden = false;
}

// The learned check's numbers are cross-validated: each verdict predicted by a model
// that didn't train on it, so they're comparable with the other rows.
function learnedRow(c, name, current) {
    const correct = c.blurry_found + (c.sharp_total - c.sharp_called_blurry);
    const missed = c.blurry_total - c.blurry_found;
    const used = current && state.blurStatus && state.blurStatus.used_for_labels === "learned" ? " (used for labels)" : "";
    const note = current ? `trained on your verdicts; tested on ones it didn't see${used}` : "for comparison, same verdicts";
    return `<tr><th>${name}<span class="blur-note">${note}</span></th>
        <td>${correct.toLocaleString()} <span class="blur-note">${pct(c.accuracy)}</span></td>
        <td>${c.sharp_called_blurry.toLocaleString()} <span class="blur-note">${pct(c.sharp_called_blurry / Math.max(1, c.sharp_total))}</span></td>
        <td>${missed.toLocaleString()} <span class="blur-note">${pct(missed / Math.max(1, c.blurry_total))}</span></td></tr>`;
}

function renderLearnedBlur(status) {
    const t = status.trained;
    const learned = status.used_for_labels === "learned";
    qs("blur-learned-text").textContent = t
        ? `Version ${t.version}, trained ${new Date(t.trained_at).toLocaleString()} on ${plural(t.judged_sharp + t.judged_blurry, "verdict")}. `
            + `Quality labels use ${learned ? "the learned check" : "the old texture check"}. It retrains by itself after scans when you've judged more photos.`
        : "Learns sharp vs. blurry from your verdicts (at least 10 of each), using the rotation check's image model, and then checks every photo. The first run measures the whole library once, which takes a while.";
    const btn = qs("blur-use-btn");
    btn.hidden = !t;
    btn.textContent = learned ? "Go back to the old check for labels" : "Use the learned check for labels";
    renderBlurJob(status.job);
}

function renderBlurJob(job) {
    const running = job && job.state === "RUNNING";
    qs("blur-train-btn").disabled = running;
    qs("blur-use-btn").disabled = running;
    qs("check-blur-btn").disabled = running;
    qs("blur-crops-toggle").disabled = running;
    if (state.blurStatus) qs("blur-crops-toggle").checked = !!state.blurStatus.detail_crops;
    let text = "";
    if (running) text = `Blur check · ${job.phase}${job.total ? ` ${job.processed.toLocaleString()} / ${job.total.toLocaleString()}` : ""}`;
    else if (job && job.state === "ERROR") text = `Blur check failed: ${job.message}`;
    else if (job && job.state === "DONE") text = `Blur check: ${plural(job.probably_blurry, "photo")} of ${job.checked.toLocaleString()} probably blurry${job.relabeled ? `, ${plural(job.relabeled, "label")} updated` : ""}`;
    qs("blur-job-text").textContent = text;
    qs("blur-status").textContent = text;
}

let blurPolling = false;
async function pollBlurStatus() {
    if (blurPolling) return;
    blurPolling = true;
    let wasRunning = false;
    try {
        while (true) {
            const status = await api("/api/blur/status");
            state.blurStatus = status;
            renderBlurJob(status.job);
            if (status.job.state !== "RUNNING") {
                if (wasRunning) { // new probabilities (and maybe labels) to show
                    if (!qs("blur-modal-backdrop").hidden) openBlurModal();
                    await Promise.all([refreshStats(), loadPhotos(true)]);
                }
                break;
            }
            wasRunning = true;
            await new Promise((r) => setTimeout(r, 1500));
        }
    } catch (e) {
        /* shown again on the next poll */
    } finally {
        blurPolling = false;
    }
}

async function startBlurCheck(retrain) {
    try {
        await api("/api/blur/check", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ retrain }),
        });
        pollBlurStatus();
    } catch (e) {
        sb.notify(e.message, { error: true });
    }
}

function trainBlurCheck() { return startBlurCheck(true); }

async function setBlurDetailCrops(on) {
    const box = qs("blur-crops-toggle");
    try {
        await api("/api/blur/settings", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ detail_crops: on }),
        });
        if (state.blurStatus) state.blurStatus.detail_crops = on;
        qs("blur-status").textContent = on
            ? "Detail crops on: the next Check blur reads every photo once more, then retrains."
            : "Detail crops off: the next Check blur retrains on the thumbnails.";
    } catch (e) {
        box.checked = !on;
        sb.notify(e.message, { error: true });
    }
}

async function toggleBlurCheckForLabels() {
    const learned = state.blurStatus && state.blurStatus.used_for_labels === "learned";
    const next = learned ? "texture" : "learned";
    if (!confirm(next === "learned"
        ? "Use the learned blur check for the BLUR reason and the quality labels?\n\nEvery automatic label is recomputed from the stored values (no files are read or changed). Labels you set by hand stay as they are. You can switch back any time."
        : "Go back to the old texture check for the BLUR reason and the quality labels? Labels you set by hand stay as they are.")) return;
    try {
        const result = await api("/api/blur/use", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ blur_check: next }),
        });
        sb.notify(`${plural(result.labels_changed, "automatic label")} changed.`);
        detailCache.clear();
        await Promise.all([refreshStats(), refreshFacets(), loadPhotos(true)]);
        openBlurModal();
    } catch (e) {
        sb.notify(e.message, { error: true });
    }
}

async function bulkDismissTag(kind) {
    const count = state.selectedIds.size;
    if (count === 0) return;
    const what = { duplicate: "duplicate tags", bw_duplicate: "B&W / colour tags" }[kind] || "rotation suggestions";
    if (!confirm(`Remove the ${what} from ${plural(count, "selected photo")}?\n\nNo files are touched. This is remembered, so they won't come back on the next detection.`)) return;
    try {
        await api("/api/photos/bulk-dismiss-tag", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ photo_ids: Array.from(state.selectedIds), kind }),
        });
        state.selectedIds.clear();
        await Promise.all([refreshStats(), loadPhotos(true)]);
    } catch (e) {
        sb.notify(e.message, { error: true });
    }
}

async function bulkUnmarkDelete() {
    const count = state.selectedIds.size;
    if (count === 0) return;
    try {
        const result = await api("/api/photos/bulk-unmark-delete", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ photo_ids: Array.from(state.selectedIds) }),
        });
        sb.notify(result.changed ? `Deletion mark removed from ${plural(result.changed, "photo")}.` : "None of the selected photos was marked for deletion.");
        detailCache.clear();
        await Promise.all([refreshStats(), loadPhotos(true)]);
    } catch (e) {
        sb.notify(e.message, { error: true });
    }
}

function renderBadges(photo) {
    const markBadge = photo.review_mark === "DELETE"
        ? '<span class="mark-flag DELETE" title="Marked for deletion — nothing is deleted until you confirm it">&#10005; delete</span>'
        : photo.review_mark === "KEEP" ? '<span class="mark-flag KEEP" title="Marked to keep">&#10003; keep</span>' : "";
    const ratingBadge = photo.rating ? `<span class="rating-flag" title="Your rating">&#9733;${photo.rating}</span>` : "";
    return `
        ${photo.is_video
            ? `<span class="badge">Video ${formatDuration(photo.video_duration)}</span>`
            : `<span class="badge ${photo.effective_quality_label}">${labelDisplay(photo.effective_quality_label)}</span>`}
        ${photo.is_manual_override ? '<span class="manual-flag">manual</span>' : ""}
        ${markBadge}
        ${ratingBadge}
        ${tagChips(photo)}`;
}

function renderStars(rating) {
    return rating ? `<span class="card-stars" title="Your rating">${"&#9733;".repeat(rating)}</span>` : "";
}

// Compact status icons along the bottom of a tile (full badges live in the info pane).
function renderMiniFlags(photo) {
    const flags = [];
    if (photo.suggested_rotation && !sb.modelOff("rotation")) {
        flags.push(`<span class="mini-flag rotation" data-apply-rotation="${photo.id}" data-degrees="${photo.suggested_rotation}" title="${rotationReason(photo)} — click to rotate ${photo.suggested_rotation}°">&#8635;</span>`);
    }
    if (photo.duplicate_status === "EXACT_DUPLICATE" || photo.duplicate_status === "POSSIBLE_VISUAL_DUPLICATE") {
        const exact = photo.duplicate_status === "EXACT_DUPLICATE";
        flags.push(`<span class="mini-flag ${photo.duplicate_status}" data-dup-group="${esc(photo.duplicate_group_id)}" data-dup-status="${photo.duplicate_status}" data-dup-size="${photo.duplicate_group_size}" title="${exact ? "Exact duplicate" : "Possible duplicate"} — ${photo.duplicate_group_size} in group. Click to show the group">${exact ? "=" : "≈"}${photo.duplicate_group_size}</span>`);
    }
    if (photo.bw_group_id) {
        flags.push(`<span class="mini-flag BW_COLOUR_DUPLICATE" data-dup-group="${esc(photo.bw_group_id)}" data-dup-status="BW_COLOUR_DUPLICATE" data-dup-size="${photo.bw_group_size}" title="${photo.is_greyscale ? "Black-and-white version of a colour photo" : "Colour version of a black-and-white photo"} — ${photo.bw_group_size} in group. Click to show the group">&#9680;${photo.bw_group_size}</span>`);
    }
    if (photo.raw_pair_id) {
        flags.push(`<span class="mini-flag raw-pair" data-dup-group="${esc(photo.raw_pair_id)}" data-dup-status="RAW_PAIR" data-dup-size="2" title="RAW + JPEG of the same shot (one photo, not duplicates). Click to show both">R+J</span>`);
    }
    if (photo.error_message) flags.push(`<span class="mini-flag error" title="${esc(photo.error_message)}">!</span>`);
    if (photo.review_mark === "DELETE") flags.push('<span class="mini-flag DELETE" title="Marked for deletion — nothing is deleted until you confirm it">&#10005;</span>');
    if (photo.review_mark === "KEEP") flags.push('<span class="mini-flag KEEP" title="Marked keep">&#10003;</span>');
    if (photo.blur_verdict) {
        const [letter, text] = BLUR_VERDICT_LABELS[photo.blur_verdict] || ["?", photo.blur_verdict];
        flags.push(`<span class="mini-flag focus ${photo.blur_verdict}" title="You judged this ${text}${photo.blur_verdict === "BLURRY" ? " — not sorted into soft or bad blur yet" : ` (${letter} again takes it back)`}">${letter}</span>`);
    }
    return flags.join("");
}

function formatDuration(seconds) {
    if (seconds === null || seconds === undefined) return "";
    const s = Math.round(seconds);
    return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

function renderCard(photo) {
    const thumb = photo.thumbnail_url
        ? `<img src="${photo.thumbnail_url}" loading="lazy" alt="${esc(photo.filename)}" data-thumb>`
        : `<div class="thumb-missing">${photo.scan_status === "ERROR" ? "Error" : "No thumbnail yet"}</div>`;

    const isSelected = state.selectedIds.has(photo.id);
    const classes = ["card"];
    if (isSelected) classes.push("selected");
    if (photo.id === state.currentId) classes.push("current");
    if (photo.review_mark === "DELETE") classes.push("mark-delete");
    if (photo.review_mark === "KEEP") classes.push("mark-keep");

    const label = photo.effective_quality_label;
    const score = photo.overall_quality_score !== null && photo.overall_quality_score !== undefined
        ? `<span class="score">${photo.overall_quality_score.toFixed(0)}</span>` : "";
    const reasons = photo.reasons.filter((r) => r !== "MANUAL").join(", ");
    const ext = (photo.extension || "").replace(".", "");
    const stem = ext ? photo.filename.replace(/\.[^.]+$/, "") : photo.filename;
    const videoBadge = photo.is_video
        ? `<span class="video-badge"><svg viewBox="0 0 12 12" aria-hidden="true"><path d="M3 2v8l7-4z"/></svg>${formatDuration(photo.video_duration)}</span>` : "";
    const chip = photo.is_video
        ? `<span class="quality-chip" title="Video: no quality check. Right-click for a still from it.">Video</span>`
        : `<span class="quality-chip${photo.is_manual_override ? " manual" : ""}" title="${labelDisplay(label)}${photo.is_manual_override ? " (set manually)" : ""}${reasons ? " — " + esc(reasons) : ""}">
                <span class="dot ${label}"></span>${labelDisplay(label)} ${score}
            </span>`;

    return `
    <div class="${classes.join(" ")}" data-photo-id="${photo.id}">
        <div class="card-top">
            <input type="checkbox" class="select-checkbox" data-select="${photo.id}" ${isSelected ? "checked" : ""} title="Select for bulk actions" />
            <span class="card-name" title="${esc(photo.directory)}/${esc(photo.filename)}">${esc(stem)}</span>
            ${ext ? `<span class="card-ext">${esc(ext)}</span>` : ""}
        </div>
        <div class="thumb-wrap" title="${photo.is_video ? "Click to play the video" : "Click to view the full image"}">${thumb}${videoBadge}</div>
        <div class="card-bottom">
            ${chip}
            <span class="spacer"></span>
            ${renderStars(photo.rating)}
            ${renderMiniFlags(photo)}
        </div>
    </div>`;
}

async function loadPhotos(reset) {
    if (reset) state.page = 1;
    const params = currentFilters();
    params.set("page", state.page);
    params.set("page_size", state.pageSize);
    const data = await api(`/api/photos?${params.toString()}`);
    state.total = data.total;
    state.contentMatches = data.content_matches || 0;
    state.photos = reset ? data.photos : state.photos.concat(data.photos);
    updateChrome();
    if (state.currentId !== null && photoIndex(state.currentId) === -1) {
        state.currentId = null; // the photo we were on isn't in this view any more
        if (state.lightboxOpen) closeLightbox();
    }
    renderGrid();
    updateSelectBar();
    qs("load-more-btn").hidden = state.photos.length >= state.total;
    const empty = qs("grid-empty");
    empty.hidden = state.photos.length > 0;
    const contentOff = state.search && !state.contentSearch && state.contentStatus && state.contentStatus.model.valid;
    empty.replaceChildren();
    if (state.search || activeFilterCount() || state.directory) {
        empty.textContent = `No photos match the current folder, search and filters.${contentOff ? " Turn on Content in the search field to also find photos that show it." : ""}`;
    } else {
        // First start: the left pane may be folded away (narrow window), so the way in is here too.
        const text = document.createElement("p");
        text.textContent = state.sourceDirectories.length
            ? "No photos yet. Scan a folder in the left pane, or add another one."
            : "No photos yet. Add the folder with your photos to start. Nothing in it is changed by adding or scanning.";
        const btn = document.createElement("button");
        btn.className = "btn btn-primary";
        btn.textContent = "Add a folder…";
        btn.addEventListener("click", openFolderModal);
        empty.append(text, btn);
    }
    if (reset) qs("grid-scroll").scrollTop = 0;
    renderInfo();
}

function renderGrid() {
    qs("grid").innerHTML = state.photos.map(renderCard).join("");
    updateBulkToolbar();
}

// Re-renders ONE card. Marking/rating at keyboard speed must not rebuild the whole
// grid (hundreds of cards and their images) on every keypress.
function replaceCard(id) {
    const photo = state.photos.find((p) => p.id === id);
    const old = cardEl(id);
    if (!photo || !old) return;
    const holder = document.createElement("template");
    holder.innerHTML = renderCard(photo).trim();
    old.replaceWith(holder.content.firstElementChild);
}

function updatePhotoFields(id, fields) {
    id = Number(id);
    const idx = photoIndex(id);
    if (idx === -1) return;
    state.photos[idx] = { ...state.photos[idx], ...fields };
    replaceCard(id);
    if (state.lightboxOpen && state.currentId === id) renderLightbox();
    if (state.currentId === id) renderInfo();
}

// --- Grid clicks (one delegated listener; cards are replaced individually) ---

function onGridClick(e) {
    const card = e.target.closest(".card");
    if (!card) return;
    const id = Number(card.dataset.photoId);
    const t = e.target;

    // Shift-click selects the range from the anchor, Cmd/Ctrl-click toggles one photo --
    // anywhere on the card (thumbnail and checkbox included) except the action flags.
    if ((e.shiftKey || e.metaKey || e.ctrlKey) && !t.closest("[data-apply-rotation], [data-dup-group]")) {
        e.preventDefault(); // no lightbox, and the checkbox must not toggle itself on top
        if (e.shiftKey) {
            selectRangeTo(id);
        } else {
            setSelected(id, !state.selectedIds.has(id));
            setAnchor(id);
        }
        setCurrent(id, { scroll: false });
        // A cancelled checkbox click restores its old tick after the handlers run.
        if (t.matches("[data-select]")) setTimeout(() => { t.checked = state.selectedIds.has(id); t.blur(); });
        return;
    }
    setAnchor(id);

    let el;
    if ((el = t.closest("[data-thumb-retry]"))) {
        retryThumbnail(el.closest(".thumb-failed"));
    } else if ((el = t.closest("[data-apply-rotation]"))) {
        applyRotationSuggestion(id, Number(el.dataset.degrees));
    } else if ((el = t.closest("[data-dup-group]"))) {
        showDuplicateGroup(el.dataset.dupGroup, el.dataset.dupStatus, el.dataset.dupSize);
    } else if (t.closest("[data-select]")) {
        setCurrent(id, { scroll: false }); // the checkbox's own change event does the selecting
        return;
    } else if (t.closest(".thumb-wrap")) {
        setCurrent(id, { scroll: false });
        openLightbox();
        return;
    } else {
        setCurrent(id, { scroll: false });
        return;
    }
    setCurrent(id, { scroll: false });
    // A button that keeps focus would also react to Enter/Space later, on top of the
    // keyboard shortcuts below.
    const button = t.closest("button");
    if (button) button.blur();
}

// A thumbnail that fails to load (cache file gone, server busy, ...) shows a neutral
// placeholder with a retry instead of the browser's broken-image icon. Image errors
// don't bubble, so the grid listens in the capture phase.
function onGridImageError(e) {
    const img = e.target;
    if (!(img instanceof HTMLImageElement) || !img.matches("img[data-thumb]")) return;
    const box = document.createElement("div");
    box.className = "thumb-missing thumb-failed";
    box.dataset.thumbSrc = img.getAttribute("src") || "";
    box.innerHTML = 'Preview unavailable<button type="button" class="thumb-retry" data-thumb-retry title="Try loading the thumbnail again">Retry</button>';
    img.replaceWith(box);
}

function retryThumbnail(box) {
    const src = box.dataset.thumbSrc;
    if (!src) return;
    const img = document.createElement("img");
    img.dataset.thumb = "";
    img.alt = "";
    // A distinct URL so a remembered failure can't be served again.
    img.src = `${src}${src.includes("?") ? "&" : "?"}retry=${Date.now()}`;
    box.replaceWith(img);
}

function onGridChange(e) {
    if (!e.target.matches("[data-select]")) return;
    toggleSelect(e.target.dataset.select, e.target.checked);
    setAnchor(Number(e.target.dataset.select));
    e.target.blur(); // hand the keyboard back to the shortcuts
}

// --- Current photo + arrow-key navigation ---

function photoIndex(id) { return state.photos.findIndex((p) => p.id === id); }
function currentPhoto() { return state.photos.find((p) => p.id === state.currentId) || null; }
function cardEl(id) { return document.querySelector(`.card[data-photo-id="${id}"]`); }

function setCurrent(id, { scroll = true } = {}) {
    if (state.currentId !== id) {
        const previous = cardEl(state.currentId);
        if (previous) previous.classList.remove("current");
        state.currentId = id;
        const card = cardEl(id);
        if (card) card.classList.add("current");
        if (state.lightboxOpen) renderLightbox();
        renderInfo();
        updateSelectBar();
    }
    if (scroll) {
        const card = cardEl(id);
        if (card) card.scrollIntoView({ block: "nearest", inline: "nearest" });
    }
}

function gridColumns() {
    const tracks = getComputedStyle(qs("grid")).gridTemplateColumns.split(" ").filter(Boolean);
    return Math.max(1, tracks.length);
}

// Moves are applied strictly one after another. Without that, key presses made while the
// next page is still loading all measure from the same starting photo, and get lost.
let moveChain = Promise.resolve();
// With `extend` (Shift+arrow) the selection grows/shrinks from the anchor to the new photo.
function moveCurrent(step, { extend = false } = {}) {
    moveChain = moveChain.then(() => applyMove(step, extend)).catch(() => {});
    return moveChain;
}

async function applyMove(step, extend) {
    if (state.photos.length === 0) return;
    const idx = state.currentId === null ? -1 : photoIndex(state.currentId);
    if (idx === -1) {
        setCurrent(state.photos[0].id); // first arrow press just lands on the first photo
        setAnchor(state.photos[0].id);
        if (extend) selectRangeTo(state.photos[0].id);
        return;
    }
    if (extend && (state.selectionAnchor === null || photoIndex(state.selectionAnchor) === -1)) setAnchor(state.currentId);
    let target = idx + step;
    if (target >= state.photos.length && state.photos.length < state.total) {
        // Walked off the end of what's loaded: fetch the next page and keep going.
        state.page += 1;
        try {
            await loadPhotos(false);
        } catch (e) {
            state.page -= 1;
            throw e;
        }
    }
    target = Math.max(0, Math.min(target, state.photos.length - 1));
    const id = state.photos[target].id;
    setCurrent(id);
    if (extend) selectRangeTo(id); else setAnchor(id);
}

// --- Marks and ratings (metadata only: nothing here ever deletes a file) ---

let writeChain = Promise.resolve();
function enqueueWrite(task) {
    // Saves go out strictly in the order they were made, so "4" then "5" in quick
    // succession always ends on 5, and a failed save never blocks the ones behind it.
    const run = writeChain.then(task);
    writeChain = run.catch(() => {});
    return run;
}

let statsTimer = null;
function refreshStatsSoon() {
    clearTimeout(statsTimer);
    statsTimer = setTimeout(refreshStats, 300);
}

async function resyncPhoto(id) {
    try {
        updatePhotoFields(id, await api(`/api/photos/${id}`));
    } catch (e) { /* gone or unreachable: leave the card as it is */ }
}

function saveReviewField(id, field, value, url, body) {
    const before = state.photos.find((p) => p.id === id)[field];
    updatePhotoFields(id, { [field]: value }); // optimistic: the card reacts instantly
    enqueueWrite(() => api(url, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
    })).then(refreshStatsSoon).catch((e) => {
        updatePhotoFields(id, { [field]: before });
        sb.notify(`Couldn't save that: ${e.message}`, { error: true });
        resyncPhoto(id);
    });
}

function setMark(id, requested) {
    const photo = state.photos.find((p) => p.id === id);
    if (!photo) return;
    const mark = photo.review_mark === requested ? null : requested; // same key again = undo
    saveReviewField(id, "review_mark", mark, `/api/photos/${id}/mark`, { mark });
}

function setBlurVerdict(id, requested) {
    const photo = state.photos.find((p) => p.id === id);
    if (!photo) return;
    const verdict = photo.blur_verdict === requested ? null : requested; // same key again = undo
    saveReviewField(id, "blur_verdict", verdict, `/api/photos/${id}/blur-verdict`, { verdict });
}

function setRating(id, requested) {
    const photo = state.photos.find((p) => p.id === id);
    if (!photo) return;
    const rating = photo.rating === requested ? null : requested; // same key again = undo
    saveReviewField(id, "rating", rating, `/api/photos/${id}/rating`, { rating });
}

// --- Large view (lightbox) ---

function openLightbox() {
    if (!currentPhoto()) return;
    state.lightboxOpen = true;
    qs("lightbox-backdrop").hidden = false;
    document.body.classList.add("no-scroll");
    renderLightbox();
}

function stopLightboxVideo() {
    const video = qs("lightbox-video");
    video.pause();
    video.removeAttribute("src");
    video.load(); // release the file
    video.hidden = true;
}

function closeLightbox() {
    state.lightboxOpen = false;
    qs("lightbox-backdrop").hidden = true;
    document.body.classList.remove("no-scroll");
    qs("lightbox-img").removeAttribute("src"); // abandon a load still in flight
    stopLightboxVideo();
    const card = cardEl(state.currentId);
    if (card) card.scrollIntoView({ block: "nearest" });
}

function showLightboxStatus(text) {
    const status = qs("lightbox-status");
    status.textContent = text;
    status.hidden = false;
}

async function previewErrorMessage(url) {
    try {
        const res = await fetch(url);
        if (!res.ok) return (await res.json()).detail || "Couldn't load this image.";
    } catch (e) { /* fall through */ }
    return "Couldn't load this image.";
}

function renderLightbox() {
    const photo = currentPhoto();
    if (!photo) { closeLightbox(); return; }
    const img = qs("lightbox-img");
    const url = photo.preview_url;
    const video = qs("lightbox-video");

    if (photo.is_video) {
        img.removeAttribute("src");
        img.hidden = true;
        qs("lightbox-status").hidden = true;
        if (video.getAttribute("src") !== photo.video_url) {
            video.setAttribute("src", photo.video_url);
            video.onerror = () => showLightboxStatus("This video can't be played in the browser. Show it in Finder to open it in QuickTime.");
        }
        video.hidden = false;
    } else if (!url) {
        stopLightboxVideo();
        img.removeAttribute("src");
        img.hidden = true;
        showLightboxStatus(photo.scan_status === "ERROR" ? "This file couldn't be read, so there's no preview." : "No preview available.");
    } else if (img.getAttribute("src") !== url) {
        stopLightboxVideo();
        img.hidden = false;
        img.classList.add("loading");
        showLightboxStatus("Loading…");
        img.onload = () => {
            if (img.getAttribute("src") !== url) return; // we've moved on to another photo
            img.classList.remove("loading");
            qs("lightbox-status").hidden = true;
            renderFaceBoxes();
            preloadNeighbors();
        };
        img.onerror = async () => {
            if (img.getAttribute("src") !== url) return;
            img.classList.remove("loading");
            showLightboxStatus(await previewErrorMessage(url));
        };
        img.setAttribute("src", url);
    }

    qs("lightbox-name").textContent = photo.filename;
    qs("lightbox-pos").textContent = `${photoIndex(photo.id) + 1} / ${state.total || state.photos.length}`;
    qs("lightbox-meta").textContent = [
        photo.width && photo.height ? `${photo.width} × ${photo.height}` : null,
        formatBytes(photo.file_size),
        photo.directory,
    ].filter(Boolean).join(" · ");
    qs("lightbox-badges").innerHTML = renderBadges(photo);
    renderFaceBoxes();
    if (state.showFaceBoxes && !detailCache.has(photo.id)) {
        clearTimeout(detailTimer);
        detailTimer = setTimeout(() => loadDetail(photo.id), 150);
    }
}

const preloaded = [];
function preloadNeighbors() {
    // Warm the next/previous previews so stepping through feels instant.
    const idx = photoIndex(state.currentId);
    for (const i of [idx + 1, idx - 1]) {
        const photo = state.photos[i];
        if (!photo || !photo.preview_url) continue;
        const image = new Image();
        image.src = photo.preview_url;
        preloaded.push(image);
        if (preloaded.length > 6) preloaded.shift();
    }
}

// --- Info pane (right) + bottom toolbar: both act on the current photo ---

const detailCache = new Map(); // id -> /api/photos/{id} (score breakdown), refetched after edits
let detailTimer = null;

function renderInfo() {
    const photo = currentPhoto();
    renderToolbar(photo);
    qs("info-empty").hidden = !!photo;
    qs("info-body").hidden = !photo;
    if (!photo) return;

    qs("info-filename").textContent = photo.filename;
    qs("info-dims").textContent = [
        photo.width && photo.height ? `${photo.width} × ${photo.height}` : null,
        formatBytes(photo.file_size),
        (photo.extension || "").replace(".", "").toUpperCase() || null,
    ].filter(Boolean).join(" · ");
    qs("info-capture").textContent = photo.capture_date
        ? `Captured ${new Date(photo.capture_date).toLocaleString(undefined, { dateStyle: "long", timeStyle: "short" })}`
        : "No capture date";

    const label = photo.effective_quality_label;
    qs("info-quality-badge").innerHTML = `<span class="badge ${label}">${labelDisplay(label)}</span>${photo.is_manual_override ? ' <span class="manual-flag">manual</span>' : ""}`;
    qs("info-score").textContent = photo.overall_quality_score !== null && photo.overall_quality_score !== undefined
        ? `Score ${photo.overall_quality_score.toFixed(0)}` : "";
    qs("info-reasons").textContent = photo.reasons.filter((r) => r !== "MANUAL").map((r) => r.replace(/_/g, " ").toLowerCase()).join(" · ");
    qs("info-error").hidden = !photo.error_message;
    qs("info-error").textContent = photo.error_message || "";
    qs("info-folder").textContent = photo.directory;

    const locked = !isManagedPath(photo.directory);
    qs("info-locked").hidden = !locked;
    qs("infopanel").querySelectorAll("[data-rotate], [data-delete]").forEach((b) => { b.disabled = locked; });
    if (locked) {
        // Offer the folder's top-level branch from the folder pane (e.g. /Volumes/Fotos/Fotos),
        // which is what the user sees as "the library", not the photo's deepest subfolder.
        const root = buildFolderTree(state.otherDirectoryCounts, []).find((n) => underAny(photo.directory, [n.path]));
        const target = root ? root.path : photo.directory;
        qs("info-add-source").dataset.addSource = target;
        qs("info-add-source").textContent = `Add ${target} as source`;
    }

    qs("info-labels").querySelectorAll("button").forEach((b) => {
        b.classList.toggle("active", b.dataset.label ? photo.is_manual_override && b.dataset.label === label : !photo.is_manual_override);
    });
    qs("info-blur").querySelectorAll("button").forEach((b) => {
        b.classList.toggle("active", b.dataset.blurVerdict === photo.blur_verdict);
    });
    qs("info-blur-hint").textContent = photo.blur_verdict === "BLURRY"
        ? "you said “blurry” earlier — is it soft (keep) or bad blur?" : "your verdict, teaches the blur check";
    qs("info-flags").innerHTML = tagChips(photo, { long: true });
    qs("info-faces").textContent = photo.face_count === null || photo.face_count === undefined
        ? "Faces: not checked yet"
        : photo.face_count === 0 ? "No faces" : `${plural(photo.face_count, "face")}`;

    if (editingFace && editingFace.photoId !== photo.id) editingFace = null;
    renderMetrics(detailCache.get(photo.id));
    renderInfoPeople(detailCache.get(photo.id));
    loadFileMetaSoon(photo.id);
    clearTimeout(detailTimer);
    if (!detailCache.has(photo.id)) {
        // Debounced: holding an arrow key shouldn't fire a request per photo passed.
        detailTimer = setTimeout(() => loadDetail(photo.id), 150);
    }
}

async function loadDetail(id) {
    try {
        const seen = faceChanges;
        const detail = await api(`/api/photos/${id}`);
        if (seen !== faceChanges) return loadDetail(id); // may be from before a face was corrected
        detailCache.set(id, detail);
        if (detailCache.size > 200) detailCache.delete(detailCache.keys().next().value);
        if (state.currentId === id) {
            renderMetrics(detail);
            renderInfoPeople(detail);
            if (state.lightboxOpen) renderFaceBoxes();
        }
    } catch (e) { /* the summary is still shown */ }
}

function renderMetrics(detail) {
    const qa = detail && detail.quality_analysis;
    const rows = qa ? [
        ["Sharpness", qa.blur_score],
        ["Exposure", qa.exposure_score],
        ["Contrast", qa.contrast_score],
        ["Resolution", qa.resolution_score],
        ["Perceptual", qa.perceptual_quality_score],
    ].filter(([, v]) => v !== null && v !== undefined) : [];
    const cells = rows.map(([k, v]) => [k, Number(v).toFixed(0), ""]);
    // The new measure (0-1, shown as 0-100), still on trial against the old "Sharpness".
    const photo = currentPhoto();
    if (photo && photo.blur_probability !== null && photo.blur_probability !== undefined && !sb.modelOff("blur")) {
        cells.push(["Blurry (learned)", `${Math.round(photo.blur_probability * 100)}%`,
            "How likely the learned blur check thinks this photo is blurry"]);
    }
    if (qa && qa.sharpness_measured) {
        cells.push(["Focus (new)", qa.sharpness === null ? "–" : (qa.sharpness * 100).toFixed(0),
            qa.sharpness === null ? "Too little detail anywhere in the photo to tell" : "New blur check: how crisp the sharpest parts of the photo are"]);
    }
    qs("info-metrics").innerHTML = cells.map(([k, v, title]) => `<dt${title ? ` title="${title}"` : ""}>${k}</dt><dd>${v}</dd>`).join("");
}

function renderToolbar(photo) {
    qs("current-tools").classList.toggle("disabled", !photo);
    qs("toolbar-stars").querySelectorAll("button").forEach((b) => {
        b.classList.toggle("on", !!photo && !!photo.rating && Number(b.dataset.rate) <= photo.rating);
    });
    document.querySelectorAll(".flag-btn").forEach((b) => {
        b.classList.toggle("on", !!photo && photo.review_mark === b.dataset.mark);
    });
}

function onInfoClick(e) {
    const id = state.currentId;
    if (id === null) return;
    const t = e.target;
    const report = (promise) => promise && promise.catch((err) => sb.notify(err.message, { error: true }));
    let el;
    if ((el = t.closest("[data-face-id]"))) {
        openFaceEditor(Number(el.dataset.faceId));
        return;
    } else if ((el = t.closest("[data-face-action]"))) {
        correctFace(el.dataset.faceAction);
    } else if ((el = t.closest("[data-dismiss]"))) {
        dismissTag(Number(el.dataset.photo), el.dataset.dismiss);
    } else if (t.closest("[data-reveal]")) {
        revealInFinder(id);
    } else if ((el = t.closest("[data-add-source]"))) {
        report(addSourceFolder(el.dataset.addSource));
    } else if ((el = t.closest("[data-label]"))) {
        report(setQuality(id, el.dataset.label));
    } else if (t.closest("[data-reset]")) {
        report(resetQuality(id));
    } else if ((el = t.closest("[data-blur-verdict]"))) {
        setBlurVerdict(id, el.dataset.blurVerdict);
    } else if (t.closest("[data-delete]")) {
        openDeleteModal(id);
    } else if (t.closest("[data-rename]")) {
        openRenameModal([id]);
    } else if (t.closest("[data-edit-metadata]")) {
        openMetaModal([id]);
    } else if ((el = t.closest("[data-rotate]"))) {
        rotatePhoto(id, el.dataset.direction);
    } else if ((el = t.closest("[data-apply-rotation]"))) {
        applyRotationSuggestion(id, Number(el.dataset.degrees));
    } else if ((el = t.closest("[data-dup-group]"))) {
        showDuplicateGroup(el.dataset.dupGroup, el.dataset.dupStatus, el.dataset.dupSize);
    }
    const button = t.closest("button");
    if (button) button.blur();
}

async function revealInFinder(id) {
    try {
        await api(`/api/photos/${id}/reveal`, { method: "POST" });
    } catch (e) {
        sb.notify(e.message, { error: true });
    }
}

// --- Filters, collections, search, pane toggles ---

// Only what the filter bar shows: "Judge focus" sets a hidden filter of its own.
function activeFilterCount() {
    return FILTER_SELECTS.filter((id) => qs(id).value && !qs(id).hidden).length;
}

function activeCollection() {
    if (state.directory || state.duplicateGroupFilter || state.people.length || state.album !== null) return null;
    const setFilters = Object.fromEntries(FILTER_SELECTS.filter((id) => qs(id).value).map((id) => [id, qs(id).value]));
    const setKeys = Object.keys(setFilters);
    for (const [key, c] of Object.entries(COLLECTIONS)) {
        const keys = Object.keys(c.filters);
        if (keys.length === setKeys.length && keys.every((k) => setFilters[k] === c.filters[k])) return key;
    }
    return null;
}

function updateChrome() {
    const count = activeFilterCount();
    const badge = qs("filter-count");
    badge.hidden = count === 0;
    badge.textContent = count;
    FILTER_SELECTS.forEach((id) => qs(id).classList.toggle("is-set", !!qs(id).value));

    const collection = activeCollection();
    document.querySelectorAll("[data-collection]").forEach((row) => row.classList.toggle("active", row.dataset.collection === collection));

    let title;
    const names = personNames(state.people);
    const album = currentAlbum();
    if (state.duplicateGroupFilter) title = "Duplicate group";
    else if (album) title = album.name;
    else if (names.length) title = names.length === 1 ? names[0] : `${names.slice(0, -1).join(", ")} & ${names[names.length - 1]}`;
    else if (state.directory) title = state.directory.split("/").filter(Boolean).pop() || state.directory;
    else if (collection) title = COLLECTIONS[collection].title;
    else title = "All Photos";
    qs("content-title").textContent = title;

    const notes = [];
    if (names.length && state.directory) notes.push(`with ${names.join(" & ")}`);
    if (state.directory && !state.includeSubfolders) notes.push("without subfolders");
    if (count && collection === null) notes.push(`${count} filter${count === 1 ? "" : "s"}`);
    if (state.search) {
        notes.push(state.contentMatches
            ? `“${state.search}” · ${plural(state.contentMatches, "photo")} by what they show`
            : `“${state.search}”`);
    }
    qs("content-subtitle").textContent = notes.join(" · ");
}

function onFiltersChanged() {
    state.allMatchingSelected = false; // the selection no longer equals "everything matching"
    if (!state.directory) qs("event-banner").hidden = true; // it's about a folder
    updateChrome();
    return loadPhotos(true);
}

function selectCollection(key) {
    const c = COLLECTIONS[key];
    FILTER_SELECTS.forEach((id) => { qs(id).value = c.filters[id] || ""; });
    if (c.sort) qs("sort-select").value = c.sort;
    state.directory = "";
    state.people = [];
    state.album = null;
    renderPeople();
    renderAlbums();
    if (state.duplicateGroupFilter) clearDuplicateGroup(false);
    renderFolderTree();
    onFiltersChanged();
}

// Tools → Models (models.js) turned a model on or off: the filters and sort order of a
// model now off are cleared, and the photos and sidebar are drawn again.
const MODEL_FILTERS = { rotation: ["filter-rotation"], blur: ["filter-blur", "filter-badblur"], faces: ["filter-faces"] };
function onModelsChanged() {
    Object.entries(MODEL_FILTERS).forEach(([model, ids]) => {
        if (sb.modelOff(model)) ids.forEach((id) => { qs(id).value = ""; });
    });
    const sort = qs("sort-select");
    if (sort.selectedOptions[0] && sort.selectedOptions[0].disabled) sort.value = "capture_date_desc";
    if (sb.modelOff("faces")) state.people = [];
    renderPeople();
    onFiltersChanged();
    if (!sb.modelOff("faces")) refreshPeople().then(pollFaceStatus).catch(() => {});
    pollRotationStatus();
    pollBlurStatus();
    pollContentStatus();
}
window.sbLibrary = { onModelsChanged };

function resetFilters() {
    FILTER_SELECTS.forEach((id) => { qs(id).value = ""; });
    onFiltersChanged();
}

let searchTimer = null;
function applySearch() {
    clearTimeout(searchTimer);
    const value = qs("search-input").value.trim();
    if (value === state.search) return;
    state.search = value;
    onFiltersChanged();
}

function onSearchInput() {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(applySearch, 250);
}

// "#" in the search field suggests people (favorites first) and keywords; the pick
// replaces what was typed after the "#".
const suggest = { items: [], index: 0, keywords: null };

function hashTagAtCaret() {
    const input = qs("search-input");
    const before = input.value.slice(0, input.selectionStart);
    const at = before.lastIndexOf("#");
    if (at < 0 || (at > 0 && !/[\s-]/.test(before[at - 1]))) return null;
    const typed = before.slice(at + 1);
    if (/\s(AND|OR|NOT|UND|ODER|NICHT)(\s|$)|#/.test(typed)) return null;
    return { start: at, typed };
}

async function updateSearchSuggest() {
    const tag = hashTagAtCaret();
    if (!tag) { hideSearchSuggest(); return; }
    if (suggest.keywords === null) {
        suggest.keywords = [];
        try { suggest.keywords = (await api("/api/training/keywords/list")).keywords; } catch (e) { /* people only */ }
    }
    const typed = tag.typed.trim().toLocaleLowerCase();
    const startsWith = (p) => Number(p.name.toLocaleLowerCase().startsWith(typed));
    const named = people.list
        .filter((p) => p.name.toLocaleLowerCase().includes(typed))
        // Names starting with what was typed first, then favorites, then A-Z.
        .sort((a, b) => (startsWith(b) - startsWith(a)) || (b.favorite - a.favorite) || a.name.localeCompare(b.name))
        .slice(0, 8)
        .map((p) => ({ label: p.name, value: p.name, kind: p.favorite ? "★ person" : "person" }));
    const words = suggest.keywords
        .filter((k) => typed && (k.label.toLocaleLowerCase().includes(typed) || k.key.includes(typed)))
        .slice(0, 4)
        .map((k) => ({ label: k.label, value: k.label, kind: `keyword · ${k.en}` }));
    suggest.items = [...named, ...words];
    suggest.index = 0;
    suggest.tag = tag;
    if (!suggest.items.length) { hideSearchSuggest(); return; }
    renderSearchSuggest();
}

function renderSearchSuggest() {
    const box = qs("search-suggest");
    box.innerHTML = suggest.items.map((it, i) => `<button type="button" role="option" class="search-suggest-item${i === suggest.index ? " active" : ""}" data-suggest="${i}">
        <span>#${esc(it.label)}</span><span class="search-suggest-kind">${esc(it.kind)}</span></button>`).join("")
        + '<div class="search-suggest-hint">Combine: #Alice AND #Ben · OR · NOT</div>';
    box.hidden = false;
}

function hideSearchSuggest() {
    qs("search-suggest").hidden = true;
    suggest.items = [];
}

function pickSearchSuggest(i) {
    const it = suggest.items[i];
    if (!it) return;
    const input = qs("search-input");
    const { start } = suggest.tag;
    const rest = input.value.slice(input.selectionStart);
    const head = `${input.value.slice(0, start)}#${it.value} `;
    input.value = head + rest.replace(/^\S*\s?/, "");
    input.setSelectionRange(head.length, head.length);
    hideSearchSuggest();
    input.focus();
    applySearch();
}

function isNarrow() { return window.matchMedia("(max-width: 900px)").matches; }

function setPane(name, visible) {
    const cls = { sidebar: "sidebar-collapsed", info: "info-collapsed" }[name];
    qs("app").classList.toggle(cls, !visible);
    qs(name === "sidebar" ? "toggle-sidebar-btn" : "toggle-info-btn").setAttribute("aria-pressed", String(visible));
    if (!isNarrow()) savePref(`${name}Visible`, visible);
}

function togglePane(name) {
    const cls = { sidebar: "sidebar-collapsed", info: "info-collapsed" }[name];
    setPane(name, qs("app").classList.contains(cls));
}

// The left pane's width, dragged by its right edge; null is the default. The limits are
// those of --side-col in app.css.
function setSidebarWidth(px) {
    if (px === null) qs("app").style.removeProperty("--sidebar-w");
    else qs("app").style.setProperty("--sidebar-w", `${px}px`);
}

function maxSidebarWidth() {
    return Math.max(200, Math.min(500, window.innerWidth - qs("app").querySelector(".infopanel").offsetWidth - 360));
}

function resizeSidebar(px) {
    const width = Math.round(Math.max(200, Math.min(maxSidebarWidth(), px)));
    setSidebarWidth(width);
    return width;
}

function bindSidebarResize() {
    const handle = qs("side-resize");
    let width = null; // set once a drag has moved, so a plain click saves nothing
    handle.addEventListener("pointerdown", (e) => {
        if (e.button !== 0) return;
        e.preventDefault(); // no text selection; the arrow keys stay with the photos
        handle.setPointerCapture(e.pointerId);
        handle.classList.add("dragging");
    });
    handle.addEventListener("pointermove", (e) => {
        if (handle.hasPointerCapture(e.pointerId)) width = resizeSidebar(e.clientX);
    });
    handle.addEventListener("lostpointercapture", () => {
        handle.classList.remove("dragging");
        if (width !== null) savePref("sidebarWidth", width);
        width = null;
    });
    handle.addEventListener("dblclick", () => { setSidebarWidth(null); savePref("sidebarWidth", null); });
    handle.addEventListener("keydown", (e) => {
        if (e.metaKey || e.ctrlKey || e.altKey) return;
        const now = qs("sidebar").offsetWidth;
        const step = e.shiftKey ? 50 : 10;
        const to = { ArrowLeft: now - step, ArrowRight: now + step, ArrowUp: now, ArrowDown: now, Home: 200, End: 500 }[e.key];
        if (to === undefined) return;
        e.preventDefault();
        e.stopPropagation(); // not the grid's arrow keys
        if (to !== now) savePref("sidebarWidth", resizeSidebar(to));
    });
    new ResizeObserver(() => {
        handle.setAttribute("aria-valuenow", String(qs("sidebar").offsetWidth));
        handle.setAttribute("aria-valuemax", String(maxSidebarWidth()));
    }).observe(qs("sidebar"));
}

function setFiltersVisible(visible) {
    qs("filter-panel").hidden = !visible;
    qs("toggle-filters-btn").setAttribute("aria-pressed", String(visible));
    savePref("filtersVisible", visible);
}

function setCellSize(px) {
    document.documentElement.style.setProperty("--cell-size", `${px}px`);
    savePref("cellSize", px);
}

function restoreLayout() {
    const narrow = isNarrow();
    setPane("sidebar", narrow ? false : loadPref("sidebarVisible", true));
    setPane("info", narrow ? false : loadPref("infoVisible", true));
    setSidebarWidth(loadPref("sidebarWidth", null));
    setFiltersVisible(loadPref("filtersVisible", false));
    const size = loadPref("cellSize", 230);
    qs("cell-size").value = size;
    setCellSize(size);
    document.querySelectorAll(".side-section.collapsible").forEach((section) => {
        if (loadPref(`closed.${section.dataset.section}`, "defaultClosed" in section.dataset)) section.classList.add("closed");
    });
}

// --- Keyboard shortcuts ---

function isTextEntryTarget(el) {
    if (!el || el === document.body) return false;
    if (el.tagName === "TEXTAREA" || el.tagName === "SELECT" || el.isContentEditable) return true;
    if (el.tagName === "INPUT") {
        const type = (el.getAttribute("type") || "text").toLowerCase();
        return !["checkbox", "radio", "button", "submit", "reset"].includes(type);
    }
    return false;
}

function setToolsMenu(open) {
    qs("tools-menu").hidden = !open;
    qs("tools-btn").setAttribute("aria-expanded", String(open));
    qs("tools-backdrop").hidden = !open;
    // The dimming layer stops the mouse; inert also keeps Tab and Enter out of the page.
    qs("app").querySelectorAll(":scope > header, :scope > aside, :scope > main, :scope > .side-resize").forEach((el) => { el.inert = open; });
}

function deleteDialogOpen() {
    return !qs("delete-modal-backdrop").hidden || !qs("bulk-delete-modal-backdrop").hidden
        || !qs("sync-modal-backdrop").hidden || !qs("folder-modal-backdrop").hidden
        || !qs("blur-modal-backdrop").hidden || !qs("rename-modal-backdrop").hidden || !qs("meta-modal-backdrop").hidden
        || !qs("faces-modal-backdrop").hidden || !qs("storage-modal-backdrop").hidden || !qs("models-modal-backdrop").hidden;
}

function onKeyDown(e) {
    // The open Tools menu covers the page: no shortcut acts behind it.
    if (!qs("tools-menu").hidden) {
        if (e.key === "Escape") setToolsMenu(false);
        return;
    }
    if (e.key === "ContextMenu" || (e.shiftKey && e.key === "F10")) {
        if (!isTextEntryTarget(e.target) && !deleteDialogOpen() && openContextMenuFromKeyboard()) e.preventDefault();
        return;
    }
    if (e.key === "Escape" && !qs("ctx-menu").hidden) { closeContextMenu(); return; }
    if (e.key === "Escape") {
        if (e.target === qs("search-input")) {
            if (qs("search-input").value) { qs("search-input").value = ""; onSearchInput(); } else qs("search-input").blur();
            return;
        }
        if (!qs("shortcuts-popover").hidden) { qs("shortcuts-popover").hidden = true; return; }
        if (!qs("storage-modal-backdrop").hidden) { window.sbStorage.close(); return; }
        if (!qs("models-modal-backdrop").hidden) { window.sbModels.close(); return; }
        if (!deleteDialogOpen() && !state.lightboxOpen && state.selectedIds.size > 0 && !isTextEntryTarget(e.target)) {
            clearSelection();
            return;
        }
        if (!qs("faces-modal-backdrop").hidden) closeFacesModal();
        else if (editingFace && e.target === qs("face-editor-name")) { editingFace = null; renderInfo(); }
        else if (!qs("meta-modal-backdrop").hidden) closeMetaModal();
        else if (!qs("rename-modal-backdrop").hidden) closeRenameModal();
        else if (!qs("blur-modal-backdrop").hidden) closeBlurModal();
        else if (!qs("folder-modal-backdrop").hidden) closeFolderModal();
        else if (!qs("sync-modal-backdrop").hidden) closeSyncModal();
        else if (!qs("bulk-delete-modal-backdrop").hidden) closeBulkDeleteModal();
        else if (!qs("delete-modal-backdrop").hidden) closeDeleteModal();
        else if (state.lightboxOpen) closeLightbox();
        return;
    }
    // Cmd/Ctrl+A selects everything matching, Shift+Cmd/Ctrl+A deselects -- unless typing.
    if ((e.metaKey || e.ctrlKey) && !e.altKey && e.key.toLowerCase() === "a"
        && !isTextEntryTarget(e.target) && !deleteDialogOpen() && !state.lightboxOpen) {
        e.preventDefault();
        if (e.shiftKey) clearSelection(); else if (!e.repeat) selectAllMatching();
        return;
    }
    // Never hijack other browser/OS shortcuts (Cmd+R, Cmd+F, ...), typing, or an open dialog.
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    if (isTextEntryTarget(e.target) || deleteDialogOpen()) return;

    const key = e.key;
    if (key.startsWith("Arrow")) {
        e.preventDefault(); // stop the page scrolling under the highlight
        if (state.lightboxOpen && (key === "ArrowUp" || key === "ArrowDown")) return;
        const rowLength = state.lightboxOpen ? 1 : gridColumns();
        moveCurrent({ ArrowLeft: -1, ArrowRight: 1, ArrowUp: -rowLength, ArrowDown: rowLength }[key],
            { extend: e.shiftKey && !state.lightboxOpen });
        return;
    }

    // Everything below acts once per physical keypress, so holding a key down can't
    // flip a mark on and off.
    if (e.repeat) return;

    // The keys below are the user's (js/keymap.js, Tools → Keyboard shortcuts).
    const keys = sb.keys;
    const onPage = e.target === document.body || e.target === document.documentElement;
    if (keys.is("photos.view", e) && onPage) {
        e.preventDefault();
        if (state.lightboxOpen) closeLightbox(); else openLightbox();
        return;
    }

    // Layout keys work even with no photo selected (not inside the large view).
    if (!state.lightboxOpen) {
        if (keys.is("photos.search", e)) { e.preventDefault(); qs("search-input").focus(); qs("search-input").select(); return; }
        if (keys.is("photos.filters", e)) { e.preventDefault(); setFiltersVisible(qs("filter-panel").hidden); return; }
        if (keys.is("photos.folders", e)) { e.preventDefault(); togglePane("sidebar"); return; }
        if (keys.is("photos.info", e)) { e.preventDefault(); togglePane("info"); return; }
    }

    const id = state.currentId;
    if (id === null) return;
    const rating = [1, 2, 3, 4, 5].find((n) => keys.is(`photos.rate${n}`, e));
    const verdict = ["SHARP", "SOFT", "BAD"].find((v) => keys.is(`blur.${v.toLowerCase()}`, e));
    if (keys.is("photos.markDelete", e)) {
        e.preventDefault();
        setMark(id, "DELETE");
    } else if (keys.is("photos.markKeep", e)) {
        e.preventDefault();
        setMark(id, "KEEP");
    } else if (rating) {
        e.preventDefault();
        setRating(id, rating);
    } else if (keys.is("photos.rate0", e)) {
        e.preventDefault();
        setRating(id, null);
    } else if (verdict) {
        e.preventDefault();
        setBlurVerdict(id, verdict);
    } else if (keys.is("photos.resetQuality", e)) {
        e.preventDefault();
        resetQuality(id).catch((err) => sb.notify(err.message, { error: true }));
    } else if (keys.is("photos.delete", e)) {
        // Opens the confirmation dialog; it never deletes by itself.
        e.preventDefault();
        openDeleteModal(id);
    }
}

async function openDeleteModal(id) {
    try {
        const info = await api(`/api/photos/${id}/request-delete`, { method: "POST" });
        state.pendingDelete = { photoId: id, auditId: info.audit_id };
        qs("delete-modal-filename").textContent = info.filename;
        qs("delete-modal-path").textContent = info.path;
        qs("delete-modal-size").textContent = formatBytes(info.file_size);
        const thumbImg = qs("delete-modal-thumb");
        if (info.thumbnail_url) {
            thumbImg.src = info.thumbnail_url;
            thumbImg.hidden = false;
        } else {
            thumbImg.hidden = true;
        }
        qs("delete-modal-error").hidden = true;
        qs("delete-modal-keepwarn").hidden = info.review_mark !== "KEEP";
        qs("delete-modal-backdrop").hidden = false;
        // Deliberately focus Cancel, not the destructive action: opening this dialog
        // must never leave a stray Enter/Space keypress one step from an irreversible
        // delete (spec section 18 — no keypress may bind directly to deletion).
        qs("delete-modal-cancel").focus();

        // The confirm button is armed only after a short delay, so no double-click,
        // stray synthetic event, or accidental rapid input right as the dialog opens
        // can ever be mistaken for a deliberate confirmation.
        const confirmBtn = qs("delete-modal-confirm");
        confirmBtn.disabled = true;
        clearTimeout(state.armDeleteTimer);
        state.armDeleteTimer = setTimeout(() => {
            if (state.pendingDelete && String(state.pendingDelete.photoId) === String(id)) {
                confirmBtn.disabled = false;
            }
        }, 400);
    } catch (e) {
        sb.notify(e.message, { error: true });
    }
}

function closeDeleteModal() {
    clearTimeout(state.armDeleteTimer);
    state.pendingDelete = null;
    qs("delete-modal-backdrop").hidden = true;
    qs("delete-modal-confirm").disabled = true;
}

async function confirmDelete() {
    if (!state.pendingDelete) return;
    const { photoId, auditId } = state.pendingDelete;
    const confirmBtn = qs("delete-modal-confirm");
    if (confirmBtn.disabled) return; // not armed yet -- ignore
    confirmBtn.disabled = true;
    try {
        await api(`/api/photos/${photoId}/confirm-delete`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ audit_id: auditId }),
        });
        closeDeleteModal();
        const deletedId = Number(photoId);
        const idx = photoIndex(deletedId);
        const neighbour = state.photos[idx + 1] || state.photos[idx - 1] || null;
        state.photos = state.photos.filter((p) => p.id !== deletedId);
        if (state.currentId === deletedId) state.currentId = neighbour ? neighbour.id : null;
        renderGrid();
        if (state.lightboxOpen) renderLightbox();
        else if (state.currentId !== null) setCurrent(state.currentId);
        await Promise.all([refreshStats(), refreshFacets()]);
    } catch (e) {
        qs("delete-modal-error").textContent = e.message;
        qs("delete-modal-error").hidden = false;
    } finally {
        confirmBtn.disabled = false;
    }
}

function formatBytes(bytes) {
    if (bytes === null || bytes === undefined) return "";
    const units = ["B", "KB", "MB", "GB"];
    let value = bytes;
    let unit = 0;
    while (value >= 1024 && unit < units.length - 1) {
        value /= 1024;
        unit += 1;
    }
    return `${value.toFixed(unit === 0 ? 0 : 1)} ${units[unit]}`;
}

async function setQuality(id, label) {
    detailCache.delete(id);
    const updated = await api(`/api/photos/${id}/quality`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ quality_label: label }),
    });
    patchLocalPhoto(id, updated);
    refreshStats();
}

async function resetQuality(id) {
    const updated = await api(`/api/photos/${id}/quality/reset`, { method: "POST" });
    patchLocalPhoto(id, updated);
    refreshStats();
}

function patchLocalPhoto(id, updated) {
    updatePhotoFields(id, updated);
}

// --- Multi-select + bulk labeling (deletion always stays single-photo/confirmed) ---

function toggleSelect(id, checked) {
    const numId = Number(id);
    state.allMatchingSelected = false;
    if (checked) {
        state.selectedIds.add(numId);
    } else {
        state.selectedIds.delete(numId);
    }
    const card = document.querySelector(`.card[data-photo-id="${id}"]`);
    if (card) card.classList.toggle("selected", checked);
    updateBulkToolbar();
}

// Selects/deselects one photo and updates its card in place (checkbox included).
function setSelected(id, on, { toolbar = true } = {}) {
    state.allMatchingSelected = false;
    if (on) state.selectedIds.add(id); else state.selectedIds.delete(id);
    const card = cardEl(id);
    if (card) {
        card.classList.toggle("selected", on);
        const box = card.querySelector("[data-select]");
        if (box) box.checked = on;
    }
    if (toolbar) updateBulkToolbar();
}

// Finder/Lightroom-style ranges. The anchor is the photo last clicked or moved to without
// Shift; a Shift range covers the loaded photos from the anchor to the target, on top of
// what was selected before. Moving the range's end takes back what the previous range
// added, so Shift-clicking closer to the anchor shrinks the selection again.
function setAnchor(id) {
    state.selectionAnchor = id;
    state.shiftRange = new Set();
}

function selectRangeTo(id) {
    if (state.selectionAnchor === null || photoIndex(state.selectionAnchor) === -1) {
        setAnchor(state.currentId !== null && photoIndex(state.currentId) !== -1 ? state.currentId : id);
    }
    const a = photoIndex(state.selectionAnchor);
    const b = photoIndex(id);
    if (b === -1) return;
    state.shiftRange.forEach((rid) => setSelected(rid, false, { toolbar: false }));
    const added = new Set();
    for (let i = Math.min(a, b); i <= Math.max(a, b); i++) {
        const rid = state.photos[i].id;
        if (!state.selectedIds.has(rid)) {
            added.add(rid);
            setSelected(rid, true, { toolbar: false });
        }
    }
    state.shiftRange = added;
    state.allMatchingSelected = false;
    updateBulkToolbar();
}

function clearSelection() {
    state.selectedIds.clear();
    state.shiftRange = new Set();
    state.allMatchingSelected = false;
    qs("select-status").textContent = "";
    renderGrid();
}

function updateBulkToolbar() {
    const toolbar = qs("bulk-toolbar");
    const count = state.selectedIds.size;
    const scroller = qs("grid-scroll");
    const gridTop = scroller.offsetTop;
    if (count === 0) state.allMatchingSelected = false;
    toolbar.hidden = count === 0;
    const tooMany = count > state.bulkLimit ? ` (one action handles up to ${state.bulkLimit.toLocaleString()})` : "";
    qs("bulk-selection-count").textContent = `${count.toLocaleString()} selected${tooMany}`;
    if (count === 0) qs("select-status").textContent = "";
    // The toolbar checkbox stands for "everything matching": ticked after Select all,
    // half-ticked for a partial selection.
    const box = qs("select-all-loaded");
    box.checked = state.allMatchingSelected;
    box.indeterminate = count > 0 && !state.allMatchingSelected;
    qs("deselect-all-btn").hidden = count === 0;
    qs("bulk-album-remove-btn").hidden = state.album === null;
    qs("grid").classList.toggle("has-selection", count > 0);
    // The bar opening or closing moves the grid's top edge: scroll by as much, so the photos
    // stay where they were on screen (and the next click lands where it was aimed).
    if (scroller.offsetTop !== gridTop) scroller.scrollTop += scroller.offsetTop - gridTop;
}

function onSelectAllCheckbox() {
    if (state.selectedIds.size > 0) clearSelection(); else selectAllMatching();
}

async function bulkSetLabel(label) {
    if (state.selectedIds.size === 0) return;
    try {
        await api("/api/photos/bulk-quality", {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ photo_ids: Array.from(state.selectedIds), quality_label: label }),
        });
        state.selectedIds.clear();
        await Promise.all([refreshStats(), loadPhotos(true)]);
    } catch (e) {
        sb.notify(e.message, { error: true });
    }
}

async function bulkReset() {
    if (state.selectedIds.size === 0) return;
    try {
        await api("/api/photos/bulk-quality/reset", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ photo_ids: Array.from(state.selectedIds) }),
        });
        state.selectedIds.clear();
        await Promise.all([refreshStats(), loadPhotos(true)]);
    } catch (e) {
        sb.notify(e.message, { error: true });
    }
}

// --- Select everything that matches the current filters (not just what's loaded) ---

function updateSelectBar() {
    const total = state.total;
    qs("select-all-matching-btn").hidden = total === 0;
    const position = state.currentId !== null && photoIndex(state.currentId) !== -1
        ? `${(photoIndex(state.currentId) + 1).toLocaleString()} of ` : "";
    qs("match-summary").textContent = `${position}${total.toLocaleString()} photo${total === 1 ? "" : "s"}`;
    qs("select-all-matching-btn").textContent = total > state.bulkLimit
        ? `Select the first ${state.bulkLimit.toLocaleString()}`
        : `Select all ${total.toLocaleString()}`;
}

async function selectAllMatching() {
    const btn = qs("select-all-matching-btn");
    const status = qs("select-status");
    btn.disabled = true;
    status.textContent = "Selecting…";
    try {
        // Walk the very same query the grid shows (same filters, same sort) a page at a
        // time, until we have everything or hit what one bulk action can take.
        const params = currentFilters();
        const ids = [];
        let total = state.total;
        for (let page = 1; ids.length < Math.min(total, state.bulkLimit); page++) {
            params.set("page", page);
            params.set("page_size", 500);
            const data = await api(`/api/photos?${params.toString()}`);
            total = data.total;
            if (data.photos.length === 0) break;
            data.photos.forEach((p) => ids.push(p.id));
        }
        const chosen = ids.slice(0, state.bulkLimit);
        chosen.forEach((id) => state.selectedIds.add(id));
        state.shiftRange = new Set(); // a later Shift-click must not take any of these back
        state.allMatchingSelected = true;
        renderGrid();
        status.textContent = total > chosen.length
            ? `Selected the first ${chosen.length.toLocaleString()} of ${total.toLocaleString()} — one action handles up to ${state.bulkLimit.toLocaleString()}.`
            : `Selected all ${chosen.length.toLocaleString()}.`;
    } catch (e) {
        status.textContent = "";
        sb.notify(e.message, { error: true });
    } finally {
        btn.disabled = false;
    }
}

// --- Albums: the user's own sets of photos, kept in the app's database only ---

function currentAlbum() {
    return state.album === null ? null : state.albums.find((a) => a.id === state.album) || null;
}

async function refreshAlbums() {
    const data = await api("/api/albums");
    state.albums = data.albums;
    const gone = state.album !== null && !currentAlbum();
    if (gone) state.album = null; // deleted meanwhile
    renderAlbums();
    if (gone) onFiltersChanged(); else updateChrome();
}

const ALBUM_ICON = '<svg class="album-icon" viewBox="0 0 20 20" aria-hidden="true"><rect x="3.5" y="5.5" width="13" height="11" rx="1.5"/><path d="M5.5 3.5h9"/></svg>';

function renderAlbums() {
    qs("album-list").innerHTML = state.albums.map((a) => `
        <button class="side-row album-row${state.album === a.id ? " active" : ""}" data-album="${a.id}" title="${esc(a.name)}: ${plural(a.count, "photo")}">
            ${ALBUM_ICON}<span class="side-label">${esc(a.name)}</span><span class="side-count">${a.count.toLocaleString()}</span>
            <span class="album-action" data-album-rename="${a.id}" title="Rename album">&#9998;</span>
            <span class="album-action" data-album-delete="${a.id}" title="Delete album (its photos stay)">&#10005;</span>
        </button>`).join("");
    qs("albums-empty").hidden = state.albums.length > 0;
    qs("albums-count").textContent = state.albums.length ? state.albums.length.toLocaleString() : "";
    qs("bulk-album-select").innerHTML = '<option value="">Add to&hellip;</option>'
        + state.albums.map((a) => `<option value="${a.id}">${esc(a.name)}</option>`).join("")
        + '<option value="new">New album&hellip;</option>';
}

function selectAlbum(id) {
    FILTER_SELECTS.forEach((f) => { qs(f).value = ""; });
    state.directory = "";
    state.people = [];
    state.album = id;
    renderPeople();
    renderAlbums();
    if (state.duplicateGroupFilter) clearDuplicateGroup(false);
    renderFolderTree();
    updateBulkToolbar();
    onFiltersChanged();
}

function onAlbumsClick(e) {
    const rename = e.target.closest("[data-album-rename]");
    const remove = e.target.closest("[data-album-delete]");
    const fail = (err) => sb.notify(err.message, { error: true });
    if (rename) { e.stopPropagation(); renameAlbum(Number(rename.dataset.albumRename)).catch(fail); return; }
    if (remove) { e.stopPropagation(); deleteAlbum(Number(remove.dataset.albumDelete)).catch(fail); return; }
    const row = e.target.closest("[data-album]");
    if (!row) return;
    row.blur();
    selectAlbum(Number(row.dataset.album));
}

function sendJSON(method, body) {
    return { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
}

// Returns the new album, or null when the user cancelled.
async function createAlbum() {
    const name = (prompt("Name of the new album:") || "").trim();
    if (!name) return null;
    const album = await api("/api/albums", sendJSON("POST", { name }));
    await refreshAlbums();
    sb.notify(`Album “${album.name}” created.`);
    return album;
}

async function renameAlbum(id) {
    const album = state.albums.find((a) => a.id === id);
    if (!album) return;
    const name = (prompt("New name for the album:", album.name) || "").trim();
    if (!name || name === album.name) return;
    await api(`/api/albums/${id}`, sendJSON("PATCH", { name }));
    await refreshAlbums();
}

async function deleteAlbum(id) {
    const album = state.albums.find((a) => a.id === id);
    if (!album) return;
    if (!confirm(`Delete the album “${album.name}”?\n\nOnly the album is removed. Its ${plural(album.count, "photo")} stay in the library, and no file is touched.`)) return;
    await api(`/api/albums/${id}`, { method: "DELETE" });
    await refreshAlbums(); // leaves the album's view if it was open
    sb.notify(`Album “${album.name}” deleted. Its photos are still in the library.`);
}

// `ids` defaults to the selection; the right-click menu passes the photo(s) it was opened on.
async function bulkAddToAlbum(value, ids = Array.from(state.selectedIds)) {
    if (!value || ids.length === 0) return;
    try {
        const album = value === "new" ? await createAlbum() : state.albums.find((a) => a.id === Number(value));
        if (!album) return;
        const result = await api(`/api/albums/${album.id}/photos`, sendJSON("POST", { photo_ids: ids }));
        const notes = [];
        if (result.already) notes.push(`${result.already.toLocaleString()} already in it`);
        if (result.skipped) notes.push(`${result.skipped.toLocaleString()} no longer available`);
        sb.notify(`Added ${plural(result.added, "photo")} to “${album.name}”${notes.length ? ` (${notes.join(", ")})` : ""}.`);
        await refreshAlbums();
        if (state.album === album.id) await loadPhotos(true);
    } catch (e) {
        sb.notify(e.message, { error: true });
    }
}

async function bulkRemoveFromAlbum(ids = Array.from(state.selectedIds)) {
    const album = currentAlbum();
    if (!album || ids.length === 0) return;
    try {
        const result = await api(`/api/albums/${album.id}/photos/remove`, sendJSON("POST", { photo_ids: ids }));
        sb.notify(`Removed ${plural(result.removed, "photo")} from “${album.name}”. The photos themselves stay.`);
        ids.forEach((id) => state.selectedIds.delete(id)); // only the removed ones leave the selection
        await Promise.all([refreshAlbums(), loadPhotos(true)]);
    } catch (e) {
        sb.notify(e.message, { error: true });
    }
}

// --- Right-click menu on a photo: add it (or the whole selection it is part of) to an album ---

let ctxIds = [];
let ctxPhotoId = null; // the photo the menu was opened on
let ctxShow = null; // the folder, album or person it was opened on, as filters for /api/photos

function closeContextMenu() {
    const menu = qs("ctx-menu");
    if (menu.hidden) return;
    const hadFocus = menu.contains(document.activeElement);
    menu.hidden = true;
    ctxIds = [];
    ctxPhotoId = null;
    ctxShow = null;
    if (hadFocus) document.activeElement.blur();
}

// A photo inside the selection acts for the whole selection; any other photo acts alone.
// The selection itself is never changed by opening the menu.
function contextTargetIds(id) {
    return state.selectedIds.has(id) ? Array.from(state.selectedIds) : [id];
}

function openContextMenu(id, x, y, { focus = false } = {}) {
    ctxIds = contextTargetIds(id);
    ctxPhotoId = id;
    ctxShow = null;
    const album = currentAlbum();
    const menu = qs("ctx-menu");
    const what = ctxIds.length > 1 ? ` (${plural(ctxIds.length, "photo")})` : "";
    const clicked = state.photos[photoIndex(id)];
    const still = clicked && clicked.is_video
        ? `<div class="menu-heading">Video</div><button class="menu-item" role="menuitem" data-ctx-still="${clicked.id}"><span>Ghost Town&hellip;</span><small>A frame from your video with the passers-by gone</small></button>` : "";
    const show = `<button class="menu-item" role="menuitem" data-ctx-slideshow><span>Slideshow</span><small>${ctxIds.length > 1 ? `The ${plural(ctxIds.length, "selected photo")}` : "What the grid shows, from here on"}</small></button>`;
    menu.innerHTML = show + still + `<div class="menu-heading">Add to album${what}</div>`
        + state.albums.map((a) => `<button class="menu-item" role="menuitem" data-ctx-album="${a.id}">${esc(a.name)}</button>`).join("")
        + '<button class="menu-item" role="menuitem" data-ctx-album="new">New album&hellip;</button>'
        + (album ? `<div class="menu-heading">${esc(album.name)}</div><button class="menu-item" role="menuitem" data-ctx-remove>Remove from “${esc(album.name)}”</button>` : "");
    placeContextMenu(x, y, focus);
}

function placeContextMenu(x, y, focus = false) {
    const menu = qs("ctx-menu");
    // Measure while invisible, then keep the whole menu inside the viewport.
    menu.style.visibility = "hidden";
    menu.hidden = false;
    const margin = 8;
    const left = Math.max(margin, Math.min(x, window.innerWidth - menu.offsetWidth - margin));
    const top = Math.max(margin, Math.min(y, window.innerHeight - menu.offsetHeight - margin));
    menu.style.left = `${left}px`;
    menu.style.top = `${top}px`;
    menu.style.visibility = "";
    if (focus) menu.querySelector(".menu-item").focus();
}

function onContextMenuClick(e) {
    const item = e.target.closest(".menu-item");
    if (!item) return;
    const ids = ctxIds;
    const photoId = ctxPhotoId;
    const show = ctxShow;
    closeContextMenu();
    if ("ctxSlideshow" in item.dataset) {
        if (show) playPhotos(show);
        else playShown(photoId, ids.length > 1);
    } else if (item.dataset.ctxStill) window.open(`/video-still/${item.dataset.ctxStill}`, "_blank");
    else if (item.dataset.ctxAlbum) bulkAddToAlbum(item.dataset.ctxAlbum, ids);
    else if ("ctxRemove" in item.dataset) bulkRemoveFromAlbum(ids);
}

function onGridContextMenu(e) {
    if (e.shiftKey) return; // Shift+right-click keeps the browser's own menu
    const card = e.target.closest(".card");
    if (!card) return;
    e.preventDefault();
    openContextMenu(Number(card.dataset.photoId), e.clientX, e.clientY);
}

// Right-click on a folder, album or person in the left pane.
function onSourceContextMenu(e) {
    if (e.shiftKey) return;
    const row = e.target.closest("[data-folder], [data-album], [data-person]");
    if (!row) return;
    e.preventDefault();
    const { folder, album, person } = row.dataset;
    const show = new URLSearchParams({ sort: qs("sort-select").value });
    if (folder) {
        show.set("directory", folder);
        if (!state.includeSubfolders) show.set("subfolders", "false");
    } else if (album) show.set("album", album);
    else show.set("people", person);
    ctxIds = [];
    ctxPhotoId = null;
    ctxShow = show;
    qs("ctx-menu").innerHTML = `<div class="menu-heading">${esc(row.querySelector(".tree-name, .side-label").textContent)}</div>
        <button class="menu-item" role="menuitem" data-ctx-slideshow>Slideshow</button>`;
    placeContextMenu(e.clientX, e.clientY);
}

// --- Slide show (js/viewer.js) ---

// params: filters for /api/photos, as in currentFilters().
function playPhotos(params, options = {}) {
    if (state.lightboxOpen) closeLightbox();
    const query = new URLSearchParams(params);
    query.set("show", "true");
    sbViewer.open(() => api(`/api/photos?${query.toString()}`), options);
}

// What the grid shows, or the selection if two or more photos are selected.
function playShown(startId = null, selection = state.selectedIds.size > 1) {
    if (!selection) { playPhotos(currentFilters(), { startId }); return; }
    if (state.lightboxOpen) closeLightbox();
    const body = { photo_ids: Array.from(state.selectedIds), sort: qs("sort-select").value };
    sbViewer.open(() => api("/api/photos/show", sendJSON("POST", body)), { startId });
}

function playLibrary() { playPhotos({ sort: "capture_date_asc" }, { shuffle: true }); }

function onLightboxContextMenu(e) {
    if (e.shiftKey || state.currentId === null) return;
    e.preventDefault();
    openContextMenu(state.currentId, e.clientX, e.clientY);
}

// Context-menu key / Shift+F10: the current photo has no focus of its own, so the menu opens at its card.
function openContextMenuFromKeyboard() {
    const id = state.currentId;
    if (id === null || id === undefined) return false;
    const el = state.lightboxOpen ? qs("lightbox-img") : cardEl(id);
    if (!el) return false;
    const r = el.getBoundingClientRect();
    openContextMenu(id, r.left + Math.min(r.width, 160) / 2, r.top + Math.min(r.height, 160) / 2, { focus: true });
    return true;
}

function onContextMenuKeydown(e) {
    const items = Array.from(qs("ctx-menu").querySelectorAll(".menu-item"));
    const at = items.indexOf(document.activeElement);
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        const next = e.key === "ArrowDown" ? (at + 1) % items.length : (at <= 0 ? items.length - 1 : at - 1);
        items[next].focus();
    } else if (e.key === "Tab") {
        closeContextMenu();
    }
    if (e.key !== "Escape" && e.key !== "Tab") e.stopPropagation(); // keep the photo shortcuts out of the menu
}

// --- Duplicate detection ---

function showDuplicateGroup(groupId, status, size) {
    state.duplicateGroupFilter = { groupId, status, size };
    const kind = { EXACT_DUPLICATE: "exact duplicate", BW_COLOUR_DUPLICATE: "B&W / colour version" }[status] || "possible duplicate";
    qs("duplicate-group-text").textContent = status === "RAW_PAIR"
        ? "Showing the RAW and JPEG files of this shot."
        : `Showing ${size} ${kind} photo(s) in this group.`;
    qs("duplicate-group-banner").hidden = false;
    onFiltersChanged();
}

function clearDuplicateGroup(reload = true) {
    state.duplicateGroupFilter = null;
    qs("duplicate-group-banner").hidden = true;
    if (reload) onFiltersChanged();
}

async function detectDuplicates() {
    const btn = qs("detect-duplicates-btn");
    const statusEl = qs("duplicate-detect-status");
    btn.disabled = true;
    statusEl.textContent = "Detecting…";
    try {
        const summary = await api("/api/duplicates/detect", { method: "POST" });
        statusEl.textContent =
            `${summary.exact_duplicate_photos} exact-duplicate photo(s) in ${summary.exact_duplicate_groups} group(s), ` +
            `${summary.visual_duplicate_photos} possible-duplicate photo(s) in ${summary.visual_duplicate_groups} group(s), ` +
            `${summary.bw_duplicate_groups} B&W / colour group(s).`;
        await Promise.all([refreshStats(), loadPhotos(true)]);
    } catch (e) {
        statusEl.textContent = `Failed: ${e.message}`;
    } finally {
        btn.disabled = false;
    }
}

// --- Rotation ---

async function rotatePhoto(id, direction, { fromSuggestion = false } = {}) {
    detailCache.delete(id);
    try {
        const updated = await api(`/api/photos/${id}/rotate`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ direction, from_suggestion: fromSuggestion }),
        });
        patchLocalPhoto(id, updated);
        refreshStats();
    } catch (e) {
        sb.notify(e.message, { error: true });
    }
}

async function applyRotationSuggestion(id, degrees) {
    // The suggestion is an absolute "rotate this far clockwise to fix it";
    // the API only takes single 90-degree steps, so translate to 1 or 2 calls.
    // The first step records that the suggestion was accepted (before the content changes).
    if (degrees === 90) {
        await rotatePhoto(id, "RIGHT", { fromSuggestion: true });
    } else if (degrees === 270) {
        await rotatePhoto(id, "LEFT", { fromSuggestion: true });
    } else if (degrees === 180) {
        await rotatePhoto(id, "RIGHT", { fromSuggestion: true });
        await rotatePhoto(id, "RIGHT");
    }
}

async function bulkRotate(direction) {
    if (state.selectedIds.size === 0) return;
    if (state.selectedIds.size > state.bulkRotateLimit) {
        sb.notify(`Rotating handles up to ${state.bulkRotateLimit.toLocaleString()} photos at a time (it rewrites each file), but ${state.selectedIds.size.toLocaleString()} are selected.`, { error: true });
        return;
    }
    const label = direction === "LEFT" ? "left" : "right";
    if (!confirm(`Rotate ${state.selectedIds.size} photo(s) ${label} 90°? This modifies the original files (losslessly where supported).`)) {
        return;
    }
    try {
        const result = await api("/api/photos/bulk-rotate", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ photo_ids: Array.from(state.selectedIds), direction }),
        });
        state.selectedIds.clear();
        await Promise.all([refreshStats(), loadPhotos(true)]);
        if (result.failed.length) {
            sb.notify(`${result.failed.length} photo(s) could not be rotated:\n` + result.failed.map((f) => `#${f.photo_id}: ${f.error}`).join("\n"), { error: true });
        }
    } catch (e) {
        sb.notify(e.message, { error: true });
    }
}

// --- Mass delete (review screen + one final confirmation) ---

async function openBulkDeleteModal() {
    if (state.selectedIds.size === 0) return;
    try {
        const review = await api("/api/photos/bulk-delete/request", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ photo_ids: Array.from(state.selectedIds) }),
        });
        state.pendingBulkDelete = { batchId: review.batch_id };
        qs("bulk-delete-modal-summary").textContent =
            `${review.total_count} photo(s), ${formatBytes(review.total_size)} total.` +
            (review.skipped.length ? ` ${review.skipped.length} could not be included (already deleted or outside a configured directory).` : "");
        const keepWarn = qs("bulk-delete-modal-keepwarn");
        keepWarn.textContent = `⚠ ${review.keep_marked_count} of these ${review.keep_marked_count === 1 ? "is" : "are"} marked KEEP. Check the list before confirming.`;
        keepWarn.hidden = !review.keep_marked_count;
        qs("bulk-delete-modal-list").innerHTML = review.items.map((item) => `
            <div class="bulk-delete-item${item.review_mark === "KEEP" ? " keep-marked" : ""}">
                ${item.thumbnail_url ? `<img class="thumb" src="${item.thumbnail_url}" loading="lazy" alt="">` : '<div class="thumb"></div>'}
                <div class="info">
                    <div class="filename">${esc(item.filename)}${item.review_mark === "KEEP" ? ' <span class="mark-flag KEEP">&#10003; keep</span>' : ""}</div>
                    <div class="path">${esc(item.path)}</div>
                </div>
                <div class="size">${formatBytes(item.file_size)}</div>
            </div>
        `).join("");
        qs("bulk-delete-modal-confirm").textContent = review.confirmation_label;
        qs("bulk-delete-modal-error").hidden = true;
        qs("bulk-delete-modal-backdrop").hidden = false;
        // Same safety pattern as single delete: focus Cancel, arm Confirm after a delay.
        qs("bulk-delete-modal-cancel").focus();
        const confirmBtn = qs("bulk-delete-modal-confirm");
        confirmBtn.disabled = true;
        clearTimeout(state.armBulkDeleteTimer);
        state.armBulkDeleteTimer = setTimeout(() => {
            if (state.pendingBulkDelete && state.pendingBulkDelete.batchId === review.batch_id) {
                confirmBtn.disabled = false;
            }
        }, 400);
    } catch (e) {
        sb.notify(e.message, { error: true });
    }
}

function closeBulkDeleteModal() {
    clearTimeout(state.armBulkDeleteTimer);
    state.pendingBulkDelete = null;
    qs("bulk-delete-modal-backdrop").hidden = true;
    qs("bulk-delete-modal-confirm").disabled = true;
}

async function confirmBulkDelete() {
    if (!state.pendingBulkDelete) return;
    const confirmBtn = qs("bulk-delete-modal-confirm");
    if (confirmBtn.disabled) return;
    confirmBtn.disabled = true;
    try {
        const result = await api("/api/photos/bulk-delete/confirm", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ batch_id: state.pendingBulkDelete.batchId }),
        });
        closeBulkDeleteModal();
        state.selectedIds.clear();
        await Promise.all([refreshStats(), refreshFacets(), loadPhotos(true)]);
        if (result.failed.length) {
            sb.notify(`${result.failed.length} photo(s) could not be deleted:\n` + result.failed.map((f) => `#${f.photo_id}: ${f.error}`).join("\n"), { error: true });
        }
    } catch (e) {
        qs("bulk-delete-modal-error").textContent = e.message;
        qs("bulk-delete-modal-error").hidden = false;
    } finally {
        confirmBtn.disabled = false;
    }
}

// --- Add a folder: browse folders in the app, or pick one in the Finder's dialog ---

const browser = { path: null, data: null, selected: null }; // selected: a subfolder path, or null = the folder shown

const PLACE_ICONS = {
    home: '<svg viewBox="0 0 20 20" aria-hidden="true"><path d="M3.5 9.5 10 4l6.5 5.5V16a.5.5 0 0 1-.5.5h-3.5V12h-5v4.5H4a.5.5 0 0 1-.5-.5z"/></svg>',
    pictures: '<svg viewBox="0 0 20 20" aria-hidden="true"><rect x="2.5" y="4.5" width="15" height="11" rx="1.5"/><path d="M5 13l3.5-4 2.5 3 2-2 2 3"/></svg>',
    drive: '<svg viewBox="0 0 20 20" aria-hidden="true"><rect x="2.5" y="6" width="15" height="8" rx="1.5"/><line x1="5.5" y1="11.5" x2="9" y2="11.5"/><circle cx="14" cy="11.5" r=".6" class="fill"/></svg>',
};
const STATUS_LABEL = { library: "in library", scanned: "scanned before" };

function openFolderModal() {
    qs("folder-error").hidden = true;
    qs("folder-modal-backdrop").hidden = false;
    // Start where the user left off, else on the first connected drive, else home.
    browseTo(loadPref("lastBrowsedFolder", null));
}

function closeFolderModal() {
    qs("folder-modal-backdrop").hidden = true;
}

async function browseTo(path, { select = null } = {}) {
    qs("folder-error").hidden = true;
    let data;
    try {
        data = await api(`/api/folders/browse${path ? `?path=${encodeURIComponent(path)}` : ""}`);
    } catch (e) {
        if (path && browser.data === null) return browseTo(null); // remembered folder is gone: start over
        showFolderError(e.message);
        return;
    }
    if (!path && browser.data === null) {
        const drive = data.places.find((p) => p.kind === "drive");
        if (drive) return browseTo(drive.path);
    }
    browser.path = data.path;
    browser.data = data;
    browser.selected = select;
    savePref("lastBrowsedFolder", data.path);
    renderFolderBrowser();
}

function showFolderError(message) {
    qs("folder-error").textContent = message;
    qs("folder-error").hidden = false;
}

function renderFolderBrowser() {
    const data = browser.data;
    qs("folder-places").innerHTML = '<div class="places-heading">Places</div>' + data.places.map((p) => `
        <button class="place${data.path === p.path || data.path.startsWith(p.path + "/") ? " active" : ""}" data-browse="${esc(p.path)}" title="${esc(p.path)}">
            ${PLACE_ICONS[p.kind] || PLACE_ICONS.drive}<span class="place-name">${esc(p.name)}</span>
        </button>`).join("");

    const parts = data.path.split("/").filter(Boolean);
    qs("folder-crumbs").innerHTML = ['<button class="crumb" data-browse="/">/</button>'].concat(parts.map((part, i) => {
        const target = "/" + parts.slice(0, i + 1).join("/");
        return `${i ? '<span class="crumb-sep">›</span>' : ""}<button class="crumb${i === parts.length - 1 ? " current" : ""}" data-browse="${esc(target)}">${esc(part)}</button>`;
    })).join("");
    qs("folder-up-btn").disabled = !data.parent;
    qs("folder-path-input").value = data.path;

    qs("folder-list").innerHTML = data.folders.length
        ? data.folders.map((f) => `
            <div class="browser-row${browser.selected === f.path ? " selected" : ""}" role="option" data-pick="${esc(f.path)}" title="${esc(f.path)} — double-click to open">
                ${FOLDER_ICON}
                <span class="row-name">${esc(f.name)}</span>
                ${f.status ? `<span class="status-badge ${f.status}">${STATUS_LABEL[f.status]}</span>` : ""}
                <button class="row-open" data-browse="${esc(f.path)}" title="Open">›</button>
            </div>`).join("")
        : '<div class="browser-empty">No subfolders here.</div>';
    updateFolderTarget();
}

// What "Add" would add: the highlighted subfolder, or else the folder being shown.
function folderTarget() {
    const data = browser.data;
    const row = browser.selected && data.folders.find((f) => f.path === browser.selected);
    return row ? { path: row.path, name: row.name, status: row.status }
        : { path: data.path, name: data.name, status: data.status, images: data.image_count, subfolders: data.folders.length };
}

function updateFolderTarget() {
    const target = folderTarget();
    const btn = qs("folder-add-btn");
    btn.disabled = target.status === "library";
    btn.textContent = target.status === "library" ? "Already in the library" : `Add “${target.name}”`;
    const details = target.images !== undefined
        ? ` · ${plural(target.images, "photo")} directly inside, ${plural(target.subfolders, "subfolder")}`
        : "";
    const note = target.status === "scanned" ? " · scanned before: its photos come back without rescanning" : "";
    qs("folder-summary").textContent = `${target.path}${details}${note}`;
}

function onFolderBrowserClick(e) {
    const t = e.target;
    let el;
    if ((el = t.closest("[data-browse]"))) {
        browseTo(el.dataset.browse);
    } else if ((el = t.closest("[data-pick]"))) {
        browser.selected = browser.selected === el.dataset.pick ? null : el.dataset.pick;
        qs("folder-list").querySelectorAll(".browser-row").forEach((r) => r.classList.toggle("selected", r.dataset.pick === browser.selected));
        updateFolderTarget();
    }
}

async function chooseFolderInFinder() {
    const btn = qs("folder-finder-btn");
    btn.disabled = true;
    try {
        const { path } = await api("/api/folders/choose", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ start: browser.path }),
        });
        if (path) {
            // Show the chosen folder from its parent, highlighted, so its status is visible before adding.
            const parent = path.replace(/\/[^/]+$/, "") || "/";
            await browseTo(parent, { select: path });
        }
    } catch (e) {
        showFolderError(e.message);
    } finally {
        btn.disabled = false;
    }
}

async function addChosenFolder() {
    const target = folderTarget();
    const btn = qs("folder-add-btn");
    btn.disabled = true;
    try {
        await addSourceFolder(target.path);
        closeFolderModal();
        if (qs("folder-scan-after").checked) await startScan(target.path, false); // catalogue only
    } catch (e) {
        showFolderError(e.message);
        btn.disabled = false;
    }
}

// --- Rotation check (offline classifier on the thumbnails) ---

function describeRotationResult(job, trained) {
    if (!job || job.state !== "DONE") return "";
    const model = trained ? ` · model v${trained.version}, ${(trained.validation_accuracy * 100).toFixed(0)}% on test folders` : "";
    return `Rotation: ${plural(job.suggestions, "suggestion")} among ${job.checked.toLocaleString()} photos${model}`;
}

let rotationPolling = false;
async function pollRotationStatus() {
    if (rotationPolling) return;
    rotationPolling = true;
    try {
        while (true) {
            const status = await api("/api/rotation/status");
            const job = status.job;
            if (job.state === "RUNNING") {
                state.rotationText = `Checking rotation · ${job.phase}${job.total ? ` ${job.processed.toLocaleString()} / ${job.total.toLocaleString()}` : ""}`;
                qs("rotation-status").textContent = state.rotationText;
            } else {
                const finished = state.rotationText !== "";
                state.rotationText = "";
                qs("rotation-status").textContent = job.state === "ERROR"
                    ? `Rotation check failed: ${job.message}` : describeRotationResult(job, status.trained);
                if (finished) await Promise.all([refreshStats(), loadPhotos(true)]);
            }
            if (!state.scanning) renderScanStatus(await api("/api/scan/status"));
            if (job.state !== "RUNNING") break;
            await new Promise((r) => setTimeout(r, 1500));
        }
    } catch (e) {
        state.rotationText = "";
    } finally {
        rotationPolling = false;
    }
}

async function checkRotation() {
    const btn = qs("check-rotation-btn");
    btn.disabled = true;
    try {
        const status = await api("/api/rotation/status");
        if (!status.model.valid) {
            const ok = confirm(
                `Checking rotation needs a pretrained image model (${formatBytes(status.model.size)}): ${status.model.source}.\n\n` +
                `Download it once now? It's stored in ${status.model.path.replace(/\/[^/]+$/, "")} and everything runs offline afterwards.`);
            if (!ok) return;
            qs("rotation-status").textContent = "Downloading the rotation model…";
            await api("/api/rotation/model/download", { method: "POST" });
        }
        await api("/api/rotation/check", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({}),
        });
        pollRotationStatus();
    } catch (e) {
        qs("rotation-status").textContent = "";
        sb.notify(e.message, { error: true });
    } finally {
        btn.disabled = false;
    }
}

// --- People (face search): left-pane list, naming groups, correcting one face ---

const people = {
    status: null, list: [], groups: [], skipped: new Set(), shown: 20,
    tab: "groups", personId: null, person: null, selectedFaces: new Set(), // the People dialog
    ignored: null, ignoredOpen: false, // the Ignored tab
    selectedGroups: new Set(), lastGroupClick: null, // groups picked in "Name faces" (by position)
};

function personNames(ids) {
    return ids.map((id) => (people.list.find((p) => p.id === id) || { name: "?" }).name);
}

async function refreshPeople() {
    try {
        const [status, list] = await Promise.all([api("/api/faces/status"), api("/api/faces/people")]);
        people.status = status;
        people.list = list.people;
    } catch (e) {
        return;
    }
    // A person filter for someone who no longer exists (merged, forgotten) is dropped.
    const before = state.people.length;
    state.people = state.people.filter((id) => people.list.some((p) => p.id === id));
    renderPeople();
    if (state.people.length !== before) onFiltersChanged();
    else updateChrome();
}

function renderPeople() {
    const status = people.status;
    const ready = !!(status && status.model.valid);
    qs("people-setup").hidden = ready;
    // Favorites first; with favorites, everyone else is behind "All people" (opened on
    // request, or while one of them is in the filter).
    const favorites = people.list.filter((p) => p.favorite);
    const others = people.list.filter((p) => !p.favorite);
    const showOthers = !favorites.length || state.showAllPeople || others.some((p) => state.people.includes(p.id));
    qs("people-list").innerHTML = favorites.map(personRow).join("")
        + (favorites.length && others.length ? `
        <button class="side-row people-more" data-toggle-all-people aria-expanded="${showOthers}">
            <span class="chev"></span><span class="side-label">All people</span>${showOthers ? "" : reviewPill(others.reduce((n, p) => n + p.suggested_faces, 0), "Faces to check among the people listed here")}<span class="side-count">${others.length.toLocaleString()}</span>
        </button>` : "")
        + (showOthers ? others.map(personRow).join("") : "");
    qs("people-count").textContent = people.list.length ? people.list.length.toLocaleString() : "";
    // On the heading too, so new faces to check show while the section is collapsed.
    const toCheck = people.list.reduce((n, p) => n + (p.suggested_faces || 0), 0);
    qs("people-review").hidden = !toCheck;
    qs("people-review").textContent = `${toCheck.toLocaleString()} to check`;
    qs("people-names").innerHTML = people.list.map((p) => `<option value="${esc(p.name)}"></option>`).join("");
    const groups = status ? status.unnamed_groups : 0;
    qs("name-faces-row").hidden = !ready || !status.faces;
    // In the heading too, so they stay reachable while the section is collapsed.
    qs("name-faces-btn").hidden = !ready || !status.faces;
    qs("manage-people-btn").hidden = !ready || !people.list.length;
    qs("unnamed-groups-count").textContent = groups ? groups.toLocaleString() : "";
    const older = status ? status.not_looked_at : 0;
    const running = status && status.job.state === "RUNNING";
    qs("faces-all-btn").hidden = !ready || !older || running;
    qs("faces-all-btn").textContent = `Find faces in ${plural(older, "more photo")}`;
    const detect = qs("detect-faces-btn");
    const detectHint = !ready ? "Needs the face models (set up first)"
        : running ? "Running..."
        : !older ? "All photos searched"
        : `${plural(older, "photo")} not searched yet`;
    detect.disabled = ready && (running || !older);
    detect.querySelector("small").textContent = detectHint;
    renderFaceJob(status && status.job);
    renderFacesUnchecked();
}

// A small pill on people whose faces were matched by suggestion and still wait to be confirmed.
function reviewPill(count, title) {
    return count ? `<span class="review-pill" title="${esc(title)}">${count.toLocaleString()} to check</span>` : "";
}

function personRow(p) {
    return `
        <button class="side-row person-row${state.people.includes(p.id) ? " active" : ""}" data-person="${p.id}"
            title="${esc(p.name)}: ${plural(p.photos, "photo")}${p.suggested_faces ? ` (${p.suggested_faces} suggested, not confirmed yet)` : ""}. ⌘-click to add to the filter (photos with all of them)">
            ${p.cover_url ? `<img class="person-avatar" src="${p.cover_url}" alt="">` : '<span class="person-avatar person-avatar-empty"></span>'}
            <span class="side-label">${esc(p.name)}</span>
            ${reviewPill(p.suggested_faces, "New faces suggested for this person, not confirmed yet")}
            <span class="side-count">${p.photos.toLocaleString()}</span>
            <span class="person-fav${p.favorite ? " on" : ""}" data-person-fav="${p.id}" title="${p.favorite ? "Remove from favorites" : "Add to favorites"}">${p.favorite ? "&#9733;" : "&#9734;"}</span>
            <span class="person-edit" data-person-edit="${p.id}" title="Rename, merge, check faces">&#8943;</span>
        </button>`;
}

function renderFavoriteChange() {
    renderPeople();
    if (!qs("faces-modal-backdrop").hidden && personTab()) {
        renderPeopleManagerList();
        renderPersonManager();
    }
}

async function setFavorite(id, favorite) {
    // Shown at once (a click must never seem to do nothing), taken back if it fails.
    const person = people.list.find((p) => p.id === id);
    if (!person) return;
    person.favorite = favorite;
    renderFavoriteChange();
    try {
        await api(`/api/faces/people/${id}/favorite`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ favorite }),
        });
    } catch (e) {
        person.favorite = !favorite;
        renderFavoriteChange();
        sb.notify(e.message, { error: true });
    }
}

function renderFaceJob(job) {
    let text = "";
    if (job && job.state === "RUNNING") {
        const phase = job.phase === "Finding faces" ? "Finding faces" : `Finding faces · ${job.phase}`;
        text = `${phase}${job.total ? ` ${job.processed.toLocaleString()} / ${job.total.toLocaleString()}` : ""}`;
    } else if (job && job.state === "ERROR") {
        text = `Face search failed: ${job.message}`;
    } else if (job && job.state === "DONE" && job.looked_at) {
        text = `Faces: ${plural(job.faces_found, "face")} in ${plural(job.looked_at, "photo")}${job.unreadable ? `, ${job.unreadable} couldn't be read` : ""}`;
    } else if (people.status && people.status.model.valid && !people.status.faces) {
        text = "Faces are found in photos scanned from now on.";
    }
    qs("faces-status").textContent = text;
}

// "New faces found": faces found since the notice was last closed (per browser). The
// first visit only starts counting.
async function checkFaceNews() {
    const since = loadPref("facesSeenAt", null);
    try {
        const news = await api(`/api/faces/news${since ? `?since=${encodeURIComponent(since)}` : ""}`);
        if (!since) { savePref("facesSeenAt", news.now); return; }
        people.newsNow = news.now;
        if (!news.faces) { qs("face-news").hidden = true; return; }
        const names = news.suggested_people.slice(0, 3).map((p) => `${p.name} ${p.faces}`).join(", ")
            + (news.suggested_people.length > 3 ? ", …" : "");
        qs("face-news-text").textContent = `${plural(news.faces, "face")} in ${plural(news.photos, "photo")}.`
            + (news.suggested ? ` ${news.suggested.toLocaleString()} with a name suggestion to check (${names}).` : "")
            + (news.unnamed ? ` ${news.unnamed.toLocaleString()} without a name yet.` : "")
            + (news.named ? ` ${news.named.toLocaleString()} named by you already.` : "");
        qs("face-news-check").hidden = !news.suggested;
        qs("face-news").hidden = false;
    } catch (e) {
        /* tried again after the next face search */
    }
}

function faceNewsSeen() {
    if (people.newsNow) savePref("facesSeenAt", people.newsNow);
    qs("face-news").hidden = true;
}

let facePolling = false;
async function pollFaceStatus() {
    if (facePolling) return;
    facePolling = true;
    let wasRunning = false;
    try {
        while (true) {
            const status = await api("/api/faces/status");
            people.status = status;
            renderFaceJob(status.job);
            renderFacesUnchecked();
            if (status.job.state !== "RUNNING") {
                if (wasRunning) {
                    await Promise.all([refreshPeople(), refreshStats()]);
                    if (!qs("faces-modal-backdrop").hidden && people.tab === "groups") loadFaceGroups(); // new faces to name
                    checkFaceNews();
                }
                break;
            }
            if (!wasRunning) renderPeople();
            wasRunning = true;
            await new Promise((r) => setTimeout(r, 1500));
        }
    } catch (e) {
        /* shown again on the next poll */
    } finally {
        facePolling = false;
    }
}

async function setUpFaceSearch() {
    const status = people.status || await api("/api/faces/status");
    const ok = confirm(
        `Face search needs two pretrained models (${formatBytes(status.model.size)}): ${status.model.source}.\n\n` +
        `Download them once now? They're stored in ${status.model.path} and everything runs offline afterwards. ` +
        "Faces are then found in every photo you scan; older photos only when you ask for it.");
    if (!ok) return;
    const btn = qs("faces-setup-btn");
    btn.disabled = true;
    qs("faces-status").textContent = "Downloading the face models…";
    try {
        await api("/api/faces/model/download", { method: "POST" });
        await refreshPeople();
    } catch (e) {
        qs("faces-status").textContent = "";
        sb.notify(e.message, { error: true });
    } finally {
        btn.disabled = false;
    }
}

async function findFacesEverywhere() {
    try {
        await api("/api/faces/find", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ everything: true }),
        });
        qs("faces-all-btn").hidden = true;
        pollFaceStatus();
    } catch (e) {
        sb.notify(e.message, { error: true });
    }
}

function onPeopleClick(e) {
    const fav = e.target.closest("[data-person-fav]");
    if (fav) {
        e.stopPropagation();
        const person = people.list.find((p) => p.id === Number(fav.dataset.personFav));
        if (person) setFavorite(person.id, !person.favorite);
        return;
    }
    if (e.target.closest("[data-toggle-all-people]")) {
        state.showAllPeople = !state.showAllPeople;
        savePref("showAllPeople", state.showAllPeople);
        renderPeople();
        return;
    }
    const edit = e.target.closest("[data-person-edit]");
    if (edit) {
        e.stopPropagation();
        const id = Number(edit.dataset.personEdit);
        openFacesModal(people.list.some((p) => p.id === id && p.favorite) ? "favorites" : "people", id);
        return;
    }
    const row = e.target.closest("[data-person]");
    if (!row) return;
    row.blur();
    const id = Number(row.dataset.person);
    if (e.metaKey || e.ctrlKey || e.shiftKey) {
        // "With Alice and Ben": every person picked must be in the photo.
        state.people = state.people.includes(id) ? state.people.filter((p) => p !== id) : [...state.people, id];
    } else {
        state.people = state.people.length === 1 && state.people[0] === id ? [] : [id];
    }
    if (state.people.length && activeCollection() === null && state.duplicateGroupFilter) clearDuplicateGroup(false);
    state.album = null; // a person is a source of its own, like a folder or collection
    renderPeople();
    renderAlbums();
    onFiltersChanged();
}

// The People dialog: "People" (rename, merge, check and move a person's faces) and
// "Name faces" (one row per group of look-alike faces).

async function openFacesModal(tab = "groups", personId = null) {
    qs("faces-modal-backdrop").hidden = false;
    people.skipped = new Set();
    people.shown = 20;
    if (personId !== null) people.personId = personId;
    await setFacesTab(tab);
}

function closeFacesModal() {
    qs("faces-modal-backdrop").hidden = true;
    qs("faces-groups").innerHTML = "";
    qs("faces-person").innerHTML = "";
    people.person = null;
}

// "Favorites" is the People page with only the favorites in its list.
function personTab(tab = people.tab) { return tab === "people" || tab === "favorites"; }

function managerPeople() {
    return people.tab === "favorites" ? people.list.filter((p) => p.favorite) : people.list;
}

async function setFacesTab(tab) {
    people.tab = tab;
    document.querySelectorAll("[data-faces-tab]").forEach((b) => {
        b.classList.toggle("active", b.dataset.facesTab === tab);
        b.setAttribute("aria-selected", String(b.dataset.facesTab === tab));
    });
    qs("faces-pane-groups").hidden = tab !== "groups";
    qs("faces-pane-people").hidden = !personTab(tab);
    qs("faces-pane-ignored").hidden = tab !== "ignored";
    qs("faces-small-label").hidden = tab !== "groups";
    qs("faces-error").hidden = true;
    renderFacesTabCounts();
    if (tab === "groups") await loadFaceGroups();
    else if (tab === "ignored") await loadIgnored();
    else await showPersonInManager(people.personId);
}

function renderFacesUnchecked() {
    const status = people.status;
    const running = status && status.job.state === "RUNNING";
    const older = status && status.model.valid ? status.not_looked_at : 0;
    qs("faces-unchecked").hidden = !older && !running;
    qs("faces-unchecked").querySelector("[data-find-faces]").hidden = running;
    qs("faces-unchecked-text").textContent = running
        ? qs("faces-status").textContent
        : `${plural(older, "photo")} in the library ${older === 1 ? "hasn't" : "haven't"} been checked for faces yet (e.g. a folder that came back, or faces you no longer ignore).`;
}

function renderFacesTabCounts() {
    qs("faces-tab-people-count").textContent = people.list.length ? people.list.length.toLocaleString() : "";
    const favorites = people.list.filter((p) => p.favorite).length;
    qs("faces-tab-favorites-count").textContent = favorites ? favorites.toLocaleString() : "";
    const groups = people.status ? people.status.unnamed_groups : 0;
    qs("faces-tab-groups-count").textContent = groups ? groups.toLocaleString() : "";
    const ignored = people.status ? people.status.ignored : 0;
    qs("faces-tab-ignored-count").textContent = ignored ? ignored.toLocaleString() : "";
    qs("faces-summary").textContent = {
        groups: `${plural(people.groups.length, "group")} to name · ${plural(people.list.length, "person", "people")} named`
            + (people.hiddenBackground ? ` · ${plural(people.hiddenBackground, "tiny or blurry background face")} left out` : ""),
        people: "Click faces to select them, then say who they are.",
        favorites: "Click faces to select them, then say who they are.",
        ignored: "",
    }[people.tab] || "";
}

function renderPeopleManagerList() {
    const filter = qs("faces-people-filter").value.trim().toLowerCase();
    const shown = managerPeople().filter((p) => !filter || p.name.toLowerCase().includes(filter));
    qs("faces-people-list").innerHTML = shown.length ? shown.map((p) => `
        <button class="side-row${p.id === people.personId ? " active" : ""}" data-manage-person="${p.id}">
            ${p.cover_url ? `<img class="person-avatar" src="${p.cover_url}" alt="">` : '<span class="person-avatar person-avatar-empty"></span>'}
            <span class="side-label">${esc(p.name)}</span>${reviewPill(p.suggested_faces, "New faces suggested for this person, not confirmed yet")}${p.favorite ? '<span class="person-fav on">&#9733;</span>' : ""}<span class="side-count">${p.photos.toLocaleString()}</span>
        </button>`).join("")
        : `<p class="side-note">${filter ? "Nobody by that name."
            : people.tab === "favorites" ? "No favorites yet. Mark someone with ☆ Favorite in People."
            : "Nobody named yet. Start in “Name faces”."}</p>`;
}

async function showPersonInManager(personId) {
    const listed = managerPeople();
    if (!listed.some((p) => p.id === personId)) personId = listed.length ? listed[0].id : null;
    people.personId = personId;
    people.selectedFaces = new Set();
    renderPeopleManagerList();
    if (personId === null) { qs("faces-person").innerHTML = ""; people.person = null; return; }
    try {
        people.person = await api(`/api/faces/people/${personId}/faces`);
    } catch (e) {
        qs("faces-error").textContent = e.message;
        qs("faces-error").hidden = false;
        return;
    }
    renderPersonManager();
}

function personFaceStrip(faces, total, suggested) {
    const thumbs = faces.map((f) => `<button class="face-thumb${suggested ? " suggested" : ""}${people.selectedFaces.has(f.id) ? " selected" : ""}" data-person-face="${f.id}"
        title="${suggested ? `Suggested (similarity ${Math.round((f.match_score || 0) * 100)}%). ` : ""}Click to select"><img src="${f.crop_url}" loading="lazy" alt=""></button>`).join("");
    const more = total > faces.length ? `<span class="face-more">+${(total - faces.length).toLocaleString()} more</span>` : "";
    return `<div class="face-strip">${thumbs}${more}</div>`;
}

function renderPersonManager() {
    const data = people.person;
    if (!data) return;
    const name = esc(data.person.name);
    const n = people.selectedFaces.size;
    const summary = people.list.find((p) => p.id === data.person.id);
    qs("faces-person").innerHTML = `
        <div class="person-head">
            <input type="text" id="person-name-input" value="${name}" autocomplete="off" spellcheck="false" aria-label="Name">
            <button class="btn person-fav-btn${summary && summary.favorite ? " on" : ""}" data-person-favorite title="${summary && summary.favorite ? "Remove from favorites" : "Add to favorites: listed first in the People section"}">${summary && summary.favorite ? "&#9733; Favorite" : "&#9734; Favorite"}</button>
            <button class="btn" data-person-rename>Rename</button>
            <button class="btn" data-person-forget title="Forget this name: its faces become unnamed again">Forget name</button>
        </div>
        <p class="side-note">${summary ? `${plural(summary.photos, "photo")} · ` : ""}${plural(data.confirmed_total, "confirmed face")} · ${plural(data.suggested_total, "suggestion")}. Renaming to a name that already exists merges the two people.</p>
        <div class="person-actions${n ? "" : " idle"}">
            <span class="person-selected">${n ? `${plural(n, "face")} selected` : "Select faces to correct them"}</span>
            <button class="btn btn-small" data-person-confirm ${n ? "" : "disabled"}>It's ${name}</button>
            <button class="btn btn-small" data-person-reject ${n ? "" : "disabled"}>Not ${name}</button>
            <input type="text" id="person-move-input" list="people-names" placeholder="Move to…" autocomplete="off" spellcheck="false" ${n ? "" : "disabled"}>
            <button class="btn btn-small" data-person-move ${n ? "" : "disabled"}>Move</button>
            ${n ? '<button class="link-btn" data-person-clear>Clear selection</button>' : ""}
        </div>
        ${data.suggested_total ? `<div class="person-section-head"><h3>Suggestions, not confirmed yet</h3><button class="link-btn" data-person-select-suggested>Select all shown</button></div>
            ${personFaceStrip(data.suggested, data.suggested_total, true)}` : ""}
        <div class="person-section-head"><h3>Confirmed</h3></div>
        ${data.confirmed_total ? personFaceStrip(data.confirmed, data.confirmed_total, false) : '<p class="side-note">None yet.</p>'}`;
    renderFacesTabCounts();
}

async function afterPeopleChange(keepPersonId) {
    detailCache.clear();
    await refreshPeople();
    if (!qs("faces-modal-backdrop").hidden && personTab()) await showPersonInManager(keepPersonId);
    renderInfo();
}

async function renamePersonInManager() {
    const data = people.person;
    const name = qs("person-name-input").value.trim();
    if (!data || !name || name === data.person.name) return;
    const existing = people.list.find((p) => p.id !== data.person.id && p.name.toLowerCase() === name.toLowerCase());
    if (existing && !confirm(`${existing.name} already exists. Merge ${data.person.name} into ${existing.name}?`)) return;
    try {
        const result = await api(`/api/faces/people/${data.person.id}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ name }),
        });
        await afterPeopleChange(result.person.id);
    } catch (e) {
        sb.notify(e.message, { error: true });
    }
}

async function forgetPersonInManager() {
    const data = people.person;
    if (!data || !confirm(`Forget the name ${data.person.name}? Its ${plural(data.confirmed_total, "confirmed face")} become unnamed again (nothing in the photos changes).`)) return;
    try {
        await api(`/api/faces/people/${data.person.id}`, { method: "DELETE" });
        await afterPeopleChange(null);
    } catch (e) {
        sb.notify(e.message, { error: true });
    }
}

// "It's X" / "Not X" / "Move" show at once and are saved in the background (see
// sendFaceAnswer); the lists are reloaded once the last one is saved.

function correctSelectedFaces(action) {
    const data = people.person;
    const ids = [...people.selectedFaces];
    if (!data || !ids.length) return;
    let request;
    if (action === "reject") {
        request = ["/api/faces/reject", { face_ids: ids, person_id: data.person.id }];
    } else {
        const name = action === "move" ? qs("person-move-input").value.trim() : data.person.name;
        if (!name) { qs("person-move-input").focus(); return; }
        request = ["/api/faces/name", { face_ids: ids, name, not_them: [] }];
    }
    // Right away: confirmed suggestions join the confirmed faces; rejected or moved
    // faces leave this person.
    const picked = new Set(ids);
    const fromSuggested = data.suggested.filter((f) => picked.has(f.id));
    data.suggested = data.suggested.filter((f) => !picked.has(f.id));
    data.suggested_total = Math.max(0, data.suggested_total - fromSuggested.length);
    if (action === "confirm") {
        data.confirmed = [...fromSuggested, ...data.confirmed];
        data.confirmed_total += fromSuggested.length;
    } else {
        const fromConfirmed = data.confirmed.filter((f) => picked.has(f.id)).length;
        data.confirmed = data.confirmed.filter((f) => !picked.has(f.id));
        data.confirmed_total = Math.max(0, data.confirmed_total - fromConfirmed);
    }
    const summary = people.list.find((p) => p.id === data.person.id);
    if (summary) {
        summary.suggested_faces = data.suggested_total;
        summary.confirmed_faces = data.confirmed_total;
        renderPeopleManagerList();
    }
    people.selectedFaces = new Set();
    renderPersonManager();

    const personId = data.person.id;
    sendFaceAnswer(request[0], request[1], async (error) => {
        if (error) sb.notify(error.message, { error: true });
        if (!faceAnswersPending) await reconcilePersonManager(personId);
    });
}

// After the background saves: the server's lists (new suggestions, counts), keeping the
// faces the user has selected meanwhile.
async function reconcilePersonManager(personId) {
    detailCache.clear();
    await refreshPeople();
    renderInfo();
    if (qs("faces-modal-backdrop").hidden || !personTab() || people.personId !== personId) return;
    if (!managerPeople().some((p) => p.id === personId)) { await showPersonInManager(personId); return; } // no faces left
    let data;
    try {
        data = await api(`/api/faces/people/${personId}/faces`);
    } catch (e) {
        return;
    }
    if (faceAnswersPending || people.personId !== personId) return; // newer answers: their reload follows
    people.person = data;
    const shown = new Set([...data.suggested, ...data.confirmed].map((f) => f.id));
    people.selectedFaces = new Set([...people.selectedFaces].filter((id) => shown.has(id)));
    renderPeopleManagerList();
    renderPersonManager();
}

// The faces of a group's row the user left ticked, and those unticked ("not them").
function groupAnswer(index) {
    const row = qs("faces-groups").querySelector(`[data-group="${index}"]`);
    const notThem = row ? [...row.querySelectorAll(".face-thumb.excluded")].map((b) => Number(b.dataset.face)) : [];
    return { face_ids: people.groups[index].face_ids.filter((id) => !notThem.includes(id)), not_them: notThem };
}

// What the user has typed, unticked and selected in the group list, by face, so the
// list can be redrawn without losing it.
function groupDrafts() {
    const drafts = { names: new Map(), excluded: new Set(), selected: new Set(), focus: null };
    qs("faces-groups").querySelectorAll(".face-group").forEach((row) => {
        const index = Number(row.dataset.group);
        const group = people.groups[index];
        if (!group) return;
        const input = row.querySelector(".face-name-input");
        if (input.value) drafts.names.set(group.face_ids[0], input.value);
        if (input === document.activeElement) drafts.focus = group.face_ids[0];
        row.querySelectorAll(".face-thumb.excluded").forEach((b) => drafts.excluded.add(Number(b.dataset.face)));
        if (people.selectedGroups.has(index)) drafts.selected.add(group.face_ids[0]);
    });
    return drafts;
}

function renderFaceGroupsKeeping(drafts) {
    const indexOf = (faceId) => people.groups.findIndex((g) => g.face_ids.includes(faceId));
    people.selectedGroups = new Set([...drafts.selected].map(indexOf).filter((i) => i >= 0));
    people.lastGroupClick = null;
    renderFaceGroups();
    const input = (faceId) => qs("faces-groups").querySelector(`[data-group="${indexOf(faceId)}"] .face-name-input`);
    drafts.names.forEach((name, faceId) => { const el = input(faceId); if (el) el.value = name; });
    drafts.excluded.forEach((faceId) => qs("faces-groups").querySelector(`[data-face="${faceId}"]`)?.classList.add("excluded"));
    if (drafts.focus !== null) input(drafts.focus)?.focus();
}

// Takes answered groups off the list at once and saves the answer in the background.
function answerGroups(indexes, url, body) {
    const drafts = groupDrafts();
    indexes.forEach((i) => {
        const faceId = people.groups[i].face_ids[0];
        drafts.names.delete(faceId);
        drafts.selected.delete(faceId);
    });
    people.groups = people.groups.filter((g, i) => !indexes.includes(i));
    renderFaceGroupsKeeping(drafts);
    qs("faces-error").hidden = true;
    sendFaceAnswer(url, body, async (error) => {
        if (!error) { refreshPeople(); return; }
        await reloadFaceGroups(); // back on the list: it wasn't saved
        sb.notify(error.message, { error: true });
    });
}

function ignoreGroup(index) {
    answerGroups([index], "/api/faces/ignore", groupAnswer(index));
}

async function loadIgnored() {
    try {
        people.ignored = await api("/api/faces/ignored");
        renderIgnored();
        renderFacesTabCounts();
    } catch (e) {
        qs("faces-error").textContent = e.message;
        qs("faces-error").hidden = false;
    }
}

// One line; opened, the biggest groups and the button that removes what isn't needed.
function renderIgnored() {
    const data = people.ignored;
    if (!data.people) {
        qs("faces-ignored").innerHTML = '<p class="faces-empty">Nothing ignored. Use Ignore in “Name faces” for faces you don\'t care about.</p>';
        return;
    }
    const line = `
        <button class="side-row people-more ignored-line" data-toggle-ignored aria-expanded="${people.ignoredOpen}">
            <span class="chev"></span>
            <span class="side-label">${plural(data.people, "ignored person", "ignored people")} · ${plural(data.faces, "face")} · ${formatBytes(data.bytes)} of face pictures</span>
        </button>`;
    if (!people.ignoredOpen) { qs("faces-ignored").innerHTML = line; return; }
    const more = data.people - data.ignored.length;
    qs("faces-ignored").innerHTML = line + (data.removable.faces ? `
        <div class="faces-group-bar">
            <span>Keep up to ${data.examples_per_person} example pictures per person and delete the other pictures. Look-alikes are recognized as before.</span>
            <button class="btn faces-selected-count" data-free-ignored title="Deletes the pictures of ${plural(data.removable.faces, "ignored face")} for good">Free up ${formatBytes(data.removable.bytes)}…</button>
        </div>` : "") + data.ignored.map((g) => `
        <div class="face-group">
            <div class="face-group-head">
                <span class="face-group-size">${plural(g.size, "face")}</span>
                <span class="spacer"></span>
                <button class="btn" data-unignore="${g.id}" title="Offer these faces for naming again">Bring back</button>
            </div>
            <div class="face-strip">
                ${g.faces.map((f) => `<span class="face-thumb"><img src="${f.crop_url}" loading="lazy" alt=""></span>`).join("")}
                ${g.size > g.faces.length ? `<span class="face-more">+${(g.size - g.faces.length).toLocaleString()} more</span>` : ""}
            </div>
        </div>`).join("")
        + (more ? `<p class="side-note">The ${data.ignored.length} biggest are shown. ${plural(more, "other person", "other people")} not listed.</p>` : "");
}

async function freeIgnoredSpace(button) {
    const { faces, bytes } = people.ignored.removable;
    if (!confirm(`Permanently delete the pictures of ${plural(faces, "ignored face")} (${formatBytes(bytes)})?\n\n`
        + `Up to ${people.ignored.examples_per_person} example pictures per ignored person stay. What the faces are recognized by is kept, so look-alikes are ignored as before.\n\n`
        + "Your photos and the people you named are not touched. A deleted picture comes back if you stop ignoring the face and run Find faces again.")) return;
    button.disabled = true;
    try {
        const result = await api("/api/faces/ignored/free-space", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ faces }),
        });
        sb.notify(`Deleted ${plural(result.faces, "face picture")} and freed ${formatBytes(result.bytes)}.`
            + (result.failed ? ` ${plural(result.failed, "file")} couldn't be deleted. Try again later.` : ""), { error: result.failed > 0 });
        detailCache.clear();
    } catch (e) {
        sb.notify(e.message, { error: true });
    }
    await loadIgnored();
}

async function unignore(id) {
    try {
        await api(`/api/faces/people/${id}`, { method: "DELETE" });
        detailCache.clear();
        await refreshPeople();
        await loadIgnored();
        renderFacesUnchecked(); // faces removed to free space wait for a face search
    } catch (e) {
        sb.notify(e.message, { error: true });
    }
}

async function fetchFaceGroups() {
    const data = await api(`/api/faces/groups?all=${state.faceGroupMinSize < 3}`);
    // Group numbers change whenever faces are named, so a skipped group is
    // remembered by its biggest face.
    data.open = data.groups.filter((g) => !people.skipped.has(g.face_ids[0]));
    return data;
}

function useFaceGroups(data, open) {
    const minSize = state.faceGroupMinSize;
    people.groups = open.filter((g) => g.size >= minSize);
    people.hiddenBySize = open.length - people.groups.length;
    people.hiddenSmall = data.hidden_small_groups;
    people.hiddenBackground = data.hidden_background_faces || 0;
}

async function loadFaceGroups() {
    qs("faces-error").hidden = true;
    try {
        await faceSaving; // answered groups must not come back
        const data = await fetchFaceGroups();
        useFaceGroups(data, data.open);
        people.selectedGroups = new Set();
        people.lastGroupClick = null;
        renderFaceGroups();
    } catch (e) {
        qs("faces-error").textContent = e.message;
        qs("faces-error").hidden = false;
    }
}

function renderFaceGroups() {
    const shown = people.groups.slice(0, people.shown);
    qs("faces-groups").innerHTML = shown.length ? shown.map((g, i) => `
        <div class="face-group${people.selectedGroups.has(i) ? " selected" : ""}" data-group="${i}">
            <div class="face-group-head">
                <input type="checkbox" class="group-select" data-select-group="${i}" ${people.selectedGroups.has(i) ? "checked" : ""} title="Select (Shift-click: a range) to ignore several groups at once">
                <span class="face-group-size">${plural(g.size, "face")}</span>
                <input type="text" class="face-name-input" list="people-names" placeholder="Who is this?" autocomplete="off" spellcheck="false">
                <button class="btn" data-name-group="${i}">Name</button>
                <button class="btn" data-skip-group="${i}" title="Leave this group for later">Skip</button>
                <button class="btn" data-ignore-group="${i}" title="Never ask about these faces again, nor about faces that look like them (undo in the Ignored tab)">Ignore</button>
            </div>
            <div class="face-strip">
                ${g.faces.map((f) => `<button class="face-thumb" data-face="${f.id}" title="Click if this isn't them"><img src="${f.crop_url}" loading="lazy" alt=""></button>`).join("")}
                ${g.size > g.faces.length ? `<span class="face-more">+${(g.size - g.faces.length).toLocaleString()} more</span>` : ""}
            </div>
        </div>`).join("")
        + (people.groups.length > people.shown ? `<button class="btn btn-block" data-more-groups>Show more groups (${(people.groups.length - people.shown).toLocaleString()})</button>` : "")
        : `<p class="faces-empty">${people.hiddenBySize
            ? `No more groups of this size to name. ${plural(people.hiddenBySize, "smaller group")} ${people.hiddenBySize === 1 ? "is" : "are"} hidden by the size filter.`
            : people.hiddenSmall
            ? `No more groups to name. ${plural(people.hiddenSmall, "face")} seen only once or twice ${people.hiddenSmall === 1 ? "is" : "are"} hidden.`
            : "No more groups to name."}</p>`;
    renderGroupSelection();
    renderFacesTabCounts();
}

// Several groups can be selected and ignored at once (each stays its own stranger).
function renderGroupSelection() {
    const shown = Math.min(people.shown, people.groups.length);
    const n = people.selectedGroups.size;
    qs("faces-group-bar").hidden = shown === 0;
    qs("faces-selected-count").textContent = n ? `${plural(n, "group")} selected` : "";
    qs("faces-ignore-selected").disabled = n === 0;
    qs("faces-ignore-selected").textContent = n ? `Ignore ${plural(n, "group")}` : "Ignore selected";
    const all = qs("faces-select-all");
    all.checked = shown > 0 && n === shown;
    all.indeterminate = n > 0 && n < shown;
}

function selectGroup(index, on, range) {
    const from = range && people.lastGroupClick !== null ? Math.min(people.lastGroupClick, index) : index;
    const to = range && people.lastGroupClick !== null ? Math.max(people.lastGroupClick, index) : index;
    for (let i = from; i <= to; i++) {
        if (on) people.selectedGroups.add(i); else people.selectedGroups.delete(i);
        const row = qs("faces-groups").querySelector(`[data-group="${i}"]`);
        if (row) {
            row.classList.toggle("selected", on);
            row.querySelector(".group-select").checked = on;
        }
    }
    people.lastGroupClick = index;
    renderGroupSelection();
}

function ignoreSelectedGroups() {
    const indexes = [...people.selectedGroups].sort((a, b) => a - b);
    if (indexes.length) answerGroups(indexes, "/api/faces/ignore-groups", { groups: indexes.map(groupAnswer) });
}

function nameGroup(index) {
    const input = qs("faces-groups").querySelector(`[data-group="${index}"] .face-name-input`);
    const name = input.value.trim();
    if (!name) { input.focus(); return; }
    answerGroups([index], "/api/faces/name", { ...groupAnswer(index), name });
    // On to the group that took its place.
    const next = qs("faces-groups").querySelector(`[data-group="${index}"] .face-name-input`)
        || qs("faces-groups").querySelector(".face-name-input");
    if (next) next.focus();
}

// The server's groups after it matched the faces again. Groups already listed keep
// their place, so nothing jumps under the pointer; new ones follow.
async function reloadFaceGroups() {
    const before = people.groups;
    const data = await fetchFaceGroups().catch(() => null);
    if (!data || faceAnswersPending) return; // newer answers: their reload follows
    const drafts = groupDrafts();
    const rest = new Set(data.open);
    const kept = [];
    before.forEach((old) => {
        const now = data.open.find((g) => rest.has(g) && g.face_ids.some((id) => old.face_ids.includes(id)));
        if (now) { kept.push(now); rest.delete(now); }
    });
    useFaceGroups(data, [...kept, ...rest]);
    renderFaceGroupsKeeping(drafts);
}

function onFacesModalClick(e) {
    let el;
    if (e.target === qs("faces-modal-backdrop")) closeFacesModal();
    else if ((el = e.target.closest("[data-faces-tab]"))) { el.blur(); setFacesTab(el.dataset.facesTab); }
    // A group leaves the list on the first click: the second of a double click must not
    // answer the one that moved up.
    else if (e.detail > 1 && e.target.closest("[data-name-group], [data-ignore-group], [data-skip-group]")) return;
    else if ((el = e.target.closest("[data-manage-person]"))) { el.blur(); showPersonInManager(Number(el.dataset.managePerson)); }
    else if ((el = e.target.closest("[data-person-face]"))) {
        const id = Number(el.dataset.personFace);
        if (people.selectedFaces.has(id)) people.selectedFaces.delete(id); else people.selectedFaces.add(id);
        renderPersonManager();
    } else if (e.target.closest("[data-person-select-suggested]")) {
        people.person.suggested.forEach((f) => people.selectedFaces.add(f.id));
        renderPersonManager();
    } else if (e.target.closest("[data-person-clear]")) {
        people.selectedFaces = new Set();
        renderPersonManager();
    } else if ((el = e.target.closest("[data-ignore-group]"))) {
        ignoreGroup(Number(el.dataset.ignoreGroup));
    } else if ((el = e.target.closest("[data-unignore]"))) {
        el.disabled = true;
        unignore(Number(el.dataset.unignore));
    } else if (e.target.closest("[data-toggle-ignored]")) {
        people.ignoredOpen = !people.ignoredOpen;
        renderIgnored();
    } else if ((el = e.target.closest("[data-free-ignored]"))) {
        freeIgnoredSpace(el);
    } else if (e.target.closest("[data-find-faces]")) {
        findFacesEverywhere().then(renderFacesUnchecked);
    } else if (e.target.closest("[data-person-favorite]")) {
        const summary = people.list.find((p) => p.id === people.personId);
        if (summary) setFavorite(summary.id, !summary.favorite);
    } else if (e.target.closest("[data-person-rename]")) renamePersonInManager();
    else if (e.target.closest("[data-person-forget]")) forgetPersonInManager();
    else if (e.target.closest("[data-person-confirm]")) correctSelectedFaces("confirm");
    else if (e.target.closest("[data-person-reject]")) correctSelectedFaces("reject");
    else if (e.target.closest("[data-person-move]")) correctSelectedFaces("move");
    else if ((el = e.target.closest("[data-select-group]"))) selectGroup(Number(el.dataset.selectGroup), el.checked, e.shiftKey);
    else if ((el = e.target.closest("[data-face]"))) el.classList.toggle("excluded");
    else if ((el = e.target.closest("[data-name-group]"))) nameGroup(Number(el.dataset.nameGroup));
    else if ((el = e.target.closest("[data-skip-group]"))) {
        people.skipped.add(people.groups[Number(el.dataset.skipGroup)].face_ids[0]);
        people.groups.splice(Number(el.dataset.skipGroup), 1);
        people.selectedGroups = new Set(); // positions moved
        people.lastGroupClick = null;
        renderFaceGroups();
    } else if (e.target.closest("[data-more-groups]")) {
        people.shown += 20;
        renderFaceGroups();
    }
}

// The current photo's faces in the info pane, and correcting one of them.

let editingFace = null; // { id, photoId }
let faceChanges = 0; // goes up when faces changed on the server: answers asked for earlier are out of date
let faceSaving = Promise.resolve(); // answers are sent one after the other, in the order made
let faceAnswersPending = 0; // group and People answers not saved yet
const facesBeingSaved = new Set();
let facesCatchingUp = false;

function faceLabel(f) {
    if (f.source === "not_face") return "Not a face";
    if (f.source === "ignored") return "Ignored";
    if (f.name) return f.source === "auto" ? `${f.name}?` : f.name;
    return "Unknown";
}

function renderInfoPeople(detail) {
    const photo = currentPhoto();
    const faces = detail && photo && detail.id === photo.id ? detail.faces || [] : [];
    qs("info-people-block").hidden = faces.length === 0;
    // Named faces first; unknown ones (often a crowd) as small round pictures only.
    const order = { user: 0, auto: 1, unknown: 2, ignored: 3, not_face: 4 };
    const sorted = [...faces].sort((a, b) => order[a.source || "unknown"] - order[b.source || "unknown"]);
    qs("info-people").innerHTML = sorted.map((f) => {
        const named = f.source === "user" || f.source === "auto";
        const title = f.source === "auto" ? `Looks like ${esc(f.name)} (not confirmed yet). Click to confirm or correct`
            : named ? "Click to rename or correct" : `${esc(faceLabel(f))} — click to name it`;
        return `<button class="face-chip ${f.source || "unknown"}${named ? "" : " face-chip-small"}${editingFace && editingFace.id === f.id ? " editing" : ""}" data-face-id="${f.id}" title="${title}">
            ${f.crop_url ? `<img src="${f.crop_url}" alt="">` : '<span class="person-avatar person-avatar-empty">?</span>'}${named ? `<span>${esc(faceLabel(f))}</span>` : ""}
        </button>`;
    }).join("");
    const face = editingFace && faces.find((f) => f.id === editingFace.id);
    qs("face-editor").hidden = !face;
    if (!face) { editingFace = null; return; }
    qs("face-editor-img").hidden = !face.crop_url;
    if (face.crop_url) qs("face-editor-img").src = face.crop_url;
    const actions = [`<button class="btn btn-small btn-primary" data-face-action="name">Save name</button>`];
    if (face.source === "auto") actions.push(`<button class="btn btn-small" data-face-action="confirm">Yes, ${esc(face.name)}</button>`);
    if (face.source === "ignored") actions.push(`<button class="btn btn-small" data-face-action="not" title="Offer this face for naming again">Don't ignore</button>`);
    else if (face.person_id) actions.push(`<button class="btn btn-small" data-face-action="not">Not ${esc(face.name)}</button>`);
    if (face.source !== "ignored" && face.source !== "not_face") {
        actions.push(`<button class="btn btn-small" data-face-action="ignore" title="Never ask about this face again, nor about faces that look like it">Ignore</button>`);
    }
    actions.push(face.source === "not_face"
        ? `<button class="btn btn-small" data-face-action="face">It is a face</button>`
        : `<button class="btn btn-small" data-face-action="not_face">Not a face</button>`);
    qs("face-editor-actions").innerHTML = actions.join("");
}

function openFaceEditor(faceId) {
    editingFace = editingFace && editingFace.id === faceId ? null : { id: faceId, photoId: state.currentId };
    renderInfoPeople(detailCache.get(state.currentId));
    if (editingFace) {
        const input = qs("face-editor-name");
        const face = (detailCache.get(state.currentId).faces || []).find((f) => f.id === faceId);
        input.value = face && face.name ? face.name : "";
        input.focus();
        input.select();
    }
}

// Saves an answer from the People dialog. `done(error)` runs once it is saved or has failed.
function sendFaceAnswer(url, body, done) {
    faceAnswersPending += 1;
    faceSaving = faceSaving.then(async () => {
        let error = null;
        try {
            await api(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
            faceChanges += 1;
            catchUpWithFaces();
        } catch (e) {
            error = e;
        }
        faceAnswersPending -= 1;
        // Not awaited: it may wait for this queue itself.
        Promise.resolve(done(error)).catch(() => {});
    });
}

async function correctFace(action) {
    if (!editingFace) return;
    const { id, photoId } = editingFace;
    const name = qs("face-editor-name").value.trim();
    if (action === "name" && !name) { qs("face-editor-name").focus(); return; }
    if (facesBeingSaved.has(id)) return; // a double click
    facesBeingSaved.add(id);
    faceSaving = faceSaving.then(() => saveFaceCorrection(id, photoId, action, name));
    await faceSaving;
}

async function saveFaceCorrection(id, photoId, action, name) {
    try {
        const result = await api(`/api/faces/${id}/correct`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ action, name: action === "name" ? name : null }),
        });
        faceChanges += 1;
        if (editingFace && editingFace.id === id) editingFace = null; // else another face was opened meanwhile
        const detail = detailCache.get(photoId);
        if (detail) detail.faces = result.faces;
        updatePhotoFields(photoId, { face_count: result.face_count });
        if (state.currentId === photoId) renderInfo();
        if (state.lightboxOpen) renderFaceBoxes();
        catchUpWithFaces();
    } catch (e) {
        sb.notify(e.message, { error: true });
        loadDetail(photoId); // the answer may have been saved all the same: show what is stored
    } finally {
        facesBeingSaved.delete(id);
    }
}

// After answers the server matches all other faces again, which takes seconds in a
// big library. Once it is done: the new suggestions, the People list and the open dialog.
async function catchUpWithFaces() {
    if (facesCatchingUp) return; // that one also waits for this correction
    facesCatchingUp = true;
    try {
        let seen, pending;
        do {
            await new Promise((r) => setTimeout(r, 500));
            seen = faceChanges;
            pending = (await api("/api/faces/regrouping")).pending;
        } while (pending || seen !== faceChanges || facesBeingSaved.size || faceAnswersPending);
    } catch (e) { /* refresh with what there is */ }
    facesCatchingUp = false;
    faceChanges += 1;
    // The current photo's stay until the new ones are there, so nothing flickers or closes.
    const current = state.currentId;
    [...detailCache.keys()].forEach((id) => { if (id !== current) detailCache.delete(id); });
    if (current !== null) loadDetail(current);
    await refreshPeople();
    if (qs("faces-modal-backdrop").hidden) return;
    if (people.tab === "groups") await reloadFaceGroups();
    else if (people.tab === "ignored") await loadIgnored();
    else if (people.personId !== null) await reconcilePersonManager(people.personId);
}

// Face boxes over the large view (toggled with its Faces button).

function renderFaceBoxes() {
    const layer = qs("lightbox-faces");
    const img = qs("lightbox-img");
    const photo = currentPhoto();
    const detail = photo && detailCache.get(photo.id);
    const faces = detail && detail.faces ? detail.faces : [];
    const button = qs("lightbox-faces-btn");
    button.hidden = !(people.status && people.status.model.valid);
    button.setAttribute("aria-pressed", String(!!state.showFaceBoxes));
    button.textContent = faces.length ? `Faces (${faces.length})` : "Faces";
    const show = state.showFaceBoxes && faces.length && !img.hidden && img.complete && img.naturalWidth
        && img.getAttribute("src") === photo.preview_url;
    layer.hidden = !show;
    if (!show) { layer.innerHTML = ""; return; }
    Object.assign(layer.style, {
        left: `${img.offsetLeft}px`, top: `${img.offsetTop}px`, width: `${img.offsetWidth}px`, height: `${img.offsetHeight}px`,
    });
    layer.innerHTML = faces.filter((f) => f.source !== "not_face" && f.source !== "ignored").map((f) => `
        <div class="face-box ${f.source || "unknown"}" style="left:${f.box[0] * 100}%;top:${f.box[1] * 100}%;width:${f.box[2] * 100}%;height:${f.box[3] * 100}%">
            ${f.name ? `<span>${esc(faceLabel(f))}</span>` : ""}
        </div>`).join(""); // unnamed faces get no label: a crowd would bury the names
}

async function toggleFaceBoxes() {
    state.showFaceBoxes = !state.showFaceBoxes;
    savePref("showFaceBoxes", state.showFaceBoxes);
    const id = state.currentId;
    if (state.showFaceBoxes && id !== null && !detailCache.has(id)) await loadDetail(id);
    renderFaceBoxes();
}

// --- Content search: the search text also finds photos that show it ---

function renderContentSearch() {
    const status = state.contentStatus;
    const ready = !!(status && status.model.valid);
    const job = status && status.job;
    const running = job && job.state === "RUNNING";
    const button = qs("content-search-btn");
    button.setAttribute("aria-pressed", String(ready && state.contentSearch));
    button.classList.toggle("not-set-up", !ready);
    button.title = ready
        ? (state.contentSearch ? "Searching by what photos show too (“bike”, “Fahrrad”). Click to search only names, folders, metadata and people"
            : "Click to also find photos by what they show (“bike”, “Fahrrad”)")
        : "Set up search by what photos show (“bike”, “Fahrrad”)…";
    let text = "";
    if (running) {
        text = job.phase === "Downloading the models"
            ? `Content search · downloading ${formatBytes(job.processed)} / ${formatBytes(job.total)}`
            : `Content search · ${job.phase}${job.total ? ` ${job.processed.toLocaleString()} / ${job.total.toLocaleString()}` : ""}`;
    } else if (job && job.state === "ERROR") {
        text = `Content search failed: ${job.message}`;
    } else if (job && job.state === "DONE" && job.described) {
        text = `Content search: ${plural(job.described, "photo")} described`;
    }
    qs("content-status").textContent = text;
    const missing = ready && !running ? status.not_described : 0;
    qs("content-index-btn").hidden = !missing;
    qs("content-index-btn").textContent = `Describe ${plural(missing || 0, "photo")} for content search`;
}

let contentPolling = false;
async function pollContentStatus() {
    if (contentPolling) return;
    contentPolling = true;
    let wasRunning = false;
    try {
        while (true) {
            state.contentStatus = await api("/api/content/status");
            renderContentSearch();
            if (state.contentStatus.job.state !== "RUNNING") {
                if (wasRunning && state.search) await loadPhotos(true); // more photos can match now
                break;
            }
            wasRunning = true;
            await new Promise((r) => setTimeout(r, 1500));
        }
    } catch (e) {
        /* shown again on the next poll */
    } finally {
        contentPolling = false;
    }
}

async function toggleContentSearch() {
    const status = state.contentStatus || await api("/api/content/status");
    if (!status.model.valid) {
        if (status.job.state === "RUNNING") return; // the download is under way
        const ok = confirm(
            `Searching by what photos show (“bike”, “Fahrrad”, in English, German and more) needs two pretrained models (${formatBytes(status.model.size)}): ${status.model.source}.\n\n` +
            `Download them once now? They're stored in ${status.model.path} and everything runs offline afterwards. ` +
            "Then every photo is described once from its thumbnail (about 2 minutes per 4,000 photos), and again for new scans.");
        if (!ok) return;
        try {
            await api("/api/content/setup", { method: "POST" });
            state.contentSearch = true;
            savePref("contentSearch", true);
            pollContentStatus();
        } catch (e) {
            sb.notify(e.message, { error: true });
        }
        return;
    }
    state.contentSearch = !state.contentSearch;
    savePref("contentSearch", state.contentSearch);
    renderContentSearch();
    if (state.search) onFiltersChanged();
}

async function indexContent() {
    try {
        await api("/api/content/index", { method: "POST" });
        pollContentStatus();
    } catch (e) {
        sb.notify(e.message, { error: true });
    }
}

// --- Sync library: drop entries whose photo file no longer exists (two steps) ---

let pendingSyncId = null;

function plural(n, word, many = `${word}s`) { return `${n.toLocaleString()} ${n === 1 ? word : many}`; }

// `intro`: optional line explaining why the dialog opened (e.g. right after removing a folder).
async function openSyncModal(intro = "") {
    pendingSyncId = null;
    qs("sync-intro").textContent = intro;
    qs("sync-intro").hidden = !intro;
    ["sync-report", "sync-result", "sync-error", "sync-confirm"].forEach((id) => { qs(id).hidden = true; });
    qs("sync-checking").hidden = false;
    qs("sync-cancel").textContent = "Cancel";
    qs("sync-modal-backdrop").hidden = false;
    qs("sync-cancel").focus();
    try {
        const report = await api("/api/library/sync/check", { method: "POST" });
        if (qs("sync-modal-backdrop").hidden) return; // closed while checking
        renderSyncReport(report);
    } catch (e) {
        qs("sync-checking").hidden = true;
        qs("sync-error").textContent = e.message;
        qs("sync-error").hidden = false;
    }
}

function renderSyncReport(report) {
    qs("sync-checking").hidden = true;
    qs("sync-report").hidden = false;
    const r = report.by_reason;
    const outside = r.missing + r.gone;
    qs("sync-summary").textContent = report.removable
        ? `Checked ${plural(report.checked, "library entry", "library entries")}. ${plural(report.removable, "photo")} no longer ${report.removable === 1 ? "exists" : "exist"} on disk:`
        : report.moved ? `Checked ${plural(report.checked, "library entry", "library entries")}. Nothing needs removing.`
        : `Checked ${plural(report.checked, "library entry", "library entries")}. Everything is in sync: every photo file is still on disk.`;
    qs("sync-reasons").innerHTML = [
        r.deleted_in_app ? `<li><strong>${r.deleted_in_app.toLocaleString()}</strong> deleted through this app (moved to the Trash)</li>` : "",
        outside ? `<li><strong>${outside.toLocaleString()}</strong> deleted or moved outside the app (e.g. in Finder)</li>` : "",
    ].join("");
    qs("sync-folders").innerHTML = report.top_folders.map((f) => `
        <div class="sync-folder"><span class="path" title="${esc(f.folder)}">${esc(f.folder)}</span><span class="count">${f.count.toLocaleString()}</span></div>
    `).join("") + (report.other_folders ? `<div class="sync-folder"><span class="path">+ ${plural(report.other_folders, "more folder")}</span><span></span></div>` : "");
    qs("sync-note").hidden = !report.removable;

    const unavailable = report.unavailable_volumes;
    qs("sync-unavailable").hidden = unavailable.length === 0;
    qs("sync-unavailable").textContent = unavailable.length
        ? `⚠ Skipped ${unavailable.map((v) => `${plural(v.count, "photo")} on ${v.volume}`).join(", ")}: the drive isn't connected. Connect it and sync again to check those.`
        : "";
    qs("sync-restored").hidden = !report.restored;
    qs("sync-restored").textContent = `${plural(report.restored, "photo")} you deleted through the app ${report.restored === 1 ? "is" : "are"} back on disk (e.g. put back from the Trash). ${report.restored === 1 ? "It is" : "They are"} left alone; rescan the folder to show ${report.restored === 1 ? "it" : "them"} again.`;

    qs("sync-moved").hidden = !report.moved;
    qs("sync-moved").innerHTML = report.moved ? `<b>${plural(report.moved, "photo")} moved or renamed:</b> ${report.moved === 1 ? "its entry follows" : "their entries follow"} the file, with marks, ratings, labels and faces.`
        + report.moved_folders.map((f) => `<div class="sync-folder"><span class="path" title="${esc(f.folder)}">${esc(f.folder)}</span><span class="count">${f.count.toLocaleString()}</span></div>`).join("") : "";
    const confirmBtn = qs("sync-confirm");
    const toDo = report.removable || report.moved;
    confirmBtn.hidden = !toDo;
    qs("sync-cancel").textContent = toDo ? "Cancel" : "Close";
    if (toDo) {
        pendingSyncId = report.sync_id;
        confirmBtn.textContent = [report.moved ? `Update ${plural(report.moved, "moved photo")}` : "",
            report.removable ? `remove ${plural(report.removable, "entry", "entries")}` : ""].filter(Boolean).join(", ").replace(/^./, (c) => c.toUpperCase());
        // Same pattern as the delete dialogs: armed only after a short delay.
        confirmBtn.disabled = true;
        const syncId = report.sync_id;
        setTimeout(() => { if (pendingSyncId === syncId) confirmBtn.disabled = false; }, 400);
    }
}

async function confirmSync() {
    if (!pendingSyncId) return;
    const confirmBtn = qs("sync-confirm");
    if (confirmBtn.disabled) return;
    confirmBtn.disabled = true;
    try {
        const result = await api("/api/library/sync/confirm", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ sync_id: pendingSyncId }),
        });
        pendingSyncId = null;
        qs("sync-report").hidden = true;
        confirmBtn.hidden = true;
        qs("sync-cancel").textContent = "Close";
        qs("sync-result").hidden = false;
        qs("sync-result").textContent =
            (result.moved ? `${plural(result.moved, "moved photo")} updated, with everything you did on ${result.moved === 1 ? "it" : "them"}. ` : "") +
            `Removed ${plural(result.removed, "entry", "entries")} from the library` +
            (result.cache_bytes_freed ? ` and freed ${formatBytes(result.cache_bytes_freed)} of cached thumbnails and previews.` : ".") +
            (result.skipped ? ` ${plural(result.skipped, "photo")} came back on disk since the check and ${result.skipped === 1 ? "was" : "were"} kept.` : "");
        detailCache.clear();
        await Promise.all([refreshStats(), refreshFacets(), loadPhotos(true)]);
    } catch (e) {
        qs("sync-error").textContent = e.message;
        qs("sync-error").hidden = false;
        confirmBtn.disabled = false;
    }
}

function closeSyncModal() {
    pendingSyncId = null;
    qs("sync-modal-backdrop").hidden = true;
}

function bindStaticControls() {
    qs("folder-places").addEventListener("click", onFolderBrowserClick);
    qs("folder-crumbs").addEventListener("click", onFolderBrowserClick);
    qs("folder-list").addEventListener("click", onFolderBrowserClick);
    qs("folder-list").addEventListener("dblclick", (e) => {
        const row = e.target.closest("[data-pick]");
        if (row) browseTo(row.dataset.pick);
    });
    qs("folder-up-btn").addEventListener("click", () => { if (browser.data && browser.data.parent) browseTo(browser.data.parent); });
    qs("folder-path-input").addEventListener("keydown", (e) => {
        if (e.key === "Enter") { e.preventDefault(); browseTo(e.target.value.trim()); }
    });
    // It shows the current folder: typing or pasting a path replaces it instead of
    // being appended to it ("/Users/me" + "/Volumes/Photos").
    let pathJustFocused = false;
    qs("folder-path-input").addEventListener("focus", (e) => { e.target.select(); pathJustFocused = true; });
    qs("folder-path-input").addEventListener("mouseup", (e) => {
        if (pathJustFocused) e.preventDefault(); // the click that focused it keeps the selection
        pathJustFocused = false;
    });
    qs("folder-path-input").addEventListener("keydown", () => { pathJustFocused = false; });
    qs("folder-finder-btn").addEventListener("click", chooseFolderInFinder);
    qs("folder-add-btn").addEventListener("click", addChosenFolder);
    qs("folder-cancel").addEventListener("click", closeFolderModal);
    qs("folder-modal-backdrop").addEventListener("click", (e) => {
        if (e.target === e.currentTarget) closeFolderModal();
    });
    qs("pause-btn").addEventListener("click", () => api("/api/scan/pause", { method: "POST" }).then(pollScanStatus).catch((err) => sb.notify(err.message, { error: true })));
    qs("resume-btn").addEventListener("click", () => api("/api/scan/resume", { method: "POST" }).then(() => { state.scanning = true; pollScanStatus(); }).catch((err) => sb.notify(err.message, { error: true })));
    qs("cancel-btn").addEventListener("click", () => api("/api/scan/cancel", { method: "POST" }).then(pollScanStatus).catch((err) => sb.notify(err.message, { error: true })));
    qs("load-more-btn").addEventListener("click", () => { state.page += 1; loadPhotos(false); });
    FILTER_SELECTS.concat(["sort-select"]).forEach((id) => {
        qs(id).addEventListener("change", () => {
            onFiltersChanged();
            // A focused dropdown would swallow the arrow keys (they'd change the filter
            // instead of moving between photos), so hand the keyboard back.
            qs(id).blur();
        });
    });

    qs("grid").addEventListener("click", onGridClick);
    qs("grid").addEventListener("error", onGridImageError, true);
    qs("infopanel").addEventListener("click", onInfoClick);
    qs("directory-list").addEventListener("click", onFolderTreeClick);
    qs("offline-list").addEventListener("click", onFolderTreeClick);
    qs("inactive-list").addEventListener("click", onFolderTreeClick);
    ["directory-list", "inactive-list"].forEach((id) => qs(id).addEventListener("dblclick", (e) => {
        if (e.target.closest("button")) return;
        window.getSelection().removeAllRanges();
        toggleFolderOpen(e.target.closest("[data-folder]"));
    }));
    document.querySelectorAll("[data-collection]").forEach((row) => {
        row.addEventListener("click", () => { selectCollection(row.dataset.collection); row.blur(); });
    });
    document.querySelectorAll(".side-toggle").forEach((btn) => {
        btn.addEventListener("click", () => {
            const section = btn.closest(".side-section");
            section.classList.toggle("closed");
            savePref(`closed.${section.dataset.section}`, section.classList.contains("closed"));
            btn.blur();
        });
    });
    qs("show-add-folder-btn").addEventListener("click", (e) => { e.currentTarget.blur(); openFolderModal(); });
    qs("subfolders-btn").addEventListener("click", (e) => { e.currentTarget.blur(); setIncludeSubfolders(!state.includeSubfolders); });
    renderSubfoldersButton();

    qs("search-input").addEventListener("input", () => { onSearchInput(); updateSearchSuggest(); });
    qs("search-input").addEventListener("keydown", (e) => {
        if (!qs("search-suggest").hidden) {
            const n = suggest.items.length;
            if (e.key === "ArrowDown" || e.key === "ArrowUp") {
                e.preventDefault();
                suggest.index = (suggest.index + (e.key === "ArrowDown" ? 1 : n - 1)) % n;
                renderSearchSuggest();
                return;
            }
            if (e.key === "Enter" || e.key === "Tab") { e.preventDefault(); pickSearchSuggest(suggest.index); return; }
            if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); hideSearchSuggest(); return; }
        }
        if (e.key === "Enter") { applySearch(); e.target.blur(); } // skip the typing delay, hand keys back to the grid
    });
    qs("search-input").addEventListener("blur", () => setTimeout(hideSearchSuggest, 150));
    qs("search-suggest").addEventListener("mousedown", (e) => {
        e.preventDefault(); // keep the focus in the field
        const b = e.target.closest("[data-suggest]");
        if (b) pickSearchSuggest(Number(b.dataset.suggest));
    });
    qs("toggle-filters-btn").addEventListener("click", (e) => { setFiltersVisible(qs("filter-panel").hidden); e.currentTarget.blur(); });
    qs("toggle-sidebar-btn").addEventListener("click", (e) => { togglePane("sidebar"); e.currentTarget.blur(); });
    qs("toggle-info-btn").addEventListener("click", (e) => { togglePane("info"); e.currentTarget.blur(); });
    bindSidebarResize();
    qs("reset-filters-btn").addEventListener("click", (e) => { resetFilters(); e.currentTarget.blur(); });
    qs("cell-size").addEventListener("input", (e) => setCellSize(Number(e.target.value)));
    qs("cell-size").addEventListener("change", (e) => e.target.blur());

    const stars = qs("toolbar-stars");
    stars.addEventListener("click", (e) => {
        const btn = e.target.closest("[data-rate]");
        if (btn && state.currentId !== null) setRating(state.currentId, Number(btn.dataset.rate));
        if (btn) btn.blur();
    });
    stars.addEventListener("mouseover", (e) => {
        const btn = e.target.closest("[data-rate]");
        if (!btn) return;
        stars.querySelectorAll("button").forEach((b) => b.classList.toggle("hover", Number(b.dataset.rate) <= Number(btn.dataset.rate)));
    });
    document.querySelectorAll(".flag-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
            if (state.currentId !== null) setMark(state.currentId, btn.dataset.mark);
            btn.blur();
        });
    });
    qs("shortcuts-btn").addEventListener("click", (e) => {
        qs("shortcuts-popover").hidden = !qs("shortcuts-popover").hidden;
        e.currentTarget.blur();
        e.stopPropagation();
    });
    document.addEventListener("click", (e) => {
        if (!e.target.closest("#shortcuts-popover") || e.target.closest("[data-open-keys]")) qs("shortcuts-popover").hidden = true;
        // The Tools menu closes on any click outside it, and after choosing an action in
        // it (not after ticking its checkbox).
        if (!e.target.closest("#tools-menu") || e.target.closest(".menu-item")) setToolsMenu(false);
    });
    qs("tools-btn").addEventListener("click", (e) => {
        setToolsMenu(qs("tools-menu").hidden);
        e.currentTarget.blur();
        e.stopPropagation();
    });
    qs("grid").addEventListener("change", onGridChange);
    document.addEventListener("keydown", onKeyDown);
    qs("grid").addEventListener("contextmenu", onGridContextMenu);
    qs("lightbox-img").addEventListener("contextmenu", onLightboxContextMenu);
    ["directory-list", "album-list", "people-list"].forEach((id) => qs(id).addEventListener("contextmenu", onSourceContextMenu));
    qs("play-btn").addEventListener("click", (e) => { e.currentTarget.blur(); playShown(); });
    qs("viewer-tab").addEventListener("click", (e) => {
        if (e.metaKey || e.ctrlKey || e.shiftKey) return; // a new tab or window, as with any link
        e.preventDefault();
        playLibrary();
    });
    qs("ctx-menu").addEventListener("click", onContextMenuClick);
    qs("ctx-menu").addEventListener("keydown", onContextMenuKeydown);
    qs("ctx-menu").addEventListener("contextmenu", (e) => e.preventDefault());
    document.addEventListener("pointerdown", (e) => { if (!e.target.closest("#ctx-menu")) closeContextMenu(); }, true);
    document.addEventListener("scroll", (e) => { if (!e.target.closest || !e.target.closest("#ctx-menu")) closeContextMenu(); }, true);
    window.addEventListener("resize", closeContextMenu);

    qs("delete-modal-cancel").addEventListener("click", closeDeleteModal);
    qs("delete-modal-confirm").addEventListener("click", confirmDelete);
    qs("delete-modal-backdrop").addEventListener("click", (e) => {
        if (e.target === e.currentTarget) closeDeleteModal();
    });
    qs("bulk-delete-modal-cancel").addEventListener("click", closeBulkDeleteModal);
    qs("bulk-delete-modal-confirm").addEventListener("click", confirmBulkDelete);
    qs("bulk-delete-modal-backdrop").addEventListener("click", (e) => {
        if (e.target === e.currentTarget) closeBulkDeleteModal();
    });

    qs("lightbox-close").addEventListener("click", closeLightbox);
    qs("lightbox-reveal").addEventListener("click", (e) => {
        if (state.currentId !== null) revealInFinder(state.currentId);
        e.currentTarget.blur();
    });
    qs("lightbox-prev").addEventListener("click", (e) => { moveCurrent(-1); e.currentTarget.blur(); });
    qs("lightbox-next").addEventListener("click", (e) => { moveCurrent(1); e.currentTarget.blur(); });
    qs("lightbox-backdrop").addEventListener("click", (e) => {
        // Clicking the dark area closes it; clicking the photo, caption or arrows doesn't.
        if (!e.target.closest("#lightbox-img, #lightbox-caption, .lightbox-nav, .lightbox-close")) closeLightbox();
    });

    qs("detect-duplicates-btn").addEventListener("click", detectDuplicates);
    qs("check-rotation-btn").addEventListener("click", (e) => { e.currentTarget.blur(); checkRotation(); });
    qs("people-list").addEventListener("click", onPeopleClick);
    qs("faces-setup-btn").addEventListener("click", (e) => { e.currentTarget.blur(); setUpFaceSearch(); });
    qs("detect-faces-btn").addEventListener("click", (e) => {
        e.currentTarget.blur();
        if (people.status && !people.status.model.valid) setUpFaceSearch(); else findFacesEverywhere();
    });
    qs("faces-all-btn").addEventListener("click", (e) => { e.currentTarget.blur(); findFacesEverywhere(); });
    qs("name-faces-row").addEventListener("click", (e) => { e.currentTarget.blur(); openFacesModal("groups"); });
    qs("name-faces-btn").addEventListener("click", (e) => { e.currentTarget.blur(); openFacesModal("groups"); });
    qs("manage-people-btn").addEventListener("click", (e) => {
        e.currentTarget.blur();
        const picked = people.list.find((p) => p.id === state.people[0]);
        const favorites = people.list.some((p) => p.favorite);
        openFacesModal(favorites && (!picked || picked.favorite) ? "favorites" : "people", picked ? picked.id : null);
    });
    qs("faces-people-filter").addEventListener("input", renderPeopleManagerList);
    qs("faces-person").addEventListener("keydown", (e) => {
        if (e.key !== "Enter") return;
        if (e.target.id === "person-name-input") renamePersonInManager();
        else if (e.target.id === "person-move-input") correctSelectedFaces("move");
    });
    qs("faces-modal-backdrop").addEventListener("click", onFacesModalClick);
    qs("faces-close").addEventListener("click", closeFacesModal);
    qs("event-banner-later").addEventListener("click", (e) => { e.currentTarget.blur(); eventBannerLater(); });
    qs("face-news").addEventListener("click", (e) => {
        const el = e.target.closest("[data-face-news]");
        if (!el) return;
        faceNewsSeen();
        if (el.dataset.faceNews === "name") openFacesModal("groups");
    });
    qs("faces-min-size").value = String(state.faceGroupMinSize);
    if (!qs("faces-min-size").value) qs("faces-min-size").value = "3";
    qs("faces-min-size").addEventListener("change", (e) => {
        e.currentTarget.blur();
        state.faceGroupMinSize = Number(e.currentTarget.value);
        savePref("faceGroupMinSize", state.faceGroupMinSize);
        people.shown = 20;
        loadFaceGroups();
    });
    qs("faces-select-all").addEventListener("change", (e) => {
        const on = e.currentTarget.checked;
        e.currentTarget.blur();
        people.lastGroupClick = null;
        for (let i = 0; i < Math.min(people.shown, people.groups.length); i++) selectGroup(i, on, false);
        people.lastGroupClick = null;
    });
    qs("faces-ignore-selected").addEventListener("click", (e) => { e.currentTarget.blur(); ignoreSelectedGroups(); });
    qs("faces-groups").addEventListener("keydown", (e) => {
        const input = e.target.closest(".face-name-input");
        if (input && e.key === "Enter" && !e.repeat) nameGroup(Number(input.closest("[data-group]").dataset.group));
    });
    qs("face-editor-name").addEventListener("keydown", (e) => { if (e.key === "Enter") correctFace("name"); });
    qs("lightbox-faces-btn").addEventListener("click", (e) => { e.currentTarget.blur(); toggleFaceBoxes(); });
    window.addEventListener("resize", () => { if (state.lightboxOpen) renderFaceBoxes(); });
    qs("content-search-btn").addEventListener("click", (e) => { e.preventDefault(); e.currentTarget.blur(); toggleContentSearch(); });
    qs("content-index-btn").addEventListener("click", (e) => { e.currentTarget.blur(); indexContent(); });
    qs("sync-library-btn").addEventListener("click", (e) => { e.currentTarget.blur(); openSyncModal(); });
    qs("sync-cancel").addEventListener("click", closeSyncModal);
    qs("sync-confirm").addEventListener("click", confirmSync);
    qs("sync-modal-backdrop").addEventListener("click", (e) => {
        if (e.target === e.currentTarget) closeSyncModal();
    });
    qs("duplicate-group-clear").addEventListener("click", clearDuplicateGroup);

    qs("select-all-matching-btn").addEventListener("click", selectAllMatching);
    // Not preventDefault(): the browser would then restore the box's old look after this
    // handler, overwriting the state updateBulkToolbar() just set.
    qs("select-all-loaded").addEventListener("click", (e) => { onSelectAllCheckbox(); updateBulkToolbar(); e.currentTarget.blur(); });
    qs("clear-selection-btn").addEventListener("click", (e) => { clearSelection(); e.currentTarget.blur(); });
    qs("deselect-all-btn").addEventListener("click", (e) => { clearSelection(); e.currentTarget.blur(); });
    qs("bulk-reset-btn").addEventListener("click", bulkReset);
    qs("bulk-unmark-delete-btn").addEventListener("click", (e) => { e.currentTarget.blur(); bulkUnmarkDelete(); });
    qs("bulk-album-select").addEventListener("change", (e) => { const v = e.currentTarget.value; e.currentTarget.value = ""; e.currentTarget.blur(); bulkAddToAlbum(v); });
    qs("bulk-album-remove-btn").addEventListener("click", (e) => { e.currentTarget.blur(); bulkRemoveFromAlbum(); });
    qs("album-list").addEventListener("click", onAlbumsClick);
    qs("new-album-btn").addEventListener("click", (e) => { e.currentTarget.blur(); createAlbum().catch((err) => sb.notify(err.message, { error: true })); });
    qs("bulk-rotate-left-btn").addEventListener("click", () => bulkRotate("LEFT"));
    document.querySelectorAll("[data-bulk-dismiss]").forEach((btn) => {
        btn.addEventListener("click", (e) => { e.currentTarget.blur(); bulkDismissTag(btn.dataset.bulkDismiss); });
    });
    qs("lightbox-badges").addEventListener("click", (e) => {
        const el = e.target.closest("[data-dismiss], [data-apply-rotation]");
        if (!el) return;
        if (el.dataset.dismiss) dismissTag(Number(el.dataset.photo), el.dataset.dismiss);
        else applyRotationSuggestion(Number(el.dataset.applyRotation), Number(el.dataset.degrees));
        el.blur();
    });
    qs("bulk-rotate-right-btn").addEventListener("click", () => bulkRotate("RIGHT"));
    qs("bulk-delete-btn").addEventListener("click", openBulkDeleteModal);
    qs("bulk-metadata-btn").addEventListener("click", (e) => { e.currentTarget.blur(); openMetaModal(renameTargets()); });
    qs("meta-cancel").addEventListener("click", closeMetaModal);
    qs("meta-confirm").addEventListener("click", confirmMeta);
    qs("meta-undo").addEventListener("click", () => undoMeta(meta.batchId));
    qs("meta-form").addEventListener("input", (e) => {
        const row = e.target.closest("[data-row]");
        if (e.target.dataset.field === "capture_mode") syncCaptureMode();
        if (row && !e.target.matches(".meta-check")) row.querySelector(".meta-check").checked = true;
    });
    qs("meta-modal-backdrop").addEventListener("click", (e) => {
        if (e.target === qs("meta-modal-backdrop")) closeMetaModal();
    });
    qs("bulk-rename-btn").addEventListener("click", (e) => { e.currentTarget.blur(); openRenameModal(renameTargets()); });
    qs("rename-cancel").addEventListener("click", closeRenameModal);
    qs("rename-confirm").addEventListener("click", confirmRename);
    qs("rename-undo").addEventListener("click", () => undoRename(rename.batchId));
    qs("rename-template").addEventListener("input", () => { syncRenamePreset(); planRenameSoon(); });
    qs("rename-start").addEventListener("input", planRenameSoon);
    qs("rename-preset").addEventListener("change", (e) => {
        if (e.target.value) { qs("rename-template").value = e.target.value; planRenameSoon(); }
        qs("rename-template").focus();
    });
    qs("rename-tokens").addEventListener("click", (e) => {
        const btn = e.target.closest("[data-token]");
        if (!btn) return;
        const input = qs("rename-template");
        const at = input.selectionStart ?? input.value.length;
        input.value = input.value.slice(0, at) + btn.dataset.token + input.value.slice(input.selectionEnd ?? at);
        input.focus();
        input.setSelectionRange(at + btn.dataset.token.length, at + btn.dataset.token.length);
        syncRenamePreset();
        planRenameSoon();
    });
    qs("rename-modal-backdrop").addEventListener("click", (e) => {
        if (e.target === qs("rename-modal-backdrop")) closeRenameModal();
    });
    document.querySelectorAll("[data-bulk-blur]").forEach((btn) => {
        btn.addEventListener("click", (e) => { e.currentTarget.blur(); bulkBlurVerdict(btn.dataset.bulkBlur || null); });
    });
    qs("blur-check-btn").addEventListener("click", (e) => { e.currentTarget.blur(); openBlurModal(); });
    qs("check-blur-btn").addEventListener("click", (e) => { e.currentTarget.blur(); startBlurCheck(false); });
    qs("blur-crops-toggle").addEventListener("change", (e) => { e.currentTarget.blur(); setBlurDetailCrops(e.currentTarget.checked); });
    qs("blur-close").addEventListener("click", closeBlurModal);
    qs("blur-train-btn").addEventListener("click", (e) => { e.currentTarget.blur(); trainBlurCheck(); });
    qs("blur-use-btn").addEventListener("click", (e) => { e.currentTarget.blur(); toggleBlurCheckForLabels(); });
    qs("blur-modal-backdrop").addEventListener("click", (e) => {
        if (e.target === qs("blur-modal-backdrop")) closeBlurModal();
    });
    document.querySelectorAll("[data-bulk-label]").forEach((btn) => {
        btn.addEventListener("click", () => bulkSetLabel(btn.dataset.bulkLabel));
    });
}

async function init() {
    restoreLayout();
    bindStaticControls();
    // From the event clean-up page: a folder, and maybe its photos marked for deletion.
    const opened = new URLSearchParams(location.search);
    if (opened.get("folder")) state.directory = opened.get("folder");
    if (opened.get("mark")) qs("filter-mark").value = opened.get("mark");
    updateChrome();
    if (opened.get("viewer")) { // the Viewer tab of another page
        history.replaceState(null, "", "/"); // a reload shows the library
        playLibrary();
    }
    // After the app was unreachable (restarted, laptop asleep): catch up and follow
    // whatever runs now.
    sb.onReconnect(() => {
        Promise.all([refreshStats(), refreshFacets(), refreshDirectories()]).catch(() => {});
        pollScanStatus();
        pollRotationStatus();
        pollBlurStatus();
        pollFaceStatus();
        pollContentStatus();
    });
    try {
        await Promise.all([refreshStats(), refreshFacets(), refreshDirectories(), loadPhotos(true)]);
    } catch (e) {
        sb.notify(e.message, { error: true });
    }
    pollScanStatus();
    pollRotationStatus(); // shows the last result, or follows a check already running
    pollBlurStatus();
    refreshPeople().then(() => {
        pollFaceStatus();
        checkFaceNews();
        // From the training center's "Name new faces…" link.
        if (new URLSearchParams(location.search).get("people") === "name") openFacesModal("groups");
    }).catch(() => {});
    pollContentStatus();
}

init();
