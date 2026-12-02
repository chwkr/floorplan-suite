"""What the fixed-envelope and street archetypes share: zoning.json assembly, scoring and ranking.

`linear` (zoning.py) searches with a trial plan and interior in the loop. The archetypes here are ranked by the
zoning gates first and by a trial plan and interior second: a layout plan or interior cannot finish is
still returned, and their own gates say what is missing.
"""

from __future__ import annotations

from . import geometry as g

TRIALS = 6      # trial plans and interiors per ranking: a search bound


def spec_of(inp, archetype: str) -> dict:
    return next(a for a in inp.type_pack.data["archetypes"] if a["id"] == archetype)


def make_zones(inp, frame, shapes: dict) -> list[dict]:
    """Zones from local polygons: programme room ids, and 'corridor' for circulation."""
    out = []
    for rid, poly in shapes.items():
        r = inp.rooms.get(rid)
        out.append({"id": "Z-" + (rid[2:] if r else rid), "kind": "room" if r else "circulation",
                    "zone_class": r["zone"] if r else "circulation", "room_ids": [rid] if r else [],
                    "polygon": frame.poly(poly), "area_m2": g.mm(poly.area),
                    "enclosed": inp.type_pack.data["room_types"][r["room_type"]]["enclosed"] if r else True})
    return out


def assemble(inp, site, env, applied, *, archetype, zones, entries, spine, routes, grid, placement, assumptions, refs) -> dict:
    from . import SCHEMA_VERSION
    from .zoning import envelope_doc
    return {
        "schema_version": SCHEMA_VERSION, "kind": "zoning", "units": inp.prog["units"],
        "refs": refs or {"programme": "programme.json", "site": "site.json"},
        "building_type": inp.bt, "north_deg": site["north_deg"],
        "module": {"value": inp.module, "provenance": inp.res.lookup("construction.module", inp.bt).provenance()},
        "setbacks_applied": applied, "envelope": envelope_doc(inp, site, env), "grid": grid, "archetype": archetype,
        "placement": placement, "zones": zones, "entries": entries, "spine": spine, "routes": routes, "leftover": [],
        "assumptions": [{"id": f"A-{i:02d}", "text": t, "source": s, "status": "to_confirm"}
                        for i, (t, s) in enumerate(assumptions, 1)],
    }


def zoning_badness(doc: dict, inp, site: dict, dirs=None) -> tuple:
    """Zoning gates first (failures, then how far zone classes miss), then the trial plan and interior."""
    from .evals import gate_outcomes
    from .gates import run
    got = gate_outcomes(run(doc, context={"programme": inp.prog, "site": site}, dirs=dirs))
    return sum(v in ("fail", "would_fail", "fixable") for v in got.values()), got


def rank(docs: list[dict], inp, site: dict, dirs=None) -> list[dict]:
    """Best first. `docs` come in score order, which breaks ties."""
    from .zonefix import downstream
    keyed = []
    for n, d in enumerate(docs):
        bad, _ = zoning_badness(d, inp, site, dirs)
        keyed.append((bad, n, d))
    keyed.sort(key=lambda k: k[:2])
    best, out = keyed[0][0], []
    for bad, n, d in keyed:
        later = 99
        if bad == best and len(out) < TRIALS and not any(o[1] == 0 for o in out):     # stop at the first that goes all the way
            later = sum(v for k, v in downstream(d, inp.prog, site, dirs).items() if not k.startswith("zoning."))
        out.append((bad, later, n, d))
    return [o[3] for o in sorted(out, key=lambda o: o[:3])]


def route_list(inp, entries: list[dict], zones: list[dict], lines: dict[str, tuple[str, list]]) -> list[dict]:
    """Routes of the programme; a route whose own entry does not exist uses the main one. lines: entry kind -> (from, polyline)."""
    zone_of = {r: z["id"] for z in zones for r in z["room_ids"]}
    by = {e["kind"]: e for e in entries}
    out = []
    for r in inp.prog["routes"]["separate"]:
        kind = r["entry"] if r["entry"] in by else "main"
        if kind in lines:
            frm, line = lines[kind]
            out.append({"name": r["name"], "from": frm, "to": by[kind]["id"], "polyline": line,
                        "zones": [zone_of[x] for x in r["reaches"] if x in zone_of]})
    return out


def side_towards(frame, inp, zones, klass: str, north: float, default) -> str:
    """Compass side of the footprint on which a zone class sits, across the front."""
    from .zoning import compass
    ps = [g.polygon(z["polygon"]).centroid for z in zones if z["zone_class"] == klass and z["enclosed"]]
    if not ps:
        return compass(default, north)
    all_ = [g.polygon(z["polygon"]) for z in zones if z["enclosed"]]
    cx = sum(p.centroid.x * p.area for p in all_) / sum(p.area for p in all_)
    cy = sum(p.centroid.y * p.area for p in all_) / sum(p.area for p in all_)
    d = (sum(p.x for p in ps) / len(ps) - cx, sum(p.y for p in ps) / len(ps) - cy)
    s = d[0] * frame.eu[0] + d[1] * frame.eu[1]
    return compass(frame.eu if s >= 0 else (-frame.eu[0], -frame.eu[1]), north)


__all__ = ["assemble", "make_zones", "rank", "route_list", "side_towards", "spec_of", "zoning_badness"]
