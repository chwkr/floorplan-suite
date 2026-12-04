---
name: fps-programme
description: Stage 0 of floorplan-suite. Turns a client brief (free text, any language) for a house, condo unit or small shop into brief.json and runs `fps programme` to get programme.json - rooms, net areas, adjacency, routes, capacity, sanitary and exit counts, with every assumption listed. Use when starting a new floor plan or shop layout, or when rooms, areas or capacity must change.
---

# fps-programme (stage 0)

## Your judgement

Read the brief and write `brief.json` (schema: `src/floorplan_suite/schema/brief.schema.json`):

- `building_type` and the packs: type pack (e.g. `house`), code pack from the site's
  jurisdiction (e.g. `th-mr55`), benchmark `benchmark`.
- `rooms`: only what the client asked for, as room types from the type pack
  (`packs/types/<id>.yaml` → `programme.required` / `optional`), with a count, and ids or names
  if the client used names. Leave out areas unless the client stated one.
- `area`: only if the client stated a total (a range, or min = max). Ask whether it is net or includes
  circulation; a gross figure cannot be used.
- `excluded`: optional room types the client clearly does not want.
- `capacity`: vehicles from the brief; occupants only if the client stated them (else `null`,
  and the pack's bedroom capacity is used; a shop needs a count unless its code pack has a load factor).
- `notes`: every reading of the brief that is your interpretation (open-plan living/dining,
  where a wet kitchen sits, ...), status `to_confirm` unless the client said it outright.

Ask the user only when the building type or a room count is genuinely unclear.

## Site

A type pack's `site` says what it starts from. `unit` (condo): write `site.json` with `envelope_type: unit`:
`boundary` = clear inside face, edges `facade | balcony | party | corridor` without setbacks, and `unit`
with columns, shafts and the entrance (on a `corridor` edge). `street_frontage` (shop): a `road` edge.
Ask for these dimensions; never make up a shell.

## Run

```
fps programme brief.json --site site.json   # writes programme.json next to it, checkpoint draft
fps check programme.json --fix              # after hand edits: rooms, area total, sums, assumptions
fps preview programme.json -o out/previews
```

## Read the report

- `added by the type pack`: rooms the pack requires that the brief did not mention. Tell the user.
- `note:` lines: brief values the pack range overrode, or missing sanitary fixtures.
- `FAIL area_total`: the room ranges cannot reach the stated total or the unit. Ask what to drop; do not
  edit ranges to make it pass. `FAIL area_ranges`: a room area the client stated is outside the pack range.
- `FAIL site_match`: wrong kind of site, no street frontage, or a unit whose parts do not fit.
- `checkpoint: draft`: stop here. Show the user the room list (name, target area, range),
  occupants, and the assumptions to confirm. Only when the user approves, set
  `checkpoint.status` to `approved`, `approved_by` to the user's name, `date` to today.
- Every area is an unverified starter value until the packs are reviewed; say that once.

Next: fps-zoning (houses only so far; it refuses a condo unit or shop).
