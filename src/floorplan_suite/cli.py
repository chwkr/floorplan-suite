"""`fps` command line. Prints short summaries, never full JSON."""

from __future__ import annotations

import argparse
import sys

from . import SCHEMA_VERSION, __version__

# subcommand -> (help, phase that implements it)
STUBS = {
    "programme": ("brief + type pack -> programme.json (stage 0)", "phase 2"),
    "zoning": ("programme.json + site.json + code pack -> zoning.json (stage 1)", "phase 2"),
    "plan": ("zoning.json or Z-<ROOM> DXF -> plan.json + plan.dxf (stage 2)", "phase 2"),
    "interior": ("plan.json -> interior.json + interior.dxf (stage 3)", "phase 2"),
    "check": ("run the gates for a stage file and print the report", "phase 1b"),
    "import": ("edited plan.dxf -> plan.json (ids matched via XDATA)", "phase 3"),
    "eval": ("run the eval set and print pass rates", "phase 3"),
    "pack": ("list / validate / show packs", "phase 5"),
    "migrate": ("upgrade a stage file to the current schema_version", "phase 1b"),
}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="fps", description="floorplan-suite: brief -> furnished 2D floor plan.")
    p.add_argument("--version", action="version",
                   version=f"fps {__version__} (schema {SCHEMA_VERSION})")
    sub = p.add_subparsers(dest="command", metavar="<command>")
    for name, (help_, _phase) in STUBS.items():
        sp = sub.add_parser(name, help=help_)
        sp.add_argument("args", nargs="*", help="arguments (not implemented yet)")
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    ns = parser.parse_args(argv)
    if not ns.command:
        parser.print_help()
        return 0
    _help, phase = STUBS[ns.command]
    print(f"fps {ns.command}: not implemented yet (planned for {phase}).", file=sys.stderr)
    return 2


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
