"""DXF write -> read round trips, checked against the JSON and against the drawn geometry."""

import copy
import math
import re

import ezdxf
import pytest
from ezdxf.math import Matrix44
from shapely.geometry import Point

from floorplan_suite import dxf_io as dx
from floorplan_suite import geometry as g


@pytest.fixture()
def plan_dxf(house, tmp_path):
    return dx.write_plan(house["plan"], tmp_path / "plan.dxf")


def _door_inserts(doc):
    return {dx._get_xdata(e)["id"]: e for e in doc.modelspace().query("INSERT") if e.dxf.layer == "A-DOOR"}


def _wall_lines(doc):
    return {dx._get_xdata(e)["id"]: e for e in doc.modelspace().query("LINE") if e.dxf.layer.startswith("A-WALL-CNTR")}


# ---------------------------------------------------------------- file format


def test_file_is_r2018_mm_and_clean(plan_dxf):
    doc = ezdxf.readfile(plan_dxf)
    assert doc.dxfversion == "AC1032"
    assert doc.header["$INSUNITS"] == 4
    assert doc.header["$DIMSCALE"] == 100
    assert dx.audit(plan_dxf) == []
    for layer in ("A-WALL", "A-WALL-PATT", "A-DOOR", "A-GLAZ", "A-AREA", "A-AREA-IDEN", *dx.WALL_TYPE_LAYER.values()):
        assert layer in doc.layers
    assert not doc.layers.get("A-WALL-CNTR-EXTR").dxf.plot  # centrelines don't print


def test_coordinates_are_millimetres(house, plan_dxf):
    doc = ezdxf.readfile(plan_dxf)
    w = house["plan"]["walls"][0]
    line = _wall_lines(doc)[w["id"]]
    assert (line.dxf.start.x, line.dxf.start.y) == pytest.approx((w["a"][0] * 1000, w["a"][1] * 1000))


def test_ids_in_xdata_and_openings_are_blocks_with_attributes(house, plan_dxf):
    doc = ezdxf.readfile(plan_dxf)
    msp = doc.modelspace()
    ids = {dx._get_xdata(e).get("id") for e in msp if e.has_xdata(dx.APPID)}
    plan = house["plan"]
    for coll in ("walls", "rooms", "doors", "windows"):
        assert {x["id"] for x in plan[coll]} <= ids, coll
    for e in msp.query("INSERT"):
        att = dx._attribs(e)
        assert att["ID"] == dx._get_xdata(e)["id"]
        assert {"KIND", "WIDTH", "WALL"} <= set(att)


def test_wall_outline_has_gaps_at_openings(house, plan_dxf):
    doc = ezdxf.readfile(plan_dxf)
    outlines = [e for e in doc.modelspace().query("LWPOLYLINE") if e.dxf.layer == "A-WALL"]
    assert outlines and all(e.closed for e in outlines)
    solid = g.walls_solid(house["plan"])
    walls = {w["id"]: w for w in house["plan"]["walls"]}
    for o in house["plan"]["doors"] + house["plan"]["windows"]:
        c = g.point_along(walls[o["wall_id"]]["a"], walls[o["wall_id"]]["b"], o["offset"])
        assert not solid.contains(Point(c)), o["id"]


# ---------------------------------------------------------------- round trips


def test_plan_round_trip_is_exact(house, plan_dxf):
    back, issues = dx.read_plan(plan_dxf)
    assert issues == []
    assert back == house["plan"]


def test_interior_round_trip_is_exact(house, tmp_path):
    path = dx.write_interior(house["interior"], house["plan"], tmp_path / "interior.dxf")
    assert dx.audit(path) == []
    interior, plan, issues = dx.read_interior(path)
    assert issues == []
    assert interior == house["interior"]
    assert plan == house["plan"]
    layers = {e.dxf.layer for e in ezdxf.readfile(path).modelspace().query("INSERT")}
    assert {"A-FURN", "A-FLOR-FIXT", "A-FURN-PLHD"} <= layers


def test_zoning_zones_round_trip_on_sanitised_layers(house, tmp_path):
    path = dx.write_zoning(house["zoning"], tmp_path / "zoning.dxf", house["site"])
    assert dx.audit(path) == []
    zones, issues = dx.read_zones(path)
    assert issues == []
    src = {z["id"]: z for z in house["zoning"]["zones"]}
    assert [z["id"] for z in zones] == list(src)
    for z in zones:
        assert re.fullmatch(r"Z-[A-Z0-9_-]+", z["layer"]), z["layer"]
        assert z["polygon"] == src[z["id"]]["polygon"]
        assert z["room_ids"] == src[z["id"]]["room_ids"]


def test_user_zone_sketch_without_ids(tmp_path):
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 4
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (4000, 0), (4000, 3000), (0, 3000)], close=True, dxfattribs={"layer": "Z-LIVING"})
    msp.add_lwpolyline([(0, 3000), (4000, 3000)], dxfattribs={"layer": "Z-BED"})  # open: reported, not guessed
    doc.saveas(tmp_path / "sketch.dxf")
    zones, issues = dx.read_zones(tmp_path / "sketch.dxf")
    assert [z["id"] for z in zones] == ["Z-living"]
    assert zones[0]["polygon"] == [[0.0, 0.0], [4.0, 0.0], [4.0, 3.0], [0.0, 3.0]]
    assert len(issues) == 1 and "open polyline on Z-BED" in issues[0]


# ---------------------------------------------------------------- handing, checked on the drawn geometry


def _arc_checks(doc, plan):
    """For every swing door: the drawn arc centre is the hinge at the right wall end,
    and the drawn arc lies inside the room the door opens into."""
    walls = {w["id"]: w for w in plan["walls"]}
    rooms = {r["id"]: g.polygon(r["polygon"]) for r in plan["rooms"]}
    inserts = _door_inserts(doc)
    for d in plan["doors"]:
        if d["kind"] != "swing":
            continue
        arcs = [e for e in inserts[d["id"]].virtual_entities() if e.dxftype() == "ARC"]
        assert len(arcs) == 1, d["id"]
        arc = arcs[0]
        centre = arc.ocs().to_wcs(arc.dxf.center)
        w = walls[d["wall_id"]]
        s = d["offset"] - d["width"] / 2 if d["hinge"] == "a" else d["offset"] + d["width"] / 2
        hinge = g.point_along(w["a"], w["b"], s)
        assert (centre.x / 1000, centre.y / 1000) == pytest.approx(hinge, abs=1e-3), d["id"]
        pts = list(arc.flattening(10))
        mid = pts[len(pts) // 2]
        assert rooms.get(d["opens_into"], None) is None or rooms[d["opens_into"]].contains(
            Point(mid.x / 1000, mid.y / 1000)), d["id"]
        if d["opens_into"] == "outside":
            assert not any(r.contains(Point(mid.x / 1000, mid.y / 1000)) for r in rooms.values()), d["id"]


def test_drawn_door_swings_match_the_json(house, plan_dxf):
    _arc_checks(ezdxf.readfile(plan_dxf), house["plan"])


def test_every_hinge_and_swing_combination(house, tmp_path):
    """The example hinges every door at `a`; flip hinges and swings so all four handings are written."""
    plan = copy.deepcopy(house["plan"])
    walls = {w["id"]: w for w in plan["walls"]}
    for i, d in enumerate(plan["doors"]):
        if d["kind"] != "swing":
            continue
        w = walls[d["wall_id"]]
        d["hinge"] = "b" if i % 2 == 0 else "a"
        if i % 4 in (0, 1):
            d["opens_into"] = w["right"] if d["opens_into"] == w["left"] else w["left"]
    handings = {(d["hinge"], d["opens_into"] == walls[d["wall_id"]]["left"]) for d in plan["doors"] if d["kind"] == "swing"}
    assert len(handings) == 4
    path = dx.write_plan(plan, tmp_path / "handed.dxf")
    back, issues = dx.read_plan(path)
    assert issues == [] and back["doors"] == plan["doors"]
    _arc_checks(ezdxf.readfile(path), plan)
    test_door_symbol_geometry_matches_the_json({"plan": plan})


@pytest.mark.parametrize("kind", ["swing", "double_swing", "sliding", "pocket", "opening"])
def test_every_door_kind_round_trips(house, tmp_path, kind):
    plan = copy.deepcopy(house["plan"])
    for d in plan["doors"]:
        d["kind"] = kind
        d["hinge"] = "a" if kind == "swing" else None
    path = dx.write_plan(plan, tmp_path / f"{kind}.dxf")
    assert dx.audit(path) == []
    back, issues = dx.read_plan(path)
    assert issues == [] and back["doors"] == plan["doors"]
    if kind == "double_swing":  # both leaves open into the room named in the JSON
        rooms = {r["id"]: g.polygon(r["polygon"]) for r in plan["rooms"]}
        inserts = _door_inserts(ezdxf.readfile(path))
        for d in plan["doors"]:
            if d["opens_into"] == "outside":
                continue
            arcs = [e for e in inserts[d["id"]].virtual_entities() if e.dxftype() == "ARC"]
            assert len(arcs) == 2
            for arc in arcs:
                pts = list(arc.flattening(10))
                mid = pts[len(pts) // 2]
                assert rooms[d["opens_into"]].contains(Point(mid.x / 1000, mid.y / 1000)), d["id"]


def test_door_symbol_geometry_matches_the_json(house):
    """The geometry used by previews, checked the same way."""
    plan = house["plan"]
    walls = {w["id"]: w for w in plan["walls"]}
    rooms = {r["id"]: g.polygon(r["polygon"]) for r in plan["rooms"]}
    for d in plan["doors"]:
        if d["kind"] != "swing":
            continue
        sym = g.door_symbol(d, walls[d["wall_id"]])
        mid = sym["arcs"][0][len(sym["arcs"][0]) // 2]
        if d["opens_into"] != "outside":
            assert rooms[d["opens_into"]].contains(Point(mid)), d["id"]


# ---------------------------------------------------------------- simulated CAD edits


def _mirror_about(p0, p1):
    """Reflection matrix about the line p0-p1 (mm), as the CAD MIRROR command does."""
    ang = math.atan2(p1[1] - p0[1], p1[0] - p0[0])
    return (Matrix44.translate(-p0[0], -p0[1], 0) @ Matrix44.z_rotate(-ang) @ Matrix44.scale(1, -1, 1)
            @ Matrix44.z_rotate(ang) @ Matrix44.translate(p0[0], p0[1], 0))


def _door(plan, did):
    return next(d for d in plan["doors"] if d["id"] == did)


def test_moved_door_keeps_its_id_and_new_offset(house, plan_dxf, tmp_path):
    doc = ezdxf.readfile(plan_dxf)
    d = _door(house["plan"], "D-07")
    w = next(x for x in house["plan"]["walls"] if x["id"] == d["wall_id"])
    _, u, _, _ = g.wall_frame(w)
    _door_inserts(doc)["D-07"].translate(-u[0] * 50, -u[1] * 50, 0)  # its wall is 1.8 m long: 300 would overrun the end
    doc.saveas(tmp_path / "edited.dxf")
    back, issues = dx.read_plan(tmp_path / "edited.dxf")
    assert issues == []
    assert _door(back, "D-07")["offset"] == pytest.approx(d["offset"] - 0.05, abs=1e-3)
    assert _door(back, "D-07")["hinge"] == d["hinge"]


def test_mirrored_door_flips_swing_or_hinge(house, plan_dxf, tmp_path):
    plan = house["plan"]
    d = _door(plan, "D-01")  # main entry on the south wall
    w = next(x for x in plan["walls"] if x["id"] == d["wall_id"])
    doc = ezdxf.readfile(plan_dxf)
    ins = _door_inserts(doc)["D-01"]
    a_mm, b_mm = (w["a"][0] * 1000, w["a"][1] * 1000), (w["b"][0] * 1000, w["b"][1] * 1000)
    ins.transform(_mirror_about(a_mm, b_mm))  # mirror across the wall line: swing flips side
    c = g.point_along(w["a"], w["b"], d["offset"])
    _, u, n, _ = g.wall_frame(w)
    c_mm = (c[0] * 1000, c[1] * 1000)
    other = _door_inserts(doc)["D-09"]
    d9 = _door(plan, "D-09")
    w9 = next(x for x in plan["walls"] if x["id"] == d9["wall_id"])
    c9 = g.point_along(w9["a"], w9["b"], d9["offset"])
    _, u9, n9, _ = g.wall_frame(w9)
    c9_mm = (c9[0] * 1000, c9[1] * 1000)
    # mirror across the line through the door centre, perpendicular to the wall: hinge flips end
    other.transform(_mirror_about(c9_mm, (c9_mm[0] + n9[0] * 1000, c9_mm[1] + n9[1] * 1000)))
    doc.saveas(tmp_path / "mirrored.dxf")
    back, issues = dx.read_plan(tmp_path / "mirrored.dxf")
    assert issues == []
    b1, b9 = _door(back, "D-01"), _door(back, "D-09")
    assert b1["opens_into"] == ("outside" if d["opens_into"] != "outside" else w["left"])
    assert b1["hinge"] == d["hinge"] and b1["offset"] == pytest.approx(d["offset"], abs=1e-3)
    assert b9["hinge"] == ("b" if d9["hinge"] == "a" else "a")
    assert b9["opens_into"] == d9["opens_into"]
    # and the drawn arcs of the edited file agree with what was read back
    _arc_checks(ezdxf.readfile(tmp_path / "mirrored.dxf"), back)


def test_wall_moved_to_another_layer_changes_type_and_thickness(house, plan_dxf, tmp_path):
    plan = house["plan"]
    w = next(x for x in plan["walls"] if x["type"] == "internal")
    doc = ezdxf.readfile(plan_dxf)
    _wall_lines(doc)[w["id"]].dxf.layer = "A-WALL-CNTR-PRTN"
    doc.saveas(tmp_path / "relayer.dxf")
    back, _ = dx.read_plan(tmp_path / "relayer.dxf")
    bw = next(x for x in back["walls"] if x["id"] == w["id"])
    assert bw["type"] == "partition"
    assert bw["thickness"] == plan["wall_types"]["partition"]["thickness"]


def test_wall_geometry_comes_from_the_line_not_xdata(house, plan_dxf, tmp_path):
    w = house["plan"]["walls"][5]
    doc = ezdxf.readfile(plan_dxf)
    line = _wall_lines(doc)[w["id"]]
    line.dxf.end = (line.dxf.end.x + 0, line.dxf.end.y + 0)
    line.dxf.start = (line.dxf.start.x - 300, line.dxf.start.y)
    doc.saveas(tmp_path / "moved.dxf")
    back, _ = dx.read_plan(tmp_path / "moved.dxf")
    bw = next(x for x in back["walls"] if x["id"] == w["id"])
    assert bw["a"] == [g.mm(w["a"][0] - 0.3), w["a"][1]]


def test_wall_without_id_gets_a_new_one_and_is_reported(house, plan_dxf, tmp_path):
    doc = ezdxf.readfile(plan_dxf)
    line = _wall_lines(doc)["W-010"]
    line.discard_xdata(dx.APPID)
    doc.saveas(tmp_path / "noid.dxf")
    back, issues = dx.read_plan(tmp_path / "noid.dxf")
    assert len(back["walls"]) == len(house["plan"]["walls"])
    assert any("without id" in i for i in issues)


def test_plan_without_metadata_still_reads_geometry(house, plan_dxf, tmp_path):
    doc = ezdxf.readfile(plan_dxf)
    del doc.rootdict[dx.APPID]
    doc.saveas(tmp_path / "nometa.dxf")
    back, issues = dx.read_plan(tmp_path / "nometa.dxf")
    assert any("no floorplan-suite metadata" in i for i in issues)
    assert [w["id"] for w in back["walls"]] == [w["id"] for w in house["plan"]["walls"]]
    # thickness falls back to the value in the wall's XDATA
    assert [w["thickness"] for w in back["walls"]] == [w["thickness"] for w in house["plan"]["walls"]]


def test_metre_drawing_is_converted(house, tmp_path):
    """A DXF drawn in metres ($INSUNITS = 6) reads back at the same size."""
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 6
    doc.modelspace().add_lwpolyline([(0, 0), (4, 0), (4, 3), (0, 3)], close=True, dxfattribs={"layer": "Z-LIVING"})
    doc.saveas(tmp_path / "m.dxf")
    zones, _ = dx.read_zones(tmp_path / "m.dxf")
    assert g.area(zones[0]["polygon"]) == pytest.approx(12.0)
