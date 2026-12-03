"""Plan gates: access, egress, room fit, walls, doors, windows by climate, and the unit and street rules.

Every threshold is a pack value. A key a pack lists under ``pending_research`` gives a warning that the check
was not judged; a key no pack has for this building type gives info. Each gate that can mend what it finds
tries the fix on a copy and keeps it only if the gate then holds (fixed with fix=True, fixable otherwise);
a refused fix leaves the plan as it was and says why.

Imported by gates.py, which registers these gates after its own. The fixed parts come first (a unit's
entrance, columns and balcony; the street entrance), so the access gates work around them.
"""

from __future__ import annotations

import copy
import heapq
import math
from typing import Callable

from shapely.geometry import LineString, Point
from shapely.ops import unary_union

from . import geometry as g
from . import planfix as pf
from .gates import Context, Finding, _type_pack, gate
from .packs import Resolved, applies
from .plan import OUTSIDE, Openings, _free_intervals, edge_for, midpoint, outward, window_walls
from .walls import wall_kind, wall_length


class Refused(Exception):
    """A fix that cannot be made safely; the message says why."""


_BANDS: dict[tuple, object] = {}


def room_net(doc: dict, room: dict):
    """g.room_net, with the wall bands built once per set of walls (the gates ask for many rooms of one plan)."""
    key = tuple((w["id"], *w["a"], *w["b"], w["thickness"]) for w in doc["walls"])
    if key not in _BANDS:
        if len(_BANDS) > 64:
            _BANDS.clear()
        _BANDS[key] = unary_union(list(g.wall_bands(doc["walls"]).values()))
    return g.polygon(room["polygon"]).difference(_BANDS[key])


# --------------------------------------------------------------------------- shared


def need(ctx: Context, name: str, key: str, room_type: str | None = None) -> tuple[Resolved | None, Finding | None]:
    """(rule, None), or (None, a finding saying why the check is not judged)."""
    rule = ctx.lookup(key, room_type)
    if rule is not None:
        return rule, None
    r, bt = ctx.resolver(), ctx.building_type()
    if r is None or bt is None:
        return None, Finding(name, "skipped", "needs programme.json to know the packs")
    rts = None if room_type is None else [room_type]
    for pack in (r.code, r.benchmark):
        for p in pack.data.get("pending_research") or []:
            if p["key"] == key and applies(p, bt, rts):
                return None, Finding(name, "warn", f"not judged: {key} is pending research in {pack.ref} ({p['note']})")
        for p in pack.data.get("not_regulated") or []:
            if p["key"] == key and applies(p, bt, rts):
                return None, Finding(name, "info", f"{pack.ref} does not regulate {key} for a {bt} ({p['note']})",
                                     applies=False)
    return None, Finding(name, "info", f"no {key} rule applies to a {bt} in {r.code.ref}", applies=False)


def verdict(ctx: Context, name: str, ok: bool, what: str, rule: Resolved | None, refs=()) -> Finding:
    if rule is None:
        return Finding(name, "pass" if ok else "fail", what, list(refs))
    return ctx.judge(name, ok, what, rule, refs)


def drive(ctx: Context, name: str, check: Callable[[dict], tuple[list[str], str]], rule: Resolved | None,
          fixer: Callable[[dict, list[str]], str] | None = None) -> list[Finding]:
    """Check; if it does not hold, try the fix on a copy and keep it only when it leaves fewer problems."""
    bad, what = check(ctx.doc)
    if not bad:
        return [verdict(ctx, name, True, what, rule)]
    reason = ""
    if fixer is not None and not ctx.check_only:
        trial = copy.deepcopy(ctx.doc)
        try:
            msg = fixer(trial, bad)
            left, what2 = check(trial)
            if len(left) >= len(bad):
                raise Refused(f"{msg}, but it did not help")
        except Refused as e:
            reason = str(e)
        else:
            if not ctx.fix:
                return [Finding(name, "fixable", f"{what} — fix: {msg}", bad)]
            ctx.doc, ctx.changed = trial, True
            out = [Finding(name, "fixed", msg, bad)]
            if left:
                out.append(verdict(ctx, name, False, what2, rule, left))
            return out
    return [verdict(ctx, name, False, what + (f" (fix refused: {reason})" if reason else ""), rule, bad)]


def site_of(ctx: Context) -> dict | None:
    return ctx.others.get("site")


def is_unit(ctx: Context) -> bool:
    return (site_of(ctx) or {}).get("envelope_type") == "unit"


def rooms_of(doc: dict) -> dict[str, dict]:
    return {r["id"]: r for r in doc["rooms"]}


def walls_of(doc: dict) -> dict[str, dict]:
    return {w["id"]: w for w in doc["walls"]}


def room_types(ctx: Context) -> dict:
    tp = _type_pack(ctx)
    return tp.data["room_types"] if tp else {}


def sanitary_ids(ctx: Context, doc: dict) -> set[str]:
    rt = room_types(ctx)
    return {r["id"] for r in doc["rooms"] if rt.get(r["room_type"], {}).get("sanitary")}


def ops_of(ctx: Context, doc: dict) -> Openings:
    jamb = ctx.lookup("construction.door.jamb")
    if jamb is None:
        raise Refused("no construction.door.jamb in the packs")
    return Openings(doc["walls"], doc["doors"], doc["windows"], jamb.value)


def leaf(ctx: Context, kind: str) -> float:
    r = ctx.lookup(f"construction.door.leaf_width.{kind}")
    h = ctx.lookup("construction.door.height")
    if r is None or h is None:
        raise Refused(f"no construction.door.leaf_width.{kind} or construction.door.height in the packs")
    return r.value


def door_height(ctx: Context) -> float:
    return ctx.lookup("construction.door.height").value


def module_of(ctx: Context) -> float | None:
    z = ctx.others.get("zoning")
    if z:
        return z["module"]["value"]
    r = ctx.lookup("construction.module")
    return r.value if r else None


def centre(o: dict, w: dict) -> tuple[float, float]:
    return pf.centre_of(o, w)


def allowed_walls(ctx: Context, doc: dict, room_id: str) -> list[tuple[dict, str]]:
    """Walls of a room that can take a window or an outside door, the way the plan builder chooses them."""
    site = site_of(ctx)
    if not site:
        return []
    return window_walls(doc["walls"], room_id, site, {r["id"] for r in doc["rooms"] if not r["enclosed"]})


def fixed_parts(site: dict) -> list[tuple[str, object]]:
    u = site.get("unit") or {}
    return [(f"column {i + 1}", g.polygon(p)) for i, p in enumerate(u.get("columns", []))] + \
           [(f"shaft {i + 1}", g.polygon(p)) for i, p in enumerate(u.get("shafts", []))]


# --------------------------------------------------------------------------- the access graph


def links(doc: dict, unit: bool) -> list[tuple[str, str, str]]:
    """(room, room, via) for every door and open (virtual) edge. In a unit, outside is reached only by the entrance."""
    walls = walls_of(doc)
    out = []
    for d in doc["doors"]:
        w = walls.get(d["wall_id"])
        if w is None:
            continue
        if unit and OUTSIDE in (w["left"], w["right"]) and d["role"] != "main_entry":
            continue
        out.append((w["left"], w["right"], d["id"]))
    for w in doc["walls"]:
        if w["type"] == "virtual" and not (unit and OUTSIDE in (w["left"], w["right"])):
            out.append((w["left"], w["right"], w["id"]))
    return out


def reach(doc: dict, unit: bool, start: set[str], blocked: set[str] = frozenset()) -> set[str]:
    """Rooms reachable from `start`; rooms in `blocked` can be entered but not passed through."""
    ls = links(doc, unit)
    seen, todo = set(start), list(start)
    while todo:
        cur = todo.pop()
        if cur in blocked and cur not in start:
            continue
        for a, b, _ in ls:
            for x, y in ((a, b), (b, a)):
                if x == cur and y not in seen:
                    seen.add(y)
                    todo.append(y)
    return seen


def start_of(doc: dict, unit: bool) -> set[str]:
    """Where a walk in begins: outside on a lot; in a unit, the room behind the entrance door."""
    if not unit:
        return {OUTSIDE}
    walls = walls_of(doc)
    for d in doc["doors"]:
        if d["role"] == "main_entry" and d["wall_id"] in walls:
            w = walls[d["wall_id"]]
            return {OUTSIDE, w["left"] if w["right"] == OUTSIDE else w["right"]}
    return set()


def no_through(ctx: Context, doc: dict) -> set[str]:
    tp = _type_pack(ctx)
    kinds = set(tp.data["routes"].get("no_access_through", [])) if tp else set()
    return {r["id"] for r in doc["rooms"] if r["room_type"] in kinds}


def add_door_to(ctx: Context, doc: dict, rid: str, sources: list[str], role: str = "internal") -> dict | None:
    """A door into `rid` from the first of `sources` that shares a wall long enough."""
    ops = ops_of(ctx, doc)
    width = leaf(ctx, "sanitary" if rid in sanitary_ids(ctx, doc) else "room")
    for s in sources:
        d = ops.add_door(s, rid, rid, role, width, door_height(ctx))
        if d is not None:
            return d
    return None


def neighbours(doc: dict, rid: str) -> list[str]:
    out = []
    for w in doc["walls"]:
        if rid in (w["left"], w["right"]) and w["type"] != "virtual":
            o = w["left"] if w["right"] == rid else w["right"]
            if o != OUTSIDE and o not in out:
                out.append(o)
    return out


# --------------------------------------------------------------------------- a unit: entrance, columns, balcony


@gate("plan")
def unit_entrance(ctx: Context):
    """In a unit, the entrance door stays where the envelope puts it (site.unit.entrance)."""
    site = site_of(ctx)
    if not is_unit(ctx):
        return [Finding("unit_entrance", "info", "not a unit: the entrance is placed by zoning", applies=False)]
    ent = site["unit"]["entrance"]
    tol = ctx.lookup("construction.module_snap_tolerance")
    lim = tol.value if tol else g.EPS

    def where(doc):
        walls = walls_of(doc)
        d = next((x for x in doc["doors"] if x["role"] == "main_entry"), None)
        return d, (math.dist(centre(d, walls[d["wall_id"]]), ent["point"]) if d else None)

    def check(doc):
        d, off = where(doc)
        if d is None:
            return ["main"], "no entrance door"
        bad = [d["id"]] if off > lim or d["width"] > ent["width"] + g.EPS else []
        return bad, (f"{d['id']} is {off:.3f} m from the entrance at {ent['point']} (width {d['width']:g} of {ent['width']:g} m)"
                     if bad else f"{d['id']} on the entrance at {ent['point']}")

    def fix(doc, bad):
        p = Point(ent["point"])
        walls = [w for w in doc["walls"] if OUTSIDE in (w["left"], w["right"]) and w["type"] != "virtual"
                 and LineString([w["a"], w["b"]]).distance(p) < g.EPS]
        if not walls:
            raise Refused(f"no wall of the unit runs through the entrance point {ent['point']}")
        w = walls[0]
        d, _ = where(doc)
        if d is None:
            raise Refused("no entrance door to move")
        ops = ops_of(ctx, doc)
        others = [o for o in doc["doors"] + doc["windows"] if o is not d and o["wall_id"] == w["id"]]
        t = pf._along(w, ent["point"])
        half = min(d["width"], ent["width"]) / 2
        if any(abs(o["offset"] - t) < o["width"] / 2 + half + ops.jamb for o in others) or not half <= t <= wall_length(w) - half:
            raise Refused(f"the entrance at {ent['point']} is taken by another opening on {w['id']}")
        room = w["left"] if w["right"] == OUTSIDE else w["right"]
        d.update(wall_id=w["id"], offset=g.mm(t), width=g.mm(min(d["width"], ent["width"])), opens_into=room)
        return f"moved {d['id']} onto the entrance on {w['id']}"

    return drive(ctx, "unit_entrance", check, None, fix)


@gate("plan")
def unit_fixed(ctx: Context):
    """In a unit, no wall runs through a column or shaft, and no door or window sits on one."""
    if not is_unit(ctx):
        return [Finding("unit_fixed", "info", "not a unit: no columns or shafts are given", applies=False)]
    parts = fixed_parts(site_of(ctx))
    if not parts:
        return [Finding("unit_fixed", "info", "the unit lists no columns or shafts", applies=False)]

    def hits(doc):
        walls = walls_of(doc)
        out = []
        for w in doc["walls"]:
            line = LineString([w["a"], w["b"]])
            for name, p in parts:
                if w["type"] != "virtual" and line.intersection(p.buffer(-g.EPS)).length > g.EPS:
                    out.append((w["id"], f"{w['id']} runs through {name}", "wall"))
        for o in doc["doors"] + doc["windows"]:
            w = walls[o["wall_id"]]
            a, u, _, _ = g.wall_frame(w)
            seg = LineString([(a[0] + u[0] * (o["offset"] - o["width"] / 2), a[1] + u[1] * (o["offset"] - o["width"] / 2)),
                              (a[0] + u[0] * (o["offset"] + o["width"] / 2), a[1] + u[1] * (o["offset"] + o["width"] / 2))])
            for name, p in parts:
                face = seg.difference(p.boundary.buffer(g.EPS)).length < g.EPS
                if seg.intersection(p.buffer(-g.EPS)).length > g.EPS or face:
                    out.append((o["id"], f"{o['id']} on {name}", "door" if o["id"].startswith("D") else "window"))
        return out

    def check(doc):
        h = hits(doc)
        return [x[0] for x in h], ("; ".join(x[1] for x in h) if h else f"walls and openings clear of {len(parts)} columns and shafts")

    def fix(doc, bad):
        done = []
        for ref, _, kind in hits(doc):
            if kind == "wall":
                raise Refused(f"{ref} has to move in the zoning")
            if kind == "window":
                doc["windows"][:] = [w for w in doc["windows"] if w["id"] != ref]
                done.append(f"removed {ref}")
                continue
            d = next(x for x in doc["doors"] if x["id"] == ref)
            w = walls_of(doc)[d["wall_id"]]
            ops = ops_of(ctx, doc)
            spots = [s for s in free_around(ops, w, d) if s[1] - s[0] >= d["width"] - g.EPS]
            moved = False
            for s0, s1 in spots:
                for off in (s0 + d["width"] / 2, s1 - d["width"] / 2):
                    d["offset"] = g.mm(off)
                    if ref not in [x[0] for x in hits(doc)]:
                        moved = True
                        break
                if moved:
                    break
            if not moved:
                raise Refused(f"{ref} has no spot on {w['id']} clear of the column or shaft")
            done.append(f"slid {ref} along {w['id']}")
        return "; ".join(done)

    return drive(ctx, "unit_fixed", check, None, fix)


@gate("plan")
def balcony_door(ctx: Context):
    """In a unit, each balcony (an open room) has a door from an enclosed room, on the wall facing the balcony edge."""
    site = site_of(ctx)
    if not is_unit(ctx):
        return [Finding("balcony_door", "info", "not a unit", applies=False)]
    open_rooms = [r["id"] for r in ctx.doc["rooms"] if not r["enclosed"]]
    if not open_rooms:
        return [Finding("balcony_door", "info", "no balcony in this unit", applies=False)]
    prog = ctx.programme()
    must = {frozenset(x) for x in prog["adjacency"]["must_touch"]} if prog else set()

    def facing_edge(doc, w, rid):
        inner = w["left"] if w["right"] == rid else w["right"]
        _, _, n, _ = g.wall_frame(w)
        toward = (n[0], n[1]) if w["left"] == rid else (-n[0], -n[1])
        e = edge_for(site, midpoint(w), toward)
        return inner, e

    def ok_doors(doc, rid):
        walls = walls_of(doc)
        out = []
        for d in doc["doors"]:
            w = walls.get(d["wall_id"])
            if w and rid in (w["left"], w["right"]) and OUTSIDE not in (w["left"], w["right"]):
                inner, e = facing_edge(doc, w, rid)
                if rooms_of(doc)[inner]["enclosed"] and e is not None and e["kind"] == "balcony":
                    out.append(d)
        return out

    def check(doc):
        bad = [r for r in open_rooms if not ok_doors(doc, r)]
        return bad, (f"no door onto {', '.join(bad)} on the balcony edge" if bad else
                     f"{len(open_rooms)} balcony door(s) on the balcony edge")

    def fix(doc, bad):
        done, rooms = [], rooms_of(doc)
        for rid in bad:
            pr = rooms[rid]["programme_room"]
            src = sorted((n for n in neighbours(doc, rid) if rooms[n]["enclosed"]),
                         key=lambda n: (frozenset({pr, rooms[n]["programme_room"]}) not in must,
                                        rooms[n]["id"] in no_through(ctx, doc)))
            ops = ops_of(ctx, doc)
            for s in src:
                d = ops.add_door(s, rid, s, "internal", leaf(ctx, "room"), door_height(ctx),
                                 avoid=lambda d, w: (facing_edge(doc, w, rid)[1] or {}).get("kind") != "balcony")
                if d:
                    done.append(f"{d['id']} from {s}")
                    break
            else:
                raise Refused(f"no wall between {rid} and an enclosed room has room for a door")
        return "added balcony door " + ", ".join(done)

    return drive(ctx, "balcony_door", check, None, fix)


# --------------------------------------------------------------------------- the street front


@gate("plan")
def street_entrance(ctx: Context):
    """Where the type pack needs street frontage, the customer entrance is on a wall facing the road, into a room
    customers may reach (routes.reach)."""
    tp, site = _type_pack(ctx), site_of(ctx)
    if tp is None or not site:
        return [Finding("street_entrance", "skipped", "needs programme.json and site.json")]
    if not (tp.data.get("site") or {}).get("street_frontage"):
        return [Finding("street_entrance", "info", f"{tp.ref} does not need street frontage", applies=False)]
    routes = tp.data["routes"]
    who = next((k for k, v in routes.get("entry", {}).items() if v == "main"), None)
    kinds = [k for k in routes.get("reach", {}).get(who, []) if k != "*"]

    def facing_road(doc, d):
        w = walls_of(doc)[d["wall_id"]]
        e = edge_for(site, midpoint(w), outward(w)) if OUTSIDE in (w["left"], w["right"]) else None
        return e is not None and e["kind"] == "road"

    def check(doc):
        d = next((x for x in doc["doors"] if x["role"] == "main_entry"), None)
        if d is None:
            return ["main"], "no customer entrance"
        room = rooms_of(doc)[doc_room(doc, d)]
        ok = facing_road(doc, d) and (not kinds or room["room_type"] in kinds)
        return ([] if ok else [d["id"]]), (f"{d['id']} faces the road into {room['id']}" if ok else
                                           f"{d['id']} into {room['id']} is not on the street frontage")

    def fix(doc, bad):
        d = next((x for x in doc["doors"] if x["role"] == "main_entry"), None)
        rooms = sorted((r for r in doc["rooms"] if r["room_type"] in kinds), key=lambda r: kinds.index(r["room_type"]))
        keep = [x for x in doc["doors"] if x is not d]
        for r in rooms:
            road = {w["id"] for w, _ in allowed_walls(ctx, doc, r["id"])
                    if (edge_for(site, midpoint(w), outward(w)) or {}).get("kind") == "road"}
            if not road:
                continue
            trial = copy.deepcopy(doc)
            trial["doors"] = copy.deepcopy(keep)
            new = ops_of(ctx, trial).add_door(r["id"], OUTSIDE, r["id"], "main_entry", leaf(ctx, "entry"),
                                              door_height(ctx), avoid=lambda dd, w: w["id"] not in road)
            if new:
                doc["doors"][:] = trial["doors"]
                return f"moved the customer entrance to {new['id']} on the street wall of {r['id']}"
        raise Refused(f"no {' or '.join(kinds)} has a street wall with room for a door")

    return drive(ctx, "street_entrance", check, None, fix)


@gate("plan")
def reachability(ctx: Context):
    """Every room can be reached from the entry (on a lot, from outside) through doors and open edges."""
    unit = is_unit(ctx)
    rooms = rooms_of(ctx.doc)
    corridor = {r for r, x in rooms.items() if x["room_type"] == "corridor"}

    def check(doc):
        got = reach(doc, unit, start_of(doc, unit))
        lost = [r["id"] for r in doc["rooms"] if r["id"] not in got]
        where = "the entrance" if unit else "outside"
        return lost, (f"no door path from {where} to {', '.join(lost)}" if lost else
                      f"all {len(doc['rooms'])} rooms reachable from {where}")

    def fix(doc, lost):
        blocked = no_through(ctx, doc)
        made = []
        for _ in range(len(lost)):
            got = reach(doc, unit, start_of(doc, unit))
            for rid in [r for r in lost if r not in got]:
                src = sorted((n for n in neighbours(doc, rid) if n in got and rooms[n]["enclosed"]),
                             key=lambda n: (n not in corridor, n in blocked))
                d = add_door_to(ctx, doc, rid, src)
                if d:
                    made.append(f"{d['id']} into {rid}")
        if not made:
            raise Refused("no reachable neighbour shares a wall long enough for a door")
        return "added " + ", ".join(made)

    return drive(ctx, "reachability", check, None, fix)


@gate("plan")
def private_access(ctx: Context):
    """No room is entered only through a room the type pack keeps private (routes.no_access_through, e.g. a
    bedroom or WC). A sanitary room entered from its must_touch partner (an en-suite) is allowed."""
    prog, tp = ctx.programme(), _type_pack(ctx)
    if not prog or tp is None:
        return [Finding("private_access", "skipped", "needs programme.json")]
    unit = is_unit(ctx)
    must = {frozenset(x) for x in prog["adjacency"]["must_touch"]}
    rooms = rooms_of(ctx.doc)
    kinds = ", ".join(tp.data["routes"].get("no_access_through", [])) or "none"

    def suite_ok(doc, rid, clear):
        if rid not in sanitary_ids(ctx, doc):
            return False
        for a, b, _ in links(doc, unit):
            if rid in (a, b):
                o = b if a == rid else a
                pa, pb = rooms[rid]["programme_room"], rooms.get(o, {}).get("programme_room")
                if o in clear and pb and frozenset({pa, pb}) in must:
                    return True
        return False

    def check(doc):
        blocked = no_through(ctx, doc)
        everywhere = reach(doc, unit, start_of(doc, unit))
        clear = reach(doc, unit, start_of(doc, unit), blocked)
        bad = [r["id"] for r in doc["rooms"] if r["id"] in everywhere and r["id"] not in clear
               and not suite_ok(doc, r["id"], clear)]
        return bad, (f"entered only through a private room ({kinds}): {', '.join(bad)}" if bad else
                     f"no room is entered only through a {kinds.replace(', ', ' or ')}")

    def fix(doc, bad):
        blocked, made = no_through(ctx, doc), []
        for rid in bad:
            clear = reach(doc, unit, start_of(doc, unit), blocked)
            src = sorted((n for n in neighbours(doc, rid) if n in clear and n not in blocked and rooms[n]["enclosed"]),
                         key=lambda n: rooms[n]["room_type"] != "corridor")
            d = add_door_to(ctx, doc, rid, src)
            if d:
                made.append(f"{d['id']} into {rid}")
        if not made:
            raise Refused("no shared wall with a corridor or a public room is long enough for a door")
        return "added " + ", ".join(made)

    return drive(ctx, "private_access", check, None, fix)


# --------------------------------------------------------------------------- rooms and corridors


def clear_width(poly) -> float:
    """Widest passage a square can travel the whole floor with (to the mm): a corridor's clear width."""
    if poly.is_empty:
        return 0.0
    lo, hi = 0.0, max(poly.bounds[2] - poly.bounds[0], poly.bounds[3] - poly.bounds[1])
    tol = 0.01 * poly.area
    for _ in range(24):
        mid = (lo + hi) / 2
        if g.narrow_parts(poly, mid).area <= tol:
            lo = mid
        else:
            hi = mid
    return g.mm(math.floor(lo * 1000 + 1e-6) / 1000)


def corridor_rule(ctx: Context) -> tuple[Resolved | None, Finding | None]:
    """The corridor width the code pack asks for this occupant load; the benchmark's passage width otherwise."""
    r, bt, prog = ctx.resolver(), ctx.building_type(), ctx.programme()
    if r is None or bt is None or prog is None:
        return None, Finding("corridor_width", "skipped", "needs programme.json")
    code = {x.key: x for x in r.applicable(bt, ["corridor"], category="egress") if x.key.startswith("egress.corridor.")}
    small, limit = code.get("egress.corridor.min_width.small_load"), code.get("egress.corridor.small_load.max_load")
    if small and limit and prog["occupant_load"]["value"] <= limit.value:
        ctx.use(limit)
        return ctx.use(small), None
    full = [x for k, x in code.items() if k.startswith("egress.corridor.min_width.") and k != "egress.corridor.min_width.small_load"]
    if full:
        return ctx.use(max(full, key=lambda x: x.value)), None
    bench = [x for x in r.applicable(bt, ["corridor"], category="ergonomics") if x.key.startswith("ergonomics.corridor.min_clear_width")]
    if bench:
        return ctx.use(bench[0]), None
    return need(ctx, "corridor_width", "egress.corridor.min_width")


def room_needs(ctx: Context, room: dict) -> list[tuple[str, float, float, float]]:
    """(what, short side, long side, net area) a room must hold: the programme's furniture minimums and area,
    and the code pack's habitable minimums."""
    prog = ctx.programme()
    pr = {r["id"]: r for r in prog["rooms"]}.get(room.get("programme_room")) if prog else None
    out = []
    if pr:
        d = pr["min_dims"]
        out.append(("furniture", d["short_side"] or 0.0, d["long_side"] or 0.0, pr["area_net_m2"]["min"]))
    if room["enclosed"] and room_types(ctx).get(room["room_type"], {}).get("habitable"):
        dim = ctx.lookup("room_minimums.habitable.min_dimension", room["room_type"])
        area = ctx.lookup("room_minimums.habitable.min_area", room["room_type"])
        if dim or area:
            v = dim.value if dim else 0.0
            out.append(("code", v, v, area.value if area else 0.0))
    return out


def fits(ctx: Context, doc: dict, room: dict) -> list[str]:
    """What a room fails to hold (empty when it fits)."""
    from .zonefix import holds_rect
    if not room["enclosed"]:
        return []
    net = room_net(doc, room)
    out = []
    for what, s, l, a in room_needs(ctx, room):
        if s and not holds_rect(net, s, l):
            out.append(f"{room['id']} holds no {s:g} x {l:g} m ({what})")
        if a and net.area < a - g.EPS:
            out.append(f"{room['id']} {net.area:.2f} m² < {a:g} m² ({what})")
    return out


def corridor_short(ctx: Context, doc: dict, room: dict, width: float) -> float:
    if room["room_type"] != "corridor":
        return 0.0
    return max(0.0, width - clear_width(room_net(doc, room)))


def grow_room(ctx: Context, doc: dict, rid: str, ok: Callable[[dict], bool], shortfall: float,
              width: float | None) -> str:
    """Move one shared wall of `rid` into a neighbour by whole modules until `ok(new_doc)`; the neighbour must keep
    what it needs. Changes `doc` in place; raises Refused when no neighbour can give the floor."""
    mod = module_of(ctx)
    if not mod:
        raise Refused("no planning module to move walls by")
    rooms = rooms_of(doc)
    for n in neighbours(doc, rid):
        if not rooms[n]["enclosed"]:
            continue
        for depth in pf.steps(shortfall, mod):
            polys = pf.move_wall(doc, rid, n, depth)
            if polys is None:
                break
            new, lost = pf.rederive(doc, polys, sanitary_ids(ctx, doc))
            if lost:
                continue
            nr = rooms_of(new)[n]
            if fits(ctx, new, nr) or (width and corridor_short(ctx, new, nr, width) > g.EPS):
                break               # the neighbour would lose what it needs; deeper only makes it worse
            if ok(new):
                doc.clear()
                doc.update(new)
                return f"moved the wall between {rid} and {n} by {depth:g} m"
    for a, b in pf.sides_of(rooms[rid]):      # a whole side: every room along it gives up a strip (a long corridor)
        for depth in pf.steps(shortfall, mod):
            polys = pf.push_side(doc, rid, a, b, depth)
            if polys is None or any(not rooms[k]["enclosed"] for k in polys):
                break
            new, lost = pf.rederive(doc, polys, sanitary_ids(ctx, doc))
            if lost:
                continue
            nr = rooms_of(new)
            if any(fits(ctx, new, nr[k]) or (width and corridor_short(ctx, new, nr[k], width) > g.EPS)
                   for k in polys if k != rid):
                break
            if ok(new):
                doc.clear()
                doc.update(new)
                return f"moved the side of {rid} by {depth:g} m into {', '.join(k for k in polys if k != rid)}"
    raise Refused(f"no neighbour of {rid} can give up floor and keep its own minimums")


@gate("plan")
def room_fit(ctx: Context):
    """Each room holds its furniture-driven rectangle (programme min_dims) and minimum net area, and a habitable room
    the code pack's minimum dimension and area."""
    prog = ctx.programme()
    if not prog:
        return [Finding("room_fit", "skipped", "needs programme.json")]
    loose = any(p["status"] == "unverified" for r in prog["rooms"] for p in r["provenance"]) or \
        any((_type_pack(ctx).data["areas"].get(r["room_type"]) or {}).get("status") == "unverified" for r in prog["rooms"])
    width, _ = corridor_rule(ctx)

    def check(doc):
        bad = {r["id"]: fits(ctx, doc, r) for r in doc["rooms"]}
        bad = {k: v for k, v in bad.items() if v}
        n = sum(1 for r in doc["rooms"] if r["enclosed"] and room_needs(ctx, r))
        return list(bad), ("; ".join(x for v in bad.values() for x in v) if bad else f"{n} rooms hold their minimums")

    def fix(doc, bad):
        done = []
        for rid in bad:
            done.append(grow_room(ctx, doc, rid, lambda d: not fits(ctx, d, rooms_of(d)[rid]), 0.0,
                                  width.value if width else None))
        return "; ".join(done)

    f = drive(ctx, "room_fit", check, None, fix)
    if loose:   # the minimums themselves are starter values: a warning, never pass/fail
        for x in f:
            if x.outcome in ("pass", "fail"):
                x.would, x.outcome = x.outcome, "warn"
                x.message += " — against unverified furniture minimums and area rules"
    return f


@gate("plan")
def corridor_width(ctx: Context):
    """Every corridor keeps the clear width the code pack asks for this occupant load."""
    rule, gap = corridor_rule(ctx)
    if rule is None:
        return [gap]
    corridors = [r for r in ctx.doc["rooms"] if r["room_type"] == "corridor"]
    if not corridors:
        return [Finding("corridor_width", "info", "no corridor in this plan", applies=False)]

    def check(doc):
        got = {r["id"]: clear_width(room_net(doc, r)) for r in doc["rooms"] if r["room_type"] == "corridor"}
        bad = [k for k, v in got.items() if v < rule.value - g.EPS]
        return bad, "clear width " + ", ".join(f"{k} {v:g} m" for k, v in got.items())

    def fix(doc, bad):
        done = []
        for rid in bad:
            short = corridor_short(ctx, doc, rooms_of(doc)[rid], rule.value)
            done.append(grow_room(ctx, doc, rid, lambda d: corridor_short(ctx, d, rooms_of(d)[rid], rule.value) <= g.EPS,
                                  short, rule.value))
        return "; ".join(done)

    return drive(ctx, "corridor_width", check, rule, fix)


# --------------------------------------------------------------------------- walls


@gate("plan")
def walls_closed(ctx: Context):
    """Every room is closed by walls (or open edges), each wall's class matches the rooms on its sides, and every wall
    of a class has that class's thickness from the packs."""
    if _type_pack(ctx) is None:
        return [Finding("walls_closed", "skipped", "needs programme.json to know which rooms are sanitary")]
    rooms = rooms_of(ctx.doc)

    def check(doc):
        bad = []
        for r in doc["rooms"]:
            ring = g.polygon(r["polygon"]).exterior
            mine = [LineString([w["a"], w["b"]]) for w in doc["walls"] if r["id"] in (w["left"], w["right"])]
            if ring.difference(unary_union(mine).buffer(g.EPS) if mine else ring.buffer(0)).length > g.EPS:
                bad.append(r["id"])
        opens = {r for r, x in rooms.items() if not x["enclosed"]}
        pairs = {frozenset(p) for p in pf.open_pairs(doc)}
        san = sanitary_ids(ctx, doc)
        for w in doc["walls"]:
            want = w["type"] if w["type"] == "virtual" else wall_kind(w["left"], w["right"], open_rooms=opens,
                                                                     open_pairs=pairs, sanitary=san)
            if want != w["type"] or abs(w["thickness"] - doc["wall_types"][w["type"]]["thickness"]) > g.EPS:
                bad.append(w["id"])
        return bad, (f"open outlines or walls off their class: {', '.join(bad)}" if bad else
                     f"{len(doc['rooms'])} rooms closed; {len(doc['walls'])} walls typed and as thick as their class")

    def fix(doc, bad):
        for t, v in doc["wall_types"].items():
            r = ctx.lookup(f"construction.wall.{t}.thickness") if t != "virtual" else None
            if r and abs(r.value - v["thickness"]) > g.EPS:
                raise Refused(f"wall_types.{t} is {v['thickness']:g} m but {r.pack} says {r.value:g} m; decide which")
        new, lost = pf.rederive(doc, {}, sanitary_ids(ctx, doc))
        if lost:
            raise Refused(f"deriving the walls again would drop {', '.join(lost)}")
        doc.clear()
        doc.update(new)
        return "derived the walls again from the room outlines; openings kept"

    return drive(ctx, "walls_closed", check, None, fix)


# --------------------------------------------------------------------------- egress


def exit_doors(doc: dict, unit: bool, site: dict | None) -> list[dict]:
    """Doors that lead out: to outside, or (on a lot) into an open room that is open to outside, like a carport."""
    walls, rooms = walls_of(doc), rooms_of(doc)
    open_out = {w["left"] if w["right"] == OUTSIDE else w["right"] for w in doc["walls"]
                if w["type"] == "virtual" and OUTSIDE in (w["left"], w["right"])}
    out = []
    for d in doc["doors"]:
        w = walls.get(d["wall_id"])
        if w is None:
            continue
        sides = {w["left"], w["right"]}
        if unit:
            if OUTSIDE in sides and d["role"] == "main_entry":
                out.append(d)
        elif OUTSIDE in sides or any(s in open_out and not rooms[s]["enclosed"] for s in sides):
            out.append(d)
    return out


def spaces(doc: dict) -> dict[str, str]:
    """room -> space: rooms joined by open (virtual) edges are one space."""
    parent = {r["id"]: r["id"] for r in doc["rooms"]}

    def find(x):
        while parent[x] != x:
            x = parent[x]
        return x
    for w in doc["walls"]:
        if w["type"] == "virtual" and OUTSIDE not in (w["left"], w["right"]):
            parent[find(w["left"])] = find(w["right"])
    return {k: find(k) for k in parent}


def travel(doc: dict, unit: bool, site) -> tuple[dict[str, float], dict[str, float]]:
    """(room -> longest walk from any point of it to an exit, door -> walk from it to an exit).

    Walks are straight lines inside a space and from door to door; a walk around an L-shaped room is a little
    longer than this measures."""
    walls, rooms = walls_of(doc), rooms_of(doc)
    sp = spaces(doc)
    exits = {d["id"] for d in exit_doors(doc, unit, site)}
    pos, sides = {}, {}
    for d in doc["doors"]:
        if d["wall_id"] in walls:
            w = walls[d["wall_id"]]
            pos[d["id"]] = centre(d, w)
            sides[d["id"]] = {sp.get(s, s) for s in (w["left"], w["right"]) if s != OUTSIDE}
    dist = {d: 0.0 for d in exits if d in pos}
    heap = [(0.0, d) for d in dist]
    while heap:
        dd, cur = heapq.heappop(heap)
        if dd > dist.get(cur, 1e18):
            continue
        for o in pos:
            if o != cur and sides[o] & sides[cur]:
                nd = dd + math.dist(pos[cur], pos[o])
                if nd < dist.get(o, 1e18) - 1e-9:
                    dist[o] = nd
                    heapq.heappush(heap, (nd, o))
    out = {}
    for r in doc["rooms"]:
        if not r["enclosed"]:
            continue
        doors = [d for d in pos if sp[r["id"]] in sides[d] and d in dist]
        if not doors:
            continue
        net = room_net(doc, r)
        pts = list((net if not net.is_empty and net.geom_type == "Polygon" else g.polygon(r["polygon"])).exterior.coords)
        out[r["id"]] = g.mm(max(min(math.dist(p, pos[d]) + dist[d] for d in doors) for p in pts))
    return out, dist


def load_by_room(ctx: Context, doc: dict) -> dict[str, float]:
    """Occupants per room: the programme's load shared by net area over the enclosed rooms."""
    prog = ctx.programme()
    load = prog["occupant_load"]["value"] if prog else 0
    rooms = [r for r in doc["rooms"] if r["enclosed"]]
    total = sum(r["area_net_m2"] for r in rooms) or 1.0
    return {r["id"]: load * r["area_net_m2"] / total for r in rooms}


def add_exit(ctx: Context, doc: dict, prefer: list[str], width: float, near=None) -> dict:
    """A service exit on an outside wall where the site allows openings, in the first room of `prefer` that has one."""
    if is_unit(ctx):
        raise Refused("a unit's only way out is its entrance door; more exits belong to the building")
    ops = ops_of(ctx, doc)
    blocked = no_through(ctx, doc)
    for rid in [r for r in prefer if r not in blocked] + [r for r in prefer if r in blocked]:
        ok = {w["id"] for w, _ in allowed_walls(ctx, doc, rid)}
        if not ok:
            continue
        d = ops.add_door(rid, OUTSIDE, rid, "service_entry", width, door_height(ctx), near,
                         avoid=lambda d, w: w["id"] not in ok)
        if d:
            return d
    raise Refused(f"no outside wall in {', '.join(prefer) or 'any room'} that allows a door and has room for one")


def exit_width_rule(ctx: Context) -> Resolved | None:
    for k in ("egress.door.min_clear_width.exit", "egress.door.min_clear_width", "ergonomics.door.min_clear_width.room"):
        r = ctx.lookup(k)
        if r:
            return r
    return None


@gate("plan")
def exits(ctx: Context):
    """Enough exits, each and all together wide enough, for the occupant load (programme egress and the code pack).
    The door width in plan.json is taken as its clear width."""
    prog = ctx.programme()
    if not prog:
        return [Finding("exits", "skipped", "needs programme.json")]
    unit, site = is_unit(ctx), site_of(ctx)
    load = prog["occupant_load"]["value"]
    count = prog["egress"]["exits_min"]
    assumed = any(p["status"] == "assumption" for p in prog["egress"]["provenance"] if p["key"] == "egress.exits_min")
    out: list[Finding] = []
    one, gap = need(ctx, "exits", "egress.exits.single_exit.max_load")
    if one is not None:
        assumed = False         # the code pack says when one exit is enough
        if load > one.value:
            two, gap2 = need(ctx, "exits", "egress.exits.min_count")
            if two is None:
                out.append(gap2)
            else:
                count = max(count, int(two.value))
                assumed = False
    elif gap.outcome == "warn":
        out.append(gap)
        assumed = False         # already said: the count is not judged
    width = exit_width_rule(ctx)
    per, gap3 = need(ctx, "exits", "egress.exit_width.per_100_occupants")
    if per is None and gap3.outcome == "warn":
        out.append(gap3)
    total_need = g.mm(load * per.value / 100) if per else 0.0
    w_need = max(width.value if width else 0.0, 0.0)

    def check(doc):
        ex = exit_doors(doc, unit, site)
        narrow = [d["id"] for d in ex if d["width"] < w_need - g.EPS]
        total = sum(d["width"] for d in ex)
        bad = narrow + (["count"] if len(ex) < count else []) + (["total"] if total < total_need - g.EPS else [])
        what = (f"{len(ex)} exit(s) of {count} needed for {load} occupants; narrowest "
                f"{min((d['width'] for d in ex), default=0):g} m (min {w_need:g}), total {total:g} m"
                + (f" (min {total_need:g})" if per else ""))
        return bad, what

    def fix(doc, bad):
        done, ops = [], ops_of(ctx, doc)
        walls = walls_of(doc)
        for d in exit_doors(doc, unit, site):
            if d["width"] < w_need - g.EPS:
                w = walls[d["wall_id"]]
                room = [s for s in free_around(ops, w, d) if s[1] - s[0] >= w_need - g.EPS]
                if not room:
                    raise Refused(f"{d['id']}: no room on {w['id']} to widen it to {w_need:g} m")
                s0, s1 = room[0]
                d["offset"], d["width"] = g.mm(min(max(d["offset"], s0 + w_need / 2), s1 - w_need / 2)), w_need
                done.append(f"widened {d['id']} to {w_need:g} m")
        while len(exit_doors(doc, unit, site)) < count:
            far, _ = travel(doc, unit, site)
            prefer = sorted(far, key=lambda r: -far[r])
            d = add_exit(ctx, doc, prefer, max(w_need, leaf(ctx, "room")))
            done.append(f"added exit {d['id']} from {doc_room(doc, d)}")
        if not done:
            raise Refused("the exits are too narrow in total; widen them in CAD")
        return "; ".join(done)

    rule = width if width and width.unverified else (per if per and per.unverified else width)
    found = drive(ctx, "exits", check, rule, fix)
    if assumed:     # the programme lists it among its assumptions
        found[-1].message += f" ({count} exit(s) is a programme assumption: no exit-count rule in {prog['packs']['code']['id']})"
    return out + found


def free_around(ops: Openings, w: dict, d: dict) -> list[tuple[float, float]]:
    """Free stretches of a wall if this door were not on it."""
    others = [o for o in ops.doors + ops.windows if o is not d and o["wall_id"] == w["id"]]
    return _free_intervals(w, [(o["offset"] - o["width"] / 2, o["offset"] + o["width"] / 2) for o in others], ops.jamb)


def doc_room(doc: dict, d: dict) -> str:
    w = walls_of(doc)[d["wall_id"]]
    return w["left"] if w["right"] == OUTSIDE else w["right"]


@gate("plan")
def travel_distance(ctx: Context):
    """The longest walk from any point of a room to an exit stays within the code pack's limit."""
    rule, gap = need(ctx, "travel_distance", "egress.travel_distance.max")
    unit, site = is_unit(ctx), site_of(ctx)
    far, _ = travel(ctx.doc, unit, site)
    worst = max(far.items(), key=lambda kv: kv[1], default=(None, 0.0))
    if rule is None:
        gap.message += f"; longest walk {worst[1]:g} m from {worst[0]}"
        return [gap]

    def check(doc):
        t, _ = travel(doc, unit, site)
        bad = [k for k, v in t.items() if v > rule.value + g.EPS]
        w = max(t.items(), key=lambda kv: kv[1], default=(None, 0.0))
        return bad, f"longest walk to an exit {w[1]:g} m from {w[0]}"

    def fix(doc, bad):
        t, _ = travel(doc, unit, site)
        d = add_exit(ctx, doc, sorted(bad, key=lambda r: -t[r]), max(exit_width_rule(ctx).value, leaf(ctx, "room")))
        return f"added exit {d['id']} from {doc_room(doc, d)}"

    return drive(ctx, "travel_distance", check, rule, fix)


def dead_end(doc: dict, unit: bool, site, cid: str) -> float:
    """Length of corridor beyond the last opening that leads on to an exit (0 when it has none to measure)."""
    walls = walls_of(doc)
    room = rooms_of(doc)[cid]
    net = room_net(doc, room)
    if net.is_empty or net.geom_type != "Polygon":
        return 0.0
    exits = exit_doors(doc, unit, site)
    exit_rooms = {OUTSIDE} | {s for d in exits for s in (walls[d["wall_id"]]["left"], walls[d["wall_id"]]["right"])}
    ways = []
    for a, b, via in links(doc, unit):
        if cid not in (a, b):
            continue
        o = b if a == cid else a
        if via in {d["id"] for d in exits}:
            onward = True
        else:
            onward = bool(reach(doc, unit, {o}, {cid}) & exit_rooms - {cid}) if o != OUTSIDE else True
        if not onward:
            continue
        if via in walls:
            w = walls[via]
            ways += [w["a"], w["b"]]
        else:
            d = next(x for x in doc["doors"] if x["id"] == via)
            w = walls[d["wall_id"]]
            a0, u, _, _ = g.wall_frame(w)
            for s in (-1, 1):
                t = d["offset"] + s * d["width"] / 2
                ways.append((a0[0] + u[0] * t, a0[1] + u[1] * t))
    if not ways:
        return 0.0
    rect = net.minimum_rotated_rectangle
    cs = list(rect.exterior.coords)
    e1, e2 = (cs[0], cs[1]), (cs[1], cs[2])
    long_ = max((e1, e2), key=lambda e: math.dist(*e))
    L = math.dist(*long_)
    ax = ((long_[1][0] - long_[0][0]) / L, (long_[1][1] - long_[0][1]) / L)

    def proj(p):
        return p[0] * ax[0] + p[1] * ax[1]
    vs = [proj(p) for p in net.exterior.coords]
    os = [proj(p) for p in ways]
    return g.mm(max(0.0, min(os) - min(vs), max(vs) - max(os)))


@gate("plan")
def dead_ends(ctx: Context):
    """No corridor runs further past its last way out than the code pack's dead-end limit."""
    corridors = [r["id"] for r in ctx.doc["rooms"] if r["room_type"] == "corridor"]
    if not corridors:
        return [Finding("dead_ends", "info", "no corridor in this plan", applies=False)]
    rule, gap = need(ctx, "dead_ends", "egress.dead_end.max_length", "corridor")
    unit, site = is_unit(ctx), site_of(ctx)
    if rule is None:
        gap.message += "; longest " + ", ".join(f"{c} {dead_end(ctx.doc, unit, site, c):g} m" for c in corridors)
        return [gap]

    def check(doc):
        got = {c: dead_end(doc, unit, site, c) for c in corridors}
        return [c for c, v in got.items() if v > rule.value + g.EPS], "dead ends " + ", ".join(f"{c} {v:g} m" for c, v in got.items())

    def fix(doc, bad):
        done = []
        for c in bad:
            net = room_net(doc, rooms_of(doc)[c])
            far = max(net.exterior.coords, key=lambda p: min(math.dist(p, centre(d, walls_of(doc)[d["wall_id"]]))
                                                             for d in exit_doors(doc, unit, site)) if exit_doors(doc, unit, site) else 0)
            d = add_exit(ctx, doc, [c], max(exit_width_rule(ctx).value, leaf(ctx, "room")), near=far)
            done.append(f"added exit {d['id']} at the end of {c}")
        return "; ".join(done)

    return drive(ctx, "dead_ends", check, rule, fix)


def downstream(doc: dict, unit: bool, site, d: dict, dist: dict[str, float]) -> str | None:
    """The side of a door nearer an exit (outside for an exit door), or None if it is not on a way out."""
    w = walls_of(doc)[d["wall_id"]]
    if d["id"] in {x["id"] for x in exit_doors(doc, unit, site)}:
        sides = [s for s in (w["left"], w["right"]) if s == OUTSIDE or not rooms_of(doc)[s]["enclosed"]]
        return sides[0] if sides else None
    sp = spaces(doc)
    best, side = None, None
    for s in (w["left"], w["right"]):
        if s == OUTSIDE:
            return OUTSIDE
        near = [dist[o["id"]] for o in doc["doors"] if o["id"] != d["id"] and o["id"] in dist
                and sp[s] in {sp.get(x, x) for x in (walls_of(doc)[o["wall_id"]]["left"], walls_of(doc)[o["wall_id"]]["right"])}]
        v = min(near, default=None)
        if v is not None and (best is None or v < best):
            best, side = v, s
    return side


def served(ctx: Context, doc: dict, unit: bool, site) -> dict[str, float]:
    """door -> occupants whose shortest way out passes through it."""
    far, dist = travel(doc, unit, site)
    walls, sp = walls_of(doc), spaces(doc)
    loads = load_by_room(ctx, doc)
    out: dict[str, float] = {}
    for rid, n in loads.items():
        here, seen = sp[rid], set()
        while here and here not in seen:
            seen.add(here)
            doors = [o for o in doc["doors"] if o["id"] in dist and here in
                     {sp.get(x, x) for x in (walls[o["wall_id"]]["left"], walls[o["wall_id"]]["right"])}]
            if not doors:
                break
            d = min(doors, key=lambda o: dist[o["id"]])
            out[d["id"]] = out.get(d["id"], 0.0) + n
            w = walls[d["wall_id"]]
            nxt = [sp.get(x, x) for x in (w["left"], w["right"]) if x != OUTSIDE and sp.get(x, x) != here]
            if dist[d["id"]] == 0.0 or not nxt:
                break
            here = nxt[0]
    return out


def swing_side_ok(ctx: Context, doc: dict, d: dict, side: str) -> str | None:
    """Why a door may not swing into `side` (None if it may)."""
    w = walls_of(doc)[d["wall_id"]]
    if side == OUTSIDE and is_unit(ctx):
        return "it would swing into the building corridor outside the unit"
    trial = dict(d, opens_into=side)
    ops = ops_of(ctx, doc)
    ops.doors = [o for o in doc["doors"] if o is not d]
    if ops.clash(trial, w) > 1e-3:
        return "it would swing into another door"
    if side != OUTSIDE and rooms_of(doc)[side]["room_type"] == "corridor" and swing_blocks(ctx, doc, trial):
        return "it would swing into the corridor's clear width"
    return None


@gate("plan")
def egress_swing(ctx: Context):
    """Doors on a way out that serve at least the code pack's load open in the direction of travel."""
    rule, gap = need(ctx, "egress_swing", "egress.door.swing_with_egress.min_load")
    if rule is None:
        return [gap]
    unit, site = is_unit(ctx), site_of(ctx)

    def wrong(doc):
        _, dist = travel(doc, unit, site)
        load = served(ctx, doc, unit, site)
        out = []
        for d in doc["doors"]:
            if d["kind"] not in ("swing", "double_swing") or load.get(d["id"], 0) < rule.value:
                continue
            way = downstream(doc, unit, site, d, dist)
            if way and d["opens_into"] != way:
                out.append((d, way))
        return out

    def check(doc):
        bad = [d["id"] for d, _ in wrong(doc)]
        load = served(ctx, doc, unit, site)
        busiest = max(load.values(), default=0)
        return bad, (f"against the way out: {', '.join(bad)}" if bad else
                     f"doors serving {rule.value:g}+ occupants open with the way out (busiest serves {busiest:.0f})")

    def fix(doc, bad):
        done = []
        for d, way in wrong(doc):
            why = swing_side_ok(ctx, doc, d, way)
            if why:
                raise Refused(f"{d['id']}: {why}")
            d["opens_into"] = way
            done.append(f"{d['id']} now opens into {way}")
        return "; ".join(done)

    return drive(ctx, "egress_swing", check, rule, fix)


def swing_blocks(ctx: Context, doc: dict, d: dict) -> bool:
    """A door swinging into a corridor leaves less than the corridor width the packs ask for."""
    rule, _ = corridor_rule(ctx)
    room = rooms_of(doc).get(d["opens_into"])
    if rule is None or room is None or room["room_type"] != "corridor" or d["kind"] not in ("swing", "double_swing"):
        return False
    return clear_width(room_net(doc, room)) - d["width"] < rule.value - g.EPS


@gate("plan")
def door_clear(ctx: Context):
    """No door swings into a corridor's clear width."""
    rule, gap = corridor_rule(ctx)
    if rule is None:
        return [gap]

    def check(doc):
        bad = [d["id"] for d in doc["doors"] if swing_blocks(ctx, doc, d)]
        return bad, (f"swing into a corridor's clear width: {', '.join(bad)}" if bad else "no door swings into a corridor's clear width")

    def fix(doc, bad):
        done, unit, site = [], is_unit(ctx), site_of(ctx)
        load = served(ctx, doc, unit, site)
        swing = ctx.lookup("egress.door.swing_with_egress.min_load")
        for d in [x for x in doc["doors"] if x["id"] in bad]:
            if swing and load.get(d["id"], 0) >= swing.value:
                raise Refused(f"{d['id']} must open with the way out, into the corridor; use a sliding door or widen it")
            w = walls_of(doc)[d["wall_id"]]
            other = w["left"] if w["right"] == d["opens_into"] else w["right"]
            why = swing_side_ok(ctx, doc, d, other)
            if why:
                raise Refused(f"{d['id']}: {why}")
            d["opens_into"] = other
            done.append(f"{d['id']} now opens into {other}")
        return "; ".join(done)

    return drive(ctx, "door_clear", check, None, fix)


@gate("plan")
def door_swings(ctx: Context):
    """No two doors sweep the same floor."""
    def clashes(doc):
        walls = walls_of(doc)
        sw = [(d["id"], g.door_swing(d, walls[d["wall_id"]])) for d in doc["doors"]]
        return [(a, b) for i, (a, pa) in enumerate(sw) for b, pb in sw[i + 1:] if pa.intersection(pb).area > 1e-3]

    def check(doc):
        hits = clashes(doc)
        return sorted({x for h in hits for x in h}), ("doors swing into each other: " + ", ".join(f"{a}/{b}" for a, b in hits)
                                                    if hits else f"{len(doc['doors'])} doors swing clear of each other")

    def fix(doc, bad):
        done = []
        swing = ctx.lookup("egress.door.swing_with_egress.min_load")
        load = served(ctx, doc, is_unit(ctx), site_of(ctx)) if swing else {}
        flip = {"a": "b", "b": "a"}

        def rehang(d) -> str | None:
            """Try the door's other hinge, then its other side; keep the first that clears its clashes."""
            w = walls_of(doc)[d["wall_id"]]
            other = w["left"] if w["right"] == d["opens_into"] else w["right"]
            pinned = swing is not None and load.get(d["id"], 0) >= swing.value     # egress_swing decides its side
            tries = [dict(hinge=flip[d["hinge"]])] if d.get("hinge") in flip else []
            if other != OUTSIDE and not pinned and not swing_side_ok(ctx, doc, d, other):
                tries += [dict(opens_into=other)] + ([dict(opens_into=other, hinge=flip[d["hinge"]])] if tries else [])
            for t in tries:
                old = dict(d)
                d.update(t)
                if not [h for h in clashes(doc) if d["id"] in h]:
                    return f"{d['id']} " + ", ".join(f"{k} {v}" for k, v in t.items())
                d.clear()
                d.update(old)
            return None

        for a, b in clashes(doc):
            if (a, b) not in clashes(doc):
                continue                    # an earlier re-hang cleared it
            pair = sorted((next(x for x in doc["doors"] if x["id"] == i) for i in (a, b)), key=lambda x: x["role"] != "internal")
            got = next((m for m in map(rehang, pair) if m), None)
            if got is None:
                raise Refused(f"{a} and {b} clash whichever way they are hung")
            done.append(got)
        return "re-hung " + "; ".join(done)

    return drive(ctx, "door_swings", check, None, fix)


# --------------------------------------------------------------------------- windows


def window_class(ctx: Context, room: dict) -> str:
    spec = room_types(ctx).get(room["room_type"], {})
    return "sanitary" if spec.get("sanitary") else ("habitable" if spec.get("habitable") else "service")


def add_window(ctx: Context, doc: dict, room: dict, cands) -> str | None:
    cls = window_class(ctx, room)
    w = {k: ctx.lookup(f"construction.window.width.{k}") for k in ("habitable", "service", "sanitary")}
    sill, head = ctx.lookup(f"construction.window.sill.{cls}"), ctx.lookup("construction.window.head")
    if None in (*w.values(), sill, head):
        raise Refused("window sizes missing from the packs")
    return ops_of(ctx, doc).add_window(room["id"], cands, w[cls].value, min(x.value for x in w.values()), sill.value,
                                       head.value, "louvre" if cls == "sanitary" else "casement")


def facing_rank(ctx: Context, cands):
    west_ok = "minimise_west_glazing" not in set(site_of(ctx)["climate"]["strategies"]) or all(f == "west" for _, f in cands)
    return sorted(cands, key=lambda x: (x[1] == "west" and not west_ok, -wall_length(x[0])))


def window_fixer(ctx: Context, short_of: Callable[[dict], list[str]]):
    def fix(doc, bad):
        done, blind = [], []
        for rid in bad:
            room = rooms_of(doc)[rid]
            while rid in short_of(doc):
                if add_window(ctx, doc, room, facing_rank(ctx, allowed_walls(ctx, doc, rid))) is None:
                    blind.append(rid)
                    break
                done.append(rid)
        if not done:
            raise Refused(f"{', '.join(blind)}: no outside wall with room for a window")
        return "added a window to " + ", ".join(dict.fromkeys(done)) + \
            (f" ({', '.join(blind)}: no outside wall with room for one)" if blind else "")
    return fix


@gate("plan")
def habitable_windows(ctx: Context):
    """Every habitable room has its own window(s): the count per room type comes from the packs.
    A window in the room next door does not count, even across an open-plan edge."""
    tp = _type_pack(ctx)
    if tp is None or not site_of(ctx):
        return [Finding("habitable_windows", "skipped", "needs programme.json and site.json")]
    groups: dict[tuple, list] = {}
    for r in ctx.doc["rooms"]:
        if r["enclosed"] and tp.data["room_types"].get(r["room_type"], {}).get("habitable"):
            rule = ctx.lookup("layout.windows_min.habitable", r["room_type"])
            if rule is not None:
                groups.setdefault((rule.key, rule.pack), [rule, []])[1].append(r["id"])
    if not groups:
        return [Finding("habitable_windows", "info", "no window rule for these rooms in the packs", applies=False)]
    out = []
    for rule, ids in groups.values():
        def short_of(doc, ids=ids, rule=rule):
            have = [w["room_id"] for w in doc["windows"]]
            return [i for i in ids if have.count(i) < rule.value]

        def check(doc, ids=ids, short_of=short_of):
            s = short_of(doc)
            return s, f"too few windows in {', '.join(s)}" if s else f"{len(ids)} habitable rooms have windows"
        out += drive(ctx, "habitable_windows", check, rule, window_fixer(ctx, short_of))
    return out


@gate("plan")
def sanitary_windows(ctx: Context):
    """Every bathroom has its own window(s); the count comes from the packs."""
    tp = _type_pack(ctx)
    if tp is None or not site_of(ctx):
        return [Finding("sanitary_windows", "skipped", "needs programme.json and site.json")]
    ids = [r["id"] for r in ctx.doc["rooms"] if tp.data["room_types"].get(r["room_type"], {}).get("sanitary")]
    rule = next((x for i in ids for x in [ctx.lookup("layout.windows_min.sanitary", rooms_of(ctx.doc)[i]["room_type"])] if x), None)
    if rule is None:
        return [Finding("sanitary_windows", "info", "no bathrooms, or no window rule for them in the packs", applies=False)]

    def short_of(doc):
        have = [w["room_id"] for w in doc["windows"]]
        return [i for i in ids if have.count(i) < rule.value]

    def check(doc):
        s = short_of(doc)
        return s, f"no window in {', '.join(s)}" if s else f"{len(ids)} bathroom(s) have a window"
    return drive(ctx, "sanitary_windows", check, rule, window_fixer(ctx, short_of))


@gate("plan")
def window_climate(ctx: Context):
    """Windows follow the site's climate strategies: no west glazing where a room has another face, windows on two
    faces of a habitable room that has them (cross-ventilation), and shading where the profile asks for it."""
    site = site_of(ctx)
    if not site or not _type_pack(ctx):
        return [Finding("window_climate", "skipped", "needs site.json and programme.json")]
    strategies = set(site["climate"]["strategies"])
    status = site["climate"]["provenance"]["status"]
    out: list[Finding] = []

    def soft(f: Finding) -> Finding:     # the climate profile is an assumption until confirmed: a warning
        if status in ("assumption", "unverified") and f.outcome in ("pass", "fail"):
            f.would, f.outcome = f.outcome, "warn"
            f.message += f" — against the site's {status} climate profile"
        return f

    def faces(doc, rid):
        return {f for _, f in allowed_walls(ctx, doc, rid)}

    def win_faces(doc, rid):
        walls = walls_of(doc)
        return [(w, compass_of(site, walls[w["wall_id"]], rid)) for w in doc["windows"] if w["room_id"] == rid]

    def for_air(doc, rid):
        """The west window is this habitable room's only second face: cross-ventilation wins over west glazing."""
        room = rooms_of(doc)[rid]
        return "cross_ventilation" in strategies and window_class(ctx, room) == "habitable" and \
            len(faces(doc, rid) - {"west"}) == 1 and len({f for _, f in win_faces(doc, rid)} - {"west"}) == 1

    if "minimise_west_glazing" in strategies:
        def west(doc):
            return [r["id"] for r in doc["rooms"] if any(f == "west" for _, f in win_faces(doc, r["id"]))
                    and faces(doc, r["id"]) - {"west"} and not for_air(doc, r["id"])]

        def check_w(doc):
            b = west(doc)
            return b, f"west windows where another face exists: {', '.join(b)}" if b else "no avoidable west glazing"

        def fix_w(doc, bad):
            for rid in bad:
                room = rooms_of(doc)[rid]
                gone = [w for w, f in win_faces(doc, rid) if f == "west"]
                doc["windows"][:] = [w for w in doc["windows"] if w not in gone]
                cands = [x for x in allowed_walls(ctx, doc, rid) if x[1] != "west"]
                for _ in gone:
                    if add_window(ctx, doc, room, sorted(cands, key=lambda x: -wall_length(x[0]))) is None:
                        raise Refused(f"{rid}: no room for a window on its other faces")
            return "moved west windows of " + ", ".join(bad)
        out += [soft(f) for f in drive(ctx, "window_climate", check_w, None, fix_w)]

    if "cross_ventilation" in strategies:
        def one_sided(doc):
            return [r["id"] for r in doc["rooms"] if r["enclosed"] and window_class(ctx, r) == "habitable"
                    and len(ok_faces(doc, r["id"])) > 1 and len({f for _, f in win_faces(doc, r["id"])}) == 1]

        def ok_faces(doc, rid):
            f = faces(doc, rid)
            return f - {"west"} if "minimise_west_glazing" in strategies and f - {"west"} else f   # as the builder does

        def check_c(doc):
            b = one_sided(doc)
            return b, (f"windows on one face only: {', '.join(b)}" if b else
                       "habitable rooms with two outside faces have windows on both")

        def fix_c(doc, bad):
            for rid in bad:
                have = {f for _, f in win_faces(doc, rid)}
                cands = [x for x in allowed_walls(ctx, doc, rid) if x[1] not in have and x[1] in ok_faces(doc, rid)]
                if add_window(ctx, doc, rooms_of(doc)[rid], cands) is None:
                    raise Refused(f"{rid}: no room for a window on a second face")
            return "added a second-face window to " + ", ".join(bad)
        out += [soft(f) for f in drive(ctx, "window_climate", check_c, None, fix_c)]
        sides = {compass_of(site, walls_of(ctx.doc)[w["wall_id"]], w["room_id"]) for w in ctx.doc["windows"]}
        if len(sides) == 1 and ctx.doc["windows"]:
            out.append(Finding("window_climate", "info", f"all windows face {sides.pop()}: the plan cannot cross-ventilate"))

    if "shading" in strategies:
        rule, gap = need(ctx, "window_climate", "climate.shading.projection_factor.min")
        n = len(ctx.doc["windows"])
        if rule is None:
            gap.message += f"; {n} window(s) need shading the plan does not draw"
            out.append(gap)
        else:
            out.append(ctx.judge("window_climate", False, f"{n} window(s) need shading of projection factor "
                                 f"{rule.value:g}; plan.json has no shading to measure", rule))
    if not out:
        return [Finding("window_climate", "info", "the site's climate profile names no window strategy", applies=False)]
    merged: dict[tuple, Finding] = {}     # one line per outcome: short reports
    for f in out:
        k = (f.outcome, f.would, f.applies)
        if k in merged:
            merged[k].message += "; " + f.message
            merged[k].refs += [r for r in f.refs if r not in merged[k].refs]
        else:
            merged[k] = f
    return list(merged.values())


def compass_of(site: dict, wall: dict, room_id: str | None = None) -> str:
    from .zoning import compass
    return compass(outward(wall, room_id), site["north_deg"])


# --------------------------------------------------------------------------- separate routes


@gate("plan")
def routes_cross(ctx: Context):
    """Routes the type pack keeps apart (routes.must_not_cross) stay apart: a route's own rooms are reached from its
    entrance without passing through the rooms of the route it must not cross (e.g. staff to the store and staff WC
    without crossing the sales floor)."""
    tp = _type_pack(ctx)
    if tp is None:
        return [Finding("routes_cross", "skipped", "needs programme.json")]
    routes = tp.data["routes"]
    pairs = routes.get("must_not_cross") or []
    if not pairs:
        return [Finding("routes_cross", "info", f"{tp.ref} keeps no routes apart (routes.must_not_cross is empty)", applies=False)]
    unit = is_unit(ctx)
    reach_ = routes.get("reach", {})
    entry_role = {"main": "main_entry", "service": "service_entry"}
    all_types = {r["room_type"] for r in ctx.doc["rooms"]}

    def kinds(route):
        k = reach_.get(route, [])
        return all_types if "*" in k else set(k)

    def problems(doc):
        out = []
        for a, b in pairs:
            for p, q in ((a, b), (b, a)):
                own = kinds(p) - kinds(q)
                if not own:
                    continue
                theirs = {r["id"] for r in doc["rooms"] if r["room_type"] in kinds(q) - own}   # q's rooms: p must not pass through them
                role = entry_role.get(routes.get("entry", {}).get(p, "main"), "main_entry")
                doors = [d for d in doc["doors"] if d["role"] == role] or [d for d in doc["doors"] if d["role"] == "main_entry"]
                starts = {doc_room(doc, d) for d in doors} - theirs
                got = reach(doc, unit, starts, theirs) if starts else set()
                lost = [r["id"] for r in doc["rooms"] if r["room_type"] in own and r["id"] not in got]
                if lost:
                    out.append((p, q, lost, got - theirs))
        return out

    def check(doc):
        pr = problems(doc)
        return [x for _, _, l, _ in pr for x in l], ("; ".join(f"{p} route to {', '.join(l)} crosses {q} rooms"
                                                              for p, q, l, _ in pr) if pr else f"{len(pairs)} route pair(s) kept apart")

    def fix(doc, bad):
        done = []
        for p, _, lost, _ in problems(doc):
            if routes.get("entry", {}).get(p) != "service":
                raise Refused(f"the {p} route starts at the main entrance; the type pack gives it no entrance of its own")
            if not any(d["role"] == "service_entry" for d in doc["doors"]):
                d = add_exit(ctx, doc, lost, max(exit_width_rule(ctx).value, leaf(ctx, "room")))
                done.append(f"added {p} entrance {d['id']} into {doc_room(doc, d)}")
        for _ in range(len(doc["rooms"])):      # then the route's other rooms from the ones it now reaches
            left = problems(doc)
            if not left:
                break
            grew = False
            for _, _, lost, got in left:
                for rid in lost:
                    src = [n for n in neighbours(doc, rid) if n in got and rooms_of(doc)[n]["enclosed"]]
                    d = add_door_to(ctx, doc, rid, src)
                    if d:
                        grew = True
                        done.append(f"added {d['id']} into {rid}")
            if not grew:
                break
        if not done:
            raise Refused("no wall of the route's own rooms has room for its entrance or a door")
        return "; ".join(done)

    return drive(ctx, "routes_cross", check, None, fix)
