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
    for state, body in bodies.items():
        v, f = meshutil.from_manifold(body)
        if len(f) > MAX_TRIANGLES:
            raise ValueError(f"Teil zu groß für die Vorschau ({len(f)} Dreiecke)")
        if state == "before":
            original_keys = {tuple(x) for x in np.round(v, 4).tolist()}
        known = None if state == "before" else original_keys
        out[state] = _pack(v, f, _classify(v, f, hole, known, half), hole.center)
    return out
