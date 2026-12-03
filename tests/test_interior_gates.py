"""Interior gates: for each gate, one fix that works and one fix that is refused (and says why).

Bases: the house-3bed pipeline example's interior (furnished by fps interior), and interiors built from the condo-1bed and shop-small zoning
fixtures. A broken interior is made by moving one item; a refusal by a small test pack written to tmp_path that
extends the real ones (its values are test fixtures, not real sizes or regulations).
"""

import copy
import math

import pytest
import yaml

from floorplan_suite import gates
from floorplan_suite.interior import Furnisher, build_interior, front_dir
from floorplan_suite.interiorgates import footprint, moves, walk_problems
from floorplan_suite.plan import build_plan

from conftest import EXAMPLES, FIXTURES, PACKS, load_json

TEST_SOURCE = "test fixture (not a real size or regulation)"


# --------------------------------------------------------------------------- set-up


@pytest.fixture(scope="module")
def bases():
    pipe = EXAMPLES / "house-3bed-pipeline"   # furnished by fps interior; its site is the house-3bed one
    out = {"house": {k: load_json(pipe / f"{k}.json") for k in ("programme", "plan", "interior")}
           | {"site": load_json(EXAMPLES / "house-3bed" / "site.json")}}
    for name in ("condo-1bed", "shop-small"):
        d = {k: load_json(FIXTURES / "zoning" / name / f"{k}.json") for k in ("programme", "site", "zoning")}
        d["plan"], _ = build_plan(d["zoning"], d["programme"], d["site"], dirs=[PACKS], fix=False)
        d["interior"], _ = build_interior(d["plan"], d["programme"], dirs=[PACKS], site=d["site"])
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


def check(docs, name, dirs=None, **kw):
    ctx = {k: v for k, v in docs.items() if k != "interior"}
    rep = gates.run(docs["interior"], context=ctx, dirs=dirs or [PACKS], **kw)
    return [f for f in rep.findings if f.gate == name], rep


def bad(found):
    return [f for f in found if f.outcome in ("fail", "fixable") or f.would == "fail"]


def fixes(docs, name, dirs=None):
    """The dry run offers this gate's fix; fix=True changes the interior, and the gate then holds. (With fix=True
    the gates run in order, so an earlier gate's move may be the one that mends it.)"""
    dry, rep = check(docs, name, dirs)
    assert "fixable" in {f.outcome for f in dry}, dry
    assert not rep.changed
    found, rep = check(docs, name, dirs, fix=True)
    assert rep.changed, found
    again, _ = check(dict(docs, interior=rep.doc), name, dirs)
    assert not bad(again), again
    return rep.doc, " ".join(f.message for f in rep.findings if f.outcome == "fixed")


def refused(docs, name, dirs=None, why=""):
    """The gate does not hold, and its fix is refused with a reason; the interior is left as it was."""
    found, rep = check(docs, name, dirs, fix=True)
    b = bad(found)
    assert b and "fix refused" in b[0].message and why in b[0].message, found
    assert "fixed" not in {f.outcome for f in found}
    return b[0].message


def item(docs, block, room=None):
    return next(it for it in docs["interior"]["items"] if it["block"] == block and (room is None or it["room_id"] == room))


def block_pack(docs, tmp_path, blocks=None, placeholders=None, type_extra=None, type_rules=None):
    """A test block library searched first (its blocks replace the real ones of the same name), through a test
    type pack that extends the programme's own; returns the pack search path."""
    p = docs["programme"]["packs"]
    base = p["type"]["id"]
    real = load_pack_data("types", base)
    libs = list(real.get("blocks") or [])
    if blocks or placeholders:
        (tmp_path / "blocks").mkdir(exist_ok=True)
        pack = {"pack_kind": "blocks", "pack_id": "test-blocks", "pack_version": "0.0.1", "extends": None,
                "description": "test blocks", "researched": "2026-12-03", "review": {"status": "draft", "by": None, "date": None},
                "blocks": blocks or {}}
        if placeholders:
            pack["placeholders"] = placeholders
        (tmp_path / "blocks" / "test-blocks.yaml").write_text(yaml.safe_dump(pack, sort_keys=False))
        libs = ["test-blocks", *libs] if libs else ["test-blocks"]
    (tmp_path / "types").mkdir(exist_ok=True)
    pack = {"pack_kind": "type", "pack_id": f"{base}-test", "pack_version": "0.0.1", "extends": base, "abstract": False,
            "description": "test pack", "building_types": [docs["programme"]["building_type"]],
            "researched": "2026-12-03", "review": {"status": "draft", "by": None, "date": None},
            "blocks": libs or _inherited_blocks(base), **(type_extra or {}), "rules": type_rules or {}}
    (tmp_path / "types" / f"{base}-test.yaml").write_text(yaml.safe_dump(pack, sort_keys=False))
    p["type"]["id"] = f"{base}-test"
    return [tmp_path, PACKS]


def load_pack_data(kind, pid):
    return yaml.safe_load((PACKS / kind / f"{pid}.yaml").read_text())


def _inherited_blocks(base):
    from floorplan_suite.packs import load_pack
    return load_pack("type", base, [PACKS]).data["blocks"]


def real_block(name, **changes):
    from floorplan_suite.packs import load_pack
    for lib in ("residential-blocks", "retail", "condo-blocks"):
        blk = load_pack("blocks", lib, [PACKS]).data["blocks"].get(name)
        if blk:
            out = copy.deepcopy(blk)
            out.update(changes)
            out["source"] = TEST_SOURCE
            return {name: out}
    raise KeyError(name)


def rule(key, value, unit="m", building_types=("*",), room_types=("*",), category="layout"):
    return {key: {"category": category, "applies_to": {"building_types": list(building_types), "room_types": list(room_types)},
                  "value": value, "unit": unit, "source": TEST_SOURCE, "url": None, "status": "unverified"}}


def huge_clearance(name):
    return real_block(name, clearance={"front": 9.0, "back": 0.0, "left": 0.0, "right": 0.0})


def onto(docs, it, other):
    """Put item `it` where `other` stands (same insert)."""
    it["insert"] = list(other["insert"])


# --------------------------------------------------------------------------- the bases hold


def test_the_bases_hold(house, shop):
    for docs in (house, shop):
        rep = gates.run(docs["interior"], context={k: v for k, v in docs.items() if k != "interior"}, dirs=[PACKS])
        hard = [f for f in rep.findings if f.outcome == "fail" or f.would == "fail"]
        assert not hard, hard


# --------------------------------------------------------------------------- overlaps


def test_furniture_fit_moves_an_item_off_another(house):
    onto(house, item(house, "wardrobe_1800", "R-bed2"), item(house, "bed_double_1500", "R-bed2"))
    _, msg = fixes(house, "furniture_fit")
    assert "moved" in msg or "turned" in msg


def test_furniture_fit_refused_when_the_item_fits_nowhere(house, tmp_path):
    dirs = block_pack(house, tmp_path, blocks=huge_clearance("wardrobe_1800"))
    onto(house, item(house, "wardrobe_1800", "R-bed2"), item(house, "bed_double_1500", "R-bed2"))
    refused(house, "furniture_fit", dirs, "no free place")


def test_furniture_fit_finds_an_item_on_a_shaft(condo):
    shaft = condo["site"]["unit"]["shafts"][0]
    it = item(condo, "fridge")
    it["insert"] = [sum(p[0] for p in shaft) / 4, sum(p[1] for p in shaft) / 4]
    found, _ = check(condo, "furniture_fit")
    assert bad(found) and it["room_id"] in found[0].refs


def test_doors_clear_moves_an_item_out_of_a_door(house):
    plan = house["plan"]
    walls = {w["id"]: w for w in plan["walls"]}
    from floorplan_suite import geometry as g
    d = next(d for d in plan["doors"] if "R-bed3" in (walls[d["wall_id"]]["left"], walls[d["wall_id"]]["right"]))
    z = g.door_approach(d, walls[d["wall_id"]], "R-bed3").centroid
    it = item(house, "wardrobe_1800", "R-bed3")
    it["insert"] = [round(z.x, 3), round(z.y, 3)]
    fixes(house, "doors_clear")


def test_doors_clear_refused_when_the_item_fits_nowhere(house, tmp_path):
    dirs = block_pack(house, tmp_path, blocks=huge_clearance("wardrobe_1800"))
    plan = house["plan"]
    walls = {w["id"]: w for w in plan["walls"]}
    from floorplan_suite import geometry as g
    d = next(d for d in plan["doors"] if "R-bed3" in (walls[d["wall_id"]]["left"], walls[d["wall_id"]]["right"]))
    z = g.door_approach(d, walls[d["wall_id"]], "R-bed3").centroid
    item(house, "wardrobe_1800", "R-bed3")["insert"] = [round(z.x, 3), round(z.y, 3)]
    refused(house, "doors_clear", dirs, "no free place")


def test_clearances_moves_an_item_out_of_another_items_clearance(house):
    bed = item(house, "bed_double_1500", "R-bed2")
    f = front_dir(bed["rotation_deg"])
    w = item(house, "wardrobe_1800", "R-bed2")
    reach = bed["d"] / 2 + 0.3   # in the bed's front clearance (0.6), clear of its footprint
    w["insert"] = [round(bed["insert"][0] + f[0] * (reach + w["d"] / 2 - 0.25), 3),
                   round(bed["insert"][1] + f[1] * (reach + w["d"] / 2 - 0.25), 3)]
    w["rotation_deg"] = bed["rotation_deg"]
    found, _ = check(house, "clearances")
    if not bad(found):   # the room put the wardrobe on the floor some other way: say so rather than pass silently
        pytest.skip(f"could not block the bed's clearance in this layout: {found}")
    fixes(house, "clearances")


def test_clearances_refused_when_no_place_keeps_the_zone_free(house, tmp_path):
    dirs = block_pack(house, tmp_path, blocks=huge_clearance("wardrobe_1800"))
    found, _ = check(house, "clearances", dirs, fix=True)
    b = bad(found)
    assert b and "fix refused" in b[0].message and b[0].would == "fail", found


def test_window_cover_moves_a_tall_item_off_a_window(house):
    from floorplan_suite import geometry as g
    plan = house["plan"]
    walls = {w["id"]: w for w in plan["walls"]}
    win = next(w for w in plan["windows"] if w["room_id"] == "R-bed2")
    front = g.window_front(win, walls[win["wall_id"]], "R-bed2", 0.05)
    it = item(house, "wardrobe_1800", "R-bed2")
    fu = Furnisher(plan, house["programme"], house["site"], [PACKS])
    for ins, rot in moves(fu, house["interior"], it):   # a wall position under the window (valid but for the window)
        if footprint(dict(it, insert=ins, rotation_deg=rot)).intersects(front):
            it["insert"], it["rotation_deg"] = ins, rot
            break
    else:
        fp_front = front.centroid
        it["insert"] = [round(fp_front.x, 3), round(fp_front.y, 3)]
    found, _ = check(house, "window_cover")
    assert bad(found), found
    fixes(house, "window_cover")


def test_window_cover_not_asked_where_the_pack_lets_items_stand_at_the_window(shop):
    found, _ = check(shop, "window_cover")
    assert not bad(found)
    fu = Furnisher(shop["plan"], shop["programme"], shop["site"], [PACKS])
    assert fu.windows_clear("display_zone") is False and fu.windows_clear("storage") is True


def test_window_cover_refused_when_the_item_fits_nowhere_else(house, tmp_path):
    from floorplan_suite import geometry as g
    plan = house["plan"]
    walls = {w["id"]: w for w in plan["walls"]}
    win = next(w for w in plan["windows"] if w["room_id"] == "R-bed2")
    c = g.window_front(win, walls[win["wall_id"]], "R-bed2", 0.05).centroid
    it = item(house, "wardrobe_1800", "R-bed2")
    it["insert"] = [round(c.x, 3), round(c.y, 3)]
    dirs = block_pack(house, tmp_path, blocks=huge_clearance("wardrobe_1800"))
    found, _ = check(house, "window_cover", dirs, fix=True)
    assert "fixed" not in {f.outcome for f in found}


# --------------------------------------------------------------------------- what is there


def test_required_blocks_refurnishes_the_room(house):
    house["interior"]["items"] = [it for it in house["interior"]["items"]
                                  if not (it["room_id"] == "R-bed2" and it["block"] == "wardrobe_1800")]
    doc, msg = fixes(house, "required_blocks")
    assert "refurnished R-bed2" in msg
    assert any(it["room_id"] == "R-bed2" and it["block"] == "wardrobe_1800" for it in doc["items"])


def test_required_blocks_refused_when_the_room_cannot_hold_them(house):
    room = next(r for r in house["programme"]["rooms"] if r["id"] == "R-bed2")
    room["required_blocks"]["car_sedan"] = 1   # a car in a bedroom: no layout places it
    refused(house, "required_blocks", why="does not fit")


def test_missing_block_gets_a_placeholder_of_its_size(house, tmp_path):
    dirs = block_pack(house, tmp_path, placeholders={"piano": {"w": 1.5, "d": 0.6, "source": TEST_SOURCE, "url": None,
                                                               "status": "unverified"}})
    next(r for r in house["programme"]["rooms"] if r["id"] == "R-living")["required_blocks"]["piano"] = 1
    interior, _ = build_interior(house["plan"], house["programme"], dirs=dirs, site=house["site"])
    ph = [it for it in interior["items"] if it["block"] == "piano"]
    assert len(ph) == 1 and ph[0]["placeholder"] and {ph[0]["w"], ph[0]["d"]} == {1.5, 0.6}
    assert any(w["code"] == "BLOCK_MISSING" and "1.5 x 0.6" in w["message"] for w in interior["warnings"])
    found, _ = check(dict(house, interior=interior), "missing_blocks", dirs)
    assert {f.outcome for f in found} == {"warn"} and "piano" in found[0].message
    # left out by hand: the gate notices, and its fix draws it again
    house["interior"] = dict(interior, items=[it for it in interior["items"] if it["block"] != "piano"])
    _, msg = fixes(house, "missing_blocks", dirs)
    assert "piano" in msg


def test_missing_block_refused_when_its_placeholder_fits_nowhere(house, tmp_path):
    dirs = block_pack(house, tmp_path, placeholders={"grand_piano": {"w": 9.0, "d": 9.0, "source": TEST_SOURCE,
                                                                     "url": None, "status": "unverified"}})
    next(r for r in house["programme"]["rooms"] if r["id"] == "R-living")["required_blocks"]["grand_piano"] = 1
    interior, _ = build_interior(house["plan"], house["programme"], dirs=dirs, site=house["site"])
    assert any(w["code"] == "BLOCK_MISSING" and "does not fit" in w["message"] for w in interior["warnings"])
    refused(dict(house, interior=interior), "missing_blocks", dirs, "does not fit")


# --------------------------------------------------------------------------- chairs


def chairs(docs):
    return [it for it in docs["interior"]["items"] if it["block"] == "dining_chair"]


def test_chair_layout_sets_the_chairs_round_the_table_again(house):
    ch = chairs(house)[0]
    ch["rotation_deg"] = (ch["rotation_deg"] + 90) % 360   # turned away from the table
    other = chairs(house)[1]
    other["insert"] = [other["insert"][0] + 0.05, other["insert"][1] + 0.05]  # and one out of line
    found, _ = check(house, "chair_layout")
    assert bad(found)
    _, msg = fixes(house, "chair_layout")
    assert "chairs set round" in msg


def test_chair_layout_refused_when_a_chair_would_stand_in_a_wall(house):
    from floorplan_suite import geometry as g
    table = item(house, "dining_table_1800")
    net = g.room_net(house["plan"], next(r for r in house["plan"]["rooms"] if r["id"] == table["room_id"]))
    minx, miny, maxx, maxy = net.bounds
    f = front_dir(table["rotation_deg"])   # move the table until its long side nearly touches the wall it faces
    if abs(f[1]) > abs(f[0]):
        table["insert"][1] = round((maxy - table["d"] / 2 - 0.05) if f[1] > 0 else (miny + table["d"] / 2 + 0.05), 3)
    else:
        table["insert"][0] = round((maxx - table["d"] / 2 - 0.05) if f[0] > 0 else (minx + table["d"] / 2 + 0.05), 3)
    chairs(house)[0]["rotation_deg"] = (chairs(house)[0]["rotation_deg"] + 90) % 360
    refused(house, "chair_layout", why="would stand in a wall")


# --------------------------------------------------------------------------- condo and shop rules


def test_at_shaft_moves_a_fixture_to_the_shaft_wall(condo):
    fu = Furnisher(condo["plan"], condo["programme"], condo["site"], [PACKS])
    from shapely.ops import unary_union
    sh = unary_union(fu.shafts)
    fixtures = [it for it in condo["interior"]["items"] if it["room_id"] == "R-kitchen" and it["block"] == "fridge"]
    it = fixtures[0]
    far = [m for m in moves(fu, condo["interior"], it) if footprint(dict(it, insert=m[0], rotation_deg=m[1])).distance(sh) > 1.6]
    if not far:
        pytest.skip("the condo-1bed kitchen has no wall far from a shaft")
    it["insert"], it["rotation_deg"] = far[0]
    found, _ = check(condo, "at_shaft")
    assert any(f.outcome == "fixable" and "R-kitchen" in f.refs for f in found), found
    found, rep = check(condo, "at_shaft", fix=True)
    assert rep.changed, found
    again, _ = check(dict(condo, interior=rep.doc), "at_shaft")   # the bathroom stays a zoning issue (known)
    assert not any("R-kitchen" in f.refs for f in bad(again)), again
    moved = next(x for x in rep.doc["items"] if x["id"] == it["id"])
    assert footprint(moved).distance(sh) <= 1.5 + 1e-3


def test_at_shaft_refused_when_no_wall_is_near_enough(condo, tmp_path):
    dirs = block_pack(condo, tmp_path, type_rules=rule("layout.wet_fixture.shaft_distance.max", 0.0,
                                                       building_types=["condo_unit"], room_types=["kitchen"]))
    found, _ = check(condo, "at_shaft", dirs, fix=True)
    b = bad(found)
    assert b and "fix refused" in b[0].message and "R-kitchen" in b[0].refs, found


def test_along_frontage_moves_the_display_to_the_shop_front(shop):
    it = item(shop, "display_platform_1500")
    fu = Furnisher(shop["plan"], shop["programme"], shop["site"], [PACKS])
    from shapely.ops import unary_union
    fr = unary_union(fu.frontage)
    away = [m for m in moves(fu, shop["interior"], it) if footprint(dict(it, insert=m[0], rotation_deg=m[1])).distance(fr) > 0.6]
    assert away, "the display zone has a wall away from the shop front"
    it["insert"], it["rotation_deg"] = away[0]
    fixes(shop, "along_frontage")


def test_along_frontage_refused_when_the_display_fits_nowhere_there(shop, tmp_path):
    it = item(shop, "display_platform_1500")
    fu = Furnisher(shop["plan"], shop["programme"], shop["site"], [PACKS])
    from shapely.ops import unary_union
    fr = unary_union(fu.frontage)
    it["insert"], it["rotation_deg"] = next(m for m in moves(fu, shop["interior"], it)
                                            if footprint(dict(it, insert=m[0], rotation_deg=m[1])).distance(fr) > 0.6)
    dirs = block_pack(shop, tmp_path, blocks=huge_clearance("display_platform_1500"))
    refused(shop, "along_frontage", dirs, "no free place")


def test_staff_behind_turns_the_counter_back_round(shop):
    it = item(shop, "cash_counter_1800")
    it["rotation_deg"] = (it["rotation_deg"] + 180) % 360   # staff side to the customers
    found, _ = check(shop, "staff_behind")
    assert bad(found), found
    fixes(shop, "staff_behind")


def test_staff_behind_refused_when_the_staff_space_fits_nowhere(shop, tmp_path):
    dirs = block_pack(shop, tmp_path, blocks=real_block("cash_counter_1800",
                                                        clearance={"front": 1.2, "back": 6.0, "left": 0.0, "right": 0.0}))
    refused(shop, "staff_behind", dirs, "no free place")


def test_against_wall_moves_shelving_back_to_a_wall(shop):
    it = item(shop, "storage_rack_1200")
    fu = Furnisher(shop["plan"], shop["programme"], shop["site"], [PACKS])
    c = fu.net(it["room_id"]).centroid
    it["insert"] = [round(c.x, 3), round(c.y, 3)]
    fixes(shop, "against_wall")


def test_against_wall_refused_when_no_wall_has_room(shop, tmp_path):
    it = item(shop, "storage_rack_1200")
    fu = Furnisher(shop["plan"], shop["programme"], shop["site"], [PACKS])
    c = fu.net(it["room_id"]).centroid
    dirs = block_pack(shop, tmp_path, blocks=huge_clearance("storage_rack_1200"))
    it["insert"] = [round(c.x, 3), round(c.y, 3)]
    refused(shop, "against_wall", dirs, "no free place")


# --------------------------------------------------------------------------- walking paths


def _block_a_path(docs):
    """Move one item, to a place every other gate accepts, so that it cuts a walking path."""
    fu = Furnisher(docs["plan"], docs["programme"], docs["site"], [PACKS])
    rooms_of = {}
    from floorplan_suite.interiorgates import _spaces
    for space in _spaces(fu):
        for r in space:
            rooms_of[r] = space
    for it in sorted(docs["interior"]["items"], key=lambda it: -it["w"] * it["d"]):
        space = rooms_of.get(it["room_id"])
        if not space or walk_problems(fu, docs["interior"], space, 0.6)[0]:
            continue
        for ins, rot in moves(fu, docs["interior"], it):
            old = (it["insert"], it["rotation_deg"])
            it["insert"], it["rotation_deg"] = ins, rot
            if walk_problems(fu, docs["interior"], space, 0.6)[0]:
                return it, space
            it["insert"], it["rotation_deg"] = old
    pytest.skip("no single move cuts a path in this interior")


def test_walking_paths_lays_the_room_out_again(house):
    it, space = _block_a_path(house)
    found, _ = check(house, "walking_paths")
    assert any(f.outcome == "fixable" and set(f.refs) == set(space) for f in found), found
    _, msg = fixes(house, "walking_paths")
    assert "laid" in msg or "moved" in msg or "turned" in msg


def test_walking_paths_refused_when_the_floor_itself_is_cut(house, tmp_path):
    dirs = block_pack(house, tmp_path)
    p = tmp_path / "types" / "house-test.yaml"
    pack = yaml.safe_load(p.read_text())
    pack["rules"] = rule("ergonomics.path.min_clear_width.room", 2.5, building_types=["house"], category="ergonomics")
    p.write_text(yaml.safe_dump(pack, sort_keys=False))
    found, _ = check(house, "walking_paths", dirs, fix=True)
    assert any(f.would == "fail" and "fix refused" in f.message and "plan change" in f.message for f in found), found


# --------------------------------------------------------------------------- the builder


def test_build_interior_fixes_what_the_gates_can(house):
    """fps interior applies the gates' fixes: nothing it leaves is fixable."""
    interior, _ = build_interior(house["plan"], house["programme"], dirs=[PACKS], site=house["site"])
    rep = gates.run(interior, context={k: v for k, v in house.items() if k != "interior"}, dirs=[PACKS])
    assert not [f for f in rep.findings if f.outcome == "fixable"], rep.lines()


def test_clearance_runs_into_an_open_room(condo):
    """A kitchen counter's aisle may run into the living room it is open to (the counter is placed)."""
    fu = Furnisher(condo["plan"], condo["programme"], condo["site"], [PACKS])
    fit = fu.empty_fit("R-kitchen")
    assert fit.floor.area > fit.net.area + 1.0
