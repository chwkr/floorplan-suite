"""`fps` command line. Prints short summaries, never full JSON."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import SCHEMA_VERSION, __version__

# subcommand -> (help, phase that implements it)
STUBS = {
    "programme": ("brief + type pack -> programme.json (stage 0)", "phase 2"),
    "zoning": ("programme.json + site.json + code pack -> zoning.json (stage 1)", "phase 2"),
    "plan": ("zoning.json or Z-<ROOM> DXF -> plan.json + plan.dxf (stage 2)", "phase 2"),
    "interior": ("plan.json -> interior.json + interior.dxf (stage 3)", "phase 2"),
    "import": ("edited plan.dxf -> plan.json (ids matched via XDATA)", "phase 3"),
    "eval": ("run the eval set and print pass rates", "phase 3"),
    "pack": ("list / validate / show packs", "phase 5"),
}


def _check(ns) -> int:
    from .gates import check_file
    worst = 0
    for f in ns.files:
        report = check_file(f, fix=ns.fix)
        print("\n".join(report.lines(Path(f).name)))
        if report.count("fixable") and not ns.fix:
            print("  (dry run: add --fix to apply the fixable items)")
        worst = max(worst, 0 if report.ok else 1)
    return worst


def _migrate(ns) -> int:
    from .migrate import MigrationError, migrate
    from .stagefiles import load_json, write_json
    status = 0
    for f in ns.files:
        doc = load_json(f)
        try:
            new, steps = migrate(doc)
        except MigrationError as e:
            print(f"{Path(f).name}: {e}", file=sys.stderr)
            status = 1
            continue
        if not steps:
            print(f"{Path(f).name}: already schema {SCHEMA_VERSION}")
            continue
        chain = " -> ".join([steps[0].source] + [s.target for s in steps])
        if ns.write:
            write_json(new, f)
            print(f"{Path(f).name}: migrated {chain}")
        else:
            print(f"{Path(f).name}: would migrate {chain} (add --write to save)")
        for s in steps:
            print(f"  {s.source} -> {s.target}: {s.description}")
    return status


def _preview(ns) -> int:
    from .preview import render_file
    for f in ns.files:
        out = Path(ns.out_dir) / (Path(f).stem + "." + ns.format) if ns.out_dir else Path(f).with_suffix("." + ns.format)
        print(f"{Path(f).name} -> {render_file(f, out)}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="fps", description="floorplan-suite: brief -> furnished 2D floor plan.")
    p.add_argument("--version", action="version",
                   version=f"fps {__version__} (schema {SCHEMA_VERSION})")
    sub = p.add_subparsers(dest="command", metavar="<command>")
    for name, (help_, _phase) in STUBS.items():
        sp = sub.add_parser(name, help=help_)
        sp.add_argument("args", nargs="*", help="arguments (not implemented yet)")

    sp = sub.add_parser("check", help="run the gates on stage files and print a short report")
    sp.add_argument("files", nargs="+", help="stage JSON files (site, programme, zoning, plan, interior)")
    sp.add_argument("--fix", action="store_true", help="apply safe automatic fixes and save the file")
    sp.set_defaults(func=_check)

    sp = sub.add_parser("migrate", help="upgrade stage files to the current schema_version")
    sp.add_argument("files", nargs="+")
    sp.add_argument("--write", action="store_true", help="save the upgraded files (default: dry run)")
    sp.set_defaults(func=_migrate)

    sp = sub.add_parser("preview", help="render an SVG or PNG preview of stage files")
    sp.add_argument("files", nargs="+")
    sp.add_argument("--format", choices=["png", "svg"], default="png")
    sp.add_argument("-o", "--out-dir", help="folder for the previews (default: next to each file)")
    sp.set_defaults(func=_preview)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    ns = parser.parse_args(argv)
    if not ns.command:
        parser.print_help()
        return 0
    if hasattr(ns, "func"):
        return ns.func(ns)
    _help, phase = STUBS[ns.command]
    print(f"fps {ns.command}: not implemented yet (planned for {phase}).", file=sys.stderr)
    return 2


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
