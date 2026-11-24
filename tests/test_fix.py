import numpy as np
import pytest

from hole_roof_fixer import meshutil, pipeline, roof
from hole_roof_fixer.settings import Settings

from . import bodies as b


def make_obj(m, matrix=None):
    v, f = b.to_vf(m)
    if matrix is None:
        matrix = np.eye(4)
    # lokale Koordinaten so wählen, dass Instanzmatrix * lokal = Welt
    local = meshutil.apply_matrix(np.linalg.inv(matrix), v)
    part = pipeline.PartInput(0, "teil", local, f, np.eye(4))
    return pipeline.ObjectInput(0, "obj", [part], np.asarray(matrix, float))


def analyse_apply(m, settings=None, matrix=None, select=None):
    s = settings or Settings()
    obj = make_obj(m, matrix)
    an = pipeline.analyse_object(obj, s)
    assert not an.error
    sel = {d.hole.index for d in an.decisions if d.fixable} if select is None else select
    res = pipeline.apply_object(an, s, sel)
    return an, res


def inside_cut_regions(points, decisions, tol=1e-3):
    """True, wenn ein Punkt innerhalb (oder auf) einem der Schnittkörper liegt."""
    out = np.zeros(len(points), bool)
    for d in decisions:
        if not d.fixable:
            continue
        h = d.hole
        rel = points - h.center
        x, y, t = rel @ h.side, rel @ h.up, rel @ h.axis
        poly = roof.hole_profile(h, d.shape, Settings().max_overhang_deg, Settings().cap_height_mm)
        ok = np.ones(len(points), bool)
        for i in range(len(poly)):
            p, q = poly[i], poly[(i + 1) % len(poly)]
            e = q - p
            nrm = np.array([e[1], -e[0]]) / np.linalg.norm(e)
            ok &= (x - p[0]) * nrm[0] + (y - p[1]) * nrm[1] <= tol
        ok &= (t >= h.t_lo - roof.END_MARGIN_MM - tol) & (t <= h.t_hi + roof.END_MARGIN_MM + tol)
        out |= ok
        # Senkung: Dach wächst mit; erlaubt ist die obere Teardrop-Hülle des Senkungsradius
        for end, cone in (("lo", h.cone_lo), ("hi", h.cone_hi)):
            if cone is None:
                continue
            k = (cone[1] - h.radius) / cone[0]
            dd = (h.t_lo - t) if end == "lo" else (t - h.t_hi)
            rho = h.radius + k * np.clip(dd, 0, None)
            inside = (dd >= -tol) & (dd <= cone[0] + roof.END_MARGIN_MM + tol)
            inside &= np.hypot(x, y) <= (rho + roof.FLARE_CLEARANCE_MM) * np.sqrt(2) + 0.1
            out |= inside
    return out


def assert_only_roofs_changed(orig_v, res_v, decisions):
    key = lambda a: {tuple(x) for x in np.round(a, 4).tolist()}
    ko, kr = key(orig_v), key(res_v)
    removed = np.array([p for p in ko - kr]) if ko - kr else np.zeros((0, 3))
    added = np.array([p for p in kr - ko]) if kr - ko else np.zeros((0, 3))
    if len(removed):
        assert inside_cut_regions(removed, decisions).all(), "Vertex außerhalb der Dachbereiche entfernt"
    if len(added):
        assert inside_cut_regions(added, decisions).all(), "Vertex außerhalb der Dachbereiche hinzugefügt"


def check_result(m, res):
    v, f = res.world_mesh()
    assert meshutil.is_closed(f), "Ergebnis nicht wasserdicht"
    man = meshutil.to_manifold(v, f)
    assert man.volume() < m.volume()
    assert_only_roofs_changed(b.to_vf(m)[0], v, res.decisions)
    return v, f


def test_teardrop_on_x_hole():
    m = b.box_with_hole()
    an, res = analyse_apply(m)
    d = res.decisions[0]
    assert d.fixable and d.shape == "teardrop" and not d.fallback
    v, f = check_result(m, res)
    # Spitze bei r/sin(45°) über der Achse
    top = v[(np.abs(v[:, 1] - 15) < 1e-3) & (v[:, 2] < 29)][:, 2].max()
    assert top == pytest.approx(15 + 3 * np.sqrt(2), abs=1e-3)


def test_rotated_and_tilted_get_teardrops():
    for axis in (b.axis_dir(30, 0), b.axis_dir(0, 20)):
        m = b.box_with_hole(axis=axis)
        an, res = analyse_apply(m)
        assert res.decisions[0].fixable and res.decisions[0].shape == "teardrop"
        check_result(m, res)


def test_instance_transform_is_respected():
    # gleiches Weltobjekt, aber lokal anders gelagert (Instanz um Z gedreht + verschoben)
    c, s = np.cos(0.7), np.sin(0.7)
    mat = np.array([[c, -s, 0, 50], [s, c, 0, 20], [0, 0, 1, 0], [0, 0, 0, 1.0]])
    m = b.box_with_hole()
    an, res = analyse_apply(m, matrix=mat)
    assert len(an.holes) == 1 and res.decisions[0].fixable
    check_result(m, res)


def test_blind_hole_roof_ends_at_bottom():
    m = b.box_with_blind_hole(depth=20.0)
    an, res = analyse_apply(m)
    d = res.decisions[0]
    assert d.fixable
    v, f = check_result(m, res)
    roof_pts = v[v[:, 2] > 18.5]               # oberhalb des Kreises (r=3, z=15)
    roof_pts = roof_pts[roof_pts[:, 2] < 25]
    inner = roof_pts[(roof_pts[:, 1] > 14) & (roof_pts[:, 1] < 16)]
    assert inner[:, 0].max() == pytest.approx(20.0, abs=1e-3)


def test_hole_near_top_falls_back():
    m = b.box_with_hole(center=(20, 15, 26.0))
    an, res = analyse_apply(m)
    d = res.decisions[0]
    assert d.fixable and d.shape == "flat" and d.fallback
    assert [a.shape for a in d.attempts] == ["teardrop", "capped", "flat"]
    check_result(m, res)


def test_hole_too_close_to_top_not_fixable():
    m = b.box_with_hole(center=(20, 15, 27.5))
    an, res = analyse_apply(m)
    d = res.decisions[0]
    # Loch ragt oben schon aus dem Block: Teardrop/gekappt brechen durch, das flache Dach
    # läge bündig mit der Oberseite (Restwand 0)
    assert not d.fixable
    assert [a.reason for a in d.attempts] == ["Durchbruch nach außen", "Durchbruch nach außen",
                                              "Wandstärke zur Außenfläche"]
    assert not res.changed


def test_two_stacked_holes_wall_check():
    m = b.box() - b.cylinder(np.array([20, 15, 10.0]), np.array([1.0, 0, 0]), 3, 60) \
        - b.cylinder(np.array([20, 15, 18.0]), np.array([1.0, 0, 0]), 3, 60)
    an, res = analyse_apply(m)
    lower = next(d for d in res.decisions if d.hole.center[2] < 12)
    assert lower.attempts[0].ok is False and lower.attempts[0].reason.startswith(roof.REASON_WALL)
    assert "Loch #" in lower.attempts[0].reason
    check_result(m, res)


def test_new_roofs_checked_against_intermediate_state():
    # Zwei Dachkörper an derselben Stelle: der zweite muss am ersten (bereits
    # abgezogenen) Dach scheitern, nicht am Originalkörper.
    import copy
    from hole_roof_fixer import detect
    m = b.box_with_hole()
    v, f = b.to_vf(m)
    s = Settings()
    h1 = detect.detect_holes(v, f, s)[0]
    h2 = copy.deepcopy(h1)
    h2.index = 2
    decisions, _ = roof.plan_holes(meshutil.to_manifold(v, f), [h1, h2], s)
    assert decisions[0].fixable
    assert not decisions[1].fixable
    assert "Dach von Loch #1" in decisions[1].attempts[0].reason


def test_wall_setting_changes_result():
    m = b.box_with_hole(center=(20, 15, 25.3))
    _, res = analyse_apply(m, Settings(min_wall_mm=0.2))
    assert res.decisions[0].shape == "teardrop"
    _, res = analyse_apply(m, Settings(min_wall_mm=0.8))
    assert res.decisions[0].shape == "capped"


def test_preferred_shape_flat():
    m = b.box_with_hole()
    _, res = analyse_apply(m, Settings(shape="flat"))
    assert res.decisions[0].shape == "flat"
    check_result(m, res)


def test_unselected_hole_unchanged():
    m = b.box_with_hole()
    an, res = analyse_apply(m, select=set())
    assert not res.changed
    assert res.decisions[0].reason == "nicht ausgewählt"


def test_coarse_hole_fixed():
    m = b.box_with_hole(segments=12)
    an, res = analyse_apply(m)
    assert res.decisions[0].fixable
    check_result(m, res)


def test_profiles():
    for shape in ("teardrop", "capped", "flat"):
        p = roof.roof_profile(shape, 3.0, 45.0, 0.5)
        assert p is not None and len(p) >= 4
    assert roof.roof_profile("capped", 3.0, 45.0, 5.0) is None   # Kappe über der Spitze
    tear = roof.roof_profile("teardrop", 3.0, 45.0, 0.5)
    assert tear[:, 1].max() == pytest.approx(3 * np.sqrt(2))
    cap = roof.roof_profile("capped", 3.0, 45.0, 0.5)
    assert cap[:, 1].max() == pytest.approx(3.5)


def test_countersunk_hole_gets_teardrop():
    m = b.plate_with_countersunk_hole()
    an, res = analyse_apply(m)
    assert [(d.fixable, d.shape) for d in res.decisions] == [(True, "teardrop")]
    v, f = check_result(m, res)
    h = res.decisions[0].hole
    assert h.cone_lo == pytest.approx((2.25, 4.5), abs=0.05)
    # Dachspitze auch in der Senkung bei √2·ρ: Senkung von x = 0 (ρ = 4.5) bis x = 2.25 (ρ = 2.25)
    for x_probe, rho in ((3.0, 2.25), (2.25, 2.25), (1.5, 3.0), (0.75, 3.75)):
        zs = np.arange(15, 22, 0.01)
        pts = np.column_stack([np.full_like(zs, x_probe), np.full_like(zs, 15.0), zs])
        top = zs[~meshutil.points_inside(v, f, pts)].max()
        assert top == pytest.approx(15 + (rho + roof.FLARE_CLEARANCE_MM) * np.sqrt(2), abs=0.08)


def test_side_breaking_countersink_has_straight_flanks():
    """Wo die Senkung seitlich ausbricht, darf das Dach nicht verbogen werden (Zickzack)."""
    m = b.plate_with_side_breaking_countersink()
    an, res = analyse_apply(m)
    assert [(d.fixable, d.shape) for d in res.decisions] == [(True, "teardrop")]
    v, f = check_result(m, res)
    # Senkung: x = 0 (ρ = 4.5) bis x = 2.25 (ρ = 2.25); bei x = 0.5 ist ρ = 4.0 -> seitlich offen (y = 0)
    x0, rho = 0.5, 4.0
    apex = 15 + (rho + roof.FLARE_CLEARANCE_MM) * np.sqrt(2)
    for dy in (0.0, 1.0, 2.0):   # zur geschlossenen Seite (+y): gerade 45°-Flanke
        zs = np.arange(15, 23, 0.01)
        pts = np.column_stack([np.full_like(zs, x0), np.full_like(zs, 4.0 + dy), zs])
        top = zs[~meshutil.points_inside(v, f, pts)].max()
        assert top == pytest.approx(apex - dy, abs=0.1)
