"""Geometry helpers on shapely. Lengths in metres; precision is 1 mm.

Conventions:
- polygons are CCW rings without a repeated closing point;
- zone/room polygons are wall centrelines;
- building geometry sits on the planning module measured from the grid origin
  (the site boundary itself is never snapped).
"""

from __future__ import annotations

import math
from typing import Iterable, Sequence

from shapely.geometry import LineString, Point, Polygon
from shapely.geometry.polygon import orient
from shapely.ops import unary_union

#: geometric tolerance: half a millimetre
EPS = 5e-4

Pt = Sequence[float]


def mm(x: float) -> float:
    """Round a metre value to the millimetre."""
    return round(x + 0.0, 3)


def polygon(ring: Iterable[Pt]) -> Polygon:
    return Polygon([(float(x), float(y)) for x, y in ring])


def ring_of(poly: Polygon) -> list[list[float]]:
    """CCW ring without closing point, rounded to mm."""
    poly = orient(poly, 1.0)
    return [[mm(x), mm(y)] for x, y in list(poly.exterior.coords)[:-1]]


def is_ccw(ring: Sequence[Pt]) -> bool:
    return polygon(ring).exterior.is_ccw


def has_closing_duplicate(ring: Sequence[Pt]) -> bool:
    return len(ring) > 1 and math.isclose(ring[0][0], ring[-1][0], abs_tol=EPS) and \
        math.isclose(ring[0][1], ring[-1][1], abs_tol=EPS)


def area(ring: Sequence[Pt]) -> float:
    return polygon(ring).area


def snap(v: float, module: float, origin: float = 0.0) -> float:
    return mm(origin + round((v - origin) / module) * module)


def on_module(v: float, module: float, origin: float = 0.0, tol: float = EPS) -> bool:
    q = (v - origin) / module
    return abs(q - round(q)) * module <= tol


def point_on_module(p: Pt, module: float, origin: Pt = (0.0, 0.0)) -> bool:
    return on_module(p[0], module, origin[0]) and on_module(p[1], module, origin[1])


def wall_band(a: Pt, b: Pt, thickness: float) -> Polygon:
    """Rectangle occupied by a straight wall of given thickness on centreline a->b (flat ends)."""
    if thickness <= 0:
        return Polygon()
    return LineString([tuple(a), tuple(b)]).buffer(thickness / 2.0, cap_style="flat", join_style="mitre")


def point_along(a: Pt, b: Pt, offset: float) -> tuple[float, float]:
    length = math.dist(a, b)
    t = offset / length
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)


def rect_footprint(insert: Pt, w: float, d: float, rotation_deg: float) -> Polygon:
    """Footprint of a block centred on insert, rotated CCW."""
    hw, hd = w / 2.0, d / 2.0
    c, s = math.cos(math.radians(rotation_deg)), math.sin(math.radians(rotation_deg))
    pts = []
    for x, y in ((-hw, -hd), (hw, -hd), (hw, hd), (-hw, hd)):
        pts.append((insert[0] + x * c - y * s, insert[1] + x * s + y * c))
    return Polygon(pts)


def touches_along(r1: Sequence[Pt], r2: Sequence[Pt], min_length: float = EPS) -> float:
    """Length of shared boundary between two polygons (0 if they only meet at a point)."""
    shared = polygon(r1).boundary.intersection(polygon(r2).boundary)
    return shared.length if shared.length > min_length else 0.0


def contains(outer: Polygon, inner: Polygon, tol: float = EPS) -> bool:
    return outer.buffer(tol).contains(inner)


def point(p: Pt) -> Point:
    return Point(float(p[0]), float(p[1]))


# --------------------------------------------------------------------------- walls and openings
# A wall record is {"id", "type", "a", "b", "thickness", "left", "right"} (see plan.schema.json).


def wall_frame(wall) -> tuple[tuple[float, float], tuple[float, float], tuple[float, float], float]:
    """(a, u, n, length): start point, unit direction a->b, left normal, length."""
    a, b = wall["a"], wall["b"]
    length = math.dist(a, b)
    u = ((b[0] - a[0]) / length, (b[1] - a[1]) / length)
    return (float(a[0]), float(a[1])), u, (-u[1], u[0]), length


def _collinear(w1, w2) -> bool:
    _, u1, _, _ = wall_frame(w1)
    _, u2, _, _ = wall_frame(w2)
    return abs(u1[0] * u2[1] - u1[1] * u2[0]) < 1e-6


def end_extensions(walls) -> dict[str, tuple[float, float]]:
    """How far each solid wall band runs past its a and b ends to close corners.

    At an end, the band extends by the largest half-thickness of the other solid,
    non-collinear walls meeting there: an L corner is filled and a T stem runs to
    the far face of the wall it meets. Free ends and collinear joins do not extend.
    """
    solid = [w for w in walls if w["thickness"] > 0]
    ext: dict[str, tuple[float, float]] = {}
    for w in solid:
        out = []
        for end in (w["a"], w["b"]):
            best = 0.0
            for o in solid:
                if o is w or _collinear(w, o):
                    continue
                if math.dist(end, o["a"]) < EPS or math.dist(end, o["b"]) < EPS:
                    best = max(best, o["thickness"] / 2.0)
            out.append(best)
        ext[w["id"]] = (out[0], out[1])
    return ext


def wall_bands(walls) -> dict[str, Polygon]:
    """Solid band of every wall with thickness > 0, corners closed (see end_extensions)."""
    ext = end_extensions(walls)
    bands = {}
    for w in walls:
        if w["thickness"] <= 0:
            continue
        a, u, _, length = wall_frame(w)
        ea, eb = ext[w["id"]]
        p0 = (a[0] - u[0] * ea, a[1] - u[1] * ea)
        p1 = (a[0] + u[0] * (length + eb), a[1] + u[1] * (length + eb))
        bands[w["id"]] = wall_band(p0, p1, w["thickness"])
    return bands


def opening_rect(wall, offset: float, width: float, pad: float = EPS) -> Polygon:
    """Gap an opening cuts through its wall: `width` along the wall, centred at `offset` from a."""
    a, u, n, _ = wall_frame(wall)
    h = wall["thickness"] / 2.0 + pad
    c = (a[0] + u[0] * offset, a[1] + u[1] * offset)
    pts = []
    for s, t in ((-width / 2, -h), (width / 2, -h), (width / 2, h), (-width / 2, h)):
        pts.append((c[0] + u[0] * s + n[0] * t, c[1] + u[1] * s + n[1] * t))
    return Polygon(pts)


def walls_solid(plan):
    """All solid walls as one shapely geometry, with door and window openings cut out."""
    walls = {w["id"]: w for w in plan["walls"]}
    solid = unary_union(list(wall_bands(plan["walls"]).values()))
    cuts = [opening_rect(walls[o["wall_id"]], o["offset"], o["width"])
            for o in [*plan.get("doors", []), *plan.get("windows", [])]
            if walls[o["wall_id"]]["thickness"] > 0]
    return solid.difference(unary_union(cuts)) if cuts else solid


def opening_side(wall, room_id: str) -> int:
    """+1 if room_id is on the wall's left, -1 if on its right."""
    if wall["left"] == room_id:
        return 1
    if wall["right"] == room_id:
        return -1
    raise ValueError(f"{room_id} is not on either side of {wall['id']}")


def door_symbol(door, wall, segments: int = 16) -> dict:
    """Plan symbol of a door in world coordinates (metres).

    Returns {"centre", "hinges": [pt...], "leaves": [[p0, p1]...], "arcs": [[pts...]...], "panels": [[pts...]...]}.
    Swing leaves are drawn fully open (90 degrees) into `opens_into`, hinged at the wall's a or b end.
    """
    a, u, n, _ = wall_frame(wall)
    c = (a[0] + u[0] * door["offset"], a[1] + u[1] * door["offset"])
    w = door["width"]
    side = opening_side(wall, door["opens_into"])
    nn = (n[0] * side, n[1] * side)

    def at(s, t):  # s along the wall from the centre, t towards opens_into
        return (c[0] + u[0] * s + nn[0] * t, c[1] + u[1] * s + nn[1] * t)

    out = {"centre": c, "hinges": [], "leaves": [], "arcs": [], "panels": []}

    def swing(hinge_s, leaf):  # hinge at s=hinge_s, leaf of length `leaf`, closing towards the centre
        sign = 1 if hinge_s < 0 else -1
        out["hinges"].append(at(hinge_s, 0))
        out["leaves"].append([at(hinge_s, 0), at(hinge_s, leaf)])
        arc = []
        for i in range(segments + 1):
            ang = math.pi / 2 * i / segments
            arc.append(at(hinge_s + sign * leaf * math.cos(ang), leaf * math.sin(ang)))
        out["arcs"].append(arc)

    kind = door["kind"]
    if kind == "swing":
        swing(-w / 2 if door["hinge"] == "a" else w / 2, w)
    elif kind == "double_swing":
        swing(-w / 2, w / 2)
        swing(w / 2, w / 2)
    elif kind in ("sliding", "pocket"):
        t = 0.03
        off = wall["thickness"] / 2.0 + t if kind == "sliding" else 0.0
        x0, x1 = (-w / 2, w / 2 + 0.05) if kind == "sliding" else (-w / 2, w / 2)
        if kind == "pocket":
            x0, x1 = -w / 2 - w, w / 2  # panel parked inside the wall towards a
        out["panels"].append([at(x0, off - t / 2), at(x1, off - t / 2), at(x1, off + t / 2), at(x0, off + t / 2)])
    return out


def window_symbol(window, wall) -> list[list[tuple[float, float]]]:
    """Plan lines of a window: both wall faces plus the glass line, across its width."""
    a, u, n, _ = wall_frame(wall)
    c = (a[0] + u[0] * window["offset"], a[1] + u[1] * window["offset"])
    w, h = window["width"], wall["thickness"] / 2.0
    lines = []
    for t in (-h, 0.0, h):
        lines.append([(c[0] - u[0] * w / 2 + n[0] * t, c[1] - u[1] * w / 2 + n[1] * t),
                      (c[0] + u[0] * w / 2 + n[0] * t, c[1] + u[1] * w / 2 + n[1] * t)])
    for s in (-w / 2, w / 2):  # jambs
        lines.append([(c[0] + u[0] * s - n[0] * h, c[1] + u[1] * s - n[1] * h),
                      (c[0] + u[0] * s + n[0] * h, c[1] + u[1] * s + n[1] * h)])
    return lines


def door_swing(door, wall) -> Polygon:
    """Floor a hinged door sweeps (empty for sliding, pocket and plain openings)."""
    if door["kind"] not in ("swing", "double_swing"):
        return Polygon()
    sym = door_symbol(door, wall)
    return unary_union([Polygon([h, *arc]).buffer(0) for h, arc in zip(sym["hinges"], sym["arcs"])])


def door_approach(door, wall, room_id: str) -> Polygon:
    """Floor in front of a door on one side: its width by its width."""
    a, u, n, _ = wall_frame(wall)
    side = opening_side(wall, room_id)
    c = (a[0] + u[0] * door["offset"], a[1] + u[1] * door["offset"])
    h, w = door["width"] / 2, door["width"]
    nn = (n[0] * side, n[1] * side)
    return Polygon([(c[0] - u[0] * h, c[1] - u[1] * h), (c[0] + u[0] * h, c[1] + u[1] * h),
                    (c[0] + u[0] * h + nn[0] * w, c[1] + u[1] * h + nn[1] * w),
                    (c[0] - u[0] * h + nn[0] * w, c[1] - u[1] * h + nn[1] * w)])


# --------------------------------------------------------------------------- areas


def window_front(window, wall, room_id: str, depth: float) -> Polygon:
    """Floor just inside a window: its width by `depth`, from the wall face."""
    front = wall["thickness"] / 2 + depth
    a, u, n, _ = wall_frame(wall)
    side = opening_side(wall, room_id)
    c = (a[0] + u[0] * window["offset"], a[1] + u[1] * window["offset"])
    h = window["width"] / 2
    return Polygon([(c[0] + u[0] * s * h + n[0] * side * t, c[1] + u[1] * s * h + n[1] * side * t)
                    for s, t in ((-1, 0), (1, 0), (1, front), (-1, front))])


def narrow_parts(poly, width: float):
    """The parts of a floor a square of side `width` cannot reach: strips and corners nobody can use."""
    if poly.is_empty or width <= 0:
        return Polygon()
    opened = poly.buffer(-(width / 2 - EPS), join_style="mitre").buffer(width / 2 + EPS, join_style="mitre")
    return poly.difference(opened)



def room_net(plan, room) -> Polygon:
    """Net usable floor of a room: its centreline polygon minus every solid wall band."""
    bands = unary_union(list(wall_bands(plan["walls"]).values()))
    return polygon(room["polygon"]).difference(bands)


def plan_areas(plan) -> dict:
    """Net and gross areas per room and plan totals (m2, rounded to 3 decimals).

    gross per room = centreline polygon area; net per room = room_net.
    totals: net = sum of net over enclosed rooms; gross = enclosed rooms plus their walls,
    excluding non-enclosed rooms (e.g. an open carport); covered = everything under roof.
    """
    bands = list(wall_bands(plan["walls"]).values())
    band_union = unary_union(bands)
    rooms = {}
    for r in plan["rooms"]:
        p = polygon(r["polygon"])
        rooms[r["id"]] = {"net": mm(p.difference(band_union).area), "gross": mm(p.area)}
    enclosed = [polygon(r["polygon"]) for r in plan["rooms"] if r["enclosed"]]
    open_ = [polygon(r["polygon"]) for r in plan["rooms"] if not r["enclosed"]]
    gross_geom = unary_union(enclosed + bands)
    if open_:
        gross_geom = gross_geom.difference(unary_union(open_))
    covered = unary_union([polygon(r["polygon"]) for r in plan["rooms"]] + bands).area
    net = mm(sum(rooms[r["id"]]["net"] for r in plan["rooms"] if r["enclosed"]))
    gross = mm(gross_geom.area)
    return {"rooms": rooms, "net_m2": net, "gross_m2": gross, "covered_m2": mm(covered),
            "net_to_gross": round(net / gross, 3) if gross else 0.0}


# --------------------------------------------------------------------------- site


def setback_envelope(boundary: Sequence[Pt], setbacks: Sequence[float]) -> Polygon:
    """Area left after pulling each boundary edge i -> i+1 inward by setbacks[i] (CCW boundary)."""
    lot = polygon(boundary)
    big = max(lot.bounds[2] - lot.bounds[0], lot.bounds[3] - lot.bounds[1]) * 4 + 10
    env = lot
    n = len(boundary)
    for i in range(n):
        a, b = boundary[i], boundary[(i + 1) % n]
        L = math.dist(a, b)
        ux, uy = (b[0] - a[0]) / L, (b[1] - a[1]) / L
        nx, ny = -uy, ux  # inward for CCW
        s = setbacks[i]
        p0 = (a[0] - ux * big + nx * s, a[1] - uy * big + ny * s)
        p1 = (b[0] + ux * big + nx * s, b[1] + uy * big + ny * s)
        half = Polygon([p0, p1, (p1[0] + nx * big, p1[1] + ny * big), (p0[0] + nx * big, p0[1] + ny * big)])
        env = env.intersection(half)
    return env


def drive_axis(site) -> tuple[float, float] | None:
    """Unit direction cars drive in: square to the road edge (None if the site has no road)."""
    road = next((e for e in site["edges"] if e["kind"] == "road"), None)
    if road is None:
        return None
    a, b = site["boundary"][road["a"]], site["boundary"][road["b"]]
    L = math.dist(a, b)
    return (-(b[1] - a[1]) / L, (b[0] - a[0]) / L)
