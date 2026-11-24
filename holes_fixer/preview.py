"""3D-Vorschau eines Lochs: das ganze Teil, vorher und nachher.

"full" zeigt das ganze Teil, "half" dasselbe Teil längs durch die Lochachse aufgeschnitten
(senkrechte Ebene durch Achse und Dachrichtung), damit man das Dachprofil über die ganze Länge
sieht. Jede Fläche bekommt eine Klasse, damit die Seite sie einfärben kann:

    0 = Originalfläche, 1 = neue Fläche durch den Dachschnitt, 2 = Schnittebene (nur "half"),
    3 = Wand des gewählten Lochs (zur Orientierung)
"""
from __future__ import annotations

import math

import manifold3d as mf
import numpy as np

from . import detect, meshutil

CLASS_ORIGINAL, CLASS_NEW, CLASS_SECTION, CLASS_HOLE = 0, 1, 2, 3
MAX_TRIANGLES = 600000
VARIANTS = ("full", "half")


def _classify(v: np.ndarray, f: np.ndarray, hole: detect.Hole, original: set[tuple] | None,
              half: bool) -> np.ndarray:
    cls = np.zeros(len(f), np.int8)
    rel = v[f].mean(axis=1) - hole.center
    t = rel @ hole.axis
    rho = np.linalg.norm(rel - np.outer(t, hole.axis), axis=1)
    in_hole = (rho <= hole.radius * 1.02) & (t >= hole.t_lo - 1e-3) & (t <= hole.t_hi + 1e-3)
    cls[in_hole] = CLASS_HOLE
    if original is not None:
        key = [tuple(x) for x in np.round(v, 4).tolist()]
        known = np.array([k in original for k in key])
        cls[~known[f].all(axis=1)] = CLASS_NEW
    if half:
        on_plane = np.abs((v - hole.center) @ hole.side) < 1e-4
        cls[on_plane[f].all(axis=1)] = CLASS_SECTION
    return cls


def start_view(v: np.ndarray, f: np.ndarray, hole: detect.Hole, desired: float) -> dict:
    """Startansicht, in der das Loch frei zu sehen ist.

    Ziel ist eine Lochmündung (Ende inkl. Senkung). Zuerst wird die offenere Seite gewählt
    (mittlere freie Sicht über mehrere Blickrichtungen – so blickt man nicht „durch“ ein
    gegenüberliegendes Teil, nur weil ein Strahl zufällig durch dessen Bohrung passt). Auf dieser
    Seite gewinnt die Richtung, aus der die ganze Mündung (Mitte und Rand) frei zu sehen ist."""
    dirs = ((20, 15), (20, -15), (10, 0), (30, 30), (30, -30), (0, 0), (40, 0))
    sides = []
    for sign, end in ((-1.0, "lo"), (1.0, "hi")):
        cone = hole.cone_lo if end == "lo" else hole.cone_hi
        t_end = (hole.t_lo if end == "lo" else hole.t_hi) + sign * (cone[0] if cone else 0.0)
        mouth = hole.point(t_end)
        cands = []
        for elev, az in dirs:
            e, a = math.radians(elev), math.radians(az)
            d = sign * hole.axis * math.cos(e) * math.cos(a) + hole.up * math.sin(e) + hole.side * math.cos(e) * math.sin(a)
            d = d / np.linalg.norm(d)
            free = meshutil.ray_first_hit(v, f, mouth + 0.05 * d, d)
            cam = mouth + d * (min(free * 0.9, desired) if np.isfinite(free) else desired)
            vis = 0.0
            for off in (np.zeros(3), hole.side, -hole.side, hole.up, -hole.up):
                p = mouth + 0.8 * hole.radius * off
                ray = cam - p
                length = float(np.linalg.norm(ray))
                hit = meshutil.ray_first_hit(v, f, p + 0.05 * ray / length, ray / length)
                vis += min(hit, length) / length
            cands.append((vis / 5.0 + 0.2 * min(free, desired) / desired, d, free))
        openness = float(np.mean([min(c[2], desired) / desired for c in cands]))
        sides.append((openness, max(c[0] for c in cands), mouth, cands))
    openness, _, mouth, cands = max(sides, key=lambda s_: (round(s_[0], 3), s_[1]))
    _score, d, free = max(cands, key=lambda c: c[0])
    dist = max(min(desired, 0.9 * free), 2.5 * hole.radius)
    return {"target": np.round(mouth - hole.center, 3).tolist(), "dir": np.round(d, 6).tolist(),
            "dist": round(float(dist), 3)}


def _pack(v: np.ndarray, f: np.ndarray, cls: np.ndarray, center: np.ndarray) -> dict:
    return {
        "pos": np.round(v - center, 3).reshape(-1).tolist(),
        "tri": np.asarray(f, np.int64).reshape(-1).tolist(),
        "cls": cls.tolist(),
    }


def hole_preview(solid: mf.Manifold, hole: detect.Hole, cut: mf.Manifold | None,
                 variant: str = "full") -> dict:
    """Vorschaudaten (JSON-fähig) für ein Loch: ganzes Teil vorher/nachher in einer Variante.

    Koordinaten relativ zur Lochmitte, Welt-Achsen (Z oben)."""
    half = variant == "half"
    bodies = {"before": solid}
    if cut is not None and not cut.is_empty():
        bodies["after"] = solid - cut
    if half:
        n = hole.side
        normal, offset = (-float(n[0]), -float(n[1]), -float(n[2])), -float(n @ hole.center)
        bodies = {k: b.trim_by_plane(normal, offset) for k, b in bodies.items()}

    reach = hole.radius * math.sqrt(2.0)
    for cone in (hole.cone_lo, hole.cone_hi):
        if cone is not None:
            reach = max(reach, cone[1])
    lo, hi = solid.bounding_box()[:3], solid.bounding_box()[3:]
    corners = np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
    out = {
        "variant": variant,
        "center": np.round(hole.center, 3).tolist(),
        "axis": np.round(hole.axis, 6).tolist(),
        "up": np.round(hole.up, 6).tolist(),
        "side": np.round(hole.side, 6).tolist(),
        # Startansicht: Loch mit etwas Umgebung; Zoom-Grenze: ganzes Teil
        "radius": round(float(max(3.0 * reach, 0.5 * (hole.t_hi - hole.t_lo), 8.0)), 3),
        "extent": round(float(np.max(np.linalg.norm(corners - hole.center, axis=1))), 3),
        "view_from": "lo" if hole.cone_lo is not None else "hi",
        "before": None,
        "after": None,
    }
    original_keys: set[tuple] = set()
    if not half:
        sv, sf = meshutil.from_manifold(solid)
        desired = out["radius"] / math.sin(math.radians(17.5)) * 1.15
        out["view"] = start_view(sv, sf, hole, desired)
    for state, body in bodies.items():
        v, f = meshutil.from_manifold(body)
        if len(f) > MAX_TRIANGLES:
            raise ValueError(f"Teil zu groß für die Vorschau ({len(f)} Dreiecke)")
        if state == "before":
            original_keys = {tuple(x) for x in np.round(v, 4).tolist()}
        known = None if state == "before" else original_keys
        out[state] = _pack(v, f, _classify(v, f, hole, known, half), hole.center)
    return out
