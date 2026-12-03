"""Pack loader: `extends:` inheritance, per-value provenance, and rule applicability.

Merge rules (child over parent):
- maps merge key by key;
- any object carrying a ``source`` (a rule, an area rule, a block, a sourced value) is
  atomic: the child replaces it whole, so a value never keeps its parent's citation;
- lists and scalars replace.

Lookup order for rules: child code pack -> parent code pack(s) -> benchmark.
Every resolved value records the pack it came from and whether that was a fallback.

Applicability: every rule carries ``applies_to: {building_types, room_types}``.
Only an explicit ``"*"`` matches everything; there is no implicit default.
"""

from __future__ import annotations

import copy
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

import yaml

from . import DEFAULT_PACKS_DIR
from .schema import validate_pack

KIND_DIRS = {"type": "types", "code": "codes", "benchmark": "base", "blocks": "blocks"}
WILDCARD = "*"

Path_ = tuple[str, ...]


META_KEYS = ("pack_kind", "pack_id", "pack_version", "extends", "researched", "review")


class PackError(Exception):
    """A pack is missing, malformed, or its inheritance is broken."""


class _StrDateLoader(yaml.SafeLoader):
    """SafeLoader that keeps dates (2026-11-28) as strings, as the schemas expect."""


_StrDateLoader.yaml_implicit_resolvers = {
    ch: [(tag, rx) for tag, rx in res if tag != "tag:yaml.org,2002:timestamp"]
    for ch, res in yaml.SafeLoader.yaml_implicit_resolvers.items()
}


def read_yaml(path: Path) -> Any:
    try:
        return yaml.load(path.read_text(encoding="utf-8"), Loader=_StrDateLoader)  # noqa: S506 (safe loader subclass)
    except yaml.YAMLError as e:
        raise PackError(f"{path}: YAML error: {e}") from e


DRAFTS_DIR = DEFAULT_PACKS_DIR / "drafts"


def drafts_on() -> bool:
    return os.environ.get("FPS_DRAFTS", "").lower() in ("1", "true", "yes")


def search_dirs(extra: Iterable[Path | str] | None = None, drafts: bool | None = None) -> list[Path]:
    """Pack search path: extra dirs first, then $FPS_PACKS (os.pathsep-separated), then the repo packs/.

    Draft packs (packs/drafts/, written by pack-research and not yet approved) are searched only when asked
    for (drafts=True or FPS_DRAFTS=1), after the active packs, so an active pack always wins.
    """
    dirs = [Path(p) for p in (extra or [])]
    env = os.environ.get("FPS_PACKS")
    if env:
        dirs += [Path(p) for p in env.split(os.pathsep) if p]
    dirs.append(DEFAULT_PACKS_DIR)
    if drafts if drafts is not None else drafts_on():
        dirs.append(DRAFTS_DIR)
    return dirs


def find_pack_file(kind: str, pack_id: str, dirs: list[Path]) -> Path:
    if kind not in KIND_DIRS:
        raise PackError(f"unknown pack kind {kind!r}")
    for d in dirs:
        for ext in (".yaml", ".yml"):
            p = d / KIND_DIRS[kind] / f"{pack_id}{ext}"
            if p.is_file():
                return p
    raise PackError(f"{kind} pack {pack_id!r} not found in: " + ", ".join(str(d) for d in dirs))


def list_packs(dirs: list[Path] | None = None) -> dict[str, list[str]]:
    dirs = dirs or search_dirs()
    out: dict[str, set[str]] = {k: set() for k in KIND_DIRS}
    for d in dirs:
        for kind, sub in KIND_DIRS.items():
            for p in sorted((d / sub).glob("*.y*ml")) if (d / sub).is_dir() else []:
                out[kind].add(p.stem)
    return {k: sorted(v) for k, v in out.items()}


def _is_atomic(v: Any) -> bool:
    return isinstance(v, dict) and "source" in v


def _leaves(data: Any, path: Path_ = ()) -> Iterable[Path_]:
    if isinstance(data, dict) and not _is_atomic(data) and data:
        for k, v in data.items():
            yield from _leaves(v, path + (str(k),))
    else:
        yield path


def _whole(path: Path_) -> bool:
    """Values a child pack replaces whole instead of merging: a room's furnishing list (furnishing.<room>.required
    or .optional) is that room's list, so a condo's two-seat sofa replaces the house's three-seat one."""
    return len(path) == 3 and path[0] == "furnishing"


def _merge(parent: dict, child: dict, origin: dict[Path_, str], child_ref: str, path: Path_ = ()) -> dict:
    out = dict(parent)
    for k, cv in child.items():
        p = path + (str(k),)
        pv = parent.get(k)
        if (isinstance(pv, dict) and isinstance(cv, dict) and not _is_atomic(pv) and not _is_atomic(cv)
                and not _whole(p)):
            out[k] = _merge(pv, cv, origin, child_ref, p)
        else:
            # replaced whole: drop the parent's origins below this path
            for op in [op for op in origin if op[: len(p)] == p]:
                del origin[op]
            out[k] = copy.deepcopy(cv)
            for leaf in _leaves(cv, p):
                origin[leaf] = child_ref
    return out


@dataclass
class Pack:
    kind: str
    id: str
    version: str
    data: dict[str, Any]
    chain: list[str]                       # ["child@v", "parent@v", ...]
    origin: dict[Path_, str] = field(repr=False)
    files: list[Path] = field(default_factory=list, repr=False)

    @property
    def ref(self) -> str:
        return f"{self.id}@{self.version}"

    def section(self, name: str) -> Any:
        return self.data.get(name)

    def origin_of(self, *path: str) -> str:
        """Pack ref that supplied the value at this path (or the nearest ancestor that did)."""
        p = tuple(path)
        while p:
            if p in self.origin:
                return self.origin[p]
            # any leaf below p? all from one pack -> report it
            below = {v for k, v in self.origin.items() if k[: len(p)] == p}
            if len(below) == 1:
                return below.pop()
            p = p[:-1]
        return self.ref

    def is_inherited(self, *path: str) -> bool:
        return self.origin_of(*path) != self.ref


UNCITED_MARKERS = ("to add", "todo", "tbd")


def uncited_benchmarks(data: Any, path: Path_ = ()) -> list[str]:
    """Dotted paths of values marked `benchmark` whose source says the citation is still missing.

    A `benchmark` status claims a citable common-practice source; without one the value is `unverified`.
    """
    out: list[str] = []
    if isinstance(data, dict):
        if data.get("status") == "benchmark" and any(m in str(data.get("source", "")).lower() for m in UNCITED_MARKERS):
            out.append(".".join(path))
        for k, v in data.items():
            out.extend(uncited_benchmarks(v, path + (str(k),)))
    return out


_CACHE: dict[tuple, tuple[list, Pack]] = {}


def _stamp(files: list[Path]) -> list:
    return [(f, f.stat().st_mtime_ns, f.stat().st_size) for f in files if f.is_file()]


def load_pack(kind: str, pack_id: str, dirs: list[Path] | None = None) -> Pack:
    """A pack with its parents merged in. Parsed and validated once, again only when one of its files changes."""
    dirs = [Path(d) for d in (dirs if dirs is not None else search_dirs())]
    key = (kind, pack_id, tuple(dirs), find_pack_file(kind, pack_id, dirs))
    hit = _CACHE.get(key)
    if hit and hit[0] == _stamp(hit[1].files) and \
            all(find_pack_file(kind, f.stem, dirs) == f for f in hit[1].files):
        return copy.deepcopy(hit[1])
    pack = _load_pack(kind, pack_id, dirs)
    _CACHE[key] = (_stamp(pack.files), copy.deepcopy(pack))
    return pack


def _load_pack(kind: str, pack_id: str, dirs: list[Path], _seen: tuple[str, ...] = ()) -> Pack:
    if pack_id in _seen:
        raise PackError(f"circular extends: {' -> '.join(_seen + (pack_id,))}")
    path = find_pack_file(kind, pack_id, dirs)
    raw = read_yaml(path)
    if not isinstance(raw, dict):
        raise PackError(f"{path}: pack must be a mapping")
    missing = [k for k in META_KEYS if k not in raw]
    if missing:
        raise PackError(f"{path}: missing {', '.join(missing)}")
    if not raw.get("extends"):
        # a root pack must be complete on its own; a child is checked after merging
        errs = validate_pack(raw)
        if errs:
            raise PackError(f"{path}: " + "; ".join(errs[:8]))
    if raw.get("pack_kind") != kind:
        raise PackError(f"{path}: pack_kind is {raw.get('pack_kind')!r}, expected {kind!r}")
    if raw.get("pack_id") != pack_id:
        raise PackError(f"{path}: pack_id {raw.get('pack_id')!r} does not match file name {pack_id!r}")

    ref = f"{raw['pack_id']}@{raw['pack_version']}"
    origin: dict[Path_, str] = {}
    parent_id = raw.get("extends")
    if parent_id:
        parent = _load_pack(kind, parent_id, dirs, _seen + (pack_id,))
        origin = dict(parent.origin)
        data = _merge(parent.data, raw, origin, ref)
        _unborrow(data, raw, origin, path)
        chain = [ref, *parent.chain]
        files = [path, *parent.files]
    else:
        data = copy.deepcopy(raw)
        for leaf in _leaves(data):
            origin[leaf] = ref
        chain = [ref]
        files = [path]

    errs = validate_pack(data, resolved=True)
    if errs:
        raise PackError(f"{path} (after inheritance): " + "; ".join(errs[:8]))
    uncited = uncited_benchmarks(data)
    if uncited:
        raise PackError(f"{path}: status benchmark needs a citation; mark these unverified until one is added: "
                        + ", ".join(uncited[:8]))
    return Pack(kind=kind, id=raw["pack_id"], version=raw["pack_version"], data=data,
                chain=chain, origin=origin, files=files)


BLOCKING = ("pending_research", "not_regulated")


def _unborrow(data: dict, raw: dict, origin: dict[Path_, str], path: Path) -> None:
    """A key the child lists as pending research or not regulated is never taken from a parent pack:
    the parent's rule is dropped from the merged rules (and from the provenance)."""
    own = raw.get("rules") or {}
    for section in BLOCKING:
        for item in raw.get(section) or []:
            key = item["key"]
            if key in own:
                raise PackError(f"{path}: {key} is both a rule and listed under {section}")
            if key in (data.get("rules") or {}):
                del data["rules"][key]
                for op in [op for op in origin if op[:2] == ("rules", key)]:
                    del origin[op]


# --------------------------------------------------------------------------- rules


def applies(rule: dict[str, Any], building_type: str, room_types: Iterable[str] | None = None) -> bool:
    """True if the rule is scoped to this building type and (any of) these room types.

    room_types=None asks "could this rule fire anywhere in this building?".
    """
    at = rule["applies_to"]
    bts, rts = at["building_types"], at["room_types"]
    if WILDCARD not in bts and building_type not in bts:
        return False
    if room_types is None or WILDCARD in rts:
        return True
    return any(rt in rts for rt in room_types)


@dataclass(frozen=True)
class Resolved:
    key: str
    value: float
    unit: str
    status: str
    source: str
    url: str | None
    category: str
    pack: str          # pack ref that supplied the value
    fallback: bool     # True when it came from a parent pack or from the benchmark
    note: str = ""

    def provenance(self) -> dict[str, Any]:
        return {"key": self.key, "pack": self.pack, "status": self.status, "fallback": self.fallback}

    @property
    def unverified(self) -> bool:
        return self.status == "unverified"


class Resolver:
    """Rule lookup across a code pack chain, then the benchmark (and type-pack rules).

    Lookup order for one key: code pack (child, then its parents) -> benchmark.
    Type-pack rules are consulted after the code pack and before the benchmark.
    """

    def __init__(self, code: Pack, benchmark: Pack, type_pack: Pack | None = None):
        self.code, self.benchmark, self.type_pack = code, benchmark, type_pack
        self._layers: list[tuple[Pack, str]] = [(code, code.ref)]
        if type_pack is not None:
            self._layers.append((type_pack, type_pack.ref))
        self._layers.append((benchmark, None))  # benchmark is always a fallback relative to the code pack

    def _resolve(self, pack: Pack, key: str, rule: dict[str, Any], primary: str | None) -> Resolved:
        src = pack.origin_of("rules", key)
        fallback = primary is None or src != primary
        return Resolved(key=key, value=rule["value"], unit=rule["unit"], status=rule["status"],
                        source=rule["source"], url=rule.get("url"), category=rule["category"],
                        pack=src, fallback=fallback, note=rule.get("note", ""))

    def lookup(self, key: str, building_type: str, room_type: str | None = None) -> Resolved | None:
        """First applicable rule for `key` in lookup order, or None."""
        rts = None if room_type is None else [room_type]
        for pack, primary in self._layers:
            rule = (pack.section("rules") or {}).get(key)
            if rule is not None and applies(rule, building_type, rts):
                return self._resolve(pack, key, rule, primary)
        return None

    def applicable(self, building_type: str, room_types: Iterable[str] | None = None,
                   category: str | None = None) -> list[Resolved]:
        """Every rule that can fire for this building type (and room types). Earlier layers shadow later ones."""
        rts = list(room_types) if room_types is not None else None
        seen: set[str] = set()
        out: list[Resolved] = []
        for pack, primary in self._layers:
            for key, rule in (pack.section("rules") or {}).items():
                if key in seen:
                    continue
                if category and rule["category"] != category:
                    continue
                if applies(rule, building_type, rts):
                    seen.add(key)
                    out.append(self._resolve(pack, key, rule, primary))
        return out


def load_blocks(ids: Iterable[str], dirs: list[Path] | None = None) -> dict[str, tuple[str, dict[str, Any]]]:
    """Merge block libraries in order. Returns block_id -> (library ref, block). First library wins."""
    out: dict[str, tuple[str, dict[str, Any]]] = {}
    for bid in ids:
        lib = load_pack("blocks", bid, dirs)
        for name, blk in lib.data["blocks"].items():
            out.setdefault(name, (lib.origin_of("blocks", name), blk))
    return out
