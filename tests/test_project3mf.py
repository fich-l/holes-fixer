import os
import re
import shutil
import subprocess
import time
import zipfile
from pathlib import Path

import numpy as np
import pytest

from holes_fixer import meshutil, pipeline, project3mf as p3
from holes_fixer.settings import Settings

FIXTURE = Path(__file__).parent / "fixtures" / "orca252_two_objects.3mf"   # von Orca 2.5.2 (CLI) erzeugt
ORCA = Path.home() / "Applications" / "OrcaSlicer 2.5.2.app" / "Contents" / "MacOS" / "OrcaSlicer"


def read_part(zpath, member):
    t = zipfile.ZipFile(zpath).read(member).decode()
    v = np.array(re.findall(r'<vertex x="([^"]+)" y="([^"]+)" z="([^"]+)"', t), float)
    f = np.array(re.findall(r'<triangle v1="(\d+)" v2="(\d+)" v3="(\d+)"', t), np.int64)
    return v, f


def corrected_holebox():
    v, f = read_part(FIXTURE, "3D/Objects/holebox.stl_1.model")
    vol = np.eye(4)
    vol[:3, 3] = [20, 15, 15]
    inst = np.eye(4)
    inst[:3, 3] = [80, 101, 0]
    obj = pipeline.ObjectInput(0, "holebox", [pipeline.PartInput(0, "p", v, f, vol)], inst)
    an = pipeline.analyse_object(obj, Settings())
    res = pipeline.apply_object(an, Settings(), {1})
    assert res.changed
    return res.parts[0]


def build(tmp_path, src=FIXTURE):
    pr = corrected_holebox()
    dst = tmp_path / "out.3mf"
    info = p3.add_plates_with_objects(str(src), str(dst), 2, [p3.NewObject(0, 1, {0: p3.NewPart(pr.vertices, pr.triangles)})])
    return dst, info, pr


def test_adds_plate_copy_with_all_objects(tmp_path):
    """Neue Platte = Kopie der Quellplatte: geändertes Objekt + unverändertes Nachbarobjekt,
    beide an derselben Stelle relativ zur Platte."""
    dst, info, pr = build(tmp_path)
    assert info.plate_numbers == [2] and info.source_plates == [1] and not info.moved_existing
    assert info.object_count == 2
    z = zipfile.ZipFile(dst)
    settings = z.read("Metadata/model_settings.config").decode()
    plates = re.findall(r"<plate>(.*?)</plate>", settings, re.S)
    assert len(plates) == 2
    assert 'value="holebox.stl (Holes Fixer)"' in settings
    orig_settings = zipfile.ZipFile(FIXTURE).read("Metadata/model_settings.config").decode()
    names = re.findall(r'<object id="\d+"[^>]*>\s*<metadata key="name" value="([^"]+)"', settings)
    assert names == ["holebox.stl", "blind.stl", "holebox.stl (Holes Fixer)", "blind.stl"]
    assert settings.count('value="blind.stl"') > orig_settings.count('value="blind.stl"')
    assert "source_file" not in settings.split("(Holes Fixer)")[1].split("</object>")[0]
    assert settings.count("<model_instance>") == 4
    # Plattenspezifische Einstellungen übernommen (hier: locked)
    assert 'key="locked"' in plates[1]
    model = z.read("3D/3dmodel.model").decode()
    items = re.findall(r"<item [^>]*/>", model)
    assert len(items) == 4
    pos = lambda it: [float(x) for x in re.search(r'transform="([^"]+)"', it).group(1).split()][9:12]
    assert pos(items[2]) == pytest.approx([p + d for p, d in zip(pos(items[0]), [240, 0, 0])])
    assert pos(items[3]) == pytest.approx([p + d for p, d in zip(pos(items[1]), [240, 0, 0])])
    new_files = [n for n in z.namelist() if n.startswith("3D/Objects/holefix_")]
    assert len(new_files) == 2
    v, f = read_part(dst, new_files[0])
    assert len(v) == len(pr.vertices) and meshutil.is_closed(f)
    v2, _ = read_part(dst, new_files[1])
    v_orig, _ = read_part(FIXTURE, "3D/Objects/blind.stl_2.model")
    assert np.allclose(v2, v_orig)                          # Nachbarobjekt unverändert kopiert
    assert "Metadata/plate_2.png" in z.namelist()
    orig = zipfile.ZipFile(FIXTURE)
    assert z.read("3D/Objects/holebox.stl_1.model") == orig.read("3D/Objects/holebox.stl_1.model")


def test_rejects_object_count_mismatch(tmp_path):
    with pytest.raises(p3.ProjectEditError):
        p3.add_plates_with_objects(str(FIXTURE), str(tmp_path / "x.3mf"), 3, [p3.NewObject(0, 1, {})])


def test_column_change_moves_existing_plates(tmp_path):
    # Fixture auf 4 Platten erweitern, Objekt 4 liegt auf Platte 3 (Index 2)
    src = tmp_path / "four.3mf"
    z = zipfile.ZipFile(FIXTURE)
    data = {n: z.read(n) for n in z.namelist()}
    s = data["Metadata/model_settings.config"].decode()
    inst4 = re.search(r"\s*<model_instance>\s*<metadata key=\"object_id\" value=\"4\"/>.*?</model_instance>", s, re.S).group(0)
    s = s.replace(inst4, "")
    extra = "".join(f'\n  <plate>\n    <metadata key="plater_id" value="{i}"/>\n' + (inst4 if i == 3 else "") + "\n  </plate>" for i in (2, 3, 4))
    end = s.rfind("</plate>") + len("</plate>")
    s = s[:end] + extra + s[end:]
    data["Metadata/model_settings.config"] = s.encode()
    m = data["3D/3dmodel.model"].decode()
    m = m.replace('transform="1 0 0 0 1 0 0 0 1 80.000001 69 0"', 'transform="1 0 0 0 1 0 0 0 1 80 -171 0"')
    data["3D/3dmodel.model"] = m.encode()
    with zipfile.ZipFile(src, "w") as o:
        for n, b in data.items():
            o.writestr(n, b)
    dst, info, _ = build(tmp_path, src)
    assert info.plate_numbers == [5] and info.source_plates == [1] and info.moved_existing
    model = zipfile.ZipFile(dst).read("3D/3dmodel.model").decode()
    items = re.findall(r"<item [^>]*/>", model)
    tr4 = [float(x) for x in re.search(r'transform="([^"]+)"', items[1]).group(1).split()]
    assert tr4[9:11] == pytest.approx([80 + 480, -171 + 240])      # Index 2: (0,-240) -> (480,0)
    trn = [float(x) for x in re.search(r'transform="([^"]+)"', items[2]).group(1).split()]
    assert trn[9:11] == pytest.approx([80 + 240, 101 - 240])        # Index 4 bei 3 Spalten: Reihe 1, Spalte 1


def test_column_count_matches_orca():
    assert [p3.column_count(n) for n in (1, 2, 3, 4, 5, 9, 10)] == [1, 2, 2, 2, 3, 3, 4]


@pytest.mark.skipif(not ORCA.exists(), reason="OrcaSlicer 2.5.2 nicht installiert")
def test_orca_cli_assigns_new_plate(tmp_path):
    dst, _, _ = build(tmp_path)
    out = tmp_path / "re.3mf"
    proc = subprocess.Popen([str(ORCA), "--export-3mf", out.name, "--outputdir", str(tmp_path), str(dst)],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        proc.wait(timeout=120)
    except subprocess.TimeoutExpired:
        proc.kill()
        pytest.fail("Orca CLI hängt")
    assert out.exists(), proc.stdout.read().decode()
    s = zipfile.ZipFile(out).read("Metadata/model_settings.config").decode()
    plates = re.findall(r"<plate>(.*?)</plate>", s, re.S)
    assert len(plates) == 2
    names = dict(re.findall(r'<object id="(\d+)"[^>]*>\s*<metadata key="name" value="([^"]+)"', s))
    on2 = re.findall(r'key="object_id" value="(\d+)"', plates[1])
    assert sorted(names[i] for i in on2) == ["blind.stl", "holebox.stl (Holes Fixer)"]


def test_replace_in_place(tmp_path):
    """Toggle off: fixed geometry replaces the original part; no new plate or object."""
    pr = corrected_holebox()
    dst = tmp_path / "inplace.3mf"
    info = p3.replace_objects_in_place(str(FIXTURE), str(dst), 2,
                                       [p3.NewObject(0, 1, {0: p3.NewPart(pr.vertices, pr.triangles)})], title="T_holes fixed")
    assert (info.objects, info.parts) == (1, 1)
    z, orig = zipfile.ZipFile(dst), zipfile.ZipFile(FIXTURE)
    assert sorted(z.namelist()) == sorted(orig.namelist())
    assert z.read("Metadata/model_settings.config") == orig.read("Metadata/model_settings.config")
    model, omodel = z.read("3D/3dmodel.model").decode(), orig.read("3D/3dmodel.model").decode()
    assert re.findall(r"<item [^>]*/>", model) == re.findall(r"<item [^>]*/>", omodel)
    assert '<metadata name="Title">T_holes fixed</metadata>' in model
    v, f = read_part(dst, "3D/Objects/holebox.stl_1.model")
    assert len(v) == len(pr.vertices) and meshutil.is_closed(f)
    assert z.read("3D/Objects/blind.stl_2.model") == orig.read("3D/Objects/blind.stl_2.model")


@pytest.mark.skipif(not ORCA.exists(), reason="OrcaSlicer 2.5.2 not installed")
def test_orca_cli_loads_in_place_result(tmp_path):
    pr = corrected_holebox()
    dst = tmp_path / "inplace.3mf"
    p3.replace_objects_in_place(str(FIXTURE), str(dst), 2, [p3.NewObject(0, 1, {0: p3.NewPart(pr.vertices, pr.triangles)})])
    out = tmp_path / "re.3mf"
    proc = subprocess.Popen([str(ORCA), "--export-3mf", out.name, "--outputdir", str(tmp_path), str(dst)],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        proc.wait(timeout=120)
    except subprocess.TimeoutExpired:
        proc.kill()
        pytest.fail("Orca CLI hangs")
    assert out.exists(), proc.stdout.read().decode()
    s = zipfile.ZipFile(out).read("Metadata/model_settings.config").decode()
    assert s.count("<plate>") == 1
