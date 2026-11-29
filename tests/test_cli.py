import json
import subprocess
import sys

import pytest

from floorplan_suite import SCHEMA_VERSION
from floorplan_suite.cli import STUBS, main

from conftest import EXAMPLES


def test_version(capsys):
    with pytest.raises(SystemExit) as e:
        main(["--version"])
    assert e.value.code == 0
    assert f"schema {SCHEMA_VERSION}" in capsys.readouterr().out


@pytest.mark.parametrize("cmd", sorted(STUBS))
def test_stub_is_short_and_fails_cleanly(cmd, capsys):
    assert main([cmd]) == 2
    err = capsys.readouterr().err
    assert "not implemented" in err and len(err.splitlines()) == 1


def test_console_script_runs():
    out = subprocess.run([sys.executable, "-m", "floorplan_suite.cli", "--help"], capture_output=True, text=True)
    assert out.returncode == 0
    for cmd in ("programme", "zoning", "plan", "interior", "check", "import", "eval", "pack", "migrate", "preview"):
        assert cmd in out.stdout


def test_check_examples_short_and_ok(capsys):
    files = sorted(str(p) for p in (EXAMPLES / "house-3bed").glob("*.json"))
    assert main(["check", *files]) == 0
    out = capsys.readouterr().out
    assert len(out.splitlines()) < 40
    assert "{" not in out  # summaries, never JSON


def test_check_returns_1_on_failure(tmp_path, capsys):
    plan = json.loads((EXAMPLES / "house-3bed" / "plan.json").read_text())
    plan["doors"] = []
    f = tmp_path / "plan.json"
    f.write_text(json.dumps(plan))
    assert main(["check", str(f)]) == 1
    assert "FAIL" in capsys.readouterr().out


def test_preview_command(tmp_path, capsys):
    assert main(["preview", str(EXAMPLES / "house-3bed" / "site.json"), "-o", str(tmp_path), "--format", "svg"]) == 0
    assert (tmp_path / "site.svg").is_file()
