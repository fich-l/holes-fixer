"""3D-Vorschau eines Lochs: Ausschnitt des Körpers um das Loch, vorher und nachher.

Der Ausschnitt ist ein Zylinder um die Lochachse (Senkungen eingeschlossen). Er wird mit
manifold3d aus dem Weltkörper geschnitten, für "nachher" zusätzlich mit dem Dach-Schnittkörper
des Lochs. Jede Fläche bekommt eine Klasse, damit die Seite sie einfärben kann:

    0 = Originalfläche, 1 = neue Fläche durch den Dachschnitt, 2 = Schnittkante des Ausschnitts
"""
from __future__ import annotations

import math

import manifold3d as mf
import numpy as np

from . import detect, meshutil, roof

CLASS_ORIGINAL, CLASS_NEW, CLASS_CROP = 0, 1, 2
MAX_TRIANGLES = 60000


def _crop_body(hole: detect.Hole) -> tuple[mf.Manifold, float, float, float]:
    """Zylinder um das Loch (Weltkoordinaten) und seine Maße (Radius, t0, t1)."""
    reach = hole.radius * math.sqrt(2.0)
    for cone in (hole.cone_lo, hole.cone_hi):
        if cone is not None:
            reach = max(reach, cone[1])
    rc = reach + max(3.0, 1.2 * hole.radius)
    ext = max(2.0, 0.6 * hole.radius)
    t0 = hole.t_lo - (hole.cone_lo[0] if hole.cone_lo else 0.0) - ext
    t1 = hole.t_hi + (hole.cone_hi[0] if hole.cone_hi else 0.0) + ext
    cyl = mf.Manifold.cylinder(t1 - t0, rc, rc, 96, False)
    return cyl.transform(roof._frame(hole, t0)), rc, t0, t1


def _classify(v: np.ndarray, f: np.ndarray, hole: detect.Hole, rc: float, t0: float, t1: float,
              original: set[tuple] | None, half: bool = False) -> np.ndarray:
    cls = np.zeros(len(f), np.int8)
    rel = v - hole.center
    t = rel @ hole.axis
    rho = np.linalg.norm(rel - np.outer(t, hole.axis), axis=1)
    on_crop = (np.abs(rho - rc) < 1e-3 * max(1.0, rc)) | (np.abs(t - t0) < 1e-4) | (np.abs(t - t1) < 1e-4)
    if half:
        on_crop |= np.abs(rel @ hole.side) < 1e-4
    if original is not None:
        key = [tuple(x) for x in np.round(v, 4).tolist()]
        known = np.array([k in original for k in key])
        cls[~known[f].all(axis=1)] = CLASS_NEW
    cls[on_crop[f].all(axis=1)] = CLASS_CROP
    return cls


def _pack(v: np.ndarray, f: np.ndarray, cls: np.ndarray, center: np.ndarray) -> dict:
    return {
        "pos": np.round(v - center, 3).reshape(-1).tolist(),
        "tri": np.asarray(f, np.int64).reshape(-1).tolist(),
        "cls": cls.tolist(),
    }


def hole_preview(solid: mf.Manifold, hole: detect.Hole, cut: mf.Manifold | None) -> dict:
    """Vorschaudaten (JSON-fähig) für ein Loch. Koordinaten relativ zur Lochmitte, Welt-Achsen.

    Je Zustand (before/after) zwei Varianten: "full" = ganzer Ausschnitt, "half" = längs durch die
    Lochachse aufgeschnitten (senkrechte Ebene durch Achse und Dachrichtung)."""
    crop, rc, t0, t1 = _crop_body(hole)
    n = hole.side
    half_crop = crop.trim_by_plane((-float(n[0]), -float(n[1]), -float(n[2])), -float(n @ hole.center))
    bodies = {"before": solid}
    if cut is not None and not cut.is_empty():
        bodies["after"] = solid - cut
    out = {
        "center": np.round(hole.center, 3).tolist(),
        "axis": np.round(hole.axis, 6).tolist(),
        "up": np.round(hole.up, 6).tolist(),
        "side": np.round(hole.side, 6).tolist(),
        "radius": round(float(rc), 3),
        "length": round(float(t1 - t0), 3),
        "view_from": "lo" if hole.cone_lo is not None else "hi",
        "before": None,
        "after": None,
    }
    original_keys: set[tuple] = set()
    for state, body in bodies.items():
        entry = {}
        for variant, region in (("full", crop), ("half", half_crop)):
            v, f = meshutil.from_manifold(body ^ region)
            if len(f) > MAX_TRIANGLES:
                raise ValueError(f"Ausschnitt zu groß für die Vorschau ({len(f)} Dreiecke)")
            if state == "before":
                original_keys |= {tuple(x) for x in np.round(v, 4).tolist()}
            known = None if state == "before" else original_keys
            entry[variant] = _pack(v, f, _classify(v, f, hole, rc, t0, t1, known, variant == "half"), hole.center)
        out[state] = entry
    return out
