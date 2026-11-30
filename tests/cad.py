"""Edits a person makes in CAD, done with ezdxf (mm)."""

import math

from floorplan_suite import dxf_io as dx


def by_id(doc, element_id):
    return next(e for e in doc.modelspace() if dx._get_xdata(e).get("id") == element_id and e.dxftype() != "TEXT")


def stretch(doc, box, move):
    """AutoCAD STRETCH: every vertex, block and text inside the crossing window moves by `move`."""
    x0, y0, x1, y1 = box

    def hit(p):
        return x0 <= p[0] <= x1 and y0 <= p[1] <= y1

    for e in doc.modelspace():
        t = e.dxftype()
        if t == "LINE":
            for end in ("start", "end"):
                p = e.dxf.get(end)
                if hit(p):
                    e.dxf.set(end, (p.x + move[0], p.y + move[1], 0))
        elif t == "LWPOLYLINE":
            e.set_points([(x + move[0], y + move[1]) if hit((x, y)) else (x, y) for x, y in e.get_points("xy")], format="xy")
        elif t == "INSERT" and hit(e.dxf.insert):
            e.translate(*move, 0)


def wall_line(doc, wall_id):
    e = by_id(doc, wall_id)
    return e, (e.dxf.start.x, e.dxf.start.y), (e.dxf.end.x, e.dxf.end.y)


def stretch_wall(doc, wall_id, dist_mm):
    """Move a wall sideways (left of a->b if positive), dragging everything that stands on its centreline."""
    e, a, b = wall_line(doc, wall_id)
    L = math.dist(a, b)
    n = (-(b[1] - a[1]) / L, (b[0] - a[0]) / L)
    t = 150.0  # window margin: wide enough for the wall thickness
    box = (min(a[0], b[0]) - t, min(a[1], b[1]) - t, max(a[0], b[0]) + t, max(a[1], b[1]) + t)
    stretch(doc, box, (n[0] * dist_mm, n[1] * dist_mm))


def move(doc, element_id, dx_mm, dy_mm):
    by_id(doc, element_id).translate(dx_mm, dy_mm, 0)


def slide_along(doc, door_id, wall_id, dist_mm):
    _, a, b = wall_line(doc, wall_id)
    L = math.dist(a, b)
    move(doc, door_id, (b[0] - a[0]) / L * dist_mm, (b[1] - a[1]) / L * dist_mm)
