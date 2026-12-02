"""Zoning-stage gates (adjacency, routes, envelope, zone areas, leftover, archetype checks) and zonefix.

House cases start from the hand-designed example; condo and shop cases from small fixtures written by
`fps zoning` (tests/fixtures/zoning/), so no test here runs the slow archetype search.
"""

import copy

import pytest

from floorplan_suite import gates
from floorplan_suite.stagefiles import load_json

from conftest import EXAMPLES, FIXTURES

ZF = FIXTURES / "zoning"


@pytest.fixture
def house():
    d = EXAMPLES / "house-3bed"
    return {s: load_json(d / f"{s}.json") for s in ("site", "programme", "zoning")}


def case(name):
    d = ZF / name
    return {s: load_json(d / f"{s}.json") for s in ("site", "programme", "zoning")}


def check(docs, *, fix=False, zoning=None):
    return gates.run(zoning or docs["zoning"], context={"programme": docs["programme"], "site": docs["site"]}, fix=fix)


def found(report, gate):
    return [f for f in report.findings if f.gate == gate]


def zone(doc, zid):
    return next(z for z in doc["zones"] if z["id"] == zid)


# ---------------------------------------------------------------- adjacency


def test_adjacency_reports_both_kinds_of_broken_pair(house):
    prog = house["programme"]
    prog["adjacency"]["must_touch"].append(["R-master", "R-kitchen"])       # far apart in the example
    prog["adjacency"]["never_touch"].append(["R-living", "R-dining"])       # they share a wall
    out = {f.message for f in found(check(house), "adjacency")}
    assert any("must touch" in m and "R-master/R-kitchen" in m for m in out)
    assert any("R-living/R-dining" in m for m in out)


# ---------------------------------------------------------------- routes


def test_crossing_routes_fail_and_are_led_round_with_fix(house):
    house = _tuned(house)     # zone areas on target: fix=True has only the routes to mend
    service = next(r for r in house["zoning"]["routes"] if r["name"] == "service")
    service["polyline"] = [[13.9, 0], [9.0, 1.5], [13.9, 1.5], [13.9, 17.1], [12.8, 17.1]]   # through the guest path
    (f,) = found(check(house), "routes_cross")
    assert f.outcome == "fixable" and "cross outside" in f.message
    fixed = check(house, fix=True)
    assert [x.outcome for x in found(fixed, "routes_cross")] == ["fixed"]
    assert [x.outcome for x in found(check(house, zoning=fixed.doc), "routes_cross")] == ["pass"]


# ---------------------------------------------------------------- envelope


def test_building_outside_the_setbacks_is_moved_back(house):
    house = _tuned(house)
    before = {z["id"]: z["polygon"] for z in house["zoning"]["zones"]}
    gates._move_building(house["zoning"], (0.6, 0.0))           # 0.6 m past the east setback
    (f,) = found(check(house), "zones_in_envelope")
    assert f.outcome == "fixable" and "-0.6, 0 m" in f.message
    fixed = check(house, fix=True)
    assert found(fixed, "zones_in_envelope")[0].outcome == "fixed"
    assert {z["id"]: z["polygon"] for z in fixed.doc["zones"]} == before


def test_building_too_big_for_the_envelope_fails(house):
    house = _tuned(house)
    z = zone(house["zoning"], "Z-living")
    z["polygon"] = [[x + (1.0 if x > 12 else 0.0), y] for x, y in z["polygon"]]   # wider than the envelope allows
    (f,) = found(check(house), "zones_in_envelope")
    assert f.outcome == "fail" and "Z-living" in f.refs           # no move brings it inside: not even fixable


def test_unit_zone_over_a_shaft_is_cut_round_it():
    docs = case("condo-1bed")
    shaft = docs["site"]["unit"]["shafts"][0]
    k = zone(docs["zoning"], "Z-kitchen")
    k["polygon"] = [[0.0, 7.05], [4.2, 7.05], [4.2, 8.4], [0.0, 8.4]]        # drawn over the shaft in the corner
    (f,) = found(check(docs), "zones_in_envelope")
    assert f.outcome == "fixable" and "Z-kitchen" in f.refs
    fixed = check(docs, fix=True)
    assert found(fixed, "zones_in_envelope")[0].outcome == "fixed"
    from floorplan_suite import geometry as g
    assert g.polygon(zone(fixed.doc, "Z-kitchen")["polygon"]).intersection(g.polygon(shaft)).area < 1e-6


# ---------------------------------------------------------------- zone areas and zonefix


def test_zone_areas_names_the_classes_and_rooms_that_miss(house):
    (f,) = found(check(house), "zone_areas")
    assert f.outcome == "warn" and f.would == "fail"                     # area rules of the house pack are unverified
    assert "public" in f.message and "R-living" in f.refs and "layout" not in f.refs


def _tuned(house):
    """The example with each room's target set to its own net area: every zone class is exactly on target."""
    from floorplan_suite import zonecheck as zc
    from floorplan_suite.packs import load_pack
    prog, doc = house["programme"], house["zoning"]
    ctx = gates.Context(doc=doc, stage="zoning", others={"programme": prog, "site": house["site"]}, fix=False, dirs=None)
    net = zc.net_areas(doc["zones"], prog, load_pack("type", prog["packs"]["type"]["id"]), zc.thicknesses(ctx.lookup), house["site"])
    by = {z["room_ids"][0]: net.rooms[z["id"]] for z in doc["zones"] if z["room_ids"] and z["enclosed"]}
    for r in prog["rooms"]:
        if r["id"] in by:
            r["area_net_m2"]["target"] = round(by[r["id"]], 3)
    return house


def test_zonefix_moves_a_wall_back_into_tolerance(house):
    house = _tuned(house)
    for zid in ("Z-dining", "Z-kitchen"):        # the dining/kitchen wall two modules into the kitchen
        z = zone(house["zoning"], zid)
        z["polygon"] = [[x, 12.0 if abs(y - 11.4) < 1e-9 else y] for x, y in z["polygon"]]
    (f,) = found(check(house), "zone_areas")
    assert f.would == "fail" and "service" in f.message
    fixed = check(house, fix=True)
    (f,) = found(fixed, "zone_areas")
    assert f.outcome == "fixed" and "within 5 %" in f.message
    assert max(y for _, y in zone(fixed.doc, "Z-dining")["polygon"]) == pytest.approx(11.4)
    assert found(check(house, zoning=fixed.doc), "zone_areas")[0].would == "pass"


def test_zonefix_refuses_when_only_a_worse_building_would_fit(house):
    # the example is 8-10 % over in every class; shrinking the private wing needs new outline corners or a master
    # below its range, so no move is accepted and nothing changes
    before = copy.deepcopy(house["zoning"])
    report = check(house, fix=True)
    (f,) = found(report, "zone_areas")
    assert f.outcome == "warn" and "no wall move mends it" in f.message
    assert report.doc["zones"] == before["zones"]


# ---------------------------------------------------------------- leftover


def test_floor_belonging_to_no_zone_is_given_to_a_neighbour(house):
    house["zoning"]["zones"] = [z for z in house["zoning"]["zones"] if z["id"] != "Z-bathroom"]
    house["programme"]["rooms"] = [r for r in house["programme"]["rooms"] if r["id"] != "R-bathroom"]
    house["programme"]["routes"]["separate"][1]["reaches"].remove("R-bathroom")
    house = _tuned(house)
    out = found(check(house), "leftover")
    assert any(f.outcome == "fixable" and "belongs to no zone" in f.message for f in out)
    fixed = check(house, fix=True)
    assert any(f.outcome == "fixed" for f in found(fixed, "leftover"))
    assert not any("belongs to no zone" in f.message for f in found(check(house, zoning=fixed.doc), "leftover"))


# ---------------------------------------------------------------- archetype gates


def test_archetype_gates_say_info_for_another_archetype(house):
    r = check(house)
    for name in ("street_front", "counter_between", "facade_rooms", "wet_rooms"):
        assert [f.outcome for f in found(r, name)] == ["info"]


def test_shop_display_faces_the_street_and_counter_sits_between():
    docs = case("shop-small")
    r = check(docs)
    assert [f.would for f in found(r, "street_front")] == ["pass"]
    assert [f.would for f in found(r, "counter_between")] == ["pass"]


def test_shop_display_away_from_the_street_fails():
    docs = case("shop-small")
    a, b = zone(docs["zoning"], "Z-display-zone"), zone(docs["zoning"], "Z-storage")
    a["polygon"], b["polygon"] = b["polygon"], a["polygon"]
    (f,) = found(check(docs), "street_front")
    assert f.outcome == "fail" and f.refs == ["R-display-zone"]


def test_counter_cut_off_from_the_back_fails():
    docs = case("shop-small")
    c = zone(docs["zoning"], "Z-counter")
    back = [zone(docs["zoning"], z) for z in ("Z-storage", "Z-staff-wc")]
    from floorplan_suite import geometry as g
    from shapely.ops import unary_union
    rest = g.polygon(c["polygon"]).difference(unary_union([g.polygon(z["polygon"]) for z in back]).buffer(0.3, join_style="mitre"))
    c["polygon"] = g.ring_of(rest)
    (f,) = found(check(docs), "counter_between")
    assert f.outcome == "fail" and "the back" in f.message


def test_condo_facade_and_wet_rooms_are_reported():
    docs = case("condo-1bed")
    r = check(docs)
    (f,) = found(r, "facade_rooms")
    assert f.would == "fail" and f.refs == ["R-bedroom-master"]       # a 4.2 m facade: the living room has it
    (w,) = found(r, "wet_rooms")
    assert w.would == "fail" and w.refs == ["R-bathroom"]               # bathroom at the facade, shaft at the back


def test_wet_room_next_to_a_shaft_passes():
    docs = case("condo-1bed")
    bath = zone(docs["zoning"], "Z-bathroom")
    from floorplan_suite import geometry as g
    x0, y0, x1, y1 = g.polygon(bath["polygon"]).bounds
    docs["site"]["unit"]["shafts"].append([[x0, y1], [x0 + 0.6, y1], [x0 + 0.6, y1 + 0.6], [x0, y1 + 0.6]])
    (w,) = found(check(docs), "wet_rooms")
    assert w.would == "pass"


# ---------------------------------------------------------------- shapes, circulation, module


def test_rooms_that_cannot_hold_their_furniture_are_named():
    (f,) = found(check(case("condo-1bed")), "room_shapes")
    assert f.would == "fail" and sorted(f.refs) == ["R-kitchen", "R-living"]


def test_circulation_fit_only_judges_a_unit(house):
    (f,) = found(check(case("condo-1bed")), "circulation_fit")
    assert f.would == "pass" and "partitions" in f.message
    (h,) = found(check(house), "circulation_fit")
    assert h.outcome == "info" and not h.applies


def test_balcony_takes_the_party_line_but_its_depth_is_on_the_module():
    docs = case("condo-1bed")
    assert [f.outcome for f in found(check(docs), "module")] == ["pass"]      # flush with the surveyed party wall
    b = zone(docs["zoning"], "Z-balcony")
    b["polygon"] = [[x, -1.2 if abs(y + 1.05) < 1e-9 else y] for x, y in b["polygon"]]   # 0.15 m off the module
    (f,) = found(check(docs), "module")
    assert f.outcome == "fail" and "Z-balcony" in f.message
