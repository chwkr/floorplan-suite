"""Plan fixes that reshape rooms: move one shared wall, re-derive the walls, put the openings back.

A plan's walls come from its room polygons (walls.derive_walls). A fix that changes a room changes the
polygons and derives the walls again; every door and window is put back on the wall that now runs through
the same point, with its hinge on the same side, so edits made in CAD survive the fix. Nothing here holds
a dimension: thicknesses come from the plan's own wall_types.
"""

from __future__ import annotations

import copy
import math

from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union

from . import geometry as g
from .walls import OUTSIDE, derive_walls, wall_length


def open_pairs(plan: dict) -> list[tuple[str, str]]:
    """Room pairs joined by a virtual wall (open plan), as the plan has them now."""
    return [(w["left"], w["right"]) for w in plan["walls"]
            if w["type"] == "virtual" and OUTSIDE not in (w["left"], w["right"])]


def centre_of(opening: dict, wall: dict) -> tuple[float, float]:
    a, u, _, _ = g.wall_frame(wall)
    return (a[0] + u[0] * opening["offset"], a[1] + u[1] * opening["offset"])


def hinge_point(door: dict, wall: dict) -> tuple[float, float] | None:
    if door.get("hinge") not in ("a", "b"):
        return None
    a, u, _, _ = g.wall_frame(wall)
    t = door["offset"] + (-1 if door["hinge"] == "a" else 1) * door["width"] / 2
    return (a[0] + u[0] * t, a[1] + u[1] * t)


def _along(wall: dict, pt) -> float:
    a, u, _, _ = g.wall_frame(wall)
    return (pt[0] - a[0]) * u[0] + (pt[1] - a[1]) * u[1]


def reattach(old_walls: list[dict], new_walls: list[dict], items: list[dict], sides) -> tuple[list[dict], list[str]]:
    """Openings moved onto the new walls by position. `sides(item, old_wall)` gives the pair of rooms it joins.
    Returns (kept, ids dropped because no wall joins those rooms any more)."""
    old = {w["id"]: w for w in old_walls}
    kept, lost = [], []
    for it in items:
        w0 = old[it["wall_id"]]
        c, hp = centre_of(it, w0), hinge_point(it, w0) if "hinge" in it else None
        pair = sides(it, w0)
        cands = [w for w in new_walls if {w["left"], w["right"]} == pair and w["type"] != "virtual"]
        if not cands:
            lost.append(it["id"])
            continue
        w = min(cands, key=lambda x: LineString([x["a"], x["b"]]).distance(Point(c)))
        L, half = wall_length(w), it["width"] / 2
        if L < it["width"]:
            lost.append(it["id"])
            continue
        new = dict(it, wall_id=w["id"], offset=g.mm(min(max(_along(w, c), half), L - half)))
        if hp is not None:
            new["hinge"] = "a" if _along(w, hp) < new["offset"] else "b"
        kept.append(new)
    return kept, lost


def rederive(plan: dict, rooms: dict[str, list[list[float]]], sanitary) -> tuple[dict, list[str]]:
    """A copy of the plan with these room polygons, walls derived again and openings put back.
    Returns (plan, ids of openings that no longer have a wall)."""
    out = copy.deepcopy(plan)
    for r in out["rooms"]:
        if r["id"] in rooms:
            r["polygon"] = rooms[r["id"]]
    thick = {t: v["thickness"] for t, v in plan["wall_types"].items() if t != "virtual"}
    walls = derive_walls(out["rooms"], thick, open_pairs=open_pairs(plan), sanitary=sanitary)
    doors, lost_d = reattach(plan["walls"], walls, plan["doors"], lambda d, w: {w["left"], w["right"]})
    wins, lost_w = reattach(plan["walls"], walls, plan["windows"], lambda x, w: {w["left"], w["right"]})
    out["walls"], out["doors"], out["windows"] = walls, doors, wins
    refresh_areas(out)
    return out, lost_d + lost_w


def refresh_areas(plan: dict) -> None:
    areas = g.plan_areas(plan)
    for r in plan["rooms"]:
        r["area_net_m2"], r["area_gross_m2"] = areas["rooms"][r["id"]]["net"], areas["rooms"][r["id"]]["gross"]
    plan["totals"] = {k: areas[k] for k in ("net_m2", "gross_m2", "covered_m2", "net_to_gross")}


def shared_edge(pa, pb) -> LineString | None:
    """The longest straight, axis-aligned piece of boundary two rooms share."""
    common = pa.boundary.intersection(pb.boundary)
    pieces = [x for x in getattr(common, "geoms", [common]) if isinstance(x, LineString) and x.length > g.EPS]
    pieces = [x for x in pieces if len(x.coords) == 2 and
              (abs(x.coords[0][0] - x.coords[1][0]) < g.EPS or abs(x.coords[0][1] - x.coords[1][1]) < g.EPS)]
    return max(pieces, key=lambda x: x.length) if pieces else None


def move_wall(plan: dict, grow: str, shrink: str, depth: float) -> dict[str, list[list[float]]] | None:
    """New polygons for `grow` and `shrink` when their shared wall moves `depth` into `shrink`, over the length
    they share. None when the strip is not wholly inside `shrink` or either room would split."""
    polys = {r["id"]: g.polygon(r["polygon"]) for r in plan["rooms"]}
    pa, pb = polys[grow], polys[shrink]
    edge = shared_edge(pa, pb)
    if edge is None:
        return None
    (x0, y0), (x1, y1) = edge.coords
    probe = Point((x0 + x1) / 2, (y0 + y1) / 2)
    if abs(x0 - x1) < g.EPS:          # vertical wall: move along x
        sign = 1 if pb.contains(Point(probe.x + 2 * g.EPS, probe.y)) else -1
        xs = sorted([x0, x0 + sign * depth])
        strip = box(xs[0], min(y0, y1), xs[1], max(y0, y1))
    else:
        sign = 1 if pb.contains(Point(probe.x, probe.y + 2 * g.EPS)) else -1
        ys = sorted([y0, y0 + sign * depth])
        strip = box(min(x0, x1), ys[0], max(x0, x1), ys[1])
    if strip.difference(pb).area > 1e-6:
        return None
    na, nb = unary_union([pa, strip]), pb.difference(strip)
    if na.geom_type != "Polygon" or nb.geom_type != "Polygon" or nb.area < 1e-6:
        return None
    return {grow: g.ring_of(na.simplify(0)), shrink: g.ring_of(nb.simplify(0))}


def push_side(plan: dict, rid: str, a, b, depth: float) -> dict[str, list[list[float]]] | None:
    """New polygons when the straight side a-b of room `rid` moves `depth` outward and every room along it gives up
    the strip (a corridor widened along its whole length). None when part of the strip is outside the plan or a
    room would split or vanish."""
    polys = {r["id"]: g.polygon(r["polygon"]) for r in plan["rooms"]}
    me = polys[rid]
    L = math.dist(a, b)
    if L < g.EPS:
        return None
    n = (-(b[1] - a[1]) / L, (b[0] - a[0]) / L)
    mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
    if me.contains(Point(mid[0] + n[0] * 2 * g.EPS, mid[1] + n[1] * 2 * g.EPS)):
        n = (-n[0], -n[1])                              # outward
    strip = Polygon([a, b, (b[0] + n[0] * depth, b[1] + n[1] * depth), (a[0] + n[0] * depth, a[1] + n[1] * depth)])
    givers = {k: p for k, p in polys.items() if k != rid and p.intersection(strip).area > 1e-6}
    if not givers or abs(sum(p.intersection(strip).area for p in givers.values()) - strip.area) > 1e-4:
        return None
    out = {rid: unary_union([me, strip]).simplify(0)}
    for k, p in givers.items():
        out[k] = p.difference(strip).simplify(0)
    if any(x.geom_type != "Polygon" or x.is_empty or x.area < 1e-6 or x.interiors for x in out.values()):
        return None
    return {k: g.ring_of(x) for k, x in out.items()}


def sides_of(room: dict) -> list[tuple]:
    """The straight sides of a room's outline, longest first."""
    ring = room["polygon"]
    return sorted(zip(ring, ring[1:] + ring[:1]), key=lambda s: -math.dist(*s))


def steps(shortfall: float, module: float, limit: int = 4) -> list[float]:
    """Wall moves to try: whole modules covering the shortfall, then one or more modules beyond (a search bound)."""
    first = max(1, math.ceil(shortfall / module - 1e-9))
    return [g.mm(k * module) for k in range(first, first + limit)]
