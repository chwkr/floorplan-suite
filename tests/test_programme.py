"""Stage 0: full programme gates and their fixes, stated areas, condo unit and shop packs."""

import copy

import pytest

from floorplan_suite.gates import run
from floorplan_suite.packs import Resolver, load_blocks, load_pack
from floorplan_suite.programme import BriefError, build_programme, missing_assumptions, stated_net, unit_area
from floorplan_suite.schema import validate_stage
from floorplan_suite.zoning import ZoningError, build_zoning

from conftest import EXAMPLES, PACKS, ROOT, load_json

EV = ROOT / "evals"


def brief(name):
    return load_json(EV / "briefs" / f"{name}.json")


def site(name):
    return load_json(EV / "sites" / f"{name}.json")


def made(b, s):
    s = site(s)
    prog = build_programme(brief(b) if isinstance(b, str) else b, [PACKS], site=s)[0]
    assert validate_stage(prog) == []
    return prog, s


def outcome(prog, gate, s=None, fix=False):
    r = run(prog, context={"site": s} if s else {}, dirs=[PACKS], fix=fix)
    return [f.would and f"would_{f.would}" or f.outcome for f in r.findings if f.gate == gate], r


# ------------------------------------------------------------- packs


@pytest.mark.parametrize("tid, bt", [("house", "house"), ("condo-unit", "condo_unit"), ("shop", "shop")])
def test_type_pack_is_whole(tid, bt):
    tp = load_pack("type", tid, [PACKS])
    d = tp.data
    blocks = load_blocks(d["blocks"], [PACKS])
    rooms = set(d["programme"]["required"]) | set(d["programme"]["optional"])
    zoned = {rt for z in ("public", "private", "service") for rt in d["zones"][z]}
    assert rooms <= set(d["room_types"]) and rooms <= set(d["areas"]) and rooms <= zoned
    res = Resolver(load_pack("code", "th-mr55", [PACKS]), load_pack("benchmark", "benchmark", [PACKS]), tp)
    for rt in rooms:
        for blk in {**(d["furnishing"].get(rt) or {"required": {}})["required"],
                    **(d["furnishing"].get(rt) or {"optional": {}})["optional"]}:
            at = blocks[blk][1]["applies_to"]
            assert bt in at["building_types"] or "*" in at["building_types"], blk
            assert rt in at["room_types"], (rt, blk)
        keys = [x.key for x in res.applicable(bt, [rt], category="furniture_minimums")]
        assert len(keys) in (0, 2), (rt, keys)
    for names in d["routes"]["must_not_cross"]:
        assert set(names) <= set(d["routes"]["separate"])
    assert all(a.get("status") == "unverified" for a in d["areas"].values())


def test_furniture_minimum_fits_the_area_range():
    for tid, bt in (("condo-unit", "condo_unit"), ("shop", "shop")):
        tp = load_pack("type", tid, [PACKS])
        res = Resolver(load_pack("code", "th-mr55", [PACKS]), load_pack("benchmark", "benchmark", [PACKS]), tp)
        for rt in tp.data["programme"]["required"]:
            dims = {x.key.rsplit(".", 1)[-1]: x.value for x in res.applicable(bt, [rt], category="furniture_minimums")}
            assert dims["short_side"] * dims["long_side"] <= tp.data["areas"][rt]["max_m2"]


# ------------------------------------------------------------- area total


@pytest.mark.parametrize("name, s", [("house-3bed-range", "site-3bed"), ("shop-small", "site-shop")])
def test_targets_are_scaled_inside_their_ranges(name, s):
    prog, s = made(name, s)
    lo, hi = stated_net(prog)
    assert lo * 0.95 <= prog["totals"]["net_m2"] <= hi * 1.05
    assert any("area_fit" in a.get("refs", []) for a in prog["assumptions"])
    for r in prog["rooms"]:
        assert r["area_net_m2"]["min"] <= r["area_net_m2"]["target"] <= r["area_net_m2"]["max"]
    assert outcome(prog, "area_total", s)[0] == ["pass"]


@pytest.mark.parametrize("factor, want", [(0.951, "pass"), (1.049, "pass"), (0.94, "fixable"), (1.06, "fixable")])
def test_tolerance_is_five_percent(factor, want):
    prog, _ = made("house-3bed", "site-3bed")
    t = prog["totals"]["net_m2"] / factor
    prog["area_stated"] = {"basis": "net", "min_m2": t, "max_m2": t, "source": "brief"}
    assert outcome(prog, "area_total")[0] == [want]
    if want == "fixable":
        got, r = outcome(prog, "area_total", fix=True)
        assert got == ["fixed"] and outcome(r.doc, "area_total")[0] == ["pass"]
        assert outcome(r.doc, "area_sums")[0] == ["pass"]      # the fix also leaves the totals right


def test_unreachable_total_fails_and_moves_nothing():
    prog, s = made("condo-2bed-tight", "unit-34")
    got, r = outcome(prog, "area_total", s, fix=True)
    assert got == ["fail"] and r.doc["rooms"] == prog["rooms"]


def test_a_room_whose_area_was_stated_is_not_scaled():
    b = brief("house-3bed-range")
    next(e for e in b["rooms"] if e["room_type"] == "living")["area_m2"] = 26
    prog, _ = made(b, "site-3bed")
    assert next(r for r in prog["rooms"] if r["room_type"] == "living")["area_net_m2"]["target"] == 26


def test_stated_room_area_the_pack_clamps_is_a_fail():
    b = brief("house-3bed")
    next(e for e in b["rooms"] if e["room_type"] == "kitchen")["area_m2"] = 30
    prog, _ = made(b, "site-3bed")
    assert "fail" in outcome(prog, "area_ranges")[0]
    assert any("R-kitchen.area" in a.get("refs", []) for a in prog["assumptions"])


def test_wrong_totals_are_recomputed():
    prog, _ = made("house-3bed", "site-3bed")
    prog["totals"]["net_m2"] = 1.0
    assert outcome(prog, "area_sums")[0] == ["fixable"]
    got, r = outcome(prog, "area_sums", fix=True)
    assert got == ["fixed"] and outcome(r.doc, "area_sums")[0] == ["pass"]


def test_reversed_range_is_refused():
    b = brief("house-3bed-range")
    b["area"].update(min_m2=120, max_m2=110)
    with pytest.raises(BriefError, match="more than max_m2"):
        build_programme(b, [PACKS])


# ------------------------------------------------------------- required rooms, assumptions


@pytest.mark.parametrize("name, s, rt", [("house-3bed", "site-3bed", "laundry"), ("condo-1bed", "unit-34", "bathroom"),
                                         ("shop-small", "site-shop", "storage")])
def test_removed_required_room_is_put_back_with_its_links(name, s, rt):
    prog, _ = made(name, s)
    full = copy.deepcopy(prog)
    rid = next(r["id"] for r in prog["rooms"] if r["room_type"] == rt)
    prog["rooms"] = [r for r in prog["rooms"] if r["id"] != rid]
    for k, v in prog["adjacency"].items():
        prog["adjacency"][k] = [p for p in v if rid not in p]
    for x in prog["routes"]["separate"]:
        x["reaches"] = [i for i in x["reaches"] if i != rid]
    assert outcome(prog, "required_rooms")[0] == ["fixable"]
    got, r = outcome(prog, "required_rooms", fix=True)
    assert got == ["fixed"] and outcome(r.doc, "required_rooms")[0] == ["pass"]
    assert validate_stage(r.doc) == []
    key = lambda d: {k: sorted(map(tuple, v)) for k, v in d["adjacency"].items()}
    assert key(r.doc) == key(full)
    assert {x["name"]: set(x["reaches"]) for x in r.doc["routes"]["separate"]} == \
        {x["name"]: set(x["reaches"]) for x in full["routes"]["separate"]}
    assert rid in {a for x in r.doc["assumptions"] for a in x.get("refs", [])}      # and it is listed as an assumption


def test_every_implied_assumption_is_required():
    prog, _ = made("shop-small", "site-shop")
    tp = load_pack("type", "shop", [PACKS])
    assert missing_assumptions(prog, tp) == []
    for a in [a for a in prog["assumptions"] if a.get("refs") and a["refs"][0] != "area_fit"]:
        cut = copy.deepcopy(prog)
        cut["assumptions"] = [x for x in cut["assumptions"] if x["id"] != a["id"]]
        assert outcome(cut, "assumptions_listed")[0] == ["fixable"], a
        assert outcome(cut, "assumptions_listed", fix=True)[0] == ["fixed"]


# ------------------------------------------------------------- occupant load, fixtures, egress


def test_shop_load_comes_from_the_code_pack_or_is_asked_for():
    prog, _ = made("shop-ibc", "site-shop")
    assert prog["occupant_load"]["method"] == "area_factor" and prog["occupant_load"]["value"] == 5   # ceil(24 / 5.57)
    assert prog["sanitary"]["required_min"] == {"wc": 1}
    with pytest.raises(BriefError, match="no occupant load factor"):
        build_programme(brief("shop-no-load"), [PACKS])


def test_the_larger_of_brief_and_area_factor_governs():
    b = brief("shop-ibc")
    for n, load, how in ((3, 5, "area_factor"), (9, 9, "brief")):
        b["capacity"]["occupants"] = n
        prog, _ = made(b, "site-shop")
        assert (prog["occupant_load"]["value"], prog["occupant_load"]["method"]) == (load, how)
        assert prog["capacity"]["occupants"] == n


def test_missing_wc_would_fail():
    prog, _ = made("shop-ibc", "site-shop")
    for r in prog["rooms"]:
        r["required_blocks"].pop("wc", None)
    assert outcome(prog, "sanitary_counts")[0] == ["would_fail"]


def test_exit_width_is_the_code_packs_before_the_benchmarks():
    prog, _ = made("shop-ibc", "site-shop")
    assert prog["egress"]["exit_clear_width_min"] == 0.813
    assert made("shop-small", "site-shop")[0]["egress"]["exit_clear_width_min"] == 0.9


# ------------------------------------------------------------- fixed envelope and frontage


def test_unit_area_leaves_out_columns_and_shafts():
    s = site("unit-34")
    assert validate_stage(s) == []
    assert unit_area(s) == pytest.approx(4.2 * 8.4 - 0.3 * 0.6 - 0.6 * 1.2)
    assert made("condo-1bed", "unit-34")[0]["area_stated"]["source"] == "site"


def test_unit_site_has_no_setbacks_and_a_lot_needs_them():
    s = site("unit-34")
    s["edges"][0]["setback"] = 2.0
    assert validate_stage(s)
    s = site("unit-34")
    for e in s["edges"]:
        e["kind"] = "party"
    assert validate_stage(s)           # no facade or balcony side
    s = site("site-3bed")
    del s["edges"][0]["setback"]
    assert validate_stage(s)


@pytest.mark.parametrize("change", [
    lambda s: s["unit"]["entrance"].update(edge="S"),
    lambda s: s["unit"]["entrance"].update(point=[0.1, 8.4]),
    lambda s: s["unit"]["columns"].append([[9, 9], [10, 9], [10, 10]]),
    lambda s: s["unit"]["shafts"].append([[4, 4], [5, 4], [5, 5]]),
    lambda s: s["edges"].pop(1),
])
def test_bad_units_are_caught(change):
    prog, s = made("condo-1bed", "unit-34")
    change(s)
    assert "fail" in outcome(prog, "site_match", s)[0]


@pytest.mark.parametrize("name, good, bad", [("condo-1bed", "unit-34", "site-3bed"), ("shop-small", "site-shop", "site-shop-inner"),
                                             ("house-3bed", "site-3bed", "unit-34")])
def test_site_kind(name, good, bad):
    prog, s = made(name, good)
    assert set(outcome(prog, "site_match", s)[0]) <= {"pass", "would_pass"}
    assert outcome(prog, "site_match", site(bad))[0] == ["fail"]


def test_narrow_frontage_would_fail():
    prog, s = made("shop-small", "site-shop")
    s["boundary"] = [[0, 0], [2.4, 0], [2.4, 16], [0, 16]]
    assert outcome(prog, "site_match", s)[0] == ["would_fail"]


def approved(name, s):
    prog, s = made(name, s)
    prog["checkpoint"] = {"status": "approved", "approved_by": "test", "date": "2026-11-30"}
    return prog, s


@pytest.mark.parametrize("name, s, arch", [("condo-1bed", "unit-34", "unit_facade"), ("shop-small", "site-shop", "front_back"),
                                           ("house-1bed", "site-14x16", "linear")])
def test_each_type_is_zoned_with_its_own_archetype(name, s, arch):
    prog, s = approved(name, s)
    (doc, _), *_ = build_zoning(prog, s, dirs=[PACKS])
    assert doc["archetype"] == arch


@pytest.mark.parametrize("name, s, arch, why", [
    ("condo-1bed", "site-3bed", "auto", "starts from a unit"),          # a condo brief on a house lot
    ("house-1bed", "unit-34", "auto", "starts from a lot"),             # a house brief in a condo unit
    ("condo-1bed", "unit-34", "linear", "does not use the linear archetype"),
    ("shop-small", "site-shop", "linear", "does not use the linear archetype"),
    ("house-1bed", "site-14x16", "front_back", "does not use the front_back archetype"),
])
def test_zoning_refuses_the_wrong_archetype_or_envelope(name, s, arch, why):
    prog, s = approved(name, s)
    with pytest.raises(ZoningError, match=why):
        build_zoning(prog, s, archetype=arch, dirs=[PACKS])


def test_unit_site_preview(tmp_path):
    from floorplan_suite.preview import render
    assert render(site("unit-34"), tmp_path / "u.png").stat().st_size > 10_000
