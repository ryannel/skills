"""Background jobs: starting, reading, waiting for and stopping them."""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

from orchestrate import runtime
from orchestrate import processes
from orchestrate import repository
from orchestrate import locks
from orchestrate import registry


# A background job is a long command an agent starts with `background` and waits for with `wait`. In Thrum, builders
# waited for long captures with `sleep` and `tail`: CULLING WP1 spent 86M of its 113M input tokens on those checks, each
# one re-reading the whole conversation, and listed processes with `ps`, which the Codex sandbox refuses. A job runs in
# its own process session, so it outlives the turn that started it, and its log is under the git directory, outside
# the worktree, where neither the clean checkout nor a commit picks it up.
JOBS_FILE = "jobs.jsonl"
JOB_WAIT_S = 540.0  # under the ten-minute limit of Claude's Bash tool
JOB_TAIL_LINES = 30
JOB_TAIL_CHARS = 3000


def jobs_dir(worktree: Path) -> Path:
    path = repository.loop_dir(worktree) / "jobs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def job_rows(worktree: Path) -> list[dict]:
    """This repository's jobs, oldest first."""
    path = repository.loop_dir(worktree) / JOBS_FILE
    rows = []
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return rows
    for line in lines:
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


def job_alive(pid: int) -> bool:
    """For an explicit `wait --file --pid`, where there is no job record to verify."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


STOPPED_EXITS = {130, 137, 143, -15, -9, -2}  # SIGINT, SIGKILL, SIGTERM, as a shell or Python reports them
SCRIPT_VERBS = {"check", "merge", "main-check", "run", "review", "plan"}


def script_answer(command: str) -> bool:
    """Whether `command` is this script's own check or merge (perhaps under `lock`), whose exit 1 is an answer."""
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    for i, w in enumerate(words[:-1]):
        if w.endswith("agent_loop.py") and words[i + 1] in SCRIPT_VERBS:
            return True
    return False


def job_state(job: dict) -> tuple[str, int | None]:
    """`running`, `exited` with the exit code, or `gone` (it stopped without writing one, as when it was killed)."""
    code_file = Path(job.get("exit_file") or job["log"] + ".exit")
    if code_file.exists():
        try:
            return "exited", int(code_file.read_text().strip() or "-1")
        except (OSError, ValueError):
            return "exited", None
    if job.get("managed"):
        # The wrapper inherits this job's unique lock, so the PID can be reused without the new process
        # ever looking alive as this job. This also works when the launch's sandbox hides the process table.
        if locks.lock_held(Path(job["lease"])):
            return "running", None
    # A dead pid needs no `ps`: an older project can list thousands of unmanaged jobs, read every second by a waiting
    # quiet window.
    elif processes.pid_alive(job["pid"]) and (identity := processes.process_identity(int(job["pid"]))):
        age = time.time() - job.get("started_s", 0)
        if identity[2] >= age - 2 and 'echo $? > "$ORCHESTRATE_JOB_EXIT"' in identity[1]:
            return "running", None
    return "gone", None


def job_tail(log: str, lines: int = JOB_TAIL_LINES) -> str:
    try:
        with open(log, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - 64 * 1024))
            text = handle.read().decode(errors="replace")
    except OSError:
        return ""
    text = "\n".join(text.splitlines()[-lines:])
    return text[-JOB_TAIL_CHARS:]


def job_age(job: dict) -> str:
    seconds = max(0, int(time.time() - job.get("started_s", time.time())))
    return f"{seconds // 3600}h{seconds % 3600 // 60:02d}m" if seconds >= 3600 else f"{seconds // 60}m{seconds % 60:02d}s"


def worktree_jobs(worktree: Path, running_only: bool = False) -> list[dict]:
    """The jobs started from `worktree`, newest last, each with its state, exit code and age."""
    here = str(worktree.resolve())
    out = []
    for job in job_rows(worktree):
        if here not in (job.get("checkout"), job.get("worktree")):
            continue
        state, code = job_state(job)
        if running_only and state != "running":
            continue
        out.append({**job, "state": state, **({"exit": code} if code is not None else {}), "age": job_age(job)})
    return out


MERGE_POLL_S = 2.0  # how often the run checks whether a builder's background merge has ended


def is_merge_job(command: str) -> bool:
    """Whether a background job's command is this script's `merge`."""
    try:
        words = shlex.split(command)
    except ValueError:
        words = command.split()
    return any(w.endswith("agent_loop.py") for w in words) and "merge" in words


def wait_for_merges(worktree: Path) -> list[str]:
    """Waits for the builder's background merges to finish or for the run to be stopped.
    Returns each job's id and state."""
    out = []
    for job in worktree_jobs(worktree, running_only=True):
        if not is_merge_job(job.get("command", "")):
            continue
        registry.loop_note(step=f"waiting for the builder's merge, background job {job['id']}",
                           merge_waiting_since=job.get("started_s") or time.time())
        while not runtime.STOP.is_set() and job_state(job)[0] == "running":
            time.sleep(MERGE_POLL_S)
        state, code = job_state(job)
        out.append(f"{job['id']}: " + (f"exited {code}" if state == "exited" else state))
    return out


def background_job(exit_file: str, timeout: str, owner_key: str, *command: str) -> None:
    """Owns the job's process group until it has stopped and the exit has been written."""
    processes.install_stop()
    stop = Path(exit_file).with_suffix(".stop")
    owner = json.loads(owner_key)

    def stopped() -> bool:
        if runtime.STOP.is_set() or stop.exists():
            return True
        if not owner:
            return False
        return not registry.run_record_is_live(*owner)

    # Keep streaming to the job log so `wait --until` can observe a command before it exits.
    argv = ["sh", "-c", command[0]] if len(command) == 1 else command
    try:
        proc = subprocess.Popen(argv, start_new_session=True)
    except OSError as e:
        print(e, file=sys.stderr)
        code = 127
    else:
        deadline = time.monotonic() + float(timeout) if timeout else float("inf")
        while proc.poll() is None and not stopped() and time.monotonic() < deadline:
            time.sleep(0.1)
        if proc.poll() is None:
            processes.kill_group(proc)
            code = 130 if stopped() else 124
        else:
            code = proc.returncode
        processes.stop_leftovers(proc.pid)
    path = Path(exit_file)
    part = path.with_suffix(".part")
    part.write_text(f"{code}\n")
    part.replace(path)
    stop.unlink(missing_ok=True)
    path.with_suffix(".lock").unlink(missing_ok=True)


JOB_STOP_GRACE_S = sum(processes.KILL_GRACE_S) + 12


def stop_run_jobs(rec: dict) -> None:
    """Stops jobs owned by this exact run, giving their wrapper time to drain its process group."""
    if not rec.get("agent_worktree"):
        return
    repo = Path(repository.repository_of(rec["git_dir"]))
    jobs = [j for j in job_rows(repo)
            if (j.get("owner_pid"), j.get("owner_started")) == (rec["pid"], rec["started_at"])]
    for job in jobs:
        request_job_stop(job)
    deadline = time.monotonic() + JOB_STOP_GRACE_S
    while time.monotonic() < deadline and any(job_state(j)[0] == "running" for j in jobs):
        time.sleep(0.1)


registry.LOOP_END_HOOKS.append(lambda rec: stop_run_jobs(rec))  # looked up when called, so a test's patch is seen


def request_job_stop(job: dict) -> None:
    if job.get("managed") and job_state(job)[0] == "running":
        Path(job["stop"]).touch()
