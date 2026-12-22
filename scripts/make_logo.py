"""Draws the Keepers logo and writes every copy of it the app uses.

The mark is a K: the stem is a stack of three photos (the archive), the arms are a
chevron looking back at it, and the middle photo is amber, the one you keep. Amber
is the app's Keep colour, so it stays the only colour in the mark.

The wordmark is the mark standing in for the K of "Keepers", followed by "eepers" in
Geist 600 (bundled in app/static/fonts). The mark is sized to Geist's capital height and
its strokes are matched to Geist 600's own K, so it reads as the first letter.

Writes:
  app/static/img/keepers.svg       the mark on its own, in charcoal, for light backgrounds
  app/static/img/keepers-icon.svg  the app icon: the mark on a dark rounded tile
  app/static/img/favicon.svg       a version drawn on a 16 px grid for browser tabs
  app/templates/_wordmark.html     the wordmark, in the text colour, for the header and setup
  app/templates/storage_gate.html  the same wordmark, between its wordmark markers
                                   (that page is served as plain HTML, so it can't include a partial)
  app/static/css/app.css           the rule that sizes and places the K, between its markers
  logo/keepers-app-icon.svg        the app icon, to use outside the app
  logo/keepers-header-on-dark.svg  the wordmark as in the header, its letters as outlines
  logo/keepers-header-on-light.svg the same in charcoal, for light backgrounds

Run with: python scripts/make_logo.py
"""
import math
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IMG = ROOT / "app" / "static" / "img"
TEMPLATES = ROOT / "app" / "templates"
CSS = ROOT / "app" / "static" / "css" / "app.css"
EXPORT = ROOT / "logo"

AMBER, CHARCOAL, WHITE = "#FABC02", "#2A2A2A", "#FFFFFF"

# On a 64 grid; the K runs from y 8 to 56. The stack's three photos are 10 wide and 12 tall,
# 6 apart, and the chevron's tip sits the same 6 from the stack, so the mark has one rhythm.
# Stroke widths are matched to Geist 600's capital K (stem 0.183, diagonals 0.167 of the
# capital height), then the stack is made one unit heavier and the chevron half a unit:
# the stack's gaps take ink away, so at header size a matched stem looks thinner than a solid one.
STACK_X, STACK_W, PHOTO_H, GAP = 6, 10, 12, 6
TOP, BOTTOM = 8, 56
CHEVRON_W = 8.5  # measured across the stroke
TIP_X = STACK_X + STACK_W + GAP  # outer tip of the chevron
MID_Y = (TOP + BOTTOM) / 2
INNER_TIP_X = TIP_X + CHEVRON_W * math.sqrt(2)  # the arms run at 45°
ARM_RUN = MID_Y - TOP
RIGHT_X = INNER_TIP_X + ARM_RUN  # where the arms end, flat at the top and bottom
CHEVRON = " ".join(f"{x:g},{y:g}" for x, y in [
    (TIP_X, MID_Y), (TIP_X + ARM_RUN, TOP), (round(RIGHT_X, 2), TOP),
    (round(INNER_TIP_X, 2), MID_Y), (round(RIGHT_X, 2), BOTTOM), (TIP_X + ARM_RUN, BOTTOM),
])
MARK_CENTRE_X = (STACK_X + RIGHT_X) / 2

# Geist's capital height as a share of the font size (measured), and the space the K leaves
# before the "e", as a share of the font size (Geist's own K-to-e spacing, by eye).
GEIST_CAP = 0.71
K_TO_E = 0.035
EM = 64 / (GEIST_CAP * 64 / (BOTTOM - TOP))  # one em of the wordmark in units of the 64 grid

# "eepers" in Geist 600 as outlines, with the header's kerning and letter spacing (-0.02em), on
# the 64 grid: starts at x 0, baseline at y 0. For the exported wordmark, which must look the
# same where Geist isn't installed. Made from app/static/fonts/geist-600.woff2 with fontTools;
# redo it if the font, the letter spacing or the mark's height changes.
EEPERS = (
    "M20.35 0.81Q14.94 0.81 10.95 -1.52Q6.96 -3.85 4.8 -8.11Q2.64 -12.37 2.64 -18.05Q2.64 -23.73 4.8 -27.95"
    "Q6.96 -32.18 10.92 -34.55Q14.87 -36.91 20.15 -36.91Q25.28 -36.91 29.17 -34.61Q33.06 -32.32 35.15 -27.99"
    "Q37.25 -23.66 37.25 -17.58V-15.62H11.63Q11.9 -10.88 14.23 -8.48Q16.56 -6.08 20.42 -6.08"
    "Q23.32 -6.08 25.25 -7.4Q27.18 -8.72 27.92 -11.09L36.78 -10.55Q35.29 -5.27 30.93 -2.23"
    "Q26.57 0.81 20.35 0.81ZM11.63 -21.43H28.33Q28.06 -25.83 25.83 -27.95Q23.59 -30.08 20.15 -30.08"
    "Q16.7 -30.08 14.43 -27.85Q12.17 -25.62 11.63 -21.43ZM58.28 0.81Q52.87 0.81 48.88 -1.52"
    "Q44.89 -3.85 42.73 -8.11Q40.56 -12.37 40.56 -18.05Q40.56 -23.73 42.73 -27.95Q44.89 -32.18 48.85 -34.55"
    "Q52.8 -36.91 58.07 -36.91Q63.21 -36.91 67.1 -34.61Q70.99 -32.32 73.08 -27.99Q75.18 -23.66 75.18 -17.58"
    "V-15.62H49.55Q49.83 -10.88 52.16 -8.48Q54.49 -6.08 58.34 -6.08Q61.25 -6.08 63.18 -7.4"
    "Q65.1 -8.72 65.85 -11.09L74.7 -10.55Q73.22 -5.27 68.86 -2.23Q64.5 0.81 58.28 0.81ZM49.55 -21.43H66.25"
    "Q65.98 -25.83 63.75 -27.95Q61.52 -30.08 58.07 -30.08Q54.63 -30.08 52.36 -27.85Q50.1 -25.62 49.55 -21.43Z"
    "M80.59 10.14V-36.1H88.9L89.1 -28.39L88.23 -28.8Q89.58 -32.79 92.65 -34.85Q95.73 -36.91 99.85 -36.91"
    "Q104.99 -36.91 108.41 -34.34Q111.82 -31.77 113.51 -27.52Q115.2 -23.26 115.2 -18.05"
    "Q115.2 -12.85 113.48 -8.59Q111.75 -4.33 108.34 -1.76Q104.92 0.81 99.79 0.81Q97.08 0.81 94.75 -0.14"
    "Q92.42 -1.08 90.76 -2.84Q89.1 -4.6 88.43 -6.96L89.24 -7.64V10.14ZM97.76 -6.22Q101.68 -6.22 103.94 -9.36"
    "Q106.21 -12.51 106.21 -18.05Q106.21 -23.59 103.94 -26.74Q101.68 -29.88 97.76 -29.88"
    "Q95.12 -29.88 93.23 -28.56Q91.34 -27.25 90.29 -24.61Q89.24 -21.97 89.24 -18.05Q89.24 -14.13 90.25 -11.49"
    "Q91.27 -8.86 93.19 -7.54Q95.12 -6.22 97.76 -6.22ZM136.16 0.81Q130.75 0.81 126.76 -1.52"
    "Q122.77 -3.85 120.61 -8.11Q118.45 -12.37 118.45 -18.05Q118.45 -23.73 120.61 -27.95"
    "Q122.77 -32.18 126.73 -34.55Q130.68 -36.91 135.95 -36.91Q141.09 -36.91 144.98 -34.61"
    "Q148.87 -32.32 150.96 -27.99Q153.06 -23.66 153.06 -17.58V-15.62H127.44Q127.71 -10.88 130.04 -8.48"
    "Q132.37 -6.08 136.23 -6.08Q139.13 -6.08 141.06 -7.4Q142.99 -8.72 143.73 -11.09L152.59 -10.55"
    "Q151.1 -5.27 146.74 -2.23Q142.38 0.81 136.16 0.81ZM127.44 -21.43H144.14Q143.86 -25.83 141.63 -27.95"
    "Q139.4 -30.08 135.95 -30.08Q132.51 -30.08 130.24 -27.85Q127.98 -25.62 127.44 -21.43ZM158.47 0V-36.1"
    "H166.58L166.92 -26.1L166.17 -26.23Q166.99 -31.44 169.25 -33.77Q171.52 -36.1 175.44 -36.1H178.75V-28.66"
    "H175.37Q172.6 -28.66 170.77 -27.85Q168.95 -27.04 168.03 -25.32Q167.12 -23.59 167.12 -20.82V0Z"
    "M196.73 0.81Q191.26 0.81 187.64 -0.74Q184.02 -2.3 182.13 -5.07Q180.24 -7.84 179.97 -11.36L188.82 -11.76"
    "Q189.3 -8.92 191.12 -7.37Q192.95 -5.81 196.8 -5.81Q199.84 -5.81 201.43 -6.79Q203.02 -7.77 203.02 -9.87"
    "Q203.02 -11.09 202.45 -11.9Q201.87 -12.71 200.21 -13.32Q198.56 -13.93 195.38 -14.54"
    "Q189.9 -15.48 186.79 -16.87Q183.68 -18.25 182.43 -20.35Q181.18 -22.45 181.18 -25.55"
    "Q181.18 -30.63 185.07 -33.77Q188.96 -36.91 196.46 -36.91Q201.67 -36.91 205.01 -35.26"
    "Q208.36 -33.6 210.08 -30.86Q211.81 -28.12 212.08 -24.74L203.29 -24.34Q203.22 -26.03 202.48 -27.38"
    "Q201.74 -28.73 200.25 -29.51Q198.76 -30.29 196.33 -30.29Q193.28 -30.29 191.7 -29.07"
    "Q190.11 -27.85 190.11 -25.83Q190.11 -24.41 190.75 -23.46Q191.39 -22.51 192.95 -21.94"
    "Q194.5 -21.36 197.21 -20.89Q202.75 -20.08 205.99 -18.66Q209.24 -17.24 210.63 -15.11"
    "Q212.01 -12.98 212.01 -10.01Q212.01 -4.8 207.85 -1.99Q203.7 0.81 196.73 0.81Z"
)
EEPERS_RIGHT, EEPERS_BOTTOM = 212.08, 10.14  # where the ink of the outlines ends


def mark(ink: str) -> str:
    """The mark's shapes on the 64 grid. `ink` colours the stack's outer photos and the chevron."""
    photos = []
    for i in range(3):
        y = TOP + i * (PHOTO_H + GAP)
        photos.append(f'<rect x="{STACK_X}" y="{y}" width="{STACK_W}" height="{PHOTO_H}" rx="0.8" fill="{AMBER if i == 1 else ink}"/>')
    return "".join(photos) + f'<polygon points="{CHEVRON}" fill="{ink}"/>'


def themed(svg_body: str, view_box: str) -> str:
    """An SVG whose ink is charcoal, or white when the system is in dark mode (for the tab bar)."""
    style = f"<style>.ink{{fill:{CHARCOAL}}}@media (prefers-color-scheme:dark){{.ink{{fill:{WHITE}}}}}</style>"
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{view_box}">{style}{svg_body}</svg>\n'


def logo() -> str:
    # Fixed charcoal: a file opened on its own has a light background whatever the system mode.
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" role="img" aria-label="Keepers">'
            f"{mark(CHARCOAL)}</svg>\n")


def icon() -> str:
    # The mark at two thirds on a charcoal tile with macOS-like corners, white instead of charcoal.
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" role="img" aria-label="Keepers">'
        f'<rect width="64" height="64" rx="14" fill="{CHARCOAL}"/>'
        f'<g transform="translate(32 32) scale(0.66) translate({-MARK_CENTRE_X:.2f} -32)">{mark(WHITE)}</g>'
        "</svg>\n"
    )


def favicon() -> str:
    # Redrawn on a 16 grid so the photos and gaps fall on whole pixels: photos 2×3, 2 apart,
    # a 2-thick chevron. Scaling the 64 drawing down instead blurs the gaps away.
    body = (
        '<rect x="2" y="2" width="2" height="3" class="ink"/>'
        f'<rect x="2" y="7" width="2" height="3" fill="{AMBER}"/>'
        '<rect x="2" y="12" width="2" height="3" class="ink"/>'
        '<polygon points="5.59,8.5 12.09,2 14.91,2 8.41,8.5 14.91,15 12.09,15" class="ink"/>'
    )
    return themed(body, "0 0 16 16")


def header_logo(ink: str) -> str:
    """The wordmark as one self-contained drawing, with 6 units of room on every side."""
    e_x = RIGHT_X + K_TO_E * EM
    width, height = e_x + EEPERS_RIGHT + STACK_X, BOTTOM + EEPERS_BOTTOM - TOP + 12
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 {TOP - 6} {width:.2f} {height:.2f}" role="img" aria-label="Keepers">'
        f'{mark(ink)}<path transform="translate({e_x:.2f} {BOTTOM})" d="{EEPERS}" fill="{ink}"/></svg>\n'
    )


def accent_follows_palette(svg_body: str) -> str:
    """In the page the amber photo takes the palette's amber (Tools → Colours), amber as fallback."""
    return svg_body.replace(f'fill="{AMBER}"', f'fill="{AMBER}" style="fill:var(--amber,{AMBER})"')


def wordmark() -> str:
    """The mark as the K, then "eepers": read as one word, "Keepers", by screen readers."""
    return (
        '<span class="wordmark" role="img" aria-label="Keepers">'
        f'<svg class="wordmark-k" viewBox="0 0 64 64" aria-hidden="true" focusable="false">{accent_follows_palette(mark("currentColor"))}</svg>'
        '<span aria-hidden="true">eepers</span></span>'
    )


def wordmark_css() -> str:
    """Sizes the K to Geist's capital height and sits it on the baseline, in em of the wordmark."""
    box = GEIST_CAP * 64 / (BOTTOM - TOP)  # the 64 box, so that the K inside it is one capital high
    em = lambda units: f"{units * box / 64:.4f}em"
    return (
        ".wordmark-k {\n"
        f"    width: {box:.4f}em;\n"
        f"    height: {box:.4f}em;\n"
        f"    vertical-align: -{em(64 - BOTTOM)};  /* the box's bottom margin hangs below the baseline */\n"
        f"    margin-left: -{em(STACK_X)};\n"
        f"    margin-right: calc({K_TO_E}em - {em(64 - RIGHT_X)});\n"
        "}"
    )


def write_between(path: Path, start: str, end: str, content: str) -> None:
    text = path.read_text()
    pattern = re.compile(re.escape(start) + ".*?" + re.escape(end), re.S)
    new_text, found = pattern.subn(lambda m: start + content + end, text)
    if not found:
        raise SystemExit(f"{path} has no {start!r} … {end!r} markers to write between")
    path.write_text(new_text)


IMG.mkdir(parents=True, exist_ok=True)
(IMG / "keepers.svg").write_text(logo())
(IMG / "keepers-icon.svg").write_text(icon())
(IMG / "favicon.svg").write_text(favicon())
EXPORT.mkdir(exist_ok=True)
(EXPORT / "keepers-app-icon.svg").write_text(icon())
(EXPORT / "keepers-header-on-dark.svg").write_text(header_logo(WHITE))
(EXPORT / "keepers-header-on-light.svg").write_text(header_logo(CHARCOAL))
(TEMPLATES / "_wordmark.html").write_text(
    "{# Written by scripts/make_logo.py: change the drawing there, not here. #}\n" + wordmark() + "\n"
)
write_between(TEMPLATES / "storage_gate.html",
              "<!-- wordmark: written by scripts/make_logo.py -->", "<!-- /wordmark -->", wordmark())
write_between(CSS, "/* wordmark-k: written by scripts/make_logo.py */\n", "\n/* /wordmark-k */", wordmark_css())
