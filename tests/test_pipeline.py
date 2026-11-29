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
PIPE_FILES = ["programme", "zoning", "zoning-option-2", "zoning-option-3", "plan", "interior"]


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
    interior, _ = build_interior(plan, approved, dirs=[PACKS])
    return {"programme": approved, "site": site, "zoning": zoning, "plan": plan, "interior": interior}


# ---------------------------------------------------------------- the committed pipeline example


def test_pipeline_example_matches_script(tmp_path):
    subprocess.run([sys.executable, str(ROOT / "tools" / "make_pipeline_example.py"), str(tmp_path)],
                   check=True, capture_output=True)
    for name in PIPE_FILES:
        new = load_json(tmp_path / f"{name}.json")
        old = load_json(PIPE / f"{name}.json")
        if "refs" in new:  # the temp folder sits elsewhere, so relative refs differ
            new.pop("refs"), old.pop("refs")
        assert new == old, f"{name}.json is out of date: re-run tools/make_pipeline_example.py"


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
