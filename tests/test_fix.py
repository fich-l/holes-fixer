import manifold3d as mf
import numpy as np
import pytest

from holes_fixer import meshutil, pipeline, roof
from holes_fixer.settings import Settings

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
        ext_lo = roof.END_MARGIN_MM + (h.cone_lo[0] if h.cone_lo else 0.0)
        ext_hi = roof.END_MARGIN_MM + (h.cone_hi[0] if h.cone_hi else 0.0)
        ok &= (t >= h.t_lo - ext_lo - tol) & (t <= h.t_hi + ext_hi + tol)
        out |= ok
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
    # Loch ragt oben schon aus dem Block: keine Decke, nichts zu tun
    assert not d.fixable and d.detail == "Open at the top, no roof needed"
    assert not res.changed


def _sloped_top_block(top_at_end: float = 17.5):
    """30er-Würfel, Oberseite fällt zu y = 0 hin auf `top_at_end` ab; Loch Ø6 entlang y bei z = 15."""
    block = b.box((30.0, 30.0, 30.0))
    wedge = mf.Manifold.extrude(mf.CrossSection([[(0, top_at_end), (12, 30), (0, 30)]]), 40).transform(
        np.array([[0, 0, 1, -5.0], [1, 0, 0, 0], [0, 1, 0, 0]]))
    return (block - wedge) - b.cylinder(np.array([15, 15, 15.0]), np.array([0, 1.0, 0]), 3.0, 40)


def test_short_exit_at_open_end_is_allowed():
    """Oberseite fällt zum Lochende hin ab: die Teardrop-Spitze tritt auf den letzten ~2 mm oben
    aus – wie ein schräg austretendes Loch, kein Durchbruch. Der Rest des Lochs wird geprüft."""
    m = _sloped_top_block()
    an, res = analyse_apply(m)
    h = an.holes[0]
    assert h.end_hi == pytest.approx(h.t_hi, abs=0.05) and h.end_lo - h.t_lo < 1.0
    assert an.options[h.index]["teardrop"][0]
    assert res.decisions[0].shape == "teardrop"
    check_result(m, res)


def test_breakthrough_in_the_middle_is_rejected():
    """Eine Kerbe in der Oberseite über der Lochmitte: Durchbruch dort bleibt ein Fehler."""
    groove = mf.Manifold.extrude(mf.CrossSection([[(12, 30.5), (15, 17.5), (18, 30.5)]]), 40).transform(
        np.array([[0, 0, 1, -5.0], [1, 0, 0, 0], [0, 1, 0, 0]]))
    m = (b.box((30.0, 30.0, 30.0)) - groove) - b.cylinder(np.array([15, 15, 15.0]), np.array([0, 1.0, 0]), 3.0, 40)
    an = pipeline.analyse_object(make_obj(m), Settings())
    opts = an.options[an.holes[0].index]
    assert not opts["teardrop"][0] and roof.short_reason(opts["teardrop"][1]) == "breaks through"


def test_two_stacked_holes_wall_check():
    m = b.box() - b.cylinder(np.array([20, 15, 10.0]), np.array([1.0, 0, 0]), 3, 60) \
        - b.cylinder(np.array([20, 15, 18.0]), np.array([1.0, 0, 0]), 3, 60)
    an, res = analyse_apply(m)
    lower = next(d for d in res.decisions if d.hole.center[2] < 12)
    assert lower.attempts[0].ok is False and lower.attempts[0].reason.startswith(roof.REASON_WALL)
    assert "hole #" in lower.attempts[0].reason
    check_result(m, res)


def test_new_roofs_checked_against_intermediate_state():
    # Zwei Dachkörper an derselben Stelle: der zweite muss am ersten (bereits
    # abgezogenen) Dach scheitern, nicht am Originalkörper.
    import copy
    from holes_fixer import detect
    m = b.box_with_hole()
    v, f = b.to_vf(m)
    s = Settings()
    h1 = detect.detect_holes(v, f, s)[0]
    h2 = copy.deepcopy(h1)
    h2.index = 2
    decisions, _ = roof.plan_holes(meshutil.to_manifold(v, f), [h1, h2], s)
    assert decisions[0].fixable
    assert not decisions[1].fixable
    assert "roof of hole #1" in decisions[1].attempts[0].reason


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
    assert res.decisions[0].reason == "not selected"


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
    """Teardrop als einfacher Extrude durchs ganze Loch, auch durch die Senkung."""
    m = b.plate_with_countersunk_hole()
    an, res = analyse_apply(m)
    assert [(d.fixable, d.shape) for d in res.decisions] == [(True, "teardrop")]
    v, f = check_result(m, res)
    h = res.decisions[0].hole
    assert h.cone_lo == pytest.approx((2.25, 4.5), abs=0.05)
    # Senkung: x = 0 (ρ = 4.5) bis x = 2.25 (ρ = 2.25); Dachspitze bei r·√2 = 3.18.
    # Wo die Senkung enger ist als die Spitze, entsteht die Kerbe, sonst bleibt die Senkung rund.
    apex = 2.25 * np.sqrt(2)
    for x_probe, rho in ((3.0, 2.25), (2.25, 2.25), (1.5, 3.0), (0.75, 3.75), (0.25, 4.25)):
        zs = np.arange(15, 22, 0.01)
        pts = np.column_stack([np.full_like(zs, x_probe), np.full_like(zs, 15.0), zs])
        top = zs[~meshutil.points_inside(v, f, pts)].max()
        assert top == pytest.approx(15 + max(apex, rho), abs=0.03)


def test_side_breaking_countersink_gets_straight_extrude():
    """Senkung bricht seitlich aus: das Prisma läuft trotzdem gerade durch."""
    m = b.plate_with_side_breaking_countersink()
    an, res = analyse_apply(m)
    assert [(d.fixable, d.shape) for d in res.decisions] == [(True, "teardrop")]
    v, f = check_result(m, res)
    apex = 2.25 * np.sqrt(2)
    for x_probe in (3.0, 2.0, 1.6):           # Zylinder und Grund der Senkung (ρ < Spitze)
        for dy in (0.0, 1.0):                 # Spitze und 45°-Flanke
            zs = np.arange(15, 22, 0.01)
            pts = np.column_stack([np.full_like(zs, x_probe), np.full_like(zs, 4.0 + dy), zs])
            top = zs[~meshutil.points_inside(v, f, pts)].max()
            rho = 4.5 - x_probe if x_probe < 2.25 else 2.25
            cone_top = np.sqrt(max(rho ** 2 - dy ** 2, 0))
            assert top == pytest.approx(15 + max(apex - dy, cone_top), abs=0.03)


def test_shape_options_with_short_reasons():
    """Jede Form wird je Loch einzeln geprüft; nicht machbare mit knapper Begründung."""
    from holes_fixer import report
    m = b.box_with_hole(center=(20, 15, 26.0))
    an = pipeline.analyse_object(make_obj(m), Settings())
    opts = an.options[an.holes[0].index]
    assert {k: v[0] for k, v in opts.items()} == {"teardrop": False, "capped": False, "flat": True}
    row = report.hole_rows([an], Settings())[0]
    whys = {o["shape"]: o["why"] for o in row["options"]}
    assert whys["teardrop"] in ("breaks through", "wall too thin") and whys["flat"] == ""
    assert set(row["profiles"]) == {"flat"}


def test_apply_with_chosen_shape_per_hole():
    """Gewählte Form gilt ohne Fallback; andere Löcher können eine andere Form haben."""
    m = b.box() - b.cylinder(np.array([20, 15, 8.0]), np.array([1.0, 0, 0]), 2.5, 60) \
        - b.cylinder(np.array([20, 15, 20.0]), np.array([1.0, 0, 0]), 2.5, 60)
    s = Settings()
    an = pipeline.analyse_object(make_obj(m), s)
    lo, hi = sorted(an.holes, key=lambda h: h.center[2])
    res = pipeline.apply_object(an, s, {lo.index, hi.index}, {lo.index: "flat", hi.index: "capped"})
    shapes = {d.hole.index: d.shape for d in res.decisions}
    assert shapes == {lo.index: "flat", hi.index: "capped"}
    assert all(len(d.attempts) == 1 for d in res.decisions)
    check_result(m, res)


def test_open_cradle_is_not_a_hole_to_fix():
    """Lagerschale / U-Nut (oben offen): wird erkannt, aber als „oben offen“ ausgeklammert."""
    m = b.box((30.0, 30.0, 20.0)) - b.cylinder(np.array([15, 15, 18.0]), np.array([0, 1.0, 0]), 5.0, 40)
    an = pipeline.analyse_object(make_obj(m), Settings())
    assert [(h.status, h.reason) for h in an.holes] in ([], [("filtered", "Open at the top, no roof needed")])


def test_large_inner_fillet_is_not_a_hole():
    """Große, nicht kreisförmige konkave Innenfläche (U-Form) darf kein Loch ergeben."""
    u = b.box((40.0, 60.0, 30.0)) - b.box((40.0, 30.0, 25.0), origin=(0, 15, 5)).translate((0, 0, 0))
    inner = mf.Manifold.cylinder(40, 12, 12, 64, False).transform(np.array([[0, 0, 1, 0.0], [1, 0, 0, 30], [0, 1, 0, 30]]))
    m = (u + b.box((40.0, 30.0, 6.0), origin=(0, 15, 0))) - inner.scale((1, 1.4, 0.8)).translate((0, -12, 4))
    an = pipeline.analyse_object(make_obj(m), Settings())
    assert all(h.fit_residual <= 0.09 for h in an.holes)


def test_preview_start_view_sees_the_hole():
    """Zwei Türme mit koaxialen Bohrungen: die Startansicht kommt jeweils von der freien Seite,
    nicht durch den anderen Turm hindurch (auch wenn ein Strahl durch dessen Bohrung passt)."""
    from holes_fixer import preview
    towers = b.box((20, 10, 30), origin=(0, 0, 0)) + b.box((20, 10, 30), origin=(0, 40, 0)) + b.box((20, 50, 5))
    m = towers - b.cylinder(np.array([10, 25, 18.0]), np.array([0, 1.0, 0]), 3.0, 80)
    an = pipeline.analyse_object(make_obj(m), Settings())
    v, f = meshutil.from_manifold(an.solid)
    holes = [h for h in an.holes if h.status == "candidate"]
    assert len(holes) == 2
    for h in holes:
        view = preview.hole_preview(an.solid, h, None)["view"]
        target = h.center + np.array(view["target"])
        d = np.array(view["dir"])
        outward = 1.0 if (target - h.center) @ h.axis > 0 else -1.0
        tower_side = 1.0 if h.center[1] > 25 else -1.0     # Turm bei y 40–50: Blick von +y
        assert outward * h.axis[1] * tower_side > 0
        assert meshutil.ray_first_hit(v, f, target + 0.05 * d, d) > view["dist"]
