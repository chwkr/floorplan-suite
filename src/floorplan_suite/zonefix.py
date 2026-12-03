"""Auto-fix for a solved zoning: move straight walls by one module at a time.

A move takes a strip one module deep off one edge of a room and gives it to whatever lies across that
edge: the neighbouring zones, or the open ground outside. Moves are chosen greedily to bring the zone
classes within tolerance of the programme, or to mend adjacency. A move is refused if a room leaves its area range or loses
its min_dims rectangle, if an adjacency pair breaks, if floor becomes unusable, or if any gate of a
trial plan or interior gets worse, or if a room moves further past its own target (an undersized master is
never shrunk to make up for an oversized bedroom). Floor is never handed to the corridor, and the outline
gets no new corners: that would meet the number with a worse building. The result is used only if
the whole goal is reached.
"""

from __future__ import annotations

import copy

from itertools import chain

from shapely.geometry import LineString, Polygon, box
from shapely.ops import unary_union

from . import geometry as g
from . import zonecheck as zc

MAX_MOVES = 60      # search bound, not a design value
MAX_TRIALS = 40     # trial plans per fix: the costly part


def holds_rect(shape, short: float, long: float) -> bool:
    """An axis-aligned rectangle short x long (either way round) fits inside the shape."""
    if not short:
        return True
    parts = [p for p in getattr(shape, "geoms", [shape]) if not p.is_empty]
    for p in parts:
        grown = p.buffer(g.EPS, join_style="mitre")
        xs = sorted({g.mm(x) for x, _ in p.exterior.coords})
        ys = sorted({g.mm(y) for _, y in p.exterior.coords})
        for w, h in ((short, long), (long, short)):
            for x in {v for c in xs for v in (c, g.mm(c - w))}:
                for y in {v for c in ys for v in (c, g.mm(c - h))}:
                    if grown.contains(box(x, y, x + w, y + h)):
                        return True
    return False


def edge_moves(zones: list[dict], m: float):
    """(zone id, new polygons by zone id, moved edge, shift vector) for every edge that can move in by a module."""
    polys = {z["id"]: g.polygon(z["polygon"]) for z in zones}
    for z in zones:
        if z["kind"] != "room" or not z["enclosed"]:
            continue
        ring = z["polygon"]
        for a, b in zip(ring, ring[1:] + ring[:1]):
            L = LineString([a, b]).length
            if L < m - g.EPS:
                continue
            ux, uy = (b[0] - a[0]) / L, (b[1] - a[1]) / L
            shift = (-uy * m, ux * m)                       # inward: rings are CCW
            strip = Polygon([a, b, (b[0] + shift[0], b[1] + shift[1]), (a[0] + shift[0], a[1] + shift[1])])
            me = polys[z["id"]]
            if not me.buffer(g.EPS).contains(strip):
                continue
            rest = clean(me.difference(strip))
            if rest is None:
                continue
            edge = LineString([a, b])
            new, ok, shared = {z["id"]: rest}, True, 0.0
            for other, p in polys.items():
                part = p.boundary.intersection(edge) if other != z["id"] else LineString()
                if part.length < g.EPS:
                    continue
                shared += part.length
                x0, y0, x1, y1 = part.bounds
                piece = box(min(x0, x0 + shift[0]), min(y0, y0 + shift[1]), max(x1, x1 + shift[0]), max(y1, y1 + shift[1]))
                grown = clean(p.union(piece))
                if grown is None or abs(piece.area - part.length * m) > 1e-3:
                    ok = False
                    break
                new[other] = grown
            if ok and (shared < g.EPS or abs(shared - L) < g.EPS):
                yield z["id"], new, (a, b), shift


def outline_moves(zones: list[dict], m: float):
    """The same for a whole straight side of the building: every room along it gives up the strip."""
    polys = {z["id"]: g.polygon(z["polygon"]) for z in zones}
    open_ = {z["id"] for z in zones if not z["enclosed"]}
    out = clean(unary_union(list(polys.values())))
    if out is None:
        return
    ring = g.ring_of(out)
    for a, b in zip(ring, ring[1:] + ring[:1]):
        L = LineString([a, b]).length
        shift = (-(b[1] - a[1]) / L * m, (b[0] - a[0]) / L * m)
        strip = Polygon([a, b, (b[0] + shift[0], b[1] + shift[1]), (a[0] + shift[0], a[1] + shift[1])])
        new = {}
        for k, p in polys.items():
            if p.intersection(strip).area > 1e-6:
                new[k] = clean(p.difference(strip))
        if new and not any(p is None or k in open_ for k, p in new.items()):
            yield next(iter(new)), new, (a, b), shift


def corners(zones: list[dict]) -> int:
    out = clean(unary_union([g.polygon(z["polygon"]) for z in zones]))
    return len(out.exterior.coords) if out is not None else 10 ** 6


def clean(p):
    p = p.buffer(0).simplify(0)
    return p if p.geom_type == "Polygon" and not p.interiors and p.area > 0 else None


def apply_move(doc: dict, new: dict, edge, shift) -> dict:
    doc = copy.deepcopy(doc)
    for z in doc["zones"]:
        if z["id"] in new:
            p = new[z["id"]]
            ring = [[g.mm(x), g.mm(y)] for x, y in g.ring_of(p)]
            z["polygon"] = ring
            z["area_m2"] = g.mm(p.area)
    line = LineString(edge)
    for e in doc["entries"]:
        if line.distance(g.point(e["point"])) < g.EPS:
            old = list(e["point"])
            e["point"] = [g.mm(old[0] + shift[0]), g.mm(old[1] + shift[1])]
            for r in doc["routes"]:
                if r["to"] == e["id"]:
                    r["polyline"][-1] = list(e["point"])
                    if len(r["polyline"]) > 2 and line.length and abs(r["polyline"][-2][0] - old[0]) > g.EPS \
                            and abs(r["polyline"][-2][1] - old[1]) > g.EPS:
                        r["polyline"][-2] = list(r["polyline"][-2])
    return doc


def _severity(outcome: str) -> int:
    return {"fail": 3, "would_fail": 3, "warn": 1}.get(outcome, 0)


def downstream(doc: dict, prog: dict, site: dict, dirs=None) -> dict[str, int]:
    """How bad every gate of this zoning, its trial plan and its trial interior is (higher is worse)."""
    from .evals import gate_outcomes
    from .gates import run
    from .interior import build_interior
    from .plan import PlanError, build_plan
    docs = {"programme": prog, "site": site, "zoning": doc}
    out = {f"zoning.{k}": _severity(v) for k, v in gate_outcomes(run(doc, context=docs, dirs=dirs)).items()}
    try:
        docs["plan"], _ = build_plan(doc, prog, site, dirs=dirs, fix=False)
        out |= {f"plan.{k}": _severity(v)
                for k, v in gate_outcomes(run(docs["plan"], context=docs, dirs=dirs, check_only=True)).items()}
        docs["interior"], _ = build_interior(docs["plan"], prog, dirs=dirs, site=site, fix=False)
        out |= {f"interior.{k}": _severity(v)
                for k, v in gate_outcomes(run(docs["interior"], context=docs, dirs=dirs, check_only=True)).items()}
    except PlanError:
        out["plan.error"] = 9
    return out


def fix(doc: dict, prog: dict, site: dict, type_pack, thick: dict, tol: float, passage: float,
        goal: str = "areas", dirs=None) -> tuple[dict, int] | None:
    """(fixed zoning, walls moved), or None if the goal cannot be reached.

    goal: 'areas' (every zone class within tolerance) or 'adjacency' (every must_touch and never_touch pair).
    """
    rooms = {r["id"]: r for r in prog["rooms"]}
    target = {r["id"]: r["area_net_m2"] for r in prog["rooms"]}
    m = doc["module"]["value"]
    adj = prog["adjacency"]

    def measure(zones):
        net = zc.net_areas(zones, prog, type_pack, thick, site)
        dev = {k: 100 * (a / t - 1) for k, (a, t) in zc.class_areas(zones, prog, net).items() if t}
        over = sum(max(0.0, abs(d) - tol) for d in dev.values())
        rel = sum(abs(net.rooms[z["id"]] / target[z["room_ids"][0]]["target"] - 1) for z in zones if z["room_ids"] and z["enclosed"])
        return net, (breaks(zones) if goal == "adjacency" else over), rel

    def breaks(zones):
        by = {r: g.polygon(z["polygon"]) for z in zones for r in z["room_ids"]}

        def touch(a, b):
            return a in by and b in by and by[a].boundary.intersection(by[b].boundary).length >= g.EPS
        return sum(not touch(*p) for p in adj["must_touch"]) + sum(touch(*p) for p in adj["never_touch"])

    def state(zones, net):
        """Per room: outside its range by how much, beyond tolerance of its own target, min_dims lost, unusable strips."""
        out = {}
        for z in zones:
            if z["kind"] != "room" or not z["enclosed"]:
                continue
            r, a = rooms[z["room_ids"][0]], net.rooms[z["id"]]
            b, d = r["area_net_m2"], r["min_dims"]
            off = max(0.0, abs(100 * (a / b["target"] - 1)) - tol)
            out[z["id"]] = (max(0.0, b["min"] - a, a - b["max"]), off, not holds_rect(net.shapes[z["id"]], d["short_side"], d["long_side"]),
                            g.narrow_parts(net.shapes[z["id"]], passage).area)
        return out

    net, over, rel = measure(doc["zones"])
    if over <= 1e-9:
        return doc, 0
    base = downstream(doc, prog, site, dirs)
    trials = moves = 0
    dead: set = set()
    while over > 1e-9 and moves < MAX_MOVES:
        was, was_breaks = state(doc["zones"], net), breaks(doc["zones"])
        cands = []
        was_corners = corners(doc["zones"])
        circ = sum(z["area_m2"] for z in doc["zones"] if z["kind"] == "circulation")
        for _zid, new, edge, shift in chain(edge_moves(doc["zones"], m), outline_moves(doc["zones"], m)):
            sig = tuple(sorted((k, p.wkt) for k, p in new.items()))
            if sig in dead:
                continue
            nd = apply_move(doc, new, edge, shift)
            if corners(nd["zones"]) > was_corners or \
                    sum(z["area_m2"] for z in nd["zones"] if z["kind"] == "circulation") > circ + 1e-6:
                continue
            nnet, nover, nrel = measure(nd["zones"])
            if nover < over - 1e-6:
                cands.append((nover + 0.5 * nrel, sig, nd, nnet, nover, nrel))
        cands.sort(key=lambda c: c[:2])
        for _, sig, nd, nnet, nover, nrel in cands:
            now = state(nd["zones"], nnet)
            worse = any(n[0] > w[0] + 1e-6 or n[1] > w[1] + 1e-6 or n[2] > w[2] or n[3] > w[3] + 1e-6
                        for k, w in was.items() for n in [now[k]])
            if worse or breaks(nd["zones"]) > was_breaks:
                dead.add(sig)
                continue
            trials += 1
            if trials > MAX_TRIALS:
                return None
            got = downstream(nd, prog, site, dirs)
            if any(v > base.get(k, 0) for k, v in got.items()):   # any gate, at any stage
                dead.add(sig)
                continue
            doc, net, over, rel, moves = nd, nnet, nover, nrel, moves + 1
            break
        else:
            return None
    return (doc, moves) if over <= 1e-9 else None
