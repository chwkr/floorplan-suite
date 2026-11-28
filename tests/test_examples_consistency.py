"""Cross-file consistency of the hand-written house-3bed example.

Schema-valid is not enough: ids must resolve between stages, polygons must be closed and
valid, building geometry must sit on the module from the grid origin, and the numbers
must agree with each other.
"""

import math

import pytest
from shapely.geometry import LineString
from shapely.ops import unary_union

from floorplan_suite import geometry as g
from floorplan_suite.packs import load_blocks, load_pack

from conftest import PACKS

TOL = 0.002  # m2 / m tolerance for rounded values


def all_building_points(house):
    z, p, i = house["zoning"], house["plan"], house["interior"]
    pts = [pt for zone in z["zones"] for pt in zone["polygon"]]
    pts += z["envelope"]["polygon"]
    pts += [pt for room in p["rooms"] for pt in room["polygon"]]
    pts += [w["a"] for w in p["walls"]] + [w["b"] for w in p["walls"]]
    return pts


# ---------------------------------------------------------------- polygons


def test_polygons_are_closed_valid_ccw(house):
    rings = [house["site"]["boundary"], house["zoning"]["envelope"]["polygon"]]
    rings += [z["polygon"] for z in house["zoning"]["zones"]]
    rings += [r["polygon"] for r in house["plan"]["rooms"]]
    for ring in rings:
        assert not g.has_closing_duplicate(ring), "closure is implicit; do not repeat the first point"
        poly = g.polygon(ring)
        assert poly.is_valid and poly.area > 0
        assert g.is_ccw(ring)


def test_geometry_on_module_from_grid_origin(house):
    z = house["zoning"]
    module, origin = z["module"]["value"], z["grid"]["origin"]
    off = [pt for pt in all_building_points(house) if not g.point_on_module(pt, module, origin)]
    assert off == []
    for span in z["grid"]["x_spans"] + z["grid"]["y_spans"]:
        assert g.on_module(span, module)


def test_grid_spans_within_type_pack_limits(house):
    pack = load_pack("type", house["programme"]["packs"]["type"]["id"], [PACKS]).data["grid"]
    for span in house["zoning"]["grid"]["x_spans"] + house["zoning"]["grid"]["y_spans"]:
        assert pack["span_min"]["value"] <= span <= pack["span_max"]["value"]


def test_lengths_have_mm_precision(house):
    for pt in all_building_points(house):
        for v in pt:
            assert abs(v * 1000 - round(v * 1000)) < 1e-6


# ---------------------------------------------------------------- site / envelope


def test_envelope_respects_setbacks(house):
    site, z = house["site"], house["zoning"]
    boundary = g.polygon(site["boundary"])
    env = g.polygon(z["envelope"]["polygon"])
    assert boundary.contains(env)
    applied = {s["edge"]: s["distance"] for s in z["setbacks_applied"]}
    for edge in site["edges"]:
        a, b = site["boundary"][edge["a"]], site["boundary"][edge["b"]]
        dist = LineString([a, b]).distance(env)
        assert applied[edge["id"]] == edge["setback"]
        assert dist >= edge["setback"] - g.EPS, edge["id"]
    assert math.isclose(env.area, z["envelope"]["area_m2"], abs_tol=TOL)


def test_open_space_ratio_consistent(house):
    site_area = g.area(house["site"]["boundary"])
    covered = house["plan"]["totals"]["covered_m2"]
    open_pct = 100 * (site_area - covered) / site_area
    assert open_pct >= 30  # th-mr55 starter value (unverified); example should not rely on a breach


# ---------------------------------------------------------------- programme <-> zoning <-> plan


def test_programme_has_required_rooms_from_type_pack(house):
    prog = house["programme"]
    pack = load_pack("type", prog["packs"]["type"]["id"], [PACKS]).data
    have = {r["room_type"] for r in prog["rooms"]}
    assert set(pack["programme"]["required"]) <= have
    assert prog["checkpoint"]["status"] == "approved"


def test_programme_ids_and_counts(house):
    prog = house["programme"]
    ids = [r["id"] for r in prog["rooms"]]
    assert len(ids) == len(set(ids))
    bedrooms = [r for r in prog["rooms"] if r["room_type"] in ("bedroom", "bedroom_master")]
    assert len(bedrooms) == 3
    carport = next(r for r in prog["rooms"] if r["room_type"] == "carport")
    assert carport["required_blocks"]["car_sedan"] == prog["capacity"]["vehicles"] == 2
    for pairs in prog["adjacency"].values():
        for a, b in pairs:
            assert a in ids and b in ids
    for route in prog["routes"]["separate"]:
        assert set(route["reaches"]) <= set(ids)
    total = sum(r["area_net_m2"]["target"] for r in prog["rooms"] if r["room_type"] != "carport")
    assert math.isclose(total, prog["totals"]["net_m2"], abs_tol=TOL)


def test_zoning_covers_programme_and_tiles_without_overlap(house):
    prog_ids = {r["id"] for r in house["programme"]["rooms"]}
    zones = house["zoning"]["zones"]
    zoned = {rid for z in zones for rid in z["room_ids"]}
    assert zoned == prog_ids
    polys = [g.polygon(z["polygon"]) for z in zones]
    for z, p in zip(zones, polys):
        assert math.isclose(p.area, z["area_m2"], abs_tol=TOL)
    for i in range(len(polys)):
        for j in range(i + 1, len(polys)):
            assert polys[i].intersection(polys[j]).area < 1e-6, (zones[i]["id"], zones[j]["id"])
    footprint = unary_union(polys)
    env = g.polygon(house["zoning"]["envelope"]["polygon"])
    assert g.contains(env, footprint)
    assert house["zoning"]["leftover"] == []
    assert footprint.area == pytest.approx(sum(p.area for p in polys), abs=1e-6)


def test_zoning_adjacency_matches_programme(house):
    zone_of = {rid: z for z in house["zoning"]["zones"] for rid in z["room_ids"]}
    adj = house["programme"]["adjacency"]
    for a, b in adj["must_touch"]:
        assert g.touches_along(zone_of[a]["polygon"], zone_of[b]["polygon"]) >= 0.9, (a, b)
    for a, b in adj["never_touch"]:
        assert g.touches_along(zone_of[a]["polygon"], zone_of[b]["polygon"]) == 0, (a, b)


def test_zoning_refs_resolve(house):
    z = house["zoning"]
    zone_ids = {x["id"] for x in z["zones"]}
    ap_ids = {a["id"] for a in house["site"]["access_points"]}
    entry_ids = {e["id"] for e in z["entries"]}
    assert all(e["zone_id"] in zone_ids for e in z["entries"])
    assert set(z["spine"]["zones"]) <= zone_ids
    for route in z["routes"]:
        assert route["from"] in ap_ids and route["to"] in entry_ids
        assert set(route["zones"]) <= zone_ids
    kinds = {e["kind"] for e in z["entries"]}
    assert {"main", "service"} <= kinds


def test_plan_rooms_match_zoning(house):
    zones = {z["id"]: z for z in house["zoning"]["zones"]}
    prog_ids = {r["id"] for r in house["programme"]["rooms"]}
    for room in house["plan"]["rooms"]:
        assert room["zone_id"] in zones
        assert room["polygon"] == zones[room["zone_id"]]["polygon"]
        assert room["programme_room"] is None or room["programme_room"] in prog_ids


def test_plan_areas_net_and_gross(house):
    plan = house["plan"]
    walls = [(w["a"], w["b"], w["thickness"]) for w in plan["walls"]]
    prog = {r["id"]: r for r in house["programme"]["rooms"]}
    for room in plan["rooms"]:
        gross = g.area(room["polygon"])
        net = g.net_polygon(room["polygon"], walls).area
        assert math.isclose(room["area_gross_m2"], gross, abs_tol=TOL), room["id"]
        assert math.isclose(room["area_net_m2"], net, abs_tol=TOL), room["id"]
        assert room["area_net_m2"] < room["area_gross_m2"]
        if room["programme_room"]:
            band = prog[room["programme_room"]]["area_net_m2"]
            assert band["min"] <= room["area_net_m2"] <= band["max"], room["id"]
    t = plan["totals"]
    enclosed_net = sum(r["area_net_m2"] for r in plan["rooms"] if r["enclosed"])
    assert math.isclose(t["net_m2"], enclosed_net, abs_tol=0.01)
    assert t["net_m2"] < t["gross_m2"] < t["covered_m2"]
    assert math.isclose(t["net_to_gross"], t["net_m2"] / t["gross_m2"], abs_tol=0.001)


# ---------------------------------------------------------------- walls / openings


def test_walls_closed_and_consistent(house):
    plan = house["plan"]
    types = plan["wall_types"]
    rooms = {r["id"]: r for r in plan["rooms"]}
    ids = [w["id"] for w in plan["walls"]]
    assert len(ids) == len(set(ids))
    for w in plan["walls"]:
        assert w["thickness"] == types[w["type"]]["thickness"], w["id"]
        assert w["left"] != w["right"]
        for side in (w["left"], w["right"]):
            assert side == "outside" or side in rooms
        if "outside" in (w["left"], w["right"]) and w["type"] != "virtual":
            assert w["type"] == "external"
    # closed geometry: every room boundary is exactly covered by walls (incl. virtual edges)
    for rid, room in rooms.items():
        boundary = g.polygon(room["polygon"]).exterior
        mine = unary_union([LineString([w["a"], w["b"]]) for w in plan["walls"] if rid in (w["left"], w["right"])])
        assert boundary.symmetric_difference(mine).length < 1e-6, rid


def test_doors_and_windows_fit_their_walls(house):
    plan = house["plan"]
    walls = {w["id"]: w for w in plan["walls"]}
    for o in plan["doors"] + plan["windows"]:
        w = walls[o["wall_id"]]
        length = math.dist(w["a"], w["b"])
        assert o["width"] / 2 <= o["offset"] <= length - o["width"] / 2, o["id"]
        assert w["type"] != "virtual", o["id"]
    for d in plan["doors"]:
        w = walls[d["wall_id"]]
        assert d["opens_into"] in (w["left"], w["right"]), d["id"]
    for win in plan["windows"]:
        w = walls[win["wall_id"]]
        assert w["type"] == "external" and "outside" in (w["left"], w["right"]), win["id"]
        assert win["room_id"] in (w["left"], w["right"])
    roles = {d["role"] for d in plan["doors"]}
    assert {"main_entry", "service_entry"} <= roles


def test_every_room_is_reachable(house):
    """Graph of doors + virtual walls from outside reaches every room."""
    plan = house["plan"]
    walls = {w["id"]: w for w in plan["walls"]}
    links = [(walls[d["wall_id"]]["left"], walls[d["wall_id"]]["right"]) for d in plan["doors"]]
    links += [(w["left"], w["right"]) for w in plan["walls"] if w["type"] == "virtual"]
    seen, todo = {"outside"}, ["outside"]
    while todo:
        cur = todo.pop()
        for a, b in links:
            for x, y in ((a, b), (b, a)):
                if x == cur and y not in seen:
                    seen.add(y)
                    todo.append(y)
    assert {r["id"] for r in plan["rooms"]} <= seen


# ---------------------------------------------------------------- interior


def test_interior_items_inside_rooms_no_overlap(house):
    plan, interior = house["plan"], house["interior"]
    rooms = {r["id"]: r for r in plan["rooms"]}
    walls = [(w["a"], w["b"], w["thickness"]) for w in plan["walls"]]
    feet = []
    for it in interior["items"]:
        assert it["room_id"] in rooms
        fp = g.rect_footprint(it["insert"], it["w"], it["d"], it["rotation_deg"])
        net = g.net_polygon(rooms[it["room_id"]]["polygon"], walls)
        assert g.contains(net, fp), it["id"]
        feet.append((it["id"], fp))
    for i in range(len(feet)):
        for j in range(i + 1, len(feet)):
            assert feet[i][1].intersection(feet[j][1]).area < 1e-6, (feet[i][0], feet[j][0])


def test_interior_blocks_and_placeholders(house):
    interior = house["interior"]
    libs = [lib["id"] for lib in interior["block_libraries"]]
    blocks = load_blocks(libs, [PACKS])
    warned = {w.get("ref") for w in interior["warnings"] if w["code"] == "BLOCK_MISSING"}
    for it in interior["items"]:
        if it["placeholder"]:
            assert it["block"] not in blocks and it["library"] is None
            assert it["id"] in warned, "every placeholder needs a warning"
        else:
            assert it["block"] in blocks, it["id"]
            _lib, blk = blocks[it["block"]]
            assert (it["w"], it["d"]) == (blk["w"], blk["d"]), it["id"]


def test_interior_meets_programme_required_blocks(house):
    prog = {r["id"]: r for r in house["programme"]["rooms"]}
    counts: dict[tuple[str, str], int] = {}
    for it in house["interior"]["items"]:
        counts[(it["room_id"], it["block"])] = counts.get((it["room_id"], it["block"]), 0) + 1
    for rid, room in prog.items():
        for blk, n in room["required_blocks"].items():
            assert counts.get((rid, blk), 0) >= n, (rid, blk)
