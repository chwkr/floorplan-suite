"""migrate: chains steps to the current schema, never guesses, never edits the input."""

import copy
import json

import pytest

from floorplan_suite import SCHEMA_VERSION, migrate as m
from floorplan_suite.cli import main


@pytest.fixture()
def fake_steps(monkeypatch):
    """Two pretend historic steps: 0.0.8 -> 0.0.9 (no-op) -> 0.1.0 (required -> requested_by)."""
    steps: dict = {}
    monkeypatch.setattr(m, "STEPS", steps)

    @m.step("0.0.8", "0.0.9", "nothing changed for these kinds", kinds=("site",))
    def _a(doc):
        raise AssertionError("must not run on a programme")

    @m.step("0.0.9", SCHEMA_VERSION, "programme rooms: required -> requested_by", kinds=("programme",))
    def _b(doc):
        for room in doc["rooms"]:
            room["requested_by"] = "type_pack" if room.pop("required") else "brief"
        return doc

    return steps


def old_programme(house, version="0.0.8"):
    doc = copy.deepcopy(house["programme"])
    doc["schema_version"] = version
    for room in doc["rooms"]:
        del room["requested_by"]
        room["required"] = room["room_type"] == "living"
    return doc


def test_current_file_needs_no_steps(house):
    new, steps = m.migrate(house["plan"])
    assert steps == [] and new == house["plan"]


def test_chain_of_steps(house, fake_steps):
    doc = old_programme(house)
    before = copy.deepcopy(doc)
    new, steps = m.migrate(doc)
    assert [(s.source, s.target) for s in steps] == [("0.0.8", "0.0.9"), ("0.0.9", SCHEMA_VERSION)]
    assert new["schema_version"] == SCHEMA_VERSION
    assert {r["requested_by"] for r in new["rooms"]} == {"type_pack", "brief"}
    assert doc == before


def test_newer_file_is_refused(house):
    doc = copy.deepcopy(house["plan"])
    doc["schema_version"] = "9.0.0"
    with pytest.raises(m.MigrationError, match="newer than this fps"):
        m.migrate(doc)


def test_no_path_is_refused(house, fake_steps):
    doc = copy.deepcopy(house["plan"])
    doc["schema_version"] = "0.0.1"
    with pytest.raises(m.MigrationError, match="no migration from schema 0.0.1"):
        m.migrate(doc)


def test_missing_version_is_refused(house):
    doc = copy.deepcopy(house["plan"])
    del doc["schema_version"]
    with pytest.raises(m.MigrationError, match="no schema_version"):
        m.migrate(doc)


def test_cli_dry_run_then_write(house, fake_steps, tmp_path, capsys):
    f = tmp_path / "programme.json"
    f.write_text(json.dumps(old_programme(house, "0.0.9")))
    assert main(["migrate", str(f)]) == 0
    assert "would migrate 0.0.9 -> " in capsys.readouterr().out
    assert json.loads(f.read_text())["schema_version"] == "0.0.9"
    assert main(["migrate", "--write", str(f)]) == 0
    assert json.loads(f.read_text())["schema_version"] == SCHEMA_VERSION


@pytest.mark.parametrize("stage", ["site", "programme", "zoning", "plan", "interior"])
def test_real_0_1_0_files_migrate_to_valid_current(stage):
    """Files written by fps 0.1.0 (commit 46c17f3) migrate to valid current-schema files."""
    from conftest import FIXTURES, load_json
    from floorplan_suite.schema import validate_stage
    old = load_json(FIXTURES / "v0.1.0" / f"{stage}.json")
    assert old["schema_version"] == "0.1.0"
    new, steps = m.migrate(old)
    assert [s.source for s in steps] == ["0.1.0"] and new["schema_version"] == SCHEMA_VERSION
    assert validate_stage(new) == []
    if stage == "programme":
        assert new["adjacency"]["open_plan"] == []
    if stage == "interior":
        assert {it["library"] for it in new["items"]} == {"residential-blocks", None}
        assert [b["id"] for b in new["block_libraries"]] == ["residential-blocks"]
