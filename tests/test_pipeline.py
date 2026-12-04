"""Phase 2 thin slice: brief -> programme -> zoning -> plan -> interior for the house."""

import copy
import subprocess
import sys

import pytest

from floorplan_suite.cli import main
from floorplan_suite.gates import run
from floorplan_suite.interior import build_interior
from floorplan_suite.packs import PackError, load_pack
from floorplan_suite.plan import build_plan
from floorplan_suite.programme import BriefError, area_band, build_programme
from floorplan_suite.schema import validate_stage
from floorplan_suite.zoning import ZoningError, build_zoning

from conftest import EXAMPLES, PACKS, ROOT, load_json

PIPE = EXAMPLES / "house-3bed-pipeline"


@pytest.fixture(scope="module")
def brief():
    return load_json(EXAMPLES / "house-3bed" / "brief.json")


@pytest.fixture(scope="module")
def site():
    return load_json(EXAMPLES / "house-3bed" / "site.json")


@pytest.fixture(scope="module")
def approved(brief):
    prog, _ = build_programme(brief, [PACKS])
    prog["checkpoint"] = {"status": "approved", "approved_by": "test", "date": "2026-11-29"}
    return prog


@pytest.fixture(scope="module")
def staged(approved, site):
    zoning, _ = build_zoning(approved, site, dirs=[PACKS])[0]
    plan, _ = build_plan(zoning, approved, site, dirs=[PACKS])
    interior, _ = build_interior(plan, approved, dirs=[PACKS], site=site)
    return {"programme": approved, "site": site, "zoning": zoning, "plan": plan, "interior": interior}


# ---------------------------------------------------------------- the committed pipeline example


PIPELINE_EXAMPLES = {  # folder -> generator arguments (see tools/make_pipeline_example.py)
    "house-3bed-pipeline": [],
    "condo-2bed-pipeline": ["--brief", "evals/briefs/condo-2bed.json", "--site", "evals/sites/unit-72.json"],
    "shop-small-pipeline": ["--brief", "evals/briefs/shop-small.json", "--site", "evals/sites/site-shop.json"],
}


@pytest.mark.parametrize("folder", PIPELINE_EXAMPLES)
def test_pipeline_example_matches_script(folder, tmp_path):
    args = [str(ROOT / a) if a.endswith(".json") else a for a in PIPELINE_EXAMPLES[folder]]
    subprocess.run([sys.executable, str(ROOT / "tools" / "make_pipeline_example.py"), str(tmp_path), *args],
                   check=True, capture_output=True)
    names = [p.stem for p in (EXAMPLES / folder).glob("*.json")]
    assert {"brief", "site", "programme", "zoning", "plan", "interior"} <= set(names)
    for name in names:
        assert load_json(tmp_path / f"{name}.json") == load_json(EXAMPLES / folder / f"{name}.json"), (
            f"{folder}/{name}.json is out of date: re-run tools/make_pipeline_example.py")
    assert (tmp_path / "check.txt").read_text(encoding="utf-8") == (EXAMPLES / folder / "check.txt").read_text(encoding="utf-8")


# ---------------------------------------------------------------- stage 0


def test_programme_from_brief_matches_hand_example(brief):
    prog, notes = build_programme(brief, [PACKS])
    assert validate_stage(prog) == [] and prog["checkpoint"]["status"] == "draft"
    hand = {r["id"]: r for r in load_json(EXAMPLES / "house-3bed" / "programme.json")["rooms"]}
    for r in prog["rooms"]:
        for k in ("room_type", "zone", "area_net_m2", "min_dims", "required_blocks", "provenance"):
            assert r[k] == hand[r["id"]][k], (r["id"], k)
    assert prog["capacity"]["occupants"] == 5 and prog["adjacency"]["open_plan"] == [["R-living", "R-dining"]]
    assert notes == []


def test_programme_adds_required_rooms_and_says_so(brief):
    b = copy.deepcopy(brief)
    b["rooms"] = [r for r in b["rooms"] if r["room_type"] != "laundry"]
    prog, _ = build_programme(b, [PACKS])
    laundry = [r for r in prog["rooms"] if r["room_type"] == "laundry"]
    assert len(laundry) == 1 and laundry[0]["requested_by"] == "type_pack"
    assert any("laundry" in a["text"].lower() for a in prog["assumptions"])


@pytest.mark.parametrize("change, match", [
    (lambda b: b["rooms"].append({"room_type": "sales_floor", "count": 1}), "not in house"),
    (lambda b: b["excluded"].append("laundry"), "excluded by the brief but required"),
    (lambda b: b["capacity"].update(vehicles=4), "exceeds max_m2"),
])
def test_brief_errors_are_plain(brief, change, match):
    b = copy.deepcopy(brief)
    change(b)
    with pytest.raises((BriefError, PackError), match=match):
        build_programme(b, [PACKS])


def test_per_vehicle_minimum_scales_with_cars():
    house = load_pack("type", "house", [PACKS])
    one, two = (area_band(house, "carport", occupants=5, vehicles=n) for n in (1, 2))
    assert two["min"] == 2 * one["min"] == 2 * house.data["areas"]["carport"]["min_m2_per_vehicle"]


# ---------------------------------------------------------------- stage 1


def test_zoning_refuses_a_draft_programme(brief, site):
    prog, _ = build_programme(brief, [PACKS])
    with pytest.raises(ZoningError, match="not approved"):
        build_zoning(prog, site, dirs=[PACKS])


def test_zoning_refuses_a_non_rectangular_envelope(approved, site):
    s = copy.deepcopy(site)
    s["boundary"] = [[0, 0], [15, 0], [15, 20], [7, 24], [0, 20]]
    s["edges"] = s["edges"][:2] + [{**s["edges"][2], "id": "N1", "a": 2, "b": 3}, {**s["edges"][2], "id": "N2", "a": 3, "b": 4},
                                   {**s["edges"][3], "a": 4, "b": 0}]
    with pytest.raises(ZoningError, match="rectangular"):
        build_zoning(approved, s, dirs=[PACKS])


def test_zoning_variants_are_distinct_and_ranked(approved, site):
    opts = build_zoning(approved, site, variants=3, dirs=[PACKS])
    ok = [z["placement"]["score"] for z, _ in opts if not any("Not furnishable" in a["text"] for a in z["assumptions"])]
    assert len(opts) == 3 and ok and ok == sorted(ok)  # furnishable options ranked by score
    polys = [[zz["polygon"] for zz in z["zones"]] for z, _ in opts]
    assert len({str(p) for p in polys}) == 3


@pytest.mark.parametrize("stage", ["zoning", "plan", "interior"])
def test_stage_output_is_valid(staged, stage):
    assert validate_stage(staged[stage]) == []


def _outcomes(staged, stage):
    ctx = {k: v for k, v in staged.items() if k != stage}
    report = run(staged[stage], context=ctx, dirs=[PACKS])
    return {(f.gate, f.outcome) for f in report.findings}


def test_zoning_gates(staged):
    out = _outcomes(staged, "zoning")
    for gate in ("module", "zones_in_envelope", "adjacency"):
        assert (gate, "pass") in out, gate
    assert not [o for o in out if o[1] == "fail"]


def test_plan_gates(staged):
    out = _outcomes(staged, "plan")
    for gate in ("module", "reachability", "adjacency"):
        assert (gate, "pass") in out, gate
    assert not [o for o in out if o[1] == "fail"]


def test_plan_doors_and_windows(staged):
    plan = staged["plan"]
    roles = [d["role"] for d in plan["doors"]]
    assert roles.count("main_entry") == 1 and "vehicle_entry" in roles and "service_entry" in roles
    walls = {w["id"]: w for w in plan["walls"]}
    for win in plan["windows"]:
        w = walls[win["wall_id"]]
        assert w["type"] == "external" and "outside" in (w["left"], w["right"])
    # the en-suite opens from its bedroom, not from the corridor
    ens = [d for d in plan["doors"] if d["opens_into"] == "R-ensuite"]
    assert len(ens) == 1 and {walls[ens[0]["wall_id"]]["left"], walls[ens[0]["wall_id"]]["right"]} == {"R-ensuite", "R-master"}


def test_interior_is_fully_furnished(staged):
    out = _outcomes(staged, "interior")
    assert ("furniture_fit", "pass") in out and ("required_blocks", "pass") in out
    assert not staged["interior"]["warnings"]


def test_zoning_only_offers_furnishable_options_first(approved, site):
    from floorplan_suite.zoning import unfurnished_rooms
    opts = build_zoning(approved, site, variants=3, dirs=[PACKS])
    flagged = [any("Not furnishable" in a["text"] for a in z["assumptions"]) for z, _ in opts]
    assert flagged == sorted(flagged)  # furnishable options come first
    for (z, _), bad in zip(opts, flagged):
        assert bool(unfurnished_rooms(z, approved, site, [PACKS])) == bad


def test_nested_rooms_leave_a_furnishable_rectangle(staged):
    """The en-suite sits in its bedroom's outer corner and opens from the bedroom's short side."""
    plan = staged["plan"]
    walls = {w["id"]: w for w in plan["walls"]}
    ens = next(z for z in staged["zoning"]["zones"] if z["room_ids"] == ["R-ensuite"])
    assert any(w["type"] == "external" and "R-ensuite" in (w["left"], w["right"]) for w in plan["walls"])
    door = next(d for d in plan["doors"] if d["opens_into"] == "R-ensuite")
    shared = [w for w in plan["walls"] if {w["left"], w["right"]} == {"R-ensuite", "R-master"}]
    from floorplan_suite.walls import wall_length
    assert walls[door["wall_id"]] is min(shared, key=wall_length)
    assert ens["polygon"]


def test_cli_refuses_draft_programme(tmp_path, brief, site, capsys):
    import json
    (tmp_path / "brief.json").write_text(json.dumps(brief))
    (tmp_path / "site.json").write_text(json.dumps(site))
    assert main(["programme", str(tmp_path / "brief.json")]) == 0
    assert main(["zoning", str(tmp_path / "programme.json"), str(tmp_path / "site.json")]) == 1
    assert "not approved" in capsys.readouterr().err


# ---------------------------------------------------------------- 1-bed and 2-bed layouts, window gate


def _eval_case(brief, site):
    prog, _ = build_programme(load_json(ROOT / "evals" / "briefs" / f"{brief}.json"), [PACKS])
    prog["checkpoint"] = {"status": "approved", "approved_by": "test", "date": "2026-11-30"}
    st = load_json(ROOT / "evals" / "sites" / f"{site}.json")
    zoning, _ = build_zoning(prog, st, dirs=[PACKS])[0]
    plan, _ = build_plan(zoning, prog, st, dirs=[PACKS])
    interior, _ = build_interior(plan, prog, dirs=[PACKS], site=st)
    return {"programme": prog, "site": st, "zoning": zoning, "plan": plan, "interior": interior}


@pytest.mark.parametrize("brief, site", [("house-1bed", "site-14x16"), ("house-2bed-1car", "site-3bed")])
def test_small_house_is_solved_cleanly(brief, site):
    s = _eval_case(brief, site)
    for stage, gates in (("zoning", ("adjacency", "zones_in_envelope", "module")), ("plan", ("adjacency", "reachability")),
                         ("interior", ("furniture_fit", "required_blocks"))):
        out = _outcomes(s, stage)
        assert not [o for o in out if o[1] == "fail"]
        assert all((x, "pass") in out for x in gates)
    from shapely.geometry import Polygon
    polys = [Polygon(z["polygon"]) for z in s["zoning"]["zones"]]
    assert all(p.is_valid for p in polys)
    assert not any(a.intersection(b).area > 1e-6 for i, a in enumerate(polys) for b in polys[i + 1:])


def test_lobby_keeps_the_only_bedroom_off_the_carport():
    s = _eval_case("house-1bed", "site-14x16")
    z = {x["id"]: x for x in s["zoning"]["zones"]}
    from floorplan_suite import geometry as g
    assert not g.touches_along(z["Z-master"]["polygon"], z["Z-carport"]["polygon"])
    assert g.touches_along(z["Z-corridor"]["polygon"], z["Z-bathroom"]["polygon"])
    assert s["plan"]["rooms"] and run(s["interior"], context=s, dirs=[PACKS]).ok


def test_window_gate(staged):
    def result(plan, **kw):
        rep = run(plan, context={k: v for k, v in staged.items() if k != "plan"}, dirs=[PACKS], **kw)
        return [f for f in rep.findings if f.gate == "habitable_windows"], rep
    (ok,), _ = result(staged["plan"])
    assert (ok.outcome, ok.would) == ("warn", "pass")          # unverified value: never pass or fail
    plan = copy.deepcopy(staged["plan"])
    plan["windows"] = [w for w in plan["windows"] if w["room_id"] not in ("R-bed2", "R-bathroom")]
    (bad,), _ = result(plan, check_only=True)
    assert (bad.outcome, bad.would, bad.refs) == ("warn", "fail", ["R-bed2"])   # a bathroom is not habitable
    (dry,), _ = result(plan)
    assert (dry.outcome, dry.refs) == ("fixable", ["R-bed2"])   # the bedroom has an outside wall with room
    found, rep = result(plan, fix=True)
    assert [f.outcome for f in found][0] == "fixed" and "R-bed2" in [w["room_id"] for w in rep.doc["windows"]]


def test_dining_is_open_to_the_corridor(staged):
    types = {w["type"] for w in staged["plan"]["walls"] if {w["left"], w["right"]} == {"R-dining", "R-corridor"}}
    assert types == {"virtual"}


def test_laundry_stays_near_its_target(staged):
    band = next(r for r in staged["programme"]["rooms"] if r["id"] == "R-laundry")["area_net_m2"]
    assert next(r for r in staged["plan"]["rooms"] if r["id"] == "R-laundry")["area_net_m2"] <= band["target"] * 1.25


def _gate(doc, staged, name):
    ctx = {k: v for k, v in staged.items() if k != doc["kind"]}
    return next(f for f in run(doc, context=ctx, dirs=[PACKS]).findings if f.gate == name)


def test_door_swing_gate(staged):
    assert _gate(staged["plan"], staged, "door_swings").outcome == "pass"
    plan = copy.deepcopy(staged["plan"])
    d = plan["doors"][0]
    plan["doors"].append({**d, "id": "D-99", "hinge": "b" if d["hinge"] == "a" else "a"})
    f = _gate(plan, staged, "door_swings")
    assert f.outcome == "fail" and f.refs == [d["id"], "D-99"]


def test_doors_never_collide_whichever_way_the_lot_faces():
    for site in ("site-3bed-north", "site-3bed-east"):
        s = _eval_case("house-3bed", site)
        assert _gate(s["plan"], s, "door_swings").outcome == "pass", site


def test_window_goes_on_the_next_wall_when_the_first_is_too_short(approved, site):
    s = _eval_case("house-3bed-east", "site-3bed-east")
    assert any(w["room_id"] == "R-master" for w in s["plan"]["windows"])


def test_dead_space_gate(staged):
    from floorplan_suite import geometry as g
    assert _gate(staged["plan"], staged, "dead_space").would == "pass"
    plan = copy.deepcopy(staged["plan"])
    r = next(x for x in plan["rooms"] if x["id"] == "R-bed2")
    x0, y0, x1, y1 = g.polygon(r["polygon"]).bounds
    r["polygon"] = [[x0, y0], [x1, y0], [x1, y0 + 0.9], [x0 + 3, y0 + 0.9], [x0 + 3, y1], [x0, y1]]
    f = _gate(plan, staged, "dead_space")
    assert (f.would, f.refs) == ("fail", ["R-bed2"])


def test_cars_face_the_road(staged):
    i = build_interior(staged["plan"], staged["programme"], dirs=[PACKS], site=staged["site"])[0]
    assert _gate(i, staged, "car_direction").outcome == "pass"
    for it in i["items"]:
        if it["block"] == "car_sedan":
            it["rotation_deg"] = (it["rotation_deg"] + 90) % 360
    assert _gate(i, staged, "car_direction").outcome == "fail"


def test_no_furniture_covers_a_window(staged):
    assert _gate(staged["interior"], staged, "window_cover").outcome == "pass"
    # a wardrobe pushed against a bedroom window is caught; a low bed in the same place is not
    from floorplan_suite import geometry as g
    plan = staged["plan"]
    win = next(w for w in plan["windows"] if w["room_id"] == "R-bed2")
    w = next(x for x in plan["walls"] if x["id"] == win["wall_id"])
    c = g.window_front(win, w, "R-bed2", 0.6).centroid
    for block, outcome in (("wardrobe_1800", "fail"), ("bed_double_1500", "pass")):
        i = copy.deepcopy(staged["interior"])
        it = next(x for x in i["items"] if x["block"] == "wardrobe_1800" and x["room_id"] == "R-bed2")
        it.update(block=block, insert=[round(c.x, 3), round(c.y, 3)])
        f = _gate(i, staged, "window_cover")   # caught: a fix (moving the wardrobe) is offered; findings cite rooms
        assert f.outcome == ("fixable" if outcome == "fail" else "pass") and f.refs == (["R-bed2"] if outcome == "fail" else [])


def test_furniture_still_goes_in_when_a_window_must_be_covered(staged):
    """A room all of whose walls are window: furnished anyway, and the gate says so."""
    plan = copy.deepcopy(staged["plan"])
    win = next(w for w in plan["windows"] if w["room_id"] == "R-bed2")
    win["sill"] = 0.0
    for w in plan["walls"]:
        if "R-bed2" in (w["left"], w["right"]) and w["type"] != "virtual":
            L = ((w["a"][0] - w["b"][0]) ** 2 + (w["a"][1] - w["b"][1]) ** 2) ** 0.5
            plan["windows"].append({**win, "id": f"G-9{len(plan['windows'])}", "wall_id": w["id"],
                                    "offset": round(L / 2, 3), "width": round(L, 3)})
    kw = {"dirs": [PACKS], "site": staged["site"]}
    lax, _ = build_interior(plan, staged["programme"], **kw)
    strict, _ = build_interior(plan, staged["programme"], cover_windows=False, **kw)
    assert any(w["ref"] == "R-bed2" for w in strict["warnings"])
    assert not any(w["ref"] == "R-bed2" for w in lax["warnings"])
    assert _gate(lax, {**staged, "plan": plan}, "window_cover").outcome == "fail"


@pytest.mark.parametrize("brief, site", [("house-3bed", "site-3bed"), ("house-3bed-nothai", "site-3bed")])
def test_shared_bathroom_has_a_window(brief, site):
    s = _eval_case(brief, site)
    f = _gate(s["plan"], s, "sanitary_windows")
    assert (f.outcome, f.would) == ("warn", "pass")
    assert _gate(s["plan"], s, "adjacency").outcome == "pass"
    plan = copy.deepcopy(s["plan"])
    plan["windows"] = [w for w in plan["windows"] if w["room_id"] != "R-bathroom"]
    assert _gate(plan, s, "sanitary_windows").refs == ["R-bathroom"]


def test_broken_or_overlapping_outlines_are_caught(staged):
    assert _gate(staged["zoning"], staged, "clean_outlines").outcome == "pass"
    z = copy.deepcopy(staged["zoning"])
    a = next(x for x in z["zones"] if x["id"] == "Z-laundry")
    a["polygon"] = [[x, y - 0.6] for x, y in a["polygon"]]
    assert "Z-laundry" in _gate(z, staged, "clean_outlines").refs
    z = copy.deepcopy(staged["zoning"])
    z["zones"][0]["polygon"] = [[0, 0], [2, 2], [2, 0], [0, 2]]
    assert _gate(z, staged, "clean_outlines").refs == [z["zones"][0]["id"]]
