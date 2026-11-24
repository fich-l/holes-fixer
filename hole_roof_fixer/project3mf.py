"""3MF-Projekt (OrcaSlicer/BambuStudio-Format) um eine Platte mit korrigierten Objekten erweitern.

Weg B: Orca exportiert das aktuelle Projekt (Plater.export_3mf_copy). Diese Datei wird
hier um neue Objekte und eine neue Platte ergänzt; die Originale bleiben unverändert.

Format (aus bbs_3mf.cpp, Orca 2.5.2):
- 3D/3dmodel.model: pro Modellobjekt ein <object> mit <components>, eine Komponente je
  Volumen (p:path auf 3D/Objects/*.model, transform = Volumenmatrix). <build><item> je
  Instanz mit der Instanzmatrix.
- 3D/Objects/*.model: pro Volumen ein <object> mit <mesh> in lokalen Volumenkoordinaten.
- Metadata/model_settings.config: Objekt-/Teil-Metadaten und <plate>-Blöcke.
- Die Plattenzugehörigkeit leitet Orca beim Laden aus der Lage ab; Platten liegen in
  einem Raster (Spaltenzahl aus der Plattenanzahl, Abstand = Bettgröße * 1,2).
"""
from __future__ import annotations

import json
import math
import re
import uuid
import zipfile
from dataclasses import dataclass, field
from xml.sax.saxutils import escape, quoteattr

import numpy as np

MODEL_PATH = "3D/3dmodel.model"
RELS_PATH = "3D/_rels/3dmodel.model.rels"
SETTINGS_PATH = "Metadata/model_settings.config"
PROJECT_PATH = "Metadata/project_settings.config"
PLATE_GAP = 1.0 / 5.0
MAX_PLATES = 36


class ProjectEditError(RuntimeError):
    """Das Projekt lässt sich nicht sicher erweitern (-> Fallback A)."""


@dataclass
class NewPart:
    vertices: np.ndarray | None     # None = Originalgeometrie übernehmen
    triangles: np.ndarray | None = None


@dataclass
class NewObject:
    source_index: int               # Index in Model.objects()
    volume_count: int
    parts: dict[int, NewPart] = field(default_factory=dict)   # Volumenindex -> neue Geometrie
    suffix: str = " (Hole Fixer)"


# ------------------------------------------------------------------ Hilfen

def column_count(count: int) -> int:
    value = math.sqrt(count)
    rounded = round(value)
    return int(rounded + 1 if value > rounded else rounded)


def plate_origin(index: int, cols: int, stride_x: float, stride_y: float) -> np.ndarray:
    row, col = divmod(index, cols)
    return np.array([col * stride_x, -row * stride_y, 0.0])


def _bed_size(project_settings: bytes) -> tuple[float, float]:
    try:
        cfg = json.loads(project_settings.decode("utf-8"))
        pts = [tuple(float(c) for c in p.split("x")) for p in cfg["printable_area"]]
    except Exception as exc:  # noqa: BLE001
        raise ProjectEditError(f"Bettgröße nicht lesbar ({exc})") from exc
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return max(xs) - min(xs), max(ys) - min(ys)


_OBJECT_RE = re.compile(r'<object\b[^>]*\bid="(\d+)"[^>]*>(.*?)</object>', re.S)
_COMPONENT_RE = re.compile(r'<component\b[^>]*/>')
_ITEM_RE = re.compile(r'<item\b[^>]*/>')


def _attr(tag: str, name: str) -> str | None:
    m = re.search(r'\b' + re.escape(name) + r'="([^"]*)"', tag)
    return m.group(1) if m else None


def _set_attr(tag: str, name: str, value: str) -> str:
    pat = re.compile(r'(\b' + re.escape(name) + r'=")[^"]*(")')
    if pat.search(tag):
        return pat.sub(lambda m: m.group(1) + value + m.group(2), tag, count=1)
    return tag.replace("/>", f' {name}="{value}"/>', 1) if tag.endswith("/>") else tag


def _uuid_attr() -> str:
    return str(uuid.uuid4())


def _fmt(x: float) -> str:
    s = f"{x:.9g}"
    return "0" if s in ("-0", "-0.0") else s


def _mesh_object_xml(obj_id: int, v: np.ndarray, f: np.ndarray) -> str:
    lines = [f'  <object id="{obj_id}" p:UUID="{_uuid_attr()}" type="model">', "   <mesh>", "    <vertices>"]
    lines += [f'     <vertex x="{_fmt(a)}" y="{_fmt(b)}" z="{_fmt(c)}"/>' for a, b, c in np.asarray(v, float).tolist()]
    lines += ["    </vertices>", "    <triangles>"]
    lines += [f'     <triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in np.asarray(f, np.int64).tolist()]
    lines += ["    </triangles>", "   </mesh>", "  </object>"]
    return "\n".join(lines)


_OBJECT_FILE_HEAD = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
    'xmlns:BambuStudio="http://schemas.bambulab.com/package/2021" '
    'xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06" requiredextensions="p">\n'
    ' <metadata name="BambuStudio:3mfVersion">1</metadata>\n <resources>\n'
)
_OBJECT_FILE_TAIL = " </resources>\n <build/>\n</model>\n"


# ------------------------------------------------------------------ Hauptfunktion

@dataclass
class EditResult:
    plate_number: int               # 1-basiert
    object_count: int
    moved_existing: bool            # vorhandene Platten wurden im Raster verschoben


def add_plate_with_objects(src: str, dst: str, expected_objects: int, new_objects: list[NewObject],
                           plate_name: str = "Hole Fixer") -> EditResult:
    with zipfile.ZipFile(src) as zin:
        names = zin.namelist()
        data = {n: zin.read(n) for n in names}
    for need in (MODEL_PATH, SETTINGS_PATH, PROJECT_PATH):
        if need not in data:
            raise ProjectEditError(f"{need} fehlt im exportierten Projekt")

    model = data[MODEL_PATH].decode("utf-8")
    settings = data[SETTINGS_PATH].decode("utf-8")
    rels = data.get(RELS_PATH, b"").decode("utf-8")

    # ---- Modellobjekte (Hüllen mit Komponenten) in Reihenfolge
    res_start = model.find("<resources>")
    res_end = model.find("</resources>")
    if res_start < 0 or res_end < 0:
        raise ProjectEditError("<resources> nicht gefunden")
    wrappers = [(int(m.group(1)), m.group(0)) for m in _OBJECT_RE.finditer(model, res_start, res_end)
                if "<components>" in m.group(2)]
    if len(wrappers) != expected_objects:
        raise ProjectEditError(f"Projekt enthält {len(wrappers)} Objekte, Orca meldet {expected_objects}")

    all_ids = [int(x) for x in re.findall(r'<object\b[^>]*\bid="(\d+)"', model)]
    for n, blob in data.items():
        if n.startswith("3D/Objects/") and n.endswith(".model"):
            all_ids += [int(x) for x in re.findall(r'<object\b[^>]*\bid="(\d+)"', blob.decode("utf-8"))]
    next_id = max(all_ids, default=0) + 1

    # ---- Platten / Raster
    plate_count = len(re.findall(r"<plate>", settings))
    if plate_count < 1:
        raise ProjectEditError("keine Platte im Projekt gefunden")
    if plate_count >= MAX_PLATES:
        raise ProjectEditError("maximale Plattenanzahl erreicht")
    bed_w, bed_d = _bed_size(data[PROJECT_PATH])
    sx, sy = bed_w * (1 + PLATE_GAP), bed_d * (1 + PLATE_GAP)
    cols_old, cols_new = column_count(plate_count), column_count(plate_count + 1)

    # Zugehörigkeit (object_id, instance_id) -> Platte
    membership: dict[tuple[int, int], int] = {}
    for p_idx, block in enumerate(re.findall(r"<plate>(.*?)</plate>", settings, re.S)):
        for inst in re.findall(r"<model_instance>(.*?)</model_instance>", block, re.S):
            oid = re.search(r'key="object_id" value="(\d+)"', inst)
            iid = re.search(r'key="instance_id" value="(\d+)"', inst)
            if oid and iid:
                membership[(int(oid.group(1)), int(iid.group(1)))] = p_idx

    # ---- Build-Items: vorhandene Platten ggf. verschieben
    build_start = model.find("<build")
    items = list(_ITEM_RE.finditer(model, build_start))
    inst_counter: dict[int, int] = {}
    item_info: dict[tuple[int, int], np.ndarray] = {}
    replacements: list[tuple[int, int, str]] = []
    moved = False
    for m in items:
        tag = m.group(0)
        oid = int(_attr(tag, "objectid") or -1)
        iid = inst_counter.get(oid, 0)
        inst_counter[oid] = iid + 1
        tr = [float(x) for x in (_attr(tag, "transform") or "1 0 0 0 1 0 0 0 1 0 0 0").split()]
        if len(tr) != 12:
            raise ProjectEditError("unerwartete Transformation im Build")
        item_info[(oid, iid)] = np.array(tr)
        plate = membership.get((oid, iid))
        if plate is not None and cols_old != cols_new:
            shift = plate_origin(plate, cols_new, sx, sy) - plate_origin(plate, cols_old, sx, sy)
            if np.linalg.norm(shift) > 1e-9:
                tr2 = list(tr)
                tr2[9:12] = (np.array(tr[9:12]) + shift).tolist()
                replacements.append((m.start(), m.end(), _set_attr(tag, "transform", " ".join(_fmt(x) for x in tr2))))
                moved = True

    new_origin = plate_origin(plate_count, cols_new, sx, sy)

    new_wrappers, new_items, new_settings_objs, new_instances, new_rels = [], [], [], [], []
    files_out: dict[str, str | bytes] = {}
    rel_ids = [int(x) for x in re.findall(r'Id="rel-(\d+)"', rels)]
    next_rel = max(rel_ids, default=0) + 1
    identify = 900000

    settings_objects = {int(m.group(1)): m.group(0) for m in
                        re.finditer(r'<object id="(\d+)"[^>]*>.*?</object>', settings, re.S)}

    for k, nobj in enumerate(new_objects):
        if not 0 <= nobj.source_index < len(wrappers):
            raise ProjectEditError("Objektindex außerhalb des Projekts")
        src_id, src_xml = wrappers[nobj.source_index]
        comps = _COMPONENT_RE.findall(src_xml)
        if len(comps) != nobj.volume_count:
            raise ProjectEditError(f"Objekt {nobj.source_index + 1}: {len(comps)} Komponenten, erwartet {nobj.volume_count}")

        wrapper_id = next_id
        next_id += 1
        file_name = f"3D/Objects/holefix_{k + 1}_{wrapper_id}.model"
        body_parts = []
        new_comps = []
        part_id_map: dict[int, int] = {}
        for vi, comp in enumerate(comps):
            old_pid = int(_attr(comp, "objectid") or -1)
            pid = next_id
            next_id += 1
            part_id_map[old_pid] = pid
            np_part = nobj.parts.get(vi)
            if np_part is not None and np_part.vertices is not None:
                body_parts.append(_mesh_object_xml(pid, np_part.vertices, np_part.triangles))
            else:
                src_path = (_attr(comp, "p:path") or "").lstrip("/")
                if src_path not in data:
                    raise ProjectEditError(f"Teildatei {src_path} fehlt")
                src_text = data[src_path].decode("utf-8")
                om = re.search(r'<object\b[^>]*\bid="%d"[^>]*>.*?</object>' % old_pid, src_text, re.S)
                if not om:
                    raise ProjectEditError(f"Teil {old_pid} nicht in {src_path}")
                ox = re.sub(r'(<object\b[^>]*\bid=")\d+(")', lambda m: f"{m.group(1)}{pid}{m.group(2)}", om.group(0), count=1)
                ox = re.sub(r'p:UUID="[^"]*"', f'p:UUID="{_uuid_attr()}"', ox, count=1)
                body_parts.append("  " + ox)
            c2 = _set_attr(comp, "p:path", "/" + file_name)
            c2 = _set_attr(c2, "objectid", str(pid))
            c2 = _set_attr(c2, "p:UUID", _uuid_attr())
            new_comps.append("    " + c2)
        files_out[file_name] = _OBJECT_FILE_HEAD + "\n".join(body_parts) + "\n" + _OBJECT_FILE_TAIL

        head = re.match(r"<object\b[^>]*>", src_xml).group(0)
        head = _set_attr(head, "id", str(wrapper_id))
        head = _set_attr(head, "p:UUID", _uuid_attr())
        new_wrappers.append("  " + head + "\n   <components>\n" + "\n".join(new_comps) + "\n   </components>\n  </object>")

        tr = item_info.get((src_id, 0))
        if tr is None:
            raise ProjectEditError(f"Objekt {nobj.source_index + 1} hat keine Instanz im Build")
        old_plate = membership.get((src_id, 0), 0)
        tr = tr.copy()
        tr[9:12] = tr[9:12] - plate_origin(old_plate, cols_old, sx, sy) + new_origin
        new_items.append(f'  <item objectid="{wrapper_id}" p:UUID="{_uuid_attr()}" '
                         f'transform="{" ".join(_fmt(x) for x in tr)}" printable="1"/>')

        # model_settings: Objektblock kopieren, IDs umschreiben, Quellenbezug entfernen
        sblock = settings_objects.get(src_id)
        if sblock is None:
            raise ProjectEditError(f"Objekt {src_id} fehlt in model_settings")
        sblock = re.sub(r'(<object id=")\d+(")', lambda m: f"{m.group(1)}{wrapper_id}{m.group(2)}", sblock, count=1)
        sblock = re.sub(r'<part id="(\d+)"',
                        lambda m: f'<part id="{part_id_map.get(int(m.group(1)), int(m.group(1)))}"', sblock)
        sblock = re.sub(r'\s*<metadata key="source_[^"]*" value="[^"]*"/>', "", sblock)
        name_m = re.search(r'(<metadata key="name" value=")([^"]*)("/>)', sblock)
        if name_m:
            sblock = sblock[:name_m.start(2)] + escape(name_m.group(2) + nobj.suffix, {'"': "&quot;"}) + sblock[name_m.end(2):]
        new_settings_objs.append("  " + sblock.strip())
        identify += 1
        new_instances.append(
            "    <model_instance>\n"
            f'      <metadata key="object_id" value="{wrapper_id}"/>\n'
            '      <metadata key="instance_id" value="0"/>\n'
            f'      <metadata key="identify_id" value="{identify}"/>\n'
            "    </model_instance>")
        new_rels.append(f' <Relationship Target="/{file_name}" Id="rel-{next_rel}" '
                        'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>')
        next_rel += 1

    # ---- 3dmodel.model zusammensetzen
    for start, end, text in sorted(replacements, reverse=True):
        model = model[:start] + text + model[end:]
    res_end = model.find("</resources>")
    model = model[:res_end] + "\n".join(new_wrappers) + "\n " + model[res_end:]
    build_end = model.find("</build>")
    if build_end < 0:
        raise ProjectEditError("</build> nicht gefunden")
    model = model[:build_end] + "\n".join(new_items) + "\n " + model[build_end:]

    # ---- model_settings.config
    last_obj = settings.rfind("</object>")
    first_plate = settings.find("<plate>")
    insert_at = last_obj + len("</object>") if 0 <= last_obj < first_plate else first_plate
    settings = settings[:insert_at] + "\n" + "\n".join(new_settings_objs) + settings[insert_at:]
    # Vorschaubilder: Orca erwartet sie je Platte (sonst scheitert z. B. der Export);
    # die Bilder der ersten Platte dienen als Platzhalter, Orca erneuert sie beim Speichern.
    pn = plate_count + 1
    thumb_xml = ""
    for key, pattern in (("thumbnail_file", "Metadata/plate_{}.png"), ("thumbnail_no_light_file", "Metadata/plate_no_light_{}.png"),
                         ("top_file", "Metadata/top_{}.png"), ("pick_file", "Metadata/pick_{}.png")):
        src_img = pattern.format(1)
        if src_img in data:
            files_out[pattern.format(pn)] = data[src_img]
            thumb_xml += f'    <metadata key="{key}" value="{pattern.format(pn)}"/>\n'
    if "Metadata/plate_1_small.png" in data:
        files_out[f"Metadata/plate_{pn}_small.png"] = data["Metadata/plate_1_small.png"]
    last_plate = settings.rfind("</plate>") + len("</plate>")
    plate_xml = (
        "\n  <plate>\n"
        f'    <metadata key="plater_id" value="{pn}"/>\n'
        f"    <metadata key=\"plater_name\" value={quoteattr(plate_name)}/>\n"
        '    <metadata key="locked" value="false"/>\n'
        + thumb_xml
        + "\n".join(new_instances) + "\n  </plate>"
    )
    settings = settings[:last_plate] + plate_xml + settings[last_plate:]

    # ---- rels
    if rels:
        rend = rels.rfind("</Relationships>")
        rels = rels[:rend] + "\n".join(new_rels) + "\n" + rels[rend:]
    else:
        rels = ('<?xml version="1.0" encoding="UTF-8"?>\n'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
                + "\n".join(new_rels) + "\n</Relationships>\n")

    data[MODEL_PATH] = model.encode("utf-8")
    data[SETTINGS_PATH] = settings.encode("utf-8")
    data[RELS_PATH] = rels.encode("utf-8")
    order = list(names) + [n for n in (RELS_PATH,) if n not in names]
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        for n in order:
            zout.writestr(n, data[n])
        for n, content in files_out.items():
            if n not in names:
                zout.writestr(n, content.encode("utf-8") if isinstance(content, str) else content)
    return EditResult(plate_count + 1, len(new_objects), moved)


def write_stl(path: str, v: np.ndarray, f: np.ndarray, name: str = "hole_fixer") -> None:
    """Binäres STL (Fallback A)."""
    import struct

    v = np.asarray(v, np.float64)
    f = np.asarray(f, np.int64)
    a, b, c = v[f[:, 0]], v[f[:, 1]], v[f[:, 2]]
    n = np.cross(b - a, c - a)
    ln = np.linalg.norm(n, axis=1)
    ln[ln == 0] = 1
    n /= ln[:, None]
    rec = np.zeros(len(f), dtype=[("n", "<f4", 3), ("a", "<f4", 3), ("b", "<f4", 3), ("c", "<f4", 3), ("attr", "<u2")])
    rec["n"], rec["a"], rec["b"], rec["c"] = n, a, b, c
    with open(path, "wb") as fh:
        fh.write(name.encode("ascii", "replace")[:80].ljust(80, b" "))
        fh.write(struct.pack("<I", len(f)))
        fh.write(rec.tobytes())


def object_plates(path: str) -> list[int | None]:
    """Platte (0-basiert) der ersten Instanz je Modellobjekt, in Orca-Objektreihenfolge."""
    with zipfile.ZipFile(path) as z:
        model = z.read(MODEL_PATH).decode("utf-8")
        settings = z.read(SETTINGS_PATH).decode("utf-8")
    res_start, res_end = model.find("<resources>"), model.find("</resources>")
    ids = [int(m.group(1)) for m in _OBJECT_RE.finditer(model, res_start, res_end) if "<components>" in m.group(2)]
    membership: dict[int, int] = {}
    for p_idx, block in enumerate(re.findall(r"<plate>(.*?)</plate>", settings, re.S)):
        for inst in re.findall(r"<model_instance>(.*?)</model_instance>", block, re.S):
            oid = re.search(r'key="object_id" value="(\d+)"', inst)
            iid = re.search(r'key="instance_id" value="(\d+)"', inst)
            if oid and iid and int(iid.group(1)) == 0:
                membership[int(oid.group(1))] = p_idx
    return [membership.get(i) for i in ids]
