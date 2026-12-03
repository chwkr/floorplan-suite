"""pack-research tools: key scan, inheritance blocking, drafts, validate, review table, activate."""

import shutil

import pytest

from floorplan_suite import packs as P
from floorplan_suite import packtools as pt
from floorplan_suite.packs import PackError, Resolver, load_pack, search_dirs

from conftest import FIXTURES, PACKS


def test_keys_read_finds_literals_patterns_prefixes_and_categories():
    kr = pt.keys_read()
    assert "construction.door.jamb" in kr.exact
    assert "egress.travel_distance.max" in kr.exact
    assert "construction.wall.*.thickness" in kr.patterns           # f-string key
    assert "egress.occupant_load_factor.*" in kr.patterns           # prefix
    assert "planning.open_space.min_ratio*" in kr.patterns          # category read narrowed by startswith()
    assert "sanitary" in kr.categories                              # whole category
    assert kr.readers("sanitary.dwelling.wc_min")
    assert kr.readers("construction.wall.external.thickness")
    assert not kr.readers("planning.setback.blank_wall.low_rise")   # in a pack, read by no stage
    assert "areas" in kr.sections and "precedents" not in kr.sections


def test_child_lists_block_parent_values(fixture_dirs):
    child = load_pack("code", "ibc-test-blocked", fixture_dirs)
    parent = load_pack("code", "ibc-2021", fixture_dirs)
    for key in ("egress.travel_distance.max", "egress.exits.min_count"):
        assert key in parent.data["rules"]
        assert key not in child.data["rules"]
        assert not any(p[:2] == ("rules", key) for p in child.origin)
    res = Resolver(child, load_pack("benchmark", "benchmark", fixture_dirs))
    assert res.lookup("egress.travel_distance.max", "house") is None
    assert res.lookup("egress.door.min_clear_width", "house").fallback      # the rest is still inherited


def test_rule_and_block_on_one_key_is_refused(tmp_path):
    (tmp_path / "codes").mkdir()
    text = (PACKS / ".." / "tests" / "fixtures" / "packs" / "codes" / "ibc-test-blocked.yaml").read_text()
    text = text.replace("pack_id: ibc-test-blocked", "pack_id: clash").replace(
        "rules: {}", "rules:\n  egress.exits.min_count: {category: egress, applies_to: {building_types: ['*'], room_types: ['*']},"
                     " value: 1, unit: count, source: x, url: null, status: unverified}")
    (tmp_path / "codes" / "clash.yaml").write_text(text)
    with pytest.raises(PackError, match="both a rule and listed"):
        load_pack("code", "clash", [tmp_path, PACKS])


def test_drafts_are_off_the_default_path(monkeypatch, tmp_path):
    drafts = tmp_path / "drafts"
    (drafts / "codes").mkdir(parents=True)
    text = (FIXTURES / "packs" / "codes" / "ibc-test-blocked.yaml").read_text().replace(
        "pack_id: ibc-test-blocked", "pack_id: draft-only")
    (drafts / "codes" / "draft-only.yaml").write_text(text)
    monkeypatch.setattr(P, "DRAFTS_DIR", drafts)
    monkeypatch.delenv("FPS_DRAFTS", raising=False)
    assert drafts not in search_dirs()
    assert drafts in search_dirs(drafts=True)
    with pytest.raises(PackError):
        load_pack("code", "draft-only", search_dirs())
    monkeypatch.setenv("FPS_DRAFTS", "1")
    assert load_pack("code", "draft-only", search_dirs()).id == "draft-only"


@pytest.mark.parametrize("kind,pid", [("code", "uk-england"), ("type", "townhouse")])
def test_research_drafts_validate(kind, pid):
    v = pt.validate(kind, pid, building_types=["townhouse"])
    assert v.ok, v.errors      # draft or, once approved, active


def test_uk_england_supplies_or_decides_every_townhouse_key():
    rows = pt.supply("uk-england", "townhouse", dirs=search_dirs(drafts=True))
    assert not [s.key for s in rows if s.state in ("missing", "inherited")]
    states = {s.key: s.state for s in rows}
    assert states["egress.travel_distance.max"] == "not_regulated"
    assert states["sanitary.dwelling.wc_min"] == "own"


def test_validate_refuses_code_status_without_url(tmp_path):
    (tmp_path / "codes").mkdir()
    (tmp_path / "codes" / "nourl.yaml").write_text(
        "pack_kind: code\npack_id: nourl\npack_version: 0.0.1\nextends: ibc-2021\nresearched: 2026-12-03\n"
        "review: {status: draft, by: null, date: null}\nrules:\n"
        "  sanitary.dwelling.wc_min: {category: sanitary, applies_to: {building_types: ['*'], room_types: ['*']},"
        " value: 1, unit: count, source: somewhere, url: null, status: code}\n")
    v = pt.validate("code", "nourl", dirs=[tmp_path, PACKS], building_types=["house"])
    assert not v.ok and "needs a url" in v.errors[0]


def test_review_table_marks_inherited_rows():
    rows = pt.review_table("code", "uk-england", building_type="townhouse")
    assert rows[0].startswith("| key | value | source | status | from |")
    assert any("not regulated" in r for r in rows)
    shop = pt.review_table("code", "uk-england", building_type="shop")
    assert any("(inherited)" in r for r in shop)
    ty = pt.review_table("type", "townhouse")
    assert sum("precedent:" in r for r in ty) >= 3


def test_activate_moves_the_draft_and_records_the_review(tmp_path, monkeypatch):
    root = tmp_path / "packs"
    for sub in ("codes", "base", "types", "blocks"):
        shutil.copytree(PACKS / sub, root / sub)
    (root / "drafts" / "codes").mkdir(parents=True)
    src = P.find_pack_file("code", "uk-england", [PACKS / "drafts", PACKS])   # still a draft, or activated
    shutil.copy(src, root / "drafts" / "codes")
    (root / "codes" / "uk-england.yaml").unlink(missing_ok=True)
    for mod in (P, pt):
        monkeypatch.setattr(mod, "DEFAULT_PACKS_DIR", root)
        monkeypatch.setattr(mod, "DRAFTS_DIR", root / "drafts")
    dst = pt.activate("code", "uk-england", "Reviewer", today="2026-12-04")
    assert dst == root / "codes" / "uk-england.yaml"
    assert not (root / "drafts" / "codes" / "uk-england.yaml").exists()
    assert "review: {status: approved, by: Reviewer, date: 2026-12-04}" in dst.read_text()
    with pytest.raises(PackError):
        pt.activate("code", "uk-england", "Reviewer")
