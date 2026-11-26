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
    for mod in [m for m in sys.modules if m.startswith("holes_fixer")]:
        del sys.modules[mod]
    pkg = importlib.import_module("holes_fixer")
    plugin = importlib.import_module("holes_fixer.plugin")
    monkeypatch.setattr(plugin, "work_dir", lambda: tmp_path / "work")
    opened = []
    monkeypatch.setattr(plugin.subprocess, "Popen", lambda argv, **kw: opened.append(argv))
    yield orca, plugin, opened
    sys.modules.pop("orca", None)
    for mod in [m for m in sys.modules if m.startswith("holes_fixer")]:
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


def test_registration_tab_and_script(plugin):
    orca, mod, _ = plugin
    mod.HolesFixerPlugin().register_capabilities()
    assert orca._state["permissions"] == {"threading": True}
    assert orca._state["registered"] == [mod.HolesFixerPage, mod.HolesFixer]


def wait_posts(state, typ, timeout=20):
    t0 = time.time()
    while time.time() - t0 < timeout:
        for m in state.get("page_posts", []):
            if m.get("type") == typ:
                return m
            if m.get("type") == "error":
                raise AssertionError(m["text"])
        time.sleep(0.02)
    raise AssertionError(f"keine Nachricht {typ}: {state.get('page_posts')}")


def wait_posts_variant(state, variant, timeout=20):
    t0 = time.time()
    while time.time() - t0 < timeout:
        for m in state.get("page_posts", []):
            if m.get("type") == "preview" and m.get("variant") == variant:
                return m
        time.sleep(0.02)
    raise AssertionError(f"keine Vorschau {variant}")


def test_tab_flow_with_preview(plugin):
    """Tab: Seite laden, Analyse, 3D-Vorschau (vorher/nachher), Anpassen – mit eigenem Worker."""
    orca, mod, opened = plugin
    page = mod.HolesFixerPage()
    html = page.get_ui()
    assert '"mode": "page"' in html and "<canvas" in html
    page.on_message({"cmd": "ready"})
    res = wait_posts(orca._state, "results")
    row = next(r for r in res["rows"] if r["fixable"])
    page.on_message({"cmd": "preview", "key": row["key"]})
    pv = wait_posts(orca._state, "preview")
    assert pv["key"] == row["key"] and "error" not in pv
    d = pv["data"]
    assert d["after"] is not None and d["variant"] == "full"
    b, a = d["before"], d["after"]
    assert 1 in a["cls"] and 1 not in b["cls"]          # neue Dachflächen markiert
    assert 3 in b["cls"] and 2 not in b["cls"]          # Lochwand markiert, keine Schnittebene
    assert len(b["pos"]) % 3 == 0 and max(b["tri"]) < len(b["pos"]) // 3
    obj = orca.host.model().objects()[int(row["key"].split(":")[0])]
    assert len(b["cls"]) >= len(obj.volumes()[0].mesh().triangles())   # ganzes Teil, kein Ausschnitt
    page.on_message({"cmd": "preview", "key": row["key"], "variant": "half"})
    pvh = wait_posts_variant(orca._state, "half")
    assert 2 in pvh["data"]["before"]["cls"]
    # andere Form wählen: Vorschau passt sich an, Anpassen nutzt sie
    assert [o["shape"] for o in row["options"] if o["ok"]] == ["teardrop", "capped", "flat"]
    orca._state["page_posts"].clear()
    page.on_message({"cmd": "preview", "key": row["key"], "shape": "flat"})
    pv2 = wait_posts(orca._state, "preview")
    assert pv2["shape"] == "flat" and pv2["data"]["shape"] == "Flat roof"
    assert pv2["data"]["after"]["pos"] != d["after"]["pos"]
    page.on_message({"cmd": "apply", "selection": [{"key": row["key"], "shape": "flat"}]})
    rep = wait_posts(orca._state, "report")
    assert rep["output"]["method"] == "B"
    assert [e["shape"] for e in rep["report"]["fixed"]] == ["Flat roof"]
    page._session.q.put(("close", None))
    page._session._worker.join(5)
    page._session.analyses.clear()
    page._session.previews.clear()


def test_result_name(plugin):
    result_name = plugin[1].result_name
    assert result_name("Bikewallhook+A1+mini_OG") == "Bikewallhook+A1+mini_OG_holes fixed.3mf"
    assert result_name("") == "Project_holes fixed.3mf"
    assert result_name("a/b:c") == "a_b_c_holes fixed.3mf"


def test_full_flow_creates_new_plate(plugin):
    orca, mod, opened = plugin
    cap = mod.HolesFixer()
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
    assert opened and opened[0][-1].endswith("/Mein Halter_holes fixed.3mf")
    win.on_message({"cmd": "close"})
    th.join(5)
    assert not th.is_alive() and result["r"].status == "success"
    out = zipfile.ZipFile(rep["output"]["files"][0])
    s = out.read("Metadata/model_settings.config").decode()
    assert s.count("<plate>") == 2 and "(Holes Fixer)" in s
    assert '<metadata name="Title">Mein Halter_holes fixed</metadata>' in out.read("3D/3dmodel.model").decode()


def test_settings_are_saved(plugin):
    orca, mod, _ = plugin
    cap = mod.HolesFixer()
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
    cap = mod.HolesFixer()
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


def test_open_command_per_platform(plugin, monkeypatch):
    """`open -a` exists only on macOS; Linux/Windows start Orca's own executable."""
    _, mod, _ = plugin
    f = [mod.Path("/tmp/work/Project_holes fixed.3mf")]
    monkeypatch.setattr(mod, "app_bundle", lambda: "/Applications/OrcaSlicer.app")
    assert mod.open_argv(f, "darwin") == ["open", "-a", "/Applications/OrcaSlicer.app", str(f[0])]
    monkeypatch.setattr(mod, "orca_executable", lambda: "/app/bin/orca-slicer")
    assert mod.open_argv(f, "linux") == ["/app/bin/orca-slicer", str(f[0])]
    monkeypatch.setattr(mod, "orca_executable", lambda: r"C:\Program Files\OrcaSlicer\orca-slicer.exe")
    assert mod.open_argv(f, "win32") == [r"C:\Program Files\OrcaSlicer\orca-slicer.exe", str(f[0])]
    monkeypatch.setattr(mod, "orca_executable", lambda: None)
    assert mod.open_argv(f, "linux") == ["xdg-open", str(f[0])]
    assert mod.open_argv(f, "win32")[:3] == ["cmd", "/c", "start"]


def test_orca_executable_skips_python(plugin, monkeypatch):
    _, mod, _ = plugin
    monkeypatch.setattr(mod.sys, "platform", "linux")
    monkeypatch.setattr(mod.os, "readlink", lambda p: "/app/bin/orca-slicer")
    assert mod.orca_executable() == "/app/bin/orca-slicer"
    monkeypatch.setattr(mod.os, "readlink", lambda p: "/usr/bin/python3.12")
    monkeypatch.setattr(mod.sys, "executable", "/usr/bin/python3.12")
    monkeypatch.setattr(mod.sys, "_base_executable", "/usr/bin/python3.12", raising=False)
    assert mod.orca_executable() is None


def test_toggle_off_replaces_in_place(plugin):
    orca, mod, opened = plugin
    cap = mod.HolesFixer()
    th = threading.Thread(target=cap.execute)
    th.start()
    while not orca._state["windows"]:
        time.sleep(0.01)
    win = orca._state["windows"][0]
    assert '"keep_originals": true' in orca._state["html"]          # default on
    win.on_message({"cmd": "ready"})
    res = wait_for(win, "results")
    key = next(r["key"] for r in res["rows"] if r["fixable"])
    win.on_message({"cmd": "apply", "selection": [key], "keep_originals": False})
    rep = wait_for(win, "report")
    assert "replaced in place" in rep["output"]["message"]
    s = zipfile.ZipFile(rep["output"]["files"][0]).read("Metadata/model_settings.config").decode()
    assert s.count("<plate>") == 1 and "(Holes Fixer)" not in s
    assert '"keep_originals": false' in orca._state["config"]        # remembered
    win.on_message({"cmd": "close"})
    th.join(5)
