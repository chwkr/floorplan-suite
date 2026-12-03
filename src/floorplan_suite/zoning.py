"""Stage 1: programme.json + site.json -> zoning.json.

The agent chooses the archetype and the relative placement (which side the private wing
takes); this module solves exact zone polygons on the planning module.

Archetypes: ``linear`` (here), ``unit_facade`` (unit_facade.py) and ``front_back`` (front_back.py), each on a
rectangular, axis-aligned envelope. The type pack says which a building uses.

    linear (local frame: u along the road frontage, v from the road into the lot)

        v ^
          |  private | corr | service      private wing (A): bedrooms stacked front to back, the
          |  rooms   | idor | rooms        master at the back; a shared bathroom nests in a
          |          |      | (kitchen,    bedroom's corridor-side corner, an en-suite in its
          |          |      |  laundry)    bedroom's outer corner, each leaving the bedroom a
          |          |      |              rectangle that meets its own min_dims
          |          |      |              corridor (C): from the living room to the master door
          |  carport |  living + dining    public/service wing (B): living at the front, then
          +---------------------------> u  rooms chained by must_touch (dining, kitchen, ...)
              road

Every dimension comes from the packs (module, wall thicknesses, corridor width, door sizes)
or from the programme (areas and minimum dimensions). Zone polygons are wall centrelines,
so rooms are sized as net area plus a wall allowance.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import shapely
from shapely.geometry import Polygon, box
from shapely.geometry.polygon import orient
from shapely.ops import unary_union

from . import geometry as g
from .packs import Resolver, load_pack

ARCHETYPES = ("linear", "unit_facade", "front_back")
COMPASS = ("north", "east", "south", "west")


class ZoningError(Exception):
    """The programme cannot be zoned on this site with the chosen archetype."""


# --------------------------------------------------------------------------- frames


def bearing(vec, north_deg: float) -> float:
    """True bearing (deg clockwise from north) of a drawing-frame direction."""
    return (math.degrees(math.atan2(vec[0], vec[1])) - north_deg) % 360


def compass(vec, north_deg: float) -> str:
    return COMPASS[int(((bearing(vec, north_deg) + 45) % 360) // 90)]


@dataclass
class Frame:
    """Local (u, v) -> world: P = origin + u*eu + v*ev, eu and ev axis-aligned unit vectors."""
    origin: tuple[float, float]
    eu: tuple[int, int]
    ev: tuple[int, int]

    def pt(self, u: float, v: float) -> list[float]:
        return [g.mm(self.origin[0] + u * self.eu[0] + v * self.ev[0]),
                g.mm(self.origin[1] + u * self.eu[1] + v * self.ev[1])]

    def poly(self, geom) -> list[list[float]]:
        ring = [tuple(self.pt(u, v)) for u, v in list(geom.exterior.coords)[:-1]]
        return g.ring_of(orient(Polygon(ring).simplify(0), 1.0))


def _axis(vec) -> tuple[int, int]:
    x, y = vec
    if abs(x) < 1e-9 and abs(y) > 1e-9:
        return (0, 1 if y > 0 else -1)
    if abs(y) < 1e-9 and abs(x) > 1e-9:
        return (1 if x > 0 else -1, 0)
    raise ZoningError("v0.1 zoning needs axis-aligned lot edges (rotate the site so the road edge is horizontal or vertical)")


# --------------------------------------------------------------------------- inputs


@dataclass
class Inputs:
    prog: dict
    site: dict
    res: Resolver
    type_pack: object
    bt: str
    module: float
    t_ext: float
    t_int: float
    corridor_clear: float
    door_zone: float
    rooms: dict[str, dict]
    used: list[dict] = field(default_factory=list)

    @property
    def allow(self) -> float:
        """Centreline-to-net allowance for one room dimension: half a wall each side."""
        return (self.t_ext + self.t_int) / 2

    def up(self, x: float) -> float:
        return g.mm(math.ceil(x / self.module - 1e-9) * self.module)

    def near(self, x: float) -> float:
        return g.mm(max(1, round(x / self.module)) * self.module)


def _rule(res: Resolver, bt: str, key: str, used: list, room_type: str | None = None):
    r = res.lookup(key, bt, room_type)
    if r is None:
        raise ZoningError(f"no applicable pack value {key} for {bt}")
    if r.provenance() not in used:
        used.append(r.provenance())
    return r


def load_inputs(prog: dict, site: dict, dirs=None) -> Inputs:
    p = prog["packs"]
    tp = load_pack("type", p["type"]["id"], dirs)
    res = Resolver(load_pack("code", p["code"]["id"], dirs), load_pack("benchmark", p["benchmark"]["id"], dirs), tp)
    bt = prog["building_type"]
    used: list[dict] = []
    module = _rule(res, bt, "construction.module", used).value
    t_ext = _rule(res, bt, "construction.wall.external.thickness", used).value
    t_int = _rule(res, bt, "construction.wall.internal.thickness", used).value
    corr = [x for x in res.applicable(bt, ["corridor"], category="ergonomics") if x.key.startswith("ergonomics.corridor.min_clear_width")]
    if not corr:
        raise ZoningError(f"no ergonomics.corridor.min_clear_width.* rule for {bt}")
    used.append(corr[0].provenance())
    leaf = _rule(res, bt, "construction.door.leaf_width.room", used).value
    jamb = _rule(res, bt, "construction.door.jamb", used).value
    inp = Inputs(prog=prog, site=site, res=res, type_pack=tp, bt=bt, module=module, t_ext=t_ext, t_int=t_int,
                 corridor_clear=corr[0].value, door_zone=0.0, rooms={r["id"]: r for r in prog["rooms"]}, used=used)
    inp.door_zone = inp.up(leaf + 2 * jamb)
    return inp


def envelope(site: dict) -> tuple[Polygon, list[float], list[dict]]:
    """Buildable envelope (setbacks applied), setbacks per boundary edge, setbacks_applied."""
    if site.get("envelope_type") == "unit":
        from .zonecheck import unit_floor
        return unit_floor(site), [0.0] * len(site["boundary"]), []
    n = len(site["boundary"])
    by_index = {}
    for e in site["edges"]:
        if (e["a"] + 1) % n != e["b"]:
            raise ZoningError(f"site edge {e['id']} must run from vertex i to i+1 (boundary order)")
        by_index[e["a"]] = e
    if len(by_index) != n:
        raise ZoningError("every boundary edge needs an entry in site.edges")
    setbacks = [by_index[i]["setback"] for i in range(n)]
    env = g.setback_envelope(site["boundary"], setbacks)
    applied = [{"edge": by_index[i]["id"], "distance": setbacks[i]} for i in range(n)]
    return env, setbacks, applied


# --------------------------------------------------------------------------- layout (local frame)


@dataclass
class Layout:
    W: float
    D: float
    wa: float
    wc: float
    wb: float
    rects: dict[str, Polygon]          # room id / "corridor" -> local polygon
    v_end: float
    stacks: dict[str, list[float]]     # boundaries for the grid
    notes: list[str]
    score: float = 0.0


def _est_net(poly: Polygon, allow: float) -> float:
    return poly.buffer(-allow / 2, join_style=2).area


def _need_side(inp: Inputs, rid: str) -> float:
    return inp.rooms[rid]["min_dims"]["short_side"]


def _allow_for(inp: Inputs, rid: str) -> float:
    """Wall allowance of a room: half a wall each side; an open room (carport) has walls on one side only."""
    enclosed = inp.type_pack.data["room_types"][inp.rooms[rid]["room_type"]]["enclosed"]
    return inp.allow if enclosed else inp.t_ext / 2


def _fits_depth(inp: Inputs, rid: str, width: float) -> float | None:
    """Smallest net depth that, with net width, fits the room's min_dims either way round (None: too narrow)."""
    md = inp.rooms[rid]["min_dims"]
    w_net = width - _allow_for(inp, rid)
    opts = []
    if w_net + 1e-9 >= md["short_side"]:
        opts.append(md["long_side"])
    if w_net + 1e-9 >= md["long_side"]:
        opts.append(md["short_side"])
    return min(opts) if opts else None


def _depths(inp: Inputs, rid: str, width: float, extra_area: float = 0.0) -> tuple[float, float]:
    """(target, floor) centreline depth of a room `width` wide holding its net area (plus extra centreline area).

    floor = the smallest depth that still meets the area minimum and the minimum dimensions.
    """
    a = inp.rooms[rid]["area_net_m2"]
    al = _allow_for(inp, rid)
    w_net = max(width - al, 0.3)
    along = _fits_depth(inp, rid, width)
    if along is None:
        raise ZoningError(f"{rid}: {width:g} m wide is too narrow for its minimum dimensions")
    floor = max(inp.up(a["min"] / w_net + al + extra_area / width), inp.up(along + al))
    target = max(inp.near(a["target"] / w_net + al + extra_area / width), floor)
    return target, floor


def _depth(inp: Inputs, rid: str, width: float, extra_area: float = 0.0) -> float:
    return _depths(inp, rid, width, extra_area)[0]


def _classify(inp: Inputs, host_pick: int = 0):
    prog = inp.prog
    tp = inp.type_pack.data
    rt_spec = tp["room_types"]
    rooms = prog["rooms"]
    must = {frozenset(p) for p in prog["adjacency"]["must_touch"]}
    sanitary = {r["id"] for r in rooms if rt_spec.get(r["room_type"], {}).get("sanitary")}
    front_open = [r["id"] for r in rooms if not rt_spec[r["room_type"]]["enclosed"] and r["zone"] == "service"]
    other_open = [r["id"] for r in rooms if not rt_spec[r["room_type"]]["enclosed"] and r["id"] not in front_open]
    if other_open:
        raise ZoningError(f"linear archetype (v0.1) cannot place open rooms {other_open} yet; drop them or zone by hand")
    if len(front_open) > 1:
        raise ZoningError(f"linear archetype (v0.1) takes one open front room (carport), got {front_open}")
    public = [r for r in rooms if r["zone"] == "public" and r["id"] not in front_open]
    if not public:
        raise ZoningError("linear archetype needs a public room (living) at the front")
    lead = next((r["id"] for r in public if r["room_type"] == "living"),
                max(public, key=lambda r: r["area_net_m2"]["target"])["id"])
    private = [r["id"] for r in rooms if r["zone"] == "private"]
    # nest sanitary private rooms: ensuite -> its must_touch partner, shared bathroom -> a bedroom
    nests: dict[str, str] = {}
    hosts_free = [x for x in private if x not in sanitary]
    for s in [x for x in private if x in sanitary]:
        partner = next((h for h in hosts_free if frozenset({s, h}) in must and h not in nests.values()), None)
        if partner is None:  # a shared bathroom: host_pick chooses which ordinary bedroom takes it
            free = [h for h in hosts_free if h not in nests.values()
                    and not any(frozenset({h, o}) in must for o in private if o in sanitary)]
            partner = free[host_pick % len(free)] if free else None
        if partner is None:
            partner = next((h for h in hosts_free if h not in nests.values()), None)
        if partner is not None:
            nests[s] = partner
    a_rows = [x for x in private if x not in nests]
    # quiet end: rooms hosting a must_touch nest (master + ensuite) go to the back
    a_rows.sort(key=lambda h: (any(frozenset({s, h}) in must for s, hh in nests.items() if hh == h),
                               private.index(h)))
    # wing B: other public rooms, then enclosed service rooms, chained by must_touch
    zone_order = {rt: i for i, rt in enumerate(tp["zones"]["public"] + tp["zones"]["service"])}
    b_pool = [r["id"] for r in public if r["id"] != lead] + \
             [r["id"] for r in rooms if r["zone"] == "service" and r["id"] not in front_open]
    seq, last = [], lead
    while b_pool:
        nxt = next((x for x in b_pool if frozenset({last, x}) in must), None) or \
            next((x for x in b_pool if any(frozenset({y, x}) in must for y in seq + [lead])), None) or \
            min(b_pool, key=lambda x: (inp.rooms[x]["zone"] != "public", zone_order.get(inp.rooms[x]["room_type"], 99)))
        seq.append(nxt)
        b_pool.remove(nxt)
        last = nxt
    return lead, (front_open[0] if front_open else None), a_rows, nests, seq


def solve_linear(inp: Inputs, W: float, D_max: float, extra_wa: int = 0, host_pick: int = 0,
                 lobby: bool = False, strip: str = "b", bump: dict[str, int] | None = None) -> Layout:
    """One linear layout. lobby: a shared bathroom and a branch of the corridor fill a row between the
    carport and the first bedroom, instead of the bathroom nesting in a bedroom. strip: who gets the floor behind the corridor's end,
    'b' the service rooms beside it, 'a' the last bedroom (a closet alcove), or the shared bathroom, which
    then has the back wall for a window: 'bath_a' / 'bath_b' widen it into the bedroom / service wing. bump: room id -> modules added to its minimum depth (furnishing retries)."""
    lead, carport, a_rows, nests, b_seq = _classify(inp, host_pick)
    m, allow = inp.module, inp.allow
    notes: list[str] = []
    must = {frozenset(p) for p in inp.prog["adjacency"]["must_touch"]}
    lobby_bath = None
    if lobby:
        lobby_bath = next((s for s, h in nests.items() if frozenset({s, h}) not in must), None)
        if lobby_bath is None or not carport or not a_rows:
            raise ZoningError("a lobby layout needs a carport, a bedroom and a shared bathroom")
        nests = {s: h for s, h in nests.items() if s != lobby_bath}
    end_bath = None
    if strip in ("bath_a", "bath_b"):
        end_bath = next((s for s, h in nests.items() if frozenset({s, h}) not in must), None)
        if end_bath is None or not a_rows or not b_seq:
            raise ZoningError("a bathroom at the corridor's end needs a shared bathroom, a bedroom and a service wing")
        nests = {s: h for s, h in nests.items() if s != end_bath}
    need_a = [_need_side(inp, x) + allow for x in a_rows]
    if carport:
        need_a.append(_need_side(inp, carport) + _allow_for(inp, carport))
    wa = g.mm(inp.up(max(need_a)) + extra_wa * m)
    wc = inp.up(inp.corridor_clear + inp.t_int)
    wb = g.mm(W - wa - wc)
    need_b = max([_need_side(inp, x) + allow for x in b_seq] or [0])
    if wb + 1e-9 < inp.up(need_b):
        raise ZoningError(f"footprint {W:g} m wide leaves {wb:g} m for the {', '.join(b_seq)} wing; "
                          f"it needs {inp.up(need_b):g} m (private wing {wa:g} m + corridor {wc:g} m)")
    # nests. An en-suite (entered from its bedroom) sits in the bedroom's outer corner; a shared
    # bathroom (entered from the corridor) in the corridor-side corner, leaving the bedroom a door
    # zone on the corridor. Either way the bedroom must keep a full rectangle that meets its own
    # min_dims beside the nest, so its furniture still fits.

    def fits(rid, w, h):
        md, al = inp.rooms[rid]["min_dims"], allow
        a, b = w - al + 1e-9, h - al + 1e-9
        return (a >= md["short_side"] and b >= md["long_side"]) or (a >= md["long_side"] and b >= md["short_side"])

    def host_floor(h, wn, dn, outer):
        d = g.mm(dn if outer else dn + inp.door_zone)
        while d <= 3 * D_max:
            if fits(h, wa - wn, d) or fits(h, wa, d - dn):
                return d
            d = g.mm(d + m)
        return None

    nest_dims = {}
    for s, host in nests.items():
        outer = frozenset({s, host}) in must
        best = None
        for wn in sorted({inp.up(_need_side(inp, s) + allow),
                          inp.up(inp.rooms[s]["min_dims"]["long_side"] + allow)}):
            if wn > wa - inp.up(inp.door_zone) + 1e-9:
                continue
            dn = _depth(inp, s, wn)
            fl = host_floor(host, wn, dn, outer)
            if fl is not None and (best is None or (fl, dn) < (best[3], best[1])):
                best = (wn, dn, outer, fl)
        if best is None:
            raise ZoningError(f"{s} does not fit beside {host} in a {wa:g} m private wing")
        nest_dims[s] = best
    # wing A depths (target, floor)
    floors: dict[str, float] = {}
    dc = 0.0
    if carport:
        dc, floors[carport] = _depths(inp, carport, wa)
        al = _allow_for(inp, carport)
        car_w = inp.up(max(_need_side(inp, carport) + al, inp.rooms[carport]["area_net_m2"]["target"] / (dc - al) + al))
    lob_w = lob_d = 0.0
    if lobby_bath:  # the bathroom's width leaves the corridor branch at least a corridor's width
        opts = []
        for wn in sorted({inp.up(_need_side(inp, lobby_bath) + allow),
                          inp.up(inp.rooms[lobby_bath]["min_dims"]["long_side"] + allow)}):
            if wa - wn + 1e-9 >= max(wc, inp.door_zone):
                opts.append((max(_depth(inp, lobby_bath, wn), wc), wn))
        if not opts:
            raise ZoningError(f"{lobby_bath} and a corridor branch do not fit side by side in a {wa:g} m private wing")
        lob_d, lob_w = min(opts)
        lob_d = g.mm(lob_d + (bump or {}).get(lobby_bath, 0) * m)
    a_depth = {}
    extras: dict[str, float] = {}
    for h in a_rows:
        extra = extras[h] = sum(wn * dn for s, (wn, dn, _o, _f) in nest_dims.items() if nests[s] == h)
        d, fl = _depths(inp, h, wa, extra_area=extra)
        for s, (wn, dn, outer, nfl) in nest_dims.items():
            if nests[s] == h:
                fl = max(fl, nfl)
        a_depth[h], floors[h] = max(d, fl), fl
    # wing B depths
    dl, floors[lead] = _depths(inp, lead, wc + wb)
    b_depth = {}
    for x in b_seq:
        b_depth[x], floors[x] = _depths(inp, x, wb)

    bath_w = bath_d = 0.0
    if end_bath:  # the last bedroom must run past the bathroom far enough for its own door
        opts = []
        for wn in sorted({inp.up(_need_side(inp, end_bath) + allow),
                          inp.up(inp.rooms[end_bath]["min_dims"]["long_side"] + allow)}):
            wn = max(wn, wc)
            opts.append((wn, _depth(inp, end_bath, wn)))
        bath_w, bath_d = min(opts)
        bath_d = g.mm(bath_d + (bump or {}).get(end_bath, 0) * m)
        last = a_rows[-1]
        floors[last] = max(floors[last], g.mm(bath_d + inp.door_zone))
        a_depth[last] = max(a_depth[last], floors[last])
        if strip == "bath_a":
            extras[last] += (bath_w - wc) * bath_d

    if end_bath:  # rooms behind one that must not touch the bathroom run its full depth, to keep them apart
        never = {frozenset(p) for p in inp.prog["adjacency"]["never_touch"]}
        for i, x in enumerate(b_seq[:-1]):
            if frozenset({x, end_bath}) in never:
                behind = b_seq[i + 1:]
                lack = g.mm(bath_d - sum(b_depth[y] for y in behind))
                if lack > 0:
                    b_depth[behind[-1]] = g.mm(b_depth[behind[-1]] + lack)
                for y in behind:
                    floors[y] = b_depth[y]

    def ends():
        a_end = dc + lob_d + sum(a_depth.values())
        b_end = dl + sum(b_depth.values())
        last_start = a_end - a_depth[a_rows[-1]] if a_rows else dc
        return g.mm(a_end), g.mm(b_end), g.mm(max(last_start, dl) + inp.door_zone)

    def shrink(depths: dict[str, float], width_of, over: float):
        """Take modules from the rooms furthest above their targets until the stack is `over` shorter."""
        for _ in range(int(round(over / m))):
            def surplus(x):
                net = (width_of(x) - allow) * (depths[x] - allow) - extras.get(x, 0.0)
                return net - inp.rooms[x]["area_net_m2"]["target"]
            ok = [x for x in depths if depths[x] - m >= floors[x] - 1e-9]
            if not ok:
                return
            best = max(ok, key=surplus)
            depths[best] = g.mm(depths[best] - m)

    for rid, k in (bump or {}).items():
        rid = nests.get(rid, rid)  # a nested bathroom grows through its host bedroom
        add = g.mm(k * m)
        if rid == carport and car_w + add <= wa + 1e-9:
            car_w = g.mm(car_w + add)      # room beside the cars (the house door) before room behind them
        elif rid == carport:
            car_w = wa
            dc = floors[carport] = g.mm(dc + add)
        elif rid == lead:
            dl = floors[lead] = g.mm(dl + add)
        elif rid in a_depth:
            floors[rid] = g.mm(floors[rid] + add)
            a_depth[rid] = max(a_depth[rid], floors[rid])
        elif rid in b_depth:
            floors[rid] = g.mm(floors[rid] + add)
            b_depth[rid] = max(b_depth[rid], floors[rid])

    # the first private room must reach past the living room far enough for its door
    if a_rows and dc + lob_d + a_depth[a_rows[0]] < dl + inp.door_zone:
        floors[a_rows[0]] = a_depth[a_rows[0]] = g.mm(dl + inp.door_zone - dc - lob_d)
    a_end, b_end, v_end = ends()
    if a_end > D_max + 1e-9:
        shrink(a_depth, lambda x: wa, a_end - D_max)
    if b_end > D_max + 1e-9:
        shrink(b_depth, lambda x: wb, b_end - D_max)
    a_end, b_end, v_end = ends()
    D = max(a_end, b_end, v_end)

    def pad(depths: dict[str, float], width_of, short: float):
        """Add modules to the rooms with the most area headroom until the stack is `short` longer."""
        steps = int(round(short / m))
        for _ in range(steps):
            def headroom(x):
                net = (width_of(x) - allow) * (depths[x] + m - allow) - extras.get(x, 0.0)
                return inp.rooms[x]["area_net_m2"]["max"] - net
            best = max(depths, key=headroom)
            depths[best] = g.mm(depths[best] + m)

    if a_end < D and a_rows:
        pad(a_depth, lambda x: wa, D - a_end)
    if b_end < D:
        if b_seq:
            pad(b_depth, lambda x: wb, D - b_end)
        else:
            dl = g.mm(dl + D - b_end)
    a_end, b_end, v_end = ends()
    D = max(a_end, b_end)
    if D > D_max + 1e-9:
        raise ZoningError(f"the programme needs a {D:g} m deep footprint; the envelope allows {D_max:g} m "
                          f"(try a wider private wing with --variants, or reduce the programme)")

    rects: dict[str, Polygon] = {}
    stacks = {"a": [0.0], "b": [0.0]}
    if carport:  # only as wide as its cars need, beside the house; the rest of the wing stays open ground
        rects[carport] = box(g.mm(wa - min(wa, car_w)), 0, wa, dc)
    v = dc
    stacks["a"].append(dc)
    if lobby_bath:
        rects[lobby_bath] = box(0, dc, lob_w, dc + lob_d)
        v = g.mm(dc + lob_d)
        stacks["a"].append(v)
    for h in a_rows:
        d = a_depth[h]
        host = box(0, v, wa, v + d)
        for s, (wn, dn, outer, _f) in nest_dims.items():
            if nests[s] == h:
                if outer and d - dn > g.EPS and d - dn - allow < inp.corridor_clear:
                    # the strip left beside the en-suite is too narrow to use: give it to the en-suite
                    full = (wn - allow) * (d - allow)
                    if full <= inp.rooms[s]["area_net_m2"]["max"] + g.EPS and fits(h, wa - wn, d):
                        dn = d
                nest = box(0, v + d - dn, wn, v + d) if outer else box(wa - wn, v + d - dn, wa, v + d)
                rects[s] = nest
                host = host.difference(nest)
        rects[h] = host
        v = g.mm(v + d)
        stacks["a"].append(v)
    rects[lead] = box(wa, 0, W, dl)
    v = dl
    stacks["b"].append(dl)
    if end_bath:
        v_end = g.mm(D - bath_d)
        if v_end < dl + wc - 1e-9:
            raise ZoningError("no corridor left in front of the bathroom")
    elif strip == "a":
        if not a_rows or D - v_end < wc - 1e-9:
            raise ZoningError("no usable floor behind the corridor for the last bedroom")
    else:  # never leave a hook behind the corridor that is too shallow to use: run the corridor to the next wall
        top = dl
        for x in b_seq:
            top = g.mm(top + b_depth[x])
            if 0 < top - v_end < wc - 1e-9:
                v_end = top
                break
    corridor = box(wa, dl, wa + wc, v_end)
    if lobby_bath:
        if min(dc + lob_d, v_end) - max(dc, dl) < wc - 1e-9:
            raise ZoningError("the corridor branch behind the carport does not reach the corridor")
        corridor = unary_union([corridor, box(lob_w, dc, wa, dc + lob_d)])
    for x in b_seq:
        d = b_depth[x]
        r = box(wa + wc, v, W, v + d)
        if strip == "b" and v + d > v_end + 1e-9:  # take the corridor strip behind the corridor's end
            r = unary_union([r, box(wa, max(v, v_end), wa + wc, v + d)])
        rects[x] = r
        v = g.mm(v + d)
        stacks["b"].append(v)
    if end_bath:
        u0 = g.mm(wa + wc - bath_w) if strip == "bath_a" else wa
        bath = box(u0, v_end, g.mm(u0 + bath_w), D)
        rects = {k: p if k in nests else p.difference(bath) for k, p in rects.items()}
        if any(rects[k].intersection(bath).area > 1e-6 for k in nests if k in rects):
            raise ZoningError("the bathroom at the corridor's end runs into the en-suite")
        rects[end_bath] = bath
    elif strip == "a":
        last = a_rows[-1]
        rects[last] = unary_union([rects[last], box(wa, v_end, wa + wc, D)])
    elif not b_seq and v_end < D:
        notes.append("corridor strip behind the master door is left to the private wing")
        last = a_rows[-1]
        rects[last] = unary_union([rects[last], box(wa, v_end, wa + wc, D)])
    rects["corridor"] = corridor
    rects = {k: shapely.set_precision(p, 1e-3) for k, p in rects.items()}  # no hairline slits from float widths
    for k, p in rects.items():
        if p.geom_type != "Polygon":
            raise ZoningError(f"zone {k} came out as {p.geom_type}; adjust the programme or zone by hand")
    lay = Layout(W=W, D=D, wa=wa, wc=wc, wb=wb, rects=rects, v_end=v_end, stacks=stacks, notes=notes)
    lay.host_pick = host_pick  # type: ignore[attr-defined]
    lay.params = (W, D_max, extra_wa, host_pick, lobby, strip)  # type: ignore[attr-defined]
    lay.bump = dict(bump or {})  # type: ignore[attr-defined]
    # score: relative miss on net targets, heavy penalty under min / over max
    score = 0.0
    misses = 0
    for rid, poly in rects.items():
        if rid == "corridor":
            continue
        a = inp.rooms[rid]["area_net_m2"]
        net = _est_net(poly, allow)
        score += abs(net - a["target"]) / a["target"]
        if net < a["min"] - 1e-6 or net > a["max"] + 1e-6:
            score += 1.0
            misses += 1
    # a bathroom with no outside wall counts like a room outside its range
    enclosed = unary_union([p for k, p in rects.items() if k != carport])
    edge = enclosed.exterior.difference(rects[carport].buffer(g.EPS)) if carport else enclosed.exterior
    for rid, poly in rects.items():
        if rid != "corridor" and inp.type_pack.data["room_types"][inp.rooms[rid]["room_type"]].get("sanitary") \
                and poly.boundary.intersection(edge).length < inp.t_ext + g.EPS:
            score += 1.0
            misses += 1
    # floor nobody can use: strips narrower than a passage
    score += sum(g.narrow_parts(p.buffer(-allow / 2, join_style=2), inp.corridor_clear).area
                 for k, p in rects.items() if k not in ("corridor", carport))
    lay.misses = misses  # type: ignore[attr-defined]  # rooms outside their area range
    lay.score = round(score + 0.02 * corridor.area, 3)
    return lay


# --------------------------------------------------------------------------- zoning.json


def adjacency_breaks(inp: Inputs, rects: dict[str, Polygon]) -> int:
    """How many must_touch pairs are apart and never_touch pairs touch."""
    adj = inp.prog["adjacency"]

    def touch(p):
        return rects[p[0]].boundary.intersection(rects[p[1]].boundary).length >= g.EPS
    return sum(not touch(p) for p in adj["must_touch"]) + sum(touch(p) for p in adj["never_touch"])


def _grid_lines(cands: list[float], span_min: float, span_max: float, total: float) -> list[float]:
    """Greedy structural lines from 0 to total, using candidate cuts with spans in [min, max] where possible."""
    cands = sorted({round(c, 3) for c in cands if 0 < c < total} | {round(total, 3)})
    lines, cur = [0.0], 0.0
    while cur < total - 1e-6:
        ok = [c for c in cands if span_min - 1e-6 <= c - cur <= span_max + 1e-6]
        if ok:
            nxt = max(ok)
        else:
            beyond = [c for c in cands if c > cur + 1e-6]
            nxt = min(beyond, key=lambda c: abs((c - cur) - span_max))
        if total - nxt < span_min - 1e-6 and nxt < total:  # avoid a stub span at the end
            longer = [c for c in cands if c > nxt and c - cur <= span_max + 1e-6]
            nxt = max(longer) if longer else nxt
        lines.append(nxt)
        cur = nxt
    return lines


def _labels(n: int, letters: bool) -> list[str]:
    return [chr(65 + i) if letters else str(i + 1) for i in range(n)]


def _grid(inp: Inputs, xs: list[float], ys: list[float]) -> dict:
    tp = inp.type_pack
    gr = tp.data["grid"]
    gprov = [{"key": f"grid.{k}", "pack": tp.origin_of("grid", k), "status": gr[k]["status"],
              "fallback": tp.is_inherited("grid", k)} for k in ("span_min", "span_max", "span_preferred")]
    return {"origin": [xs[0], ys[0]], "angle_deg": 0,
            "x_spans": [g.mm(b - a) for a, b in zip(xs, xs[1:])], "y_spans": [g.mm(b - a) for a, b in zip(ys, ys[1:])],
            "x_labels": _labels(len(xs), True), "y_labels": _labels(len(ys), False), "provenance": gprov}


def grid_doc(inp: Inputs, pts: list) -> dict:
    """Structural grid for zones that were drawn, not solved: lines picked from the zone vertices (`pts`)."""
    gr = inp.type_pack.data["grid"]
    axes = []
    for k in (0, 1):
        lo, hi = min(p[k] for p in pts), max(p[k] for p in pts)
        lines = _grid_lines([p[k] - lo for p in pts], gr["span_min"]["value"], gr["span_max"]["value"], g.mm(hi - lo))
        axes.append([g.mm(lo + v) for v in lines])
    return _grid(inp, *axes)


def envelope_doc(inp: Inputs, site: dict, env: Polygon) -> dict:
    """zoning.json `envelope`: the buildable polygon, its sources and the coverage limit of the code pack."""
    prov = []
    if site.get("envelope_type") == "unit":     # the shell is given; there are no setbacks to cite
        prov.append({"key": "site.boundary", "pack": "site", "status": "user"})
    for e in site["edges"] if not prov else []:
        if e["setback_provenance"] not in prov:
            prov.append(e["setback_provenance"])
    doc = {"polygon": g.ring_of(env), "area_m2": g.mm(env.area), "provenance": prov}
    rules = [x for x in inp.res.applicable(inp.bt, category="planning") if x.key.startswith("planning.open_space.min_ratio")]
    if rules:
        doc["max_coverage_m2"] = g.mm(g.polygon(site["boundary"]).area * (1 - rules[0].value / 100))
        prov.append(rules[0].provenance())
    return doc


def build_zoning(prog: dict, site: dict, *, archetype: str = "auto", private_side: str = "auto",
                 variants: int = 1, dirs=None, refs: dict | None = None) -> list[tuple[dict, list[str]]]:
    """Zoning options, best first: [(zoning, notes)]. Each option has had the zoning gates' safe fixes applied
    (zonefix and the rest); what they could not mend is left for the report."""
    options = _solve(prog, site, archetype=archetype, private_side=private_side, variants=variants, dirs=dirs, refs=refs)
    return [auto_fix(doc, notes, prog, site, dirs) for doc, notes in options]


def auto_fix(doc: dict, notes: list[str], prog: dict, site: dict, dirs=None) -> tuple[dict, list[str]]:
    """Apply the zoning gates' fixes (gates.run with fix=True) and say what changed."""
    from .gates import run
    report = run(doc, context={"programme": prog, "site": site}, fix=True, dirs=dirs)
    if not report.changed:
        return doc, notes
    done = [f"auto-fix {f.gate}: {f.message}" for f in report.findings if f.outcome == "fixed"]
    return report.doc, notes + done


def _solve(prog: dict, site: dict, *, archetype: str, private_side: str, variants: int, dirs, refs) -> list[tuple[dict, list[str]]]:
    from . import SCHEMA_VERSION

    if prog["checkpoint"]["status"] != "approved":
        raise ZoningError("programme checkpoint is not approved: review programme.json and set checkpoint.status "
                          "to approved first")
    from .packs import load_pack
    tp = load_pack("type", prog["packs"]["type"]["id"], dirs)
    listed = [a["id"] for a in tp.data["archetypes"]]
    if archetype == "auto":     # the first one the type pack lists that is built
        archetype = next((a for a in listed if a in ARCHETYPES), listed[0] if listed else "none")
    if archetype not in ARCHETYPES:
        raise ZoningError(f"archetype {archetype!r} is not implemented (built: {', '.join(ARCHETYPES)})")
    if archetype not in listed:
        raise ZoningError(f"{tp.ref} does not use the {archetype} archetype (it lists {', '.join(listed)})")
    want = (tp.data.get("site") or {"envelope": "lot"})["envelope"]
    kind = site.get("envelope_type", "lot")
    if kind != want:
        raise ZoningError(f"{archetype} starts from a {want} ({tp.ref}); the site is a {kind}")
    inp = load_inputs(prog, site, dirs)
    env, _setbacks, applied = envelope(site)
    if archetype != "linear":
        from . import front_back, unit_facade
        solver = {"unit_facade": unit_facade, "front_back": front_back}[archetype]
        return solver.solve(inp, site, env, applied, private_side=private_side, variants=variants, refs=refs, dirs=dirs)
    minx, miny, maxx, maxy = env.bounds
    if abs(env.area - (maxx - minx) * (maxy - miny)) > 1e-3:
        raise ZoningError("v0.1 zoning needs a rectangular, axis-aligned buildable envelope")
    north = site["north_deg"]
    roads = [e for e in site["edges"] if e["kind"] == "road"]
    if not roads:
        raise ZoningError("site has no road edge: mark the street edge kind road")
    road = roads[0]
    b = site["boundary"]
    along = _axis((b[road["b"]][0] - b[road["a"]][0], b[road["b"]][1] - b[road["a"]][1]))
    ev = (-along[1], along[0])  # inward normal of a CCW boundary edge
    perp = [(ev[1], -ev[0]), (-ev[1], ev[0])]
    corners = {(1, 0): maxx, (-1, 0): minx, (0, 1): maxy, (0, -1): miny}

    def side_of(vec):
        return compass(vec, north)

    centre = env.centroid
    if private_side == "auto":
        ap = next((a for a in site["access_points"] if a["kind"] == "vehicle"), None) or \
            next((a for a in site["access_points"] if a["kind"] in ("pedestrian", "shared")), None)
        if ap:
            dvec = (ap["point"][0] - centre.x, ap["point"][1] - centre.y)
            perp.sort(key=lambda p: -(p[0] * dvec[0] + p[1] * dvec[1]))
        sides = [(perp[0], 0.0), (perp[1], 0.5)]  # the side away from the vehicle access costs a little
    else:
        hits = [p for p in perp if side_of(p) == private_side]
        if not hits:
            raise ZoningError(f"private side must be one of {[side_of(p) for p in perp]} (perpendicular to the road)")
        sides = [(hits[0], 0.0)]
    m = inp.module
    n_free = 2  # shared-bathroom host choices to try

    layouts, errors = [], []
    frames = []
    for pv, penalty in sides:
        eu = (-pv[0], -pv[1])  # u runs away from the private side
        # origin: envelope corner on the road side and the private side
        ox = corners[(1, 0)] if (ev[0] == -1 or pv[0] == 1) else minx
        oy = corners[(0, 1)] if (ev[1] == -1 or pv[1] == 1) else miny
        frame = Frame(origin=(g.mm(ox), g.mm(oy)), eu=eu, ev=ev)
        extent_u = (maxx - minx) if eu[0] else (maxy - miny)
        extent_v = (maxx - minx) if ev[0] else (maxy - miny)
        frames.append((pv, penalty, frame, g.mm(math.floor(extent_u / m + 1e-9) * m), g.mm(math.floor(extent_v / m + 1e-9) * m)))

    def widths(W_max):  # the whole envelope, then narrower by a module at a time: a wide lot need not be filled
        return [g.mm(W_max - k * m) for k in range(int(W_max / m))]

    seen = set()

    def search(extras, lobbies) -> list:
        """Candidate layouts, best first: those that break an adjacency pair come last."""
        found = []
        for pv, penalty, frame, W_max, D_max in frames:
            for extra in extras(W_max):
                for W in widths(W_max):
                    for host in range(n_free):
                        for lobby, strip in [(lo, st) for lo in lobbies
                                             for st in ("b", "a", *(() if lo else ("bath_a", "bath_b")))]:
                            try:
                                lay = solve_linear(inp, W, D_max, extra, host, lobby, strip)
                            except ZoningError as e:
                                errors.append(str(e))
                                continue
                            lay.score = round(lay.score + penalty, 3)
                            sig = (pv, lay.W, lay.wa, tuple(sorted((k, tuple(v.bounds)) for k, v in lay.rects.items())))
                            if sig not in seen:
                                seen.add(sig)
                                found.append((lay, frame, pv, sig))
        return sorted(found, key=lambda o: (adjacency_breaks(inp, o[0].rects), o[0].score))

    def doc_for(lay, frame, pv, n, of):
        return _zoning_doc(inp, site, frame, lay, n, of, applied, env, archetype,
                           side_of(pv), side_of(frame.eu), side_of((-ev[0], -ev[1])), refs, SCHEMA_VERSION)

    # furnishability: plan and furnish each candidate; deepen rooms whose required items do not
    # fit, one module at a time, until they do or the envelope runs out
    want = max(1, variants)
    accepted, rejected, broken = [], [], []

    def try_out(cands, sound=True):
        for lay, frame, pv, _sig in cands:
            if len(accepted) >= want or len(rejected) >= MAX_REJECTED:
                break
            for _attempt in range(MAX_FURNISH_RETRIES):
                doc, _notes = doc_for(lay, frame, pv, 1, 1)
                if sound and unserved_rooms(doc, prog, site, inp, dirs):
                    break
                unfit = unfurnished_rooms(doc, prog, site, dirs)
                if not unfit:
                    (broken if adjacency_breaks(inp, lay.rects) else accepted).append((lay, frame, pv))
                    break
                bump = dict(lay.bump)
                for rid in unfit:
                    bump[rid] = bump.get(rid, 0) + 1
                try:
                    lay = solve_linear(inp, *lay.params, bump=bump)
                except ZoningError:
                    rejected.append((lay, frame, pv, unfit))
                    break
            else:
                rejected.append((lay, frame, pv, unfit))
            sigs = {tuple(sorted((k, tuple(v.bounds)) for k, v in a[0].rects.items())) for a in accepted}
            if len(sigs) < len(accepted):  # a retry converged on an option already accepted
                accepted.pop()

    def clean(cands):
        return [c for c in cands if not adjacency_breaks(inp, c[0].rects)]

    # the usual widths first; only if none gives a clean, furnishable layout: any width, and lobby layouts
    layouts += search(lambda w: range(FIRST_WIDTHS), (False,))
    try_out(clean(layouts))
    if not accepted or accepted[0][0].misses:  # nothing yet, or a room out of range: look wider
        first, accepted[:] = list(accepted), []
        was, rejected[:] = list(rejected), []
        more = search(lambda w: range(int(w / m)), (False, True))
        layouts += more
        try_out([c for c in clean(more) if not first or c[0].misses < first[0][0].misses])
        accepted.extend(first)
        accepted[:] = sorted(accepted, key=lambda o: (o[0].misses, o[0].score))[:want]
        rejected[:0] = was
    if not accepted:   # no layout gives every room a door and a window: show the best anyway, its gates say what is wrong
        was, rejected[:] = list(rejected), []
        try_out(clean(sorted(layouts, key=lambda o: o[0].score)), sound=False)
        rejected[:0] = was
    if not layouts:
        raise ZoningError(errors[0] if errors else "no layout found")
    if not accepted:
        hopeless, rejected[:] = list(rejected), []
        try_out([c for c in layouts if adjacency_breaks(inp, c[0].rects)][:MAX_BROKEN])
        rejected[:0] = hopeless
        rejected.sort(key=lambda o: adjacency_breaks(inp, o[0].rects))
        accepted += broken[:want]  # better shown, failing its adjacency gate, than nothing
    out_layouts = [(lay, frame, pv, []) for lay, frame, pv in accepted]
    if len(out_layouts) < want:  # fill up with the best unfurnishable ones, flagged
        out_layouts += rejected[:want - len(out_layouts)]
    out = []
    for n, (lay, frame, pv, unfit) in enumerate(out_layouts, 1):
        doc, notes = doc_for(lay, frame, pv, n, len(out_layouts))
        if lay.bump:
            grown = ", ".join(f"{r} +{k * inp.module:g} m" for r, k in sorted(lay.bump.items()))
            doc["assumptions"].append({"id": f"A-{len(doc['assumptions']) + 1:02d}",
                                       "text": f"Enlarged so the required furniture fits: {grown}.",
                                       "source": "fps zoning furnishability check", "status": "to_confirm"})
        if unfit:
            msg = f"required furniture does not fit in {', '.join(unfit)} even at the deepest the envelope allows"
            notes.append(msg)
            doc["assumptions"].append({"id": f"A-{len(doc['assumptions']) + 1:02d}",
                                       "text": f"Not furnishable: {msg}; pick another option or change the programme.",
                                       "source": "fps zoning furnishability check", "status": "to_confirm"})
        out.append((doc, notes))
    return out


FIRST_WIDTHS = 4         # private-wing widths (modules over the minimum) tried before the wider search
MAX_REJECTED = 24        # unfurnishable layouts after which the search gives up
MAX_BROKEN = 4           # layouts that break an adjacency pair, tried only when there is nothing else
MAX_FURNISH_RETRIES = 6  # search bound (modules added per option), not a design value


def unserved_rooms(zoning: dict, prog: dict, site: dict, inp: Inputs, dirs=None) -> list[str]:
    """Rooms fps plan cannot give a door, and habitable rooms it cannot give the windows the packs ask for."""
    from .plan import PlanError, build_plan, unreachable
    try:
        plan, _ = build_plan(zoning, prog, site, dirs=dirs, fix=False)
    except PlanError:
        return sorted(z["id"] for z in zoning["zones"])
    out = set(unreachable(plan))
    lit = [w["room_id"] for w in plan["windows"]]
    for r in plan["rooms"]:
        if r["enclosed"] and inp.type_pack.data["room_types"].get(r["room_type"], {}).get("habitable"):
            rule = inp.res.lookup("layout.windows_min.habitable", inp.bt, r["room_type"])
            if rule and lit.count(r["id"]) < rule.value:
                out.add(r["id"])
    return sorted(out)


def unfurnished_rooms(zoning: dict, prog: dict, site: dict, dirs=None) -> list[str]:
    """Programme rooms whose required items fps interior cannot place in this zoning (via a trial plan)."""
    from .interior import build_interior
    from .plan import PlanError, build_plan
    try:
        plan, _ = build_plan(zoning, prog, site, dirs=dirs, fix=False)
    except PlanError:
        return sorted(z["room_ids"][0] for z in zoning["zones"] if z["room_ids"])
    interior, _ = build_interior(plan, prog, dirs=dirs, site=site, cover_windows=False, fix=False)
    return sorted({w["ref"] for w in interior["warnings"] if w["code"] == "UNPLACED"})


def _zoning_doc(inp: Inputs, site, frame: Frame, lay: Layout, n: int, of: int, applied, env, archetype,
                private_side, service_side, front, refs, schema_version) -> tuple[dict, list[str]]:
    prog, rooms = inp.prog, inp.rooms
    res, bt = inp.res, inp.bt
    used = list(inp.used)
    notes = list(lay.notes)
    zones = []
    zone_of = {}
    for rid, poly in lay.rects.items():
        if rid == "corridor":
            zid = "Z-corridor"
            zones.append({"id": zid, "kind": "circulation", "zone_class": "circulation", "room_ids": [],
                          "polygon": frame.poly(poly), "area_m2": g.mm(poly.area), "enclosed": True})
            continue
        r = rooms[rid]
        enclosed = inp.type_pack.data["room_types"][r["room_type"]]["enclosed"]
        zid = "Z-" + rid[2:]
        zone_of[rid] = zid
        zones.append({"id": zid, "kind": "room", "zone_class": r["zone"], "room_ids": [rid],
                      "polygon": frame.poly(poly), "area_m2": g.mm(poly.area), "enclosed": enclosed})
    lead, carport, a_rows, nests, b_seq = _classify(inp, getattr(lay, "host_pick", 0))

    # entries
    entries = [{"id": "E-main", "kind": "main", "zone_id": zone_of[lead],
                "point": frame.pt(g.mm(lay.wa + (lay.wc + lay.wb) / 2), 0.0)}]
    kinds_needed = {r["entry"] for r in prog["routes"]["separate"]}
    if "vehicle" in kinds_needed:
        if carport:
            entries.append({"id": "E-vehicle", "kind": "vehicle", "zone_id": zone_of[carport],
                            "point": frame.pt(g.mm(lay.rects[carport].centroid.x), 0.0)})
        else:
            notes.append("no carport: the family route uses the main entry")
    service_room = None
    if "service" in kinds_needed:
        reach = next((r["reaches"] for r in prog["routes"]["separate"] if r["entry"] == "service"), [])
        cands = [x for x in b_seq if x in reach]
        if cands:
            service_room = cands[-1]
            poly = lay.rects[service_room]
            _, v0, _, v1 = poly.bounds
            entries.append({"id": "E-service", "kind": "service", "zone_id": zone_of[service_room],
                            "point": frame.pt(lay.W, g.mm(v0 + (v1 - v0) / 2))})
        else:
            notes.append("no service room on the outer edge for the service entry")
    entry_by_kind = {e["kind"]: e for e in entries}

    # routes from site access points
    ap_for = {"main": ("pedestrian", "shared"), "vehicle": ("vehicle", "shared"), "service": ("service", "shared")}
    routes = []
    for r in prog["routes"]["separate"]:
        e = entry_by_kind.get(r["entry"]) or entry_by_kind["main"]
        ap = next((a for k in ap_for[r["entry"]] for a in site["access_points"] if a["kind"] == k), None) or \
            next((a for a in site["access_points"]), None)
        if ap is None:
            notes.append(f"{r['name']} route: site has no access point")
            continue
        p0, p1 = ap["point"], e["point"]
        if e["kind"] == "service":
            # walk in along the side yard, then to the door
            ev = frame.ev
            depth = (p1[0] - p0[0]) * ev[0] + (p1[1] - p0[1]) * ev[1]
            mid = [g.mm(p0[0] + ev[0] * depth), g.mm(p0[1] + ev[1] * depth)]
            line = [list(p0), mid, list(p1)]
        else:
            line = [list(p0), list(p1)]
        routes.append({"name": r["name"], "from": ap["id"], "to": e["id"], "polyline": line,
                       "zones": [zone_of[x] for x in r["reaches"] if x in zone_of]})

    # spine: main door -> through the living room -> corridor to its end
    uc = g.mm(lay.wa + lay.wc / 2)
    u_main = g.mm(lay.wa + (lay.wc + lay.wb) / 2)
    dl = min(v for v in lay.stacks["b"] if v > 0)
    spine = {"polyline": [frame.pt(u_main, 0.0), frame.pt(u_main, g.mm(dl / 2)), frame.pt(uc, g.mm(dl / 2)),
                          frame.pt(uc, lay.v_end)],
             "width": g.mm(lay.wc - inp.t_int), "zones": [zone_of[lead], "Z-corridor"]}

    # grid: lines on the wing boundaries (u) and room boundaries (v)
    gr = inp.type_pack.data["grid"]
    us = _grid_lines([lay.wa, lay.wa + lay.wc], gr["span_min"]["value"], gr["span_max"]["value"], lay.W)
    vs = _grid_lines(lay.stacks["a"] + lay.stacks["b"], gr["span_min"]["value"], gr["span_max"]["value"], lay.D)
    pts = [frame.pt(u, v) for u in us for v in vs]
    grid = _grid(inp, sorted({p[0] for p in pts}), sorted({p[1] for p in pts}))
    # module is measured from the grid origin: the footprint corner
    grid["origin"] = [min(p[0] for z in zones for p in z["polygon"]), min(p[1] for z in zones for p in z["polygon"])]
    env_doc = envelope_doc(inp, site, env)

    mod_rule = res.lookup("construction.module", bt)
    assumptions = [
        {"id": "A-01", "text": f"{archetype.capitalize()} archetype: public front ({front}, road side), private wing "
                               f"{private_side}, service rooms {service_side} behind the public rooms.",
         "source": "agent choice (fps zoning --archetype)", "status": "to_confirm"},
        {"id": "A-02", "text": f"Footprint {lay.W:g} x {lay.D:g} m on the {inp.module:g} m module; rooms sized as net "
                               f"target + {inp.allow:g} m wall allowance per side pair.",
         "source": "fps zoning", "status": "to_confirm"},
    ]
    if of > 1:
        assumptions.append({"id": "A-03", "text": f"Option {n} of {of} (private wing {lay.wa:g} m, corridor {lay.wc:g} m, "
                                                  f"public/service wing {lay.wb:g} m).",
                            "source": "fps zoning --variants", "status": "to_confirm"})
    doc = {
        "schema_version": schema_version, "kind": "zoning", "units": prog["units"],
        "refs": refs or {"programme": "programme.json", "site": "site.json"},
        "building_type": bt, "north_deg": site["north_deg"],
        "module": {"value": inp.module, "provenance": mod_rule.provenance()},
        "setbacks_applied": applied,
        "envelope": env_doc,
        "grid": grid,
        "archetype": archetype,
        "placement": {"front": front, "private_side": private_side, "service_side": service_side,
                      "option": n, "options": of, "score": lay.score,
                      "footprint": {"width": lay.W, "depth": lay.D},
                      "wings": {"private": lay.wa, "corridor": lay.wc, "public_service": lay.wb}},
        "zones": zones,
        "entries": entries,
        "spine": spine,
        "routes": routes,
        "leftover": [],
        "assumptions": assumptions,
    }
    return doc, notes
