"""Child processes and signals: running a command, a terminal for it, and stopping its group."""
from __future__ import annotations

import json
import os
import signal
import subprocess
import tempfile
import time
from pathlib import Path

from orchestrate import verification
from orchestrate import runtime


def install_stop() -> None:
    """`pause` (SIGTERM) or Ctrl-C stops the current agent cleanly, and the script reports PAUSED."""
    def handler(signum, frame):
        runtime.STOP.set()
    signal.signal(signal.SIGTERM, handler)
    signal.signal(signal.SIGINT, handler)


KILL_GRACE_S = (10.0, 5.0)  # how long a stopped process group gets after SIGTERM, then after SIGKILL
RUN_POLL_S = 1.0  # how often a running turn's watch, tick, pause and turn limit are checked


def kill_group(proc: subprocess.Popen) -> None:
    for sig, wait in zip((signal.SIGTERM, signal.SIGKILL), KILL_GRACE_S):
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            return
        try:
            proc.wait(timeout=wait)
            return
        except subprocess.TimeoutExpired:
            continue


def stop_leftovers(pgid: int) -> None:
    """Stops what is left of a process group whose leader has exited."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(pgid, sig)
        except (ProcessLookupError, PermissionError):
            return
        for _ in range(50):
            time.sleep(0.1)
            try:
                os.killpg(pgid, 0)
            except (ProcessLookupError, PermissionError):
                return


class TimeLimit:
    """A limit of `seconds` from now that leaves out the time `uncounted` answers true, asked at each look."""

    def __init__(self, seconds: float, uncounted=None):
        self.looked, self.uncounted = time.time(), uncounted
        self.deadline = self.looked + seconds

    def passed(self) -> bool:
        now = time.time()
        if self.uncounted and self.uncounted():
            self.deadline += now - self.looked
        self.looked = now
        return now > self.deadline


def run_proc(args, cwd: Path | None, timeout_s: float, shell: bool = False,
             env: dict | None = None, tick=None, watch=None, stop=None,
             admission_wait_s: float | None = None, admission_metrics: dict | None = None,
             uncounted=None) -> tuple[int, str, str]:
    """Runs a command in its own process group, so a timeout or a pause stops everything it started. 124 means it
    timed out, 130 that it was stopped, 127 that the command couldn't start. `tick` is called about once a second
    while it runs.

    The output goes to files, not pipes. A builder once started a background process that kept the pipe open
    after its turn had finished, and the run waited on the pipe, holding the work package, until the lead killed it.
    So the run ends when the command exits, and whatever of its group is left is stopped. `watch` gets each new
    piece of output, about once a second, and a non-empty answer ends the run as finished, with the answer noted
    in stderr: it is for a host whose turn is over while its process hasn't exited. Time while `uncounted` answers
    true doesn't count toward the timeout."""
    if admission_wait_s is not None:
        return verification.run_verification(args, cwd, timeout_s, admission_wait_s, shell, env,
                                             lambda: runtime.STOP.is_set() or bool(stop and stop()), admission_metrics)
    with tempfile.TemporaryDirectory(prefix="orchestrate-") as tmp:
        out_path, err_path = Path(tmp) / "out", Path(tmp) / "err"
        with open(out_path, "ab") as out_w, open(err_path, "ab") as err_w:
            try:
                proc = subprocess.Popen(args, shell=shell, cwd=cwd, stdin=subprocess.DEVNULL, stdout=out_w,
                                        stderr=err_w, start_new_session=True, env=env)
            except OSError as e:
                return 127, "", f"couldn't start {args[0] if isinstance(args, list) else args}: {e}"

        def output() -> tuple[str, str]:
            return (out_path.read_text(errors="replace"), err_path.read_text(errors="replace"))

        limit = TimeLimit(timeout_s, uncounted)
        with open(out_path, "r", errors="replace") as reader:
            while True:
                try:
                    proc.wait(timeout=RUN_POLL_S)
                    stop_leftovers(proc.pid)
                    return (proc.returncode, *output())
                except subprocess.TimeoutExpired:
                    pass
                if tick:
                    tick()
                ended = watch(reader.read()) if watch else None
                if ended:
                    kill_group(proc)
                    stop_leftovers(proc.pid)
                    out, err = output()
                    return 0, out, err + f"\n({ended})"
                stopping = runtime.STOP.is_set() or bool(stop and stop())
                if limit.passed() or stopping:
                    kill_group(proc)
                    stop_leftovers(proc.pid)
                    out, err = output()
                    return (130 if stopping else 124), out, err + ("\n(stopped)" if stopping else "\n(timed out)")


def run_in_pty(args: list[str], cwd: Path | None, timeout_s: float, env: dict | None = None,
               stop=None, uncounted=None) -> tuple[int, str, str]:
    """`run_proc` for a CLI that writes nothing unless its output is a terminal: the command gets a pseudo-terminal
    for stdout and stderr, both read back as one stream. Lines that parse as JSON are the stdout; the rest is
    returned as stderr. Same exit codes as `run_proc`."""
    import pty
    master, slave = pty.openpty()
    try:
        proc = subprocess.Popen(args, cwd=cwd, stdin=subprocess.DEVNULL, stdout=slave, stderr=slave,
                                start_new_session=True, env=env)
    except OSError as e:
        os.close(master)
        os.close(slave)
        return 127, "", f"couldn't start {args[0]}: {e}"
    os.close(slave)
    chunks, limit, code = [], TimeLimit(timeout_s, uncounted), None
    import select
    while True:
        ready, _, _ = select.select([master], [], [], RUN_POLL_S)
        data = b""
        if ready:
            try:
                data = os.read(master, 1 << 16)
            except OSError:
                data = b""
            if data:
                chunks.append(data)
        if not data and proc.poll() is not None:
            code = proc.returncode
            break
        stopping = runtime.STOP.is_set() or bool(stop and stop())
        if limit.passed() or stopping:
            kill_group(proc)
            code = 130 if stopping else 124
            break
    os.close(master)
    stop_leftovers(proc.pid)
    text = b"".join(chunks).decode(errors="replace").replace("\r\n", "\n")
    out, err = [], []
    for line in text.splitlines():
        try:
            json.loads(line)
            out.append(line)
        except json.JSONDecodeError:
            err.append(line)
    return code, "\n".join(out), "\n".join(err)


def etime_s(text: str) -> float | None:
    """Seconds from ps's elapsed time, [[dd-]hh:]mm:ss."""
    days, _, rest = text.rpartition("-")
    try:
        parts = [int(p) for p in rest.split(":")]
        return float(int(days or 0) * 86400 + sum(v * 60 ** i for i, v in enumerate(reversed(parts))))
    except ValueError:
        return None


def process_cwd(pid: int) -> str | None:
    """Another process's working directory, from /proc on Linux or lsof on macOS; None where neither can say."""
    try:
        return os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        pass
    try:
        out = subprocess.run(["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"], capture_output=True, text=True,
                             timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return next((line[1:] for line in out.splitlines() if line.startswith("n/")), None)


def process_identity(pid: int) -> tuple[str, str, float] | None:
    """The OS start stamp, command and elapsed seconds for a non-zombie process."""
    if pid <= 0:
        return None
    try:
        proc = subprocess.run(["ps", "-ww", "-p", str(pid), "-o", "stat=", "-o", "lstart=", "-o", "etime=", "-o", "args="],
                              capture_output=True, text=True, timeout=5)
        fields = proc.stdout.split(None, 7)
        if len(fields) == 8 and not fields[0].startswith("Z") and (elapsed := etime_s(fields[6])) is not None:
            return " ".join(fields[1:6]), fields[7].strip(), elapsed
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def pid_alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
    except (ProcessLookupError, ValueError, TypeError):
        return False
    except PermissionError:
        return True
    return True
