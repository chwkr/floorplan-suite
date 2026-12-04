# floorplan-suite

An open-source toolkit for architects that turns a brief into a furnished 2D floor plan in four separate stages. You can check each stage, edit it by hand or redraw it in CAD before the next stage runs. Every stage is a plain command (`fps`) that reads and writes JSON and AutoCAD-ready DXF. An AI agent (the Claude Code plugin) is optional: it reads your brief, runs the commands and explains the reports.

![The furnished 3-bedroom house example](examples/house-3bed-pipeline/previews/interior.png)

> **v0.1.0. A design aid, not a permit check.** Almost every rule value in v0.1 is *unverified* and is reported as a warning, never a pass. Read [DISCLAIMER.md](DISCLAIMER.md) before using any output beyond early design.

- [The four stages](#the-four-stages)
- [Install](#install)
- [Running fps without AI](#running-fps-without-ai)
- [Editing the JSON](#editing-the-json)
- [Opening the DXF](#opening-the-dxf)
- [The fps import round trip](#the-fps-import-round-trip)
- [Drawing your own zoning in Rhino or AutoCAD](#drawing-your-own-zoning-in-rhino-or-autocad)
- [Research packs](#research-packs)
- [v1 scope](#v1-scope)
- [Examples](#examples) · [Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md) · [Disclaimer](#disclaimer)

## The four stages

| Stage | Command | Reads | Writes |
|---|---|---|---|
| 0 Programme | `fps programme brief.json [--site site.json]` | the brief, the building-type pack and the code pack | `programme.json`: rooms, net areas, adjacency, routes, capacity, occupant load, sanitary and exit counts, **every assumption listed** |
| 1 Zoning | `fps zoning programme.json site.json [--variants 3]` | the **approved** programme and the site | `zoning.json` + `zoning.dxf`: buildable envelope, structural grid, one zone per room, entries, main spine, separated routes; up to N options |
| 2 Plan | `fps plan zoning.json` | a zoning, from stage 1 or drawn by you | `plan.json` + `plan.dxf`: walls by type, doors, windows, with the plan gates' safe fixes applied |
| 3 Interior | `fps interior plan.json` | a plan | `interior.json` + `interior.dxf`: the **furnished plan** |

After writing its file, each stage runs its **gates** (checks) and prints a short report:

- **PASS / FAIL** for checks against geometry or against verified values.
- **WARN** for checks against an *unverified* value, phrased "would pass" or "would fail". A key that a code pack lists as pending research is reported as "not judged".
- **FIXABLE** for safe automatic fixes such as mm rounding or snapping to the module. Nothing changes until you run `fps check --fix`.
- The report also lists every value that came from a parent pack or the benchmark.

The screenshots below are `fps preview` images of the 3-bedroom house example in [`examples/house-3bed-pipeline/`](examples/house-3bed-pipeline/).

### Stage 0: Programme

The brief becomes a list of rooms with target, minimum and maximum net areas, minimum dimensions and the furniture each room must hold. The list also covers which rooms must touch or never touch, separated guest, family and service routes, sanitary and exit counts, and every assumption made. The programme is a **checkpoint**: zoning will not run until you set `checkpoint.status` to `"approved"`, so a wrong capacity or a missing room is caught before any geometry exists.

![Programme: rooms by zone, areas and adjacency](examples/house-3bed-pipeline/previews/programme.png)

### Stage 1: Zoning

The programme is placed on the site, or inside a condo unit's fixed envelope, as one zone polygon per room on the structural grid and the 0.3 m planning module. Every option is trial-furnished before it is offered. Options whose furniture cannot fit are listed last and marked "Not furnishable". There are three archetypes: `linear` for houses, `unit_facade` for condo units and `front_back` for shops.

![Zoning: zones, grid, entries and routes](examples/house-3bed-pipeline/previews/zoning.png)

### Stage 2: Plan

Zones become walls (external, internal, partition, or `virtual` for open edges), doors on shared walls and windows on external walls according to the site's climate strategy. The plan gates then check reachability, private access, door swings, room fit, habitable and bathroom windows, corridor width and exits. They apply the fixes that are safe.

![Plan: walls, doors and windows](examples/house-3bed-pipeline/previews/plan.png)

### Stage 3: Interior

Each room gets the furniture and fixtures its programme requires, from the block libraries in `packs/blocks/`, with their clearance zones. The interior gates check that everything fits, doors stay clear, no tall furniture covers a window, cars face the road and walking paths stay open. A block missing from the library is drawn as a dimensioned red placeholder and reported. Nothing is left out silently.

![Interior: the furnished plan](examples/house-3bed-pipeline/previews/interior.png)

The same four stages for a 2-bedroom condo unit and a 60 m² shop:

| Condo unit, 72 m² (`unit_facade`) | Shop, 6 × 16 m lot (`front_back`) |
|---|---|
| ![condo](examples/condo-2bed-pipeline/previews/interior.png) | ![shop](examples/shop-small-pipeline/previews/interior.png) |

## Install

You need Python 3.11 or later.

### The fps command (pip)

```bash
python -m venv fps-env
fps-env/bin/pip install "git+https://github.com/chwkr/floorplan-suite@v0.1.0"
fps-env/bin/fps --version          # fps 0.1.0 (schema 0.2.0)
fps-env/bin/fps pack list          # the packs that ship with it
```

On Windows the commands are in `fps-env\Scripts\` instead of `fps-env/bin/`. The building-type, code and furniture packs ship with the package. To add your own packs, point `FPS_PACKS` at a folder laid out like [`packs/`](packs/).

To work on the code, packs or evals, clone the repository and install it editable:

```bash
git clone https://github.com/chwkr/floorplan-suite && cd floorplan-suite
python -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/python -m pytest
```

### The Claude Code plugin

The plugin adds six skills: a router, one skill per stage and `pack-research`. It needs the `fps` command above on your `PATH`, or in a `.venv` in your project. In Claude Code:

```
/plugin marketplace add chwkr/floorplan-suite
/plugin install floorplan-suite@floorplan-suite
```

Then ask in plain English or Thai, for example "lay out a 3-bedroom single-storey house on my 15 × 20 m lot", "ช่วยออกแบบแปลนบ้านชั้นเดียว 3 ห้องนอน" or "plan my 60 m² shop". The agent writes `brief.json` from your words, runs the stages, stops at the programme checkpoint for your approval and explains each report. It never writes a dimension or rule itself: every value comes from the packs.

If you also have an older floor-plan skill installed (for example `floorplan-designer`), disable it so the two don't compete for the same requests.

## Running fps without AI

Everything the plugin does is a plain `fps` command, so you can run the whole pipeline yourself:

```bash
mkdir my-house && cd my-house
# start from the example brief and site, or write your own (see "Editing the JSON")
curl -LO https://raw.githubusercontent.com/chwkr/floorplan-suite/v0.1.0/examples/house-3bed/brief.json
curl -LO https://raw.githubusercontent.com/chwkr/floorplan-suite/v0.1.0/examples/house-3bed/site.json

fps programme brief.json --site site.json      # -> programme.json (checkpoint: draft)
#   review programme.json, then set "checkpoint": {"status": "approved", ...}
fps zoning programme.json site.json --variants 3   # -> zoning.json, zoning-option-2.json, ... + DXFs
fps plan zoning.json                           # -> plan.json + plan.dxf
fps interior plan.json                         # -> interior.json + interior.dxf

fps check interior.json                        # re-run a stage's gates at any time
fps preview --format png -o previews programme.json zoning.json plan.json interior.json
```

| Command | What it does |
|---|---|
| `fps check <file.json> [--fix]` | runs a stage's gates and prints the report; `--fix` applies the safe fixes and saves |
| `fps preview <files> [--format svg\|png] [-o folder]` | draws any stage file to SVG or PNG |
| `fps import <drawing.dxf>` | reads an edited `plan.dxf` back into `plan.json`, or a zone drawing into `zoning.json` |
| `fps migrate <file.json> [--write]` | upgrades an older file to the current schema (dry run unless `--write`) |
| `fps pack list \| keys \| validate \| table \| activate` | lists, checks and reviews packs |
| `fps eval` | runs the eval set in `evals/` (in a clone) and prints the pass rate per stage |

To use an option other than option 1, copy it over `zoning.json` (for example `cp zoning-option-2.json zoning.json`). Then run `fps plan` again.

A stage re-runs only from its input file. If you change the programme, re-run zoning, plan and interior. If you change only the furniture, re-run interior.

## Editing the JSON

Every file is plain JSON with a `schema_version`. Lengths are in metres to mm precision, areas in m² and angles in degrees. The schemas are in [`src/floorplan_suite/schema/`](src/floorplan_suite/schema/). After a hand edit, run `fps check <file> --fix`. It reports anything inconsistent and repairs what is safe to repair.

| File | What you would typically edit |
|---|---|
| `brief.json` | `building_type`, `packs` (`type`, `code`), `rooms` (room type, count, ids, names), `excluded` rooms, `capacity` (occupants, vehicles), `area` (a stated total: `basis`, `min_m2`, `max_m2`), `notes` |
| `site.json` | `boundary` (lot polygon), `north_deg`, `edges` (each with its `setback`), `roads`, `access_points`, `climate` (zone, prevailing winds, strategies). A condo unit uses `envelope_type: unit` with its boundary, columns, shafts, entrance and facade side |
| `programme.json` | a room's `area_net_m2` target, min and max, `min_dims`, `required_blocks`, the adjacency pairs, then **`checkpoint.status: "approved"`** |
| `zoning.json` | zone polygons if you prefer numbers to drawing. It is usually easier to edit `zoning.dxf` and import it |
| `plan.json` / `interior.json` | edit the DXF instead and use `fps import` (below), so walls, openings and rooms stay consistent |

Ids are stable: rooms are `R-…`, zones `Z-…`, walls `W-…`, doors `D-…`, windows `G-…` and furniture `F-…`. Keep them when you edit.

## Opening the DXF

`zoning.dxf`, `plan.dxf` and `interior.dxf` open in AutoCAD, BricsCAD, Rhino, DraftSight, LibreCAD or any CAD app that reads DXF R2018. They are in **millimetres** (`$INSUNITS = 4`), drawn at 1:100 with text sized for it, on AIA-style `A-` layers. Each furnished example is committed, so you can open one without installing anything: [`examples/house-3bed-pipeline/interior.dxf`](examples/house-3bed-pipeline/interior.dxf).

![interior.dxf opened in a CAD app](docs/img/house-interior-dxf.png)

| Layer | Holds | Edit it? |
|---|---|---|
| `A-WALL-CNTR-EXTR` / `-INTR` / `-PRTN` / `-VIRT` | wall **centrelines**, one LINE per wall; the layer is the wall type | **Yes.** This is the plan: rooms are the closed cells these lines form. STRETCH a wall together with the ends that meet it and its openings. Move a line to another layer to change its type. These lines don't print |
| `A-WALL`, `A-WALL-PATT` | wall outlines and solid hatch | No: they are redrawn from the centrelines |
| `A-DOOR`, `A-GLAZ` | door and window blocks with attributes (ID, KIND, WIDTH, HEIGHT or SILL/HEAD, WALL) | **Yes.** Slide them along their wall; MIRROR a door to change its hinge side or swing |
| `A-AREA`, `A-AREA-IDEN` | room boundaries (not printed), room name and net area | Edit the name label to rename a room; the area is recalculated |
| `A-FURN`, `A-FLOR-FIXT`, `A-FURN-PLHD` | furniture, plumbing and kitchen fixtures, placeholders | Yes |
| `Z-<ZONE>` | zone polylines in a zoning drawing | Yes |
| `S-GRID`, `C-PROP`, `A-SITE-ENVL`, `A-ANNO-ROUT` | grid, lot boundary, buildable envelope, routes | Reference only |

Each entity's id is stored in DXF XDATA, and file-level data (refs, wall types, assumptions) is kept in the drawing, so a moved wall stays the same wall and a round trip loses nothing.

## The fps import round trip

Edit `plan.dxf` in CAD, save it as DXF (R2018 or later, still in mm), then:

```bash
fps import plan.dxf       # -> plan.json, with a list of what changed
fps interior plan.json    # re-furnish the edited plan
```

`fps import` lists every change against the `plan.json` it replaces, for example:

```
plan.dxf -> plan.json: 38 walls, 12 rooms, 11 doors, 11 windows
  1 change(s) from the plan.json it replaces:
    door D-01: offset 2.550 -> 2.250 m in W-003
```

It then runs the plan gates on the result. Anything it cannot interpret is an error, such as a door slid over a window (`ERROR G-06 overlaps D-01 in W-003`) or a wall that no longer closes a room. The errors are listed and **nothing is written**, so a bad edit never replaces a good plan. Don't re-run `fps plan` after editing the DXF: it would rebuild the plan from the zoning and overwrite your edits.

## Drawing your own zoning in Rhino or AutoCAD

You can skip stage 1 and draw the zoning yourself. In any CAD app, in millimetres:

1. Draw **one closed polyline per room** on a layer named `Z-<ROOM>`. `<ROOM>` is the room id without `R-` (`Z-BED2`, `Z-THAI-KITCHEN`), or a room type the programme has only once (`Z-LAUNDRY`). Draw the corridor on `Z-CORRIDOR`. Polygons are **wall centrelines**; keep them on the 0.3 m module from the grid origin.
2. Draw an **open polyline** on `Z-SPINE` for the main circulation.
3. Place a **POINT** on `Z-ENTRY-MAIN` on the edge of the zone it enters. Add `Z-ENTRY-VEHICLE` and `Z-ENTRY-SERVICE` where the programme has those entries.
4. Save as DXF and import it with the approved programme and the site:

```bash
fps import zones.dxf --programme programme.json --site site.json -o zoning.json
fps plan zoning.json
fps interior plan.json
```

`fps import` works out the rest (envelope, module, rooms per zone) from the programme, site and packs. Anything missing or ambiguous is listed instead of guessed, for example `R-laundry: no zone drawn`, `Z-GYM: no room in the programme` or `2 rooms of this type`. The zoning gates then run on your drawing just as on a generated one.

In Rhino, use `Polyline` with `Close`, put each curve on its `Z-…` layer, use `Point` for the entries and export to DXF with a scheme that writes curves as polylines. In AutoCAD, use `PLINE … C` and `POINT`. Lightweight and 2D polylines are both read, and the drawing's units (`$INSUNITS`: mm, cm, m, inches or feet) are converted. A drawing with no units set is refused with a message rather than guessed. [`examples/own-zoning/`](examples/own-zoning/) is a worked example: `zones.dxf` was drawn without fps (the house layout mirrored east-west, written by [`tools/make_own_zoning_example.py`](tools/make_own_zoning_example.py)) and taken through import, plan and interior.

![A hand-drawn zoning, furnished](examples/own-zoning/previews/interior.png)

## Research packs

Rules and dimensions are never hard-coded. They live in YAML **packs**, and every value carries a `source`, a `url` and a `status` (`code`, `secondary` or `unverified`):

- **Type packs** (`packs/types/`): what a building type needs. They hold required and optional rooms, area rules, zones, `must_touch` and `never_touch` pairs, routes, archetypes and the furniture each room must hold. `house` and `condo-unit` extend `residential`; `shop` extends `retail`.
- **Code packs** (`packs/codes/`): what a jurisdiction allows, each rule with `applies_to` building and room types. `th-mr55` (Thailand, the default) and `ibc-2021` are included.
- **Benchmark** (`packs/base/benchmark.yaml`): ergonomics, clearances, wall thicknesses and furniture-driven minimum room sizes.
- **Blocks** (`packs/blocks/`): furniture and fixtures with clearance zones.

Lookups go from the child pack to its parent, then to the benchmark, and reports name every value that fell through. The `pack-research` skill drafts a new code or type pack from official sources into `packs/drafts/`, with a review table. A draft is never used until you review it and run `fps pack activate`. Drafts for England (`uk-england`) and terraced houses (`townhouse`) are included, unreviewed. See [CONTRIBUTING.md](CONTRIBUTING.md).

## v1 scope

- **Single-storey, low-rise only.** No stairs, lifts or upper floors. Multi-storey is planned for v2.
- **Building types:** house (`linear` archetype), condo unit inside a fixed envelope (`unit_facade`) and small shop on a street lot (`front_back`). Studios (no bedroom) are not covered.
- **Geometry:** a rectangular, axis-aligned buildable envelope, one open room at most (a carport), orthogonal walls on a 0.3 m module.
- **Codes:** Thailand (`th-mr55`) and IBC 2021 starter packs. Nearly every value is **unverified**, and some egress keys are pending research ("not judged").
- **Not included:** structure, MEP, sections, elevations, 3D, renderings, site masterplans, and auditing a drawing fps didn't make. Anything outside scope is refused with a message, never guessed.
- **Known quality limits**, which the eval set tracks ([`examples/eval/`](examples/eval/)):
  - houses on the `linear` archetype often size the private wing larger than the programme ("zone_areas would fail");
  - the condo example has no window wall for two rooms on its 8.4 m facade, and its second bedroom cannot fit a double bed with clearances;
  - the shop's exit and door-swing checks wait for Thai fire-code research.

## Examples

| Folder | What it is |
|---|---|
| [`examples/house-3bed-pipeline/`](examples/house-3bed-pipeline/) | 3-bed house, 15 × 20 m lot: every stage's JSON and DXF, three zoning options, previews, `run.txt` (what each command printed) and `check.txt` (the gate reports) |
| [`examples/condo-2bed-pipeline/`](examples/condo-2bed-pipeline/) | 2-bed condo unit, 72 m² envelope; the same files, with its failing gate left in |
| [`examples/shop-small-pipeline/`](examples/shop-small-pipeline/) | 60 m² shop on a 6 × 16 m lot; the same files |
| [`examples/own-zoning/`](examples/own-zoning/) | a zoning drawn outside fps (`zones.dxf`), imported, planned and furnished |
| [`examples/house-3bed/`](examples/house-3bed/) | a hand-designed reference file for each stage, used by the tests |
| [`examples/eval/`](examples/eval/) | the latest `fps eval` run: printed summary, `summary.csv` and the contact sheet |

In every example the programme checkpoint was approved by the generating script so that the later stages could run. **No architect has reviewed it.** Regenerate the pipeline examples with `tools/make_pipeline_example.py` (the commands are in its docstring); a test fails if a committed example is out of date.

## Repository layout

```
src/floorplan_suite/   the fps CLI and all logic: schemas, packs, geometry, DXF, gates, import, evals (no AI)
packs/                 types/, codes/, base/, blocks/, drafts/ (also shipped inside the wheel)
skills/                thin SKILL.md files for the Claude Code plugin: a router, one per stage, pack-research
.claude-plugin/        plugin and marketplace manifests
examples/              worked examples (above)
evals/                 fps eval set: briefs, sites, expected gate outcomes, baseline
plugin-evals/          skill-trigger cases for `claude plugin eval` (English and Thai)
tools/                 example generators
docs/                  design notes and images
tests/
```

## Disclaimer

floorplan-suite is a **design aid**. It is **not** a building-permit compliance check, and it does not replace a licensed architect or engineer, or the authority having jurisdiction. Packs store values and citations, not code text. v0.1 values are almost all **unverified**, and unverified values are only ever warnings. Codes change and are adopted locally with amendments. You are responsible for verifying every value and drawing before any use for permits, tender or construction. The full text is in [DISCLAIMER.md](DISCLAIMER.md).

License: [MIT](LICENSE).
