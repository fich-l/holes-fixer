"""Einstellungen des Plugins (persistiert über die Orca-Plugin-Konfiguration)."""
from __future__ import annotations

from dataclasses import asdict, dataclass, fields
from typing import Any

SHAPES = ("teardrop", "capped", "flat")
SHAPE_LABELS = {
    "teardrop": "Teardrop",
    "capped": "Capped teardrop",
    "flat": "Flat roof",
}


@dataclass
class Settings:
    shape: str = "teardrop"          # bevorzugte Dachform, Fallback in Richtung "flat"
    max_overhang_deg: float = 45.0   # Grenzwinkel, gemessen von der Senkrechten
    cap_height_mm: float = 0.5       # Höhe des flachen Dachs über dem Kreis (gekappter Teardrop)
    min_wall_mm: float = 0.8         # Mindestwandstärke um den neuen Dachkörper
    min_diameter_enabled: bool = False
    min_diameter_mm: float = 2.0
    max_diameter_enabled: bool = False
    max_diameter_mm: float = 30.0
    keep_originals: bool = True      # fixed models on a new plate copy; False = replace in place

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "Settings":
        s = cls()
        if not data:
            return s
        for f in fields(cls):
            if f.name not in data:
                continue
            raw = data[f.name]
            try:
                if f.type in ("bool", bool):
                    value: Any = bool(raw) if not isinstance(raw, str) else raw.lower() in ("1", "true", "yes", "on")
                elif f.type in ("float", float):
                    value = float(raw)
                else:
                    value = str(raw)
            except (TypeError, ValueError):
                continue
            setattr(s, f.name, value)
        return s.validated()

    def validated(self) -> "Settings":
        if self.shape not in SHAPES:
            self.shape = "teardrop"
        self.max_overhang_deg = min(max(self.max_overhang_deg, 15.0), 80.0)
        self.cap_height_mm = max(self.cap_height_mm, 0.0)
        self.min_wall_mm = max(self.min_wall_mm, 0.0)
        self.min_diameter_mm = max(self.min_diameter_mm, 0.0)
        self.max_diameter_mm = max(self.max_diameter_mm, 0.0)
        return self

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def shape_chain(self) -> list[str]:
        """Gewählte Form und alle flacheren als Fallback."""
        return list(SHAPES[SHAPES.index(self.shape):])
