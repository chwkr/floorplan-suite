"""The committed examples are exactly what tools/make_house_example.py produces,
and every provenance entry in them points at a real pack value with the same status."""

import subprocess
import sys

import pytest

from floorplan_suite.packs import list_packs, load_pack

from conftest import EXAMPLES, PACKS, ROOT, STAGES, load_json


def test_examples_match_generator(tmp_path):
    subprocess.run([sys.executable, str(ROOT / "tools" / "make_house_example.py"), str(tmp_path)],
                   check=True, capture_output=True)
    for stage in STAGES:
        assert load_json(tmp_path / f"{stage}.json") == load_json(EXAMPLES / "house-3bed" / f"{stage}.json"), (
            f"{stage}.json is out of date: re-run tools/make_house_example.py")


def _provenance(node, where=""):
    if isinstance(node, dict):
        if {"key", "pack", "status"} <= set(node):
            yield where, node
        for k, v in node.items():
            yield from _provenance(v, f"{where}.{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from _provenance(v, f"{where}[{i}]")


def _packs_by_id():
    """id -> packs with that id (ids are unique per kind; the same id may in principle name packs of two kinds)."""
    out = {}
    for kind, ids in list_packs([PACKS]).items():
        for pid in ids:
            out.setdefault(pid, []).append(load_pack(kind, pid, [PACKS]))
    return out


def _leaf(pack, key):
    rules = pack.data.get("rules") or {}
    if key in rules:
        return rules[key], pack.origin_of("rules", key)
    node = pack.data
    parts = key.split(".")
    for part in parts:
        if not isinstance(node, dict) or part not in node:
            return None, None
        node = node[part]
    return node, pack.origin_of(*parts)


@pytest.mark.parametrize("folder, stage", [("house-3bed", s) for s in STAGES] +
                         [("house-3bed-pipeline", s) for s in ("programme", "zoning", "plan", "interior")])
def test_example_provenance_matches_packs(folder, stage):
    packs = _packs_by_id()
    doc = load_json(EXAMPLES / folder / f"{stage}.json")
    checked = 0
    for where, p in _provenance(doc):
        if "@" not in p["pack"]:
            continue  # user / brief / assumption / schema convention
        pid, version = p["pack"].split("@")
        assert pid in packs, f"{where}: unknown pack {pid}"
        found = [x for x in (_leaf(pk, p["key"]) for pk in packs[pid]) if x[0] is not None]
        leaf, origin = found[0] if found else (None, None)
        assert leaf is not None, f"{where}: {p['key']} not found in {pid}"
        assert origin == p["pack"], f"{where}: {p['key']} comes from {origin}, not {p['pack']}"
        assert leaf["status"] == p["status"], f"{where}: {p['key']} is {leaf['status']} in the pack, {p['status']} here"
        checked += 1
    if stage in ("programme", "zoning", "plan"):
        assert checked > 0
