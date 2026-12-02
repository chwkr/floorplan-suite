# Phase 4 — interior stage: plan

Status: proposed (2026-12-03). The last Phase 4 stage; programme (9870443), zoning (f096cb4) and
plan (af4bb3e) are done. Design rules are in docs/plan.md ("Phase 4 — Deepen"); this file is the
working plan for one session.

## Goal (from docs/plan.md)

Full interior gates with auto-fix, then report:

- no overlaps;
- clearance zones and door swings free;
- clear walking paths unbroken;
- chairs face tables and are evenly spaced;
- every room's required items present;
- a missing block gives a placeholder plus a warning.

Every threshold comes from packs (blocks and benchmark clearances) with source and status;
unverified values give warnings, never pass/fail. Keep skills/fps-interior/SKILL.md under ~150 lines.

## Where it stands

- `interior.py` (437 lines) places required blocks room by room: largest first against a wall,
  fixed groups (chairs round the table, nightstands at the bed, coffee table and TV to the sofa).
  It already avoids overlaps, door swings and other items' clearance zones while placing.
- Interior gates in `gates.py`: `furniture_fit` (inside net floor, no overlaps, placeholders warn),
  `required_blocks`, `window_cover`, `car_direction`. None has a fix; there is no check of
  clearance zones, door swings, walking paths or chair layout on a *finished* interior (a hand
  edit or an imported DXF can break them unseen).
- Known eval failures, all `required_blocks`:
  - shop-small, shop-ibc: no gondola in the sales floor, no cash counter in the counter zone;
  - condo-1bed: R-bathroom, R-kitchen, R-living; condo-2bed: R-bedroom, R-dining, R-living.
- Zoning calls `build_interior` for trial plans (`zonefix.downstream`, `zoning.unfurnished_rooms`).
  Anything slower in interior multiplies there.

## Work, in order

1. **Before-run.** In a separate worktree (`git worktree add -b phase4-interior ../floorplan-suite-interior`),
   run `fps eval` with `PYTHONPATH=src` and the main `.venv`. Save the summary. Expect about 4 minutes.
2. **Diagnose the known failures first.** For each shop and condo room above, find out why the
   block does not fit: room too small for block plus clearances (a zoning/programme issue: record it,
   don't hide it), the search missing a position that exists (fix the placer), or a door or window
   in the way (a plan-side fix the interior can ask for). Write the cause into `cases.yaml` `why`.
3. **Packs.** Add only what the gates need, each with source and status:
   - walking path clear width: reuse `ergonomics.corridor.min_clear_width.*`, or add an
     `ergonomics.path.min_clear_width` to the benchmark if a room-level path differs;
   - chair spacing: derive from the `dining_chair` block width and `clearances.dining.chair_zone`
     (state `derived_from`), not a new number;
   - check the retail blocks (`gondola_1200`, `cash_counter_1800`) have clearances that make sense
     for an aisle (`clearances.*` in the benchmark).
4. **Gates** in a new `src/floorplan_suite/interiorgates.py` (as plangates.py), using its `drive()`
   pattern (check, try the fix on a copy, keep it only if the gate then holds, refuse with a reason):

   | gate | checks | fix |
   |---|---|---|
   | furniture_fit (keep) | inside the net floor, no overlaps, placeholders warn | slide the item along its wall |
   | clearances | each item's clearance zone free of other items and walls | slide or rotate the item |
   | door_swings_free | no item in a door swing or approach | slide the item; else ask the plan to re-hang (refuse, say so) |
   | walking_paths | every door, and each item's use side, reached from the room's entrance through a path of the pack's width | slide items off the path |
   | chair_layout | chairs face their table, spaced evenly along its sides | re-place the chairs round the table |
   | required_blocks (keep) | every required item placed | try the placer again with the other items moved |
   | window_cover, car_direction (keep) | as now | slide / turn |

   Fixes move furniture only. Walls, doors and windows are the plan's: a fix that needs one refuses
   and says which plan change would help.
5. **Builder.** `build_interior(fix=True)` runs the gates' fixes (a few passes), like `build_plan`.
   Zoning's trial interiors use `fix=False`, and `zonefix.downstream` runs the interior gates with
   `check_only=True`.
6. **Tests**, `tests/test_interior_gates.py`: one fix that works and one refused, per gate, on the
   house-3bed example and the condo-1bed / shop-small fixtures; test packs written to tmp_path that
   extend the real ones (see tests/test_plan_gates.py `with_packs`).
7. **Docs.** skills/fps-interior/SKILL.md: gate table, how to read a refused fix (< ~150 lines).
   Regenerate examples with `tools/make_house_example.py` and `tools/make_pipeline_example.py`.
8. **After-run and baseline.** `fps eval` again. Update `evals/baseline.json` only if no case
   regressed. Where a known issue now affects fewer rooms, narrow its `refs`; never widen one or
   delete it to make a run pass. Previews (SVG) for house-3bed, condo-2bed and shop-small.
9. Full test suite, commit on `phase4-interior`, merge when asked. Never push.

## Watch for

- **Report length.** `fps check` on the house-3bed example must stay under 40 lines in total
  (tests/test_cli.py). Use `applies=False` for "nothing to check here" infos.
- **Cost.** Time `build_interior` before and after on condo-2bed. If zoning slows, check-only
  first, then cache (the plan's `room_net` cache in plangates.py is the pattern).
- **Shared folder.** Another session may be working in the main tree: work in the worktree, and
  check `git status` and peer sessions before touching the main tree.
- **Fingerprints.** Eval scores are tied to plan + interior fingerprints. A changed interior makes
  scores in `evals/scores.csv` stale; that is expected, mention it.

## Done when

- every gate above is in, with a working and a refused fix tested;
- the eval shows no new failure, and the shop and condo `required_blocks` issues are either fixed
  or explained in `cases.yaml` with their real cause;
- SKILL.md updated, examples regenerated, tests pass, committed.
