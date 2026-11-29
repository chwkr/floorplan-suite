---
name: fps-programme
description: Stage 0 of floorplan-suite. Turns a client brief (free text, any language) into brief.json and runs `fps programme` to get programme.json - rooms, net areas, adjacency, routes, capacity, sanitary and exit counts, with every assumption listed. Use when starting a new floor plan or when rooms, areas or capacity must change.
---

# fps-programme (stage 0)

## Your judgement

Read the brief and write `brief.json` (schema: `src/floorplan_suite/schema/brief.schema.json`):

- `building_type` and the packs: type pack (e.g. `house`), code pack from the site's
  jurisdiction (e.g. `th-mr55`), benchmark `benchmark`.
- `rooms`: only what the client asked for, as room types from the type pack
  (`packs/types/<id>.yaml` → `programme.required` / `optional`), with a count, and ids or names
  if the client used names. Leave out areas unless the client stated one.
- `excluded`: optional room types the client clearly does not want.
- `capacity`: vehicles from the brief; occupants only if the client stated them (else `null`,
  and the pack's bedroom capacity is used).
- `notes`: every reading of the brief that is your interpretation (open-plan living/dining,
  where a wet kitchen sits, ...), status `to_confirm` unless the client said it outright.

Ask the user only when the building type or a room count is genuinely unclear.

## Run

```
fps programme brief.json            # writes programme.json next to it, checkpoint draft
fps preview programme.json -o out/previews
```

## Read the report

- `added by the type pack`: rooms the pack requires that the brief did not mention. Tell the user.
- `note:` lines: brief values the pack range overrode, or missing sanitary fixtures.
- `checkpoint: draft`: stop here. Show the user the room list (name, target area, range),
  occupants, and the assumptions to confirm. Only when the user approves, set
  `checkpoint.status` to `approved`, `approved_by` to the user's name, `date` to today.
- Every area is an unverified starter value until the packs are reviewed; say that once.

Next: fps-zoning.
