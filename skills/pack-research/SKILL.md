---
name: pack-research
description: Researches ONE jurisdiction's building rules (code mode -> packs/codes/<id>.yaml) or ONE building type with 3-5 built precedents (type mode -> packs/types/<id>.yaml) for floorplan-suite, from official and published sources, into a draft pack the user reviews before it is used. Use when a design needs a country, city or building type floorplan-suite has no pack for ("add UK rules", "support townhouses", "เพิ่มกฎหมายอาคารญี่ปุ่น").
---

# pack-research

Produces a **draft** pack in `packs/drafts/`, plus a review table. A draft is never used by a design run
unless `--drafts` or `FPS_DRAFTS=1` is set, or an eval case says `drafts: true`. Only the user activates
it, after reviewing it.

Packs are written into the floorplan-suite repository, so this needs a clone with `pip install -e .`. With
fps installed from pip, write the draft under a folder of your own and point `FPS_PACKS` at it.

## Modes

| mode | input | output | `extends:` |
|---|---|---|---|
| code | one jurisdiction (country, optionally city) | `packs/drafts/codes/<id>.yaml` | the closest existing code pack (`fps pack list`); a city extends its country |
| type | one building type | `packs/drafts/types/<id>.yaml` with 3-5 `precedents` | the closest existing type pack, often an abstract parent (residential, retail) |

## Steps

1. **List the keys first.** Research only what a stage reads:
   - code: `fps pack keys --code <parent> --building-type <bt>` (one run per building type you cover);
   - type: `fps pack keys type` (sections), and read the parent pack.
2. **Research each key from official text.** Fetch the document and read the number in it. For a PDF,
   save it and extract the text. Record for each value:
   - `value`, `unit`, `source` (document, edition, clause or table), `url` (the page you read), and `status`:
     - `code`: the number appears in the official document at that url;
     - `secondary`: from a published secondary source at that url;
     - `unverified`: anything else, with `url: null`.
   - Never invent a value, and never fill one from memory.
3. **Decide every key the parent would otherwise supply.** For each, either:
   - give a cited value for this jurisdiction;
   - list it under `not_regulated` (key, applies_to, note, source, url, status), when the documents show
     this jurisdiction does not regulate it for these building types;
   - list it under `pending_research` (key, applies_to, note), when it is regulated but the value is not
     yet found;
   - or leave it inherited on purpose and say so in the review.
   A key listed as not regulated or pending is never taken from the parent.
4. **Type mode extras.**
   - Precedents: 3-5 built projects, each a page you fetched (name, architect, year, location, principle,
     source, url). Take a planning principle, never a traced plan. If a precedent breaks v1 scope (for
     example, multi-storey), take only a principle that works within it.
   - Areas, adjacency, zones, routes and archetypes: restate only what differs from the parent.
   - A value without a source stays inherited rather than invented.
5. **Write the draft and validate it.** Run `fps pack validate <kind> <id>`. It checks:
   - the schema, before and after inheritance;
   - the `extends` chain;
   - that `code`/`secondary` values have a url;
   - keys the stages read that nothing supplies;
   - for a type pack, its rooms, zones, adjacency and precedent count.
   Fix every ERROR. Explain every WARN in the review.
6. **Show the review table and stop.** Print the table with `fps pack table <kind> <id>
   [--building-type <bt>]` (columns: key, value, source, status, from). Show the fallback report too:
   `fps pack keys --code <id> --type <type> --building-type <bt>` (FALLBACK rows come from a parent or the
   benchmark). Wait for the user's approval.
   - Do **not** run `fps pack activate`; the user runs `fps pack activate <kind> <id> --by <name>`.

## Rules

- Store values and citations only, never copied code text. Short paraphrase in `note`.
- Ergonomics, furniture clearances and construction defaults stay in `packs/base/benchmark.yaml`.
  Do not research them per country.
- Scope: v1 is single-storey and low-rise. Do not add keys for stairs, lifts or upper storeys.
- Lengths in metres (mm precision), areas in m², each pack with `pack_version`, `researched`
  (today's date) and `review: {status: draft, by: null, date: null}`.
- To test a draft: add an eval case with `drafts: true`, then run `fps eval --only <case>`.
