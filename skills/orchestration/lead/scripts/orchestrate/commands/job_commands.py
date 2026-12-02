"""The `lock`, `locks`, `background`, `jobs` and `wait` commands."""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import shlex
import subprocess
import sys
import time
import uuid
from pathlib import Path

from orchestrate import config
from orchestrate import helpers
from orchestrate import commandline
from orchestrate import repository
from orchestrate import locks
from orchestrate import background_jobs
from orchestrate import quiet_window
from orchestrate import building


def cmd_lock(a: argparse.Namespace) -> None:
    rest, worktree = list(a.command_args), a.worktree
    wait = getattr(a, "wait", None)
    split = rest.index("--") if "--" in rest else 0
    before, command = rest[:split], rest[split + 1:] if "--" in rest else rest
    while before:
        if before[0] == "--worktree" and len(before) > 1:
            worktree, before = before[1], before[2:]
        elif before[0] == "--wait" and len(before) > 1:
            wait, before = before[1], before[2:]
        else:
            raise SystemExit("error: usage: lock [--worktree PATH] NAME [--wait DURATION] -- COMMAND...")
    if not command:
        raise SystemExit("error: usage: lock [--worktree PATH] NAME [--wait DURATION] -- COMMAND...")
    where = Path(worktree or Path.cwd()).resolve()
    if subprocess.run(["git", "-C", str(where), "rev-parse"], capture_output=True).returncode != 0:
        raise SystemExit(f"error: {where} is not in a git repository, so there is no shared lock location")
    settings = locks.lock_settings(where)
    for problem in settings["problems"]:
        print(f"warning: ORCHESTRATE.md has an invalid line, so the script uses its default for it: {problem}",
              file=sys.stderr)
    if background_jobs.script_answer(shlex.join(command)):
        raise SystemExit(
            "error: don't run the script's own commands under `lock`. `check` takes each item's lock for that item's "
            "command only, and `merge` waits its turn in the merge queue, so wrapping either holds the resource "
            "through work that doesn't need it, and through the queue, while every other run waits. Run them "
            "without `lock`.")
    try:
        seconds = helpers.duration_s(wait) if wait is not None else quiet_window.QUIET_DRAIN_S
    except ValueError:
        seconds = None
    if wait is not None and (a.name != "quiet" or not 0 < (seconds or 0) < float("inf")):
        raise SystemExit("error: --wait takes a positive duration such as 2m and applies to lock quiet")
    if a.name == "quiet":
        sys.exit(building.run_quiet_command(where, command, seconds, settings["hold_limit_s"]))
    with locks.held(a.name, where, what=shlex.join(command), settings=settings,
                    waiting=lambda text: print(f"lock: {text}", file=sys.stderr, flush=True)) as use:
        use["exit"] = locks.run_under_lock(command, where if worktree else None, use, a.name)
    sys.exit(use["exit"])


def cmd_locks(a: argparse.Namespace) -> None:
    where = Path(a.worktree).resolve()
    if subprocess.run(["git", "-C", str(where), "rev-parse"], capture_output=True).returncode != 0:
        raise SystemExit(f"error: {where} is not in a git repository, so it has no locks")
    report = locks.lock_report(where)
    print(json.dumps(report, indent=2) if a.json else locks.lock_report_text(report))


def cmd_background(a: argparse.Namespace) -> None:
    """Starts a command as a background job and prints its id, pid and log at once."""
    command = list(a.command_args)
    if command[:1] == ["--"]:
        command = command[1:]
    if not command:
        raise SystemExit("error: usage: background [--worktree PATH] [--log PATH] -- COMMAND... (one argument runs "
                         "in the shell)")
    where = Path(a.worktree or Path.cwd()).resolve()
    top = repository.git(where, "rev-parse", "--show-toplevel")
    if top.returncode != 0:
        raise SystemExit(f"error: {where} is not in a git repository, so there is no place to record the job")
    checkout = Path(top.stdout.strip()).resolve()
    # No pid in the id: the job's own pid is in its record, and another one here was mistaken for it.
    job_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:12]}"
    log = Path(a.log).resolve() if a.log else background_jobs.jobs_dir(where) / f"{job_id}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    # A custom log can be reused by several jobs, so the exit marker belongs to the job ID.
    exit_file = background_jobs.jobs_dir(where) / f"{job_id}.exit"
    timeout = getattr(a, "timeout", None)
    if timeout is not None and not 0 < timeout < float("inf"):
        raise SystemExit("error: --timeout must be a positive number of seconds")
    lease = exit_file.with_suffix(".lock")
    stop = exit_file.with_suffix(".stop")
    role = os.environ.get("ORCHESTRATE_ROLE")
    owner = building.checkout_run(where, checkout)
    owner_key = [owner["pid"], owner["started_at"]] if owner else []
    started_s = time.time()
    argv = [sys.executable, str(config.LOOP), "_background-job", job_id, str(exit_file),
            str(timeout) if timeout is not None else "", json.dumps(owner_key), *command]
    folder = repository.loop_dir(where)
    with locks.file_lock(folder / f"{quiet_window.QUIET_FILE}.lock"):
        if claim := quiet_window.quiet_claim(where, folder):
            print(f"background: {building.quiet_holder(claim)} has the quiet window. Retry after it ends.",
                  file=sys.stderr)
            raise SystemExit(75)
        with open(log, "ab") as out, open(lease, "a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            proc = subprocess.Popen(argv, cwd=where, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                    start_new_session=True, pass_fds=(handle.fileno(),))
        job = {"id": job_id, "pid": proc.pid, "worktree": str(where), "checkout": str(checkout), "command": shlex.join(command)
               if len(command) > 1 else command[0], "log": str(log), "exit_file": str(exit_file),
               "started": helpers.now(), "started_s": started_s, "role": role or (owner or {}).get("role"),
               "managed": True,
               **({"timeout_s": timeout} if timeout is not None else {}),
               "lease": str(lease), "stop": str(stop),
               **({"owner_pid": owner["pid"], "owner_started": owner["started_at"]} if owner else {})}
        with open(folder / background_jobs.JOBS_FILE, "a") as handle:
            handle.write(json.dumps(job) + "\n")
    print(json.dumps({"job": job_id, "pid": proc.pid, "log": str(log),
                      "wait": commandline.loop_cmd("wait", job_id, "--worktree", str(where))}))


def cmd_jobs(a: argparse.Namespace) -> None:
    """The background jobs started from this worktree in the last day, with their state."""
    where = Path(a.worktree).resolve()
    since = time.time() - 24 * 3600
    jobs = [j for j in background_jobs.worktree_jobs(where) if j.get("started_s",
                                                                     0) >= since or j["state"] == "running"]
    if a.json:
        print(json.dumps(jobs, indent=2))
        return
    if not jobs:
        print("No background jobs from this worktree in the last day.")
        return
    for j in jobs:
        state = f"exited {j['exit']}" if j["state"] == "exited" else j["state"]
        print(f"{j['id']}  pid {j['pid']}  {state}  {j['age']}  {j['command'][:100]}\n    log: {j['log']}")


def cmd_wait(a: argparse.Namespace) -> None:
    """Blocks until a job ends, its log matches --until, or --timeout passes, then prints the state and the log's
    last lines. One call that waits nine minutes costs one turn of the conversation; a sleep-and-tail loop costs one
    per check."""
    where = Path(a.worktree).resolve()
    if a.job:
        jobs = [j for j in background_jobs.job_rows(where) if j.get("id") == a.job or str(j.get("pid")) == a.job]
        if not jobs:
            raise SystemExit(f"error: no job {a.job}; `jobs --worktree {where}` lists them")
        job = jobs[-1]
    elif a.file:
        job = {"id": None, "pid": a.pid or 0, "log": str(Path(a.file).resolve())}
    else:
        raise SystemExit("error: name a job (from `background` or `jobs`), or give --file with --pid or --until")
    if not a.job and not a.pid and not a.until:
        raise SystemExit("error: with --file, give --until, --pid or both, so the wait knows when to stop")
    pattern = re.compile(a.until) if a.until else None
    deadline, outcome = time.time() + a.timeout, None
    while outcome is None:
        if pattern and pattern.search(background_jobs.job_tail(job["log"], 400)):
            outcome = f"matched {a.until!r}"
        elif job.get("id") or job.get("pid"):
            state, code = background_jobs.job_state(job) if job.get("id") else (
                ("running", None) if background_jobs.job_alive(int(job["pid"])) else ("gone", None))
            if state == "exited":
                outcome = f"exited {code}"
            elif state == "gone":
                outcome = "ended (no exit code recorded)"
        if outcome is None:
            if time.time() >= deadline:
                outcome = (f"still running after {a.timeout:.0f} s (pid {job['pid']}"
                           + (f", started {background_jobs.job_age(job)} ago" if job.get("started_s") else "") + "); "
                           "wait again"
                           if job.get("id") or job.get("pid")
                           else f"no match after {a.timeout:.0f} s; wait again")
                break
            time.sleep(min(5.0, max(0.5, deadline - time.time())))
    label = job.get("id") or job["log"]
    print(f"{label}: {outcome}\n--- last lines of {job['log']} ---\n{background_jobs.job_tail(job['log'], a.lines)}")
