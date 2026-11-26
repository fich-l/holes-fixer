Horizontal holes sag at the top because their ceiling is a 90° overhang. **Holes Fixer** finds those holes and reshapes the roof so it prints cleanly without supports.

![Holes Fixer tab](../assets/screenshots/overview.png)

- Finds round holes with a critical overhang in any orientation, including rotated and tilted ones. Vertical holes are skipped.
- Pick the roof per hole: **teardrop**, **capped teardrop** or **flat roof**. Shapes that would break through or leave too thin a wall are greyed out, with the reason.
- 3D before/after preview of the whole part, also as a section through the hole.
- Your project stays untouched: the result is a copy, `<name>_holes fixed.3mf`. By default every affected plate is duplicated with the fixed parts in the same place; optionally the fixed models replace the originals in place.
- Runs in its own tab inside OrcaSlicer.

| Before | Teardrop | Capped teardrop |
|---|---|---|
| ![Before](../assets/screenshots/preview-before.png) | ![Teardrop](../assets/screenshots/preview-teardrop.png) | ![Capped teardrop](../assets/screenshots/preview-capped-teardrop.png) |

**Requirements:** OrcaSlicer 2.5.2 or newer. `numpy` and `manifold3d` are installed automatically on first load.

**Permissions:** `threading` (background worker) and `process` (opens the result file in OrcaSlicer).

**Limits:** round holes only; painting on modified parts is lost; with several instances only the first is analysed.

Source, issues and details: https://github.com/fich-l/holes-fixer
