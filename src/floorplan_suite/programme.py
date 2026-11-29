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


def build_programme(brief: dict, dirs=None) -> tuple[dict, list[str]]:
    """programme.json (checkpoint draft) from a brief. Returns (programme, notes for the report)."""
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
            assume(f"Added a {rt_specs[rt]['label'].lower()}: {tp.ref} requires one and the brief did not mention it.",
                   f"{tp.ref} programme.required")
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
        assume(f"Occupancy {occupants} persons from bedroom capacity ({parts}).",
               f"{tp.origin_of('capacity')} capacity", value=occupants)
    else:
        raise BriefError("no occupant count: give capacity.occupants in the brief (the type pack has no bedroom capacity)")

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

    out_rooms = []
    for r in rooms:
        rt = r["room_type"]
        band = r["area_net_m2"]
        if r["_area"] is not None:
            asked_a = r["_area"]
            band = {**band, "target": mm(min(max(asked_a, band["min"]), band["max"]))}
            if band["target"] != asked_a:
                notes.append(f"{r['id']}: brief asks {asked_a:g} m2, outside the pack range; using {band['target']:g}")
        if rt not in zone_of:
            raise BriefError(f"{tp.ref} puts {rt} in no zone")
        s_rule = min_dim_rule(res, bt, rt, "short_side")
        l_rule = min_dim_rule(res, bt, rt, "long_side")
        prov = [_type_prov(tp, "areas", rt)]
        if s_rule:
            note = f"x {vehicles} bays" if per_vehicle(tp, rt) else None
            prov.append({**s_rule.provenance(), **({"note": note} if note else {})})
        else:
            notes.append(f"{r['id']}: no furniture minimum for {rt}; min_dims 0")
        if l_rule:
            prov.append(l_rule.provenance())
        out_rooms.append({"id": r["id"], "room_type": rt, "name": r["name"], "zone": zone_of[rt],
                          "requested_by": r["requested_by"], "area_net_m2": band,
                          "min_dims": min_dims(res, tp, bt, rt, vehicles=vehicles),
                          "required_blocks": required_blocks(tp, rt, vehicles=vehicles), "provenance": prov})

    # adjacency and routes, by room type -> room ids
    adj = tp.data["adjacency"]
    adjacency = {k: _pairs(adj.get(k, []), out_rooms) for k in ("must_touch", "never_touch", "prefer_near", "open_plan")}
    rts = tp.data["routes"]
    separate = []
    for name in rts["separate"]:
        reach = rts["reach"].get(name, [])
        hits = [r["id"] for r in out_rooms if "*" in reach or r["room_type"] in reach]
        separate.append({"name": name, "entry": rts["entry"][name], "reaches": hits})

    # sanitary: fixtures from required blocks; minimums from the code pack
    fixtures = {f: 0 for f in FIXTURES}
    for r in out_rooms:
        for blk, n in r["required_blocks"].items():
            f = blocks.get(blk, (None, {}))[1].get("fixture")
            if f:
                fixtures[f] += n
    req_min, san_prov = {}, []
    for rule in res.applicable(bt, category="sanitary"):
        f = rule.key.rsplit(".", 1)[-1].removesuffix("_min")
        if f in FIXTURES and rule.key.endswith("_min"):
            req_min[f] = int(rule.value)
            san_prov.append(rule.provenance())
    for f, n in req_min.items():
        if fixtures[f] < n:
            notes.append(f"sanitary: {fixtures[f]} {f} planned, {n} required by {res.code.ref}")

    # egress
    exits = res.lookup("egress.exits_min", bt)
    width = res.lookup("egress.door.min_clear_width.exit", bt) or res.lookup("ergonomics.door.min_clear_width.room", bt)
    eg_prov = []
    if exits:
        exits_min = int(exits.value)
        eg_prov.append(exits.provenance())
    else:
        exits_min = 1
        eg_prov.append({"key": "egress.exits_min", "pack": "assumption", "status": "assumption"})
        assume(f"One exit assumed: {res.code.ref} has no exit-count rule for a {bt}.", "assumption")
    if width is None:
        raise BriefError("no exit or door width rule found in the code pack or benchmark")
    eg_prov.append(width.provenance())

    # circulation
    circ_rules = [x for x in res.applicable(bt, category="layout") if x.key.startswith("layout.circulation_allowance")]
    circ = circ_rules[0] if circ_rules else None
    if circ is None:
        raise BriefError(f"no layout.circulation_allowance.* rule applies to {bt}")

    # assumptions
    for rt in brief.get("excluded") or []:
        assume(f"No {rt_specs.get(rt, {'label': rt})['label'].lower()}.", "brief (not requested)")
    unverified = sorted({r["room_type"] for r in out_rooms if tp.data["areas"][r["room_type"]]["status"] == "unverified"})
    if unverified:
        assume(f"Area targets for {', '.join(unverified)} are unverified starter values from the type pack.",
               f"{tp.ref}")
    for n in brief.get("notes") or []:
        assume(n["text"], n["source"], n["status"])

    net = mm(sum(r["area_net_m2"]["target"] for r in out_rooms if rt_specs[r["room_type"]]["enclosed"]))
    prog = {
        "schema_version": SCHEMA_VERSION, "kind": "programme", "units": UNITS,
        "project": {"name": brief["project"]["name"], "brief": brief["project"]["text"]},
        "building_type": bt, "storeys": 1,
        "packs": {"type": {"id": tp.id, "version": tp.version}, "code": {"id": code.id, "version": code.version},
                  "benchmark": {"id": bench.id, "version": bench.version}},
        "checkpoint": {"status": "draft", "approved_by": None, "date": None},
        "capacity": {"occupants": occupants, "vehicles": vehicles, "basis": basis,
                     "provenance": cap_prov + ([{"key": "brief.vehicles", "pack": "brief", "status": "user"}] if vehicles else [])},
        "occupant_load": {"value": occupants, "method": method, "provenance": cap_prov},
        "rooms": out_rooms,
        "circulation": {"allowance_pct": circ.value, "provenance": [circ.provenance()]},
        "adjacency": adjacency,
        "routes": {"separate": separate, "must_not_cross": [list(p) for p in rts["must_not_cross"]]},
        "sanitary": {**fixtures, "required_min": req_min, "provenance": san_prov},
        "egress": {"exits_min": exits_min, "exit_clear_width_min": width.value, "provenance": eg_prov},
        "totals": {"net_m2": net, "net_with_circulation_m2": mm(net * (1 + circ.value / 100))},
        "assumptions": assumptions,
    }
    return prog, notes
