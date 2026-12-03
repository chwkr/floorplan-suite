"""Gate framework: pass/fail, unverified -> warn, dry-run fixes, fallback reporting."""

import copy
import json
import shutil

import pytest

from floorplan_suite import gates
from floorplan_suite.stagefiles import load_json

from conftest import EXAMPLES, PACKS

HOUSE = EXAMPLES / "house-3bed"


def ctx_of(house, *kinds):
    return {k: house[k] for k in kinds}


def by_gate(report, name):
    return [f for f in report.findings if f.gate == name]


def outcomes(report, name):
    return {f.outcome for f in by_gate(report, name)}


# ---------------------------------------------------------------- the examples


@pytest.mark.parametrize("stage", ["site", "programme", "zoning", "plan", "interior"])
def test_examples_have_no_failures(stage):
    report = gates.check_file(HOUSE / f"{stage}.json")
    assert report.ok, report.lines()
    assert report.count("fixable") == 0
    assert len(report.lines()) < 12  # short summaries


def test_unverified_rule_is_a_warning_not_pass_or_fail(house):
    report = gates.run(house["plan"], context=ctx_of(house, "zoning", "site", "programme"))
    (f,) = by_gate(report, "open_space")
    assert f.outcome == "warn"
    assert "would pass" in f.message and "unverified" in f.message and "th-mr55@0.2.0" in f.message


def test_report_names_fallback_values(house):
    report = gates.run(house["plan"], context=ctx_of(house, "zoning", "site", "programme"))
    keys = {v["key"] for v in report.fallbacks}
    assert "construction.module" in keys
    assert all(v["fallback"] for v in report.fallbacks)
    assert any("Fallback values" in line and "benchmark@0.8.0" in line for line in report.lines())


def test_verified_rule_gives_pass_or_fail(house, tmp_path):
    """Same check, but against a pack whose value is marked `code`: now it is a real fail."""
    (tmp_path / "codes").mkdir()
    (tmp_path / "codes" / "th-strict.yaml").write_text(
        "pack_kind: code\npack_id: th-strict\npack_version: 0.0.1\nextends: th-mr55\nresearched: 2026-11-28\n"
        "review: {status: draft, by: null, date: null}\nrules:\n"
        "  planning.open_space.min_ratio.residential:\n    category: planning\n"
        "    applies_to: {building_types: [house], room_types: ['*']}\n    value: 50\n    unit: percent\n"
        "    source: test fixture (not a real regulation)\n    url: null\n    status: code\n")
    prog = copy.deepcopy(house["programme"])
    prog["packs"]["code"]["id"] = "th-strict"
    ctx = {"zoning": house["zoning"], "site": house["site"], "programme": prog}
    report = gates.run(house["plan"], context=ctx, dirs=[tmp_path, PACKS])
    (f,) = by_gate(report, "open_space")
    assert f.outcome == "fail" and "th-strict@0.0.1" in f.message
    assert not report.ok


# ---------------------------------------------------------------- pure geometry: pass/fail


def test_unreachable_room_fails(house):
    plan = copy.deepcopy(house["plan"])
    plan["doors"] = [d for d in plan["doors"] if d["opens_into"] != "R-ensuite"]
    report = gates.run(plan, context=ctx_of(house, "zoning"))
    (f,) = by_gate(report, "reachability")
    assert f.outcome == "fail" and f.refs == ["R-ensuite"]


def test_furniture_overlap_and_placeholder(house):
    interior = copy.deepcopy(house["interior"])
    interior["items"][1]["insert"] = list(interior["items"][0]["insert"])  # second car onto the first
    report = gates.run(interior, context=ctx_of(house, "plan", "programme", "site"))
    found = [f for f in by_gate(report, "furniture_fit") if f.outcome in ("fail", "fixable")]
    assert any("overlaps" in f.message for f in found)   # fixable: the car can be moved
    assert any(it["placeholder"] for it in interior["items"])  # the water-heater placeholder is drawn, not skipped


def test_gate_without_its_context_is_skipped(house):
    report = gates.run(house["interior"])
    assert outcomes(report, "furniture_fit") == {"skipped"}
    assert report.ok


def test_invalid_file_stops_at_schema(house):
    plan = copy.deepcopy(house["plan"])
    del plan["walls"]
    report = gates.run(plan)
    assert outcomes(report, "schema") == {"fail"}
    assert not by_gate(report, "reachability")


# ---------------------------------------------------------------- fixes: dry run by default


def test_mm_precision_is_fixable_then_fixed(house):
    plan = copy.deepcopy(house["plan"])
    plan["doors"][0]["offset"] = 2.70004
    dry = gates.run(plan, context=ctx_of(house, "zoning"))
    assert outcomes(dry, "mm_precision") == {"fixable"}
    assert plan["doors"][0]["offset"] == 2.70004 and not dry.changed
    wet = gates.run(plan, context=ctx_of(house, "zoning"), fix=True)
    assert outcomes(wet, "mm_precision") == {"fixed"} and wet.changed
    assert wet.doc["doors"][0]["offset"] == 2.7
    assert plan["doors"][0]["offset"] == 2.70004  # the input is never modified


def _nudge_corner(plan, dx):
    """Move the building's SW corner (a wall end and the room corner on it) by dx in x."""
    corner = list(plan["walls"][0]["a"])
    for w in plan["walls"]:
        for end in ("a", "b"):
            if w[end] == corner:
                w[end] = [round(corner[0] + dx, 3), corner[1]]
    for r in plan["rooms"]:
        r["polygon"] = [[round(p[0] + dx, 3), p[1]] if p == corner else p for p in r["polygon"]]
    return corner


def test_small_module_offset_is_snapped_only_with_fix(house):
    plan = copy.deepcopy(house["plan"])
    _nudge_corner(plan, 0.02)
    dry = gates.run(plan, context=ctx_of(house, "zoning", "programme"))
    assert outcomes(dry, "module") == {"fixable"} and dry.ok
    wet = gates.run(plan, context=ctx_of(house, "zoning", "programme"), fix=True)
    assert outcomes(wet, "module") == {"fixed"}
    assert [w["a"] for w in wet.doc["walls"]] == [w["a"] for w in house["plan"]["walls"]]
    assert [r["polygon"] for r in wet.doc["rooms"]] == [r["polygon"] for r in house["plan"]["rooms"]]
    again = gates.run(wet.doc, context=ctx_of(house, "zoning", "programme"))
    assert outcomes(again, "module") == {"pass"}


def test_large_module_offset_fails_and_is_not_moved(house):
    plan = copy.deepcopy(house["plan"])
    _nudge_corner(plan, 0.12)
    report = gates.run(plan, context=ctx_of(house, "zoning", "programme"), fix=True)
    assert "fail" in outcomes(report, "module")
    assert not report.changed


def test_without_packs_nothing_is_snapped(house):
    """No programme -> no pack -> no snap tolerance: report, don't move."""
    plan = copy.deepcopy(house["plan"])
    _nudge_corner(plan, 0.02)
    report = gates.run(plan, context=ctx_of(house, "zoning"), fix=True)
    (f,) = by_gate(report, "module")
    assert f.outcome == "fail" and "tolerance unknown" in f.message and not report.changed


def test_check_file_writes_only_with_fix(tmp_path):
    for f in HOUSE.glob("*.json"):
        shutil.copy(f, tmp_path / f.name)
    plan = load_json(tmp_path / "plan.json")
    plan["doors"][0]["offset"] = 2.70004
    (tmp_path / "plan.json").write_text(json.dumps(plan))
    gates.check_file(tmp_path / "plan.json")
    assert load_json(tmp_path / "plan.json")["doors"][0]["offset"] == 2.70004
    gates.check_file(tmp_path / "plan.json", fix=True)
    assert load_json(tmp_path / "plan.json")["doors"][0]["offset"] == 2.7
