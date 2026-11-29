"""JSON Schema (2020-12) loading and validation for stage files and packs."""

from __future__ import annotations

import json
from functools import lru_cache
from importlib import resources
from typing import Any

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

BASE_URI = "https://floorplan-suite.org/schema/"

#: stage JSON kinds -> schema file
STAGE_SCHEMAS = {
    "brief": "brief.schema.json",
    "site": "site.schema.json",
    "programme": "programme.schema.json",
    "zoning": "zoning.schema.json",
    "plan": "plan.schema.json",
    "interior": "interior.schema.json",
}
#: pack_kind -> schema file
PACK_SCHEMAS = {
    "type": "type-pack.schema.json",
    "code": "code-pack.schema.json",
    "benchmark": "benchmark-pack.schema.json",
    "blocks": "blocks-pack.schema.json",
}


def _read(name: str) -> dict[str, Any]:
    return json.loads(resources.files(__package__).joinpath(name).read_text(encoding="utf-8"))


@lru_cache(maxsize=None)
def _registry() -> Registry:
    names = ["common.schema.json", *STAGE_SCHEMAS.values(), *PACK_SCHEMAS.values()]
    pairs = []
    for n in names:
        res = Resource.from_contents(_read(n))
        pairs.append((BASE_URI + n, res))
    return Registry().with_resources(pairs)


@lru_cache(maxsize=None)
def validator(schema_file: str) -> Draft202012Validator:
    schema = _read(schema_file)
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, registry=_registry())


def _format(err) -> str:
    where = "/".join(str(p) for p in err.absolute_path) or "(root)"
    return f"{where}: {err.message}"


def validate_stage(doc: dict[str, Any], kind: str | None = None) -> list[str]:
    """Validate a stage JSON. Returns a list of plain-language errors (empty = valid)."""
    kind = kind or doc.get("kind")
    if kind not in STAGE_SCHEMAS:
        return [f"(root): unknown or missing kind {kind!r}; expected one of {sorted(STAGE_SCHEMAS)}"]
    v = validator(STAGE_SCHEMAS[kind])
    return [_format(e) for e in sorted(v.iter_errors(doc), key=lambda e: list(e.absolute_path))]


def validate_pack(data: dict[str, Any], *, resolved: bool = False) -> list[str]:
    """Validate a pack. With resolved=True (after inheritance) every section must be present."""
    kind = data.get("pack_kind")
    if kind not in PACK_SCHEMAS:
        return [f"(root): unknown or missing pack_kind {kind!r}; expected one of {sorted(PACK_SCHEMAS)}"]
    if resolved:
        data = {**data, "extends": None}
    v = validator(PACK_SCHEMAS[kind])
    return [_format(e) for e in sorted(v.iter_errors(data), key=lambda e: list(e.absolute_path))]
