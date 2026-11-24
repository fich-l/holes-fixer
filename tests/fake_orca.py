"""Minimaler Ersatz für das `orca`-Modul von OrcaSlicer 2.5.2 (nur was das Plugin nutzt)."""
from __future__ import annotations

import shutil
import sys
import types

import numpy as np


class _Mesh:
    def __init__(self, v, f):
        self._v = np.asarray(v, np.float32)
        self._f = np.asarray(f, np.int32)

    def vertices(self):
        return self._v

    def triangles(self):
        return self._f


class Volume:
    def __init__(self, v, f, matrix, name="teil", kind="part"):
        self._mesh = _Mesh(v, f)
        self._m = np.asarray(matrix, float)
        self.name = name
        self.kind = kind

    def mesh(self):
        return self._mesh

    def matrix(self):
        return self._m.copy()

    def is_model_part(self):
        return self.kind == "part"

    def is_negative_volume(self):
        return self.kind == "negative"


class Instance:
    def __init__(self, matrix):
        self._m = np.asarray(matrix, float)

    def matrix(self):
        return self._m.copy()


class ModelObject:
    def __init__(self, name, volumes, instances):
        self.name = name
        self._v = volumes
        self._i = instances

    def volumes(self):
        return self._v

    def instance(self, i):
        return self._i[i]

    def instance_count(self):
        return len(self._i)

    def is_fdm_support_painted(self):
        return False

    is_seam_painted = is_mm_painted = is_fdm_support_painted


class Model:
    def __init__(self, objects, plate=0):
        self._o = objects
        self._plate = plate

    def objects(self):
        return self._o

    def current_plate_index(self):
        return self._plate


class Plater:
    def __init__(self, project_3mf, project_path="/Users/test/Projekte/Mein Halter.3mf"):
        self.project = project_3mf
        self._path = project_path

    def project_path(self):
        return self._path

    def export_3mf_copy(self, path):
        shutil.copyfile(self.project, path)


class Window:
    def __init__(self, on_message, on_close):
        self.on_message = on_message
        self.on_close = on_close
        self.posted = []
        self._open = True

    def post(self, data):
        self.posted.append(data)

    def is_open(self):
        return self._open

    def close(self):
        self._open = False


def install(model: Model, plater: Plater):
    orca = types.ModuleType("orca")
    state = {"windows": [], "permissions": None, "registered": []}

    class _Base:
        def get_config(self):
            return state.get("config", "{}")

        def save_config(self, cfg):
            state["config"] = cfg
            return True

    class ScriptBase(_Base):
        pass

    class ExecutionResult:
        def __init__(self, status, message=""):
            self.status, self.message = status, message

        @staticmethod
        def success(message="", data=""):
            return ExecutionResult("success", message)

        @staticmethod
        def failure(status, message, data=""):
            return ExecutionResult("failure", message)

    class PagesBase(_Base):
        def post_message(self, data):
            state.setdefault("page_posts", []).append(data)

    orca.script = types.SimpleNamespace(ScriptPluginCapabilityBase=ScriptBase)
    orca.pages = types.SimpleNamespace(PagesPluginCapabilityBase=PagesBase)
    orca.base = _Base
    orca.plugin = lambda cls: cls
    orca.register_capability = lambda cls: state["registered"].append(cls)
    orca.request_permissions = lambda **kw: state.__setitem__("permissions", kw)
    orca.ExecutionResult = ExecutionResult
    orca.PluginResult = types.SimpleNamespace(RecoverableError="recoverable")

    def create_window(html, title="", width=0, height=0, on_message=None, on_close=None, style=0, on_submit=None):
        w = Window(on_message, on_close)
        state["windows"].append(w)
        state["html"] = html
        return w

    orca.host = types.SimpleNamespace(
        model=lambda: model,
        plater=lambda: plater,
        ui=types.SimpleNamespace(create_window=create_window, WINDOW_MODAL=1, WINDOW_MODELESS=0),
    )
    orca._state = state
    sys.modules["orca"] = orca
    return orca
