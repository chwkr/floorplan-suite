"""Interior gates: blocks clear of each other, the walls, columns, shafts, doors and windows; clearances kept;
walking paths unbroken; chairs at their tables; every required item there; and where the type pack wants items
(at the shafts, along the shop front, staff behind the counter, against a wall).

Every threshold is a pack value: block sizes and clearances from the block libraries, path widths and distances
from the benchmark or type pack. A check against an unverified value warns ("would pass/fail"); a check that is
pure geometry (two footprints overlapping, a chair facing away) passes or fails.

Each fix moves, turns or swaps furniture only, never a wall, door or window: it is tried on a copy and kept only
if it leaves fewer problems (fixed with fix=True, fixable otherwise); a refused fix leaves the interior as it was
and says why. Imported by gates.py, after the plan gates.
"""

from __future__ import annotations

import copy
import math
from typing import Callable

from shapely.geometry import LineString
from shapely.ops import unary_union

from . import geometry as g
from .gates import Context, Finding, gate
from .interior import NO_CLEARANCE, WINDOW_REACH, Furnisher, around, clear_zone, front_dir, open_neighbours, use_zone
from .packs import Resolved
from .plangates import Refused

EVEN = 0.002      # chairs count as evenly spaced to this (m): positions are stored to the mm, so two roundings
BACK_ON = 0.01    # a block's back this close to a wall stands on it (m): the placer leaves 1 mm (a tolerance)
MOVES = 40        # positions tried per item when a fix moves it


# --------------------------------------------------------------------------- shared


def clip(parts, n: int = 3, sep: str = "; ") -> str:
    """At most n entries of a list, and how many more: a report line stays short."""
    parts = list(parts)
    return sep.join(parts[:n]) + (f" (+{len(parts) - n} more)" if len(parts) > n else "")


def furnisher(ctx: Context) -> Furnisher | None:
    """The Furnisher for this interior's plan (cached on the context; None without plan and programme)."""
    plan, prog = ctx.others.get("plan"), ctx.programme() or ctx.others.get("programme")
    if not plan or not prog:
        return None
    key = (id(plan), id(prog))
    cache = ctx.__dict__.setdefault("_furnisher", {})
    if key not in cache:
        cache[key] = Furnisher(plan, prog, ctx.others.get("site"), ctx.dirs)
    return cache[key]


def needs(name: str) -> list[Finding]:
    return [Finding(name, "skipped", "needs plan.json and programme.json")]


def footprint(it: dict):
    return g.rect_footprint(it["insert"], it["w"], it["d"], it["rotation_deg"])


def zone_of(fu: Furnisher, it: dict):
    spec = fu.spec(it["block"])
    return clear_zone(it["insert"], it["w"], it["d"], it["rotation_deg"], spec["clearance"] if spec else NO_CLEARANCE)


def unverified(fu: Furnisher, blocks) -> list[str]:
    return sorted({b for b in blocks if b in fu.blocks and fu.blocks[b][1]["status"] == "unverified"})


def block_verdict(name: str, ok: bool, what: str, blocks: list[str], fu: Furnisher, refs=()) -> Finding:
    """pass/fail when every block whose sizes decide it is verified; else warn ("would pass/fail")."""
    soft = unverified(fu, blocks)
    if soft:
        more = f" (+{len(soft) - 3})" if len(soft) > 3 else ""
        return Finding(name, "warn", f"{what} — would {'pass' if ok else 'fail'} against unverified block sizes "
                                     f"({', '.join(soft[:3])}{more})", list(refs), would="pass" if ok else "fail")
    return Finding(name, "pass" if ok else "fail", what, list(refs))


def rooms_of(doc: dict, ids: list[str]) -> list[str]:
    """Findings cite rooms (stable across layouts), not item ids: an item id becomes its room; "room:block" its room."""
    items = by_id(doc)
    return sorted({items[i]["room_id"] if i in items else i.split(":")[0] for i in ids})


def drive(ctx: Context, name: str, check: Callable[[dict], tuple[list[str], str]],
          judge: Callable[[bool, str, list[str]], Finding], fixer: Callable[[dict, list[str]], str] | None = None,
          refs_of: Callable[[dict, list[str]], list[str]] = rooms_of) -> list[Finding]:
    """Check; if it does not hold, try the fix on a copy and keep it only when it leaves fewer problems.
    bad: what the fixer works on (item ids); the findings cite refs_of(bad) (rooms)."""
    bad, what = check(ctx.doc)
    if not bad:
        return [judge(True, what, [])]
    reason = ""
    if fixer is not None and not ctx.check_only:
        trial = copy.deepcopy(ctx.doc)
        try:
            msg = fixer(trial, bad)
            left, what2 = check(trial)
            if len(left) >= len(bad):
                raise Refused(f"{msg}, but it did not help")
        except Refused as e:
            reason = str(e)
        else:
            if not ctx.fix:
                return [Finding(name, "fixable", f"{what} — fix: {msg}", refs_of(ctx.doc, bad))]
            ctx.doc, ctx.changed = trial, True
            out = [Finding(name, "fixed", msg, refs_of(trial, bad))]
            if left:
                out.append(judge(False, what2, refs_of(trial, left)))
            return out
    return [judge(False, what + (f" (fix refused: {reason})" if reason else ""), refs_of(ctx.doc, bad))]


def by_id(doc: dict) -> dict[str, dict]:
    return {it["id"]: it for it in doc["items"]}


def moves(fu: Furnisher, doc: dict, it: dict, ok: Callable[[dict], bool] = lambda it: True) -> list[tuple]:
    """Other places for an item, nearest first: (insert, rotation) where it clears everything else in its room
    (and rooms open to it), and where ok(moved item) holds."""
    room = fu.rooms.get(it["room_id"])
    if room is None:
        return []
    fit = fu.fit_with(it["room_id"], doc["items"], skip={it["id"]})
    group = fu.group_of(it, doc["items"])
    spec = fu.spec(it["block"])
    if spec is None:
        return []
    out = []
    seen = set()
    for _s, ins, rot, _fp, _cz in fu.positions(room["room_type"], it["block"], fit, group, limit=MOVES):
        key = (ins, round(rot % 360, 3))
        if key in seen:
            continue
        seen.add(key)
        moved = dict(it, insert=[g.mm(ins[0]), g.mm(ins[1])], rotation_deg=_deg(rot))
        if ok(moved):
            out.append((moved["insert"], moved["rotation_deg"]))
    out.sort(key=lambda m: math.dist(m[0], it["insert"]))
    return out


def _deg(rot: float):
    r = round(rot % 360, 3)
    return int(r) if r == int(r) else r


def move_each(fu: Furnisher, doc: dict, ids: list[str], still_bad: Callable[[dict], list[str]],
              ok: Callable[[dict], bool] = lambda it: True, swap: bool = True) -> str:
    """Move (or turn) each listed item to the nearest place where it is no longer a problem; failing that, swap
    it with an item of the same size in its room. Raises Refused naming what could not be moved."""
    items = by_id(doc)
    done, stuck = [], []
    for iid in ids:
        it = items.get(iid)
        if it is None or iid not in still_bad(doc):
            continue
        before = len(still_bad(doc))
        for ins, rot in moves(fu, doc, it, ok):
            old = (it["insert"], it["rotation_deg"])
            it["insert"], it["rotation_deg"] = ins, rot
            if iid not in still_bad(doc) and len(still_bad(doc)) < before:
                done.append(f"{iid} ({it['block']}) {'turned' if rot != old[1] else 'moved'} "
                            f"{math.dist(ins, old[0]):.2f} m")
                break
            it["insert"], it["rotation_deg"] = old
        else:
            if swap and (s := _swap(fu, doc, it, still_bad, before)):
                done.append(s)
            else:
                stuck.append(f"{iid} ({it['block']})")
    if not done:
        raise Refused(f"no free place for {clip(stuck, sep=', ') or 'them'} in its room")
    return clip(done) + (f"; nowhere to put {clip(stuck, sep=', ')}" if stuck else "")


def _swap(fu: Furnisher, doc: dict, it: dict, still_bad, before: int) -> str | None:
    """Exchange places with an item of the same footprint in the same room, if both then clear everything."""
    for other in doc["items"]:
        if other is it or other["room_id"] != it["room_id"] or {other["w"], other["d"]} != {it["w"], it["d"]}:
            continue
        a, b = (it["insert"], it["rotation_deg"]), (other["insert"], other["rotation_deg"])
        it["insert"], it["rotation_deg"], other["insert"], other["rotation_deg"] = b[0], b[1], a[0], a[1]
        if it["id"] not in still_bad(doc) and len(still_bad(doc)) < before and _clear(fu, doc, it) and _clear(fu, doc, other):
            return f"{it['id']} ({it['block']}) swapped places with {other['id']} ({other['block']})"
        it["insert"], it["rotation_deg"], other["insert"], other["rotation_deg"] = a[0], a[1], b[0], b[1]
    return None


def _clear(fu: Furnisher, doc: dict, it: dict) -> bool:
    fit = fu.fit_with(it["room_id"], doc["items"], skip={it["id"]})
    spec = fu.spec(it["block"])
    fit.height = spec["h"] if spec else 0.0
    return fit.ok(footprint(it), zone_of(fu, it), fu.group_of(it, doc["items"]))


# --------------------------------------------------------------------------- overlaps


@gate("interior")
def furniture_fit(ctx: Context):
    """Every item stands inside its room's net floor (inside the walls), off every column and shaft, and no two
    footprints overlap. Fix: move or turn the item to the nearest free place in its room."""
    fu = furnisher(ctx)
    if fu is None:
        return needs("furniture_fit")
    fixed = unary_union(fu.fixed) if fu.fixed else None

    def check(doc):
        bad, notes = [], []
        feet = []
        for it in doc["items"]:
            if it["room_id"] not in fu.rooms:
                bad.append(it["id"])
                notes.append(f"{it['id']} is in unknown room {it['room_id']}")
                continue
            fp = footprint(it)
            if not g.contains(fu.net(it["room_id"]), fp):
                bad.append(it["id"])
                notes.append(f"{it['id']} ({it['block']}) crosses the walls of {it['room_id']}")
            elif fixed is not None and fp.intersection(fixed).area > 1e-6:
                bad.append(it["id"])
                notes.append(f"{it['id']} ({it['block']}) stands on a column or shaft")
            feet.append((it, fp))
        for i in range(len(feet)):
            for j in range(i + 1, len(feet)):
                if feet[i][1].intersection(feet[j][1]).area > 1e-6:
                    a, b = feet[i][0], feet[j][0]
                    bad += [b["id"]] if b["id"] not in bad else []
                    notes.append(f"{a['id']} ({a['block']}) overlaps {b['id']} ({b['block']})")
        if bad:
            return bad, clip(notes)
        return [], f"{len(feet)} items inside their rooms, clear of walls, columns, shafts and each other"

    def judge(ok, what, refs):
        return Finding("furniture_fit", "pass" if ok else "fail", what, refs)

    return drive(ctx, "furniture_fit", check, judge,
                 lambda doc, bad: move_each(fu, doc, bad, lambda d: check(d)[0]))


@gate("interior")
def doors_clear(ctx: Context):
    """No item stands in a door's swing or approach, or in the mouth of a corridor. Fix: move the item."""
    fu = furnisher(ctx)
    if fu is None:
        return needs("doors_clear")
    zones = {rid: fu.empty_fit(rid).doors for rid in fu.rooms}

    def check(doc):
        bad = [it["id"] for it in doc["items"] if it["room_id"] in zones
               and footprint(it).intersection(zones[it["room_id"]]).area > 1e-6]
        if bad:
            return bad, "in a door's swing or approach: " + clip((f"{i} ({by_id(doc)[i]['block']})" for i in bad), sep=", ")
        return [], "door swings and approaches clear"

    def judge(ok, what, refs):
        return Finding("doors_clear", "pass" if ok else "fail", what, refs)

    return drive(ctx, "doors_clear", check, judge, lambda doc, bad: move_each(fu, doc, bad, lambda d: check(d)[0]))


@gate("interior")
def clearances(ctx: Context):
    """Each item's clearance zone (its block's front, back and side clearances) lies on the floor of its room or a
    room open to it, and no other item stands in it (items placed together, such as chairs at their table,
    excepted). Fix: move or turn the item whose zone is blocked or runs into a wall."""
    fu = furnisher(ctx)
    if fu is None:
        return needs("clearances")

    def check(doc):
        bad, notes = [], []
        items = doc["items"]
        feet = {it["id"]: footprint(it) for it in items}
        for it in items:
            if it["room_id"] not in fu.rooms:
                continue
            fit = fu.empty_fit(it["room_id"])
            cz = zone_of(fu, it)
            if not fit.floor.contains(cz):
                bad.append(it["id"])
                notes.append(f"{it['id']} ({it['block']}) clearance runs into a wall")
                continue
            grp = fu.group_of(it, items)
            near = set(open_neighbours(fu.plan, it["room_id"])) | {it["room_id"]}
            for o in items:
                if o is it or o["room_id"] not in near or (grp is not None and fu.group_of(o, items) == grp):
                    continue
                if cz.intersection(feet[o["id"]]).area > 1e-6:
                    bad.append(it["id"])
                    notes.append(f"{o['id']} ({o['block']}) stands in the clearance of {it['id']} ({it['block']})")
                    break
        if bad:
            return bad, clip(notes)
        return [], f"clearance zones of {len(items)} items free"

    blocks = [it["block"] for it in ctx.doc["items"]]
    return drive(ctx, "clearances", check, lambda ok, what, refs: block_verdict("clearances", ok, what, blocks, fu, refs),
                 lambda doc, bad: move_each(fu, doc, bad, lambda d: check(d)[0]))


@gate("interior")
def window_cover(ctx: Context):
    """Nothing taller than its sill stands in front of a window, in rooms whose type keeps windows clear
    (windows_clear in the type pack; by default every room but a sanitary one). Fix: move the item."""
    fu = furnisher(ctx)
    if fu is None:
        return needs("window_cover")
    walls = {w["id"]: w for w in fu.plan["walls"]}
    fronts = [(w, g.window_front(w, walls[w["wall_id"]], w["room_id"], WINDOW_REACH)) for w in fu.plan["windows"]
              if w["room_id"] in fu.rooms and fu.windows_clear(fu.rooms[w["room_id"]]["room_type"])]

    def check(doc):
        hits = [(it, w["id"]) for w, front in fronts for it in doc["items"]
                if it["room_id"] == w["room_id"] and it["block"] in fu.blocks and fu.blocks[it["block"]][1]["h"] > w["sill"]
                and footprint(it).intersection(front).area > 1e-6]
        if hits:
            return ([it["id"] for it, _ in hits], "taller than the sill in front of a window: "
                    + clip((f"{it['block']} at {wid} in {it['room_id']}" for it, wid in hits), sep=", "))
        return [], "no window is covered by furniture"

    def judge(ok, what, refs):
        return Finding("window_cover", "pass" if ok else "fail", what, refs)

    return drive(ctx, "window_cover", check, judge, lambda doc, bad: move_each(fu, doc, bad, lambda d: check(d)[0]))


# --------------------------------------------------------------------------- what is there


def _wanted(fu: Furnisher) -> dict[str, dict[str, int]]:
    """plan room id -> {block: number} the programme requires."""
    by_room = {r["programme_room"]: r["id"] for r in fu.plan["rooms"] if r.get("programme_room")}
    return {by_room[r["id"]]: r["required_blocks"] for r in fu.programme["rooms"]
            if r["id"] in by_room and r["required_blocks"]}


def _refurnish(fu: Furnisher, doc: dict, rooms: list[str]) -> str:
    """Furnish these rooms again from scratch (every order and position the placer tries); keep a room's new
    layout only if it places more of what is required."""
    wanted = _wanted(fu)
    done, still = [], []
    top = max([int(it["id"][2:]) for it in doc["items"] if it["id"][2:].isdigit()] or [0])
    for rid in rooms:
        want = [b for b, n in wanted.get(rid, {}).items() for _ in range(n)]
        others = [it for it in doc["items"] if it["room_id"] != rid]
        got, warn = fu.furnish_best(fu.rooms[rid], want, True, fu.near_items(rid, others))
        have = sum(1 for it in doc["items"] if it["room_id"] == rid and not it["placeholder"])
        if sum(1 for it in got if not it["placeholder"]) <= have:
            still += [w["message"] for w in warn if w["code"] == "UNPLACED"][:1]
            continue
        for it in got:
            top += 1
            it["id"] = f"F-{top:03d}"
        doc["items"] = others + got
        done.append(f"refurnished {rid} ({len(got)} items)")
    if not done:
        raise Refused("; ".join(still) or "no layout of the room places more")
    return "; ".join(done)


@gate("interior")
def required_blocks(ctx: Context):
    """Every block the programme requires in a room is placed there (a placeholder counts). Fix: furnish the
    room again, moving the other items, if that places more."""
    fu = furnisher(ctx)
    if fu is None:
        return needs("required_blocks")
    wanted = _wanted(fu)

    def check(doc):
        placed: dict[tuple[str, str], int] = {}
        for it in doc["items"]:
            placed[(it["room_id"], it["block"])] = placed.get((it["room_id"], it["block"]), 0) + 1
        short = [(rid, f"{fu.rooms[rid].get('programme_room')}: {b} {placed.get((rid, b), 0)}/{n}")
                 for rid, want in wanted.items() for b, n in want.items() if placed.get((rid, b), 0) < n]
        if short:
            return [r for r, _ in short], "required items missing — " + clip(s for _, s in short)
        return [], f"all {sum(sum(w.values()) for w in wanted.values())} required items placed"

    def judge(ok, what, refs):
        return Finding("required_blocks", "pass" if ok else "fail", what, refs)

    return drive(ctx, "required_blocks", check, judge, lambda doc, bad: _refurnish(fu, doc, list(dict.fromkeys(bad))))


@gate("interior")
def missing_blocks(ctx: Context):
    """A required block that no library draws stands as a placeholder of its nominal size (the block pack's
    placeholders, else layout.placeholder_block.side), with a warning; it is never left out silently.
    Fix: draw the missing placeholder."""
    fu = furnisher(ctx)
    if fu is None:
        return needs("missing_blocks")
    wanted = _wanted(fu)
    missing = {(rid, b): n for rid, want in wanted.items() for b, n in want.items() if b not in fu.blocks}
    if not missing:
        return [Finding("missing_blocks", "pass", "every required block is in a library")]

    def check(doc):
        bad = []
        for (rid, b), n in missing.items():
            size = fu.placeholder_size(b)
            have = [it for it in doc["items"] if it["room_id"] == rid and it["block"] == b and it["placeholder"]]
            if len(have) < n or size is None or any({it["w"], it["d"]} != set(size) for it in have):
                bad.append(f"{rid}:{b}")
        if bad:
            return bad, "missing block without a placeholder of its size: " + ", ".join(bad)
        return [], ""

    def fixer(doc, bad):
        top = max([int(it["id"][2:]) for it in doc["items"] if it["id"][2:].isdigit()] or [0])
        done = []
        for key in bad:
            rid, b = key.split(":", 1)
            size = fu.placeholder_size(b)
            if size is None:
                raise Refused(f"no size for {b}: add it to a block pack's placeholders, or set layout.placeholder_block.side")
            doc["items"] = [it for it in doc["items"] if not (it["room_id"] == rid and it["block"] == b and it["placeholder"]
                                                              and {it["w"], it["d"]} != set(size))]
            fit = fu.fit_with(rid, doc["items"])
            for _ in range(missing[(rid, b)] - sum(1 for it in doc["items"] if it["room_id"] == rid and it["block"] == b)):
                cands = fu.positions(fu.rooms[rid]["room_type"], b, fit)
                if not cands:
                    raise Refused(f"the {size[0]:g} x {size[1]:g} m placeholder for {b} does not fit in {rid}")
                _s, ins, rot, fp, cz = cands[0]
                top += 1
                doc["items"].append({"id": f"F-{top:03d}", "room_id": rid, "block": b, "library": None,
                                     "insert": [g.mm(ins[0]), g.mm(ins[1])], "rotation_deg": _deg(rot),
                                     "w": size[0], "d": size[1], "placeholder": True})
                fit.add(b, fp, cz, None)
                done.append(f"{b} in {rid}")
        return "drew placeholders: " + ", ".join(done)

    def judge(ok, what, refs):
        if not ok:
            return Finding("missing_blocks", "fail", what, refs)
        names = sorted({b for _, b in missing})
        return Finding("missing_blocks", "warn", f"{len(names)} block(s) in no library, drawn as placeholders: "
                       + ", ".join(names) + " — add them to packs/blocks with a source", sorted(f"{r}:{b}" for r, b in missing))

    return drive(ctx, "missing_blocks", check, judge, fixer)


# --------------------------------------------------------------------------- chairs


def _chairs(fu: Furnisher, doc: dict) -> dict[str, list[dict]]:
    """table item id -> the chairs attached to it (attach.at: around), each with its nearest table in its room."""
    out: dict[str, list[dict]] = {}
    for it in doc["items"]:
        a = fu.blocks.get(it["block"], (None, {}))[1].get("attach")
        if not a or a["at"] != "around":
            continue
        tables = [t for t in doc["items"] if t["room_id"] == it["room_id"] and t["block"].startswith(a["to"])]
        if tables:
            t = min(tables, key=lambda t: math.dist(t["insert"], it["insert"]))
            out.setdefault(t["id"], []).append(it)
    return out


def _local_xy(t: dict, p) -> tuple[float, float]:
    c, s = math.cos(math.radians(t["rotation_deg"])), math.sin(math.radians(t["rotation_deg"]))
    dx, dy = p[0] - t["insert"][0], p[1] - t["insert"][1]
    return dx * c + dy * s, -dx * s + dy * c


def chair_problems(t: dict, chairs: list[dict]) -> list[str]:
    """Chairs that do not face the table, or sides where the chairs are not evenly spaced."""
    bad = []
    tfp = footprint(t)
    sides: dict[str, list[tuple[float, dict]]] = {}
    for ch in chairs:
        f = front_dir(ch["rotation_deg"])
        ray = LineString([ch["insert"], (ch["insert"][0] + 20 * f[0], ch["insert"][1] + 20 * f[1])])
        if not ray.intersects(tfp):
            bad.append(ch["id"])
            continue
        x, y = _local_xy(t, ch["insert"])
        if abs(y) > t["d"] / 2:
            sides.setdefault("+y" if y > 0 else "-y", []).append((x, ch))
        else:
            sides.setdefault("+x" if x > 0 else "-x", []).append((y, ch))
    for side, row in sides.items():
        row.sort(key=lambda r: r[0])
        span = t["w"] if side in ("+y", "-y") else t["d"]
        k = len(row)
        for i, (pos, ch) in enumerate(row):   # even: k equal shares of the side, a chair at the middle of each
            if abs(pos - (-span / 2 + span * (i + 0.5) / k)) > EVEN and ch["id"] not in bad:
                bad.append(ch["id"])
    return bad


@gate("interior")
def chair_layout(ctx: Context):
    """Chairs attached to a table (attach: around) face it, and are evenly spaced along each side.
    Fix: set the table's chairs round it again (half on each long side, evenly spaced, facing in)."""
    fu = furnisher(ctx)
    if fu is None:
        return needs("chair_layout")
    if not _chairs(fu, ctx.doc):
        return [Finding("chair_layout", "info", "no chairs at tables", applies=False)]

    def check(doc):
        groups = _chairs(fu, doc)
        tables = by_id(doc)
        bad = [c for tid, chs in groups.items() for c in chair_problems(tables[tid], chs)]
        if bad:
            return bad, "chairs not facing their table or not evenly spaced: " + clip(bad, sep=", ")
        return [], f"{sum(len(c) for c in groups.values())} chairs face their tables, evenly spaced"

    def fixer(doc, bad):
        groups = _chairs(fu, doc)
        tables = by_id(doc)
        done = []
        for tid, chs in groups.items():
            if not any(c["id"] in bad for c in chs):
                continue
            t = tables[tid]
            spec = fu.spec(chs[0]["block"])
            spots = around((t["insert"], t["rotation_deg"], t["w"], t["d"], None, None), spec, len(chs))
            for ch, (ins, rot) in zip(chs, spots):
                ch["insert"], ch["rotation_deg"] = [ins[0], ins[1]], _deg(rot)
            blocked = [c["id"] for c in chs if not _clear(fu, doc, c)]
            if blocked:
                raise Refused(f"set round {tid}, {', '.join(blocked)} would stand in a wall, door or another item")
            done.append(f"{len(chs)} chairs set round {tid}")
        return "; ".join(done)

    def judge(ok, what, refs):
        return Finding("chair_layout", "pass" if ok else "fail", what, refs)

    return drive(ctx, "chair_layout", check, judge, fixer)


# --------------------------------------------------------------------------- where the type pack wants items


def _ruled(fu: Furnisher, doc: dict, rule: str) -> list[dict]:
    return [it for it in doc["items"] if it["room_id"] in fu.rooms
            and fu.wants(rule, fu.rooms[it["room_id"]]["room_type"], it["block"])]


def _back_on_wall(fu: Furnisher, it: dict) -> bool:
    """The block's back edge lies along its room's outline (a wall)."""
    hw, hd = it["w"] / 2, it["d"] / 2
    c, s = math.cos(math.radians(it["rotation_deg"])), math.sin(math.radians(it["rotation_deg"]))
    pts = [(it["insert"][0] + x * c + hd * s, it["insert"][1] + x * s - hd * c) for x in (-hw, 0.0, hw)]
    ring = fu.net(it["room_id"]).exterior
    return all(ring.distance(g.point(p)) <= BACK_ON for p in pts)


def _rule_lookup(ctx: Context, name: str, key: str, items: list[dict], fu: Furnisher) -> tuple[Resolved | None, Finding | None]:
    rts = sorted({fu.rooms[it["room_id"]]["room_type"] for it in items})
    rule = next((r for rt in rts if (r := ctx.lookup(key, rt)) is not None), None)
    if rule is None:
        return None, Finding(name, "warn", f"not judged: no {key} applies to a {fu.bt}")
    return rule, None


def _placement_gate(ctx: Context, name: str, rule_name: str, key: str | None,
                    holds: Callable[[Furnisher, dict, float | None], bool], says: str, done_says: str) -> list[Finding]:
    """Shared shape of at_shaft / along_frontage / staff_behind / against_wall."""
    fu = furnisher(ctx)
    if fu is None:
        return needs(name)
    items = _ruled(fu, ctx.doc, rule_name)
    if not items:
        return [Finding(name, "info", f"the type pack asks for no {rule_name.replace('_', ' ')} items here", applies=False)]
    rule, missing = (None, None)
    if key is not None:
        rule, missing = _rule_lookup(ctx, name, key, items, fu)
        if missing:
            return [missing]
    limit = rule.value if rule else None

    def check(doc):
        bad = [it["id"] for it in _ruled(fu, doc, rule_name) if not holds(fu, it, limit)]
        if bad:
            rooms = ", ".join(rooms_of(doc, bad))
            return bad, f"{rooms}: {says}: " + clip((f"{i} ({by_id(doc)[i]['block']})" for i in bad), sep=", ")
        return [], f"{len(items)} {done_says}"

    def judge(ok, what, refs):
        if rule is not None:
            return ctx.judge(name, ok, what, rule, refs)
        return block_verdict(name, ok, what, [it["block"] for it in items], fu, refs)

    return drive(ctx, name, check, judge,
                 lambda doc, bad: move_each(fu, doc, bad, lambda d: check(d)[0], ok=lambda m: holds(fu, m, limit),
                                            swap=False))


@gate("interior")
def at_shaft(ctx: Context):
    """Items the type pack lists under interior.at_shaft (wet fixtures in a condo) stand with their back on a wall,
    within layout.wet_fixture.shaft_distance.max of a shaft. Fix: move the item to a wall nearer a shaft."""
    def holds(fu, it, limit):
        if not fu.shafts:
            return True
        return _back_on_wall(fu, it) and footprint(it).distance(unary_union(fu.shafts)) <= limit + g.EPS
    return _placement_gate(ctx, "at_shaft", "at_shaft", "layout.wet_fixture.shaft_distance.max", holds,
                           "not on a wall by a shaft", "fixtures on walls by the shafts")


@gate("interior")
def along_frontage(ctx: Context):
    """Items the type pack lists under interior.along_frontage (shop displays) stand with their long side along
    the road-facing wall, within layout.frontage.max_distance of it. Fix: move the item to the shop front."""
    def holds(fu, it, limit):
        if not fu.frontage:
            return False
        fr = unary_union(fu.frontage)
        long_dir = front_dir(it["rotation_deg"] + (90 if it["w"] >= it["d"] else 0))
        # the road walls' own directions (a side wall touches the front at the corner: it does not count)
        along = any(abs(long_dir[0] * u[0] + long_dir[1] * u[1]) > 0.99 for u in fu.frontage_dirs)
        return along and footprint(it).distance(fr) <= limit + g.EPS
    return _placement_gate(ctx, "along_frontage", "along_frontage", "layout.frontage.max_distance", holds,
                           "not along the shop front", "displays along the shop front")


@gate("interior")
def staff_behind(ctx: Context):
    """Items the type pack lists under interior.staff_behind (a shop counter) keep their back clearance (the staff
    space) on the floor and free of other items, and face their room's way in. Fix: move or turn the counter."""
    def holds(fu, it, _limit):
        spec = fu.spec(it["block"])
        back = spec["clearance"]["back"] if spec else 0.0
        if back <= 0:
            return False
        staff = clear_zone(it["insert"], it["w"], it["d"], it["rotation_deg"],
                           {"front": 0.0, "back": back, "left": 0.0, "right": 0.0}).difference(footprint(it))
        fit = fu.empty_fit(it["room_id"])
        if not fit.floor.contains(staff):
            return False
        others = [o for o in ctx.doc["items"] if o["id"] != it["id"]]
        if any(staff.intersection(footprint(o)).area > 1e-6 for o in others):
            return False
        v = fu.way_in(fit, it["insert"])
        f = front_dir(it["rotation_deg"])
        return v is None or f[0] * v[0] + f[1] * v[1] > 0
    return _placement_gate(ctx, "staff_behind", "staff_behind", None, holds,
                           "no free staff space behind, or not facing the way in", "counters with staff space behind")


@gate("interior")
def against_wall(ctx: Context):
    """Items the type pack lists under interior.against_wall (shelving in a store) stand with their back on a wall.
    Fix: move the item to a wall."""
    return _placement_gate(ctx, "against_wall", "against_wall", None, lambda fu, it, _l: _back_on_wall(fu, it),
                           "not against a wall", "items against walls")


# --------------------------------------------------------------------------- walking paths


def _spaces(fu: Furnisher) -> list[list[str]]:
    """Rooms joined by open edges (virtual walls) form one space to walk through."""
    seen, out = set(), []
    for rid in fu.rooms:
        if rid in seen:
            continue
        todo, group = [rid], []
        while todo:
            r = todo.pop()
            if r in seen or r not in fu.rooms:
                continue
            seen.add(r)
            group.append(r)
            todo += open_neighbours(fu.plan, r)
        out.append(group)
    return out


def path_rule(ctx: Context, fu: Furnisher, rooms: list[str]) -> Resolved | None:
    """The widest walking-path rule that applies to any room of the space (ergonomics.path.min_clear_width.*)."""
    r = ctx.resolver()
    if r is None:
        return None
    found = []
    for rid in rooms:
        rt = fu.rooms[rid]["room_type"]
        found += [x for x in r.applicable(fu.bt, [rt], category="ergonomics") if x.key.startswith("ergonomics.path.min_clear_width")]
    return max(found, key=lambda x: x.value) if found else None


def walk_problems(fu: Furnisher, doc: dict, rooms: list[str], width: float) -> tuple[list[str], list[str]]:
    """(problems, notes): doors of the space not joined by a path `width` wide, and items whose use side
    the path does not reach (block reach: false excepted)."""
    floor = unary_union([fu.net(r) for r in rooms])
    items = [it for it in doc["items"] if it["room_id"] in rooms]
    solid = unary_union([footprint(it) for it in items] + list(fu.fixed)) if items or fu.fixed else None
    free = floor.difference(solid) if solid is not None else floor
    half = width / 2 - 0.001
    walk = free.buffer(-half).buffer(half)
    doors = []
    walls = {w["id"]: w for w in fu.plan["walls"]}
    for d in fu.plan["doors"]:
        w = walls[d["wall_id"]]
        for side in (w["left"], w["right"]):
            if side in rooms:
                doors.append((d["id"], g.door_approach(d, w, side).intersection(free)))
    if not doors:
        return [], []
    walk = unary_union([walk, *[z for _, z in doors]])
    parts = list(walk.geoms) if walk.geom_type == "MultiPolygon" else [walk]
    where = {}
    for did, z in doors:
        hit = [i for i, p in enumerate(parts) if p.intersection(z).area > 1e-6]
        where[did] = hit[0] if hit else -1
    counts = {}
    for i in where.values():
        counts[i] = counts.get(i, 0) + 1
    main = max(counts, key=counts.get)
    problems, notes = [], []
    cut = sorted(d for d, i in where.items() if i != main)
    if cut:
        problems += cut
        notes.append(f"no path from {', '.join(cut)} to the other doors of {'/'.join(rooms)}")
    if main < 0:
        return problems, notes
    reach = parts[main].buffer(0.01)
    for it in items:
        spec = fu.blocks.get(it["block"], (None, {}))[1]
        if spec.get("reach") is False:
            continue
        z = use_zone(it["insert"], it["w"], it["d"], it["rotation_deg"],
                     spec.get("clearance", NO_CLEARANCE), width / 2)
        if z.intersection(reach).area <= 1e-6:
            problems.append(it["id"])
            notes.append(f"{it['id']} ({it['block']}) cannot be reached")
    return problems, notes


@gate("interior")
def walking_paths(ctx: Context):
    """In each room (with the rooms open to it), a path of the packs' clear width (ergonomics.path.min_clear_width)
    joins every door, and reaches the use side of every item that needs reaching. Fix: move the items that block
    the path, one at a time, while the path gets better."""
    fu = furnisher(ctx)
    if fu is None:
        return needs("walking_paths")
    spaces = [s for s in _spaces(fu) if any(it["room_id"] in s for it in ctx.doc["items"])]
    if not spaces:
        return [Finding("walking_paths", "info", "nothing placed", applies=False)]
    out = []
    for rooms in spaces:
        rule = path_rule(ctx, fu, rooms)
        if rule is None:
            out.append(Finding("walking_paths", "warn", f"not judged in {'/'.join(rooms)}: no ergonomics.path.min_clear_width applies"))
            continue
        ctx.use(rule)
        label = "/".join(rooms)

        def check(doc, rooms=rooms, rule=rule, label=label):
            bad, notes = walk_problems(fu, doc, rooms, rule.value)
            if bad:
                return bad, f"{label}: " + clip(notes)
            return [], f"{label}: doors joined and items reached by a {rule.value:g} m path"

        def fixer(doc, bad, rooms=rooms, rule=rule):
            return open_path(fu, doc, rooms, rule.value)

        out += drive(ctx, "walking_paths", check, lambda ok, what, refs, rule=rule: ctx.judge("walking_paths", ok, what, rule, refs),
                     fixer, refs_of=lambda doc, bad, rooms=rooms: sorted(rooms))
    return _merge_passes(out)


def open_path(fu: Furnisher, doc: dict, rooms: list[str], width: float) -> str:
    """Re-furnish the rooms of a space, one at a time, with the layout (of those the placer can make with every
    required item) that leaves the fewest path problems; keep a room's new layout only if it is better."""
    wanted = _wanted(fu)
    cut = [p for p in walk_problems(fu, dict(doc, items=[]), rooms, width)[0] if p.startswith("D-")]
    if cut:
        raise Refused(f"even with no furniture, {', '.join(cut)} join the other doors only through an opening "
                      f"narrower than {width:g} m: a plan change (a wider opening or another door), not furniture")
    done = []
    for rid in sorted(rooms, key=lambda r: -sum(1 for it in doc["items"] if it["room_id"] == r)):
        mine = [it for it in doc["items"] if it["room_id"] == rid]
        if not mine or rid not in wanted:
            continue
        others = [it for it in doc["items"] if it["room_id"] != rid]
        now = len(walk_problems(fu, doc, rooms, width)[0])
        if not now:
            break
        want = [b for b, n in wanted[rid].items() for _ in range(n)]
        best = None
        for layout in fu.layouts(fu.rooms[rid], want, fu.near_items(rid, others)):
            trial = dict(doc, items=others + layout)
            n = len(walk_problems(fu, trial, rooms, width)[0])
            if n < now and (best is None or n < best[0]):
                best = (n, layout)
                if n == 0:
                    break
        if best is None:
            continue
        ids = iter(sorted(it["id"] for it in mine))
        top = max([int(it["id"][2:]) for it in doc["items"] if it["id"][2:].isdigit()] or [0])
        for it in best[1]:
            nid = next(ids, None)
            if nid is None:
                top += 1
                nid = f"F-{top:03d}"
            it["id"] = nid
        doc["items"] = others + best[1]
        done.append(f"laid {rid} out again")
    if not done:
        raise Refused("no layout of these rooms with every required item opens the path")
    return "; ".join(done)


def _merge_passes(found: list[Finding]) -> list[Finding]:
    """One line for the spaces that hold (the report stays short); the others as they are."""
    good = [f for f in found if f.outcome in ("pass",) or (f.outcome == "warn" and f.would == "pass")]
    rest = [f for f in found if f not in good]
    if len(good) > 1:
        f0 = good[0]
        rule_txt = f0.message.split(" — ", 1)[1] if " — " in f0.message else ""
        msg = f"{len(good)} spaces: doors joined and items reached" + (f" — {rule_txt}" if rule_txt else "")
        good = [Finding(f0.gate, f0.outcome, msg, would=f0.would)]
    return good + rest
