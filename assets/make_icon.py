"""Generates assets/icon.svg: a light printed part with a slightly sagging round hole
(left) and a clean teardrop hole (right). Run: python assets/make_icon.py"""
import math
from pathlib import Path

W = 512
BG = "#2A2F33"          # icon background
PART = "#ECEAE5"        # white PLA face
PART_EDGE = "#D3D0C9"   # lower bevel of the part
LAYER = "#DCD9D3"       # faint layer lines
WALL = "#B7B2AA"        # lit inner wall (visible at the bottom of a hole)
DEEP = "#5A5650"        # shadowed interior / far side
STRAND = "#E4E1DB"      # sagging filament strands
ARROW = "#8E9396"

R = 66                  # hole radius
CY = 268                # hole centre height
LX, RX = 152, 360       # hole centres
DEPTH = 13              # how far the inner opening is shifted up (depth cue)


def circle(cx, cy, r):
    return f"M{cx - r},{cy} a{r},{r} 0 1,0 {2 * r},0 a{r},{r} 0 1,0 {-2 * r},0 Z"


def teardrop(cx, cy, r):
    a = r / math.sqrt(2)
    apex = cy - r * math.sqrt(2)
    return f"M{cx},{apex:.1f} L{cx + a:.1f},{cy - a:.1f} A{r},{r} 0 1 1 {cx - a:.1f},{cy - a:.1f} Z"


def sagging_hole(cx, cy, r):
    """Round opening whose ceiling has dropped a little and is slightly uneven."""
    pts = []
    for i in range(181):
        t = 2 * math.pi * i / 180
        x = cx + r * math.sin(t)
        y = cy - r * math.cos(t)
        top = max(0.0, math.cos(t))          # 1 at the ceiling, 0 below the sides
        y += 7 * top ** 3                    # ceiling drops a bit
        y += 1.6 * top ** 2 * math.sin(9 * t)  # and is not quite smooth
        pts.append(f"{x:.1f},{y:.1f}")
    return "M" + " L".join(pts) + " Z"


def hole(path_fn, cx, cy, r, ident):
    """Opening filled with the lit wall, inner (far) opening shifted up in a darker tone."""
    outer = path_fn(cx, cy, r)
    inner = path_fn(cx, cy - DEPTH, r * 0.93)
    return (f'<clipPath id="{ident}"><path d="{outer}"/></clipPath>'
            f'<path d="{outer}" fill="{WALL}"/>'
            f'<path d="{inner}" fill="{DEEP}" clip-path="url(#{ident})"/>'
            f'<path d="{outer}" fill="none" stroke="{PART_EDGE}" stroke-width="2"/>')


def strands(cx, cy, r):
    """A few thin filament loops hanging from the ceiling, like in a real print."""
    out = []
    for dx, w, drop in ((-34, 18, 10), (-16, 26, 20), (6, 22, 15), (24, 18, 11), (-2, 40, 8)):
        x0, x1 = cx + dx - w / 2, cx + dx + w / 2
        y0 = cy - math.sqrt(r * r - (x0 - cx) ** 2) + 9
        y1 = cy - math.sqrt(r * r - (x1 - cx) ** 2) + 9
        ym = max(y0, y1) + drop
        out.append(f'<path d="M{x0:.1f},{y0:.1f} Q{(x0 + x1) / 2:.1f},{ym:.1f} {x1:.1f},{y1:.1f}"/>')
    return (f'<g fill="none" stroke="{STRAND}" stroke-width="2.2" stroke-linecap="round" opacity=".85">'
            + "".join(out) + "</g>")


def main():
    px, py, pw, ph = 44, 120, 424, 300
    layers = "".join(f'<line x1="{px}" y1="{y}" x2="{px + pw}" y2="{y}"/>' for y in range(py + 10, py + ph, 10))
    svg = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {W}" width="{W}" height="{W}">',
        f'<rect width="{W}" height="{W}" rx="96" fill="{BG}"/>',
        f'<defs><clipPath id="part"><rect x="{px}" y="{py}" width="{pw}" height="{ph}" rx="22"/></clipPath></defs>',
        # part with a darker bottom bevel and faint layer lines
        f'<rect x="{px}" y="{py + 8}" width="{pw}" height="{ph}" rx="22" fill="{PART_EDGE}"/>',
        f'<rect x="{px}" y="{py}" width="{pw}" height="{ph}" rx="22" fill="{PART}"/>',
        f'<g clip-path="url(#part)" stroke="{LAYER}" stroke-width="1.5">{layers}</g>',
        hole(sagging_hole, LX, CY, R, "hl"),
        strands(LX, CY, R),
        hole(teardrop, RX, CY, R, "hr"),
        f'<path d="M{256 - 14},{CY} H{256 + 10} M{256},{CY - 10} L{256 + 12},{CY} L{256},{CY + 10}" fill="none" '
        f'stroke="{ARROW}" stroke-width="6" stroke-linecap="round" stroke-linejoin="round"/>',
        "</svg>\n",
    ]
    Path(__file__).with_name("icon.svg").write_text("".join(svg))


if __name__ == "__main__":
    main()
