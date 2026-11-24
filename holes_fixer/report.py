"""Ergebniszeilen und Abschlussbericht (ohne Orca-Abhängigkeit)."""
from __future__ import annotations

import math

import numpy as np

from . import roof
from .settings import SHAPE_LABELS, Settings


def axis_text(h) -> str:
    if h.tilt_deg < 0.5:
        return f"waagerecht, {h.azimuth_deg:.0f}° zu X"
    return f"{h.tilt_deg:.0f}° geneigt, {h.azimuth_deg:.0f}° zu X"


def _de(x: float, digits: int = 1) -> str:
    return f"{x:.{digits}f}".replace(".", ",")


def type_text(h) -> str:
    base = f"Durchgang {_de(h.depth)} mm" if h.through else f"Sackloch {_de(h.depth)} mm tief"
    if getattr(h, "cone_lo", None) is not None or getattr(h, "cone_hi", None) is not None:
        base += ", mit Senkung"
    return base


def _profile_svg(shape: str | None, h, settings: Settings) -> dict:
    """Querschnitt für die Vorschau: Lochkreis + Dachprofil (normiert auf r = 1)."""
    out: dict = {"segments": h.segments}
    if shape:
        poly = roof.roof_profile(shape, 1.0, settings.max_overhang_deg, settings.cap_height_mm / max(h.radius, 1e-6))
        if poly is not None:
            out["profile"] = [[round(float(x), 4), round(float(y), 4)] for x, y in poly]
    return out


def hole_rows(analyses, settings: Settings) -> list[dict]:
    rows = []
    for an in analyses:
        if an.error:
            rows.append({"key": f"{an.obj.index}:err", "object": an.obj.name, "object_index": an.obj.index,
                         "hole": "–", "fixable": False, "status": "error", "reason": an.error,
                         "notes": an.obj.notes})
            continue
        for d in an.decisions:
            h = d.hole
            rows.append({
                "key": f"{an.obj.index}:{h.index}",
                "object": an.obj.name,
                "object_index": an.obj.index,
                "hole": h.index,
                "diameter": round(h.diameter, 2),
                "axis": axis_text(h),
                "type": type_text(h),
                "overhang": round(h.overhang_deg, 1),
                "segments": h.segments,
                "fixable": d.fixable,
                "shape": d.shape,
                "shape_label": d.shape_label,
                "fallback": d.fallback,
                "status": h.status if not d.fixable else "ok",
                "reason": d.reason,
                "detail": d.detail,
                "attempts": [{"shape": SHAPE_LABELS[a.shape], "ok": a.ok, "reason": a.reason} for a in d.attempts],
                "preview": _profile_svg(d.shape, h, settings),
                "notes": an.obj.notes,
            })
            row = rows[-1]
            opts = an.options.get(h.index)
            if opts:
                row["options"] = [{"shape": sh, "label": SHAPE_LABELS[sh], "ok": ok, "why": roof.short_reason(reason)}
                                  for sh, (ok, reason, _cut) in opts.items()]
                row["profiles"] = {sh: _profile_svg(sh, h, settings) for sh, (ok, _r, _c) in opts.items() if ok}
                if not d.fixable and any(o["ok"] for o in row["options"]):
                    # einzeln machbar, nur im Zusammenspiel mit anderen Dächern nicht: wählbar lassen
                    row["fixable"] = True
                    row["status"] = "ok"
                    first = next(sh for sh in settings.shape_chain() + list(opts) if opts[sh][0])
                    row["shape"], row["shape_label"] = first, SHAPE_LABELS[first]
                    row["conflict"] = d.detail or d.reason
    return rows


def final_report(results, skipped_analyses, settings: Settings) -> dict:
    """results: Liste von pipeline.ObjectResult (angewandte Objekte)."""
    fixed, not_fixed = [], []
    for res in results:
        for d in res.decisions:
            entry = {"object": res.analysis.obj.name, "hole": d.hole.index,
                     "diameter": round(d.hole.diameter, 2)}
            if d.fixable:
                entry["shape"] = d.shape_label
                entry["fallback"] = d.fallback
                entry["tried"] = [SHAPE_LABELS[a.shape] for a in d.attempts if not a.ok]
                fixed.append(entry)
            elif d.reason != "nicht ausgewählt":
                entry["reason"] = d.reason
                entry["detail"] = d.detail
                not_fixed.append(entry)
    for an in skipped_analyses:
        if an.error:
            not_fixed.append({"object": an.obj.name, "hole": "–", "reason": "Objekt", "detail": an.error})
        for d in an.decisions:
            if not d.fixable:
                not_fixed.append({"object": an.obj.name, "hole": d.hole.index, "diameter": round(d.hole.diameter, 2),
                                  "reason": d.reason, "detail": d.detail})
    by_shape: dict[str, int] = {}
    for e in fixed:
        by_shape[e["shape"]] = by_shape.get(e["shape"], 0) + 1
    return {"fixed": fixed, "not_fixed": not_fixed, "by_shape": by_shape,
            "fallbacks": sum(1 for e in fixed if e["fallback"])}


def report_text(rep: dict) -> str:
    lines = [f"Angepasst: {len(rep['fixed'])} Loch/Löcher"]
    for shape, n in rep["by_shape"].items():
        lines.append(f"  {shape}: {n}")
    if rep["fallbacks"]:
        lines.append(f"  davon mit Fallback auf flachere Form: {rep['fallbacks']}")
    if rep["not_fixed"]:
        lines.append(f"Nicht anpassbar: {len(rep['not_fixed'])}")
        for e in rep["not_fixed"]:
            lines.append(f"  {e['object']} Loch {e['hole']}: {e.get('detail') or e['reason']}")
    return "\n".join(lines)
