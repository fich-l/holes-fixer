"""3MF-Projekt (OrcaSlicer/BambuStudio-Format) um Platten mit korrigierten Objekten erweitern.

Weg B: Orca exportiert das aktuelle Projekt (Plater.export_3mf_copy). Diese Datei wird
hier ergänzt: je Platte mit einem geänderten Objekt eine Kopie dieser Platte (alle Objekte an
derselben Stelle, geänderte mit neuer Geometrie); die Originale bleiben unverändert.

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
    suffix: str = " (Holes Fixer)"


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
        raise ProjectEditError(f"Cannot read the bed size ({exc})") from exc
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
    plate_numbers: list[int]        # neue Platten, 1-basiert
    source_plates: list[int]        # zugehörige Quellplatten, 1-basiert
    object_count: int               # Objekte auf den neuen Platten (geändert + mitkopiert)
    moved_existing: bool            # vorhandene Platten wurden im Raster verschoben

    @property
    def plate_number(self) -> int:
        return self.plate_numbers[0]


_THUMB_KEYS = (("thumbnail_file", "Metadata/plate_{}.png"), ("thumbnail_no_light_file", "Metadata/plate_no_light_{}.png"),
               ("top_file", "Metadata/top_{}.png"), ("pick_file", "Metadata/pick_{}.png"))
_PLATE_SKIP_KEYS = {"plater_id", "plater_name"} | {k for k, _ in _THUMB_KEYS}


def add_plates_with_objects(src: str, dst: str, expected_objects: int, new_objects: list[NewObject],
                            plate_name: str = "Holes Fixer", title: str | None = None) -> EditResult:
    """Für jede Platte mit einem geänderten Objekt eine neue Platte anhängen.

    Die neue Platte ist eine Kopie der Quellplatte: alle Objekte (Instanzen) dieser Platte an
    derselben Stelle relativ zur Platte; geänderte Objekte mit neuer Geometrie und Namenszusatz,
    alle anderen unverändert. Plattenspezifische Einstellungen werden übernommen. Vorhandene
    Platten bleiben unverändert (bei geänderter Spaltenzahl des Rasters werden sie mitsamt
    ihren Objekten verschoben, so wie Orca es tut)."""
    with zipfile.ZipFile(src) as zin:
        names = zin.namelist()
        data = {n: zin.read(n) for n in names}
    for need in (MODEL_PATH, SETTINGS_PATH, PROJECT_PATH):
        if need not in data:
            raise ProjectEditError(f"{need} missing from the exported project")

    model = data[MODEL_PATH].decode("utf-8")
    settings = data[SETTINGS_PATH].decode("utf-8")
    rels = data.get(RELS_PATH, b"").decode("utf-8")

    # ---- Modellobjekte (Hüllen mit Komponenten) in Reihenfolge
    res_start = model.find("<resources>")
    res_end = model.find("</resources>")
    if res_start < 0 or res_end < 0:
        raise ProjectEditError("<resources> not found")
    wrappers = [(int(m.group(1)), m.group(0)) for m in _OBJECT_RE.finditer(model, res_start, res_end)
                if "<components>" in m.group(2)]
    if len(wrappers) != expected_objects:
        raise ProjectEditError(f"Project has {len(wrappers)} objects, Orca reports {expected_objects}")
    index_of = {wid: i for i, (wid, _) in enumerate(wrappers)}

    all_ids = [int(x) for x in re.findall(r'<object\b[^>]*\bid="(\d+)"', model)]
    for n, blob in data.items():
        if n.startswith("3D/Objects/") and n.endswith(".model"):
            all_ids += [int(x) for x in re.findall(r'<object\b[^>]*\bid="(\d+)"', blob.decode("utf-8"))]
    next_id = max(all_ids, default=0) + 1

    # ---- Platten / Zugehörigkeit (object_id, instance_id) -> Platte
    plate_blocks = re.findall(r"<plate>(.*?)</plate>", settings, re.S)
    plate_count = len(plate_blocks)
    if plate_count < 1:
        raise ProjectEditError("No plate found in the project")
    membership: dict[tuple[int, int], int] = {}
    for p_idx, block in enumerate(plate_blocks):
        for inst in re.findall(r"<model_instance>(.*?)</model_instance>", block, re.S):
            oid = re.search(r'key="object_id" value="(\d+)"', inst)
            iid = re.search(r'key="instance_id" value="(\d+)"', inst)
            if oid and iid:
                membership[(int(oid.group(1)), int(iid.group(1)))] = p_idx

    changed: dict[int, NewObject] = {}
    for nobj in new_objects:
        if not 0 <= nobj.source_index < len(wrappers):
            raise ProjectEditError("Object index outside the project")
        changed[nobj.source_index] = nobj

    # ---- Build-Items
    build_start = model.find("<build")
    items = list(_ITEM_RE.finditer(model, build_start))
    inst_counter: dict[int, int] = {}
    item_tags: dict[tuple[int, int], tuple[re.Match, np.ndarray]] = {}
    for m in items:
        tag = m.group(0)
        oid = int(_attr(tag, "objectid") or -1)
        iid = inst_counter.get(oid, 0)
        inst_counter[oid] = iid + 1
        tr = [float(x) for x in (_attr(tag, "transform") or "1 0 0 0 1 0 0 0 1 0 0 0").split()]
        if len(tr) != 12:
            raise ProjectEditError("unerwartete Transformation im Build")
        item_tags[(oid, iid)] = (m, np.array(tr))

    # Quellplatten: alle Platten mit einer Instanz eines geänderten Objekts
    source_plates = sorted({membership[key] for key in item_tags
                            if key[0] in index_of and index_of[key[0]] in changed and key in membership})
    if not source_plates:
        raise ProjectEditError("Modified objects are not on any plate")
    total = plate_count + len(source_plates)
    if total > MAX_PLATES:
        raise ProjectEditError("Maximum number of plates reached")
    bed_w, bed_d = _bed_size(data[PROJECT_PATH])
    sx, sy = bed_w * (1 + PLATE_GAP), bed_d * (1 + PLATE_GAP)
    cols_old, cols_new = column_count(plate_count), column_count(total)

    # vorhandene Platten im neuen Raster nachführen
    replacements: list[tuple[int, int, str]] = []
    moved = False
    if cols_old != cols_new:
        for key, (m, tr) in item_tags.items():
            plate = membership.get(key)
            if plate is None:
                continue
            shift = plate_origin(plate, cols_new, sx, sy) - plate_origin(plate, cols_old, sx, sy)
            if np.linalg.norm(shift) > 1e-9:
                tr2 = tr.copy()
                tr2[9:12] += shift
                replacements.append((m.start(), m.end(), _set_attr(m.group(0), "transform", " ".join(_fmt(x) for x in tr2))))
                moved = True

    new_wrappers, new_items, new_settings_objs, new_rels, plate_xmls = [], [], [], [], []
    files_out: dict[str, str | bytes] = {}
    rel_ids = [int(x) for x in re.findall(r'Id="rel-(\d+)"', rels)]
    next_rel = max(rel_ids, default=0) + 1
    identify = 900000
    settings_objects = {int(m.group(1)): m.group(0) for m in
                        re.finditer(r'<object id="(\d+)"[^>]*>.*?</object>', settings, re.S)}
    file_counter = 0
    object_count = 0

    def copy_object(obj_index: int, nobj: NewObject | None) -> int:
        """Objekt (Hülle, Teile, Einstellungen) kopieren; Teile ggf. mit neuer Geometrie."""
        nonlocal next_id, next_rel, file_counter
        src_id, src_xml = wrappers[obj_index]
        comps = _COMPONENT_RE.findall(src_xml)
        if nobj is not None and len(comps) != nobj.volume_count:
            raise ProjectEditError(f"Object {obj_index + 1}: {len(comps)} components, expected {nobj.volume_count}")
        wrapper_id = next_id
        next_id += 1
        file_counter += 1
        file_name = f"3D/Objects/holefix_{file_counter}_{wrapper_id}.model"
        body_parts, new_comps = [], []
        part_id_map: dict[int, int] = {}
        for vi, comp in enumerate(comps):
            old_pid = int(_attr(comp, "objectid") or -1)
            pid = next_id
            next_id += 1
            part_id_map[old_pid] = pid
            np_part = nobj.parts.get(vi) if nobj is not None else None
            if np_part is not None and np_part.vertices is not None:
                body_parts.append(_mesh_object_xml(pid, np_part.vertices, np_part.triangles))
            else:
                src_path = (_attr(comp, "p:path") or "").lstrip("/")
                if src_path not in data:
                    raise ProjectEditError(f"Part file {src_path} missing")
                src_text = data[src_path].decode("utf-8")
                om = re.search(r'<object\b[^>]*\bid="%d"[^>]*>.*?</object>' % old_pid, src_text, re.S)
                if not om:
                    raise ProjectEditError(f"Part {old_pid} not in {src_path}")
                ox = re.sub(r'(<object\b[^>]*\bid=")\d+(")', lambda mm: f"{mm.group(1)}{pid}{mm.group(2)}", om.group(0), count=1)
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

        sblock = settings_objects.get(src_id)
        if sblock is None:
            raise ProjectEditError(f"Object {src_id} missing from model_settings")
        sblock = re.sub(r'(<object id=")\d+(")', lambda mm: f"{mm.group(1)}{wrapper_id}{mm.group(2)}", sblock, count=1)
        sblock = re.sub(r'<part id="(\d+)"',
                        lambda mm: f'<part id="{part_id_map.get(int(mm.group(1)), int(mm.group(1)))}"', sblock)
        sblock = re.sub(r'\s*<metadata key="source_[^"]*" value="[^"]*"/>', "", sblock)
        if nobj is not None and nobj.suffix:
            name_m = re.search(r'(<metadata key="name" value=")([^"]*)("/>)', sblock)
            if name_m:
                sblock = (sblock[:name_m.start(2)] + escape(name_m.group(2) + nobj.suffix, {'"': "&quot;"})
                          + sblock[name_m.end(2):])
        new_settings_objs.append("  " + sblock.strip())
        new_rels.append(f' <Relationship Target="/{file_name}" Id="rel-{next_rel}" '
                        'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>')
        next_rel += 1
        return wrapper_id

    new_plate_numbers = []
    for j, sp in enumerate(source_plates):
        pn = plate_count + j + 1
        new_plate_numbers.append(pn)
        origin_old = plate_origin(sp, cols_old, sx, sy)
        origin_new = plate_origin(pn - 1, cols_new, sx, sy)
        instances_xml = []
        for obj_index, (src_id, _) in enumerate(wrappers):
            on_plate = sorted(iid for (oid, iid) in item_tags if oid == src_id and membership.get((oid, iid)) == sp)
            if not on_plate:
                continue
            wid = copy_object(obj_index, changed.get(obj_index))
            object_count += 1
            for new_iid, iid in enumerate(on_plate):
                m, tr = item_tags[(src_id, iid)]
                tr2 = tr.copy()
                tr2[9:12] = tr2[9:12] - origin_old + origin_new
                printable = _attr(m.group(0), "printable") or "1"
                new_items.append(f'  <item objectid="{wid}" p:UUID="{_uuid_attr()}" '
                                 f'transform="{" ".join(_fmt(x) for x in tr2)}" printable="{printable}"/>')
                identify += 1
                instances_xml.append(
                    "    <model_instance>\n"
                    f'      <metadata key="object_id" value="{wid}"/>\n'
                    f'      <metadata key="instance_id" value="{new_iid}"/>\n'
                    f'      <metadata key="identify_id" value="{identify}"/>\n'
                    "    </model_instance>")

        # Plattenblock: Einstellungen der Quellplatte übernehmen, Name/ID/Bilder neu
        src_block = plate_blocks[sp]
        keep = [ln.strip() for ln in re.findall(r"<metadata\b[^>]*/>", re.sub(r"<model_instance>.*?</model_instance>", "", src_block, flags=re.S))
                if (_attr(ln, "key") or "") not in _PLATE_SKIP_KEYS]
        src_name = _attr(re.search(r'<metadata key="plater_name"[^>]*/>', src_block).group(0), "value") \
            if re.search(r'<metadata key="plater_name"[^>]*/>', src_block) else ""
        label = f"{plate_name} – {src_name}" if src_name and src_name != str(sp + 1) else f"{plate_name} – Plate {sp + 1}"
        thumb_xml = ""
        for key, pattern in _THUMB_KEYS:
            src_img = pattern.format(sp + 1) if pattern.format(sp + 1) in data else pattern.format(1)
            if src_img in data:
                files_out[pattern.format(pn)] = data[src_img]
                thumb_xml += f'    <metadata key="{key}" value="{pattern.format(pn)}"/>\n'
        small = f"Metadata/plate_{sp + 1}_small.png" if f"Metadata/plate_{sp + 1}_small.png" in data else "Metadata/plate_1_small.png"
        if small in data:
            files_out[f"Metadata/plate_{pn}_small.png"] = data[small]
        plate_xmls.append(
            "\n  <plate>\n"
            f'    <metadata key="plater_id" value="{pn}"/>\n'
            f"    <metadata key=\"plater_name\" value={quoteattr(label)}/>\n"
            + "".join(f"    {ln}\n" for ln in keep)
            + thumb_xml
            + "\n".join(instances_xml) + "\n  </plate>")

    # ---- 3dmodel.model zusammensetzen
    for start, end, text in sorted(replacements, reverse=True):
        model = model[:start] + text + model[end:]
    if title:
        tline = f'<metadata name="Title">{escape(title)}</metadata>'
        if re.search(r'<metadata name="Title">.*?</metadata>', model, re.S):
            model = re.sub(r'<metadata name="Title">.*?</metadata>', lambda _m: tline, model, count=1, flags=re.S)
        else:
            mpos = model.find("<metadata")
            model = model[:mpos] + tline + "\n " + model[mpos:] if mpos >= 0 else model
    res_end = model.find("</resources>")
    model = model[:res_end] + "\n".join(new_wrappers) + "\n " + model[res_end:]
    build_end = model.find("</build>")
    if build_end < 0:
        raise ProjectEditError("</build> not found")
    model = model[:build_end] + "\n".join(new_items) + "\n " + model[build_end:]

    # ---- model_settings.config
    last_obj = settings.rfind("</object>")
    first_plate = settings.find("<plate>")
    insert_at = last_obj + len("</object>") if 0 <= last_obj < first_plate else first_plate
    settings = settings[:insert_at] + "\n" + "\n".join(new_settings_objs) + settings[insert_at:]
    last_plate = settings.rfind("</plate>") + len("</plate>")
    settings = settings[:last_plate] + "".join(plate_xmls) + settings[last_plate:]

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
    return EditResult(new_plate_numbers, [sp + 1 for sp in source_plates], object_count, moved)


@dataclass
class ReplaceResult:
    objects: int        # objects whose geometry was replaced
    parts: int          # parts (volumes) whose mesh was replaced


def _set_title(model: str, title: str | None) -> str:
    if not title:
        return model
    tline = f'<metadata name="Title">{escape(title)}</metadata>'
    if re.search(r'<metadata name="Title">.*?</metadata>', model, re.S):
        return re.sub(r'<metadata name="Title">.*?</metadata>', lambda _m: tline, model, count=1, flags=re.S)
    mpos = model.find("<metadata")
    return model[:mpos] + tline + "\n " + model[mpos:] if mpos >= 0 else model


def replace_objects_in_place(src: str, dst: str, expected_objects: int, new_objects: list[NewObject],
                             title: str | None = None) -> ReplaceResult:
    """Replace the geometry of changed parts in a copy of the project, in place.

    Only the <mesh> of each changed part's object is swapped; ids, transforms, names, plates,
    instances and settings stay as they are. All instances of an object get the fixed geometry."""
    with zipfile.ZipFile(src) as zin:
        names = zin.namelist()
        data = {n: zin.read(n) for n in names}
    if MODEL_PATH not in data:
        raise ProjectEditError(f"{MODEL_PATH} missing from the exported project")
    model = data[MODEL_PATH].decode("utf-8")
    res_start, res_end = model.find("<resources>"), model.find("</resources>")
    if res_start < 0 or res_end < 0:
        raise ProjectEditError("<resources> not found")
    wrappers = [(int(m.group(1)), m.group(0)) for m in _OBJECT_RE.finditer(model, res_start, res_end)
                if "<components>" in m.group(2)]
    if len(wrappers) != expected_objects:
        raise ProjectEditError(f"Project has {len(wrappers)} objects, Orca reports {expected_objects}")

    texts: dict[str, str] = {}
    objects = parts = 0
    for nobj in new_objects:
        if not 0 <= nobj.source_index < len(wrappers):
            raise ProjectEditError("Object index outside the project")
        _wid, wxml = wrappers[nobj.source_index]
        comps = _COMPONENT_RE.findall(wxml)
        if len(comps) != nobj.volume_count:
            raise ProjectEditError(f"Object {nobj.source_index + 1}: {len(comps)} components, expected {nobj.volume_count}")
        changed = False
        for vi, comp in enumerate(comps):
            np_part = nobj.parts.get(vi)
            if np_part is None or np_part.vertices is None:
                continue
            path = (_attr(comp, "p:path") or "").lstrip("/")
            pid = int(_attr(comp, "objectid") or -1)
            if path not in data:
                raise ProjectEditError(f"Part file {path} missing")
            text = texts.get(path) or data[path].decode("utf-8")
            om = re.search(r'(<object\b[^>]*\bid="%d"[^>]*>)(.*?)(</object>)' % pid, text, re.S)
            if not om or "<mesh>" not in om.group(2):
                raise ProjectEditError(f"Part {pid} not in {path}")
            new_mesh = re.search(r"<mesh>.*</mesh>", _mesh_object_xml(pid, np_part.vertices, np_part.triangles), re.S).group(0)
            body = re.sub(r"<mesh>.*?</mesh>", lambda _m: new_mesh, om.group(2), count=1, flags=re.S)
            texts[path] = text[:om.start(2)] + body + text[om.end(2):]
            parts += 1
            changed = True
        objects += changed

    data[MODEL_PATH] = _set_title(model, title).encode("utf-8")
    for path, text in texts.items():
        data[path] = text.encode("utf-8")
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        for n in names:
            zout.writestr(n, data[n])
    return ReplaceResult(objects, parts)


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
