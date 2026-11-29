---
name: fps-zoning
description: Stage 1 of floorplan-suite. Places the approved programme on the site as zone polygons on the structural grid, with entries, spine and separated guest/family/service routes, by running `fps zoning`. Use after the programme is approved, or to compare layout options.
---

# fps-zoning (stage 1)

## Before you run

- `programme.json` must be approved (`checkpoint.status`). If not, go back to fps-programme.
- `site.json` must exist: lot boundary (counter-clockwise), one entry per edge with its setback
  and provenance, access points, climate. If the user only gave lot size and road side, write
  it with them and list every guess in `assumptions`. Setbacks come from the code pack.

## Your judgement

Choose the archetype and the relative placement; `fps zoning` solves the exact polygons.

- Archetype: v0.1 implements `linear` only (public front, private wing behind it on one side,
  service rooms behind the public rooms on the other). For anything else, tell the user it is
  not built yet and offer `linear` or a hand-drawn zoning DXF.
- `--private-side`: the side of the private wing across the frontage. Default `auto` takes the
  vehicle-access side. Choose the other side when the climate profile, a view, a neighbour or
  noise argues for it, and say why.
- Ask for `--variants 3` when the user wants options.

## Run

```
fps zoning programme.json site.json [--private-side west] [--variants 3]
fps preview zoning.json zoning-option-*.json -o out/previews
```

Option 1 is written to `zoning.json`; others to `zoning-option-N.json`, best score first
(score = how far rooms land from their target areas). To pick another, copy it over `zoning.json`.

## Read the report

- An error naming a depth or width means the programme does not fit the envelope: offer to
  reduce rooms, change the private side, or adjust the site, and say which room drives it.
- `room_areas`, `adjacency`, `zones_in_envelope`: zoning-stage gates. A `warn` is against an
  unverified pack value; a `fail` must be fixed before planning.
- Show the preview and describe the layout in a sentence per wing.

Next: fps-plan.
