---
name: floorplan
description: Router for floorplan-suite. Use when someone wants a floor plan, space plan, shop or store layout, room programme, zoning or furniture layout for a single-storey low-rise building - a house, a condo unit or a small shop - or wants to re-run one stage after editing it, in English or Thai ("lay out a 3-bedroom house on my lot", "plan my 60 m2 shop", "ทำแปลนบ้านชั้นเดียว", "จัดผังร้านค้า", "จัดห้องคอนโด"). Picks the stage and hands over to fps-programme, fps-zoning, fps-plan or fps-interior.
---

# floorplan (router)

floorplan-suite works in four stages. Each stage reads the previous stage's JSON and
writes its own; the user may edit any file (or the DXF) between stages. All logic is in
the `fps` command; these skills only decide what to run and how to talk about the result.

| The user has / wants | Stage | Skill |
|---|---|---|
| a brief or a few sentences, no `programme.json` yet | 0 Programme | fps-programme |
| an approved `programme.json` and a `site.json` | 1 Zoning | fps-zoning |
| a chosen `zoning.json` (or a zoning DXF) | 2 Plan | fps-plan |
| a `plan.json` they are happy with | 3 Interior | fps-interior |
| an edited DXF, or a zone sketch on `Z-` layers | — | run `fps import <file.dxf>` and explain anything it could not interpret |
| "check this" on any stage file | — | run `fps check <file>` and explain the report |
| "show me" | — | run `fps preview <file> -o out/previews` and open the PNG |

## How to pick

1. Look in the working folder for `brief.json`, `site.json`, `programme.json`, `zoning.json`,
   `plan.json`, `interior.json`. The latest one that exists tells you where the user is.
2. If the user asks to change something, go to the stage that owns it:
   rooms, areas, capacity → programme; where zones sit → zoning; walls, doors, windows → plan;
   furniture → interior. Re-run that stage and every stage after it.
3. Never skip the programme checkpoint: zoning refuses a programme whose
   `checkpoint.status` is not `approved`. Only the user approves it.

## Rules for every stage

- Run `fps` through the project's virtual environment (`.venv/bin/fps`) when there is one. If `fps` is not
  installed, ask the user to install it (`pip install git+https://github.com/chwkr/floorplan-suite`); do not
  draw a plan without it.
- Never write dimensions, areas or code rules yourself. They come from the packs; if a value
  is missing, say so and suggest adding it to the pack (with a source).
- Report results in plain language: what was made, what failed, what only *would* pass or fail
  because the pack value is unverified, and what the user should decide next.
- Do not paste whole JSON files; quote the few values that matter.
- v1 scope is single-storey, low-rise. Say so if asked for more storeys.
