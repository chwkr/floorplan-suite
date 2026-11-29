"""Every schema is valid 2020-12; every example and pack validates; versions are present."""

import copy
import json

import pytest
from jsonschema import Draft202012Validator

from floorplan_suite.packs import KIND_DIRS, load_pack, read_yaml
from floorplan_suite.schema import PACK_SCHEMAS, STAGE_SCHEMAS, validate_pack, validate_stage

from conftest import EXAMPLES, FIXTURES, PACKS, load_json

SCHEMA_DIR = PACKS.parent / "src" / "floorplan_suite" / "schema"
EXAMPLE_FILES = sorted(EXAMPLES.glob("*/*.json")) + sorted(p for p in FIXTURES.glob("*/*.json") if p.parent.name != "v0.1.0")
PACK_FILES = sorted(p for sub in KIND_DIRS.values() for p in (PACKS / sub).glob("*.yaml"))


@pytest.mark.parametrize("path", sorted(SCHEMA_DIR.glob("*.schema.json")), ids=lambda p: p.name)
def test_schema_is_valid_2020_12(path):
    schema = json.loads(path.read_text())
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    Draft202012Validator.check_schema(schema)


def test_all_stage_and_pack_schemas_exist():
    names = {p.name for p in SCHEMA_DIR.glob("*.schema.json")}
    assert set(STAGE_SCHEMAS.values()) <= names
    assert set(PACK_SCHEMAS.values()) <= names


def test_every_stage_has_an_example():
    kinds = {load_json(p)["kind"] for p in (EXAMPLES / "house-3bed").glob("*.json")}
    assert kinds == set(STAGE_SCHEMAS)


@pytest.mark.parametrize("path", EXAMPLE_FILES, ids=lambda p: f"{p.parent.name}/{p.name}")
def test_example_validates(path):
    doc = load_json(path)
    assert "schema_version" in doc
    assert doc["units"] == {"length": "m", "area": "m2", "angle": "deg"}
    errors = validate_stage(doc)
    assert errors == [], "\n".join(errors)


@pytest.mark.parametrize("path", PACK_FILES, ids=lambda p: f"{p.parent.name}/{p.name}")
def test_pack_loads_and_validates(path):
    raw = read_yaml(path)
    assert "pack_version" in raw
    pack = load_pack(raw["pack_kind"], raw["pack_id"], [PACKS])
    assert validate_pack(pack.data, resolved=True) == []


def test_missing_schema_version_fails(house):
    doc = copy.deepcopy(house["plan"])
    del doc["schema_version"]
    assert any("schema_version" in e for e in validate_stage(doc))


def test_rule_without_applies_to_is_rejected():
    raw = read_yaml(PACKS / "codes" / "th-mr55.yaml")
    key = next(iter(raw["rules"]))
    del raw["rules"][key]["applies_to"]
    assert any("applies_to" in e for e in validate_pack(raw))


def test_code_status_cannot_be_benchmark():
    raw = read_yaml(PACKS / "codes" / "th-mr55.yaml")
    key = next(iter(raw["rules"]))
    raw["rules"][key]["status"] = "benchmark"
    assert validate_pack(raw) != []


def test_benchmark_status_cannot_be_code():
    raw = read_yaml(PACKS / "base" / "benchmark.yaml")
    key = next(iter(raw["rules"]))
    raw["rules"][key]["status"] = "code"
    assert validate_pack(raw) != []


def test_rule_without_source_is_rejected():
    raw = read_yaml(PACKS / "base" / "benchmark.yaml")
    key = next(iter(raw["rules"]))
    del raw["rules"][key]["source"]
    assert validate_pack(raw) != []


def test_v1_is_single_storey(house):
    doc = copy.deepcopy(house["programme"])
    doc["storeys"] = 2
    assert validate_stage(doc) != []
