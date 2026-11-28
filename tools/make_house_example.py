"""Regenerate examples/house-3bed/*.json from a hand-designed layout.

    .venv/bin/python tools/make_house_example.py [OUT_DIR]   (default: examples/house-3bed)

What is hand-authored here is *design data only*: room polygons, door and window
positions, furniture placements, the site and the written assumptions. Every
dimension, area rule, block size and status comes from packs/ (house type pack,
th-mr55 code pack, benchmark, residential blocks), so the example stays in step
with the packs. The script derives walls (split per room pair), net/gross areas
and door/window offsets so the numbers agree with each other.

tests/test_examples_generated.py checks that the committed examples equal this
script's output, so edit the layout here, re-run it, and commit both.
"""
import json
import math
import sys
from pathlib import Path

from shapely import affinity
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

from floorplan_suite import SCHEMA_VERSION
from floorplan_suite.packs import Resolver, load_blocks, load_pack

ROOT = Path(__file__).resolve().parents[1]
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "examples" / "house-3bed"
DIRS = [ROOT / "packs"]
OX, OY = 2.0, 3.0  # grid origin = envelope SW corner (W setback 2.0, S setback 3.0)
SV = SCHEMA_VERSION
UNITS = {"length": "m", "area": "m2", "angle": "deg"}
BT = "house"

TYPE = load_pack("type", BT, DIRS)
CODE = load_pack("code", "th-mr55", DIRS)
BENCH = load_pack("benchmark", "benchmark", DIRS)
RES = Resolver(CODE, BENCH, TYPE)
BLOCKS = load_blocks(TYPE.data["blocks"], DIRS)


def rule(key, room_type=None):
    found = RES.lookup(key, BT, room_type)
    if found is None:
        raise KeyError(f"no applicable rule {key} for {BT}/{room_type}")
    return found


def prov(key, room_type=None, note=None):
    p = rule(key, room_type).provenance()
    return {**p, "note": note} if note else p


def tp(*path, note=None):
    """Provenance of a type-pack leaf (areas.x, capacity.x, grid.x)."""
    leaf = TYPE.data
    for part in path:
        leaf = leaf[part]
    p = {"key": ".".join(path), "pack": TYPE.origin_of(*path), "status": leaf["status"],
         "fallback": TYPE.is_inherited(*path)}
    return {**p, "note": note} if note else p


def r(v):
    return round(v + 0.0, 3)


def A(x, y):
    return [r(x + OX), r(y + OY)]


def rect(x0, y0, x1, y1):
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


# ----------------------------------------------------------------- rooms (relative coords)
ROOMS = {
    "R-carport":  ("carport", "Carport (2 cars)", rect(0, 0, 5.4, 5.4), False),
    "R-living":   ("living", "Living", rect(5.4, 0, 10.8, 5.4), True),
    "R-corridor": ("corridor", "Corridor", [(5.4, 5.4), (6.6, 5.4), (6.6, 11.4), (7.2, 11.4), (7.2, 12.6), (5.4, 12.6)], True),
    "R-dining":   ("dining", "Dining", rect(6.6, 5.4, 10.8, 8.4), True),
    "R-kitchen":  ("kitchen", "Kitchen", rect(6.6, 8.4, 10.8, 11.4), True),
    "R-thai-kitchen": ("thai_kitchen", "Thai wet kitchen", rect(7.2, 11.4, 10.8, 13.2), True),
    "R-laundry":  ("laundry", "Laundry", rect(7.2, 13.2, 10.8, 15.0), True),
    "R-bed3":     ("bedroom", "Bedroom 3", [(0, 5.4), (5.4, 5.4), (5.4, 7.2), (3.6, 7.2), (3.6, 8.4), (0, 8.4)], True),
    "R-bathroom": ("bathroom", "Shared bathroom", rect(3.6, 7.2, 5.4, 9.6), True),
    "R-bed2":     ("bedroom", "Bedroom 2", [(0, 8.4), (3.6, 8.4), (3.6, 9.6), (5.4, 9.6), (5.4, 11.4), (0, 11.4)], True),
    "R-master":   ("bedroom_master", "Master bedroom", rect(0, 11.4, 5.4, 15.0), True),
    "R-ensuite":  ("ensuite", "En-suite", rect(5.4, 12.6, 7.2, 15.0), True),
}
ZONE_CLASS = {"living": "public", "dining": "public", "corridor": "circulation", "kitchen": "service",
              "thai_kitchen": "service", "laundry": "service", "carport": "service", "bedroom": "private",
              "bathroom": "private", "ensuite": "private", "bedroom_master": "private"}
VIRTUAL_PAIRS = {frozenset({"R-living", "R-dining"}), frozenset({"R-living", "R-corridor"})}
WET = {"R-bathroom", "R-ensuite"}
THICK = {t: rule(f"construction.wall.{t}.thickness").value for t in ("external", "internal", "partition")}
THICK["virtual"] = 0.0  # schema convention: open edge, no wall
polys = {k: Polygon(v[2]) for k, v in ROOMS.items()}
for k, p in polys.items():
    assert p.is_valid and p.exterior.is_ccw, k


def room_at(pt):
    for k, p in polys.items():
        if p.contains(Point(pt)):
            return k
    return "outside"


# ----------------------------------------------------------------- walls
verts = sorted({(round(x, 3), round(y, 3)) for v in ROOMS.values() for x, y in v[2]})
atoms = set()
for k, v in ROOMS.items():
    ring = v[2]
    for i in range(len(ring)):
        a, b = ring[i], ring[(i + 1) % len(ring)]
        line = LineString([a, b])
        cuts = sorted({0.0, line.length, *[line.project(Point(p)) for p in verts if line.distance(Point(p)) < 1e-6]})
        for t0, t1 in zip(cuts, cuts[1:]):
            if t1 - t0 < 1e-6:
                continue
            p0, p1 = line.interpolate(t0), line.interpolate(t1)
            s = tuple(sorted([(round(p0.x, 3), round(p0.y, 3)), (round(p1.x, 3), round(p1.y, 3))]))
            atoms.add(s)


def sides(a, b):
    mx, my = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
    dx, dy = b[0] - a[0], b[1] - a[1]
    L = math.hypot(dx, dy)
    nx, ny = -dy / L * 0.01, dx / L * 0.01  # left normal
    return room_at((mx + nx, my + ny)), room_at((mx - nx, my - ny))


def wtype(left, right):
    pair = {left, right}
    if "outside" in pair and "R-carport" in pair:
        return "virtual"                    # open carport edge
    if frozenset(pair) in VIRTUAL_PAIRS:
        return "virtual"
    if "outside" in pair or "R-carport" in pair:
        return "external"
    if pair & WET:
        return "partition"
    return "internal"


segs = []
for a, b in atoms:
    left, right = sides(a, b)
    segs.append([a, b, left, right])
# merge collinear consecutive segments with same sides
merged = True
while merged:
    merged = False
    for i in range(len(segs)):
        for j in range(len(segs)):
            if i == j:
                continue
            a1, b1, l1, r1 = segs[i]
            a2, b2, l2, r2 = segs[j]
            if b1 == a2 and (l1, r1) == (l2, r2):
                d1 = (b1[0] - a1[0], b1[1] - a1[1])
                d2 = (b2[0] - a2[0], b2[1] - a2[1])
                if abs(d1[0] * d2[1] - d1[1] * d2[0]) < 1e-9:
                    segs[i] = [a1, b2, l1, r1]
                    segs.pop(j)
                    merged = True
                    break
        if merged:
            break
segs.sort(key=lambda s: (s[0][1], s[0][0], s[1][1], s[1][0]))
walls = []
for n, (a, b, left, right) in enumerate(segs, 1):
    t = wtype(left, right)
    walls.append({"id": f"W-{n:03d}", "type": t, "a": a, "b": b, "thickness": THICK[t], "left": left, "right": right})


def find_wall(r1, r2, pt):
    for w in walls:
        if {w["left"], w["right"]} == {r1, r2} and LineString([w["a"], w["b"]]).distance(Point(pt)) < 1e-6:
            return w
    raise KeyError((r1, r2, pt))


def offset(w, pt):
    return r(math.dist(w["a"], pt))


# ----------------------------------------------------------------- doors / windows (relative points on centreline)
DOORS = [  # (r1, r2, point, kind, width, opens_into, role)
    ("R-living", "outside", (8.1, 0), "swing", 1.0, "R-living", "main_entry"),
    ("R-carport", "R-living", (5.4, 4.2), "swing", 0.9, "R-living", "vehicle_entry"),
    ("R-dining", "R-kitchen", (10.0, 8.4), "sliding", 0.9, "R-kitchen", "internal"),
    ("R-kitchen", "R-thai-kitchen", (7.9, 11.4), "sliding", 0.9, "R-thai-kitchen", "internal"),
    ("R-thai-kitchen", "R-laundry", (7.75, 13.2), "swing", 0.8, "R-laundry", "internal"),
    ("R-laundry", "outside", (10.8, 14.1), "swing", 0.9, "outside", "service_entry"),
    ("R-corridor", "R-bed3", (5.4, 6.6), "swing", 0.9, "R-bed3", "internal"),
    ("R-corridor", "R-bathroom", (5.4, 7.8), "swing", 0.8, "R-bathroom", "internal"),
    ("R-corridor", "R-bed2", (5.4, 10.2), "swing", 0.9, "R-bed2", "internal"),
    ("R-corridor", "R-master", (5.4, 12.0), "swing", 0.8, "R-master", "internal"),
    ("R-master", "R-ensuite", (5.4, 13.5), "swing", 0.8, "R-ensuite", "internal"),
]
WINDOWS = [  # (room, point, kind, width, sill, head)
    ("R-living", (6.6, 0), "sliding", 1.8, 0.0, 2.1),
    ("R-living", (9.75, 0), "casement", 1.2, 0.9, 2.1),
    ("R-living", (10.8, 2.7), "sliding", 2.4, 0.0, 2.1),
    ("R-dining", (10.8, 6.9), "casement", 1.8, 0.9, 2.1),
    ("R-kitchen", (10.8, 9.9), "casement", 1.2, 1.1, 2.1),
    ("R-thai-kitchen", (10.8, 12.3), "louvre", 1.2, 1.1, 2.1),
    ("R-laundry", (9.0, 15.0), "louvre", 1.2, 1.2, 2.1),
    ("R-ensuite", (6.3, 15.0), "louvre", 0.6, 1.6, 2.1),
    ("R-master", (2.4, 15.0), "casement", 1.8, 0.9, 2.1),
    ("R-master", (0, 12.6), "casement", 1.2, 0.9, 2.1),
    ("R-bed2", (0, 9.9), "casement", 1.5, 0.9, 2.1),
    ("R-bed3", (0, 6.9), "casement", 1.5, 0.9, 2.1),
]

doors, windows = [], []
for n, (r1, r2, pt, kind, width, into, role) in enumerate(DOORS, 1):
    w = find_wall(r1, r2, pt)
    doors.append({"id": f"D-{n:02d}", "wall_id": w["id"], "kind": kind, "offset": offset(w, pt), "width": width,
                  "height": 2.1, "hinge": "a" if kind == "swing" else None, "opens_into": into, "role": role})
for n, (room, pt, kind, width, sill, head) in enumerate(WINDOWS, 1):
    w = find_wall(room, "outside", pt)
    windows.append({"id": f"G-{n:02d}", "wall_id": w["id"], "kind": kind, "offset": offset(w, pt), "width": width,
                    "sill": sill, "head": head, "room_id": room})

# ----------------------------------------------------------------- areas
def band(w):
    if w["thickness"] <= 0:
        return Polygon()
    return LineString([w["a"], w["b"]]).buffer(w["thickness"] / 2, cap_style="flat", join_style="mitre")


all_bands = unary_union([band(w) for w in walls])
net = {k: polys[k].difference(all_bands).area for k in polys}
gross_room = {k: polys[k].area for k in polys}
enclosed = [k for k, v in ROOMS.items() if v[3]]
house_union = unary_union([polys[k] for k in enclosed] + [band(w) for w in walls if w["type"] != "virtual"
                                                          and ("R-carport" not in (w["left"], w["right"]) or True)])
# gross floor area: enclosed rooms + all walls around them, to outer face of external walls
house_gross = unary_union([polys[k] for k in enclosed] +
                          [band(w) for w in walls if w["type"] != "virtual"]).difference(polys["R-carport"]).area
# add the half of the house/carport wall that sits on the carport side
covered = unary_union([polys[k] for k in polys] + [band(w) for w in walls]).area


def shift(ring):
    return [A(x, y) for x, y in ring]


def shift_wall(w):
    return {**w, "a": A(*w["a"]), "b": A(*w["b"])}


walls_abs = [shift_wall(w) for w in walls]

# ----------------------------------------------------------------- write files
SETBACK_OPEN = "planning.setback.wall_with_openings.low_rise"

site = {
    "schema_version": SV, "kind": "site", "units": UNITS,
    "id": "house-3bed-site", "name": "15 x 20 m lot, road on the south",
    "jurisdiction": "th-mr55",
    "boundary": [[0, 0], [15, 0], [15, 20], [0, 20]],
    "north_deg": 0,
    "edges": [
        {"id": "S", "a": 0, "b": 1, "kind": "road", "setback": 3.0, "openings_allowed": True,
         "setback_provenance": {"key": "site.setback.front", "pack": "user", "status": "assumption"},
         "note": "Front setback chosen for carport apron and front garden; check road-reserve rules."},
        {"id": "E", "a": 1, "b": 2, "kind": "neighbour", "setback": 2.2, "openings_allowed": True,
         "setback_provenance": prov(SETBACK_OPEN),
         "note": f"Code minimum {rule(SETBACK_OPEN).value} for walls with openings; 2.2 used so the footprint fits the module."},
        {"id": "N", "a": 2, "b": 3, "kind": "neighbour", "setback": 2.0, "openings_allowed": True,
         "setback_provenance": prov(SETBACK_OPEN)},
        {"id": "W", "a": 3, "b": 0, "kind": "neighbour", "setback": 2.0, "openings_allowed": True,
         "setback_provenance": prov(SETBACK_OPEN)},
    ],
    "roads": [{"edge": "S", "name": "Soi (local road)", "width": 6.0,
               "provenance": {"key": "site.road.width", "pack": "user", "status": "assumption"}}],
    "access_points": [
        {"id": "AP-vehicle", "kind": "vehicle", "edge": "S", "point": [4.7, 0], "width": 5.0},
        {"id": "AP-pedestrian", "kind": "pedestrian", "edge": "S", "point": [10.1, 0], "width": 1.2},
        {"id": "AP-service", "kind": "service", "edge": "S", "point": [13.9, 0], "width": 1.0},
    ],
    "trees": [],
    "neighbours": [
        {"edge": "E", "use": "detached house", "height": 4.5},
        {"edge": "N", "use": "detached house", "height": 4.5},
        {"edge": "W", "use": "vacant lot"},
    ],
    "climate": {
        "zone": "tropical_humid", "latitude": 13.75, "hemisphere": "north",
        "prevailing_winds": [{"season": "southwest monsoon (May-Oct)", "from_deg": 225},
                             {"season": "northeast monsoon (Nov-Feb)", "from_deg": 45}],
        "strategies": ["shading", "cross_ventilation", "deep_eaves", "minimise_west_glazing"],
        "provenance": {"key": "site.climate", "pack": "assumption", "status": "assumption"},
    },
    "assumptions": [
        {"id": "A-01", "text": "Lot is flat; no trees to keep.", "source": "brief", "status": "to_confirm"},
        {"id": "A-02", "text": "Climate profile is generic central-Thailand (Bangkok latitude); confirm wind data for the actual site.",
         "source": "assumption", "status": "to_confirm"},
        {"id": "A-03", "text": "Road width 6.0 m assumed.", "value": 6.0, "source": "assumption", "status": "to_confirm"},
    ],
}

OCCUPANTS = sum(TYPE.data["capacity"][rt]["value"] for rt in ("bedroom_master", "bedroom", "bedroom"))
OCCUPANTS = int(OCCUPANTS) if OCCUPANTS == int(OCCUPANTS) else OCCUPANTS
VEHICLES = 2  # from the brief


def area_band(rt):
    a = TYPE.data["areas"][rt]
    count = {"per_room": 1, "per_occupant": OCCUPANTS, "per_vehicle": VEHICLES}[a["basis"]]
    target = min(max(a["value"] * count, a["min_m2"]), a["max_m2"])
    return {"target": r(target), "min": a["min_m2"], "max": a["max_m2"]}


def min_dim_rule(rt, side):
    """The furniture-minimum rule that applies to this room type (e.g. ensuite uses the bathroom rule)."""
    hits = [x for x in RES.applicable(BT, [rt], category="furniture_minimums") if x.key.endswith("." + side)]
    if len(hits) != 1:
        raise KeyError(f"expected one furniture_minimums.*.{side} rule for {rt}, found {[h.key for h in hits]}")
    return hits[0]


def min_dims(rt):
    s, l = min_dim_rule(rt, "short_side").value, min_dim_rule(rt, "long_side").value
    if rt == "carport":  # one bay per vehicle, side by side
        s = s * VEHICLES
    return {"short_side": r(s), "long_side": r(l)}


def furnishing(rt):
    req = dict(TYPE.data["furnishing"][rt]["required"])
    if TYPE.data["areas"][rt]["basis"] == "per_vehicle":
        req = {k: v * VEHICLES for k, v in req.items()}
    return req


P_ROOMS = [  # id, room type, name, requested_by (every room here is asked for in the brief)
    ("R-living", "living", "Living", "brief"),
    ("R-dining", "dining", "Dining", "brief"),
    ("R-kitchen", "kitchen", "Kitchen", "brief"),
    ("R-thai-kitchen", "thai_kitchen", "Thai wet kitchen", "brief"),
    ("R-laundry", "laundry", "Laundry", "brief"),
    ("R-master", "bedroom_master", "Master bedroom", "brief"),
    ("R-ensuite", "ensuite", "En-suite", "brief"),
    ("R-bed2", "bedroom", "Bedroom 2", "brief"),
    ("R-bed3", "bedroom", "Bedroom 3", "brief"),
    ("R-bathroom", "bathroom", "Shared bathroom", "brief"),
    ("R-carport", "carport", "Carport (2 cars)", "brief"),
]
CIRC_PCT = 10  # assumption, listed in the programme
ZONE_OF = {rt: z for z, lst in TYPE.data["zones"].items() for rt in lst}
prog_rooms = []
for rid, rt, name, why in P_ROOMS:
    short_note = f"x {VEHICLES} bays" if rt == "carport" else None
    pv = [tp("areas", rt),
          {**min_dim_rule(rt, "short_side").provenance(), **({"note": short_note} if short_note else {})},
          min_dim_rule(rt, "long_side").provenance()]
    prog_rooms.append({"id": rid, "room_type": rt, "name": name, "zone": ZONE_OF[rt], "requested_by": why,
                       "area_net_m2": area_band(rt), "min_dims": min_dims(rt),
                       "required_blocks": furnishing(rt), "provenance": pv})
net_sum = round(sum(x["area_net_m2"]["target"] for x in prog_rooms if x["room_type"] != "carport"), 2)

programme = {
    "schema_version": SV, "kind": "programme", "units": UNITS,
    "project": {"name": "house-3bed", "brief": "Single-storey 3-bedroom family house: living/dining, kitchen plus Thai wet kitchen at the back, master bedroom with bathroom, 2 bedrooms, shared bathroom, laundry, carport for 2 cars, 15x20 m lot, road on the south."},
    "building_type": "house", "storeys": 1,
    "packs": {"type": {"id": TYPE.id, "version": TYPE.version}, "code": {"id": CODE.id, "version": CODE.version},
              "benchmark": {"id": BENCH.id, "version": BENCH.version}},
    "checkpoint": {"status": "approved", "approved_by": "example", "date": "2026-11-28",
                   "note": "Hand-written example; approved so later-stage examples can reference it."},
    "capacity": {"occupants": OCCUPANTS, "vehicles": VEHICLES,
                 "basis": "Master bedroom 2 + two bedrooms x 1.5 = 5 persons; 2 cars from brief.",
                 "provenance": [tp("capacity", "bedroom_master"), tp("capacity", "bedroom"),
                                {"key": "brief.vehicles", "pack": "brief", "status": "user"}]},
    "occupant_load": {"value": OCCUPANTS, "method": "bedroom_capacity",
                      "provenance": [tp("capacity", "bedroom_master"), tp("capacity", "bedroom")]},
    "rooms": prog_rooms,
    "circulation": {"allowance_pct": CIRC_PCT,
                    "provenance": [{"key": "programme.circulation_allowance", "pack": "assumption", "status": "assumption"}]},
    "adjacency": {
        "must_touch": [["R-kitchen", "R-dining"], ["R-dining", "R-living"], ["R-master", "R-ensuite"],
                       ["R-kitchen", "R-thai-kitchen"], ["R-thai-kitchen", "R-laundry"]],
        "never_touch": [["R-kitchen", "R-bathroom"], ["R-kitchen", "R-ensuite"], ["R-master", "R-carport"],
                        ["R-thai-kitchen", "R-living"]],
        "prefer_near": [["R-kitchen", "R-carport"], ["R-laundry", "R-thai-kitchen"]],
    },
    "routes": {
        "separate": [
            {"name": "guest", "entry": "main", "reaches": ["R-living", "R-dining"]},
            {"name": "family", "entry": "vehicle", "reaches": [x["id"] for x in prog_rooms]},
            {"name": "service", "entry": "service", "reaches": ["R-laundry", "R-thai-kitchen", "R-kitchen"]},
        ],
        "must_not_cross": [["guest", "service"]],
    },
    "sanitary": {"wc": 2, "basin": 2, "shower": 2, "required_min": {"wc": 1, "shower": 1},
                 "provenance": [prov("sanitary.dwelling.wc_min"), prov("sanitary.dwelling.shower_min")]},
    "egress": {"exits_min": 1, "exit_clear_width_min": rule("ergonomics.door.min_clear_width.room").value,
               "provenance": [{"key": "egress.exits_min", "pack": "assumption", "status": "assumption"},
                              prov("ergonomics.door.min_clear_width.room")]},
    "totals": {"net_m2": net_sum, "net_with_circulation_m2": round(net_sum * (1 + CIRC_PCT / 100), 2)},
    "assumptions": [
        {"id": "A-01", "text": f"Occupancy {OCCUPANTS:g} persons from bedroom capacity (2 + 1.5 + 1.5).", "value": OCCUPANTS, "source": f"{TYPE.origin_of('capacity')} capacity", "status": "to_confirm"},
        {"id": "A-02", "text": "Living and dining are one open space (no wall between them).", "source": "brief: living/dining", "status": "to_confirm"},
        {"id": "A-03", "text": "Thai wet kitchen sits behind the kitchen, opening to the service side.", "source": "brief", "status": "confirmed"},
        {"id": "A-04", "text": "Laundry is an enclosed room with a service door to the side yard, not an open yard.", "source": "assumption", "status": "to_confirm"},
        {"id": "A-05", "text": "Carport is roofed but open-sided; it is not counted as enclosed floor area.", "source": "assumption", "status": "to_confirm"},
        {"id": "A-06", "text": "No altar room, maid's room or home office.", "source": "brief (not requested)", "status": "to_confirm"},
        {"id": "A-07", "text": "All area targets are unverified starter values from the type pack.", "source": f"{TYPE.ref} / {TYPE.origin_of('areas', 'living')}", "status": "to_confirm"},
        {"id": "A-08", "text": "Single exit is sufficient for a single-storey dwelling; carport door is a second way out.", "source": "assumption", "status": "to_confirm"},
    ],
}

# ---------------------------------------------------------------- zoning
zones = []
for rid, (rt, name, ring, enc) in ROOMS.items():
    zid = "Z-" + rid[2:]
    zones.append({"id": zid, "kind": "circulation" if rt == "corridor" else "room",
                  "zone_class": ZONE_CLASS[rt], "room_ids": [] if rt == "corridor" else [rid],
                  "polygon": shift(ring), "area_m2": r(polys[rid].area), "enclosed": enc})
env = rect(0, 0, 10.8, 15.0)
zoning = {
    "schema_version": SV, "kind": "zoning", "units": UNITS,
    "refs": {"programme": "programme.json", "site": "site.json"},
    "building_type": "house", "north_deg": 0,
    "module": {"value": rule("construction.module").value, "provenance": prov("construction.module")},
    "setbacks_applied": [{"edge": "S", "distance": 3.0}, {"edge": "E", "distance": 2.2},
                         {"edge": "N", "distance": 2.0}, {"edge": "W", "distance": 2.0}],
    "envelope": {"polygon": shift(env), "area_m2": 162.0, "max_coverage_m2": 210.0,
                 "provenance": [prov(SETBACK_OPEN),
                                prov("planning.open_space.min_ratio.residential")]},
    "grid": {"origin": [OX, OY], "angle_deg": 0, "x_spans": [5.4, 5.4], "y_spans": [5.4, 6.0, 3.6],
             "x_labels": ["A", "B", "C"], "y_labels": ["1", "2", "3", "4"],
             "provenance": [tp("grid", "span_min"), tp("grid", "span_max"), tp("grid", "span_preferred")]},
    "archetype": "linear",
    "zones": zones,
    "entries": [
        {"id": "E-main", "kind": "main", "zone_id": "Z-living", "point": A(8.1, 0)},
        {"id": "E-vehicle", "kind": "vehicle", "zone_id": "Z-carport", "point": A(2.7, 0)},
        {"id": "E-service", "kind": "service", "zone_id": "Z-laundry", "point": A(10.8, 14.1)},
    ],
    "spine": {"polyline": [A(8.1, 0), A(8.1, 4.2), A(6.0, 4.2), A(6.0, 12.0)], "width": 1.2,
              "zones": ["Z-living", "Z-corridor"]},
    "routes": [
        {"name": "guest", "from": "AP-pedestrian", "to": "E-main", "polyline": [[10.1, 0], A(8.1, 0)], "zones": ["Z-living", "Z-dining"]},
        {"name": "family", "from": "AP-vehicle", "to": "E-vehicle", "polyline": [[4.7, 0], A(2.7, 0), A(2.7, 4.2), A(5.4, 4.2)],
         "zones": ["Z-carport", "Z-living", "Z-corridor"]},
        {"name": "service", "from": "AP-service", "to": "E-service", "polyline": [[13.9, 0], [13.9, 17.1], A(10.8, 14.1)],
         "zones": ["Z-laundry", "Z-thai-kitchen", "Z-kitchen"]},
    ],
    "leftover": [],
    "assumptions": [
        {"id": "A-01", "text": "Linear archetype: public front (south, road side), private wing west, service strip east behind the dining.",
         "source": "design choice", "status": "to_confirm"},
        {"id": "A-02", "text": "Bedrooms face west; deep eaves and shading assumed to control afternoon sun.", "source": "climate profile", "status": "to_confirm"},
    ],
}

# ---------------------------------------------------------------- plan
room_entries = []
for rid, (rt, name, ring, enc) in ROOMS.items():
    room_entries.append({"id": rid, "room_type": rt, "name": name,
                         "programme_room": None if rt == "corridor" else rid,
                         "zone_id": "Z-" + rid[2:], "polygon": shift(ring), "enclosed": enc,
                         "area_net_m2": r(net[rid]), "area_gross_m2": r(gross_room[rid])})
net_total = r(sum(net[k] for k in enclosed))
wt_prov = lambda t: prov(f"construction.wall.{t}.thickness")
plan = {
    "schema_version": SV, "kind": "plan", "units": UNITS,
    "refs": {"zoning": "zoning.json", "source_dxf": None, "programme": "programme.json", "site": "site.json"},
    "building_type": "house",
    "wall_types": {"external": {"thickness": THICK["external"], "provenance": wt_prov("external")},
                   "internal": {"thickness": THICK["internal"], "provenance": wt_prov("internal")},
                   "partition": {"thickness": THICK["partition"], "provenance": wt_prov("partition")},
                   "virtual": {"thickness": 0.0, "provenance": {"key": "plan.wall.virtual", "pack": "floorplan-suite", "status": "benchmark"}}},
    "walls": walls_abs, "rooms": room_entries, "doors": doors, "windows": windows,
    "circulation": [{"id": "C-corridor", "kind": "corridor", "room_id": "R-corridor", "clear_width": 1.05}],
    "totals": {"net_m2": net_total, "gross_m2": r(house_gross), "covered_m2": r(covered),
               "net_to_gross": round(net_total / house_gross, 3)},
    "assumptions": [
        {"id": "A-01", "text": "Shared bathroom has no external wall; mechanical exhaust assumed.", "source": "layout", "status": "to_confirm"},
        {"id": "A-02", "text": "Carport has no walls on its road and west sides (virtual edges); roof on posts.", "source": "layout", "status": "to_confirm"},
    ],
}

# ---------------------------------------------------------------- interior (relative insert points)
ITEMS = [  # room, block, (x, y), rotation
    ("R-carport", "car_sedan", (1.35, 2.65), 0), ("R-carport", "car_sedan", (3.95, 2.65), 0),
    ("R-living", "sofa_3", (10.25, 2.7), 90), ("R-living", "coffee_table_1200", (9.2, 2.7), 90),
    ("R-living", "tv_unit_1800", (5.725, 2.4), 270),
    ("R-dining", "dining_table_1800", (8.7, 6.9), 0),
    *[("R-dining", "dining_chair", (x, 7.6), 180) for x in (8.1, 8.7, 9.3)],
    *[("R-dining", "dining_chair", (x, 6.2), 0) for x in (8.1, 8.7, 9.3)],
    ("R-kitchen", "kitchen_counter_2400", (10.4, 9.9), 90), ("R-kitchen", "fridge", (7.1, 10.95), 0),
    ("R-thai-kitchen", "thai_counter_1800", (9.6, 12.825), 180),
    ("R-laundry", "washing_machine", (7.65, 14.6), 180), ("R-laundry", "laundry_tub", (8.4, 14.65), 180),
    ("R-laundry", "drying_rack_1500", (9.6, 14.6), 180),
    ("R-bed3", "bed_double_1500", (1.1, 6.45), 270), ("R-bed3", "wardrobe_1800", (1.6, 8.025), 180),
    ("R-bed3", "desk_1200", (3.6, 5.8), 0),
    ("R-bathroom", "shower_900", (4.1, 9.1), 0), ("R-bathroom", "wc", (4.0, 8.25), 270),
    ("R-bathroom", "basin", (3.875, 7.6), 270),
    ("R-bed2", "bed_double_1500", (1.1, 10.35), 270), ("R-bed2", "wardrobe_1800", (1.6, 8.775), 0),
    ("R-bed2", "desk_1200", (4.5, 11.025), 180),
    ("R-master", "bed_king_1800", (2.4, 13.9), 180), ("R-master", "nightstand", (1.2, 14.7), 180),
    ("R-master", "nightstand", (3.6, 14.7), 180), ("R-master", "wardrobe_1800", (0.4, 12.6), 270),
    ("R-ensuite", "shower_900", (6.7, 14.45), 0), ("R-ensuite", "wc", (6.8, 13.5), 90),
    ("R-ensuite", "basin", (6.6, 12.9), 0),
]
items = []
for n, (room, blk, (x, y), rot) in enumerate(ITEMS, 1):
    lib_ref, spec = BLOCKS[blk]
    w, d = spec["w"], spec["d"]
    items.append({"id": f"F-{n:03d}", "room_id": room, "block": blk, "library": lib_ref.split("@")[0],
                  "insert": A(x, y), "rotation_deg": rot, "w": w, "d": d, "placeholder": False})
items.append({"id": f"F-{len(items) + 1:03d}", "room_id": "R-laundry", "block": "water_heater_tank",
              "library": None, "insert": A(10.3, 13.6), "rotation_deg": 0, "w": 0.4, "d": 0.4, "placeholder": True})
interior = {
    "schema_version": SV, "kind": "interior", "units": UNITS,
    "refs": {"plan": "plan.json"},
    "block_libraries": [{"id": b, "version": load_pack("blocks", b, DIRS).version} for b in TYPE.data["blocks"]],
    "items": items, "door_changes": [],
    "warnings": [{"code": "BLOCK_MISSING", "ref": items[-1]["id"],
                  "message": "Block 'water_heater_tank' is not in any library; placed a 0.4 x 0.4 m placeholder."}],
}

OUT.mkdir(parents=True, exist_ok=True)
for name, doc in [("site", site), ("programme", programme), ("zoning", zoning), ("plan", plan), ("interior", interior)]:
    (OUT / f"{name}.json").write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

print(f"walls {len(walls)} doors {len(doors)} windows {len(windows)} items {len(items)}")
print(f"net {net_total}  gross {r(house_gross)}  covered {r(covered)}  n/g {plan['totals']['net_to_gross']}")
for k in ROOMS:
    print(f"  {k:16s} gross {gross_room[k]:6.2f}  net {net[k]:6.2f}")
# self-checks: items inside room net polygons, no overlaps
fps = []
for it in items:
    w, d = it["w"], it["d"]
    x, y = it["insert"][0] - OX, it["insert"][1] - OY
    poly = affinity.rotate(Polygon(rect(-w / 2, -d / 2, w / 2, d / 2)), it["rotation_deg"], origin=(0, 0))
    poly = affinity.translate(poly, x, y)
    netp = polys[it["room_id"]].difference(all_bands)
    if not netp.buffer(1e-6).contains(poly):
        print("  OUTSIDE NET:", it["id"], it["room_id"], it["block"])
    fps.append((it, poly))
for i in range(len(fps)):
    for j in range(i + 1, len(fps)):
        if fps[i][1].intersection(fps[j][1]).area > 1e-6:
            print("  OVERLAP:", fps[i][0]["id"], fps[i][0]["block"], fps[j][0]["id"], fps[j][0]["block"])
