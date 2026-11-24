"""Mesh-Hilfsfunktionen (reines numpy, plus Umwandlung nach/von manifold3d)."""
from __future__ import annotations

import numpy as np


def apply_matrix(m4: np.ndarray, pts: np.ndarray) -> np.ndarray:
    """Affine 4x4-Matrix (Spaltenvektor-Konvention wie Eigen/Orca) auf Punkte (N,3) anwenden."""
    m4 = np.asarray(m4, dtype=np.float64)
    pts = np.asarray(pts, dtype=np.float64)
    return pts @ m4[:3, :3].T + m4[:3, 3]


def is_mirroring(m4: np.ndarray) -> bool:
    return float(np.linalg.det(np.asarray(m4, dtype=np.float64)[:3, :3])) < 0.0


def transform_mesh(m4: np.ndarray, v: np.ndarray, f: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Mesh transformieren; bei Spiegelung die Dreiecksorientierung umdrehen."""
    v2 = apply_matrix(m4, v)
    f2 = np.asarray(f, dtype=np.int64)
    if is_mirroring(m4):
        f2 = f2[:, ::-1].copy()
    return v2, f2


def weld(v: np.ndarray, f: np.ndarray, tol: float = 1e-5) -> tuple[np.ndarray, np.ndarray]:
    """Doppelte Vertices zusammenführen und degenerierte Dreiecke entfernen."""
    v = np.asarray(v, dtype=np.float64)
    f = np.asarray(f, dtype=np.int64)
    if len(v) == 0:
        return v, f
    key = np.round(v / tol).astype(np.int64)
    _, first, inverse = np.unique(key, axis=0, return_index=True, return_inverse=True)
    inverse = inverse.reshape(-1)
    v2 = v[first]
    f2 = inverse[f]
    ok = (f2[:, 0] != f2[:, 1]) & (f2[:, 1] != f2[:, 2]) & (f2[:, 0] != f2[:, 2])
    return v2, f2[ok]


def face_normals(v: np.ndarray, f: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Einheitsnormalen und Flächen je Dreieck."""
    a, b, c = v[f[:, 0]], v[f[:, 1]], v[f[:, 2]]
    cr = np.cross(b - a, c - a)
    ln = np.linalg.norm(cr, axis=1)
    n = np.zeros_like(cr)
    nz = ln > 1e-15
    n[nz] = cr[nz] / ln[nz, None]
    return n, 0.5 * ln


def edge_face_pairs(f: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Kanten mit genau zwei angrenzenden Dreiecken.

    Rückgabe: (pairs (K,2) Face-Indizes, edges (K,2) Vertex-Indizes)."""
    m = len(f)
    e = np.concatenate([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]], axis=0)
    face_of = np.concatenate([np.arange(m)] * 3)
    es = np.sort(e, axis=1)
    _, inv, counts = np.unique(es, axis=0, return_inverse=True, return_counts=True)
    inv = inv.reshape(-1)
    order = np.argsort(inv, kind="stable")
    inv_sorted = inv[order]
    starts = np.searchsorted(inv_sorted, np.arange(len(counts)))
    two = np.nonzero(counts == 2)[0]
    i0 = order[starts[two]]
    i1 = order[starts[two] + 1]
    pairs = np.stack([face_of[i0], face_of[i1]], axis=1)
    edges = es[i0]
    return pairs, edges


def connected_components(n_items: int, pairs: np.ndarray) -> np.ndarray:
    """Komponenten-Label je Element (Union-Find)."""
    parent = np.arange(n_items)

    def find(x: int) -> int:
        root = x
        while parent[root] != root:
            root = parent[root]
        while parent[x] != root:
            parent[x], x = root, parent[x]
        return root

    for a, b in pairs:
        ra, rb = find(int(a)), find(int(b))
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)
    labels = np.array([find(i) for i in range(n_items)])
    _, labels = np.unique(labels, return_inverse=True)
    return labels.reshape(-1)


def points_inside(v: np.ndarray, f: np.ndarray, pts: np.ndarray) -> np.ndarray:
    """Punkt-in-Körper-Test per Strahl-Parität (drei Richtungen, Mehrheitsentscheid)."""
    a, b, c = v[f[:, 0]], v[f[:, 1]], v[f[:, 2]]
    e1, e2 = b - a, c - a
    dirs = np.array([[0.5773, 0.5774, 0.5775], [-0.3134, 0.8121, -0.4923], [0.7071, -0.6, 0.3742]])
    dirs /= np.linalg.norm(dirs, axis=1, keepdims=True)
    result = np.zeros(len(pts), dtype=bool)
    for i, p in enumerate(np.asarray(pts, dtype=np.float64)):
        votes = 0
        for d in dirs:
            h = np.cross(d, e2)
            det = np.einsum("ij,ij->i", e1, h)
            ok = np.abs(det) > 1e-12
            inv = np.zeros_like(det)
            inv[ok] = 1.0 / det[ok]
            s = p - a
            u = np.einsum("ij,ij->i", s, h) * inv
            q = np.cross(s, e1)
            w = (q @ d) * inv
            t = np.einsum("ij,ij->i", e2, q) * inv
            hit = ok & (u >= 0) & (w >= 0) & (u + w <= 1) & (t > 1e-9)
            votes += int(np.count_nonzero(hit)) % 2
        result[i] = votes >= 2
    return result


def ray_first_hit(v: np.ndarray, f: np.ndarray, origin: np.ndarray, direction: np.ndarray,
                  t_min: float = 1e-6) -> float:
    """Abstand bis zum ersten Dreieck entlang des Strahls (inf, wenn keins getroffen wird)."""
    a, b, c = v[f[:, 0]], v[f[:, 1]], v[f[:, 2]]
    e1, e2 = b - a, c - a
    d = np.asarray(direction, np.float64)
    h = np.cross(d, e2)
    det = np.einsum("ij,ij->i", e1, h)
    ok = np.abs(det) > 1e-12
    inv = np.zeros_like(det)
    inv[ok] = 1.0 / det[ok]
    s = np.asarray(origin, np.float64) - a
    u = np.einsum("ij,ij->i", s, h) * inv
    q = np.cross(s, e1)
    w = (q @ d) * inv
    t = np.einsum("ij,ij->i", e2, q) * inv
    hit = ok & (u >= 0) & (w >= 0) & (u + w <= 1) & (t > t_min)
    return float(t[hit].min()) if hit.any() else float("inf")


def to_manifold(v: np.ndarray, f: np.ndarray):
    """numpy-Mesh -> manifold3d.Manifold (float64)."""
    import manifold3d as mf

    mesh = mf.Mesh64(
        vert_properties=np.ascontiguousarray(v, dtype=np.float64),
        tri_verts=np.ascontiguousarray(f, dtype=np.uint64),
    )
    try:
        mesh.merge()
    except Exception:  # ältere Versionen ohne merge(): Mesh bleibt wie geliefert
        pass
    return mf.Manifold(mesh)


def from_manifold(m) -> tuple[np.ndarray, np.ndarray]:
    mesh = m.to_mesh64()
    v = np.asarray(mesh.vert_properties, dtype=np.float64)[:, :3]
    f = np.asarray(mesh.tri_verts, dtype=np.int64)
    return v.copy(), f.copy()


def mesh_volume(v: np.ndarray, f: np.ndarray) -> float:
    a, b, c = v[f[:, 0]], v[f[:, 1]], v[f[:, 2]]
    return float(np.einsum("ij,ij->i", a, np.cross(b, c)).sum() / 6.0)


def is_closed(f: np.ndarray) -> bool:
    """Jede Kante genau zweimal und gegenläufig vorhanden."""
    e = np.concatenate([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]], axis=0)
    fwd = {tuple(x) for x in e.tolist()}
    if len(fwd) != len(e):
        return False
    return all((b, a) in fwd for a, b in fwd)
