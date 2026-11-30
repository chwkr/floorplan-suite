---
name: fps-plan
description: Stage 2 of floorplan-suite. Turns zoning.json into plan.json and an AutoCAD-ready plan.dxf - walls by hierarchy, doors on shared walls, windows on external walls by climate strategy - by running `fps plan`. Use after a zoning option is chosen, or after the user edited the zoning.
---

# fps-plan (stage 2)

## Run

```
fps plan zoning.json                 # writes plan.json and plan.dxf next to it
fps preview plan.json -o out/previews
```

`zoning.json` must refer to `programme.json` and `site.json` (its `refs`).

## Your judgement

`fps plan` decides walls, doors and windows from the packs and the site. Your part is to read
the result like an architect and tell the user what to look at:

- every room reachable (`reachability`) and doors that enter a bedroom or bathroom only from
  a corridor or from its own suite;
- rooms with no external wall (`note:` lines) — a bathroom needs mechanical ventilation,
  a habitable room without a window is a problem to raise;
- windows on the faces the climate profile prefers, and west glazing avoided where asked;
- `room_areas` (net areas against the programme range) and `adjacency`.

If the user wants changes:
- walls or room sizes → edit the zoning and re-run `fps plan`, or edit the DXF centrelines and run `fps import plan.dxf`;
- door kind, hinge or swing, window size → edit `plan.json`, or the DXF blocks and run `fps import plan.dxf`; do not
  re-run `fps plan` afterwards or the edit is lost. Read import's errors to the user as they are.

## Read the report

`fail` must be fixed before furnishing; `warn` is a check against an unverified pack value.
Name the DXF for the user: layers are explained in the README ("Editing the DXF").

Next: fps-interior.
