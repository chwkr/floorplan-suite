"""The eval runner: one real case end to end, and the judging logic on made-up results."""

import copy
import csv

import pytest

from floorplan_suite import evals
from floorplan_suite.cli import main
from floorplan_suite.packs import load_pack

from conftest import EXAMPLES, PACKS, ROOT, load_json

SET = ROOT / "evals"


def test_set_is_complete_and_consistent():
    cases = evals.load_cases(SET)
    live = [c for c in cases if c.get("status") != "slot"]
    assert 10 <= len(live) <= 30
    briefs = [load_json(SET / "briefs" / f"{c['brief']}.json") for c in live]
    assert {b["building_type"] for b in briefs} == {"house", "condo_unit", "shop", "townhouse"}
    for c in live:
        assert (SET / "briefs" / f"{c['brief']}.json").is_file() and (SET / "sites" / f"{c['site']}.json").is_file()
    from floorplan_suite.gates import GATES
    names = {n for _, n, _ in GATES} | {"schema"}
    for c in live:
        for s in evals.STAGES:
            assert set(c["expected"][s]) <= names | {"error"}, c["id"]
        for k in c["known"]:
            assert k["stage"] in evals.STAGES and k["got"] and k["why"]
    with (SET / "scores.csv").open() as fh:
        assert {r["case"] for r in csv.DictReader(fh)} == {c["id"] for c in cases}


def test_one_case_end_to_end(tmp_path, capsys):
    args = ["eval", "--only", "house-terrace", "house-3bed-nothai", "--results", str(tmp_path)]
    assert main(args) == 0
    out = capsys.readouterr().out
    # house-3bed-nothai's zoning carries a known zone_areas issue (evals/cases.yaml): counted, but the run passes
    assert "zoning     1/2 pass (50 %), 1 known issue(s)" in out and "interior   1/1 pass" in out
    run = next(p for p in tmp_path.iterdir() if p.is_dir())
    doc = load_json(run / "results.json")
    r = {x["id"]: x for x in doc["results"]}
    assert r["house-terrace"]["stages"]["zoning"]["outcome"] == "error" and r["house-terrace"]["metrics"] is None
    assert set(evals.METRICS) <= set(r["house-3bed-nothai"]["metrics"])
    for f in ("contact_sheet.png", "summary.csv", "house-3bed-nothai/interior.png", "house-3bed-nothai/plan.json"):
        assert (run / f).is_file()
    assert "Not reviewed" in load_json(run / "house-3bed-nothai" / "programme.json")["checkpoint"]["note"]
    assert len((tmp_path / "history.csv").read_text().splitlines()) == 2
    assert main(args) == 0    # a second run compares itself with the first, and is deterministic
    assert "no change" in capsys.readouterr().out


def _res(zoning):
    return {"id": "x", "stages": {"programme": {"outcome": "ok", "gates": {"schema": "pass"}}, "zoning": zoning}}


def _case(known=(), **zoning):
    exp = {"programme": {"schema": "pass"}, "zoning": zoning, "plan": {}, "interior": {}}
    return {"id": "x", "expected": exp, "known": list(known)}


@pytest.mark.parametrize("case, got, verdict", [
    (_case(adjacency="pass"), {"outcome": "ok", "gates": {"adjacency": "pass"}}, "pass"),
    (_case(adjacency="pass"), {"outcome": "ok", "gates": {"adjacency": "fail"}}, "FAIL"),
    (_case(adjacency="pass"), {"outcome": "ok", "gates": {}}, "FAIL"),
    (_case(adjacency="pass"), {"outcome": "error", "error": "boom"}, "FAIL"),
    (_case(error="too deep"), {"outcome": "error", "error": "it is too deep"}, "pass"),
    (_case(error="too deep"), {"outcome": "error", "error": "other"}, "FAIL"),
    (_case(error="too deep"), {"outcome": "ok", "gates": {}}, "FAIL"),
    (_case([{"stage": "zoning", "gate": "adjacency", "got": "fail"}], adjacency="pass"),
     {"outcome": "ok", "gates": {"adjacency": "fail"}}, "known"),
    (_case([{"stage": "zoning", "gate": "adjacency", "got": "fail"}], adjacency="pass", module="pass"),
     {"outcome": "ok", "gates": {"adjacency": "fail", "module": "fail"}}, "FAIL"),  # a known issue hides nothing else
    (_case([{"stage": "zoning", "gate": "adjacency", "got": "would_fail"}], adjacency="pass"),
     {"outcome": "ok", "gates": {"adjacency": "fail"}}, "FAIL"),                    # a worse outcome is not the known one
    (_case([{"stage": "zoning", "got": "boom"}], adjacency="pass"), {"outcome": "error", "error": "boom: 3"}, "known"),
])
def test_judging(case, got, verdict):
    r = _res(copy.deepcopy(got))
    evals.judge(case, r)
    assert r["stages"]["zoning"]["verdict"] == verdict
    rates = evals.stage_rates([r])
    assert rates["zoning"]["passed"] == (verdict == "pass")   # known issues never count as a pass
    assert rates["plan"]["rate"] is None


@pytest.mark.parametrize("message, verdict", [
    ("room_areas: net areas — would fail: R-laundry 8.0 m² (range 3–8) against x", "known"),
    ("room_areas: net areas — would fail: R-laundry 8.0 m² (range 3–8); R-bed2 17.0 m² (range 9–16) against x", "FAIL"),
    ("room_areas: net areas — would fail: R-bed2 17.0 m² (range 9–16) against x", "FAIL"),
])
def test_known_issue_covers_only_its_own_rooms(message, verdict):
    r = _res({"outcome": "ok", "gates": {"room_areas": "would_fail"}, "messages": [message]})
    evals.judge(_case([{"stage": "zoning", "gate": "room_areas", "got": "would_fail", "refs": ["R-laundry"]}],
                      room_areas="would_pass"), r)
    assert r["stages"]["zoning"]["verdict"] == verdict


def test_known_issue_that_is_gone_is_pointed_out():
    r = _res({"outcome": "ok", "gates": {"adjacency": "pass"}})
    evals.judge(_case([{"stage": "zoning", "gate": "adjacency", "got": "fail"}], adjacency="pass"), r)
    assert r["fixed_known"] == ["zoning adjacency"]


def test_metrics_of_the_hand_made_plan():
    plan = load_json(EXAMPLES / "house-3bed" / "plan.json")
    m = evals.metrics(plan, load_pack("type", "house", [PACKS]))
    assert m["net_to_gross"] == plan["totals"]["net_to_gross"]
    corr = sum(r["area_net_m2"] for r in plan["rooms"] if r["room_type"] == "corridor")
    net = sum(r["area_net_m2"] for r in plan["rooms"] if r["enclosed"])
    assert m["circulation_pct"] == round(100 * corr / net, 1)
    assert 0 < m["compactness"] < 0.79                         # no orthogonal plan beats a square
    assert m["daylit_room_pct"] == 100.0
    plan["windows"] = [w for w in plan["windows"] if w["room_id"] != "R-living"]
    n = m["habitable_rooms"]
    assert evals.metrics(plan, load_pack("type", "house", [PACKS]))["daylit_room_pct"] == round(100 * (n - 1) / n, 1)


def test_score_states(tmp_path):
    head = "case,score,fingerprint,scored_by,date,notes\n"
    (tmp_path / "scores.csv").write_text(head + "a,4,abc,me,2026-11-30,ok\nb,,,,,\n")
    assert evals.load_scores(tmp_path) == {"a": {"case": "a", "score": 4.0, "fingerprint": "abc", "scored_by": "me",
                                                 "date": "2026-11-30", "notes": "ok"}}
    for bad in ("6", "good"):
        (tmp_path / "scores.csv").write_text(head + f"a,{bad},,,,\n")
        with pytest.raises(evals.EvalError):
            evals.load_scores(tmp_path)


def test_unknown_case_is_refused(tmp_path, capsys):
    assert main(["eval", "--only", "nope", "--results", str(tmp_path)]) == 1
    assert "no such case" in capsys.readouterr().err
