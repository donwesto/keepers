// First-run setup screen (/setup, app/api/routes_setup.py): where the data lives,
// optional model downloads, and a first photo folder. Each step reuses the app's own
// API: /api/storage for the move, /api/setup/models for the downloads, and
// /api/source-directories + /api/scan for the folder.

(function () {
    "use strict";

    const $ = (id) => document.getElementById(id);
    let step = 1;
    let setup = null;          // the last /api/setup answer
    let storageStatus = null;  // the last /api/storage answer
    let moveSeq = 0;
    let folderSeq = 0;
    let moveReport = null;     // the check of the folder typed in step 1
    let folderReport = null;   // the check of the folder typed in step 3
    let pollTimer = null;
    let ticked = new Set();

    const post = (path, body) => sb.apiJSON(path, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body || {}),
    });

    function formatBytes(n) {
        if (n === null || n === undefined) return "";
        const units = ["bytes", "KB", "MB", "GB", "TB"];
        let i = 0;
        let v = n;
        while (v >= 1000 && i < units.length - 1) { v /= 1000; i++; }
        return `${i === 0 ? v : v.toFixed(v >= 100 ? 0 : 1)} ${units[i]}`;
    }

    function esc(text) {
        const div = document.createElement("div");
        div.textContent = text;
        return div.innerHTML;
    }

    function showError(id, message) {
        $(id).textContent = message || "";
        $(id).hidden = !message;
    }

    function debounce(fn, ms) {
        let t = null;
        return (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), ms); };
    }

    // --- Steps ---------------------------------------------------------------------------

    function goTo(next) {
        step = next;
        document.querySelectorAll(".setup-step").forEach((el) => { el.hidden = Number(el.dataset.step) !== step; });
        document.querySelectorAll("[data-step-dot]").forEach((el) => {
            const n = Number(el.dataset.stepDot);
            el.classList.toggle("current", n === step);
            el.classList.toggle("done", n < step);
            if (n === step) el.setAttribute("aria-current", "step"); else el.removeAttribute("aria-current");
        });
        $("setup-back").hidden = step === 1;
        if (step === 3) renderDownloadsNote();
        renderNext();
    }

    function moving() {
        const job = storageStatus && storageStatus.job;
        return !!job && job.state === "running" && job.kind === "move";
    }

    function downloadsRunning() {
        return !!setup && setup.downloads.state === "running";
    }

    function newlyTicked() {
        if (!setup) return [];
        return setup.features.filter((f) => ticked.has(f.key) && !f.ready && !downloadItem(f.key));
    }

    function downloadItem(key) {
        return setup ? (setup.downloads.items || []).find((i) => i.key === key && i.state !== "failed") : null;
    }

    function renderNext() {
        const btn = $("setup-next");
        btn.disabled = false;
        if (step === 1) {
            const where = document.querySelector('input[name="setup-where"]:checked').value;
            if (moving()) { btn.textContent = "Moving…"; btn.disabled = true; }
            else if (where === "move") {
                btn.textContent = "Move here and continue";
                btn.disabled = !(moveReport && moveReport.ok);
            } else btn.textContent = "Continue";
        } else if (step === 2) {
            const fresh = newlyTicked();
            if (fresh.length) {
                const size = fresh.reduce((sum, f) => sum + f.size, 0);
                btn.textContent = `Download ${formatBytes(size)}`;
            } else btn.textContent = downloadsRunning() ? "Continue while it downloads" : "Continue";
        } else {
            const path = $("setup-folder-input").value.trim();
            btn.textContent = path ? "Add folder and open the library" : "Open the library";
            btn.disabled = !!path && !(folderReport && folderReport.ok && folderReport.path);
        }
    }

    // --- Step 1: data folder -------------------------------------------------------------

    function renderWhere() {
        if (!setup) return;
        $("setup-keep-title").textContent = setup.is_default ? "Keep the default folder" : "Keep the current folder";
        $("setup-keep-path").textContent = setup.data_dir;
        $("setup-keep-meta").textContent = setup.free_bytes !== null ? `${formatBytes(setup.free_bytes)} free on that drive.` : "";
    }

    function renderMoveReport() {
        const el = $("setup-move-report");
        if (!moveReport) { el.innerHTML = ""; return; }
        const lines = [];
        if (moveReport.ok) {
            const free = moveReport.free_bytes !== null ? ` ${formatBytes(moveReport.free_bytes)} free there.` : "";
            lines.push(`<p>The data will live in <span class="mono">${esc(moveReport.target)}</span>.${free}</p>`);
        }
        moveReport.problems.forEach((p) => lines.push(`<p class="storage-problem">${esc(p)}</p>`));
        moveReport.notes.forEach((n) => lines.push(`<p class="storage-note">${esc(n)}</p>`));
        el.innerHTML = lines.join("");
    }

    const checkMove = debounce(async () => {
        const folder = $("setup-move-input").value.trim();
        const seq = ++moveSeq;
        if (!folder) { moveReport = null; renderMoveReport(); renderNext(); return; }
        try {
            const report = await post("/api/storage/move/check", { folder });
            if (seq !== moveSeq) return;
            moveReport = report;
        } catch (e) {
            if (seq !== moveSeq) return;
            moveReport = { ok: false, problems: [e.message], notes: [] };
        }
        renderMoveReport();
        renderNext();
    }, 250);

    function onWhereChange() {
        const where = document.querySelector('input[name="setup-where"]:checked').value;
        $("setup-move-form").hidden = where !== "move";
        if (where === "move") $("setup-move-input").focus();
        showError("setup-move-error", "");
        renderNext();
    }

    async function chooseFolder(path, body, input, after) {
        try {
            const result = await post(path, body);
            if (result.path) { input.value = result.path; after(); }
        } catch (e) {
            sb.notify(e.message, { error: true });
        }
    }

    async function startMove() {
        showError("setup-move-error", "");
        try {
            storageStatus = { job: await post("/api/storage/move/start", { folder: $("setup-move-input").value.trim() }) };
        } catch (e) {
            showError("setup-move-error", e.message);
            return;
        }
        $("setup-move-form").hidden = true;
        document.querySelectorAll('input[name="setup-where"]').forEach((r) => { r.disabled = true; });
        $("setup-move-progress").hidden = false;
        renderNext();
        pollMove();
    }

    async function pollMove() {
        try {
            storageStatus = await sb.apiJSON("/api/storage");
        } catch (e) {
            setTimeout(pollMove, 1000);
            return;
        }
        const job = storageStatus.job || {};
        if (job.kind === "move" && job.state === "running") {
            const pct = job.total_bytes ? Math.min(100, job.done_bytes / job.total_bytes * 100) : 0;
            $("setup-move-fill").style.width = pct + "%";
            $("setup-move-text").textContent = job.total_bytes
                ? `${job.phase}… ${formatBytes(job.done_bytes)} of ${formatBytes(job.total_bytes)}` : `${job.phase}…`;
            setTimeout(pollMove, 500);
            return;
        }
        $("setup-move-progress").hidden = true;
        document.querySelectorAll('input[name="setup-where"]').forEach((r) => { r.disabled = false; });
        if (job.state === "done") {
            await refresh();
            document.querySelector('input[name="setup-where"][value="keep"]').checked = true;
            $("setup-move-input").value = "";
            moveReport = null;
            renderMoveReport();
            onWhereChange();
            sb.notify(job.message || "Moved.");
            goTo(2);
        } else {
            $("setup-move-form").hidden = false;
            showError("setup-move-error", [job.message, job.error].filter(Boolean).join(" "));
            renderNext();
        }
    }

    // --- Step 2: models ------------------------------------------------------------------

    function itemText(f, item) {
        if (f.ready) return `<span class="storage-tag ok">Installed</span>`;
        if (!item) return `<span class="setup-size">${formatBytes(f.size)}</span>`;
        if (item.state === "waiting") return `<span class="storage-tag">Waiting</span>`;
        if (item.state === "downloading") {
            return `<span class="setup-size">${formatBytes(item.done_bytes)} of ${formatBytes(item.total_bytes)}</span>`;
        }
        if (item.state === "done") return `<span class="storage-tag ok">Installed</span>`;
        return `<span class="storage-tag off">Failed</span>`;
    }

    function renderFeatures() {
        if (!setup) return;
        const items = setup.downloads.items || [];
        $("setup-features").innerHTML = setup.features.map((f) => {
            const item = items.find((i) => i.key === f.key);
            const busy = item && (item.state === "waiting" || item.state === "downloading");
            const installed = f.ready || (item && item.state === "done");
            const pct = item && item.total_bytes ? Math.min(100, item.done_bytes / item.total_bytes * 100) : 0;
            const failed = item && item.state === "failed";
            return `<label class="setup-feature${installed ? " installed" : ""}">
                <input type="checkbox" data-feature="${esc(f.key)}" ${installed || busy || ticked.has(f.key) ? "checked" : ""} ${installed || busy ? "disabled" : ""}>
                <span class="setup-feature-body">
                    <span class="setup-feature-head"><strong>${esc(f.title)}</strong>${itemText(f, item)}</span>
                    <span class="setup-feature-text">${esc(f.blurb)}</span>
                    ${busy ? `<span class="progress-bar"><span class="progress-fill" style="width:${pct}%"></span></span>` : ""}
                    ${failed ? `<span class="storage-problem setup-feature-error">Couldn't download it: ${esc(item.error)}. Tick it again to retry, or set it up later from ${esc(f.later)}.</span>` : ""}
                    ${!installed && !busy && !failed ? `<span class="setup-feature-later">Later: ${esc(f.later)}</span>` : ""}
                </span>
            </label>`;
        }).join("");
        $("setup-features").querySelectorAll("input[data-feature]").forEach((box) => {
            box.addEventListener("change", () => {
                if (box.checked) ticked.add(box.dataset.feature); else ticked.delete(box.dataset.feature);
                renderNext();
            });
        });
    }

    async function startDownloads() {
        showError("setup-models-error", "");
        const keys = newlyTicked().map((f) => f.key);
        try {
            setup.downloads = await post("/api/setup/models", { features: keys });
        } catch (e) {
            showError("setup-models-error", e.message);
            return false;
        }
        if (keys.includes("content")) {
            // Search by content is on in the library once its models are in.
            try { localStorage.setItem("sb.contentSearch", "true"); } catch (e) { /* this page view only */ }
        }
        keys.forEach((k) => ticked.delete(k));
        renderFeatures();
        pollDownloads();
        return true;
    }

    async function pollDownloads() {
        clearTimeout(pollTimer);
        await refresh();
        if (downloadsRunning()) pollTimer = setTimeout(pollDownloads, 700);
    }

    function renderDownloadsNote() {
        const note = $("setup-downloads-note");
        if (!setup) { note.hidden = true; return; }
        const items = setup.downloads.items || [];
        const left = items.filter((i) => i.state === "waiting" || i.state === "downloading");
        const failed = items.filter((i) => i.state === "failed");
        const parts = [];
        if (left.length) {
            const done = left.reduce((sum, i) => sum + i.done_bytes, 0);
            const total = left.reduce((sum, i) => sum + i.total_bytes, 0);
            parts.push(`Still downloading: ${left.map((i) => i.title.toLowerCase()).join(", ")} (${formatBytes(done)} of ${formatBytes(total)}). ` +
                "It carries on in the background, also once the library is open.");
        }
        if (failed.length) parts.push(`Not installed: ${failed.map((i) => i.title.toLowerCase()).join(", ")}. You can set it up later.`);
        note.textContent = parts.join(" ");
        note.hidden = !parts.length;
    }

    // --- Step 3: first photo folder --------------------------------------------------------

    function renderFolderReport() {
        const el = $("setup-folder-report");
        if (!folderReport || folderReport.ok) { el.innerHTML = ""; return; }
        el.innerHTML = folderReport.problems.map((p) => `<p class="storage-problem">${esc(p)}</p>`).join("");
    }

    const checkFolder = debounce(async () => {
        const path = $("setup-folder-input").value.trim();
        const seq = ++folderSeq;
        if (!path) { folderReport = null; renderFolderReport(); renderNext(); return; }
        try {
            const report = await post("/api/setup/folder/check", { path });
            if (seq !== folderSeq) return;
            folderReport = report;
        } catch (e) {
            if (seq !== folderSeq) return;
            folderReport = { ok: false, problems: [e.message] };
        }
        renderFolderReport();
        renderNext();
    }, 250);

    function renderFolderList() {
        const list = $("setup-folder-list");
        const dirs = (setup && setup.source_directories) || [];
        list.textContent = dirs.length ? `Already in the library: ${dirs.join(", ")}` : "";
        list.hidden = !dirs.length;
    }

    async function finish({ addFolder = true } = {}) {
        showError("setup-finish-error", "");
        const btn = $("setup-next");
        btn.disabled = true;
        try {
            const path = addFolder && folderReport && folderReport.ok ? folderReport.path : "";
            if (path) {
                await post("/api/source-directories", { path });
                await post("/api/scan", { root_path: path, checks: true });
                // A small folder is scanned within seconds: wait for it, so the library
                // opens with its photos (a longer scan is followed by the library itself).
                const until = Date.now() + 5000;
                while (Date.now() < until) {
                    const scan = await sb.apiJSON("/api/scan/status");
                    if (scan.status !== "RUNNING") break;
                    btn.textContent = `Scanning… ${scan.total_processed} of ${scan.total_discovered}`;
                    await new Promise((r) => setTimeout(r, 400));
                }
            }
            await post("/api/setup/complete");
            window.location.href = "/";
        } catch (e) {
            showError("setup-finish-error", e.message);
            btn.disabled = false;
        }
    }

    // --- Wiring ----------------------------------------------------------------------------

    async function refresh() {
        try {
            setup = await sb.apiJSON("/api/setup");
        } catch (e) {
            return;
        }
        if (setup.setup_done) {  // reopened from Tools
            $("setup-title").textContent = "Setup";
            document.querySelector(".setup-intro").textContent =
                "Change where the data lives, add optional models, or add a photo folder.";
            $("setup-skip-all").textContent = "Back to the library";
        }
        renderWhere();
        renderFeatures();
        renderFolderList();
        if (step === 3) renderDownloadsNote();
        renderNext();
    }

    async function onNext() {
        if (step === 1) {
            const where = document.querySelector('input[name="setup-where"]:checked').value;
            if (where === "move") { await startMove(); return; }
            goTo(2);
        } else if (step === 2) {
            if (newlyTicked().length) { await startDownloads(); return; }  // progress shows here
            goTo(3);
        } else {
            await finish();
        }
    }

    document.querySelectorAll('input[name="setup-where"]').forEach((r) => r.addEventListener("change", onWhereChange));
    $("setup-move-input").addEventListener("input", () => { moveReport = null; renderNext(); checkMove(); });
    $("setup-move-choose").addEventListener("click", () => chooseFolder("/api/storage/choose", { purpose: "move" }, $("setup-move-input"), checkMove));
    $("setup-folder-input").addEventListener("input", () => { folderReport = null; renderNext(); checkFolder(); });
    $("setup-folder-choose").addEventListener("click", () => chooseFolder("/api/folders/choose", {}, $("setup-folder-input"), checkFolder));
    $("setup-next").addEventListener("click", onNext);
    $("setup-back").addEventListener("click", () => goTo(Math.max(1, step - 1)));
    $("setup-skip-all").addEventListener("click", () => finish({ addFolder: false }));

    (async () => {
        await refresh();
        try { storageStatus = await sb.apiJSON("/api/storage"); } catch (e) { /* asked again when moving */ }
        if (moving()) {
            document.querySelectorAll('input[name="setup-where"]').forEach((r) => { r.disabled = true; });
            $("setup-move-progress").hidden = false;
            pollMove();
        }
        if (downloadsRunning()) pollDownloads();
        goTo(1);
    })();
})();
