"""Pack research tools: which keys the stages read, who supplies them, validation, review table, activation.

`keys_read()` scans the stage code (not the packs) for the rule keys it looks up:
- literal keys ("construction.door.jamb");
- f-string keys, read as patterns ("construction.wall.{t}.thickness" -> construction.wall.*.thickness);
- prefixes ("egress.corridor.min_width." -> every key below it);
- whole categories, read through Resolver.applicable(category="egress").
So pack-research researches only what a stage can use.
"""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from .packs import (DEFAULT_PACKS_DIR, DRAFTS_DIR, KIND_DIRS, Pack, PackError, Resolver, applies, find_pack_file,
                    list_packs, load_pack, read_yaml, search_dirs)

SRC = Path(__file__).resolve().parent
#: categories a jurisdiction regulates (code packs); the rest stay in base/benchmark.yaml
CODE_CATEGORIES = ("planning", "egress", "room_minimums", "sanitary", "accessibility", "climate")
_ROOTS = CODE_CATEGORIES + ("construction", "ergonomics", "clearances", "parking", "furniture_minimums", "layout")
_KEY = re.compile(r"""(f?)(["'])((?:%s)\.[^"'\s]*)\2""" % "|".join(_ROOTS))
_CAT = re.compile(r"""category\s*=\s*["'](\w+)["']""")
_PREFIX = re.compile(r"""startswith\(\s*["']([a-z0-9_.]+)["']""")
_SECTION = re.compile(r"""(?:data\[|data\.get\(|section\()\s*["'](\w+)["']""")
SKIP = {"packs.py", "packtools.py", "cli.py"}

#: type-pack sections the pack schema defines (the scan says which the stages read)
TYPE_SECTIONS = ("room_types", "site", "programme", "capacity", "areas", "adjacency", "zones", "routes", "grid",
                 "archetypes", "precedents", "blocks", "furnishing", "interior", "rules")


@dataclass
class KeysRead:
    exact: dict[str, set[str]] = field(default_factory=dict)       # key -> files
    patterns: dict[str, set[str]] = field(default_factory=dict)    # glob -> files
    categories: dict[str, set[str]] = field(default_factory=dict)  # category -> files
    sections: dict[str, set[str]] = field(default_factory=dict)    # type-pack section -> files

    def readers(self, key: str, category: str | None = None) -> set[str]:
        """Files that read this key (empty: no stage reads it)."""
        out = set(self.exact.get(key, set()))
        for pat, files in self.patterns.items():
            if fnmatch.fnmatchcase(key, pat):
                out |= files
        cat = category or key.split(".")[0]
        out |= self.categories.get(cat, set())
        return out


def keys_read(src: Path = SRC) -> KeysRead:
    kr = KeysRead()
    for f in sorted(src.glob("*.py")):
        if f.name in SKIP:
            continue
        text = f.read_text(encoding="utf-8")
        for fpre, _q, body in _KEY.findall(text):
            if fpre and "{" in body:
                pat = re.sub(r"\*[^.]*", "*", re.sub(r"\{[^}]*\}?", "*", body))
                kr.patterns.setdefault(pat, set()).add(f.stem)
            elif body.endswith("."):
                kr.patterns.setdefault(body + "*", set()).add(f.stem)
            elif re.fullmatch(r"[a-z0-9_]+(\.[a-z0-9_]+)+", body):
                kr.exact.setdefault(body, set()).add(f.stem)
        for m in _CAT.finditer(text):
            # applicable(category=...) followed by a startswith() filter reads only that prefix
            near = _PREFIX.search(text, m.end(), m.end() + 200)
            if near and near.group(1).startswith(m.group(1) + "."):
                kr.patterns.setdefault(near.group(1) + "*", set()).add(f.stem)
            else:
                kr.categories.setdefault(m.group(1), set()).add(f.stem)
        for sec in _SECTION.findall(text):
            if sec in TYPE_SECTIONS:
                kr.sections.setdefault(sec, set()).add(f.stem)
    return kr


# --------------------------------------------------------------------------- supply


@dataclass
class Supply:
    key: str
    category: str
    readers: set[str]
    state: str            # own | inherited | benchmark | pending | not_regulated | missing | n/a
    pack: str = ""
    value: str = ""
    status: str = ""
    note: str = ""


def _blocking(pack: Pack, section: str, key: str, bt: str) -> dict | None:
    for p in pack.data.get(section) or []:
        if p["key"] == key and applies(p, bt):
            return p
    return None


def all_rule_keys(dirs: list[Path]) -> dict[str, tuple[str, list[dict]]]:
    """key -> (category, scopes) over every code and benchmark pack on the path, incl. pending/not-regulated lists.
    A scope is an applies_to; it says which building types some pack thinks the key concerns."""
    out: dict[str, tuple[str, list[dict]]] = {}
    found = list_packs(dirs)
    for kind in ("code", "benchmark"):
        for pid in found[kind]:
            try:
                pk = load_pack(kind, pid, dirs)
            except PackError:
                continue
            for k, r in (pk.data.get("rules") or {}).items():
                out.setdefault(k, (r["category"], []))[1].append(r)
            for sec in ("pending_research", "not_regulated"):
                for p in pk.data.get(sec) or []:
                    out.setdefault(p["key"], (p["key"].split(".")[0], []))[1].append(p)
    return out


def supply(code: str, building_type: str, *, type_id: str | None = None, benchmark: str = "benchmark",
           dirs: list[Path] | None = None, kinds: str = "code") -> list[Supply]:
    """Every key the stages read, and which pack supplies it for this building type (a fallback report).

    missing: some pack on the path scopes the key to this building type, but this chain neither supplies it
    nor lists it as pending or not regulated. n/a: packs scope it only to other building types, or none
    defines it (a stage's optional fallback name)."""
    dirs = dirs or search_dirs()
    kr = keys_read()
    cp, bp = load_pack("code", code, dirs), load_pack("benchmark", benchmark, dirs)
    tp = load_pack("type", type_id, dirs) if type_id else None
    res = Resolver(cp, bp, tp)
    universe = all_rule_keys(list(dict.fromkeys(dirs + [DRAFTS_DIR])))
    for k in kr.exact:
        universe.setdefault(k, (k.split(".")[0], []))
    out = []
    for key in sorted(universe):
        cat, scopes = universe[key]
        if kinds == "code" and cat not in CODE_CATEGORIES:
            continue
        readers = kr.readers(key, cat)
        if not readers:
            continue
        s = Supply(key, cat, readers, "missing")
        r = res.lookup(key, building_type)
        if r is not None:
            s.pack, s.value, s.status = r.pack, f"{r.value:g} {r.unit}", r.status
            s.state = "own" if r.pack == cp.ref else ("benchmark" if r.pack.startswith(bp.id + "@") else
                                                      "type" if tp and r.pack in tp.chain else "inherited")
        elif (p := _blocking(cp, "pending_research", key, building_type)):
            s.state, s.pack, s.note = "pending", cp.ref, p["note"]
        elif (p := _blocking(cp, "not_regulated", key, building_type)):
            s.state, s.pack, s.note, s.status = "not_regulated", cp.ref, p["note"], p["status"]
        elif not any(applies(sc, building_type) for sc in scopes):
            s.state = "n/a"
        out.append(s)
    return out


# --------------------------------------------------------------------------- validate


@dataclass
class Validation:
    pack: Pack | None
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    infos: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def _walk(data, path=()):
    if isinstance(data, dict):
        if "source" in data:
            yield path, data
        for k, v in data.items():
            yield from _walk(v, path + (str(k),))
    elif isinstance(data, list):
        for i, v in enumerate(data):
            yield from _walk(v, path + (str(i),))


def is_draft(path: Path) -> bool:
    return DRAFTS_DIR in path.resolve().parents


def validate(kind: str, pack_id: str, *, dirs: list[Path] | None = None,
             building_types: list[str] | None = None) -> Validation:
    """Schema (raw and after inheritance), inheritance, citations, and keys the stages read that nothing supplies."""
    dirs = dirs or search_dirs(drafts=True)
    try:
        pk = load_pack(kind, pack_id, dirs)
    except PackError as e:
        return Validation(None, [str(e)])
    v = Validation(pk)
    path = pk.files[0]
    raw = read_yaml(path)
    v.infos.append(f"chain: {' -> '.join(pk.chain)}")
    if is_draft(path):
        v.infos.append(f"draft ({path.relative_to(DEFAULT_PACKS_DIR)}): not active until approved and "
                       f"`fps pack activate {kind} {pack_id} --by <name>` is run")
    # citations: own values only (inherited ones are the parent's to answer for)
    for p, val in _walk(raw):
        where = ".".join(p) or "(top)"
        st, url = val.get("status"), val.get("url")
        if st in ("code", "secondary") and not url:
            v.errors.append(f"{where}: status {st} needs a url (or mark it unverified)")
        if st == "unverified" and url is None and kind == "code":
            v.warnings.append(f"{where}: unverified (no url)")
    for p in raw.get("precedents") or []:
        if not p.get("url"):
            v.errors.append(f"precedent {p.get('name')}: needs a url")
    if kind == "type" and not pk.data.get("abstract"):
        n = len(pk.data.get("precedents") or [])
        if not 3 <= n <= 5:
            v.warnings.append(f"{n} precedent(s): pack-research adds 3-5 built projects with sources")
        _check_type(pk, v)
    if kind == "code":
        bts = building_types or _known_building_types(dirs)
        for bt in bts:
            rows = supply(pack_id, bt, dirs=dirs)
            miss = [s.key for s in rows if s.state == "missing"]
            inh = [s for s in rows if s.state == "inherited"]
            if miss:
                v.warnings.append(f"{bt}: no value, pending or not-regulated entry for {', '.join(miss)} "
                                  "(gates fall back to the benchmark or say n/a)")
            if inh:
                v.infos.append(f"{bt}: inherited from a parent pack: " +
                               ", ".join(f"{s.key} ({s.pack})" for s in inh))
    return v


def _known_building_types(dirs: list[Path]) -> list[str]:
    out: list[str] = []
    for pid in list_packs(dirs)["type"]:
        try:
            tp = load_pack("type", pid, dirs)
        except PackError:
            continue
        if not tp.data.get("abstract"):
            out += [b for b in tp.data["building_types"] if b not in out]
    return out


def _check_type(pk: Pack, v: Validation) -> None:
    d = pk.data
    known = set(d["room_types"])
    used = set(d["programme"]["required"]) | set(d["programme"]["optional"])
    for rt in sorted(used - known):
        v.errors.append(f"programme lists {rt}, which room_types does not define")
    for rt in sorted(used):
        if rt not in d["areas"] and rt != "corridor":
            v.errors.append(f"no area rule for {rt}")
        if not any(rt in z for z in d["zones"].values()):
            v.errors.append(f"{rt} is in no zone")
    for name in ("must_touch", "never_touch", "prefer_near", "open_plan"):
        for a, b in d["adjacency"][name]:
            for rt in (a, b):
                if rt not in known:
                    v.errors.append(f"adjacency.{name}: unknown room type {rt}")
    for rt in d["programme"]["required"]:
        if d["room_types"].get(rt, {}).get("enclosed") and rt not in (d.get("furnishing") or {}):
            v.warnings.append(f"no furnishing for required room {rt}")
    if not d.get("archetypes"):
        v.errors.append("no archetypes")
    for s in TYPE_SECTIONS:
        if s not in d and s not in ("interior", "site", "rules"):
            v.errors.append(f"missing section {s}")


# --------------------------------------------------------------------------- review table


def _cell(x) -> str:
    return str(x if x is not None else "—").replace("|", "/").replace("\n", " ")


def review_table(kind: str, pack_id: str, *, dirs: list[Path] | None = None,
                 building_type: str | None = None) -> list[str]:
    """Markdown review table (key, value, source, status, from) of what this pack supplies, own and inherited."""
    dirs = dirs or search_dirs(drafts=True)
    pk = load_pack(kind, pack_id, dirs)
    rows: list[tuple] = []
    if kind == "code":
        bt = building_type
        for key, r in sorted((pk.data.get("rules") or {}).items()):
            if bt and not applies(r, bt):
                continue
            src = r["source"] + (f" <{r['url']}>" if r.get("url") else "")
            rows.append((key, f"{r['value']:g} {r['unit']}", src, r["status"], _from(pk, ("rules", key))))
        for sec, label in (("pending_research", "pending research"), ("not_regulated", "not regulated")):
            for p in pk.data.get(sec) or []:
                if bt and not applies(p, bt):
                    continue
                src = p.get("source", p["note"]) + (f" <{p['url']}>" if p.get("url") else "")
                rows.append((p["key"], label, src + (f" ({p['note']})" if p.get("source") else ""),
                             p.get("status", "—"), _from(pk, (sec,))))
    else:
        d = pk.data
        for sec in ("areas", "capacity", "grid"):
            for k, r in sorted((d.get(sec) or {}).items()):
                val = f"{r['value']:g} {r.get('unit', '')}".strip()
                if "min_m2" in r:
                    val += f" (min {r['min_m2']:g}, max {r.get('max_m2', '—')})"
                src = r["source"] + (f" <{r['url']}>" if r.get("url") else "")
                rows.append((f"{sec}.{k}", val, src, r["status"], _from(pk, (sec, k))))
        for p in d.get("precedents") or []:
            rows.append((f"precedent: {p['name']}", f"{p['architect']}, {p.get('year', '—')}, {p['location']}",
                         f"{p['source']} <{p['url']}>", "principle: " + p["principle"], _from(pk, ("precedents",))))
    out = ["| key | value | source | status | from |", "|---|---|---|---|---|"]
    out += ["| " + " | ".join(_cell(c) for c in row) + " |" for row in rows]
    return out


def _from(pk: Pack, path: tuple) -> str:
    o = pk.origin_of(*path)
    return o if o == pk.ref else f"{o} (inherited)"


# --------------------------------------------------------------------------- activate


def activate(kind: str, pack_id: str, by: str, *, today: str | None = None) -> Path:
    """Move an approved draft into the active packs and record the approval. Run only by a reviewer."""
    src = find_pack_file(kind, pack_id, [DRAFTS_DIR])
    v = validate(kind, pack_id, dirs=search_dirs(drafts=True))
    if not v.ok:
        raise PackError(f"{pack_id} does not validate: " + "; ".join(v.errors[:5]))
    dst = DEFAULT_PACKS_DIR / KIND_DIRS[kind] / src.name
    if dst.exists():
        raise PackError(f"{dst} already exists")
    text = src.read_text(encoding="utf-8")
    stamp = f"review: {{status: approved, by: {by}, date: {today or date.today().isoformat()}}}"
    new, n = re.subn(r"(?m)^review:.*$", stamp, text, count=1)
    if n != 1:
        raise PackError(f"{src}: no one-line review: field to update")
    dst.write_text(new, encoding="utf-8")
    src.unlink()
    return dst
