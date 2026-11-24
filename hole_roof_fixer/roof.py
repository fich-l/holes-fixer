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
REASON_BREAKTHROUGH = "Durchbruch"
REASON_WALL = "Wandstärke"
REASON_UNCERTAIN = "unsichere Erkennung"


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


FLARE_STEP_MM = 0.2          # Scheibenabstand in der Senkung
FLARE_CLEARANCE_MM = 0.05    # Dach in der Senkung sitzt auf einem um so viel größeren Kreis
FLARE_EDGE_MM = 0.15         # Prüfabstand zum Übergang Zylinder/Senkung
FLARE_OVERSHOOT_MM = 0.3     # Überstand des Schnitts über das offene Senkungsende


def _flare_t(hole: detect.Hole, end: str, d: float) -> float:
    return hole.t_lo - d if end == "lo" else hole.t_hi + d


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


def _to_world(poly: np.ndarray, hole: detect.Hole, t: float) -> np.ndarray:
    f = _frame(hole, t)
    return np.column_stack([poly, np.zeros(len(poly))]) @ f[:, :3].T + f[:, 3]


def flare_sections(solid: mf.Manifold, hole: detect.Hole, end: str, length: float, r_end: float):
    """Hohlraumkontur der Senkung in Scheiben: Liste (d, obere Kontur (N,2), ganzer Hohlraum
    als CrossSection, seitlich offen?).

    Die Kontur stammt aus dem echten Körper, deshalb passt das Dach auch bei schiefen oder
    versetzten Senkungen."""
    f = _frame(hole, hole.t_lo if end == "lo" else hole.t_hi)
    rot = f[:, :3]
    inv = np.hstack([rot.T, (-rot.T @ f[:, 3])[:, None]])
    local = solid.transform(inv)
    zsign = -1.0 if end == "lo" else 1.0
    bound = 1.5 * r_end + 1.0
    box = mf.CrossSection.square((2 * bound, 2 * bound), True)
    upper = mf.CrossSection.square((2 * bound, bound)).translate((-bound, 0.0))
    probe = mf.CrossSection.circle(min(0.1, 0.2 * hole.radius), 16)
    n = max(4, int(math.ceil(length / FLARE_STEP_MM)))
    strip_w = max(0.05, 0.05 * hole.radius)
    strip = mf.CrossSection.square((2 * strip_w, bound)).translate((-strip_w, 0.0))
    out = []
    for d in np.linspace(min(0.02, 0.2 * length), length, n):
        void = box - local.slice(zsign * float(d))
        comp = [c for c in void.decompose() if not (c ^ probe).is_empty()]
        if not comp:
            continue
        whole = comp[0] ^ mf.CrossSection.circle(bound, 128)
        full = whole ^ upper
        top = full ^ strip
        if top.is_empty():
            continue
        rho_top = float(top.bounds()[3])
        clip = full ^ mf.CrossSection.circle(1.02 * rho_top + 0.02, 128)
        polys = [np.asarray(p) for p in clip.to_polygons() if len(p)]
        if not polys:
            continue
        # seitlich offen: Kontur deutlich größer als der Halbkreis mit Deckenradius
        opened = full.area() > 1.3 * 0.5 * math.pi * rho_top ** 2
        out.append((float(d), _hull(np.vstack(polys)), whole, opened))
    return out




def _fit_circle(pts: np.ndarray) -> tuple[float, float, float, float]:
    x, y = pts[:, 0], pts[:, 1]
    A = np.column_stack([x, y, np.ones_like(x)])
    (dd, ee, ff), *_ = np.linalg.lstsq(A, -(x * x + y * y), rcond=None)
    cx, cy = -dd / 2, -ee / 2
    rr = math.sqrt(max(cx * cx + cy * cy - ff, 1e-12))
    return cx, cy, rr, float(np.max(np.abs(np.hypot(x - cx, y - cy) - rr)))


def _flare_cut(hole: detect.Hole, end: str, cone: tuple[float, float], open_end: bool,
               shape: str, theta: float, cap_height: float, roofs: list) -> mf.Manifold:
    """Schnittkörper durch die Senkung: Hülle zweier ähnlicher Dachkappen (Anfang, Ende).

    Pro Scheibe wird ein Kreis an die echte (auch schiefe) Senkung angepasst und linear über die
    Tiefe gemittelt. Das Dach sitzt auf einem um FLARE_CLEARANCE_MM größeren Kreis: Die Flanken
    liegen so überall knapp im Material und schneiden die Senkung nicht schleifend (schleifende
    Schnitte erzeugen Splitter und Streifen). Übrig bleibt ein Absatz von etwa einer Zehntel
    Linienbreite. Alle Flächen des Körpers sind eben.
    """
    d_end = cone[0] + (FLARE_OVERSHOOT_MM if open_end else 0.0)
    ds, cs = [], []
    for d, _pts, full, opened, _rp in roofs:
        if opened:
            break
        polys = [np.asarray(pp) for pp in full.to_polygons() if len(pp)]
        if not polys:
            continue
        P = np.vstack(polys)
        P = P[P[:, 1] >= 0.0]
        if len(P) < 6:
            continue
        cx, cy, rr, dev = _fit_circle(P)
        ds.append(d)
        cs.append((cx, cy, rr, dev))
    k = (cone[1] - hole.radius) / cone[0]
    if len(ds) >= 2:
        A = np.column_stack([np.ones(len(ds)), ds])
        C = np.array(cs)
        coef, *_ = np.linalg.lstsq(A, C[:, :3], rcond=None)
        dev = float(C[:, 3].max())
        at = lambda d: np.array([1.0, d]) @ coef
    else:
        dev = 0.0
        at = lambda d: np.array([0.0, 0.0, hole.radius + k * d])
    clear = max(FLARE_CLEARANCE_MM, 1.5 * dev)
    pts = []
    for d in (0.0, d_end):
        cx, cy, rr = at(d)
        circ = _circle(rr + clear, 128) + np.array([cx, cy])
        cap = roof_cap(circ, shape, theta, cap_height)
        if cap is None:
            return mf.Manifold()
        pts.append(_to_world(cap, hole, _flare_t(hole, end, d)))
    return mf.Manifold.hull_points(np.vstack(pts))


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


def _blockers(escape: mf.Manifold, others: list[tuple[str, mf.Manifold]]) -> str:
    for name, body in others:
        if _vol(escape ^ body) > 1e-4:
            return name
    return ""


def plan_holes(solid: mf.Manifold, holes: list[detect.Hole], settings: Settings,
               selected: set[int] | None = None, progress=None) -> tuple[list[Decision], mf.Manifold]:
    """Löcher nacheinander prüfen und anpassen; Ergebnis ist (Entscheidungen, neuer Körper).

    selected: Indizes (hole.index) der anzupassenden Löcher; None = alle Kandidaten.
    """
    decisions: list[Decision] = []
    current = solid
    w = settings.min_wall_mm
    theta = settings.max_overhang_deg
    # Volumen der vorhandenen Löcher für Grund-Angaben ("in Loch #k")
    hole_bodies = []
    for h in holes:
        disk = mf.CrossSection([h.section]) if h.section is not None else _disk(h.radius)
        hole_bodies.append((f"Loch #{h.index}", _prism(disk, h, h.t_lo, h.t_hi)))
    roof_bodies: list[tuple[str, mf.Manifold]] = []

    todo = [h for h in holes]
    for k, hole in enumerate(todo):
        if progress is not None:
            progress(k, len(todo), hole)
        if hole.status == detect.STATUS_FILTERED:
            decisions.append(Decision(hole, False, reason="gefiltert", detail=hole.reason))
            continue
        if hole.status == detect.STATUS_UNCERTAIN:
            decisions.append(Decision(hole, False, reason=REASON_UNCERTAIN, detail=hole.reason))
            continue
        if selected is not None and hole.index not in selected:
            decisions.append(Decision(hole, False, reason="nicht ausgewählt"))
            continue

        # Lochquerschnitt: echte Facettenkontur, sonst idealer Kreis
        disk = mf.CrossSection([hole.section]) if hole.section is not None else _disk(hole.radius)
        decision = Decision(hole, False)
        others = [b for b in hole_bodies if b[0] != f"Loch #{hole.index}"] + roof_bodies
        for shape in settings.shape_chain():
            poly = hole_profile(hole, shape, theta, settings.cap_height_mm)
            if poly is None:
                continue
            cut_cs = mf.CrossSection([poly])
            roof_cs = cut_cs - disk
            lo, hi = hole.t_lo, hole.t_hi
            c_lo, c_hi = _check_range(hole, poly)
            poly_of = lambda rr, _s=shape: roof_profile(_s, rr, theta, settings.cap_height_mm)

            flares = []
            for e, c, op in (("lo", hole.cone_lo, hole.cone_open_lo), ("hi", hole.cone_hi, hole.cone_open_hi)):
                if c is None:
                    continue
                secs = flare_sections(current, hole, e, c[0], c[1])
                roofs = [(d, pts, full, opened, roof_cap(pts, shape, theta, settings.cap_height_mm))
                         for d, pts, full, opened in secs]
                roofs = [r_ for r_ in roofs if r_[4] is not None]
                flares.append((e, c, op, roofs))
            roof = _prism(roof_cs, hole, c_lo, c_hi)
            f_roof, f_band = [], []
            for e, c, op, roofs in flares:
                d_chk = c[0] * (0.75 if op else 1.0)
                for d, pts, full, opened, rp in roofs:
                    if d > d_chk or opened:
                        break  # Austrittszone der Senkung: dort ragt das Dach zwangsläufig ins Freie
                    rcs = mf.CrossSection([rp]) - full
                    # Scheibe nur zum Zylinder hin: dort ist die Senkung enger als bei d
                    step = min(FLARE_STEP_MM, d)
                    t_a = _flare_t(hole, e, d) - (0.0 if e == "lo" else step)
                    f_roof.append(_prism(rcs, hole, t_a, t_a + step))
                    if w > 0:
                        bcs = rcs.offset(w, mf.JoinType.Round, 2.0, 64) - full
                        f_band.append(_prism(bcs, hole, t_a, t_a + step))
            f_roof = mf.Manifold.batch_boolean(f_roof, mf.OpType.Add) if f_roof else mf.Manifold()
            escape = roof - current
            f_escape = f_roof - current
            if (_vol(escape) > _tol(_vol(roof))
                    or _vol(f_escape) > 0.02 * _vol(f_roof) + _tol(0)):
                where = _blockers(escape + f_escape, others)
                decision.attempts.append(Attempt(shape, False, REASON_BREAKTHROUGH + (f" in {where}" if where else " nach außen")))
                continue
            if w > 0:
                band_cs = roof_cs.offset(w, mf.JoinType.Round, 2.0, 64) - disk
                band = _prism(band_cs, hole, c_lo, c_hi)
                thin = band - current
                f_band = mf.Manifold.batch_boolean(f_band, mf.OpType.Add) if f_band else mf.Manifold()
                f_thin = f_band - current
                if _vol(thin) > _tol(_vol(band)) or _vol(f_thin) > 0.02 * _vol(f_band) + _tol(0):
                    where = _blockers(thin + f_thin, others)
                    decision.attempts.append(Attempt(shape, False, REASON_WALL + (f" zu {where}" if where else " zur Außenfläche")))
                    continue
            # Schnittkörper an freien Enden etwas verlängern (sauberer Austritt)
            ext_lo = _prism(cut_cs, hole, lo - END_MARGIN_MM, lo)
            ext_hi = _prism(cut_cs, hole, hi, hi + END_MARGIN_MM)
            t0 = lo - END_MARGIN_MM if hole.cone_lo is None and _vol(ext_lo ^ current) < _tol(0) else lo
            t1 = hi + END_MARGIN_MM if hole.cone_hi is None and _vol(ext_hi ^ current) < _tol(0) else hi
            cut = _prism(cut_cs, hole, t0, t1)
            for e, c, op, roofs in flares:
                cut = cut + _flare_cut(hole, e, c, op, shape, theta, settings.cap_height_mm, roofs)
            current = current - cut
            decision.fixable = True
            decision.shape = shape
            decision.cut = cut
            decision.attempts.append(Attempt(shape, True))
            roof_bodies.append((f"Dach von Loch #{hole.index}", _prism(roof_cs, hole, lo, hi) + f_roof))
            break
        if not decision.fixable:
            last = decision.attempts[-1] if decision.attempts else None
            reason = last.reason if last else "keine Form möglich"
            decision.reason = reason.split(" ")[0]
            decision.detail = reason
        decisions.append(decision)
    return decisions, current


def apply_cuts_to_mesh(v: np.ndarray, f: np.ndarray, cuts: list[mf.Manifold]) -> tuple[np.ndarray, np.ndarray]:
    """Schnittkörper (gleiches Koordinatensystem wie v) von einem Mesh abziehen."""
    body = meshutil.to_manifold(v, f)
    if body.status() != mf.Error.NoError or body.is_empty():
        raise ValueError("Mesh ist nicht geschlossen/manifold")
    for c in cuts:
        body = body - c
    return meshutil.from_manifold(body)


def transform_manifold(m: mf.Manifold, m4: np.ndarray) -> mf.Manifold:
    return m.transform(np.asarray(m4, dtype=np.float64)[:3, :4])
