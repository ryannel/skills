"""The quiet-window claim: one command at a time runs with the machine otherwise idle."""
from __future__ import annotations

import os
from pathlib import Path

from orchestrate import helpers
from orchestrate import runtime
from orchestrate import processes
from orchestrate import repository
from orchestrate import locks
from orchestrate import registry


# A quiet window drains this repository's work before one measurement command starts. Builders can yield
# between tool calls, then resume after the window. Reviews, planners and main-branch checks finish their work.
QUIET_FILE = "quiet.json"
QUIET_DRAIN_S = 120.0
QUIET_WARN_S = 15 * 60.0


def quiet_claim(worktree: Path, folder: Path | None = None) -> dict | None:
    """The live quiet window another process holds in this repository, or None."""
    path = (folder if folder is not None else repository.loop_dir(worktree)) / QUIET_FILE
    claim = helpers.read_json_file(path)
    if not claim or claim.get("pid") == os.getpid():
        return None
    if claim.get("lease"):
        if not locks.lock_held(path.with_suffix(".lease")):
            return None
    elif claim.get("run_started_at"):
        if not registry.run_record_is_live(claim["pid"], claim["run_started_at"]):
            return None
    elif claim.get("process_started"):
        identity = processes.process_identity(claim["pid"])
        if not identity or identity[0] != claim["process_started"]:
            return None
    elif not processes.pid_alive(claim.get("pid")):
        return None
    return claim


def quiet_for_builder(worktree: Path, role: str) -> dict | None:
    """Check for a window during a builder's turn without invoking git on every poll."""
    if role == "build" and runtime.LIVE.get("git_dir"):
        claim = quiet_claim(worktree, Path(runtime.LIVE["git_dir"]) / "orchestrate")
        if claim and claim.get("owner") != [runtime.LIVE["pid"], runtime.LIVE["started_at"]]:
            return claim
    return None
