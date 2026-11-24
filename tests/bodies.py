"""Generierte Testkörper (manifold3d)."""
from __future__ import annotations

import math

import manifold3d as mf
import numpy as np

from hole_roof_fixer import meshutil


def box(size=(40.0, 30.0, 30.0), origin=(0.0, 0.0, 0.0)) -> mf.Manifold:
    return mf.Manifold.cube(tuple(size)).translate(tuple(origin))


def _rot_to(axis: np.ndarray) -> np.ndarray:
    """Rotationsmatrix, die +Z auf axis dreht."""
    z = np.array([0.0, 0.0, 1.0])
    a = axis / np.linalg.norm(axis)
    vv = np.cross(z, a)
    s = np.linalg.norm(vv)
    c = float(z @ a)
    if s < 1e-12:
        return np.eye(3) if c > 0 else np.diag([1.0, -1.0, -1.0])
    k = np.array([[0, -vv[2], vv[1]], [vv[2], 0, -vv[0]], [-vv[1], vv[0], 0]])
    return np.eye(3) + k + k @ k * ((1 - c) / s**2)


def axis_dir(azimuth_deg: float = 0.0, tilt_deg: float = 0.0) -> np.ndarray:
    az, ti = math.radians(azimuth_deg), math.radians(tilt_deg)
    return np.array([math.cos(ti) * math.cos(az), math.cos(ti) * math.sin(az), math.sin(ti)])


def cylinder(center, axis, radius, length, segments=48, centered=True) -> mf.Manifold:
    cyl = mf.Manifold.cylinder(length, radius, radius, segments, centered)
    r = _rot_to(np.asarray(axis, dtype=float))
    m = np.zeros((3, 4))
    m[:, :3] = r
    m[:, 3] = center
    return cyl.transform(m)


def to_vf(m: mf.Manifold):
    return meshutil.from_manifold(m)


def box_with_hole(axis=(1, 0, 0), center=(20, 15, 15), radius=3.0, length=60.0, segments=48,
                  size=(40.0, 30.0, 30.0)):
    return box(size) - cylinder(np.array(center, float), np.array(axis, float), radius, length, segments)


def box_with_blind_hole(depth=20.0, radius=3.0, segments=48, size=(40.0, 30.0, 30.0)):
    # Sackloch von x=0 aus bis x=depth
    cyl = cylinder(np.array([depth / 2 - 1.0, 15, 15]), np.array([1.0, 0, 0]), radius, depth + 2.0, segments)
    return box(size) - cyl


def boss_on_box():
    base = box((40, 30, 10))
    peg = cylinder(np.array([20, 15, 15]), np.array([1.0, 0, 0]), 3.0, 30.0, 48)  # liegender Zylinder
    return base + peg


def plate_with_countersunk_hole(thickness=4.0, radius=2.25, head_radius=4.5, segments=48):
    """Senkrechte Wand (Dicke entlang x) mit waagerechtem Senkkopfloch wie bei Wandhaltern:
    kurzer Zylinder, der über eine flache 45°-Kante in die Senkung übergeht."""
    plate = box((thickness, 30.0, 30.0))
    hole = cylinder(np.array([thickness / 2, 15, 15]), np.array([1.0, 0, 0]), radius, thickness + 2, segments)
    sink_h = head_radius - radius
    cone = mf.Manifold.cylinder(sink_h + 1.0, head_radius + 1.0, radius, segments, False)
    cone = cone.transform(np.hstack([_rot_to(np.array([1.0, 0, 0])), np.array([[-1.0], [15], [15]])]))
    return plate - hole - cone


def plate_with_side_breaking_countersink():
    """Senkkopfloch nahe der Seitenkante: die Senkung bricht ab etwa halber Tiefe seitlich
    (in -y) aus der Platte aus, wie beim Fahrrad-Wandhalter."""
    plate = box((4.0, 30.0, 30.0))
    hole = cylinder(np.array([2.0, 4.0, 15]), np.array([1.0, 0, 0]), 2.25, 6.0, 48)
    cone = mf.Manifold.cylinder(3.25, 5.5, 2.25, 48, False)
    cone = cone.transform(np.hstack([_rot_to(np.array([1.0, 0, 0])), np.array([[-1.0], [4.0], [15]])]))
    return plate - hole - cone
