"""The titles the script gives the sessions it starts, so the apps list them by project and task."""
from __future__ import annotations

import re
from pathlib import Path

import delivery_history

from orchestrate import repository
from orchestrate.plans import layout


# Stored names through 2.x. The same conversion reads done-when documents from older commits.
OLD_WORK_PACKAGE = "milestone"


# The quota forecast. codex_quota reads the account's usage (burn per active hour, the tokens-to-percent fit, usage
# from elsewhere); the script adds what only it knows: which threads are its own, what each work package cost, and what the
# open work packages are likely to cost before the reset.

LOOP_PROMPT = re.compile(rf"(?:work package|{OLD_WORK_PACKAGE}) (\S+) of module (\S+?)[ .,]")
LOOP_TITLE = re.compile(r"^(?:(build|review) (\S+) (\S+)|.+ · (\S+) · (\S+) (build|review))$")


def title_parts(title: str | None) -> tuple[str, str, str] | None:
    """(role, module, work package) from a title the script gave a session, in the current form
    ('<repository> · <MODULE> · <work package> <role>') or the form before 1.7.0 ('<role> <MODULE> <work package>')."""
    m = LOOP_TITLE.match(title or "")
    if not m:
        return None
    role, module, wid = (m.group(1), m.group(2), m.group(3)) if m.group(1) else (m.group(6), m.group(4), m.group(5))
    return role, module, delivery_history.migrate_id(wid)


def repository_name(worktree: Path) -> str:
    """The repository's folder name, the same from every worktree of it: 'thrum' for /x/thrum/.git."""
    try:
        common = Path(repository.git_common_dir(worktree))
    except Exception:
        return worktree.name
    return common.parent.name if common.name == ".git" else common.name.removesuffix(".git")


def plan_title(worktree: Path, tree: Path, prof: dict, task: str) -> str:
    """A planner's title: grouped with the module its task names first, or under 'plan' when it names none."""
    line = task.splitlines()[0] if task.strip() else ""
    named = [(m.start(), stem) for stem in layout.modules_here(tree, prof)
             for m in [re.search(rf"(?<![\w-]){re.escape(stem)}(?![\w-])", line, re.IGNORECASE)] if m]
    return session_title(worktree, min(named)[1] if named else "plan", f"plan: {line[:60]}")


def session_title(worktree: Path, module: str, phase: str) -> str:
    """The title of a session the script starts: '<repository> · <MODULE> · <phase>', such as
    'thrum · CREATOR · WP1 build' or 'thrum · CREATOR · design review'. The user sees every session in one list
    sorted by title, so the repository comes first and then the module, which groups each module's sessions together,
    and the work package comes before the role, so a work package's build and review sit next to each other."""
    return f"{repository_name(worktree)} · {module} · {phase}"
