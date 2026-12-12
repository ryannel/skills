"""Check process lifetime and admission timing, independent of the queue driver."""
from __future__ import annotations

import fcntl
import json
import os
import select
import signal
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path


def verification_write(path: Path, value: dict) -> None:
    """Publish recoverable state before allowing the next external side effect."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".state-")
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(value, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(temporary).unlink(missing_ok=True)


def verification_read(path: Path) -> dict:
    try:
        value = json.loads(path.read_text())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def run_verification(args, cwd: Path | None, timeout_s: float, wait_s: float,
                     shell: bool = False, env: dict | None = None, stop=None, timing: dict | None = None) -> tuple[int, str, str]:
    """A short-lived supervisor retains the candidate lease if its driver disappears."""
    environment = dict(os.environ if env is None else env)
    parent = environment.get("ORCHESTRATE_ATTEMPT_DIR")
    folder = Path(tempfile.mkdtemp(prefix="check-", dir=parent))
    lease_path = Path(environment.get("ORCHESTRATE_ATTEMPT_LEASE") or folder / "lease")
    lease_path.parent.mkdir(parents=True, exist_ok=True)
    with lease_path.open("a+") as lease:
        fcntl.flock(lease, fcntl.LOCK_SH)
        read_fd, write_fd = os.pipe()
        environment.update(ORCHESTRATE_CHECK_STATUS=str(folder / "status.json"),
                           ORCHESTRATE_CHECK_TOKEN=uuid.uuid4().hex,
                           ORCHESTRATE_CHECK_WAIT_SECONDS=str(wait_s),
                           ORCHESTRATE_ATTEMPT_LEASE=str(lease_path),
                           ORCHESTRATE_ATTEMPT_FD=str(lease.fileno()))
        verification_write(folder / "request.json", {
            "args": args, "cwd": str(cwd) if cwd else None, "shell": shell,
            "timeout_s": timeout_s, "wait_s": wait_s, "driver_pipe": read_fd,
            "lease_fd": lease.fileno(), "token": environment["ORCHESTRATE_CHECK_TOKEN"]})
        supervisor_errors = (folder / "supervisor.stderr").open("ab")
        try:
            supervisor = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), str(folder)],
                                          env=environment, pass_fds=(read_fd, lease.fileno()),
                                          start_new_session=True, stdin=subprocess.DEVNULL,
                                          stdout=subprocess.DEVNULL, stderr=supervisor_errors)
        except OSError as error:
            os.close(read_fd)
            os.close(write_fd)
            return 127, "", f"couldn't start check supervisor: {error}"
        supervisor_errors.close()
        os.close(read_fd)
        lease.close()  # the supervisor and its descendants now own the lifetime
        try:
            while supervisor.poll() is None:
                if stop and stop():
                    os.close(write_fd)
                    write_fd = -1
                    supervisor.wait()
                    break
                time.sleep(0.05)
        finally:
            if write_fd >= 0:
                os.close(write_fd)
        completed = verification_read(folder / "complete.json")
        out = (folder / "stdout").read_text(errors="replace") if (folder / "stdout").exists() else ""
        err = (folder / "stderr").read_text(errors="replace") if (folder / "stderr").exists() else ""
        if not completed or completed.get("token") != environment["ORCHESTRATE_CHECK_TOKEN"]:
            return 75, out, err + (folder / "supervisor.stderr").read_text(errors="replace") + f"\nCheck supervisor disappeared; attempt unjudged. Evidence: {folder}"
        if timing is not None:
            timing.update(admission_seconds=completed["waiting_s"], execution_seconds=completed["execution_s"],
                          admission_limit_s=wait_s, execution_limit_s=timeout_s)
        result = completed["exit"], out, err + completed.get("note", "")
        if completed["exit"] != 75:
            shutil.rmtree(folder)  # judged output is returned to the caller for its normal check log
        return result



STOP_GRACE_S = 10.0  # how long a check still running gets after SIGTERM, to stop what it started


def descendant_groups(pid: int) -> set[int]:
    """The process groups of `pid`'s descendants other than its own. A test runner such as nextest puts each test
    in a group of its own, which a signal to the check's group never reaches."""
    try:
        rows = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,pgid="], capture_output=True, text=True,
                              timeout=5).stdout.split("\n")
    except (OSError, subprocess.SubprocessError):
        return set()
    children: dict[int, list[tuple[int, int]]] = {}
    for row in rows:
        fields = row.split()
        if len(fields) == 3 and all(f.isdigit() for f in fields):
            children.setdefault(int(fields[1]), []).append((int(fields[0]), int(fields[2])))
    groups, todo = set(), [pid]
    while todo:
        for child, group in children.get(todo.pop(), []):
            todo.append(child)
            groups.add(group)
    return groups - {pid, os.getpgrp(), 0, 1}


def verification_stop_group(pid: int, grace_s: float = 0.0) -> None:
    """Signal before reaping the leader, including Darwin's zombie-only EPERM. With `grace_s`, for a check stopped
    or timed out while it still runs, its descendants' groups go too, found before anything is signalled, since a
    descendant whose parent dies is reparented and can no longer be traced; and SIGTERM comes first, so a runner can
    stop its own children. A check that exited by itself leaves its detached children to finish."""
    others = descendant_groups(pid) if grace_s else set()
    if grace_s:
        for group in (pid, *others):
            try:
                os.killpg(group, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass
        deadline = time.monotonic() + grace_s
        while time.monotonic() < deadline and os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is None:
            time.sleep(0.1)
    for group in others:
        try:
            os.killpg(group, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    for _ in range(25):
        try:
            os.killpg(pid, signal.SIGKILL)
            return
        except ProcessLookupError:
            return
        except PermissionError:
            if sys.platform != "darwin":
                raise
            import ctypes
            members = (ctypes.c_int * 2)()
            library = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
            count = library.proc_listpgrppids(pid, members, ctypes.sizeof(members))
            exited = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            if exited is not None and (count == 0 or count == 1 and members[0] == pid):
                return
            time.sleep(.002)
    raise PermissionError("could not establish that the check's process group was drained")


def verification_supervise(folder: Path) -> None:
    request = verification_read(folder / "request.json")
    pipe = request["driver_pipe"]
    os.set_blocking(pipe, False)
    lease_fd = request["lease_fd"]
    started = time.monotonic()
    waiting_at = executing_at = None
    participated = invalid = False
    code, note = 75, ""
    exited = None
    with (folder / "stdout").open("ab") as out, (folder / "stderr").open("ab") as err:
        try:
            child = subprocess.Popen(request["args"], cwd=request["cwd"], shell=request["shell"],
                                     stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                     start_new_session=True, pass_fds=(lease_fd,))
        except OSError as error:
            verification_write(folder / "complete.json", {"token": request["token"], "exit": 127,
                "waiting_s": 0, "execution_s": time.monotonic() - started, "note": str(error)})
            return
        verification_write(folder / "running.json", {"pid": child.pid, "token": request["token"]})
        while True:
            now = time.monotonic()
            status_path = folder / "status.json"
            status = verification_read(status_path)
            if status_path.exists():
                participated = True
                valid = status.get("token") == request["token"] and status.get("phase") in ("waiting", "executing")
                wait = status.get("waiting_at")
                execute = status.get("executing_at")
                valid = valid and isinstance(wait, (int, float)) and started <= wait <= now
                valid = valid and (waiting_at is None or waiting_at == wait)
                if status.get("phase") == "executing":
                    valid = valid and isinstance(execute, (int, float)) and wait <= execute <= now
                    valid = valid and (executing_at is None or executing_at == execute)
                elif executing_at is not None:
                    valid = False
                if valid:
                    waiting_at, executing_at = wait, execute
                else:
                    invalid = True
            elif participated:
                invalid = True
            waiting = 0 if waiting_at is None else (executing_at or now) - waiting_at
            execution = now - started - waiting
            dead_driver = bool(select.select([pipe], [], [], 0)[0]) and os.read(pipe, 1) == b""
            if dead_driver:
                code, note = 130, "\n(check driver stopped)"
                break
            if invalid:
                code, note = 75, "\n(invalid admission status; check unjudged)"
                break
            if waiting > request["wait_s"]:
                code, note = 75, "\n(admission wait exhausted; check unjudged)"
                break
            if execution > request["timeout_s"]:
                code, note = 124, "\n(check execution timed out)"
                break
            # Inspect status even when a short-lived wrapper has already exited.
            exited = os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            if exited is not None:
                code = exited.si_status if exited.si_code == os.CLD_EXITED else -exited.si_status
                if participated and executing_at is None:
                    code, note = 75, "\n(check exited without execution evidence)"
                break
            time.sleep(0.02)
        # Keep the unreaped child identity reserved until its group has been signalled.
        running = exited is None
        verification_stop_group(child.pid, STOP_GRACE_S if running else 0.0)
        child.wait()
        os.close(lease_fd)
        # Every delegated owner opens or inherits this lease before it can outlive us.
        # Completion is not permission to reuse a candidate while a descendant still uses it.
        with open(os.environ["ORCHESTRATE_ATTEMPT_LEASE"], "a+") as drained:
            while True:
                try:
                    fcntl.flock(drained, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() - started > request["timeout_s"] + request["wait_s"]:
                        code, note = 75, "\n(descendant still owns candidate; check unjudged)"
                        break
                    time.sleep(0.02)
    verification_write(folder / "complete.json", {"token": request["token"], "exit": code,
        "waiting_s": waiting, "execution_s": time.monotonic() - started - waiting, "note": note})


if __name__ == "__main__":
    verification_supervise(Path(sys.argv[1]))
