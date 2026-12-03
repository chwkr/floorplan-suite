"""`fps eval`: run the eval set, compare with what was expected, keep the results.

Reads evals/cases.yaml (cases and expected outcomes) and evals/scores.csv (the architect's
1-5 scores, typed by hand). Writes one folder per run under evals/results/: results.json,
summary.csv, contact_sheet.png and every case's stage files and preview; plus one line per
run in evals/results/history.csv. Scores are never written by the tool.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import re
import subprocess
from datetime import datetime
from pathlib import Path

import yaml

from . import SCHEMA_VERSION, __version__, geometry as g
from .stagefiles import load_json, write_json

EVALS_DIR = Path(__file__).resolve().parents[2] / "evals"
STAGES = ("programme", "zoning", "plan", "interior")
# the worst outcome of a gate is its outcome
RANK = ("fail", "would_fail", "warn", "fixable", "fixed", "skipped", "info", "would_pass", "pass")
METRICS = {"net_to_gross": "net/gross", "circulation_pct": "circ %", "compactness": "compact", "daylit_room_pct": "daylit %",
           "dead_space_m2": "dead m²"}


class EvalError(Exception):
    """The eval set itself is wrong (a missing file, an unknown gate name, a score out of range)."""


# --------------------------------------------------------------------------- reading the set


def load_cases(folder: Path) -> list[dict]:
    doc = yaml.safe_load((folder / "cases.yaml").read_text(encoding="utf-8"))
    out, seen = [], set()
    for c in doc["cases"]:
        if c["id"] in seen:
            raise EvalError(f"case {c['id']} is listed twice")
        seen.add(c["id"])
        if c.get("status") == "slot":
            out.append(c)
            continue
        exp = {}
        for stage in STAGES:
            over = (c.get("expected") or {}).get(stage) or {}
            exp[stage] = dict(over) if "error" in over else {**doc["defaults"][stage], **over}
        for s in (c.get("expected") or {}):
            if s not in STAGES:
                raise EvalError(f"{c['id']}: unknown stage {s}")
        # a stage expected to stop means the later ones have nothing to compare
        for i, stage in enumerate(STAGES):
            if "error" in exp[stage]:
                for later in STAGES[i + 1:]:
                    exp[later] = {}
                break
        out.append({**c, "expected": exp, "known": c.get("known") or []})
    return out


def load_scores(folder: Path) -> dict[str, dict]:
    path = folder / "scores.csv"
    if not path.is_file():
        return {}
    out = {}
    with path.open(encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            s = (row.get("score") or "").strip()
            if s:
                try:
                    val = float(s)
                except ValueError:
                    raise EvalError(f"scores.csv: {row['case']}: score {s!r} is not a number") from None
                if not 1 <= val <= 5:
                    raise EvalError(f"scores.csv: {row['case']}: score {s} is not between 1 and 5")
                out[row["case"]] = {**row, "score": val}
    return out


# --------------------------------------------------------------------------- one case


def metrics(plan: dict, type_pack, passage: float = 0.0) -> dict:
    """Design metrics of a plan (definitions, not rules: nothing here has a threshold).

    net_to_gross     net area of enclosed rooms / gross area (walls included), as in plan totals
    circulation_pct  net area of corridor rooms / net area of all enclosed rooms
    compactness      4*pi*area / perimeter^2 of the gross enclosed footprint (a circle is 1, a square 0.785)
    dead_space_m2    net floor in strips narrower than the pack's corridor width (passage), summed over the rooms
    daylit_room_pct  habitable rooms (type pack room_types) with at least one window / all habitable rooms;
                     None when there are none (a shop), and left out of the mean
    """
    from shapely.ops import unary_union
    rt = type_pack.data["room_types"]
    enclosed = [r for r in plan["rooms"] if r["enclosed"]]
    net = sum(r["area_net_m2"] for r in enclosed)
    circ = sum(r["area_net_m2"] for r in enclosed if r["room_type"] in type_pack.data["zones"].get("circulation", []))
    solid = unary_union([g.polygon(r["polygon"]) for r in enclosed]
                        + list(g.wall_bands([w for w in plan["walls"] if w["thickness"] > 0]).values()))
    open_ = [g.polygon(r["polygon"]) for r in plan["rooms"] if not r["enclosed"]]
    if open_:
        solid = solid.difference(unary_union(open_))
    per = solid.length
    habitable = [r for r in enclosed if rt.get(r["room_type"], {}).get("habitable")]
    lit = {w["room_id"] for w in plan["windows"]}
    waste = sum(g.narrow_parts(g.room_net(plan, r), passage).area for r in enclosed) if passage else 0.0
    return {"dead_space_m2": round(waste, 2), "net_to_gross": plan["totals"]["net_to_gross"],
            "circulation_pct": round(100 * circ / net, 1) if net else 0.0,
            "compactness": round(4 * math.pi * solid.area / per ** 2, 3) if per else 0.0,
            "daylit_room_pct": round(100 * sum(r["id"] in lit for r in habitable) / len(habitable), 1) if habitable else None,
            "gross_m2": plan["totals"]["gross_m2"], "net_m2": plan["totals"]["net_m2"], "habitable_rooms": len(habitable)}


def _passage(prog: dict, dirs) -> float:
    """Narrowest usable strip: the pack's corridor width for this building type (0 if it has none)."""
    from .packs import Resolver, load_pack
    p = prog["packs"]
    res = Resolver(load_pack("code", p["code"]["id"], dirs), load_pack("benchmark", p["benchmark"]["id"], dirs),
                   load_pack("type", p["type"]["id"], dirs))
    hits = [r for r in res.applicable(prog["building_type"], ["corridor"], category="ergonomics")
            if r.key.startswith("ergonomics.corridor.min_clear_width")]
    return hits[0].value if hits else 0.0


def fingerprint(plan: dict, interior: dict | None) -> str:
    """Short id of a design; a score is stale when the design it was given for has changed."""
    d = {k: plan[k] for k in ("walls", "rooms", "doors", "windows")}
    if interior:
        d["items"] = [{k: it[k] for k in ("block", "insert", "rotation_deg", "room_id")} for it in interior["items"]]
    return hashlib.sha1(json.dumps(d, sort_keys=True).encode()).hexdigest()[:8]


def gate_outcomes(report) -> dict[str, str]:
    out: dict[str, str] = {}
    for f in report.findings:
        o = f"would_{f.would}" if f.outcome == "warn" and f.would else f.outcome
        if f.gate not in out or RANK.index(o) < RANK.index(out[f.gate]):
            out[f.gate] = o
    return out


def run_case(case: dict, folder: Path, out_dir: Path, dirs=None) -> dict:
    """Run the four stages of one case. Never raises for a design failure: it records it."""
    from .gates import run
    from .interior import build_interior
    from .packs import PackError, load_pack, search_dirs
    from .plan import PlanError, build_plan
    from .programme import BriefError, build_programme
    from .zoning import ZoningError, build_zoning
    res: dict = {"id": case["id"], "title": case.get("title", case["id"]), "stages": {}, "metrics": None,
                 "fingerprint": None, "preview": None}
    if case.get("drafts"):     # a case for a pack still in review (packs/drafts/)
        dirs = search_dirs(dirs, drafts=True)
    brief = load_json(folder / "briefs" / f"{case['brief']}.json")
    site = load_json(folder / "sites" / f"{case['site']}.json")
    cdir = out_dir / case["id"]
    cdir.mkdir(parents=True, exist_ok=True)
    write_json(site, cdir / "site.json")
    docs: dict[str, dict] = {"site": site}

    def stage(name, fn):
        try:
            doc = fn()
        except (BriefError, ZoningError, PlanError, PackError) as e:
            res["stages"][name] = {"outcome": "error", "error": str(e)}
            return None
        docs[name] = doc
        write_json(doc, cdir / f"{name}.json")
        r = run(doc, context=docs, dirs=dirs)
        res["stages"][name] = {"outcome": "ok", "gates": gate_outcomes(r),
                               "messages": [f"{f.gate}: {f.message}" for f in r.findings if f.outcome == "fail" or f.would == "fail"]}
        return doc

    prog = stage("programme", lambda: build_programme(brief, dirs, site=site, refs={"site": "site.json"})[0])
    if prog:
        prog["checkpoint"] = {"status": "approved", "approved_by": "fps eval",
                              "date": datetime.now().date().isoformat(),
                              "note": "Approved by fps eval so later stages can run. Not reviewed."}
        write_json(prog, cdir / "programme.json")
        stage("zoning", lambda: build_zoning(prog, site, dirs=dirs, refs={"programme": "programme.json", "site": "site.json"})[0][0])
    if "zoning" in docs:
        stage("plan", lambda: build_plan(docs["zoning"], prog, site, dirs=dirs,
                                         refs={"zoning": "zoning.json", "source_dxf": None, "programme": "programme.json",
                                               "site": "site.json"})[0])
    if "plan" in docs:
        stage("interior", lambda: build_interior(docs["plan"], prog, dirs=dirs, refs={"plan": "plan.json"}, site=site)[0])
        res["metrics"] = metrics(docs["plan"], load_pack("type", prog["packs"]["type"]["id"], dirs), _passage(prog, dirs))
        res["fingerprint"] = fingerprint(docs["plan"], docs.get("interior"))
    for name in ("interior", "plan", "zoning", "programme"):
        if name in docs:
            from .preview import render
            res["preview"] = f"{case['id']}/{name}.png"
            render(docs[name], out_dir / res["preview"], {k: v for k, v in docs.items() if k != name})
            break
    return res


def judge(case: dict, res: dict) -> None:
    """Compare every stage with what was expected; adds 'verdict' and 'misses' to each stage."""
    known = {(k["stage"], k.get("gate", "error")): k for k in case["known"]}
    used = set()
    for stage in STAGES:
        exp = case["expected"][stage]
        got = res["stages"].get(stage)
        if got is None:
            continue
        misses = []
        if "error" in exp:
            if got["outcome"] != "error":
                misses.append({"gate": "error", "expected": "error", "got": "ok"})
            elif exp["error"] not in got["error"]:
                misses.append({"gate": "error", "expected": f"error: {exp['error']}", "got": f"error: {got['error']}"})
        elif got["outcome"] == "error":
            misses.append({"gate": "error", "expected": "ok", "got": f"error: {got['error']}"})
        else:
            for gname, want in exp.items():
                if got["gates"].get(gname) != want:
                    misses.append({"gate": gname, "expected": want, "got": got["gates"].get(gname, "not run")})
        for m in misses:
            k = known.get((stage, m["gate"]))
            m["known"] = bool(k) and (m["got"] == k["got"] or m["got"].startswith(f"error: {k['got']}"))
            if m["known"] and "refs" in k:   # known for these rooms only: another room makes it a new failure
                said = " ".join(x for x in got["messages"] if x.startswith(m["gate"] + ":"))
                rooms = set(re.findall(r"R-[a-z0-9-]*[a-z0-9]", said))
                m["known"] = rooms == set(k["refs"])
                if not m["known"]:
                    m["got"] += f" for {', '.join(sorted(rooms))} (known only for {', '.join(sorted(k['refs']))})"
            if m["known"]:
                used.add((stage, m["gate"]))
                m["why"] = k.get("why", "")
        got["misses"] = misses
        got["verdict"] = "pass" if not misses else ("known" if all(m["known"] for m in misses) else "FAIL")
    res["fixed_known"] = [f"{s} {gt}" for s, gt in known if (s, gt) not in used and s in res["stages"]]


# --------------------------------------------------------------------------- a run


def _git(folder: Path) -> dict:
    def call(*a):
        try:
            return subprocess.run(["git", *a], cwd=folder, capture_output=True, text=True, timeout=10).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return ""
    return {"commit": call("rev-parse", "--short", "HEAD"), "dirty": bool(call("status", "--porcelain", "-uno"))}


def stage_rates(results: list[dict]) -> dict[str, dict]:
    """Per stage: cases that reached it, and how many matched their expectation."""
    out = {}
    for s in STAGES:
        got = [r["stages"][s] for r in results if s in r["stages"]]
        out[s] = {"reached": len(got), "passed": sum(x["verdict"] == "pass" for x in got),
                  "known": sum(x["verdict"] == "known" for x in got),
                  "failed": sum(x["verdict"] == "FAIL" for x in got)}
        out[s]["rate"] = round(100 * out[s]["passed"] / len(got), 1) if got else None
    return out


def run_set(folder: Path, out_root: Path, *, only: list[str] | None = None, dirs=None, say=lambda s: None) -> dict:
    cases = load_cases(folder)
    unknown = set(only or []) - {c["id"] for c in cases}
    if unknown:
        raise EvalError(f"no such case: {', '.join(sorted(unknown))}")
    scores = load_scores(folder)
    now = datetime.now()
    run_id = now.strftime("%Y%m%d-%H%M%S")
    out = out_root / run_id
    n = 2
    while out.exists():
        out = out_root / f"{run_id}-{n}"
        n += 1
    out.mkdir(parents=True)
    results, slots = [], []
    for c in cases:
        if only and c["id"] not in only:
            continue
        if c.get("status") == "slot":
            slots.append({"id": c["id"], "title": c.get("title", c["id"]), "note": c.get("note", "")})
            continue
        r = run_case(c, folder, out, dirs)
        judge(c, r)
        sc = scores.get(c["id"])
        r["score"] = sc["score"] if sc else None
        fp = (sc or {}).get("fingerprint", "").strip()
        r["score_state"] = None if not sc else ("current" if fp == r["fingerprint"] else ("stale" if fp else "unpinned"))
        say(f"  {c['id']:<22} " + "  ".join(f"{s[:4]} {r['stages'][s]['verdict'] if s in r['stages'] else '-':<5}" for s in STAGES))
        results.append(r)
    doc = {"run": out.name, "time": now.isoformat(timespec="seconds"), **_git(folder), "version": __version__,
           "schema_version": SCHEMA_VERSION, "only": only or None, "results": results, "slots": slots,
           "stages": stage_rates(results)}
    ok = [r["metrics"] for r in results if r["metrics"]]
    doc["metrics_mean"] = {k: round(sum(v) / len(v), 3) if v else None
                           for k in METRICS for v in [[m[k] for m in ok if m.get(k) is not None]]}
    sc = [r["score"] for r in results if r["score_state"] in ("current", "unpinned")]
    doc["score_mean"] = round(sum(sc) / len(sc), 2) if sc else None
    write_json(doc, out / "results.json")
    _summary_csv(doc, out / "summary.csv")
    contact_sheet(doc, out)
    _history(doc, out_root / "history.csv")
    doc["folder"] = str(out)
    return doc


def _summary_csv(doc: dict, path: Path) -> None:
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["case", *STAGES, *METRICS, "gross_m2", "net_m2", "architect_score", "score_state", "fingerprint"])
        for r in doc["results"]:
            m = r["metrics"] or {}
            w.writerow([r["id"], *[r["stages"][s]["verdict"] if s in r["stages"] else "" for s in STAGES],
                        *[m.get(k, "") for k in METRICS], m.get("gross_m2", ""), m.get("net_m2", ""),
                        r["score"] if r["score"] is not None else "", r["score_state"] or "", r["fingerprint"] or ""])


def _history(doc: dict, path: Path) -> None:
    new = not path.is_file()
    with path.open("a", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        if new:
            w.writerow(["run", "time", "commit", "dirty", "only", *[f"{s}_pass_pct" for s in STAGES], *[f"mean_{k}" for k in METRICS], "mean_score"])
        w.writerow([doc["run"], doc["time"], doc["commit"], doc["dirty"], " ".join(doc["only"] or []),
                    *[doc["stages"][s]["rate"] if doc["stages"][s]["rate"] is not None else "" for s in STAGES],
                    *[doc["metrics_mean"][k] if doc["metrics_mean"][k] is not None else "" for k in METRICS],
                    doc["score_mean"] if doc["score_mean"] is not None else ""])


# --------------------------------------------------------------------------- reading a past run


def previous(out_root: Path, current: str, only) -> dict | None:
    """The newest earlier run of the same selection (a full run compares with full runs)."""
    runs = sorted((p for p in out_root.glob("*/results.json") if p.parent.name < current), reverse=True)
    for p in runs:
        doc = load_json(p)
        if (doc.get("only") or None) == (only or None):
            return doc
    return None


def baseline(folder: Path, only) -> dict | None:
    """The committed run to compare with when there is no earlier one here (a fresh clone, CI)."""
    p = folder / "baseline.json"
    if not p.is_file():
        return None
    doc = load_json(p)
    if only:
        doc["results"] = [r for r in doc["results"] if r["id"] in only]
        doc["stages"] = stage_rates(doc["results"])
    return doc


def save_baseline(doc: dict, folder: Path) -> Path:
    """Verdicts, metrics and fingerprints only: small enough to review in a diff."""
    keep = {k: doc[k] for k in ("run", "time", "commit", "dirty", "schema_version", "stages", "metrics_mean", "score_mean")}
    keep["results"] = [{"id": r["id"], "fingerprint": r["fingerprint"], "metrics": r["metrics"], "score": r["score"],
                        "stages": {s: {"verdict": v["verdict"]} for s, v in r["stages"].items()}} for r in doc["results"]]
    return write_json(keep, folder / "baseline.json")


def _num(v) -> str:
    return "—" if v is None else f"{v:g}"


def compare(old: dict, new: dict) -> list[str]:
    """What changed for the cases both runs have."""
    out = []
    before = {r["id"]: r for r in old["results"]}
    for s in STAGES:
        a, b = old["stages"][s]["rate"], new["stages"][s]["rate"]
        if a != b:
            out.append(f"{s} pass rate {a} -> {b} %")
    for r in new["results"]:
        o = before.get(r["id"])
        if not o:
            out.append(f"{r['id']}: new case")
            continue
        for s in STAGES:
            va, vb = (o["stages"].get(s) or {}).get("verdict", "-"), (r["stages"].get(s) or {}).get("verdict", "-")
            if va != vb:
                out.append(f"{r['id']}: {s} {va} -> {vb}")
        if o["metrics"] and r["metrics"]:
            ch = [f"{METRICS[k]} {_num(o['metrics'][k])} -> {_num(r['metrics'][k])}" for k in METRICS
                  if k in o["metrics"] and o["metrics"][k] != r["metrics"][k]]
            if ch:
                out.append(f"{r['id']}: " + ", ".join(ch))
    return out


def failed(doc: dict) -> bool:
    return any(s["failed"] for s in doc["stages"].values())


def lines(doc: dict, limit: int = 12) -> list[str]:
    """Short summary of a run."""
    out = []
    for s in STAGES:
        t = doc["stages"][s]
        if not t["reached"]:
            out.append(f"  {s:<10} not reached")
            continue
        extra = f", {t['known']} known issue(s)" if t["known"] else ""
        extra += f", {t['failed']} UNEXPECTED" if t["failed"] else ""
        out.append(f"  {s:<10} {t['passed']}/{t['reached']} pass ({t['rate']:g} %){extra}")
    m = doc["metrics_mean"]
    if m["net_to_gross"] is not None:
        out.append("  mean metrics: " + ", ".join(f"{METRICS[k]} {_num(m[k])}" for k in METRICS))
    n = sum(r["score"] is not None for r in doc["results"])
    out.append(f"  architect score: {n} of {len(doc['results'])} cases scored"
               + (f", mean {doc['score_mean']:g}" if doc["score_mean"] is not None else " (type 1-5 into evals/scores.csv)"))
    stale = [r["id"] for r in doc["results"] if r["score_state"] == "stale"]
    if stale:
        out.append(f"  stale score (the design changed): {', '.join(stale)}")
    if doc["slots"]:
        out.append("  slots (not run): " + "; ".join(f"{s['id']} — {s['note']}" for s in doc["slots"]))
    bad = [(r, s, m) for r in doc["results"] for s in STAGES for m in r["stages"].get(s, {}).get("misses", []) if not m["known"]]
    for r, s, m in bad[:limit]:
        out.append(f"  UNEXPECTED {r['id']} {s} {m['gate']}: expected {m['expected']}, got {m['got'][:140]}")
    if len(bad) > limit:
        out.append(f"  ... and {len(bad) - limit} more")
    for r in doc["results"]:
        if r["fixed_known"]:
            out.append(f"  {r['id']}: known issue no longer happens ({', '.join(r['fixed_known'])}); remove it from cases.yaml")
    return out


# --------------------------------------------------------------------------- contact sheet


def contact_sheet(doc: dict, out_dir: Path, name: str = "contact_sheet.png", columns: int = 4) -> Path:
    """Every case's preview on one sheet, with its verdicts, metrics and score."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import textwrap
    cells = [("case", r) for r in doc["results"]] + [("slot", s) for s in doc["slots"]]
    rows = math.ceil(len(cells) / columns)
    fig, axes = plt.subplots(rows, columns, figsize=(5.0 * columns, 6.6 * rows), squeeze=False)
    fig.subplots_adjust(left=0.015, right=0.985, top=1 - 0.95 / (6.6 * rows), bottom=0.55 / (6.6 * rows), wspace=0.06, hspace=0.24)
    blank = [[(1.0, 1.0, 1.0)] * 20] * 25  # keeps empty cells the same shape as the previews
    colour = {"pass": "#2e7d32", "known": "#b26a00", "FAIL": "#b71c1c"}
    for ax in axes.flat:
        ax.axis("off")
        ax.imshow(blank)
        ax.set_anchor("NW")
    for ax, (kind, c) in zip(axes.flat, cells):
        if kind == "slot":
            ax.text(0.5, 0.5, f"{c['title']}\n\nslot: not run\n" + textwrap.fill(c["note"], 28), ha="center", va="center",
                    fontsize=11, color="#777777", transform=ax.transAxes)
            ax.set_title(c["id"], loc="left", fontsize=12, color="#777777", fontweight="bold")
            continue
        verdicts = [c["stages"][s]["verdict"] for s in STAGES if s in c["stages"]]
        worst = next((v for v in ("FAIL", "known", "pass") if v in verdicts), "pass")
        ax.set_title(f"{c['title']}", loc="left", fontsize=12, fontweight="bold", pad=22)
        ax.text(0, 1.015, "  ".join(f"{s} {c['stages'][s]['verdict'] if s in c['stages'] else '–'}" for s in STAGES),
                transform=ax.transAxes, fontsize=9.5, color=colour[worst], va="bottom")
        if c["preview"]:
            stop = next((c["stages"][s]["error"] for s in STAGES if c["stages"].get(s, {}).get("outcome") == "error"), "")
            img = plt.imread(out_dir / c["preview"])
            ax.imshow(img[128:, :])   # the preview's own title is replaced by the cell's
            m = c["metrics"]
            txt = " · ".join(f"{METRICS[k]} {_num(m[k])}" for k in METRICS) if m else "\n".join(textwrap.wrap("stopped: " + stop, 62)[:2])
            score = f"score {c['score']:g}" + ("" if c["score_state"] == "current" else f" ({c['score_state']})") if c["score"] is not None else "score —"
            ax.text(0, -0.02, f"{txt}\n{score} · id {c['fingerprint'] or '—'}", transform=ax.transAxes, fontsize=9, va="top", color="#444444")
        else:
            err = next((c["stages"][s]["error"] for s in STAGES if c["stages"].get(s, {}).get("outcome") == "error"), "")
            ok = worst == "pass"
            ax.text(0.5, 0.5, ("stopped, as expected\n\n" if ok else "stopped\n\n") + textwrap.fill(err, 38),
                    ha="center", va="center", fontsize=10, color="#555555" if ok else colour[worst], transform=ax.transAxes)
    r = doc["stages"]
    fig.suptitle(f"fps eval {doc['run']}  ({doc['commit'] or 'no commit'}{'+' if doc['dirty'] else ''})   "
                 + "   ".join(f"{s} {r[s]['passed']}/{r[s]['reached']}" for s in STAGES), x=0.01, ha="left", fontsize=15, y=0.995)
    path = out_dir / name
    fig.savefig(path, dpi=90)
    plt.close(fig)
    return path
