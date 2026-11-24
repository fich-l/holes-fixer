"""Ablauf der Plugin-Schicht mit einem Fake-`orca`-Modul (ohne OrcaSlicer)."""
import importlib
import re
import sys
import threading
import time
import zipfile

import numpy as np
import pytest

from . import fake_orca
from .test_project3mf import FIXTURE, read_part


@pytest.fixture
def plugin(tmp_path, monkeypatch):
    objs = []
    for name, member, offset in (("holebox.stl", "3D/Objects/holebox.stl_1.model", [80, 101, 0]),
                                 ("blind.stl", "3D/Objects/blind.stl_2.model", [80.000001, 69, 0])):
        v, f = read_part(FIXTURE, member)
        vol = np.eye(4)
        vol[:3, 3] = [20, 15, 15]
        inst = np.eye(4)
        inst[:3, 3] = offset
        objs.append(fake_orca.ModelObject(name, [fake_orca.Volume(v, f, vol)], [fake_orca.Instance(inst)]))
    orca = fake_orca.install(fake_orca.Model(objs), fake_orca.Plater(str(FIXTURE)))
    for mod in [m for m in sys.modules if m.startswith("hole_roof_fixer")]:
        del sys.modules[mod]
    pkg = importlib.import_module("hole_roof_fixer")
    plugin = importlib.import_module("hole_roof_fixer.plugin")
    monkeypatch.setattr(plugin, "work_dir", lambda: tmp_path / "work")
    opened = []
    monkeypatch.setattr(plugin.subprocess, "Popen", lambda argv, **kw: opened.append(argv))
    yield orca, plugin, opened
    sys.modules.pop("orca", None)
    for mod in [m for m in sys.modules if m.startswith("hole_roof_fixer")]:
        del sys.modules[mod]


def wait_for(win, typ, timeout=20):
    t0 = time.time()
    while time.time() - t0 < timeout:
        for m in win.posted:
            if m.get("type") == typ:
                return m
            if m.get("type") == "error":
                raise AssertionError(m["text"])
        time.sleep(0.02)
    raise AssertionError(f"keine Nachricht {typ}: {win.posted}")


def test_registration_declares_only_open_permission(plugin):
    orca, mod, _ = plugin
    mod.HoleRoofFixerPlugin().register_capabilities()
    perms = orca._state["permissions"]
    if sys.platform == "darwin":
        assert list(perms) == ["process"] and "HoleFixer_Projekt.3mf" in perms["process"][0]
    assert orca._state["registered"] == [mod.HoleRoofFixer]


def test_full_flow_creates_new_plate(plugin):
    orca, mod, opened = plugin
    cap = mod.HoleRoofFixer()
    result = {}
    th = threading.Thread(target=lambda: result.setdefault("r", cap.execute()))
    th.start()
    while not orca._state["windows"]:
        time.sleep(0.01)
    win = orca._state["windows"][0]
    assert "const INITIAL = {" in orca._state["html"]
    win.on_message({"cmd": "ready"})
    res = wait_for(win, "results")
    rows = [r for r in res["rows"] if r["fixable"]]
    assert {r["object"] for r in rows} == {"holebox.stl", "blind.stl"}
    win.on_message({"cmd": "apply", "selection": [rows[0]["key"]]})
    rep = wait_for(win, "report")
    assert rep["output"]["method"] == "B"
    assert len(rep["report"]["fixed"]) == 1
    win.on_message({"cmd": "open"})
    assert opened and opened[0][-1].endswith("HoleFixer_Projekt.3mf")
    win.on_message({"cmd": "close"})
    th.join(5)
    assert not th.is_alive() and result["r"].status == "success"
    out = zipfile.ZipFile(rep["output"]["files"][0])
    s = out.read("Metadata/model_settings.config").decode()
    assert s.count("<plate>") == 2 and "(Hole Fixer)" in s


def test_settings_are_saved(plugin):
    orca, mod, _ = plugin
    cap = mod.HoleRoofFixer()
    th = threading.Thread(target=cap.execute)
    th.start()
    while not orca._state["windows"]:
        time.sleep(0.01)
    win = orca._state["windows"][0]
    win.on_message({"cmd": "ready"})
    wait_for(win, "results")
    win.posted.clear()
    win.on_message({"cmd": "analyse", "scope": "all",
                    "settings": {"shape": "flat", "max_overhang_deg": 50, "min_wall_mm": 1.2}})
    res = wait_for(win, "results")
    assert res["settings"]["shape"] == "flat"
    assert all(r["shape"] == "flat" for r in res["rows"] if r["fixable"])
    assert '"min_wall_mm": 1.2' in orca._state["config"]
    win.on_message({"cmd": "close"})
    th.join(5)


def test_fallback_a_when_export_fails(plugin, monkeypatch):
    orca, mod, opened = plugin

    def boom(path):
        raise RuntimeError("export_3mf_copy() needs the 3D view")
    monkeypatch.setattr(orca.host.plater(), "export_3mf_copy", boom)
    cap = mod.HoleRoofFixer()
    th = threading.Thread(target=cap.execute)
    th.start()
    while not orca._state["windows"]:
        time.sleep(0.01)
    win = orca._state["windows"][0]
    win.on_message({"cmd": "ready"})
    res = wait_for(win, "results")
    assert res["export_ok"] is False
    keys = [r["key"] for r in res["rows"] if r["fixable"]]
    win.on_message({"cmd": "apply", "selection": keys})
    rep = wait_for(win, "report")
    assert rep["output"]["method"] == "A"
    assert all(f.endswith(".stl") for f in rep["output"]["files"]) and len(rep["output"]["files"]) == 2
    win.on_message({"cmd": "close"})
    th.join(5)
