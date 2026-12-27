"""Scratch files, proof and other files that work leaves behind, and what the ignore files let through.

This looks at the folder on disk, not at the commit, because most of these files are never committed."""

from __future__ import annotations

import os
import re
import time
from pathlib import Path

from .repo import VENDORED, Repo
from .step import Found, Options

SCRATCH = re.compile(r"^(tmp|temp|scratch\w*|proofs?|evidence|artifacts?|out|output|logs?|screenshots?|debug|backup|old)$", re.I)
BIG_FILE = 5_000_000
TIME_LIMIT = 20            # seconds spent adding up one folder before the size becomes "at least"
AGENT_IGNORES = (".ignore", ".rgignore", ".claudeignore", ".cursorignore", ".geminiignore", ".aiexclude")


def _size(folder: Path) -> dict:
    total = files = 0
    newest = 0.0
    stop = time.monotonic() + TIME_LIMIT
    for base, _dirs, names in os.walk(folder):
        for name in names:
            try:
                info = os.lstat(os.path.join(base, name))
            except OSError:
                continue
            total += info.st_size
            files += 1
            newest = max(newest, info.st_mtime)
        if time.monotonic() > stop:
            return {"bytes": total, "files": files, "at_least": True}
    return {"bytes": total, "files": files, "last_changed_days_ago": round((time.time() - newest) / 86400) if newest else None}


def measure(repo: Repo, options: Options) -> Found:
    found = Found()
    status = repo.git("status", "--porcelain=v1", "-z", "--ignored=matching", "--untracked-files=normal").split("\0")
    untracked = [s[3:] for s in status if s.startswith("?? ")]
    ignored = [s[3:] for s in status if s.startswith("!! ")]
    ignored_folders = {p.rstrip("/"): _size(repo.root / p) for p in ignored if p.endswith("/") and p.count("/") <= 2}
    # Under src/ a folder called output or log is part of the program.
    scratch = sorted(f for f in repo.folders if SCRATCH.match(f.rsplit("/", 1)[-1])
                     and "src" not in f.split("/") and not VENDORED.search(f + "/"))
    tracked = {f: sum(1 for p in repo.files if p.startswith(f + "/")) for f in scratch
               if not any(f.startswith(other + "/") for other in scratch)}
    tracked = {f: n for f, n in tracked.items() if n}
    big = sorted(((f.size, f.path) for f in repo.files.values() if f.size > BIG_FILE), reverse=True)
    found.facts = {
        "ignored_folders_on_disk": dict(sorted(ignored_folders.items(), key=lambda i: -i[1]["bytes"])[:15]),
        "tracked_scratch_folders": tracked,
        "untracked_and_not_ignored": len(untracked),
        "tracked_files_over_5_mb": len(big),
        "tracked_megabytes": round(sum(f.size for f in repo.files.values()) / 1e6),
        "ignore_files": sorted(p for p in repo.files if p.rsplit("/", 1)[-1] == ".gitignore"),
        "agent_ignore_files": [n for n in AGENT_IGNORES if n in repo.files],
    }
    for path in untracked:
        found.lead("neither tracked nor ignored", path, None, "left in the working folder")
    for folder, count in tracked.items():
        found.lead("may be scratch files in git", folder, None, f"{count} tracked files")
    for size, path in big[:30]:
        found.lead("large file in git", path, None, f"{size / 1e6:.0f} MB")
    return found
