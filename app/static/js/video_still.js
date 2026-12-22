// Still from video (app/video_still.py): one frame of a MOV/MP4 with what passes through
// it replaced by background from other frames. Opened from a video's right-click menu.

const vs = {
    id: Number(document.querySelector(".vs-app").dataset.photoId),
    clip: null,        // the prepared clip: frames, size, part of the video
    base: null,        // position of the base frame
    report: null,      // the last result
    mode: "result",
    tool: "add",
    runs: [],
    working: false,
    painted: false,    // anything selected (or painted) since the masks were cleared
    things: null,      // what can be clicked in the base frame: ids per pixel, see loadThings
    hover: 0,
};

function qs(id) { return document.getElementById(id); }
function api(path, options) { return sb.apiJSON(path, options); } // js/common.js
const post = (path, body) => api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
const number = (x) => Number(x).toLocaleString("en-US");
const time = (ms) => (ms >= 1000 ? `${(ms / 1000).toFixed(2)} s` : `${ms.toFixed(1)} ms`);
const seconds = (s) => (s >= 60 ? `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, "0")}` : `${s.toFixed(1)} s`);

function showError(text) {
    qs("vs-error").textContent = text;
    qs("vs-error").hidden = !text;
}

function busy(title, text) {
    vs.working = Boolean(title);
    qs("vs-busy").hidden = !title;
    if (title) {
        qs("vs-busy-title").textContent = title;
        qs("vs-busy-text").textContent = text || "";
    }
    for (const b of document.querySelectorAll("#vs-repeat, #vs-reread, #vs-select-reset")) b.disabled = vs.working;
    qs("vs-strip").classList.toggle("disabled", vs.working);
}

// --- Reading the video ---------------------------------------------------------------------

function span() {
    if (qs("vs-span").hidden) return {};
    const start = Number(qs("vs-start").value), end = Number(qs("vs-end").value);
    return Number.isFinite(start) && Number.isFinite(end) && end > start ? { start, end } : {};
}

async function prepare(body = {}) {
    showError("");
    busy("Reading the video", "Reading frames and lining them up. A hand-held shot moves a little; each frame is matched to the others.");
    try {
        vs.clip = await post(`/api/video-still/${vs.id}/prepare`, body);
    } catch (e) {
        busy(null);
        qs("vs-work").hidden = true;
        showError(e.message);
        return;
    }
    const c = vs.clip;
    document.title = `Ghost Town · ${c.filename} · Keepers`;
    qs("vs-title").textContent = c.filename;
    qs("vs-meta").textContent = `${c.width} × ${c.height}  ·  ${seconds(c.duration)}  ·  ${c.frames.length} frames read`
        + (c.span[1] - c.span[0] < c.duration - 0.05 ? ` from ${seconds(c.span[0])} to ${seconds(c.span[1])}` : "");
    const long = c.duration > 12.05;
    qs("vs-span").hidden = !long;
    if (long) {
        qs("vs-start").max = qs("vs-end").max = c.duration.toFixed(1);
        qs("vs-start").value = c.span[0].toFixed(1);
        qs("vs-end").value = c.span[1].toFixed(1);
    }
    renderStrip();
    setupCanvas();
    renderPeople(c.people);
    busy(null);
    await compose(c.base);
}

// --- Saving next to the video --------------------------------------------------------------------

async function saveStill(e) {
    const r = vs.report, button = e.currentTarget;
    if (!r || vs.working) return;
    showError("");
    button.disabled = true;
    try {
        const saved = await post(`/api/video-still/${vs.id}/save`, { run: r.run, which: button.dataset.which });
        r.saved = `Saved as ${saved.filename} in ${saved.folder}`
            + (saved.inLibrary ? ", and added to the library." : ". It shows in the library after the next scan.");
        qs("vs-saved").textContent = r.saved;
    } catch (err) {
        showError(err.message);
    } finally {
        button.disabled = false;
    }
}

// --- The model that outlines people (optional, one download) -----------------------------------

const megabytes = (bytes) => `${(bytes / 1e6).toFixed(1)} MB`;

function renderPeople(people) {
    // Turned off under Tools → Models: nothing to offer here.
    qs("vs-people").hidden = people.ready || people.enabled === false;
    if (people.ready || people.enabled === false) return;
    qs("vs-people-source").textContent = `One download of ${megabytes(people.size)}: ${people.source}.`;
    const d = people.download;
    const running = d && (d.state === "waiting" || d.state === "downloading");
    qs("vs-people-get").hidden = running;
    qs("vs-people-get").textContent = d && d.state === "failed" ? "Try again" : `Download (${megabytes(people.size)})`;
    qs("vs-people-bar").hidden = !running;
    if (running) qs("vs-people-bar").firstElementChild.style.width = `${(100 * d.done_bytes / Math.max(1, d.total_bytes)).toFixed(0)}%`;
    qs("vs-people-state").textContent = d && d.state === "failed" ? `The download didn't work: ${d.error}` : (running ? "Downloading…" : "");
}

async function getPeopleModel() {
    showError("");
    let people;
    try {
        people = await post("/api/video-still/people-model", {});
    } catch (e) {
        showError(e.message);
        return;
    }
    while (!people.ready && people.download && ["waiting", "downloading"].includes(people.download.state)) {
        renderPeople(people);
        await new Promise((r) => setTimeout(r, 400));
        people = await api("/api/video-still/people-model");
    }
    renderPeople(people);
    if (people.ready && !vs.working) {
        vs.base = null;
        await prepare(span()); // read again with people outlined; the suggested frame may change
    }
}

function renderStrip() {
    const strip = qs("vs-strip");
    strip.replaceChildren(...vs.clip.frames.map((f) => {
        const b = document.createElement("button");
        b.className = "vs-frame";
        b.dataset.position = f.position;
        b.setAttribute("role", "option");
        b.title = `Frame ${f.index} at ${seconds(f.seconds)}`
            + (f.lined_up ? ` · ${(100 * f.moving).toFixed(1)}% moving` : " · couldn't be lined up with the others, not used");
        if (!f.lined_up) b.classList.add("off");
        const img = document.createElement("img");
        img.src = f.url;
        img.alt = "";
        img.loading = "lazy";
        const t = document.createElement("span");
        t.textContent = seconds(f.seconds);
        b.append(img, t);
        return b;
    }));
    markStrip();
}

function markStrip() {
    for (const b of qs("vs-strip").children) {
        const on = Number(b.dataset.position) === vs.base;
        b.classList.toggle("current", on);
        b.setAttribute("aria-selected", String(on));
    }
}

// --- Building the still --------------------------------------------------------------------

function paintedMask(canvas) {
    return vs.painted && hasPaint(canvas) ? canvas.toDataURL("image/png") : null;
}

async function compose(base) {
    if (vs.working) return;
    const changedBase = base !== vs.base;
    if (changedBase && vs.base !== null) clearPaint(); // a selection belongs to the frame it was made on
    vs.base = base;
    markStrip();
    showError("");
    busy("Building the still", "Finding what moves, choosing frames that show the background there and copying their pixels in.");
    try {
        const report = await post(`/api/video-still/${vs.id}/compose`, {
            base, ...span(), add: paintedMask(vs.addCanvas), keep: paintedMask(vs.keepCanvas), whole: true,
        });
        report.number = vs.runs.length + 1;
        vs.runs.push(report);
        vs.report = report;
        busy(null);
        qs("vs-work").hidden = false;
        display();
    } catch (e) {
        busy(null);
        showError(e.message);
    }
}

function line(name, value, extra = "") {
    const e = document.createElement("div"), label = document.createElement("span"), v = document.createElement("b");
    e.className = `vs-line ${extra}`;
    label.textContent = name;
    v.textContent = value;
    e.append(label, v);
    return e;
}

function display() {
    const r = vs.report, c = vs.clip, partial = r.uncoveredPixels > 0;
    const donors = r.frames.filter((f) => f.role === "donor");
    const allKept = !donors.length && r.things.length > 0 && vs.painted; // something there, kept on purpose
    const noModel = !c.people.used; // someone walking along with the camera can't be found then
    const hint = !donors.length && !allKept && noModel;
    qs("vs-people").classList.toggle("hint", hint);
    qs("vs-crop-mode").hidden = !partial;
    qs("vs-coverage").className = `vs-badge${partial ? " warn" : ""}`;
    qs("vs-coverage").textContent = partial ? `${number(r.uncoveredPixels)} pixels uncovered`
        : donors.length ? `${(100 * r.replacedShare).toFixed(1)}% of the picture replaced` : "Nothing to replace";
    qs("vs-outtitle").textContent = partial ? "Two ways to save" : donors.length ? "Still ready"
        : allKept ? "Nothing removed" : "Nothing found in front";
    const base = r.frames[0];
    let details;
    if (allKept) {
        details = `Frame ${base.index} (${seconds(base.seconds)}) as recorded: you kept what was outlined. Click it in Select to remove it again.`;
    } else if (!donors.length) {
        details = `Frame ${base.index} (${seconds(base.seconds)}) shows nothing in front that moves compared with the other frames. People and cars further off stay as they are.`
            + (noModel ? ` Someone walking along with the camera stays in about the same place in every frame and looks like background: they are only found with the people model. ${c.people.enabled === false ? "It is turned off under Tools → Models on the photos page." : `Download it below (${megabytes(c.people.size)}, once).`}`
                : " Choose another frame below if something is in the way.");
    } else {
        const list = donors.map((d) => `${d.index}`).join(", ");
        details = `Frame ${base.index} (${seconds(base.seconds)}) is the base. ${donors.length === 1 ? "Frame" : "Frames"} ${list} ${donors.length === 1 ? "fills" : "fill"} in what moved`
            + `${r.paintedShare > 0 ? " and what you selected" : ""}. Every replaced pixel is copied from a recorded frame, lined up with the base.`;
    }
    if (partial) details += " No frame shows the scene behind part of what you selected. The crop leaves that part out; the full image keeps the gap transparent.";
    qs("vs-details").textContent = details;

    const save = qs("vs-save"), alt = qs("vs-save-alt");
    save.textContent = partial ? "Save cropped PNG" : "Save PNG";
    save.dataset.which = partial && r.downloads.crop ? "crop" : "result";
    alt.hidden = !partial;
    alt.dataset.which = "result";
    qs("vs-saved").textContent = r.saved || "";

    qs("vs-run-no").textContent = `Run ${r.number}`;
    const m = r.elapsedMs;
    qs("vs-metrics").replaceChildren(
        line("Find what moves, choose frames", time(m.plan)),
        line(`Decode ${r.frames.length} frames at full size`, time(m.decode)),
        line("Copy pixels", time(m.copy)),
        line(`Encode ${partial ? "PNGs" : "PNG"} and views`, time(m.encode)),
        line("Total", time(m.total), "total"),
    );
    qs("vs-sessions").hidden = vs.runs.length < 2;
    qs("vs-history-title").textContent = `Session history · ${vs.runs.length} runs`;
    qs("vs-records").replaceChildren(...vs.runs.slice().reverse().map((x) =>
        line(`Run ${x.number} · frame ${x.frames[0].index}${x.paintedShare > 0 ? " · selected" : ""}`, time(x.elapsedMs.total))));
    qs("vs-in").src = r.files["base.jpg"];
    qs("vs-mask").src = r.files["mask.png"];
    qs("vs-split").value = "43";
    show(vs.mode === "crop" && !partial ? "result" : vs.mode);
    loadThings(r);
}

// --- Views: result, compare, pixel map, crop, select ------------------------------------------

function show(mode) {
    vs.mode = mode;
    const r = vs.report, c = vs.clip;
    const crop = mode === "crop" && r.crop;
    const w = crop ? r.crop.width : c.width, h = crop ? r.crop.height : c.height;
    const photo = qs("vs-photo");
    photo.style.aspectRatio = `${w} / ${h}`;
    photo.style.width = `min(100%, ${Math.round(620 * w / h)}px)`;
    for (const b of qs("vs-modes").querySelectorAll("button")) b.setAttribute("aria-pressed", String(b.dataset.mode === mode));
    const compare = mode === "compare", select = mode === "select";
    qs("vs-reveal").hidden = !compare;
    qs("vs-handle").hidden = !compare;
    qs("vs-things").hidden = !select;
    qs("vs-select").hidden = !select;
    photo.classList.toggle("selecting", select);
    /* Brush (off for now):
    const paint = mode === "paint";
    qs("vs-mask").hidden = !paint;
    qs("vs-paint").hidden = !paint;
    qs("vs-brush").hidden = !paint;
    photo.classList.toggle("painting", paint);
    */
    qs("vs-pixels").textContent = `${number(w)} × ${number(h)}`;
    const out = qs("vs-out");
    out.src = mode === "map" ? r.files["map.jpg"] : crop ? r.files["crop.png"] : select ? r.files["base.jpg"] : r.files["result.png"];
    out.alt = { map: "Pixel map", crop: "Cropped result", select: "Base frame" }[mode] || "Result";

    const legend = qs("vs-legend");
    legend.replaceChildren();
    if (mode === "map") {
        const item = (colour, name) => {
            const a = document.createElement("span"), i = document.createElement("i");
            i.className = "vs-key";
            i.style.background = colour;
            a.className = "vs-keys";
            a.append(i, name);
            legend.append(a);
        };
        const total = r.width * r.height;
        for (const f of r.frames) item(f.colour, `Frame ${f.index}${f.role === "base" ? " (base)" : ""} · ${(100 * f.pixels / total).toFixed(2)}%`);
        if (r.uncoveredPixels) item("#e21566", "Uncovered");
    } else if (compare) {
        legend.textContent = "Drag the divider to compare the base frame with the result.";
        reveal();
    } else if (select) {
        legend.textContent = "The base frame. Red: removed in the result. Amber outline: kept. Click one to switch it; the still is built again.";
    } else if (crop) {
        legend.textContent = `The crop is the largest rectangle without a gap: ${number(r.crop.width)} × ${number(r.crop.height)}.`;
    } else {
        legend.textContent = r.uncoveredPixels ? "The checkerboard marks pixels no frame shows."
            : `${number(r.replacedPixels)} pixels copied from other frames; all others are the base frame's own.`;
    }
}

function reveal() {
    const v = Number(qs("vs-split").value);
    qs("vs-reveal").style.clipPath = `inset(0 ${100 - v}% 0 0)`;
    qs("vs-bar").style.left = `${v}%`;
    qs("vs-tag-left").hidden = v < 28;
    qs("vs-tag-right").hidden = v > 72;
}

// --- Selection masks: two at working size (remove, keep), sent with each build ----------------
// The brush painted into these; clicking a thing now fills its shape in.

function setupCanvas() {
    const [w, h] = vs.clip.work;
    vs.addCanvas = Object.assign(document.createElement("canvas"), { width: w, height: h });
    vs.keepCanvas = Object.assign(document.createElement("canvas"), { width: w, height: h });
    vs.painted = false;
}

function hasPaint(canvas) {
    const data = canvas.getContext("2d").getImageData(0, 0, canvas.width, canvas.height).data;
    for (let i = 3; i < data.length; i += 4) if (data[i]) return true;
    return false;
}

function clearPaint() {
    for (const c of [vs.addCanvas, vs.keepCanvas]) if (c) c.getContext("2d").clearRect(0, 0, c.width, c.height);
    vs.painted = false;
}

// --- Select: click what is outlined to remove it or bring it back -------------------------------
// things.png holds an id per pixel of the base frame at working size (0: nothing there);
// the report says for each id whether it is removed in this result.

async function loadThings(report) {
    vs.things = null;
    vs.hover = 0;
    const img = new Image();
    img.src = report.files["things.png"];
    try {
        await img.decode();
    } catch {
        return;
    }
    if (vs.report !== report) return; // a newer result came in meanwhile
    const w = img.naturalWidth, h = img.naturalHeight;
    const c = Object.assign(document.createElement("canvas"), { width: w, height: h });
    const ctx = c.getContext("2d", { willReadFrequently: true });
    ctx.drawImage(img, 0, 0);
    const data = ctx.getImageData(0, 0, w, h).data, ids = new Uint8Array(w * h);
    for (let i = 0; i < ids.length; i++) ids[i] = data[4 * i];
    vs.things = { ids, w, h, byId: new Map(report.things.map((t) => [t.id, t])) };
    const view = qs("vs-things");
    view.width = w;
    view.height = h;
    drawThings();
}

// The palette's amber (Tools → Colours) as [r, g, b], for the outlines drawn pixel by pixel.
function amberRGB() {
    const hex = getComputedStyle(document.documentElement).getPropertyValue("--amber").trim();
    const m = /^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(hex);
    return m ? [1, 2, 3].map((i) => parseInt(m[i], 16)) : [250, 188, 2];
}

function drawThings() {
    const amber = amberRGB();
    const view = qs("vs-things"), t = vs.things;
    if (!t) return;
    const ctx = view.getContext("2d"), image = ctx.createImageData(t.w, t.h), px = image.data, { ids, w, h } = t;
    for (let y = 0; y < h; y++) {
        for (let x = 0; x < w; x++) {
            const i = y * w + x, id = ids[i];
            if (!id) continue;
            const thing = t.byId.get(id), hovered = id === vs.hover;
            const edge = x === 0 || y === 0 || x === w - 1 || y === h - 1
                || ids[i - 1] !== id || ids[i + 1] !== id || ids[i - w] !== id || ids[i + w] !== id;
            const o = 4 * i;
            if (edge) {
                [px[o], px[o + 1], px[o + 2], px[o + 3]] = thing && thing.removed ? [226, 21, 102, 255]
                    : thing && thing.blocked ? [150, 150, 150, 255] : [...amber, 255];
            } else if (thing && thing.removed) {
                [px[o], px[o + 1], px[o + 2], px[o + 3]] = [226, 21, 102, hovered ? 90 : 130];
            } else if (hovered) {
                [px[o], px[o + 1], px[o + 2], px[o + 3]] = [...amber, 90];
            }
        }
    }
    ctx.putImageData(image, 0, 0);
    const list = vs.report.things, removed = list.filter((x) => x.removed).length;
    const blocked = list.filter((x) => x.blocked).length;
    qs("vs-select-state").textContent = !list.length ? "Nothing in front was found in this frame: nobody walking past close by, no car."
        + (vs.clip.people.used ? "" : vs.clip.people.enabled === false ? " Someone walking along with the camera is only found with the people model, which is turned off (Tools → Models)."
            : " Someone walking along with the camera is only found with the people model (on the right).")
        : `${removed} of ${list.length} removed.`
        + (blocked ? ` ${blocked === 1 ? "One" : blocked} outlined in grey couldn't be removed: no frame shows what is behind ${blocked === 1 ? "it" : "them"}. Another base frame may.` : "");
    qs("vs-select-reset").hidden = !vs.painted;
}

function thingAt(e) {
    const t = vs.things;
    if (!t) return 0;
    const box = qs("vs-things").getBoundingClientRect();
    const x = Math.floor((e.clientX - box.left) * t.w / box.width), y = Math.floor((e.clientY - box.top) * t.h / box.height);
    return x >= 0 && y >= 0 && x < t.w && y < t.h ? t.ids[y * t.w + x] : 0;
}

// How much of a thing a mask covers (0-1), and filling a thing's shape in or out of a mask.
function covered(canvas, id) {
    const { ids } = vs.things, data = canvas.getContext("2d").getImageData(0, 0, canvas.width, canvas.height).data;
    let n = 0, on = 0;
    for (let i = 0; i < ids.length; i++) if (ids[i] === id) { n++; if (data[4 * i + 3]) on++; }
    return n ? on / n : 0;
}

function setShape(canvas, id, on) {
    const { ids } = vs.things, ctx = canvas.getContext("2d"), image = ctx.getImageData(0, 0, canvas.width, canvas.height);
    for (let i = 0; i < ids.length; i++) if (ids[i] === id) image.data[4 * i + 3] = on ? 255 : 0;
    ctx.putImageData(image, 0, 0);
}

function onThingClick(e) {
    if (vs.mode !== "select" || vs.working || !vs.things) return;
    const id = thingAt(e), thing = vs.things.byId.get(id);
    if (!thing) return;
    if (thing.blocked) {
        setShape(vs.addCanvas, id, false); // asked to go but couldn't: stop asking
    } else if (thing.removed) {
        // Removed: chosen earlier, so unchoose it; otherwise found by itself, so keep it.
        if (covered(vs.addCanvas, id) > 0.5) setShape(vs.addCanvas, id, false);
        else { setShape(vs.keepCanvas, id, true); setShape(vs.addCanvas, id, false); }
    } else if (covered(vs.keepCanvas, id) > 0.5) {
        setShape(vs.keepCanvas, id, false);
    } else {
        setShape(vs.addCanvas, id, true);
        setShape(vs.keepCanvas, id, false);
    }
    vs.painted = hasPaint(vs.addCanvas) || hasPaint(vs.keepCanvas);
    compose(vs.base);
}

function onThingHover(e) {
    const id = vs.working ? 0 : thingAt(e);
    qs("vs-things").style.cursor = id ? "pointer" : "default";
    const thing = vs.things && vs.things.byId.get(id);
    qs("vs-things").title = !thing ? "" : thing.removed ? "Click to keep this"
        : thing.blocked ? "No frame shows what is behind this. Click to stop trying." : "Click to remove this";
    if (id !== vs.hover) {
        vs.hover = id;
        drawThings();
    }
}

function resetSelection() {
    clearPaint();
    compose(vs.base);
}

/* Brush (off for now, Select replaces it). It painted into the same two masks; to bring
   it back, restore its parts in video_still.html and the wiring at the end of this file.

function redraw() {
    const view = qs("vs-paint"), ctx = view.getContext("2d");
    ctx.clearRect(0, 0, view.width, view.height);
    const tint = (source, colour) => {
        const t = document.createElement("canvas");
        t.width = view.width;
        t.height = view.height;
        const tc = t.getContext("2d");
        tc.drawImage(source, 0, 0);
        tc.globalCompositeOperation = "source-in";
        tc.fillStyle = colour;
        tc.fillRect(0, 0, t.width, t.height);
        ctx.drawImage(t, 0, 0);
    };
    tint(vs.addCanvas, "rgba(226, 21, 102, 0.55)");
    tint(vs.keepCanvas, "rgba(16, 160, 110, 0.55)");
}

let stroke = null;

function point(e) {
    const view = qs("vs-paint"), box = view.getBoundingClientRect();
    return { x: (e.clientX - box.left) * view.width / box.width, y: (e.clientY - box.top) * view.height / box.height };
}

function dab(from, to) {
    const radius = Number(qs("vs-size").value);
    const targets = vs.tool === "add" ? [[vs.addCanvas, "source-over"], [vs.keepCanvas, "destination-out"]]
        : vs.tool === "keep" ? [[vs.keepCanvas, "source-over"], [vs.addCanvas, "destination-out"]]
            : [[vs.addCanvas, "destination-out"], [vs.keepCanvas, "destination-out"]];
    for (const [canvas, op] of targets) {
        const ctx = canvas.getContext("2d");
        ctx.globalCompositeOperation = op;
        ctx.strokeStyle = ctx.fillStyle = "#000";
        ctx.lineCap = ctx.lineJoin = "round";
        ctx.lineWidth = radius * 2;
        ctx.beginPath();
        ctx.moveTo(from.x, from.y);
        ctx.lineTo(to.x, to.y);
        ctx.stroke();
        ctx.beginPath();
        ctx.arc(to.x, to.y, radius, 0, Math.PI * 2);
        ctx.fill();
    }
    vs.painted = true;
    redraw();
}

function onPaintDown(e) {
    if (vs.mode !== "paint" || e.button !== 0) return;
    e.preventDefault();
    qs("vs-paint").setPointerCapture(e.pointerId);
    stroke = point(e);
    dab(stroke, stroke);
}

function onPaintMove(e) {
    if (!stroke) return;
    const p = point(e);
    dab(stroke, p);
    stroke = p;
}

function onPaintUp() { stroke = null; }
*/

// --- Export --------------------------------------------------------------------------------

function exportJson() {
    const runs = vs.runs.map(({ files, downloads, ...rest }) => rest);
    const url = URL.createObjectURL(new Blob([JSON.stringify({ video: vs.clip.filename, runs }, null, 2)], { type: "application/json" }));
    const a = Object.assign(document.createElement("a"), { href: url, download: `${vs.clip.filename.replace(/\.[^.]+$/, "")}_still_session.json` });
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 20000);
}

// --- Wiring --------------------------------------------------------------------------------

for (const b of qs("vs-modes").querySelectorAll("button")) b.addEventListener("click", () => show(b.dataset.mode));
/* Brush (off for now):
for (const b of qs("vs-tools").querySelectorAll("button")) {
    b.addEventListener("click", () => {
        vs.tool = b.dataset.tool;
        for (const x of qs("vs-tools").querySelectorAll("button")) x.setAttribute("aria-pressed", String(x === b));
    });
}
*/
qs("vs-split").addEventListener("input", reveal);
qs("vs-strip").addEventListener("click", (e) => {
    const b = e.target.closest(".vs-frame");
    if (b && !vs.working) compose(Number(b.dataset.position));
});
/* Brush (off for now):
qs("vs-paint").addEventListener("pointerdown", onPaintDown);
qs("vs-paint").addEventListener("pointermove", onPaintMove);
qs("vs-paint").addEventListener("pointerup", onPaintUp);
qs("vs-paint").addEventListener("pointercancel", onPaintUp);
qs("vs-clear").addEventListener("click", () => { clearPaint(); redraw(); });
qs("vs-apply").addEventListener("click", () => compose(vs.base));
*/
qs("vs-things").addEventListener("click", onThingClick);
qs("vs-things").addEventListener("pointermove", onThingHover);
qs("vs-things").addEventListener("pointerleave", () => { vs.hover = 0; drawThings(); });
qs("vs-select-reset").addEventListener("click", resetSelection);
qs("vs-repeat").addEventListener("click", () => compose(vs.base));
qs("vs-json").addEventListener("click", exportJson);
qs("vs-reread").addEventListener("click", () => { vs.base = null; prepare(span()); });
qs("vs-people-get").addEventListener("click", getPeopleModel);
qs("vs-save").addEventListener("click", saveStill);
qs("vs-save-alt").addEventListener("click", saveStill);

prepare();
