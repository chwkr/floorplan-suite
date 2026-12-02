# evals

Fixed briefs run through all four stages, so a fix for one building type cannot quietly break another.

```
.venv/bin/fps eval                          # the whole set (about 15 minutes: the condo search is slow)
.venv/bin/fps eval --only house-1bed        # some cases
.venv/bin/fps eval --compare evals/results/<run>
.venv/bin/fps eval --save-baseline          # also update baseline.json (commit it)
```

| File | What it is |
|---|---|
| `cases.yaml` | the cases, what each stage should do, and known issues |
| `briefs/`, `sites/` | the inputs (same format as `examples/`) |
| `scores.csv` | **your 1–5 architect score per case, typed by hand**; the tool only reads it |
| `baseline.json` | the committed run that a fresh clone and CI compare with |
| `results/` (not committed) | one folder per run: `results.json`, `summary.csv`, `contact_sheet.png`, every case's files and preview; `history.csv` has one line per run |

**Expectations** say what a good design does, not what the tool happens to produce. A gate that
misses its expectation fails its stage. A deviation listed under `known` still counts against the
pass rate, but does not fail the run; anything else unexpected does (exit code 1). Only the gates
named are compared. A known issue lists the rooms it is about (`refs`): the same gate failing for
any other room, or a different outcome, is unexpected.
`would_pass` / `would_fail` are checks against unverified pack values.
A stage's pass rate counts the cases that reached it.

**Metrics** (definitions, no thresholds; see `evals.metrics`)
- net/gross: net area of enclosed rooms over gross area (walls included);
- circulation %: corridor net area over enclosed net area. The way through an open-plan living
  room is not counted, so plans with through-living circulation look better than they are;
- compactness: 4πA/P² of the enclosed footprint (circle 1, square 0.785);
- dead m²: net floor in strips narrower than the packs' corridor width, summed over the rooms;
- daylit-room %: habitable rooms with at least one window. It does not judge window size.

**Scores.** Open `contact_sheet.png`, type 1–5 into `scores.csv`, and copy the case's `id` (the
8 characters under the preview) into `fingerprint`. If the design changes later, the score is
reported as stale and left out of the mean. Without a fingerprint it counts as `unpinned`.

**Slots** (`status: slot`) hold a place for building types without a pack yet. They are
not run and not counted. Condo units are zoned with `unit_facade` and shops with `front_back`;
their archetype gates (`facade_rooms`, `wet_rooms`, `street_front`, `counter_between`) say `info`
for a house. Cases marked "caught" check that a brief that cannot work is reported.
