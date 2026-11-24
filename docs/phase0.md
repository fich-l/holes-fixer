# Phase 0 – Recherche (Stand 2026-11-24)

## Installationen
- OrcaSlicer 2.5.2: `~/Applications/OrcaSlicer 2.5.2.app` (gebündeltes CPython **3.12.13**, `tools/uv`).
  `/Applications/OrcaSlicer.app` ist **2.3.2** und hat kein Plugin-System.
- Plugin-Daten: `~/Library/Application Support/OrcaSlicer/orca_plugins/`
  (`_subscribed/<user>/<uuid>/` für Cloud-Plugins, `<name>/` für lokale, `.install_state.json` mit Rechten).
- numpy liegt bereits in `python/packages/cp312`.

## Referenz-Plugins (kopiert nach `reference_plugins/`, Originale unverändert)
- **BumpMesh** (`rt-1.0.1` Wheel): reines Texturpaket. Capability `ResourceTexture`,
  liefert nur `get_texture_dir()`. Die Verformung macht Orcas eigener Displacement-Dialog.
  Kein Python-Code, der Geometrie verändert.
- **OrcaCAD** (0.9.28, Pages-Capability): rendert mit OpenSCAD eine STL in den eigenen Cache und
  übergibt sie per `subprocess.Popen(["open", "-a", "<OrcaSlicer.app>", "<datei.stl>"])` an die
  *laufende* Orca-Instanz (macOS: Dokument-öffnen-Event; Windows: WM_COPYDATA). Orca importiert sie wie
  per Drag & Drop. Rückmeldung, ob der Import geklappt hat, gibt es nicht. Rechte: `process`
  (exakter argv-String), `threading`.

## Host-API 2.5.2 (Doku + Strings aus dem Binary)
- Modell nur lesend: `Model.objects()`, `ModelObject.volumes()/instances()`, `ModelVolume.mesh()/matrix()`,
  `TriangleMesh.vertices()/triangles()/face_normals()/is_manifold()`, `ModelInstance.matrix()/is_left_handed()`,
  `Model.current_plate_index`.
- Einzige schreibende Calls: Preset-Edits (`orca.host.preset.*.update/begin_update`) und
  `Plater.export_3mf_copy(path)` (schreibt das aktuelle Projekt als 3MF-Kopie).
- **Nicht vorhanden:** Objekt hinzufügen/ersetzen, Datei importieren, Platte anlegen, Auswahl abfragen,
  Geometrie in der 3D-Ansicht hervorheben.
- Script-`execute()` läuft in 2.5.2 auf einem Hintergrund-Worker; UI-Calls werden auf den UI-Thread marshalled.
- UI: `show_dialog`/`create_window` (HTML, `orca.submit/postMessage`), `create_progress_dialog`, `push_notification`.
- Konfiguration: `get_default_config()/get_config()/save_config()` + optionale HTML-Config-Seite.
- Rechte: `orca.request_permissions(fs_read, fs_readwrite, network_http, network_socket, process, threading)`;
  FsCreate/FsDelete fragen immer nach; `data_dir()` ist ohnehin les-/schreibbar.

## manifold3d
`pip install manifold3d` mit dem gebündelten Python 3.12 und Boolean-Test: funktioniert (Status NoError).
Im Plugin über PEP-723 `dependencies = ["numpy", "manifold3d"]`.
