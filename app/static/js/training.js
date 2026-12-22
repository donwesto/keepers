// Training center: one section per model, judged with single keys (app/training.py).

const SECTIONS = {
    rotation: {
        title: "Rotation",
        desc: "Photos that may be turned, the likeliest first: the rotation model weighed with faces (the right way up, or only when turned) and how often the camera got it wrong in your answers. Say how each one needs turning; the ones that do are listed under “Needs rotation” for you to turn — nothing is turned here.",
        keys: [["training.fine", "Fine as it is", "fine"], ["training.left", "Turn left", "left"], ["training.right", "Turn right", "right"], ["training.upsideDown", "Upside down", "180"]],
        versionAccuracy: (e) => e.validation_accuracy,
    },
    blur: {
        title: "Blur",
        desc: "Find the badly blurred photos. {blur.bad} records bad blur; the photos page lists them under “Bad blur”, where you decide what to delete. A little soft but worth keeping is {blur.soft}. Same verdicts as {blur.sharp} / {blur.soft} / {blur.bad} in the grid.",
        keys: [["blur.sharp", "Sharp", "sharp"], ["blur.soft", "Soft, keep it", "soft"], ["blur.bad", "Bad blur", "bad"]],
        // Each version's bad-blur filter at the threshold in use.
        versionColumns: [
            ["Filter precision", (e) => blurStep(e.filter)?.precision],
            ["Bad blur found", (e) => blurStep(e.filter)?.recall],
            ["Learned", (e) => (e.target === "bad" ? "bad blur" : "any blur")],
        ],
        versionAccuracy: (e) => blurStep(e.filter)?.precision,
    },
    faces: {
        title: "Faces",
        desc: "Faces suggested for a person, least sure first (up to 50 at a time). Say whether it's them.",
        keys: [["training.yes", "Yes, it's them", "yes"], ["training.no", "No", "no"]],
        versionAccuracy: (e) => e.precision,
    },
    keywords: {
        title: "Keywords",
        desc: "Does the photo show it? Each keyword starts as a search by content and learns from your answers; searching for the keyword (English or German) then uses what it learned.",
        keys: [["training.yes", "Yes", "yes"], ["training.no", "No", "no"]],
        versionAccuracy: (e) => e.accuracy,
    },
};

// The bad-blur filter's measured numbers at the threshold in use (nearest step).
function blurStep(steps, threshold = tr.status && tr.status.threshold) {
    if (!steps || !steps.length || threshold == null) return null;
    return steps.reduce((best, s) => (Math.abs(s.threshold - threshold) < Math.abs(best.threshold - threshold) ? s : best));
}

const tr = {
    model: null, status: null, items: [], index: 0, history: [], answered: 0,
    minConfidence: Number(loadPref("rotationMinLikely", 0.3)),
    person: null, keyword: loadPref("keyword", "beach"), people: [], keywordList: [], faceRefs: [],
    blurMode: loadPref("blurMode", "find"),
    autoAfter: 0, // automatic retraining after this many new answers; 0 = off (server setting)
    faceMode: loadPref("faceMode", "person"), // "person": one person's suggestions; "unsure": close calls
};

const UNSURE_FACES_DESC = "Faces that got no name because they're just under the bar or look about as much like two people. Say who it is — each answer is one more face it knows them by.";

// Unsure faces are answered with the candidates' names; everything else with the user's
// keys (js/keymap.js). Each answer is [keymap command or a fixed key, label, value].
function answerKeys() {
    if (tr.model !== "faces" || tr.faceMode !== "unsure") return SECTIONS[tr.model].keys;
    const item = currentItem();
    const people = item ? item.candidates : [];
    return [...people.map((p, i) => [String(i + 1), `It's ${p.name}`, `c${i}`]),
            ["training.no", people.length > 1 ? "Neither" : "No", "none"]];
}

const isCommand = (key) => sb.keys.commands.some((c) => c.id === key);
function answerKbd(key) { return isCommand(key) ? sb.keys.kbd(key) : `<kbd>${esc(key)}</kbd>`; }

// The answer the key pressed gives, if any.
function answerFor(e) {
    const hit = answerKeys().find(([key]) => (isCommand(key) ? sb.keys.is(key, e) : sb.keys.normalize(e.key) === key.toLowerCase()));
    return hit ? hit[2] : null;
}

function sectionDesc(model) { return sb.keys.fill(SECTIONS[model].desc); }

// All the descriptions lie on top of each other and only one shows, so what's below starts at
// the same height for every model, at any window width.
function renderDesc(current) {
    const texts = [...Object.keys(SECTIONS).map((model) => [model, sectionDesc(model)]), ["unsure", UNSURE_FACES_DESC]];
    qs("tr-desc").innerHTML = texts.map(([key, text]) => `<span${key === current ? "" : ' class="tr-desc-other" aria-hidden="true"'}>${esc(text)}</span>`).join("");
}

function qs(id) { return document.getElementById(id); }
function esc(v) { return String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])); }
function pct(v) { return v === null || v === undefined ? "–" : `${Math.round(v * 100)}%`; }
function loadPref(key, fallback) { try { const v = localStorage.getItem(`sb.training.${key}`); return v === null ? fallback : JSON.parse(v); } catch (e) { return fallback; } }
function savePref(key, value) { try { localStorage.setItem(`sb.training.${key}`, JSON.stringify(value)); } catch (e) { /* private mode */ } }

function api(path, options) { return sb.apiJSON(path, options); } // js/common.js: readable errors, retries reads
const post = (path, body) => api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });

let flashTimer = null;
function flash(text) {
    qs("tr-flash").textContent = text;
    clearTimeout(flashTimer);
    flashTimer = setTimeout(() => { qs("tr-flash").textContent = ""; }, 4000);
}

// --- status ---------------------------------------------------------------------------

function autoNote(s) {
    const n = tr.autoAfter;
    if (!s.new_answers) return n ? `since the last training · retrains at ${n}` : "since the last training";
    return n ? `waiting since the last training · retrains at ${n}` : "waiting since the last training · press Retrain now";
}

function renderStatus() {
    const s = tr.status;
    const section = SECTIONS[tr.model];
    const examples = Object.entries(s.examples || {}).filter(([, v]) => v !== null && v !== undefined)
        .map(([k, v]) => `<span>${Number(v).toLocaleString()} ${esc(k)}</span>`).join("");
    const running = s.job && s.job.state === "RUNNING";
    qs("tr-stats").innerHTML = `
        <div class="tr-tile"><div class="tr-tile-label">Accuracy</div><div class="tr-tile-value">${pct(s.accuracy)}</div><div class="tr-tile-note">${esc(s.accuracy_note || "")}</div></div>
        <div class="tr-tile"><div class="tr-tile-label">Learned from</div><div class="tr-tile-list">${examples || "–"}</div></div>
        <div class="tr-tile"><div class="tr-tile-label">Version</div><div class="tr-tile-value">${s.version ? `v${s.version}` : "–"}</div><div class="tr-tile-note">${running ? `Training… ${esc(s.job.phase || "")}` : s.trained_at ? `trained ${new Date(s.trained_at).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })}` : "not trained yet"}</div></div>
        <div class="tr-tile"><div class="tr-tile-label">New answers</div><div class="tr-tile-value">${s.new_answers}</div><div class="tr-tile-note">${autoNote(s)}</div></div>`;
    qs("tr-retrain").disabled = running || !s.ready || s.enabled === false;
    qs("tr-retrain").textContent = running ? "Training…" : "Retrain now";
    const versions = s.versions || [];
    qs("tr-versions").innerHTML = versions.length ? `
        <table class="tr-version-table">
            <thead><tr><th>Version</th><th>Trained</th>${(section.versionColumns || [["Accuracy"]]).map(([label]) => `<th>${label}</th>`).join("")}<th></th></tr></thead>
            <tbody>${versions.map((v) => `
                <tr class="${v.current ? "current" : ""}">
                    <td>v${v.version}${v.current ? ' <span class="tr-badge">in use</span>' : ""}</td>
                    <td>${v.trained_at ? new Date(v.trained_at).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }) : "–"}</td>
                    ${(section.versionColumns || [["Accuracy", section.versionAccuracy]]).map(([, fn]) => {
                        const value = fn(v);
                        return `<td>${typeof value === "string" ? esc(value) : pct(value)}</td>`;
                    }).join("")}
                    <td>${v.kept && !v.current ? `<button class="btn btn-small" data-rollback="${v.version}">Use this version</button>` : ""}</td>
                </tr>`).join("")}</tbody>
        </table>${s.rollback_note ? `<p class="tr-desc">${esc(s.rollback_note)}</p>` : ""}`
        : `<p class="tr-desc">No versions yet.${s.rollback_note ? ` ${esc(s.rollback_note)}` : ""}</p>`;
    renderSub(tr.model, s);
}

async function loadStatus() {
    tr.status = await api(`/api/training/${tr.model}/status`);
    renderStatus();
    if (tr.status.job && tr.status.job.state === "RUNNING") setTimeout(pollStatus, 2000);
}

async function pollStatus() {
    const model = tr.model;
    const wasRunning = tr.status && tr.status.job && tr.status.job.state === "RUNNING";
    const status = await api(`/api/training/${model}/status`).catch(() => null);
    if (status && status.job && status.job.state !== "RUNNING" && wasRunning) tr.answeredSinceTraining = 0;
    if (!status || model !== tr.model) return;
    tr.status = status;
    renderStatus();
    if (status.job && status.job.state === "RUNNING") setTimeout(pollStatus, 2000);
    else if (wasRunning) { flash(`${SECTIONS[model].title}: trained, v${status.version}`); loadQueue(); loadDetails(); }
}

// A model turned off under Tools → Models (photos page) is marked "off" and asks nothing.
const modelOff = () => !!tr.status && tr.status.enabled === false;

function renderSub(model, s) {
    const sub = document.querySelector(`[data-sub="${model}"]`);
    if (!sub) return;
    sub.textContent = s.enabled === false ? "off"
        : s.accuracy !== null && s.accuracy !== undefined ? `${pct(s.accuracy)} · v${s.version || "–"}` : "not trained";
    sub.closest(".tr-nav-item").classList.toggle("is-off", s.enabled === false);
}

async function loadAllSubs() {
    for (const model of Object.keys(SECTIONS)) {
        if (model === tr.model) continue;
        api(`/api/training/${model}/status`).then((s) => renderSub(model, s)).catch(() => {});
    }
}

// --- performance details ---------------------------------------------------------------------

function formatValue(value, format) {
    if (value === null || value === undefined) return "–";
    if (format === "percent") return `${(value * 100).toFixed(value >= 0.995 || value === 0 ? 0 : 1)}%`;
    if (format === "count") return Number(value).toLocaleString();
    if (format === "number") return Number(value).toFixed(2);
    return esc(value);
}

function metricRows(items) {
    return items.map((m) => `<dt>${esc(m.label)}</dt><dd><strong>${formatValue(m.value, m.format)}</strong>${m.note ? `<span>${esc(m.note)}</span>` : ""}</dd>`).join("");
}

async function loadDetails() {
    const box = qs("tr-details");
    if (box.hidden) return;
    const model = tr.model;
    box.innerHTML = '<p class="tr-desc">Measuring…</p>';
    try {
        const d = await api(`/api/training/${model}/details`);
        if (model !== tr.model) return;
        const table = d.table && d.table.rows.length ? `
            <table class="tr-version-table tr-details-table">
                <thead><tr>${d.table.columns.map((c) => `<th>${esc(c)}</th>`).join("")}</tr></thead>
                <tbody>${d.table.rows.map((r) => `<tr>${r.map((v, i) => `<td>${formatValue(v, d.table.formats[i])}</td>`).join("")}</tr>`).join("")}</tbody>
            </table>` : "";
        box.innerHTML = `
            <div class="tr-details-cols">
                <section><h2>How the model in use does</h2><dl class="tr-metrics">${metricRows(d.metrics)}</dl></section>
                <section><h2>When it suggests something</h2><dl class="tr-metrics">${metricRows(d.thresholds)}</dl></section>
            </div>${table}`;
    } catch (e) {
        box.innerHTML = `<p class="tr-desc">${esc(e.message)}</p>`;
    }
}

// --- section controls ----------------------------------------------------------------------

async function renderControls() {
    const box = qs("tr-controls");
    if (tr.model === "rotation") {
        box.innerHTML = `<label class="tr-control">Show from <input type="range" id="tr-min" min="0.1" max="0.9" step="0.05" value="${tr.minConfidence}"> <span id="tr-min-value">${pct(tr.minConfidence)}</span> likely</label>`;
        qs("tr-min").addEventListener("input", (e) => { qs("tr-min-value").textContent = pct(Number(e.target.value)); });
        qs("tr-min").addEventListener("change", (e) => { tr.minConfidence = Number(e.target.value); savePref("rotationMinLikely", tr.minConfidence); e.target.blur(); loadQueue(); });
    } else if (tr.model === "blur") {
        const s = tr.status;
        box.innerHTML = `
            <label class="tr-control">Show <select id="tr-blur-mode">
                <option value="find" ${tr.blurMode === "find" ? "selected" : ""}>Most likely bad blur first</option>
                <option value="unsure" ${tr.blurMode === "unsure" ? "selected" : ""}>Least sure (around the filter's threshold)</option>
                <option value="recheck" ${tr.blurMode === "recheck" ? "selected" : ""}>Re-check my “blurry” verdicts (${(s.unsorted || 0).toLocaleString()})</option>
            </select></label>
            <label class="tr-control" title="The “Bad blur” collection on the photos page shows photos from this likelihood">Bad-blur filter from
                <input type="range" id="tr-threshold" min="0.5" max="0.95" step="0.05" value="${s.threshold}">
                <strong id="tr-threshold-value">${pct(s.threshold)}</strong></label>
            <span id="tr-threshold-effect" class="tr-threshold-effect"></span>`;
        const effect = (t) => {
            const step = blurStep(s.filter, t);
            qs("tr-threshold-value").textContent = pct(t);
            qs("tr-threshold-effect").textContent = step && step.precision != null
                ? `${pct(step.precision)} of what it flags is really bad · finds ${pct(step.recall)} of the bad blur (on your verdicts)`
                : "train first to see how precise it is";
        };
        effect(s.threshold);
        qs("tr-blur-mode").addEventListener("change", (e) => { tr.blurMode = e.target.value; savePref("blurMode", tr.blurMode); e.target.blur(); loadQueue(); });
        qs("tr-threshold").addEventListener("input", (e) => effect(Number(e.target.value)));
        qs("tr-threshold").addEventListener("change", async (e) => {
            e.target.blur();
            try {
                const result = await post("/api/training/blur/threshold", { value: Number(e.target.value) });
                flash(`Bad-blur filter from ${pct(result.threshold)}: ${result.flagged_in_library.toLocaleString()} photos in the library`);
                await loadStatus();
                loadDetails();
                if (tr.blurMode === "unsure") loadQueue();
            } catch (err) { flash(err.message); }
        });
    } else if (tr.model === "faces") {
        // Only people with suggestions left to check are listed.
        const data = await api("/api/training/faces/people");
        tr.people = data.people;
        tr.peopleNamed = data.named;
        if (!tr.people.some((p) => p.id === tr.person)) tr.person = tr.people[0]?.id ?? null;
        const unsure = tr.faceMode === "unsure";
        renderDesc(unsure ? "unsure" : "faces");
        box.innerHTML = `<label class="tr-control">Check <select id="tr-face-mode">
                <option value="person" ${unsure ? "" : "selected"}>Suggestions for a person</option>
                <option value="unsure" ${unsure ? "selected" : ""}>Unsure faces</option></select></label>`
            + (!unsure && tr.people.length ? `<label class="tr-control">Person <select id="tr-person">${tr.people.map((p) =>
            `<option value="${p.id}" ${p.id === tr.person ? "selected" : ""}>${p.favorite ? "★ " : ""}${esc(p.name)} — ${p.suggested_faces} to check</option>`).join("")}</select></label>` : "")
            + '<a class="tr-link" href="/?people=name" title="Name the groups of faces nobody has named yet (on the photos page)">Name new faces…</a>';
        qs("tr-face-mode").addEventListener("change", async (e) => {
            tr.faceMode = e.target.value;
            savePref("faceMode", tr.faceMode);
            e.target.blur();
            await renderControls();
            loadQueue();
        });
        if (qs("tr-person")) qs("tr-person").addEventListener("change", (e) => { tr.person = Number(e.target.value); e.target.blur(); loadQueue(); });
    } else if (tr.model === "keywords") {
        tr.keywordList = (await api("/api/training/keywords/list")).keywords;
        box.innerHTML = `<label class="tr-control">Keyword <select id="tr-keyword">${tr.keywordList.map((k) =>
            `<option value="${k.key}" ${k.key === tr.keyword ? "selected" : ""}>${esc(k.label)} (${esc(k.en)})${k.yes + k.no ? ` — ${k.yes} yes, ${k.no} no${k.accuracy !== null && k.accuracy !== undefined ? `, ${pct(k.accuracy)}` : ""}` : ""}</option>`).join("")}</select></label>`;
        qs("tr-keyword").addEventListener("change", (e) => { tr.keyword = e.target.value; savePref("keyword", tr.keyword); e.target.blur(); loadQueue(); });
    } else {
        box.innerHTML = "";
    }
}

// --- the queue -----------------------------------------------------------------------------

async function loadQueue() {
    tr.index = 0;
    tr.items = [];
    try {
        if (tr.model === "rotation") tr.items = (await api(`/api/training/rotation/queue?min_confidence=${tr.minConfidence}`)).items;
        else if (tr.model === "blur") tr.items = (await api(`/api/training/blur/queue?mode=${tr.blurMode}`)).items;
        else if (tr.model === "faces" && tr.faceMode === "unsure") {
            const data = await api("/api/training/faces/unsure");
            tr.items = data.items;
            tr.unsureTotal = data.total;
        } else if (tr.model === "faces" && tr.person !== null) {
            let data = await api(`/api/training/faces/queue?person=${tr.person}`);
            if (!data.items.length) {  // all checked: on to the next person who has some
                await renderControls();
                if (tr.person !== null) data = await api(`/api/training/faces/queue?person=${tr.person}`);
            }
            tr.items = data.items;
            tr.faceRefs = data.references;
            tr.personName = data.person.name;
        } else if (tr.model === "keywords") tr.items = (await api(`/api/training/keywords/queue?keyword=${tr.keyword}`)).items;
    } catch (e) {
        flash(e.message);
    }
    renderItem();
}

function currentItem() { return modelOff() ? null : tr.items[tr.index] || null; }

function emptyText() {
    if (modelOff()) return `${SECTIONS[tr.model].title} is turned off for this library. Turn it on under Tools → Models on the photos page.`;
    if (!tr.status.ready) {
        return { rotation: "Set up the rotation check first (Check rotation on the photos page).",
                 blur: "The blur check needs the rotation check's image model: run Check rotation first.",
                 faces: "Set up face search first (People on the photos page).",
                 keywords: "Set up content search first (Content in the search field on the photos page)." }[tr.model];
    }
    if (tr.model === "faces") {
        if (tr.faceMode === "unsure") return "No unsure faces right now. New ones come with new scans.";
        if (tr.people.length) return "Nothing left to check for this person.";
        return tr.peopleNamed ? "No suggestions left to check. New ones come with new scans and after naming more faces."
            : "Name some people first (People → Name faces on the photos page).";
    }
    if (tr.model === "rotation") return "No photo it's that sure about. Lower “Show from” to see more.";
    if (tr.model === "blur") {
        if (!tr.status.trained) return sb.keys.fill("Judge some photos in the grid first (Judge focus: {blur.sharp} / {blur.soft} / {blur.bad}), then Check blur.");
        return tr.blurMode === "recheck" ? "All your earlier “blurry” verdicts are sorted." : "Nothing to judge right now.";
    }
    return "Nothing to ask about this keyword right now.";
}

function renderItem() {
    const item = currentItem();
    const section = SECTIONS[tr.model];
    qs("tr-judge").hidden = !item;
    qs("tr-empty").hidden = !!item;
    qs("tr-empty").textContent = item ? "" : emptyText();
    qs("tr-answers").innerHTML = answerKeys().map(([key, label, answer]) =>
        `<button class="btn tr-answer" data-answer="${answer}">${answerKbd(key)} ${label}</button>`).join("");
    qs("tr-keys").innerHTML = answerKeys().map(([key, label]) => `<dt>${answerKbd(key)}</dt><dd>${label}</dd>`).join("")
        + (ZOOM_SECTIONS.has(tr.model) ? `<dt>${sb.keys.kbd("training.zoom")}</dt><dd>${esc(sb.keys.fill("Full resolution ({zoom.fit} fit · {zoom.100} 100% · {zoom.200} 200% · {zoom.detail} sharpest area)"))}</dd>` : "");
    qs("tr-progress").textContent = `${tr.answered} answered here · ${Math.max(0, tr.items.length - tr.index)} in the queue`;
    renderStrip();
    if (!item) { qs("tr-stage").innerHTML = ""; return; }
    if (tr.model === "rotation") {
        const turn = { 90: "turned right", 180: "turned upside down", 270: "turned left" }[item.suggested];
        qs("tr-question").textContent = "How does this photo need turning?";
        qs("tr-hint").textContent = `${pct(item.confidence)} likely to need turning — it would be ${turn}.${item.reason ? ` ${item.reason[0].toUpperCase()}${item.reason.slice(1)}.` : ""}`;
        qs("tr-stage").innerHTML = `
            <img class="tr-photo" src="${item.preview_url}" alt="">
            <figure class="tr-after"><img src="${item.thumbnail_url}" style="transform: rotate(${item.suggested}deg)" alt=""><figcaption>as the model would turn it</figcaption></figure>`;
    } else if (tr.model === "blur") {
        qs("tr-question").textContent = "Is this photo badly blurred?";
        qs("tr-hint").textContent = `The blur check says ${pct(item.probability)}${tr.status.target === "bad" ? " bad blur" : " blurry"}.`
            + (item.verdict === "BLURRY" ? " You said “blurry” earlier." : "")
            + " Enter (or click) shows it at full resolution — noise and blur look alike when small.";
        qs("tr-stage").innerHTML = `<img class="tr-photo" src="${item.preview_url}" alt="">`;
    } else if (tr.model === "faces" && tr.faceMode === "unsure") {
        const [c0, c1] = item.candidates;
        qs("tr-question").textContent = c1 ? `${c0.name} or ${c1.name}?` : `Is this ${c0.name}?`;
        qs("tr-hint").textContent = item.candidates.map((c) => `${pct(c.score)} like ${c.name}`).join(", ")
            + ` — names are suggested from ${pct(0.5)}, and only when one person is clearly closer.`;
        const [x, y, w, h] = item.box || [0, 0, 0, 0];
        qs("tr-stage").innerHTML = `
            <div class="tr-faces-view">
                <div class="tr-compare">
                    <figure class="tr-candidate"><img src="${item.crop_url}" alt=""><figcaption>Who is this?</figcaption></figure>
                    ${item.candidates.map((c, i) => `
                    <figure class="tr-reference tr-unsure-person">
                        <div class="tr-ref-grid tr-ref-grid-2">${c.references.map((f) => `<img src="${f.crop_url}" alt="">`).join("")}</div>
                        <figcaption><kbd>${i + 1}</kbd> ${esc(c.name)} · ${pct(c.score)}</figcaption>
                    </figure>`).join("")}
                </div>
                ${item.photo_id ? `
                <figure class="tr-context">
                    <div class="tr-context-img">
                        <img src="/api/photos/${item.photo_id}/thumbnail" alt="">
                        <div class="tr-face-mark" style="left:${x * 100}%;top:${y * 100}%;width:${w * 100}%;height:${h * 100}%"></div>
                    </div>
                    <figcaption>In the photo</figcaption>
                </figure>` : ""}
            </div>`;
    } else if (tr.model === "faces") {
        const name = esc(tr.personName);
        qs("tr-question").textContent = `Is this ${tr.personName}?`;
        qs("tr-hint").textContent = item.match_score ? `Suggested because it is ${pct(item.match_score)} similar to ${tr.personName}'s closest faces.` : "";
        // The suggested face right next to the person's confirmed faces, and below it
        // where it is in its photo.
        const [x, y, w, h] = item.box || [0, 0, 0, 0];
        qs("tr-stage").innerHTML = `
            <div class="tr-faces-view">
                <div class="tr-compare">
                    <figure class="tr-candidate"><img src="${item.crop_url}" alt=""><figcaption>Suggested</figcaption></figure>
                    <figure class="tr-reference">
                        <div class="tr-ref-grid">${tr.faceRefs.map((f) => `<img src="${f.crop_url}" alt="">`).join("")}</div>
                        <figcaption>${name}, confirmed</figcaption>
                    </figure>
                </div>
                ${item.photo_id ? `
                <figure class="tr-context">
                    <div class="tr-context-img">
                        <img src="/api/photos/${item.photo_id}/thumbnail" alt="">
                        <div class="tr-face-mark" style="left:${x * 100}%;top:${y * 100}%;width:${w * 100}%;height:${h * 100}%"></div>
                    </div>
                    <figcaption>In the photo</figcaption>
                </figure>` : ""}
            </div>`;
    } else {
        const k = tr.keywordList.find((x) => x.key === tr.keyword) || { label: tr.keyword, en: "" };
        qs("tr-question").textContent = `Does this photo show: ${k.label}?`;
        qs("tr-hint").textContent = `(${k.en}) — the ${item.probability > 0 && item.probability < 1 ? `model says ${pct(item.probability)}` : `search says ${item.probability >= 0.5 ? "yes" : "no"}`}.`;
        qs("tr-stage").innerHTML = `<img class="tr-photo" src="${item.preview_url}" alt="">`;
    }
    preloadNext();
}

function renderStrip() {
    const next = tr.items.slice(tr.index + 1, tr.index + 13);
    qs("tr-strip").innerHTML = next.map((it) => `<img src="${tr.model === "faces" ? it.crop_url : it.thumbnail_url}" alt="" loading="lazy">`).join("");
}

function preloadNext() {
    const next = tr.items[tr.index + 1];
    if (next) new Image().src = tr.model === "faces" ? next.crop_url : next.preview_url;
}

async function answer(value) {
    const item = currentItem();
    if (!item) return;
    const body = { answer: value };
    if (tr.model === "faces" && tr.faceMode === "unsure") {
        const picked = item.candidates[Number(value.slice(1))];
        if (value !== "none" && !picked) return;
        Object.assign(body, value === "none"
            ? { answer: "no", face_id: item.id, not_people: item.candidates.map((c) => c.id) }
            : { answer: "yes", face_id: item.id, person_id: picked.id });
    } else if (tr.model === "faces") Object.assign(body, { face_id: item.id, person_id: tr.person });
    else Object.assign(body, { photo_id: item.photo_id });
    if (tr.model === "rotation") body.confidence = item.confidence;
    if (tr.model === "keywords") Object.assign(body, { keyword: tr.keyword, score: item.score });
    tr.index += 1; // straight on to the next one; the answer is saved meanwhile
    tr.answered += 1;
    tr.answeredSinceTraining = (tr.answeredSinceTraining || 0) + 1;
    renderItem();
    zoomFollow();
    try {
        const result = await post(`/api/training/${tr.model}/answer`, body);
        tr.history.push({ model: tr.model, undo: result.undo, index: tr.index - 1, items: tr.items });
        if (result.retrained) {
            flash(`${SECTIONS[tr.model].title}: ${tr.autoAfter} new answers — retraining`);
            tr.answeredSinceTraining = 0;
        }
        loadStatus();
        if (tr.model === "faces" && !currentItem()) loadQueue();  // more of them, or the next person
    } catch (e) {
        tr.index -= 1;
        tr.answered -= 1;
        renderItem();
        flash(e.message);
    }
}

async function undoLast() {
    const last = tr.history.pop();
    if (!last) { flash("Nothing to take back"); return; }
    try {
        await post(`/api/training/${last.model}/undo`, { undo: last.undo });
        tr.answered = Math.max(0, tr.answered - 1);
        if (last.model === tr.model) tr.answeredSinceTraining = Math.max(0, (tr.answeredSinceTraining || 0) - 1);
        if (last.items === tr.items) tr.index = last.index;
        else if (last.model === tr.model && tr.model === "faces") { await renderControls(); await loadQueue(); }  // the list moved on meanwhile
        flash("Answer taken back");
        renderItem();
        zoomFollow();
        loadStatus();
    } catch (e) {
        flash(e.message);
    }
}

function skip() {
    if (!currentItem()) return;
    tr.index += 1;
    renderItem();
    zoomFollow();
}

// --- full-resolution viewer: judge focus and noise pixel by pixel -----------------------------
//
// 100% = one photo pixel per screen pixel (also on a Retina screen). It opens on the
// preview at once and swaps in the full-resolution original when that has loaded.
// Answer keys work inside it; the next photo opens at the same zoom, on its own
// sharpest area (blur) or whole (the other sections).

const ZOOM_SECTIONS = new Set(["rotation", "blur", "keywords"]);
const zoom = { open: false, item: null, w: 1, h: 1, scale: 1, tx: 0, ty: 0, level: null, anchor: "detail", focus: new Map(), drag: null };

function pixelScale(level) { return level / (window.devicePixelRatio || 1); } // CSS scale for a zoom level (1 = 100%)
function zoomView() { return qs("tr-zoom-view").getBoundingClientRect(); }
function fitScale() { const v = zoomView(); return Math.min(v.width / zoom.w, v.height / zoom.h, pixelScale(1)); }

function applyZoom() {
    const v = zoomView();
    const w = zoom.w * zoom.scale, h = zoom.h * zoom.scale;
    // Smaller than the view: centred. Larger: no empty space past its edges.
    zoom.tx = w <= v.width ? (v.width - w) / 2 : Math.min(0, Math.max(v.width - w, zoom.tx));
    zoom.ty = h <= v.height ? (v.height - h) / 2 : Math.min(0, Math.max(v.height - h, zoom.ty));
    const img = qs("tr-zoom-img");
    img.style.transform = `translate(${zoom.tx}px, ${zoom.ty}px) scale(${zoom.scale})`;
    const level = zoom.scale * (window.devicePixelRatio || 1);
    img.classList.toggle("pixels", level >= 2); // show the pixels themselves when blown up
    qs("tr-zoom-level").textContent = `${Math.round(level * 100)}%`;
}

function zoomAt(scale, px, py) {
    const v = zoomView();
    const x = px ?? v.width / 2, y = py ?? v.height / 2;
    const limited = Math.max(fitScale() * 0.5, Math.min(pixelScale(8), scale));
    zoom.tx = x - (x - zoom.tx) * (limited / zoom.scale);
    zoom.ty = y - (y - zoom.ty) * (limited / zoom.scale);
    zoom.scale = limited;
    applyZoom();
}

function centerOn(fx, fy) {
    const v = zoomView();
    zoom.tx = v.width / 2 - fx * zoom.w * zoom.scale;
    zoom.ty = v.height / 2 - fy * zoom.h * zoom.scale;
    applyZoom();
}

async function focusPoint(item) {
    if (!zoom.focus.has(item.photo_id)) {
        zoom.focus.set(item.photo_id, api(`/api/photos/${item.photo_id}/focus-point`).catch(() => null));
    }
    return zoom.focus.get(item.photo_id);
}

// level: null = whole photo; anchor: "detail" | "face" | {x, y} (fractions) | "center".
async function showZoomLevel(level, anchor) {
    zoom.level = level;
    if (level === null) { zoom.scale = fitScale(); applyZoom(); return; }
    zoom.scale = pixelScale(level);
    let point = { x: 0.5, y: 0.5 };
    if (anchor && typeof anchor === "object") point = anchor;
    else if (anchor === "detail" || anchor === "face") {
        const item = zoom.item;
        const found = await focusPoint(item);
        if (zoom.item !== item) return;
        point = (found && found[anchor]) || (found && found.detail) || point;
        if (anchor === "face" && !(found && found.face)) flash("No face found — showing the most detailed area");
    }
    centerOn(point.x, point.y);
}

function renderZoomAnswers() {
    qs("tr-zoom-answers").innerHTML = answerKeys().map(([key, label, answer]) =>
        `<button class="btn" data-answer="${answer}">${answerKbd(key)} ${label}</button>`).join("")
        + `<button class="btn" data-skip>${sb.keys.kbd("training.skip")} Skip</button>`;
}

function loadZoomItem(item, firstLevel, firstAnchor) {
    zoom.item = item;
    const img = qs("tr-zoom-img");
    zoom.w = item.width || 3000;
    zoom.h = item.height || 2000;
    img.style.width = `${zoom.w}px`;
    img.style.height = `${zoom.h}px`;
    img.src = item.preview_url; // shown at once, scaled up; replaced by the original below
    qs("tr-zoom-name").textContent = item.filename;
    qs("tr-zoom-status").textContent = "loading full resolution…";
    const full = new Image();
    full.onload = () => {
        if (zoom.item !== item) return;
        zoom.w = full.naturalWidth;
        zoom.h = full.naturalHeight;
        img.style.width = `${zoom.w}px`;
        img.style.height = `${zoom.h}px`;
        img.src = full.src;
        qs("tr-zoom-status").textContent = `${zoom.w.toLocaleString()} × ${zoom.h.toLocaleString()} px, full resolution`;
        applyZoom();
    };
    full.onerror = () => { if (zoom.item === item) qs("tr-zoom-status").textContent = "full resolution not available — showing the preview"; };
    full.src = item.full_url;
    renderZoomAnswers();
    showZoomLevel(firstLevel === undefined ? zoom.level : firstLevel, firstAnchor ?? zoom.anchor);
    const next = tr.items[tr.index + 1];
    if (next && next.full_url) new Image().src = next.full_url; // the next original, while judging this one
}

function openZoom(level, anchor) {
    const item = currentItem();
    if (!item || !ZOOM_SECTIONS.has(tr.model)) return;
    zoom.open = true;
    qs("tr-zoom").hidden = false;
    if (level === undefined) { // blur: real pixels on the sharpest area; the others: the whole photo
        level = tr.model === "blur" ? 1 : null;
        anchor = "detail";
    }
    zoom.anchor = typeof anchor === "string" ? anchor : "detail";
    loadZoomItem(item, level, anchor);
}

function closeZoom() {
    zoom.open = false;
    zoom.item = null;
    qs("tr-zoom").hidden = true;
    qs("tr-zoom-img").removeAttribute("src");
}

// After an answer or a skip: the next photo at the same zoom.
function zoomFollow() {
    if (!zoom.open) return;
    const item = currentItem();
    if (!item) { closeZoom(); return; }
    if (item !== zoom.item) loadZoomItem(item, zoom.level, zoom.anchor);
}

function zoomKey(e) {
    const keys = sb.keys;
    if (e.key === "Escape" || keys.is("training.zoom", e)) { e.preventDefault(); closeZoom(); return true; }
    if (keys.is("zoom.fit", e)) { showZoomLevel(null); return true; }
    const level = keys.is("zoom.100", e) ? 1 : keys.is("zoom.200", e) ? 2 : 0;
    if (level) { const v = zoomView(); zoomAt(pixelScale(level), v.width / 2, v.height / 2); zoom.level = level; return true; }
    if (keys.is("zoom.in", e)) { zoomAt(zoom.scale * 1.5); zoom.level = zoom.scale * (window.devicePixelRatio || 1); return true; }
    if (keys.is("zoom.out", e)) { zoomAt(zoom.scale / 1.5); zoom.level = zoom.scale * (window.devicePixelRatio || 1); return true; }
    if (keys.is("zoom.detail", e)) { zoom.anchor = "detail"; showZoomLevel(Math.max(1, zoom.level || 1), "detail"); return true; }
    if (keys.is("zoom.face", e)) { zoom.anchor = "face"; showZoomLevel(Math.max(1, zoom.level || 1), "face"); return true; }
    return false;
}

function bindZoom() {
    const view = qs("tr-zoom-view");
    view.addEventListener("wheel", (e) => {
        e.preventDefault();
        const v = zoomView();
        zoomAt(zoom.scale * Math.exp(-e.deltaY * (e.ctrlKey ? 0.01 : 0.002)), e.clientX - v.left, e.clientY - v.top);
        zoom.level = zoom.scale * (window.devicePixelRatio || 1);
    }, { passive: false });
    view.addEventListener("pointerdown", (e) => {
        zoom.drag = { x: e.clientX, y: e.clientY, tx: zoom.tx, ty: zoom.ty };
        view.setPointerCapture(e.pointerId);
        view.classList.add("dragging");
    });
    view.addEventListener("pointermove", (e) => {
        if (!zoom.drag) return;
        zoom.tx = zoom.drag.tx + e.clientX - zoom.drag.x;
        zoom.ty = zoom.drag.ty + e.clientY - zoom.drag.y;
        applyZoom();
    });
    const endDrag = () => { zoom.drag = null; view.classList.remove("dragging"); };
    view.addEventListener("pointerup", endDrag);
    view.addEventListener("pointercancel", endDrag);
    view.addEventListener("dblclick", (e) => {
        const v = zoomView();
        if (zoom.scale < pixelScale(1) * 0.99) {
            const fx = (e.clientX - v.left - zoom.tx) / (zoom.w * zoom.scale);
            const fy = (e.clientY - v.top - zoom.ty) / (zoom.h * zoom.scale);
            showZoomLevel(1, { x: fx, y: fy });
        } else {
            showZoomLevel(null);
        }
    });
    qs("tr-zoom").addEventListener("click", (e) => {
        const b = e.target.closest("[data-zoom], [data-answer], [data-skip]");
        if (!b) return;
        b.blur();
        if (b.dataset.answer) { answer(b.dataset.answer); return; }
        if (b.hasAttribute("data-skip")) { skip(); return; }
        const z = b.dataset.zoom;
        if (z === "close") closeZoom();
        else if (z === "fit") showZoomLevel(null);
        else if (z === "100" || z === "200") showZoomLevel(Number(z) / 100, { x: (zoomView().width / 2 - zoom.tx) / (zoom.w * zoom.scale), y: (zoomView().height / 2 - zoom.ty) / (zoom.h * zoom.scale) });
        else if (z === "in" || z === "out") { zoomAt(zoom.scale * (z === "in" ? 1.5 : 1 / 1.5)); zoom.level = zoom.scale * (window.devicePixelRatio || 1); }
        else if (z === "detail" || z === "face") { zoom.anchor = z; showZoomLevel(Math.max(1, zoom.level || 1), z); }
    });
    window.addEventListener("resize", () => { if (zoom.open) (zoom.level === null ? showZoomLevel(null) : applyZoom()); });
    // Clicking the photo opens it at 100% where it was clicked.
    qs("tr-stage").addEventListener("click", (e) => {
        const img = e.target.closest(".tr-photo");
        if (!img) return;
        const b = img.getBoundingClientRect();
        openZoom(1, { x: (e.clientX - b.left) / b.width, y: (e.clientY - b.top) / b.height });
    });
}

// --- switching sections, keys --------------------------------------------------------------

async function selectModel(model) {
    if (tr.model === model) return;
    if (zoom.open) closeZoom();
    tr.model = model;
    savePref("model", model);
    document.querySelectorAll("[data-model]").forEach((b) => b.classList.toggle("active", b.dataset.model === model));
    qs("tr-title").textContent = SECTIONS[model].title;
    renderDesc(model);
    qs("tr-versions").hidden = true;
    qs("tr-versions-btn").setAttribute("aria-expanded", "false");
    qs("tr-stage").innerHTML = "";
    await loadStatus();
    loadDetails();
    await renderControls();
    await loadQueue();
}

function onKeyDown(e) {
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    const t = e.target;
    if (t && (t.tagName === "INPUT" || t.tagName === "SELECT" || t.tagName === "TEXTAREA")) return;
    const section = SECTIONS[tr.model];
    if (!section) return;
    if (zoom.open && zoomKey(e)) { e.preventDefault(); return; }
    if (e.repeat) return;
    if (!zoom.open && sb.keys.is("training.zoom", e) && currentItem() && ZOOM_SECTIONS.has(tr.model)) { e.preventDefault(); openZoom(); return; }
    const value = answerFor(e);
    if (value) { e.preventDefault(); answer(value); }
    else if (sb.keys.is("training.skip", e)) { e.preventDefault(); skip(); }
    else if (sb.keys.is("training.undo", e)) { e.preventDefault(); undoLast(); }
}

async function loadAutoRetrain() {
    const select = qs("tr-auto");
    try { tr.autoAfter = (await api("/api/training/settings")).auto_retrain_after; } catch (e) { /* keeps Off */ }
    select.value = String(tr.autoAfter);
    select.addEventListener("change", async () => {
        select.blur();
        try {
            tr.autoAfter = (await post("/api/training/settings", { after: Number(select.value) })).auto_retrain_after;
            flash(tr.autoAfter ? `Retraining after every ${tr.autoAfter} labels` : "Automatic retraining off");
        } catch (err) { select.value = String(tr.autoAfter); flash(err.message); }
        if (tr.status) renderStatus();
    });
}

function init() {
    // Keys changed (here or in another tab): redraw what names them in its text.
    sb.keys.onChange(() => {
        if (!tr.model) return;
        renderDesc(tr.model === "faces" && tr.faceMode === "unsure" ? "unsure" : tr.model);
        renderItem();
        if (zoom.open) renderZoomAnswers();
    });
    document.querySelectorAll("[data-model]").forEach((b) => b.addEventListener("click", () => { b.blur(); selectModel(b.dataset.model); }));
    qs("tr-answers").addEventListener("click", (e) => { const b = e.target.closest("[data-answer]"); if (b) { b.blur(); answer(b.dataset.answer); } });
    document.querySelector("[data-skip]").addEventListener("click", (e) => { e.currentTarget.blur(); skip(); });
    document.querySelector("[data-undo]").addEventListener("click", (e) => { e.currentTarget.blur(); undoLast(); });
    qs("tr-retrain").addEventListener("click", async (e) => {
        e.currentTarget.blur();
        try {
            tr.status = await post(`/api/training/${tr.model}/retrain`);
            renderStatus();
            flash(tr.model === "faces" ? "Faces matched and measured again" : "Retraining…");
            if (tr.model === "faces") { await renderControls(); loadQueue(); }
            setTimeout(pollStatus, 1500);
        } catch (err) { flash(err.message); }
    });
    qs("tr-details-btn").addEventListener("click", (e) => {
        e.currentTarget.blur();
        qs("tr-details").hidden = !qs("tr-details").hidden;
        e.currentTarget.setAttribute("aria-expanded", String(!qs("tr-details").hidden));
        savePref("details", !qs("tr-details").hidden);
        loadDetails();
    });
    qs("tr-versions-btn").addEventListener("click", (e) => {
        e.currentTarget.blur();
        qs("tr-versions").hidden = !qs("tr-versions").hidden;
        e.currentTarget.setAttribute("aria-expanded", String(!qs("tr-versions").hidden));
    });
    qs("tr-versions").addEventListener("click", async (e) => {
        const b = e.target.closest("[data-rollback]");
        if (!b) return;
        if (!confirm(`Go back to version ${b.dataset.rollback}? Its predictions replace the current ones; your answers are kept.`)) return;
        try {
            tr.status = await post(`/api/training/${tr.model}/rollback`, { version: Number(b.dataset.rollback) });
            renderStatus();
            flash(`Using version ${b.dataset.rollback}`);
            setTimeout(pollStatus, 1500);
        } catch (err) { flash(err.message); }
    });
    document.addEventListener("keydown", onKeyDown);
    bindZoom();
    qs("tr-details").hidden = !loadPref("details", false);
    qs("tr-details-btn").setAttribute("aria-expanded", String(!qs("tr-details").hidden));
    const params = new URLSearchParams(location.search);
    const start = params.get("model") || loadPref("model", "rotation");
    if (["person", "unsure"].includes(params.get("check"))) tr.faceMode = params.get("check");  // from "New faces found"
    loadAutoRetrain().then(() => selectModel(SECTIONS[start] ? start : "rotation")).then(loadAllSubs);
    sb.onReconnect(loadStatus); // follow a training run again after the app was unreachable
}

init();
