"""The state of the code at a glance: how each part is doing, where the hotspots are, and how both have moved.

It puts together what the other steps measured, so scan.py runs it after them. A number that stands out says where to
look. It isn't a verdict."""

from __future__ import annotations

import collections
import re
import tempfile

from . import graph
from .repo import Repo
from .step import Found, NotMeasured

RECENT_DAYS = 90
HALF_LIFE_DAYS = 14         # a change counts half as much for each fortnight since
# The SIG maintainability model: Heitlager, Kuipers and Visser, "A Practical Model for Measuring Maintainability", 2007.
# A function's cyclomatic complexity puts it in a band, and the share of all lines in each band gives the rank.
BANDS = (("very_high", 50), ("high", 20), ("moderate", 10))
COMPLEXITY_RANKS = (("++", (25, 0, 0)), ("+", (30, 5, 0)), ("o", (40, 10, 0)), ("-", (50, 15, 5)))    # moderate, high, very high
COPY_RANKS = (("++", 3), ("+", 5), ("o", 10), ("-", 20))
WORST = "--"
DEEP = 5                    # levels of indentation
LONG_FILE = 1000
TREND_POINTS = 6
GROWTH_DAYS = 30
SMALL_PART = 1000           # lines; a percentage of less than this swings too much to mean anything
STANDS_OUT = {              # measure: (the least that is worth pointing at, what to call it)
    "tangled_percent": (10, "tangled functions"), "copied_percent": (5, "copied code"),
    "deep_percent": (10, "deep nesting"), "exceptions_per_1000": (2, "exceptions to the checks"),
}
HOT_FILES = 10
INDENT = re.compile(r"^[ \t]*(?=\S)", re.M)
FUNCTION = re.compile(r"\b(?:fn|def|function|func|class)\s+(\w+)|^\s*(?:export\s+)?(?:const|let)\s+(\w+)\s*=")
DIFF_DRIVERS = "*.rs diff=rust\n*.py diff=python\n*.go diff=golang\n*.java diff=java\n*.c diff=cpp\n*.cpp diff=cpp\n"


def indentation(text: str) -> tuple[int, int, int]:
    """(lines with something on them, their levels of indentation added up, lines DEEP levels in or more).

    Indentation rises with complexity in every language, without parsing any (Hindle, Godfrey and Holt, 2008)."""
    widths = [len(m.expandtabs(4)) for m in INDENT.findall(text)]
    odd = sum(w % 4 == 2 for w in widths)
    unit = 2 if odd * 10 > sum(w > 0 for w in widths) else 4
    return len(widths), sum(w // unit for w in widths), sum(w >= DEEP * unit for w in widths)


def measure(repo: Repo, results: dict[str, Found]) -> Found:
    source = {f.path: f for f in repo.of("source")}
    if not source:
        raise NotMeasured("there is no source code")
    found = Found()
    files = _files(repo, results, source)
    trend, month_ago = _trend(repo)
    hot = sorted(files, key=lambda p: -files[p]["heat"])
    hottest = [p for p in hot[:HOT_FILES] if files[p]["heat"]]
    functions = _hot_functions(repo, hottest)
    found.facts = {
        "parts": _parts(repo, results, files, month_ago),
        "hotspots": [{"file": p, **{k: files[p][k] for k in ("lines", "complexity", "commits", "fixes", "heat_percent")},
                      "functions": functions.get(p, [])} for p in hottest],
        "half_the_heat_is_in": _files_holding_half(files, hot),
        "trend": trend,
        "read_first": sorted(files, key=lambda p: (-files[p]["recent_changes"] / (files[p]["lines"] + 30), p)),
    }
    found.detail = {"files": files}
    return found


def _files(repo: Repo, results: dict[str, Found], source: dict) -> dict[str, dict]:
    newest = repo.commits[0].time if repo.commits else 0
    commits, fixes = collections.Counter(), collections.Counter()
    recent, reworked = collections.Counter(), collections.Counter()
    for c in repo.commits:
        days = (newest - c.time) / 86400
        if days > RECENT_DAYS:
            continue
        commits.update(c.paths)
        weight = .5 ** (days / HALF_LIFE_DAYS)
        recent.update(dict.fromkeys(c.paths, weight))
        # Adding a file isn't a change to it, or every large new file would be a hotspot.
        reworked.update({path: weight for path in c.paths if repo.added_in.get(path) != c.sha})
        if c.is_fix:
            fixes.update(c.paths)
    banded = {band: collections.Counter() for band, _ in BANDS}
    for f in _detail(results, "code", "functions"):
        if band := next((band for band, above in BANDS if f["complexity"] > above), None):
            banded[band][f["file"]] += f["lines"]
    copied = collections.defaultdict(set)
    for path, first, last in _detail(results, "copies", "ranges"):
        copied[path].update(range(first, last + 1))

    files = {}
    indents = {path: indentation(repo.text(path)) for path in source}
    complexity = _complexity(source, _detail(results, "code", "functions"), {p: levels for p, (_, levels, _) in indents.items()})
    for path, f in source.items():
        full, _, deep = indents[path]
        files[path] = {"part": repo.parts.of(path), "lines": f.lines, "full_lines": full, "deep_lines": deep,
                       **{band: min(lines[path], f.lines) for band, lines in banded.items()},
                       "tangled_lines": min(banded["high"][path] + banded["very_high"][path], f.lines), "copied_lines": len(copied.get(path, ())),
                       "commits": commits[path], "fixes": fixes[path], "recent_changes": round(recent[path], 3),
                       "complexity": round(complexity[path]), "heat": reworked[path] * complexity[path]}
    total = sum(f["heat"] for f in files.values()) or 1
    for f in files.values():
        f["heat_percent"] = round(100 * f["heat"] / total, 2)
    return files


def _complexity(source: dict, functions: list[dict], levels: dict[str, int]) -> dict[str, float]:
    """path -> the cyclomatic complexity of its functions added up. Where the tool read no function in a language, its
    levels of indentation stand in, scaled to match, because the two rise together."""
    counted = collections.Counter()
    for f in functions:
        counted[f["file"]] += f["complexity"]
    read = {source[path].ext for path in counted}
    indented = sum(levels[path] for path in source if source[path].ext in read)
    scale = counted.total() / indented if indented else 1
    return {path: counted[path] if f.ext in read else levels[path] * scale for path, f in source.items()}


def _detail(results: dict[str, Found], step: str, name: str) -> list:
    return results[step].detail.get(name, []) if step in results else []


def _parts(repo: Repo, results: dict[str, Found], files: dict[str, dict], month_ago: dict[str, int] | None) -> list[dict]:
    exceptions = collections.Counter()
    if "checks" in results:
        for e in results["checks"].facts.get("every_exception", []):
            exceptions[repo.parts.of(e["file"])] += 1
    members = collections.defaultdict(list)
    for f in files.values():
        members[f["part"]].append(f)
    can_reach = _dependents(results, {part: sum(f["lines"] for f in fs) for part, fs in members.items()})
    measured_parts = {repo.parts.of(f["file"]) for f in _detail(results, "code", "functions")}

    def row(fs: list[dict], excepted: int) -> dict:
        known = {"tangled_percent": any(f["part"] in measured_parts for f in fs),
                 "copied_percent": "copies" in results and "ranges" in results["copies"].detail,
                 "deep_percent": True, "exceptions_per_1000": "checks" in results}
        lines = sum(f["lines"] for f in fs)
        measured = {"tangled_percent": 100 * sum(f["tangled_lines"] for f in fs) / lines,
                    "copied_percent": 100 * sum(f["copied_lines"] for f in fs) / lines,
                    "deep_percent": 100 * sum(f["deep_lines"] for f in fs) / max(1, sum(f["full_lines"] for f in fs)),
                    "exceptions_per_1000": 1000 * excepted / lines}
        ranks = {}
        if known["tangled_percent"]:
            shares = [100 * sum(f[band] for f in fs) / lines for band in ("moderate", "high", "very_high")]
            ranks["complexity_rank"] = next((rank for rank, most in COMPLEXITY_RANKS
                                             if all(s <= m for s, m in zip(shares, most))), WORST)
            ranks |= {f"{band}_percent": round(s, 1) for band, s in zip(("moderate", "high", "very_high"), shares)}
        if known["copied_percent"]:
            ranks["copy_rank"] = next((rank for rank, most in COPY_RANKS if measured["copied_percent"] <= most), WORST)
        return {"lines": lines, **ranks, "heat_percent": round(sum(f["heat_percent"] for f in fs), 1),
                **{k: round(v, 1) if known[k] else None for k, v in measured.items()}}

    whole = row(list(files.values()), exceptions.total())
    rows = []
    for part, fs in members.items():
        r = {"part": part, **row(fs, exceptions[part]), "depended_on_by_percent": can_reach.get(part)}
        before = month_ago.get(part, 0) if month_ago is not None else None
        r["lines_a_month_ago"] = before
        r["stands_out"] = [] if r["lines"] < SMALL_PART else [
            name for k, (least, name) in STANDS_OUT.items() if r[k] is not None and r[k] >= max(least, 1.5 * whole[k])]
        rows.append(r)
    return [{"part": "everything", **whole}, *sorted(rows, key=lambda r: -r["heat_percent"])]


def _dependents(results: dict[str, Found], lines: dict[str, int]) -> dict[str, int]:
    """part -> how much of the rest of the code depends on it, directly or through other parts, in percent."""
    if "structure" not in results or "parts" not in results["structure"].facts:
        return {}
    used_by = {p["part"]: set(p["used_by"]) for p in results["structure"].facts["parts"]}
    found = {}
    for part in used_by:
        rest = sum(lines.values()) - lines.get(part, 0)
        found[part] = round(100 * sum(lines.get(p, 0) for p in graph.reachable(used_by, part) - {part}) / rest) if rest else 0
    return found


def _files_holding_half(files: dict[str, dict], hot: list[str]) -> dict:
    total, held = sum(f["heat"] for f in files.values()), 0.0
    for n, path in enumerate(hot, 1):
        held += files[path]["heat"]
        if held >= total / 2:
            break
    return {"files": n if total else 0, "of": len(files),
            "lines_percent": round(100 * sum(files[p]["lines"] for p in hot[:n]) / sum(f["lines"] for f in files.values()))}


def _trend(repo: Repo) -> tuple[list[dict], dict[str, int] | None]:
    """The source at a few moments on the main line of history, and the lines each part had a month ago."""
    line = [(sha, int(when)) for sha, when in (x.split() for x in repo.main_line)]
    if len(line) < 2:
        return [], None
    newest, oldest = line[0][1], line[-1][1]
    if newest == oldest:
        return [], None

    def at(moment: float) -> str:
        return next((sha for sha, when in line if when <= moment), line[-1][0])

    seen: dict[str, tuple[int, int, int]] = {}
    moments = [newest - (newest - oldest) * i / (TREND_POINTS - 1) for i in range(TREND_POINTS)]
    month = newest - GROWTH_DAYS * 86400
    points, month_ago = [], None
    for moment in sorted({*moments, *([month] if month >= oldest else [])}):
        blobs = repo.source_at(at(moment))
        for blob, text in repo.read([b for b in dict.fromkeys(blobs.values()) if b not in seen]).items():
            seen[blob] = (text.count("\n"), *indentation(text)[::2])
        if moment == month:
            month_ago = collections.Counter()
            for path, blob in blobs.items():
                month_ago[repo.parts.of(path)] += seen[blob][0]
        if moment in moments:
            sizes = [seen[b] for b in blobs.values()]
            lines = sum(s[0] for s in sizes)
            points.append({"time": round(moment), "files": len(sizes), "lines": lines,
                           "deep_percent": round(100 * sum(s[2] for s in sizes) / max(1, sum(s[1] for s in sizes)), 1),
                           "in_long_files_percent": round(100 * sum(s[0] for s in sizes if s[0] > LONG_FILE) / max(1, lines))})
    return points, month_ago


def _hot_functions(repo: Repo, paths: list[str]) -> dict[str, list[dict]]:
    """The functions of these files that the most recent commits changed, going by the headings git puts on each change."""
    if not paths:
        return {}
    since = repo.commits[0].time - RECENT_DAYS * 86400
    with tempfile.NamedTemporaryFile("w", suffix=".gitattributes") as attributes:
        attributes.write(DIFF_DRIVERS)
        attributes.flush()
        log = repo.git("-c", f"core.attributesFile={attributes.name}", "log", "--no-merges", "--no-renames", "--no-ext-diff",
                       "--no-textconv", "-U0", f"--since={since}", "--format=%x01", "-p", repo.commit, "--", *paths)
    changed: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for commit in log.split("\x01"):
        path, touched = "", set()
        for line in commit.split("\n"):
            if line.startswith("+++ b/"):
                path = line[6:]
            elif line.startswith("@@ ") and (m := FUNCTION.search(line.split("@@", 2)[2])):
                touched.add((path, m[1] or m[2]))
        for path, name in touched:
            changed[path][name] += 1
    return {path: [{"name": name, "commits": n} for name, n in names.most_common(3) if n > 1]
            for path, names in changed.items()}
