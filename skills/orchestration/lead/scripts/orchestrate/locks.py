"""File locks and the shared-resource queue: taking, holding and reporting them."""
from __future__ import annotations

import fcntl
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

from orchestrate import config
from orchestrate import helpers
from orchestrate import processes
from orchestrate import repository
from orchestrate import lock_rules
from orchestrate import settings


LOCK_POLL_S = (0.05, 0.5)  # a waiting request looks again after this long, backing off to the second figure
CAPACITY_RECHECK_S = 30.0  # a waiting request reads the settings' capacity again this often


def lock_settings(worktree: Path) -> dict:
    """The lock settings of the ORCHESTRATE.md at the top of the worktree holding `worktree`, or the main branch's when
    that copy is only behind it, as for every other setting; the defaults if none."""
    top = Path(repository.git(worktree, "rev-parse", "--show-toplevel").stdout.strip() or worktree)
    try:
        text = (top / config.PROFILE_FILE).read_text()
    except OSError:
        return lock_rules.lock_settings_from("")
    try:
        text = settings.settings_at_tip(top, text)
    except (OSError, SystemExit):
        pass
    return lock_rules.lock_settings_from(text)


def ticket_live(path: Path) -> bool | None:
    """Whether a live process holds the flock on a ticket: True, or False (it died, and the ticket is removed), or
    None when the ticket is already gone."""
    try:
        with open(path) as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
            return False
    except OSError:
        return None


def lock_tickets(queue: Path, skip: str = "") -> list[dict]:
    """The live requests for one resource, oldest first: {key, state ("wait" or "hold"), and what the ticket says}.
    Removes the tickets of processes that died, and half-written ones older than a minute."""
    out = []
    try:
        names = sorted(os.listdir(queue))
    except OSError:
        return out
    for name in names:
        path = queue / name
        if name.startswith("."):
            try:
                if time.time() - path.stat().st_mtime > 60:
                    ticket_live(path)
            except OSError:
                pass
            continue
        key, _, state = name.rpartition(".")
        if state not in ("wait", "hold") or key == skip or not ticket_live(path):
            continue
        try:
            info = json.loads(path.read_text())
        except (OSError, ValueError):  # caught mid-rewrite, or renamed in between
            info = {}
        out.append({**(info if isinstance(info, dict) else {}), "key": key, "state": state})
    return out


def take_resource(common: Path, queue: Path, resource: str, mode: str, capacity: int | None):
    """Tries once, without waiting, for the resource: (main handle, slot handle or None), or (None, None)."""
    main = open(common / f"orchestrate-{resource}.lock", "a")
    if mode == "alone":
        try:
            fcntl.flock(main, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return main, None
        except BlockingIOError:
            main.close()
            return None, None
    for i in range(capacity or 1):
        slot = open(queue / f"slot-{i}.lock", "a")
        try:
            fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            slot.close()
            continue
        try:
            fcntl.flock(main, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return main, slot
        except BlockingIOError:  # a sole use holds it, or an older copy of the script does
            slot.close()
            break
    main.close()
    return None, None


class LockWaitExpired(Exception):
    pass


@contextmanager
def lock_turn(common: Path, resource: str, mode: str, capacity: int | None, info: dict, waiting=None,
              deadline: float | None = None, capacity_now=None):
    """Queues for the resource in first-come order and holds it for the block. `waiting` is called once, with a
    sentence, if the request has to wait. A shared request calls `capacity_now` every so often while it waits, so a
    capacity the user raises reaches the requests already queued."""
    queue = common / "orchestrate" / "locks" / resource
    queue.mkdir(parents=True, exist_ok=True)
    stamp, pid = time.time_ns(), os.getpid()
    key = f"{stamp:020d}-{pid}"
    info = {**info, "pid": pid, "use": mode, "asked_s": round(stamp / 1e9, 1)}
    ticket = open(queue / f".{key}", "w")
    fcntl.flock(ticket, fcntl.LOCK_EX)
    ticket.write(json.dumps(info))
    ticket.flush()
    path = queue / f"{key}.wait"
    os.rename(queue / f".{key}", path)
    main = slot = None
    try:
        delay, told, checked = LOCK_POLL_S[0], False, time.monotonic()
        while True:
            if mode == "shared" and capacity_now and time.monotonic() - checked >= CAPACITY_RECHECK_S:
                checked = time.monotonic()
                try:
                    capacity = capacity_now() or capacity
                except (OSError, SystemExit):
                    pass
            remaining = float("inf") if deadline is None else deadline - time.monotonic()
            if remaining <= 0:
                raise LockWaitExpired(resource)
            others = lock_tickets(queue, skip=key)
            ahead = [t for t in others if t["state"] == "wait" and t["key"] < key]
            if not ahead:
                main, slot = take_resource(common, queue, resource, mode, capacity)
                if main:
                    break
            if waiting and not told:
                told = True
                holders = sum(t["state"] == "hold" for t in others)
                waiting(f"{resource} is in use" + (f" by {holders} other run{'s' if holders != 1 else ''}"
                                                   if holders else "") +
                        (f", and {len(ahead)} request{'s are' if len(ahead) != 1 else ' is'} queued ahead of this one"
                         if ahead else "") +
                        ", so this command waits its turn. That is expected, and it starts by itself when its turn "
                        "comes. The `locks` command shows who holds it.")
            time.sleep(min(delay, remaining))
            delay = min(delay * 1.5, LOCK_POLL_S[1])
        os.rename(path, queue / f"{key}.hold")
        path = queue / f"{key}.hold"
        info["got_s"] = round(time.time(), 1)
        ticket.seek(0)
        ticket.truncate()
        ticket.write(json.dumps(info))
        ticket.flush()
        yield
    finally:
        for handle in (main, slot):
            if handle:
                handle.close()
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        ticket.close()


@contextmanager
def held(name: str, worktree: Path, what: str = "", waiting=None, settings: dict | None = None,
         deadline: float | None = None):
    """Holds the repository-wide lock `name` for the duration of the block, and yields a dict the caller may put
    `exit` (and `stopped`) in. A resource the settings declare shared is shared up to its capacity, and
    `<name>.alone` asks for it alone. The dict's `limit_s` is the hold limit the caller stops its command at (None
    for the script's own locks, or when the settings say none). The hold is recorded in locks.jsonl when it ends."""
    if not re.fullmatch(r"[\w.-]+", name):
        raise SystemExit(f"error: lock name {name!r} may only use letters, digits, '.', '_' and '-'")
    use: dict = {}
    common = Path(repository.git_common_dir(worktree))
    if name in lock_rules.UNRECORDED_LOCKS:
        with open(common / f"orchestrate-{name}.lock", "a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield use
        return
    alone = name.endswith(lock_rules.ALONE) and len(name) > len(lock_rules.ALONE)
    resource = name[:-len(lock_rules.ALONE)] if alone else name
    if resource in lock_rules.SCRIPT_LOCKS:
        settings = {"shared": {}, "hold_limit_s": None}
    elif settings is None:
        settings = lock_settings(worktree)
    capacity = settings["shared"].get(resource)
    mode = "shared" if capacity and not alone else "alone"
    use["limit_s"] = settings["hold_limit_s"]
    command = what or shlex.join([Path(sys.argv[0]).name, *sys.argv[1:]])
    info = {"worktree": str(worktree), "command": command[:300], "role": os.environ.get("ORCHESTRATE_ROLE")}
    asked = time.time()
    now = None if resource in lock_rules.SCRIPT_LOCKS else lambda: lock_settings(worktree)["shared"].get(resource)
    with lock_turn(common, resource, mode, capacity, info, waiting, deadline, capacity_now=now):
        got = time.time()
        try:
            yield use
        finally:
            record_lock_use(worktree, resource, asked, got, time.time(), use.get("exit"),
                            mode if capacity else None, use.get("stopped"))


def record_lock_use(worktree: Path, name: str, asked: float, got: float, released: float, code,
                    mode: str | None = None, stopped: str | None = None) -> None:
    row = {"lock": name, "worktree": str(worktree), "pid": os.getpid(), "asked_s": round(asked, 1),
           "got_s": round(got, 1), "released_s": round(released, 1), **({"exit": code} if code is not None else {}),
           **({"use": mode} if mode else {}), **({"stopped": stopped} if stopped else {})}
    try:
        with open(repository.loop_dir(worktree) / lock_rules.LOCKS_FILE, "a") as f:
            f.write(json.dumps(row) + "\n")
    except OSError:
        pass  # a record that can't be written mustn't fail the command the lock covered


def lock_report(worktree: Path) -> dict:
    """Every resource with a lock in this repository: its capacity when shared, who holds it and who is queued."""
    common = Path(repository.git_common_dir(worktree))
    settings = lock_settings(worktree)
    base = common / "orchestrate" / "locks"
    names = set(settings["shared"])
    names |= {p.name for p in (base.iterdir() if base.is_dir() else []) if p.is_dir()}
    names |= {p.name[len("orchestrate-"):-len(".lock")] for p in common.glob("orchestrate-*.lock")}
    names -= lock_rules.UNRECORDED_LOCKS
    now_s, out = time.time(), []
    for name in sorted(names):
        row = {"lock": name, "capacity": settings["shared"].get(name), "holders": [], "queued": []}
        for t in lock_tickets(base / name):
            holding = t["state"] == "hold"
            since = (t.get("got_s") if holding else None) or t.get("asked_s") or int(t["key"].split("-")[0]) / 1e9
            row["holders" if holding else "queued"].append(
                {"pid": t.get("pid") or int(t["key"].rpartition("-")[2]), "use": t.get("use"),
                 "worktree": t.get("worktree"), "command": t.get("command"), "role": t.get("role"),
                 ("held_s" if holding else "waited_s"): round(now_s - since, 1)})
        if not row["holders"] and lock_held(common / f"orchestrate-{name}.lock"):
            row["held_by_unknown"] = True
        out.append(row)
    return {"hold_limit_s": settings["hold_limit_s"], "locks": out}


def lock_report_text(report: dict) -> str:
    limit = report["hold_limit_s"]
    lines = [f"A command under `lock`, or a locked check, is stopped once it has held a lock for "
             f"{helpers.limit_text(limit)}."
             if limit else "This project sets no hold limit, so a command may hold a lock for as long as it runs."]
    if not report["locks"]:
        lines.append("No lock has been taken in this repository yet.")
    for row in report["locks"]:
        kind = (f"shared by up to {row['capacity']} runs at once, or held alone as {row['lock']}{lock_rules.ALONE}"
                if row["capacity"] else "one run at a time")
        if row["holders"]:
            state = f"{len(row['holders'])} holding"
        elif row.get("held_by_unknown"):
            state = "held by a process the script can't name, probably an older copy of the script"
        else:
            state = "free"
        lines.append(f"{row['lock']} ({kind}): {state}, {len(row['queued'])} queued.")
        for label, key, people in (("holding", "held_s", row["holders"]), ("queued", "waited_s", row["queued"])):
            for p in people:
                use = f" {p.get('use')}" if row["capacity"] and p.get("use") else ""
                lines.append(f"  {label}{use} for {helpers.ago(p[key])}: pid {p['pid']} in {p.get('worktree') or '?'}: "
                             f"{p.get('command') or '?'}")
    return "\n".join(lines)


def run_under_lock(command: list[str], cwd: Path | None, use: dict, name: str, *, stopped=None) -> int:
    """Runs the command of `lock` in its own process group, so the hold limit or a stop ends everything it
    started. 124 means the hold limit stopped it, 130 that it was stopped, 127 that it couldn't start."""
    stop: list = []
    old = {}
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            old[sig] = signal.signal(sig, lambda signum, frame: stop.append(signum))
        except ValueError:  # not the main thread
            pass
    proc = None
    try:
        if stopped and stopped():
            return 130
        try:
            proc = subprocess.Popen(command, cwd=cwd, start_new_session=True)
        except OSError as e:
            print(f"lock: couldn't start {command[0]}: {e}", file=sys.stderr)
            return 127
        limit = use.get("limit_s")
        deadline = time.time() + limit if limit else None
        while True:
            try:
                return proc.wait(timeout=0.25)
            except subprocess.TimeoutExpired:
                pass
            if stop or (stopped and stopped()):
                processes.kill_group(proc)
                return 130
            if deadline and time.time() >= deadline:
                processes.kill_group(proc)
                use["stopped"] = "hold limit"
                print("lock: " + lock_rules.hold_limit_note(name, limit, shlex.join(command)), file=sys.stderr,
                      flush=True)
                return 124
    finally:
        if proc is not None and name == "quiet":
            processes.stop_leftovers(proc.pid)
        for sig, handler in old.items():
            signal.signal(sig, handler)


LOCK_PATIENCE_S = 0.5  # how long a run waits out a lock another process holds for a moment (an older `pause`)


def take_file_lock(path: Path, patience_s: float = 0.0):
    """An open handle holding the exclusive flock on `path`, or None if another process holds it. Run locks are
    never removed (an older copy of this script locks without checking the file is still the one at the path, so
    removing one could let two runs hold "it"), but a loop's own record lock is, so the handle is checked to still be
    the file at `path`, and taken again if it isn't. `patience_s` retries a held lock for that long, because an older
    copy's `pause` holds a run lock for a moment, and that mustn't turn a start into IN_PROGRESS_ELSEWHERE."""
    deadline = time.time() + patience_s
    while True:
        handle = open(path, "a+")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.close()
            if time.time() < deadline:
                time.sleep(0.02)
                continue
            return None
        try:
            if os.fstat(handle.fileno()).st_ino == os.stat(path).st_ino:
                return handle
        except FileNotFoundError:
            pass
        handle.close()


def holder_text(info: dict) -> str:
    if not info:
        return ""
    where = f" in {info['worktree']}" if info.get("worktree") else ""
    since = f" since {info['since']}" if info.get("since") else ""
    what = " ".join(x for x in (info.get("role"), info.get("work_package")) if x)
    return f" ({what + ', ' if what else ''}pid {info['pid']}{where}{since})"


def lock_held(path: Path, check_shared: bool = False) -> bool:
    """Whether a live process holds the flock on `path`. The kernel drops a flock when its process dies, however it
    dies, so this is never fooled by a dead process or a reused pid. Opens read-only, so it works on a read-only .git."""
    try:
        with open(path) as handle:
            try:
                mode = fcntl.LOCK_EX if check_shared else fcntl.LOCK_SH
                fcntl.flock(handle, mode | fcntl.LOCK_NB)
                return False
            except BlockingIOError:
                return True
    except OSError:
        return False


@contextmanager
def file_lock(path: Path):
    """Waits for, and holds, the exclusive flock on `path`."""
    handle = open(path, "a+")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield
    finally:
        handle.close()
