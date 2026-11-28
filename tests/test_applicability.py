"""Rules are keyed by building_type x room_type: house-only rules never fire on a shop."""

import pytest

from floorplan_suite.packs import Resolver, applies, load_pack

from conftest import FIXTURES, PACKS, load_json

HOUSE_ONLY = ("parking.carport", "furniture_minimums.carport", "ergonomics.kitchen.work_triangle",
              "planning.open_space.min_ratio.residential", "sanitary.dwelling")


@pytest.fixture(scope="module")
def shop():
    return load_json(FIXTURES / "shop" / "programme.json")


@pytest.mark.parametrize("code_id", ["th-mr55", "ibc-2021"])
def test_house_only_rules_do_not_fire_on_shop(shop, code_id):
    r = Resolver(load_pack("code", code_id, [PACKS]), load_pack("benchmark", "benchmark", [PACKS]))
    room_types = [room["room_type"] for room in shop["rooms"]]
    fired = [x.key for x in r.applicable(shop["building_type"], room_types)]
    assert fired, "the shop should still get its own rules"
    leaked = [k for k in fired if k.startswith(HOUSE_ONLY)]
    assert leaked == []
    # even asking about a carport directly returns nothing for a shop
    assert r.lookup("parking.carport.bay_width", "shop", "carport") is None
    assert r.applicable("shop", ["carport"], category="parking") == []


def test_house_does_get_the_carport_rules():
    r = Resolver(load_pack("code", "th-mr55", [PACKS]), load_pack("benchmark", "benchmark", [PACKS]))
    fired = {x.key for x in r.applicable("house", ["carport"])}
    assert {"parking.carport.bay_width", "parking.carport.bay_length"} <= fired
    assert "planning.open_space.min_ratio.residential" in fired


def test_shop_rules_do_not_fire_on_house():
    r = Resolver(load_pack("code", "th-mr55", [PACKS]), load_pack("benchmark", "benchmark", [PACKS]))
    fired = {x.key for x in r.applicable("house")}
    assert "room_minimums.ceiling_height.commercial" not in fired
    assert "accessibility.ramp.max_slope" not in fired
    assert "ergonomics.retail.aisle.min_clear_width" not in fired


def test_wildcard_must_be_explicit():
    rule = {"applies_to": {"building_types": ["house"], "room_types": ["kitchen"]}}
    assert applies(rule, "house", ["kitchen"])
    assert not applies(rule, "house", ["bedroom"])
    assert not applies(rule, "shop", ["kitchen"])
    star = {"applies_to": {"building_types": ["*"], "room_types": ["*"]}}
    assert applies(star, "shop", ["anything"])
