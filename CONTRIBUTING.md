# Contributing to floorplan-suite

Thank you for helping. The most useful contributions are **reviewed packs**, meaning building rules and building types with real sources, and **eval cases** that show a layout going wrong.

## Ground rules

- **Three layers.** All logic lives in `src/floorplan_suite` (the `fps` CLI). `skills/` holds thin SKILL.md files that say when to use judgement and which command to run. `adapters/` is optional. No agent-specific code goes in `src/`.
- **No values in code or skills.** Rules and dimensions live in `packs/`, never in a SKILL.md or hard-coded in Python.
- **Every pack value has a `source` and a `status`.** Never invent a value or fill one in from memory. A value nobody has checked is `unverified`, and unverified values are only ever warnings, never pass or fail.
- **Units.** Lengths are in metres with at most 3 decimals (mm), areas in m², angles in degrees. DXF is written in mm. Every JSON file has `schema_version` and every pack has `pack_version`.
- **v1 scope** is single-storey and low-rise. Don't add stairs, lifts or upper-floor rules.
- **Store values and citations, never code text.** Many building codes are copyrighted. A pack records the number, its unit, the document, the clause and the URL, plus at most a short paraphrase in `note`.

## Setup

```bash
git clone https://github.com/chwkr/floorplan-suite && cd floorplan-suite
python -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/python -m pytest          # about 5 minutes
```

Run Python through `.venv/bin/python` and `.venv/bin/pip`.

## Adding a code pack (a jurisdiction)

A code pack says what one jurisdiction allows. Use the `pack-research` skill in Claude Code ("add the Singapore building rules"), or follow the same steps by hand:

1. **List the keys the stages actually read.** Research only these:
   ```bash
   .venv/bin/fps pack keys --code th-mr55 --building-type house   # one run per building type you cover
   ```
2. **Create a draft** at `packs/drafts/codes/<id>.yaml`. It `extends` the closest existing pack (a city extends its country) and has `pack_version`, `researched: <date>` and `review: {status: draft, by: null, date: null}`. Use [`packs/drafts/codes/uk-england.yaml`](packs/drafts/codes/uk-england.yaml) as a model.
3. **Research each key from the official text.** For every value, record `value`, `unit`, `applies_to: {building_types, room_types}`, `source` (document, edition, clause or table), `url` (the page you actually read) and `status`:
   - `code`: the number appears in the official document at that URL;
   - `secondary`: from a published secondary source at that URL;
   - `unverified`: anything else, with `url: null`.
4. **Decide every key the parent would otherwise supply.** Either give a cited value, or list the key under `not_regulated` (the documents show it isn't regulated here, with a source) or under `pending_research` (it is regulated but you haven't found the value). A key in either list is never taken from the parent.
5. **Validate:** `.venv/bin/fps pack validate code <id>`. Fix every ERROR and explain every WARN in your pull request.

## Adding a type pack (a building type)

A type pack says what a building type needs. It covers required and optional rooms, area rules (per room, per occupant, per vehicle or as a ratio), public, private and service zones, `must_touch` and `never_touch` pairs, separated routes, archetypes, and the furniture each room must hold.

1. Create `packs/drafts/types/<id>.yaml`, extending the closest parent (often an abstract one: `residential`, `retail`). Restate **only what differs** from the parent. Use [`packs/drafts/types/townhouse.yaml`](packs/drafts/types/townhouse.yaml) as a model; `.venv/bin/fps pack keys type` lists the sections.
2. Add **3-5 built precedents**. For each, give the name, architect, year, location, the planning principle taken, the source and the URL of a page you read. Take a principle, never a traced plan.
3. If the type needs furniture that the libraries in `packs/blocks/` don't have, add the blocks there with their sizes, clearance zones and sources.
4. A new zoning archetype is code (`src/floorplan_suite/`), not a pack. Open an issue first to discuss it.
5. Validate with `.venv/bin/fps pack validate type <id>`.

Ergonomics, furniture clearances and construction defaults stay in `packs/base/benchmark.yaml`. Don't research them per country or per type.

If you add a new folder under `packs/`, list it in `[tool.setuptools] packages` in `pyproject.toml` so that it ships in the wheel. `tests/test_packaging.py` checks this.

## The review-table rule

**A pack is never used for design until a person has reviewed its review table.** A draft in `packs/drafts/` is ignored by every design run. It is read only with `FPS_DRAFTS=1`, or by an eval case marked `drafts: true`.

1. Print the review table and the fallback report:
   ```bash
   .venv/bin/fps pack table code <id> --building-type house     # key | value | source | status | from
   .venv/bin/fps pack keys --code <id> --type house --building-type house   # FALLBACK rows come from a parent or the benchmark
   ```
2. **Paste both into your pull request.** The reviewer checks every row: that the value matches the source at that URL, that the status is honest, and that the inherited and fallback values are acceptable for this jurisdiction.
3. Only the **reviewer** activates the pack, after approving the table:
   ```bash
   .venv/bin/fps pack activate code <id> --by "<reviewer name>"
   ```
   This validates the draft, moves it into `packs/codes/` or `packs/types/`, and records `review: {status: approved, by, date}`. Contributors never run `activate` on their own pack, and the agent skill never runs it at all.

## Evals: run them before every pull request

`evals/` holds fixed briefs and sites, and for each case it states what a good design should do at each stage. Run the eval set before you open a pull request:

```bash
.venv/bin/python -m pytest                 # unit tests and example consistency
.venv/bin/fps eval                         # the whole set (several minutes)
.venv/bin/fps eval --only <case-id>        # just your cases while you work
```

- `fps eval` exits 1 on any **unexpected** result, which is a regression. Known issues listed under `known` in `evals/cases.yaml` still count against the pass rate, but don't fail the run.
- Paste the summary block (the pass rate per stage and "compared with …") into your pull request.
- **Add a case for what you add.** A new pack needs 1-2 cases (with `drafts: true` while it is still a draft). A bug fix needs the case that showed the bug. Expectations describe a *good* design, not what the tool happens to output today. If the tool falls short, record a `known` entry with the rooms it concerns and why.
- If your change improves results on purpose, update the baseline with `fps eval --save-baseline` and commit `evals/baseline.json`.
- If you change the generators or the stages, regenerate the examples (commands in the docstring of `tools/make_pipeline_example.py`, plus `tools/make_house_example.py` and `tools/make_own_zoning_example.py`). A test fails if a committed example is out of date.

### Skill trigger evals

If you edit a skill's `description`, check that realistic requests still reach the right skill, in English and in Thai:

```bash
claude plugin eval . --eval-dir plugin-evals --ablation none
```

Each case in `plugin-evals/` is a request a user would type. It checks which skill fires and that the retired `floorplan-designer` skill does not.

## Pull requests

- One topic per pull request: one pack, one archetype or one fix.
- Tests pass, `fps eval` has no unexpected results, and the summary is in the description.
- A pack pull request includes the review table and the fallback report.
- Keep CLI output short: a summary and the gate report, never a full JSON dump.
- Add a line to [CHANGELOG.md](CHANGELOG.md) under "Unreleased".
