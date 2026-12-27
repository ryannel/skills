"""The parts a system is divided into, what each one uses, and what changes together across them."""

from __future__ import annotations

import collections
import itertools
import json
import re
import tomllib

from . import graph
from .repo import VENDORED, Repo
from .step import Found, Options

ROOT = "(root)"
LARGEST_SHARE = 0.25    # a folder holding more of the source than this is divided further
DEEPEST = 5
WIDE_COMMIT = 40        # a commit touching more files than this says little about what belongs together
ARM = re.compile(r"\b([A-Z]\w+)::([A-Z]\w+)\b(?=[^\n;]*=>)|\bcase\s+([A-Z]\w+)\.([A-Za-z]\w+)\s*:")
LITERAL = re.compile(r"\b(\w+)\s*(?:===?|is)\s*[\"']([\w-]+)[\"']")


def load_toml(text: str) -> dict:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return {}


def load_json(text: str) -> dict:
    try:
        data = json.loads(text)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def packages(repo: Repo) -> dict[str, tuple[str, dict[str, set[str]]]]:
    """folder -> (package name, {"uses": names it depends on, "uses in tests": the same for tests)."""
    found = {}
    for path in repo.files:
        if VENDORED.search(path):
            continue
        folder, _, name = path.rpartition("/")
        if name == "Cargo.toml":
            data = load_toml(repo.text(path))
            title = data.get("package", {}).get("name")
            tables = [data, *data.get("target", {}).values()]
            uses = {_crate(k, v) for t in tables for k, v in {**t.get("dependencies", {}),
                                                              **t.get("build-dependencies", {})}.items()}
            tests = {_crate(k, v) for t in tables for k, v in t.get("dev-dependencies", {}).items()}
        elif name == "package.json":
            data = load_json(repo.text(path))
            title = data.get("name")
            uses = {*(data.get("dependencies") or {}), *(data.get("peerDependencies") or {})}
            tests = set(data.get("devDependencies") or {})
        elif name == "pyproject.toml":
            data = load_toml(repo.text(path)).get("project", {})
            title = data.get("name")
            uses = {re.split(r"[^\w.-]", d, maxsplit=1)[0] for d in data.get("dependencies", [])}
            tests = set()
        else:
            continue
        if title:
            found[folder] = (title, {"uses": uses, "uses in tests": tests - uses})
    return found


def _crate(name: str, spec) -> str:
    return spec.get("package", name) if isinstance(spec, dict) else name


def _folders(repo: Repo) -> list[str]:
    """The top folders of the source, dividing any that holds most of it."""
    source = repo.of("source")
    total = sum(f.lines for f in source) or 1

    def divide(prefix: str, depth: int) -> list[str]:
        inside = collections.Counter()
        for f in source:
            if f.path.startswith(prefix) and "/" in (rest := f.path[len(prefix):]):
                inside[prefix + rest.split("/", 1)[0]] += f.lines
        result = []
        for folder, lines in inside.items():
            children = divide(folder + "/", depth + 1) if lines / total > LARGEST_SHARE and depth < DEEPEST else []
            result += [folder, *children] if children else [folder]
        return result

    return divide("", 0)


class Parts:
    """Which part each file is in. Packages with a manifest are the parts where they hold most of the source, and what is
    outside them goes by its top folder. Otherwise folders are the parts."""

    def __init__(self, repo: Repo):
        self.packages = {f: p for f, p in packages(repo).items() if f}
        source = repo.of("source")
        self.packages = {f: p for f, p in self.packages.items() if any(s.path.startswith(f + "/") for s in source)}
        held = sum(s.lines for s in source if any(s.path.startswith(f + "/") for f in self.packages))
        self.by_package = len(self.packages) > 1 and held > sum(s.lines for s in source) / 2
        self.folders = sorted(self.packages if self.by_package else _folders(repo), key=len, reverse=True)
        self._known: dict[str, str] = {}

    def of(self, path: str) -> str:
        if path not in self._known:
            outside = path.split("/")[0] if self.by_package and "/" in path else ROOT     # such as scripts/
            self._known[path] = next((f for f in self.folders if path.startswith(f + "/")), outside)
        return self._known[path]


def measure(repo: Repo, options: Options) -> Found:
    found = Found()
    parts = repo.parts
    files, unread = repo.imports
    if unread:
        found.missing.append("imports in " + ", ".join(sorted(unread)) + " files aren't read")

    uses: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for path, targets in files.items():
        for target in targets:
            if parts.of(path) != parts.of(target):
                uses[parts.of(path)][parts.of(target)] += 1
    if parts.by_package:
        folder_of = {name: folder for folder, (name, _) in parts.packages.items()}
        for folder, (_, needs) in parts.packages.items():
            for name in needs["uses"] & folder_of.keys():
                uses[folder][folder_of[name]] += 0      # names it, even if no import was resolved

    source = repo.of("source")
    lines = collections.Counter()
    for f in source:
        lines[parts.of(f.path)] += f.lines
    names = [p for p, _ in lines.most_common()]
    between = {p: set(uses[p]) for p in names}
    instability = graph.instability(between)
    circles = graph.cycles(files)
    for a, b in graph.leans_on_less_stable(between):
        found.lead("steady part that leans on a less steady one", a, None,
                   f"instability {instability[a]:.2f}, and it uses {b}, at {instability[b]:.2f}", other=b)
    found.facts = {
        "divided_by": "package manifests" if parts.by_package else "folders",
        "parts": [{"part": p, "lines": lines[p], "uses": sorted(uses[p]),
                   "used_by": sorted(q for q in names if p in uses[q]), "instability": round(instability[p], 2)}
                  for p in names],
        "propagation_cost_percent": round(100 * graph.propagation_cost(between)),
        "part_cycles": _circles(between, graph.cycles(between)),
        "file_cycles": _circles(files, circles[:20]), "files_in_cycles": sum(map(len, circles)),
        **_changes_together(repo, found),
        "same_choice_in_many_files": _same_choice(repo),
    }
    return found


def _circles(uses: dict[str, set[str]], groups: list[list[str]]) -> list[dict]:
    return [{"members": g, "links": sum(len(uses[n] & set(g)) for n in g), "cut": graph.links_to_cut(uses, g)}
            for g in groups]


def _changes_together(repo: Repo, found: Found) -> dict:
    parts, imports = repo.parts, repo.imports[0]
    kinds = {f.path: f.kind for f in repo.files.values()}
    changed, together, file_pairs = collections.Counter(), collections.Counter(), collections.Counter()
    across = code_commits = 0
    for c in repo.commits:
        paths = [p for p in c.paths if kinds.get(p) == "source"]
        if not paths:
            continue
        code_commits += 1
        touched = sorted({parts.of(p) for p in paths})
        across += len(touched) > 1
        if len(paths) > WIDE_COMMIT:
            continue
        changed.update(paths)
        together.update(itertools.combinations(touched, 2))
        file_pairs.update(itertools.combinations(sorted(paths), 2))
    tied = []
    for (a, b), n in file_pairs.items():
        share = n / min(changed[a], changed[b])
        if n >= 5 and share >= 0.5 and parts.of(a) != parts.of(b):
            tied.append({"files": (a, b), "commits": n, "share": round(share, 2)})
        if n >= 8 and share >= 0.6 and b not in imports.get(a, ()) and a not in imports.get(b, ()) \
                and not _names(repo, a, b) and not _names(repo, b, a):
            found.lead("files that change together with nothing linking them", a, None,
                       f"{n} commits, {share:.0%} of the smaller file's, also changed {b}", other=b, commits=n)
    return {
        "code_commits": code_commits,
        "commits_touching_several_parts": across,
        "parts_that_change_together": [{"parts": pair, "commits": n} for pair, n in together.most_common(20)],
        "files_in_different_parts_that_change_together": sorted(tied, key=lambda t: -t["commits"])[:30],
    }


def _names(repo: Repo, path: str, other: str) -> bool:
    """Whether a file mentions another by its name, as `mod other;` or `include_str!("other.wgsl")` does, or shares it, as
    water.rs and water.wgsl do."""
    folder, _, name = other.rpartition("/")
    stem = name.split(".")[0]
    if path.rsplit(".", 1)[0] == other.rsplit(".", 1)[0]:
        return True
    if stem in ("mod", "index", "lib", "main", "__init__"):
        stem = folder.rsplit("/", 1)[-1]
    return bool(re.search(rf"\b{re.escape(stem)}\b", repo.text(path)))


def _same_choice(repo: Repo) -> list[dict]:
    """The enums and names that three or more files branch on by the same values: where special cases gather."""
    seen: dict[str, dict[str, set[str]]] = collections.defaultdict(lambda: collections.defaultdict(set))
    for f in repo.of("source"):
        text = repo.text(f.path)
        for m in ARM.finditer(text):
            if m[1] != "Self":
                seen[m[1] or m[3]][f.path].add(m[2] or m[4])
        for m in LITERAL.finditer(text):
            seen[m[1]][f.path].add(m[2])
    found = []
    for name, files in seen.items():
        shared = {value for value, n in collections.Counter(v for ways in files.values() for v in ways).items() if n >= 3}
        wide = sorted(path for path, ways in files.items() if len(ways & shared) >= 2)
        if len(wide) >= 3:
            found.append({"on": name, "files": wide})
    return sorted(found, key=lambda c: -len(c["files"]))[:30]
