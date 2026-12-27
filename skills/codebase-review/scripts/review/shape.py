"""Signs that the code could be simpler: types declared twice, interfaces with one implementation, and code that is
public though nothing outside its part names it."""

from __future__ import annotations

import collections
import itertools
import re

from .repo import Repo
from .step import Found, Options

RUST_STRUCT = re.compile(r"\bstruct\s+(\w+)(?:<[^>{]*>)?\s*(?:where[^{;]*)?\{([^}]*)\}")
RUST_FIELD = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(\w+)\s*:", re.M)
TS_TYPE = re.compile(r"\b(?:interface\s+(\w+)[^{;\n]*|type\s+(\w+)[^={;\n]*=\s*)\{([^}]*)\}")
TS_FIELD = re.compile(r"^\s*(?:readonly\s+)?(\w+)\??\s*:", re.M)
PY_CLASS = re.compile(r"^class\s+(\w+)[^\n]*:\n((?:[ \t]+[^\n]*\n|\n)*)", re.M)
PY_FIELD = re.compile(r"^ {4}(\w+)\s*:\s*\w", re.M)
RUST_TRAIT = re.compile(r"\btrait\s+(\w+)")
RUST_IMPL = re.compile(r"\bimpl(?:<[^{;]*?>)?\s+(?:[\w:]+::)?(\w+)(?:<[^{;]*?>)?\s+for\b")
RUST_PUBLIC = re.compile(r"^\s*pub\s+(?:async\s+|const\s+|unsafe\s+)*(?:fn|struct|enum|trait|const|type)\s+(\w+)", re.M)
IDENTIFIER = re.compile(r"\b[A-Za-z_]\w+")
FIELDS = 5              # types with fewer fields look alike by chance
ALIKE = 0.75            # the share of all their fields that two types have in common
TOO_COMMON = 150        # a field name in more types than this says nothing


def measure(repo: Repo, options: Options) -> Found:
    found = Found()
    types = [t for f in repo.of("source") for t in _types(f.path, f.ext, repo.text(f.path)) if len(t[3]) >= FIELDS]
    twins = _twins(types)
    for alike, a, b in twins:
        found.lead("may be one type declared twice", a[0], a[1],
                   f"`{a[2]}` shares {len(a[3] & b[3])} of {len(a[3] | b[3])} fields with `{b[2]}` in {b[0]}:{b[1]}",
                   alike=round(alike, 2))
    found.facts = {"types_with_fields": len(types), "types_nearly_the_same": len(twins)}
    if any(f.ext == ".rs" for f in repo.of("source")):
        found.facts |= _rust(repo, found)
    return found


def _types(path: str, ext: str, text: str):
    """(path, line, name, fields) for each type a file declares."""
    if ext == ".rs":
        shapes = ((m, m[1], RUST_FIELD.findall(m[2])) for m in RUST_STRUCT.finditer(text))
    elif ext in (".ts", ".tsx"):
        shapes = ((m, m[1] or m[2], TS_FIELD.findall(m[3])) for m in TS_TYPE.finditer(text))
    elif ext == ".py":
        shapes = ((m, m[1], PY_FIELD.findall(m[2])) for m in PY_CLASS.finditer(text))
    else:
        return
    for m, name, fields in shapes:
        yield path, text.count("\n", 0, m.start()) + 1, name, frozenset(fields)


def _twins(types: list[tuple]) -> list[tuple]:
    having = collections.defaultdict(list)
    for i, t in enumerate(types):
        for field in t[3]:
            having[field].append(i)
    shared = collections.Counter(pair for owners in having.values() if len(owners) <= TOO_COMMON
                                 for pair in itertools.combinations(owners, 2))
    twins = [(n / len(types[a][3] | types[b][3]), types[a], types[b]) for (a, b), n in shared.items()]
    return sorted((t for t in twins if t[0] >= ALIKE), key=lambda t: (-len(t[1][3] & t[2][3]), t[1][:2]))


def _rust(repo: Repo, found: Found) -> dict:
    implemented: collections.Counter = collections.Counter()
    named_in: dict[str, set[str]] = collections.defaultdict(set)
    for f in repo.of("source", "tests"):
        if f.ext == ".rs":
            implemented.update(RUST_IMPL.findall(repo.text(f.path)))
            for word in set(IDENTIFIER.findall(repo.text(f.path))):
                named_in[word].add(repo.parts.of(f.path))
    public, inside = collections.Counter(), collections.Counter()
    traits = once = 0
    for f in repo.of("source"):
        if f.ext != ".rs":
            continue
        text, part = repo.text(f.path), repo.parts.of(f.path)
        for m in RUST_TRAIT.finditer(text):
            traits += 1
            if implemented[m[1]] == 1:
                once += 1
                found.lead("interface with one implementation", f.path, text.count("\n", 0, m.start()) + 1,
                           f"`{m[1]}` is implemented once, tests included")
        for name in RUST_PUBLIC.findall(text):
            public[part] += 1
            inside[part] += named_in[name] == {part}
    return {"traits": traits, "traits_with_one_implementation": once, "public_items": public.total(),
            "public_but_named_only_inside": inside.total(),
            "public_by_part": [{"part": p, "public": public[p], "named_only_inside": n} for p, n in inside.most_common(20)]}
