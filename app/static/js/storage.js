// "Storage & backup" dialog: where the database lives, moving it, and its backup location.
// Talks to /api/storage (app/api/routes_storage.py). Loaded after app.js on the photos page.

(function () {
    "use strict";

    const $ = (id) => document.getElementById(id);
    const backdrop = $("storage-modal-backdrop");
    let status = null;      // the last /api/storage answer
    let pollTimer = null;
    let movedHere = false;  // a move finished while this page was open: reload on close
    let checkSeq = 0;
    let expecting = false;  // a move or backup was started from this dialog and hasn't reported its end yet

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

    function formatWhen(iso) {
        if (!iso) return "never";
        const then = new Date(iso);
        if (Number.isNaN(then.getTime())) return iso;
        const days = Math.floor((new Date().setHours(0, 0, 0, 0) - new Date(then).setHours(0, 0, 0, 0)) / 86400000);
        const time = then.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
        if (days === 0) return `today at ${time}`;
        if (days === 1) return `yesterday at ${time}`;
        return `${then.toLocaleDateString([], { day: "numeric", month: "long", year: "numeric" })} at ${time}`;
    }

    function showError(text) {
        $("storage-error").textContent = text || "";
        $("storage-error").hidden = !text;
    }

    function showNotice(text) {
        $("storage-notice").textContent = text || "";
        $("storage-notice").hidden = !text;
        if (text && backdrop.hidden) sb.notify(text);
    }

    function setTag(el, text, kind) {
        el.hidden = !text;
        el.textContent = text || "";
        el.className = `storage-tag${kind ? ` ${kind}` : ""}`;
    }

    // --- Rendering -----------------------------------------------------------------------

    function render() {
        if (!status || !status.available) return;
        const job = status.job;
        const running = job.state === "running";
        const moving = running && job.kind === "move";
        const backingUp = running && job.kind === "backup";

        $("storage-data-path").textContent = status.data_dir;
        setTag($("storage-data-tag"), status.is_default ? "Default folder on this Mac" : "", "");
        if (status.size_bytes !== null && status.size_bytes !== undefined) $("storage-data-meta").textContent = `${formatBytes(status.size_bytes)} on disk`;
        else if (!$("storage-data-meta").textContent) $("storage-data-meta").textContent = "Measuring…";
        const legacy = status.legacy_previews;
        $("storage-legacy").hidden = !legacy || running;
        if (legacy) $("storage-legacy-text").textContent = `Old preview cache from earlier versions: ${formatBytes(legacy.bytes)}. It isn't used any more (large views are rendered when you open a photo), so it can go.`;
        renderProgress($("storage-move-progress"), moving ? job : null);
        const moveFormOpen = !$("storage-move-form").hidden;
        $("storage-data-actions").hidden = moving || moveFormOpen;
        $("storage-move-btn").disabled = running;
        if (moving) $("storage-move-form").hidden = true;

        const backup = status.backup;
        const backupFormOpen = !$("storage-backup-form").hidden;
        $("storage-backup-empty").hidden = Boolean(backup.dir) || backupFormOpen;
        $("storage-backup-info").hidden = !backup.dir || backupFormOpen;
        if (backup.dir) {
            $("storage-backup-path").textContent = backup.dir;
            setTag($("storage-backup-tag"), backup.connected ? "Connected" : "Not connected", backup.connected ? "ok" : "off");
            $("storage-backup-meta").textContent = backup.last_sync
                ? `Last backed up ${formatWhen(backup.last_sync)}.${backup.connected ? "" : " Connect the drive to bring it up to date."}`
                : backup.connected ? "Not backed up yet." : "Not backed up yet. Connect the drive first.";
            $("storage-backup-auto").checked = backup.auto;
            $("storage-backup-sync").disabled = running || !backup.connected;
            $("storage-backup-reveal").disabled = !backup.connected;
            ["storage-backup-change", "storage-backup-remove"].forEach((id) => { $(id).disabled = running; });
        } else {
            setTag($("storage-backup-tag"), "", "");
        }
        $("storage-backup-set").disabled = running;
        renderProgress($("storage-backup-progress"), backingUp ? job : null);

        // A move can't be left half-way: the dialog stays until it is over.
        $("storage-close").disabled = moving;
        $("storage-close").textContent = movedHere ? "Reload" : "Done";
        renderSideNote();
    }

    function renderProgress(el, job) {
        el.hidden = !job;
        if (!job) return;
        const pct = job.total_bytes ? Math.min(100, (job.done_bytes / job.total_bytes) * 100) : 0;
        el.querySelector(".progress-fill").style.width = `${pct}%`;
        const parts = [];
        if (job.total_files) parts.push(`${job.done_files.toLocaleString()} of ${job.total_files.toLocaleString()} files`);
        if (job.total_bytes) parts.push(`${formatBytes(job.done_bytes)} of ${formatBytes(job.total_bytes)}`);
        if (job.files_per_s) parts.push(`${Math.round(job.files_per_s)} files/s, ${formatBytes(job.bytes_per_s)}/s`);
        if (job.eta_s != null) parts.push(job.eta_s < 60 ? "less than a minute left" : `about ${formatDuration(job.eta_s)} left`);
        el.querySelector(".storage-progress-text").textContent = parts.length
            ? `${job.phase}… ${parts.join(" · ")}`
            : `${job.phase}…`;
    }

    function formatDuration(seconds) {
        const minutes = Math.round(seconds / 60);
        if (minutes < 90) return `${minutes} min`;
        return `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
    }

    // A running backup is also shown in the side pane, so it is visible with the dialog closed.
    function renderSideNote() {
        const note = $("backup-status");
        if (!note || !status) return;
        const job = status.job;
        if (job.state === "running" && job.kind === "backup") {
            const pct = job.total_bytes ? Math.round((job.done_bytes / job.total_bytes) * 100) : 0;
            note.textContent = `Backing up the database… ${pct}%`;
        } else if (job.kind === "backup" && job.state === "failed") {
            note.textContent = `Backup failed: ${job.error}`;
        } else {
            note.textContent = "";
        }
    }

    function renderReport(el, report, verb) {
        if (!report) { el.innerHTML = ""; return; }
        const lines = [];
        if (report.ok) {
            const free = report.free_bytes !== null ? ` ${formatBytes(report.free_bytes)} are free there.` : "";
            lines.push(`<p><strong>${verb.replace("{size}", formatBytes(report.size_bytes))}</strong> <span class="mono">${esc(report.target)}</span>.${free}</p>`);
        }
        report.problems.forEach((p) => lines.push(`<p class="storage-problem">${esc(p)}</p>`));
        report.notes.forEach((n) => lines.push(`<p class="storage-note">${esc(n)}</p>`));
        el.innerHTML = lines.join("");
    }

    function esc(text) {
        const div = document.createElement("div");
        div.textContent = text;
        return div.innerHTML;
    }

    // --- Talking to the server -------------------------------------------------------------

    async function refresh({ size = false } = {}) {
        try {
            const next = await sb.apiJSON(`/api/storage${size ? "?size=true" : ""}`);
            const before = status && status.job;
            if (next.available && next.size_bytes === null && status && status.data_dir === next.data_dir) next.size_bytes = status.size_bytes;
            status = next;
            if (!status.available) { window.location.reload(); return; }
            const wasRunning = (before && before.state === "running") || expecting;
            if (status.job.state === "running") expecting = true;
            else if (wasRunning && status.job.kind) { expecting = false; onJobEnded(status.job); }
            render();
            schedule();
        } catch (e) {
            showError(e.message);
        }
    }

    function schedule() {
        clearTimeout(pollTimer);
        if (status && status.job.state === "running") pollTimer = setTimeout(refresh, 500);
    }

    function onJobEnded(job) {
        if (job.state === "failed") showError(`${job.message} ${job.error}`);
        else showNotice(job.message);
        if (job.kind === "move" && job.state === "done") {
            movedHere = true;
            $("storage-data-meta").textContent = "";
            refresh({ size: true });
        }
    }

    // --- Choosing a folder (shared by "Move" and "Backup location") -------------------------

    function folderForm(kind, { checkPath, verb, onConfirm }) {
        const form = $(`storage-${kind}-form`);
        const input = $(`storage-${kind}-input`);
        const report = $(`storage-${kind}-report`);
        const confirm = $(kind === "move" ? "storage-move-start" : "storage-backup-save");
        let timer = null;

        async function check() {
            const folder = input.value.trim();
            const seq = ++checkSeq;
            confirm.disabled = true;
            if (!folder) { renderReport(report, null); return; }
            try {
                const result = await post(checkPath, { folder });
                if (seq !== checkSeq) return;
                renderReport(report, result, verb);
                confirm.disabled = !result.ok;
            } catch (e) {
                if (seq === checkSeq) report.innerHTML = `<p class="storage-problem">${esc(e.message)}</p>`;
            }
        }

        function open() {
            showError("");
            input.value = "";
            renderReport(report, null);
            confirm.disabled = true;
            form.hidden = false;
            render();
            input.focus();
        }

        function close() {
            form.hidden = true;
            render();
        }

        input.addEventListener("input", () => { clearTimeout(timer); confirm.disabled = true; timer = setTimeout(check, 350); });
        input.addEventListener("keydown", (e) => { if (e.key === "Enter") { clearTimeout(timer); check(); } });
        $(`storage-${kind}-choose`).addEventListener("click", async (e) => {
            const btn = e.currentTarget;
            btn.disabled = true;
            try {
                const { path } = await post("/api/storage/choose", { purpose: kind });
                if (path) { input.value = path; await check(); }
            } catch (err) {
                showError(err.message);
            } finally {
                btn.disabled = false;
            }
        });
        $(`storage-${kind}-cancel`).addEventListener("click", close);
        confirm.addEventListener("click", async () => {
            confirm.disabled = true;
            showError("");
            try {
                await onConfirm(input.value.trim());
                close();
            } catch (e) {
                showError(e.message);
                check();
            }
        });
        return { open, close };
    }

    const moveForm = folderForm("move", {
        checkPath: "/api/storage/move/check",
        verb: "Moves {size} to",
        onConfirm: async (folder) => {
            showNotice("");
            await post("/api/storage/move/start", { folder });
            expecting = true;
            await refresh();
        },
    });

    const backupForm = folderForm("backup", {
        checkPath: "/api/storage/backup/check",
        verb: "Keeps a copy ({size}) in",
        onConfirm: async (folder) => {
            status = await post("/api/storage/backup", { folder, auto: true });
        },
    });

    // --- Dialog ---------------------------------------------------------------------------

    function open() {
        showError("");
        showNotice("");
        $("storage-move-form").hidden = true;
        $("storage-backup-form").hidden = true;
        $("storage-data-meta").textContent = "";
        backdrop.hidden = false;
        refresh({ size: true });
    }

    function close() {
        if (status && status.job.state === "running" && status.job.kind === "move") return;
        if (movedHere) { window.location.reload(); return; }
        backdrop.hidden = true;
    }

    $("storage-btn").addEventListener("click", open);
    $("storage-close").addEventListener("click", close);
    backdrop.addEventListener("click", (e) => { if (e.target === backdrop) close(); });
    $("storage-move-btn").addEventListener("click", () => { backupForm.close(); moveForm.open(); });
    $("storage-backup-set").addEventListener("click", () => { moveForm.close(); backupForm.open(); });
    $("storage-backup-change").addEventListener("click", () => { moveForm.close(); backupForm.open(); });
    $("storage-legacy-clear").addEventListener("click", async (e) => {
        const btn = e.currentTarget;
        btn.disabled = true;
        showError("");
        try {
            const result = await post("/api/storage/legacy-previews/clear");
            showNotice(`Deleted ${result.files.toLocaleString()} old previews and freed ${formatBytes(result.bytes)}.`);
            $("storage-data-meta").textContent = "";
            await refresh({ size: true });
        } catch (err) { showError(err.message); } finally { btn.disabled = false; }
    });
    $("storage-data-reveal").addEventListener("click", () => post("/api/storage/reveal", { which: "data" }).catch((e) => showError(e.message)));
    $("storage-backup-reveal").addEventListener("click", () => post("/api/storage/reveal", { which: "backup" }).catch((e) => showError(e.message)));
    $("storage-backup-sync").addEventListener("click", async () => {
        showError("");
        showNotice("");
        try { await post("/api/storage/backup/sync"); expecting = true; await refresh(); } catch (e) { showError(e.message); }
    });
    $("storage-backup-remove").addEventListener("click", async () => {
        showError("");
        try { status = await post("/api/storage/backup", { folder: null }); render(); sb.notify("Backup location removed. The files in it were left as they are."); } catch (e) { showError(e.message); }
    });
    $("storage-backup-auto").addEventListener("change", async (e) => {
        try { status = await post("/api/storage/backup/auto", { auto: e.target.checked }); render(); } catch (err) { showError(err.message); }
    });
    backdrop.querySelectorAll("[data-storage-cancel]").forEach((btn) => btn.addEventListener("click", async () => {
        btn.disabled = true;
        try { await post("/api/storage/cancel"); } catch (e) { showError(e.message); } finally { btn.disabled = false; }
    }));

    // A move started elsewhere (or before a reload) is shown at once; a backup the app
    // started by itself shows up in the side pane.
    (async function watch() {
        try {
            status = await sb.apiJSON("/api/storage");
            if (!status.available) return;
            if (status.job.state === "running" && status.job.kind === "move") open();
            else { renderSideNote(); schedule(); }
        } catch (e) { /* the page's own requests report a lost connection */ }
        setInterval(() => { if (backdrop.hidden && !(status && status.job.state === "running")) refresh(); }, 60000);
    })();
    sb.onReconnect(() => refresh());

    window.sbStorage = { open, close, isOpen: () => !backdrop.hidden };
})();
