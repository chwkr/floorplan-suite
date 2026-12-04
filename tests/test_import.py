"""fps import: CAD edits survive, and anything that cannot be interpreted is reported, never guessed."""

import json
import math
import shutil

import ezdxf
import pytest

import cad
from floorplan_suite import dxf_io as dx
from floorplan_suite import geometry as g
from floorplan_suite.cli import main
from floorplan_suite.gates import check_file
from floorplan_suite.reconcile import errors
from floorplan_suite.schema import validate_stage

from conftest import EXAMPLES, load_json


@pytest.fixture()
def work(tmp_path):
    """A copy of the pipeline example with a fresh plan.dxf, as `fps plan` leaves it."""
    for d in ("house-3bed", "house-3bed-pipeline"):
        shutil.copytree(EXAMPLES / d, tmp_path / d, ignore=shutil.ignore_patterns("*.dxf"))
    w = tmp_path / "house-3bed-pipeline"
    dx.write_plan(load_json(w / "plan.json"), w / "plan.dxf")
    return w


def edit(path, fn):
    doc = ezdxf.readfile(path)
    fn(doc)
    doc.saveas(path)


def pick(plan, coll, i):
    return next(x for x in plan[coll] if x["id"] == i)


def gates(path):
    return {f.gate: f.outcome for f in check_file(path).findings}


# elements of the example, found by the rooms they separate (their numbers change when the plan improves)
PLAN = load_json(EXAMPLES / "house-3bed-pipeline" / "plan.json")


def wall(r1, r2):
    """The longest wall between two rooms."""
    return max((w for w in PLAN["walls"] if {w["left"], w["right"]} == {r1, r2}), key=lambda w: math.dist(w["a"], w["b"]))["id"]


def door_in(wall_id):
    return next(d["id"] for d in PLAN["doors"] if d["wall_id"] == wall_id)


WALL, STEP = wall("R-kitchen", "R-dining"), 0.3    # 0.3 = one module
WALL_DOOR = door_in(WALL)
DOOR = door_in(wall("R-bed3", "R-corridor"))
NEXT = wall("R-bed2", "R-corridor")                # the segment after DOOR's wall on the same side of the corridor
SERVICE = wall("R-kitchen", "R-thai-kitchen")      # between two straight walls
BACK = wall("R-master", "outside")


# ---------------------------------------------------------------- the round trip


def test_cad_edit_survives_import_and_interior(work, capsys):
    before = load_json(work / "plan.json")
    d0 = pick(before, "doors", DOOR)
    sign = 1 if d0["offset"] < math.dist(pick(before, "walls", d0["wall_id"])["a"], pick(before, "walls", d0["wall_id"])["b"]) / 2 else -1

    def by_hand(doc):
        cad.stretch_wall(doc, WALL, STEP * 1000)
        cad.slide_along(doc, DOOR, d0["wall_id"], sign * STEP * 1000)
    edit(work / "plan.dxf", by_hand)

    assert main(["import", str(work / "plan.dxf")]) == 0
    out = capsys.readouterr().out
    assert f"wall {WALL}: moved 0.300 m" in out and f"door {DOOR}: offset" in out
    after = load_json(work / "plan.json")
    assert validate_stage(after) == []
    assert after["refs"]["source_dxf"] == "plan.dxf" and after["refs"]["programme"] == "programme.json"

    # same elements, new places
    for coll in ("walls", "rooms", "doors", "windows"):
        assert {x["id"] for x in after[coll]} == {x["id"] for x in before[coll]}, coll
    w0, w1 = pick(before, "walls", WALL), pick(after, "walls", WALL)
    _, _, n, _ = g.wall_frame(w0)
    for end in ("a", "b"):
        assert w1[end] == pytest.approx([w0[end][0] + n[0] * STEP, w0[end][1] + n[1] * STEP], abs=1e-3)
    assert pick(after, "doors", DOOR)["offset"] == pytest.approx(d0["offset"] + sign * STEP, abs=1e-3)
    assert {k: v for k, v in pick(after, "doors", DOOR).items() if k != "offset"} == \
        {k: v for k, v in d0.items() if k != "offset"}
    # the two rooms beside the wall traded floor; nothing else changed size
    changed = {r["id"] for r in after["rooms"] if r["area_net_m2"] != pick(before, "rooms", r["id"])["area_net_m2"]}
    assert {w0["left"], w0["right"]} <= changed <= {w0["left"], w0["right"], "R-corridor"}
    # (the corridor's own share is half the thickness of the solid wall that got longer or shorter beside it)
    c0, c1 = (pick(p, "rooms", "R-corridor")["area_net_m2"] for p in (before, after))
    assert abs(c1 - c0) <= STEP * w0["thickness"]
    assert all(g.polygon(r["polygon"]).is_valid for r in after["rooms"])
    ok = gates(work / "plan.json")
    assert ok["module"] == ok["reachability"] == ok["adjacency"] == "pass"

    # a later stage runs on the edit and does not undo it
    assert main(["interior", str(work / "plan.json")]) == 0
    assert load_json(work / "plan.json") == after
    ok = gates(work / "interior.json")
    assert ok["furniture_fit"] == ok["required_blocks"] == "pass"
    _, furnished_plan, issues = dx.read_interior(work / "interior.dxf")
    assert errors(issues) == []
    for coll in ("walls", "rooms", "doors", "windows"):
        assert furnished_plan[coll] == after[coll], coll

    # and importing the same file again changes nothing
    assert main(["import", str(work / "plan.dxf")]) == 0
    assert "no change" in capsys.readouterr().out and load_json(work / "plan.json") == after


def test_clean_export_imports_unchanged(work):
    before = load_json(work / "plan.json")
    plan, issues = dx.read_plan(work / "plan.dxf")
    assert issues == [] and plan == before


def test_refs_follow_the_output_folder(work, tmp_path):
    (tmp_path / "elsewhere").mkdir()
    assert main(["import", str(work / "plan.dxf"), "-o", str(tmp_path / "elsewhere" / "plan.json")]) == 0
    plan = load_json(tmp_path / "elsewhere" / "plan.json")
    assert (tmp_path / "elsewhere" / plan["refs"]["programme"]).resolve() == (work / "programme.json").resolve()
    assert gates(tmp_path / "elsewhere" / "plan.json")["adjacency"] == "pass"


# ---------------------------------------------------------------- edits it must understand


def test_moving_only_a_dividing_wall_is_understood(work):
    """Plain MOVE of a wall between two straight walls: its T-junctions slide, the ids stay."""
    before = load_json(work / "plan.json")
    edit(work / "plan.dxf", lambda doc: (cad.move(doc, SERVICE, 0, 300), cad.move(doc, door_in(SERVICE), 0, 300)))  # and its door
    plan, issues = dx.read_plan(work / "plan.dxf")
    assert errors(issues) == [] and issues
    assert {w["id"] for w in plan["walls"]} == {w["id"] for w in before["walls"]}
    r0, r1 = pick(before, "rooms", "R-kitchen"), pick(plan, "rooms", "R-kitchen")
    assert g.area(r1["polygon"]) != pytest.approx(g.area(r0["polygon"]))
    total = sum(g.area(r["polygon"]) for r in plan["rooms"])
    assert total == pytest.approx(sum(g.area(r["polygon"]) for r in before["rooms"]))


def test_moving_a_wall_off_an_open_edge_keeps_the_solid_piece_it_leaves(work):
    """The kitchen wall ends where the corridor opens to the dining room: moved alone, it leaves a solid stub there."""
    before = load_json(work / "plan.json")
    edit(work / "plan.dxf", lambda doc: (cad.move(doc, WALL, 0, 300), cad.move(doc, WALL_DOOR, 0, 300)))
    plan, issues = dx.read_plan(work / "plan.dxf")
    new = {w["id"] for w in plan["walls"]} - {w["id"] for w in before["walls"]}
    assert len(new) == 1 and errors(issues) == []
    stub = pick(plan, "walls", new.copy().pop())
    assert stub["type"] == "internal" and {stub["left"], stub["right"]} == {"R-corridor", "R-dining"}
    assert math.dist(stub["a"], stub["b"]) == pytest.approx(0.3, abs=1e-3)
    assert any("split" in i for i in issues)


def test_door_slid_into_the_next_wall_segment_is_rehosted(work):
    before = load_json(work / "plan.json")
    d = pick(before, "doors", DOOR)
    target = pick(before, "walls", NEXT)     # same corridor side, further along
    L = math.dist(target["a"], target["b"])
    c = g.point_along(target["a"], target["b"], L / 2)
    src = pick(before, "walls", d["wall_id"])
    p = g.point_along(src["a"], src["b"], d["offset"])
    taken = [x for x in before["doors"] if x["wall_id"] == NEXT][0]

    def go(doc):
        doc.modelspace().delete_entity(cad.by_id(doc, taken["id"]))
        cad.move(doc, DOOR, (c[0] - p[0]) * 1000, (c[1] - p[1]) * 1000)
    edit(work / "plan.dxf", go)
    plan, issues = dx.read_plan(work / "plan.dxf")
    assert pick(plan, "doors", DOOR)["wall_id"] == NEXT
    assert any(f"now in {NEXT}" in i for i in issues) and errors(issues) == []


def test_copied_window_gets_a_new_id(work):
    before = load_json(work / "plan.json")
    win = next(x for x in before["windows"]
               if math.dist(*(pick(before, "walls", x["wall_id"])[k] for k in "ab")) > 3 * x["width"])
    w = pick(before, "walls", win["wall_id"])
    _, u, _, _ = g.wall_frame(w)

    def go(doc):
        e = cad.by_id(doc, win["id"])
        c = e.copy()
        doc.modelspace().add_entity(c)
        s = -1 if win["offset"] > math.dist(w["a"], w["b"]) / 2 else 1
        step = (win["width"] + 0.1) * 1000 * s
        c.translate(u[0] * step, u[1] * step, 0)
    edit(work / "plan.dxf", go)
    plan, issues = dx.read_plan(work / "plan.dxf")
    new = {x["id"] for x in plan["windows"]} - {x["id"] for x in before["windows"]}
    assert len(new) == 1 and any(f"copy of {win['id']} -> new {new.copy().pop()}" in i for i in issues)
    assert pick(plan, "windows", win["id"]) == win   # the original is untouched


def test_room_renamed_by_its_label(work):
    def go(doc):
        t = next(e for e in doc.modelspace().query("TEXT") if dx._get_xdata(e).get("id") == "R-bed2"
                 and dx._get_xdata(e)["role"] == "name")
        t.dxf.text = "Guest room"
    edit(work / "plan.dxf", go)
    plan, issues = dx.read_plan(work / "plan.dxf")
    assert pick(plan, "rooms", "R-bed2")["name"] == "Guest room"
    assert errors(issues) == [] and any("renamed" in i for i in issues)


# ---------------------------------------------------------------- edits it must refuse, plainly


def refused(work, capsys, *needles):
    before = (work / "plan.json").read_text()
    assert main(["import", str(work / "plan.dxf")]) == 1
    err = capsys.readouterr().err
    for n in needles:
        assert n in err, err
    assert (work / "plan.json").read_text() == before   # nothing written


def test_moving_only_an_outside_wall_is_reported(work, capsys):
    edit(work / "plan.dxf", lambda doc: cad.move(doc, BACK, 0, 300))
    refused(work, capsys, "R-master", "STRETCH")


def test_wall_moved_without_its_door_is_reported(work, capsys):
    edit(work / "plan.dxf", lambda doc: cad.move(doc, WALL, 0, 300))
    refused(work, capsys, WALL_DOOR, f"0.300 m off the centreline of {WALL}")


def test_door_dragged_off_its_wall_is_reported(work, capsys):
    edit(work / "plan.dxf", lambda doc: cad.move(doc, DOOR, 500, 0))
    refused(work, capsys, DOOR, "not in any wall")


def test_door_past_the_wall_end_is_reported(work, capsys):
    plan = load_json(work / "plan.json")
    d = pick(plan, "doors", DOOR)
    w = pick(plan, "walls", d["wall_id"])
    L = math.dist(w["a"], w["b"])
    edit(work / "plan.dxf", lambda doc: cad.slide_along(doc, DOOR, w["id"], (L - d["offset"] - 0.1) * 1000))
    refused(work, capsys, DOOR, "past the end")


def test_foreign_door_block_is_reported_not_guessed(work, capsys):
    def go(doc):
        doc.blocks.new("MY-DOOR").add_line((0, 0), (900, 0))
        doc.modelspace().add_blockref("MY-DOOR", (5000, 5000), dxfattribs={"layer": "A-DOOR"})
    edit(work / "plan.dxf", go)
    refused(work, capsys, "MY-DOOR", "KIND")


def test_new_partition_without_a_room_is_reported(work, capsys):
    plan = load_json(work / "plan.json")
    x0, y0, x1, y1 = g.polygon(pick(plan, "rooms", "R-living")["polygon"]).bounds
    y = (y0 + y1) / 2

    def go(doc):
        doc.modelspace().add_line((x0 * 1000, y * 1000), (x1 * 1000, y * 1000), dxfattribs={"layer": "A-WALL-CNTR-INTR"})
    edit(work / "plan.dxf", go)
    refused(work, capsys, "no room of its own")


def test_polyline_wall_is_reported(work, capsys):
    edit(work / "plan.dxf", lambda doc: doc.modelspace().add_lwpolyline(
        [(5000, 4000), (6000, 4000)], dxfattribs={"layer": "A-WALL-CNTR-INTR"}))
    refused(work, capsys, "LWPOLYLINE on A-WALL-CNTR-INTR not read")


def test_unknown_layer_and_outline_only_edit_are_noted(work, capsys):
    def go(doc):
        doc.layers.add("MY-NOTES")
        doc.modelspace().add_circle((5000, 5000), 100, dxfattribs={"layer": "MY-NOTES"})
        ring = next(e for e in doc.modelspace().query("LWPOLYLINE") if e.dxf.layer == "A-WALL")
        ring.translate(200, 0, 0)
    edit(work / "plan.dxf", go)
    assert main(["import", str(work / "plan.dxf")]) == 0
    out = capsys.readouterr().out
    assert "CIRCLE on MY-NOTES not read" in out and "only to the outline" in out


def test_drawing_without_metadata_is_refused(work, capsys):
    edit(work / "plan.dxf", lambda doc: doc.rootdict.__delitem__(dx.APPID))
    refused(work, capsys, "no floorplan-suite metadata")


def test_empty_drawing(tmp_path, capsys):
    ezdxf.new("R2018").saveas(tmp_path / "x.dxf")
    assert main(["import", str(tmp_path / "x.dxf")]) == 1
    assert "nothing to import" in capsys.readouterr().err


# ---------------------------------------------------------------- zones


def sketch(zoning, path, *, skip=(), rename=None, entries=True, spine=True):
    """Draw the zones as an architect would from scratch: plain polylines, no XDATA, no metadata."""
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 4
    msp = doc.modelspace()

    def mm(p):
        return (p[0] * 1000, p[1] * 1000)
    for z in zoning["zones"]:
        if z["id"] in skip:
            continue
        layer = (rename or {}).get(z["id"], dx.zone_layer(z["id"]))
        msp.add_lwpolyline([mm(p) for p in z["polygon"]], close=True, dxfattribs={"layer": layer})
    if entries:
        for e in zoning["entries"]:
            msp.add_point(mm(e["point"]), dxfattribs={"layer": f"Z-ENTRY-{e['kind'].upper()}"})
    if spine:
        msp.add_lwpolyline([mm(p) for p in zoning["spine"]["polyline"]], dxfattribs={"layer": "Z-SPINE"})
    doc.saveas(path)
    return path


def imp(work, dxf, out="zoning.json"):
    return main(["import", str(dxf), "--programme", str(work / "programme.json"),
                 "--site", str(work.parent / "house-3bed" / "site.json"), "-o", str(work / out)])


def test_bare_zone_sketch_runs_through_plan_and_interior(work, capsys):
    src = load_json(work / "zoning.json")
    assert imp(work, sketch(src, work / "sketch.dxf", rename={"Z-laundry": "Z-LAUNDRY", "Z-kitchen": "Z-Kitchen"})) == 0
    z = load_json(work / "zoning.json")
    assert validate_stage(z) == []
    assert {x["id"]: x["polygon"] for x in z["zones"]} == {x["id"]: x["polygon"] for x in src["zones"]}
    for k in ("envelope", "setbacks_applied", "module", "entries", "spine"):
        assert z[k] == src[k], k
    assert main(["plan", str(work / "zoning.json")]) == 0
    assert main(["interior", str(work / "plan.json")]) == 0
    old = load_json(EXAMPLES / "house-3bed-pipeline" / "plan.json")
    assert [w["id"] for w in load_json(work / "plan.json")["walls"]] == [w["id"] for w in old["walls"]]


def test_edited_zoning_dxf_keeps_its_metadata(work):
    src = load_json(work / "zoning.json")
    site = load_json(work.parent / "house-3bed" / "site.json")
    dx.write_zoning(src, work / "zoning.dxf", site)
    assert main(["import", str(work / "zoning.dxf")]) == 0
    back = load_json(work / "zoning.json")
    src.pop("placement")     # the solver's own record does not describe a drawing someone may have edited
    assert back == src


@pytest.mark.parametrize("kw, needle", [
    ({"entries": False}, "Z-ENTRY-MAIN"),
    ({"spine": False}, "Z-SPINE"),
    ({"skip": ["Z-laundry"]}, "R-laundry: no zone drawn"),
    ({"rename": {"Z-bed2": "Z-BEDROOM"}}, "2 rooms of this type"),
    ({"rename": {"Z-bed2": "Z-GYM"}}, "Z-GYM: no room in the programme"),
])
def test_incomplete_sketch_is_reported_not_filled_in(work, capsys, kw, needle):
    before = (work / "zoning.json").read_text()
    assert imp(work, sketch(load_json(work / "zoning.json"), work / "s.dxf", **kw)) == 1
    assert needle in capsys.readouterr().err and (work / "zoning.json").read_text() == before


def test_overlapping_zones_are_reported(work, capsys):
    src = load_json(work / "zoning.json")
    z = next(x for x in src["zones"] if x["id"] == "Z-laundry")
    z["polygon"] = [[x, y - 0.6] for x, y in z["polygon"]]
    assert imp(work, sketch(src, work / "s.dxf")) == 1
    assert "overlap" in capsys.readouterr().err


def test_sketch_needs_a_programme_and_site(work, capsys):
    p = sketch(load_json(work / "zoning.json"), work / "s.dxf")
    assert main(["import", str(p), "-o", str(work / "z2.json")]) == 1
    err = capsys.readouterr().err
    assert "--programme" in err and "--site" in err and not (work / "z2.json").exists()


def test_zone_sketch_from_a_cad_export_with_heavy_polylines(work):
    """Rhino and some AutoCAD export settings write 2D POLYLINE, not LWPOLYLINE; closed by a repeated vertex."""
    src = load_json(work / "zoning.json")
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 6   # metres, as a Rhino model in metres exports
    msp = doc.modelspace()
    for z in src["zones"]:
        msp.add_polyline2d([tuple(p) for p in z["polygon"]] + [tuple(z["polygon"][0])], dxfattribs={"layer": dx.zone_layer(z["id"])})
    for e in src["entries"]:
        msp.add_point(tuple(e["point"]), dxfattribs={"layer": f"Z-ENTRY-{e['kind'].upper()}"})
    msp.add_polyline2d([tuple(p) for p in src["spine"]["polyline"]], dxfattribs={"layer": "Z-SPINE"})
    doc.saveas(work / "rhino.dxf")
    assert imp(work, work / "rhino.dxf") == 0
    assert {x["id"]: x["polygon"] for x in load_json(work / "zoning.json")["zones"]} == {x["id"]: x["polygon"] for x in src["zones"]}
