"""Reading and writing stage JSON files, and loading the files they refer to."""

from __future__ import annotations

import json
from pathlib import Path


def load_json(path: str | Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(doc: dict, path: str | Path) -> Path:
    path = Path(path)
    path.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def load_context(doc: dict, folder: str | Path) -> dict[str, dict]:
    """Stage files `doc` refers to, loaded from `folder` (recursively: interior -> plan -> zoning ...).

    Returns {kind: doc}. Missing files are skipped; callers decide whether they need them.
    """
    folder = Path(folder)
    ctx: dict[str, dict] = {}
    todo = [doc]
    while todo:
        cur = todo.pop()
        for kind, ref in (cur.get("refs") or {}).items():
            if kind in ctx or not isinstance(ref, str) or not ref.endswith(".json"):
                continue
            p = folder / ref
            if p.is_file():
                ctx[kind] = load_json(p)
                todo.append(ctx[kind])
    return ctx
