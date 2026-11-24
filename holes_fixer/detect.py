"""Erkennung runder Löcher mit kritisch überhängender Decke.

Eingabe ist ein geschlossenes Dreiecksnetz in Weltkoordinaten (Z nach oben,
so wie das Objekt auf der Platte liegt). Ablauf:

1. Dreiecke über "weiche" Kanten (Normalenwinkel < 50°) zu Regionen verbinden.
2. Pro Region die Achse als kleinsten Eigenvektor der flächengewichteten
   Normalen-Kovarianz bestimmen, Dreiecke mit Normalenanteil entlang der Achse
   verwerfen und neu zerlegen, bis die Region stabil ist.
3. Kreisfit der Region-Vertices in der Ebene senkrecht zur Achse.
4. Konkav (Normalen zeigen zur Achse = Loch) oder konvex (Zapfen).
5. Überhang aus den echten Facettennormalen, Enden (offen/geschlossen) per
   Punkt-in-Körper-Test.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from . import meshutil
from .settings import Settings

SMOOTH_CREASE_DEG = 50.0      # Lochsegmente bis 8 Stück gelten als zusammenhängend
AXIAL_NORMAL_TOL_DEG = 12.0   # Normalen müssen fast senkrecht zur Achse stehen
FULL_RING_MAX_GAP_DEG = 75.0  # größte Lücke der Normalenrichtungen bei vollem Ring
MIN_PARTIAL_ARC_DEG = 180.0   # darunter: kein Loch (z. B. Kehle/Hohlkehle)
MAX_FIT_RESIDUAL = 0.03       # relativer RMS-Fehler des Kreisfits

STATUS_CANDIDATE = "candidate"   # kritisch, Form wird geprüft
STATUS_UNCERTAIN = "uncertain"   # kritisch, aber Erkennung unsicher
STATUS_FILTERED = "filtered"     # kritisch, aber ausgeschlossen (Durchmesserfilter, oben offen)
REASON_OPEN_TOP = "oben offen – kein Dach nötig"
MAX_NONHOLE_RESIDUAL = 3 * 0.03  # darüber ist die Fläche kein Loch (z. B. große Innenrundung)


@dataclass
class Hole:
    axis: np.ndarray            # Einheitsvektor der Lochachse
    center: np.ndarray          # Punkt auf der Achse (t = 0)
    radius: float               # Umkreisradius der Lochfacetten
    t_lo: float                 # Ausdehnung der Lochwand entlang der Achse
    t_hi: float
    end_lo: float               # innere Grenze der Austrittszone am unteren Ende
    end_hi: float               # innere Grenze der Austrittszone am oberen Ende
    up: np.ndarray              # Dachrichtung (Projektion von +Z in die Querschnittsebene)
    side: np.ndarray
    overhang_deg: float
    segments: int
    arc_deg: float
    fit_residual: float
    open_lo: bool = True
    open_hi: bool = True
    face_ids: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.int64))
    status: str = STATUS_CANDIDATE
    reason: str = ""
    index: int = 0
    # Koaxiale Senkung/Fase an einem Ende: (Länge entlang der Achse nach außen, Endradius)
    cone_lo: tuple[float, float] | None = None
    cone_hi: tuple[float, float] | None = None
    cone_open_lo: bool = True
    cone_open_hi: bool = True
    # Echter Lochquerschnitt (konvexe Hülle der Wandvertices in side/up-Koordinaten)
    section: np.ndarray | None = None

    @property
    def diameter(self) -> float:
        return 2.0 * self.radius

    @property
    def depth(self) -> float:
        return self.t_hi - self.t_lo

    @property
    def through(self) -> bool:
        return self.open_lo and self.open_hi

    @property
    def tilt_deg(self) -> float:
        """Neigung der Achse gegen die Waagerechte."""
        return math.degrees(math.asin(min(1.0, abs(float(self.axis[2])))))

    @property
    def azimuth_deg(self) -> float:
        """Richtung der Achse in der XY-Ebene (0° = X, 90° = Y), auf 0..180° gefaltet."""
        az = math.degrees(math.atan2(float(self.axis[1]), float(self.axis[0])))
        return az % 180.0

    def point(self, t: float) -> np.ndarray:
        return self.center + t * self.axis


def _axis_from_normals(n: np.ndarray, w: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    m = (n * w[:, None]).T @ n
    vals, vecs = np.linalg.eigh(m)
    return vecs[:, 0], vals


def _max_gap_deg(angles: np.ndarray) -> float:
    if len(angles) == 0:
        return 360.0
    a = np.sort(np.mod(angles, 2 * math.pi))
    gaps = np.diff(np.concatenate([a, [a[0] + 2 * math.pi]]))
    return math.degrees(float(gaps.max()))


def _fit_circle(x: np.ndarray, y: np.ndarray) -> tuple[float, float, float, float]:
    a = np.stack([x, y, np.ones_like(x)], axis=1)
    b = -(x * x + y * y)
    (d, e, f), *_ = np.linalg.lstsq(a, b, rcond=None)
    cx, cy = -d / 2.0, -e / 2.0
    r2 = cx * cx + cy * cy - f
    if r2 <= 0:
        return cx, cy, 0.0, float("inf")
    r = math.sqrt(r2)
    dist = np.hypot(x - cx, y - cy)
    residual = float(np.sqrt(np.mean((dist - r) ** 2)) / r)
    return float(cx), float(cy), r, residual


def _crease_axes(v: np.ndarray, faces: np.ndarray, crease_edges: np.ndarray,
                 crease_faces: np.ndarray, max_axes: int = 8) -> list[np.ndarray]:
    """Achskandidaten aus den Knickkanten einer Region.

    Bei einem facettierten Zylinder laufen die Knickkanten zwischen den Segmenten parallel zur
    Achse. Das trägt auch dann, wenn der Zylinder über eine flache Kante (z. B. 45°-Senkung)
    mit Nachbarflächen zu einer Region verschmolzen ist und die Normalen-PCA danebenliegt."""
    if len(crease_edges) == 0:
        return []
    inside = np.isin(crease_faces, faces).all(axis=1)
    e = crease_edges[inside]
    if len(e) < 4:
        return []
    d = v[e[:, 1]] - v[e[:, 0]]
    length = np.linalg.norm(d, axis=1)
    ok = length > 1e-9
    d, length = d[ok] / length[ok, None], length[ok]
    cos_same = math.cos(math.radians(5.0))
    axes = []
    left = np.ones(len(d), bool)
    while left.sum() >= 4 and len(axes) < max_axes:
        sim = np.abs(d[left] @ d[left].T) > cos_same
        support = sim.astype(float) @ length[left]
        best = int(np.argmax(support))
        members = sim[best]
        if members.sum() < 4:
            break
        group = d[left][members]
        group = group * np.sign(group @ group[0])[:, None]
        axis = group.mean(axis=0)
        axes.append(axis / np.linalg.norm(axis))
        left[np.nonzero(left)[0][members]] = False
    return axes


def _refined_regions(n: np.ndarray, area: np.ndarray, faces: np.ndarray, adj: dict[int, list[int]],
                     extra_axes: list[np.ndarray] = ()):
    """Region solange von achsparallelen Normalen befreien und neu zerlegen, bis stabil.

    `extra_axes` sind zusätzliche Achskandidaten (aus Knickkanten); für jeden wird die Region
    auf die dazu senkrechten Facetten reduziert und separat weiterverfolgt."""
    cos_tol = math.sin(math.radians(AXIAL_NORMAL_TOL_DEG))
    stack = [(faces, 0)]
    for axis in extra_axes:
        keep = np.abs(n[faces] @ axis) < cos_tol
        if keep.any() and not keep.all():
            stack.extend((comp, 1) for comp in _split(faces[keep], adj))
    seen: set[tuple[int, ...]] = set()
    while stack:
        idx, depth = stack.pop()
        if len(idx) < 4 or depth > 6:
            continue
        key = tuple(idx.tolist())
        if key in seen:
            continue
        seen.add(key)
        axis, vals = _axis_from_normals(n[idx], area[idx])
        total = float(vals.sum())
        if total <= 0 or vals[1] < 0.05 * total:
            continue  # eben oder nur schwach gekrümmt
        keep = np.abs(n[idx] @ axis) < cos_tol
        if keep.all():
            yield idx, axis
            continue
        kept = idx[keep]
        for comp in _split(kept, adj):
            stack.append((comp, depth + 1))


def _split(idx: np.ndarray, adj: dict[int, list[int]]) -> list[np.ndarray]:
    members = set(int(i) for i in idx)
    out = []
    while members:
        seed = members.pop()
        comp = [seed]
        todo = [seed]
        while todo:
            cur = todo.pop()
            for nb in adj.get(cur, ()):
                if nb in members:
                    members.remove(nb)
                    comp.append(nb)
                    todo.append(nb)
        out.append(np.array(sorted(comp), dtype=np.int64))
    return out


def detect_holes(v: np.ndarray, f: np.ndarray, settings: Settings) -> list[Hole]:
    """Kritische, unsichere und gefilterte Löcher eines geschlossenen Weltkoordinaten-Meshes."""
    v, f = meshutil.weld(v, f)
    if len(f) == 0:
        return []
    n, area = meshutil.face_normals(v, f)
    valid = area > 1e-12
    pairs, edges = meshutil.edge_face_pairs(f)
    dots = np.einsum("ij,ij->i", n[pairs[:, 0]], n[pairs[:, 1]])
    smooth = (dots > math.cos(math.radians(SMOOTH_CREASE_DEG))) & valid[pairs[:, 0]] & valid[pairs[:, 1]]
    sp = pairs[smooth]
    creased = smooth & (dots < math.cos(math.radians(2.0)))
    crease_faces, crease_edges = pairs[creased], edges[creased]

    adj: dict[int, list[int]] = {}
    for a, b in sp.tolist():
        adj.setdefault(a, []).append(b)
        adj.setdefault(b, []).append(a)

    labels = meshutil.connected_components(len(f), sp)
    order = np.argsort(labels, kind="stable")
    bounds = np.searchsorted(labels[order], np.arange(labels.max() + 2))
    regions = [order[bounds[i]:bounds[i + 1]] for i in range(labels.max() + 1)]

    threshold = settings.max_overhang_deg
    holes: list[Hole] = []
    for region in regions:
        region = region[valid[region]]
        if len(region) < 4:
            continue
        extra = _crease_axes(v, region, crease_edges, crease_faces)
        for idx, axis in _refined_regions(n, area, region, adj, extra):
            hole = _analyse_region(v, f, n, area, idx, axis, threshold)
            if hole is not None:
                holes.append(hole)
    holes = _dedupe(holes)

    # Enden bestimmen (Punkt-in-Körper-Test), Senkungen suchen und Filter anwenden
    all_adj: dict[int, list[int]] = {}
    for a, b in pairs.tolist():
        all_adj.setdefault(a, []).append(b)
        all_adj.setdefault(b, []).append(a)
    for hole in holes:
        hole.open_lo, hole.open_hi = _open_ends(v, f, hole)
        if hole.status == STATUS_CANDIDATE:
            for end in ("lo", "hi"):
                if getattr(hole, f"open_{end}"):
                    cone = _find_cone(v, f, n, all_adj, hole, end)
                    if cone is not None:
                        setattr(hole, f"cone_{end}", cone)
                        setattr(hole, f"cone_open_{end}", _cone_open(v, f, hole, end, cone))
        if hole.status == STATUS_CANDIDATE and _open_top(v, f, hole):
            hole.status, hole.reason = STATUS_FILTERED, REASON_OPEN_TOP
        if hole.status == STATUS_CANDIDATE:
            d = hole.diameter
            if settings.min_diameter_enabled and d < settings.min_diameter_mm - 1e-9:
                hole.status, hole.reason = STATUS_FILTERED, f"Durchmesser unter {settings.min_diameter_mm:g} mm"
            elif settings.max_diameter_enabled and d > settings.max_diameter_mm + 1e-9:
                hole.status, hole.reason = STATUS_FILTERED, f"Durchmesser über {settings.max_diameter_mm:g} mm"

    holes.sort(key=lambda h: (-h.center[2], h.center[0], h.center[1]))
    for i, hole in enumerate(holes, 1):
        hole.index = i
    return holes


CONE_MIN_SLOPE = math.tan(math.radians(15.0))   # flacher: eher Lochwand-Toleranz als Senkung
CONE_MAX_SLOPE = math.tan(math.radians(75.0))   # steiler: eher Planfläche (Stufenbohrung)


def _find_cone(v, f, n, adj, hole: Hole, end: str) -> tuple[float, float] | None:
    """Sich nach außen aufweitende Fläche (Senkung/Fase) am Lochende suchen.

    Gesucht werden zusammenhängende Facetten, die an den Lochrand anschließen, zur Achse
    und zur Öffnung hin zeigen und deren Steigung dρ/dd zwischen 15° und 75° liegt. Die
    Senkung muss kein exakter Kegel sein (bei schräger Austrittsfläche ist sie es oft nicht).
    Maßgeblich für das Dach ist die Mantellinie oben (Richtung `up`): Rückgabe ist
    (Länge entlang der Achse, Radius am Ende) oder None."""
    sign = -1.0 if end == "lo" else 1.0
    t_end = hole.t_lo if end == "lo" else hole.t_hi
    r = hole.radius
    tol = max(0.05, 0.03 * r)

    def geom(fi):
        p = v[f[fi]] - hole.center
        t = p @ hole.axis
        rad = p - np.outer(t, hole.axis)
        return sign * (t - t_end), np.linalg.norm(rad, axis=1), rad

    def flaring(fi):
        nn = n[fi]
        c = v[f[fi]].mean(axis=0) - hole.center
        rad = c - (c @ hole.axis) * hole.axis
        rl = np.linalg.norm(rad)
        if rl < 1e-9:
            return False
        n_rad = float(nn @ rad) / rl
        n_ax = sign * float(nn @ hole.axis)
        if n_rad > -0.1 or n_ax <= 0:   # zeigt zur Achse und zur Öffnung hin
            return False
        if not CONE_MIN_SLOPE <= n_ax / -n_rad <= CONE_MAX_SLOPE:
            return False
        d, rho, _ = geom(fi)
        return d.min() > -tol and rho.min() > r - tol

    hole_faces = set(hole.face_ids.tolist())
    rim = [fi for fi in hole_faces if geom(fi)[0].max() > -tol]
    todo = [nb for fi in rim for nb in adj.get(fi, ()) if nb not in hole_faces and flaring(nb)]
    accepted = set(todo)
    while todo:
        cur = todo.pop()
        for nb in adj.get(cur, ()):
            if nb not in accepted and nb not in hole_faces and flaring(nb):
                accepted.add(nb)
                todo.append(nb)
    if len(accepted) < 3:
        return None
    acc = np.array(sorted(accepted))
    # Die Senkung muss die Decke abdecken (±45° um die Dachrichtung); unten darf sie fehlen
    cent = v[f[acc]].mean(axis=1) - hole.center
    az = np.degrees(np.arctan2(cent @ hole.side, cent @ hole.up))
    top_az = np.sort(az[np.abs(az) <= 60.0])
    if len(top_az) < 2 or top_az[0] > -40.0 or top_az[-1] < 40.0 or np.diff(top_az).max() > 30.0:
        return None
    # Mantellinie oben: Steigung und Länge an den Vertices nahe der Dachrichtung
    pts = []
    for fi in acc:
        d, rho, rad = geom(fi)
        for di, ri, vi in zip(d, rho, rad):
            if ri > 1e-9:
                pts.append((di, ri, math.degrees(math.acos(float(np.clip((vi @ hole.up) / ri, -1, 1))))))
    pts = np.array(pts)
    for lim in (10.0, 25.0):
        top = pts[(pts[:, 2] <= lim) & (pts[:, 0] > 0.1)]
        if len(top):
            break
    else:
        return None
    k = float(np.median((top[:, 1] - r) / top[:, 0]))
    length = float(top[:, 0].max())
    if length < 0.05 or not CONE_MIN_SLOPE <= k <= CONE_MAX_SLOPE:
        return None
    return length, r + k * length


def _cone_open(v, f, hole: Hole, end: str, cone: tuple[float, float]) -> bool:
    """Öffnet sich der Kegel an seinem äußeren Ende ins Freie?"""
    sign = -1.0 if end == "lo" else 1.0
    t_end = (hole.t_lo if end == "lo" else hole.t_hi) + sign * (cone[0] + max(0.2, 0.05 * cone[1]))
    rr = 0.5 * cone[1]
    pts = np.array([hole.point(t_end) + o for o in
                    (np.zeros(3), rr * hole.side, -rr * hole.side, rr * hole.up, -rr * hole.up)])
    return int(meshutil.points_inside(v, f, pts).sum()) <= 2


def _hull2d(points: np.ndarray) -> np.ndarray:
    """Konvexe Hülle (gegen den Uhrzeigersinn), Punkte näher als 1 µm zusammengefasst."""
    pts = np.unique(np.round(points, 6), axis=0)
    pts = pts[np.lexsort((pts[:, 1], pts[:, 0]))]
    if len(pts) < 3:
        return pts

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower: list = []
    for q in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], q) <= 1e-12:
            lower.pop()
        lower.append(q)
    upper: list = []
    for q in pts[::-1]:
        while len(upper) >= 2 and cross(upper[-2], upper[-1], q) <= 1e-12:
            upper.pop()
        upper.append(q)
    return np.array(lower[:-1] + upper[:-1])


def _end_zones(tri: np.ndarray, axis: np.ndarray, up: np.ndarray, side: np.ndarray,
               n_bins: int = 72) -> tuple[float, float]:
    """Innerste Lage der beiden Endkurven der Lochwand über alle Winkel.

    Die Wand wird abgerollt (Winkel, Achslage). Für jede Winkellinie wird ermittelt, wie weit die
    Dreiecke sie entlang der Achse abdecken (Schnitt Dreieck / Linie), nicht nur wo Ecken liegen:
    Lange Dreiecke haben ihre Ecken an beiden Enden oft bei verschiedenen Winkeln.
    tri: (K,3,3) Dreiecke relativ zur Lochmitte. Rückgabe (end_lo, end_hi) in Achskoordinaten."""
    t = tri @ axis                                              # (K,3)
    a = np.degrees(np.arctan2(tri @ side, tri @ up))            # (K,3) in (-180, 180]
    # Dreiecke über die ±180°-Naht zusammenhängend machen
    a = np.where(a - a[:, :1] > 180, a - 360, np.where(a - a[:, :1] < -180, a + 360, a))
    centers = (np.arange(n_bins) + 0.5) * 360.0 / n_bins - 180.0
    lo = np.full(n_bins, np.inf)
    hi = np.full(n_bins, -np.inf)
    for k in range(len(tri)):
        ak, tk = a[k], t[k]
        amin, amax = ak.min(), ak.max()
        for shift in (-360.0, 0.0, 360.0):
            sel = np.nonzero((centers + shift >= amin) & (centers + shift <= amax))[0]
            for b in sel:
                x = centers[b] + shift
                ts = []
                for i, j in ((0, 1), (1, 2), (2, 0)):
                    a0, a1 = ak[i], ak[j]
                    if (a0 - x) * (a1 - x) <= 0 and a0 != a1:
                        ts.append(tk[i] + (x - a0) / (a1 - a0) * (tk[j] - tk[i]))
                    elif a0 == a1 == x:
                        ts += [tk[i], tk[j]]
                if ts:
                    lo[b] = min(lo[b], min(ts))
                    hi[b] = max(hi[b], max(ts))
    ok = np.isfinite(lo)
    if not ok.any():
        return float(t.min()), float(t.max())
    return float(lo[ok].max()), float(hi[ok].min())


def _dedupe(holes: list[Hole]) -> list[Hole]:
    """Löcher mit überlappenden Facetten nur einmal behalten (das größere / sicherere)."""
    rank = {STATUS_CANDIDATE: 0, STATUS_UNCERTAIN: 1}
    holes = sorted(holes, key=lambda h: (rank.get(h.status, 2), -len(h.face_ids)))
    used: set[int] = set()
    out = []
    for h in holes:
        ids = set(h.face_ids.tolist())
        if ids & used:
            continue
        used |= ids
        out.append(h)
    return out


def _analyse_region(v, f, n, area, idx, axis, threshold_deg) -> Hole | None:
    axis = axis / np.linalg.norm(axis)
    # Achse eindeutig ausrichten (größte Komponente positiv)
    if axis[int(np.argmax(np.abs(axis)))] < 0:
        axis = -axis

    # Überhang aus den echten Facettennormalen
    nz = -n[idx, 2]
    overhang = math.degrees(math.asin(float(np.clip(nz.max(), 0.0, 1.0))))
    critical = overhang > threshold_deg + 0.5
    if not critical:
        return None

    z = np.array([0.0, 0.0, 1.0])
    up = z - (z @ axis) * axis
    if np.linalg.norm(up) < 1e-6:
        return None  # senkrechte Achse
    up /= np.linalg.norm(up)
    side = np.cross(up, axis)

    vid = np.unique(f[idx].reshape(-1))
    p = v[vid]
    c0 = p.mean(axis=0)
    x = (p - c0) @ side
    y = (p - c0) @ up
    cx, cy, r, residual = _fit_circle(x, y)
    center = c0 + cx * side + cy * up
    t = (p - center) @ axis
    t_lo, t_hi = float(t.min()), float(t.max())
    center = center + 0.5 * (t_lo + t_hi) * axis
    t_lo, t_hi = t_lo - 0.5 * (t_lo + t_hi), t_hi - 0.5 * (t_lo + t_hi)
    t = (p - center) @ axis

    # Normalenrichtungen rund um die Achse -> Abdeckung
    nn = n[idx]
    ang_n = np.arctan2(nn @ side, nn @ up)
    gap = _max_gap_deg(ang_n)
    arc = 360.0 - gap if gap > FULL_RING_MAX_GAP_DEG else 360.0
    if arc < MIN_PARTIAL_ARC_DEG:
        return None

    # konkav/konvex: zeigt die Normale zur Achse hin?
    cent = v[f[idx]].mean(axis=1)
    rel = cent - center
    rad = rel - np.outer(rel @ axis, axis)
    rl = np.linalg.norm(rad, axis=1)
    rl[rl < 1e-12] = 1e-12
    inward = np.einsum("ij,ij->i", nn, rad / rl[:, None]) < 0
    w = area[idx]
    concave = float(w[inward].sum() / w.sum())
    if concave < 0.1:
        return None  # Zapfen / Außenzylinder

    # Segmentzahl aus den unterschiedlichen Facettenrichtungen
    ang_v = np.arctan2((p - center) @ side, (p - center) @ up)
    distinct = np.unique(np.round(np.mod(ang_n, 2 * math.pi) / math.radians(1.0)).astype(int) % 360)
    segments = int(len(distinct)) if arc >= 360.0 else 0

    # Austrittszonen: bei schräg austretenden Löchern ist die Endkurve keine Ebene
    # senkrecht zur Achse. end_lo/end_hi = innerste Lage der Endkurve über alle Winkel.
    end_lo, end_hi = _end_zones(v[f[idx]] - center, axis, up, side)
    end_lo, end_hi = max(end_lo, t_lo), min(end_hi, t_hi)
    if end_hi < end_lo:
        end_lo = end_hi = 0.5 * (t_lo + t_hi)

    sec = _hull2d(np.column_stack([(p - center) @ side, (p - center) @ up]))
    hole = Hole(
        section=sec if len(sec) >= 3 else None,
        axis=axis, center=center, radius=float(r), t_lo=t_lo, t_hi=t_hi,
        end_lo=end_lo, end_hi=end_hi, up=up, side=side, overhang_deg=overhang,
        segments=segments, arc_deg=arc, fit_residual=residual, face_ids=idx,
    )
    if residual > MAX_NONHOLE_RESIDUAL:
        return None  # deutlich nicht kreisförmig: kein Loch
    if concave < 0.9:
        hole.status, hole.reason = STATUS_UNCERTAIN, "unsichere Erkennung (Fläche teils konvex)"
    elif residual > MAX_FIT_RESIDUAL:
        hole.status, hole.reason = STATUS_UNCERTAIN, "unsichere Erkennung (Querschnitt nicht kreisförmig)"
    elif arc < 360.0:
        hole.status, hole.reason = STATUS_UNCERTAIN, f"unsichere Erkennung (nur {arc:.0f}° Lochwand gefunden)"
    elif hole.depth < 1e-3:
        return None
    return hole


def _open_top(v, f, hole: Hole) -> bool:
    """Liegt über dem Lochscheitel überwiegend kein Material, hat das Loch keine Decke
    (z. B. Lagerschale, U-Nut, Bohrung durch eine abgeschrägte Kante)."""
    a, b = hole.t_lo, hole.t_hi
    ts = np.linspace(a + 0.1 * (b - a), b - 0.1 * (b - a), 9)
    lift = max(0.3, 0.05 * hole.radius)
    pts = np.array([hole.point(t) + (hole.radius + lift) * hole.up for t in ts])
    return int(meshutil.points_inside(v, f, pts).sum()) < len(pts) / 2


def _open_ends(v, f, hole: Hole) -> tuple[bool, bool]:
    eps = max(0.2, 0.1 * hole.radius)
    r = 0.5 * hole.radius
    offs = [np.zeros(3), r * hole.side, -r * hole.side, r * hole.up, -r * hole.up]
    res = []
    for t_end, sign in ((hole.t_lo, -1.0), (hole.t_hi, 1.0)):
        pts = np.array([hole.point(t_end + sign * eps) + o for o in offs])
        inside = meshutil.points_inside(v, f, pts)
        res.append(int(inside.sum()) <= len(pts) // 2)
    return res[0], res[1]
