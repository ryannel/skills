"""Messages the lead leaves for a builder, and maintenance waiting for builders to finish."""
from __future__ import annotations

import time
import uuid
from pathlib import Path

from orchestrate import helpers
from orchestrate import repository
from orchestrate.plans import layout
from orchestrate import locks
from orchestrate.plans import record_file


def build_inbox(worktree: Path, key: str) -> Path:
    return repository.loop_dir(worktree) / "messages" / key


def build_message_lock(worktree: Path, key: str):
    inbox = build_inbox(worktree, key)
    inbox.mkdir(parents=True, exist_ok=True)
    return locks.file_lock(inbox / "inbox.lock")


def save_build_message(worktree: Path, key: str, mid: str, message: str) -> Path:
    inbox = build_inbox(worktree, key)
    inbox.mkdir(parents=True, exist_ok=True)
    path = inbox / f"{time.time_ns()}-{uuid.uuid4().hex}.json"
    helpers.write_private(path, {"work_package": mid, "message": message})
    return path


def build_messages(worktree: Path, key: str, mid: str) -> list[tuple[Path, str]]:
    messages = []
    for path in sorted(build_inbox(worktree, key).glob("*.json")):
        row = helpers.read_json_file(path) or {}
        if row.get("work_package") == mid and row.get("message"):
            messages.append((path, row["message"]))
    return messages


def maintenance_pending(worktree: Path, key: str | None = None) -> str | None:
    folder = repository.loop_dir(worktree)
    if locks.lock_held(folder / "rename.lock"):
        return "a milestone rename is waiting for running turns to finish"
    if key and locks.lock_held(folder / f"design-review-{key}.lock"):
        return "the design review is waiting for the builder's turn to finish"
    return None


def build_plan_changed(worktree: Path, prof: dict, ref: str, key: str, mid: str,
                       authorised_hash: str, initial: dict) -> str | None:
    stem = initial["stem"]
    if (repository.show(worktree, ref, layout.done_rel(prof, stem)) is None and
            repository.show(worktree, ref, layout.record_rel(prof, stem)) is None):
        return f"{stem} was removed from the plan"
    current = record_file.project(worktree, prof, ref)
    row = current.get(key)
    if not row or row["problems"]:
        return None  # a planner's files may have landed just before their authorisation record
    step = record_file.next_step(key, current)
    if step["status"] == "invalid":
        return None
    stamped = (row["record"].get("work_packages", {}).get(mid) or {}).get("definitions")
    if stamped != authorised_hash:
        return f"the authorised items for {stem} {mid} changed"
    if step.get("work_package") == mid and step["status"] == "ready_for_review" and \
            not record_file.ready_current(row["record"]["work_packages"].get(mid)):
        return None  # the builder's Done is not yet a Ready for Review record
    if step.get("work_package") != mid or step["status"] != "can_start":
        return f"the current plan is {step['status'].replace('_', ' ')} for {stem} {step.get('work_package') or 'design'}"
    return None
