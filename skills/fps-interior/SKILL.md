---
name: fps-interior
description: Stage 3 of floorplan-suite. Furnishes plan.json with blocks from the type pack's block libraries and writes interior.json plus interior.dxf, the furnished plan, by running `fps interior`. Use when the plan is settled and the user wants furniture, fixtures or a furnished DXF.
---

# fps-interior (stage 3)

## Run

```
fps interior plan.json               # writes interior.json and interior.dxf (furnished plan)
fps preview interior.json -o out/previews
```

`plan.json` must refer to `programme.json`; the required furniture per room comes from there.

## Read the report

- `UNPLACED`: a required item does not fit with its clearances. Say which room and item, and
  offer the fixes in this order: move a door (hinge or slide), resize the room in the zoning,
  or accept the room without it (the user decides; record it as an assumption).
- `BLOCK_MISSING`: the block is in no library; a placeholder was drawn. Suggest adding the
  block to `packs/blocks/` with a source.
- `required_blocks` fail: the same as UNPLACED, counted per room.
- `furniture_fit` fail: items overlap or cross walls. This should not happen from `fps interior`;
  if it does after a hand edit, point to the item ids.

## Your judgement

Look at the preview as a designer would: beds with their heads on a wall, chairs at the table,
the TV facing the sofa, clear paths to doors and windows. Describe what works and what you would
change; do not move furniture by editing numbers yourself unless the user asks.

The furnished drawing is `interior.dxf` (walls, doors, windows and furniture on A- layers).
