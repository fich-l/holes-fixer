import numpy as np
import pytest

from hole_roof_fixer import detect
from hole_roof_fixer.settings import Settings

from . import bodies as b


def holes_of(m, settings=None):
    v, f = b.to_vf(m)
    return detect.detect_holes(v, f, settings or Settings())


def test_horizontal_through_hole_along_x():
    hs = holes_of(b.box_with_hole())
    assert len(hs) == 1
    h = hs[0]
    assert h.status == detect.STATUS_CANDIDATE
    assert h.diameter == pytest.approx(6.0, rel=1e-3)
    assert abs(h.axis[0]) == pytest.approx(1.0, abs=1e-6)
    assert h.through
    assert h.depth == pytest.approx(40.0, abs=1e-3)
    assert h.overhang_deg > 80


def test_rotated_30_about_z():
    hs = holes_of(b.box_with_hole(axis=b.axis_dir(30, 0)))
    assert len(hs) == 1
    assert hs[0].azimuth_deg == pytest.approx(30.0, abs=0.5)
    assert hs[0].tilt_deg == pytest.approx(0.0, abs=0.5)
    assert hs[0].through


def test_tilted_20_detected():
    hs = holes_of(b.box_with_hole(axis=b.axis_dir(0, 20)))
    assert len(hs) == 1
    assert hs[0].tilt_deg == pytest.approx(20.0, abs=0.5)
    assert hs[0].overhang_deg == pytest.approx(70.0, abs=1.0)


def test_tilted_70_depends_on_threshold():
    m = b.box_with_hole(axis=b.axis_dir(0, 70))
    assert holes_of(m) == []                                 # 20° Überhang < 45°
    hs = holes_of(m, Settings(max_overhang_deg=15.0))        # strenger Grenzwinkel
    assert len(hs) == 1


def test_vertical_hole_ignored():
    assert holes_of(b.box_with_hole(axis=(0, 0, 1))) == []


def test_outer_cylinder_is_not_a_hole():
    assert holes_of(b.boss_on_box()) == []


def test_blind_hole():
    hs = holes_of(b.box_with_blind_hole(depth=20.0))
    assert len(hs) == 1
    h = hs[0]
    assert not h.through
    assert h.open_lo != h.open_hi
    assert h.depth == pytest.approx(20.0, abs=1e-3)


def test_min_diameter_filter():
    s = Settings(min_diameter_enabled=True, min_diameter_mm=8.0)
    hs = holes_of(b.box_with_hole(radius=3.0), s)
    assert len(hs) == 1 and hs[0].status == detect.STATUS_FILTERED


def test_max_diameter_filter():
    s = Settings(max_diameter_enabled=True, max_diameter_mm=5.0)
    hs = holes_of(b.box_with_hole(radius=3.0), s)
    assert hs[0].status == detect.STATUS_FILTERED


@pytest.mark.parametrize("segments", [12, 8])
def test_coarse_tessellation(segments):
    hs = holes_of(b.box_with_hole(segments=segments))
    assert len(hs) == 1
    assert hs[0].status == detect.STATUS_CANDIDATE
    assert hs[0].segments == segments
    assert hs[0].diameter == pytest.approx(6.0, rel=1e-3)


def test_partial_hole_is_uncertain():
    # Loch schneidet die Seitenfläche an: nur ein Teil der Lochwand existiert
    m = b.box() - b.cylinder(np.array([20, 1.5, 15.0]), np.array([1.0, 0, 0]), 3.0, 60)
    hs = holes_of(m)
    assert len(hs) == 1
    assert hs[0].status == detect.STATUS_UNCERTAIN


def test_multiple_holes():
    m = b.box() - b.cylinder(np.array([20, 8, 10.0]), np.array([1.0, 0, 0]), 2.0, 60) \
        - b.cylinder(np.array([20, 22, 20.0]), np.array([1.0, 0, 0]), 3.0, 60) \
        - b.cylinder(np.array([10, 15, 15.0]), np.array([0, 1.0, 0]), 2.5, 60)
    hs = holes_of(m)
    assert sorted(round(h.diameter, 2) for h in hs) == [4.0, 5.0, 6.0]


def test_countersunk_hole_found():
    """Zylinder geht über 45° in die Senkung über -> verschmilzt zu einer glatten Region."""
    hs = holes_of(b.plate_with_countersunk_hole())
    assert len(hs) == 1
    h = hs[0]
    assert h.status == detect.STATUS_CANDIDATE
    assert h.diameter == pytest.approx(4.5, rel=1e-3)
    assert abs(h.axis[0]) == pytest.approx(1.0, abs=1e-6)
    assert h.depth == pytest.approx(4.0 - 2.25, abs=0.05)
    assert h.open_lo and h.open_hi
    assert h.cone_lo == pytest.approx((2.25, 4.5), abs=0.05) and h.cone_hi is None


def test_plain_hole_has_no_countersink():
    h = holes_of(b.box_with_hole())[0]
    assert h.cone_lo is None and h.cone_hi is None
