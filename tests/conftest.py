import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
PACKS = ROOT / "packs"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
STAGES = ["site", "programme", "zoning", "plan", "interior"]


def load_json(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def house():
    d = EXAMPLES / "house-3bed"
    return {s: load_json(d / f"{s}.json") for s in STAGES}


@pytest.fixture(scope="session")
def fixture_dirs():
    """Search path with test fixtures first, then the real packs."""
    return [FIXTURES / "packs", PACKS]
