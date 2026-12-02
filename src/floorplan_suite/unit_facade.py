"""unit_facade: a fixed unit envelope (site.json envelope_type unit), its columns, shafts, entrance and facade.

The rooms, a corridor and a spare piece of living room and of corridor (which may join their room, making it
L-shaped) are the leaves of a slicing tree over the shell, cut on the module. A seeded search changes the tree; the
score counts what the zoning gates count, then the archetype's own wishes from the type pack: who wants the
facade, who is drawn to the shafts. The best trees become polygons, less columns and shafts, and the gates rank them.

Partitions are on the module measured from the grid origin. The shell is not (it is surveyed), so the origin may
sit half a module off it: in a narrow unit that decides whether a room and a passage fit side by side.
A balcony is drawn outside the shell, along the living room's stretch of the balcony edge.
"""

from __future__ import annotations

import copy
import math
import random

from shapely.geometry import box
from shapely.ops import unary_union

from . import archetypes as A
from . import geometry as g

STEPS = 9000                  # per search: a search bound, not a design value
SPARES = (("corridor", "lead+"), ("corridor",), ("corridor", "corridor+", "lead+"), ("lead+",))     # leaf sets tried
KEEP = 10                     # layouts ranked by the gates


def _frame(site):
    """Frame with u along the facade edge and v inward."""
    from .zoning import Frame, ZoningError, _axis
    b = site["boundary"]
    shell = g.polygon(b)
    x0, y0, x1, y1 = shell.bounds
    if abs(shell.area - (x1 - x0) * (y1 - y0)) > 1e-3:
        raise ZoningError("unit_facade needs a rectangular, axis-aligned unit")
    edges = [e for k in ("balcony", "facade") for e in site["edges"] if e["kind"] == k]
    if not edges:
        raise ZoningError("unit_facade needs a facade or balcony edge")
    e = edges[0]
    eu = _axis((b[e["b"]][0] - b[e["a"]][0], b[e["b"]][1] - b[e["a"]][1]))
    ev = (-eu[1], eu[0])
    origin = (x0 if eu[0] + ev[0] > 0 else x1, y0 if eu[1] + ev[1] > 0 else y1)
    W, D = (x1 - x0, y1 - y0) if eu[0] else (y1 - y0, x1 - x0)
    return Frame(origin, eu, ev), g.mm(W), g.mm(D), e


def _local(frame, p):
    d = (p[0] - frame.origin[0], p[1] - frame.origin[1])
    return (g.mm(d[0] * frame.eu[0] + d[1] * frame.eu[1]), g.mm(d[0] * frame.ev[0] + d[1] * frame.ev[1]))


def _lines(total: float, off: float, m: float) -> list[float]:
    """Cut lines across the shell: on the module from `off`, never closer than a module to the shell."""
    xs = [0.0]
    x = off if off >= m - g.EPS else off + m
    while x < total - m + g.EPS:
        xs.append(g.mm(x))
        x += m
    return xs + [total]


class Search:
    """Score of a slicing tree; everything in local coordinates."""

    def __init__(self, inp, site, frame, W, D, spec, offs, spare):
        self.inp, self.W, self.D = inp, W, D
        m = inp.module
        self.us, self.vs = _lines(W, offs[0], m), _lines(D, offs[1], m)
        rt = inp.type_pack.data["room_types"]
        self.rooms = {r: x for r, x in inp.rooms.items() if rt[x["room_type"]]["enclosed"]}
        self.type = {r: x["room_type"] for r, x in self.rooms.items()} | {"corridor": "corridor"}
        self.wet = {r for r, t in self.type.items() if rt.get(t, {}).get("sanitary")}
        self.no_through = {r for r, t in self.type.items() if t in inp.type_pack.data["routes"]["no_access_through"]}
        self.open = {frozenset(p) for p in inp.type_pack.data["adjacency"]["open_plan"]}
        adj = inp.prog["adjacency"]
        self.must = [p for p in adj["must_touch"] if all(x in self.rooms for x in p)]
        self.must_set = {frozenset(p) for p in self.must}
        self.never = [p for p in adj["never_touch"] if all(x in self.rooms for x in p)]
        self.open_rooms = [r for r in inp.rooms if r not in self.rooms]
        self.on_rail = [x for p in adj["must_touch"] for x in p if x in self.rooms and any(o in p for o in self.open_rooms)]
        self.facade = {r: len(spec["facade"]) - spec["facade"].index(t) for r, t in self.type.items() if t in spec["facade"]}
        self.shaft_rooms = {r for r, t in self.type.items() if t in spec["shafts"]}

        def rect(ring):
            pts = [_local(frame, p) for p in ring]
            return (min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts))
        self.shafts = [rect(p) for p in site["unit"]["shafts"]]
        self.fixed = self.shafts + [rect(p) for p in site["unit"]["columns"]]
        ent = site["unit"]["entrance"]
        pu, pv = _local(frame, ent["point"])
        h = ent["width"] / 2
        if min(pv, D - pv) < g.EPS:
            self.door = (pu - h, pv, pu + h, pv)
        else:
            self.door = (pu, pv - h, pu, pv + h)
        res, bt = inp.res, inp.bt
        self.half = inp.t_int / 2
        self.thin = res.lookup("construction.wall.partition.thickness", bt).value / 2
        jamb = res.lookup("construction.door.jamb", bt).value
        self.leaf = {r: res.lookup(f"construction.door.leaf_width.{'sanitary' if r in self.wet else 'room'}", bt).value + 2 * jamb
                     for r in self.type}
        self.win = res.lookup("construction.window.width.habitable", bt).value + 2 * jamb
        self.tol = res.lookup("layout.zone_area.tolerance", bt).value
        self.allow = next(x for x in res.applicable(bt, category="layout") if x.key.startswith("layout.circulation_allowance")).value
        self.pass_w = inp.corridor_clear
        living = next((r for r, t in self.type.items() if t == "living"), None)
        self.lead = living or max(self.rooms, key=lambda r: self.rooms[r]["area_net_m2"]["target"])
        self.hall = "corridor" in spare
        if not self.hall:
            del self.type["corridor"]
        self.leaves = [*self.rooms, *(self.lead + "+" if x == "lead+" else x for x in spare)]
        self.weight = {r: x["area_net_m2"]["target"] for r, x in self.rooms.items()}
        self.weight |= {"corridor": 3.0, "corridor+": 1.0, self.lead + "+": 4.0}

    # ---- trees: a leaf is a name, a node is [vertical cut?, fraction, first, second]

    def random_tree(self, rng, names=None):
        names = list(names or self.leaves)
        if len(names) == 1:
            return names[0]
        rng.shuffle(names)
        k = rng.randint(1, len(names) - 1)
        a, b = names[:k], names[k:]
        w = sum(self.weight[x] for x in a) / sum(self.weight[x] for x in names)
        return [rng.random() < 0.5, w, self.random_tree(rng, a), self.random_tree(rng, b)]

    def layout(self, t, i0, i1, j0, j1, out) -> bool:
        if isinstance(t, str):
            out[t] = (i0, i1, j0, j1)
            return True
        if t[0]:
            if i1 - i0 < 2:
                return False
            k = min(max(i0 + round(t[1] * (i1 - i0)), i0 + 1), i1 - 1)
            return self.layout(t[2], i0, k, j0, j1, out) and self.layout(t[3], k, i1, j0, j1, out)
        if j1 - j0 < 2:
            return False
        k = min(max(j0 + round(t[1] * (j1 - j0)), j0 + 1), j1 - 1)
        return self.layout(t[2], i0, i1, j0, k, out) and self.layout(t[3], i0, i1, k, j1, out)

    def rects(self, t):
        out: dict = {}
        if not self.layout(t, 0, len(self.us) - 1, 0, len(self.vs) - 1, out):
            return None
        return {k: (self.us[a], self.vs[c], self.us[b], self.vs[d]) for k, (a, b, c, d) in out.items()}

    @staticmethod
    def _contact(a, b) -> float:
        ou, ov = min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])
        if abs(a[2] - b[0]) < 1e-6 or abs(b[2] - a[0]) < 1e-6:
            return max(0.0, ov)
        if abs(a[3] - b[1]) < 1e-6 or abs(b[3] - a[1]) < 1e-6:
            return max(0.0, ou)
        return 0.0

    def _cut(self, r):
        """Rectangles left of r when a column or shaft stands in it (largest strips either way)."""
        outs = [r]
        for f in self.fixed:
            new = []
            for q in outs:
                if min(q[2], f[2]) - max(q[0], f[0]) <= 1e-6 or min(q[3], f[3]) - max(q[1], f[1]) <= 1e-6:
                    new.append(q)
                    continue
                new += [s for s in ((q[0], q[1], f[0], q[3]), (f[2], q[1], q[2], q[3]), (q[0], q[1], q[2], f[1]), (q[0], f[3], q[2], q[3]))
                        if s[2] - s[0] > 1e-6 and s[3] - s[1] > 1e-6]
            outs = new
        return outs

    def score(self, t) -> float:
        R = self.rects(t)
        if R is None:
            return 1e9
        s = 0.0
        own = lambda k: k.rstrip("+")  # noqa: E731
        names = list(R)
        touch: dict = {}
        wall = {k: 0.0 for k in names}
        side = {k: [0.0, 0.0, 0.0, 0.0] for k in names}     # half wall on left, bottom, right, top
        walls_m2 = 0.0
        for i, a in enumerate(names):
            for b in names[i + 1:]:
                c = self._contact(R[a], R[b])
                if c < g.EPS:
                    continue
                oa, ob = own(a), own(b)
                key = frozenset((oa, ob))
                if oa == ob:
                    touch[frozenset((a, b))] = c
                    continue
                touch[key] = max(touch.get(key, 0.0), c)
                if frozenset((self.type[oa], self.type[ob])) in self.open:
                    continue
                th = self.thin if oa in self.wet or ob in self.wet else self.half
                wall[a] += c * th
                wall[b] += c * th
                walls_m2 += 2 * c * th
                for x, y in ((a, b), (b, a)):
                    for n, (p, q) in enumerate(((0, 2), (1, 3), (2, 0), (3, 1))):
                        if abs(R[x][p] - R[y][q]) < 1e-6 and (min(R[x][(p + 1) % 2 + 2], R[y][(p + 1) % 2 + 2])
                                                              - max(R[x][(p + 1) % 2], R[y][(p + 1) % 2])) > 1e-6:
                            side[x][n] = max(side[x][n], th)
        for k, need in ((self.lead, self.pass_w), ("corridor", self.pass_w)):     # spare pieces join their room
            if k + "+" not in R:
                continue
            c = touch.get(frozenset((k, k + "+")), 0.0)
            if c < need:
                s += 4 + 3 * (need - c)
        net: dict = {}
        for k, r in R.items():
            a = (r[2] - r[0]) * (r[3] - r[1]) - wall[k]
            for f in self.fixed:
                a -= max(0.0, min(r[2], f[2]) - max(r[0], f[0])) * max(0.0, min(r[3], f[3]) - max(r[1], f[1]))
            net[own(k)] = net.get(own(k), 0.0) + a
        # areas: ranges, zone classes, targets
        cl: dict = {}
        for r, x in self.rooms.items():
            b, a = x["area_net_m2"], net[r]
            miss = max(0.0, b["min"] - a, a - b["max"])
            s += (3 + 2 * miss) if miss > 1e-6 else 0.0
            s += 1.0 * abs(a / b["target"] - 1)
            z = cl.setdefault(x["zone"], [0.0, 0.0])
            z[0] += a
            z[1] += b["target"]
        for a, t_ in cl.values():
            over = max(0.0, 100 * abs(a / t_ - 1) - self.tol)
            s += 2 + 0.25 * over if over > 1e-6 else 0.0
        # corridors and partitions inside the allowance
        rooms_net = sum(net[r] for r in self.rooms)
        pct = 100 * (net.get("corridor", 0.0) + walls_m2) / rooms_net if rooms_net > 0 else 100
        s += 4 + 0.6 * (pct - self.allow) if pct > self.allow else 0.0
        # clear rectangles: furniture minimums; passages; nothing thinner than a passage
        for k, r in R.items():
            c = (r[0] + side[k][0], r[1] + side[k][1], r[2] - side[k][2], r[3] - side[k][3])
            short = min(c[2] - c[0], c[3] - c[1])
            if short < self.pass_w - 1e-6:
                s += 4 + 4 * (self.pass_w - short)
            if k in self.rooms:
                md = self.rooms[k]["min_dims"]
                best = 1e9
                opts = self._cut(c)
                if k == self.lead and frozenset((k, k + "+")) in touch:     # the spare piece may carry the rectangle
                    q = R[k + "+"]
                    if min(abs(q[0] - r[0]) + abs(q[2] - r[2]), abs(q[1] - r[1]) + abs(q[3] - r[3])) < 1e-6:
                        opts = opts + self._cut((min(c[0], q[0]), min(c[1], q[1]), max(c[2], q[2]), max(c[3], q[3])))
                    opts = opts + self._cut(q)
                for o in opts:
                    w, h = o[2] - o[0], o[3] - o[1]
                    best = min(best, max(0.0, md["short_side"] - min(w, h)) + max(0.0, md["long_side"] - max(w, h)))
                if best > 1e-6:
                    s += 8 + 6 * best
        # adjacency and ways in
        for a, b in self.must:
            c = touch.get(frozenset((a, b)), 0.0)
            need = max(self.leaf[a], self.leaf[b])
            s += 6 + need - c if c < g.EPS else (1 if c < need else 0)
        for a, b in self.never:
            s += 6 if touch.get(frozenset((a, b)), 0.0) >= g.EPS else 0
        d = self.door
        at = {k for k, r in R.items() if r[0] - 1e-6 <= d[0] and d[2] <= r[2] + 1e-6 and r[1] - 1e-6 <= d[1] and d[3] <= r[3] + 1e-6}
        first = {own(k) for k in at}
        if self.hall:          # the corridor is the entrance hall, or it is not worth its floor
            s += 0 if "corridor" in first else 8
        elif not any(x not in self.no_through and x not in self.wet for x in first):
            s += 10
        elif self.lead not in first:
            s += 2
        seen, todo = set(first), list(first)
        while todo:
            cur = todo.pop()
            if cur in self.no_through:
                continue
            for k in self.type:
                if k in seen:
                    continue
                key = frozenset((cur, k))
                c = touch.get(key, 0.0)
                need = self.pass_w if frozenset((self.type[cur], self.type[k])) in self.open else self.leaf[k]
                if c >= need - 1e-6 and not (k in self.wet and any(k in m for m in self.must_set)):
                    seen.add(k)
                    todo.append(k)
        for m in self.must_set:      # an en-suite opens from its own room
            w = [x for x in m if x in self.wet]
            o = [x for x in m if x not in self.wet]
            if w and o and o[0] in seen and touch.get(m, 0.0) >= self.leaf[w[0]] - 1e-6:
                seen.add(w[0])
        s += 5 * len(set(self.type) - seen)
        # the archetype's wishes
        for r, w in self.facade.items():
            have = max([q[2] - q[0] for k, q in R.items() if own(k) == r and q[1] < 1e-6] or [0.0])
            if have < self.win - 1e-6:
                s += 0.5 * w * (1 if have < g.EPS else 0.6)
        s += sum(1.0 for k, q in R.items() if q[1] < 1e-6 and own(k) not in self.facade)      # the facade is for these rooms
        for r in self.on_rail:
            have = max([q[2] - q[0] for k, q in R.items() if own(k) == r and q[1] < 1e-6] or [0.0])
            if have < self.pass_w:
                s += 8
        for r in self.shaft_rooms:
            if self.shafts:
                q = R[r]
                s += 0.4 * min(max(0.0, f[0] - q[2], q[0] - f[2]) + max(0.0, f[1] - q[3], q[1] - f[3]) for f in self.shafts)
        return s

    # ---- moves

    def _nodes(self, t, path=()):
        yield path
        if not isinstance(t, str):
            yield from self._nodes(t[2], path + (2,))
            yield from self._nodes(t[3], path + (3,))

    @staticmethod
    def _get(t, path):
        for p in path:
            t = t[p]
        return t

    def _put(self, t, path, v):
        if not path:
            return v
        self._get(t, path[:-1])[path[-1]] = v
        return t

    def move(self, t, rng):
        t = copy.deepcopy(t)
        paths = list(self._nodes(t))
        inner = [p for p in paths if not isinstance(self._get(t, p), str)]
        leaf = [p for p in paths if isinstance(self._get(t, p), str)]
        k = rng.random()
        if k < 0.45:
            n = self._get(t, rng.choice(inner))
            n[1] = min(0.97, max(0.03, n[1] + rng.choice((-1, 1)) * rng.choice((0.02, 0.04, 0.08, 0.15))))
        elif k < 0.55:
            n = self._get(t, rng.choice(inner))
            n[0] = not n[0]
        elif k < 0.65:
            n = self._get(t, rng.choice(inner))
            n[2], n[3], n[1] = n[3], n[2], 1 - n[1]
        elif k < 0.8:
            a, b = rng.sample(leaf, 2)
            va, vb = self._get(t, a), self._get(t, b)
            t = self._put(t, a, vb)
            t = self._put(t, b, va)
        else:       # take a subtree out and hang it in elsewhere
            p = rng.choice([p for p in paths if p])
            part = self._get(t, p)
            other = self._get(t, p[:-1])[5 - p[-1]]
            t = self._put(t, p[:-1], other)
            q = rng.choice(list(self._nodes(t)))
            host = self._get(t, q)
            f = rng.choice((0.2, 0.35, 0.5, 0.65, 0.8))
            t = self._put(t, q, [rng.random() < 0.5, f, part, host] if rng.random() < 0.5 else [rng.random() < 0.5, f, host, part])
        return t

    def run(self, rng, steps):
        t = min((self.random_tree(rng) for _ in range(60)), key=self.score)
        cur = best = self.score(t)
        pool = {best: t}
        for n in range(steps):
            temp = 4.0 * (0.02 / 4.0) ** (n / steps)
            c = self.move(t, rng)
            sc = self.score(c)
            if sc <= cur or rng.random() < math.exp((cur - sc) / temp):
                t, cur = c, sc
                if sc < best + 1.5:
                    pool[round(sc, 4)] = c
                    best = min(best, sc)
        return [(k, self.rects(pool[k])) for k in sorted(pool)[:4]]


def solve(inp, site, env, applied, *, private_side="auto", variants=1, refs=None, dirs=None):
    from .zoning import ZoningError
    if private_side != "auto":
        raise ZoningError("--private-side does not apply to unit_facade: the shell and shafts decide")
    frame, W, D, edge = _frame(site)
    spec = A.spec_of(inp, "unit_facade")
    floor = env.area
    need = {r: max(x["area_net_m2"]["min"], x["min_dims"]["short_side"] * x["min_dims"]["long_side"]) for r, x in inp.rooms.items()
            if inp.type_pack.data["room_types"][x["room_type"]]["enclosed"]}
    if sum(need.values()) > floor:
        raise ZoningError(f"the rooms need at least {sum(need.values()):.1f} m² net; the unit has {floor:.1f} m² clear floor")
    outdoor = [r for r in inp.rooms if r not in need]
    if outdoor and edge["kind"] != "balcony":
        raise ZoningError(f"{', '.join(outdoor)} needs a balcony edge; the unit has none")
    if len(outdoor) > 1:
        raise ZoningError(f"unit_facade places one balcony, got {', '.join(outdoor)}")
    h = g.mm(inp.module / 2)
    found = []
    for k, offs in enumerate(((0.0, 0.0), (h, 0.0), (0.0, h), (h, h))):
        for n, spare in enumerate(SPARES):
            s = Search(inp, site, frame, W, D, spec, offs, spare)
            found += [(sc, offs, R, s) for sc, R in s.run(random.Random(1000 * k + n), STEPS) if R]
    found.sort(key=lambda f: f[0])
    docs, seen = [], set()
    for sc, offs, R, s in found:
        d = _doc(inp, site, env, applied, frame, W, D, R, s, offs, sc, outdoor, refs)
        sig = str([z["polygon"] for z in d[0]["zones"]]) if d else None
        if d and sig not in seen:
            seen.add(sig)
            docs.append(d)
        if len(docs) >= KEEP:
            break
    if not docs:
        raise ZoningError("no unit_facade layout found: every candidate splits a room round a column or shaft")
    ranked = A.rank([d for d, _ in docs], inp, site, dirs)
    out = []
    for i, d in enumerate(ranked[:max(1, variants)], 1):
        d["placement"].update(option=i, options=min(len(ranked), max(1, variants)))
        out.append((d, next(n for x, n in docs if x is d)))
    return out


def _doc(inp, site, env, applied, frame, W, D, R, s, offs, score, outdoor, refs):
    from .zoning import _grid, compass
    m, north = inp.module, site["north_deg"]
    holes = unary_union([box(*f) for f in s.fixed])
    merged: dict = {}
    for k, r in R.items():
        merged.setdefault(k.rstrip("+"), []).append(box(*r))
    shapes = {}
    for k, parts in merged.items():
        p = unary_union(parts).difference(holes).buffer(0)
        if p.geom_type != "Polygon" or p.interiors:
            return None
        shapes[k] = p
    notes = []
    order = [r for r in inp.rooms if r in shapes] + (["corridor"] if "corridor" in shapes else [])
    zones = A.make_zones(inp, frame, {r: shapes[r] for r in order})
    oy = offs[1] or 0.0
    for rid in outdoor:
        host = next((x for x in s.on_rail), s.lead)
        runs = [q for k, q in R.items() if k.rstrip("+") == host and q[1] < 1e-6]
        if not runs:
            return None
        q = max(runs, key=lambda x: x[2] - x[0])
        band = inp.rooms[rid]["area_net_m2"]
        best = min((v for v in (g.mm(k * m - oy) for k in range(1, 20)) if v > 0),
                   key=lambda d: abs((q[2] - q[0]) * d - band["target"]) + (100 if not band["min"] <= (q[2] - q[0]) * d <= band["max"] else 0))
        zones += A.make_zones(inp, frame, {rid: box(q[0], -best, q[2], 0.0)})
    d = s.door
    mid = ((d[0] + d[2]) / 2, (d[1] + d[3]) / 2)
    at = next((k for k, p in shapes.items() if p.boundary.buffer(g.EPS).contains(_seg(d))), None)
    if at is None:
        return None
    zid = {r: "Z-" + (r[2:] if r in inp.rooms else r) for r in shapes}
    pt = frame.pt(g.mm(mid[0]), g.mm(mid[1]))
    entries = [{"id": "E-main", "kind": "main", "zone_id": zid[at], "point": pt}]
    out_v = (0, 1) if abs(mid[1] - D) < g.EPS else (0, -1) if abs(mid[1]) < g.EPS else (1, 0) if abs(mid[0] - W) < g.EPS else (-1, 0)
    lines = {"main": ("unit.entrance", [frame.pt(g.mm(mid[0] + out_v[0]), g.mm(mid[1] + out_v[1])), pt])}
    path = _way(shapes, s, at, s.lead)
    line, width = [pt], s.pass_w
    for u, v in path[1]:
        q = frame.pt(g.mm(u), g.mm(v))
        if q != line[-1]:
            line.append(q)
    if len(line) < 2:
        line.append(frame.pt(g.mm(path[2][0]), g.mm(path[2][1])))
    spine = {"polyline": line, "width": g.mm(min([_clear(p, s) for p in merged.get("corridor", [])] or [width])),
             "zones": [zid[k] for k in path[0]]}
    corner = frame.pt(0, 0), frame.pt(W, D)
    lo = [min(c[k] for c in corner) for k in (0, 1)]
    hi = [max(c[k] for c in corner) for k in (0, 1)]
    o = frame.pt(*offs)
    org = [g.mm(lo[k] + (o[k] - lo[k]) % m) for k in (0, 1)]
    grid = _grid(inp, [org[0], hi[0]], [org[1], hi[1]])
    # rooms that did not get the facade they want: said out loud, the plan's window gate will repeat it
    dark = [r for r in sorted(s.facade, key=lambda r: -s.facade[r])
            if max([q[2] - q[0] for k, q in R.items() if k.rstrip("+") == r and q[1] < 1e-6] or [0.0]) < s.win - 1e-6]
    if dark:
        notes.append(f"no window wall for {', '.join(dark)}: the facade is {W:g} m long")
    front = compass((-frame.ev[0], -frame.ev[1]), north)
    placement = {"front": front, "private_side": A.side_towards(frame, inp, zones, "private", north, frame.eu),
                 "service_side": A.side_towards(frame, inp, zones, "service", north, frame.eu), "option": 1, "options": 1,
                 "score": round(score, 3), "footprint": {"width": W, "depth": D}, "wings": {}}
    said = [(f"unit_facade archetype: facade on the {front}, entrance fixed by the shell.", "fps zoning"),
            (f"Partitions on the {m:g} m module from ({offs[0]:g}, {offs[1]:g}) m off the shell corner; the shell, columns and "
             "shafts are taken as given.", "fps zoning"),
            ("The grid is the module grid of the partitions: the building's structural grid is not in site.json.", "fps zoning")]
    if outdoor:
        said.append(("The balcony is outside the shell, along the living room's stretch of the balcony edge, and is not counted "
                     "in the unit's floor.", "fps zoning"))
    said += [(x[0].upper() + x[1:] + ".", "fps zoning") for x in notes]
    return A.assemble(inp, site, env, applied, archetype="unit_facade", zones=zones, entries=entries, spine=spine,
                      routes=A.route_list(inp, entries, zones, lines), grid=grid, placement=placement, assumptions=said, refs=refs), notes


def _way(shapes, s, start, goal):
    """(rooms, points, a point inside the goal): from the entrance room to the living room through shared edges."""
    from shapely.ops import linemerge
    prev, todo = {start: None}, [start]
    while todo and goal not in prev:
        cur = todo.pop(0)
        for k in shapes:
            if k in prev or (cur in s.no_through):
                continue
            if shapes[cur].boundary.intersection(shapes[k].boundary).length >= s.leaf[k] - 1e-6:
                prev[k] = cur
                todo.append(k)
    chain, k = [], goal if goal in prev else start
    while k is not None:
        chain.append(k)
        k = prev[k]
    chain.reverse()
    pts = []
    for a, b in zip(chain, chain[1:]):
        edge = shapes[a].boundary.intersection(shapes[b].boundary)
        edge = linemerge(edge) if edge.geom_type == "MultiLineString" else edge
        edge = max((e for e in getattr(edge, "geoms", [edge]) if e.length > 0), key=lambda e: e.length)
        c = shapes[a].representative_point()
        m = edge.interpolate(0.5, normalized=True)
        pts += [(c.x, c.y), (m.x, m.y)]
    end = shapes[chain[-1]].representative_point()
    pts.append((end.x, end.y))
    return chain, pts, (end.x, end.y)


def _seg(d):
    from shapely.geometry import LineString
    return LineString([(d[0], d[1]), (d[2], d[3])])


def _clear(p, s) -> float:
    x0, y0, x1, y1 = p.bounds
    return min(x1 - x0, y1 - y0) - 2 * s.half
