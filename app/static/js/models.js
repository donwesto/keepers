// Tools → Models: turn the app's models on or off for this library (this data folder).
// Talks to /api/models (app/api/routes_models.py). Loaded after app.js on the photos page.
// What a model that is off adds to the page carries data-needs-model="<key>" and is hidden
// by the model-off-<key> classes on <body>, which the server also sets on every page.

(function () {
    "use strict";

    const $ = (id) => document.getElementById(id);
    const backdrop = $("models-modal-backdrop");
    let models = [];

    const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

    // <option>s can't be hidden by CSS in every browser: they are hidden and disabled here.
    function applyOff(off) {
        const known = models.map((m) => m.key);
        known.forEach((key) => document.body.classList.toggle(`model-off-${key}`, off.includes(key)));
        document.querySelectorAll("option[data-needs-model]").forEach((o) => {
            const isOff = off.includes(o.dataset.needsModel);
            o.hidden = isOff;
            o.disabled = isOff;
        });
        const names = models.filter((m) => !m.enabled).map((m) => m.name);
        $("models-menu-summary").textContent = names.length === 0 ? "All on"
            : names.length === models.length ? "All off" : `Off: ${names.join(", ")}`;
    }

    function render() {
        const byKey = Object.fromEntries(models.map((m) => [m.key, m]));
        $("models-list").innerHTML = models.map((m) => {
            const blocked = m.on && !m.enabled && m.needs && !byKey[m.needs].enabled;
            const note = blocked ? `<span class="model-row-note">Off while ${esc(m.needs_name)} is off: it works on its results.</span>`
                : m.needs ? `<span class="model-row-note">Uses ${esc(m.needs_name)}.</span>` : "";
            return `<label class="model-row${m.enabled ? "" : " is-off"}">
                <span class="model-row-body">
                    <span class="model-row-name">${esc(m.name)}</span>
                    <span class="model-row-desc">${esc(m.description)}</span>
                    ${note}
                </span>
                <span class="model-row-state">${m.enabled ? "On" : "Off"}</span>
                <input type="checkbox" class="switch" role="switch" data-model-key="${esc(m.key)}" ${m.on ? "checked" : ""}
                       aria-label="${esc(m.name)}">
            </label>`;
        }).join("");
    }

    function take(answer) {
        models = answer.models;
        applyOff(answer.off);
        render();
    }

    async function load() {
        take(await sb.apiJSON("/api/models"));
    }

    async function toggle(input) {
        $("models-error").hidden = true;
        document.querySelectorAll("#models-list .switch").forEach((s) => { s.disabled = true; });
        try {
            take(await sb.apiJSON("/api/models", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ switches: { [input.dataset.modelKey]: input.checked } }),
            }));
            if (window.sbLibrary) window.sbLibrary.onModelsChanged();
        } catch (e) {
            $("models-error").textContent = e.message;
            $("models-error").hidden = false;
            render(); // back to what is saved
        }
    }

    async function open() {
        $("models-error").hidden = true;
        backdrop.hidden = false;
        try {
            await load();
        } catch (e) {
            $("models-error").textContent = e.message;
            $("models-error").hidden = false;
        }
        const first = backdrop.querySelector(".switch");
        if (first) first.focus();
    }

    function close() {
        backdrop.hidden = true;
    }

    $("models-btn").addEventListener("click", (e) => { e.currentTarget.blur(); open(); });
    $("models-done").addEventListener("click", close);
    backdrop.addEventListener("click", (e) => { if (e.target === backdrop) close(); });
    $("models-list").addEventListener("change", (e) => {
        if (e.target.matches(".switch")) toggle(e.target);
    });

    load().catch(() => {}); // the summary in the Tools menu, and the hidden sort options

    window.sbModels = { open, close, isOpen: () => !backdrop.hidden };
})();
