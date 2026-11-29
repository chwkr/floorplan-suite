"""Walls from room polygons: split every room edge where another room's vertex touches it,
give each piece the rooms on its two sides, merge collinear pieces with the same sides,
and type each wall by the hierarchy (external / internal / partition / virtual).

Which pairs are open (no wall) and which rooms are sanitary come from the type pack;
thicknesses come from the construction rules. Nothing here holds a dimension.
"""

from __future__ import annotations

import math
from typing import Iterable, Sequence

from shapely.geometry import LineString, Point, Polygon

from .geometry import mm

OUTSIDE = "outside"


def _key(p) -> tuple[float, float]:
    return (round(p[0], 3), round(p[1], 3))


def wall_kind(left: str, right: str, *, open_rooms: set[str], open_pairs: set[frozenset],
              sanitary: set[str]) -> str:
    """Wall type between two sides (room ids or 'outside').

    virtual: an open (non-enclosed) room against outside, or an open-plan pair;
    external: anything against outside or against an open room;
    partition: a sanitary room against another room; internal: the rest.
    """
    pair = {left, right}
    if OUTSIDE in pair and pair & open_rooms:
        return "virtual"
    if frozenset(pair) in open_pairs:
        return "virtual"
    if OUTSIDE in pair or pair & open_rooms:
        return "external"
    if pair & sanitary:
        return "partition"
    return "internal"


def derive_walls(rooms: Sequence[dict], thickness: dict[str, float], *, open_pairs: Iterable[Iterable[str]] = (),
                 sanitary: Iterable[str] = ()) -> list[dict]:
    """Walls for rooms [{id, polygon, enclosed}] (centreline polygons, CCW).

    Returns plan.schema walls with ids W-001... in a stable order (by start point y, x).
    `thickness` maps wall type -> thickness; virtual walls are 0.
    """
    polys = {r["id"]: Polygon(r["polygon"]) for r in rooms}
    open_rooms = {r["id"] for r in rooms if not r["enclosed"]}
    pairs = {frozenset(p) for p in open_pairs}
    sanitary = set(sanitary)

    def room_at(pt) -> str:
        for k, p in polys.items():
            if p.contains(Point(pt)):
                return k
        return OUTSIDE

    verts = sorted({_key(p) for r in rooms for p in r["polygon"]})
    atoms = set()
    for r in rooms:
        ring = r["polygon"]
        for i in range(len(ring)):
            a, b = ring[i], ring[(i + 1) % len(ring)]
            line = LineString([a, b])
            cuts = sorted({0.0, line.length, *[line.project(Point(p)) for p in verts if line.distance(Point(p)) < 1e-6]})
            for t0, t1 in zip(cuts, cuts[1:]):
                if t1 - t0 < 1e-6:
                    continue
                p0, p1 = line.interpolate(t0), line.interpolate(t1)
                atoms.add(tuple(sorted([_key((p0.x, p0.y)), _key((p1.x, p1.y))])))

    def sides(a, b):
        mx, my = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
        dx, dy = b[0] - a[0], b[1] - a[1]
        L = math.hypot(dx, dy)
        nx, ny = -dy / L * 0.01, dx / L * 0.01  # left normal
        return room_at((mx + nx, my + ny)), room_at((mx - nx, my - ny))

    segs = [[a, b, *sides(a, b)] for a, b in atoms]
    # merge collinear consecutive pieces with the same sides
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
        if left == OUTSIDE and right == OUTSIDE:
            continue
        t = wall_kind(left, right, open_rooms=open_rooms, open_pairs=pairs, sanitary=sanitary)
        walls.append({"id": f"W-{n:03d}", "type": t, "a": list(a), "b": list(b),
                      "thickness": 0.0 if t == "virtual" else thickness[t], "left": left, "right": right})
    return walls


def find_wall(walls: Sequence[dict], r1: str, r2: str, pt) -> dict:
    """The wall between r1 and r2 that passes through pt."""
    for w in walls:
        if {w["left"], w["right"]} == {r1, r2} and LineString([w["a"], w["b"]]).distance(Point(pt)) < 1e-6:
            return w
    raise KeyError(f"no wall between {r1} and {r2} at {tuple(pt)}")


def walls_between(walls: Sequence[dict], r1: str, r2: str) -> list[dict]:
    return [w for w in walls if {w["left"], w["right"]} == {r1, r2}]


def offset_on(wall: dict, pt) -> float:
    """Distance along the wall from a to pt (mm)."""
    return mm(math.dist(wall["a"], pt))


def wall_length(wall: dict) -> float:
    return math.dist(wall["a"], wall["b"])
