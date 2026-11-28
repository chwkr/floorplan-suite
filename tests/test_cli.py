import subprocess
import sys

import pytest

from floorplan_suite.cli import STUBS, main


def test_version(capsys):
    with pytest.raises(SystemExit) as e:
        main(["--version"])
    assert e.value.code == 0
    assert "schema 0.1.0" in capsys.readouterr().out


@pytest.mark.parametrize("cmd", sorted(STUBS))
def test_stub_is_short_and_fails_cleanly(cmd, capsys):
    assert main([cmd]) == 2
    err = capsys.readouterr().err
    assert "not implemented" in err and len(err.splitlines()) == 1


def test_console_script_runs():
    out = subprocess.run([sys.executable, "-m", "floorplan_suite.cli", "--help"], capture_output=True, text=True)
    assert out.returncode == 0
    for cmd in ("programme", "zoning", "plan", "interior", "check", "import", "eval", "pack", "migrate"):
        assert cmd in out.stdout
