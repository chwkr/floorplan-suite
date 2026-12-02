---
name: fps-plan
description: Stage 2 of floorplan-suite. Turns zoning.json into plan.json and an AutoCAD-ready plan.dxf - walls by hierarchy, doors on shared walls, windows on external walls by climate strategy - by running `fps plan`, which then applies the plan gates' safe fixes (access, egress, room fit, walls, doors, windows, unit and street rules). Use after a zoning option is chosen, or after the user edited the zoning.
---

# fps-plan (stage 2)

## Run

```
fps plan zoning.json                 # writes plan.json and plan.dxf next to it, fixes applied
fps check plan.json                  # the gates again (dry run); add --fix to apply what is fixable
fps preview plan.json -o out/previews
```

`zoning.json` must refer to `programme.json` and `site.json` (its `refs`).

`fps plan` builds the plan from the packs and the site, then runs the plan gates with their fixes
(a few passes). Each fix is tried on a copy and kept only if its gate then holds. When a fix can't
be made safely it is refused, and the report says why. The `note: auto-fix ...` lines say what moved.

## The gates

Every threshold comes from the packs (code pack, then type pack, then benchmark) and is cited in the
message. Nothing here holds a number.

| gate | checks | fix |
|---|---|---|
| unit_entrance, unit_fixed, balcony_door | a unit: entrance door where the envelope puts it, nothing on a column or shaft, a door onto each balcony | move the door back, slide or remove the opening, add the balcony door |
| street_entrance | a street shop: customer door on a road-facing wall into a customer room | move the entrance |
| reachability | every room reached from the entry (in a unit, from its entrance) | add a door from a reached neighbour |
| private_access | no room entered only through a `no_access_through` room (bedroom, WC); an en-suite is fine | add a door from the corridor |
| room_fit | programme min_dims and minimum net area; code minimums for habitable rooms | move one shared wall by whole modules, if the neighbour keeps its own |
| corridor_width | clear width for the occupant load (code pack), else the benchmark passage | move a corridor side into the rooms along it |
| walls_closed | rooms closed; wall class and thickness as the packs say | derive the walls again, openings kept |
| exits, travel_distance, dead_ends | exit count and width for the load; longest walk to an exit; corridor past its last way out | add an exit where the site allows a door (never in a unit) |
| egress_swing, door_clear, door_swings | doors serving the code's load open with the way out; no swing into a corridor's clear width or another door | turn or re-hang the door |
| habitable_windows, sanitary_windows | windows per room type | add a window on an allowed outside wall |
| window_climate | west glazing avoided, two faces where cross-ventilation is asked, shading | move or add windows |
| routes_cross | routes the type pack keeps apart (`routes.must_not_cross`) | add the route's own entrance and doors |

The fixed parts run first (unit, street), so the access gates work around them.

## Read the report

- `fail`: must be fixed before furnishing. A `fix refused:` reason names what blocks it, usually
  the zoning (a room with no outside wall, a corridor no neighbour can widen). Say so to the user
  and suggest the zoning change; do not hand-edit around it.
- `warn ... would pass/fail`: checked against an unverified pack value. Report it as provisional.
- `warn not judged: <key> is pending research in <pack>`: the code pack knows the rule exists but
  has no researched value (e.g. Thai travel distance). Never borrow a value from another code; say
  the check is open until pack-research fills it.
- `N/A`: the gate has nothing to check for this building (not a unit, no corridor, no rule for this type).
- In a unit, only the shell and the balcony wall take windows; a room inside the plan cannot get one.

## Your judgement

Read the result like an architect and tell the user what to look at:

- rooms with no outside wall (`note:` lines): a bathroom needs mechanical ventilation, a habitable
  room without a window is a problem to raise;
- what auto-fix changed (doors turned outward, walls moved): confirm it is acceptable;
- the climate trade-offs: a west window kept because it is a room's only second face for air.

If the user wants changes:
- walls or room sizes → edit the zoning and re-run `fps plan`, or edit the DXF centrelines and run `fps import plan.dxf`;
- door kind, hinge or swing, window size → edit `plan.json`, or the DXF blocks and run `fps import plan.dxf`; do not
  re-run `fps plan` afterwards or the edit is lost. Run `fps check plan.json` to see the gates on the edit.
  Read import's errors to the user as they are.

Name the DXF for the user: layers are explained in the README ("Editing the DXF").

Next: fps-interior.
