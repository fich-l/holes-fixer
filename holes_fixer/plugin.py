"""Dünne Orca-Schicht: Modell lesen, Oberfläche, Projekt-Export und Übergabe an Orca.

Zwei Einstiege mit derselben Oberfläche (ui/dialog.html):
- Tab „Holes Fixer“ im Hauptfenster (Capability-Typ pages), mit eigenem Worker-Thread.
- Script „Holes Fixer“ (▶ im Plugins-Dialog): Fenster, Worker = Orcas Script-Thread.

Threading (Orca 2.5.2): Nachrichten der Seite (on_message) kommen auf dem UI-Thread an.
Dort passieren Projekt-Export (export_3mf_copy verlangt den UI-Thread) und das Auslesen des
Modells (Momentaufnahme, damit nichts parallel zu Änderungen in Orca gelesen wird).
Rechenarbeit läuft auf dem Worker.
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import traceback
from pathlib import Path

import numpy as np

import orca

from . import pipeline, preview, project3mf, report
from .settings import SHAPE_LABELS, SHAPES, Settings

PLUGIN_NAME = "Holes Fixer"
EXPORT_NAME = "HolesFixer_Export.3mf"
RESULT_SUFFIX = "_holes fixed"


# ------------------------------------------------------------------ Pfade / Rechte

def work_dir() -> Path:
    """Arbeitsordner im Plugin-Installationsordner (liegt in data_dir(), daher ohne Rückfrage beschreibbar)."""
    here = Path(__file__).resolve()
    for parent in here.parents:
        if parent.name == "__whl_extracted__":
            return parent.parent / "work"
    return here.parent / "work"


def app_bundle() -> str | None:
    for cand in (sys.executable, getattr(sys, "_base_executable", "")):
        if not cand:
            continue
        for p in Path(cand).resolve().parents:
            if p.suffix == ".app":
                return str(p)
    return None


def orca_executable() -> str | None:
    """Path of the running OrcaSlicer binary (Linux/Windows), or None if it can't be determined."""
    cands = []
    if sys.platform.startswith("linux"):
        try:
            cands.append(os.readlink("/proc/self/exe"))   # also correct inside Flatpak/AppImage
        except OSError:
            pass
    cands += [sys.executable, getattr(sys, "_base_executable", "")]
    for c in cands:
        if c and "orca" in Path(c).name.lower() and "python" not in Path(c).name.lower():
            return c
    return None


def open_argv(files: list[Path], platform: str | None = None) -> list[str]:
    """Command that opens `files` in OrcaSlicer on this platform.

    macOS: `open -a <OrcaSlicer.app>`. Linux/Windows: start Orca's own executable with the
    files (a new Orca window); without it, the desktop's default handler (xdg-open / start)."""
    platform = platform or sys.platform
    paths = [str(f) for f in files]
    if platform == "darwin":
        app = app_bundle()
        return (["open", "-a", app] if app else ["open"]) + paths
    exe = orca_executable()
    if exe:
        return [exe] + paths
    if platform.startswith("win"):
        return ["cmd", "/c", "start", ""] + paths
    return ["xdg-open"] + paths[:1]


def result_name(stem: str) -> str:
    """Dateiname des Ergebnisses: Name des Originalprojekts + "_holes fixed"."""
    safe = "".join("_" if c in '/\\:*?"<>|' else c for c in (stem or "").strip()) or "Project"
    return f"{safe}{RESULT_SUFFIX}.3mf"


def declare_permissions() -> None:
    """Vorab nur `threading` (eigener Worker für den Tab). Der Öffnen-Aufruf hängt vom
    Projektnamen ab und Orca vergleicht Prozessaufrufe exakt; `open -a OrcaSlicer <Ergebnis>`
    läuft auf dem UI-Thread, dort fragt Orca beim ersten Mal je Projekt nach."""
    try:
        orca.request_permissions(threading=True)
    except (AttributeError, TypeError):
        pass


def page_html(settings: Settings, mode: str) -> str:
    html = (Path(__file__).parent / "ui" / "dialog.html").read_text(encoding="utf-8")
    return html.replace("/*INITIAL*/null", json.dumps({"settings": settings.to_dict(), "mode": mode}))


# ------------------------------------------------------------------ Modell lesen

def read_objects(model, indices: list[int] | None = None) -> list[pipeline.ObjectInput]:
    out = []
    for oi, obj in enumerate(model.objects()):
        if indices is not None and oi not in indices:
            continue
        parts, notes = [], []
        vols = obj.volumes()
        for vi, vol in enumerate(vols):
            if vol.is_model_part():
                mesh = vol.mesh()
                parts.append(pipeline.PartInput(
                    vi, vol.name,
                    np.array(mesh.vertices(), dtype=np.float64),
                    np.array(mesh.triangles(), dtype=np.int64),
                    np.array(vol.matrix(), dtype=np.float64)))
            elif vol.is_negative_volume():
                notes.append("Negative volumes are ignored")
        if obj.instance_count() > 1:
            notes.append("Several instances: only instance 1 is analysed and copied")
        if obj.is_fdm_support_painted() or obj.is_seam_painted() or obj.is_mm_painted():
            notes.append("Painting on modified parts is lost")
        inst = obj.instance(0)
        o = pipeline.ObjectInput(oi, obj.name or f"Object {oi + 1}", parts,
                                 np.array(inst.matrix(), dtype=np.float64), obj.instance_count(),
                                 sorted(set(notes)), len(vols))
        out.append(o)
    return out


# ------------------------------------------------------------------ Sitzung

class Session:
    def __init__(self, cap, sink=None):
        self.cap = cap
        self.sink = sink                # Tab: cap.post_message; Fenster: None (window.post)
        self.previews: dict[str, dict] = {}
        self._worker: threading.Thread | None = None
        self.q: queue.Queue = queue.Queue()
        self.cancel = threading.Event()
        self.window = None
        self.settings = Settings.from_dict(self._load_config())
        self.export_path: Path | None = None
        self.export_error = ""
        self.analyses: list[pipeline.ObjectAnalysis] = []
        self.to_open: list[Path] = []
        self.scope = "plate"
        self.project_stem = ""

    # ---------------- Konfiguration
    def _load_config(self) -> dict:
        try:
            return json.loads(self.cap.get_config() or "{}")
        except Exception:  # noqa: BLE001
            return {}

    # ---------------- UI-Thread
    def on_message(self, msg):
        try:
            cmd = (msg or {}).get("cmd")
            if cmd in ("ready", "analyse"):
                if cmd == "analyse":
                    self.settings = Settings.from_dict(msg.get("settings"))
                    self.scope = msg.get("scope", self.scope)
                    self.cap.save_config(json.dumps(self.settings.to_dict()))
                self.cancel.clear()
                self._export_project()
                indices, scope_text = self._object_indices()
                objs = read_objects(orca.host.model(), indices)
                self.q.put(("analyse", (objs, scope_text)))
            elif cmd == "preview":
                self.q.put(("preview", (str(msg.get("key")), msg.get("shape"),
                                        "half" if msg.get("variant") == "half" else "full")))
            elif cmd == "apply":
                if "keep_originals" in msg:      # output option lives next to the button
                    self.settings.keep_originals = bool(msg["keep_originals"])
                    self.cap.save_config(json.dumps(self.settings.to_dict()))
                self.cancel.clear()
                self.q.put(("apply", list(msg.get("selection") or [])))
            elif cmd == "cancel":
                self.cancel.set()
            elif cmd == "open":
                self._open_in_orca()
            elif cmd == "close":
                self.q.put(("close", None))
                if self.window is not None:
                    self.window.close()
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self.post({"type": "error", "text": f"{type(exc).__name__}: {exc}"})

    def on_close(self, *_):
        self.cancel.set()
        self.q.put(("close", None))

    def _export_project(self):
        """Projekt bei jeder Analyse neu exportieren (es kann sich seitdem geändert haben)."""
        self.export_path, self.export_error = None, ""
        try:
            wd = work_dir()
            wd.mkdir(parents=True, exist_ok=True)
            path = wd / EXPORT_NAME
            plater = orca.host.plater()
            try:
                self.project_stem = Path(plater.project_path() or "").stem
            except Exception:  # noqa: BLE001
                self.project_stem = ""
            plater.export_3mf_copy(str(path))
            self.export_path = path
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self.export_error = f"{type(exc).__name__}: {exc}"

    def _open_in_orca(self):
        if not self.to_open:
            return
        argv = open_argv(self.to_open)
        try:
            subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=not sys.platform.startswith("win"))
            self.post({"type": "opened", "files": [p.name for p in self.to_open]})
        except Exception as exc:  # noqa: BLE001
            self.post({"type": "error", "text": (
                f"Saved, but Orca couldn't be started automatically ({exc}). Open it with File › Open: "
                f"{self.to_open[0]}")})

    # ---------------- Worker
    def post(self, payload):
        try:
            if self.sink is not None:
                self.sink(payload)
            elif self.window is not None:
                self.window.post(payload)
        except Exception:  # noqa: BLE001
            pass

    def _loop(self, alive=lambda: True):
        while True:
            try:
                cmd, arg = self.q.get(timeout=1.0)
            except queue.Empty:
                if not alive():
                    break
                continue
            if cmd == "close":
                break
            try:
                if cmd == "analyse":
                    self.analyse(*arg)
                elif cmd == "apply":
                    self.apply(arg)
                elif cmd == "preview":
                    self.preview(*arg)
            except Exception as exc:  # noqa: BLE001
                traceback.print_exc()
                self.post({"type": "error", "text": f"{type(exc).__name__}: {exc}"})

    def run(self):
        """Fenster-Modus (Script): blockiert Orcas Script-Worker bis zum Schließen."""
        ui = orca.host.ui
        self.window = ui.create_window(html=page_html(self.settings, "window"), title=PLUGIN_NAME,
                                       width=1280, height=800, on_message=self.on_message,
                                       on_close=self.on_close, style=ui.WINDOW_MODAL)
        self._loop(alive=lambda: self.window.is_open())
        return orca.ExecutionResult.success(message="")

    def start_worker(self):
        """Tab-Modus: eigener Worker-Thread (Berechtigung `threading`)."""
        if self._worker is None or not self._worker.is_alive():
            self._worker = threading.Thread(target=self._loop, name="HolesFixer", daemon=True)
            self._worker.start()

    def _object_indices(self) -> tuple[list[int] | None, str]:
        model = orca.host.model()
        if self.scope == "all" or self.export_path is None:
            return None, "All plates"
        plates = project3mf.object_plates(str(self.export_path))
        cur = model.current_plate_index()
        idx = [i for i, p in enumerate(plates) if p == cur]
        return idx, f"Plate {cur + 1}"

    def analyse(self, objs: list[pipeline.ObjectInput], scope_text: str):
        self.analyses = []
        self.previews = {}
        for k, obj in enumerate(objs):
            if self.cancel.is_set():
                self.post({"type": "status", "text": "Cancelled", "progress": None})
                return
            ntri = sum(len(p.triangles) for p in obj.parts)
            self.post({"type": "status", "text": f"Analysing {obj.name} ({ntri} triangles) …",
                       "progress": k / max(len(objs), 1)})
            self.analyses.append(pipeline.analyse_object(obj, self.settings))
        rows = report.hole_rows(self.analyses, self.settings)
        self.post({"type": "results", "rows": rows, "scope": scope_text, "objects": len(objs),
                   "settings": self.settings.to_dict(),
                   "export_ok": self.export_path is not None, "export_error": self.export_error})

    def preview(self, key: str, shape: str | None = None, variant: str = "full"):
        """Ganzes Teil vorher/nachher; nachher mit der gewählten Form (sonst dem Vorschlag)."""
        oi, hi = (int(x) for x in key.split(":"))
        an = next((a for a in self.analyses if a.obj.index == oi), None)
        dec = next((d for d in (an.decisions if an else []) if d.hole.index == hi), None)
        if an is None or dec is None or an.solid is None:
            self.post({"type": "preview", "key": key, "shape": shape, "error": "Hole no longer exists. Run the analysis again."})
            return
        opts = an.options.get(hi, {})
        if shape not in opts:
            shape = dec.shape if dec.fixable else next((sh for sh, o in opts.items() if o[0]), None)
        cache = f"{key}:{shape}:{variant}"
        if cache not in self.previews:
            cut = opts[shape][2] if shape in opts and opts[shape][0] else None
            try:
                data = preview.hole_preview(an.solid, dec.hole, cut, variant)
            except Exception as exc:  # noqa: BLE001
                traceback.print_exc()
                self.post({"type": "preview", "key": key, "shape": shape, "error": f"Preview not available: {exc}"})
                return
            data["label"] = f"{an.obj.name}, hole {hi}"
            data["shape"] = SHAPE_LABELS.get(shape, "") if cut is not None else ""
            self.previews[cache] = data
        self.post({"type": "preview", "key": key, "shape": shape, "variant": variant, "data": self.previews[cache]})

    def apply(self, selection: list):
        """selection: Einträge {"key": "obj:loch", "shape": Form} (oder nur der Schlüssel)."""
        chosen: dict[int, dict[int, str | None]] = {}
        for item in selection:
            key, shape = (item.get("key"), item.get("shape")) if isinstance(item, dict) else (item, None)
            oi, hi = str(key).split(":")
            chosen.setdefault(int(oi), {})[int(hi)] = shape if shape in SHAPES else None
        results, skipped = [], []
        work = [an for an in self.analyses if an.obj.index in chosen]
        for k, an in enumerate(work):
            if self.cancel.is_set():
                self.post({"type": "status", "text": "Cancelled", "progress": None})
                return
            self.post({"type": "status", "text": f"Fixing {an.obj.name} …", "progress": k / max(len(work), 1)})
            picks = chosen[an.obj.index]
            shapes = {hi: sh for hi, sh in picks.items() if sh}
            res = pipeline.apply_object(an, self.settings, set(picks), shapes or None)
            results.append(res)
        skipped = [an for an in self.analyses if an.obj.index not in chosen]
        changed = [r for r in results if r.changed]
        rep = report.final_report(results, skipped, self.settings)
        out_info = {"method": None, "files": [], "message": ""}
        if changed:
            out_info = self._write_output(changed)
        print(report.report_text(rep))
        self.post({"type": "report", "report": rep, "output": out_info})

    def _write_output(self, changed: list[pipeline.ObjectResult]) -> dict:
        wd = work_dir()
        wd.mkdir(parents=True, exist_ok=True)
        model = orca.host.model()
        # Weg B: Projektkopie + Kopie jeder betroffenen Platte
        if self.export_path is not None:
            try:
                new_objs = []
                for r in changed:
                    parts = {pr.part.volume_index: project3mf.NewPart(pr.vertices, pr.triangles)
                             for pr in r.parts if pr.changed}
                    new_objs.append(project3mf.NewObject(r.analysis.obj.index,
                                                         r.analysis.obj.volume_count or len(r.analysis.obj.parts),
                                                         parts))
                dst = wd / result_name(self.project_stem)
                if not self.settings.keep_originals:
                    rep = project3mf.replace_objects_in_place(str(self.export_path), str(dst),
                                                              len(model.objects()), new_objs, title=dst.stem)
                    self.to_open = [dst]
                    msg = (f"Saved “{dst.name}”: {rep.objects} model(s) replaced in place with the fixed "
                           "version. Orca opens it in a new window, or asks first if “Single instance” is on.")
                    return {"method": "B", "files": [str(dst)], "message": msg}
                info = project3mf.add_plates_with_objects(str(self.export_path), str(dst),
                                                          len(model.objects()), new_objs,
                                                          title=dst.stem)
                self.to_open = [dst]
                pairs = ", ".join(f"plate {n} (copy of plate {s})"
                                  for n, s in zip(info.plate_numbers, info.source_plates))
                msg = (f"Saved “{dst.name}” with {pairs}. Every part keeps its position; fixed parts are "
                       "named “(Holes Fixer)”. Orca opens it in a new window, or asks first if "
                       "“Single instance” is on.")
                if info.moved_existing:
                    msg += " Note: the extra plates changed Orca’s plate grid."
                return {"method": "B", "files": [str(dst)], "message": msg}
            except project3mf.ProjectEditError as exc:
                fallback_reason = str(exc)
            except Exception as exc:  # noqa: BLE001
                traceback.print_exc()
                fallback_reason = f"{type(exc).__name__}: {exc}"
        else:
            fallback_reason = f"Project export failed ({self.export_error})"
        # Weg A: korrigierte Objekte als STL importieren
        files = []
        for r in changed:
            v, f = r.world_mesh()
            safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in r.analysis.obj.name)[:40]
            path = wd / f"HolesFixer_{r.analysis.obj.index + 1}_{safe}.stl"
            project3mf.write_stl(str(path), v, f, r.analysis.obj.name)
            files.append(path)
        self.to_open = files
        return {"method": "A", "files": [str(p) for p in files],
                "message": f"Fallback (imported onto the current plate): {fallback_reason}"}


# ------------------------------------------------------------------ Registrierung

class HolesFixer(orca.script.ScriptPluginCapabilityBase):
    def get_name(self):
        return PLUGIN_NAME

    def get_default_config(self):
        return Settings().to_dict()

    def execute(self):
        try:
            return Session(self).run()
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            return orca.ExecutionResult.failure(orca.PluginResult.RecoverableError,
                                                f"{type(exc).__name__}: {exc}")


_PagesBase = getattr(getattr(orca, "pages", None), "PagesPluginCapabilityBase", None)

if _PagesBase is not None:
    class HolesFixerPage(_PagesBase):
        """Tab „Holes Fixer“ im Orca-Hauptfenster."""

        def __init__(self):
            super().__init__()
            self._session: Session | None = None

        def get_name(self):
            return PLUGIN_NAME

        def get_default_config(self):
            return Settings().to_dict()

        def _get_session(self) -> Session:
            if self._session is None:
                self._session = Session(self, sink=self.post_message)
            self._session.start_worker()
            return self._session

        def get_ui(self):
            sess = self._get_session()
            return page_html(sess.settings, "page")

        def on_message(self, message):
            self._get_session().on_message(message)
else:  # pragma: no cover - Orca ohne pages-API
    HolesFixerPage = None


@orca.plugin
class HolesFixerPlugin(orca.base):
    def register_capabilities(self):
        declare_permissions()
        if HolesFixerPage is not None:
            orca.register_capability(HolesFixerPage)
        orca.register_capability(HolesFixer)
