"""Stage 2: zoning.json -> plan.json (+ plan.dxf through dxf_io).

Rooms are the zones; walls come from the room polygons (walls.derive_walls) and are typed
by the hierarchy; doors join every room to the circulation; windows go on external walls,
chosen by the site's climate strategies. Sizes come from the packs (construction.door.*,
construction.window.*); nothing here holds a dimension.
"""

from __future__ import annotations

import math

from . import geometry as g
from .packs import Resolver, load_pack
from .walls import OUTSIDE, derive_walls, walls_between, wall_length
from .zoning import compass


class PlanError(Exception):
    pass


def _rule(res: Resolver, bt: str, key: str, used: list[dict]):
    r = res.lookup(key, bt)
    if r is None:
        raise PlanError(f"no applicable pack value {key} for {bt}")
    if r.provenance() not in used:
        used.append(r.provenance())
    return r.value


def _project(wall: dict, pt) -> float:
    a, u, _, _ = g.wall_frame(wall)
    return (pt[0] - a[0]) * u[0] + (pt[1] - a[1]) * u[1]


def _free_intervals(wall: dict, taken: list[tuple[float, float]], jamb: float) -> list[tuple[float, float]]:
    """Stretches of the wall (offsets from a) not used by openings, each keeping `jamb` to corners and openings."""
    L = wall_length(wall)
    spans = sorted(taken)
    out, cur = [], jamb
    for s0, s1 in spans:
        if s0 - jamb > cur:
            out.append((cur, s0 - jamb))
        cur = max(cur, s1 + jamb)
    if L - jamb > cur:
        out.append((cur, L - jamb))
    return out


def unreachable(plan: dict) -> list[str]:
    """Rooms with no path from outside through doors and open (virtual) edges."""
    walls = {w["id"]: w for w in plan["walls"]}
    links = [(walls[d["wall_id"]]["left"], walls[d["wall_id"]]["right"]) for d in plan["doors"] if d["wall_id"] in walls]
    links += [(w["left"], w["right"]) for w in plan["walls"] if w["type"] == "virtual"]
    seen, todo = {OUTSIDE}, [OUTSIDE]
    while todo:
        cur = todo.pop()
        for a, b in links:
            for x, y in ((a, b), (b, a)):
                if x == cur and y not in seen:
                    seen.add(y)
                    todo.append(y)
    return [r["id"] for r in plan["rooms"] if r["id"] not in seen]


class Openings:
    """Doors and windows on a plan's walls, with the free stretches each wall still has.

    Used by build_plan and by the plan gates' fixes, so a fix places an opening the same way the plan did.
    """

    def __init__(self, walls: list[dict], doors: list[dict], windows: list[dict], jamb: float):
        self.walls, self.doors, self.windows, self.jamb = walls, doors, windows, jamb
        self.by_id = {w["id"]: w for w in walls}

    def taken(self, wall_id: str) -> list[tuple[float, float]]:
        return [(o["offset"] - o["width"] / 2, o["offset"] + o["width"] / 2)
                for o in [*self.doors, *self.windows] if o["wall_id"] == wall_id]

    def free(self, wall: dict) -> list[tuple[float, float]]:
        return _free_intervals(wall, self.taken(wall["id"]), self.jamb)

    def clash(self, d: dict, w: dict) -> float:
        """Floor (m2) this door would fight over with the doors already placed in the rooms it joins."""
        total, swing = 0.0, g.door_swing(d, w)
        for o in self.doors:
            if o is d:
                continue
            ow = self.by_id[o["wall_id"]]
            other = g.door_swing(o, ow)
            total += swing.intersection(other).area
            for rid in {w["left"], w["right"]} & {ow["left"], ow["right"]} - {OUTSIDE}:
                total += swing.intersection(g.door_approach(o, ow, rid)).area
                total += other.intersection(g.door_approach(d, w, rid)).area
        return total

    def next_id(self, prefix: str, items: list[dict]) -> str:
        used = {o["id"] for o in items}
        n = len(items) + 1
        while f"{prefix}-{n:02d}" in used:
            n += 1
        return f"{prefix}-{n:02d}"

    def add_door(self, r1: str, r2: str, opens_into: str, role: str, width: float, height: float, near=None,
                 avoid=None) -> dict | None:
        """Door on a wall between r1 and r2: the one through `near` (a point), else the shortest that fits.
        `avoid(door, wall)` -> True rules a position out (a fix's own constraint)."""
        cands = walls_between(self.walls, r1, r2)
        if near is not None:  # the wall through the requested point first, then the longest
            from shapely.geometry import LineString, Point
            cands = sorted(cands, key=lambda w: (round(LineString([w["a"], w["b"]]).distance(Point(near)), 3),
                                                 -wall_length(w)))
        else:  # internal door: the shortest shared wall that takes it, keeping long walls free for furniture
            cands = sorted(cands, key=wall_length)
        options: list[tuple] = []
        for w in cands:
            if w["type"] == "virtual":
                continue
            free = [(s0, s1) for s0, s1 in self.free(w) if s1 - s0 >= width - 1e-9]
            if not free:
                continue
            L = wall_length(w)
            spots = []
            if near is not None:
                t = _project(w, near)
                s0, s1 = min(free, key=lambda iv: 0 if iv[0] <= t <= iv[1] else min(abs(t - iv[0]), abs(t - iv[1])))
                spots.append(min(max(t, s0 + width / 2), s1 - width / 2))
            for s0, s1 in free:
                spots += [s0 + width / 2, s1 - width / 2]
            for off in dict.fromkeys(g.mm(o) for o in spots):
                first = "a" if off <= L / 2 else "b"       # hinged at the nearer corner, so it opens against a wall
                for hinge in (first, "b" if first == "a" else "a"):
                    d = {"id": self.next_id("D", self.doors), "wall_id": w["id"], "kind": "swing", "offset": off,
                         "width": width, "height": height, "hinge": hinge, "opens_into": opens_into, "role": role}
                    if avoid is not None and avoid(d, w):
                        continue
                    options.append((round(self.clash(d, w), 3), len(options), d, w))
        if not options:
            return None
        _, _, d, _ = min(options, key=lambda o: o[:2])      # the first position clear of other doors, else the least bad
        self.doors.append(d)
        return d

    def add_window(self, room_id: str, cands, width: float, min_width: float, sill: float, head: float,
                   kind: str) -> str | None:
        """A window on the first of these (wall, facing) that has room for one; the side it faces."""
        for w, facing in cands:
            free = self.free(w)
            if not free:
                continue
            s0, s1 = max(free, key=lambda iv: iv[1] - iv[0])
            wd = g.mm(min(width, s1 - s0))
            if wd < min_width - 1e-9:
                continue
            off = g.mm((s0 + s1) / 2)
            self.windows.append({"id": self.next_id("G", self.windows), "wall_id": w["id"], "kind": kind,
                                 "offset": off, "width": wd, "sill": sill, "head": head, "room_id": room_id})
            return facing
        return None


def edge_for(site: dict, wall_pt, normal) -> dict | None:
    """Site edge a wall faces: the nearest edge whose outward normal matches."""
    b = site["boundary"]
    best, bd = None, 1e9
    for e in site["edges"]:
        pa, pb = b[e["a"]], b[e["b"]]
        L = math.dist(pa, pb)
        out_n = ((pb[1] - pa[1]) / L, -(pb[0] - pa[0]) / L)  # outward for a CCW boundary
        if out_n[0] * normal[0] + out_n[1] * normal[1] < 0.7:
            continue
        dist = abs((wall_pt[0] - pa[0]) * out_n[0] + (wall_pt[1] - pa[1]) * out_n[1])
        if dist < bd:
            best, bd = e, dist
    return best


def outward(wall: dict, room_id: str | None = None) -> tuple[float, float]:
    """Unit normal of a wall pointing away from `room_id` (default: pointing outside, for an external wall)."""
    _, _, n, _ = g.wall_frame(wall)
    toward_left = wall["right"] == room_id if room_id is not None else wall["left"] == OUTSIDE
    return (n[0], n[1]) if toward_left else (-n[0], -n[1])


def midpoint(wall: dict) -> tuple[float, float]:
    return ((wall["a"][0] + wall["b"][0]) / 2, (wall["a"][1] + wall["b"][1]) / 2)


def on_shell(site: dict, wall: dict) -> bool:
    """The wall lies on the site boundary (for a unit: its shell, not a column or shaft face)."""
    from shapely.geometry import LineString
    ring = g.polygon(site["boundary"]).boundary
    return LineString([wall["a"], wall["b"]]).difference(ring.buffer(g.EPS)).length < g.EPS


def window_walls(plan_walls: list[dict], room_id: str, site: dict, open_rooms=()) -> list[tuple[dict, str]]:
    """(external wall, compass facing) of a room where the site allows openings.

    In a unit only the shell counts (column and shaft faces are external walls too), and a wall onto an open room
    in `open_rooms` (a balcony) counts as outside: it is where the unit's light comes from."""
    unit = site.get("envelope_type") == "unit"
    out = []
    for w in plan_walls:
        sides = {w["left"], w["right"]}
        if w["type"] != "external" or room_id not in sides:
            continue
        other = (sides - {room_id} or {room_id}).pop()
        if other != OUTSIDE and not (unit and other in open_rooms):
            continue
        if unit and not on_shell(site, w):
            continue
        out_n = outward(w, room_id)
        e = edge_for(site, midpoint(w), out_n)
        if e is not None and e.get("openings_allowed") is False:
            continue
        out.append((w, compass(out_n, site["north_deg"])))
    return out


FIX_PASSES = 3      # search bound: a fix can open the way for another gate's fix, never more than this


def build_plan(zoning: dict, programme: dict, site: dict, *, dirs=None, refs: dict | None = None,
               fix: bool = True) -> tuple[dict, list[str]]:
    """plan.json from a zoning, and notes. With fix=True (the default) the plan gates' safe fixes are applied
    (gates.run with fix=True, a few passes); what they could not mend is left for the report. Zoning's trial
    plans use fix=False."""
    plan, notes = _build(zoning, programme, site, dirs=dirs, refs=refs)
    return auto_fix(plan, notes, programme, site, zoning, dirs) if fix else (plan, notes)


def auto_fix(plan: dict, notes: list[str], programme: dict, site: dict, zoning: dict | None = None,
             dirs=None) -> tuple[dict, list[str]]:
    """Apply the plan gates' fixes and say what changed."""
    from .gates import run
    context = {"programme": programme, "site": site} | ({"zoning": zoning} if zoning else {})
    for _ in range(FIX_PASSES):
        report = run(plan, context=context, fix=True, dirs=dirs)
        if not report.changed:
            break
        plan = report.doc  # type: ignore[attr-defined]
        notes = notes + [f"auto-fix {f.gate}: {f.message}" for f in report.findings if f.outcome == "fixed"]
    return plan, notes


def _build(zoning: dict, programme: dict, site: dict, *, dirs=None, refs: dict | None = None) -> tuple[dict, list[str]]:
    from . import SCHEMA_VERSION

    p = programme["packs"]
    tp = load_pack("type", p["type"]["id"], dirs)
    res = Resolver(load_pack("code", p["code"]["id"], dirs), load_pack("benchmark", p["benchmark"]["id"], dirs), tp)
    bt = programme["building_type"]
    used: list[dict] = []
    notes: list[str] = []
    rt_spec = tp.data["room_types"]
    prog_rooms = {r["id"]: r for r in programme["rooms"]}

    thick = {t: _rule(res, bt, f"construction.wall.{t}.thickness", used) for t in ("external", "internal", "partition")}
    leaf = {k: _rule(res, bt, f"construction.door.leaf_width.{k}", used) for k in ("entry", "room", "sanitary")}
    door_h = _rule(res, bt, "construction.door.height", used)
    jamb = _rule(res, bt, "construction.door.jamb", used)
    win_w = {k: _rule(res, bt, f"construction.window.width.{k}", used) for k in ("habitable", "service", "sanitary")}
    win_sill = {k: _rule(res, bt, f"construction.window.sill.{k}", used) for k in ("habitable", "service", "sanitary")}
    win_head = _rule(res, bt, "construction.window.head", used)

    # ---------------------------------------------------------------- rooms
    rooms = []
    for z in zoning["zones"]:
        if z["kind"] == "open":
            continue
        if z["kind"] == "circulation":
            rid = "R-" + z["id"][2:]
            rt = "corridor"
            name = rt_spec.get(rt, {"label": "Corridor"})["label"]
            prog_id = None
        else:
            if len(z["room_ids"]) != 1:
                raise PlanError(f"{z['id']}: v0.1 plans need one programme room per zone, got {z['room_ids']}")
            rid = z["room_ids"][0]
            pr = prog_rooms.get(rid)
            if pr is None:
                raise PlanError(f"{z['id']} names {rid}, which is not in the programme")
            rt, name, prog_id = pr["room_type"], pr["name"], rid
        rooms.append({"id": rid, "room_type": rt, "name": name, "programme_room": prog_id, "zone_id": z["id"],
                      "polygon": z["polygon"], "enclosed": z["enclosed"]})
    by_id = {r["id"]: r for r in rooms}
    zone_room = {r["zone_id"]: r["id"] for r in rooms}

    # ---------------------------------------------------------------- walls
    open_pairs = [tuple(x) for x in programme["adjacency"].get("open_plan", [])]
    type_open = {frozenset(x) for x in tp.data["adjacency"].get("open_plan", [])}
    for a in rooms:
        for b in rooms:
            if a["id"] < b["id"] and (a["programme_room"] is None or b["programme_room"] is None) \
                    and frozenset({a["room_type"], b["room_type"]}) in type_open:
                open_pairs.append((a["id"], b["id"]))
    sanitary = [r["id"] for r in rooms if rt_spec.get(r["room_type"], {}).get("sanitary")]
    walls = derive_walls(rooms, thick, open_pairs=open_pairs, sanitary=sanitary)

    # ---------------------------------------------------------------- doors
    doors: list[dict] = []
    windows: list[dict] = []
    ops = Openings(walls, doors, windows, jamb)

    def door_width(room_id: str, role: str) -> float:
        if role == "main_entry":
            return leaf["entry"]
        return leaf["sanitary"] if room_id in sanitary else leaf["room"]

    def add_door(r1: str, r2: str, opens_into: str, role: str, near=None) -> bool:
        width = door_width(opens_into if opens_into != OUTSIDE else r1, role)
        return ops.add_door(r1, r2, opens_into, role, width, door_h, near) is not None

    entries = {e["kind"]: e for e in zoning["entries"]}
    if "main" not in entries:
        raise PlanError("zoning has no main entry")
    main_room = zone_room[entries["main"]["zone_id"]]
    if not add_door(main_room, OUTSIDE, main_room, "main_entry", entries["main"]["point"]):
        raise PlanError(f"no external wall on {main_room} for the main entry")

    hubs = [r["id"] for r in rooms if r["room_type"] == "corridor"]
    no_through = set(tp.data["routes"]["no_access_through"])
    must = {frozenset(x) for x in programme["adjacency"]["must_touch"]}
    virtual_links = [(w["left"], w["right"]) for w in walls if w["type"] == "virtual"]
    connected = {main_room}

    def spread():
        changed = True
        while changed:
            changed = False
            for a, b in virtual_links:
                for x, y in ((a, b), (b, a)):
                    if x in connected and y not in connected and y != OUTSIDE:
                        connected.add(y)
                        changed = True

    spread()
    # vehicle entry: open room (carport) -> an enclosed neighbour, preferring circulation, then the main room
    if "vehicle" in entries:
        car = zone_room[entries["vehicle"]["zone_id"]]
        neigh = {w["left"] if w["right"] == car else w["right"] for w in walls if car in (w["left"], w["right"])}
        neigh = [n for n in neigh if n != OUTSIDE and by_id[n]["enclosed"]]
        order = sorted(neigh, key=lambda n: (n not in hubs, n != main_room, by_id[n]["room_type"] in no_through))
        for n in order:
            if add_door(car, n, n, "vehicle_entry", entries["vehicle"]["point"]):
                break
        else:
            notes.append(f"no door from {car} into the house")
        connected.add(car)
    if "service" in entries:
        srv = zone_room[entries["service"]["zone_id"]]
        if not add_door(srv, OUTSIDE, srv, "service_entry", entries["service"]["point"]):
            notes.append(f"no external wall on {srv} for the service entry")

    # internal doors: grow from what is connected
    pending = [r["id"] for r in rooms if r["id"] not in connected and r["enclosed"]]
    guard = 0
    while pending and guard < 4 * len(rooms):
        guard += 1
        progressed = False
        for rid in list(pending):
            spread()
            if rid in connected:
                pending.remove(rid)
                progressed = True
                continue
            neigh = [w["left"] if w["right"] == rid else w["right"] for w in walls if rid in (w["left"], w["right"])]
            neigh = [n for n in dict.fromkeys(neigh) if n != OUTSIDE and n in connected and by_id[n]["enclosed"]]
            partner = [n for n in neigh if frozenset({rid, n}) in must]
            if rid in sanitary and partner:
                choice = partner                                  # en-suite: through its bedroom
            else:
                # a must_touch partner first (kitchen from dining, wet kitchen from kitchen), then the corridor
                choice = [n for n in partner if by_id[n]["room_type"] not in no_through] + \
                         [n for n in neigh if n in hubs] + \
                         [n for n in neigh if by_id[n]["room_type"] not in no_through and n not in hubs]
            for n in choice:
                if add_door(n, rid, rid, "internal"):
                    connected.add(rid)
                    pending.remove(rid)
                    progressed = True
                    break
        if not progressed:
            break
    for rid in pending:
        notes.append(f"{rid}: no shared wall long enough for a door to a reachable room")
    spread()
    # a unit's balcony: a door from the enclosed room beside it, placed before the windows take that wall
    if site.get("envelope_type") == "unit":
        for r in rooms:
            if r["enclosed"] or r["id"] in connected:
                continue
            neigh = [w["left"] if w["right"] == r["id"] else w["right"] for w in walls if r["id"] in (w["left"], w["right"])]
            neigh = [n for n in dict.fromkeys(neigh) if n != OUTSIDE and n in connected and by_id[n]["enclosed"]]
            pr = r["programme_room"]
            neigh.sort(key=lambda n: (frozenset({pr, by_id[n]["programme_room"]}) not in must,
                                      by_id[n]["room_type"] in no_through))
            if any(add_door(n, r["id"], n, "internal") for n in neigh):
                connected.add(r["id"])
            else:
                notes.append(f"{r['id']}: no wall to an enclosed room long enough for a door")

    # ---------------------------------------------------------------- windows
    strategies = set(site["climate"]["strategies"])
    for r in rooms:
        if not r["enclosed"] or r["room_type"] == "corridor":
            continue
        spec = rt_spec.get(r["room_type"], {})
        cls = "sanitary" if spec.get("sanitary") else ("habitable" if spec.get("habitable") else "service")
        ext = window_walls(walls, r["id"], site, {x["id"] for x in rooms if not x["enclosed"]})
        if not ext:
            if cls != "habitable":
                notes.append(f"{r['id']}: no external wall; mechanical ventilation assumed")
            else:
                notes.append(f"{r['id']}: habitable room with no external wall")
            continue
        west_ok = "minimise_west_glazing" not in strategies or all(d == "west" for _, d in ext)
        ranked = sorted(ext, key=lambda x: (x[1] == "west" and not west_ok, -wall_length(x[0])))

        def place_window(cands) -> str | None:
            return ops.add_window(r["id"], cands, win_w[cls], min(win_w.values()), win_sill[cls], win_head,
                                  "louvre" if cls == "sanitary" else "casement")

        first = place_window(ranked)
        if first is None:
            notes.append(f"{r['id']}: no outside wall long enough for a window")
        elif "cross_ventilation" in strategies and cls == "habitable":
            place_window([x for x in ranked if x[1] != first and (west_ok or x[1] != "west")][:1])

    # ---------------------------------------------------------------- circulation, totals
    circ = []
    spine_w = zoning.get("spine", {}).get("width")
    for h in hubs:
        circ.append({"id": "C-" + h[2:], "kind": "corridor", "room_id": h,
                     "clear_width": g.mm(spine_w if spine_w else 0.0)})
    areas = g.plan_areas({"walls": walls, "rooms": rooms})
    for r in rooms:
        r["area_net_m2"] = areas["rooms"][r["id"]]["net"]
        r["area_gross_m2"] = areas["rooms"][r["id"]]["gross"]

    def wt(t):
        return {"thickness": thick[t], "provenance": res.lookup(f"construction.wall.{t}.thickness", bt).provenance()}

    assumptions = [{"id": f"A-{i:02d}", "text": t, "source": "fps plan", "status": "to_confirm"}
                   for i, t in enumerate(
                       ["All doors are single swing doors opening into the room they serve; change kind or hinge in CAD.",
                        *[n for n in notes if "mechanical" in n or "no external wall" in n]], 1)]
    plan = {
        "schema_version": SCHEMA_VERSION, "kind": "plan", "units": zoning["units"],
        "refs": refs or {"zoning": "zoning.json", "source_dxf": None, "programme": "programme.json", "site": "site.json"},
        "building_type": bt,
        "wall_types": {"external": wt("external"), "internal": wt("internal"), "partition": wt("partition"),
                       "virtual": {"thickness": 0.0, "provenance": {"key": "plan.wall.virtual", "pack": "floorplan-suite",
                                                                     "status": "benchmark"}}},
        "walls": walls,
        "rooms": [{k: r[k] for k in ("id", "room_type", "name", "programme_room", "zone_id", "polygon", "enclosed",
                                     "area_net_m2", "area_gross_m2")} for r in rooms],
        "doors": doors, "windows": windows, "circulation": circ,
        "totals": {k: areas[k] for k in ("net_m2", "gross_m2", "covered_m2", "net_to_gross")},
        "assumptions": assumptions,
    }
    lost = [r["id"] for r in rooms if r["id"] not in connected]
    if lost:
        notes.append(f"not reachable: {', '.join(lost)}")
    return plan, notes
