"""The script's own checkouts of the main branch, and the modules that landed."""
from __future__ import annotations

import atexit
import fcntl
import shutil
import time
from pathlib import Path

from orchestrate import helpers
from orchestrate import runtime
from orchestrate import repository
from orchestrate import evidence
from orchestrate import locks
from orchestrate import background_jobs


# Verify checkouts are removed on exit. A process using one holds a kernel lock until it is finished.
# These thresholds also reclaim older copies, or those left behind when a process was killed.
TREE_IDLE_S = 6 * 3600.0
TREE_IDLE_LOW_DISK_S = 1800.0
LOW_DISK_BYTES = 30 * 1024 ** 3


def attempt_lease_path(worktree: Path, name: str) -> Path:
    return repository.loop_dir(worktree) / "verify" / f".{name.upper()}.attempt"


def attempt_tree_idle(path: Path) -> bool:
    candidate = path.parent / f".{path.name}.attempt"
    if not candidate.exists():
        return True
    handle = locks.take_file_lock(candidate)
    if handle is None:
        return False
    handle.close()
    return True


def tree_marks(path: Path) -> tuple[Path, Path]:
    """The use lock and the last-used mark of the script's checkout at `path`, beside it, not in it."""
    return path.parent / f".{path.name}.inuse", path.parent / f".{path.name}.used"


def hold_tree(path: Path) -> None:
    """Marks the checkout at `path` as used now and in use by this process, which waits while another process is
    removing it."""
    inuse, used = tree_marks(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if str(path) not in runtime._TREE_HOLDS:
        handle = open(inuse, "a")
        fcntl.flock(handle, fcntl.LOCK_SH)
        runtime._TREE_HOLDS[str(path)] = handle
    used.touch()


def prune_idle_trees(worktree: Path, keep: Path | None = None, now: float | None = None) -> list[str]:
    """Removes the script's checkouts that no live process is using and nobody has used for TREE_IDLE_S, or for
    TREE_IDLE_LOW_DISK_S when the disk has less than LOW_DISK_BYTES free. Returns the names removed."""
    root = repository.loop_dir(worktree) / "verify"
    if not root.is_dir():
        return []
    now = time.time() if now is None else now
    try:
        low = shutil.disk_usage(root).free < LOW_DISK_BYTES
    except OSError:
        low = False
    idle = TREE_IDLE_LOW_DISK_S if low else TREE_IDLE_S
    removed = []
    for path in sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")):
        if keep is not None and path == keep or str(path) in runtime._TREE_HOLDS:
            continue
        inuse, used = tree_marks(path)
        try:
            last = used.stat().st_mtime if used.exists() else 0.0
        except OSError:
            continue
        if now - last < idle:
            continue
        try:
            with open(inuse, "a") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if attempt_tree_idle(path) and disposable_verify(path) and drop_tree(worktree, path.name):
                    removed.append(path.name)
                    used.unlink(missing_ok=True)
        except (OSError, repository.WriteBlocked):
            continue  # in use, or a leftover this process cannot remove
    return removed


def disposable_verify(path: Path) -> bool:
    if path.is_symlink():
        return False
    if path.name == BATCH_TREE.upper() or not (path / ".git").exists():
        return True
    status = repository.git(path, "status", "--porcelain", "--untracked-files=no")
    return status.returncode == 0 and not status.stdout


def release_verify_tree(worktree: Path, path: Path) -> None:
    """Remove a disposable checkout when its last user leaves. Keep unexpected edits for recovery."""
    handle = runtime._TREE_HOLDS.pop(str(path), None)
    if handle is None:
        return
    try:
        if runtime.LIVE.get("agent_worktree") == str(path):
            background_jobs.stop_run_jobs(runtime.LIVE)
    except (OSError, SystemExit):
        pass
    finally:
        handle.close()
    try:
        lock, used = tree_marks(path)
        if (exclusive := locks.take_file_lock(lock)) is not None:
            with exclusive:
                if path.exists() and attempt_tree_idle(path) and disposable_verify(path) and drop_tree(worktree, path.name):
                    used.unlink(missing_ok=True)
    except (OSError, repository.WriteBlocked):
        pass


def verify_tree(worktree: Path, name: str, ref: str) -> Path:
    """Reset a verification checkout only when no surviving attempt owns it."""
    lease = attempt_lease_path(worktree, name)
    lease.parent.mkdir(parents=True, exist_ok=True)
    guard = locks.take_file_lock(lease)
    if guard is None:
        raise helpers.TipError("a surviving check still owns this verification checkout; it cannot be reset")
    with guard:
        return prepare_verify_tree(worktree, name, ref)


def verification_tree_env(tree: Path) -> dict:
    root = repository.loop_dir(tree)
    if tree.resolve().is_relative_to(root.resolve()):
        return {"ORCHESTRATE_ATTEMPT_LEASE": str(tree.parent / f".{tree.name}.attempt")}
    return {}


def prepare_verify_tree(worktree: Path, name: str, ref: str) -> Path:
    """A script-owned checkout at `ref`, reused within the command and removed when its last user exits.
    Making or reusing one also prunes disposable copies that sat idle (see TREE_IDLE_S)."""
    path = repository.loop_dir(worktree) / "verify" / name.upper()
    if str(path) not in runtime._TREE_HOLDS:
        hold_tree(path)
        atexit.register(release_verify_tree, Path(repository.repository_of(repository.git_common_dir(worktree))), path)
    prune_idle_trees(worktree, keep=path)
    if (path / ".git").exists():
        if repository.git(path, "checkout", "--quiet", "--force", "--detach", ref).returncode == 0:
            repository.git(path, "clean", "-ffdq")
            evidence.link_evidence(path)
            return path
        shutil.rmtree(path, ignore_errors=True)
    repository.git(worktree, "worktree", "prune")
    path.parent.mkdir(parents=True, exist_ok=True)
    r = repository.git(worktree, "worktree", "add", "--quiet", "--force", "--detach", str(path), ref)
    if r.returncode != 0:
        raise helpers.TipError(f"couldn't make a clean checkout at {path}: {r.stderr.strip()[-300:]}")
    evidence.link_evidence(path)
    return path


def drop_tree(worktree: Path, name: str) -> bool:
    """Removes the script's checkout `name` (a finished module's), with its build output. Disk is the cost of keeping
    a warm cache, and a finished module has nothing left to build; `verify_tree` makes it again if it's ever needed.
    True if there was one to remove."""
    path = repository.loop_dir(worktree) / "verify" / name.upper()
    if not path.exists():
        return False
    return remove_detached_checkout(worktree, path)


def remove_detached_checkout(worktree: Path, path: Path) -> bool:
    if path.is_symlink() or not path.is_dir():
        return False
    guard = locks.take_file_lock(path.parent / f".{path.name}.attempt")
    if guard is None:
        return False
    with guard:
        return remove_idle_checkout(worktree, path)


def remove_idle_checkout(worktree: Path, path: Path) -> bool:
    """Remove a script-owned checkout, leaving its shared evidence and caches in place."""
    if path.is_symlink() or not path.is_dir():
        return False
    if repository.git(worktree, "worktree", "remove", "--force", str(path)).returncode != 0:
        # A registered checkout can be locked or busy. Leave it for the next cleanup in that case.
        if (path / ".git").exists():
            return False
        try:
            shutil.rmtree(path)
        except OSError:
            return False
        repository.git(worktree, "worktree", "prune")
    return not path.exists()


def holder_of(tree: Path, branch: str) -> Path | None:
    """The worktree that has `branch` checked out, if any."""
    current = None
    for line in repository.git(tree, "worktree", "list", "--porcelain").stdout.splitlines():
        if line.startswith("worktree "):
            current = Path(line[len("worktree "):])
        elif line == f"branch refs/heads/{branch}":
            return current
    return None


BATCH_TREE = "_merge-batch"  # the script's checkout a batch is built and tested in, kept warm like a module's


LANDED_FILE = "landed_modules.json"  # {commit: module or {module, work_package}} for commits the queue landed
LANDED_KEEP = 5000


def note_landed(worktree: Path, commits: list[str], module: str | None, building: dict | None = None) -> None:
    """Remembers whose each landed commit is, so a later failure on the main branch traced to one of them names the
    module. Builders' code commits change no plan files, and a commit's subject names its module only when the
    builder wrote it that way."""
    if not module or not commits:
        return
    path = repository.loop_dir(worktree) / LANDED_FILE
    try:
        with locks.file_lock(repository.loop_dir(worktree) / f"{LANDED_FILE}.lock"):
            seen = helpers.read_json_file(path) or {}
            for commit in commits:
                # Keep the more specific record if a later request has no live build to identify it.
                if building or not isinstance(seen.get(commit), dict):
                    seen[commit] = building or module
            if len(seen) > LANDED_KEEP:
                seen = dict(list(seen.items())[-LANDED_KEEP:])
            helpers.write_atomic(path, seen)
    except OSError:
        pass


def landed_work(worktree: Path, commit: str) -> str:
    """The work package a landed commit is from, in lower case, as `water wp1`: the one the merge queue noted, or else
    the one its subject names, as in `WATER WP1: foam`. Empty when neither says."""
    row = (helpers.read_json_file(repository.loop_dir(worktree) / LANDED_FILE) or {}).get(commit)
    if isinstance(row, dict):
        return f"{row.get('module')} {row.get('work_package')}".casefold()
    name, colon, _ = repository.git(worktree, "log", "-1", "--format=%s", commit).stdout.partition(":")
    return name.strip().casefold() if colon else ""


def parked_landed(worktree: Path, ref: str, parked: set[tuple[str, str]]) -> dict[tuple[str, str], list[str]]:
    """Find commits on main attributed to parked work, including older commits named by the project's convention."""
    if not parked or not ref:
        return {}
    found = {key: set() for key in sorted(parked)}
    landed = helpers.read_json_file(repository.loop_dir(worktree) / LANDED_FILE) or {}
    for commit, row in landed.items():
        if isinstance(row, dict):
            key = row.get("module"), row.get("work_package")
            if key in found and repository.is_ancestor(worktree, commit, ref):
                found[key].add(commit)
    names = {f"{stem} {mid}".casefold(): (stem, mid) for stem, mid in found}
    log = repository.git(worktree, "log", "--fixed-strings", "--regexp-ignore-case",
                         *(f"--grep={name}:" for name in names),
                         "--format=%H%x09%s", ref, "--")
    for line in log.stdout.splitlines():
        commit, _, subject = line.partition("\t")
        name, colon, _ = subject.casefold().partition(":")
        if colon and name in names and not isinstance(landed.get(commit), dict):
            found[names[name]].add(commit)
    return {key: sorted(commits) for key, commits in found.items() if commits}


def landed_parked_note(commits: list[str]) -> str:
    sample = ", ".join(commit[:12] for commit in commits[:3])
    named = f"including {sample}" if len(commits) > 3 else sample
    verb = "is" if len(commits) == 1 else "are"
    return (f"{helpers.plural(len(commits), 'commit')} from the parked work {verb} already on the main branch "
            f"({named}). "
            "The lead decides whether to revert them.")
