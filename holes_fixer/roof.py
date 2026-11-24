"""Dachformen, Platzprüfung und Mesh-Boolean (manifold3d).

Querschnitt-Koordinaten eines Lochs: x = hole.side, y = hole.up (Projektion von +Z),
z = hole.axis. Der Ursprung liegt auf der Lochachse.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import manifold3d as mf
import numpy as np

from . import detect, meshutil
from .settings import SHAPE_LABELS, Settings

CIRCLE_SEGMENTS = 256
END_MARGIN_MM = 1.0          # Überstand des Schnittkörpers an offenen Enden
REASON_BREAKTHROUGH = "Breaks through"
REASON_WALL = "Wall too thin"
REASON_UNCERTAIN = "Uncertain detection"
REASON_NO_GAIN = "Cap not lower than the teardrop"


def short_reason(reason: str) -> str:
    """Ganz knappe Begründung für die Formauswahl."""
    if reason.startswith(REASON_BREAKTHROUGH):
        where = reason[len(REASON_BREAKTHROUGH):].strip()
        return "breaks through" + ("" if where in ("", "to the outside") else f" ({where.removeprefix('into ')})")
    if reason.startswith(REASON_WALL):
        where = reason[len(REASON_WALL):].strip()
        return "wall too thin" + ("" if where in ("", "to the outside") else f" ({where.removeprefix('to ')})")
    if reason == REASON_NO_GAIN:
        return "same as teardrop"
    return reason


# ---------------------------------------------------------------- 2D-Profile

def _hull(points: np.ndarray) -> np.ndarray:
    """Konvexe Hülle (gegen den Uhrzeigersinn), Andrew's monotone chain."""
    pts = np.unique(np.round(points, 9), axis=0)
    pts = pts[np.lexsort((pts[:, 1], pts[:, 0]))]
    if len(pts) < 3:
        return pts

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower: list = []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    upper: list = []
    for p in pts[::-1]:
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return np.array(lower[:-1] + upper[:-1])


def _clip_below(poly: np.ndarray, y_max: float) -> np.ndarray:
    """Konvexes Polygon auf y <= y_max beschneiden."""
    out = []
    n = len(poly)
    for i in range(n):
        p, q = poly[i], poly[(i + 1) % n]
        pin, qin = p[1] <= y_max, q[1] <= y_max
        if pin:
            out.append(p)
        if pin != qin:
            t = (y_max - p[1]) / (q[1] - p[1])
            out.append(p + t * (q - p))
    return np.array(out)


def _circle(r: float, n: int = CIRCLE_SEGMENTS) -> np.ndarray:
    a = np.linspace(0, 2 * math.pi, n, endpoint=False)
    return np.stack([r * np.cos(a), r * np.sin(a)], axis=1)


def roof_profile(shape: str, r: float, theta_deg: float, cap_height: float) -> np.ndarray | None:
    """Schnittprofil (obere Lochhälfte + Dach) oder None, wenn die Form hier nichts Neues bringt."""
    theta = math.radians(theta_deg)
    delta = max(0.02, 0.03 * r)
    if shape == "flat":
        y0 = -delta
        extra = np.array([[-r, r], [r, r]])
    else:
        y0 = r * math.sin(theta) - delta
        apex = r / math.sin(theta)
        extra = np.array([[0.0, apex]])
    circ = _circle(r)
    arc = circ[circ[:, 1] >= y0]
    xe = math.sqrt(max(r * r - y0 * y0, 0.0))
    poly = _hull(np.vstack([arc, [[-xe, y0], [xe, y0]], extra]))
    if shape == "capped":
        y_cap = r + cap_height
        if y_cap >= extra[0, 1] - 1e-6:
            return None
        poly = _clip_below(poly, y_cap)
    return poly


def section_roof(pts: np.ndarray, shape: str, theta_deg: float, cap_height: float) -> np.ndarray | None:
    """Dachprofil über einer beliebigen (konvexen) Hohlraumkontur `pts` (Querschnittskoordinaten).

    Teardrop: Flanken unter theta tangential an die Kontur, Spitze im Schnittpunkt.
    Gekappt: wie Teardrop, oberhalb von Konturoberkante + cap_height abgeschnitten.
    Flach: waagerechtes Dach auf Höhe der Konturoberkante über die volle Breite."""
    th = math.radians(theta_deg)
    y_top = float(pts[:, 1].max())
    if shape == "flat":
        extra = np.array([[pts[:, 0].min(), y_top], [pts[:, 0].max(), y_top]])
        return _hull(np.vstack([pts, extra]))
    c1 = float(np.max(pts[:, 0] * math.cos(th) + pts[:, 1] * math.sin(th)))
    c2 = float(np.max(-pts[:, 0] * math.cos(th) + pts[:, 1] * math.sin(th)))
    apex = np.array([[(c1 - c2) / (2 * math.cos(th)), (c1 + c2) / (2 * math.sin(th))]])
    poly = _hull(np.vstack([pts, apex]))
    if shape == "capped":
        if y_top + cap_height >= apex[0, 1] - 1e-6:
            return poly
        poly = _clip_below(poly, y_top + cap_height)
    return poly


def roof_cap(section: np.ndarray, shape: str, theta_deg: float, cap_height: float) -> np.ndarray | None:
    """Nur die Dachkappe über einer Kontur: neue Dachpunkte plus die beiden Punkte, an denen das
    Dach die Kontur verlässt; geschlossen über die Sehne (liegt im Hohlraum).

    So berührt der Schnittkörper die vorhandene Wand nur entlang dieser beiden Kanten und
    erzeugt keine neu triangulierten oder splitternden Wandflächen."""
    full = section_roof(section, shape, theta_deg, cap_height)
    if full is None:
        return None
    dist = np.min(np.linalg.norm(full[:, None, :] - section[None, :, :], axis=2), axis=1)
    new = dist > 1e-7
    if not new.any() or new.all():
        return None
    n = len(full)
    start = next(i for i in range(n) if new[i] and not new[i - 1])
    idx = [(start - 1) % n]
    i = start
    while new[i]:
        idx.append(i)
        i = (i + 1) % n
    idx.append(i)
    return full[idx]


def hole_profile(hole: detect.Hole, shape: str, theta_deg: float, cap_height: float) -> np.ndarray | None:
    """Schnittprofil für ein Loch: auf der echten Facettenkontur, damit der Schnitt die
    vorhandene Lochwand genau trifft (keine Rillen/Splitter durch einen idealen Kreis)."""
    if hole.section is None:
        return roof_profile(shape, hole.radius, theta_deg, cap_height)
    if roof_profile(shape, hole.radius, theta_deg, cap_height) is None:
        return None  # Form bringt hier nichts (z. B. Kappe höher als Teardrop-Spitze)
    return roof_cap(hole.section, shape, theta_deg, cap_height)


# ---------------------------------------------------------------- 3D-Körper

def _frame(hole: detect.Hole, t0: float) -> np.ndarray:
    m = np.zeros((3, 4))
    m[:, 0] = hole.side
    m[:, 1] = hole.up
    m[:, 2] = hole.axis
    m[:, 3] = hole.point(t0)
    return m


def _prism(cs: mf.CrossSection, hole: detect.Hole, t0: float, t1: float) -> mf.Manifold:
    if t1 - t0 <= 1e-6 or cs.is_empty():
        return mf.Manifold()
    return mf.Manifold.extrude(cs, t1 - t0).transform(_frame(hole, t0))


FLARE_EDGE_MM = 0.15         # Prüfabstand zum Übergang Zylinder/Senkung


def _extend(hole: detect.Hole, end: str, cut_cs: mf.CrossSection, current: mf.Manifold, t: float) -> float:
    """Ende des Schnittprismas an einem Lochende.

    - Senkung/Fase: Das Prisma läuft durch sie hindurch bis zu ihrem Ende. Es ragt dort nur
      am Grund der Senkung (wo sie noch enger als das Dach ist) ins Material, das ergibt
      eine kleine Kerbe; der Rest liegt im Hohlraum der Senkung.
    - Danach bzw. an einem offenen Ende ohne Senkung: END_MARGIN_MM weiter, wenn dort nur
      Luft ist (sauberer Austritt).
    """
    sign = -1.0 if end == "lo" else 1.0
    cone = hole.cone_lo if end == "lo" else hole.cone_hi
    if cone is not None:
        t = t + sign * cone[0]
    a, b = sorted((t, t + sign * END_MARGIN_MM))
    if _vol(_prism(cut_cs, hole, a, b) ^ current) < _tol(0):
        t = t + sign * END_MARGIN_MM
    return t


def _disk(r: float) -> mf.CrossSection:
    return mf.CrossSection([_circle(r * 1.0005)])


def _vol(m: mf.Manifold) -> float:
    return 0.0 if m.is_empty() else float(m.volume())


def _tol(ref: float) -> float:
    return 1e-3 + 1e-3 * ref


@dataclass
class Attempt:
    shape: str
    ok: bool
    reason: str = ""


@dataclass
class Decision:
    hole: detect.Hole
    fixable: bool
    shape: str | None = None          # verwendete Form
    attempts: list[Attempt] = field(default_factory=list)
    reason: str = ""                  # Grund, falls nicht anpassbar
    detail: str = ""
    cut: mf.Manifold | None = None    # Schnittkörper in Weltkoordinaten

    @property
    def fallback(self) -> bool:
        return self.fixable and len(self.attempts) > 1

    @property
    def shape_label(self) -> str:
        return SHAPE_LABELS.get(self.shape or "", "")


def _check_range(hole: detect.Hole, poly: np.ndarray) -> tuple[float, float]:
    """Axialer Prüfbereich: an offenen Enden ohne die (ggf. schräge) Austrittszone.

    Dort ragt der Dachkörper zwangsläufig ins Freie, das ist kein Durchbruch."""
    reach = float(np.max(np.hypot(poly[:, 0], poly[:, 1]))) / hole.radius
    lo, hi = hole.t_lo, hole.t_hi
    if hole.open_lo and hole.cone_lo is None:
        lo = hole.end_lo + (hole.end_lo - hole.t_lo) * (reach - 1.0) + 0.05
    if hole.open_hi and hole.cone_hi is None:
        hi = hole.end_hi - (hole.t_hi - hole.end_hi) * (reach - 1.0) - 0.05
    # Übergang in eine Senkung: Ring oft minimal schief, die Senkung prüft ihren Teil selbst
    if hole.cone_lo is not None:
        lo = hole.t_lo + FLARE_EDGE_MM
    if hole.cone_hi is not None:
        hi = hole.t_hi - FLARE_EDGE_MM
    if hi - lo < 0.1:
        mid = 0.5 * (hole.end_lo + hole.end_hi)
        lo, hi = mid - 0.05, mid + 0.05
    return lo, hi


def _beyond_exits(excess: mf.Manifold, hole: detect.Hole, c_lo: float, c_hi: float,
                  others: list[tuple[str, mf.Manifold]]) -> mf.Manifold:
    """Überstand ohne die Teile, die nur ein Austritt am offenen Lochende sind.

    Fällt die Außenfläche zu einem offenen Lochende hin ab (schräge Kante, offene Stufe), ragt
    das Dach dort auf den letzten Millimetern zwangsläufig ins Freie – wie bei einem schräg
    austretenden Loch. Ein zusammenhängender Überstand, der am offenen Ende des Prüfbereichs
    beginnt, höchstens einen Lochradius weit hineinreicht und kein anderes Loch/Dach trifft,
    zählt deshalb nicht. Alles andere (z. B. Durchbruch in der Lochmitte) bleibt."""
    if excess.is_empty():
        return excess
    keep = []
    for comp in excess.decompose():
        v, _f = meshutil.from_manifold(comp)
        if len(v) == 0:
            continue
        t = (v - hole.center) @ hole.axis
        tmin, tmax = float(t.min()), float(t.max())
        at_lo = hole.open_lo and tmin <= c_lo + 0.05 and tmax - c_lo <= hole.radius
        at_hi = hole.open_hi and tmax >= c_hi - 0.05 and c_hi - tmin <= hole.radius
        if (at_lo or at_hi) and not _blockers(comp, others):
            continue
        keep.append(comp)
    return mf.Manifold.batch_boolean(keep, mf.OpType.Add) if keep else mf.Manifold()


def _blockers(escape: mf.Manifold, others: list[tuple[str, mf.Manifold]]) -> str:
    for name, body in others:
        if _vol(escape ^ body) > 1e-4:
            return name
    return ""


def plan_holes(solid: mf.Manifold, holes: list[detect.Hole], settings: Settings,
               selected: set[int] | None = None, progress=None,
               shape_override: dict[int, str] | None = None) -> tuple[list[Decision], mf.Manifold]:
    """Löcher nacheinander prüfen und anpassen; Ergebnis ist (Entscheidungen, neuer Körper).

    selected: Indizes (hole.index) der anzupassenden Löcher; None = alle Kandidaten.
    shape_override: je Loch eine fest gewählte Form (ohne Fallback); sonst die Kette aus den
    Einstellungen (bevorzugte Form, dann flachere).
    """
    decisions: list[Decision] = []
    current = solid
    w = settings.min_wall_mm
    theta = settings.max_overhang_deg
    # Volumen der vorhandenen Löcher für Grund-Angaben ("in Loch #k")
    hole_bodies = []
    for h in holes:
        if h.status == detect.STATUS_UNCERTAIN:
            continue  # unsichere Erkennungen sind keine verlässlichen Hindernisse
        disk = mf.CrossSection([h.section]) if h.section is not None else _disk(h.radius)
        hole_bodies.append((f"hole #{h.index}", _prism(disk, h, h.t_lo, h.t_hi)))
    roof_bodies: list[tuple[str, mf.Manifold]] = []

    todo = [h for h in holes]
    for k, hole in enumerate(todo):
        if progress is not None:
            progress(k, len(todo), hole)
        if hole.status == detect.STATUS_FILTERED:
            decisions.append(Decision(hole, False, reason="filtered", detail=hole.reason))
            continue
        if hole.status == detect.STATUS_UNCERTAIN:
            decisions.append(Decision(hole, False, reason=REASON_UNCERTAIN, detail=hole.reason))
            continue
        if selected is not None and hole.index not in selected:
            decisions.append(Decision(hole, False, reason="not selected"))
            continue

        # Lochquerschnitt: echte Facettenkontur, sonst idealer Kreis
        disk = mf.CrossSection([hole.section]) if hole.section is not None else _disk(hole.radius)
        decision = Decision(hole, False)
        others = [b for b in hole_bodies if b[0] != f"hole #{hole.index}"] + roof_bodies
        chain = [shape_override[hole.index]] if shape_override and hole.index in shape_override \
            else settings.shape_chain()
        for shape in chain:
            poly = hole_profile(hole, shape, theta, settings.cap_height_mm)
            if poly is None:
                decision.attempts.append(Attempt(shape, False, REASON_NO_GAIN))
                continue
            cut_cs = mf.CrossSection([poly])
            roof_cs = cut_cs - disk
            lo, hi = hole.t_lo, hole.t_hi
            c_lo, c_hi = _check_range(hole, poly)
            roof = _prism(roof_cs, hole, c_lo, c_hi)
            escape = _beyond_exits(roof - current, hole, c_lo, c_hi, others)
            if _vol(escape) > _tol(_vol(roof)):
                where = _blockers(escape, others)
                decision.attempts.append(Attempt(shape, False, REASON_BREAKTHROUGH + (f" into {where}" if where else " to the outside")))
                continue
            if w > 0:
                band_cs = roof_cs.offset(w, mf.JoinType.Round, 2.0, 64) - disk
                band = _prism(band_cs, hole, c_lo, c_hi)
                thin = _beyond_exits(band - current, hole, c_lo, c_hi, others)
                if _vol(thin) > _tol(_vol(band)):
                    where = _blockers(thin, others)
                    decision.attempts.append(Attempt(shape, False, REASON_WALL + (f" to {where}" if where else " to the outside")))
                    continue
            # Schnittkörper verlängern: durch eine Senkung/Fase hindurch bis zu deren Ende
            # (dasselbe Profil, einfacher Extrude), an freien Enden etwas darüber hinaus.
            t0 = _extend(hole, "lo", cut_cs, current, lo)
            t1 = _extend(hole, "hi", cut_cs, current, hi)
            cut = _prism(cut_cs, hole, t0, t1)
            current = current - cut
            decision.fixable = True
            decision.shape = shape
            decision.cut = cut
            decision.attempts.append(Attempt(shape, True))
            roof_bodies.append((f"roof of hole #{hole.index}", _prism(roof_cs, hole, lo, hi)))
            break
        if not decision.fixable:
            last = decision.attempts[-1] if decision.attempts else None
            reason = last.reason if last else "No shape possible"
            decision.reason = next((r for r in (REASON_BREAKTHROUGH, REASON_WALL) if reason.startswith(r)), reason)
            decision.detail = reason
        decisions.append(decision)
    return decisions, current


def apply_cuts_to_mesh(v: np.ndarray, f: np.ndarray, cuts: list[mf.Manifold]) -> tuple[np.ndarray, np.ndarray]:
    """Schnittkörper (gleiches Koordinatensystem wie v) von einem Mesh abziehen."""
    body = meshutil.to_manifold(v, f)
    if body.status() != mf.Error.NoError or body.is_empty():
        raise ValueError("Mesh is not closed/manifold")
    for c in cuts:
        body = body - c
    return meshutil.from_manifold(body)


def transform_manifold(m: mf.Manifold, m4: np.ndarray) -> mf.Manifold:
    return m.transform(np.asarray(m4, dtype=np.float64)[:3, :4])
