"""What a zoning will really give: net areas, partitions, leftover floor and ways through the zones.

Shared by the stage 1 solvers and the zoning gates. Walls come from walls.derive_walls with the packs'
thicknesses. A unit's boundary is the clear inside face of its shell, so a zone edge on the shell, a
column or a shaft has no wall of its own to lose area to; every other edge is a wall centreline.
"""

from __future__ import annotations

from dataclasses import dataclass

from shapely.geometry import LineString
from shapely.ops import unary_union

from . import geometry as g
from .walls import OUTSIDE, derive_walls

WALLS = ("external", "internal", "partition")


@dataclass
class Net:
    rooms: dict[str, float]     # zone id -> net m2
    shapes: dict[str, object]   # zone id -> net polygon
    partitions: float           # floor under walls inside the building (m2)
    bands: object               # every solid wall, as one geometry


def thicknesses(lookup) -> dict[str, float] | None:
    """Wall thicknesses from a rule lookup (key -> rule or None)."""
    rules = {t: lookup(f"construction.wall.{t}.thickness") for t in WALLS}
    return {t: r.value for t, r in rules.items()} if all(rules.values()) else None


def zone_types(zones: list[dict], prog: dict) -> dict[str, str]:
    rt = {r["id"]: r["room_type"] for r in prog["rooms"]}
    return {z["id"]: rt.get(z["room_ids"][0], "") if z["room_ids"] else "corridor" for z in zones}


def zone_walls(zones: list[dict], prog: dict, type_pack, thick: dict[str, float]) -> list[dict]:
    """Walls the zones imply, between zone ids (open-plan pairs have none)."""
    types = zone_types(zones, prog)
    open_types = {frozenset(p) for p in type_pack.data["adjacency"].get("open_plan", [])}
    spec = type_pack.data["room_types"]
    ids = [z["id"] for z in zones if z["kind"] != "open"]
    pairs = [(a, b) for a in ids for b in ids if a < b and frozenset({types[a], types[b]}) in open_types]
    wet = [i for i in ids if spec.get(types[i], {}).get("sanitary")]
    return derive_walls([z for z in zones if z["kind"] != "open"], thick, open_pairs=pairs, sanitary=wet)


def unit_fixed(site: dict | None) -> list:
    """Columns and shafts of a unit as polygons (none for a lot)."""
    if not site or site.get("envelope_type") != "unit":
        return []
    return [g.polygon(p) for p in site["unit"]["columns"] + site["unit"]["shafts"]]


def unit_floor(site: dict):
    """Clear floor of a unit: the boundary less columns and shafts."""
    return g.polygon(site["boundary"]).difference(unary_union(unit_fixed(site)))


def net_areas(zones: list[dict], prog: dict, type_pack, thick: dict[str, float], site: dict | None = None) -> Net:
    walls = zone_walls(zones, prog, type_pack, thick)
    if site and site.get("envelope_type") == "unit":
        shell = unit_floor(site).boundary.buffer(g.EPS)
        walls = [w for w in walls if not shell.contains(LineString([w["a"], w["b"]]))]
    bands = unary_union(list(g.wall_bands(walls).values()))
    shapes = {z["id"]: g.polygon(z["polygon"]).difference(bands) for z in zones}
    inside = [b for i, b in g.wall_bands(walls).items()
              if OUTSIDE not in next((w["left"], w["right"]) for w in walls if w["id"] == i)]
    enclosed = unary_union([g.polygon(z["polygon"]) for z in zones if z["enclosed"]])
    return Net({k: s.area for k, s in shapes.items()}, shapes, unary_union(inside).intersection(enclosed).area, bands)


def class_areas(zones: list[dict], prog: dict, net: Net) -> dict[str, tuple[float, float]]:
    """Net area and programme target of the enclosed rooms, per zone class (open rooms are not floor area)."""
    target = {r["id"]: r["area_net_m2"]["target"] for r in prog["rooms"]}
    out: dict[str, tuple[float, float]] = {}
    for z in zones:
        if z["enclosed"] and z["kind"] == "room" and all(r in target for r in z["room_ids"]):
            a, t = out.get(z["zone_class"], (0.0, 0.0))
            out[z["zone_class"]] = (a + net.rooms[z["id"]], t + sum(target[r] for r in z["room_ids"]))
    return out


def class_misses(classes: dict[str, tuple[float, float]], tol_pct: float) -> dict[str, float]:
    """Zone class -> deviation in percent, for the classes further than the tolerance from the programme."""
    dev = {k: 100 * (a / t - 1) for k, (a, t) in classes.items() if t}
    return {k: d for k, d in dev.items() if abs(d) > tol_pct + 1e-6}


def total_miss(classes: dict[str, tuple[float, float]]) -> float:
    a, t = (sum(v[i] for v in classes.values()) for i in (0, 1))
    return 100 * (a / t - 1) if t else 0.0
