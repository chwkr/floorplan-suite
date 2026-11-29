"""Upgrade stage files to the current schema_version.

When a schema changes, add one step here that turns a file of the previous version into
the next one, e.g.:

    @step("0.2.0", "0.3.0", "plan doors: `swing` -> `hinge`", kinds=("plan",))
    def _0_2_0_to_0_3_0(doc):
        ...
        return doc

migrate() chains steps from the file's version to SCHEMA_VERSION. It never guesses:
a file newer than this fps, or a version with no path forward, is an error.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Callable

from . import SCHEMA_VERSION
from .schema import validate_stage


class MigrationError(Exception):
    pass


@dataclass(frozen=True)
class Step:
    source: str
    target: str
    description: str
    kinds: tuple[str, ...] | None  # None = every stage kind
    fn: Callable[[dict], dict]


STEPS: dict[str, Step] = {}  # source version -> step


def step(source: str, target: str, description: str, kinds: tuple[str, ...] | None = None):
    def wrap(fn):
        if source in STEPS:
            raise ValueError(f"two migration steps from {source}")
        STEPS[source] = Step(source, target, description, kinds, fn)
        return fn
    return wrap


def version_key(v: str) -> tuple[int, ...]:
    try:
        return tuple(int(x) for x in v.split("."))
    except (AttributeError, ValueError):
        raise MigrationError(f"not a schema version: {v!r}") from None


def path_to(source: str, target: str = SCHEMA_VERSION) -> list[Step]:
    """Steps that take a file from `source` to `target`."""
    if version_key(source) > version_key(target):
        raise MigrationError(f"file is schema {source}, newer than this fps (schema {target}); upgrade floorplan-suite")
    steps, cur = [], source
    while cur != target:
        nxt = STEPS.get(cur)
        if nxt is None:
            raise MigrationError(f"no migration from schema {cur} towards {target}")
        steps.append(nxt)
        cur = nxt.target
    return steps


def migrate(doc: dict, target: str = SCHEMA_VERSION) -> tuple[dict, list[Step]]:
    """Return (upgraded copy, steps applied). The input is never modified."""
    if "schema_version" not in doc:
        raise MigrationError("file has no schema_version")
    kind = doc.get("kind")
    steps = path_to(doc["schema_version"], target)
    out = copy.deepcopy(doc)
    for s in steps:
        if s.kinds is None or kind in s.kinds:
            out = s.fn(out)
        out["schema_version"] = s.target
    if steps:
        errors = validate_stage(out)
        if errors and out["schema_version"] == SCHEMA_VERSION:
            raise MigrationError(f"migrated file is not valid: {'; '.join(errors[:3])}")
    return out, steps


# --------------------------------------------------------------------------- steps


@step("0.1.0", "0.2.0",
      "programme: adjacency.open_plan added (empty: walls everywhere; add room pairs to keep them open); "
      "interior: block library `residential` renamed `residential-blocks`; "
      "zoning: optional `placement`; new input kind `brief`",
      kinds=("programme", "interior"))
def _0_1_0_to_0_2_0(doc: dict) -> dict:
    if doc["kind"] == "programme":
        doc["adjacency"].setdefault("open_plan", [])
    elif doc["kind"] == "interior":
        for lib in doc.get("block_libraries", []):
            if lib["id"] == "residential":
                lib["id"] = "residential-blocks"
        for it in doc.get("items", []):
            if it.get("library") == "residential":
                it["library"] = "residential-blocks"
    return doc
