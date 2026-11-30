"""Stage 0 helpers: room sizes, furniture minimums and required blocks from the packs."""

from __future__ import annotations

import math

from .geometry import mm
from .packs import Pack, PackError, Resolved, Resolver


def area_band(type_pack: Pack, room_type: str, *, occupants: float, vehicles: int,
              ratio_targets: dict[str, float] | None = None) -> dict:
    """{target, min, max} net m2 for one room of this type (see type-pack area_rule)."""
    a = type_pack.data["areas"][room_type]
    basis = a["basis"]
    if basis == "ratio":
        of = a["of"]
        if not ratio_targets or of not in ratio_targets:
            raise PackError(f"areas.{room_type} is a ratio of {of}, which is not in the programme")
        raw = a["value"] * ratio_targets[of]
    else:
        raw = a["value"] * {"per_room": 1, "per_occupant": occupants, "per_vehicle": vehicles}[basis]
    lo = a["min_m2"]
    if basis == "per_vehicle":
        lo = max(lo, a["min_m2_per_vehicle"] * vehicles)
    if lo > a["max_m2"]:
        raise PackError(f"areas.{room_type}: minimum {lo:g} m2 for {vehicles} vehicle(s) exceeds max_m2 "
                        f"{a['max_m2']:g} in {type_pack.origin_of('areas', room_type)}; raise max_m2 or reduce the count")
    return {"target": mm(min(max(raw, lo), a["max_m2"])), "min": mm(lo), "max": a["max_m2"]}


def per_vehicle(type_pack: Pack, room_type: str) -> bool:
    a = (type_pack.data.get("areas") or {}).get(room_type)
    return bool(a) and a["basis"] == "per_vehicle"


def min_dim_rule(resolver: Resolver, building_type: str, room_type: str, side: str) -> Resolved | None:
    """The one furniture_minimums.*.<side> rule that applies to this room type (None if there is none)."""
    hits = [x for x in resolver.applicable(building_type, [room_type], category="furniture_minimums")
            if x.key.endswith("." + side)]
    if len(hits) > 1:
        raise PackError(f"more than one furniture_minimums.*.{side} rule for {room_type}: {[h.key for h in hits]}")
    return hits[0] if hits else None


def min_dims(resolver: Resolver, type_pack: Pack, building_type: str, room_type: str, *, vehicles: int) -> dict:
    """Net clear dimensions. For per-vehicle rooms the short side is one bay, multiplied by the bays (side by side)."""
    s = min_dim_rule(resolver, building_type, room_type, "short_side")
    l = min_dim_rule(resolver, building_type, room_type, "long_side")
    short = s.value if s else 0.0
    if per_vehicle(type_pack, room_type):
        short *= vehicles
    return {"short_side": mm(short), "long_side": mm(l.value if l else 0.0)}


def required_blocks(type_pack: Pack, room_type: str, *, vehicles: int) -> dict[str, int]:
    f = (type_pack.data.get("furnishing") or {}).get(room_type)
    req = dict(f["required"]) if f else {}
    if per_vehicle(type_pack, room_type):
        req = {k: v * vehicles for k, v in req.items()}
    return req


# --------------------------------------------------------------------------- stage 0: brief -> programme

UNITS = {"length": "m", "area": "m2", "angle": "deg"}
FIXTURES = ("wc", "basin", "shower")


class BriefError(Exception):
    """The brief asks for something the packs cannot provide."""


def _room_ids(entry: dict) -> list[str]:
    n = entry["count"]
    if entry.get("ids"):
        if len(entry["ids"]) != n:
            raise BriefError(f"{entry['room_type']}: {len(entry['ids'])} ids for count {n}")
        return list(entry["ids"])
    base = "R-" + entry["room_type"].replace("_", "-")
    return [base] if n == 1 else [f"{base}-{i}" for i in range(1, n + 1)]


def _names(entry: dict, label: str) -> list[str]:
    n = entry["count"]
    if entry.get("names"):
        if len(entry["names"]) != n:
            raise BriefError(f"{entry['room_type']}: {len(entry['names'])} names for count {n}")
        return list(entry["names"])
    return [label] if n == 1 else [f"{label} {i}" for i in range(1, n + 1)]


def _type_prov(pack: Pack, *path: str, note: str | None = None) -> dict:
    leaf = pack.data
    for part in path:
        leaf = leaf[part]
    p = {"key": ".".join(path), "pack": pack.origin_of(*path), "status": leaf["status"],
         "fallback": pack.is_inherited(*path)}
    return {**p, "note": note} if note else p


def _pairs(type_pairs, rooms: list[dict]) -> list[list[str]]:
    by_type: dict[str, list[str]] = {}
    for r in rooms:
        by_type.setdefault(r["room_type"], []).append(r["id"])
    out = []
    for a, b in type_pairs:
        for x in by_type.get(a, []):
            for y in by_type.get(b, []):
                if x != y and [y, x] not in out and [x, y] not in out:
                    out.append([x, y])
    return out


# ----------------------------------------------------------------- shared by stage 0 and its gates


def tolerance(res: Resolver, bt: str) -> Resolved:
    """How far a programme may be from a stated area (percent)."""
    rule = res.lookup("layout.area_total.tolerance", bt)
    if rule is None:
        raise BriefError("no layout.area_total.tolerance rule in the packs")
    return rule


def enclosed_rooms(prog: dict, tp: Pack) -> list[dict]:
    """Rooms counted in the totals (carports, terraces and balconies are not). Unknown types count."""
    spec = tp.data["room_types"]
    return [r for r in prog["rooms"] if spec.get(r["room_type"], {"enclosed": True})["enclosed"]]


def totals(prog: dict, tp: Pack) -> dict:
    net = mm(sum(r["area_net_m2"]["target"] for r in enclosed_rooms(prog, tp)))
    return {"net_m2": net, "net_with_circulation_m2": mm(net * (1 + prog["circulation"]["allowance_pct"] / 100))}


def stated_net(prog: dict) -> tuple[float, float] | None:
    """The stated total as a net range (None if nothing was stated)."""
    a = prog.get("area_stated")
    if not a:
        return None
    k = 1 + prog["circulation"]["allowance_pct"] / 100 if a["basis"] == "net_with_circulation" else 1
    return a["min_m2"] / k, a["max_m2"] / k


def within(value: float, lo: float, hi: float, tol_pct: float) -> bool:
    return lo * (1 - tol_pct / 100) - 1e-6 <= value <= hi * (1 + tol_pct / 100) + 1e-6


def _limits(r: dict) -> tuple[float, float]:
    """Smallest and largest target of a room: the pack range, and never less floor than its furniture needs."""
    band, d = r["area_net_m2"], r["min_dims"]
    return min(band["target"], max(band["min"], d["short_side"] * d["long_side"])), max(band["target"], band["max"])


def fit_to_stated(prog: dict, tp: Pack, tol_pct: float) -> list[str]:
    """Scale room targets inside their ranges towards the stated total. Returns the ids changed.

    Nothing moves while the total is within tolerance, and rooms whose own area was stated never move.
    Stops at the ranges: a total they cannot reach stays a miss for the gate to report.
    """
    span = stated_net(prog)
    if span is None:
        return []
    rooms = enclosed_rooms(prog, tp)
    total = sum(r["area_net_m2"]["target"] for r in rooms)
    if within(total, *span, tol_pct):
        return []
    free = [r for r in rooms if "area_stated_m2" not in r]
    up = total < span[0]
    need = span[0] - total if up else total - span[1]
    slack = {r["id"]: _limits(r)[1] - r["area_net_m2"]["target"] if up else r["area_net_m2"]["target"] - _limits(r)[0]
             for r in free}
    room_for = sum(slack.values())
    t = min(1.0, need / room_for) if room_for > 0 else 0.0
    changed = []
    for r in free:
        step = mm(slack[r["id"]] * t)
        if step > 0:
            r["area_net_m2"]["target"] = mm(r["area_net_m2"]["target"] + (step if up else -step))
            changed.append(r["id"])
    return changed


def scaled_note(prog: dict, ids: list[str]) -> dict:
    a = prog["area_stated"]
    size = f"{a['min_m2']:g}" if a["min_m2"] == a["max_m2"] else f"{a['min_m2']:g}-{a['max_m2']:g}"
    return {"text": f"Room targets scaled inside their ranges towards the stated {size} m2 ({a['basis']}): {', '.join(ids)}.",
            "source": f"area_stated ({a['source']})", "refs": ["area_fit"]}


def implied_assumptions(prog: dict, tp: Pack) -> list[dict]:
    """Everything in this programme that nobody told us, as assumptions: {refs, text, source[, value]}.

    The first ref is the key: the assumption is listed when some assumption in the file carries it.
    """
    out = []

    def need(ref, text, source, value=None):
        out.append({"text": text, "source": source, "refs": ref if isinstance(ref, list) else [ref],
                    **({} if value is None else {"value": value})})

    for r in prog["rooms"]:
        if r["requested_by"] != "brief":
            why = f"{tp.ref} requires one and the brief did not mention it" if r["requested_by"] == "type_pack" else "added by judgement"
            need(r["id"], f"Added a {r['name'].lower()}: {why}.", f"{tp.ref} programme.required")
        asked, band = r.get("area_stated_m2"), r["area_net_m2"]
        if asked is not None and asked != band["target"]:
            need(r["id"] + ".area", f"{r['id']}: the brief asks {asked:g} m2; using {band['target']:g} "
                 f"(range {band['min']:g}-{band['max']:g}).", f"{tp.ref} areas")
        if not r["min_dims"]["short_side"]:
            need(r["id"] + ".min_dims", f"{r['id']}: no furniture-driven minimum in the packs; none is applied.", "packs")
    load = prog["occupant_load"]
    if load["method"] == "bedroom_capacity":
        need("occupant_load", f"Occupancy {load['value']} persons. {prog['capacity']['basis']}.",
             f"{tp.origin_of('capacity')} capacity", load["value"])
    elif load["method"] != "brief":
        keys = ", ".join(p["key"] for p in load["provenance"])
        need("occupant_load", f"Occupant load {load['value']} persons by {load['method']} ({keys}): only room types "
             "the rule covers are counted, on net area.", "code pack", load["value"])
    if any(p["status"] == "assumption" for p in prog["egress"]["provenance"]):
        need("egress.exits_min", f"{prog['egress']['exits_min']} exit(s) assumed: {prog['packs']['code']['id']} has no "
             f"exit-count rule for a {prog['building_type']}.", "assumption")
    if any(p["status"] in ("unverified", "assumption") for p in prog["circulation"]["provenance"]):
        need("circulation", f"Circulation allowance {prog['circulation']['allowance_pct']:g} % is an unverified value.",
             prog["circulation"]["provenance"][0]["pack"], prog["circulation"]["allowance_pct"])
    if (prog.get("area_stated") or {}).get("source") == "site":
        need("area_stated", "Total taken from the unit's fixed envelope less columns and shafts; partitions inside the "
             "unit are covered by the circulation allowance. The balcony is not counted.", "site.json")
    rules = tp.data["areas"]
    loose = sorted({r["room_type"] for r in prog["rooms"] if rules.get(r["room_type"], {}).get("status") == "unverified"})
    if loose:
        need("areas", f"Area targets for {', '.join(loose)} are unverified starter values from the type pack.", tp.ref)
    return out


def missing_assumptions(prog: dict, tp: Pack) -> list[dict]:
    have = {x for a in prog["assumptions"] for x in a.get("refs", [])}
    return [a for a in implied_assumptions(prog, tp) if a["refs"][0] not in have]


def add_assumptions(prog: dict, items: list[dict]) -> None:
    used = [int(a["id"][2:]) for a in prog["assumptions"]]
    for n, a in enumerate(items, max(used, default=0) + 1):
        prog["assumptions"].append({"id": f"A-{n:02d}", "status": "to_confirm", **a})


def sanitary_needs(res: Resolver, bt: str, load: int) -> list[tuple[str, int, Resolved]]:
    """(fixture, minimum count, rule) from the code pack: fixed minimums and persons-per-fixture ratios."""
    out = []
    for rule in res.applicable(bt, category="sanitary"):
        last = rule.key.rsplit(".", 1)[-1]
        if last.endswith("_min") and last.removesuffix("_min") in FIXTURES:
            out.append((last.removesuffix("_min"), int(rule.value), rule))
        elif rule.unit == "persons_per_fixture" and last.removeprefix("persons_per_") in FIXTURES:
            out.append((last.removeprefix("persons_per_"), math.ceil(load / rule.value - 1e-9), rule))
    return out


def count_fixtures(rooms: list[dict], blocks: dict) -> dict[str, int]:
    have = {f: 0 for f in FIXTURES}
    for r in rooms:
        for blk, n in r["required_blocks"].items():
            f = blocks.get(blk, (None, {}))[1].get("fixture")
            if f:
                have[f] += n
    return have


def area_factor_load(res: Resolver, bt: str, rooms: list[dict]) -> tuple[int, list[Resolved]]:
    """Occupant load from the code pack's area factors, room by room (0 if it has none for this building)."""
    keys = [x.key for x in res.applicable(bt, category="egress") if x.key.startswith("egress.occupant_load_factor.")]
    total, used = 0, []
    for key in keys:
        for r in rooms:
            rule = res.lookup(key, bt, r["room_type"])
            if rule:
                total += math.ceil(r["area_net_m2"]["target"] / rule.value - 1e-9)
                if rule not in used:
                    used.append(rule)
    return total, used


def unit_area(site: dict) -> float:
    """Clear floor of a fixed unit: boundary less columns and shafts."""
    from shapely.ops import unary_union
    from .geometry import polygon
    u = site["unit"]
    return mm(polygon(site["boundary"]).difference(unary_union([polygon(p) for p in u["columns"] + u["shafts"]])).area)


def room_entry(tp: Pack, res: Resolver, bt: str, *, rid: str, rt: str, name: str, requested_by: str, band: dict,
               vehicles: int, zone: str) -> dict:
    s_rule = min_dim_rule(res, bt, rt, "short_side")
    l_rule = min_dim_rule(res, bt, rt, "long_side")
    prov = [_type_prov(tp, "areas", rt)]
    if s_rule:
        note = f"x {vehicles} bays" if per_vehicle(tp, rt) else None
        prov.append({**s_rule.provenance(), **({"note": note} if note else {})})
    if l_rule:
        prov.append(l_rule.provenance())
    return {"id": rid, "room_type": rt, "name": name, "zone": zone, "requested_by": requested_by, "area_net_m2": band,
            "min_dims": min_dims(res, tp, bt, rt, vehicles=vehicles),
            "required_blocks": required_blocks(tp, rt, vehicles=vehicles), "provenance": prov}


def links(tp: Pack, rooms: list[dict]) -> tuple[dict, list[dict]]:
    """Adjacency pairs and separate routes of these rooms, from the type pack."""
    adj, rts = tp.data["adjacency"], tp.data["routes"]
    adjacency = {k: _pairs(adj.get(k, []), rooms) for k in ("must_touch", "never_touch", "prefer_near", "open_plan")}
    separate = []
    for name in rts["separate"]:
        reach = rts["reach"].get(name, [])
        separate.append({"name": name, "entry": rts["entry"][name],
                         "reaches": [r["id"] for r in rooms if "*" in reach or r["room_type"] in reach]})
    return adjacency, separate


def add_required_room(prog: dict, tp: Pack, res: Resolver, blocks: dict, rt: str) -> str:
    """Put a missing required room into an existing programme. Hand edits to the other rooms and links are kept."""
    bt, vehicles = prog["building_type"], prog["capacity"].get("vehicles", 0)
    first: dict[str, float] = {}
    for r in prog["rooms"]:
        first.setdefault(r["room_type"], r["area_net_m2"]["target"])
    band = area_band(tp, rt, occupants=prog["capacity"]["occupants"], vehicles=vehicles, ratio_targets=first)
    zone = next(z for z, lst in tp.data["zones"].items() if rt in lst)
    rid, taken = "R-" + rt.replace("_", "-"), {r["id"] for r in prog["rooms"]}
    base, n = rid, 2
    while rid in taken:
        rid, n = f"{base}-{n}", n + 1
    prog["rooms"].append(room_entry(tp, res, bt, rid=rid, rt=rt, name=tp.data["room_types"][rt]["label"],
                                    requested_by="type_pack", band=band, vehicles=vehicles, zone=zone))
    adjacency, separate = links(tp, prog["rooms"])
    for k, pairs in adjacency.items():
        prog["adjacency"][k] += [p for p in pairs if rid in p and p not in prog["adjacency"][k]]
    for new in separate:
        for old in prog["routes"]["separate"]:
            if old["name"] == new["name"] and rid in new["reaches"] and rid not in old["reaches"]:
                old["reaches"].append(rid)
    prog["sanitary"].update(count_fixtures(prog["rooms"], blocks))
    return rid


def build_programme(brief: dict, dirs=None, site: dict | None = None, refs: dict | None = None) -> tuple[dict, list[str]]:
    """programme.json (checkpoint draft) from a brief. Returns (programme, notes for the report).

    With a unit site the total area is the unit's fixed envelope; a lot only adds site checks.
    """
    from .packs import load_blocks, load_pack
    from . import SCHEMA_VERSION

    bt = brief["building_type"]
    tp = load_pack("type", brief["packs"]["type"], dirs)
    code = load_pack("code", brief["packs"]["code"], dirs)
    bench = load_pack("benchmark", brief["packs"]["benchmark"], dirs)
    if tp.data.get("abstract"):
        raise BriefError(f"type pack {tp.ref} is abstract; use a pack that extends it")
    if bt not in tp.data["building_types"]:
        raise BriefError(f"type pack {tp.ref} is for {tp.data['building_types']}, not {bt}")
    res = Resolver(code, bench, tp)
    blocks = load_blocks(tp.data["blocks"], dirs)
    rt_specs = tp.data["room_types"]
    allowed = set(tp.data["programme"]["required"]) | set(tp.data["programme"]["optional"])
    zone_of = {rt: z for z, lst in tp.data["zones"].items() for rt in lst}
    vehicles = brief["capacity"]["vehicles"]
    notes: list[str] = []
    assumptions: list[dict] = []

    def assume(text, source, status="to_confirm", value=None):
        a = {"id": f"A-{len(assumptions) + 1:02d}", "text": text, "source": source, "status": status}
        if value is not None:
            a["value"] = value
        assumptions.append(a)

    # rooms asked for, then required rooms the brief left out
    wanted = [dict(e, requested_by="brief") for e in brief["rooms"]]
    for e in wanted:
        if e["room_type"] not in allowed:
            raise BriefError(f"room type {e['room_type']!r} is not in {tp.ref} (required or optional rooms)")
    asked = {e["room_type"] for e in wanted}
    for rt in tp.data["programme"]["required"]:
        if rt not in asked:
            wanted.append({"room_type": rt, "count": 1, "requested_by": "type_pack"})
    for rt in tp.data["programme"]["required"]:
        if rt in (brief.get("excluded") or []):
            raise BriefError(f"{rt} is excluded by the brief but required by {tp.ref}")

    # capacity
    cap = tp.data.get("capacity") or {}
    beds = [(rt, e["count"]) for e in wanted for rt in [e["room_type"]] if rt in cap]
    if brief["capacity"]["occupants"]:
        occupants, method = brief["capacity"]["occupants"], "brief"
        cap_prov = [{"key": "brief.occupants", "pack": "brief", "status": "user"}]
        basis = f"{occupants} persons from the brief"
    elif beds:
        total = sum(cap[rt]["value"] * n for rt, n in beds)
        occupants, method = int(math.ceil(total - 1e-9)), "bedroom_capacity"
        cap_prov = [_type_prov(tp, "capacity", rt) for rt in dict.fromkeys(rt for rt, _ in beds)]
        parts = " + ".join(f"{n} x {cap[rt]['value']:g}" if n > 1 else f"{cap[rt]['value']:g}" for rt, n in beds)
        basis = f"Bedroom capacity {parts} = {total:g} persons"
    elif cap:
        raise BriefError("no occupant count: give capacity.occupants in the brief (no bedroom in the programme to count from)")
    else:    # no bedrooms to count: the load comes from the code pack's area factors, once the areas are known
        occupants, method, cap_prov, basis = None, "area_factor", [], ""
        per_head = [e["room_type"] for e in wanted if (tp.data["areas"].get(e["room_type"]) or {}).get("basis") == "per_occupant"]
        if per_head:
            raise BriefError(f"no occupant count: {', '.join(per_head)} is sized per occupant; give capacity.occupants in the brief")

    # rooms
    rooms: list[dict] = []
    targets: dict[str, float] = {}
    pending_ratio = []
    for e in wanted:
        rt = e["room_type"]
        if rt not in (tp.data.get("areas") or {}):
            raise BriefError(f"{tp.ref} has no area rule for {rt}")
        label = rt_specs[rt]["label"]
        for rid, name in zip(_room_ids(e), _names(e, label)):
            rooms.append({"id": rid, "room_type": rt, "name": name, "requested_by": e["requested_by"],
                          "_area": e.get("area_m2")})
    for r in rooms:
        if tp.data["areas"][r["room_type"]]["basis"] == "ratio":
            pending_ratio.append(r)
            continue
        r["area_net_m2"] = area_band(tp, r["room_type"], occupants=occupants, vehicles=vehicles)
        targets.setdefault(r["room_type"], r["area_net_m2"]["target"])
    for r in pending_ratio:
        r["area_net_m2"] = area_band(tp, r["room_type"], occupants=occupants, vehicles=vehicles, ratio_targets=targets)
    ids = [r["id"] for r in rooms]
    if len(set(ids)) != len(ids):
        raise BriefError(f"duplicate room ids: {sorted({i for i in ids if ids.count(i) > 1})}")

    tol = tolerance(res, bt)
    out_rooms = []
    for r in rooms:
        rt = r["room_type"]
        band = r["area_net_m2"]
        if r["_area"] is not None:
            band = {**band, "target": mm(min(max(r["_area"], band["min"]), band["max"]))}
            if band["target"] != r["_area"]:
                notes.append(f"{r['id']}: brief asks {r['_area']:g} m2, outside the pack range; using {band['target']:g}")
        if rt not in zone_of:
            raise BriefError(f"{tp.ref} puts {rt} in no zone")
        room = room_entry(tp, res, bt, rid=r["id"], rt=rt, name=r["name"], requested_by=r["requested_by"], band=band,
                          vehicles=vehicles, zone=zone_of[rt])
        if r["_area"] is not None:
            room["area_stated_m2"] = r["_area"]
        out_rooms.append(room)

    # adjacency and routes, by room type -> room ids
    adjacency, separate = links(tp, out_rooms)
    rts = tp.data["routes"]

    # stated total: the unit's fixed envelope, else the brief
    stated = None
    if brief.get("area"):
        stated = {**brief["area"], "source": "brief"}
        if stated["min_m2"] > stated["max_m2"]:
            raise BriefError(f"area: min_m2 {stated['min_m2']:g} is more than max_m2 {stated['max_m2']:g}")
    if site and site.get("envelope_type") == "unit":
        floor = unit_area(site)
        if stated and (stated["basis"] != "net_with_circulation"
                       or not within(floor, stated["min_m2"], stated["max_m2"], tol.value)):
            notes.append(f"brief states {stated['min_m2']:g}-{stated['max_m2']:g} m2 ({stated['basis']}); "
                         f"the unit's envelope of {floor:g} m2 is used")
            assume(notes[-1], "site.json")
        stated = {"basis": "net_with_circulation", "min_m2": floor, "max_m2": floor, "source": "site"}

    # circulation
    circ_rules = [x for x in res.applicable(bt, category="layout") if x.key.startswith("layout.circulation_allowance")]
    circ = circ_rules[0] if circ_rules else None
    if circ is None:
        raise BriefError(f"no layout.circulation_allowance.* rule applies to {bt}")
    draft = {"rooms": out_rooms, "circulation": {"allowance_pct": circ.value}, **({"area_stated": stated} if stated else {})}
    scaled = fit_to_stated(draft, tp, tol.value)

    # occupant load: the brief or bedrooms; for other buildings the code pack's area factors as well
    load = occupants
    if not cap:
        n, used = area_factor_load(res, bt, out_rooms)
        if occupants is None and not n:
            raise BriefError(f"no occupant count: give capacity.occupants in the brief ({code.ref} has no occupant load factor for a {bt})")
        if n > (occupants or 0):
            load, method, load_prov = n, "area_factor", [x.provenance() for x in used]
        else:
            load_prov = cap_prov
        if occupants is None:
            occupants, cap_prov, basis = n, load_prov, f"Occupant load factor of {code.ref}: {n} persons"
    else:
        load_prov = cap_prov

    # sanitary: fixtures from required blocks; minimums from the code pack
    fixtures = count_fixtures(out_rooms, blocks)
    req_min, san_prov = {}, []
    for f, n, rule in sanitary_needs(res, bt, load):
        req_min[f] = max(n, req_min.get(f, 0))
        san_prov.append(rule.provenance())
    for f, n in req_min.items():
        if fixtures[f] < n:
            notes.append(f"sanitary: {fixtures[f]} {f} planned, {n} required by {res.code.ref}")

    # egress
    exits = res.lookup("egress.exits_min", bt)
    width = res.lookup("egress.door.min_clear_width.exit", bt) or res.lookup("egress.door.min_clear_width", bt) or res.lookup("ergonomics.door.min_clear_width.room", bt)
    eg_prov = []
    if exits:
        exits_min = int(exits.value)
        eg_prov.append(exits.provenance())
    else:
        exits_min = 1
        eg_prov.append({"key": "egress.exits_min", "pack": "assumption", "status": "assumption"})
    if width is None:
        raise BriefError("no exit or door width rule found in the code pack or benchmark")
    eg_prov.append(width.provenance())

    # assumptions
    for rt in brief.get("excluded") or []:
        assume(f"No {rt_specs.get(rt, {'label': rt})['label'].lower()}.", "brief (not requested)")
    for n in brief.get("notes") or []:
        assume(n["text"], n["source"], n["status"])

    prog = {
        "schema_version": SCHEMA_VERSION, "kind": "programme", "units": UNITS,
        "project": {"name": brief["project"]["name"], "brief": brief["project"]["text"]},
        "building_type": bt, **({"refs": refs} if refs else {}), "storeys": 1,
        "packs": {"type": {"id": tp.id, "version": tp.version}, "code": {"id": code.id, "version": code.version},
                  "benchmark": {"id": bench.id, "version": bench.version}},
        "checkpoint": {"status": "draft", "approved_by": None, "date": None},
        "capacity": {"occupants": occupants, "vehicles": vehicles, "basis": basis,
                     "provenance": cap_prov + ([{"key": "brief.vehicles", "pack": "brief", "status": "user"}] if vehicles else [])},
        "occupant_load": {"value": load, "method": method, "provenance": load_prov},
        **({"area_stated": stated} if stated else {}),
        "rooms": out_rooms,
        "circulation": {"allowance_pct": circ.value, "provenance": [circ.provenance()]},
        "adjacency": adjacency,
        "routes": {"separate": separate, "must_not_cross": [list(p) for p in rts["must_not_cross"]]},
        "sanitary": {**fixtures, "required_min": req_min, "provenance": san_prov},
        "egress": {"exits_min": exits_min, "exit_clear_width_min": width.value, "provenance": eg_prov},
        "totals": {},
        "assumptions": assumptions,
    }
    prog["totals"] = totals(prog, tp)
    add_assumptions(prog, missing_assumptions(prog, tp) + ([scaled_note(prog, scaled)] if scaled else []))
    return prog, notes
