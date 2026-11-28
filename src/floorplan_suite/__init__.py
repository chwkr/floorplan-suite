"""floorplan-suite core: schemas, packs, geometry, DXF, gates. No agent-specific code."""

from pathlib import Path

__version__ = "0.1.0.dev0"

#: schema_version written into every stage JSON produced by this release.
SCHEMA_VERSION = "0.1.0"

#: Repository-level packs directory (editable install). Override with FPS_PACKS.
DEFAULT_PACKS_DIR = Path(__file__).resolve().parents[2] / "packs"
