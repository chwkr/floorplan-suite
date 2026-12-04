"""examples/own-zoning: a zone drawing made outside fps, as you would draw it in Rhino or AutoCAD.

    .venv/bin/python tools/make_own_zoning_example.py [OUT_DIR]   (default: examples/own-zoning)

Draws zones.dxf with plain ezdxf - closed polylines in mm on Z-<ROOM> layers, POINTs on Z-ENTRY-*, an open
polyline on Z-SPINE, no XDATA - as the house-3bed-pipeline layout mirrored east-west. Then runs
fps import -> plan -> interior on it with the house-3bed-pipeline programme and site.
"""
import contextlib
import io
import json
import os
import shutil
import sys
from pathlib import Path

import ezdxf

from floorplan_suite.cli import main

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "examples" / "house-3bed-pipeline"
OUT = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT / "examples" / "own-zoning"
OUT.mkdir(parents=True, exist_ok=True)
for f in ("programme.json", "site.json"):
    shutil.copyfile(SRC / f, OUT / f)

z = json.loads((SRC / "zoning.json").read_text(encoding="utf-8"))
xs = [p[0] for p in z["envelope"]["polygon"]]
x0, x1 = min(xs), max(xs)


def mm(p):  # mirror east-west inside the envelope, metres -> mm
    return (round((x0 + x1 - p[0]) * 1000), round(p[1] * 1000))


doc = ezdxf.new("R2018")
doc.header["$INSUNITS"] = 4  # millimetres
msp = doc.modelspace()
for zone in z["zones"]:
    msp.add_lwpolyline([mm(p) for p in zone["polygon"]], close=True, dxfattribs={"layer": "Z-" + zone["id"][2:].upper()})
for e in z["entries"]:
    msp.add_point(mm(e["point"]), dxfattribs={"layer": "Z-ENTRY-" + e["kind"].upper()})
msp.add_lwpolyline([mm(p) for p in z["spine"]["polyline"]], dxfattribs={"layer": "Z-SPINE"})
doc.saveas(OUT / "zones.dxf")

os.chdir(OUT)
log = []
for args in (["import", "zones.dxf", "--programme", "programme.json", "--site", "site.json", "-o", "zoning.json"],
             ["plan", "zoning.json"], ["interior", "plan.json"]):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        code = main(args)
    log.append(f"$ fps {' '.join(args)}\n{buf.getvalue()}" + (f"(exit {code})\n" if code else ""))
Path("run.txt").write_text("".join(log), encoding="utf-8")
print("".join(log))
with contextlib.redirect_stdout(io.StringIO()):
    main(["preview", "--format", "png", "-o", "previews", "zoning.json", "plan.json", "interior.json"])
