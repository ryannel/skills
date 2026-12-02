"""Holds on work packages that other clones of the repository can see, kept as git refs."""
from __future__ import annotations

import time
from pathlib import Path

from orchestrate import terms
from orchestrate import repository


def sync_holds(worktree: Path, prof: dict) -> None:
    if prof["merge"] == "push":
        repository.git(worktree, "fetch", "--quiet", "--prune", prof["remote"], f"+{terms.HOLDS}/*:{terms.HOLDS}/*")


def holds(worktree: Path) -> dict[tuple[str, str], str]:
    out = {}
    for line in repository.git(worktree, "for-each-ref", "--format=%(refname)\t%(contents:subject)",
                               terms.HOLDS).stdout.splitlines():
        ref, _, holder = line.partition("\t")
        parts = ref[len(terms.HOLDS) + 1:].split("/")
        if len(parts) == 2:
            out[(parts[0].upper(), parts[1])] = holder
    return out


HOLD_PUSH_TRIES = 3  # a push that fails with no holder found is tried again, after 1 s and 2 s


def take_hold(worktree: Path, prof: dict, key: str, mid: str) -> tuple[bool, str, str]:
    """Holds the work package with a ref no other lead can create at the same time: a new ref on the remote (push),
    or a local ref created only if absent (local). Two leads never start the same work package. Returns (held, the
    holder, the push's error when it failed and no holder was found, so no other lead is named that doesn't exist)."""
    sync_holds(worktree, prof)
    mine = repository.me(worktree)
    holder = holds(worktree).get((key, mid))
    if holder:
        return holder == mine, holder, ""
    empty = repository.git(worktree, "mktree", stdin="").stdout.strip()
    sha = repository.git(worktree, *repository.ident(worktree), "commit-tree", empty, "-m", mine).stdout.strip()
    ref = f"{terms.HOLDS}/{key}/{mid}"
    if prof["merge"] == "push":
        for attempt in range(HOLD_PUSH_TRIES):
            pushed = repository.git(worktree, "push", "--quiet", prof["remote"], f"{sha}:{ref}")
            if pushed.returncode == 0:
                repository.git(worktree, "update-ref", ref, sha)
                return True, mine, ""
            sync_holds(worktree, prof)
            if holder := holds(worktree).get((key, mid)):
                return holder == mine, holder, ""
            if attempt + 1 < HOLD_PUSH_TRIES:
                time.sleep(attempt + 1)
        return False, "", (pushed.stderr or pushed.stdout or "").strip()[-400:] or f"exit {pushed.returncode}"
    if repository.git(worktree, "update-ref", ref, sha, "0" * 40).returncode != 0:
        holder = holds(worktree).get((key, mid), "another lead")
        return holder == mine, holder, ""
    return True, mine, ""


def drop_hold(worktree: Path, prof: dict, key: str, mid: str) -> None:
    ref = f"{terms.HOLDS}/{key}/{mid}"
    if prof["merge"] == "push":
        repository.git(worktree, "push", "--quiet", prof["remote"], f":{ref}")
    repository.git(worktree, "update-ref", "-d", ref)
