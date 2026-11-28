"""DXF read and write for plan, interior and zoning files.

JSON is in metres; DXF is in millimetres ($INSUNITS = 4), saved as DXF R2018 (AC1032)
and drawn for printing at 1:100 (text heights and $DIMSCALE are set for that scale).

What the architect edits, and what is regenerated
-------------------------------------------------
* Walls: the editable wall is its **centreline** (a LINE) on ``A-WALL-CNTR-<TYPE>``.
  The layer is the wall type: move a wall by moving its centreline; change its type
  by moving the line to another A-WALL-CNTR layer. ``A-WALL`` (outlines) and
  ``A-WALL-PATT`` (solid hatch) are drawn from the centrelines on every export and are
  ignored on import, so edits made only to the outline are lost.
* Doors (``A-DOOR``) and windows (``A-GLAZ``) are blocks with attributes. Move a door
  along its wall, or mirror it to change the hinge side or swing; the hinge end and
  swing side are read back from the insert's full transform.
* Rooms (``A-AREA``) are closed polylines on the wall centrelines; ``A-AREA-IDEN`` holds
  the room name and net area (regenerated).
* Zones (zoning) are closed polylines on ``Z-<ZONE>`` layers, e.g. ``Z-THAI-KITCHEN``.

Every room, wall, door, window, zone and furniture item carries its stable id in XDATA
(application ``FLOORPLAN_SUITE``), so a moved element keeps its identity.
File-level data that has no geometry (schema_version, refs, wall types, assumptions...)
is stored as JSON in an XRECORD under the named dictionary ``FLOORPLAN_SUITE``.
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

import ezdxf
from ezdxf.enums import TextEntityAlignment
from ezdxf.math import Vec3
from shapely.geometry import Polygon
from shapely.geometry.polygon import orient
from shapely.ops import polylabel

from . import geometry as g

APPID = "FLOORPLAN_SUITE"
DXF_VERSION = "R2018"
SCALE = 100          # drawn for 1:100
MM = 1000.0          # DXF units per metre

# --- drafting conventions (presentation only; building dimensions live in packs/) ---
TEXT_H = {"name": 2.5 * SCALE, "area": 1.8 * SCALE, "tag": 1.5 * SCALE, "grid": 3.0 * SCALE}
WALL_TYPE_LAYER = {"external": "A-WALL-CNTR-EXTR", "internal": "A-WALL-CNTR-INTR",
                   "partition": "A-WALL-CNTR-PRTN", "virtual": "A-WALL-CNTR-VIRT"}
LAYER_WALL_TYPE = {v: k for k, v in WALL_TYPE_LAYER.items()}
FIXTURE_CATEGORIES = {"sanitary", "kitchen", "laundry"}
# name: (ACI colour, lineweight in 1/100 mm, linetype, plot)
LAYERS = {
    "A-WALL": (7, 50, "Continuous", True),
    "A-WALL-PATT": (8, 9, "Continuous", True),
    "A-WALL-CNTR-EXTR": (1, 13, "CENTER", False),
    "A-WALL-CNTR-INTR": (1, 13, "CENTER", False),
    "A-WALL-CNTR-PRTN": (1, 13, "CENTER", False),
    "A-WALL-CNTR-VIRT": (8, 13, "DASHED", False),
    "A-DOOR": (3, 25, "Continuous", True),
    "A-GLAZ": (4, 18, "Continuous", True),
    "A-AREA": (6, 13, "Continuous", False),
    "A-AREA-IDEN": (7, 18, "Continuous", True),
    "A-FURN": (8, 18, "Continuous", True),
    "A-FLOR-FIXT": (5, 18, "Continuous", True),
    "A-FURN-PLHD": (1, 25, "DASHED", True),
    "S-GRID": (8, 13, "CENTER", True),
    "S-GRID-IDEN": (8, 18, "Continuous", True),
    "C-PROP": (2, 35, "PHANTOM", True),
    "A-SITE-ENVL": (2, 18, "DASHED", True),
    "A-ANNO-ROUT": (30, 25, "Continuous", True),
}
INSUNITS_TO_M = {1: 0.0254, 2: 0.3048, 4: 0.001, 5: 0.01, 6: 1.0}

PLAN_META_KEYS = ["schema_version", "kind", "units", "refs", "building_type", "wall_types", "circulation", "assumptions"]
INTERIOR_META_KEYS = ["schema_version", "kind", "units", "refs", "block_libraries", "door_changes", "warnings"]
ZONING_META_KEYS = [
    "schema_version", "kind", "units", "refs", "building_type", "north_deg", "module", "setbacks_applied",
    "envelope", "grid", "archetype", "entries", "spine", "routes", "leftover", "assumptions",
]


class DxfError(Exception):
    pass


# --------------------------------------------------------------------------- small helpers


def _mm(p) -> tuple[float, float]:
    return (round(p[0] * MM, 3), round(p[1] * MM, 3))


def _m(v: float, f: float) -> float:
    return g.mm(v * f)


def zone_layer(zone_id: str) -> str:
    """`Z-thai-kitchen` -> `Z-THAI-KITCHEN` (ids only; display names never become layer names)."""
    stem = zone_id[2:] if zone_id.startswith("Z-") else zone_id
    return "Z-" + re.sub(r"[^A-Z0-9_-]", "_", stem.upper())


def _set_xdata(entity, data: dict[str, Any]) -> None:
    tags = []
    for k, v in data.items():
        if v is None:
            v = ""
        elif isinstance(v, bool):
            v = "true" if v else "false"
        tags.append((1000, f"{k}={v}"))
    entity.set_xdata(APPID, tags)


def _get_xdata(entity) -> dict[str, str]:
    if not entity.has_xdata(APPID):
        return {}
    out = {}
    for tag in entity.get_xdata(APPID):
        if tag.code == 1000 and "=" in tag.value:
            k, v = tag.value.split("=", 1)
            out[k] = v
    return out


def _none(v: str | None) -> str | None:
    return v if v else None


def _bool(v: str | None, default: bool = True) -> bool:
    return default if v in (None, "") else v == "true"


def _new_doc() -> ezdxf.document.Drawing:
    doc = ezdxf.new(DXF_VERSION, setup=True)
    doc.header["$INSUNITS"] = 4
    doc.header["$MEASUREMENT"] = 1
    doc.header["$LUNITS"] = 2
    doc.header["$DIMSCALE"] = SCALE
    doc.header["$LTSCALE"] = SCALE / 4
    doc.appids.add(APPID)
    for name, (colour, lw, lt, plot) in LAYERS.items():
        layer = doc.layers.add(name, color=colour, linetype=lt, lineweight=lw)
        layer.dxf.plot = 1 if plot else 0
    return doc


def _layer(doc, name: str, colour: int = 7) -> str:
    if name not in doc.layers:
        doc.layers.add(name, color=colour)
    return name


def _write_meta(doc, name: str, data: dict) -> None:
    root = doc.rootdict.get(APPID) or doc.rootdict.add_new_dict(APPID)
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    xr = root.add_xrecord(name)
    xr.extend([(1, text[i:i + 240]) for i in range(0, len(text), 240)] or [(1, "")])


def _read_meta(doc, name: str) -> dict | None:
    root = doc.rootdict.get(APPID)
    if root is None or name not in root:
        return None
    return json.loads("".join(t.value for t in root.get(name).tags if t.code == 1))


def _units_factor(doc, issues: list[str]) -> float:
    code = doc.header.get("$INSUNITS", 0)
    if code in INSUNITS_TO_M:
        return INSUNITS_TO_M[code]
    issues.append(f"drawing units ($INSUNITS={code}) unknown; assumed millimetres")
    return 0.001


def _attdefs(block, tags: list[str]) -> None:
    for i, tag in enumerate(tags):
        block.add_attdef(tag, (0, -i * TEXT_H["tag"]), dxfattribs={"height": TEXT_H["tag"], "flags": 1, "layer": "0"})


def _attribs(insert) -> dict[str, str]:
    return {a.dxf.tag: a.dxf.text for a in insert.attribs}


def _ring_from_lwpolyline(e, f: float) -> list[list[float]]:
    pts = [(_m(x, f), _m(y, f)) for x, y in e.get_points("xy")]
    if len(pts) > 1 and math.dist(pts[0], pts[-1]) < g.EPS:
        pts = pts[:-1]
    return g.ring_of(orient(Polygon(pts), 1.0))


# --------------------------------------------------------------------------- blocks


def _door_block(doc, kind: str, width: float, thickness: float) -> str:
    """Door block in a local frame: x along the wall, origin at the opening centre on the
    centreline; the hinge is at local -x and the leaf opens towards local +y."""
    W, T = round(width * MM), round(thickness * MM)
    name = f"FPS-DOOR-{kind.upper()}-{W}x{T}"
    if name in doc.blocks:
        return name
    b = doc.blocks.new(name)
    h = W / 2
    if kind == "swing":
        b.add_line((-h, 0), (-h, W))
        b.add_arc((-h, 0), W, 0, 90)
    elif kind == "double_swing":
        b.add_line((-h, 0), (-h, h))
        b.add_arc((-h, 0), h, 0, 90)
        b.add_line((h, 0), (h, h))
        b.add_arc((h, 0), h, 90, 180)
    elif kind == "sliding":
        y0 = T / 2 + 15
        b.add_lwpolyline([(-h, y0), (h + 50, y0), (h + 50, y0 + 30), (-h, y0 + 30)], close=True)
    elif kind == "pocket":
        b.add_lwpolyline([(-h - W, -15), (h, -15), (h, 15), (-h - W, 15)], close=True)
    for s in (-h, h):  # jambs
        b.add_line((s, -T / 2), (s, T / 2))
    _attdefs(b, ["ID", "KIND", "WIDTH", "HEIGHT", "WALL", "ROLE"])
    return name


def _window_block(doc, kind: str, width: float, thickness: float) -> str:
    W, T = round(width * MM), round(thickness * MM)
    name = f"FPS-WIN-{kind.upper()}-{W}x{T}"
    if name in doc.blocks:
        return name
    b = doc.blocks.new(name)
    h = W / 2
    for y in (-T / 2, 0, T / 2):
        b.add_line((-h, y), (h, y))
    for s in (-h, h):
        b.add_line((s, -T / 2), (s, T / 2))
    _attdefs(b, ["ID", "KIND", "WIDTH", "SILL", "HEAD", "WALL", "ROOM"])
    return name


def _furniture_block(doc, block: str, w: float, d: float, placeholder: bool) -> str:
    """Furniture block centred on its insert; front (use side) at local +y."""
    W, D = round(w * MM), round(d * MM)
    name = f"FPS-PLHD-{W}x{D}" if placeholder else f"FPS-FURN-{block}"
    if name in doc.blocks:
        return name
    b = doc.blocks.new(name)
    hw, hd = W / 2, D / 2
    b.add_lwpolyline([(-hw, -hd), (hw, -hd), (hw, hd), (-hw, hd)], close=True)
    if placeholder:
        b.add_line((-hw, -hd), (hw, hd))
        b.add_line((-hw, hd), (hw, -hd))
    else:
        inset = min(100.0, D / 5)
        b.add_line((-hw, hd - inset), (hw, hd - inset))  # marks the front
    _attdefs(b, ["ID", "BLOCK"])
    return name


def _insert(msp, name, at_m, rotation, layer, attribs, xdata, xscale=1.0, yscale=1.0):
    ins = msp.add_blockref(name, _mm(at_m), dxfattribs={"layer": layer, "rotation": rotation,
                                                         "xscale": xscale, "yscale": yscale})
    ins.add_auto_attribs({k: "" if v is None else str(v) for k, v in attribs.items()})
    _set_xdata(ins, xdata)
    return ins


# --------------------------------------------------------------------------- plan: write


def _draw_plan(doc, plan: dict) -> None:
    msp = doc.modelspace()
    walls = {w["id"]: w for w in plan["walls"]}

    # wall centrelines: the editable model
    for w in plan["walls"]:
        line = msp.add_line(_mm(w["a"]), _mm(w["b"]), dxfattribs={"layer": WALL_TYPE_LAYER[w["type"]]})
        _set_xdata(line, {"id": w["id"], "left": w["left"], "right": w["right"], "thickness": w["thickness"]})

    # wall outlines + hatch: regenerated presentation
    solid = g.walls_solid(plan)
    polys = list(getattr(solid, "geoms", [solid]))
    hatch = msp.add_hatch(color=8, dxfattribs={"layer": "A-WALL-PATT"})
    for poly in polys:
        if poly.is_empty:
            continue
        rings = [poly.exterior, *poly.interiors]
        for k, ring in enumerate(rings):
            pts = [_mm(p) for p in list(ring.coords)[:-1]]
            msp.add_lwpolyline(pts, close=True, dxfattribs={"layer": "A-WALL"})
            hatch.paths.add_polyline_path(pts, is_closed=True, flags=1 if k == 0 else 16)

    # doors
    for d in plan["doors"]:
        w = walls[d["wall_id"]]
        a, u, n, _ = g.wall_frame(w)
        at = (a[0] + u[0] * d["offset"], a[1] + u[1] * d["offset"])
        sx = -1.0 if d.get("hinge") == "b" else 1.0
        sy = float(g.opening_side(w, d["opens_into"]))
        name = _door_block(doc, d["kind"], d["width"], w["thickness"])
        _insert(msp, name, at, math.degrees(math.atan2(u[1], u[0])), "A-DOOR",
                {"ID": d["id"], "KIND": d["kind"], "WIDTH": round(d["width"] * MM), "HEIGHT": round(d["height"] * MM),
                 "WALL": d["wall_id"], "ROLE": d["role"]},
                {"id": d["id"]}, xscale=sx, yscale=sy)

    # windows
    for win in plan["windows"]:
        w = walls[win["wall_id"]]
        a, u, _, _ = g.wall_frame(w)
        at = (a[0] + u[0] * win["offset"], a[1] + u[1] * win["offset"])
        name = _window_block(doc, win["kind"], win["width"], w["thickness"])
        _insert(msp, name, at, math.degrees(math.atan2(u[1], u[0])), "A-GLAZ",
                {"ID": win["id"], "KIND": win["kind"], "WIDTH": round(win["width"] * MM),
                 "SILL": round(win["sill"] * MM), "HEAD": round(win["head"] * MM),
                 "WALL": win["wall_id"], "ROOM": win["room_id"]},
                {"id": win["id"]})

    # rooms + labels
    for r in plan["rooms"]:
        pl = msp.add_lwpolyline([_mm(p) for p in r["polygon"]], close=True, dxfattribs={"layer": "A-AREA"})
        _set_xdata(pl, {"id": r["id"], "room_type": r["room_type"], "name": r["name"],
                        "programme_room": r["programme_room"], "zone_id": r["zone_id"], "enclosed": r["enclosed"]})
        net = g.room_net(plan, r)
        spot = polylabel(net if net.geom_type == "Polygon" else max(net.geoms, key=lambda p: p.area), tolerance=0.05)
        for role, text, dy, h in (("name", r["name"], 0.15, TEXT_H["name"]),
                                  ("area", f"{r['area_net_m2']:.2f} m²", -0.2, TEXT_H["area"])):
            t = msp.add_text(text, height=h, dxfattribs={"layer": "A-AREA-IDEN"})
            t.set_placement(_mm((spot.x, spot.y + dy)), align=TextEntityAlignment.MIDDLE_CENTER)
            _set_xdata(t, {"id": r["id"], "role": role})


def write_plan(plan: dict, path: str | Path) -> Path:
    """Write plan.json content to a DXF file (mm, R2018, 1:100)."""
    doc = _new_doc()
    _draw_plan(doc, plan)
    _write_meta(doc, "META_PLAN", {k: plan[k] for k in PLAN_META_KEYS if k in plan})
    path = Path(path)
    doc.saveas(path)
    return path


# --------------------------------------------------------------------------- plan: read


def _door_handing(insert, wall) -> tuple[str, int, Vec3]:
    """(hinge end 'a'|'b', swing side +1 left / -1 right, insert point) from the full transform."""
    m = insert.matrix44()
    origin = m.transform((0, 0, 0))
    x_axis = m.transform_direction((1, 0, 0))
    y_axis = m.transform_direction((0, 1, 0))
    _, u, n, _ = g.wall_frame(wall)
    hinge = "a" if x_axis.x * u[0] + x_axis.y * u[1] > 0 else "b"
    side = 1 if y_axis.x * n[0] + y_axis.y * n[1] > 0 else -1
    return hinge, side, origin


def _project(wall, p_m) -> tuple[float, float]:
    """(offset along the wall from a, distance off the centreline), metres."""
    a, u, n, _ = g.wall_frame(wall)
    dx, dy = p_m[0] - a[0], p_m[1] - a[1]
    return dx * u[0] + dy * u[1], dx * n[0] + dy * n[1]


def _next_id(prefix: str, used: set[str], width: int) -> str:
    i = 1
    while f"{prefix}{i:0{width}d}" in used:
        i += 1
    new = f"{prefix}{i:0{width}d}"
    used.add(new)
    return new


def _read_plan_doc(doc, issues: list[str]) -> dict:
    f = _units_factor(doc, issues)
    meta = _read_meta(doc, "META_PLAN")
    if meta is None:
        issues.append("no floorplan-suite metadata in this DXF; refs, wall types and assumptions are empty")
        meta = {"schema_version": None, "kind": "plan", "units": {"length": "m", "area": "m2", "angle": "deg"},
                "refs": {}, "building_type": None, "wall_types": {}, "circulation": [], "assumptions": []}
    msp = doc.modelspace()
    wall_types = meta.get("wall_types", {})

    walls, used_w = [], set()
    pending = []
    for e in msp.query("LINE"):
        wtype = LAYER_WALL_TYPE.get(e.dxf.layer)
        if wtype is None:
            continue
        x = _get_xdata(e)
        a = [_m(e.dxf.start.x, f), _m(e.dxf.start.y, f)]
        b = [_m(e.dxf.end.x, f), _m(e.dxf.end.y, f)]
        if math.dist(a, b) < g.EPS:
            issues.append(f"zero-length wall on {e.dxf.layer} ignored")
            continue
        if wtype in wall_types:
            thick = wall_types[wtype]["thickness"]
        elif x.get("thickness"):
            thick = float(x["thickness"])
        else:
            issues.append(f"no thickness known for wall type {wtype}; used 0")
            thick = 0.0
        rec = {"id": x.get("id"), "type": wtype, "a": a, "b": b, "thickness": thick,
               "left": x.get("left") or "outside", "right": x.get("right") or "outside"}
        if rec["id"] and rec["id"] not in used_w:
            used_w.add(rec["id"])
            walls.append(rec)
        else:
            pending.append(rec)
    for rec in pending:
        rec["id"] = _next_id("W-", used_w, 3)
        issues.append(f"wall without id on {WALL_TYPE_LAYER[rec['type']]} -> new {rec['id']}; check its left/right rooms")
        walls.append(rec)
    by_id = {w["id"]: w for w in walls}

    rooms = []
    for e in msp.query("LWPOLYLINE"):
        if e.dxf.layer != "A-AREA":
            continue
        x = _get_xdata(e)
        if not x.get("id"):
            issues.append("room polyline on A-AREA without id ignored")
            continue
        rooms.append({"id": x["id"], "room_type": x.get("room_type", ""), "name": x.get("name", x["id"]),
                      "programme_room": _none(x.get("programme_room")), "zone_id": x.get("zone_id", ""),
                      "polygon": _ring_from_lwpolyline(e, f), "enclosed": _bool(x.get("enclosed")),
                      "area_net_m2": 0.0, "area_gross_m2": 0.0})

    def opening_wall(e, att, what) -> dict | None:
        w = by_id.get(att.get("WALL", ""))
        if w is None:
            issues.append(f"{what} {att.get('ID', '?')} names unknown wall {att.get('WALL')!r}; skipped")
        return w

    doors, windows = [], []
    for e in msp.query("INSERT"):
        if e.dxf.layer not in ("A-DOOR", "A-GLAZ"):
            continue
        att = _attribs(e)
        oid = _get_xdata(e).get("id") or att.get("ID")
        if e.dxf.layer == "A-DOOR":
            w = opening_wall(e, att, "door")
            if w is None:
                continue
            hinge, side, p = _door_handing(e, w)
            off, dist = _project(w, (p.x * f, p.y * f))
            kind = att.get("KIND", "swing")
            doors.append({"id": oid, "wall_id": w["id"], "kind": kind, "offset": g.mm(off),
                          "width": _m(float(att["WIDTH"]), f), "height": _m(float(att["HEIGHT"]), f),
                          "hinge": hinge if kind == "swing" else None,
                          "opens_into": w["left"] if side > 0 else w["right"], "role": att.get("ROLE", "internal")})
        else:
            w = opening_wall(e, att, "window")
            if w is None:
                continue
            p = e.matrix44().transform((0, 0, 0))
            off, dist = _project(w, (p.x * f, p.y * f))
            room = att.get("ROOM") or (w["left"] if w["right"] == "outside" else w["right"])
            windows.append({"id": oid, "wall_id": w["id"], "kind": att.get("KIND", "casement"), "offset": g.mm(off),
                            "width": _m(float(att["WIDTH"]), f), "sill": _m(float(att["SILL"]), f),
                            "head": _m(float(att["HEAD"]), f), "room_id": room})
        if abs(dist) > max(w["thickness"] / 2, 0.05):
            issues.append(f"{oid} sits {abs(dist):.3f} m off the centreline of {w['id']}")

    plan = {**{k: meta[k] for k in PLAN_META_KEYS if k in meta},
            "walls": walls, "rooms": rooms, "doors": doors, "windows": windows}
    areas = g.plan_areas(plan)
    for r in rooms:
        r["area_net_m2"] = areas["rooms"][r["id"]]["net"]
        r["area_gross_m2"] = areas["rooms"][r["id"]]["gross"]
    plan["totals"] = {k: areas[k] for k in ("net_m2", "gross_m2", "covered_m2", "net_to_gross")}
    return plan


def read_plan(path: str | Path) -> tuple[dict, list[str]]:
    """Read a plan DXF back into plan.json content. Returns (plan, issues).

    Geometry (wall ends, room outlines, door and window positions, hinge and swing) comes
    from the entities; ids and room links from XDATA; areas and totals are recomputed.
    """
    issues: list[str] = []
    return _read_plan_doc(ezdxf.readfile(path), issues), issues


# --------------------------------------------------------------------------- interior


def _block_categories(interior: dict) -> dict[str, str]:
    from .packs import PackError, load_pack  # local import: dxf_io works without packs for plan files
    cats = {}
    for lib in interior.get("block_libraries", []):
        try:
            for name, blk in load_pack("blocks", lib["id"]).data["blocks"].items():
                cats.setdefault(name, blk.get("category", ""))
        except PackError:
            pass
    return cats


def write_interior(interior: dict, plan: dict, path: str | Path) -> Path:
    """Write the furnished plan: everything in plan.dxf plus furniture and fixtures."""
    doc = _new_doc()
    _draw_plan(doc, plan)
    msp = doc.modelspace()
    cats = _block_categories(interior)
    for it in interior["items"]:
        ph = it["placeholder"]
        layer = "A-FURN-PLHD" if ph else ("A-FLOR-FIXT" if cats.get(it["block"]) in FIXTURE_CATEGORIES else "A-FURN")
        name = _furniture_block(doc, it["block"], it["w"], it["d"], ph)
        _insert(msp, name, it["insert"], it["rotation_deg"], layer, {"ID": it["id"], "BLOCK": it["block"]},
                {"id": it["id"], "room_id": it["room_id"], "block": it["block"], "library": it["library"],
                 "w": it["w"], "d": it["d"], "placeholder": ph})
        if ph:
            t = msp.add_text(f"{it['block']} {it['w']:g}x{it['d']:g}", height=TEXT_H["tag"],
                             dxfattribs={"layer": "A-FURN-PLHD"})
            t.set_placement(_mm(it["insert"]), align=TextEntityAlignment.MIDDLE_CENTER)
    _write_meta(doc, "META_PLAN", {k: plan[k] for k in PLAN_META_KEYS if k in plan})
    _write_meta(doc, "META_INTERIOR", {k: interior[k] for k in INTERIOR_META_KEYS if k in interior})
    path = Path(path)
    doc.saveas(path)
    return path


def read_interior(path: str | Path) -> tuple[dict, dict, list[str]]:
    """Read a furnished DXF. Returns (interior, plan, issues)."""
    issues: list[str] = []
    doc = ezdxf.readfile(path)
    plan = _read_plan_doc(doc, issues)
    f = _units_factor(doc, [])
    meta = _read_meta(doc, "META_INTERIOR") or {}
    items = []
    for e in doc.modelspace().query("INSERT"):
        if e.dxf.layer not in ("A-FURN", "A-FLOR-FIXT", "A-FURN-PLHD"):
            continue
        x = _get_xdata(e)
        if not x.get("id"):
            issues.append(f"furniture insert {e.dxf.name} without id ignored")
            continue
        m = e.matrix44()
        p = m.transform((0, 0, 0))
        xa, ya = m.transform_direction((1, 0, 0)), m.transform_direction((0, 1, 0))
        if xa.x * ya.y - xa.y * ya.x < 0:
            issues.append(f"{x['id']} is mirrored; mirroring is ignored")
        rot = round(math.degrees(math.atan2(xa.y, xa.x)) % 360, 3)
        items.append({"id": x["id"], "room_id": x.get("room_id", ""), "block": x.get("block", e.dxf.name),
                      "library": _none(x.get("library")), "insert": [_m(p.x, f), _m(p.y, f)],
                      "rotation_deg": int(rot) if rot == int(rot) else rot,
                      "w": float(x["w"]), "d": float(x["d"]), "placeholder": _bool(x.get("placeholder"), False)})
    interior = {**{k: meta[k] for k in INTERIOR_META_KEYS if k in meta}, "items": items}
    return interior, plan, issues


# --------------------------------------------------------------------------- zoning


def write_zoning(zoning: dict, path: str | Path, site: dict | None = None) -> Path:
    """Zones as closed polylines on Z-<ZONE> layers, plus grid, envelope, site boundary and routes."""
    doc = _new_doc()
    msp = doc.modelspace()
    if site:
        msp.add_lwpolyline([_mm(p) for p in site["boundary"]], close=True, dxfattribs={"layer": "C-PROP"})
    msp.add_lwpolyline([_mm(p) for p in zoning["envelope"]["polygon"]], close=True, dxfattribs={"layer": "A-SITE-ENVL"})

    grid = zoning["grid"]
    ox, oy = grid["origin"]
    xs = [ox]
    for s in grid["x_spans"]:
        xs.append(xs[-1] + s)
    ys = [oy]
    for s in grid["y_spans"]:
        ys.append(ys[-1] + s)
    ext = 1.5
    for i, x in enumerate(xs):
        msp.add_line(_mm((x, ys[0] - ext)), _mm((x, ys[-1] + ext)), dxfattribs={"layer": "S-GRID"})
        label = grid.get("x_labels", [])[i] if i < len(grid.get("x_labels", [])) else str(i + 1)
        _grid_bubble(msp, (x, ys[0] - ext - 0.4), label)
    for j, y in enumerate(ys):
        msp.add_line(_mm((xs[0] - ext, y)), _mm((xs[-1] + ext, y)), dxfattribs={"layer": "S-GRID"})
        label = grid.get("y_labels", [])[j] if j < len(grid.get("y_labels", [])) else chr(65 + j)
        _grid_bubble(msp, (xs[0] - ext - 0.4, y), label)

    for z in zoning["zones"]:
        layer = _layer(doc, zone_layer(z["id"]), 6)
        pl = msp.add_lwpolyline([_mm(p) for p in z["polygon"]], close=True, dxfattribs={"layer": layer})
        _set_xdata(pl, {"id": z["id"], "kind": z["kind"], "zone_class": z["zone_class"],
                        "room_ids": ",".join(z["room_ids"]), "enclosed": z["enclosed"]})
    for r in zoning.get("routes", []):
        pl = msp.add_lwpolyline([_mm(p) for p in r["polyline"]], dxfattribs={"layer": "A-ANNO-ROUT"})
        _set_xdata(pl, {"name": r["name"]})
    _write_meta(doc, "META_ZONING", {k: zoning[k] for k in ZONING_META_KEYS if k in zoning})
    path = Path(path)
    doc.saveas(path)
    return path


def _grid_bubble(msp, at, label):
    msp.add_circle(_mm(at), 0.4 * MM, dxfattribs={"layer": "S-GRID-IDEN"})
    t = msp.add_text(label, height=TEXT_H["grid"], dxfattribs={"layer": "S-GRID-IDEN"})
    t.set_placement(_mm(at), align=TextEntityAlignment.MIDDLE_CENTER)


def read_zones(path: str | Path) -> tuple[list[dict], list[str]]:
    """Closed polylines on Z-<ZONE> layers -> [{"id", "layer", "polygon", ...xdata}], issues.

    Works on any DXF, including a user sketch with no floorplan-suite data: a zone
    without an id takes it from its layer (Z-LIVING -> Z-living).
    """
    issues: list[str] = []
    doc = ezdxf.readfile(path)
    f = _units_factor(doc, issues)
    zones, seen = [], {}
    for e in doc.modelspace().query("LWPOLYLINE"):
        layer = e.dxf.layer
        if not layer.upper().startswith("Z-"):
            continue
        pts = list(e.get_points("xy"))
        closed = e.closed or (len(pts) > 2 and math.dist(pts[0], pts[-1]) < 1e-6)
        if not closed or len(pts) < 3:
            issues.append(f"open polyline on {layer} ignored (zones must be closed)")
            continue
        x = _get_xdata(e)
        zid = x.get("id") or "Z-" + layer[2:].lower()
        if zid in seen:
            issues.append(f"two closed polylines for {zid} (layer {layer}); kept the first")
            continue
        seen[zid] = True
        ring = _ring_from_lwpolyline(e, f)
        zones.append({"id": zid, "layer": layer, "polygon": ring,
                      "kind": x.get("kind", "room"), "zone_class": _none(x.get("zone_class")),
                      "room_ids": [r for r in x.get("room_ids", "").split(",") if r],
                      "enclosed": _bool(x.get("enclosed"))})
    return zones, issues


def audit(path: str | Path) -> list[str]:
    """ezdxf audit errors for a file (empty list = clean)."""
    doc = ezdxf.readfile(path)
    return [str(e.message) for e in doc.audit().errors]
