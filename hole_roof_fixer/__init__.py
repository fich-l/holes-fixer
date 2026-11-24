"""Hole Roof Fixer – OrcaSlicer-Plugin.

Erkennung und Geometrie (detect, roof, pipeline, project3mf) sind ohne Orca nutzbar.
Nur innerhalb von OrcaSlicer wird zusätzlich die Plugin-Schicht geladen.
"""
__version__ = "0.1.0"

try:
    import orca as _orca
except ImportError:  # außerhalb von OrcaSlicer (Tests)
    _orca = None

if _orca is not None and hasattr(_orca, "script"):
    from .plugin import HoleRoofFixer, HoleRoofFixerPlugin  # noqa: F401  (registriert das Plugin)
