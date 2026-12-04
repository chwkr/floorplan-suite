"""The wheel ships packs/ as floorplan_suite._packs: every pack folder must be a listed package."""

import tomllib

from conftest import PACKS, ROOT


def test_every_pack_folder_ships_in_the_wheel():
    cfg = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["setuptools"]
    listed = set(cfg["packages"])
    assert cfg["package-dir"]["floorplan_suite._packs"] == "packs"
    folders = {"floorplan_suite._packs"} | {
        "floorplan_suite._packs." + ".".join(d.relative_to(PACKS).parts)
        for d in PACKS.rglob("*") if d.is_dir() and "__pycache__" not in d.parts}
    assert folders <= listed, f"add to [tool.setuptools] packages: {sorted(folders - listed)}"
