"""Cleanup: what the script left on disk that is safe to remove."""
from __future__ import annotations

import fcntl
import json
import os
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path

import delivery_history

from orchestrate import config
from orchestrate import helpers
from orchestrate import runtime
from orchestrate import repository
from orchestrate import evidence
from orchestrate import locks
from orchestrate.plans import record_file
from orchestrate import registry
from orchestrate import background_jobs
from orchestrate import history_copy
from orchestrate.merge import checkouts
from orchestrate import item_checks
from orchestrate import status_md


# What orchestrate keeps on the computer stays until the user clears it, because only they know when they are done
# looking at it. `cleanup` lists what it would remove, by kind and size, and removes it only with --yes. It never
# touches the plans, which are in git, the delivery history under ~/.orchestrate/history, which keeps each counted
# review and the figures from the ledgers for good, or anything of a module whose run lock is held.

CLEANUP_KINDS = {
    "evidence": "the working folder's files for work packages that are Done (and a module's design reviews once every "
                "work package of it is Done)",
    "checkouts": "the script's clean checkouts for reviews, merges and main-branch checks that no run is using",
    "logs": "saved check output, background job logs and main-branch check logs",
    "ledgers": "rows of the usage and result ledgers that the delivery history has already copied",
    "graded": "the graded examples file in the working folder",
}
CLEANUP_DEFAULT = ("evidence", "checkouts", "logs", "ledgers")  # graded examples teach reviewers, so only by name
LEDGERS = ("usage.jsonl", "results.jsonl")


def disk_size(path: Path) -> int:
    """The bytes under `path`, not following links."""
    try:
        if path.is_symlink() or path.is_file():
            return path.lstat().st_size
        return sum(p.lstat().st_size for p in path.rglob("*") if p.is_symlink() or p.is_file())
    except OSError:
        return 0


def newest_change(path: Path) -> float:
    """When anything under `path` last changed, not following links."""
    try:
        times = [path.lstat().st_mtime]
        if path.is_dir() and not path.is_symlink():
            times += [p.lstat().st_mtime for p in path.rglob("*")]
        return max(times)
    except OSError:
        return time.time()


def done_evidence(worktree: Path, e: dict):
    """Yields evidence named for each recorded Done work package, and completed module design evidence."""
    root = evidence.evidence_root(worktree)
    here = root / e["stem"]
    if here.is_symlink() or not here.is_dir() or e["problems"]:
        return
    packages = sorted(e["doc"].get("work_packages", []), key=lambda m: len(m["id"]), reverse=True)
    done = {m["id"] for m in packages if record_file.recorded_done(m, e["record"])}
    for path in sorted(here.iterdir()):
        mid = next((m["id"] for m in packages
                    if path.name == m["id"] or path.name.startswith((m["id"] + "-", m["id"] + "."))), None)
        if mid in done:
            yield path, mid
        elif mid is None and path.name.startswith("design-review") and done and len(done) == len(packages):
            yield path, "design"


def unfinished_text(proj: dict) -> str:
    """Everything the plan and record say about work packages that aren't Done: their items, block and park reasons.
    Evidence one of them names is still in use, whichever work package made it."""
    out = []
    for e in proj.values():
        if e.get("problems"):
            continue
        for m in (e.get("doc") or {}).get("work_packages", []):
            if isinstance(m, dict) and m.get("id") and not record_file.recorded_done(m, e["record"]):
                out.append(json.dumps([m, (e["record"].get("work_packages") or {}).get(m["id"])]))
    return "\n".join(out)


def still_named(path: Path, stem: str, text: str) -> bool:
    """Whether unfinished work names this evidence, as `<MODULE>/<name>` in a path."""
    return f"{stem}/{path.name}" in text


def prune_done_evidence(worktree: Path, prof: dict, ref: str, proj: dict) -> list[str]:
    """Apply the exact standing consent to old evidence with a current Done record."""
    age = prof.get("done_evidence_retention")
    if age is None:
        return []
    scope = prof["done_evidence_scope"]
    if not status_md.active_consents(worktree, "cleanup", scope):
        return []
    cutoff = time.time() - age
    removed = []
    folder = repository.loop_dir(worktree)
    named = unfinished_text(proj)
    for key, entry in proj.items():
        if not any(mid != "design" and newest_change(path) < cutoff for path, mid in done_evidence(worktree, entry)):
            continue
        lock = locks.take_file_lock(folder / f"run-{key}.lock")
        if lock is None:
            continue
        with lock, locks.held("lead-records", worktree), locks.held("records", worktree):
            if not status_md.active_consents(worktree, "cleanup", scope) or repository.tip(worktree, prof,
                                                                                           fetch=False) != ref:
                break
            for path, mid in done_evidence(worktree, entry):
                done = entry["record"]["work_packages"].get(mid, {}).get("done") or {}
                completed = delivery_history.parse_time(done.get("at"))
                if mid != "design" and completed is not None and max(completed, newest_change(path)) < cutoff \
                        and not still_named(path, entry["stem"], named):
                    if cleanup_remove(worktree, {"kind": "evidence", "path": str(path)}) is None:
                        removed.append(str(path))
    return removed


def cleanup_found(worktree: Path, prof: dict, kinds: list[str], cutoff: float) -> tuple[list[dict], list[str]]:
    """(what `cleanup` would remove, as {kind, path, bytes, ...}; what it left alone and why). Only what last
    changed before `cutoff` counts."""
    folder, found, kept = repository.loop_dir(worktree), [], []
    try:
        ref = repository.tip(worktree, prof, fetch=False)
        proj = record_file.project(worktree, prof, ref)
    except (helpers.TipError, SystemExit):
        proj = {}
    held = {key for key in proj if registry.run_holder(folder, key) is not None}
    kept += [f"{proj[k]['stem']}: its run lock is held, so nothing of it is touched" for k in sorted(held)]

    def add(kind: str, path: Path, **more) -> None:
        if newest_change(path) < cutoff:
            found.append({"kind": kind, "path": str(path), "bytes": disk_size(path), **more})

    if "evidence" in kinds:
        named = unfinished_text(proj)
        for key, e in sorted(proj.items()):
            if key not in held:
                for path, mid in done_evidence(worktree, e):
                    if still_named(path, e["stem"], named):
                        kept.append(f"{path}: work that isn't Done names it, so it stays")
                    else:
                        add("evidence", path, module=e["stem"], work_package=mid)
    if "checkouts" in kinds:
        verify = folder / "verify"
        for p in sorted(verify.iterdir()) if verify.is_dir() else []:
            if not p.is_dir() or p.name.startswith("."):
                continue
            if p.name.upper() in held:
                continue
            if locks.lock_held(checkouts.tree_marks(p)[0], check_shared=True) or str(p) in runtime._TREE_HOLDS:
                kept.append(f"{p}: a run is using it")
                continue
            used = checkouts.tree_marks(p)[1]
            if (used.stat().st_mtime if used.exists() else newest_change(p)) < cutoff:
                if not checkouts.disposable_verify(p):
                    kept.append(f"{p}: contains unfinished edits")
                    continue
                found.append({"kind": "checkouts", "path": str(p), "bytes": disk_size(p)})
        checks = folder / config.MAIN_CHECKS_DIR
        for check in sorted(checks.iterdir()) if checks.is_dir() else []:
            p = check / "checkout"
            if not p.is_dir():
                continue
            if locks.lock_held(check / "run.lock"):
                kept.append(f"{p}: the main-branch check {check.name} is running")
                continue
            if newest_change(check / "runs") < cutoff:
                found.append({"kind": "checkouts", "path": str(p), "bytes": disk_size(p)})
    if "logs" in kinds:
        for p in sorted((folder / item_checks.CHECKS_DIR).glob("*.std*")) if (folder / item_checks.CHECKS_DIR).is_dir() else []:
            add("logs", p)
        running = {j["log"] for j in background_jobs.job_rows(worktree) if background_jobs.job_state(j)[0] == "running"}
        for p in sorted((folder / "jobs").iterdir()) if (folder / "jobs").is_dir() else []:
            if p.suffix not in (".exit", ".lock", ".stop", ".part") and str(p) not in running:
                add("logs", p)
        checks = folder / config.MAIN_CHECKS_DIR
        for p in sorted(checks.glob("*/logs/*")) if checks.is_dir() else []:
            add("logs", p)
    if "ledgers" in kinds:
        copied = history_copy.history_copied_at(worktree)
        if copied is None:
            kept.append("ledgers: the delivery history hasn't copied them yet (or is off), so they are kept; "
                        "`history` brings it up to date")
        else:
            until = min(cutoff, copied)
            for name in LEDGERS:
                path = folder / name
                lines = path.read_text().splitlines(keepends=True) if path.is_file() else []
                old = [line for line in lines if (row_time(line) or until) < until]
                if old:
                    found.append({"kind": "ledgers", "path": str(path), "bytes": sum(len(x.encode()) for x in old),
                                  "rows": len(old), "before": datetime.fromtimestamp(until, timezone.utc)
                                  .strftime("%Y-%m-%dT%H:%M:%SZ")})
    if "graded" in kinds:
        p = evidence.evidence_file(worktree, prof, prof["graded_examples"])
        if p.is_file():
            add("graded", p)
    return found, kept


def row_time(line: str) -> float | None:
    try:
        return delivery_history.parse_time(json.loads(line).get("at"))
    except (ValueError, AttributeError):
        return None


def cleanup_remove(worktree: Path, entry: dict) -> str | None:
    """Removes one thing `cleanup_found` listed. The problem, or None."""
    path = Path(entry["path"])
    try:
        if entry["kind"] == "ledgers":
            until = delivery_history.parse_time(entry["before"])
            size = path.stat().st_size
            lines = path.read_text().splitlines(keepends=True)
            keep = [line for line in lines if (row_time(line) or until) >= until]
            part = path.with_name(f".{path.name}.{os.getpid()}")
            part.write_text("".join(keep))
            if path.stat().st_size != size:  # a row was added meanwhile: leave the file for the next cleanup
                part.unlink()
                return f"{path} grew while it was being thinned; run cleanup again"
            part.replace(path)
            return None
        if entry["kind"] == "checkouts":
            lock = checkouts.tree_marks(path)[0] if path.parent.name == "verify" else path.parent / "run.lock"
            with open(lock, "a") as handle:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return f"{path}: a run started using it"
                if path.parent.name == "verify" and path.exists() and not checkouts.disposable_verify(path):
                    return f"{path}: contains unfinished edits"
                if path.exists() and not checkouts.remove_detached_checkout(worktree, path):
                    return f"{path}: could not remove the checkout"
                if path.parent.name == "verify":
                    checkouts.tree_marks(path)[1].unlink(missing_ok=True)
            return None
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)
        return None
    except OSError as e:
        return f"{path}: {e.strerror or e}"


def cleanup_evidence(worktree: Path, prof: dict, entry: dict, cutoff: float) -> str | None:
    """Revalidate a manual removal under the same locks used for automatic retention."""
    path, key = Path(entry["path"]), entry["module"].upper()
    lock = locks.take_file_lock(repository.loop_dir(worktree) / f"run-{key}.lock")
    if lock is None:
        return f"{path}: a run started using this module"
    try:
        with lock, locks.held("records", worktree):
            proj = record_file.project(worktree, prof, repository.tip(worktree, prof, fetch=False))
            module = proj.get(key)
            if not module or (path, entry["work_package"]) not in done_evidence(worktree, module):
                return f"{path}: it no longer belongs to completed work"
            if still_named(path, module["stem"], unfinished_text(proj)):
                return f"{path}: work that isn't Done names it"
            if newest_change(path) >= cutoff:
                return f"{path}: it changed while cleanup was running"
            return cleanup_remove(worktree, entry)
    except (OSError, helpers.TipError) as exc:
        return f"{path}: {exc}"
