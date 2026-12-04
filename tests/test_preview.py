"""Previews render for every stage of every example, as SVG and PNG."""

import json
import xml.etree.ElementTree as ET

import pytest

from floorplan_suite.preview import render, render_file
from floorplan_suite.stagefiles import load_context, load_json

from conftest import EXAMPLES, FIXTURES, STAGES

EXAMPLE_FILES = sorted(p for d in EXAMPLES.iterdir() if d.is_dir() for p in d.glob("*.json") if p.name != "brief.json")  # brief is an input, not drawn


@pytest.mark.parametrize("path", EXAMPLE_FILES, ids=lambda p: f"{p.parent.name}/{p.stem}")
@pytest.mark.parametrize("fmt", ["svg", "png"])
def test_every_example_renders(path, fmt, tmp_path):
    out = render_file(path, tmp_path / f"{path.stem}.{fmt}")
    data = out.read_bytes()
    assert len(data) > 5000
    if fmt == "png":
        assert data[:8] == b"\x89PNG\r\n\x1a\n"
    else:
        root = ET.fromstring(data)
        assert root.tag.endswith("svg")
        doc = json.loads(path.read_text())
        title = "Unit" if doc.get("envelope_type") == "unit" else doc["kind"].capitalize()
        assert title in data.decode("utf-8")  # the stage title is in the drawing (a condo unit's site says Unit)


def test_every_stage_is_covered():
    assert {p.stem for p in EXAMPLE_FILES} >= set(STAGES)


def test_context_is_loaded_from_refs():
    plan = load_json(EXAMPLES / "house-3bed" / "plan.json")
    assert set(load_context(plan, EXAMPLES / "house-3bed")) == {"zoning", "site", "programme"}
    interior = load_json(EXAMPLES / "house-3bed" / "interior.json")
    assert {"plan", "zoning"} <= set(load_context(interior, EXAMPLES / "house-3bed"))


def test_draft_programme_with_pack_and_assumed_rooms(tmp_path):
    out = render_file(FIXTURES / "shop" / "programme.json", tmp_path / "shop.svg")
    assert "DRAFT" in out.read_text(encoding="utf-8")


def test_unknown_kind_is_refused(tmp_path):
    with pytest.raises(ValueError):
        render({"kind": "nonsense"}, tmp_path / "x.png")
