"""Pack inheritance, provenance, fallback reporting and pack integrity."""

import pytest

from floorplan_suite.packs import PackError, Resolver, load_blocks, load_pack, list_packs

from conftest import FIXTURES, PACKS


# ---------------------------------------------------------------- inheritance


def test_code_child_overrides_one_value_and_inherits_the_rest(fixture_dirs):
    parent = load_pack("code", "th-mr55", fixture_dirs)
    child = load_pack("code", "th-test-city", fixture_dirs)
    key = "planning.open_space.min_ratio.residential"

    assert child.chain == ["th-test-city@0.0.1", "th-mr55@0.1.0"]
    assert child.data["rules"][key]["value"] == 40
    assert child.origin_of("rules", key) == "th-test-city@0.0.1"
    assert set(child.data["rules"]) == set(parent.data["rules"])
    for k, rule in parent.data["rules"].items():
        if k == key:
            continue
        assert child.data["rules"][k] == rule
        assert child.origin_of("rules", k) == "th-mr55@0.1.0"
        assert child.is_inherited("rules", k)
    # metadata the child did not restate is inherited too
    assert child.data["jurisdiction"] == parent.data["jurisdiction"]
    assert child.data["climate_default"] == parent.data["climate_default"]


def test_type_child_overrides_one_value_and_inherits_the_rest(fixture_dirs):
    house = load_pack("type", "house", fixture_dirs)
    wide = load_pack("type", "house-wide-span", fixture_dirs)
    assert wide.data["grid"]["span_max"]["value"] == 7.2
    assert wide.origin_of("grid", "span_max") == "house-wide-span@0.0.1"
    assert wide.data["grid"]["span_min"] == house.data["grid"]["span_min"]
    assert wide.origin_of("grid", "span_min") == "residential@0.4.0"
    for section in ("programme", "areas", "adjacency", "zones", "routes", "furnishing", "room_types", "blocks"):
        assert wide.data[section] == house.data[section], section


def test_house_inherits_residential():
    house = load_pack("type", "house", [PACKS])
    assert house.chain == ["house@0.2.0", "residential@0.4.0"]
    assert house.data["abstract"] is False
    # inherited untouched
    assert house.data["areas"]["bedroom"]["value"] == 12.0
    assert house.origin_of("areas", "bedroom") == "residential@0.4.0"
    assert house.data["routes"]["separate"] == ["guest", "family", "service"]
    # added by the child
    assert house.origin_of("areas", "carport") == "house@0.2.0"
    assert "carport" in house.data["room_types"] and "living" in house.data["room_types"]
    # lists replace whole
    assert ["kitchen", "thai_kitchen"] in house.data["adjacency"]["must_touch"]


def test_atomic_value_replaced_whole_keeps_no_parent_citation(fixture_dirs):
    child = load_pack("code", "th-test-city", fixture_dirs)
    rule = child.data["rules"]["planning.open_space.min_ratio.residential"]
    assert rule["source"] == "test fixture (not a real regulation)"
    assert "note" not in rule  # the parent's note did not leak into the replaced rule


def test_circular_extends_is_an_error(tmp_path):
    d = tmp_path / "codes"
    d.mkdir()
    for a, b in (("loop-a", "loop-b"), ("loop-b", "loop-a")):
        (d / f"{a}.yaml").write_text(
            f"pack_kind: code\npack_id: {a}\npack_version: 0.0.1\nextends: {b}\nresearched: 2026-11-28\n"
            "review: {status: draft, by: null, date: null}\nrules: {}\n")
    with pytest.raises(PackError, match="circular"):
        load_pack("code", "loop-a", [tmp_path])


def test_missing_pack_is_an_error():
    with pytest.raises(PackError, match="not found"):
        load_pack("code", "xx-nowhere", [PACKS])


# ---------------------------------------------------------------- resolver / fallback


def test_lookup_reports_fallbacks(fixture_dirs):
    r = Resolver(load_pack("code", "th-test-city", fixture_dirs), load_pack("benchmark", "benchmark", fixture_dirs))
    own = r.lookup("planning.open_space.min_ratio.residential", "house")
    assert own.value == 40 and own.pack == "th-test-city@0.0.1" and not own.fallback
    parent = r.lookup("planning.setback.wall_with_openings.low_rise", "house")
    assert parent.pack == "th-mr55@0.1.0" and parent.fallback
    bench = r.lookup("ergonomics.corridor.min_clear_width.dwelling", "house", "corridor")
    assert bench.pack == "benchmark@0.4.0" and bench.fallback
    assert bench.provenance() == {"key": bench.key, "pack": "benchmark@0.4.0", "status": "unverified", "fallback": True}


def test_unverified_values_are_flagged():
    r = Resolver(load_pack("code", "th-mr55", [PACKS]), load_pack("benchmark", "benchmark", [PACKS]))
    code_rules = [x for x in r.applicable("house") if x.pack.startswith("th-mr55")]
    assert code_rules and all(x.unverified for x in code_rules)


def test_all_code_values_unverified_with_no_invented_urls():
    for pid in list_packs([PACKS])["code"]:
        pack = load_pack("code", pid, [PACKS])
        for key, rule in pack.data["rules"].items():
            assert rule["status"] == "unverified", f"{pid}:{key}"
            assert rule["url"] is None, f"{pid}:{key}"


def test_lookup_respects_room_type():
    r = Resolver(load_pack("code", "th-mr55", [PACKS]), load_pack("benchmark", "benchmark", [PACKS]))
    assert r.lookup("furniture_minimums.bedroom.short_side", "house", "bedroom").value == 2.7
    assert r.lookup("furniture_minimums.bedroom.short_side", "house", "kitchen") is None


# ---------------------------------------------------------------- pack integrity


def test_type_pack_integrity():
    house = load_pack("type", "house", [PACKS]).data
    rtypes = set(house["room_types"])
    prog = house["programme"]["required"] + house["programme"]["optional"]
    assert set(prog) <= rtypes
    zoned = [rt for lst in house["zones"].values() for rt in lst]
    assert sorted(zoned) == sorted(set(zoned)), "a room type is in two zones"
    assert set(prog) <= set(zoned), "every programme room type has a zone"
    for pair_list in house["adjacency"].values():
        for a, b in pair_list:
            assert a in rtypes and b in rtypes
    assert set(house["areas"]) >= set(house["programme"]["required"])
    assert house["precedents"] == []  # filled only by pack-research


def test_furnishing_blocks_exist_in_libraries():
    house = load_pack("type", "house", [PACKS]).data
    blocks = load_blocks(house["blocks"], [PACKS])
    for room, spec in house["furnishing"].items():
        for blk in [*spec["required"], *spec["optional"]]:
            assert blk in blocks, f"{room}: {blk} missing from {house['blocks']}"


def test_benchmark_derived_from_references_exist():
    bench = load_pack("benchmark", "benchmark", [PACKS]).data["rules"]
    blocks = load_blocks(["residential-blocks", "retail"], [PACKS])
    for key, rule in bench.items():
        for ref in rule.get("derived_from", []):
            if ref.startswith("blocks."):
                assert ref[7:] in blocks, f"{key}: {ref}"
            else:
                assert ref in bench, f"{key}: {ref}"


def test_list_packs():
    found = list_packs([PACKS])
    assert {"house", "residential"} <= set(found["type"])
    assert {"th-mr55", "ibc-2021"} <= set(found["code"])
    assert found["benchmark"] == ["benchmark"]
    assert {"residential-blocks", "retail"} <= set(found["blocks"])


def test_fixture_dir_is_not_a_real_pack_location():
    assert not (PACKS / "codes" / "th-test-city.yaml").exists()
    assert (FIXTURES / "packs" / "codes" / "th-test-city.yaml").exists()


def test_benchmark_status_needs_a_citation(tmp_path):
    (tmp_path / "base").mkdir()
    src = (PACKS / "base" / "benchmark.yaml").read_text()
    # the module is the one cited `benchmark` value; strip its citation
    bad = src.replace("source: floorplan-suite convention (planning module, all geometry snaps to it)",
                      "source: common practice; citation to add at review", 1)
    assert bad != src
    (tmp_path / "base" / "benchmark.yaml").write_text(bad)
    with pytest.raises(PackError, match="needs a citation"):
        load_pack("benchmark", "benchmark", [tmp_path])


def test_no_shipped_pack_claims_benchmark_without_citation():
    from floorplan_suite.packs import uncited_benchmarks
    for kind, ids in list_packs([PACKS]).items():
        for pid in ids:
            assert uncited_benchmarks(load_pack(kind, pid, [PACKS]).data) == [], f"{kind}:{pid}"


def test_per_vehicle_area_rule_needs_per_vehicle_minimum():
    from floorplan_suite.schema import validate_pack
    house = load_pack("type", "house", [PACKS])
    carport = house.data["areas"]["carport"]
    assert carport["basis"] == "per_vehicle" and carport["min_m2_per_vehicle"] > 0
    data = {**house.data, "areas": {**house.data["areas"], "carport": {k: v for k, v in carport.items()
                                                                        if k != "min_m2_per_vehicle"}}}
    assert validate_pack(data, resolved=True)
    living = {**house.data["areas"]["living"], "min_m2_per_vehicle": 1.0}
    assert validate_pack({**house.data, "areas": {**house.data["areas"], "living": living}}, resolved=True)
