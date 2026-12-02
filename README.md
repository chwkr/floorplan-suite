# floorplan-suite

An open-source toolkit for architects and urban designers. It turns an architectural brief into a furnished 2D floor plan in four separate stages that you can re-run one at a time. You check, hand-edit or redraw each stage's output in CAD before the next stage runs.

> **Status: thin slice (v0.1 in progress).** The four stage commands run end to end for single-storey houses, with one zoning archetype (`linear`) on rectangular lots. Schemas, research packs, DXF read/write, CAD import, previews, gate checks, migration and an eval set exist. Deeper stages and more building types come next. See [DISCLAIMER.md](DISCLAIMER.md): this is a design aid, not a permit compliance check.

## The four stages

| Stage | Command | Reads | Writes |
|---|---|---|---|
| 0 Programme | `fps programme brief.json [--site site.json]` | `brief.json` (the brief in structured form) + building-type pack + code pack | `programme.json`: rooms, net areas, adjacency, routes, capacity, occupant load, sanitary and exit counts, **every assumption listed** |
| 1 Zoning | `fps zoning programme.json site.json [--private-side west] [--variants 3]` | `programme.json` + `site.json` + code pack | `zoning.json`: buildable envelope, structural grid, zone polygons, entries, main spine, guest / family / service routes |
| 2 Plan | `fps plan zoning.json` | `zoning.json` (from stage 1, or your own zone drawing through `fps import`) | `plan.json` + `plan.dxf`: walls, doors, windows, circulation, with the plan gates' safe fixes applied (access, egress, room fit, windows) |
| 3 Interior | `fps interior plan.json` | `plan.json` | `interior.json` + `interior.dxf`: the **furnished plan** (walls, openings, furniture and fixtures) |

Other commands:
- `fps check <file.json> [--fix]`: runs the gates for a stage and prints a short plain-language report (works now).
  - **pass / fail** for checks against geometry or verified values;
  - **warn** for checks against an *unverified* value, phrased "would pass" or "would fail" (the CLI lists the
    "would pass" ones on one line), or "not judged" where a code pack lists the key as pending research;
  - **fixable** for safe automatic fixes (mm rounding, snapping a vertex less than 5 cm off the module). Nothing changes until you add `--fix`.
  - The report lists every value that came from a parent pack or the benchmark.
- `fps preview <file.json> [--format svg|png] [-o folder]`: draws any stage file, loading the files it refers to (works now).
- `fps migrate <file.json> [--write]`: upgrades old files to the current schema; dry run unless `--write` (works now; no steps yet, 0.1.0 is the first schema).
- `fps import plan.dxf`: reads an edited drawing back into `plan.json` and lists what changed, so your CAD edits survive re-running `fps interior`. `fps plan` would overwrite them. Anything it cannot interpret is an error: it is listed and nothing is written.
- `fps import zones.dxf [--programme …] [--site …]`: a zone drawing on `Z-<ROOM>` layers becomes `zoning.json` (see "Drawing your own zones").
- `fps eval`: runs the eval set in `evals/` and prints the pass rate per stage (see [evals/README.md](evals/README.md)).
- `fps pack`: lists and validates packs.

Each stage command writes its file, prints a short summary and runs that stage's gates. The agent's part (in `skills/`) is judgement: reading the brief into `brief.json`, choosing the archetype and which side the private wing takes, and explaining the reports.

**Stage 0 covers house, condo unit and shop.** It scales room targets inside their ranges to a stated total (within 5 %), checks required rooms, sums, fixtures and the site, and lists every assumption; `fps check --fix` repairs hand edits. A condo unit starts from a fixed envelope in `site.json` (`envelope_type: unit`: boundary, columns, shafts, entrance, facade or balcony side), which sets its total area; a shop needs a road edge. Stages 1-3 are houses only: zoning refuses the other two, because it has no archetype for them yet. Studios (no bedroom) are not covered.

**v0.1 limits.** Zoning has one archetype, `linear`: public rooms at the road front, a private wing behind on one side, service rooms behind the public rooms on the other side, and a corridor between them. The corridor is open to the living and dining rooms. A layout is accepted only if every room gets a door, every habitable room a window, bathrooms get an outside wall where the programme allows, no tall furniture stands in front of a window, and all the required furniture fits; the carport is no wider than its cars need. It needs a rectangular, axis-aligned buildable envelope and at most one open room (a carport). Everything else is refused with a message, never guessed.

**The programme is a checkpoint.** Zoning will not run until you set `checkpoint.status` to `approved` in `programme.json`. Wrong capacity or a missing room gets caught before any geometry is drawn.

## Conventions

- **Units.** Lengths are in metres to mm precision, areas in m², angles in degrees. DXF output is in millimetres at 1:100, uses AutoCAD `A-` layers and is saved as DXF R2018.
- **Zone and room polygons are wall centrelines.** Programme areas are *net usable*. The plan reports both net (inside wall faces) and gross.
- **Planning module.** Building geometry snaps to a 0.3 m module measured from the structural grid origin. Grid spans come from the type pack. The surveyed lot boundary is never snapped.
- **Wall hierarchy.** Walls are external, internal or partition, each with a fixed thickness from the packs. Open edges, such as living to dining or the open sides of a carport, are `virtual` walls with zero thickness, so every room boundary stays closed.
- **Stable ids.** Rooms are `R-…`, doors `D-…`, windows `G-…`, walls `W-…` and furniture `F-…`. Ids are written to DXF XDATA, so a moved wall stays the same wall. Doors and windows are DXF blocks with attributes.
- **Climate.** `site.json` carries a climate profile (zone, prevailing winds, strategies such as shading and cross-ventilation). It drives orientation and window placement.
- **Versioning.** Every JSON file has `schema_version` and every pack has `pack_version`.

## Editing the DXF

| Layer | Holds | Edit it? |
|---|---|---|
| `A-WALL-CNTR-EXTR` / `-INTR` / `-PRTN` / `-VIRT` | wall **centrelines** (one LINE per wall); the layer is the wall type | **Yes.** This is the plan: rooms are the closed cells these lines form. STRETCH a wall with the ends that meet it and its openings; a straight wall between two others can just be moved. Move a line to another layer to change its type. These lines don't print. |
| `A-WALL`, `A-WALL-PATT` | wall outlines and solid hatch | No: redrawn from the centrelines on every export; import says so if they differ |
| `A-DOOR`, `A-GLAZ` | door and window blocks with attributes (ID, KIND, WIDTH, HEIGHT or SILL/HEAD, WALL) | **Yes.** Slide them along their wall; MIRROR a door to change its hinge side or swing |
| `A-AREA`, `A-AREA-IDEN` | room boundaries (on the wall centrelines, not printed) and room name + net area | The boundary carries the room's id; its shape is taken from the walls. Edit the name label to rename the room; the area label is redrawn |
| `A-FURN`, `A-FLOR-FIXT`, `A-FURN-PLHD` | furniture, plumbing and kitchen fixtures, placeholders for missing blocks | Yes |
| `Z-<ZONE>` (e.g. `Z-LIVING`) | zone polylines in a zoning drawing; also how you sketch your own zones | Yes |
| `S-GRID`, `C-PROP`, `A-SITE-ENVL`, `A-ANNO-ROUT` | grid, lot boundary, buildable envelope, routes | Reference only |

**Drawing your own zones.** Draw one closed polyline per room on `Z-<ROOM>`: the room id without `R-` (`Z-BED2`, `Z-THAI-KITCHEN`) or a room type the programme has once (`Z-LAUNDRY`); the corridor on `Z-CORRIDOR`. Add an open polyline on `Z-SPINE` for the main circulation and a POINT on `Z-ENTRY-MAIN` (also `-VEHICLE`, `-SERVICE`) on the edge of the zone it enters. `fps import` derives the rest from the programme, site and packs, and lists anything missing or ambiguous instead of filling it in. `fps zoning` also writes an editable `zoning.dxf`.

Drawings are in millimetres, DXF R2018, with text sized for 1:100. File-level data such as refs, wall types and assumptions is kept in the DXF, so a round trip loses nothing.

## Research packs

A **type pack** (`packs/types/`) says what a building needs:
- required and optional rooms;
- area rules per room (per room, per occupant, per vehicle or as a ratio);
- public, private and service zones;
- `must_touch` and `never_touch` pairs;
- separated routes and archetypes;
- a block library and required furniture per room.

`house` extends `residential` and lists only what differs. Precedents are added only by the pack-research step, with real sources.

A **code pack** (`packs/codes/`) says what a jurisdiction allows. `th-mr55` (Thailand, default) and `ibc-2021` are included. Every rule has:
- a value and a unit;
- `applies_to: {building_types, room_types}`, so a house rule can never fire on a shop;
- a source, a url and a status (`code | secondary | unverified`).

`packs/base/benchmark.yaml` holds ergonomics, furniture clearances, wall thicknesses and **furniture-driven minimum room dimensions**, so stage 2 can tell whether a room is too small for its furniture. `packs/blocks/` holds furniture and fixture blocks with clearance zones (`residential-blocks`, `condo-blocks`, `retail`). A missing block becomes a dimensioned placeholder plus a warning.

Lookups run child pack, then parent pack, then benchmark. Reports name every value that came from a parent or the benchmark. **Unverified values are warnings, never pass or fail.** In v0.1 almost every value is unverified: every code value, and every benchmark and block value except the suite's own conventions (0.3 m planning module, its snap tolerance, the 5 % area tolerance). A value becomes `benchmark` only when its citation is filled in, and a derived value is never stronger than its inputs. Review the packs (or run pack-research) before relying on them.

## Worked examples

`examples/house-3bed-pipeline/` is what the four commands produce from `examples/house-3bed/brief.json` and `site.json` (re-run with `.venv/bin/python tools/make_pipeline_example.py`). It includes three zoning options; `plan.dxf` and the furnished `interior.dxf` are written next to them when you run the script (they are not committed). Its programme was approved by the script, not reviewed. Zoning checks every option by trial-furnishing it and deepens rooms whose furniture does not fit; options that still cannot be furnished are listed last and marked "Not furnishable".


`examples/house-3bed/` holds the brief plus one hand-written file per stage for a single-storey 3-bedroom family house on a 15 × 20 m lot with the road on the south. It has:
- living/dining;
- a kitchen with a Thai wet kitchen behind it;
- a master bedroom with en-suite, two more bedrooms and a shared bathroom;
- a laundry with a service door;
- a two-car carport.

The layout is designed by hand in `tools/make_house_example.py`; every dimension, area rule and status in it comes from the packs. Edit the layout there and re-run `.venv/bin/python tools/make_house_example.py`. A test fails if the committed example and the script disagree.

## Install

```bash
python -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/fps --help
.venv/bin/python -m pytest

# try it on the worked example
.venv/bin/fps check examples/house-3bed/*.json
.venv/bin/fps preview examples/house-3bed-pipeline/*.json -o out/previews

# or run the pipeline yourself
.venv/bin/fps programme examples/house-3bed/brief.json -o work/programme.json
#   ...review work/programme.json, set checkpoint.status to "approved"...
.venv/bin/fps zoning work/programme.json examples/house-3bed/site.json --variants 3
.venv/bin/fps plan work/zoning.json
.venv/bin/fps interior work/plan.json
```

## Layout

```
src/floorplan_suite/   core: CLI, schemas, packs, geometry, dxf_io, preview, gates, reconcile, importer, evals, migrate (works with no AI at all)
packs/                 types/, codes/, base/benchmark.yaml, blocks/
examples/              one file per stage, per building type
skills/                thin SKILL.md files for agents: a router plus one per stage
adapters/              AGENTS.md / MCP server (later phase)
.claude-plugin/        Claude Code plugin manifest
evals/                 eval briefs, sites, expectations, scores and baseline
tools/                 maintenance scripts (example generator)
out/                   your previews and exports (not committed)
tests/
```

v1 scope: single-storey, low-rise, orthogonal or simple angled geometry. Multi-storey is v2.

License: MIT.
