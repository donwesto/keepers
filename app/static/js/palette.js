// Tools → Colours: the user's own four colours in place of charcoal, mustard, rust and cream.
// app.css mixes every shade of both themes from --charcoal, --amber, --rust and --cream, so
// setting those four on <html> recolours light and dark mode alike. Saved in the browser
// (localStorage "sb.palette", like the theme) and applied here, in <head>, before the page
// is drawn. The dialog is built on first use; any page can open it with sbPalette.open().

(function () {
    "use strict";

    const KEY = "sb.palette";
    const COLOURS = [
        { key: "charcoal", name: "Charcoal", fallback: "#2A2A2A",
          role: "Main colour: text in light mode, the top bar, dark-mode surfaces. Should be dark." },
        { key: "amber", name: "Mustard", fallback: "#FABC02",
          role: "Accent: focus and selection rings, Keep, good quality, buttons in dark mode." },
        { key: "rust", name: "Rust", fallback: "#B7410E",
          role: "Secondary: links in light mode, To delete, poor quality, warnings." },
        { key: "cream", name: "Cream white", fallback: "#F2F2EF",
          role: "Light canvas in light mode, text in dark mode. Should be light." },
    ];
    const DEFAULTS = Object.fromEntries(COLOURS.map((c) => [c.key, c.fallback]));
    const HEX = /^#[0-9a-f]{6}$/i;

    function stored() {
        try {
            const saved = JSON.parse(localStorage.getItem(KEY) || "{}");
            const out = {};
            COLOURS.forEach((c) => { if (HEX.test(saved[c.key] || "")) out[c.key] = saved[c.key].toUpperCase(); });
            return out;
        } catch (e) { return {}; }
    }

    // Only colours that differ from the defaults go on <html>; the rest come from app.css.
    function apply(palette) {
        const root = document.documentElement;
        COLOURS.forEach((c) => {
            const v = palette[c.key];
            if (v && v.toUpperCase() !== c.fallback) root.style.setProperty(`--${c.key}`, v);
            else root.style.removeProperty(`--${c.key}`);
        });
    }

    function save(palette) {
        const changed = {};
        COLOURS.forEach((c) => { if (palette[c.key] && palette[c.key].toUpperCase() !== c.fallback) changed[c.key] = palette[c.key].toUpperCase(); });
        try {
            if (Object.keys(changed).length) localStorage.setItem(KEY, JSON.stringify(changed));
            else localStorage.removeItem(KEY);
        } catch (e) { /* works for this page view only */ }
    }

    apply(stored());
    window.addEventListener("storage", (e) => { if (e.key === KEY) apply(stored()); });

    // --- Contrast (WCAG relative luminance) ------------------------------------------------
    const rgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
    const mixHex = (a, b, wa) => "#" + rgb(a).map((v, i) => Math.round(v * wa + rgb(b)[i] * (1 - wa)).toString(16).padStart(2, "0")).join("");
    function luminance(hex) {
        const [r, g, b] = rgb(hex).map((v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; });
        return 0.2126 * r + 0.7152 * g + 0.0722 * b;
    }
    function contrast(a, b) {
        const [x, y] = [luminance(a), luminance(b)].sort((p, q) => q - p);
        return (x + 0.05) / (y + 0.05);
    }

    // Combinations that would be hard to read or see, as plain sentences. Text needs 4.5:1,
    // marks and buttons 3:1 (WCAG); mustard only has to stand out from white in light mode.
    function problems(p) {
        const darkBg = mixHex(p.charcoal, "#000000", 0.62);   // --bg in dark mode
        const topbar = mixHex(p.charcoal, p.cream, 0.95);    // the top bar's surface
        const rustTint = mixHex(p.rust, "#FFFFFF", 0.5);      // rust as text in dark mode
        return [
            [contrast(p.charcoal, p.cream) < 4.5, "Text is hard to read in light mode: Charcoal and Cream white are too close."],
            [contrast(p.cream, darkBg) < 4.5, "Text is hard to read in dark mode: Cream white and Charcoal are too close."],
            [contrast(p.rust, "#FFFFFF") < 4.5, "Rust links and warnings are hard to read on white in light mode. A darker Rust helps."],
            [contrast(rustTint, darkBg) < 4.5, "Rust text is hard to read in dark mode."],
            [contrast(p.amber, "#FFFFFF") < 1.5, "Mustard marks and focus rings barely show on white in light mode. A deeper Mustard helps."],
            [contrast(p.amber, darkBg) < 3, "Mustard buttons and accents are hard to see in dark mode. A lighter Mustard helps."],
            [contrast(p.amber, topbar) < 3, "Mustard is hard to see in the top bar."],
        ].filter(([bad]) => bad).map(([, text]) => text);
    }

    // --- HSV, for the wheel ------------------------------------------------------------------
    function toHsv(hex) {
        const [r, g, b] = rgb(hex).map((v) => v / 255);
        const max = Math.max(r, g, b), d = max - Math.min(r, g, b);
        let h = 0;
        if (d) h = max === r ? ((g - b) / d) % 6 : max === g ? (b - r) / d + 2 : (r - g) / d + 4;
        return { h: (h * 60 + 360) % 360, s: max ? d / max : 0, v: max };
    }
    function toHex({ h, s, v }) {
        const f = (n) => { const k = (n + h / 60) % 6; return v - v * s * Math.max(0, Math.min(k, 4 - k, 1)); };
        return "#" + [5, 3, 1].map((n) => Math.round(f(n) * 255).toString(16).padStart(2, "0")).join("").toUpperCase();
    }
    const clamp = (x, lo, hi) => Math.min(hi, Math.max(lo, x));

    // Harmony rules as in a colour wheel tool: mustard is the base, the other three keep their
    // own saturation and brightness but sit at these hue offsets from it.
    const HARMONIES = {
        free:          { name: "Free: each colour on its own" },
        analogous:     { name: "Analogous", offsets: { rust: -30, charcoal: 0, cream: 0 } },
        complementary: { name: "Complementary", offsets: { rust: 180, charcoal: 180, cream: 0 } },
        split:         { name: "Split complementary", offsets: { rust: 150, charcoal: 210, cream: 0 } },
        triad:         { name: "Triad", offsets: { rust: 120, charcoal: 240, cream: 0 } },
        square:        { name: "Square", offsets: { rust: 90, charcoal: 180, cream: 270 } },
    };

    // --- Dialog ----------------------------------------------------------------------------
    const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
    let backdrop = null;
    let draft = null;     // the colours shown in the dialog, applied to the page as a preview
    let before = null;    // what was saved when the dialog opened, for Cancel
    let active = "amber"; // the colour the wheel and the brightness slider work on
    let harmony = "free";
    const $p = (sel) => backdrop.querySelector(sel);

    function build() {
        backdrop = document.createElement("div");
        backdrop.id = "palette-modal-backdrop";
        backdrop.className = "modal-backdrop";
        backdrop.hidden = true;
        backdrop.innerHTML = `
            <div class="modal palette-modal" role="dialog" aria-modal="true" aria-labelledby="palette-modal-title">
                <h2 id="palette-modal-title">Colours</h2>
                <p class="modal-lede">Swap the four colours of the app for your own. Drag a colour&rsquo;s point on the wheel, or type its hex code. Every other shade is mixed from these four, in light and in dark mode, so the page changes as you pick.</p>
                <div class="palette-editor">
                    <div class="palette-wheel-col">
                        <div class="palette-wheel" id="palette-wheel">
                            <div class="palette-wheel-shade"></div>
                            <svg class="palette-wheel-lines" viewBox="0 0 100 100" aria-hidden="true"></svg>
                            ${COLOURS.map((c) => `<button type="button" class="palette-marker" data-marker="${c.key}"
                                aria-label="${esc(c.name)} on the wheel: arrow keys turn the hue (left, right) and change the saturation (up, down)"></button>`).join("")}
                        </div>
                        <label class="palette-field">
                            <span>Brightness of <b id="palette-active-name"></b></span>
                            <input type="range" id="palette-value" min="0" max="100" step="1">
                        </label>
                        <label class="palette-field">
                            <span>Harmony</span>
                            <select id="palette-harmony" aria-label="Harmony" title="Turn the other colours with Mustard by a colour-wheel rule; each keeps its own saturation and brightness">${Object.entries(HARMONIES).map(([k, h]) => `<option value="${k}">${esc(h.name)}</option>`).join("")}</select>
                        </label>
                    </div>
                    <div class="palette-rows">${COLOURS.map((c) => `
                        <div class="palette-row" data-row="${c.key}">
                            <button type="button" class="palette-swatch" data-select="${c.key}" aria-label="Work on ${esc(c.name)} with the wheel"></button>
                            <div class="palette-row-body">
                                <label class="palette-row-name" for="palette-hex-${c.key}">${esc(c.name)}</label>
                                <span class="palette-row-role">${esc(c.role)}</span>
                            </div>
                            <div class="palette-row-edit">
                                <input type="text" class="palette-hex" id="palette-hex-${c.key}" data-colour="${c.key}" maxlength="7" spellcheck="false" autocomplete="off">
                                <button type="button" class="btn btn-small btn-quiet palette-default" data-default="${c.key}" title="Back to ${esc(c.fallback)}">Default</button>
                            </div>
                        </div>`).join("")}
                    </div>
                </div>
                <div class="palette-previews">
                    <div class="palette-preview" data-preview="light"></div>
                    <div class="palette-preview" data-preview="dark"></div>
                </div>
                <ul class="palette-warning" id="palette-warning" role="status" hidden></ul>
                <div class="modal-actions">
                    <button type="button" class="btn btn-quiet" id="palette-reset">Reset all to the original colours</button>
                    <span class="palette-spacer"></span>
                    <button type="button" class="btn" id="palette-cancel">Cancel</button>
                    <button type="button" class="btn btn-primary" id="palette-done">Save</button>
                </div>
            </div>`;
        document.body.appendChild(backdrop);

        backdrop.addEventListener("click", (e) => {
            if (e.target === backdrop) { cancel(); return; }
            const def = e.target.closest("[data-default]");
            if (def) { setColour(def.dataset.default, DEFAULTS[def.dataset.default]); return; }
            const pick = e.target.closest("[data-select]");
            if (pick) { active = pick.dataset.select; render(); }
        });
        backdrop.addEventListener("focusin", (e) => {
            const key = e.target.dataset.colour || e.target.dataset.marker;
            if (key && key !== active) { active = key; render(e.target); }
        });
        backdrop.addEventListener("input", (e) => {
            if (!e.target.classList.contains("palette-hex")) return;
            let v = e.target.value.trim();
            if (!v.startsWith("#")) v = "#" + v;
            if (!HEX.test(v)) { e.target.classList.add("is-invalid"); return; }
            e.target.classList.remove("is-invalid");
            setColour(e.target.dataset.colour, v, e.target);
        });
        backdrop.addEventListener("focusout", (e) => {
            if (e.target.classList.contains("palette-hex")) { e.target.classList.remove("is-invalid"); render(); }
        });
        $p("#palette-value").addEventListener("input", (e) => {
            const hsv = toHsv(draft[active]);
            setColour(active, toHex({ ...hsv, v: e.target.value / 100 }), e.target);
        });
        $p("#palette-harmony").addEventListener("change", (e) => {
            harmony = e.target.value;
            moveHue(active, toHsv(draft[active]).h);   // line the others up with the rule now
        });
        $p("#palette-reset").addEventListener("click", () => { draft = { ...DEFAULTS }; harmony = "free"; apply(draft); render(); });
        $p("#palette-cancel").addEventListener("click", cancel);
        $p("#palette-done").addEventListener("click", done);
        wireWheel();
    }

    // Set one colour. With a harmony rule, a new hue for it turns the others with it.
    function setColour(key, hex, source) {
        hex = hex.toUpperCase();
        const turned = harmony !== "free" && Math.round(toHsv(hex).h) !== Math.round(toHsv(draft[key]).h);
        draft[key] = hex;
        if (turned) moveHue(key, toHsv(hex).h, source);
        else { apply(draft); render(source); }
    }

    function moveHue(key, hue, source) {
        const offsets = HARMONIES[harmony].offsets;
        if (offsets) {
            const base = hue - (key === "amber" ? 0 : offsets[key]);
            COLOURS.forEach((c) => {
                if (c.key === key) return;
                const hsv = toHsv(draft[c.key]);
                draft[c.key] = toHex({ ...hsv, h: (base + (c.key === "amber" ? 0 : offsets[c.key]) + 720) % 360 });
            });
        }
        apply(draft);
        render(source);
    }

    // --- The wheel: hue around, saturation outwards, brightness on the slider -----------------
    function wireWheel() {
        const wheel = $p("#palette-wheel");
        let dragging = null;
        const pointAt = (e) => {
            const r = wheel.getBoundingClientRect();
            const dx = e.clientX - (r.left + r.width / 2), dy = e.clientY - (r.top + r.height / 2);
            return { h: (Math.atan2(dx, -dy) * 180 / Math.PI + 360) % 360, s: clamp(Math.hypot(dx, dy) / (r.width / 2), 0, 1) };
        };
        const moveTo = (key, e) => {
            const { h, s } = pointAt(e);
            const v = toHsv(draft[key]).v;
            setColour(key, toHex({ h, s, v: v < 0.02 && s > 0 ? 0.02 : v }));
        };
        wheel.addEventListener("pointerdown", (e) => {
            const marker = e.target.closest("[data-marker]");
            dragging = marker ? marker.dataset.marker : active;
            active = dragging;
            wheel.setPointerCapture(e.pointerId);
            e.preventDefault();
            $p(`[data-marker="${dragging}"]`).focus();
            if (!marker) moveTo(dragging, e); else render();
        });
        wheel.addEventListener("pointermove", (e) => { if (dragging) moveTo(dragging, e); });
        const stop = () => { dragging = null; };
        wheel.addEventListener("pointerup", stop);
        wheel.addEventListener("pointercancel", stop);
    }

    // Arrow keys on a marker: left/right turn the hue, up/down change the saturation (Shift: more).
    function markerKey(e) {
        const key = e.target.dataset && e.target.dataset.marker;
        const step = { ArrowLeft: [-3, 0], ArrowRight: [3, 0], ArrowUp: [0, 0.03], ArrowDown: [0, -0.03] }[e.key];
        if (!key || !step) return;
        e.preventDefault();
        const hsv = toHsv(draft[key]), more = e.shiftKey ? 5 : 1;
        setColour(key, toHex({ h: (hsv.h + step[0] * more + 360) % 360, s: clamp(hsv.s + step[1] * more, 0, 1), v: hsv.v }), e.target);
    }

    function renderWheel() {
        const v = toHsv(draft[active]).v;
        $p(".palette-wheel-shade").style.opacity = String(1 - v);
        const lines = [];
        COLOURS.forEach((c) => {
            const { h, s } = toHsv(draft[c.key]);
            const x = 50 + 50 * s * Math.sin(h * Math.PI / 180), y = 50 - 50 * s * Math.cos(h * Math.PI / 180);
            const m = $p(`[data-marker="${c.key}"]`);
            m.style.left = `${x}%`;
            m.style.top = `${y}%`;
            m.style.background = draft[c.key];
            m.classList.toggle("is-active", c.key === active);
            lines.push(`<line x1="50" y1="50" x2="${x.toFixed(2)}" y2="${y.toFixed(2)}"${c.key === active ? ' class="is-active"' : ""}/>`);
        });
        $p(".palette-wheel-lines").innerHTML = lines.join("");
        $p("#palette-value").value = Math.round(v * 100);
        $p("#palette-value").style.setProperty("--track", `linear-gradient(to right, #000, ${toHex({ ...toHsv(draft[active]), v: 1 })})`);
        $p("#palette-active-name").textContent = COLOURS.find((c) => c.key === active).name;
        $p("#palette-harmony").value = harmony;
    }

    function render(skip) {
        backdrop.querySelectorAll(".palette-hex").forEach((el) => { if (el !== skip) el.value = draft[el.dataset.colour]; });
        backdrop.querySelectorAll("[data-default]").forEach((el) => { el.hidden = draft[el.dataset.default] === DEFAULTS[el.dataset.default]; });
        backdrop.querySelectorAll("[data-select]").forEach((el) => { el.style.background = draft[el.dataset.select]; });
        backdrop.querySelectorAll("[data-row]").forEach((el) => el.classList.toggle("is-active", el.dataset.row === active));
        renderWheel();

        const p = draft;
        const darkBg = mixHex(p.charcoal, "#000000", 0.62);
        const bar = mixHex(p.charcoal, p.cream, 0.95);
        backdrop.querySelector('[data-preview="light"]').innerHTML = `
            <div class="palette-preview-bar" style="background:${bar};color:#fff">Light mode <span style="color:${p.amber}">&#9632;</span></div>
            <div class="palette-preview-body" style="background:${p.cream};color:${p.charcoal}">
                <span>Text and <u style="color:${p.rust}">a link</u></span>
                <span class="palette-preview-tags"><i style="background:${p.amber}"></i>Keep <i style="background:${p.rust}"></i>To delete</span>
                <b style="background:${p.charcoal};color:#fff">Button</b>
            </div>`;
        backdrop.querySelector('[data-preview="dark"]').innerHTML = `
            <div class="palette-preview-bar" style="background:${bar};color:#fff">Dark mode <span style="color:${p.amber}">&#9632;</span></div>
            <div class="palette-preview-body" style="background:${darkBg};color:${p.cream}">
                <span>Text and <u style="color:${p.amber}">a link</u></span>
                <span class="palette-preview-tags"><i style="background:${p.amber}"></i>Keep <i style="background:${p.rust}"></i>To delete</span>
                <b style="background:${p.amber};color:${p.charcoal}">Button</b>
            </div>`;
        const issues = problems(p);
        const warn = $p("#palette-warning");
        warn.hidden = !issues.length;
        warn.innerHTML = issues.map((t) => `<li>${esc(t)}</li>`).join("");
    }

    function onKey(e) {
        if (!backdrop || backdrop.hidden) return;
        // While the dialog is open the page's own shortcuts stay quiet.
        e.stopImmediatePropagation();
        if (e.key === "Escape") { e.preventDefault(); cancel(); }
        else if (e.key === "Enter" && e.target.matches(".palette-hex")) { e.preventDefault(); e.target.blur(); }
        else markerKey(e);
    }
    window.addEventListener("keydown", onKey, true);

    function open() {
        if (!backdrop) build();
        before = stored();
        draft = { ...DEFAULTS, ...before };
        active = "amber";
        harmony = "free";
        render();
        backdrop.hidden = false;
        $p('[data-marker="amber"]').focus();
    }

    function close() { backdrop.hidden = true; }
    function cancel() { apply(before); close(); }
    function done() {
        save(draft);
        apply(stored());
        close();
        if (window.sb && sb.notify) sb.notify(Object.keys(stored()).length ? "Your colours are saved" : "Back to the original colours", { timeout: 1800 });
    }

    document.addEventListener("click", (e) => {
        const opener = e.target.closest("[data-open-palette]");
        if (!opener) return;
        e.preventDefault();
        opener.blur();
        open();
    });

    window.sbPalette = { open, isOpen: () => !!backdrop && !backdrop.hidden };
})();
