"""The left pane's width can be set by dragging its edge."""

from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"


def test_the_edge_is_a_focusable_separator():
    html = (APP / "templates" / "index.html").read_text()
    handle = html.split('id="side-resize"')[1].split("</div>")[0]
    assert 'role="separator"' in handle and 'aria-orientation="vertical"' in handle
    assert 'tabindex="0"' in handle


def test_width_is_limited_and_goes_away_with_the_pane():
    css = (APP / "static" / "css" / "app.css").read_text()
    assert "clamp(200px, var(--sidebar-w), max(200px, min(500px, 100vw - var(--info-w) - 360px)))" in css
    assert ".app.sidebar-collapsed { --side-col: 0px; }" in css
    assert ".app.sidebar-collapsed .sidebar, .app.sidebar-collapsed .side-resize { display: none; }" in css
    narrow = css.split("@media (max-width: 900px) {")[1]
    assert ".side-resize { display: none; }" in narrow


def test_width_is_remembered_reset_and_keyboard_keeps_to_itself():
    js = (APP / "static" / "js" / "app.js").read_text()
    bind = js.split("function bindSidebarResize() {")[1].split("\n}")[0]
    assert 'savePref("sidebarWidth", width)' in bind
    assert '"dblclick"' in bind and 'savePref("sidebarWidth", null)' in bind
    assert "e.stopPropagation()" in bind
    assert 'setSidebarWidth(loadPref("sidebarWidth", null));' in js
