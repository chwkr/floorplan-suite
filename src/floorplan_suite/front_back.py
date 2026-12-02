"""front_back: bands from the street to the back (the type pack's archetypes[].bands).

    v ^   store | WC         last band: the largest room, the others beside it at full depth
      |  ---------------
      |   sales   [counter]  a middle band: the largest room, the others nested in its back corner
      |   ---- open ----
      |   display            first band: across the whole front
      +------------------> u (street)

Every depth and nest size on the module is tried; layouts are scored by how far zone classes and rooms are
from their targets, and the best are ranked by the gates. Outer walls stay inside the lot: where the setback is
less than half a wall, the centreline moves in by that much.
"""

from __future__ import annotations

from itertools import product

import shapely
from shapely.geometry import box

from . import archetypes as A
from . import geometry as g

KEEP = 24      # best-scored layouts ranked by the gates: a search bound
REACH = 4      # modules either side of a target depth that are tried: a search bound


def _road_frame(inp, site, env):
    from .zoning import Frame, ZoningError, _axis
    road = next((e for e in site["edges"] if e["kind"] == "road"), None)
    if road is None:
        raise ZoningError("front_back needs street frontage: the site has no road edge")
    b = site["boundary"]
    minx, miny, maxx, maxy = env.bounds
    if abs(env.area - (maxx - minx) * (maxy - miny)) > 1e-3:
        raise ZoningError("front_back needs a rectangular, axis-aligned buildable envelope")
    eu = _axis((b[road["b"]][0] - b[road["a"]][0], b[road["b"]][1] - b[road["a"]][1]))
    ev = (-eu[1], eu[0])
    inner = env.intersection(g.polygon(b).buffer(-inp.t_ext / 2, join_style="mitre"))
    x0, y0, x1, y1 = inner.bounds
    origin = (x0 if eu[0] + ev[0] > 0 else x1, y0 if eu[1] + ev[1] > 0 else y1)
    w, d = (x1 - x0, y1 - y0) if eu[0] else (y1 - y0, x1 - x0)
    return Frame(origin, eu, ev), w, d, road


def solve(inp, site, env, applied, *, private_side="auto", variants=1, refs=None, dirs=None):
    from .zoning import ZoningError, compass
    frame, W_free, D_free, road = _road_frame(inp, site, env)
    m, spec, rooms = inp.module, A.spec_of(inp, "front_back"), inp.rooms
    n_u, n_v = int(W_free / m + 1e-6), int(D_free / m + 1e-6)
    bands = []
    for types in spec["bands"]:
        ids = sorted((r for r in rooms if rooms[r]["room_type"] in types), key=lambda r: -rooms[r]["area_net_m2"]["target"])
        if ids:
            bands.append(ids)
    lost = sorted(set(rooms) - {r for b in bands for r in b})
    if lost:
        raise ZoningError(f"front_back has no band for {', '.join(lost)}")
    floor = sum(max(r["area_net_m2"]["min"], r["min_dims"]["short_side"] * r["min_dims"]["long_side"]) for r in rooms.values())
    if floor > n_u * n_v * m * m:
        raise ZoningError(f"the rooms need at least {floor:.1f} m² net; the envelope holds {n_u * n_v * m * m:.1f} m²")
    if private_side != "auto":
        sides = [s for s in (0, 1) if compass(frame.eu if s else (-frame.eu[0], -frame.eu[1]), site["north_deg"]) == private_side]
        if not sides:
            raise ZoningError("private side must be across the street frontage")
    else:
        sides = [1, 0]
    tol = inp.res.lookup("layout.zone_area.tolerance", inp.bt).value
    target = {r: rooms[r]["area_net_m2"]["target"] for r in rooms}
    ex, half = inp.t_ext / 2, inp.t_int / 2
    prefer = inp.prog["adjacency"].get("prefer_near", [])

    def fits(rid, w, d):
        md = rooms[rid]["min_dims"]
        return min(w, d) + 1e-9 >= md["short_side"] and max(w, d) + 1e-9 >= md["long_side"]

    def band_options(k, ids, n):
        """(depth in modules, {room: (u0, u1, v0, v1) in modules}, net areas) of one band, n modules wide."""
        last = k == len(bands) - 1
        want = sum(target[r] for r in ids) / (n * m - 2 * ex) + ex + half
        out = []
        for d in range(max(1, round(want / m) - REACH), round(want / m) + REACH + 1):
            v_in = (ex if k == 0 else 0.0 if not last else half) + (ex if last else half if k == len(bands) - 2 else 0.0)
            depth = d * m - v_in
            full = n * m - 2 * ex
            if len(ids) == 1:
                if fits(ids[0], full, depth):
                    out.append((d, {}, {ids[0]: full * depth}))
                continue
            if len(ids) > 2:
                raise ZoningError("front_back places at most two rooms side by side in a band")
            main, other = ids
            for w in range(1, n):
                for dd in ([d] if last else range(1, d)):
                    ow, od = w * m - ex - half, (depth if last else dd * m - (half if k == len(bands) - 2 else 0.0))
                    mw = full - ow - 2 * half
                    band = rooms[other]["area_net_m2"]
                    if not fits(other, ow, od) or not band["min"] <= ow * od <= band["max"]:
                        continue
                    if min(mw, depth - (0 if last else od)) < inp.corridor_clear:
                        continue
                    if not (fits(main, mw, depth) or (not last and fits(main, full, depth - od))):
                        continue
                    out.append((d, {other: (w, dd)}, {other: ow * od, main: full * depth - ow * od - (2 * half * depth if last else 0)}))
        return out

    found = []
    for n in range(n_u, 0, -1):
        gap = W_free - n * m
        if n < n_u and gap < 2 * inp.corridor_clear:     # a strip beside the building nobody could use
            continue
        opts = [band_options(k, ids, n) for k, ids in enumerate(bands)]
        for combo in product(*opts):
            D = sum(c[0] for c in combo)
            if D > n_v:
                continue
            nets = {r: a for c in combo for r, a in c[2].items()}
            if any(not rooms[r]["area_net_m2"]["min"] <= a <= rooms[r]["area_net_m2"]["max"] for r, a in nets.items()):
                continue
            cl: dict[str, list[float]] = {}
            for r, a in nets.items():
                x = cl.setdefault(rooms[r]["zone"], [0.0, 0.0])
                x[0] += a
                x[1] += target[r]
            over = sum(max(0.0, 100 * abs(a / t - 1) - tol) for a, t in cl.values())
            score = sum(abs(nets[r] / target[r] - 1) for r in nets) + over
            found.append((round(score, 3), n_u - n, n, D, combo))
    if not found:
        raise ZoningError(f"no front_back layout fits the {W_free:g} x {D_free:g} m left inside the setbacks and walls")
    found.sort(key=lambda f: f[:2])
    docs = []
    for score, _, n, D, combo in found[:KEEP]:
        for flip in product(sides, repeat=sum(1 for b in bands if len(b) > 1)):
            shapes, v, f = {}, 0.0, iter(flip)
            for k, (ids, (d, nest, _)) in enumerate(zip(bands, combo)):
                whole = box(0, v, n * m, v + d * m)
                for other, (w, dd) in nest.items():
                    u0 = (n - w) * m if next(f) else 0.0
                    piece = box(u0, v + (d - dd) * m, u0 + w * m, v + d * m)
                    whole = whole.difference(piece)
                    shapes[other] = piece
                shapes[ids[0]] = whole
                v += d * m
            shapes = {r: shapely.set_precision(s, 1e-3) for r, s in shapes.items()}   # no slivers from float widths
            if any(s.geom_type != "Polygon" for s in shapes.values()):
                continue
            far = sum(1 for a, b in prefer if shapes[a].boundary.intersection(shapes[b].boundary).length < g.EPS)
            docs.append((round(score + 0.05 * far, 3), len(docs), n, D, shapes))
    docs.sort(key=lambda x: x[:2])
    made = [_doc(inp, site, env, applied, frame, road, bands, n, D, W_free, shapes, score, refs)
            for score, _, n, D, shapes in docs[:KEEP]]
    ranked = A.rank([d for d, _ in made], inp, site, dirs)
    out = []
    for i, d in enumerate(ranked[:max(1, variants)], 1):
        d["placement"].update(option=i, options=min(len(ranked), max(1, variants)))
        out.append((d, next(nt for x, nt in made if x is d)))
    return out


def _doc(inp, site, env, applied, frame, road, bands, n, D, W_free, shapes, score, refs):
    from .zoning import Frame, compass, grid_doc
    m, north = inp.module, site["north_deg"]
    off = g.mm((W_free - n * m) / 2) if W_free - n * m < 2 * inp.corridor_clear else 0.0
    fr = Frame((g.mm(frame.origin[0] + off * frame.eu[0]), g.mm(frame.origin[1] + off * frame.eu[1])), frame.eu, frame.ev)
    order = [r for b in bands for r in b]
    zones = A.make_zones(inp, fr, {r: shapes[r] for r in order})
    zid = {r: "Z-" + r[2:] for r in order}
    lead, uc, notes = bands[0][0], g.mm(n * m / 2), []
    entries = [{"id": "E-main", "kind": "main", "zone_id": zid[lead], "point": fr.pt(uc, 0.0)}]
    aps = site["access_points"]
    ap = next((a for k in ("pedestrian", "shared", "vehicle") for a in aps if a["kind"] == k), aps[0] if aps else None)
    lines = {}
    if ap:
        lines["main"] = (ap["id"], [list(ap["point"]), fr.pt(uc, 0.0)])
    else:
        notes.append("the site has no access point: no routes drawn")
    back = max(bands[-1], key=lambda r: shapes[r].area)
    wants = [r for r in inp.prog["routes"]["separate"] if r["entry"] == "service"]
    sap = next((a for a in aps if a["kind"] in ("service", "shared") and a["edge"] != road["id"]), None)
    if wants and sap:      # reachable from another edge than the street
        u0, v0, u1, v1 = shapes[back].bounds
        pt = fr.pt(g.mm((u0 + u1) / 2), v1)
        entries.append({"id": "E-service", "kind": "service", "zone_id": zid[back], "point": pt})
        lines["service"] = (sap["id"], [list(sap["point"]), pt])
    elif wants:
        notes.append(f"{', '.join(r['name'] for r in wants)} route uses the main entry: no way to the back of the building")
    u0, _, u1, _ = shapes[back].bounds
    stop = g.mm(sum(b - a for a, b in [(min(shapes[r].bounds[1] for r in ids), max(shapes[r].bounds[3] for r in ids)) for ids in bands[:-1]]))
    spine_zones = [zid[lead]] + [zid[r] for b in bands[1:-1] for r in b[:1]]
    spine = {"polyline": [fr.pt(uc, 0.0), fr.pt(uc, stop)], "width": g.mm(inp.corridor_clear), "zones": spine_zones}
    pts = [p for z in zones for p in z["polygon"]]
    lo = [min(p[k] for p in pts) for k in (0, 1)]
    grid = grid_doc(inp, pts)
    grid["origin"] = [g.mm(lo[0]), g.mm(lo[1])]
    front = compass((-fr.ev[0], -fr.ev[1]), north)
    side = A.side_towards(fr, inp, zones, "service", north, fr.eu)
    placement = {"front": front, "private_side": side, "service_side": compass(fr.ev, north), "option": 1, "options": 1,
                 "score": score, "footprint": {"width": g.mm(n * m), "depth": g.mm(D * m)}, "wings": {}}
    for k, ids in enumerate(bands):
        y = [shapes[r].bounds for r in ids]
        placement["wings"][f"band_{k + 1}"] = g.mm(max(b[3] for b in y) - min(b[1] for b in y))
    said = [(f"front_back archetype: {' / '.join(', '.join(inp.rooms[r]['name'].lower() for r in b) for b in bands)} from the {front} "
             f"(street) to the back.", "fps zoning"),
            (f"Footprint {n * m:g} x {D * m:g} m on the {m:g} m module, outer wall faces inside the lot.", "fps zoning")]
    said += [(x[0].upper() + x[1:] + ".", "fps zoning") for x in notes]
    return A.assemble(inp, site, env, applied, archetype="front_back", zones=zones, entries=entries, spine=spine,
                      routes=A.route_list(inp, entries, zones, lines), grid=grid, placement=placement, assumptions=said, refs=refs), notes
