"""Make an edited plan consistent again: rooms from wall centrelines, openings on walls.

Used when a DXF comes back from CAD. The wall centrelines are the model: every room outline
is the closed cell the centrelines form, matched to its room id through the A-AREA boundary.
Ids are never invented for something that already had one, and nothing is guessed: what
cannot be interpreted becomes an Issue.

    error   the drawing cannot be turned into a plan without guessing; `fps import` stops
    note    it was understood, but the user should know how
"""

from __future__ import annotations

import math

from shapely.geometry import LineString, Polygon
from shapely.geometry.polygon import orient
from shapely.ops import polygonize

from . import geometry as g

OUTSIDE = "outside"
TOL = 1e-3   # coordinates are stored to the mm, so touching is tested to the mm


class Issue(str):
    """A message about the drawing, with a level: 'error' or 'note'."""
    level: str

    def __new__(cls, text: str, level: str = "error"):
        s = super().__new__(cls, text)
        s.level = level
        return s


def note(text: str) -> Issue:
    return Issue(text, "note")


def errors(issues) -> list[str]:
    return [i for i in issues if getattr(i, "level", "note") == "error"]


def next_id(prefix: str, used: set[str], width: int) -> str:
    i = 1
    while f"{prefix}{i:0{width}d}" in used:
        i += 1
    new = f"{prefix}{i:0{width}d}"
    used.add(new)
    return new


def project(wall, p) -> tuple[float, float]:
    """(offset along the wall from a, signed distance off its centreline)."""
    a, u, n, _ = g.wall_frame(wall)
    dx, dy = p[0] - a[0], p[1] - a[1]
    return dx * u[0] + dy * u[1], dx * n[0] + dy * n[1]


def _key(p) -> tuple[float, float]:
    return (g.mm(p[0]), g.mm(p[1]))


def _at(p) -> str:
    return f"({p[0]:.3f}, {p[1]:.3f})"


def _pieces(wall, nodes) -> list[tuple]:
    """The wall cut wherever another wall ends on it: [(p, q), ...] from a to b."""
    _, _, _, length = g.wall_frame(wall)
    cuts = {0.0: _key(wall["a"]), length: _key(wall["b"])}
    for p in nodes:
        t, d = project(wall, p)
        if abs(d) <= TOL and TOL < t < length - TOL:
            cuts[t] = p
    pts = [cuts[t] for t in sorted(cuts)]
    return list(zip(pts, pts[1:]))


def _clean(poly: Polygon) -> list[list[float]]:
    ring = g.ring_of(orient(poly, 1.0))
    keep = []
    n = len(ring)
    for i in range(n):
        (ax, ay), (bx, by), (cx, cy) = ring[i - 1], ring[i], ring[(i + 1) % n]
        if abs((bx - ax) * (cy - ay) - (by - ay) * (cx - ax)) > TOL * math.dist(ring[i - 1], ring[(i + 1) % n]):
            keep.append([bx, by])
    return keep


def rooms_from_walls(walls: list[dict], rooms: list[dict], issues: list) -> bool:
    """Set every room polygon and wall side from the centrelines (in place). False if they do not close."""
    nodes = sorted({_key(w[k]) for w in walls for k in ("a", "b")})
    pieces = {w["id"]: _pieces(w, nodes) for w in walls}

    lines = [(w["id"], LineString([w["a"], w["b"]])) for w in walls]
    for i, (id1, l1) in enumerate(lines):
        for id2, l2 in lines[i + 1:]:
            if l1.crosses(l2):
                p = l1.intersection(l2).representative_point().coords[0]
                if not any(math.dist(p, q) <= 2 * TOL for q in nodes):
                    issues.append(Issue(f"{id1} and {id2} cross at {_at(p)}; split them there"))
            elif l1.intersection(l2).length > TOL:
                issues.append(Issue(f"{id1} and {id2} lie on top of each other"))

    degree: dict[tuple, int] = {}
    for segs in pieces.values():
        for p, q in segs:
            degree[p] = degree.get(p, 0) + 1
            degree[q] = degree.get(q, 0) + 1
    for w in walls:
        for end in ("a", "b"):
            if degree[_key(w[end])] == 1:
                issues.append(note(f"{w['id']} end {end} at {_at(w[end])} meets no other wall"))

    atoms = {tuple(sorted(s)) for segs in pieces.values() for s in segs}
    faces = list(polygonize([LineString(s) for s in sorted(atoms)]))
    polys = {r["id"]: g.polygon(r["polygon"]).buffer(0) for r in rooms}
    overlap = {(i, rid): f.intersection(p).area for i, f in enumerate(faces) for rid, p in polys.items()}
    # a face and a room belong together when each is the other's largest overlap
    face_of: dict[str, int] = {}
    for rid in polys:
        best = max(range(len(faces)), key=lambda i: overlap[i, rid], default=None)
        if best is None or overlap[best, rid] < TOL:
            continue
        if max(polys, key=lambda r: overlap[best, r]) == rid:
            face_of[rid] = best
    ok = True
    for rid in polys:
        if rid not in face_of:
            ok = False
            issues.append(Issue(f"{rid}: the wall centrelines no longer close around this room "
                                f"(move neighbouring wall ends with the wall: STRETCH, not MOVE)"))
    for i, f in enumerate(faces):
        if i not in face_of.values() and any(overlap[i, rid] > TOL for rid in polys):
            ok = False
            issues.append(Issue(f"walls enclose {f.area:.1f} m² at {_at(f.representative_point().coords[0])} "
                                f"that has no room of its own on A-AREA"))
        if i in face_of.values() and f.interiors:
            ok = False
            issues.append(Issue(f"a room at {_at(f.representative_point().coords[0])} has a hole in it (an island of walls)"))
    if not ok:
        return False

    for r in rooms:
        f = faces[face_of[r["id"]]]
        if polys[r["id"]].symmetric_difference(f).area > 1e-6:
            r["polygon"] = _clean(f)
            issues.append(note(f"{r['id']}: outline taken from the wall centrelines (its A-AREA boundary differs)"))

    def room_at(p) -> str:
        return next((rid for rid, i in face_of.items() if faces[i].contains(g.point(p))), OUTSIDE)

    def sides(p, q):
        L = math.dist(p, q)
        eps = min(0.01, L / 4)
        nx, ny = -(q[1] - p[1]) / L * eps, (q[0] - p[0]) / L * eps
        mx, my = (p[0] + q[0]) / 2, (p[1] + q[1]) / 2
        return room_at((mx + nx, my + ny)), room_at((mx - nx, my - ny))

    used = {w["id"] for w in walls}
    spare = []
    for w in walls:
        groups: list[list] = []          # [p, q, sides], consecutive pieces with the same rooms merged
        for p, q in pieces[w["id"]]:
            s = sides(p, q)
            free = s[0] == s[1] == OUTSIDE            # an overshooting end stays part of its wall
            if groups and (groups[-1][2] == s or free):
                groups[-1][1] = q
            elif groups and groups[-1][2] == (OUTSIDE, OUTSIDE):
                groups[-1][1:] = [q, s]
            else:
                groups.append([p, q, s])
        was = (w["left"], w["right"])
        same = [x for x in groups if x[2] == was]
        keep = same[0] if len(same) == 1 else max(groups, key=lambda x: math.dist(x[0], x[1]))
        if len(groups) > 1:
            w["a"], w["b"] = list(keep[0]), list(keep[1])
        if keep[2] != was:
            w["left"], w["right"] = keep[2]
            if not w.pop("_new_sides", False):
                issues.append(note(f"{w['id']} is now between {keep[2][0]} and {keep[2][1]} (was {was[0]} and {was[1]})"))
        w.pop("_new_sides", None)
        spare += [(w, x) for x in groups if x is not keep]
    for src, (p, q, s) in spare:  # the part of a wall that a moved T-junction handed to its neighbour
        for w in walls:
            if w["type"] != src["type"] or w is src:
                continue
            for end, other, mine in (("b", "a", (p, q)), ("a", "b", (q, p))):
                # w[end] meets the spare piece and both run the same way
                start, far = mine
                if math.dist(w[end], start) <= TOL and (w["left"], w["right"]) == s and \
                        abs(project({"a": w["a"], "b": w["b"]}, far)[1]) <= TOL:
                    w[end] = list(far)
                    break
            else:
                continue
            issues.append(note(f"{w['id']} extended to {_at(far)} where a wall now meets it"))
            break
        else:
            new = next_id("W-", used, 3)
            walls.append({**src, "id": new, "a": list(p), "b": list(q), "left": s[0], "right": s[1]})
            issues.append(note(f"{src['id']} split where a wall now meets it; the other part is new wall {new}"))
    for w in walls:
        if w["left"] == w["right"] != OUTSIDE:
            issues.append(note(f"{w['id']} has {w['left']} on both sides (a free-standing wall)"))
    return True


def host_wall(p, axis, named: str | None, walls: list[dict], what: str, issues: list) -> dict | None:
    """The wall an opening at p sits in: the one it names if it is still in it, else the only one there is."""
    def holds(w):
        _, u, _, length = g.wall_frame(w)
        t, d = project(w, p)
        norm = math.hypot(*axis) or 1.0
        along = abs(axis[0] * u[0] + axis[1] * u[1]) / norm
        return abs(d) <= w["thickness"] / 2 + TOL and -TOL <= t <= length + TOL and along > 0.999

    by_id = {w["id"]: w for w in walls}
    if named in by_id and holds(by_id[named]):
        return by_id[named]
    hits = [w for w in walls if w["thickness"] > 0 and holds(w)]
    if len(hits) == 1:
        issues.append(note(f"{what} is now in {hits[0]['id']} (was {named or 'no wall'})"))
        return hits[0]
    if hits:
        issues.append(Issue(f"{what} at {_at(p)} could belong to {', '.join(w['id'] for w in hits)}; not imported"))
    else:
        near = ""
        if named in by_id:
            t, d = project(by_id[named], p)
            near = f" ({abs(d):.3f} m off the centreline of {named}, {t:.3f} m along it)"
        issues.append(Issue(f"{what} at {_at(p)} is not in any wall{near}; not imported"))
    return None


def check_openings(plan: dict, issues: list) -> None:
    """Openings must fit their wall and not overlap each other."""
    walls = {w["id"]: w for w in plan["walls"]}
    spans: dict[str, list] = {}
    for o in [*plan["doors"], *plan["windows"]]:
        w = walls[o["wall_id"]]
        length = g.wall_frame(w)[3]
        s0, s1 = o["offset"] - o["width"] / 2, o["offset"] + o["width"] / 2
        if s0 < -TOL or s1 > length + TOL:
            issues.append(Issue(f"{o['id']} runs past the end of {w['id']} by {max(-s0, s1 - length):.3f} m"))
        for other, t0, t1 in spans.get(w["id"], []):
            if min(s1, t1) - max(s0, t0) > TOL:
                issues.append(Issue(f"{o['id']} overlaps {other} in {w['id']}"))
        spans.setdefault(w["id"], []).append((o["id"], s0, s1))
