"""Stage 3: plan.json -> interior.json (+ interior.dxf, the furnished plan, through dxf_io).

Places every block the programme requires, room by room, from the type pack's block libraries:

- an item with no clearance behind it stands with its back on a wall; one that needs floor behind it
  (a dining table, a gondola, a counter with staff behind) stands free, its long side along the room;
- an item with ``attach`` in its block pack goes with its anchor: chairs around the table, nightstands
  beside the bed head, the coffee table in front of the sofa, the TV unit on the wall the sofa faces;
- the type pack's ``interior`` section draws items to where they belong: wet fixtures to the shafts,
  displays to the shop front, a counter facing the way customers come in;
- footprints never overlap each other, a door's swing or approach, a column or shaft, or another item's
  clearance zone, and stay inside the room's net floor; clearance zones stay on the floor of the room or of
  a room open to it (a kitchen aisle may run into the living room);
- a block missing from every library becomes a placeholder of its nominal size (the block pack's
  ``placeholders``, else the benchmark's square) plus a warning; an item that does not fit is left out
  with a warning (the required_blocks gate reports it).

With fix=True (the default) the interior gates' safe fixes are applied afterwards (gates.run with fix=True).
Sizes, clearances and placement rules come from packs; nothing here holds a dimension.
"""

from __future__ import annotations

import copy
import itertools
import math
from typing import Iterator

import shapely
from shapely.geometry import LineString, Polygon
from shapely.ops import unary_union

from . import geometry as g
from .packs import Resolver, load_blocks, load_pack

WINDOW_REACH = 0.05  # an item this close to the wall under a window stands in front of it (a test tolerance)
STEP = 0.05          # search step along a wall (m): a search resolution, not a design value
FREE_STEP = 0.1      # search step for a free-standing item (m): a search resolution
FIX_PASSES = 3       # rounds of gate fixes after placing
MAX_ORDERS = 60      # placings tried for a room that does not furnish at first (orders x picks)
PICKS = 12           # positions tried for the first item of each order
NO_CLEARANCE = {"front": 0.0, "back": 0.0, "left": 0.0, "right": 0.0}


def _rot(deg: float) -> int | float:
    r = round(deg % 360, 3)
    return int(r) if r == int(r) else r


def _mm2(p):
    """Positions are stored to the mm, so every check runs on the rounded point."""
    return (g.mm(p[0]), g.mm(p[1]))


def _local(ins, rot, x, y):
    c, s = math.cos(math.radians(rot)), math.sin(math.radians(rot))
    return _mm2((ins[0] + x * c - y * s, ins[1] + x * s + y * c))


def front_dir(rot: float) -> tuple[float, float]:
    """Unit vector a block's front (use side, local +Y) points to."""
    a = math.radians(rot)
    return (-math.sin(a), math.cos(a))


def clear_zone(insert, w, d, rot, cl) -> Polygon:
    """Clearance rectangle around a block (footprint included)."""
    c, s = math.cos(math.radians(rot)), math.sin(math.radians(rot))
    x0, x1 = -w / 2 - cl["left"], w / 2 + cl["right"]
    y0, y1 = -d / 2 - cl["back"], d / 2 + cl["front"]
    return Polygon([(insert[0] + x * c - y * s, insert[1] + x * s + y * c)
                    for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))])


def use_zone(insert, w, d, rot, cl, reach: float) -> Polygon:
    """Floor from which an item is used: its clearance zone less its footprint, or, with no clearance, a strip
    `reach` deep along its front."""
    fp = g.rect_footprint(insert, w, d, rot)
    z = clear_zone(insert, w, d, rot, cl).difference(fp)
    if z.area > 1e-6:
        return z
    return clear_zone(insert, w, d, rot, {"front": reach, "back": 0.0, "left": 0.0, "right": 0.0}).difference(fp)


def door_zones(plan: dict, room_id: str) -> list[Polygon]:
    """Floor a door needs in this room: its swing if it opens in, and its approach (width x width)."""
    walls = {w["id"]: w for w in plan["walls"]}
    out = []
    for d in plan["doors"]:
        w = walls[d["wall_id"]]
        if room_id not in (w["left"], w["right"]):
            continue
        if d["opens_into"] == room_id and d["kind"] in ("swing", "double_swing"):
            sym = g.door_symbol(d, w)
            for hinge, arc in zip(sym["hinges"], sym["arcs"]):
                out.append(Polygon([hinge, *arc]).buffer(0))
        out.append(g.door_approach(d, w, room_id))
    return out


def open_neighbours(plan: dict, room_id: str) -> list[str]:
    """Rooms joined to this one by a virtual wall (open plan)."""
    out = []
    for w in plan["walls"]:
        if w["type"] == "virtual" and room_id in (w["left"], w["right"]):
            other = w["right"] if w["left"] == room_id else w["left"]
            if other not in out and other != room_id:
                out.append(other)
    return out


class RoomFit:
    """Placement state for one room: its floor, what is fixed in it, and what has been placed."""

    def __init__(self, plan: dict, room: dict, *, open_nets=(), fixed=(), windows_clear: bool = True):
        net = g.room_net(plan, room)
        if net.geom_type != "Polygon":
            net = max(net.geoms, key=lambda p: p.area)
        self.room_id = room["id"]
        self.net = net
        self.inside = net.buffer(g.EPS)
        shapely.prepare(self.inside)
        self.floor = unary_union([net, *open_nets]).buffer(g.EPS)   # clearance zones may run into open rooms
        shapely.prepare(self.floor)
        zones = door_zones(plan, room["id"])
        self.open_to_circulation: list[LineString] = []
        self.openings: list[tuple[float, float]] = []            # door and open-edge midpoints: the ways in
        circ = {c["room_id"]: c["clear_width"] for c in plan.get("circulation", [])}
        walls = {w["id"]: w for w in plan["walls"]}
        for d in plan["doors"]:
            w = walls[d["wall_id"]]
            if room["id"] in (w["left"], w["right"]):
                self.openings.append(g.point_along(w["a"], w["b"], d["offset"]))
        for w in plan["walls"]:
            other = w["right"] if w["left"] == room["id"] else w["left"] if w["right"] == room["id"] else None
            if w["type"] != "virtual" or other is None:
                continue
            self.openings.append(((w["a"][0] + w["b"][0]) / 2, (w["a"][1] + w["b"][1]) / 2))
            if other in circ:
                self.open_to_circulation.append(LineString([w["a"], w["b"]]))
                L = g.wall_frame(w)[3]
                if L <= 2 * circ[other]:  # the corridor's mouth: keep the way in clear, like a door
                    zones.append(g.door_approach({"offset": L / 2, "width": L}, w, room["id"]))
        self.doors = unary_union(zones) if zones else Polygon()
        self.fixed = unary_union(list(fixed)) if fixed else Polygon()
        self.windows = []
        if windows_clear:
            self.windows = [(w["sill"], g.window_front(w, walls[w["wall_id"]], room["id"], WINDOW_REACH))
                            for w in plan["windows"] if w["room_id"] == room["id"]]
        self.keep_windows, self.height = True, 0.0
        self.feet: list[tuple[str, Polygon, Polygon, str | None]] = []  # (block, footprint, clear zone, group)
        self.near: list[tuple[Polygon, Polygon]] = []                  # items in open neighbours (footprint, zone)
        self.keep_clear = 0.0  # set from the planning module (pack value) by the Furnisher

    def fresh(self) -> "RoomFit":
        """The same empty room again (geometry shared, nothing placed)."""
        new = copy.copy(self)
        new.feet, new.near = [], []   # fresh lists: a copy must never add to the cached room's
        return new

    def faces_virtual(self, mid) -> bool:
        """An edge open to a circulation room: nothing may stand with its back to it."""
        return any(v.distance(g.point(mid)) < 0.02 for v in self.open_to_circulation)

    def covers_window(self, fp: Polygon, h: float) -> bool:
        return any(h > sill and fp.intersection(front).area > 1e-6 for sill, front in self.windows)

    def ok(self, fp: Polygon, cz: Polygon, group: str | None) -> bool:
        if self.keep_windows and self.covers_window(fp, self.height):
            return False
        if not self.inside.contains(fp) or not self.floor.contains(cz):
            return False
        if fp.intersection(self.doors).area > 1e-6 or fp.intersection(self.fixed).area > 1e-6:
            return False
        for _b, f2, c2, g2 in self.feet:
            if fp.intersection(f2).area > 1e-6:
                return False
            mates = group is not None and group == g2
            if not mates and (fp.intersection(c2).area > 1e-6 or cz.intersection(f2).area > 1e-6):
                return False
        for f2, c2 in self.near:
            if fp.intersection(c2).area > 1e-6 or cz.intersection(f2).area > 1e-6:
                return False
        return True

    def add(self, block, fp, cz, group):
        self.feet.append((block, fp, cz, group))

    def edges(self):
        ring = list(self.net.exterior.coords)
        if not self.net.exterior.is_ccw:
            ring = ring[::-1]
        for p, q in zip(ring, ring[1:]):
            L = math.dist(p, q)
            if L < 1e-6:
                continue
            u = ((q[0] - p[0]) / L, (q[1] - p[1]) / L)
            yield p, u, (-u[1], u[0]), L  # inward normal is the left normal of a CCW ring


# --------------------------------------------------------------------------- candidate positions


def wall_candidates(fit: RoomFit, w, d, cl, style: str, group=None, axis=None, score=None) -> list[tuple]:
    """Positions with the block's back on a wall, best first. style: corner | centre.

    score(insert, rotation, footprint) -> extra cost (a preference from the packs). Returns
    [(score, insert, rotation, footprint, clear zone)], at most one per wall and 0.3 m stretch.
    """
    found = {}
    for k, (p, u, n, L) in enumerate(fit.edges()):
        if L + 1e-9 < w or fit.faces_virtual((p[0] + u[0] * L / 2, p[1] + u[1] * L / 2)):
            continue
        if axis is not None and abs(n[0] * axis[0] + n[1] * axis[1]) < 0.9:
            continue  # a car stands along the way it drives in
        rot = math.degrees(math.atan2(n[1], n[0])) - 90
        steps = int((L - w) / STEP + 1e-9)
        for s0 in sorted({0.0, L - w, *[i * STEP for i in range(steps + 1)]}):
            s = s0 + w / 2
            ins = _mm2((p[0] + u[0] * s + n[0] * (d / 2 + 1e-3), p[1] + u[1] * s + n[1] * (d / 2 + 1e-3)))
            fp = g.rect_footprint(ins, w, d, rot)
            if not fit.inside.contains(fp):
                continue
            cz = clear_zone(ins, w, d, rot, cl)
            if not fit.ok(fp, cz, group):
                continue
            sc = min(s0, L - w - s0) if style == "corner" else abs(s - L / 2) - L
            if not fit.doors.is_empty:  # prefer keeping a module's width clear of door zones
                sc += 0.5 * max(0.0, fit.keep_clear - fp.distance(fit.doors))
            if score is not None:
                sc += score(ins, rot, fp)
            key = (k, int(s0 / 0.3))
            if key not in found or sc < found[key][0]:
                found[key] = (sc, ins, rot, fp, cz)
    return sorted(found.values(), key=lambda c: c[0])


def free_candidates(fit: RoomFit, w, d, cl, group=None, centre=None, rots=None, score=None,
                    limit: int = 1) -> list[tuple]:
    """Free-standing positions nearest to `centre` (default: the room's centroid), best first.

    rots: rotations to try (default: the long side along the room's long axis, both ways round).
    Grid points are tried outward from the centre; the search stops once no farther point can beat the best.
    """
    minx, miny, maxx, maxy = fit.net.bounds
    if rots is None:
        along = 0 if (maxx - minx) >= (maxy - miny) else 90
        rots = [along, along + 180] if w >= d else [along + 90, along + 270]
    c = centre or (fit.net.centroid.x, fit.net.centroid.y)
    nx, ny = int((maxx - minx) / FREE_STEP) + 1, int((maxy - miny) / FREE_STEP) + 1
    pts = sorted(((minx + i * FREE_STEP, miny + j * FREE_STEP) for i in range(nx + 1) for j in range(ny + 1)),
                 key=lambda q: math.dist(q, c))
    best: list[tuple] = []
    for q in pts:
        dist = math.dist(q, c)
        if len(best) >= limit and dist > best[-1][0]:
            break
        for rot in rots:
            ins = _mm2(q)
            fp = g.rect_footprint(ins, w, d, rot)
            if not fit.inside.contains(fp):
                continue
            cz = clear_zone(ins, w, d, rot, cl)
            if not fit.ok(fp, cz, group):
                continue
            sc = dist + (score(ins, rot, fp) if score is not None else 0.0)
            best.append((sc, ins, rot, fp, cz))
            best.sort(key=lambda b: b[0])
            del best[limit:]
    return best


def facing(rot: float, target_dir) -> float:
    """0 when the block's front points along target_dir, up to 2 when it points away."""
    f = front_dir(rot)
    return 1.0 - (f[0] * target_dir[0] + f[1] * target_dir[1])


# --------------------------------------------------------------------------- the furnisher


class Furnisher:
    """Packs and room geometry for placing blocks in one plan; used by build_interior and by the gates' fixes."""

    def __init__(self, plan: dict, programme: dict, site: dict | None = None, dirs=None):
        from . import zonecheck
        p = programme["packs"]
        self.plan, self.programme, self.site, self.dirs = plan, programme, site, dirs
        self.tp = load_pack("type", p["type"]["id"], dirs)
        self.res = Resolver(load_pack("code", p["code"]["id"], dirs), load_pack("benchmark", p["benchmark"]["id"], dirs),
                            self.tp)
        self.bt = programme["building_type"]
        self.blocks = load_blocks(self.tp.data["blocks"], dirs)
        self.placeholders: dict[str, dict] = {}
        for bid in self.tp.data["blocks"]:
            for name, ph in (load_pack("blocks", bid, dirs).data.get("placeholders") or {}).items():
                self.placeholders.setdefault(name, ph)
        mod = self.res.lookup("construction.module", self.bt)
        self.module = mod.value if mod else 0.0
        side = self.res.lookup("layout.placeholder_block.side", self.bt)
        self.ph_side = side.value if side else None
        self.rooms = {r["id"]: r for r in plan["rooms"]}
        self.room_types = self.tp.data["room_types"]
        self.rules = self.tp.data.get("interior") or {}
        self.fixed = zonecheck.unit_fixed(site)
        self.shafts = [g.polygon(s) for s in (site or {}).get("unit", {}).get("shafts", [])] \
            if site and site.get("envelope_type") == "unit" else []
        self.frontage_dirs: list[tuple[float, float]] = []   # unit direction of each road-facing wall
        self.frontage = self._frontage()
        self.drive = g.drive_axis(site) if site else None
        self._fits: dict[str, RoomFit] = {}
        self._nets: dict[str, Polygon] = {}

    # ---- packs

    def spec(self, block: str) -> dict | None:
        """Block spec, or a placeholder spec (nominal size, no clearance) for a block no library draws."""
        if block in self.blocks:
            return self.blocks[block][1]
        size = self.placeholder_size(block)
        if size is None:
            return None
        return {"w": size[0], "d": size[1], "h": 0.0, "clearance": dict(NO_CLEARANCE), "category": "placeholder"}

    def placeholder_size(self, block: str) -> tuple[float, float] | None:
        if block in self.placeholders:
            return self.placeholders[block]["w"], self.placeholders[block]["d"]
        return (self.ph_side, self.ph_side) if self.ph_side else None

    def library(self, block: str) -> str | None:
        return self.blocks[block][0].split("@")[0] if block in self.blocks else None

    def wants(self, rule: str, room_type: str, block: str) -> bool:
        """The type pack's interior rule (at_shaft, along_frontage, ...) asks for this block in this room type."""
        spec = self.blocks.get(block, (None, {}))[1]
        return spec.get("category") in (self.rules.get(rule) or {}).get(room_type, [])

    def windows_clear(self, room_type: str) -> bool:
        rt = self.room_types.get(room_type, {})
        return rt.get("windows_clear", not rt.get("sanitary", False))

    # ---- geometry

    def _frontage(self) -> list[LineString]:
        """Faces of the external walls that look onto a road edge."""
        if not self.site or self.site.get("envelope_type") == "unit":
            return []
        from .plan import edge_for, midpoint, outward
        out = []
        for w in self.plan["walls"]:
            if w["type"] == "external" and (edge_for(self.site, midpoint(w), outward(w)) or {}).get("kind") == "road":
                out.append(LineString([w["a"], w["b"]]).buffer(w["thickness"] / 2 + g.EPS, cap_style="flat"))
                self.frontage_dirs.append(tuple(g.wall_frame(w)[1]))
        return out

    def net(self, room_id: str) -> Polygon:
        if room_id not in self._nets:
            self._nets[room_id] = g.room_net(self.plan, self.rooms[room_id])
        return self._nets[room_id]

    def empty_fit(self, room_id: str) -> RoomFit:
        if room_id not in self._fits:
            room = self.rooms[room_id]
            opens = [self.net(o) for o in open_neighbours(self.plan, room_id) if o in self.rooms]
            fit = RoomFit(self.plan, room, open_nets=opens, fixed=self.fixed,
                          windows_clear=self.windows_clear(room["room_type"]))
            fit.keep_clear = self.module
            self._fits[room_id] = fit
        return self._fits[room_id].fresh()

    def fit_with(self, room_id: str, items: list[dict], skip=()) -> RoomFit:
        """The room with every item but `skip` placed (its own and those in open neighbours)."""
        fit = self.empty_fit(room_id)
        neighbours = set(open_neighbours(self.plan, room_id))
        for it in items:
            if it["id"] in skip:
                continue
            spec = self.spec(it["block"])
            cl = spec["clearance"] if spec else NO_CLEARANCE
            fp = g.rect_footprint(it["insert"], it["w"], it["d"], it["rotation_deg"])
            cz = clear_zone(it["insert"], it["w"], it["d"], it["rotation_deg"], cl)
            if it["room_id"] == room_id:
                fit.add(it["block"], fp, cz, self.group_of(it, items))
            elif it["room_id"] in neighbours:
                fit.near.append((fp, cz))
        return fit

    def group_of(self, it: dict, items: list[dict]) -> str | None:
        """Items placed together share a group, as the placer groups them: copies of one block in a room (two
        cars share the gap between them), and an anchor with the items attached to it."""
        spec = self.blocks.get(it["block"], (None, {}))[1]
        if it["block"] not in self.blocks:
            return None
        to = (spec.get("attach") or {}).get("to")
        if to is None:
            return f"{it['room_id']}:{it['block']}"
        anchors = [a for a in items if a["room_id"] == it["room_id"] and a["block"].startswith(to)]
        if not anchors:
            return None
        a = min(anchors, key=lambda a: math.dist(a["insert"], it["insert"]))
        return f"{a['room_id']}:{a['block']}"

    def prefer(self, room_type: str, block: str, w: float, d: float):
        """Extra cost for a position, from the type pack's interior rules (None: no preference)."""
        terms = []
        if self.shafts and self.wants("at_shaft", room_type, block):
            sh = unary_union(self.shafts)
            terms.append(lambda ins, rot, fp: 2.0 * fp.distance(sh))
        if self.frontage and self.wants("along_frontage", room_type, block):
            fr = unary_union(self.frontage)
            terms.append(lambda ins, rot, fp: 2.0 * fp.distance(fr))
        if not terms:
            return None
        return lambda ins, rot, fp: sum(t(ins, rot, fp) for t in terms)

    def way_in(self, fit: RoomFit, ins) -> tuple[float, float] | None:
        """Unit vector from a point to the room's nearest way in (door or open edge)."""
        if not fit.openings:
            return None
        o = min(fit.openings, key=lambda q: math.dist(q, ins))
        L = math.dist(o, ins)
        return ((o[0] - ins[0]) / L, (o[1] - ins[1]) / L) if L > 1e-9 else None

    def stands_free(self, room_type: str, block: str, spec: dict) -> bool:
        return spec["clearance"]["back"] > 0 or self.wants("staff_behind", room_type, block)

    def positions(self, room_type: str, block: str, fit: RoomFit, group=None, limit: int = 12,
                  centre=None, turn: bool = False) -> list[tuple]:
        """Positions for one block alone in `fit`, best first: [(score, insert, rotation, footprint, zone)].
        turn: a free-standing item may stand at any right angle, not only along the room's long axis."""
        spec = self.spec(block)
        if spec is None:
            return []
        w, d, cl = spec["w"], spec["d"], spec["clearance"]
        fit.height = spec["h"]
        pref = self.prefer(room_type, block, w, d)
        if self.stands_free(room_type, block, spec):
            score = pref
            if self.wants("staff_behind", room_type, block):   # front to the customers' way in
                def score(ins, rot, fp, pref=pref):
                    v = self.way_in(fit, ins)
                    return (3.0 * facing(rot, v) if v else 0.0) + (pref(ins, rot, fp) if pref else 0.0)
                rots = [0, 90, 180, 270]
            else:
                rots = [0, 90, 180, 270] if turn else None
            return free_candidates(fit, w, d, cl, group, centre=centre, rots=rots, score=score, limit=limit)
        style = "centre" if spec.get("category") in ("bed", "seating") else "corner"
        axis = self.drive if spec.get("category") == "vehicle" else None
        return wall_candidates(fit, w, d, cl, style, group, axis, pref)[:limit]

    # ---- one room

    def furnish(self, room: dict, want: list[str], order: list[str] | None = None, pick: int = 0,
                keep_windows: bool = True, near=(), turn: bool = False) -> tuple[list[dict], list[dict]]:
        """Place one room's blocks. order: anchors in this order (default: largest first); pick: which of the
        first anchor's positions to take. Returns (items, warnings); item ids are left empty."""
        items: list[dict] = []
        warnings: list[dict] = []
        fit = self.empty_fit(room["id"])
        fit.near = list(near)
        fit.keep_windows = keep_windows
        rt = room["room_type"]

        def put(block, ins, rot, w, d, fp, cz, group, placeholder=False):
            fit.add(block, fp, cz, group)
            items.append({"id": "", "room_id": room["id"], "block": block, "library": self.library(block),
                          "insert": [g.mm(ins[0]), g.mm(ins[1])], "rotation_deg": _rot(rot), "w": w, "d": d,
                          "placeholder": placeholder})

        def unplaced(b, why="does not fit in {name} with its clearances"):
            warnings.append({"code": "UNPLACED", "ref": room["id"], "message": f"{b} " + why.format(name=room["name"])})

        known = [b for b in want if b in self.blocks]
        missing = [b for b in want if b not in self.blocks]
        attach = {b: self.blocks[b][1].get("attach") for b in known}
        anchors = [b for b in known if not attach[b]]
        if order:
            anchors = sorted(anchors, key=lambda b: order.index(b) if b in order else len(order))
        else:
            anchors.sort(key=lambda b: -self.blocks[b][1]["w"] * self.blocks[b][1]["d"])
        placed: dict[str, list[tuple]] = {}   # anchor block -> [(insert, rot, w, d, group, spec)]
        seats = {}   # anchor block -> (chair spec, number) for the chairs that go around it
        for b in known:
            a = attach[b]
            if a and a["at"] == "around":
                for anc in anchors:
                    if anc.startswith(a["to"]):
                        seats[anc] = (self.blocks[b][1], seats.get(anc, (None, 0))[1] + 1)

        def seats_fit(anc, spec, cand, group) -> bool:
            """Every chair of this table fits round it at this position."""
            if anc not in seats:
                return True
            chair, n = seats[anc]
            trial = copy.copy(fit)
            trial.feet = list(fit.feet) + [(anc, cand[3], cand[4], group)]
            trial.height = chair["h"]
            for cins, crot in around((cand[1], cand[2], spec["w"], spec["d"], group, spec), chair, n):
                fp = g.rect_footprint(cins, chair["w"], chair["d"], crot)
                cz = clear_zone(cins, chair["w"], chair["d"], crot, chair["clearance"])
                if not trial.ok(fp, cz, group):
                    return False
                trial.feet.append(("chair", fp, cz, group))
            return True

        for i, b in enumerate(anchors):
            spec = self.blocks[b][1]
            group = f"{room['id']}:{b}"   # copies of one block share a group: two cars share the gap between them
            k = pick if i == 0 else 0
            cands = self.positions(rt, b, fit, group, limit=(k + 1) * (8 if b in seats else 1), turn=turn)
            cands = [c for c in cands if seats_fit(b, spec, c, group)] if b in seats else cands
            if len(cands) <= k:
                if b in seats:   # no spot seats everyone: the table alone, its chairs as they fit
                    cands = self.positions(rt, b, fit, group, limit=k + 1, turn=turn)
                if len(cands) <= k:
                    unplaced(b)
                    continue
            _s, ins, rot, fp, cz = cands[k]
            fit.height = spec["h"]
            put(b, ins, rot, spec["w"], spec["d"], fp, cz, group)
            placed.setdefault(b, []).append((ins, rot, spec["w"], spec["d"], group, spec))

        def anchor_for(to):
            hits = [v for b, vs in placed.items() if b.startswith(to) for v in vs]
            return hits[0] if hits else None

        deps = [b for b in known if attach[b]]
        # chairs around their table
        for to in dict.fromkeys(attach[b]["to"] for b in deps if attach[b]["at"] == "around"):
            chairs = [b for b in deps if attach[b]["at"] == "around" and attach[b]["to"] == to]
            a = anchor_for(to)
            if a is None:
                for b in chairs:
                    unplaced(b, f"has no {to} to stand at in {{name}}")
                continue
            for (cins, crot), b in zip(around(a, self.blocks[chairs[0]][1], len(chairs)), chairs):
                spec = self.blocks[b][1]
                fit.height = spec["h"]
                fp = g.rect_footprint(cins, spec["w"], spec["d"], crot)
                cz = clear_zone(cins, spec["w"], spec["d"], crot, spec["clearance"])
                if fit.ok(fp, cz, a[4]):
                    put(b, cins, crot, spec["w"], spec["d"], fp, cz, a[4])
                else:
                    unplaced(b, f"does not fit at the {to} in {{name}}")
        used_sides: set = set()
        for b in deps:
            at = attach[b]["at"]
            if at == "around":
                continue
            spec = self.blocks[b][1]
            w, d, cl = spec["w"], spec["d"], spec["clearance"]
            fit.height = spec["h"]
            a = anchor_for(attach[b]["to"])
            best = None
            if a is not None:
                ains, arot, aw, ad, agroup, aspec = a
                if at == "beside_head":
                    for sx in (-1, 1):
                        if (agroup, sx) in used_sides:
                            continue
                        ins = _local(ains, arot, sx * (aw / 2 + w / 2 + 1e-3), -ad / 2 + d / 2)
                        fp, cz = g.rect_footprint(ins, w, d, arot), clear_zone(ins, w, d, arot, cl)
                        if fit.ok(fp, cz, agroup):
                            best, used_sides_key = (0, ins, arot, fp, cz), (agroup, sx)
                            used_sides.add(used_sides_key)
                            break
                elif at == "front":
                    gap = aspec["clearance"]["front"]
                    ins = _local(ains, arot, 0, ad / 2 + gap + d / 2)
                    fp, cz = g.rect_footprint(ins, w, d, arot), clear_zone(ins, w, d, arot, cl)
                    if fit.ok(fp, cz, agroup):
                        best = (0, ins, arot, fp, cz)
                    else:   # free-standing, as near to that spot as it goes
                        c = free_candidates(fit, w, d, cl, agroup, centre=ins, rots=[arot, arot + 180])
                        best = c[0] if c else None
                elif at == "facing":
                    f = front_dir(arot)
                    axis_pt = ains

                    def towards(ins, rot, fp, f=f, axis_pt=axis_pt):
                        lateral = abs((ins[0] - axis_pt[0]) * f[1] - (ins[1] - axis_pt[1]) * f[0])
                        return 4.0 * facing(rot, (-f[0], -f[1])) + lateral

                    c = wall_candidates(fit, w, d, cl, "centre", agroup, None, towards)
                    best = c[0] if c else None
                group = agroup
            if best is None:   # no anchor, or no room by it: on a wall of its own
                group = None
                c = wall_candidates(fit, w, d, cl, "centre" if at == "facing" else "corner")
                best = c[0] if c else None
            if best is None:
                unplaced(b)
                continue
            _s, ins, rot, fp, cz = best
            put(b, ins, rot, w, d, fp, cz, group)

        fit.height = 0.0
        for b in missing:
            size = self.placeholder_size(b)
            if size is None:
                warnings.append({"code": "BLOCK_MISSING", "ref": room["id"],
                                 "message": f"Block {b!r} is not in any library and no placeholder size is set"})
                continue
            w, d = size
            c = wall_candidates(fit, w, d, NO_CLEARANCE, "corner") or free_candidates(fit, w, d, NO_CLEARANCE)
            src = "its nominal size" if b in self.placeholders else "the benchmark's placeholder size"
            if not c:
                warnings.append({"code": "BLOCK_MISSING", "ref": room["id"],
                                 "message": f"Block {b!r} is not in any library, and its {w:g} x {d:g} m placeholder does not fit"})
                unplaced(b, "(placeholder) does not fit in {name}")
                continue
            _s, ins, rot, fp, cz = c[0]
            put(b, ins, rot, w, d, fp, cz, None, placeholder=True)
            warnings.append({"code": "BLOCK_MISSING", "ref": room["id"],
                             "message": f"Block {b!r} is not in any library; placed a {w:g} x {d:g} m placeholder ({src})."})
        return items, warnings

    def furnish_best(self, room: dict, want: list[str], cover_windows: bool = True, near=()) -> tuple[list[dict], list[dict]]:
        """Furnish a room, trying other orders and positions while items are left out; then, if allowed and
        still short, letting items stand in front of windows (the window_cover gate reports it)."""
        def short(res) -> int:
            return sum(w["code"] == "UNPLACED" for w in res[1])

        def attempt(keep: bool):
            best = self.furnish(room, want, None, 0, keep, near)
            if not short(best):
                return best
            anchors = list(dict.fromkeys(b for b in want if b in self.blocks and not self.blocks[b][1].get("attach")))
            tries = 0
            failing = [b for b in anchors if any(w["code"] == "UNPLACED" and w["message"].startswith(b) for w in best[1])]
            orders = [[f] + [a for a in anchors if a != f] for f in failing]
            if len(anchors) <= 4:
                orders += [list(p) for p in itertools.permutations(anchors) if list(p) not in orders]
            else:   # each anchor first once, so the one in the way can move
                orders += [[a] + [x for x in anchors if x != a] for a in anchors if a not in failing]
            for order in orders:
                for pick in range(PICKS):
                    tries += 1
                    alt = self.furnish(room, want, order, pick, keep, near)
                    if short(alt) < short(best):
                        best = alt
                    if not short(best) or tries >= MAX_ORDERS:
                        return best
            return best

        best = attempt(True)
        if short(best) and cover_windows:
            alt = attempt(False)
            best = alt if short(alt) < short(best) else best
        return best

    def layouts(self, room: dict, want: list[str], near=(), budget: int = MAX_ORDERS) -> Iterator[list[dict]]:
        """Other complete layouts of a room (every required item placed, windows kept clear), for a fix to choose
        from: each anchor first in turn, at its first PICKS positions, standing free items also turned."""
        anchors = list(dict.fromkeys(b for b in want if b in self.blocks and not self.blocks[b][1].get("attach")))
        orders = [list(p) for p in itertools.permutations(anchors)] if len(anchors) <= 3 else \
            [[a] + [x for x in anchors if x != a] for a in anchors]
        seen, tries = set(), 0
        for pick in range(budget):   # a room with few anchors goes deeper into each one's positions
            for turn in (False, True):
                for order in orders:
                    tries += 1
                    if tries > budget:
                        return
                    items, warn = self.furnish(room, want, order, pick, True, near, turn)
                    if any(w["code"] == "UNPLACED" for w in warn):
                        continue
                    key = tuple(sorted((it["block"], *it["insert"], it["rotation_deg"]) for it in items))
                    if key not in seen:
                        seen.add(key)
                        yield items

    def near_items(self, room_id: str, items: list[dict]) -> list[tuple[Polygon, Polygon]]:
        out = []
        neighbours = set(open_neighbours(self.plan, room_id))
        for it in items:
            if it["room_id"] in neighbours:
                spec = self.spec(it["block"])
                cl = spec["clearance"] if spec else NO_CLEARANCE
                out.append((g.rect_footprint(it["insert"], it["w"], it["d"], it["rotation_deg"]),
                            clear_zone(it["insert"], it["w"], it["d"], it["rotation_deg"], cl)))
        return out


def around(anchor, chair: dict, n: int) -> list[tuple[tuple[float, float], float]]:
    """Chair positions along the two long sides of a table, evenly spaced and facing it."""
    ins, rot, tw, td, _group, _spec = anchor
    cd = chair["d"]
    k1 = math.ceil(n / 2)
    spots = []
    for side, k in ((1, k1), (-1, n - k1)):
        for i in range(k):
            x = -tw / 2 + tw * (i + 0.5) / k
            y = side * (td / 2 + cd / 2 + 1e-3)
            spots.append((_local(ins, rot, x, y), _rot(rot + (180 if side > 0 else 0))))
    return spots


def build_interior(plan: dict, programme: dict, *, dirs=None, refs: dict | None = None,
                   site: dict | None = None, cover_windows: bool = True, fix: bool = True) -> tuple[dict, list[str]]:
    """Furnish a plan. Items taller than a sill stay clear of that window; if a room cannot be furnished that
    way, a window may be covered (the window_cover gate reports it) unless cover_windows is False.
    With fix=True the interior gates' safe fixes are applied afterwards; zoning's trial interiors use False."""
    from . import SCHEMA_VERSION

    fu = Furnisher(plan, programme, site, dirs)
    prog_rooms = {r["id"]: r for r in programme["rooms"]}
    items: list[dict] = []
    warnings: list[dict] = []
    # rooms with the most to place go first, so a room open to them works round what they need
    rooms = [r for r in plan["rooms"] if (prog_rooms.get(r.get("programme_room") or "") or {}).get("required_blocks")]
    for room in rooms:
        want = [b for b, n in prog_rooms[room["programme_room"]]["required_blocks"].items() for _ in range(n)]
        got, warn = fu.furnish_best(room, want, cover_windows, fu.near_items(room["id"], items))
        for it in got:
            it["id"] = f"F-{len(items) + 1:03d}"
            items.append(it)
        warnings += warn

    libs = [{"id": b, "version": load_pack("blocks", b, dirs).version} for b in fu.tp.data["blocks"]]
    interior = {
        "schema_version": SCHEMA_VERSION, "kind": "interior", "units": plan["units"],
        "refs": refs or {"plan": "plan.json"},
        "block_libraries": libs, "items": items, "door_changes": [], "warnings": warnings,
    }
    notes: list[str] = []
    return auto_fix(interior, notes, plan, programme, site, dirs) if fix else (interior, notes)


def auto_fix(interior: dict, notes: list[str], plan: dict, programme: dict, site: dict | None, dirs=None):
    """Apply the interior gates' fixes and say what changed."""
    from .gates import run
    context = {"plan": plan, "programme": programme} | ({"site": site} if site else {})
    for _ in range(FIX_PASSES):
        report = run(interior, context=context, fix=True, dirs=dirs)
        if not report.changed:
            break
        interior = report.doc  # type: ignore[attr-defined]
        notes = notes + [f"auto-fix {f.gate}: {f.message}" for f in report.findings if f.outcome == "fixed"]
    return interior, notes


def item_iter(interior: dict, room_id: str) -> Iterator[dict]:
    return (it for it in interior["items"] if it["room_id"] == room_id)
