---
name: fps-interior
description: Stage 3 of floorplan-suite. Furnishes plan.json with blocks from the type pack's block libraries and writes interior.json plus interior.dxf, the furnished plan, by running `fps interior`. Use when the plan is settled and the user wants furniture, fixtures or a furnished DXF.
---

# fps-interior (stage 3)

## Run

```
fps interior plan.json               # furnishes, applies the gates' fixes, writes interior.json and interior.dxf
fps check interior.json              # the interior gates (dry run); --fix applies what can be fixed
fps preview interior.json -o out/previews
```

`plan.json` must refer to `programme.json`; the required items per room come from there. Every size,
clearance, path width and placement rule comes from packs (`packs/blocks/`, the type pack's `interior:` and
`rules:`, `packs/base/benchmark.yaml`). Do not state or change them here.

## The gates

| gate | holds when | its fix |
|---|---|---|
| furniture_fit | items inside their room, off walls, columns, shafts and each other | move the item |
| doors_clear | no item in a door's swing or approach | move the item |
| clearances | each item's clearance zone on the floor and free of other items | move the item |
| window_cover | no tall item in front of a window (unless the type pack lets that room) | move the item |
| required_blocks | every required item of the room is there | lay the room out again |
| missing_blocks | a block in no library is drawn as a placeholder of its pack size (always warns) | draw the placeholder |
| chair_layout | chairs face their table, evenly spaced | set the chairs round the table again |
| at_shaft | condo: wet fixtures on a wall near a shaft | move the fixture |
| along_frontage | shop: displays along the road front | move the display |
| staff_behind | shop: counter with free staff space behind, front to the way in | move or turn the counter |
| against_wall | shop: shelving backed onto a wall | move the shelving |
| walking_paths | a clear path, at the pack width, from every door to every item to be reached | lay the rooms out again |

N/A means the rule does not apply to this building type.

## Read the report

- WARN `would pass` / `would fail`: judged against unverified pack values. Say it is not a pass or fail.
- `fix refused: <reason>`: the fix was tried and would not help. Pass the reason on as it is, then offer:
  - `no free place …` / `does not fit` / `no layout …`: move a door, resize the room in the zoning, or
    leave the item out (the user decides; record it as an assumption).
  - `… a plan change, not furniture`: the empty room already breaks the path; go back to the plan stage.
- `UNPLACED` warning: a required item does not fit with its clearances (same offers as above).
- `BLOCK_MISSING` warning: a placeholder was drawn. Suggest adding the block to `packs/blocks/` with a source.

## Your judgement

Look at the preview as a designer would: beds with their heads on a wall, chairs at the table, the TV facing
the sofa. Describe what works and what you would change; do not move furniture by editing numbers yourself
unless the user asks.

The furnished drawing is `interior.dxf` (walls, doors, windows and furniture on A- layers).
