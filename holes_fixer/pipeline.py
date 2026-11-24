"""Ablauf pro Objekt: Weltmesh bauen, Löcher finden, Dächer planen, Teile korrigieren.

Unabhängig von Orca: Eingabe sind numpy-Arrays und 4x4-Matrizen.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import manifold3d as mf
import numpy as np

from . import detect, meshutil, roof
from .settings import SHAPES, Settings


@dataclass
class PartInput:
    volume_index: int
    name: str
    vertices: np.ndarray          # lokale Koordinaten des Volumens
    triangles: np.ndarray
    matrix: np.ndarray            # Volumen -> Objekt (4x4)


@dataclass
class ObjectInput:
    index: int
    name: str
    parts: list[PartInput]
    instance_matrix: np.ndarray   # Objekt -> Welt (Instanz 0)
    instance_count: int = 1
    notes: list[str] = field(default_factory=list)
    volume_count: int = 0          # alle Volumen inkl. Modifier (für die 3MF-Zuordnung)

    def part_to_world(self, part: PartInput) -> np.ndarray:
        return np.asarray(self.instance_matrix, float) @ np.asarray(part.matrix, float)


@dataclass
class ObjectAnalysis:
    obj: ObjectInput
    holes: list[detect.Hole] = field(default_factory=list)
    decisions: list[roof.Decision] = field(default_factory=list)
    solid: mf.Manifold | None = None
    error: str = ""
    # je Loch und Form: (machbar, Grund, Schnittkörper) – für Auswahl und Vorschau
    options: dict[int, dict[str, tuple[bool, str, object]]] = field(default_factory=dict)


@dataclass
class PartResult:
    part: PartInput
    vertices: np.ndarray          # lokale Koordinaten (wie PartInput)
    triangles: np.ndarray
    changed: bool


@dataclass
class ObjectResult:
    analysis: ObjectAnalysis
    decisions: list[roof.Decision]
    parts: list[PartResult]

    @property
    def changed(self) -> bool:
        return any(p.changed for p in self.parts)

    def world_mesh(self) -> tuple[np.ndarray, np.ndarray]:
        vs, fs, off = [], [], 0
        for pr in self.parts:
            m = self.analysis.obj.part_to_world(pr.part)
            v, f = meshutil.transform_mesh(m, pr.vertices, pr.triangles)
            vs.append(v)
            fs.append(f + off)
            off += len(v)
        return np.concatenate(vs), np.concatenate(fs)


def world_solid(obj: ObjectInput) -> tuple[mf.Manifold, np.ndarray, np.ndarray]:
    """Vereinigung aller Modellteile in Weltkoordinaten."""
    solid = None
    vs, fs, off = [], [], 0
    for part in obj.parts:
        v, f = meshutil.transform_mesh(obj.part_to_world(part), part.vertices, part.triangles)
        m = meshutil.to_manifold(v, f)
        if m.status() != mf.Error.NoError or m.is_empty():
            raise ValueError(f"Teil '{part.name}' ist kein geschlossenes Mesh (in Orca reparieren)")
        solid = m if solid is None else solid + m
        vs.append(v)
        fs.append(f + off)
        off += len(v)
    if solid is None:
        raise ValueError("Objekt hat keine Modellteile")
    if len(obj.parts) == 1:
        return solid, vs[0], fs[0]
    v, f = meshutil.from_manifold(solid)
    return solid, v, f


def analyse_object(obj: ObjectInput, settings: Settings) -> ObjectAnalysis:
    an = ObjectAnalysis(obj)
    try:
        solid, v, f = world_solid(obj)
    except ValueError as exc:
        an.error = str(exc)
        return an
    an.solid = solid
    an.holes = detect.detect_holes(v, f, settings)
    an.decisions, _ = roof.plan_holes(solid, an.holes, settings)
    an.options = shape_options(solid, an.holes, settings)
    return an


def shape_options(solid, holes, settings: Settings) -> dict[int, dict[str, tuple[bool, str, object]]]:
    """Jede Form für jedes Kandidaten-Loch einzeln gegen den Originalkörper prüfen."""
    out: dict[int, dict[str, tuple[bool, str, object]]] = {}
    for h in holes:
        if h.status != detect.STATUS_CANDIDATE:
            continue
        out[h.index] = {}
        for shape in SHAPES:
            decs, _ = roof.plan_holes(solid, holes, settings, selected={h.index}, shape_override={h.index: shape})
            d = next(x for x in decs if x.hole.index == h.index)
            reason = d.attempts[-1].reason if d.attempts and not d.fixable else ""
            out[h.index][shape] = (d.fixable, reason, d.cut if d.fixable else None)
    return out


SIMPLIFY_MM = 0.0   # 0 = aus; sonst Splitter-Bereinigung (verändert auch Originalflächen minimal)


def apply_object(an: ObjectAnalysis, settings: Settings, selected: set[int],
                 shapes: dict[int, str] | None = None) -> ObjectResult:
    """Ausgewählte Löcher anpassen (Platz wird gegen den Zwischenstand neu geprüft).

    shapes: je Loch die gewählte Form; ohne Angabe gilt die Kette aus den Einstellungen."""
    if an.solid is None:
        raise ValueError(an.error or "Objekt nicht analysiert")
    decisions, _ = roof.plan_holes(an.solid, an.holes, settings, selected=selected, shape_override=shapes)
    # nicht ausgewählte, ohnehin nicht anpassbare Löcher behalten ihren Grund aus der Analyse
    before = {d.hole.index: d for d in an.decisions}
    decisions = [before[d.hole.index] if (d.reason == "nicht ausgewählt" and d.hole.index in before
                                          and not before[d.hole.index].fixable) else d for d in decisions]
    cuts = [d.cut for d in decisions if d.fixable and d.cut is not None]
    parts: list[PartResult] = []
    for part in an.obj.parts:
        if not cuts:
            parts.append(PartResult(part, part.vertices, part.triangles, False))
            continue
        to_world = an.obj.part_to_world(part)
        to_local = np.linalg.inv(to_world)
        local_cuts = [roof.transform_manifold(c, to_local) for c in cuts]
        before = meshutil.to_manifold(np.asarray(part.vertices, float), np.asarray(part.triangles, np.int64))
        after = before
        for c in local_cuts:
            after = after - c
        if abs(after.volume() - before.volume()) < 1e-9:
            parts.append(PartResult(part, part.vertices, part.triangles, False))
            continue
        if after.status() != mf.Error.NoError:
            raise RuntimeError(f"Boolean fehlgeschlagen ({after.status()})")
        # Splitterdreiecke an den Schnittkanten entfernen (Fläche bewegt sich < SIMPLIFY_MM)
        if SIMPLIFY_MM:
            after = after.simplify(SIMPLIFY_MM)
        v, f = meshutil.from_manifold(after)
        parts.append(PartResult(part, v, f, True))
    return ObjectResult(an, decisions, parts)
