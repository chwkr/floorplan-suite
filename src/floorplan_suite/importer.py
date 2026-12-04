"""`fps import`: an edited DXF back into plan.json, or a zone drawing into zoning.json.

Which one it is comes from the drawing: wall centrelines (A-WALL-CNTR-*) make a plan,
closed polylines on Z-<ROOM> layers make a zoning. Errors stop the import and nothing is
written; notes say what was understood and how.

Zone sketches drawn from scratch
--------------------------------
    Z-<ROOM>           closed polyline per room. <ROOM> is the room id without R- (Z-BED2,
                       Z-THAI-KITCHEN) or a room type the programme has only once (Z-LAUNDRY).
    Z-CORRIDOR         closed polyline per circulation room type of the type pack.
    Z-SPINE            one open polyline: the main circulation line.
    Z-ENTRY-MAIN       a POINT at each entry (also Z-ENTRY-VEHICLE, Z-ENTRY-SERVICE), on the
                       edge of the zone it enters.
Everything else in zoning.json is derived from the programme, the site and the packs.
"""

from __future__ import annotations

import math
import os
from pathlib import Path

import ezdxf
from shapely.geometry import LineString, Polygon
from shapely.ops import unary_union

from . import dxf_io, geometry as g
from .reconcile import Issue, errors, note

ENTRY_LAYERS = {"Z-ENTRY-MAIN": "main", "Z-ENTRY-VEHICLE": "vehicle", "Z-ENTRY-SERVICE": "service"}
SPINE_LAYER = "Z-SPINE"


def drawing_kind(path: str | Path) -> str | None:
    """'plan', 'zoning' or None, from what is drawn."""
    msp = ezdxf.readfile(path).modelspace()
    layers = {e.dxf.layer for e in msp}
    if layers & set(dxf_io.LAYER_WALL_TYPE):
        return "plan"
    return "zoning" if any(x.upper().startswith("Z-") for x in layers) else None


# --------------------------------------------------------------------------- plan


def rebase_refs(refs: dict, old_dir: Path, new_dir: Path) -> dict:
    """Refs are relative to the file that holds them: rewrite them for another folder."""
    out = {}
    for k, v in refs.items():
        if isinstance(v, str) and not os.path.isabs(v):
            v = os.path.relpath((old_dir / v).resolve(), new_dir.resolve())
        out[k] = v
    return out


def import_plan(dxf: str | Path, out: str | Path) -> tuple[dict, list[str]]:
    """plan.json content from an edited plan (or interior) DXF, for saving at `out`."""
    dxf, out = Path(dxf), Path(out)
    plan, issues = dxf_io.read_plan(dxf)
    plan["refs"] = rebase_refs({**plan.get("refs", {}), "source_dxf": dxf.name}, dxf.parent, out.parent)
    for k in ("programme", "site"):
        ref = plan["refs"].get(k)
        if not ref or not (out.parent / ref).is_file():
            issues.append(note(f"{k}.json not found at {ref}: checks that need it are skipped and fps interior may not run"))
    doc = ezdxf.readfile(dxf)
    n = sum(1 for e in doc.modelspace().query("INSERT") if e.dxf.layer in ("A-FURN", "A-FLOR-FIXT", "A-FURN-PLHD"))
    if n:
        issues.append(note(f"{n} furniture block(s) not read: fps interior places the furniture again"))
    return plan, issues


def _moved(old: dict, new: dict) -> str | None:
    a = [tuple(p) for p in (old["a"], old["b"])]
    b = [tuple(p) for p in (new["a"], new["b"])]
    if a == b:
        return None
    _, u, n, _ = g.wall_frame(old)
    d = [(q[0] - p[0], q[1] - p[1]) for p, q in zip(a, b)]
    across = [x * n[0] + y * n[1] for x, y in d]
    if abs(across[0] - across[1]) < g.EPS and abs(across[0]) > g.EPS:
        return f"moved {abs(across[0]):.3f} m to ({b[0][0]:g}, {b[0][1]:g})–({b[1][0]:g}, {b[1][1]:g})"
    return f"ends now ({b[0][0]:g}, {b[0][1]:g})–({b[1][0]:g}, {b[1][1]:g})"


def diff_plans(old: dict, new: dict) -> list[str]:
    """What changed between two plans, element by element (matched by id)."""
    out = []
    for coll, label in (("walls", "wall"), ("rooms", "room"), ("doors", "door"), ("windows", "window")):
        a = {x["id"]: x for x in old[coll]}
        b = {x["id"]: x for x in new[coll]}
        out += [f"{label} {i} removed" for i in a if i not in b]
        out += [f"{label} {i} added" for i in b if i not in a]
        for i in (i for i in a if i in b):
            o, n, what = a[i], b[i], []
            if coll == "walls":
                what += [m for m in [_moved(o, n)] if m]
                keys = ("type", "thickness", "left", "right")
            elif coll == "rooms":
                if o["area_net_m2"] != n["area_net_m2"]:
                    what.append(f"net {o['area_net_m2']:.2f} -> {n['area_net_m2']:.2f} m²")
                elif o["polygon"] != n["polygon"]:
                    what.append("outline changed")
                keys = ("name", "room_type", "enclosed")
            else:
                if o["offset"] != n["offset"]:
                    what.append(f"offset {o['offset']:.3f} -> {n['offset']:.3f} m"
                                + ("" if o["wall_id"] != n["wall_id"] else f" in {n['wall_id']}"))
                keys = ("wall_id", "kind", "width", "height", "hinge", "opens_into", "role", "sill", "head", "room_id")
            what += [f"{k} {o[k]} -> {n[k]}" for k in keys if k in o and o[k] != n[k]]
            if what:
                out.append(f"{label} {i}: " + ", ".join(what))
    return out


# --------------------------------------------------------------------------- zoning


def _match_zone(layer: str, prog: dict, circulation: list[str]) -> tuple[str | None, str | None, str]:
    """(room id, circulation type, problem) for a sketched Z- layer."""
    by_id = [r["id"] for r in prog["rooms"] if dxf_io.zone_layer("Z-" + r["id"][2:]) == layer.upper()]
    if len(by_id) == 1:
        return by_id[0], None, ""
    stem = layer[2:].upper().replace("-", "_")
    by_type = [r["id"] for r in prog["rooms"] if r["room_type"].upper() == stem]
    if len(by_type) == 1:
        return by_type[0], None, ""
    if len(by_type) > 1:
        return None, None, f"{layer}: the programme has {len(by_type)} rooms of this type; use one of " + \
            ", ".join(dxf_io.zone_layer("Z-" + r[2:]) for r in by_type)
    for c in circulation:
        if c.upper() == stem:
            return None, c, ""
    return None, None, f"{layer}: no room in the programme has this id or type"


def import_zoning(dxf: str | Path, out: str | Path, *, programme: str | Path | None = None,
                  site: str | Path | None = None, dirs=None) -> tuple[dict, list[str]]:
    """zoning.json content from a zone drawing: one written by floorplan-suite, or a sketch from scratch."""
    from .packs import load_pack
    from .stagefiles import load_json
    from .zoning import load_inputs
    dxf, out = Path(dxf), Path(out)
    raw, issues = dxf_io.read_zones(dxf)
    doc = dxf_io.read_sketch(dxf)
    meta = dxf_io._read_meta(doc, "META_ZONING")
    refs = dict((meta or {}).get("refs") or {})
    paths = {}
    for k, given in (("programme", programme), ("site", site)):
        if given:
            paths[k] = Path(given)
        elif refs.get(k):
            paths[k] = dxf.parent / refs[k]
        if k not in paths or not paths[k].is_file():
            issues.append(Issue(f"{k}.json not found: give it with --{k}"))
    if errors(issues):
        return meta or {}, issues
    prog, st = load_json(paths["programme"]), load_json(paths["site"])
    refs = {k: os.path.relpath(p.resolve(), out.parent.resolve()) for k, p in paths.items()}
    tp = load_pack("type", prog["packs"]["type"]["id"], dirs)
    rooms = {r["id"]: r for r in prog["rooms"]}

    f = dxf_io._units_factor(doc, [])
    msp = doc.modelspace()
    zones = []
    for z in raw:
        if z["layer"].upper() in ENTRY_LAYERS or z["layer"].upper() == SPINE_LAYER:
            continue
        poly = Polygon(z["polygon"])
        if not poly.is_valid:
            issues.append(Issue(f"{z['layer']}: the outline crosses itself"))
            continue
        if z["zone_class"]:                       # written by floorplan-suite: identity from XDATA
            rec = {k: z[k] for k in ("id", "kind", "zone_class", "room_ids")}
            rec["enclosed"] = z["enclosed"]
            lost = [r for r in rec["room_ids"] if r not in rooms]
            if lost:
                issues.append(Issue(f"{z['id']} holds {', '.join(lost)}, which the programme does not have"))
        else:
            rid, circ, problem = _match_zone(z["layer"], prog, tp.data["zones"].get("circulation", []))
            if problem:
                issues.append(Issue(problem))
                continue
            if rid:
                r = rooms[rid]
                rec = {"id": "Z-" + rid[2:], "kind": "room", "zone_class": r["zone"], "room_ids": [rid],
                       "enclosed": tp.data["room_types"][r["room_type"]]["enclosed"]}
            else:
                rec = {"id": "Z-" + circ.replace("_", "-"), "kind": "circulation", "zone_class": "circulation",
                       "room_ids": [], "enclosed": tp.data["room_types"][circ]["enclosed"]}
        zones.append({"id": rec["id"], "kind": rec["kind"], "zone_class": rec["zone_class"],
                      "room_ids": rec["room_ids"], "polygon": z["polygon"], "area_m2": g.mm(poly.area),
                      "enclosed": rec["enclosed"]})

    ids = [z["id"] for z in zones]
    for i in sorted({i for i in ids if ids.count(i) > 1}):
        issues.append(Issue(f"more than one zone for {i}"))
    covered = [r for z in zones for r in z["room_ids"]]
    for rid in rooms:
        if covered.count(rid) != 1:
            issues.append(Issue(f"{rid}: {'no zone drawn' if rid not in covered else 'in more than one zone'}"))
    polys = [(z["id"], Polygon(z["polygon"])) for z in zones]
    for i, (a, pa) in enumerate(polys):
        for b, pb in polys[i + 1:]:
            over = pa.intersection(pb).area
            if over > 1e-3:
                issues.append(Issue(f"{a} and {b} overlap by {over:.2f} m²"))
    for e in msp:
        lay = e.dxf.layer
        if lay.upper().startswith("Z-") and lay.upper() not in ENTRY_LAYERS and lay.upper() != SPINE_LAYER \
                and e.dxftype() != "LWPOLYLINE":
            issues.append(Issue(f"{e.dxftype()} on {lay} not read (a zone is one closed polyline)"))
        elif not lay.upper().startswith("Z-") and lay not in dxf_io.LAYERS and lay not in ("0", "Defpoints"):
            issues.append(note(f"{e.dxftype()} on {lay} not read"))

    entries, spine = _entries_and_spine(msp, f, zones, meta, issues)
    if errors(issues):
        return meta or {}, list(dict.fromkeys(issues))
    if meta:
        zoning = {**{k: meta[k] for k in dxf_io.ZONING_META_KEYS if k in meta}, "refs": refs}
    else:
        zoning = _derive(prog, st, zones, refs, dirs)
    short = spine.pop("_short", None)
    if short is not None:  # clear width of a sketched corridor: between centrelines, less one internal wall
        spine = {"polyline": spine["polyline"], "width": g.mm(short - load_inputs(prog, st, dirs).t_int), "zones": spine["zones"]}
    zoning.update(zones=zones, entries=entries, spine=spine)
    return zoning, list(dict.fromkeys(issues))


def _entries_and_spine(msp, f, zones, meta, issues):
    """Entries and spine from their marker layers; a drawing written by floorplan-suite already carries them."""
    polys = {z["id"]: Polygon(z["polygon"]) for z in zones}
    marks = [(ENTRY_LAYERS[e.dxf.layer.upper()], (g.mm(e.dxf.location.x * f), g.mm(e.dxf.location.y * f)))
             for e in msp.query("POINT") if e.dxf.layer.upper() in ENTRY_LAYERS]
    entries = {e["kind"]: dict(e) for e in (meta or {}).get("entries", [])}
    for kind in [k for k in ENTRY_LAYERS.values() if any(m == k for m, _ in marks)]:  # fixed order
        pts = [p for k, p in marks if k == kind]
        if len(pts) > 1:
            issues.append(Issue(f"{len(pts)} points on Z-ENTRY-{kind.upper()}; draw one"))
            continue
        on = [zid for zid, p in polys.items() if p.boundary.distance(g.point(pts[0])) <= 1e-3]
        outer = unary_union(list(polys.values())).boundary if polys else None
        if len(on) != 1 or outer.distance(g.point(pts[0])) > 1e-3:
            issues.append(Issue(f"the {kind} entry point {pts[0]} must sit on the outside edge of exactly one zone "
                                f"(it touches {', '.join(on) or 'none'})"))
            continue
        entries[kind] = {"id": f"E-{kind}", "kind": kind, "zone_id": on[0], "point": list(pts[0])}
    if "main" not in entries and not errors(issues):
        issues.append(Issue("no main entry: put a POINT on layer Z-ENTRY-MAIN on the edge of the zone it enters"))
    for e in entries.values():
        if e["zone_id"] not in polys:
            issues.append(Issue(f"entry {e['id']} enters {e['zone_id']}, which is not drawn"))
        elif polys[e["zone_id"]].boundary.distance(g.point(e["point"])) > 1e-3:
            issues.append(note(f"entry {e['id']} is no longer on the edge of {e['zone_id']}; fps plan uses the nearest wall"))

    lines = [e for e in msp.query("LWPOLYLINE") if e.dxf.layer.upper() == SPINE_LAYER]
    spine = dict((meta or {}).get("spine") or {})
    if lines:
        if len(lines) > 1 or lines[0].closed or len(lines[0]) < 2:
            issues.append(Issue("Z-SPINE needs exactly one open polyline"))
        else:
            pts = [[g.mm(x * f), g.mm(y * f)] for x, y in lines[0].get_points("xy")]
            line = LineString(pts)
            on = [zid for zid, p in polys.items() if p.intersection(line).length > 1e-3]
            circ = [z for z in zones if z["kind"] == "circulation" and z["id"] in on]
            if not circ:
                issues.append(Issue("the spine runs through no circulation zone (Z-CORRIDOR), so its width is unknown"))
            else:
                spine = {"polyline": pts, "_short": min(_short_side(z["polygon"]) for z in circ), "zones": on}
    elif not spine:
        issues.append(Issue("no spine: draw one open polyline on Z-SPINE from the main entry through the corridor"))
    for zid in spine.get("zones", []):
        if zid not in polys:
            issues.append(Issue(f"the spine runs through {zid}, which is not drawn"))
    return list(entries.values()), spine


def _short_side(ring) -> float:
    box = list(Polygon(ring).minimum_rotated_rectangle.exterior.coords)
    return min(math.dist(box[0], box[1]), math.dist(box[1], box[2]))


def _derive(prog: dict, site: dict, zones: list[dict], refs: dict, dirs) -> dict:
    """The parts of zoning.json a sketch does not carry: they follow from the site, programme and packs."""
    from . import SCHEMA_VERSION
    from .zoning import envelope, envelope_doc, grid_doc, load_inputs
    inp = load_inputs(prog, site, dirs)
    env, _, applied = envelope(site)
    pts = [p for z in zones for p in z["polygon"]]
    return {
        "schema_version": SCHEMA_VERSION, "kind": "zoning", "units": prog["units"], "refs": refs,
        "building_type": prog["building_type"], "north_deg": site["north_deg"],
        "module": {"value": inp.module, "provenance": inp.res.lookup("construction.module", inp.bt).provenance()},
        "setbacks_applied": applied, "envelope": envelope_doc(inp, site, env), "grid": grid_doc(inp, pts),
        "archetype": "user_sketch", "zones": [], "entries": [], "spine": {}, "routes": [], "leftover": [],
        "assumptions": [{"id": "A-01", "text": "Zones, entries and spine drawn by the user; routes were not drawn.",
                         "source": "fps import", "status": "confirmed"}],
    }
