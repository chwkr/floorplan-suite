"""`fps` command line. Prints short summaries, never full JSON."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import SCHEMA_VERSION, __version__

# subcommand -> (help, phase that implements it)
STUBS: dict[str, tuple[str, str]] = {}


MAX_CHANGES = 20     # lines of the fps import change list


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
    status = 0
    for f in ns.files:
        out = Path(ns.out_dir) / (Path(f).stem + "." + ns.format) if ns.out_dir else Path(f).with_suffix("." + ns.format)
        try:
            print(f"{Path(f).name} -> {render_file(f, out)}")
        except ValueError as e:
            print(f"{Path(f).name}: {e}", file=sys.stderr)
            status = 1
    return status


def _rel(target: Path, out_dir: Path) -> str:
    import os
    return os.path.relpath(Path(target).resolve(), Path(out_dir).resolve())


def _gate_lines(doc: dict, out: Path) -> tuple[list[str], bool]:
    from .gates import run
    from .stagefiles import load_context
    report = run(doc, context=load_context(doc, out.parent))
    return report.lines(out.name), report.ok


def _stage_errors(fn):
    """Turn the stage modules' own errors into a one-line message and exit code 1."""
    def wrap(ns):
        from .packs import PackError
        from .plan import PlanError
        from .programme import BriefError
        from .zoning import ZoningError
        try:
            return fn(ns)
        except (BriefError, ZoningError, PlanError, PackError) as e:
            print(f"fps {ns.command}: {e}", file=sys.stderr)
            return 1
    return wrap


@_stage_errors
def _programme(ns) -> int:
    from .programme import build_programme
    from .stagefiles import load_json, write_json
    brief = load_json(ns.brief)
    out = Path(ns.output or Path(ns.brief).with_name("programme.json"))
    site = load_json(ns.site) if ns.site else None
    if site:
        from .schema import validate_stage
        errors = validate_stage(site, "site")
        if errors:
            print(f"fps programme: {ns.site}: {'; '.join(errors[:3])}", file=sys.stderr)
            return 1
    prog, notes = build_programme(brief, site=site, refs={"site": _rel(ns.site, out.parent)} if site else None)
    write_json(prog, out)
    added = [r["id"] for r in prog["rooms"] if r["requested_by"] != "brief"]
    todo = sum(1 for a in prog["assumptions"] if a["status"] == "to_confirm")
    print(f"{out}: {len(prog['rooms'])} rooms, net {prog['totals']['net_m2']:g} m² "
          f"({prog['totals']['net_with_circulation_m2']:g} m² with {prog['circulation']['allowance_pct']:g} % circulation), "
          f"{prog['capacity']['occupants']} occupants")
    if added:
        print(f"  added by the type pack: {', '.join(added)}")
    for n in notes:
        print(f"  note: {n}")
    print(f"  checkpoint: draft — review rooms and {todo} assumption(s), then set checkpoint.status to approved")
    lines, ok = _gate_lines(prog, out)
    print("\n".join(lines[1:]))
    return 0 if ok else 1


@_stage_errors
def _zoning(ns) -> int:
    from . import dxf_io
    from .stagefiles import load_json, write_json
    from .zoning import build_zoning
    prog, site = load_json(ns.programme), load_json(ns.site)
    out = Path(ns.output or Path(ns.programme).with_name("zoning.json"))
    refs = {"programme": _rel(ns.programme, out.parent), "site": _rel(ns.site, out.parent)}
    options = build_zoning(prog, site, archetype=ns.archetype, private_side=ns.private_side,
                           variants=ns.variants, refs=refs)
    status = 0
    for n, (doc, notes) in enumerate(options, 1):
        path = out if n == 1 else out.with_name(f"{out.stem}-option-{n}{out.suffix}")
        write_json(doc, path)
        dxf_io.write_zoning(doc, path.with_suffix(".dxf"), site)  # editable zones; fps import reads them back
        pl = doc["placement"]
        print(f"option {n}: {path.name} — {doc['archetype']}, private side {pl['private_side']}, footprint "
              f"{pl['footprint']['width']:g} x {pl['footprint']['depth']:g} m, score {pl['score']:g}")
        for note in notes:
            print(f"  note: {note}")
        lines, ok = _gate_lines(doc, path)
        shown = lines[1:] if n == 1 else [lines[0].split(": ", 1)[-1]]  # full report for option 1 only
        print("\n".join("  " + l for l in shown))
        status = status or (0 if ok else 1)
    if len(options) > 1:
        print(f"{out.name} is option 1 (lowest score). To use another, copy it over {out.name}.")
    return status


@_stage_errors
def _plan(ns) -> int:
    from . import dxf_io
    from .plan import build_plan
    from .stagefiles import load_context, load_json, write_json
    zoning = load_json(ns.zoning)
    ctx = load_context(zoning, Path(ns.zoning).parent)
    if "programme" not in ctx or "site" not in ctx:
        print("fps plan: zoning.json must refer to programme.json and site.json (refs)", file=sys.stderr)
        return 1
    out = Path(ns.output or Path(ns.zoning).with_name("plan.json"))
    zref = Path(ns.zoning).parent
    refs = {"zoning": _rel(ns.zoning, out.parent), "source_dxf": None,
            "programme": _rel(zref / zoning["refs"]["programme"], out.parent),
            "site": _rel(zref / zoning["refs"]["site"], out.parent)}
    plan, notes = build_plan(zoning, ctx["programme"], ctx["site"], refs=refs)
    write_json(plan, out)
    dxf = dxf_io.write_plan(plan, out.with_suffix(".dxf"))
    t = plan["totals"]
    print(f"{out}: {len(plan['rooms'])} rooms, {len(plan['walls'])} walls, {len(plan['doors'])} doors, "
          f"{len(plan['windows'])} windows; net {t['net_m2']:g} m², gross {t['gross_m2']:g} m² -> {dxf.name}")
    for n in notes:
        print(f"  note: {n}")
    lines, ok = _gate_lines(plan, out)
    print("\n".join(lines[1:]))
    return 0 if ok else 1


@_stage_errors
def _interior(ns) -> int:
    from . import dxf_io
    from .interior import build_interior
    from .stagefiles import load_context, load_json, write_json
    plan = load_json(ns.plan)
    ctx = load_context(plan, Path(ns.plan).parent)
    if "programme" not in ctx:
        print("fps interior: plan.json must refer to programme.json (refs)", file=sys.stderr)
        return 1
    out = Path(ns.output or Path(ns.plan).with_name("interior.json"))
    interior, notes = build_interior(plan, ctx["programme"], refs={"plan": _rel(ns.plan, out.parent)},
                                     site=ctx.get("site"))
    write_json(interior, out)
    dxf = dxf_io.write_interior(interior, plan, out.with_suffix(".dxf"))
    print(f"{out}: {len(interior['items'])} items, {len(interior['warnings'])} warning(s) -> {dxf.name} (furnished plan)")
    for w in interior["warnings"]:
        print(f"  {w['code']}: {w['message']}")
    lines, ok = _gate_lines(interior, out)
    print("\n".join(lines[1:]))
    return 0 if ok else 1


@_stage_errors
def _import(ns) -> int:
    from . import importer
    from .reconcile import errors
    from .schema import validate_stage
    from .stagefiles import load_json, write_json
    dxf = Path(ns.dxf)
    if not dxf.is_file():
        print(f"fps import: {dxf} not found", file=sys.stderr)
        return 1
    kind = importer.drawing_kind(dxf)
    if kind is None:
        print(f"fps import: {dxf.name} has no A-WALL-CNTR-* walls and no Z-<ROOM> zones; nothing to import", file=sys.stderr)
        return 1
    out = Path(ns.output or dxf.with_name(f"{kind}.json"))
    if kind == "plan":
        doc, issues = importer.import_plan(dxf, out)
    else:
        doc, issues = importer.import_zoning(dxf, out, programme=ns.programme, site=ns.site)
    bad = errors(issues)
    notes = [i for i in issues if i not in bad]
    if not bad:
        bad = validate_stage(doc, kind)[:5]
    if bad:
        print(f"{dxf.name}: not imported, {out.name} left as it was — {len(bad)} thing(s) I can't interpret:", file=sys.stderr)
        print("\n".join(f"  ERROR    {i}" for i in bad), file=sys.stderr)
        if notes:
            print("\n".join(f"  note: {i}" for i in notes), file=sys.stderr)
        return 1
    before = load_json(out) if out.is_file() and kind == "plan" else None
    write_json(doc, out)
    count = f"{len(doc['walls'])} walls, {len(doc['rooms'])} rooms, {len(doc['doors'])} doors, " \
            f"{len(doc['windows'])} windows" if kind == "plan" else f"{len(doc['zones'])} zones, {len(doc['entries'])} entries"
    print(f"{dxf.name} -> {out}: {count}")
    if before is not None:
        changes = importer.diff_plans(before, doc)
        print(f"  {len(changes)} change(s) from the {out.name} it replaces:" if changes else f"  no change from {out.name}")
        for c in changes[:MAX_CHANGES]:
            print(f"    {c}")
        if len(changes) > MAX_CHANGES:
            print(f"    ... and {len(changes) - MAX_CHANGES} more")
    for i in notes:
        print(f"  note: {i}")
    lines, ok = _gate_lines(doc, out)
    print("\n".join(lines[1:]))
    return 0 if ok else 1


def _eval(ns) -> int:
    from . import evals
    folder = Path(ns.evals_dir) if ns.evals_dir else evals.EVALS_DIR
    if not ns.evals_dir and not (folder / "cases.yaml").is_file():  # a pip install: the eval set is in the repo
        folder = Path("evals")
    out_root = Path(ns.results) if ns.results else folder / "results"
    if not (folder / "cases.yaml").is_file():
        print(f"fps eval: no cases.yaml in {folder}. The eval set is in the repository: run fps eval in a clone,"
              " or pass --evals-dir", file=sys.stderr)
        return 1
    try:
        doc = evals.run_set(folder, out_root, only=ns.only, say=print)
    except evals.EvalError as e:
        print(f"fps eval: {e}", file=sys.stderr)
        return 1
    print(f"fps eval {doc['run']}: {len(doc['results'])} case(s), expectations per stage")
    print("\n".join(evals.lines(doc)))
    old = evals.load_json(Path(ns.compare) / "results.json") if ns.compare else \
        (evals.previous(out_root, doc["run"], ns.only) or evals.baseline(folder, ns.only))
    if old:
        ch = evals.compare(old, doc)
        print(f"  compared with {old['run']}: " + ("no change" if not ch else f"{len(ch)} change(s)"))
        for c in ch[:MAX_CHANGES]:
            print(f"    {c}")
    print(f"  results: {doc['folder']} (contact_sheet.png, summary.csv, results.json); trend: {out_root / 'history.csv'}")
    if ns.save_baseline:
        if ns.only:
            print("  --save-baseline ignored: run the whole set (without --only) to set a baseline", file=sys.stderr)
        else:
            print(f"  baseline: {evals.save_baseline(doc, folder)} (commit it)")
    return 1 if evals.failed(doc) else 0


def _pack(ns) -> int:
    from . import packtools as pt
    from .packs import PackError, list_packs, search_dirs
    dirs = search_dirs(drafts=True)
    try:
        if ns.action == "list":
            active, drafts = list_packs(search_dirs(drafts=False)), list_packs([pt.DRAFTS_DIR])
            for kind in ("code", "type", "benchmark", "blocks"):
                d = [f"{x} (draft)" for x in drafts[kind]]
                print(f"{kind:9s} {', '.join(active[kind] + d) or '—'}")
            return 0
        if ns.action == "keys":
            return _pack_keys(ns, pt, dirs)
        if ns.action == "validate":
            v = pt.validate(ns.kind, ns.id, dirs=dirs, building_types=ns.building_type and [ns.building_type])
            print(f"{ns.kind} pack {ns.id}: " + ("valid" if v.ok else f"{len(v.errors)} error(s)") +
                  (f", {len(v.warnings)} warning(s)" if v.warnings else ""))
            for tag, items in (("ERROR", v.errors), ("WARN", v.warnings), ("INFO", v.infos)):
                for i in items[:ns.limit]:
                    print(f"  {tag:5s} {i}")
                if len(items) > ns.limit:
                    print(f"  {tag:5s} ... {len(items) - ns.limit} more")
            return 0 if v.ok else 1
        if ns.action == "table":
            print("\n".join(pt.review_table(ns.kind, ns.id, dirs=dirs, building_type=ns.building_type)))
            return 0
        if ns.action == "activate":
            if not ns.by:
                print("fps pack activate: --by <reviewer> is required", file=sys.stderr)
                return 1
            print(f"activated: {pt.activate(ns.kind, ns.id, ns.by)}")
            return 0
    except PackError as e:
        print(f"fps pack {ns.action}: {e}", file=sys.stderr)
        return 1
    return 2


def _pack_keys(ns, pt, dirs) -> int:
    kinds = "all" if ns.all else "code"
    if ns.kind == "type":
        kr = pt.keys_read()
        print("type-pack sections the stages read:")
        for sec in pt.TYPE_SECTIONS:
            files = kr.sections.get(sec)
            print(f"  {sec:12s} {', '.join(sorted(files)) if files else '(not read by a stage)'}")
        return 0
    if not ns.code:
        kr = pt.keys_read()
        print(f"rule keys the stages read ({'all categories' if ns.all else 'code categories; --all adds the benchmark'}):")
        for k in sorted(kr.exact):
            if ns.all or k.split(".")[0] in pt.CODE_CATEGORIES:
                print(f"  {k}")
        for p in sorted(kr.patterns):
            if ns.all or p.split(".")[0] in pt.CODE_CATEGORIES:
                print(f"  {p}   (pattern)")
        cats = [c for c in sorted(kr.categories) if ns.all or c in pt.CODE_CATEGORIES]
        print(f"  whole categories: {', '.join(cats)}")
        return 0
    bt = ns.building_type or "house"
    rows = pt.supply(ns.code, bt, type_id=ns.type, dirs=dirs, kinds=kinds)
    print(f"keys the stages read for a {bt} under {ns.code}" + (f" + {ns.type}" if ns.type else "") + ":")
    for s in rows:
        if s.state == "n/a" and not ns.verbose:
            continue
        what = {"own": f"{s.value} ({s.status})", "inherited": f"{s.value} ({s.status}) FALLBACK from {s.pack}",
                "benchmark": f"{s.value} ({s.status}) FALLBACK from {s.pack}",
                "type": f"{s.value} ({s.status}) from type pack {s.pack}",
                "pending": f"pending research: {s.note}", "not_regulated": f"not regulated: {s.note}",
                "missing": "MISSING (gate says n/a)", "n/a": "rule exists for other building types only"}[s.state]
        print(f"  {s.key:48s} {what}")
    counts = {}
    for s in rows:
        counts[s.state] = counts.get(s.state, 0) + 1
    print("  " + ", ".join(f"{v} {k}" for k, v in sorted(counts.items())))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="fps", description="floorplan-suite: brief -> furnished 2D floor plan.")
    p.add_argument("--version", action="version",
                   version=f"fps {__version__} (schema {SCHEMA_VERSION})")
    sub = p.add_subparsers(dest="command", metavar="<command>")
    for name, (help_, _phase) in STUBS.items():
        sp = sub.add_parser(name, help=help_)
        sp.add_argument("args", nargs="*", help="arguments (not implemented yet)")

    sp = sub.add_parser("pack", help="list, keys, validate, table (review), activate packs")
    sp.add_argument("action", choices=["list", "keys", "validate", "table", "activate"])
    sp.add_argument("kind", nargs="?", choices=["code", "type", "benchmark", "blocks"])
    sp.add_argument("id", nargs="?")
    sp.add_argument("--code", help="keys: code pack whose supply to show (a fallback report)")
    sp.add_argument("--type", help="keys: type pack to include in the lookup")
    sp.add_argument("--building-type", help="keys/validate/table: building type to check (default: house for keys)")
    sp.add_argument("--all", action="store_true", help="keys: include benchmark categories, not only code ones")
    sp.add_argument("--verbose", action="store_true", help="keys: also list rules scoped to other building types")
    sp.add_argument("--by", help="activate: reviewer name recorded in review")
    sp.add_argument("--limit", type=int, default=20, help="validate: lines per section")
    sp.set_defaults(func=_pack)

    sp = sub.add_parser("programme", help="brief.json + type pack -> programme.json (stage 0, checkpoint draft)")
    sp.add_argument("brief")
    sp.add_argument("--site", help="site.json: checks the lot or street frontage; a unit's envelope sets the total area")
    sp.add_argument("-o", "--output", help="default: programme.json next to the brief")
    sp.set_defaults(func=_programme)

    sp = sub.add_parser("zoning", help="programme.json + site.json -> zoning.json (stage 1)")
    sp.add_argument("programme")
    sp.add_argument("site")
    sp.add_argument("--archetype", default="auto", help="layout archetype (default: the first the type pack lists: linear, unit_facade or front_back)")
    sp.add_argument("--private-side", default="auto", choices=["auto", "north", "east", "south", "west"],
                    help="side of the private wing, across the road frontage (default: the vehicle-access side)")
    sp.add_argument("--variants", type=int, default=1, help="write up to N options, best first")
    sp.add_argument("-o", "--output", help="default: zoning.json next to the programme")
    sp.set_defaults(func=_zoning)

    sp = sub.add_parser("plan", help="zoning.json -> plan.json + plan.dxf (stage 2)")
    sp.add_argument("zoning")
    sp.add_argument("-o", "--output", help="default: plan.json next to the zoning")
    sp.set_defaults(func=_plan)

    sp = sub.add_parser("interior", help="plan.json -> interior.json + interior.dxf, the furnished plan (stage 3)")
    sp.add_argument("plan")
    sp.add_argument("-o", "--output", help="default: interior.json next to the plan")
    sp.set_defaults(func=_interior)

    sp = sub.add_parser("import", help="edited plan.dxf -> plan.json, or a zone drawing -> zoning.json (ids matched via XDATA)")
    sp.add_argument("dxf")
    sp.add_argument("--programme", help="zone sketch only: programme.json (default: the one the drawing refers to)")
    sp.add_argument("--site", help="zone sketch only: site.json (default: the one the drawing refers to)")
    sp.add_argument("-o", "--output", help="default: plan.json / zoning.json next to the DXF")
    sp.set_defaults(func=_import)

    sp = sub.add_parser("check", help="run the gates on stage files and print a short report")
    sp.add_argument("files", nargs="+", help="stage JSON files (site, programme, zoning, plan, interior)")
    sp.add_argument("--fix", action="store_true", help="apply safe automatic fixes and save the file")
    sp.set_defaults(func=_check)

    sp = sub.add_parser("eval", help="run the eval set: pass rate per stage, design metrics, contact sheet")
    sp.add_argument("--only", nargs="+", metavar="CASE", help="run only these cases")
    sp.add_argument("--evals-dir", help="folder with cases.yaml (default: evals/)")
    sp.add_argument("--results", help="where runs are saved (default: <evals-dir>/results)")
    sp.add_argument("--compare", metavar="RUN_DIR", help="an earlier run folder (default: the latest one of the same cases)")
    sp.add_argument("--save-baseline", action="store_true", help="also write evals/baseline.json, the committed run to compare with")
    sp.set_defaults(func=_eval)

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
