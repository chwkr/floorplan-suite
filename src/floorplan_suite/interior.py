"""Stage 3: plan.json -> interior.json (+ interior.dxf, the furnished plan, through dxf_io).

Places every block the programme requires, room by room, from the type pack's block
libraries. Thin-slice logic:

- the largest items go first, back against a wall, facing into the room;
- a few fixed groups: chairs around the dining table, nightstands at the bed head,
  a coffee table in front of the sofa and the TV unit facing it;
- footprints never overlap each other, door swings or another item's clearance zone,
  and stay inside the room's net floor; clearance zones stay inside the room too;
- a block missing from every library becomes a placeholder plus a warning;
  a block that does not fit is left out with a warning (the gate reports it).

Sizes and clearances come from the block libraries; nothing here holds a dimension.
"""

from __future__ import annotations

import copy
import math

import shapely
from shapely.geometry import LineString, Polygon
from shapely.ops import unary_union

from . import geometry as g
from .packs import Resolver, load_blocks, load_pack

WINDOW_REACH = 0.05  # an item this close to the wall under a window stands in front of it (a test tolerance)
STEP = 0.05          # search step along a wall (m): a search resolution, not a design value
GROUPS = {           # anchor block -> how dependants attach to it
    "dining_chair": "dining_table",
    "nightstand": "bed",
    "coffee_table": "sofa",
    "tv_unit": "sofa",
}


def _rot(deg: float) -> int | float:
    r = round(deg % 360, 3)
    return int(r) if r == int(r) else r


def _clear_zone(insert, w, d, rot, cl) -> Polygon:
    """Clearance rectangle around a block (footprint included)."""
    c, s = math.cos(math.radians(rot)), math.sin(math.radians(rot))
    x0, x1 = -w / 2 - cl["left"], w / 2 + cl["right"]
    y0, y1 = -d / 2 - cl["back"], d / 2 + cl["front"]
    return Polygon([(insert[0] + x * c - y * s, insert[1] + x * s + y * c)
                    for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))])


def _door_zones(plan: dict, room_id: str) -> list[Polygon]:
    """Floor a door needs in this room: its swing if it opens in, else its approach (width x width)."""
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
        a, u, n, _ = g.wall_frame(w)
        side = g.opening_side(w, room_id)
        c = (a[0] + u[0] * d["offset"], a[1] + u[1] * d["offset"])
        hw, depth = d["width"] / 2, d["width"]
        nn = (n[0] * side, n[1] * side)
        out.append(Polygon([(c[0] - u[0] * hw, c[1] - u[1] * hw), (c[0] + u[0] * hw, c[1] + u[1] * hw),
                            (c[0] + u[0] * hw + nn[0] * depth, c[1] + u[1] * hw + nn[1] * depth),
                            (c[0] - u[0] * hw + nn[0] * depth, c[1] - u[1] * hw + nn[1] * depth)]))
    return out


class RoomFit:
    """Placement state for one room."""

    def __init__(self, plan: dict, room: dict):
        net = g.room_net(plan, room)
        if net.geom_type != "Polygon":
            net = max(net.geoms, key=lambda p: p.area)
        self.net = net
        self.inside = net.buffer(g.EPS)
        shapely.prepare(self.inside)
        self.doors = unary_union(_door_zones(plan, room["id"])) if plan["doors"] else Polygon()
        self.feet: list[tuple[str, Polygon, Polygon, str | None]] = []  # (block, footprint, clear zone, group)
        # (sill, floor in front) of every window; sanitary rooms are left out (a shower under a high louvre is normal)
        walls_ = {w["id"]: w for w in plan["walls"]}
        self.windows = [(w["sill"], g.window_front(w, walls_[w["wall_id"]], room["id"], WINDOW_REACH))
                        for w in plan["windows"] if w["room_id"] == room["id"]]
        self.keep_windows, self.height = True, 0.0
        self.open_to_circulation = []
        mouths = []
        circ = {c["room_id"]: c["clear_width"] for c in plan.get("circulation", [])}
        for w in plan["walls"]:
            other = w["right"] if w["left"] == room["id"] else w["left"] if w["right"] == room["id"] else None
            if w["type"] == "virtual" and other in circ:
                self.open_to_circulation.append(LineString([w["a"], w["b"]]))
                L = g.wall_frame(w)[3]
                if L <= 2 * circ[other]:  # the corridor's mouth: keep the way in clear, like a door
                    mouths.append(g.door_approach({"offset": L / 2, "width": L}, w, room["id"]))
        if mouths:
            self.doors = unary_union([self.doors, *mouths])
        self.keep_clear = 0.0  # set from the planning module (pack value) by build_interior

    def fresh(self) -> "RoomFit":
        """The same empty room again (geometry shared, nothing placed)."""
        new = copy.copy(self)
        new.feet = []
        return new

    def faces_virtual(self, mid) -> bool:
        """An edge open to a circulation room: nothing may stand with its back to it."""
        return any(v.distance(g.point(mid)) < 0.02 for v in self.open_to_circulation)

    def covers_window(self, fp: Polygon, h: float) -> bool:
        return any(h > sill and fp.intersection(front).area > 1e-6 for sill, front in self.windows)

    def ok(self, fp: Polygon, cz: Polygon, group: str | None) -> bool:
        if self.keep_windows and self.covers_window(fp, self.height):
            return False
        if not self.inside.contains(fp) or not self.inside.contains(cz):
            return False
        if fp.intersection(self.doors).area > 1e-6:
            return False
        for _b, f2, c2, g2 in self.feet:
            if fp.intersection(f2).area > 1e-6:
                return False
            mates = group is not None and group == g2
            if not mates and (fp.intersection(c2).area > 1e-6 or cz.intersection(f2).area > 1e-6):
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


def _wall_candidates(fit: RoomFit, w, d, cl, style: str, group=None, axis=None) -> list[tuple]:
    """Positions with the block's back on a wall, best first. style: corner | centre.

    Returns [(score, insert, rotation, footprint, clear zone)], at most one per wall and 0.3 m stretch.
    """
    found = {}
    for k, (p, u, n, L) in enumerate(fit.edges()):
        if L + 1e-9 < w or fit.faces_virtual((p[0] + u[0] * L / 2, p[1] + u[1] * L / 2)):
            continue
        if axis is not None and abs(n[0] * axis[0] + n[1] * axis[1]) < 0.9:
            continue  # a car stands along the way it drives in
        rot = math.degrees(math.atan2(n[1], n[0])) - 90
        steps = int((L - w) / STEP + 1e-9)
        cands = sorted({0.0, L - w, *[i * STEP for i in range(steps + 1)]})
        for s0 in cands:
            s = s0 + w / 2
            ins = _mm2((p[0] + u[0] * s + n[0] * (d / 2 + 1e-3), p[1] + u[1] * s + n[1] * (d / 2 + 1e-3)))
            fp = g.rect_footprint(ins, w, d, rot)
            if not fit.inside.contains(fp):
                continue
            cz = _clear_zone(ins, w, d, rot, cl)
            if not fit.ok(fp, cz, group):
                continue
            if style == "corner":
                score = min(s0, L - w - s0)
            else:
                score = abs(s - L / 2) - L
            if not fit.doors.is_empty:  # prefer keeping a module's width clear of door zones
                score += 0.5 * max(0.0, fit.keep_clear - fp.distance(fit.doors))
            key = (k, int(s0 / 0.3))
            if key not in found or score < found[key][0]:
                found[key] = (score, ins, rot, fp, cz)
    return sorted(found.values(), key=lambda c: c[0])


def _against_wall(fit: RoomFit, w, d, cl, style: str, group=None, pick: int = 0, axis=None):
    cands = _wall_candidates(fit, w, d, cl, style, group, axis)
    return cands[pick] if len(cands) > pick else None


def _free_standing(fit: RoomFit, w, d, cl, group=None):
    """Free-standing block (a dining table): long side along the room's long axis, as central as possible."""
    minx, miny, maxx, maxy = fit.net.bounds
    rot = 0 if (maxx - minx) >= (maxy - miny) else 90
    c = fit.net.centroid
    best = None
    for dx in [i * STEP for i in range(-20, 21)]:
        for dy in [i * STEP for i in range(-20, 21)]:
            ins = _mm2((c.x + dx, c.y + dy))
            fp = g.rect_footprint(ins, w, d, rot)
            if not fit.inside.contains(fp):
                continue
            cz = _clear_zone(ins, w, d, rot, cl)
            if not fit.ok(fp, cz, group):
                continue
            score = math.hypot(dx, dy)
            if best is None or score < best[0]:
                best = (score, ins, rot, fp, cz)
    return best


def _local(ins, rot, x, y):
    c, s = math.cos(math.radians(rot)), math.sin(math.radians(rot))
    return _mm2((ins[0] + x * c - y * s, ins[1] + x * s + y * c))


def _mm2(p):
    """Positions are stored to the mm, so every check runs on the rounded point."""
    return (g.mm(p[0]), g.mm(p[1]))


def build_interior(plan: dict, programme: dict, *, dirs=None, refs: dict | None = None,
                   site: dict | None = None, cover_windows: bool = True) -> tuple[dict, list[str]]:
    """Furnish a plan. Items taller than a sill stay clear of that window; if a room cannot be furnished that
    way, a window may be covered (the window_cover gate reports it) unless cover_windows is False."""
    from . import SCHEMA_VERSION

    p = programme["packs"]
    tp = load_pack("type", p["type"]["id"], dirs)
    res = Resolver(load_pack("code", p["code"]["id"], dirs), load_pack("benchmark", p["benchmark"]["id"], dirs), tp)
    bt = programme["building_type"]
    blocks = load_blocks(tp.data["blocks"], dirs)
    mod_rule = res.lookup("construction.module", bt)
    module = mod_rule.value if mod_rule else 0.0
    ph_rule = res.lookup("layout.placeholder_block.side", bt)
    ph_side = ph_rule.value if ph_rule else None
    prog_rooms = {r["id"]: r for r in programme["rooms"]}
    drive = g.drive_axis(site) if site else None
    items: list[dict] = []
    warnings: list[dict] = []
    notes: list[str] = []

    def place(room_id, block, lib, ins, rot, w, d, placeholder=False):
        items.append({"id": "", "room_id": room_id, "block": block, "library": lib,
                      "insert": [g.mm(ins[0]), g.mm(ins[1])], "rotation_deg": _rot(rot), "w": w, "d": d,
                      "placeholder": placeholder})

    fits: dict[str, RoomFit] = {}   # the empty rooms, measured once

    def furnish(room, pr, order_first: str | None, pick: int = 0, keep_windows: bool = True):
        """Place one room; returns (items, warnings).

        order_first: block placed before the others, at its `pick`-th best wall position.
        """
        nonlocal items, warnings
        saved_items, saved_warn = items, warnings
        items, warnings = [], []
        try:
            _furnish(room, pr, order_first, pick, keep_windows)
            return items, warnings
        finally:
            items, warnings = saved_items, saved_warn

    def _furnish(room, pr, order_first, pick, keep_windows):
        if room["id"] not in fits:
            fits[room["id"]] = RoomFit(plan, room)
        fit = fits[room["id"]].fresh()
        if tp.data["room_types"].get(room["room_type"], {}).get("sanitary"):
            fit.windows = []
        fit.keep_windows = keep_windows
        fit.keep_clear = module
        want = []
        for blk, n in pr["required_blocks"].items():
            want += [blk] * n
        known = [b for b in want if b in blocks]
        missing = [b for b in want if b not in blocks]

        def cat(b):
            return blocks[b][1]["category"]

        def role(b):
            return next((v for k, v in GROUPS.items() if b.startswith(k)), None)

        anchors = sorted([b for b in known if role(b) is None],
                         key=lambda b: (b != order_first, -blocks[b][1]["w"] * blocks[b][1]["d"]))
        deps = [b for b in known if role(b) is not None]
        anchor_at: dict[str, tuple] = {}   # category / block prefix -> (ins, rot, w, d, group)
        for b in anchors:
            lib, spec = blocks[b]
            w, d, cl = spec["w"], spec["d"], spec["clearance"]
            group = f"{room['id']}:{b}"
            fit.height = spec["h"]
            if b.startswith("dining_table"):
                best = _free_standing(fit, w, d, cl, group)
            else:
                style = "centre" if cat(b) in ("bed", "seating") else "corner"
                best = _against_wall(fit, w, d, cl, style, group, pick if b == order_first else 0,
                                     drive if cat(b) == "vehicle" else None)
            if best is None:
                warnings.append({"code": "UNPLACED", "ref": room["id"],
                                 "message": f"{b} does not fit in {room['name']} with its clearances"})
                continue
            _s, ins, rot, fp, cz = best
            fit.add(b, fp, cz, group)
            place(room["id"], b, lib.split("@")[0], ins, rot, w, d)
            key = "bed" if cat(b) == "bed" else b.split("_")[0] if b.startswith(("sofa", "dining_table")) else b
            if b.startswith("dining_table"):
                key = "dining_table"
            anchor_at.setdefault(key, (ins, rot, w, d, group, spec))

        # dependants
        chairs = [b for b in deps if b.startswith("dining_chair")]
        others = [b for b in deps if not b.startswith("dining_chair")]
        if chairs:
            if "dining_table" not in anchor_at:
                for b in chairs:
                    warnings.append({"code": "UNPLACED", "ref": room["id"], "message": f"{b}: no dining table to sit at"})
            else:
                ins, rot, tw, td, group, _spec = anchor_at["dining_table"]
                lib, spec = blocks[chairs[0]]
                fit.height = spec["h"]
                cw, cd, ccl = spec["w"], spec["d"], spec["clearance"]
                n = len(chairs)
                k1 = math.ceil(n / 2)
                spots = []
                for side, k in ((1, k1), (-1, n - k1)):
                    for i in range(k):
                        x = -tw / 2 + tw * (i + 0.5) / k
                        y = side * (td / 2 + cd / 2 + 1e-3)
                        spots.append((_local(ins, rot, x, y), rot + (180 if side > 0 else 0)))
                for (cins, crot), b in zip(spots, chairs):
                    fp = g.rect_footprint(cins, cw, cd, crot)
                    cz = _clear_zone(cins, cw, cd, crot, ccl)
                    if fit.ok(fp, cz, group):
                        fit.add(b, fp, cz, group)
                        place(room["id"], b, lib.split("@")[0], cins, crot, cw, cd)
                    else:
                        warnings.append({"code": "UNPLACED", "ref": room["id"],
                                         "message": f"{b} does not fit at the dining table in {room['name']}"})
        side_used = {}
        for b in others:
            lib, spec = blocks[b]
            fit.height = spec["h"]
            w, d, cl = spec["w"], spec["d"], spec["clearance"]
            r = role(b)
            cand = []
            if r == "bed" and "bed" in anchor_at:
                ins, rot, bw, bd, group, _ = anchor_at["bed"]
                for sx in (-1, 1):
                    if side_used.get(("bed", sx)):
                        continue
                    cand.append((_local(ins, rot, sx * (bw / 2 + w / 2 + 1e-3), -bd / 2 + d / 2), rot, group, ("bed", sx)))
            elif r == "sofa" and "sofa" in anchor_at:
                ins, rot, sw, sd, group, sspec = anchor_at["sofa"]
                if b.startswith("coffee_table"):
                    gap = sspec["clearance"]["front"]
                    cand.append((_local(ins, rot, 0, sd / 2 + gap + d / 2), rot, group, None))
            for cins, crot, group, tag in cand:
                fp = g.rect_footprint(cins, w, d, crot)
                cz = _clear_zone(cins, w, d, crot, cl)
                if fit.ok(fp, cz, group):
                    fit.add(b, fp, cz, group)
                    place(room["id"], b, lib.split("@")[0], cins, crot, w, d)
                    if tag:
                        side_used[tag] = True
                    break
            else:
                # the TV unit (or a dependant whose anchor is missing) goes on a wall
                best = _against_wall(fit, w, d, cl, "centre" if b.startswith("tv_unit") else "corner")
                if best is None:
                    warnings.append({"code": "UNPLACED", "ref": room["id"],
                                     "message": f"{b} does not fit in {room['name']} with its clearances"})
                    continue
                _s, ins, rot, fp, cz = best
                fit.add(b, fp, cz, None)
                place(room["id"], b, lib.split("@")[0], ins, rot, w, d)

        fit.height = 0.0
        for b in missing:
            if ph_side is None:
                warnings.append({"code": "BLOCK_MISSING", "ref": room["id"],
                                 "message": f"Block {b!r} is not in any library and no placeholder size is set"})
                continue
            best = _against_wall(fit, ph_side, ph_side, {"front": 0, "back": 0, "left": 0, "right": 0}, "corner")
            if best is None:
                warnings.append({"code": "UNPLACED", "ref": room["id"], "message": f"placeholder for {b} does not fit"})
                continue
            _s, ins, rot, fp, cz = best
            fit.add(b, fp, cz, None)
            place(room["id"], b, None, ins, rot, ph_side, ph_side, placeholder=True)
            warnings.append({"code": "BLOCK_MISSING", "ref": room["id"],
                             "message": f"Block {b!r} is not in any library; placed a {ph_side:g} x {ph_side:g} m placeholder."})


    all_items: list[dict] = []
    all_warn: list[dict] = []
    for room in plan["rooms"]:
        pr = prog_rooms.get(room.get("programme_room") or "")
        if not pr or not pr["required_blocks"]:
            continue
        def short(result) -> int:
            return sum(w["code"] == "UNPLACED" for w in result[1])

        def attempt(keep: bool):
            best = furnish(room, pr, None, 0, keep)
            tried = set()
            while short(best):
                fails = [b for b in pr["required_blocks"] if any(w["code"] == "UNPLACED" and w["message"].startswith(b)
                                                                  for w in best[1]) and b not in tried]
                if not fails:
                    break
                tried.add(fails[0])
                for pick in range(12):
                    alt = furnish(room, pr, fails[0], pick, keep)
                    if short(alt) < short(best):
                        best = alt
                    if not short(best):
                        break
            return best

        best = attempt(True)
        if short(best) and cover_windows:  # fitting the furniture matters more: the gate says which window it covers
            alt = attempt(False)
            best = alt if short(alt) < short(best) else best
        for it in best[0]:
            it["id"] = f"F-{len(all_items) + 1:03d}"
            all_items.append(it)
        for w in best[1]:
            all_warn.append(w)
    items, warnings = all_items, all_warn

    libs = [{"id": b, "version": load_pack("blocks", b, dirs).version} for b in tp.data["blocks"]]
    interior = {
        "schema_version": SCHEMA_VERSION, "kind": "interior", "units": plan["units"],
        "refs": refs or {"plan": "plan.json"},
        "block_libraries": libs, "items": items, "door_changes": [], "warnings": warnings,
    }
    return interior, notes
