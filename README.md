# Holes Fixer – OrcaSlicer plugin

Finds round holes whose ceiling has a critical overhang in the part's current orientation (the
classic case is a horizontal bore). Where there is room, it reshapes the roof so it prints:
**teardrop**, **capped teardrop** or **flat roof**. The result is a project copy named
`<project name>_holes fixed.3mf`. Every affected plate is added to it as a **copy**, with all parts
in the same place; the original plates stay unchanged. A report at the end lists what was fixed and
which holes could not be fixed, and why.

Tested with OrcaSlicer **2.5.2** (macOS; reported working on Linux/Flatpak), Python plugin system, bundled CPython 3.12.

## Installation

1. Build the wheel (or use the prebuilt `dist/holes_fixer-<version>-py3-none-any.whl`):
   ```bash
   python3.12 -m pip install build && python3.12 -m build --wheel
   ```
2. OrcaSlicer → **Plugins** → dropdown next to “Browse plugins” → **Install local plugin** →
   select `dist/holes_fixer-<version>-py3-none-any.whl`.
   If “Hole-Roof-Fixer” was installed before, uninstall it first (different package name).
3. On first load, Orca installs the dependencies `numpy` and `manifold3d` through its bundled
   `uv` (needs internet once).
4. Open the **“Holes Fixer”** tab in Orca's main window (next to Prepare/Preview).
   Alternatively: Plugins dialog → “Holes Fixer” (script) → ▶.

### Permissions

| Permission | Value | Purpose |
|---|---|---|
| `threading` | – | Worker thread for the tab (analysis, preview and fixing run in the background). |
| `process` | macOS: `['open', '-a', '<OrcaSlicer.app>', '<result file>']` · Linux/Windows: `['<orca executable>', '<result file>']` | Opens the generated project in Orca. |

Orca matches process calls exactly, and the file name depends on the project. So Orca asks
**once per project** the first time the result is opened (also for the STL call in fallback A).

All files (project copy, result, STLs if any) live in the plugin folder under
`~/Library/Application Support/OrcaSlicer/orca_plugins/<plugin>/work/`. That folder is inside
Orca's data folder and needs no file permission.

## Workflow

1. On start, the plugin exports the current project (`Plater.export_3mf_copy`) and analyses the
   objects on the **current plate** (switchable to “All plates”).
2. The table shows, for each hole with a critical overhang:
   - object, diameter, orientation, through or blind hole with its depth, and the overhang angle,
   - a **roof shape** selector (teardrop / capped / flat). Each shape is checked for that hole on
     its own; shapes that don't fit are greyed out with a short reason (“breaks through”, “wall too
     thin”).

   The preselected shape is the preferred one from the settings, or the next one that fits. All
   fixable holes are ticked.
3. **3D preview** on the right: click a row. It shows the **whole part**, **before** and **after**
   (with the chosen shape; the selected hole is blue). The view starts at the hole's mouth, from a
   direction with nothing in front of it; zoom out to see the whole part. **Section** additionally
   cuts the part lengthwise through the hole axis. Drag to rotate, scroll to zoom, double-click to
   reset.
4. **Fix holes**: the plugin checks each hole once more with its chosen shape against the
   intermediate state (other new roofs), then runs the booleans.
5. **Path B (default):** it copies the project to `<project name>_holes fixed.3mf` (title too; an
   unsaved project becomes `Project_holes fixed.3mf`) and adds **a copy of every plate on which a
   part changed** (“Holes Fixer – Plate n”). The copy holds all parts of the source plate in the
   same place: fixed parts with new geometry and “(Holes Fixer)” in their name, all others
   unchanged. Plate settings are carried over. Existing plates stay unchanged. It then opens the
   copy with `open -a`.
   - With **“Single instance” off** in Orca, the copy opens in a *new Orca window*. Your open
     project is left alone.
   - With single instance on, Orca asks whether to open the file as a project. That replaces the
     open project, the undo history is lost, and the project is then called
     `<project name>_holes fixed`.
   - With **“Add fixed models on a new plate and keep the originals”** turned off (checkbox next
     to “Fix holes”, on by default), the fixed models instead **replace the originals in place**:
     same plate, position and settings, no extra plates.
6. **Path A (fallback):** if the export or the rebuild fails, the fixed objects are imported onto
   the current plate as STL files. Orca then chooses their position, and per-object settings are
   lost.
7. The final report shows:
   - the number of fixed holes per shape, including fallbacks,
   - every hole that couldn't be fixed, with the reason.

## Settings (persistent)

| Setting | Default | Meaning |
|---|---|---|
| Roof shape | Teardrop | preferred shape; falls back automatically teardrop → capped → flat when space is short |
| Max. overhang | 45° | overhang (from vertical) at which a hole becomes critical; also the teardrop's flank angle |
| Cap | 0.5 mm | height of the flat cap above the hole circle for the capped teardrop |
| Min. wall | 0.8 mm | wall that must remain around the new roof |
| Ø from / Ø to | off | optional diameter filter (filtered holes appear grey) |
| Keep originals | on | add fixed models on a new plate copy; off = replace the models in place |

## How it works

- **Detection** (`detect.py`):
  - The world mesh is computed from the instance and volume matrices (mirrored instances get
    their triangle winding flipped).
  - Triangles whose normals differ by less than 50° are joined into regions.
  - The axis is the smallest eigenvector of the normal covariance. Triangles pointing along the
    axis are removed iteratively.
  - Crease edges between facets provide extra axis candidates. This also finds holes that merge
    with neighbouring faces over a shallow edge (e.g. a 45° countersink).
  - A countersink or chamfer at a hole end (a widening surface at 15–75°) is assigned to the hole.
    Report: “countersunk”.
  - Then a circle fit, and concave (hole) vs. convex (boss).
  - Whether a hole is critical comes from the actual facet normals.
  - Whether an end is open is decided by a point-in-solid test.
  - The exit zones at both ends come from the coverage of the unrolled hole wall.
- **Roof** (`roof.py`):
  - The roof apex points along the projection of +Z into the cross-section plane, also for
    rotated and tilted axes.
  - The cutting body is a prism along the axis:
    - for through holes, 1 mm past the exit faces,
    - for blind holes, exactly to the bottom.
  - It is subtracted with `manifold3d`; the result is guaranteed to be manifold.
  - Countersink or chamfer at a hole end: the roof profile runs straight through it to its end
    as a simple extrusion. At the bottom of the countersink, where it is narrower than the roof, a
    notch forms; the rest of the countersink stays round.
  - In the cylinder, the roof sits on the hole's actual facet outline (not an ideal circle). Only
    the roof cap is cut; it touches the hole wall only along the two edges where the roof begins.
- **Space check:**
  1. The roof region (profile minus hole circle) must lie entirely inside the current solid,
     otherwise the hole “breaks through” (to the outside, into hole #k, or into the new roof of
     another hole).
  2. The roof region widened by the minimum wall must lie inside the solid as well, otherwise the
     “wall is too thin”.
  - Exit exception: if the roof only pokes out right at an open hole end (at most one hole radius
    deep, e.g. because the outer surface slopes down there), that is not a breakthrough, just like
    an obliquely exiting hole.
  3. Holes are checked one after another against the intermediate state.
- **Project** (`project3mf.py`):
  - Adds a copy plate with all its objects to the exported 3MF for each affected plate.
  - Computes the plate grid like Orca (column count from the number of plates, spacing = bed
    size × 1.2). If the column count changes, existing plates move along.

## Known limitations

- Orca 2.5.2's plugin API can't modify the model directly, read the selection, or highlight
  anything in the 3D view. Hence the object scope and checkboxes, and the plugin's own preview.
- Round holes only. Hexagonal holes and slots are not detected. Holes with fewer than 8 segments
  are not detected reliably.
- Partially cut holes (hole wall < 360°) and poor circle fits are reported as “uncertain
  detection” and left unchanged. Clearly non-circular concave surfaces (e.g. large inner fillets)
  are not treated as holes.
- Holes without a ceiling (bearing seat, U-groove, a bore through a chamfered edge) appear grey as
  “Open at the top, no roof needed”.
- A stepped bore (e.g. Ø24 counterbore + Ø20) appears as two holes, one per diameter.
- Negative volumes are ignored. Holes that only exist because of a negative volume are not found.
- With several instances, only instance 1 is analysed; the fixed geometry applies to all instances
  on the copy plate.
- Painting (support, seam, colour) on modified parts is lost. Object settings are kept in path B.
- The wall check is conservative. If the existing side wall next to the hole is already thinner
  than the minimum wall, the hole can be rejected as “wall too thin”.
- The 3MF project format is internal to Orca. After Orca updates, path B may fail; fallback A then
  takes over automatically.
- A copy plate's thumbnails are initially those of the source plate. Orca refreshes them on save.

## Development

```bash
uv venv -p 3.12 .venv && uv pip install --python .venv/bin/python numpy manifold3d pytest build setuptools wheel
.venv/bin/python -m pytest
```

- `tests/test_detect.py` and `tests/test_fix.py` test detection and geometry on generated bodies.
  Among other things they check that the result is watertight and unchanged outside the roof
  regions.
- `tests/test_project3mf.py` tests the 3MF rebuild on a file produced by Orca 2.5.2. If Orca is
  installed, an integration test also runs through the Orca CLI and checks that Orca assigns the
  new object to plate 2.
- `tests/test_plugin_flow.py` tests the complete plugin flow with a fake `orca` module.

`docs/phase0.md` holds the API research.

## License

GPL-3.0-or-later, see [LICENSE](LICENSE).
