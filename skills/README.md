# skills

Thin SKILL.md files for agents. They say when to use judgement, which `fps` command to run
and how to read its report; every rule and dimension lives in `packs/`, every piece of logic
in `src/floorplan_suite/`.

| Skill | Stage |
|---|---|
| `floorplan/` | router: picks the stage from the request and the files present |
| `fps-programme/` | 0 brief → programme.json (checkpoint) |
| `fps-zoning/` | 1 programme + site → zoning.json (options) |
| `fps-plan/` | 2 zoning → plan.json + plan.dxf |
| `fps-interior/` | 3 plan → interior.json + interior.dxf (furnished plan) |
| `pack-research/` | a new jurisdiction or building type → draft pack + review table (packs/drafts/) |

Claude Code picks these up from the plugin's `skills/` folder.
