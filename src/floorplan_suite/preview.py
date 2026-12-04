"""SVG / PNG previews of any stage file (site, programme, zoning, plan, interior).

    render_file("examples/house-3bed/plan.json", "plan.png")

Stage files reference each other (plan -> zoning, site, programme; interior -> plan);
render_file loads those references from the same folder when they exist, so a plan
preview can show the site and zone colours, and an interior preview shows the plan.
Previews are for checking a stage at a glance; the DXF is the drawing.
"""

from __future__ import annotations

import math
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import Circle, FancyArrowPatch, Polygon as MplPolygon  # noqa: E402
from shapely.ops import polylabel  # noqa: E402

from . import geometry as g  # noqa: E402
from .stagefiles import load_context, load_json  # noqa: E402

# zone colours (fill) — presentation only
ZONE_FILL = {"public": "#f6d9a8", "private": "#bcd4ec", "service": "#cfe5c4", "circulation": "#e4e4e4"}
ROUTE_COLOUR = {"guest": "#c0392b", "family": "#2c6fbb", "service": "#3d8b37", "customer": "#c0392b", "staff": "#3d8b37"}
INK = "#222222"

plt.rcParams.update({"font.size": 8, "font.family": "DejaVu Sans", "svg.fonttype": "none", "hatch.linewidth": 0.4})
HATCH = "#b0b0b0"


# --------------------------------------------------------------------------- entry points


def render_file(path: str | Path, out: str | Path | None = None) -> Path:
    """Render a stage JSON file; output format from `out`'s suffix (.svg or .png)."""
    path = Path(path)
    doc = load_json(path)
    context = load_context(doc, path.parent)
    out = Path(out) if out else path.with_suffix(".png")
    return render(doc, out, context)


def render(doc: dict, out: str | Path, context: dict[str, dict] | None = None) -> Path:
    context = context or {}
    kind = doc.get("kind")
    drawers = {"site": _site, "programme": _programme, "zoning": _zoning, "plan": _plan, "interior": _interior}
    if kind not in drawers:
        raise ValueError(f"cannot preview kind {kind!r}")
    fig, ax = plt.subplots(figsize=(8, 9))
    title, subtitle = drawers[kind](ax, doc, context)
    ax.set_aspect("equal")
    ax.axis("off")
    ax.autoscale_view()
    _pad(ax, 0.06)
    x0, x1 = ax.get_xlim()
    y0, y1 = ax.get_ylim()
    fig.set_size_inches(8, min(11, max(4.5, 8 * (y1 - y0) / (x1 - x0) + 1.0)))
    if kind != "programme":
        _north(ax, _north_deg(doc, context))
        _scale_bar(ax)
    h = fig.get_size_inches()[1]
    fig.text(0.02, 1 - 0.3 / h, title, fontsize=12, fontweight="bold", ha="left", va="top")
    fig.text(0.02, 1 - 0.62 / h, subtitle, fontsize=8, color="#555555", ha="left", va="top")
    fig.tight_layout(rect=(0, 0, 1, 1 - 0.85 / h))
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=150, metadata={"Date": None} if out.suffix == ".svg" else None)
    plt.close(fig)
    return out


# --------------------------------------------------------------------------- shared drawing


def _poly(ax, ring, **kw):
    ax.add_patch(MplPolygon(ring, closed=True, **kw))


def _line(ax, pts, **kw):
    xs, ys = zip(*pts)
    ax.plot(xs, ys, **kw)


def _shape(ax, geom, **kw):
    """Draw a shapely (Multi)Polygon, holes included."""
    from matplotlib.path import Path as MPath
    from matplotlib.patches import PathPatch
    polys = list(getattr(geom, "geoms", [geom]))
    verts, codes = [], []
    for p in polys:
        if p.is_empty:
            continue
        for ring in [p.exterior, *p.interiors]:
            cs = list(ring.coords)
            verts += cs
            codes += [MPath.MOVETO] + [MPath.LINETO] * (len(cs) - 2) + [MPath.CLOSEPOLY]
    if verts:
        ax.add_patch(PathPatch(MPath(verts, codes), **kw))


def _label_point(ring):
    p = g.polygon(ring)
    return polylabel(p, tolerance=0.05) if p.is_valid else p.representative_point()


def _pad(ax, frac):
    x0, x1 = ax.get_xlim()
    y0, y1 = ax.get_ylim()
    dx, dy = (x1 - x0) * frac, (y1 - y0) * frac
    ax.set_xlim(x0 - dx, x1 + dx)
    ax.set_ylim(y0 - dy, y1 + dy)


def _north_deg(doc, ctx):
    for d in (doc, ctx.get("zoning"), ctx.get("site")):
        if d and "north_deg" in d:
            return d["north_deg"]
    return 0.0


def _north(ax, north_deg):
    """North arrow in the top-right corner (north_deg clockwise from +Y)."""
    x0, x1 = ax.get_xlim()
    y0, y1 = ax.get_ylim()
    size = min(x1 - x0, y1 - y0) * 0.06
    cx, cy = x1 - size * 1.2, y1 - size * 1.4
    a = math.radians(north_deg)
    dx, dy = math.sin(a) * size, math.cos(a) * size
    ax.add_patch(FancyArrowPatch((cx - dx / 2, cy - dy / 2), (cx + dx / 2, cy + dy / 2),
                                 arrowstyle="-|>", mutation_scale=12, color=INK, lw=1.2))
    ax.text(cx + dx * 0.8, cy + dy * 0.8, "N", ha="center", va="center", fontsize=9, fontweight="bold")


def _scale_bar(ax):
    x0, x1 = ax.get_xlim()
    y0, _ = ax.get_ylim()
    length = 5.0 if (x1 - x0) > 12 else 2.0
    bx, by = x0 + (x1 - x0) * 0.03, y0 + (x1 - x0) * 0.02
    for i in range(int(length)):
        ax.add_patch(MplPolygon([(bx + i, by), (bx + i + 1, by), (bx + i + 1, by + 0.18), (bx + i, by + 0.18)],
                                closed=True, facecolor=INK if i % 2 == 0 else "white", edgecolor=INK, lw=0.6))
    ax.text(bx, by + 0.3, "0", fontsize=6, ha="center")
    ax.text(bx + length, by + 0.3, f"{length:g} m", fontsize=6, ha="center")


def _site_outline(ax, site, lw=0.8):
    if not site:
        return
    _poly(ax, site["boundary"], fill=False, edgecolor="#9a7b2f", lw=lw, ls=(0, (6, 2, 1, 2)))


def _zone_classes(ctx) -> dict[str, str]:
    z = ctx.get("zoning")
    return {zone["id"]: zone["zone_class"] for zone in z["zones"]} if z else {}


# --------------------------------------------------------------------------- site


def _site(ax, site, ctx):
    b = site["boundary"]
    _poly(ax, b, facecolor="#f7f4ea", edgecolor="#9a7b2f", lw=1.4)
    n = len(b)
    unit = site.get("unit")
    setbacks = [0.0] * n
    for e in site["edges"]:
        setbacks[e["a"]] = e.get("setback", 0.0)
    env = g.setback_envelope(b, setbacks)
    _shape(ax, env, facecolor="none", edgecolor="#9a7b2f", lw=0.9, ls="--")
    for e in site["edges"]:
        a, c = b[e["a"]], b[e["b"]]
        mx, my = (a[0] + c[0]) / 2, (a[1] + c[1]) / 2
        L = math.dist(a, c)
        ux, uy = (c[0] - a[0]) / L, (c[1] - a[1]) / L
        nx, ny = uy, -ux  # outward for a CCW boundary
        ang = math.degrees(math.atan2(uy, ux))
        ang = ang - 180 if ang > 90 else ang + 180 if ang < -90 else ang
        ax.text(mx + nx * 0.6, my + ny * 0.6, f"{e['id']}: {e['kind']}" + (f", setback {e['setback']:g} m" if "setback" in e else ""),
                ha="center", va="center", rotation=ang, fontsize=7)
    for road in site.get("roads", []):
        e = next(x for x in site["edges"] if x["id"] == road["edge"])
        a, c = b[e["a"]], b[e["b"]]
        L = math.dist(a, c)
        ux, uy = (c[0] - a[0]) / L, (c[1] - a[1]) / L
        nx, ny = uy, -ux
        w = road.get("width", 6.0)
        off = 1.2
        ring = [(a[0] + nx * off, a[1] + ny * off), (c[0] + nx * off, c[1] + ny * off),
                (c[0] + nx * (off + w), c[1] + ny * (off + w)), (a[0] + nx * (off + w), a[1] + ny * (off + w))]
        _poly(ax, ring, facecolor="#dddddd", edgecolor="none")
        ax.text(sum(p[0] for p in ring) / 4, sum(p[1] for p in ring) / 4, road.get("name", "road"),
                ha="center", va="center", color="#666666")
    for ap in site.get("access_points", []):
        x, y = ap["point"]
        ax.plot([x], [y], marker="^", color=ROUTE_COLOUR.get({"pedestrian": "guest", "vehicle": "family"}.get(ap["kind"], ap["kind"]), INK),
                ms=8)
        ax.text(x, y + 0.5, ap["id"].replace("AP-", ""), ha="center", fontsize=7)
    for t in site.get("trees", []):
        ax.add_patch(Circle(t["point"], t.get("canopy", 4) / 2, facecolor="#a9d18e", edgecolor="#5b8c3a", alpha=0.6))
    for ring in (unit or {}).get("shafts", []):
        _poly(ax, ring, facecolor="#ffffff", edgecolor=INK, lw=0.9, hatch="xx")
    for ring in (unit or {}).get("columns", []):
        _poly(ax, ring, facecolor="#555555", edgecolor=INK, lw=0.9)
    if unit:
        x, y = unit["entrance"]["point"]
        ax.plot([x], [y], marker="^", color=ROUTE_COLOUR["guest"], ms=8)
    _winds(ax, site)
    if unit:
        from .programme import unit_area
        return (f"Unit — {site.get('name', site.get('id', ''))}",
                f"Clear floor {unit_area(site):.1f} m² (less columns and shafts) · climate {site['climate']['zone']}")
    lot = g.polygon(b).area
    return (f"Site — {site.get('name', site.get('id', ''))}",
            f"Lot {lot:.0f} m² · buildable envelope (dashed) {env.area:.0f} m² · climate {site.get('climate', {}).get('zone', '?')}")


def _winds(ax, site):
    winds = site.get("climate", {}).get("prevailing_winds", [])
    if not winds:
        return
    xs = [p[0] for p in site["boundary"]]
    ys = [p[1] for p in site["boundary"]]
    cx, cy = min(xs) - 3.0, max(ys) - 2.0
    r = 1.6
    north = math.radians(site.get("north_deg", 0))
    for w in winds:
        a = math.radians(w["from_deg"]) + north
        sx, sy = cx + math.sin(a) * r, cy + math.cos(a) * r
        ax.add_patch(FancyArrowPatch((sx, sy), (cx, cy), arrowstyle="-|>", mutation_scale=10, color="#2c6fbb", lw=1))
        ax.text(sx + math.sin(a) * 0.6, sy + math.cos(a) * 0.6, w["season"].split(" (")[0], fontsize=6,
                color="#2c6fbb", ha="center", va="center")
    ax.text(cx, cy - r - 0.6, "prevailing winds", fontsize=6, ha="center", color="#2c6fbb")


# --------------------------------------------------------------------------- programme


def _rank(rooms, rid):
    zone = next(r["zone"] for r in rooms if r["id"] == rid)
    return [r["id"] for r in rooms if r["zone"] == zone].index(rid)


def _programme(ax, prog, ctx):
    rooms = prog["rooms"]
    columns = [z for z in ("public", "service", "private") if any(r["zone"] == z for r in rooms)]
    radius = {r["id"]: math.sqrt(r["area_net_m2"]["target"] / math.pi) for r in rooms}
    centre = {}
    col_w = 2.4 * max(radius.values())
    for ci, zone in enumerate(columns):
        y = 0.0
        for r in [x for x in rooms if x["zone"] == zone]:
            y -= radius[r["id"]]
            centre[r["id"]] = (ci * col_w, y)
            y -= radius[r["id"]] + 0.8
        ax.text(ci * col_w, 1.4, zone.upper(), ha="center", fontsize=9, fontweight="bold",
                color="#555555")
    adj = prog["adjacency"]
    styles = {"must_touch": dict(color="#3d8b37", lw=1.6, ls="-"),
              "prefer_near": dict(color="#888888", lw=0.9, ls="--")}
    for key, style in styles.items():
        for a, b in adj.get(key, []):
            if a in centre and b in centre:
                same_col = abs(centre[a][0] - centre[b][0]) < 1e-6
                adjacent = same_col and abs(_rank(rooms, a) - _rank(rooms, b)) == 1
                rad = 0.0 if adjacent else (0.6 if same_col else 0.25)
                ax.add_patch(FancyArrowPatch(centre[a], centre[b], arrowstyle="-", connectionstyle=f"arc3,rad={rad}",
                                             color=style["color"], lw=style["lw"], linestyle=style["ls"], zorder=1))
    edge = {"brief": "-", "type_pack": "--", "assumption": ":"}
    for r in rooms:
        c = centre[r["id"]]
        ax.add_patch(Circle(c, radius[r["id"]], facecolor=ZONE_FILL[r["zone"]], edgecolor=INK, lw=0.9,
                            ls=edge.get(r.get("requested_by"), "-"), zorder=2))
        ax.text(c[0], c[1] + 0.25, r["name"], ha="center", va="center", fontsize=7, zorder=3)
        ax.text(c[0], c[1] - 0.45, f"{round(r['area_net_m2']['target'], 1):g} m²", ha="center", va="center", fontsize=6,
                color="#555555", zorder=3)
    from matplotlib.lines import Line2D
    handles = [Line2D([], [], label=k.replace("_", " "), **v) for k, v in styles.items()]
    handles += [Line2D([], [], color=INK, ls=v, lw=0.9, label=f"from {k.replace('_', ' ')}") for k, v in edge.items()]
    ax.legend(handles=handles, loc="upper left", bbox_to_anchor=(1.0, 1.0), fontsize=6, frameon=False)
    names = {r["id"]: r["name"] for r in rooms}
    never = [f"{names.get(a, a)} – {names.get(b, b)}" for a, b in adj.get("never_touch", [])]
    if never:
        low = min(c[1] - radius[k] for k, c in centre.items())
        ax.text(-max(radius.values()), low - 1.0, "Must never touch:\n" + "\n".join(never), fontsize=7,
                color="#c0392b", va="top")
    cap = prog["capacity"]
    status = prog["checkpoint"]["status"].upper()
    return (f"Programme — {prog['project']['name']}  [{status}]",
            f"{len(rooms)} rooms · {cap['occupants']:g} occupants"
            + (f" · {cap['vehicles']} vehicles" if cap.get("vehicles") else "")
            + f" · net {round(prog['totals']['net_m2'], 1):g} m² · bubble area = target net area")


# --------------------------------------------------------------------------- zoning


def _zoning(ax, z, ctx):
    _site_outline(ax, ctx.get("site"))
    _poly(ax, z["envelope"]["polygon"], fill=False, edgecolor="#9a7b2f", lw=0.9, ls="--")
    names = {r["id"]: r["name"] for r in (ctx.get("programme") or {}).get("rooms", [])}
    grid = z["grid"]
    xs, ys = [grid["origin"][0]], [grid["origin"][1]]
    for s in grid["x_spans"]:
        xs.append(xs[-1] + s)
    for s in grid["y_spans"]:
        ys.append(ys[-1] + s)
    for i, x in enumerate(xs):
        _line(ax, [(x, ys[0] - 1.0), (x, ys[-1] + 1.0)], color="#999999", lw=0.5, ls="-.")
        ax.add_patch(Circle((x, ys[0] - 1.4), 0.4, fill=False, edgecolor="#999999", lw=0.5))
        ax.text(x, ys[0] - 1.4, (grid.get("x_labels") or [str(i + 1)] * len(xs))[i], ha="center", va="center", fontsize=6)
    for j, y in enumerate(ys):
        _line(ax, [(xs[0] - 1.0, y), (xs[-1] + 1.0, y)], color="#999999", lw=0.5, ls="-.")
        ax.add_patch(Circle((xs[0] - 1.4, y), 0.4, fill=False, edgecolor="#999999", lw=0.5))
        ax.text(xs[0] - 1.4, y, (grid.get("y_labels") or [chr(65 + j)] * len(ys))[j], ha="center", va="center", fontsize=6)
    for zone in z["zones"]:
        _poly(ax, zone["polygon"], facecolor=ZONE_FILL.get(zone["zone_class"], "#eeeeee"), edgecolor=INK, lw=0.8,
              hatch=None if zone["enclosed"] else "//", hatchcolor=HATCH)
        p = _label_point(zone["polygon"])
        label = ", ".join(names.get(r, r) for r in zone["room_ids"]) or zone["id"].replace("Z-", "").replace("-", " ").capitalize()
        ax.text(p.x, p.y + 0.18, label, ha="center", va="center", fontsize=7)
        ax.text(p.x, p.y - 0.3, f"{zone['area_m2']:.1f} m²", ha="center", va="center", fontsize=6, color="#555555")
    if z.get("spine"):
        _line(ax, z["spine"]["polyline"], color="#ffffff", lw=6, alpha=0.6, solid_capstyle="round")
        _line(ax, z["spine"]["polyline"], color="#777777", lw=1, ls=":")
    starts: dict[tuple[float, float], int] = {}  # routes that start at the same point: stack their labels
    for r in z.get("routes", []):
        pts = r["polyline"]
        col = ROUTE_COLOUR.get(r["name"], INK)
        _line(ax, pts, color=col, lw=1.4)
        ax.add_patch(FancyArrowPatch(pts[-2], pts[-1], arrowstyle="-|>", mutation_scale=10, color=col, lw=1.4))
        key = (round(pts[0][0], 1), round(pts[0][1], 1))
        n = starts[key] = starts.get(key, -1) + 1
        ax.text(pts[0][0], pts[0][1] - 0.5 - 0.4 * n, r["name"], color=col, ha="center", fontsize=7)
    for e in z.get("entries", []):
        ax.plot([e["point"][0]], [e["point"][1]], marker="D", color=INK, ms=5)
    from matplotlib.patches import Patch
    ax.legend(handles=[Patch(facecolor=c, edgecolor=INK, label=k) for k, c in ZONE_FILL.items()],
              loc="upper left", bbox_to_anchor=(1.0, 1.0), fontsize=6, frameon=False)
    used = sum(zone["area_m2"] for zone in z["zones"])
    return (f"Zoning — {z['archetype']} archetype",
            f"{len(z['zones'])} zones · {used:.1f} m² on a {z['envelope']['area_m2']:g} m² envelope · "
            f"grid {'/'.join(f'{s:g}' for s in grid['x_spans'])} × {'/'.join(f'{s:g}' for s in grid['y_spans'])} m · "
            f"module {z['module']['value']:g} m")


# --------------------------------------------------------------------------- plan


def _draw_plan(ax, plan, ctx, faded=False):
    classes = _zone_classes(ctx)
    walls = {w["id"]: w for w in plan["walls"]}
    alpha = 0.45 if faded else 1.0
    for r in plan["rooms"]:
        fill = ZONE_FILL.get(classes.get(r["zone_id"]), "#f2f2f2") if not faded else "#fafafa"
        _shape(ax, g.room_net(plan, r), facecolor=fill, edgecolor="none", alpha=0.55 if not faded else 1,
               hatch=None if r["enclosed"] else "//", hatchcolor=HATCH)
    _shape(ax, g.walls_solid(plan), facecolor=INK, edgecolor=INK, lw=0.3, alpha=alpha)
    for w in plan["walls"]:
        if w["type"] == "virtual":
            _line(ax, [w["a"], w["b"]], color="#999999", lw=0.6, ls=(0, (3, 3)))
    for win in plan["windows"]:
        for seg in g.window_symbol(win, walls[win["wall_id"]]):
            _line(ax, seg, color="#2c6fbb", lw=0.7, alpha=alpha)
    for d in plan["doors"]:
        sym = g.door_symbol(d, walls[d["wall_id"]])
        for leaf in sym["leaves"]:
            _line(ax, leaf, color=INK, lw=1.0, alpha=alpha)
        for arc in sym["arcs"]:
            _line(ax, arc, color=INK, lw=0.5, alpha=alpha)
        for panel in sym["panels"]:
            _poly(ax, panel, facecolor="white", edgecolor=INK, lw=0.8, alpha=alpha)
    for r in plan["rooms"]:
        net = g.room_net(plan, r)
        p = _label_point(g.ring_of(net)) if net.geom_type == "Polygon" else net.representative_point()
        name, size = r["name"], 7 if not faded else 6
        if net.bounds[2] - net.bounds[0] < 0.12 * len(name):  # too wide for the room: wrap and shrink
            name, size = name.replace(" ", "\n", 1), 6
        ax.text(p.x, p.y + (0.2 if not faded else 0.0), name, ha="center", va="center",
                fontsize=size, color=INK if not faded else "#999999", zorder=5, linespacing=0.9)
        if not faded:
            ax.text(p.x, p.y - 0.35, f"{r['area_net_m2']:.2f} m²", ha="center", va="center", fontsize=6,
                    color="#555555", zorder=5)


def _plan(ax, plan, ctx):
    _site_outline(ax, ctx.get("site"))
    _draw_plan(ax, plan, ctx)
    t = plan["totals"]
    return (f"Plan — {plan.get('building_type', '')}",
            f"{len(plan['rooms'])} rooms · {len(plan['walls'])} walls · {len(plan['doors'])} doors · "
            f"{len(plan['windows'])} windows · net {t['net_m2']:.1f} m² · gross {t['gross_m2']:.1f} m² · "
            f"net/gross {t['net_to_gross']:.2f}")


# --------------------------------------------------------------------------- interior


def _interior(ax, interior, ctx):
    plan = ctx.get("plan")
    if plan:
        _draw_plan(ax, plan, ctx, faded=True)
    for it in interior["items"]:
        fp = g.rect_footprint(it["insert"], it["w"], it["d"], it["rotation_deg"])
        ring = list(fp.exterior.coords)[:-1]
        if it["placeholder"]:
            _poly(ax, ring, facecolor="#fde2e0", edgecolor="#c0392b", lw=0.9, ls="--", zorder=4)
            _line(ax, [ring[0], ring[2]], color="#c0392b", lw=0.6, zorder=4)
            _line(ax, [ring[1], ring[3]], color="#c0392b", lw=0.6, zorder=4)
            ax.text(it["insert"][0], it["insert"][1] - it["d"] / 2 - 0.2, it["block"].replace("_", " "),
                    ha="center", fontsize=6, color="#c0392b", zorder=6)
        else:
            _poly(ax, ring, facecolor="white", edgecolor="#555555", lw=0.6, zorder=4)
            # front edge (local +y) drawn heavier so orientation is visible
            _line(ax, [ring[2], ring[3]], color="#555555", lw=1.4, zorder=4)
    n_ph = sum(1 for it in interior["items"] if it["placeholder"])
    return (f"Interior — {len(interior['items'])} items",
            f"{n_ph} placeholder(s) in red · {len(interior.get('warnings', []))} warning(s) · "
            f"heavy edge = front of each block")
