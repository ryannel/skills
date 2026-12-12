"""Git: running it, the main branch's tip, and reading files at a commit."""
from __future__ import annotations

import re
import shlex
import socket
import subprocess
from pathlib import Path

from orchestrate import helpers
from orchestrate import runtime
from orchestrate import commandline


class WriteBlocked(Exception):
    """A write under the repository that the operating system or a sandbox refused, or a lock file another git
    process holds. The script stops on it with a plain explanation, rather than retrying or deleting anything."""

    def __init__(self, path: str | None, error: str, held: bool = False):
        super().__init__(path, error, held)
        self.path, self.error, self.held = path, error, held

    def reason(self) -> str:
        where = self.path or "a file under .git"
        if self.held:
            return (f"git couldn't take the lock {where}: another git process holds it, or one that crashed left it "
                    "behind. The script doesn't delete lock files; check nothing else is running git here, remove it "
                    "yourself if it's stale, then run the command again.")
        return (f"git can't write {where} ({self.error}). This command has to run outside the sandbox, or with "
                "escalation: a sandbox such as Codex's workspace-write blocks writes under .git. The script didn't retry "
                "or delete anything.")

    def fields(self) -> dict:
        return {"reason": self.reason(), "blocked_write": {"path": self.path, "error": self.error,
                                                           "lock_held": self.held}}


WRITE_REFUSED = re.compile(r"Operation not permitted|Permission denied(?! \()|Read-only file system|"
                           r"insufficient permission", re.IGNORECASE)  # not ssh's "Permission denied (publickey)"
LOCK_HELD = re.compile(r"Unable to create '([^']+\.lock)': File exists")
QUOTED = re.compile(r"'([^']+)'")
BARE_PATH = re.compile(r"((?:/|\.git/)[^\s:'\"]+)")


def blocked_write(text: str, where: Path | None = None) -> WriteBlocked | None:
    """The refused write or held lock in git's error output, with the path it names, if there is one."""
    for line in text.splitlines():
        if m := LOCK_HELD.search(line):
            return WriteBlocked(m.group(1), "File exists", held=True)
        if m := WRITE_REFUSED.search(line):
            paths = [p for p in QUOTED.findall(line) if "/" in p] or BARE_PATH.findall(line)
            path = paths[-1] if paths else None
            if path and where is not None and not path.startswith("/"):
                path = str(where / path)
            return WriteBlocked(path, m.group(0))
    return None


def git(worktree: Path, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess:
    r = subprocess.run(["git", "-C", str(worktree), *args], capture_output=True, text=True, input=stdin)
    if r.returncode != 0 and (blocked := blocked_write(r.stderr, worktree)):
        raise blocked
    return r


def ident(worktree: Path) -> list[str]:
    """Identity flags for commits the script makes, when the repository has no identity of its own."""
    if git(worktree, "config", "user.email").stdout.strip():
        return []
    return ["-c", "user.name=orchestrate loop", "-c", "user.email=orchestrate@localhost"]


def head_commit(worktree: Path) -> str:
    return git(worktree, "rev-parse", "HEAD").stdout.strip()


def git_common_dir(worktree: Path) -> str:
    out = subprocess.run(["git", "-C", str(worktree), "rev-parse", "--git-common-dir"], capture_output=True, text=True)
    return str((worktree / out.stdout.strip()).resolve())


class NoRepository(OSError):
    """Git can't read a repository at a folder the script was about to keep its files under."""


def loop_dir(worktree: Path) -> Path:
    """<git common dir>/orchestrate, where the script keeps what it knows about the repository. Raises NoRepository
    for a checkout git can no longer read: the lookup used to fall back to the folder itself, so a worktree whose
    registration had been removed got an `orchestrate` folder and a supervisor of its own, apart from the
    repository's."""
    out = subprocess.run(["git", "-C", str(worktree), "rev-parse", "--git-common-dir"], capture_output=True, text=True)
    if (out.returncode != 0 or not out.stdout.strip()) and (worktree / ".git").exists():
        raise NoRepository(f"git reads no repository at {worktree}: {out.stderr.strip()[-200:] or 'no git folder'}. If "
                           "this is a worktree, its registration may have been removed; `git worktree repair` from "
                           "the main checkout puts it back")
    path = (worktree / out.stdout.strip()).resolve() / "orchestrate"
    if not runtime.SERVING_READ_ONLY.is_set():
        path.mkdir(parents=True, exist_ok=True)
    return path


def base_ref(prof: dict) -> str:
    return f"{prof['remote']}/{prof['branch']}" if prof["merge"] == "push" else prof["branch"]


# A fetch that fails for the network is tried again after these waits, since an outage of a few seconds otherwise
# leaves a merge unjudged
FETCH_RETRY_S = (5.0, 20.0)
NETWORK_ERRORS = ("could not resolve host", "connection timed out", "connection refused", "connection reset",
                  "network is unreachable", "operation timed out", "temporary failure in name resolution")


def fetch_base(worktree: Path, prof: dict):
    """Fetches the main branch straight into its remote-tracking ref, in one step. Copying FETCH_HEAD after a plain
    fetch raced with every other fetch in the repository, since FETCH_HEAD is one file for all of them: a claim or
    hold fetched in between set the main branch's tip to that claim's commit."""
    for wait in (*FETCH_RETRY_S, None):
        got = git(worktree, "fetch", "--quiet", "--no-write-fetch-head", prof["remote"],
                  f"+refs/heads/{prof['branch']}:refs/remotes/{prof['remote']}/{prof['branch']}")
        if got.returncode == 0 or wait is None or not any(e in (got.stderr or "").lower() for e in NETWORK_ERRORS) \
                or runtime.STOP.wait(wait):
            return got


def tip(worktree: Path, prof: dict, fetch: bool = True) -> str:
    """The main branch tip's commit: the remote branch after a fresh fetch, or the local branch. Raises TipError
    rather than falling back to something staler, because readiness judged on a stale tip is wrong."""
    if prof["merge"] == "push" and fetch:
        f = fetch_base(worktree, prof)
        if f.returncode != 0:
            if empty := no_base(worktree, prof):
                raise empty
            raise helpers.FetchError(f"git fetch {prof['remote']} {prof['branch']} failed: {f.stderr.strip()[-300:]}")
    r = git(worktree, "rev-parse", "--verify", "--quiet", base_ref(prof) + "^{commit}")
    if r.returncode != 0:
        if empty := no_base(worktree, prof):
            raise empty
        raise helpers.TipError(f"can't read {base_ref(prof)}")
    return r.stdout.strip()


def no_base(worktree: Path, prof: dict) -> "TipError | None":
    """A TipError saying what to do when there's no base branch to build on yet: a repository with no commits at
    all, or (merging by push) a remote that doesn't have the branch. None for any other failure."""
    wt, branch, remote = str(worktree), prof["branch"], prof["remote"]
    has_remote = git(worktree, "remote", "get-url", remote).returncode == 0
    local = git(worktree, "rev-parse", "--verify", "--quiet", "HEAD^{commit}").returncode == 0
    push = f" && git -C {shlex.quote(wt)} push -u {remote} {branch}" if has_remote else ""
    if not local:
        e = helpers.TipError(f"the repository has no commits yet{' here or on ' + remote if has_remote else ''}, so "
                             f"there's "
                             f"no {branch} branch to build on. Make a first commit on {branch}" +
                             (f" and push it to {remote}" if has_remote else "") +
                             " (an empty one will do), then run this again")
        e.next = commandline.next_cmd(f"git -C {shlex.quote(wt)} checkout -q -B {branch} && git -C {shlex.quote(wt)} "
                                      f"commit "
                                      f"--allow-empty -m 'Initial commit'{push}", "lead",
                                      "a first commit gives the script a base to merge plans and records on; it "
                                      "carries no files, "
                                      "so nothing of yours goes in it")
        return e
    if prof["merge"] == "push" and has_remote and \
            git(worktree, "ls-remote", "--exit-code", "--heads", remote, branch).returncode == 2:
        e = helpers.TipError(f"{remote} has no {branch} branch yet; push it (`git push -u {remote} {branch}`), then "
                             f"run this "
                             "again")
        e.next = commandline.next_cmd(f"git -C {shlex.quote(wt)} push -u {remote} {branch}", "lead",
                                      f"Merge: push builds on {remote}/{branch}, which doesn't exist until it's pushed")
        return e
    return None


def show(worktree: Path, ref: str, path: str) -> str | None:
    r = git(worktree, "show", f"{ref}:{path}")
    return r.stdout if r.returncode == 0 else None


def is_ancestor(worktree: Path, a: str, b: str) -> bool:
    return git(worktree, "merge-base", "--is-ancestor", a, b).returncode == 0


def changed_paths(tree: Path, start: str) -> list[str]:
    """Every path that differs from `start`: commits since it, staged and unstaged edits, and untracked files."""
    names = set(git(tree, "diff", "--name-only", start).stdout.split("\n"))
    names |= set(git(tree, "ls-files", "--others", "--exclude-standard").stdout.split("\n"))
    return sorted(n for n in names if n)


def reflog_size(tree: Path) -> int:
    return len(git(tree, "reflog", "--format=%H", "HEAD").stdout.splitlines())


def commits_made(tree: Path, seen: int) -> list[str]:
    """`<sha> <reflog subject>` for each commit made in this checkout since `seen` reflog entries: a commit, amend,
    cherry-pick, revert, rebase step or merge commit. A fast-forward or reset makes no commit, so it isn't listed."""
    lines = git(tree, "reflog", "--format=%h%x09%gs", "HEAD").stdout.splitlines()
    made = []
    for line in lines[:max(0, len(lines) - seen)]:
        sha, _, subject = line.partition("\t")
        if subject.startswith(("commit", "cherry-pick", "revert", "rebase (pick)", "rebase (continue)",
                               "rebase (reword)", "rebase (squash)", "rebase (fixup)", "rebase (edit)")) \
                or "Merge made by" in subject:
            made.append(f"{sha} {subject[:80]}")
    return list(reversed(made))


def file_at(worktree: Path, ref: str, rel: str) -> bytes | None:
    r = subprocess.run(["git", "-C", str(worktree), "show", f"{ref}:{rel}"], capture_output=True)
    return r.stdout if r.returncode == 0 else None


def file_here(worktree: Path, rel: str) -> bytes | None:
    path = worktree / rel
    return path.read_bytes() if path.is_file() else None


def names(r: subprocess.CompletedProcess) -> set[str]:
    return {n for n in r.stdout.split("\0") if n}


def repository_of(common_dir: str) -> str:
    """The repository a git common dir belongs to: the folder holding `.git`, or the common dir of a bare one."""
    path = Path(common_dir)
    return str(path.parent if path.name == ".git" else path)


def me(worktree: Path) -> str:
    return f"{socket.gethostname()}:{git_common_dir(worktree)}"


def main_checkout(worktree: Path) -> Path:
    out = git(worktree, "worktree", "list", "--porcelain").stdout
    first = next((line[len("worktree "):] for line in out.splitlines() if line.startswith("worktree ")), None)
    return Path(first) if first else worktree
