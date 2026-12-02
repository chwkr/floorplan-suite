---
name: fps-zoning
description: Stage 1 of floorplan-suite. Places the approved programme on the site, or inside a condo unit, as zone polygons on the structural grid, with entries, spine and separated routes, by running `fps zoning`. Use after the programme is approved, or to compare layout options.
---

# fps-zoning (stage 1)

## Before you run

- `programme.json` must be approved (`checkpoint.status`). If not, go back to fps-programme.
- `site.json` must exist and match the type pack's `site.envelope`:
  - a **lot** (house, shop): boundary (counter-clockwise), one entry per edge with its setback
    and provenance, access points, climate. Setbacks come from the code pack.
  - a **unit** (condo): the shell, columns, shafts, entrance door and the facade or balcony edge.
  If the user only gave sizes, write it with them and list every guess in `assumptions`.

## Your judgement

The type pack lists the archetypes a building uses (`archetypes`); `--archetype auto` takes the
first one built. You choose the relative placement; `fps zoning` solves the exact polygons.

| archetype | type | what it does |
|---|---|---|
| `linear` | house | public front, private wing on one side, service behind the public rooms |
| `unit_facade` | condo unit | rooms in the archetype's `facade` list on the facade, its `shafts` list near the shafts |
| `front_back` | shop | the archetype's `bands` from the street back: display, sales + counter, store + WC |

- `--private-side` (linear only): side of the private wing across the frontage. `auto` takes the
  vehicle-access side. Choose the other side when climate, a view, a neighbour or noise argues
  for it, and say why.
- Ask for `--variants 3` when the user wants options.
- A condo brief on a lot, a house brief in a unit, or an archetype the pack does not list is
  refused: say which input is wrong; do not force another archetype.

## Run

```
fps zoning programme.json site.json [--private-side west] [--variants 3]
fps preview zoning.json zoning-option-*.json -o out/previews
```

Option 1 is written to `zoning.json`; others to `zoning-option-N.json`, best first. To pick
another, copy it over `zoning.json`. The safe fixes of the gates below are already applied
(`note: auto-fix ...` lines say which); `fps check zoning.json --fix` re-applies them after an edit.

## Read the report

Every threshold comes from the packs and is cited in the message. A `warn` (would pass / would
fail) is against an unverified pack value; a `fail` must be fixed before planning.

| gate | checks | auto-fix |
|---|---|---|
| `adjacency` | must_touch pairs touch, never_touch pairs do not | zonefix moves walls |
| `routes_cross` | `routes.must_not_cross` pairs never meet, outside or inside | leads a route round the building |
| `zones_in_envelope` | zones inside the setbacks; in a unit inside the shell, clear of columns and shafts | moves the building; cuts columns and shafts out |
| `zone_areas` | net area per zone class within `layout.zone_area.tolerance` of the programme | zonefix moves walls a module at a time |
| `leftover` | no floor in no zone, no strip narrower than a passage, no corridor leading nowhere | gives a piece to its neighbour |
| `room_shapes` | each room holds its furniture rectangle (`min_dims`) | — |
| `circulation_fit` | unit only: corridors + partitions within the programme's circulation allowance | — |
| `street_front` | shop: the first band faces the street for `layout.street_frontage.min` | — |
| `counter_between` | shop: the archetype's `between` room touches the front and has a door's width to the back | — |
| `facade_rooms` | condo: each `facade` room has a window wall on the facade or balcony edge | — |
| `wet_rooms` | condo: each `shafts` room within `layout.wet_room.shaft_distance.max` of a shaft | — |

zonefix refuses a move that takes a room out of its range or loses its rectangle, breaks an
adjacency pair, makes floor unusable, adds outline corners, grows the corridor, or makes any gate
of a trial plan or interior worse. It applies the moves only if the whole goal is met; otherwise it
leaves the zoning as solved and the report says "no wall move mends it".

- An error naming a depth, width or clear floor means the programme does not fit: offer to
  reduce rooms, change the private side, or adjust the site, and say which room drives it.
- A `facade_rooms` or `wet_rooms` warning on a condo usually means the facade is too short for
  every room that wants it: tell the user which room is dark and offer to drop a room.
- Show the preview and describe the layout in a sentence per wing or band.

Next: fps-plan.
