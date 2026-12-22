// PeopleLapse: one person through the years, as a video (app/peoplelapse.py).

const pl = {
    person: null, plan: null, cursor: null, exclude: new Set(), include: new Set(),
    yaw: 0, pitch: 0.57, polling: false, reading: false, timer: null,
};
const DEFAULT_PITCH = 0.57;

function qs(id) { return document.getElementById(id); }
function esc(v) { return String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])); }
function plural(n, word, many = `${word}s`) { return `${Number(n).toLocaleString()} ${n === 1 ? word : many}`; }
function loadPref(key, fallback) { try { const v = localStorage.getItem(`sb.lapse.${key}`); return v === null ? fallback : JSON.parse(v); } catch (e) { return fallback; } }
function savePref(key, value) { try { localStorage.setItem(`sb.lapse.${key}`, JSON.stringify(value)); } catch (e) { /* private mode */ } }

function api(path, options) { return sb.apiJSON(path, options); } // js/common.js: readable errors, retries reads
const post = (path, body) => api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

let flashTimer = null;
function flash(text) {
    qs("pl-flash").textContent = text;
    clearTimeout(flashTimer);
    flashTimer = setTimeout(() => { qs("pl-flash").textContent = ""; }, 4000);
}

function number(id) { const v = Number(qs(id).value); return qs(id).value !== "" && Number.isFinite(v) ? v : null; }

function request() {
    return {
        person_id: pl.person,
        start: number("pl-start"), end: number("pl-end"),
        seconds_per_photo: number("pl-per") || 0.5, total_seconds: number("pl-total") || 30,
        spacing: qs("pl-spacing").value, newest_first: qs("pl-order").value === "new", strictness: qs("pl-strict").value,
        yaw: pl.yaw, pitch: pl.pitch, format: qs("pl-format").value, framing: qs("pl-framing").value,
        exclude: [...pl.exclude], include: [...pl.include],
    };
}

function day(iso) { return iso ? new Date(iso).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" }) : ""; }

async function loadPlan(setYears = false) {
    if (pl.person === null) return;
    try {
        pl.plan = await post("/api/peoplelapse/plan", request());
    } catch (e) { flash(e.message); return; }
    if (setYears && pl.plan.years) {
        qs("pl-start").value = pl.plan.years[0];
        qs("pl-end").value = pl.plan.years[1];
        pl.plan = await post("/api/peoplelapse/plan", request());
    }
    render();
    if (pl.plan.missing && !pl.reading) readFaces();
}

function schedulePlan() {
    clearTimeout(pl.timer);
    pl.timer = setTimeout(() => loadPlan(), 250);
}

async function readFaces() {
    pl.reading = true;
    try {
        await post("/api/peoplelapse/read-faces", request());
        poll();
    } catch (e) { pl.reading = false; flash(e.message); }
}

async function poll() {
    if (pl.polling) return;
    pl.polling = true;
    qs("pl-progress").hidden = false;
    try {
        while (true) {
            const s = await api("/api/peoplelapse/status");
            qs("pl-bar").style.width = `${s.total ? Math.round(100 * s.processed / s.total) : 0}%`;
            qs("pl-progress-text").textContent = s.state === "RUNNING" ? `${s.phase || "Starting"}… ${s.processed.toLocaleString()} of ${s.total.toLocaleString()}` : "";
            if (s.state !== "RUNNING") {
                qs("pl-render").disabled = false;
                if (s.state === "ERROR") flash(s.message);
                if (s.state === "DONE" && s.video) showVideo(s);
                if (pl.reading) { pl.reading = false; await loadPlan(); }
                break;
            }
            qs("pl-render").disabled = true;
            await new Promise((r) => setTimeout(r, 800));
        }
    } catch (e) {
        flash(e.message);
    } finally {
        pl.polling = false;
        qs("pl-progress").hidden = true;
    }
}

function render() {
    const p = pl.plan;
    const selected = new Set(p.selected);
    const name = qs("pl-person").selectedOptions[0]?.dataset.name || "";
    qs("pl-title").textContent = `People Lapse — ${name}`;
    const short = p.selected.length < p.wanted;
    qs("pl-count").innerHTML = `${plural(p.wanted, "photo")} wanted · <b>${plural(p.selected.length, "photo")}</b> in the video: <b>${p.seconds} s</b>${short ? ` (only ${plural(p.available, "photo")} available)` : ""}`;
    qs("pl-angle").innerHTML = pl.yaw || pl.pitch !== DEFAULT_PITCH
        ? '<button class="link-btn" id="pl-angle-reset">Back to straight at the camera</button>' : "";
    qs("pl-summary").textContent = p.missing
        ? `Looking at ${plural(p.missing, "face")} of ${name} first (only once)…`
        : `${plural(p.candidates.length, "clear photo")} at this angle, ${p.selected.length.toLocaleString()} chosen: the most even spread over the years. Click one to leave it out or put it in.`;
    qs("pl-grid").innerHTML = p.candidates.map((c) => `
        <button class="ev-face pl-tile ${selected.has(c.id) ? "ticked" : "pl-out"}${pl.exclude.has(c.id) ? " crossed" : ""}${c.id === pl.cursor ? " cursor" : ""}" data-tile="${c.id}" title="${esc(c.filename)} · ${day(c.taken)}">
            <img src="${c.crop_url}" alt="" loading="lazy">
            <span class="ev-face-score">${new Date(c.taken).getFullYear()}</span>
        </button>`).join("") || `<p class="tr-empty">${p.missing ? "One moment…" : "No photos fit these settings. Try another time window, or a looser angle."}</p>`;
    const reasons = Object.entries(p.left_out).filter(([, n]) => n).map(([why, n]) => `${why}: ${n.toLocaleString()}`);
    qs("pl-left-out").textContent = reasons.length ? `Left out — ${reasons.join(" · ")}` : "";
    renderPreview();
}

function renderPreview() {
    const c = pl.plan && pl.plan.candidates.find((x) => x.id === pl.cursor);
    const box = qs("pl-preview");
    if (!c) { box.innerHTML = '<p class="pl-note">Point at a photo to see its frame.</p>'; return; }
    const picked = pl.plan.selected.includes(c.id);
    box.innerHTML = `<img class="pl-frame" src="/api/peoplelapse/frame/${c.id}?format=${qs("pl-format").value}&framing=${qs("pl-framing").value}" alt="">
        <div class="ev-detail-name">${esc(c.filename)}</div>
        <div class="ev-detail-meta">${day(c.taken)} · ${picked ? "in the video" : "not in the video"}</div>
        <button class="btn tr-answer" data-toggle="${c.id}">${picked ? "Leave it out" : "Put it in"}</button>
        <button class="btn tr-answer" data-match="${c.id}" title="Pick photos with this head position">Match this angle</button>`;
}

function toggle(id) {
    if (pl.plan.selected.includes(id)) { pl.include.delete(id); pl.exclude.add(id); }
    else { pl.exclude.delete(id); pl.include.add(id); }
    saveChoices();
    schedulePlan();
}

function saveChoices() { savePref(`choices:${pl.person}`, { exclude: [...pl.exclude], include: [...pl.include] }); }

function showVideo(s) {
    qs("pl-result").hidden = false;
    qs("pl-result").innerHTML = `<video controls autoplay loop src="${s.url}"></video>
        <div class="ev-actions"><a class="btn btn-primary" href="${s.url}?download=true" download>Download</a>
        <span class="ev-note">${plural(s.photos, "photo")}, ${s.seconds} s · not saved until you download it</span></div>`;
}

async function init() {
    try {
        const { ready, people } = await api("/api/peoplelapse/people");
        if (!ready) { qs("pl-summary").textContent = "Set up face search first (People on the photos page)."; return; }
        qs("pl-person").innerHTML = people.map((p) => `<option value="${p.id}" data-name="${esc(p.name)}">${p.favorite ? "★ " : ""}${esc(p.name)} (${p.photos.toLocaleString()})</option>`).join("");
        const saved = loadPref("person", null);
        if (people.some((p) => p.id === saved)) qs("pl-person").value = saved;
    } catch (e) { flash(e.message); return; }
    qs("pl-person").addEventListener("change", (e) => { e.target.blur(); selectPerson(); });
    ["pl-start", "pl-end", "pl-per", "pl-total"].forEach((id) => qs(id).addEventListener("input", schedulePlan));
    ["pl-order", "pl-spacing", "pl-strict", "pl-format", "pl-framing"].forEach((id) => qs(id).addEventListener("change", (e) => { e.target.blur(); loadPlan(); }));
    qs("pl-render").addEventListener("click", async (e) => {
        e.currentTarget.blur();
        try {
            await post("/api/peoplelapse/render", request());
            poll();
        } catch (err) { flash(err.message); }
    });
    document.addEventListener("click", (e) => {
        const el = e.target.closest("[data-tile],[data-toggle],[data-match],#pl-angle-reset");
        if (!el) return;
        if (el.dataset.tile) { pl.cursor = Number(el.dataset.tile); toggle(pl.cursor); }
        else if (el.dataset.toggle) toggle(Number(el.dataset.toggle));
        else if (el.dataset.match) {
            const c = pl.plan.candidates.find((x) => x.id === Number(el.dataset.match));
            pl.yaw = c.yaw; pl.pitch = c.pitch;
            loadPlan();
        } else { pl.yaw = 0; pl.pitch = DEFAULT_PITCH; loadPlan(); }
    });
    document.addEventListener("mouseover", (e) => {
        const tile = e.target.closest && e.target.closest("[data-tile]");
        if (tile && pl.cursor !== Number(tile.dataset.tile)) { pl.cursor = Number(tile.dataset.tile); renderPreview(); }
    });
    selectPerson();
    poll();
}

function selectPerson() {
    pl.person = Number(qs("pl-person").value);
    savePref("person", pl.person);
    const saved = loadPref(`choices:${pl.person}`, { exclude: [], include: [] });
    pl.exclude = new Set(saved.exclude);
    pl.include = new Set(saved.include);
    pl.yaw = 0; pl.pitch = DEFAULT_PITCH; pl.cursor = null;
    qs("pl-start").value = ""; qs("pl-end").value = "";
    loadPlan(true);
}

init();
