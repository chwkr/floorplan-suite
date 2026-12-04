"""Run the whole pipeline on a brief + site with the fps CLI and keep every stage's output.

    .venv/bin/python tools/make_pipeline_example.py [OUT_DIR] [--brief BRIEF --site SITE]

Defaults: examples/house-3bed/brief.json + site.json into examples/house-3bed-pipeline.
The examples are made with:

    tools/make_pipeline_example.py                                   # house-3bed-pipeline
    tools/make_pipeline_example.py examples/condo-2bed-pipeline --brief evals/briefs/condo-2bed.json --site evals/sites/unit-72.json
    tools/make_pipeline_example.py examples/shop-small-pipeline --brief evals/briefs/shop-small.json --site evals/sites/site-shop.json

Writes into OUT_DIR: brief.json and site.json (copies of the inputs), programme.json, zoning.json (+ options
and zoning.dxf), plan.json + plan.dxf, interior.json + interior.dxf (the furnished plan), previews/*.png,
run.txt (what each fps command printed) and check.txt (`fps check` on every stage file).

The one step a person normally takes, approving the programme checkpoint, is done here by the script and
marked as such: it is NOT a review.

tests/test_pipeline.py checks that the committed JSON equals this script's output.
"""
import argparse
import contextlib
import io
import json
import os
import shutil
from pathlib import Path

from floorplan_suite.cli import main

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "examples" / "house-3bed"

ap = argparse.ArgumentParser()
ap.add_argument("out", nargs="?", default=str(ROOT / "examples" / "house-3bed-pipeline"))
ap.add_argument("--brief", default=str(SRC / "brief.json"))
ap.add_argument("--site", default=str(SRC / "site.json"))
ns = ap.parse_args()
OUT = Path(ns.out).resolve()
OUT.mkdir(parents=True, exist_ok=True)
if Path(ns.brief).resolve() != (OUT / "brief.json"):
    shutil.copyfile(ns.brief, OUT / "brief.json")
if Path(ns.site).resolve() != (OUT / "site.json"):
    shutil.copyfile(ns.site, OUT / "site.json")
os.chdir(OUT)  # relative paths, so the logs and refs do not depend on where the repo is

LOG: list[str] = []


def fps(*args: str, log: list[str] = LOG) -> int:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        code = main(list(args))
    text = f"$ fps {' '.join(args)}\n{buf.getvalue()}" + (f"(exit {code})\n" if code else "")
    print(text, end="")
    log.append(text)
    return code


assert fps("programme", "brief.json", "-o", "programme.json") == 0
prog = json.loads(Path("programme.json").read_text(encoding="utf-8"))
prog["checkpoint"] = {"status": "approved", "approved_by": "tools/make_pipeline_example.py", "date": "2026-11-29",
                      "note": "Approved by script so the later stages can run. Not reviewed by an architect."}
Path("programme.json").write_text(json.dumps(prog, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
LOG.append("(programme.json checkpoint set to approved by the script, not by an architect)\n")
fps("zoning", "programme.json", "site.json", "--variants", "3", "-o", "zoning.json")  # exit 1 on a failing gate
assert Path("zoning.json").is_file()
fps("plan", "zoning.json")          # exit 1 while a plan gate fails (reported, not hidden)
fps("interior", "plan.json")        # exit 1 while required items do not fit (reported, not hidden)
Path("run.txt").write_text("".join(LOG), encoding="utf-8")

stages = [f for f in ("site.json", "programme.json", "zoning.json", "plan.json", "interior.json") if Path(f).is_file()]
checks: list[str] = []
for f in stages:
    fps("check", f, log=checks)
Path("check.txt").write_text("".join(checks), encoding="utf-8")
fps("preview", "--format", "png", "-o", "previews", *stages[1:], log=[])
