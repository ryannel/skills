"""Files that usually change with the ones a change touches, and that the change leaves alone.

Nobody sees this by reading the change, because the missing file isn't in it. The warnings are also replayed over the
project's past, which shows how often such a warning was right here."""

from __future__ import annotations

import collections
import random

from .repo import HISTORY_DAYS, Repo

COMMITS = 10                # a file needs this many commits before its habits count
TOGETHER = 6                # commits the two files share
SHARE = 0.7                 # of the changed file's commits, how many also touched the other
WIDE_COMMIT = 40            # a commit touching more files than this says little about what belongs together
NEXT = 15                   # commits in which a missing file may still follow
LEARN = 0.4                 # the share of the past that the replay only learns from
FEWEST = 30                 # warnings in the replay before a percentage means anything
KINDS = ("source", "tests", "config")


class Habits:
    """How often each file changed, and which files changed in the same commits."""

    def __init__(self):
        self.commits: collections.Counter = collections.Counter()
        self.together: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)

    def learn(self, files: set[str]) -> None:
        self.commits.update(files)
        for path in files:
            self.together[path].update(files - {path})

    def missing(self, files: set[str], there: set[str]) -> dict[str, tuple[str, int, float]]:
        """missing file -> the changed file that points to it, the commits they share, and the share of its commits."""
        found: dict[str, tuple[str, int, float]] = {}
        for path in files:
            if (of := self.commits[path]) < COMMITS:
                continue
            for other, n in self.together[path].items():
                if n >= TOGETHER and n / of >= SHARE and other not in files and other in there \
                        and n / of > found.get(other, ("", 0, 0.0))[2]:
                    found[other] = (path, n, n / of)
        return found


def _counts(repo: Repo, path: str) -> bool:
    """Code, tests and settings. Settings kept among the documents are records, such as a plan's, and not the program's."""
    file = repo.files.get(path)
    return file is not None and file.kind in KINDS and not (file.kind == "config" and "docs" in path.split("/"))


def missing(repo: Repo, changed: set[str]) -> dict:
    """What usually changes with these files, going by the history up to the commit `repo` reads, which is the one the
    change starts from."""
    past = [files for c in reversed(repo.commits) if 1 <= len(files := {p for p in c.paths if _counts(repo, p)}) <= WIDE_COMMIT]
    habits, there = Habits(), {p for p in repo.files if _counts(repo, p)}
    for files in past:
        habits.learn(files)
    known = changed & there
    rows = [{"file": other, "usually_changes_with": path, "commits_together": n, "of_its_commits": habits.commits[path],
             "share": round(share, 2)} for other, (path, n, share) in habits.missing(known, there).items()]
    return {
        "files": sorted((r for r in rows if r["file"] not in changed), key=lambda r: -r["share"]),
        "counted": f"From {len(past)} commits in the {HISTORY_DAYS} days before the change, without merges and commits of over "
                   f"{WIDE_COMMIT} files. A file is listed when it was in at least {SHARE:.0%} of the commits, and at least "
                   f"{TOGETHER}, that touched one of the changed files.",
        "changed_files_with_too_little_history": sum(habits.commits[p] < COMMITS for p in known),
        "on_past_changes": replay(repo, past, there),
    }


def replay(repo: Repo, past: list[set[str]], there: set[str]) -> dict:
    """Give the same warnings on past commits, each from what was known then, and see whether the missing file changed
    soon afterwards. The comparison is with a file of the same part that changes about as often and has no such habit."""
    habits, warned, warnings, followed, compared, others = Habits(), 0, 0, 0, 0, 0
    pick = random.Random(1)     # the same answer each time
    begin, end = int(len(past) * LEARN), len(past) - NEXT
    by_part = collections.defaultdict(list)
    for path in sorted(there):
        by_part[repo.parts.of(path)].append(path)
    for i, files in enumerate(past):
        if begin <= i < end:
            soon = set().union(*past[i + 1:i + 1 + NEXT])
            found = habits.missing(files, there)
            warned += bool(found)
            for other in found:
                warnings += 1
                followed += other in soon
                like = [p for p in by_part[repo.parts.of(other)] if p != other and p not in files and p not in found
                        and habits.commits[other] / 2 <= habits.commits[p] <= habits.commits[other] * 2]
                if like:
                    compared += 1
                    others += pick.choice(like) in soon
        habits.learn(files)
    enough = warnings >= FEWEST and compared >= FEWEST
    return {"changes": max(0, end - begin), "changes_with_a_warning": warned, "warnings": warnings,
            "missing_file_followed_percent": round(100 * followed / warnings) if enough else None,
            "a_similar_file_changed_percent": round(100 * others / compared) if enough else None,
            "followed_means": f"it changed in one of the next {NEXT} commits"}
