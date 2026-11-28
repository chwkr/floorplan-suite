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


def net_polygon(room_ring: Sequence[Pt], walls: Iterable[tuple[Pt, Pt, float]]):
    """Room centreline polygon minus the half-walls around it: the net usable floor."""
    bands = [wall_band(a, b, t) for a, b, t in walls if t > 0]
    room = polygon(room_ring)
    return room.difference(unary_union(bands)) if bands else room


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
