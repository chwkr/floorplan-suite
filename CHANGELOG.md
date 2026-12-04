# Changelog

All notable changes to floorplan-suite. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow [Semantic Versioning](https://semver.org/). The stage-file schema has its own version (`schema_version`); `fps migrate` upgrades older files.

## [Unreleased]

## [0.1.0] - 2026-12-05

The first public release: brief to furnished 2D floor plan in four re-runnable stages, for single-storey, low-rise buildings. Stage files use schema 0.2.0.

### Stages
- **`fps programme`** (stage 0): brief to `programme.json`. It covers rooms with net area ranges and minimum dimensions, adjacency, separated routes, capacity, occupant load, and sanitary and exit counts, with every assumption listed. Room targets scale to a stated total (within 5 %). The programme is a checkpoint that zoning won't pass until it is approved.
- **`fps zoning`** (stage 1): zone polygons on the structural grid and 0.3 m module, with entries, spine and routes, and up to N options, each trial-furnished. There are three archetypes: `linear` (house), `unit_facade` (condo unit in a fixed envelope) and `front_back` (shop on a street lot). Zonefix moves walls to bring zone areas within tolerance.
- **`fps plan`** (stage 2): walls by hierarchy (external, internal, partition, virtual), doors and windows placed by climate strategy, and plan gates with safe auto-fixes. The gates check reachability, private access, door swings, room fit, habitable and bathroom windows, corridor width, exits, and unit and street rules.
- **`fps interior`** (stage 3): the furnished plan from the block libraries, with clearance zones. Interior gates check fit, required blocks, clear doors and windows, car direction, chair layout and walking paths. A missing block is drawn as a placeholder and reported.

### CAD
- AutoCAD-ready DXF R2018 in mm at 1:100 on `A-` layers, with door and window blocks and attributes, and stable ids in XDATA.
- **`fps import`**: an edited `plan.dxf` goes back into `plan.json` with a list of what changed. A zone drawing on `Z-<ROOM>` layers, made in any CAD app (lightweight or 2D polylines, any of mm, cm, m, in or ft), becomes `zoning.json`. Anything ambiguous is reported and nothing is written.

### Packs
- Type packs `residential`, `house`, `condo-unit`, `retail` and `shop`; code packs `th-mr55` (Thailand, the default) and `ibc-2021`; the benchmark; block libraries `residential-blocks`, `condo-blocks` and `retail`. Every value has a source and a status, and unverified values are only warnings.
- **`fps pack list | keys | validate | table | activate`**, and the `pack-research` skill, which writes draft packs and a review table. Drafts `uk-england` (code) and `townhouse` (type) are included, unreviewed.
- The packs ship inside the wheel, so `pip install` works without a clone. `FPS_PACKS` adds your own.

### Tools
- `fps check [--fix]`, `fps preview` (SVG and PNG), `fps migrate`.
- **`fps eval`**: 24 cases across house, condo unit, shop and townhouse, with expected gate outcomes per stage, known issues, design metrics, architect scores, a contact sheet and a baseline for CI.

### Claude Code plugin
- Skills: the `floorplan` router, `fps-programme`, `fps-zoning`, `fps-plan`, `fps-interior` and `pack-research`, with English and Thai trigger cases in `plugin-evals/`. They replace the earlier single `floorplan-designer` skill.
- A marketplace manifest, so the plugin installs with `/plugin marketplace add chwkr/floorplan-suite`.

### Examples and docs
- Full pipeline examples for a house, a condo unit and a shop (JSON, DXF, previews and gate reports), a zoning drawn outside fps, and the latest eval run.
- README for architects, CONTRIBUTING (packs, the review-table rule, evals) and DISCLAIMER.

### Known limits
- Single-storey only. Rectangular, axis-aligned envelopes. One open room at most.
- Almost every pack value is unverified, and some Thai egress keys are pending research ("not judged").
- `linear` houses often oversize the private wing ("zone_areas would fail"). In the condo example two rooms get no facade window and the second bedroom can't fit a double bed. All of these are tracked as known issues in the eval set.

[Unreleased]: https://github.com/chwkr/floorplan-suite/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/chwkr/floorplan-suite/releases/tag/v0.1.0
