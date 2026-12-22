"""Records of the loops running on this machine, the run and plan locks, and pause requests."""
from __future__ import annotations

import atexit
import glob
import json
import os
import subprocess
import time
from pathlib import Path

from relay import claude as relay_claude

from orchestrate import config
from orchestrate import helpers
from orchestrate import runtime
from orchestrate import processes
from orchestrate import repository
from orchestrate import locks


def run_lock(worktree: Path, name: str) -> bool:
    """Takes this process's exclusive hold on a module (or the planner) without waiting, and records the pid so
    `pause` can find it. False if another run holds it. The kernel drops the lock when the process ends; the file
    stays, holding the last holder's pid, which `run_holder` checks is still that run before believing it."""
    path = repository.loop_dir(worktree) / f"run-{name}.lock"
    handle = locks.take_file_lock(path, locks.LOCK_PATIENCE_S)
    if handle is None:
        return False
    handle.seek(0)
    handle.truncate()
    handle.write(str(os.getpid()))
    handle.flush()
    runtime._HELD.append(handle)
    runtime._RUN_LOCKS.append((path, handle))
    return True


def run_holder(folder: Path, name: str) -> int | None:
    """The pid of the live run holding `run-<name>.lock` in the repository's loop folder, or None. It never locks
    the run lock, even for a moment, because an older copy of this script takes it without waiting and would be
    turned away. It reads the pid the holder wrote, then checks that process is that run: by its own `runs` record
    (live while it holds its record lock, which no run takes), else by the process table (an agent_loop run, review
    or plan for this module, started before the pid was written, so a reused pid doesn't count)."""
    path = folder / f"run-{name}.lock"
    try:
        pid = int(path.read_text().strip())
        written = path.stat().st_mtime
    except (OSError, ValueError):
        return None
    try:
        rec = json.loads((config.LOOPS_DIR / f"{pid}.json").read_text())
        if rec.get("pid") == pid and locks.lock_held(config.LOOPS_DIR / f"{pid}.lock") and \
                (rec.get("started_at") or 0) <= written + 2:
            return pid
    except (OSError, ValueError, AttributeError):
        pass
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return None
    except PermissionError:
        pass
    try:
        out = subprocess.run(["ps", "-p", str(pid), "-o", "etime=", "-o", "args="], capture_output=True, text=True,
                             timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    if not out:
        return None
    elapsed, _, args = out.partition(" ")
    args = args.strip()
    running = processes.etime_s(elapsed.strip())
    argv = args.split()
    if running is None or time.time() - running > written + 2 or \
            not any(Path(t).name == "agent_loop.py" for t in argv):
        return None
    if name == "_plan" or name.startswith(PLAN_LOCK + "."):
        return pid if "plan" in argv else None
    module = next((argv[i + 1] if t == "--module" else t.split("=", 1)[1] for i, t in enumerate(argv)
                   if (t == "--module" and i + 1 < len(argv)) or t.startswith("--module=")), None)
    return pid if module and module.upper() == name.upper() else None


def run_holder_info(worktree: Path, name: str) -> dict:
    """Who holds a run lock, for IN_PROGRESS_ELSEWHERE: the pid and, from its `runs` record, its role, work package, worktree and start.
    Empty when no live process holds it (it ended in between)."""
    try:
        pid = run_holder(Path(repository.git_common_dir(worktree)) / "orchestrate", name)
    except Exception:
        return {}
    if pid is None:
        return {}
    rec = next((r for r in live_loops(clean=False, processes=False)[0] if r.get("pid") == pid), None)
    if not rec:
        return {"pid": pid}
    return {"pid": pid, **{k: rec.get(k) for k in ("role", "work_package", "worktree", "host", "accepting_messages")},
            "since": helpers.iso(rec.get("started_at"))}


MERGE_QUEUE = "merge-queue"  # the folder of waiting merge requests, in the loop folder


def merge_waiting(worktree: Path) -> bool:
    """Whether a `merge` of this worktree is running and waiting for the merge queue's answer."""
    here = worktree.resolve()
    for path in (repository.loop_dir(worktree) / MERGE_QUEUE).glob("*.json"):
        request = helpers.read_json_file(path) or {}
        if Path(request.get("worktree") or "-").resolve() == here and processes.pid_alive(request.get("pid")) and \
                not path.with_suffix(".result").exists():
            return True
    return False


def active_builds(worktree: Path) -> list[dict]:
    return [r for r in live_loops(repository.repository_of(repository.git_common_dir(worktree)), clean=False,
                                  processes=False)[0]
            if r.get("role") == "build"]


ORPHAN_S = 60.0  # a lock or temporary file with no record is left this long, in case its process is just starting
LOOP_ROLES = ("run", "review", "plan")


CONTEXT_KEYS = ("role", "module", "work_package", "task")


def loop_register(worktree: Path, role: str, **fields) -> None:
    """Starts this process's record. Never fails the caller: on any error the script simply has no record."""
    loop_end(run_locks=False)
    runtime.CONTEXT.clear()
    runtime.CONTEXT.update({"role": role, **{k: fields.get(k) for k in CONTEXT_KEYS if k != "role"}})
    try:
        common = repository.git_common_dir(worktree)
        stamp = time.time()
        record = {"pid": os.getpid(), "role": role, "repository": repository.repository_of(common), "git_dir": common,
                  "worktree": str(worktree), "module": None, "work_package": None, "host": None, "model": None,
                  "effort": None, "path": None, "started_at": stamp, "turns": 0, "activity_at": stamp,
                  "session": None, "transcript": None, "usage": {}, "script": str(config.LOOP),
                  **({"builder_slot": False} if role in ("build", "steps") else {}),
                  "run_lock": str(runtime._RUN_LOCKS[-1][0]) if runtime._RUN_LOCKS else None,
                  **({"steps_parent": int(runtime.STEPS_PARENT)} if runtime.STEPS_PARENT else {}), **fields}
        config.LOOPS_DIR.mkdir(parents=True, exist_ok=True)
        handle = locks.take_file_lock(config.LOOPS_DIR / f"{os.getpid()}.lock")
        if handle is None:
            return
        runtime._LIVE_LOCK.append(handle)
        runtime.LIVE.update(record)
        loop_note()
    except Exception:
        loop_end(run_locks=False)


def loop_note(**fields) -> None:
    """Updates this process's record, if it has one. Never fails the caller."""
    runtime.CONTEXT.update({k: v for k, v in fields.items() if k in CONTEXT_KEYS})
    if not runtime.LIVE:
        return
    runtime.LIVE.update(fields)
    try:
        tmp = config.LOOPS_DIR / f".{os.getpid()}.json.tmp"
        tmp.write_text(json.dumps(runtime.LIVE))
        os.replace(tmp, config.LOOPS_DIR / f"{os.getpid()}.json")
    except Exception:
        pass


def admit_builder_slot() -> None:
    """Publish admission while the repository's slot lock is held. A receipt on the steps parent keeps its
    slot through reviews and between child processes without either process rewriting the other's record."""
    if runtime.STEPS_PARENT:
        pid = int(runtime.STEPS_PARENT)
        parent = helpers.read_json_file(config.LOOPS_DIR / f"{pid}.json") or {}
        if parent.get("role") == "steps" and parent.get("origin") == "run" and \
                run_record_is_live(pid, parent.get("started_at")):
            helpers.write_atomic(config.LOOPS_DIR / f"{pid}.slot", {"started_at": parent["started_at"]})
    loop_note(builder_slot=True)
    record = helpers.read_json_file(config.LOOPS_DIR / f"{os.getpid()}.json") or {}
    if record.get("builder_slot") is not True or not runtime.LIVE or not run_record_is_live(
            os.getpid(), runtime.LIVE["started_at"]):
        raise SystemExit("error: couldn't record builder admission; no builder was started. Check the run-record "
                         "directory's permissions and free space, then retry")


def release_builder_slot() -> None:
    """A steps parent gives up its reservation when a planner takes over the work."""
    (config.LOOPS_DIR / f"{os.getpid()}.slot").unlink(missing_ok=True)
    loop_note(builder_slot=False)


def run_record_is_live(pid: int, started_at: float) -> bool:
    record = helpers.read_json_file(config.LOOPS_DIR / f"{pid}.json") or {}
    return record.get("started_at") == started_at and locks.lock_held(config.LOOPS_DIR / f"{pid}.lock")


# What loop_end does first with this process's record, added by the code that needs it: background jobs stop the
# jobs the run started. Their module sits above this one, so it adds itself rather than being called from here.
LOOP_END_HOOKS = []


def loop_end(run_locks: bool = True) -> None:
    """Removes this process's record, and forgets its run locks when it ends (their files stay; see run_lock).
    Runs at exit; never raises."""
    if runtime.LIVE:
        for hook in LOOP_END_HOOKS:
            try:
                hook(runtime.LIVE)
            except (OSError, SystemExit):
                pass
    if run_locks:
        runtime._RUN_LOCKS.clear()
    for handle in runtime._LIVE_LOCK:
        for name in (f"{os.getpid()}.json", f"{os.getpid()}.lock", f"{os.getpid()}.slot"):
            try:
                (config.LOOPS_DIR / name).unlink()
            except OSError:
                pass
        handle.close()
    runtime._LIVE_LOCK.clear()
    runtime.LIVE.clear()


atexit.register(loop_end)


def transcript_for(host: str, session: str | None) -> str | None:
    """The session file whose growth shows the agent is working: Codex's rollout or Claude's transcript."""
    if not session:
        return None
    path = rollout_for(session) if host == "codex" else claude_transcript(session) if host == "claude" else None
    return str(path) if path else None


def clear_dead(path: Path, rec: dict | None) -> list[str]:
    """Removes what a dead run left in the runs folder: its record and lock. Its run lock in the repository is
    left alone; see run_lock."""
    removed = []
    pid = path.name.lstrip(".").split(".")[0]
    lock = config.LOOPS_DIR / f"{pid}.lock"
    handle = None
    try:
        handle = locks.take_file_lock(lock) if lock.exists() else None
        if lock.exists() and handle is None:
            return removed  # a live process with this pid has taken it since
        for p in (path, config.LOOPS_DIR / f".{pid}.json.tmp", config.LOOPS_DIR / f"{pid}.slot", lock):
            try:
                p.unlink()
                removed.append(str(p))
            except FileNotFoundError:
                pass
    except OSError:
        pass
    finally:
        if handle is not None:
            handle.close()
    return removed


def loop_processes() -> list[dict]:
    """Loops in the process table (`python … agent_loop.py run|review|plan …`), with what their command lines say
    and, for a build, what its run state shows once this run has written it. This finds runs that have no record:
    started by a copy of the script that doesn't keep one, or one that couldn't write it. ps doesn't quote
    arguments, so a value with spaces (a plan's task) isn't read."""
    try:
        out = subprocess.run(["ps", "-A", "-o", "pid=", "-o", "ppid=", "-o", "etime=", "-o", "args="],
                             capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    found = []
    for line in out.splitlines():
        parts = line.split(None, 3)
        if len(parts) < 4 or not parts[0].isdigit() or int(parts[0]) == os.getpid():
            continue
        ppid = int(parts[1]) if parts[1].isdigit() else None
        parts = [parts[0], parts[2], parts[3]]
        argv = parts[2].split()
        if not Path(argv[0]).name.lower().startswith("python"):
            continue
        script = next((i for i, t in enumerate(argv[1:], 1) if not t.startswith("-")), None)
        if script is None or Path(argv[script]).name != "agent_loop.py" or len(argv) <= script + 1 \
                or argv[script + 1] not in LOOP_ROLES:
            continue
        flags = {}
        rest = argv[script + 2:]
        for i, t in enumerate(rest[:-1]):
            if t in ("--module", "--work-package", "--worktree", "--host", "--model", "--effort"):
                flags[t[2:]] = rest[i + 1]
        running, pid = processes.etime_s(parts[1]), int(parts[0])
        role = "build" if argv[script + 1] == "run" else argv[script + 1]
        worktree = flags.get("worktree") or "."
        if not Path(worktree).is_absolute() and (cwd := processes.process_cwd(pid)):
            worktree = os.path.normpath(os.path.join(cwd, worktree))
        rec = {"pid": pid, "role": role, "script": argv[script], "repository": None, "worktree": worktree,
               "module": flags.get("module"), "work_package": flags.get("work-package"), "host": flags.get("host"),
               "model": flags.get("model"), "effort": flags.get("effort"),
               "started_at": time.time() - running if running is not None else None, "ppid": ppid}
        if Path(worktree).is_absolute() and Path(worktree).is_dir():
            inside = subprocess.run(["git", "-C", worktree, "rev-parse", "--absolute-git-dir"], capture_output=True,
                                    text=True)
            if inside.returncode == 0:
                rec["repository"] = repository.repository_of(repository.git_common_dir(Path(worktree)))
                if role == "build" and rec["module"]:
                    # A process waiting for another run's module lock has no builder. This also excludes
                    # an unregistered steps parent, whose child owns that lock.
                    state = run_state_view(Path(inside.stdout.strip()) / "orchestrate", rec["module"],
                                           rec["started_at"])
                    rec["builder_slot"] = bool(state.get("work_package")) and run_holder(
                        Path(repository.git_common_dir(Path(worktree))) / "orchestrate", rec["module"].upper()) == pid
                    rec.update(state)
        found.append(rec)
    return found


def run_state_view(folder: Path, module: str, started_at: float | None) -> dict:
    """What a build's run state (<git dir>/orchestrate/<module>.json) says, when this run has written it since it
    started: work package, host, model, effort, path, and its last write as the last sign of activity."""
    for name in dict.fromkeys((module, module.upper())):
        path = folder / f"{name}.json"
        try:
            written = path.stat().st_mtime
            if started_at is None or written < started_at:
                continue
            state = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        return {k: v for k, v in {"work_package": state.get("work_package"), "host": state.get("host"),
                                  "model": state.get("model"), "effort": state.get("effort"),
                                  "path": state.get("path"), "activity_at": written}.items() if v}
    return {}


def live_loops(repo: str | None = None, clean: bool = True, processes: bool = True) -> tuple[list[dict], list[str]]:
    """(every live loop on this machine, the files removed because their loop had died). `repo` narrows the loops
    to one repository. Records come first; with `processes`, runs found only in the process table follow, marked
    unregistered."""
    loops, removed, pids = [], [], set()
    try:
        files = sorted(config.LOOPS_DIR.iterdir())
    except OSError:
        files = []
    for path in files:
        name = path.name
        if name.endswith(".json") and not name.startswith(".") and name[:-5].isdigit():
            try:
                rec = json.loads(path.read_text())
            except (OSError, ValueError):
                rec = None
            if locks.lock_held(config.LOOPS_DIR / f"{name[:-5]}.lock") and rec:
                pids.add(rec.get("pid"))
                slot = helpers.read_json_file(config.LOOPS_DIR / f"{rec['pid']}.slot") or {}
                if slot and slot.get("started_at") == rec.get("started_at"):
                    rec["builder_slot"] = True
                loops.append({**rec, "registered": True})
            elif clean and not locks.lock_held(config.LOOPS_DIR / f"{name[:-5]}.lock"):
                removed += clear_dead(path, rec)
        elif clean and (name.endswith(".lock") or name.endswith(".json.tmp") or name.endswith(".slot")):
            pid = name.lstrip(".").split(".")[0]
            try:
                old = time.time() - path.stat().st_mtime > ORPHAN_S
            except OSError:
                continue
            if (old and not (config.LOOPS_DIR / f"{pid}.json").exists()
                and not locks.lock_held(config.LOOPS_DIR / f"{pid}.lock")):
                removed += clear_dead(path, None)
    loops += [p for p in loop_processes() if p["pid"] not in pids] if processes else []
    stamp = time.time()
    for rec in loops:
        last = rec.get("activity_at")
        transcript = rec.get("transcript") or transcript_for(rec.get("host"), rec.get("session"))
        if transcript:
            try:
                last = max(last or 0, os.path.getmtime(transcript))
            except OSError:
                pass
        rec["activity_at"] = last
    join_steps(loops)
    if repo:
        loops = [r for r in loops if r.get("repository") == repo]
    return sorted(loops, key=lambda r: (r.get("repository") or "~", r.get("module") or "", r["pid"])), removed


def join_steps(loops: list[dict]) -> None:
    """Ties each step to the `run` or `plan` going through its steps, in place. A step seen only in the process table,
    in its first second before it writes its record, gets `steps_parent` from its parent process, so it isn't counted
    as a builder of its own beside its parent. The parent, which runs no agent itself, shows its current step's host,
    model, effort, work package, turns and last activity, so `runs` doesn't show it idle while its step works."""
    parents = {r.get("pid"): r for r in loops if r.get("role") == "steps"}
    for r in loops:
        if not r.get("registered") and not r.get("steps_parent") and r.get("ppid") in parents:
            r["steps_parent"] = r["ppid"]
    for pid, parent in parents.items():
        steps = sorted((r for r in loops if r.get("steps_parent") == pid),
                       key=lambda r: r.get("started_at") or 0)
        if not steps:
            continue
        now = steps[-1]
        for k in ("host", "model", "effort", "work_package", "turn_started_at", "open_tool_call"):
            if now.get(k) is not None:
                parent[k] = now[k]
        parent["turns"] = now.get("turns") or 0
        parent["activity_at"] = max([x for x in (parent.get("activity_at"), *(r.get("activity_at") for r in steps))
                                     if x is not None], default=None)


def planners_waiting(worktree: Path) -> list[dict]:
    """The live planners in this repository that are waiting for the planner lock, oldest first: the order they run in."""
    common = repository.git_common_dir(worktree)
    loops = live_loops(clean=False, processes=False)[0]
    return sorted((r for r in loops if r.get("registered") and r.get("role") == "plan" and r.get("waiting_for")
                   and r.get("git_dir") == common), key=lambda r: (r.get("started_at") or 0, r["pid"]))


PLAN_LOCK = "_plan"


def plan_lock(module: str | None = None) -> str:
    """The run lock and checkout name of a planner: `_plan` for one that may change any file, which runs alone, and
    `_plan.<MODULE>` for one limited to a module, which runs beside planners of other modules."""
    module = module if module is not None else (runtime.PLAN_SCOPE[0] if runtime.PLAN_SCOPE else None)
    return f"{PLAN_LOCK}.{module.upper()}" if module else PLAN_LOCK


def module_planners(worktree: Path) -> list[str]:
    """The modules whose planners are running in this repository, other than this process's."""
    folder = repository.loop_dir(worktree)
    names = (p.name[len("run-"):-len(".lock")] for p in folder.glob(f"run-{PLAN_LOCK}.*.lock"))
    return sorted(n.split(".", 1)[1] for n in names if run_holder(folder, n) not in (None, os.getpid()))


def release_run_lock(worktree: Path, name: str) -> None:
    """Lets go of a run lock this process took, so another run can take it. It empties the pid first, while it still
    holds the lock, because `run_holder` believes the pid of any live run: a module planner that backs off for a
    whole-project planner would otherwise still read as running, and the two would wait on each other."""
    path = repository.loop_dir(worktree) / f"run-{name}.lock"
    for entry in [e for e in runtime._RUN_LOCKS if e[0] == path]:
        runtime._RUN_LOCKS.remove(entry)
        if entry[1] in runtime._HELD:
            runtime._HELD.remove(entry[1])
        try:
            entry[1].seek(0)
            entry[1].truncate()
            entry[1].flush()
        except OSError:
            pass
        entry[1].close()


def plans_clash(a: str | None, b: str | None) -> bool:
    """Whether two planners can't run at once: when either may change any file, or both are on the same module."""
    return not a or not b or a.upper() == b.upper()


def take_plan_lock(worktree: Path, module: str | None) -> bool:
    """Takes this planner's lock when its scope is free, without waiting. A planner for the whole project takes
    `_plan` and then waits, holding it, for the module planners already running, so no new one starts meanwhile. A
    module planner takes its module's lock, and lets it go again while a whole-project planner holds `_plan`, so the
    two never wait on each other."""
    name = plan_lock(module)
    if (not any(e[0] == repository.loop_dir(worktree) / f"run-{name}.lock" for e in runtime._RUN_LOCKS)
        and not run_lock(worktree, name)):
        return False
    if module is None:
        return not module_planners(worktree)
    if run_holder(repository.loop_dir(worktree), PLAN_LOCK) not in (None, os.getpid()):
        release_run_lock(worktree, name)
        return False
    return True


def loop_view(rec: dict) -> dict:
    """One run as `runs --json` prints it."""
    stamp = time.time()
    started, last = rec.get("started_at"), rec.get("activity_at")
    out = {k: rec.get(k) for k in ("repository", "worktree", "module", "work_package", "role", "host", "model",
                                   "effort", "path", "pid")}
    out.update(started=helpers.iso(started), running_s=round(stamp - started) if started else None,
               turns=rec.get("turns"), last_activity=helpers.iso(last), idle_s=round(stamp - last) if last else None,
               tokens=rec.get("usage") or None, session=rec.get("session"), script=rec.get("script") or rec.get("loop"),
               registered=rec.get("registered", False))
    # Tokens arrive when a turn ends, and most sessions are one long turn, so say one is under way and for how long.
    turn = rec.get("turn_started_at")
    out["turn_running_s"] = round(stamp - turn) if turn else None
    # What the run is doing now, such as "builder turn 3" or "checking WP1: WP1.2", so the lead reports it rather
    # than guessing: in Thrum it told the user a run was waiting for the GPU while a tool call had hung.
    out["step"] = rec.get("step")
    call = rec.get("open_tool_call") if turn else None
    if isinstance(call, dict) and call.get("name"):
        out["open_tool_call"] = {"name": call["name"], **({"input": call["input"]} if call.get("input") else {}),
                                 "open_s": round(stamp - call["opened_at"]) if call.get("opened_at") else None}
    if rec.get("task"):
        out["task"] = rec["task"]
    return out


def tokens_text(usage: dict | None, hosts: list | None = None) -> str:
    """Tokens for a person. Only Claude reports a price, so any dollar figure says it covers the Claude turns alone,
    and names the hosts it leaves out."""
    def n(v):
        return f"{v / 1e6:.1f}M" if v >= 1e6 else f"{v / 1e3:.0f}k" if v >= 1e3 else str(v)
    if not usage:
        return "tokens not reported"
    text = f"tokens {n(usage.get('input', 0))} in, {n(usage.get('cached', 0))} cached, {n(usage.get('output', 0))} out"
    if not usage.get("cost_usd"):
        return text
    unpriced = [h for h in hosts or [] if h and h != "claude"]
    return text + (f" (${usage['cost_usd']:.2f} at list price, for the Claude turns only" +
                   (f"; {', '.join(unpriced)} report{'s' if len(unpriced) == 1 else ''} tokens, not a price"
                    if unpriced else "") + ")")


def loop_line(v: dict) -> str:
    """A loop in two lines, for a person: what it is, then how it's going."""
    what = (f"{v['module'] or '?'} {v['work_package'] or ''}".strip() if v["role"] != "plan" else
            "planner" + (f": {v['task']}" if v.get("task") else ""))
    run = " ".join(x for x in (v["host"], v["model"], v["effort"]) if x) or "host not known"
    head = f"  {what}  {v['role']}  {run}" + (f", {v['path']}" if v.get("path") else "") + f"  pid {v['pid']}"
    if not v["registered"]:
        seen = f", last activity {helpers.ago(v['idle_s'])} ago" if v["idle_s"] is not None else ""
        return head + (f"\n    started {helpers.ago(v['running_s'])} ago{seen}; it keeps no record (an older copy of "
                       f"the "
                       f"loop, or one that couldn't write it), so turns and tokens aren't known"
                       f"\n    worktree {v.get('worktree') or '?'}\n    loop {v.get('loop') or '?'}")
    turns = f"{v['turns']} turn" + ("" if v["turns"] == 1 else "s") + " done"
    if v.get("turn_running_s") is not None:
        turns += f", turn {v['turns'] + 1} running for {helpers.ago(v['turn_running_s'])}"
    tokens = tokens_text(v["tokens"], [v["host"]]) + (" so far (a turn's tokens count when it ends)"
                                                       if v.get("turn_running_s") is not None and v["tokens"] else
                                                       " yet: they count when a turn ends"
                                                       if v.get("turn_running_s") is not None else "")
    now_ = f"\n    now: {v['step']}" if v.get("step") else ""
    if v.get("open_tool_call"):
        call = v["open_tool_call"]
        now_ += (", " if now_ else "\n    now: ") + f"waiting on the tool call {call['name']}" + \
            (f" for {helpers.ago(call['open_s'])}" if call.get("open_s") is not None else "")
    return head + (f"\n    started {helpers.ago(v['running_s'])} ago, {turns}, last activity "
                   f"{helpers.ago(v['idle_s'])} ago, "
                   f"{tokens}{now_}\n    worktree {v['worktree']}")


def rollout_for(thread_id: str) -> Path | None:
    hits = glob.glob(str(config.CODEX_HOME / "sessions" / "**" / f"rollout-*{thread_id}.jsonl"), recursive=True)
    return Path(max(hits, key=os.path.getmtime)) if hits else None


def claude_transcript(session: str) -> Path | None:
    return relay_claude.transcript(session)


def pause_request(folder: Path, pid: int) -> Path:
    return folder / "pause-requests" / f"{pid}.json"


def pause_mark(folder: Path, run: dict) -> dict | None:
    """The `pause` request that stopped this run, or None: {started_at, and whole_repository when it named no
    module}."""
    mark = helpers.read_json_file(pause_request(folder, run["pid"]))
    return mark if mark and abs((mark.get("started_at") or 0) - (run.get("started_at") or 0)) <= 2 else None


def paused_on_request(folder: Path, run: dict) -> bool:
    return pause_mark(folder, run) is not None
