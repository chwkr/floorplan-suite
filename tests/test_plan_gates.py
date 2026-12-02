"""Plan gates: for each gate, one fix that works and one fix that is refused (and says why).

Base plans: the house-3bed example, and plans built (without fixes) from the condo-1bed and shop-small
zoning fixtures. Thresholds a test needs are set in small packs written to tmp_path that extend the real
ones; their values are test fixtures, not regulations.
"""

import copy

import pytest
import yaml

from floorplan_suite import gates
from floorplan_suite.plan import Openings, build_plan
from floorplan_suite.planfix import refresh_areas
from floorplan_suite.walls import derive_walls

from conftest import EXAMPLES, FIXTURES, PACKS, load_json

TEST_SOURCE = "test fixture (not a real regulation)"


# --------------------------------------------------------------------------- set-up


@pytest.fixture(scope="module")
def bases():
    out = {"house": {k: load_json(EXAMPLES / "house-3bed" / f"{k}.json") for k in ("programme", "site", "zoning", "plan")}}
    for name in ("condo-1bed", "shop-small"):
        d = {k: load_json(FIXTURES / "zoning" / name / f"{k}.json") for k in ("programme", "site", "zoning")}
        d["plan"], _ = build_plan(d["zoning"], d["programme"], d["site"], dirs=[PACKS], fix=False)
        out[name.split("-")[0]] = d
    return out


@pytest.fixture
def house(bases):
    return copy.deepcopy(bases["house"])


@pytest.fixture
def condo(bases):
    return copy.deepcopy(bases["condo"])


@pytest.fixture
def shop(bases):
    return copy.deepcopy(bases["shop"])


def rule(key, value, unit, building_types=("*",), room_types=("*",), category="egress", status="code"):
    return {key: {"category": category, "applies_to": {"building_types": list(building_types), "room_types": list(room_types)},
                  "value": value, "unit": unit, "source": TEST_SOURCE, "url": None, "status": status}}


def with_packs(docs, tmp_path, code=None, type_rules=None, type_extra=None):
    """Point the programme at test packs that extend its own code and type packs; returns the pack search path."""
    p = docs["programme"]["packs"]
    if code:
        (tmp_path / "codes").mkdir(exist_ok=True)
        pack = {"pack_kind": "code", "pack_id": "th-test", "pack_version": "0.0.1", "extends": p["code"]["id"],
                "researched": "2026-12-02", "review": {"status": "draft", "by": None, "date": None}, "rules": code}
        (tmp_path / "codes" / "th-test.yaml").write_text(yaml.safe_dump(pack, sort_keys=False))
        p["code"]["id"] = "th-test"
    if type_rules or type_extra:
        (tmp_path / "types").mkdir(exist_ok=True)
        base = p["type"]["id"]
        pack = {"pack_kind": "type", "pack_id": f"{base}-test", "pack_version": "0.0.1", "extends": base, "abstract": False,
                "description": "test pack", "building_types": [docs["programme"]["building_type"]],
                "researched": "2026-12-02", "review": {"status": "draft", "by": None, "date": None},
                **(type_extra or {}), "rules": type_rules or {}}
        (tmp_path / "types" / f"{base}-test.yaml").write_text(yaml.safe_dump(pack, sort_keys=False))
        p["type"]["id"] = f"{base}-test"
    return [tmp_path, PACKS]


def check(docs, name, dirs=None, **kw):
    ctx = {k: v for k, v in docs.items() if k != "plan"}
    rep = gates.run(docs["plan"], context=ctx, dirs=dirs or [PACKS], **kw)
    return [f for f in rep.findings if f.gate == name], rep


def fixes(docs, name, dirs=None, holds=True):
    """The dry run offers the fix, fix=True applies it, and the gate then holds."""
    dry, rep = check(docs, name, dirs)
    assert "fixable" in {f.outcome for f in dry}, dry
    assert not rep.changed
    found, rep = check(docs, name, dirs, fix=True)
    assert "fixed" in {f.outcome for f in found}, found
    after = dict(docs, plan=rep.doc)
    again, _ = check(after, name, dirs)
    if holds:
        assert all(f.outcome not in ("fail", "fixable") and f.would != "fail" for f in again), again
    return rep.doc, " ".join(f.message for f in found)


def refused(docs, name, dirs=None, why=""):
    """The gate does not hold, and its fix is refused with a reason; the plan is left as it was."""
    found, _ = check(docs, name, dirs, fix=True)
    bad = [f for f in found if f.outcome == "fail" or f.would == "fail"]
    assert bad and "fix refused" in bad[0].message and why in bad[0].message, found
    assert "fixed" not in {f.outcome for f in found}
    return bad[0].message


def drop(plan, *ids):
    plan["doors"] = [d for d in plan["doors"] if d["id"] not in ids]
    plan["windows"] = [w for w in plan["windows"] if w["id"] not in ids]


def door(plan, did):
    return next(d for d in plan["doors"] if d["id"] == did)


def wall(plan, wid):
    return next(w for w in plan["walls"] if w["id"] == wid)


def fill_wall(plan, wid, keep):
    """Widen opening `keep` until it fills its wall (between the jambs)."""
    from floorplan_suite.walls import wall_length
    L = wall_length(wall(plan, wid))
    o = next(x for x in plan["doors"] + plan["windows"] if x["id"] == keep)
    o["offset"], o["width"] = round(L / 2, 3), round(L - 2 * 0.15, 3)


# --------------------------------------------------------------------------- access


def test_reachability_adds_a_door(house):
    drop(house["plan"], "D-07")
    plan, msg = fixes(house, "reachability")
    assert "R-bed3" in msg and any(d["opens_into"] == "R-bed3" for d in plan["doors"])


def test_reachability_refused_when_no_wall_has_room(condo):
    drop(condo["plan"], "D-04")                     # the balcony door
    fill_wall(condo["plan"], "W-006", "G-01")       # the living room window takes the whole balcony wall
    refused(condo, "reachability", why="no reachable neighbour")


def test_private_access_adds_a_corridor_door(house):
    plan = house["plan"]
    drop(plan, "D-08")                               # bathroom from the corridor
    Openings(plan["walls"], plan["doors"], plan["windows"], 0.15).add_door("R-bed3", "R-bathroom", "R-bathroom",
                                                                         "internal", 0.8, 2.1)
    plan, msg = fixes(house, "private_access")
    assert "R-bathroom" in msg


def test_private_access_refused_when_the_door_fits_nowhere(house, tmp_path):
    plan = house["plan"]
    drop(plan, "D-08")
    Openings(plan["walls"], plan["doors"], plan["windows"], 0.15).add_door("R-bed3", "R-bathroom", "R-bathroom",
                                                                         "internal", 0.8, 2.1)
    dirs = with_packs(house, tmp_path, type_rules=rule("construction.door.leaf_width.sanitary", 3.0, "m",
                                                       category="construction", status="unverified"))
    refused(house, "private_access", dirs, why="no shared wall")


# --------------------------------------------------------------------------- rooms and corridors


def test_room_fit_moves_a_wall(house):
    r = next(x for x in house["programme"]["rooms"] if x["id"] == "R-dining")
    r["area_net_m2"]["min"] = 12.5                  # 11.99 m² now
    plan, msg = fixes(house, "room_fit")
    assert "moved the wall between R-dining and R-kitchen" in msg
    assert next(x for x in plan["rooms"] if x["id"] == "R-dining")["area_net_m2"] >= 12.5


def test_room_fit_refused_when_no_neighbour_can_give(house):
    next(x for x in house["programme"]["rooms"] if x["id"] == "R-bed3")["area_net_m2"]["min"] = 13.2
    refused(house, "room_fit", why="no neighbour of R-bed3")      # the corridor, bathroom and bed2 would fall short


def test_corridor_width_moves_a_side(house, tmp_path):
    docs = synthetic(house)                         # a straight corridor, 1.05 m clear, rooms along one side
    dirs = with_packs(docs, tmp_path, type_rules=rule("ergonomics.corridor.min_clear_width.dwelling", 1.2, "m",
                                                      ("house",), ("corridor",), "ergonomics", "unverified"))
    plan, msg = fixes(docs, "corridor_width", dirs)
    assert "moved the side of R-corridor" in msg


def test_corridor_width_refused_when_no_room_can_give(house, tmp_path):
    # the landing by the ensuite is 1.2 m deep too: only the ensuite could give it floor, and it would fall short
    dirs = with_packs(house, tmp_path, type_rules=rule("ergonomics.corridor.min_clear_width.dwelling", 1.2, "m",
                                                       ("house",), ("corridor",), "ergonomics", "unverified"))
    refused(house, "corridor_width", dirs, why="no neighbour of R-corridor")


# --------------------------------------------------------------------------- walls


def test_walls_closed_derives_the_walls_again(house):
    w = wall(house["plan"], "W-009")
    w["type"], w["thickness"] = "partition", house["plan"]["wall_types"]["partition"]["thickness"]
    plan, msg = fixes(house, "walls_closed")
    assert "derived the walls again" in msg
    assert len(plan["doors"]) == len(house["plan"]["doors"]) and len(plan["windows"]) == len(house["plan"]["windows"])


def test_walls_closed_refused_when_the_plan_and_packs_disagree(house):
    house["plan"]["wall_types"]["internal"]["thickness"] = 0.2
    refused(house, "walls_closed", why="decide which")


# --------------------------------------------------------------------------- egress


def egress(**values):
    out = {}
    units = {"egress.travel_distance.max": "m", "egress.dead_end.max_length": "m", "egress.exits.min_count": "count",
             "egress.exits.single_exit.max_load": "persons", "egress.door.swing_with_egress.min_load": "persons"}
    for k, v in values.items():
        key = "egress." + k.replace("__", ".")
        out |= rule(key, v, units[key], room_types=("corridor",) if "dead_end" in key else ("*",))
    return out


def test_exits_adds_one(house, tmp_path):
    dirs = with_packs(house, tmp_path, code=egress(exits__single_exit__max_load=2, exits__min_count=4))
    plan, msg = fixes(house, "exits", dirs)
    assert "added exit" in msg


def test_exits_refused_in_a_unit(condo, tmp_path):
    dirs = with_packs(condo, tmp_path, code=egress(exits__single_exit__max_load=1, exits__min_count=2))
    refused(condo, "exits", dirs, why="a unit's only way out is its entrance door")


def test_travel_distance_adds_an_exit(house, tmp_path):
    dirs = with_packs(house, tmp_path, code=egress(travel_distance__max=13.0))
    plan, msg = fixes(house, "travel_distance", dirs)
    assert "added exit" in msg


def test_travel_distance_refused_in_a_unit(condo, tmp_path):
    dirs = with_packs(condo, tmp_path, code=egress(travel_distance__max=1.0))
    refused(condo, "travel_distance", dirs, why="a unit's only way out")


def synthetic(house):
    """Living room at the street, a corridor along the east side running to the back wall, two bedrooms off it."""
    x, y = 2.0, 3.0

    def rect(x0, y0, x1, y1):
        return [[x + x0, y + y0], [x + x1, y + y0], [x + x1, y + y1], [x + x0, y + y1]]
    rooms = [{"id": "R-living", "room_type": "living", "name": "Living", "programme_room": "R-living", "zone_id": "Z-living",
              "polygon": rect(0, 0, 6.0, 4.2), "enclosed": True},
             {"id": "R-corridor", "room_type": "corridor", "name": "Corridor", "programme_room": None, "zone_id": "Z-corridor",
              "polygon": rect(6.0, 0, 7.2, 10.8), "enclosed": True},
             {"id": "R-bed2", "room_type": "bedroom", "name": "Bedroom 2", "programme_room": "R-bed2", "zone_id": "Z-bed2",
              "polygon": rect(0, 4.2, 6.0, 7.5), "enclosed": True},
             {"id": "R-bed3", "room_type": "bedroom", "name": "Bedroom 3", "programme_room": "R-bed3", "zone_id": "Z-bed3",
              "polygon": rect(0, 7.5, 6.0, 10.8), "enclosed": True}]
    plan = copy.deepcopy(house["plan"])
    thick = {t: v["thickness"] for t, v in plan["wall_types"].items() if t != "virtual"}
    plan["rooms"], plan["doors"], plan["windows"] = rooms, [], []
    plan["walls"] = derive_walls(rooms, thick, open_pairs=[("R-corridor", "R-living")])
    plan["circulation"] = [{"id": "C-corridor", "kind": "corridor", "room_id": "R-corridor", "clear_width": 1.05}]
    refresh_areas(plan)
    ops = Openings(plan["walls"], plan["doors"], plan["windows"], 0.15)
    ops.add_door("R-living", "outside", "R-living", "main_entry", 1.0, 2.1, near=(x + 3.0, y))
    for r in ("R-bed2", "R-bed3"):
        ops.add_door("R-corridor", r, r, "internal", 0.9, 2.1)
    return dict(house, plan=plan)


def test_dead_ends_adds_an_exit_at_the_end(house, tmp_path):
    docs = synthetic(house)
    dirs = with_packs(docs, tmp_path, code=egress(dead_end__max_length=3.0))
    plan, msg = fixes(docs, "dead_ends", dirs)
    assert "at the end of R-corridor" in msg


def test_dead_ends_refused_without_an_outside_wall(house, tmp_path):
    dirs = with_packs(house, tmp_path, code=egress(dead_end__max_length=1.0))
    refused(house, "dead_ends", dirs, why="no outside wall in R-corridor")


def test_egress_swing_turns_the_entrance_out(house, tmp_path):
    dirs = with_packs(house, tmp_path, code=egress(door__swing_with_egress__min_load=3))
    plan, msg = fixes(house, "egress_swing", dirs)
    assert door(plan, "D-01")["opens_into"] == "outside"


def test_egress_swing_refused_into_the_building_corridor(condo, tmp_path):
    dirs = with_packs(condo, tmp_path, code=egress(door__swing_with_egress__min_load=1))
    refused(condo, "egress_swing", dirs, why="building corridor outside the unit")


def test_door_clear_swings_the_door_back(house):
    door(house["plan"], "D-07")["opens_into"] = "R-corridor"
    plan, msg = fixes(house, "door_clear")
    assert door(plan, "D-07")["opens_into"] == "R-bed3"


def test_door_clear_refused_when_egress_needs_it(house, tmp_path):
    door(house["plan"], "D-07")["opens_into"] = "R-corridor"
    dirs = with_packs(house, tmp_path, code=egress(door__swing_with_egress__min_load=0.1))
    refused(house, "door_clear", dirs, why="must open with the way out")


def test_door_swings_rehangs_a_door(house):
    door(house["plan"], "D-05").update(offset=3.05, hinge="b")                          # laundry door to the corner
    door(house["plan"], "D-06").update(offset=1.2, hinge="b", opens_into="R-laundry")   # the back door swinging in
    plan, msg = fixes(house, "door_swings")
    assert "re-hung" in msg


def test_door_swings_refused_when_every_way_clashes(house):
    plan = house["plan"]
    twin = dict(door(plan, "D-07"), id="D-99")      # two doors in one place clash whichever way they hang
    plan["doors"].append(twin)
    refused(house, "door_swings", why="whichever way they are hung")


# --------------------------------------------------------------------------- windows


def test_habitable_windows_adds_one(house):
    drop(house["plan"], "G-11")
    plan, msg = fixes(house, "habitable_windows")
    assert "R-bed2" in msg


def test_habitable_windows_refused_without_an_outside_wall(condo):
    msg = refused(condo, "habitable_windows", why="R-bedroom-master")
    assert "no outside wall" in msg


def test_sanitary_windows_adds_one(house):
    drop(house["plan"], "G-08")
    plan, msg = fixes(house, "sanitary_windows", holds=False)   # R-bathroom has no outside wall either way
    assert "R-ensuite" in msg and any(w["room_id"] == "R-ensuite" for w in plan["windows"])


def test_sanitary_windows_refused_without_an_outside_wall(house):
    refused(house, "sanitary_windows", why="R-bathroom")


def test_window_climate_moves_a_west_window(house):
    drop(house["plan"], "G-09")                     # the master keeps only its west window, though it faces north too
    plan, msg = fixes(house, "window_climate")
    assert "moved west windows of R-master" in msg


def test_window_climate_keeps_a_west_window_that_cross_ventilates(house):
    found, _ = check(house, "window_climate")
    assert not [f for f in found if f.outcome == "fixable" or f.would == "fail"], found


def test_window_climate_refused_when_no_window_fits(house, tmp_path):
    drop(house["plan"], "G-09")
    wide = {}
    for k in ("habitable", "service", "sanitary"):
        wide |= rule(f"construction.window.width.{k}", 6.0, "m", category="construction", status="unverified")
    dirs = with_packs(house, tmp_path, type_rules=wide)
    refused(house, "window_climate", dirs, why="no room for a window")


def test_shading_pending_research_is_a_warning(house):
    found, _ = check(house, "window_climate")
    (f,) = [f for f in found if "shading" in f.message]
    assert f.outcome == "warn" and "pending research in th-mr55" in f.message and f.would is None


# --------------------------------------------------------------------------- a unit


def test_unit_entrance_moves_the_door_back(condo):
    door(condo["plan"], "D-01")["offset"] = 0.6
    plan, msg = fixes(condo, "unit_entrance")
    assert door(plan, "D-01")["offset"] == 1.5


def test_unit_entrance_refused_when_taken(condo):
    plan = condo["plan"]
    door(plan, "D-01")["offset"] = 0.6
    plan["windows"].append({"id": "G-99", "wall_id": "W-022", "kind": "casement", "offset": 1.8, "width": 0.6,
                            "sill": 0.9, "head": 2.1, "room_id": "R-kitchen"})
    refused(condo, "unit_entrance", why="taken by another opening")


def test_unit_fixed_removes_a_window_on_a_column(condo):
    condo["plan"]["windows"].append({"id": "G-99", "wall_id": "W-009", "kind": "louvre", "offset": 0.15, "width": 0.3,
                                     "sill": 1.6, "head": 2.1, "room_id": "R-bathroom"})
    plan, msg = fixes(condo, "unit_fixed")
    assert "removed G-99" in msg


def test_unit_fixed_refused_for_a_door_on_a_column(condo):
    condo["plan"]["doors"].append({"id": "D-99", "wall_id": "W-005", "kind": "swing", "offset": 0.3, "width": 0.6,
                                   "height": 2.1, "hinge": "a", "opens_into": "R-bathroom", "role": "service_entry"})
    refused(condo, "unit_fixed", why="no spot on W-005")


def test_balcony_door_adds_one(condo):
    drop(condo["plan"], "D-04")
    plan, msg = fixes(condo, "balcony_door")
    assert "from R-living" in msg


def test_balcony_door_refused_when_the_wall_is_full(condo):
    drop(condo["plan"], "D-04")
    fill_wall(condo["plan"], "W-006", "G-01")
    refused(condo, "balcony_door", why="no wall between R-balcony")


# --------------------------------------------------------------------------- the street and separate routes


def test_street_entrance_moves_to_the_road(shop):
    d = door(shop["plan"], "D-01")
    d.update(wall_id="W-017", offset=1.0, opens_into="R-storage")   # the customer door on the back wall of the store
    shop["plan"]["windows"] = [w for w in shop["plan"]["windows"] if w["wall_id"] != "W-017"]
    plan, msg = fixes(shop, "street_entrance")
    assert "street wall of R-display-zone" in msg


def test_street_entrance_refused_without_an_open_street_wall(shop):
    door(shop["plan"], "D-01").update(wall_id="W-017", offset=1.0, opens_into="R-storage")
    shop["plan"]["windows"] = [w for w in shop["plan"]["windows"] if w["wall_id"] != "W-017"]
    for e in shop["site"]["edges"]:
        if e["kind"] == "road":
            e["openings_allowed"] = False
    refused(shop, "street_entrance", why="has a street wall with room for a door")


def apart(entry_staff):
    return {"routes": {"separate": ["customer", "staff"], "entry": {"customer": "main", "staff": entry_staff},
                       "reach": {"customer": ["display_zone", "sales_floor", "counter"], "staff": ["*"]},
                       "must_not_cross": [["customer", "staff"]], "no_access_through": ["staff_wc"]}}


def test_routes_cross_adds_a_staff_entrance(shop, tmp_path):
    dirs = with_packs(shop, tmp_path, type_extra=apart("service"))
    plan, msg = fixes(shop, "routes_cross", dirs)
    assert "added staff entrance" in msg and any(d["role"] == "service_entry" for d in plan["doors"])


def test_routes_cross_refused_when_staff_share_the_main_door(shop, tmp_path):
    dirs = with_packs(shop, tmp_path, type_extra=apart("main"))
    refused(shop, "routes_cross", dirs, why="starts at the main entrance")


# --------------------------------------------------------------------------- packs and the builder


def test_ibc_values_are_warnings(house):
    house["programme"]["packs"]["code"]["id"] = "ibc-2021"
    found, _ = check(house, "travel_distance")
    (f,) = found
    assert f.outcome == "warn" and f.would == "pass" and "ibc-2021" in f.message


def test_thai_pending_keys_are_not_borrowed(shop):
    found, rep = check(shop, "exits")
    said = " ".join(f.message for f in found)
    assert "pending research in th-mr55" in said
    assert not any(v["key"].startswith("egress.exits.") for v in rep.values)    # no value from another code


def test_build_plan_applies_the_fixes(bases):
    c = bases["condo"]
    raw, _ = build_plan(c["zoning"], c["programme"], c["site"], dirs=[PACKS], fix=False)
    fixed, notes = build_plan(c["zoning"], c["programme"], c["site"], dirs=[PACKS])
    assert raw == c["plan"]
    rep = gates.run(fixed, context={k: v for k, v in c.items() if k != "plan"}, dirs=[PACKS])
    assert rep.count("fixable") == 0
