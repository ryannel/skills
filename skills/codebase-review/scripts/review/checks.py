"""The project's own checks: which there are, what they report now, and every exception to them."""

from __future__ import annotations

import collections
import concurrent.futures
import re
import subprocess
import time

from .repo import Fail, Repo
from .step import Found, Options

CONFIGS = re.compile(
    r"(^|/)(clippy\.toml|\.clippy\.toml|rustfmt\.toml|\.rustfmt\.toml|deny\.toml|ruff\.toml|\.ruff\.toml|mypy\.ini|"
    r"pyrightconfig\.json|\.pre-commit-config\.yaml|lefthook\.ya?ml|eslint\.config\.\w+|\.eslintrc(\.\w+)?|"
    r"\.oxlintrc\.json|oxlint\.config\.\w+|biome\.jsonc?|tsconfig\.json|\.dependency-cruiser\.\w+|knip\.jsonc?|"
    r"\.importlinter|tach\.toml|sgconfig\.ya?ml|\.golangci\.ya?ml|\.editorconfig)$|^\.github/workflows/[^/]+\.ya?ml$")
EXCEPTIONS = (
    # (language, pattern with the rules in group 1 and the rest, where a reason may be, in group 2)
    ("rust", re.compile(r"#!?\[(?:expect|allow)\(\s*([\w:,\s]+?)\s*,?\s*(reason\s*=\s*\"[^\"]*\")?\s*,?\s*\)\]")),
    ("python", re.compile(r"#\s*(?:noqa|type:\s*ignore|pyright:\s*ignore|ruff:\s*noqa|pragma:\s*no cover)"
                          r"(?:\s*[:\[]\s*([\w, -]+?)\]?)?(?=\s|$)([^\n]*)")),
    ("javascript", re.compile(r"(?:eslint-disable(?:-next-line|-line)?|oxlint-disable(?:-next-line|-line)?|biome-ignore)"
                              r"\s*([\w@/, -]*?)(?=\s*(?:--|:|\*/|$))\s*((?:--|:)[^\n*]*)?", re.M)),
    ("typescript", re.compile(r"@ts-(ignore|expect-error|nocheck)\b([^\n*]*)")),
)
LANGUAGE = {".rs": ("rust",), ".py": ("python",),
            **dict.fromkeys((".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx"), ("javascript", "typescript"))}
PLACE = re.compile(r"^\s*(?:-->\s*)?((?:[\w.@+-]+/)*[\w.@+-]+\.\w+)[:(](\d+)(?:[:,]\d+)?\)?:?\s*(.*)$")
OUTPUT_KEPT = 4000
BLAME_SECONDS = 20          # git blame takes seconds a file in a long history, so the fullest files go first


def measure(repo: Repo, options: Options) -> Found:
    found = Found()
    exceptions = [e for f in repo.of("source", "tests") for e in _exceptions(f.path, f.ext, repo.text(f.path))]
    _date(repo, exceptions)
    rules = collections.Counter(rule for e in exceptions for rule in e["rules"])
    ages = [e["days_old"] for e in exceptions if e["days_old"] is not None]
    found.facts = {
        "configured": sorted(p for p in repo.files if CONFIGS.search(p) or _holds_settings(repo, p)),
        "exceptions": len(exceptions),
        "exceptions_without_a_reason": sum(not e["reason"] for e in exceptions),
        "exceptions_by_rule": dict(rules.most_common(40)),
        "oldest_exception_days": max(ages, default=None),
        "every_exception": exceptions,
    }
    for command in options.checks:
        _run(repo, command, found)
    if undated := len(exceptions) - len(ages):
        found.missing.append(f"how old {undated} of the {len(exceptions)} exceptions are")
    if not options.checks:
        found.missing.append("what the project's own checks report: name them with --check")
    return found


def _holds_settings(repo: Repo, path: str) -> bool:
    """Whether a manifest also configures checks, such as [workspace.lints] or [tool.ruff]."""
    marks = {"Cargo.toml": r"^\[(workspace\.)?lints\.\w+\]",
             "pyproject.toml": r"^\[tool\.(ruff|mypy|pyright|pylint|importlinter|vulture)\b"}
    mark = marks.get(path.rsplit("/", 1)[-1])
    return bool(mark and re.search(mark, repo.text(path), re.M))


def _exceptions(path: str, ext: str, text: str):
    for language, pattern in EXCEPTIONS:
        if language not in LANGUAGE.get(ext, ()):
            continue
        for m in pattern.finditer(text):
            reason = re.sub(r"^\s*(?:reason\s*=\s*\"|--|:|#|-|—)?\s*|\"?\s*$", "", m[2] or "")
            yield {"file": path, "line": text.count("\n", 0, m.start()) + 1, "language": language,
                   "rules": [r for r in re.split(r"[\s,]+", m[1] or "") if r] or ["everything"], "reason": reason,
                   "days_old": None}


def _date(repo: Repo, exceptions: list[dict]) -> None:
    """How long each exception has stood, from git blame, for as many as the time allows."""
    by_file = collections.defaultdict(list)
    for e in exceptions:
        by_file[e["file"]].append(e)
    now, stop = time.time(), time.monotonic() + BLAME_SECONDS

    def blame(path: str) -> None:
        if time.monotonic() > stop:
            return
        lines = sorted({e["line"] for e in by_file[path]})
        try:
            printed = repo.git("blame", "--porcelain", *(f"-L{n},{n}" for n in lines), repo.commit, "--", path)
        except Fail:
            return
        when, commit, line = {}, "", {}
        for row in printed.splitlines():
            if m := re.match(r"([0-9a-f]{40}) \d+ (\d+)", row):
                commit = m[1]
                line[int(m[2])] = commit
            elif row.startswith("author-time "):
                when[commit] = int(row.split()[1])
        for e in by_file[path]:
            if stamp := when.get(line.get(e["line"], "")):
                e["days_old"] = round((now - stamp) / 86400)

    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        list(pool.map(blame, sorted(by_file, key=lambda path: -len(by_file[path]))))


def _run(repo: Repo, command: str, found: Found) -> None:
    """Run one of the project's checks in the user's checkout, where its dependencies are installed."""
    started = time.monotonic()
    p = subprocess.run(command, shell=True, cwd=repo.root, capture_output=True, text=True, errors="replace")
    printed = p.stdout + p.stderr
    found.facts.setdefault("ran", []).append(
        {"command": command, "exit": p.returncode, "seconds": round(time.monotonic() - started),
         "output_ends": printed[-OUTPUT_KEPT:]})
    if p.returncode == 0:
        return
    before, places = "", 0
    for row in printed.splitlines():
        if (m := PLACE.match(row)) and m[1] in repo.tree:
            found.broken.append({"check": command, "file": m[1], "line": int(m[2]), "what": m[3] or before})
            places += 1
        elif row.strip():
            before = row.strip()
    if not places:
        found.broken.append({"check": command, "file": None, "line": None, "what": f"failed with exit code {p.returncode}"})
