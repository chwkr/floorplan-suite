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
    applies: bool = True        # False: an info that the gate has nothing to check for this building (one line in the report)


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
                if f.outcome == o and f.applies:
                    out.append(f"  {o.upper():8s} {f.gate}: {f.message}")
        idle = [f.gate for f in self.findings if not f.applies]
        if idle:
            out.append(f"  N/A      {', '.join(dict.fromkeys(idle))}")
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


def _fixed_faces(ctx: Context) -> list[tuple]:
    """Faces of a unit's shell, columns and shafts. They are surveyed, not designed, so they need not be on the module."""
    site = ctx.others.get("site")
    if not site or site.get("envelope_type") != "unit":
        return []
    rings = [site["boundary"], *site["unit"]["columns"], *site["unit"]["shafts"]]
    faces = [(a, b) for r in rings for a, b in zip(r, r[1:] + r[:1])]
    b = site["boundary"]
    for e in site["edges"]:     # the party lines carry on across a balcony slab: its ends are given too
        if e["kind"] == "balcony":
            p, q = b[e["a"]], b[e["b"]]
            L = math.dist(p, q)
            out = ((q[1] - p[1]) / L, -(q[0] - p[0]) / L)      # outward of a CCW ring
            reach = 10 * L      # far enough for any balcony depth: a search bound, not a design value
            faces += [(c, [c[0] + out[0] * reach, c[1] + out[1] * reach]) for c in (p, q)]
    return faces


def _on_face(p, faces, axis: int) -> bool:
    """p lies on a fixed face square to this axis (so that coordinate is given, not chosen)."""
    o = 1 - axis
    return any(abs(a[axis] - b[axis]) < g.EPS and abs(p[axis] - a[axis]) < g.EPS
               and min(a[o], b[o]) - g.EPS <= p[o] <= max(a[o], b[o]) + g.EPS for a, b in faces)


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
    faces = _fixed_faces(ctx)
    for label, p in _building_points(ctx):
        sx = p[0] if _on_face(p, faces, 0) else g.snap(p[0], mod, origin[0])
        sy = p[1] if _on_face(p, faces, 1) else g.snap(p[1], mod, origin[1])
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

    faces = _fixed_faces(ctx)

    def snap(p):
        q = [p[0] if _on_face(p, faces, 0) else g.snap(p[0], mod, origin[0]),
             p[1] if _on_face(p, faces, 1) else g.snap(p[1], mod, origin[1])]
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
    """Zones inside the setbacks and walls inside the lot; in a unit, zones inside the shell, clear of columns and
    shafts, and open zones (a balcony) outside it along a balcony edge. Fix: move the whole building, or cut the
    column or shaft out of the zone."""
    from . import zonecheck as zc
    site = ctx.others.get("site")
    unit = bool(site) and site.get("envelope_type") == "unit"
    zones = ctx.doc["zones"]
    if not unit:
        env = g.polygon(ctx.doc["envelope"]["polygon"])
        out = [z["id"] for z in zones if not env.buffer(g.EPS).contains(g.polygon(z["polygon"]))]
        found = []
        if out:
            shift = _shift_into(env, zones)
            if shift and ctx.fix:
                _move_building(ctx.doc, shift)
                ctx.changed = True
                found.append(Finding("zones_in_envelope", "fixed", f"moved the building by {shift[0]:g}, {shift[1]:g} m", out))
            else:
                found.append(Finding("zones_in_envelope", "fixable" if shift else "fail",
                                     f"outside the buildable envelope: {', '.join(out)}"
                                     + (f"; moving the building by {shift[0]:g}, {shift[1]:g} m fixes it" if shift else ""), out))
        t_ext = ctx.lookup("construction.wall.external.thickness") if ctx.resolver() else None
        if site and t_ext and not out:
            lot = g.polygon(site["boundary"]).buffer(g.EPS)
            over = [z["id"] for z in zones if z["enclosed"]
                    and not lot.contains(g.polygon(z["polygon"]).buffer(t_ext.value / 2, join_style="mitre"))]
            if over:
                found.append(Finding("zones_in_envelope", "fail", f"walls cross the lot line: {', '.join(over)}", over))
        return found or [Finding("zones_in_envelope", "pass", f"all {len(zones)} zones inside the envelope")]
    shell, floor, fixed = g.polygon(site["boundary"]), zc.unit_floor(site), zc.unit_fixed(site)
    b = site["boundary"]
    from shapely.geometry import LineString
    rails = [LineString([b[e["a"]], b[e["b"]]]) for e in site["edges"] if e["kind"] == "balcony"]
    out, hit, loose = [], [], []
    for z in zones:
        p = g.polygon(z["polygon"])
        if not z["enclosed"]:
            if p.intersection(shell).area > 1e-3 or not any(p.boundary.intersection(r).length > g.EPS for r in rails):
                loose.append(z["id"])
        elif not shell.buffer(g.EPS).contains(p):
            out.append(z["id"])
        elif not floor.buffer(g.EPS).contains(p):
            hit.append(z["id"])
    found = []
    if out:
        found.append(Finding("zones_in_envelope", "fail", f"outside the unit: {', '.join(out)}", out))
    if loose:
        found.append(Finding("zones_in_envelope", "fail", f"not on a balcony edge outside the shell: {', '.join(loose)}", loose))
    cut = {z["id"]: c for z in zones if z["id"] in hit
           for c in [_single(g.polygon(z["polygon"]).difference(unary_union(fixed)))] if c is not None}
    for i in hit:
        if i not in cut:
            found.append(Finding("zones_in_envelope", "fail", f"a column or shaft splits {i}", [i]))
    if cut and ctx.fix:
        for z in zones:
            if z["id"] in cut:
                _reshape(z, cut[z["id"]])
        ctx.changed = True
        found.append(Finding("zones_in_envelope", "fixed", f"cut columns and shafts out of {', '.join(cut)}", list(cut)))
    elif cut:
        found.append(Finding("zones_in_envelope", "fixable", f"run over a column or shaft: {', '.join(cut)}", list(cut)))
    return found or [Finding("zones_in_envelope", "pass", f"all {len(zones)} zones inside the unit, clear of columns and shafts")]


def _single(p):
    p = p.buffer(0).simplify(0)
    return p if p.geom_type == "Polygon" and not p.interiors and p.area > 0 else None


def _reshape(zone: dict, p) -> None:
    zone["polygon"] = g.ring_of(p)
    zone["area_m2"] = g.mm(p.area)


def _shift_into(env, zones) -> tuple[float, float] | None:
    """The smallest move that brings the whole building inside the envelope (None if none does)."""
    from shapely.affinity import translate
    whole = unary_union([g.polygon(z["polygon"]) for z in zones])
    d = []
    for k in (0, 1):
        lo, hi = env.bounds[k] - whole.bounds[k], env.bounds[k + 2] - whole.bounds[k + 2]
        if lo > hi + g.EPS:
            return None
        d.append(g.mm(min(max(0.0, lo), hi) if hi >= 0 else hi))
    return tuple(d) if env.buffer(g.EPS).contains(translate(whole, *d)) else None


def _move_building(doc: dict, d) -> None:
    def mv(p):
        return [g.mm(p[0] + d[0]), g.mm(p[1] + d[1])]
    for z in doc["zones"]:
        z["polygon"] = [mv(p) for p in z["polygon"]]
    for e in doc["entries"]:
        e["point"] = mv(e["point"])
    doc["spine"]["polyline"] = [mv(p) for p in doc["spine"]["polyline"]]
    for r in doc["routes"]:      # the far end is the site's access point and stays
        r["polyline"] = [r["polyline"][0]] + [mv(p) for p in r["polyline"][1:]]
    for x in doc["leftover"]:
        x["polygon"] = [mv(p) for p in x["polygon"]]
    doc["grid"]["origin"] = mv(doc["grid"]["origin"])


def _passage(ctx: Context) -> Resolved | None:
    """The narrowest usable width: the packs' corridor width for this building type."""
    r, bt = ctx.resolver(), ctx.building_type()
    rules = [x for x in r.applicable(bt, ["corridor"], category="ergonomics")
             if x.key.startswith("ergonomics.corridor.min_clear_width")] if r and bt else []
    return rules[0] if rules else None


@gate("zoning")
def routes_cross(ctx: Context):
    """Routes the packs keep apart (routes.must_not_cross) do not meet, outside or inside, and stay off other zones.
    Fix: lead the outdoor part another way round the building."""
    prog, tp = ctx.programme(), _type_pack(ctx)
    if not prog or tp is None:
        return [Finding("routes_cross", "skipped", "needs programme.json")]
    by = {r["name"]: r for r in ctx.doc["routes"]}
    entry = {e["id"]: e for e in ctx.doc["entries"]}
    shapes = {z["id"]: g.polygon(z["polygon"]) for z in ctx.doc["zones"]}
    solid = unary_union([g.polygon(z["polygon"]) for z in ctx.doc["zones"] if z["enclosed"]]).buffer(-g.EPS)
    pairs = [p for p in prog["routes"]["must_not_cross"]]
    out = []
    for a, b in pairs:
        missing = [n for n in (a, b) if n not in by]
        if missing:
            out.append(Finding("routes_cross", "info", f"no {' or '.join(missing)} route drawn"))
            continue
        bad = _outdoor_clash(by[a]["polyline"], by[b]["polyline"], solid)
        if bad:
            new = next(((n, line) for n in (b, a) for line in _ways_round(ctx, by[n]["polyline"])
                        if not _outdoor_clash(line, by[a if n == b else b]["polyline"], solid)), None)
            if new and ctx.fix:
                by[new[0]]["polyline"] = new[1]
                ctx.changed = True
                out.append(Finding("routes_cross", "fixed", f"{new[0]} route led round the building, clear of the other"))
            else:
                out.append(Finding("routes_cross", "fixable" if new else "fail", f"{a}/{b}: {bad}", [a, b]))
        # inside: each route reaches its zones from its own entry without the other's
        for n, o in ((a, b), (b, a)):
            start = entry[by[n]["to"]]["zone_id"]
            lost = sorted(set(by[n]["zones"]) - _walk(ctx, shapes, start, set(by[o]["zones"]) - set(by[n]["zones"])))
            if lost:
                out.append(Finding("routes_cross", "fail", f"the {n} route reaches {', '.join(lost)} only through {o} rooms", lost))
        both = sorted(set(by[a]["zones"]) & set(by[b]["zones"]))
        if both:
            out.append(Finding("routes_cross", "fail", f"{a} and {b} both use {', '.join(both)}", both))
    if not [f for f in out if f.outcome != "info"]:
        out.append(Finding("routes_cross", "pass", f"{len(pairs)} pair(s) of routes kept apart" if pairs
                           else "the packs keep no routes apart for this building"))
    return out


def _outdoor_clash(la, lb, solid) -> str | None:
    from shapely.geometry import LineString
    a, b = LineString(la), LineString(lb)
    if a.intersects(b):
        return "the routes cross outside"
    if any(x.intersection(solid).length > 1e-3 for x in (a, b)):
        return "a route runs through the building before its own door"
    return None


def _ways_round(ctx: Context, line) -> list[list[list[float]]]:
    """Other outdoor ways between a route's ends, inside the lot: round either side of the building."""
    from shapely.geometry import LineString
    site, w = ctx.others.get("site"), _passage(ctx)
    if not site or w is None:
        return []
    lot = g.polygon(site["boundary"]).buffer(g.EPS)
    x0, y0, x1, y1 = unary_union([g.polygon(z["polygon"]) for z in ctx.doc["zones"]]).bounds
    h = w.value / 2
    xs, ys = (g.mm(x0 - h), g.mm(x1 + h)), (g.mm(y0 - h), g.mm(y1 + h))
    p, q = list(line[0]), list(line[-1])
    mids = [[[p[0], q[1]]], [[q[0], p[1]]]]
    for x in xs:
        mids.append([[x, p[1]], [x, q[1]]])
        mids += [[[x, p[1]], [x, y], [q[0], y]] for y in ys]
    for y in ys:
        mids.append([[p[0], y], [q[0], y]])
        mids += [[[p[0], y], [x, y], [x, q[1]]] for x in xs]
    ways = [[p, *m, q] for m in mids]
    return sorted((x for x in ways if lot.contains(LineString(x))), key=lambda x: LineString(x).length)


def _walk(ctx: Context, shapes: dict, start: str, closed: set, need: float = g.EPS) -> set:
    """Zones reachable from `start` through shared walls, never through a closed zone or a room nobody passes through."""
    from . import zonecheck as zc
    types = zc.zone_types(ctx.doc["zones"], ctx.programme())
    dead = {i for i, t in types.items() if t in _type_pack(ctx).data["routes"]["no_access_through"]}
    seen, todo = {start}, [start]
    while todo:
        cur = todo.pop()
        if cur in dead and cur != start:
            continue
        for k, p in shapes.items():
            if k not in seen and k not in closed and shapes[cur].boundary.intersection(p.boundary).length > need - g.EPS:
                seen.add(k)
                todo.append(k)
    return seen


def _zone_net(ctx: Context):
    from . import zonecheck as zc
    prog, tp = ctx.programme(), _type_pack(ctx)
    thick = zc.thicknesses(ctx.lookup) if prog and tp else None
    if thick is None:
        return None
    return zc.net_areas(ctx.doc["zones"], prog, tp, thick, ctx.others.get("site")), thick


def _try_fix(ctx: Context, goal: str, thick, tol: float):
    """The wall-moving fix (zonefix); None when it cannot run or does not reach the goal."""
    from . import zonefix
    w, site = _passage(ctx), ctx.others.get("site")
    if w is None or site is None:
        return None
    return zonefix.fix(ctx.doc, ctx.programme(), site, _type_pack(ctx), thick, tol, w.value, goal, ctx.dirs)


@gate("zoning")
def zone_areas(ctx: Context):
    """Net area of each zone class (public, private, service) within tolerance of the programme's targets.

    Enclosed rooms only, as in the programme's totals. Single rooms are held to their range by room_areas: one module
    is more than the tolerance in a small room. Fix: move walls a module at a time (see zonefix for what it refuses).
    """
    from . import zonecheck as zc
    got, tol = _zone_net(ctx), ctx.lookup("layout.zone_area.tolerance")
    if got is None or tol is None:
        return [Finding("zone_areas", "skipped", "needs programme.json and the wall and tolerance rules")]
    net, thick = got
    prog, tp = ctx.programme(), _type_pack(ctx)
    classes = zc.class_areas(ctx.doc["zones"], prog, net)
    misses = zc.class_misses(classes, tol.value)
    fixed = None
    if misses and ctx.fix:
        fixed = _try_fix(ctx, "areas", thick, tol.value)
        if fixed:
            ctx.doc, ctx.changed = fixed[0], True
            return [Finding("zone_areas", "fixed", f"moved walls in {fixed[1]} step(s); every zone class is now within {tol.value:g} %")]
    target = {r["id"]: r["area_net_m2"]["target"] for r in prog["rooms"]}
    what, refs = [], []
    for k, (a, t) in classes.items():
        d = 100 * (a / t - 1)
        if k not in misses:
            what.append(f"{k} {a:.1f} m² ({d:+.1f} %)")
            continue
        rooms = [(z["room_ids"][0], 100 * (net.rooms[z["id"]] / target[z["room_ids"][0]] - 1)) for z in ctx.doc["zones"]
                 if z["zone_class"] == k and z["enclosed"] and z["kind"] == "room"]
        rooms = [(i, r) for i, r in rooms if r * d > 0 and abs(r) > tol.value]
        refs += [i for i, _ in rooms]
        what.append(f"{k} {a:.1f} of {t:.1f} m² ({d:+.1f} %: " + ", ".join(f"{i} {r:+.0f} %" for i, r in rooms) + ")")
    text = "; ".join(what) + ("; no wall move mends it" if misses and ctx.fix else "")
    unverified = any(tp.data["areas"].get(r["room_type"], {}).get("status") == "unverified" for r in prog["rooms"])
    if unverified:
        return [Finding("zone_areas", "warn", f"{text} — would {'fail' if misses else 'pass'} against unverified area rules of "
                        f"{tp.ref} (tolerance {tol.value:g} %)", refs, would="fail" if misses else "pass")]
    return [ctx.judge("zone_areas", not misses, text, tol, refs)]


@gate("zoning")
def leftover(ctx: Context):
    """No unusable floor: nothing uncovered inside the building or unit, no strip narrower than a passage in a zone,
    in a slot of the outline or against the lot line. Pieces listed in `leftover` with a justification are accepted.
    Fix: give an uncovered piece to the neighbour it shares most wall with, if that room stays in its range."""
    got, w, limit = _zone_net(ctx), _passage(ctx), ctx.lookup("layout.dead_space.max_per_room")
    if got is None or w is None or limit is None:
        return [Finding("leftover", "skipped", "needs programme.json and the passage width and limit rules")]
    net, thick = got
    ctx.use(w)
    site = ctx.others.get("site")
    unit = bool(site) and site.get("envelope_type") == "unit"
    listed = unary_union([g.polygon(x["polygon"]) for x in ctx.doc["leftover"]])
    out = []
    for bare in _uncovered(ctx.doc, site, unit, listed):
        to = _taker(ctx, bare, net)
        if to is None:
            out.append(Finding("leftover", "fail", f"{bare.area:.2f} m² belongs to no zone, near "
                                                   f"({bare.centroid.x:.1f}, {bare.centroid.y:.1f})"))
        elif ctx.fix:
            _reshape(to[0], to[1])
            ctx.changed = True
            out.append(Finding("leftover", "fixed", f"{bare.area:.2f} m² given to {to[0]['id']}", [to[0]["id"]]))
        else:
            out.append(Finding("leftover", "fixable", f"{bare.area:.2f} m² belongs to no zone; {to[0]['id']} can take it", [to[0]["id"]]))
    for z in ctx.doc["zones"]:      # floor called circulation that nobody needs to pass through is leftover too
        if z["kind"] == "circulation" and _idle(ctx, z):
            out.append(Finding("leftover", "fail", f"{z['id']} ({net.rooms[z['id']]:.2f} m²) leads nowhere: it does not hold the "
                                                   "entrance and every room is reached without it", [z["id"]]))
    strips = []
    for z in ctx.doc["zones"]:
        if z["enclosed"]:
            a = g.narrow_parts(net.shapes[z["id"]], w.value).area
            if net.rooms[z["id"]] < g.polygon(z["polygon"]).area / 2:     # mostly wall: the whole zone is unusable
                a = max(a, g.polygon(z["polygon"]).area)
            if a > limit.value:
                strips.append((z["id"], a))
    if not unit:
        whole = unary_union([g.polygon(z["polygon"]) for z in ctx.doc["zones"]])
        face = whole.buffer(thick["external"] / 2, join_style="mitre")
        m = ctx.doc["module"]["value"]
        shut = face.buffer(w.value / 2 - g.EPS, join_style="mitre").buffer(-w.value / 2 + g.EPS, join_style="mitre")
        slots = shut.difference(face)
        if site:     # against the lot line: floor the setbacks would let the building have
            yard = g.polygon(site["boundary"]).difference(face)
            against = g.narrow_parts(yard, w.value).intersection(g.polygon(ctx.doc["envelope"]["polygon"]))
            slots = unary_union([slots, against])
        slots = slots.difference(g.narrow_parts(slots, m)).difference(listed)    # under a module: rounding, not floor
        a = slots.area
        if a > limit.value:
            strips.append(("outside", a))
    what = "unusable strips: " + ", ".join(f"{i} {a:.2f} m²" for i, a in strips) if strips else "no unusable strips"
    out.append(ctx.judge("leftover", not strips, what, limit, [i for i, _ in strips]))
    return out


def _idle(ctx: Context, zone: dict) -> bool:
    if any(e["zone_id"] == zone["id"] for e in ctx.doc["entries"]):
        return False
    shapes = {z["id"]: g.polygon(z["polygon"]) for z in ctx.doc["zones"] if z["enclosed"]}
    main = next((e["zone_id"] for e in ctx.doc["entries"] if e["kind"] == "main"), None)
    if main not in shapes:
        return False
    door = ctx.lookup("construction.door.leaf_width.sanitary")
    jamb = ctx.lookup("construction.door.jamb")
    need = door.value + 2 * jamb.value if door and jamb else g.EPS
    return len(_walk(ctx, shapes, main, {zone["id"]}, need)) >= len(shapes) - 1


def _uncovered(doc: dict, site, unit: bool, listed) -> list:
    """Pieces of floor that belong to no zone."""
    from . import zonecheck as zc
    whole = unary_union([g.polygon(z["polygon"]) for z in doc["zones"]])
    if unit:
        bare = zc.unit_floor(site).difference(whole)
    else:
        bare = unary_union([g.Polygon(h) for p in getattr(whole, "geoms", [whole]) for h in p.interiors])
    return [p for p in getattr(bare.difference(listed), "geoms", [bare.difference(listed)]) if p.area > 1e-3]


def _taker(ctx: Context, bare, net):
    """(zone, its new polygon) for an uncovered piece: longest shared wall first, within the room's area range."""
    rooms = {r["id"]: r for r in (ctx.programme() or {"rooms": []})["rooms"]}
    near = sorted(((g.polygon(z["polygon"]).boundary.intersection(bare.boundary).length, z) for z in ctx.doc["zones"] if z["enclosed"]),
                  key=lambda x: -x[0])
    for length, z in near:
        if length < g.EPS:
            break
        p = _single(g.polygon(z["polygon"]).union(bare))
        band = rooms[z["room_ids"][0]]["area_net_m2"] if z["room_ids"] else None
        if p is not None and (band is None or net.rooms[z["id"]] + bare.area <= band["max"] + g.EPS):
            return z, p
    return None


@gate("zoning")
def room_shapes(ctx: Context):
    """Every enclosed zone holds the clear rectangle its furniture needs (the programme's min_dims), so a layout cannot
    meet the area gates with floor nobody can furnish."""
    from .zonefix import holds_rect
    got = _zone_net(ctx)
    if got is None:
        return [Finding("room_shapes", "skipped", "needs programme.json and the wall rules")]
    rooms = {r["id"]: r for r in ctx.programme()["rooms"]}
    bad, loose, n = [], False, 0
    for z in ctx.doc["zones"]:
        for rid in z["room_ids"]:
            d = rooms[rid]["min_dims"]
            if z["enclosed"] and d["short_side"]:
                n += 1
                loose |= any(p["status"] == "unverified" for p in rooms[rid]["provenance"] if p["key"].startswith("furniture_minimums"))
                if not holds_rect(got[0].shapes[z["id"]], d["short_side"], d["long_side"]):
                    bad.append((rid, d))
    what = "; ".join(f"{r} holds no {d['short_side']:g} x {d['long_side']:g} m" for r, d in bad) or f"{n} rooms hold their rectangle"
    refs = [r for r, _ in bad]
    if loose:
        return [Finding("room_shapes", "warn", f"{what} — would {'fail' if bad else 'pass'} against unverified furniture minimums",
                        refs, would="fail" if bad else "pass")]
    return [Finding("room_shapes", "fail" if bad else "pass", what, refs)]


@gate("zoning")
def circulation_fit(ctx: Context):
    """In a unit nothing can grow, so corridors and partitions together must really fit the circulation allowance the
    programme assumed (layout.circulation_allowance.*), measured against the net area of the rooms."""
    site = ctx.others.get("site")
    if not site or site.get("envelope_type") != "unit":
        return [Finding("circulation_fit", "info", "only a fixed unit envelope has to hold its partitions", applies=False)]
    got, r = _zone_net(ctx), ctx.resolver()
    rules = [x for x in r.applicable(ctx.building_type(), category="layout")
             if x.key.startswith("layout.circulation_allowance")] if got else []
    if not rules:
        return [Finding("circulation_fit", "skipped", "needs programme.json and the allowance rule")]
    net, _ = got
    ctx.use(rules[0])
    zones = [z for z in ctx.doc["zones"] if z["enclosed"]]
    rooms = sum(net.rooms[z["id"]] for z in zones if z["kind"] == "room")
    ways = sum(net.rooms[z["id"]] for z in zones if z["kind"] == "circulation")
    pct = 100 * (ways + net.partitions) / rooms
    return [ctx.judge("circulation_fit", pct <= rules[0].value + 1e-6,
                      f"corridor {ways:.2f} m² + partitions {net.partitions:.2f} m² = {pct:.1f} % of {rooms:.1f} m² of rooms", rules[0])]


def _archetype(ctx: Context, name: str):
    """(archetype spec, zone id -> room type, site), or a Finding saying why the gate does not apply."""
    from . import zonecheck as zc
    if ctx.doc.get("archetype") != {"street_front": "front_back", "counter_between": "front_back",
                                    "facade_rooms": "unit_facade", "wet_rooms": "unit_facade"}[name]:
        return Finding(name, "info", f"not a {ctx.doc.get('archetype')} check", applies=False)
    prog, tp, site = ctx.programme(), _type_pack(ctx), ctx.others.get("site")
    if not prog or tp is None or not site:
        return Finding(name, "skipped", "needs programme.json and site.json")
    spec = next((a for a in tp.data["archetypes"] if a["id"] == ctx.doc["archetype"]), None)
    if spec is None:
        return Finding(name, "skipped", f"{tp.ref} does not describe {ctx.doc['archetype']}")
    return spec, zc.zone_types(ctx.doc["zones"], prog), site


def _name(zone: dict) -> str:
    """The programme room a zone holds (the id known issues and the user refer to), else the zone id."""
    return zone["room_ids"][0] if zone["room_ids"] else zone["id"]


def _faces_out(poly, whole, toward) -> float:
    """Length of poly's edges on the outline of `whole` whose outward normal points along `toward` (a unit vector)."""
    from shapely.geometry import LineString
    from shapely.geometry.polygon import orient
    ring = list(orient(poly, 1.0).exterior.coords)
    skin = whole.exterior.buffer(g.EPS)
    n = 0.0
    for a, b in zip(ring, ring[1:]):
        seg = LineString([a, b])
        if seg.length < g.EPS:
            continue
        out = ((b[1] - a[1]) / seg.length, -(b[0] - a[0]) / seg.length)
        if out[0] * toward[0] + out[1] * toward[1] > 1 - 1e-6:
            n += seg.intersection(skin).length
    return n


@gate("zoning")
def street_front(ctx: Context):
    """front_back: the first band (the display) is the building's face to the street, at least
    layout.street_frontage.min long. No fix: the band order is the solver's."""
    got = _archetype(ctx, "street_front")
    if isinstance(got, Finding):
        return [got]
    spec, types, site = got
    rule = ctx.lookup("layout.street_frontage.min")
    first = [z for z in ctx.doc["zones"] if types[z["id"]] in spec["bands"][0]]
    roads = [e for e in site["edges"] if e["kind"] == "road"]
    if not first or not roads or rule is None:
        return [Finding("street_front", "skipped", "needs a first-band room, a road edge and layout.street_frontage.min")]
    whole = unary_union([g.polygon(z["polygon"]) for z in ctx.doc["zones"] if z["enclosed"]])
    b = site["boundary"]
    out = []
    for z in first:
        n = 0.0
        for e in roads:
            p, q = b[e["a"]], b[e["b"]]
            L = math.dist(p, q)
            n = max(n, _faces_out(g.polygon(z["polygon"]), whole, ((q[1] - p[1]) / L, -(q[0] - p[0]) / L)))
        if n < g.EPS:
            out.append(Finding("street_front", "fail", f"{_name(z)} does not face the street", [_name(z)]))
        else:
            out.append(ctx.judge("street_front", n >= rule.value - g.EPS, f"{_name(z)} faces the street along {n:.2f} m", rule, [_name(z)]))
    return out


@gate("zoning")
def counter_between(ctx: Context):
    """front_back: each `between` room (the counter) touches a front room (sales) and shares at least a door's width
    (construction.door.leaf_width.room + 2 jambs) with a back room (store, staff WC), so staff reach it without
    crossing the sales floor. No fix: the band order is the solver's."""
    got = _archetype(ctx, "counter_between")
    if isinstance(got, Finding):
        return [got]
    spec, types, _site = got
    leaf, jamb = ctx.lookup("construction.door.leaf_width.room"), ctx.lookup("construction.door.jamb")
    if not spec.get("between") or leaf is None or jamb is None:
        return [Finding("counter_between", "skipped", "needs archetypes[].between and the door leaf and jamb rules")]
    shapes = {z["id"]: g.polygon(z["polygon"]) for z in ctx.doc["zones"]}
    names = {z["id"]: _name(z) for z in ctx.doc["zones"]}

    def shared(i, kinds):
        return max([shapes[i].boundary.intersection(shapes[k].boundary).length for k in shapes if types[k] in kinds] or [0.0])
    door = leaf.value + 2 * jamb.value
    out = []
    for rule in spec["between"]:
        for i in [k for k in shapes if types[k] == rule["room"]]:
            front, back = shared(i, rule["front"]), shared(i, rule["back"])
            if front < g.EPS or back < g.EPS:
                lost = " and ".join(x for x, n in (("the front", front), ("the back", back)) if n < g.EPS)
                out.append(Finding("counter_between", "fail", f"{names[i]} does not touch {lost} ({', '.join(rule['front'] if front < g.EPS else rule['back'])})", [names[i]]))
            else:
                out.append(ctx.judge("counter_between", back >= door - g.EPS,
                                     f"{names[i]} between front and back, {back:.2f} m to the back for a {door:g} m door", leaf, [names[i]]))
    return out or [Finding("counter_between", "info", "no room the archetype puts between bands")]


@gate("zoning")
def facade_rooms(ctx: Context):
    """unit_facade: every room type the archetype lists under `facade` has a window wall on the facade or balcony edge
    (construction.window.width.habitable + 2 jambs). No fix: only the solver can trade the facade between rooms."""
    from shapely.geometry import LineString
    got = _archetype(ctx, "facade_rooms")
    if isinstance(got, Finding):
        return [got]
    spec, types, site = got
    win, jamb = ctx.lookup("construction.window.width.habitable"), ctx.lookup("construction.door.jamb")
    if win is None or jamb is None:
        return [Finding("facade_rooms", "skipped", "needs the window width and jamb rules")]
    b = site["boundary"]
    face = unary_union([LineString([b[e["a"]], b[e["b"]]]) for e in site["edges"] if e["kind"] in ("facade", "balcony")])
    need = win.value + 2 * jamb.value
    want = [z for z in ctx.doc["zones"] if z["enclosed"] and types[z["id"]] in spec.get("facade", [])]
    have = {_name(z): g.polygon(z["polygon"]).boundary.intersection(face).length for z in want}
    dark = [i for i, n in have.items() if n < need - g.EPS]
    if not want:
        return [Finding("facade_rooms", "info", "no room the archetype puts on the facade")]
    what = (f"no {need:g} m window wall on the facade: " + ", ".join(f"{i} ({have[i]:.2f} m)" for i in dark)) if dark \
        else f"{len(want)} facade room(s) each have a {need:g} m window wall"
    return [ctx.judge("facade_rooms", not dark, what, win, dark)]


@gate("zoning")
def wet_rooms(ctx: Context):
    """unit_facade: every room type the archetype lists under `shafts` lies within layout.wet_room.shaft_distance.max
    of a shaft (zone outline to shaft). No fix: only the solver can move a wet room."""
    got = _archetype(ctx, "wet_rooms")
    if isinstance(got, Finding):
        return [got]
    spec, types, site = got
    shafts = [g.polygon(p) for p in site["unit"]["shafts"]]
    wet = [z for z in ctx.doc["zones"] if types[z["id"]] in spec.get("shafts", [])]
    if not shafts or not wet:
        return [Finding("wet_rooms", "info", "no shafts in the unit" if not shafts else "no wet rooms")]
    rule = ctx.lookup("layout.wet_room.shaft_distance.max", types[wet[0]["id"]])
    if rule is None:
        return [Finding("wet_rooms", "skipped", "needs layout.wet_room.shaft_distance.max")]
    gap = {_name(z): min(g.polygon(z["polygon"]).distance(s) for s in shafts) for z in wet}
    far = [i for i, d in gap.items() if d > rule.value + g.EPS]
    what = ("far from the shafts: " + ", ".join(f"{i} {gap[i]:.2f} m" for i in far)) if far \
        else f"{len(wet)} wet room(s) within {max(gap.values()):.2f} m of a shaft"
    return [ctx.judge("wet_rooms", not far, what, rule, far)]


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
        if (ctx.others.get("site") or {}).get("envelope_type") == "unit":   # the shell takes nothing off a room
            nets = {rid: _zone_net(ctx)[0].rooms[z["id"]] for z in ctx.doc["zones"] for rid in z["room_ids"]}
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
    if (apart or touching) and ctx.stage == "zoning" and ctx.fix:
        got, tol = _zone_net(ctx), ctx.lookup("layout.zone_area.tolerance")
        mended = _try_fix(ctx, "adjacency", got[1], tol.value) if got and tol else None
        if mended:
            ctx.doc, ctx.changed = mended[0], True
            return [Finding("adjacency", "fixed", f"moved walls in {mended[1]} step(s); all pairs hold")]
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
