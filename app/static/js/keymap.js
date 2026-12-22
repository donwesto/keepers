// Every keyboard shortcut of the app in one place, the user's own keys for them, and the
// dialog to change them (sb.keys.open()). Loaded on every page right after common.js.
//
// A key is KeyboardEvent.key, with single characters in lower case ("x", "/", " ") so
// Shift or Caps Lock don't matter. The user's keys are saved in this browser
// (localStorage "sb.keys", only the ones that differ from the defaults), like the
// app's other preferences.
//
// Pages ask sb.keys.is("photos.markKeep", e) instead of comparing keys, and write key
// hints with sb.keys.kbd(id) / data-key="id" (the keys as <kbd>) and
// data-key-title="Mark keep ({photos.markKeep})" (a title naming the keys), which are
// redrawn when a key changes.

(function () {
    "use strict";

    const STORE = "sb.keys";

    const GROUPS = [
        { id: "photos", title: "Photos" },
        { id: "blur", title: "Blur verdicts", note: "On the photos page and in Training → Blur" },
        { id: "training", title: "Training" },
        { id: "zoom", title: "Training — full resolution" },
        { id: "event", title: "Events" },
        { id: "viewer", title: "Viewer" },
    ];

    // scope: the commands that are listened to at the same time share a context (below);
    // a key may do only one thing per context. fixed: shown, and kept free, but not
    // changeable (moving with the arrows, Esc, numbered choices).
    const COMMANDS = [
        { id: "photos.move", group: "photos", scope: "photos", label: "Move between photos (with ⇧: extend the selection)", keys: ["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"], fixed: true },
        { id: "photos.view", group: "photos", scope: "photos", label: "Full image / back to the grid", keys: ["Enter", " "] },
        { id: "photos.markDelete", group: "photos", scope: "photos", label: "Mark for deletion", keys: ["x"] },
        { id: "photos.markKeep", group: "photos", scope: "photos", label: "Mark keep", keys: ["w"] },
        { id: "photos.rate1", group: "photos", scope: "photos", label: "Rate 1 star", keys: ["1"] },
        { id: "photos.rate2", group: "photos", scope: "photos", label: "Rate 2 stars", keys: ["2"] },
        { id: "photos.rate3", group: "photos", scope: "photos", label: "Rate 3 stars", keys: ["3"] },
        { id: "photos.rate4", group: "photos", scope: "photos", label: "Rate 4 stars", keys: ["4"] },
        { id: "photos.rate5", group: "photos", scope: "photos", label: "Rate 5 stars", keys: ["5"] },
        { id: "photos.rate0", group: "photos", scope: "photos", label: "Clear the rating", keys: ["0"] },
        { id: "photos.resetQuality", group: "photos", scope: "photos", label: "Reset quality to automatic", keys: ["r"] },
        { id: "photos.delete", group: "photos", scope: "photos", label: "Delete… (asks to confirm)", keys: ["d"] },
        { id: "photos.search", group: "photos", scope: "photos", label: "Search", keys: ["/"] },
        { id: "photos.filters", group: "photos", scope: "photos", label: "Show / hide filters", keys: ["f"] },
        { id: "photos.folders", group: "photos", scope: "photos", label: "Show / hide folders", keys: ["\\"] },
        { id: "photos.info", group: "photos", scope: "photos", label: "Show / hide info", keys: ["i"] },
        { id: "photos.selectAll", group: "photos", scope: "photos", label: "Select all / deselect all (⇧⌘A)", keys: [], display: "⌘A", fixed: true },
        { id: "photos.close", group: "photos", scope: "photos", label: "Close / deselect all", keys: ["Escape"], fixed: true },

        { id: "blur.sharp", group: "blur", scope: "blur", label: "Sharp", keys: ["s"] },
        { id: "blur.soft", group: "blur", scope: "blur", label: "A little soft, but worth keeping", keys: ["k"] },
        { id: "blur.bad", group: "blur", scope: "blur", label: "Bad blur", keys: ["b"] },

        { id: "training.skip", group: "training", scope: "training", label: "Skip", keys: [" "] },
        { id: "training.undo", group: "training", scope: "training", label: "Take the last answer back", keys: ["z"] },
        { id: "training.zoom", group: "training", scope: "training", label: "Full resolution (open / close)", keys: ["Enter"] },
        { id: "training.fine", group: "training", scope: "training.rotation", label: "Rotation: fine as it is", keys: ["ArrowUp"] },
        { id: "training.left", group: "training", scope: "training.rotation", label: "Rotation: turn left", keys: ["ArrowLeft"] },
        { id: "training.right", group: "training", scope: "training.rotation", label: "Rotation: turn right", keys: ["ArrowRight"] },
        { id: "training.upsideDown", group: "training", scope: "training.rotation", label: "Rotation: upside down", keys: ["ArrowDown"] },
        { id: "training.yes", group: "training", scope: "training.yesno", label: "Faces and keywords: yes", keys: ["y"] },
        { id: "training.no", group: "training", scope: "training.yesno", label: "Faces and keywords: no / neither", keys: ["n"] },
        { id: "training.pick", group: "training", scope: "training.unsure", label: "Unsure faces: it's that person", keys: ["1", "2", "3", "4", "5", "6", "7", "8", "9"], display: "1–9", fixed: true },

        { id: "zoom.fit", group: "zoom", scope: "zoom", label: "Whole photo", keys: ["0"] },
        { id: "zoom.100", group: "zoom", scope: "zoom", label: "100%", keys: ["1"] },
        { id: "zoom.200", group: "zoom", scope: "zoom", label: "200%", keys: ["2"] },
        { id: "zoom.in", group: "zoom", scope: "zoom", label: "Zoom in", keys: ["+", "="] },
        { id: "zoom.out", group: "zoom", scope: "zoom", label: "Zoom out", keys: ["-", "_"] },
        { id: "zoom.detail", group: "zoom", scope: "zoom", label: "100% on the sharpest area", keys: ["f"] },
        { id: "zoom.face", group: "zoom", scope: "zoom", label: "100% on the largest face", keys: ["g"] },
        { id: "zoom.close", group: "zoom", scope: "zoom", label: "Close", keys: ["Escape"], fixed: true },

        { id: "event.move", group: "event", scope: "event", label: "Move between photos or faces", keys: ["ArrowLeft", "ArrowRight"], fixed: true },
        { id: "event.tick", group: "event", scope: "event.ticks", label: "Blur and people: tick / untick", keys: ["s"] },
        { id: "event.undo", group: "event", scope: "event.ticks", label: "Blur and people: take back", keys: ["z"] },
        { id: "event.markTicked", group: "event", scope: "event.blur", label: "Blur: mark the ticked photos for deletion", keys: ["x"] },
        { id: "event.view", group: "event", scope: "event.view", label: "Blur and moments: large view", keys: ["Enter", " "] },
        { id: "event.confirm", group: "event", scope: "event.people", label: "People: confirm the ticked faces", keys: ["Enter"] },
        { id: "event.later", group: "event", scope: "event.people", label: "People: later, on to the next", keys: [" "] },
        { id: "event.name", group: "event", scope: "event.people", label: "People: type a name", keys: ["n"] },
        { id: "event.notFace", group: "event", scope: "event.people", label: "People: not a face", keys: ["x"] },
        { id: "event.stranger", group: "event", scope: "event.people", label: "People: stranger, never ask again", keys: ["i"] },
        { id: "event.groups", group: "event", scope: "event.people", label: "People: previous / next group", keys: ["ArrowUp", "ArrowDown"], fixed: true },
        { id: "event.guess", group: "event", scope: "event.people", label: "People: it's that guess", keys: ["1", "2", "3"], display: "1–3", fixed: true },
        { id: "event.prevMoment", group: "event", scope: "event.moments", label: "Moments: previous moment", keys: ["ArrowUp", "k"] },
        { id: "event.nextMoment", group: "event", scope: "event.moments", label: "Moments: next moment", keys: ["ArrowDown", "j"] },
        { id: "event.keep", group: "event", scope: "event.moments", label: "Moments: keep", keys: ["p"] },
        { id: "event.markDelete", group: "event", scope: "event.moments", label: "Moments: mark for deletion", keys: ["x"] },
        { id: "event.clearMark", group: "event", scope: "event.moments", label: "Moments: clear the mark", keys: ["u"] },
        { id: "event.close", group: "event", scope: "event", label: "Close the large view", keys: ["Escape"], fixed: true },

        { id: "viewer.play", group: "viewer", scope: "viewer", label: "Play / pause", keys: [" "] },
        { id: "viewer.move", group: "viewer", scope: "viewer", label: "Previous / next", keys: ["ArrowLeft", "ArrowRight"], fixed: true },
        { id: "viewer.fullscreen", group: "viewer", scope: "viewer", label: "Fullscreen on / off", keys: ["f"] },
        { id: "viewer.close", group: "viewer", scope: "viewer", label: "Leave fullscreen / close the viewer", keys: ["Escape"], fixed: true },
    ];

    // Scopes listened to at the same time.
    const CONTEXTS = [
        ["photos", "blur"],
        ["training", "training.rotation", "zoom"],
        ["training", "blur", "zoom"],
        ["training", "training.yesno", "zoom"],
        ["training", "training.yesno", "training.unsure"],
        ["event", "event.ticks", "event.blur", "event.view"],
        ["event", "event.ticks", "event.people"],
        ["event", "event.moments", "event.view"],
        ["viewer"],
    ];

    const BY_ID = Object.fromEntries(COMMANDS.map((c) => [c.id, c]));
    const listeners = [];

    function load() {
        try {
            const v = JSON.parse(localStorage.getItem(STORE) || "{}");
            return v && typeof v === "object" && !Array.isArray(v) ? v : {};
        } catch (e) { return {}; }
    }
    let custom = load();

    function save() {
        try {
            if (Object.keys(custom).length) localStorage.setItem(STORE, JSON.stringify(custom));
            else localStorage.removeItem(STORE);
        } catch (e) { /* this page view only */ }
    }

    function normalize(key) {
        if (key === "Spacebar") return " ";
        return key && key.length === 1 ? key.toLowerCase() : key;
    }

    function isCustom(id) { const c = BY_ID[id]; return !!c && !c.fixed && Array.isArray(custom[id]); }
    function keysOf(id) { const c = BY_ID[id]; if (!c) return []; return isCustom(id) ? custom[id] : c.keys; }
    function is(id, e) { return keysOf(id).includes(normalize(e.key)); }

    const NAMES = {
        " ": "Space", Enter: "Enter", Escape: "Esc", Tab: "Tab", Backspace: "⌫", Delete: "Del",
        ArrowLeft: "←", ArrowRight: "→", ArrowUp: "↑", ArrowDown: "↓",
        PageUp: "Page ↑", PageDown: "Page ↓", Home: "Home", End: "End", Insert: "Ins",
    };
    function keyName(k) { return NAMES[k] || (k.length === 1 ? k.toUpperCase() : k); }

    function esc(v) { return String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])); }

    // "S", "Enter / Space", "1–9"; "no key" when unbound.
    function label(id) {
        const c = BY_ID[id];
        if (!c) return "";
        if (c.display && !isCustom(id)) return c.display;
        const keys = keysOf(id);
        return keys.length ? keys.map(keyName).join(" / ") : "no key";
    }

    function kbdInner(id) {
        const c = BY_ID[id];
        if (!c) return "";
        if (c.display && !isCustom(id)) return `<kbd>${esc(c.display)}</kbd>`;
        const keys = keysOf(id);
        return keys.length ? keys.map((k) => `<kbd>${esc(keyName(k))}</kbd>`).join(" / ") : '<span class="kbd-none">no key</span>';
    }

    // The keys as <kbd>, in a wrapper that refresh() redraws.
    function kbd(id) { return `<span class="kbd-set" data-key="${esc(id)}">${kbdInner(id)}</span>`; }

    // "Mark keep ({photos.markKeep})" -> "Mark keep (W)"
    function fill(template) { return String(template).replace(/\{([\w.]+)\}/g, (m, id) => (BY_ID[id] ? label(id) : m)); }

    // <dt>/<dd> rows for a page's key list: [command id or fixed key text, label] pairs.
    function legend(items) {
        return items.map(([key, text]) => `<dt>${BY_ID[key] ? kbd(key) : `<kbd>${esc(key)}</kbd>`}</dt><dd>${esc(text)}</dd>`).join("");
    }

    function refresh(root = document) {
        root.querySelectorAll("[data-key]").forEach((el) => { el.innerHTML = kbdInner(el.dataset.key); });
        root.querySelectorAll("[data-key-title]").forEach((el) => { el.title = fill(el.dataset.keyTitle); });
        root.querySelectorAll("[data-key-text]").forEach((el) => { el.textContent = fill(el.dataset.keyText); });
    }

    function changed() {
        refresh();
        listeners.forEach((fn) => { try { fn(); } catch (e) { /* the next one still runs */ } });
        if (dialog && !dialog.hidden) renderList();
    }
    function onChange(fn) { listeners.push(fn); }

    function same(a, b) { return a.length === b.length && a.every((k, i) => k === b[i]); }

    function setKeys(id, keys) {
        const c = BY_ID[id];
        if (!c || c.fixed) return;
        if (same(keys, c.keys)) delete custom[id]; else custom[id] = keys;
    }

    function sharesContext(a, b) { return CONTEXTS.some((ctx) => ctx.includes(a.scope) && ctx.includes(b.scope)); }

    // Other commands that already use the key where this one is listened to.
    function clashes(id, key) {
        const c = BY_ID[id];
        return COMMANDS.filter((o) => o.id !== id && sharesContext(c, o) && keysOf(o.id).includes(key));
    }

    window.addEventListener("storage", (e) => { if (e.key === STORE) { custom = load(); changed(); } });
    document.addEventListener("DOMContentLoaded", () => refresh());

    // --- The dialog -------------------------------------------------------------------

    let dialog = null;        // the backdrop
    let capturing = null;     // the command waiting for its new key
    let pending = null;       // { id, key, moves: [[otherId, keys]] } waiting for "Swap"

    function build() {
        dialog = document.createElement("div");
        dialog.className = "modal-backdrop keys-backdrop";
        dialog.hidden = true;
        dialog.innerHTML = `
            <div class="modal modal-wide keys-modal" role="dialog" aria-modal="true" aria-labelledby="keys-title">
                <h2 id="keys-title">Keyboard shortcuts</h2>
                <p class="modal-lede">Click a key to change it, then press the new key (Esc cancels). Your keys are saved in this browser.</p>
                <div class="keys-list"></div>
                <div class="keys-message" role="status" aria-live="polite"></div>
                <div class="modal-actions">
                    <button type="button" class="btn" data-keys-reset-all>Reset all to defaults</button>
                    <span class="keys-spacer"></span>
                    <button type="button" class="btn btn-primary" data-keys-close>Done</button>
                </div>
            </div>`;
        document.body.appendChild(dialog);
        dialog.addEventListener("click", onDialogClick);
        dialog.addEventListener("mousedown", (e) => { if (e.target === dialog) close(); });
        window.addEventListener("keydown", onDialogKey, true);
    }

    function row(c) {
        const changedMark = isCustom(c.id);
        const keys = c.fixed
            ? `<span class="keys-binding keys-fixed" title="Fixed">${kbdInner(c.id)}</span>`
            : `<button type="button" class="keys-binding${capturing === c.id ? " capturing" : ""}" data-keys-edit="${c.id}" title="Change the key">${capturing === c.id ? "Press a key…" : kbdInner(c.id)}</button>`;
        const reset = changedMark ? `<button type="button" class="link-btn" data-keys-reset="${c.id}" title="Back to ${esc(c.keys.map(keyName).join(" / "))}">Default</button>` : "";
        return `<div class="keys-row${changedMark ? " custom" : ""}${c.fixed ? " fixed" : ""}"><span class="keys-label">${esc(c.label)}</span>${keys}<span class="keys-reset">${reset}</span></div>`;
    }

    function renderList() {
        dialog.querySelector(".keys-list").innerHTML = GROUPS.map((g) => `
            <section class="keys-group" data-keys-group="${g.id}">
                <h3>${esc(g.title)}${g.note ? ` <small>${esc(g.note)}</small>` : ""}</h3>
                ${COMMANDS.filter((c) => c.group === g.id).map(row).join("")}
            </section>`).join("");
        dialog.querySelector("[data-keys-reset-all]").disabled = !Object.keys(custom).length;
    }

    function message(html) { dialog.querySelector(".keys-message").innerHTML = html; }

    function startCapture(id) {
        capturing = id;
        pending = null;
        message(`Press the new key for “${esc(BY_ID[id].label)}”. Esc cancels.`);
        renderList();
        const b = dialog.querySelector(`[data-keys-edit="${id}"]`);
        if (b) b.focus();
    }

    function stopCapture(text = "") {
        const id = capturing;
        capturing = null;
        renderList();
        message(text);
        const b = id && dialog.querySelector(`[data-keys-edit="${id}"]`);
        if (b) b.focus();
    }

    function bind(id, key) {
        const c = BY_ID[id];
        const old = keysOf(id);
        if (same(old, [key])) { stopCapture(); return; }
        const others = clashes(id, key);
        const fixed = others.find((o) => o.fixed);
        if (fixed) {
            message(`<kbd>${esc(keyName(key))}</kbd> can't be changed from “${esc(fixed.label)}”. Press another key.`);
            return;
        }
        if (!others.length) {
            setKeys(id, [key]);
            capturing = null;
            changed();
            message(`“${esc(c.label)}” is now <kbd>${esc(keyName(key))}</kbd>.`);
            return;
        }
        // Taken: offer to swap. Each other command loses the key; one left without a key
        // gets this command's old keys, as far as they are free for it.
        const moves = others.map((o) => {
            let keys = keysOf(o.id).filter((k) => k !== key);
            if (!keys.length) keys = old.filter((k) => k !== key && !clashes(o.id, k).some((x) => x.id !== id));
            return [o.id, keys];
        });
        pending = { id, key, moves };
        capturing = null;
        renderList();
        const what = moves.map(([oid, keys]) => `“${esc(BY_ID[oid].label)}” gets ${keys.length ? keys.map((k) => `<kbd>${esc(keyName(k))}</kbd>`).join(" / ") : "no key"}`).join(", ");
        message(`<kbd>${esc(keyName(key))}</kbd> is already used for ${others.map((o) => `“${esc(o.label)}”`).join(", ")}. Swap? ${what}.
            <span class="keys-confirm"><button type="button" class="btn btn-small btn-primary" data-keys-swap>Swap</button>
            <button type="button" class="btn btn-small" data-keys-cancel>Cancel</button></span>`);
        const swap = dialog.querySelector("[data-keys-swap]");
        if (swap) swap.focus();
    }

    function applySwap() {
        if (!pending) return;
        const { id, key, moves } = pending;
        pending = null;
        moves.forEach(([oid, keys]) => setKeys(oid, keys));
        setKeys(id, [key]);
        save();
        changed();
        message(`“${esc(BY_ID[id].label)}” is now <kbd>${esc(keyName(key))}</kbd>.`);
    }

    function resetOne(id) {
        const c = BY_ID[id];
        const taken = c.keys.flatMap((k) => clashes(id, k).map((o) => [k, o]));
        if (taken.length) {
            const [k, o] = taken[0];
            message(`<kbd>${esc(keyName(k))}</kbd> is now used for “${esc(o.label)}”: change that one first.`);
            return;
        }
        delete custom[id];
        save();
        changed();
        message(`“${esc(c.label)}” is back to ${esc(label(id))}.`);
    }

    function onDialogClick(e) {
        const b = e.target.closest("button");
        if (!b) return;
        if (b.dataset.keysEdit) { if (capturing === b.dataset.keysEdit) stopCapture(); else startCapture(b.dataset.keysEdit); }
        else if (b.dataset.keysReset) resetOne(b.dataset.keysReset);
        else if ("keysSwap" in b.dataset) applySwap();
        else if ("keysCancel" in b.dataset) { pending = null; message(""); }
        else if ("keysResetAll" in b.dataset) {
            custom = {};
            save();
            capturing = null;
            pending = null;
            changed();
            message("All keys are back to their defaults.");
        } else if ("keysClose" in b.dataset) close();
    }

    const NOT_A_KEY = new Set(["Shift", "Control", "Alt", "Meta", "OS", "CapsLock", "Fn", "FnLock", "Dead", "Unidentified", "Process", "Compose", "NumLock", "ScrollLock"]);

    // While the dialog is open no key reaches the page underneath.
    function onDialogKey(e) {
        if (!dialog || dialog.hidden) return;
        e.stopPropagation();
        if (capturing) {
            if (e.key === "Tab") { stopCapture(); return; } // let the focus move on
            e.preventDefault();
            if (e.key === "Escape") { stopCapture(); return; }
            if (NOT_A_KEY.has(e.key)) return; // wait for the key itself
            if (e.metaKey || e.ctrlKey || e.altKey) { message("Shortcuts are single keys: press one without ⌘, Ctrl or Alt (⇧ is fine)."); return; }
            if (e.repeat) return;
            bind(capturing, normalize(e.key));
            save();
            return;
        }
        if (e.key === "Escape") {
            e.preventDefault();
            if (pending) { pending = null; message(""); } else close();
        }
    }

    // group: the section to show first ("photos", "training", "event", ...).
    function open(group) {
        if (!dialog) build();
        capturing = null;
        pending = null;
        renderList();
        message("");
        dialog.hidden = false;
        const section = group && dialog.querySelector(`[data-keys-group="${group}"]`);
        const list = dialog.querySelector(".keys-list");
        list.scrollTop = section ? section.offsetTop : 0; // .keys-list is the sections' offsetParent
        dialog.querySelector("[data-keys-close]").focus();
    }

    function close() {
        if (!dialog || dialog.hidden) return;
        capturing = null;
        pending = null;
        // Hand the keys back to the page, not to a button inside the closed dialog.
        if (dialog.contains(document.activeElement)) document.activeElement.blur();
        dialog.hidden = true;
    }

    function isOpen() { return !!dialog && !dialog.hidden; }

    // Any element with data-open-keys opens the dialog at its group.
    document.addEventListener("click", (e) => {
        const el = e.target.closest("[data-open-keys]");
        if (!el) return;
        e.preventDefault();
        open(el.dataset.openKeys || null);
    });

    window.sb = window.sb || {};
    window.sb.keys = {
        commands: COMMANDS, groups: GROUPS,
        is, keys: keysOf, label, kbd, legend, fill, refresh, onChange, normalize, keyName,
        clashes, open, close, isOpen,
    };
})();
