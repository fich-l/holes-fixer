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
ARROW = "#8E9396"
LABEL = "#6B6862"         # captions under the holes

R = 82                  # hole radius
CY = 232                # hole centre height
LX, RX = 146, 366       # hole centres
DEPTH = 15              # how far the inner opening is shifted up (depth cue)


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
        y += 14 * top ** 8                   # ceiling sags in (dent in the middle)
        y += 0.8 * top ** 2 * math.sin(11 * t)  # and is not quite smooth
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


def main():
    px, py, pw, ph = 30, 34, 452, 436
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
        hole(teardrop, RX, CY, R, "hr"),
        f'<path d="M{256 - 16},{CY} H{256 + 12} M{256 + 1},{CY - 12} L{256 + 15},{CY} L{256 + 1},{CY + 12}" fill="none" '
        f'stroke="{ARROW}" stroke-width="7" stroke-linecap="round" stroke-linejoin="round"/>',
        f'<g font-family="-apple-system, Helvetica Neue, Arial, sans-serif" font-size="44" font-weight="600" '
        f'fill="{LABEL}" text-anchor="middle">'
        f'<text x="{LX}" y="{CY + R + 82}">Bad</text><text x="{RX}" y="{CY + R + 82}">Fixed</text></g>',
        "</svg>\n",
    ]
    Path(__file__).with_name("icon.svg").write_text("".join(svg))


if __name__ == "__main__":
    main()
