"""The open Tools menu dims the page and nothing behind it can be used."""

from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"


def test_tools_menu_has_a_dimming_layer_below_it():
    html = (APP / "templates" / "index.html").read_text()
    css = (APP / "static" / "css" / "app.css").read_text()
    assert 'id="tools-backdrop" class="tools-backdrop" hidden' in html
    # The layer sits under the menu (80); the right-click menu gets none.
    assert ".tools-backdrop { position: fixed; inset: 0; z-index: 79; background: var(--scrim); }" in css
    assert html.count('class="tools-backdrop"') == 1


def test_open_tools_menu_blocks_the_page_and_its_shortcuts():
    js = (APP / "static" / "js" / "app.js").read_text()
    set_menu = js.split("function setToolsMenu(open) {")[1].split("\n}")[0]
    assert 'qs("tools-backdrop").hidden = !open' in set_menu
    assert "el.inert = open" in set_menu
    on_key = js.split("function onKeyDown(e) {")[1]
    # The guard comes before every shortcut, and Esc still closes the menu.
    guard = on_key.index('if (!qs("tools-menu").hidden) {')
    assert guard < on_key.index('e.key === "ContextMenu"')
    assert 'if (e.key === "Escape") setToolsMenu(false);' in on_key[guard:guard + 200]
