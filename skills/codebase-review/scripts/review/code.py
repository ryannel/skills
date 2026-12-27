"""Size, complexity, copies and dead code."""

from __future__ import annotations

import csv
import io
import re
import tempfile
from pathlib import Path

from .repo import Repo
from .step import Found, NotMeasured, Options, read_json, run_tool
from .test_code import tests_in

JSCPD_READS = {".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}   # languages jscpd finds dead code in
COPY_LINES, COPY_TOKENS = 8, 70


def functions(repo: Repo, options: Options) -> list[dict]:
    printed = run_tool("lizard", "--csv", "-t", "4", ".", cwd=repo.exported, options=options)
    found = []
    for row in csv.reader(io.StringIO(printed)):
        if len(row) < 11 or not row[0].isdigit():
            continue
        found.append({"file": row[6].removeprefix("./"), "name": row[7], "line": int(row[9]), "lines": int(row[0]),
                      "complexity": int(row[1]), "parameters": int(row[3])})
    return found


def measure(repo: Repo, options: Options) -> Found:
    found = Found()
    source = repo.of("source")
    paths = {f.path for f in source}
    try:
        measured = [f for f in functions(repo, options) if f["file"] in paths]
        if paths and not measured:
            raise NotMeasured("lizard returned no functions for the selected source")
        found.detail["functions"] = measured
    except NotMeasured as e:
        found.missing.append(f"function size and complexity: {e}")
    in_source = found.detail.get("functions", [])
    found.facts = {
        "files": {kind: {"files": len(fs), "lines": sum(f.lines for f in fs)}
                  for kind in ("source", "tests", "docs", "config", "data") if (fs := repo.of(kind))},
        "left_out": repo.left_out,
        "source_files_over_1000_lines": sum(f.lines > 1000 for f in source),
        "functions": len(in_source),
        "functions_over_100_lines": sum(f["lines"] > 100 for f in in_source),
        "largest_functions": sorted(in_source, key=lambda f: -f["lines"])[:20],
        "most_complex_functions": sorted(in_source, key=lambda f: -f["complexity"])[:20],
    }
    _never_named_again(repo, in_source, found)
    return found


def _never_named_again(repo: Repo, functions_: list[dict], found: Found) -> None:
    """A function whose name occurs once in the whole repository, where it is defined, may be dead."""
    tests = {name for path in {f["file"] for f in functions_}
             for name, _, _ in tests_in(repo.files[path].ext, repo.text(path))}
    for f in functions_:
        name = re.split(r"::|\.", f["name"])[-1]
        if Path(f["file"]).suffix not in JSCPD_READS and repo.words[name] == 1 and name != "main" and name not in tests:
            found.lead("may be dead code", f["file"], f["line"], f"`{name}` is not named anywhere else",
                       lines=f["lines"])


def copies(repo: Repo, options: Options) -> Found:
    """Repeated code, and dead code in the languages jscpd understands."""
    found = Found()
    with tempfile.TemporaryDirectory() as folder:
        common = ["--no-gitignore", "--workers", "4", "--silent", "-r", "json", "-o", folder]
        run_tool("jscpd", "--min-lines", str(COPY_LINES), "--min-tokens", str(COPY_TOKENS), *common, ".",
                 cwd=repo.exported, options=options)
        report = read_json(Path(folder) / "jscpd-report.json")
        total = report["statistics"]["total"]
        found.facts = {"copied_lines": total["duplicatedLines"], "copied_percent": round(total["percentage"], 1),
                       "pairs": total["clones"]}
        found.detail = {"ranges": [(side["name"], side["start"], side["end"]) for pair in report["duplicates"]
                                   for side in (pair["firstFile"], pair["secondFile"])]}
        for pair in report["duplicates"]:
            a, b = pair["firstFile"], pair["secondFile"]
            found.lead("may be copied code", a["name"], a["start"],
                       f"{pair['lines']} lines also at {b['name']}:{b['start']}", lines=pair["lines"],
                       other=b["name"])
        if any(f.ext in JSCPD_READS for f in repo.of("source")):
            run_tool("jscpd", "--dead-code", *common, ".", cwd=repo.exported, options=options)
            imported = set().union(*repo.imports[0].values())
            for dead in read_json(Path(folder) / "basta-report.json")["findings"]:
                if dead["category"] == "unused-file" and dead["path"] in imported:
                    continue        # jscpd misses imports through sys.path
                found.lead("may be dead code", dead["path"], dead["start"]["line"], dead["message"],
                           lines=dead["lines"], confidence=dead["confidence"])
    found.leads.sort(key=lambda lead: -lead["lines"])
    return found
