"""Run the whole pipeline on examples/house-3bed/brief.json + site.json with the fps CLI.

    .venv/bin/python tools/make_pipeline_example.py [OUT_DIR]   (default: examples/house-3bed-pipeline)

Writes programme, zoning (+ options), plan (+ plan.dxf) and interior (+ interior.dxf, the
furnished plan). The one step a person normally takes, approving the programme checkpoint,
is done here by the script and marked as such: it is NOT a review.

tests/test_pipeline_example.py checks that the committed JSON equals this script's output.
"""
import json
import sys
from pathlib import Path

from floorplan_suite.cli import main

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "examples" / "house-3bed"
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "examples" / "house-3bed-pipeline"
OUT.mkdir(parents=True, exist_ok=True)


def fps(*args: str) -> int:
    print("$ fps " + " ".join(args))
    return main(list(args))


assert fps("programme", str(SRC / "brief.json"), "-o", str(OUT / "programme.json")) == 0
prog_path = OUT / "programme.json"
prog = json.loads(prog_path.read_text(encoding="utf-8"))
prog["checkpoint"] = {"status": "approved", "approved_by": "tools/make_pipeline_example.py", "date": "2026-11-29",
                      "note": "Approved by script so the later stages can run. Not reviewed by an architect."}
prog_path.write_text(json.dumps(prog, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
assert fps("zoning", str(prog_path), str(SRC / "site.json"), "--variants", "3", "-o", str(OUT / "zoning.json")) == 0
assert fps("plan", str(OUT / "zoning.json")) == 0
fps("interior", str(OUT / "plan.json"))  # exit 1 while required items do not fit (reported, not hidden)
