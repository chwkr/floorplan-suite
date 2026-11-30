"""Gate framework: checks run on a stage file, with automatic fixes where they are safe.

Each gate returns findings with one of these outcomes:

    pass     the check holds
    fail     the check does not hold, against a value that is pure geometry or has status code/secondary/benchmark
    warn     the check depends on an *unverified* pack value ("would pass" / "would fail", never pass/fail),
             or something needs the architect's attention without being wrong (e.g. a placeholder block)
    fixable  a safe automatic fix exists; run with fix=True (``fps check --fix``) to apply it
    fixed    the fix was applied (fix=True)
    info     something to know that is not a check result
    skipped  the gate could not run (missing context file, invalid file)

Fixes are dry-run by default: nothing changes unless fix=True. Every pack value a gate
uses is recorded, and the report names each one that came from a parent pack or the benchmark.
"""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

from shapely.ops import unary_union

from . import geometry as g
from .packs import PackError, Resolved, Resolver, load_pack
from .schema import validate_stage
from .stagefiles import load_context, load_json, write_json

OUTCOMES = ("fail", "warn", "fixable", "fixed", "info", "skipped", "pass")


UNIT_TEXT = {"percent": " %", "m2": " m²", "m": " m", "deg": "°", "ratio": "", "count": ""}


def _unit(unit: str) -> str:
    return UNIT_TEXT.get(unit, f" {unit}" if unit else "")


@dataclass
class Finding:
    gate: str
    outcome: str
    message: str
    refs: list[str] = field(default_factory=list)
    would: str | None = None    # for a warn against an unverified value: the verdict it would give (pass | fail)


@dataclass
class Report:
    stage: str
    findings: list[Finding]
    values: list[dict]          # provenance of every pack value the gates used
    changed: bool = False       # fixes were applied to the document

    def count(self, outcome: str) -> int:
        return sum(1 for f in self.findings if f.outcome == outcome)

    @property
    def ok(self) -> bool:
        return self.count("fail") == 0

    @property
    def fallbacks(self) -> list[dict]:
        return [v for v in self.values if v.get("fallback")]

    def lines(self, name: str | None = None) -> list[str]:
        """Short plain-language report."""
        counts = ", ".join(f"{self.count(o)} {o}" for o in ("fail", "warn", "fixable", "fixed") if self.count(o))
        out = [f"{name or self.stage} ({self.stage}): {counts or 'all gates pass'}"]
        for o in OUTCOMES:
            if o == "pass":
                continue
            for f in self.findings:
                if f.outcome == o:
                    out.append(f"  {o.upper():8s} {f.gate}: {f.message}")
        passed = [f.gate for f in self.findings if f.outcome == "pass"]
        if passed:
            out.append(f"  PASS     {', '.join(dict.fromkeys(passed))}")
        if self.fallbacks:
            out.append("  Fallback values: " + "; ".join(
                f"{v['key']} = {v['value']:g}{_unit(v.get('unit', ''))} from {v['pack']} ({v['status']})"
                for v in self.fallbacks))
        return out


@dataclass
class Context:
    doc: dict
    stage: str
    others: dict[str, dict]
    fix: bool = False
    dirs: list[Path] | None = None
    values: list[dict] = field(default_factory=list)
    changed: bool = False
    _resolver: Resolver | None = None

    def programme(self) -> dict | None:
        return self.doc if self.stage == "programme" else self.others.get("programme")

    def building_type(self) -> str | None:
        for d in (self.doc, self.others.get("plan"), self.others.get("zoning"), self.programme()):
            if d and d.get("building_type"):
                return d["building_type"]
        return None

    def resolver(self) -> Resolver | None:
        """Resolver for the packs named in the programme (None if no programme is reachable)."""
        if self._resolver is None:
            prog = self.programme()
            if not prog:
                return None
            p = prog["packs"]
            try:
                self._resolver = Resolver(load_pack("code", p["code"]["id"], self.dirs),
                                          load_pack("benchmark", p["benchmark"]["id"], self.dirs),
                                          load_pack("type", p["type"]["id"], self.dirs))
            except PackError:
                return None
        return self._resolver

    def use(self, rule: Resolved) -> Resolved:
        rec = {**rule.provenance(), "value": rule.value, "unit": rule.unit}
        if rec not in self.values:
            self.values.append(rec)
        return rule

    def lookup(self, key: str, room_type: str | None = None) -> Resolved | None:
        r = self.resolver()
        bt = self.building_type()
        if r is None or bt is None:
            return None
        found = r.lookup(key, bt, room_type)
        return self.use(found) if found else None

    def judge(self, gate: str, ok: bool, what: str, rule: Resolved, refs: Iterable[str] = ()) -> Finding:
        """pass/fail against a verified value; warn ("would pass/fail") against an unverified one."""
        cite = f"{rule.key} = {rule.value:g}{_unit(rule.unit)} from {rule.pack}"
        if rule.unverified:
            return Finding(gate, "warn", f"{what} — would {'pass' if ok else 'fail'} against unverified {cite}", list(refs),
                           would="pass" if ok else "fail")
        return Finding(gate, "pass" if ok else "fail", f"{what} ({cite}, {rule.status})", list(refs))


Gate = Callable[[Context], Iterable[Finding]]
GATES: list[tuple[tuple[str, ...], str, Gate]] = []


def gate(*stages: str):
    """Register a gate for the given stages (in order of registration)."""
    def wrap(fn: Gate) -> Gate:
        GATES.append((stages, fn.__name__, fn))
        return fn
    return wrap


# --------------------------------------------------------------------------- running


def run(doc: dict, stage: str | None = None, context: dict[str, dict] | None = None, *,
        fix: bool = False, dirs: list[Path] | None = None) -> Report:
    """Run every gate for the stage. With fix=True, safe fixes are applied to a copy (Report.changed)."""
    stage = stage or doc.get("kind", "?")
    ctx = Context(doc=copy.deepcopy(doc) if fix else doc, stage=stage, others=context or {}, fix=fix, dirs=dirs)
    findings: list[Finding] = []
    errors = validate_stage(doc, stage)
    if errors:
        more = f" (+{len(errors) - 3} more)" if len(errors) > 3 else ""
        findings.append(Finding("schema", "fail", "; ".join(errors[:3]) + more))
        findings.append(Finding("gates", "skipped", "other gates run once the file is valid"))
        return Report(stage, findings, [])
    findings.append(Finding("schema", "pass", f"valid {stage} file"))
    if stage in ("zoning", "plan") and (broken := _broken_outlines(doc)):
        findings.append(Finding("clean_outlines", "fail", f"outline crosses or touches itself: {', '.join(broken)}", broken))
        findings.append(Finding("gates", "skipped", "other gates run once the outlines are fixed"))
        return Report(stage, findings, [])
    for stages, name, fn in GATES:
        if stage in stages:
            findings.extend(fn(ctx))
    if ctx.changed:
        errors = validate_stage(ctx.doc, stage)
        if errors:  # a fix must never break the file
            raise AssertionError(f"auto-fix produced an invalid file: {errors[:3]}")
    report = Report(stage, findings, ctx.values, changed=ctx.changed)
    report.doc = ctx.doc  # type: ignore[attr-defined]
    return report


def _broken_outlines(doc: dict) -> list[str]:
    """Zones or rooms whose polygon is not simple; no other gate can measure those."""
    return [x["id"] for x in doc.get("zones") or doc.get("rooms") or [] if not g.polygon(x["polygon"]).is_valid]


def check_file(path: str | Path, *, fix: bool = False, dirs: list[Path] | None = None) -> Report:
    """Run the gates on a stage file (loading the files it refers to). With fix=True, writes the fixed file."""
    path = Path(path)
    doc = load_json(path)
    report = run(doc, context=load_context(doc, path.parent), fix=fix, dirs=dirs)
    if fix and report.changed:
        write_json(report.doc, path)  # type: ignore[attr-defined]
    return report


# --------------------------------------------------------------------------- gates: every stage

NON_LENGTH_KEYS = {"latitude", "longitude", "net_to_gross", "allowance_pct", "schema_version"}


def _numbers(node, path=()):
    if isinstance(node, dict):
        for k, v in node.items():
            if k in NON_LENGTH_KEYS or k.endswith("_deg"):
                continue
            yield from _numbers(v, path + (k,))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from _numbers(v, path + (i,))
    elif isinstance(node, float):
        yield path, node


def _set(doc, path, value):
    for p in path[:-1]:
        doc = doc[p]
    doc[path[-1]] = value


@gate("site", "programme", "zoning", "plan", "interior")
def mm_precision(ctx: Context):
    """Lengths and areas carry at most 3 decimals (1 mm, 0.001 m2)."""
    bad = [(p, v) for p, v in _numbers(ctx.doc) if abs(v - round(v, 3)) > 1e-9]
    if not bad:
        return [Finding("mm_precision", "pass", "all values at mm precision")]
    where = ", ".join(".".join(map(str, p)) for p, _ in bad[:3]) + (" ..." if len(bad) > 3 else "")
    if ctx.fix:
        for p, v in bad:
            _set(ctx.doc, p, round(v, 3))
        ctx.changed = True
        return [Finding("mm_precision", "fixed", f"rounded {len(bad)} value(s) to the mm: {where}")]
    return [Finding("mm_precision", "fixable", f"{len(bad)} value(s) finer than 1 mm: {where}")]


# --------------------------------------------------------------------------- gates: programme


@gate("programme")
def checkpoint(ctx: Context):
    cp = ctx.doc["checkpoint"]
    if cp["status"] == "approved":
        return [Finding("checkpoint", "info", f"approved by {cp['approved_by']} on {cp['date']}; zoning may run")]
    n = sum(1 for a in ctx.doc.get("assumptions", []) if a["status"] == "to_confirm")
    return [Finding("checkpoint", "info",
                    f"status {cp['status']}: review rooms, capacity and {n} assumption(s) to confirm, "
                    f"then set checkpoint.status to approved — zoning will not run before that")]


@gate("programme")
def required_rooms(ctx: Context):
    """Every room type the type pack requires is in the programme (fix: add it)."""
    from .packs import load_blocks
    from .programme import add_required_room
    tp = _type_pack(ctx)
    if tp is None:
        return [Finding("required_rooms", "skipped", "type pack not found")]
    have = {r["room_type"] for r in ctx.doc["rooms"]}
    missing = [rt for rt in tp.data["programme"]["required"] if rt not in have]
    if not missing:
        return [Finding("required_rooms", "pass", f"all {len(tp.data['programme']['required'])} required room types present")]
    if not ctx.fix:
        return [Finding("required_rooms", "fixable", f"missing required room(s) from {tp.ref}: {', '.join(missing)}", missing)]
    blocks = load_blocks(tp.data["blocks"], ctx.dirs)
    ratio = [rt for rt in missing if tp.data["areas"][rt]["basis"] == "ratio"]   # sized from a room added just before
    out = []
    for rt in [rt for rt in missing if rt not in ratio] + ratio:
        try:
            rid = add_required_room(ctx.doc, tp, ctx.resolver(), blocks, rt)
        except PackError as e:
            out.append(Finding("required_rooms", "fail", f"cannot add {rt}: {e}", [rt]))
            continue
        ctx.changed = True
        out.append(Finding("required_rooms", "fixed", f"added {rid}, required by {tp.ref}", [rid]))
    return out


@gate("programme")
def area_ranges(ctx: Context):
    """Every room's target lies in its range and is within tolerance of any area the brief stated for it."""
    from .programme import within
    tp = _type_pack(ctx)
    tol = ctx.lookup("layout.area_total.tolerance")
    if tp is None or tol is None:
        return [Finding("area_ranges", "skipped", "packs or tolerance rule not found")]
    out, bad, loose = [], [], False
    for r in ctx.doc["rooms"]:
        b = r["area_net_m2"]
        loose |= tp.data["areas"].get(r["room_type"], {}).get("status") == "unverified"
        if not b["min"] - g.EPS <= b["target"] <= b["max"] + g.EPS:
            bad.append(f"{r['id']} {b['target']:g} m² (range {b['min']:g}–{b['max']:g})")
        asked = r.get("area_stated_m2")
        if asked is not None and not within(b["target"], asked, asked, tol.value):
            out.append(ctx.judge("area_ranges", False, f"{r['id']}: target {b['target']:g} m², the brief states {asked:g} m²",
                                 tol, [r["id"]]))
    if loose:
        out.append(Finding("area_ranges", "warn", f"room targets — would {'fail: ' + '; '.join(bad) if bad else 'pass'} "
                           f"against unverified area rules of {tp.ref}", would="fail" if bad else "pass"))
    else:
        out.append(Finding("area_ranges", "fail" if bad else "pass", "; ".join(bad) or "every target in its range"))
    return out


@gate("programme")
def area_total(ctx: Context):
    """Room areas add up to the stated total or range, within tolerance (fix: scale targets inside their ranges)."""
    from .programme import add_assumptions, enclosed_rooms, fit_to_stated, scaled_note, stated_net, within
    tp, tol, span = _type_pack(ctx), ctx.lookup("layout.area_total.tolerance"), stated_net(ctx.doc)
    if tp is None or tol is None:
        return [Finding("area_total", "skipped", "packs or tolerance rule not found")]
    if span is None:
        return [Finding("area_total", "info", "no total area stated; the room targets set it")]

    def total():
        return sum(r["area_net_m2"]["target"] for r in enclosed_rooms(ctx.doc, tp))

    def verdict():
        src = ctx.doc["area_stated"]["source"]
        return ctx.judge("area_total", within(total(), *span, tol.value),
                         f"rooms add up to {total():.1f} m² net; {src} gives "
                         + (f"{span[0]:.1f}" if span[0] == span[1] else f"{span[0]:.1f}–{span[1]:.1f}") + " m² net", tol)

    if within(total(), *span, tol.value):
        return [verdict()]
    trial = copy.deepcopy(ctx.doc)
    moved = fit_to_stated(trial, tp, tol.value)
    reachable = within(sum(r["area_net_m2"]["target"] for r in enclosed_rooms(trial, tp)), *span, tol.value)
    if not reachable:      # the ranges cannot reach it: report, do not move anything
        return [verdict()]
    if not ctx.fix:
        return [Finding("area_total", "fixable", verdict().message + f"; scaling {len(moved)} targets fixes it", moved)]
    ctx.doc["rooms"] = trial["rooms"]
    ctx.doc["assumptions"] = [a for a in ctx.doc["assumptions"] if "area_fit" not in a.get("refs", [])]
    add_assumptions(ctx.doc, [scaled_note(ctx.doc, moved)])
    ctx.changed = True
    return [Finding("area_total", "fixed", f"scaled {len(moved)} room targets; now {total():.1f} m² net", moved)]


@gate("programme")
def area_sums(ctx: Context):
    """The totals in the file are the sum of its rooms (fix: recompute them)."""
    from .programme import totals
    tp = _type_pack(ctx)
    if tp is None:
        return [Finding("area_sums", "skipped", "type pack not found")]
    want, have = totals(ctx.doc, tp), ctx.doc["totals"]
    if all(abs(have[k] - want[k]) < 0.01 for k in want):      # 0.01: files written with areas to 2 decimals
        return [Finding("area_sums", "pass", f"rooms add up to the total, {want['net_m2']:g} m² net")]
    if ctx.fix:
        ctx.doc["totals"] = want
        ctx.changed = True
        return [Finding("area_sums", "fixed", f"totals recomputed: {want['net_m2']:g} m² net")]
    return [Finding("area_sums", "fixable", f"totals say {have['net_m2']:g} m² net; the rooms add up to {want['net_m2']:g}")]


@gate("programme")
def assumptions_listed(ctx: Context):
    """Everything the brief did not say is listed as an assumption (fix: list it)."""
    from .programme import add_assumptions, missing_assumptions
    tp = _type_pack(ctx)
    if tp is None:
        return [Finding("assumptions_listed", "skipped", "type pack not found")]
    lost = missing_assumptions(ctx.doc, tp)
    keys = [a["refs"][0] for a in lost]
    if not lost:
        return [Finding("assumptions_listed", "pass", f"all listed ({len(ctx.doc['assumptions'])})")]
    if ctx.fix:
        add_assumptions(ctx.doc, lost)
        ctx.changed = True
        return [Finding("assumptions_listed", "fixed", f"added: {', '.join(keys)}", keys)]
    return [Finding("assumptions_listed", "fixable", f"not listed as assumptions: {', '.join(keys)}", keys)]


@gate("programme")
def sanitary_counts(ctx: Context):
    """Planned fixtures (from the rooms' required blocks) meet the code pack's minimums."""
    from .packs import load_blocks
    from .programme import count_fixtures, sanitary_needs
    tp, res = _type_pack(ctx), ctx.resolver()
    if tp is None:
        return [Finding("sanitary_counts", "skipped", "packs not found")]
    needs = sanitary_needs(res, ctx.doc["building_type"], ctx.doc["occupant_load"]["value"])
    if not needs:
        return [Finding("sanitary_counts", "info", f"no fixture counts for a {ctx.doc['building_type']} in {res.code.ref}")]
    have = count_fixtures(ctx.doc["rooms"], load_blocks(tp.data["blocks"], ctx.dirs))
    return [ctx.judge("sanitary_counts", have[f] >= n, f"{have[f]} {f} planned, {n} needed", ctx.use(rule)) for f, n, rule in needs]


@gate("programme")
def site_match(ctx: Context):
    """The site is the kind the type pack starts from: a lot or a fixed unit, with street frontage if it needs one."""
    tp, site = _type_pack(ctx), ctx.others.get("site")
    if tp is None or not site:
        return [Finding("site_match", "skipped", "needs site.json (fps programme --site)")]
    want = tp.data.get("site") or {"envelope": "lot", "street_frontage": False}
    got = site.get("envelope_type", "lot")
    if got != want["envelope"]:
        return [Finding("site_match", "fail", f"{tp.ref} starts from a {want['envelope']}; the site is a {got}")]
    out = []
    if got == "unit":
        shell = g.polygon(site["boundary"])
        ent = site["unit"]["entrance"]
        edge = next((e for e in site["edges"] if e["id"] == ent["edge"]), None)
        n = len(site["boundary"])
        if edge is None or edge["kind"] != "corridor":
            out.append(Finding("site_match", "fail", f"the entrance must be on an edge of kind corridor, not {ent['edge']}"))
        elif not _on_edge(site["boundary"], edge, ent["point"], ent["width"]):
            out.append(Finding("site_match", "fail", f"the entrance does not fit on edge {edge['id']}"))
        if sorted(e["a"] for e in site["edges"]) != list(range(n)) or any((e["a"] + 1) % n != e["b"] for e in site["edges"]):
            out.append(Finding("site_match", "fail", "every boundary edge needs one entry in site.edges, from vertex i to i+1"))
        for kind in ("columns", "shafts"):
            off = [i for i, p in enumerate(site["unit"][kind]) if not g.polygon(p).is_valid or not shell.buffer(g.EPS).contains(g.polygon(p))]
            if off:
                out.append(Finding("site_match", "fail", f"{kind} outside the unit: {', '.join(map(str, off))}"))
    if want["street_frontage"]:
        rule = ctx.lookup("layout.street_frontage.min")
        b = site["boundary"]
        best = max((math.dist(b[e["a"]], b[e["b"]]) for e in site["edges"] if e["kind"] == "road"), default=0.0)
        if not best:
            out.append(Finding("site_match", "fail", f"{tp.ref} needs street frontage; the site has no road edge"))
        elif rule is not None:
            out.append(ctx.judge("site_match", best >= rule.value - g.EPS, f"street frontage {best:g} m", rule))
    return out or [Finding("site_match", "pass", f"the site is a {got}, as {tp.ref} needs")]


def _on_edge(boundary, edge: dict, point, width: float) -> bool:
    from shapely.geometry import LineString, Point
    line = LineString([boundary[edge["a"]], boundary[edge["b"]]])
    at = line.project(Point(point))
    return line.distance(Point(point)) <= g.EPS and width / 2 - g.EPS <= at <= line.length - width / 2 + g.EPS


# --------------------------------------------------------------------------- gates: zoning and plan


def _building_points(ctx: Context) -> list[tuple[str, list[float]]]:
    """(label, point) for every building vertex. The site boundary, envelope and routes are never included."""
    pts = []
    if ctx.stage == "zoning":
        for z in ctx.doc["zones"]:
            pts += [(z["id"], p) for p in z["polygon"]]
    else:
        for r in ctx.doc["rooms"]:
            pts += [(r["id"], p) for p in r["polygon"]]
        for w in ctx.doc["walls"]:
            pts += [(w["id"], w["a"]), (w["id"], w["b"])]
    return pts


@gate("zoning", "plan")
def module(ctx: Context):
    """Building geometry sits on the planning module, measured from the grid origin."""
    zoning = ctx.doc if ctx.stage == "zoning" else ctx.others.get("zoning")
    if not zoning:
        return [Finding("module", "skipped", "needs zoning.json for the grid origin and module")]
    mod, origin = zoning["module"]["value"], zoning["grid"]["origin"]
    tol_rule = ctx.lookup("construction.module_snap_tolerance")
    mod_rule = ctx.lookup("construction.module")
    if mod_rule is None:
        ctx.values.append({**zoning["module"]["provenance"], "value": mod, "unit": "m"})
    off = []
    for label, p in _building_points(ctx):
        sx, sy = g.snap(p[0], mod, origin[0]), g.snap(p[1], mod, origin[1])
        d = math.dist(p, (sx, sy))
        if d > g.EPS:
            off.append((label, p, (sx, sy), d))
    if not off:
        return [Finding("module", "pass", f"all building vertices on the {mod:g} m module")]
    tol = tol_rule.value if tol_rule else 0.0
    far = [o for o in off if o[3] > tol]
    out = []
    if far:
        worst = max(far, key=lambda o: o[3])
        limit = f"the {tol:g} m snap tolerance" if tol_rule else "0 (snap tolerance unknown: needs programme.json for the packs)"
        out.append(Finding("module", "fail",
                           f"{len(far)} vertex(es) off the {mod:g} m module by more than {limit} "
                           f"(worst {worst[0]} at {worst[1]}, {worst[3]:.3f} m off); move them in CAD or the zoning",
                           sorted({o[0] for o in far})))
    near = [o for o in off if o[3] <= tol]
    if near:
        if ctx.fix:
            _snap_building(ctx, mod, origin)
            out.append(Finding("module", "fixed", f"snapped {len(near)} vertex(es) to the module "
                                                  f"(moves of {max(o[3] for o in near):.3f} m or less)"))
        else:
            out.append(Finding("module", "fixable", f"{len(near)} vertex(es) within {tol:g} m of the module",
                               sorted({o[0] for o in near})))
    return out


def _snap_building(ctx: Context, mod: float, origin) -> None:
    tol = ctx.lookup("construction.module_snap_tolerance").value

    def snap(p):
        q = [g.snap(p[0], mod, origin[0]), g.snap(p[1], mod, origin[1])]
        return q if math.dist(p, q) <= tol else p

    doc = ctx.doc
    if ctx.stage == "zoning":
        for z in doc["zones"]:
            z["polygon"] = [snap(p) for p in z["polygon"]]
            z["area_m2"] = g.mm(g.area(z["polygon"]))
    else:
        for w in doc["walls"]:
            a0 = w["a"]
            w["a"], w["b"] = snap(w["a"]), snap(w["b"])
            _, u, _, _ = g.wall_frame(w)
            shift = (w["a"][0] - a0[0]) * u[0] + (w["a"][1] - a0[1]) * u[1]
            for o in [*doc["doors"], *doc["windows"]]:  # keep openings where they were
                if o["wall_id"] == w["id"]:
                    o["offset"] = g.mm(o["offset"] - shift)
        for r in doc["rooms"]:
            r["polygon"] = [snap(p) for p in r["polygon"]]
        areas = g.plan_areas(doc)
        for r in doc["rooms"]:
            r["area_net_m2"], r["area_gross_m2"] = areas["rooms"][r["id"]]["net"], areas["rooms"][r["id"]]["gross"]
        doc["totals"] = {k: areas[k] for k in ("net_m2", "gross_m2", "covered_m2", "net_to_gross")}
    ctx.changed = True


@gate("zoning", "plan")
def open_space(ctx: Context):
    """Unroofed share of the lot against the code pack's open-space rule."""
    site = ctx.others.get("site")
    if not site:
        return [Finding("open_space", "skipped", "needs site.json")]
    r, bt = ctx.resolver(), ctx.building_type()
    if r is None or bt is None:
        return [Finding("open_space", "skipped", "needs programme.json to know the packs")]
    rules = [x for x in r.applicable(bt, category="planning") if x.key.startswith("planning.open_space.min_ratio")]
    if not rules:
        return [Finding("open_space", "info", f"no open-space rule for {bt} in {r.code.ref}")]
    lot = g.polygon(site["boundary"]).area
    if ctx.stage == "plan":
        covered, how = ctx.doc["totals"]["covered_m2"], "covered area"
    else:
        covered, how = unary_union([g.polygon(z["polygon"]) for z in ctx.doc["zones"]]).area, "zones (wall centrelines)"
    pct = 100 * (lot - covered) / lot
    out = []
    for rule in rules:
        ctx.use(rule)
        out.append(ctx.judge("open_space", pct >= rule.value,
                             f"open space {pct:.1f} % of the {lot:.0f} m² lot ({how} {covered:.1f} m²)", rule))
    return out


@gate("plan")
def reachability(ctx: Context):
    """Every room can be reached from outside through doors and open (virtual) edges."""
    from .plan import unreachable
    plan = ctx.doc
    lost = unreachable(plan)
    if lost:
        return [Finding("reachability", "fail", f"no door path from outside to {', '.join(lost)}", lost)]
    return [Finding("reachability", "pass", f"all {len(plan['rooms'])} rooms reachable from outside")]


@gate("plan")
def habitable_windows(ctx: Context):
    """Every habitable room has its own window(s): the count per room type comes from the packs.

    A window in the room next door does not count, even across an open-plan edge.
    """
    tp = _type_pack(ctx)
    if tp is None:
        return [Finding("habitable_windows", "skipped", "needs programme.json to know the packs")]
    have: dict[str, int] = {}
    for w in ctx.doc["windows"]:
        have[w["room_id"]] = have.get(w["room_id"], 0) + 1
    groups: dict[tuple, tuple] = {}     # rule -> (rule, rooms checked, rooms short)
    for r in ctx.doc["rooms"]:
        if not r["enclosed"] or not tp.data["room_types"].get(r["room_type"], {}).get("habitable"):
            continue
        rule = ctx.lookup("layout.windows_min.habitable", r["room_type"])
        if rule is None:
            continue
        _, checked, short = groups.setdefault((rule.key, rule.pack), (rule, [], []))
        checked.append(r["id"])
        if have.get(r["id"], 0) < rule.value:
            short.append(r["id"])
    if not groups:
        return [Finding("habitable_windows", "info", "no window rule for these rooms in the packs")]
    return [ctx.judge("habitable_windows", not short,
                      f"too few windows in {', '.join(short)}" if short else f"{len(checked)} habitable rooms have windows",
                      rule, short) for rule, checked, short in groups.values()]


@gate("plan")
def sanitary_windows(ctx: Context):
    """Every bathroom has its own window(s); the count comes from the packs."""
    tp = _type_pack(ctx)
    if tp is None:
        return [Finding("sanitary_windows", "skipped", "needs programme.json to know the packs")]
    rooms = [r for r in ctx.doc["rooms"] if tp.data["room_types"].get(r["room_type"], {}).get("sanitary")]
    rule = next((x for r in rooms for x in [ctx.lookup("layout.windows_min.sanitary", r["room_type"])] if x), None)
    if rule is None:
        return [Finding("sanitary_windows", "info", "no bathrooms, or no window rule for them in the packs")]
    have = [w["room_id"] for w in ctx.doc["windows"]]
    short = [r["id"] for r in rooms if have.count(r["id"]) < rule.value]
    what = f"no window in {', '.join(short)}" if short else f"{len(rooms)} bathroom(s) have a window"
    return [ctx.judge("sanitary_windows", not short, what, rule, short)]


@gate("plan")
def door_swings(ctx: Context):
    """No two doors sweep the same floor."""
    walls = {w["id"]: w for w in ctx.doc["walls"]}
    sw = [(d["id"], g.door_swing(d, walls[d["wall_id"]])) for d in ctx.doc["doors"]]
    hits = [(a, b) for i, (a, pa) in enumerate(sw) for b, pb in sw[i + 1:] if pa.intersection(pb).area > 1e-3]
    if hits:
        return [Finding("door_swings", "fail", "doors swing into each other: " + ", ".join(f"{a}/{b}" for a, b in hits),
                        sorted({x for h in hits for x in h}))]
    return [Finding("door_swings", "pass", f"{len(sw)} doors swing clear of each other")]


@gate("plan")
def dead_space(ctx: Context):
    """No floor in strips narrower than a passage (the packs' corridor width)."""
    r, bt = ctx.resolver(), ctx.building_type()
    rules = [x for x in r.applicable(bt, ["corridor"], category="ergonomics")
             if x.key.startswith("ergonomics.corridor.min_clear_width")] if r and bt else []
    limit = ctx.lookup("layout.dead_space.max_per_room")
    if not rules or limit is None:
        return [Finding("dead_space", "skipped", "needs programme.json and the passage width and limit rules")]
    ctx.use(rules[0])
    bad = []
    for room in ctx.doc["rooms"]:
        a = g.narrow_parts(g.room_net(ctx.doc, room), rules[0].value).area if room["enclosed"] else 0.0
        if a > limit.value:
            bad.append((room["id"], a))
    what = "unusable strips: " + ", ".join(f"{i} {a:.2f} m²" for i, a in bad) if bad else "no unusable strips of floor"
    return [ctx.judge("dead_space", not bad, what, limit, [i for i, _ in bad])]


# --------------------------------------------------------------------------- gates: interior


@gate("interior")
def window_cover(ctx: Context):
    """Nothing taller than its sill stands in front of a window (sanitary rooms are not checked)."""
    from .interior import WINDOW_REACH
    from .packs import load_blocks
    plan, tp = ctx.others.get("plan"), _type_pack(ctx)
    if not plan or tp is None:
        return [Finding("window_cover", "skipped", "needs plan.json and programme.json")]
    blocks = load_blocks(tp.data["blocks"], ctx.dirs)
    walls = {w["id"]: w for w in plan["walls"]}
    wet = {r["id"] for r in plan["rooms"] if tp.data["room_types"].get(r["room_type"], {}).get("sanitary")}
    hits = []
    for w in plan["windows"]:
        if w["room_id"] in wet:
            continue
        front = g.window_front(w, walls[w["wall_id"]], w["room_id"], WINDOW_REACH)
        hits += [(it, w["id"]) for it in ctx.doc["items"]
                 if it["room_id"] == w["room_id"] and it["block"] in blocks and blocks[it["block"]][1]["h"] > w["sill"]
                 and g.rect_footprint(it["insert"], it["w"], it["d"], it["rotation_deg"]).intersection(front).area > 1e-6]
    if hits:
        return [Finding("window_cover", "fail", "taller than the sill in front of a window: "
                        + ", ".join(f"{it['block']} at {wid} in {it['room_id']}" for it, wid in hits),
                        [it["id"] for it, _ in hits])]
    return [Finding("window_cover", "pass", "no window is covered by furniture")]


@gate("interior")
def car_direction(ctx: Context):
    """Cars stand along the way they drive in from the road."""
    cars = [it for it in ctx.doc["items"] if it["block"].startswith("car_")]
    site = ctx.others.get("site")
    axis = g.drive_axis(site) if site else None
    if not cars or axis is None:
        return [Finding("car_direction", "info" if not cars else "skipped", "no cars" if not cars else "needs site.json")]
    across = []
    for it in cars:
        a = math.radians(it["rotation_deg"] + (90 if it["d"] >= it["w"] else 0))   # direction of the long side
        if abs(math.cos(a) * axis[0] + math.sin(a) * axis[1]) < 0.9:
            across.append(it["id"])
    if across:
        return [Finding("car_direction", "fail", f"parked across the driveway: {', '.join(across)}", across)]
    return [Finding("car_direction", "pass", f"{len(cars)} car(s) face the road")]


@gate("interior")
def furniture_fit(ctx: Context):
    """Every item sits inside its room's net floor, and no two items overlap."""
    plan = ctx.others.get("plan")
    if not plan:
        return [Finding("furniture_fit", "skipped", "needs plan.json")]
    rooms = {r["id"]: r for r in plan["rooms"]}
    nets = {rid: g.room_net(plan, r) for rid, r in rooms.items()}
    out, feet = [], []
    for it in ctx.doc["items"]:
        if it["room_id"] not in rooms:
            out.append(Finding("furniture_fit", "fail", f"{it['id']} is in unknown room {it['room_id']}", [it["id"]]))
            continue
        fp = g.rect_footprint(it["insert"], it["w"], it["d"], it["rotation_deg"])
        if not g.contains(nets[it["room_id"]], fp):
            out.append(Finding("furniture_fit", "fail", f"{it['id']} ({it['block']}) crosses the walls of {it['room_id']}",
                               [it["id"]]))
        feet.append((it, fp))
    for i in range(len(feet)):
        for j in range(i + 1, len(feet)):
            if feet[i][1].intersection(feet[j][1]).area > 1e-6:
                a, b = feet[i][0], feet[j][0]
                out.append(Finding("furniture_fit", "fail", f"{a['id']} ({a['block']}) overlaps {b['id']} ({b['block']})",
                                   [a["id"], b["id"]]))
    placeholders = [it for it in ctx.doc["items"] if it["placeholder"]]
    if placeholders:
        out.append(Finding("furniture_fit", "warn",
                           f"{len(placeholders)} placeholder(s) for blocks missing from the libraries: "
                           + ", ".join(f"{it['block']} ({it['id']})" for it in placeholders),
                           [it["id"] for it in placeholders]))
    if not [f for f in out if f.outcome == "fail"]:
        out.append(Finding("furniture_fit", "pass", f"{len(feet)} items inside their rooms, no overlaps"))
    return out


# --------------------------------------------------------------------------- gates: phase 2 basics


def _type_pack(ctx: Context):
    r = ctx.resolver()
    return r.type_pack if r is not None else None


def _shapes(ctx: Context) -> dict[str, object] | None:
    """programme room id -> polygon, from zoning zones or plan rooms."""
    if ctx.stage == "zoning":
        return {rid: g.polygon(z["polygon"]) for z in ctx.doc["zones"] for rid in z["room_ids"]}
    return {r["programme_room"]: g.polygon(r["polygon"]) for r in ctx.doc["rooms"] if r.get("programme_room")}


@gate("zoning")
def zones_in_envelope(ctx: Context):
    env = g.polygon(ctx.doc["envelope"]["polygon"]).buffer(g.EPS)
    out = [z["id"] for z in ctx.doc["zones"] if not env.contains(g.polygon(z["polygon"]))]
    if out:
        return [Finding("zones_in_envelope", "fail", f"outside the buildable envelope: {', '.join(out)}", out)]
    return [Finding("zones_in_envelope", "pass", f"all {len(ctx.doc['zones'])} zones inside the envelope")]


@gate("zoning", "plan")
def room_areas(ctx: Context):
    """Net room areas inside the programme's band (zoning: estimated from the centreline polygon)."""
    prog, tp = ctx.programme(), _type_pack(ctx)
    if not prog or tp is None:
        return [Finding("room_areas", "skipped", "needs programme.json")]
    rooms = {r["id"]: r for r in prog["rooms"]}
    if ctx.stage == "zoning":
        t_ext = ctx.lookup("construction.wall.external.thickness")
        t_int = ctx.lookup("construction.wall.internal.thickness")
        if not t_ext or not t_int:
            return [Finding("room_areas", "skipped", "wall thickness rules not found")]
        allow = (t_ext.value + t_int.value) / 2
        nets = {rid: g.polygon(z["polygon"]).buffer(-allow / 2, join_style=2).area
                for z in ctx.doc["zones"] for rid in z["room_ids"]}
        how = "estimated net"
    else:
        nets = {r["programme_room"]: r["area_net_m2"] for r in ctx.doc["rooms"] if r.get("programme_room")}
        how = "net"
    bad, unverified, missing = [], False, []
    for rid, r in rooms.items():
        if rid not in nets:
            missing.append(rid)
            continue
        band = r["area_net_m2"]
        rule = tp.data["areas"].get(r["room_type"], {})
        unverified |= rule.get("status") == "unverified"
        if not band["min"] - g.EPS <= nets[rid] <= band["max"] + g.EPS:
            bad.append(f"{rid} {nets[rid]:.1f} m² (range {band['min']:g}–{band['max']:g})")
    out = []
    if missing:
        out.append(Finding("room_areas", "fail", f"programme rooms with no zone/room: {', '.join(missing)}", missing))
    what = f"{how} areas of {len(nets)} rooms"
    if unverified:
        msg = f"{what} — would {'fail: ' + '; '.join(bad) if bad else 'pass'} against unverified area rules of {tp.ref}"
        out.append(Finding("room_areas", "warn", msg, would="fail" if bad else "pass"))
    else:
        out.append(Finding("room_areas", "fail" if bad else "pass", f"{what}: " + ("; ".join(bad) if bad else "in range")))
    return out


@gate("zoning", "plan")
def clean_outlines(ctx: Context):
    """No two zones or rooms overlap (outlines that cross themselves are caught before any gate runs)."""
    items = ctx.doc["zones"] if ctx.stage == "zoning" else ctx.doc["rooms"]
    polys = [(x["id"], g.polygon(x["polygon"])) for x in items]
    over = [(a, b) for k, (a, p) in enumerate(polys) for b, q in polys[k + 1:] if p.intersection(q).area > 1e-3]
    if over:
        return [Finding("clean_outlines", "fail", "overlapping: " + ", ".join(f"{a}/{b}" for a, b in over),
                        sorted({x for pair in over for x in pair}))]
    return [Finding("clean_outlines", "pass", f"{len(polys)} outlines, none overlapping")]


@gate("zoning", "plan")
def adjacency(ctx: Context):
    """must_touch pairs share a wall; never_touch pairs do not."""
    prog = ctx.programme()
    shapes = _shapes(ctx)
    if not prog or shapes is None:
        return [Finding("adjacency", "skipped", "needs programme.json")]
    out = []

    def shared(a, b):
        if a not in shapes or b not in shapes:
            return None
        return shapes[a].boundary.intersection(shapes[b].boundary).length

    apart = [f"{a}/{b}" for a, b in prog["adjacency"]["must_touch"] if (shared(a, b) or 0) < g.EPS]
    touching = [f"{a}/{b}" for a, b in prog["adjacency"]["never_touch"] if (shared(a, b) or 0) >= g.EPS]
    if apart:
        out.append(Finding("adjacency", "fail", f"must touch but do not: {', '.join(apart)}"))
    if touching:
        out.append(Finding("adjacency", "fail", f"must not touch but do: {', '.join(touching)}"))
    if not out:
        out.append(Finding("adjacency", "pass", f"{len(prog['adjacency']['must_touch'])} must_touch and "
                                                f"{len(prog['adjacency']['never_touch'])} never_touch pairs hold"))
    return out


@gate("interior")
def required_blocks(ctx: Context):
    """Every block the programme requires in a room is placed there."""
    plan = ctx.others.get("plan")
    prog = ctx.others.get("programme")
    if not plan or not prog:
        return [Finding("required_blocks", "skipped", "needs plan.json and programme.json")]
    by_room = {r["programme_room"]: r["id"] for r in plan["rooms"] if r.get("programme_room")}
    placed: dict[tuple[str, str], int] = {}
    for it in ctx.doc["items"]:
        placed[(it["room_id"], it["block"])] = placed.get((it["room_id"], it["block"]), 0) + 1
    short = []
    for r in prog["rooms"]:
        rid = by_room.get(r["id"])
        for blk, n in r["required_blocks"].items():
            have = placed.get((rid, blk), 0)
            if have < n:
                short.append(f"{r['id']}: {blk} {have}/{n}")
    if short:
        return [Finding("required_blocks", "fail", "required items missing — " + "; ".join(short))]
    total = sum(sum(r["required_blocks"].values()) for r in prog["rooms"])
    return [Finding("required_blocks", "pass", f"all {total} required items placed")]
