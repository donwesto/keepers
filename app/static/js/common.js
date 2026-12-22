// Shared by every page: talking to the app's server, non-blocking messages, and a
// notice while the server can't be reached. Loaded before each page's own script.

(function () {
    "use strict";

    // --- Settings saved under the app's earlier name (pq.*) carry over once to sb.* ---
    try {
        const old = Object.keys(localStorage).filter((k) => k.startsWith("pq."));
        for (const key of old) {
            const next = `sb.${key.slice(3)}`;
            if (localStorage.getItem(next) === null) localStorage.setItem(next, localStorage.getItem(key));
            localStorage.removeItem(key);
        }
    } catch (e) { /* storage blocked: nothing to carry over */ }

    // --- Messages: a small stack in the bottom-right corner, never blocking the keys ---
    function notify(text, { error = false, timeout } = {}) {
        if (!text) return;
        let stack = document.getElementById("sb-toasts");
        if (!stack) {
            stack = document.createElement("div");
            stack.id = "sb-toasts";
            stack.className = "sb-toasts";
            stack.setAttribute("role", "status");
            stack.setAttribute("aria-live", "polite");
            document.body.appendChild(stack);
        }
        // The same message again (e.g. a key held down) refreshes the one shown.
        const existing = [...stack.children].find((t) => t.dataset.text === text);
        if (existing) existing.remove();
        const toast = document.createElement("div");
        toast.className = `sb-toast${error ? " sb-toast-error" : ""}`;
        toast.dataset.text = text;
        toast.textContent = text;
        toast.title = "Click to dismiss";
        toast.addEventListener("click", () => toast.remove());
        stack.appendChild(toast);
        while (stack.children.length > 4) stack.firstElementChild.remove();
        const ms = timeout ?? (error ? 9000 : 4000) + Math.min(6000, text.length * 30);
        setTimeout(() => toast.remove(), ms);
    }

    // --- Connection notice -------------------------------------------------------------
    let offline = false;
    let probeTimer = null;
    const reconnectHandlers = [];

    // Pages pass what to restart once the server answers again (progress displays
    // stop polling while it can't be reached).
    function onReconnect(fn) { reconnectHandlers.push(fn); }

    function banner() {
        let el = document.getElementById("sb-offline");
        if (!el) {
            el = document.createElement("div");
            el.id = "sb-offline";
            el.className = "sb-offline";
            el.setAttribute("role", "alert");
            el.hidden = true;
            el.textContent = "Can't reach the app. Is it still running (scripts/run.py)? Retrying…";
            document.body.appendChild(el);
        }
        return el;
    }

    function setOnline(ok) {
        if (ok === !offline) return;
        offline = !ok;
        banner().hidden = ok;
        clearTimeout(probeTimer);
        if (!ok) probe();
        else reconnectHandlers.forEach((fn) => { try { Promise.resolve(fn()).catch(() => {}); } catch (e) { /* next time */ } });
    }

    async function probe() {
        try {
            const res = await fetch("/api/health", { cache: "no-store" });
            if (res.ok) { setOnline(true); return; }
        } catch (e) { /* still unreachable */ }
        probeTimer = setTimeout(probe, 3000);
    }

    // FastAPI's validation errors come as a list of {loc, msg}; everything else as text.
    function describeDetail(detail, status) {
        if (typeof detail === "string" && detail) return detail;
        if (Array.isArray(detail) && detail.length) {
            return detail.map((d) => {
                const where = Array.isArray(d.loc) ? d.loc.filter((p) => p !== "body" && p !== "query").join(".") : "";
                return where ? `${where}: ${d.msg}` : d.msg;
            }).join("; ");
        }
        return `Request failed (${status})`;
    }

    const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

    // fetch + JSON with readable errors. Reads (GET) are retried twice when the server
    // can't be reached, so one dropped request doesn't stop a progress display; writes
    // are never retried (they might have arrived).
    async function apiJSON(path, options) {
        const method = ((options && options.method) || "GET").toUpperCase();
        const attempts = method === "GET" ? 3 : 1;
        let res;
        for (let i = 0; ; i++) {
            try {
                res = await fetch(path, options);
                break;
            } catch (e) {
                if (e && e.name === "AbortError") throw e;
                if (i + 1 >= attempts) {
                    setOnline(false);
                    throw new Error("Can't reach the app. Is it still running?");
                }
                await sleep(500 * (i + 1) * (i + 1));
            }
        }
        setOnline(true);
        if (!res.ok) {
            const body = await res.json().catch(() => ({}));
            throw new Error(describeDetail(body.detail, res.status));
        }
        return res.json();
    }

    // --- Theme: "system" (default), "light" or "dark"; applied before the page is drawn ---
    const THEMES = ["system", "light", "dark"];
    const THEME_LABEL = { system: "Match the system", light: "Light", dark: "Dark" };

    function storedTheme() {
        try { const t = localStorage.getItem("sb.theme"); return THEMES.includes(t) ? t : "system"; } catch (e) { return "system"; }
    }

    function applyTheme(theme) {
        const root = document.documentElement;
        if (theme === "light" || theme === "dark") root.setAttribute("data-theme", theme);
        else root.removeAttribute("data-theme");
        root.setAttribute("data-theme-pref", theme);
    }

    applyTheme(storedTheme());

    function cycleTheme() {
        const next = THEMES[(THEMES.indexOf(storedTheme()) + 1) % THEMES.length];
        try { localStorage.setItem("sb.theme", next); } catch (e) { /* works for this page view only */ }
        applyTheme(next);
        document.querySelectorAll(".theme-btn").forEach((b) => { b.title = `Appearance: ${THEME_LABEL[next]} (click to change)`; });
        notify(`Appearance: ${THEME_LABEL[next]}`, { timeout: 1800 });
    }

    document.addEventListener("DOMContentLoaded", () => {
        document.querySelectorAll(".theme-btn").forEach((b) => {
            b.title = `Appearance: ${THEME_LABEL[storedTheme()]} (click to change)`;
            b.addEventListener("click", () => { cycleTheme(); b.blur(); });
        });
    });

    window.addEventListener("storage", (e) => { if (e.key === "sb.theme") applyTheme(storedTheme()); });

    // A model the user turned off under Tools → Models (the server marks <body> with it).
    const modelOff = (key) => document.body.classList.contains(`model-off-${key}`);

    // --- The header's "More features" menu (templates/_nav.html) ---------------------------
    document.addEventListener("DOMContentLoaded", () => {
        const button = document.getElementById("more-btn");
        const menu = document.getElementById("more-menu");
        if (!button || !menu) return;
        // Out of the header: it takes the page's light or dark colours, and nothing clips it.
        document.body.appendChild(menu);
        const items = () => [...menu.querySelectorAll(".menu-item")].filter((i) => i.offsetParent !== null);

        function close(refocus) {
            menu.hidden = true;
            button.setAttribute("aria-expanded", "false");
            if (refocus) button.focus();
        }

        function open() {
            menu.hidden = false;
            button.setAttribute("aria-expanded", "true");
            const at = button.getBoundingClientRect();
            menu.style.top = `${at.bottom + 2}px`;
            menu.style.left = `${Math.max(8, Math.min(at.left, document.documentElement.clientWidth - menu.offsetWidth - 8))}px`;
        }

        button.addEventListener("click", (e) => {
            if (!menu.hidden) { close(false); return; }
            open();
            if (e.detail === 0) items()[0].focus(); // opened from the keyboard
        });
        document.addEventListener("pointerdown", (e) => {
            if (!menu.hidden && !menu.contains(e.target) && !button.contains(e.target)) close(false);
        }, true);
        window.addEventListener("resize", () => close(false));

        // Capturing, so the page's own shortcuts don't act on keys meant for the menu.
        window.addEventListener("keydown", (e) => {
            if (menu.hidden) {
                if (e.target === button && (e.key === "Enter" || e.key === " ")) e.stopPropagation();
                else if (e.target === button && e.key === "ArrowDown") { e.preventDefault(); e.stopPropagation(); open(); items()[0].focus(); }
                return;
            }
            e.stopPropagation();
            const list = items();
            const i = list.indexOf(document.activeElement);
            const to = { ArrowDown: i + 1, ArrowUp: i < 0 ? -1 : i - 1, Home: 0, End: -1 }[e.key];
            if (to !== undefined) { e.preventDefault(); list.at(to % list.length).focus(); }
            else if (e.key === "Escape") { e.preventDefault(); close(true); }
            else if (e.key === "Tab") close(true); // on from the button
            else if (e.key === " " && i >= 0) { e.preventDefault(); list[i].click(); }
        }, true);
    });

    window.sb = { notify, apiJSON, describeDetail, onReconnect, cycleTheme, modelOff };
})();
