"""floorplan-suite core: schemas, packs, geometry, DXF, gates. No agent-specific code."""

from pathlib import Path

__version__ = "0.1.0"

#: schema_version written into every stage JSON produced by this release.
SCHEMA_VERSION = "0.2.0"

_REPO_PACKS = Path(__file__).resolve().parents[2] / "packs"
_BUNDLED_PACKS = Path(__file__).resolve().parent / "_packs"

#: The packs that ship with fps: the repository's packs/ in a source checkout or editable install,
#: else the copy bundled in the wheel (floorplan_suite/_packs). Add your own with FPS_PACKS.
DEFAULT_PACKS_DIR = _REPO_PACKS if (_REPO_PACKS / "types").is_dir() else _BUNDLED_PACKS
