#!/usr/bin/env python3
"""Build word-clock front plate variants from the Wordclock Stencil Mono SVGs.

Outputs (in ./front_plate/):
  front_plate_{black,red,slate}.svg / .pdf
  front_plate_cut.svg / .dxf       (cut-only geometry for laser/CNC)
  front_plate_variants.png         (preview sheet)

Defaults: 500 mm plate, 11 x 11 centred grid, 33.3 mm pitch, 22 mm cap height,
8 mm minute dots.  The font has no Ü/Ö glyphs, so those are composed from
U/O plus two round diaeresis dots matching the stroke weight.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent
FONT_SVG_DIR = ROOT / "surface" / "wordclock-stencil-mono" / "svgs"
TEXTURE_PNG = ROOT / "surface" / "detailed_slate_texture_seamless_8k_tile.png"
OUT_DIR = ROOT / "front_plate"

# --- Editable layout settings ---------------------------------------------
PLATE_MM = 500.0
GRID_COLS = 11
GRID_ROWS = 11
PITCH_MM = 33.3           # centre-to-centre spacing
CAP_HEIGHT_MM = 22.0      # nominal cap height
DOT_DIAMETER_MM = 8.0     # minute dot diameter
DOT_PITCH_FACTOR = 1.0    # minute dot spacing, in grid pitches

GRID = [
    "ESKISTAFÜNF",
    "ZEHNZWANZIG",
    "DREIVIERTEL",
    "VORFUNKNACH",
    "HALBAELFÜNF",
    "EINSXAMZWEI",
    "DREIPMJVIER",
    "SECHSNLACHT",
    "SIEBENZWÖLF",
    "ZEHNEUNKUHR",
]

# Glyph SVGs use a 128 x 256 viewBox; nominal cap height is 128 units.
GLYPH_CENTER = (64.0, 128.0)
GLYPH_SCALE = CAP_HEIGHT_MM / 128.0

# Umlaut dots in glyph SVG units (cap top is around y=62).
UMLAUT_DOT_R = 8.0
UMLAUT_DOT_Y = 34.0
UMLAUT_DOT_DX = 16.0

BLACK = "#000000"
RED = "#D71920"
DEBUG_GREEN = "#00ff00"
CUTOUT_STROKE = "#ff0000"
OUTLINE_STROKE = "#0000ff"
STROKE_WIDTH_MM = 0.1

_NUM_RE = re.compile(r"[A-Za-z]|-?\d*\.?\d+(?:[eE][-+]?\d+)?")
_PATH_RE = re.compile(r'<path[^>]*\bd="([^"]+)"')


def fmt(v: float) -> str:
    s = f"{v:.3f}".rstrip("0").rstrip(".")
    return "0" if s in ("", "-0") else s


def circle_path(cx: float, cy: float, r: float) -> str:
    return (
        f"M{fmt(cx - r)} {fmt(cy)}"
        f"A{fmt(r)} {fmt(r)} 0 1 0 {fmt(cx + r)} {fmt(cy)}"
        f"A{fmt(r)} {fmt(r)} 0 1 0 {fmt(cx - r)} {fmt(cy)}Z"
    )


def glyph_path_data(base: str) -> str:
    svg = (FONT_SVG_DIR / f"{base}.svg").read_text(encoding="utf-8")
    match = _PATH_RE.search(svg)
    if not match:
        raise ValueError(f"No path in {base}.svg")
    return match.group(1)


def transform_svg_path(d: str, cx: float, cy: float) -> str:
    """Transform an absolute glyph path into centred page millimetres."""
    tokens = _NUM_RE.findall(d)
    out: list[str] = []
    i = 0
    cmd = None
    x = y = sx = sy = 0.0

    def point(px: float, py: float) -> str:
        mx = cx + (px - GLYPH_CENTER[0]) * GLYPH_SCALE
        my = cy + (py - GLYPH_CENTER[1]) * GLYPH_SCALE
        return f"{fmt(mx)} {fmt(my)}"

    while i < len(tokens):
        if tokens[i].isalpha():
            cmd = tokens[i]
            i += 1
            if cmd == "Z":
                out.append("Z")
                x, y = sx, sy
                cmd = None
                continue
        if cmd == "M":
            x, y = float(tokens[i]), float(tokens[i + 1])
            i += 2
            sx, sy = x, y
            out.append(f"M{point(x, y)}")
            cmd = "L"
        elif cmd == "L":
            x, y = float(tokens[i]), float(tokens[i + 1])
            i += 2
            out.append(f"L{point(x, y)}")
        elif cmd == "H":
            x = float(tokens[i])
            i += 1
            out.append(f"L{point(x, y)}")
        elif cmd == "V":
            y = float(tokens[i])
            i += 1
            out.append(f"L{point(x, y)}")
        elif cmd == "C":
            vals = [float(v) for v in tokens[i:i + 6]]
            i += 6
            x, y = vals[4], vals[5]
            pts = " ".join(point(vals[k], vals[k + 1]) for k in range(0, 6, 2))
            out.append(f"C{pts}")
        else:
            raise ValueError(f"Unsupported SVG path command {cmd!r}")
    return "".join(out)


def glyph_shapes(char: str, cx: float, cy: float) -> list[str]:
    base = {"Ü": "U", "Ö": "O"}.get(char, char)
    if base not in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        raise ValueError(f"Unsupported grid character: {char!r}")
    shapes = [transform_svg_path(glyph_path_data(base), cx, cy)]
    if char in ("Ü", "Ö"):
        dy = (UMLAUT_DOT_Y - GLYPH_CENTER[1]) * GLYPH_SCALE
        r = UMLAUT_DOT_R * GLYPH_SCALE
        for sgn in (-1.0, 1.0):
            dx = sgn * UMLAUT_DOT_DX * GLYPH_SCALE
            shapes.append(circle_path(cx + dx, cy + dy, r))
    return shapes


def cell_centre(col: int, row: int) -> tuple[float, float]:
    cx = PLATE_MM / 2 + (col - (GRID_COLS - 1) / 2) * PITCH_MM
    cy = PLATE_MM / 2 + (row - (GRID_ROWS - 1) / 2) * PITCH_MM
    return cx, cy


def build_cutouts() -> list[str]:
    shapes: list[str] = []
    for row, text in enumerate(GRID):
        if len(text) != GRID_COLS:
            raise ValueError(f"Row {row + 1} must have {GRID_COLS} characters")
        for col, char in enumerate(text):
            shapes.extend(glyph_shapes(char, *cell_centre(col, row)))

    # Four minute dots, centred symmetrically in the last grid row.
    r = DOT_DIAMETER_MM / 2
    dot_y = cell_centre(0, GRID_ROWS - 1)[1]
    for offset in (-1.5, -0.5, 0.5, 1.5):
        dot_x = PLATE_MM / 2 + offset * PITCH_MM * DOT_PITCH_FACTOR
        shapes.append(circle_path(dot_x, dot_y, r))
    return shapes


def debug_overlay(debug_mm: float | None) -> str:
    if debug_mm is None:
        return ""
    r = fmt(debug_mm / 2)
    circles = "".join(
        f'  <circle cx="{fmt(cx)}" cy="{fmt(cy)}" r="{r}"/>\n'
        for row in range(GRID_ROWS)
        for col in range(GRID_COLS)
        for cx, cy in [cell_centre(col, row)]
    )
    return (
        f'  <g id="debug-grid" fill="{DEBUG_GREEN}" fill-opacity="0.15" '
        f'stroke="{DEBUG_GREEN}" stroke-width="0.8">\n{circles}  </g>\n'
    )


def write_svg(name: str, body: str, defs: str, debug_mm: float | None) -> Path:
    path = OUT_DIR / f"front_plate_{name}.svg"
    content = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<svg xmlns="http://www.w3.org/2000/svg" '
        'xmlns:xlink="http://www.w3.org/1999/xlink" '
        'xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape" '
        f'width="{fmt(PLATE_MM)}mm" height="{fmt(PLATE_MM)}mm" '
        f'viewBox="0 0 {fmt(PLATE_MM)} {fmt(PLATE_MM)}">\n'
        f'  <title>Word clock front plate - {name}</title>\n'
        f'{defs}{body}{debug_overlay(debug_mm)}</svg>\n'
    )
    path.write_text(content, encoding="utf-8")
    return path


def write_cut_svg(shapes: list[str]) -> Path:
    path = OUT_DIR / "front_plate_cut.svg"
    body = "".join(f'    <path d="{d}"/>\n' for d in shapes)
    content = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<svg xmlns="http://www.w3.org/2000/svg" '
        'xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape" '
        f'width="{fmt(PLATE_MM)}mm" height="{fmt(PLATE_MM)}mm" '
        f'viewBox="0 0 {fmt(PLATE_MM)} {fmt(PLATE_MM)}">\n'
        '  <title>Word clock front plate - cut geometry (mm)</title>\n'
        '  <g id="plate-outline" inkscape:groupmode="layer" inkscape:label="PLATE_OUTLINE">\n'
        f'    <rect x="0" y="0" width="{fmt(PLATE_MM)}" height="{fmt(PLATE_MM)}" '
        f'fill="none" stroke="{OUTLINE_STROKE}" stroke-width="{STROKE_WIDTH_MM}"/>\n'
        '  </g>\n'
        '  <g id="cutouts" inkscape:groupmode="layer" inkscape:label="CUTOUTS" '
        f'fill="none" stroke="{CUTOUT_STROKE}" stroke-width="{STROKE_WIDTH_MM}" '
        'stroke-linejoin="round" stroke-linecap="round">\n'
        f'{body}  </g>\n</svg>\n'
    )
    path.write_text(content, encoding="utf-8")
    return path


def inkscape_export(svg: Path, out: Path) -> None:
    subprocess.run(
        ["inkscape", str(svg), f"--export-type={out.suffix[1:]}", f"--export-filename={out}"],
        check=True,
    )


def fix_dxf(dxf: Path) -> None:
    """Fix Inkscape's placeholder header extents and the outline closed flag."""
    text = dxf.read_text(encoding="utf-8", errors="replace")
    text = re.sub(
        r"\$EXTMIN\s*\n\s*10\s*\n[^\n]*\n\s*20\s*\n[^\n]*",
        "$EXTMIN\n 10\n0.0\n 20\n0.0",
        text,
        count=1,
    )
    text = re.sub(
        r"\$EXTMAX\s*\n\s*10\s*\n[^\n]*\n\s*20\s*\n[^\n]*",
        f"$EXTMAX\n 10\n{PLATE_MM}\n 20\n{PLATE_MM}",
        text,
        count=1,
    )
    text = text.replace(
        "POLYLINE\n8\nPLATE_OUTLINE\n62\n170\n70\n0\n",
        "POLYLINE\n8\nPLATE_OUTLINE\n62\n170\n70\n1\n",
        1,
    )
    dxf.write_text(text, encoding="utf-8")


def make_preview_sheet(variants: list[tuple[str, Path]], out_png: Path) -> None:
    tile, pad, label_h, gap = 600, 28, 48, 14
    sheet = Image.new("RGB", (pad * 2 + 3 * tile + 2 * gap, pad * 2 + tile + label_h), (245, 245, 245))
    draw = ImageDraw.Draw(sheet)
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 22)
    except OSError:
        font = ImageFont.load_default()

    for idx, (label, svg) in enumerate(variants):
        tmp = OUT_DIR / f".preview_{idx}.png"
        subprocess.run(
            ["inkscape", str(svg), "--export-type=png", f"--export-filename={tmp}",
             f"--export-width={tile}"],
            check=True,
        )
        raw = Image.open(tmp).convert("RGBA")
        bg = Image.new("RGBA", raw.size, "white")
        bg.alpha_composite(raw)
        x = pad + idx * (tile + gap)
        sheet.paste(bg.convert("RGB"), (x, pad))
        text_w = draw.textlength(label, font=font)
        draw.text((x + (tile - text_w) / 2, pad + tile + 10), label, fill=(40, 40, 40), font=font)
        tmp.unlink(missing_ok=True)
    sheet.save(out_png)


def parse_length_mm(value: str) -> float:
    match = re.fullmatch(r"\s*(\d+(?:\.\d*)?|\.\d+)\s*(mm+|cm|m)?\s*", value, re.I)
    if not match:
        raise argparse.ArgumentTypeError(f"invalid length {value!r}; use e.g. 25mm")
    number = float(match.group(1))
    unit = (match.group(2) or "mm").lower()
    factor = 1.0 if unit.startswith("mm") else 10.0 if unit == "cm" else 1000.0
    if number * factor <= 0:
        raise argparse.ArgumentTypeError("debug diameter must be positive")
    return number * factor


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plate", type=float, default=PLATE_MM, help="plate side in mm (default 500)")
    parser.add_argument("--pitch", type=float, default=PITCH_MM, help="grid spacing in mm (default 33.3)")
    parser.add_argument("--letter-height", type=float, default=CAP_HEIGHT_MM, help="nominal cap height in mm (default 22)")
    parser.add_argument("--dot-diameter", type=float, default=DOT_DIAMETER_MM, help="minute dot diameter in mm (default 8)")
    parser.add_argument("--debug", type=parse_length_mm, default=None, metavar="DIAMETER",
                        help="overlay bright-green circles of DIAMETER on all grid cell centres (e.g. 25mm)")
    return parser.parse_args()


def main() -> None:
    global PLATE_MM, PITCH_MM, CAP_HEIGHT_MM, DOT_DIAMETER_MM, GLYPH_SCALE
    args = parse_args()
    PLATE_MM = args.plate
    PITCH_MM = args.pitch
    CAP_HEIGHT_MM = args.letter_height
    DOT_DIAMETER_MM = args.dot_diameter
    GLYPH_SCALE = CAP_HEIGHT_MM / 128.0

    OUT_DIR.mkdir(exist_ok=True)
    shapes = build_cutouts()
    compound = f"M0 0H{fmt(PLATE_MM)}V{fmt(PLATE_MM)}H0Z" + "".join(shapes)

    slate_rel = os.path.relpath(TEXTURE_PNG, OUT_DIR).replace(os.sep, "/")
    mask_defs = (
        f'  <defs>\n    <mask id="plate-mask" maskUnits="userSpaceOnUse" '
        f'x="0" y="0" width="{fmt(PLATE_MM)}" height="{fmt(PLATE_MM)}">\n'
        f'      <path d="{compound}" fill="white" fill-rule="evenodd"/>\n'
        '    </mask>\n  </defs>\n'
    )
    variants = [
        ("black", f'  <path id="plate" fill="{BLACK}" fill-rule="evenodd" d="{compound}"/>\n', ""),
        ("red", f'  <path id="plate" fill="{RED}" fill-rule="evenodd" d="{compound}"/>\n', ""),
        ("slate", (
            f'  <image x="0" y="0" width="{fmt(PLATE_MM)}" height="{fmt(PLATE_MM)}" '
            f'preserveAspectRatio="none" mask="url(#plate-mask)" xlink:href="{slate_rel}"/>\n'
        ), mask_defs),
    ]

    labels = {"black": "Black", "red": "Red", "slate": "Slate texture"}
    variant_svgs = []
    for name, body, defs in variants:
        svg = write_svg(name, body, defs, args.debug)
        inkscape_export(svg, svg.with_suffix(".pdf"))
        variant_svgs.append((labels[name], svg))

    cut_svg = write_cut_svg(shapes)
    inkscape_export(cut_svg, cut_svg.with_suffix(".dxf"))
    fix_dxf(cut_svg.with_suffix(".dxf"))
    make_preview_sheet(variant_svgs, OUT_DIR / "front_plate_variants.png")

    print(f"Wrote front plate files to {OUT_DIR}")
    print(f"  plate: {PLATE_MM:g} x {PLATE_MM:g} mm; grid pitch {PITCH_MM:g} mm; cap height {CAP_HEIGHT_MM:g} mm")
    if args.debug is not None:
        print(f"  debug overlay: {args.debug:g} mm bright-green circles on {GRID_COLS * GRID_ROWS} cell centres")


if __name__ == "__main__":
    main()
