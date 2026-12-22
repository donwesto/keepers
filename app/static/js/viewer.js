// The viewer: a full-window slide show of what the library shows (or of the selected
// photos), and Export, which copies the same photos into a new folder.
// app.js opens it with sbViewer.open(loadList, { startId, shuffle }); loadList returns the
// whole list at once ({ photos: [{ id, filename, is_video, url }] }), not a page of it.

(function () {
    "use strict";

    const $ = (id) => document.getElementById(id);
    const root = $("viewer");
    const video = $("viewer-video");
    let img = $("viewer-img"); // replaced by the next picture once that is loaded

    const SECONDS = "sb.viewerSeconds";
    // The slider's stops: 1 to 5 seconds in tenths, then in fives up to 30.
    const STOPS = [...Array.from({ length: 41 }, (_, i) => (10 + i) / 10), 10, 15, 20, 25, 30];
    const FADE_AFTER = 2500; // ms without moving the mouse or pressing a key
    const SKIP_AFTER = 1500; // ms the "can't be shown" message stays
    const LOAD_LIMIT = 30; // seconds a file may take to load before it is skipped ...
    const STALL_LIMIT = 10; // ... and a video may stand still

    let photos = [];
    let order = []; // positions in `photos`, in playing order
    let at = 0;
    let playing = false;
    let shuffled = false;
    let seconds = 2.5;
    let kind = "loading"; // what is on screen: loading | photo | video | failed
    let turn = 0; // goes up with every photo shown: answers for an earlier one are ignored
    let shownAt = 0;
    let failures = 0; // in a row
    let stalled = 0;
    let lastTime = 0;
    let timer = null;
    let fadeTimer = null;
    let watch = null;
    let preloaded = null;

    try {
        const stored = Number(localStorage.getItem(SECONDS));
        if (stored >= 1 && stored <= 30) seconds = STOPS[nearestStop(stored)];
    } catch (e) { /* storage blocked: the default */ }

    const isOpen = () => !root.hidden;
    const current = () => photos[order[at]];

    function message(text) {
        $("viewer-message").textContent = text;
        $("viewer-message").hidden = !text;
    }

    // --- What is on screen ---

    function releaseVideo() {
        video.onloadedmetadata = video.onended = video.onerror = null;
        video.pause();
        video.removeAttribute("src");
        video.load(); // let go of the file
        video.hidden = true;
    }

    function showAt(position) {
        const mine = ++turn;
        const isCurrent = () => mine === turn;
        clearTimeout(timer);
        at = (position + order.length) % order.length;
        kind = "loading";
        stalled = 0;
        video.pause();
        $("viewer-position").textContent = `${(at + 1).toLocaleString()} / ${order.length.toLocaleString()}`;
        const photo = current();
        if (!photo.url) { failed(); return; }
        if (photo.is_video) {
            video.muted = false;
            lastTime = 0;
            video.onloadedmetadata = () => {
                if (!isCurrent()) return;
                if (!video.videoWidth) { failed(); return; } // only its sound can be played
                kind = "video";
                stalled = 0;
                img.hidden = true;
                video.hidden = false;
                message("");
                if (playing) playVideo();
                preloadNext();
            };
            video.onended = () => { if (isCurrent()) step(1); };
            video.onerror = () => { if (isCurrent()) failed(); };
            video.src = photo.url;
            return;
        }
        // The photo before stays until this one is loaded.
        const next = new Image();
        next.id = "viewer-img";
        next.className = "viewer-media";
        next.alt = photo.filename;
        next.onload = () => {
            if (!isCurrent()) return;
            img.replaceWith(next);
            img = next;
            releaseVideo();
            message("");
            kind = "photo";
            failures = 0;
            shownAt = Date.now();
            schedule();
            preloadNext();
        };
        next.onerror = () => { if (isCurrent()) failed(); };
        next.src = photo.url;
    }

    function step(by) { if (order.length) showAt(at + by); }

    function failed() {
        if (kind === "failed") return;
        kind = "failed";
        failures += 1;
        releaseVideo();
        img.hidden = true;
        message(`${current().filename} can't be shown here.`);
        if (failures >= order.length) { // all of them: don't go round in circles
            setPlaying(false);
            failures = 0;
        }
        schedule();
    }

    // Sets when the show goes on by itself; also after the slider moved.
    function schedule() {
        clearTimeout(timer);
        if (!playing) return;
        if (kind === "photo") timer = setTimeout(() => step(1), Math.max(0, seconds * 1000 - (Date.now() - shownAt)));
        else if (kind === "failed") timer = setTimeout(() => step(1), SKIP_AFTER);
    }

    async function playVideo() {
        const mine = turn;
        try {
            await video.play();
        } catch (e) {
            if (mine !== turn || e.name !== "NotAllowedError") return; // a broken file reports itself (onerror)
            if (video.muted) { failed(); return; }
            video.muted = true; // the browser allows sound only after a click on the page
            playVideo();
        }
    }

    // A file that neither loads nor fails, or a video that stands still, must not stop the show.
    function checkStall() {
        if (!playing || document.hidden || !order.length) return;
        if (kind === "video" && video.currentTime !== lastTime) {
            lastTime = video.currentTime;
            stalled = 0;
            failures = 0;
        } else if (kind === "loading" || kind === "video") {
            stalled += 1;
            if (stalled >= (kind === "video" ? STALL_LIMIT : LOAD_LIMIT)) failed();
        }
    }

    function preloadNext() {
        const next = photos[order[(at + 1) % order.length]];
        preloaded = null;
        if (!next.url || next.is_video) return;
        preloaded = new Image();
        preloaded.src = next.url;
    }

    // --- Controls ---

    function setPlaying(on) {
        playing = on;
        root.classList.toggle("playing", on);
        $("viewer-play").setAttribute("aria-label", on ? "Pause" : "Play");
        shownAt = Date.now(); // after a pause the photo gets its full time
        stalled = 0;
        if (kind === "video") { if (on) playVideo(); else video.pause(); }
        schedule();
        wake();
    }

    function mix(list) {
        for (let i = list.length - 1; i > 0; i--) {
            const j = Math.floor(Math.random() * (i + 1));
            [list[i], list[j]] = [list[j], list[i]];
        }
        return list;
    }

    // With `first`, that photo comes first (shuffled) or is where the show stands (in order).
    function arrange(first) {
        order = photos.map((_, i) => i);
        if (shuffled) order = first === null ? mix(order) : [first, ...mix(order.filter((i) => i !== first))];
        at = shuffled || first === null ? 0 : first;
        $("viewer-shuffle").setAttribute("aria-pressed", String(shuffled));
    }

    function toggleShuffle() {
        if (!order.length) return;
        shuffled = !shuffled;
        arrange(order[at]);
        $("viewer-position").textContent = `${(at + 1).toLocaleString()} / ${order.length.toLocaleString()}`;
        preloadNext();
    }

    function nearestStop(value) {
        return STOPS.reduce((best, stop, i) => (Math.abs(stop - value) < Math.abs(STOPS[best] - value) ? i : best), 0);
    }

    function showSeconds() {
        const text = `${seconds < 5 ? seconds.toFixed(1) : seconds} s`;
        $("viewer-seconds-text").textContent = text;
        $("viewer-seconds").setAttribute("aria-valuetext", text); // the slider counts stops, not seconds
    }

    function setSeconds(value) {
        seconds = value;
        showSeconds();
        try { localStorage.setItem(SECONDS, String(seconds)); } catch (e) { /* this page view only */ }
        schedule();
    }

    // The whole page goes fullscreen, not only the viewer: messages stay visible.
    function toggleFullscreen() {
        const done = document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen();
        done.catch(() => sb.notify("The browser didn't allow fullscreen.", { error: true }));
    }

    function wake() {
        root.classList.remove("idle");
        clearTimeout(fadeTimer);
        if (playing) fadeTimer = setTimeout(() => root.classList.add("idle"), FADE_AFTER);
    }

    // --- Open and close ---

    async function open(loadList, { startId = null, shuffle = false } = {}) {
        if (isOpen()) return;
        const mine = ++turn;
        photos = [];
        order = [];
        kind = "loading";
        failures = 0;
        shuffled = shuffle;
        $("viewer-shuffle").setAttribute("aria-pressed", String(shuffled));
        $("viewer-position").textContent = "";
        img.hidden = true;
        message("Loading…");
        root.hidden = false;
        $("app").inert = true; // keeps Tab in the viewer
        root.focus();
        watch = setInterval(checkStall, 1000);
        setPlaying(true);
        renderExport();
        try {
            const list = (await loadList()).photos;
            if (mine !== turn || !isOpen()) return; // closed meanwhile
            if (!list.length) {
                close();
                sb.notify("Nothing to play here. Photos marked for deletion are left out.");
                return;
            }
            photos = list;
            const start = photos.findIndex((p) => p.id === startId);
            arrange(start === -1 ? null : start);
            renderExport();
            showAt(at);
        } catch (e) {
            if (mine !== turn) return;
            close();
            sb.notify(e.message, { error: true });
        }
    }

    function close() {
        turn += 1;
        clearTimeout(timer);
        clearInterval(watch);
        setPlaying(false);
        releaseVideo();
        img.hidden = true;
        img.removeAttribute("src");
        preloaded = null;
        photos = [];
        order = [];
        if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
        root.hidden = true;
        $("app").inert = false;
    }

    // --- Export: copies of these photos in a new folder ---

    let exporting = null; // null | "choosing" | the server's status while it copies

    function renderExport() {
        const copying = exporting && exporting !== "choosing";
        const text = !exporting ? "" : copying
            ? `Copying ${(exporting.copied + exporting.failed_count).toLocaleString()} of ${exporting.total.toLocaleString()}…`
            : "Choose a place in the Finder…";
        const button = $("viewer-export");
        button.textContent = copying ? "Stop export" : "Export…";
        button.disabled = exporting === "choosing" || (!exporting && !photos.length);
        $("viewer-export-status").textContent = text;
        if (exporting) $("export-status").textContent = copying ? `Export: ${text}` : text;
    }

    function exportResult(s) {
        const parts = [];
        if (s.message) parts.push(s.message);
        if (s.state === "CANCELLED") parts.push("Export stopped.");
        parts.push(s.folder ? `Copied ${s.copied.toLocaleString()} of ${s.total.toLocaleString()} files to ${s.folder}.` : "Nothing was copied.");
        if (s.failed_count) {
            const more = s.failed_count - s.failed.length;
            parts.push(`${s.failed_count.toLocaleString()} couldn't be copied: ${s.failed.map((f) => `${f.filename} (${f.error})`).join(", ")}${more ? ` and ${more.toLocaleString()} more` : ""}.`);
        }
        return parts.join(" ");
    }

    // Goes on when the viewer is closed: the left pane shows the progress and the result.
    async function followExport(status) {
        try {
            while (status.state === "RUNNING") {
                exporting = status;
                renderExport();
                await new Promise((r) => setTimeout(r, 500));
                status = await sb.apiJSON("/api/photos/export/status");
            }
            const text = exportResult(status);
            $("export-status").textContent = text;
            sb.notify(text, { error: status.state === "ERROR" || status.failed_count > 0 });
        } finally {
            exporting = null;
            renderExport();
        }
    }

    async function exportPhotos() {
        const send = (path, body) => sb.apiJSON(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
        try {
            if (exporting) { await send("/api/photos/export/cancel", {}); return; }
            setPlaying(false);
            if (document.fullscreenElement) await document.exitFullscreen(); // the Finder dialog opens on the desktop
            exporting = "choosing";
            renderExport();
            const status = await send("/api/photos/export", { photo_ids: photos.map((p) => p.id) });
            if (status.state === "CANCELLED") { exporting = null; $("export-status").textContent = ""; renderExport(); return; }
            await followExport(status);
        } catch (e) {
            exporting = null;
            $("export-status").textContent = "";
            renderExport();
            sb.notify(e.message, { error: true });
        }
    }

    // --- Mouse and keys ---

    const actions = {
        "viewer-prev": () => step(-1),
        "viewer-next": () => step(1),
        "viewer-play": () => setPlaying(!playing),
        "viewer-shuffle": toggleShuffle,
        "viewer-fullscreen": toggleFullscreen,
        "viewer-close": close,
        "viewer-export": exportPhotos,
    };
    $("viewer-bar").addEventListener("click", (e) => {
        const button = e.target.closest("button");
        if (!button) return;
        if (e.detail) button.blur(); // clicked with the mouse: Space stays play / pause
        actions[button.id]();
    });

    const slider = $("viewer-seconds");
    slider.value = nearestStop(seconds);
    showSeconds();
    slider.addEventListener("input", () => { setSeconds(STOPS[Number(slider.value)]); wake(); });
    slider.addEventListener("pointerup", () => slider.blur()); // hand the arrow keys back

    let mouse = "";
    root.addEventListener("mousemove", (e) => {
        const now = `${e.screenX},${e.screenY}`;
        if (now !== mouse) wake(); // browsers also report a mouse that didn't move
        mouse = now;
    });
    root.addEventListener("pointerdown", wake);
    root.addEventListener("contextmenu", (e) => e.preventDefault());

    // Capturing: while the viewer is open no key reaches the page underneath.
    window.addEventListener("keydown", (e) => {
        if (!isOpen()) return;
        e.stopPropagation();
        wake();
        if (e.metaKey || e.ctrlKey || e.altKey) return;
        const focused = root.contains(document.activeElement) ? document.activeElement : root;
        if (e.key === "Escape") {
            e.preventDefault();
            if (document.fullscreenElement) toggleFullscreen(); else close();
        } else if (focused.tagName === "BUTTON" && (e.key === " " || e.key === "Enter")) {
            return; // presses that button
        } else if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
            if (focused === slider) return;
            e.preventDefault();
            step(e.key === "ArrowLeft" ? -1 : 1);
        } else if (sb.keys.is("viewer.play", e)) {
            e.preventDefault();
            if (!e.repeat) setPlaying(!playing);
        } else if (sb.keys.is("viewer.fullscreen", e)) {
            e.preventDefault();
            if (!e.repeat) toggleFullscreen();
        }
    }, true);

    window.sbViewer = { open, close, isOpen };

    // After a reload: follow an export that is still running.
    sb.apiJSON("/api/photos/export/status").then((s) => { if (s.state === "RUNNING") return followExport(s); }).catch(() => {});
})();
