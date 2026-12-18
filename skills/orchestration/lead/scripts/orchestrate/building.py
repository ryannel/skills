"""Builder sessions and slots: when a session is stale, the builder limit and the quiet window."""
from __future__ import annotations

import hashlib
import json
import os
import shlex
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from orchestrate import config
from orchestrate import terms
from orchestrate import helpers
from orchestrate import runtime
from orchestrate import processes
from orchestrate import repository
from orchestrate import locks
from orchestrate import registry
from orchestrate import background_jobs
from orchestrate import quiet_window
from orchestrate.hosts import headless_turns
from orchestrate.hosts import routing
from orchestrate import prompts


def open_needs(work_package: dict, types: tuple = terms.NEEDS_TYPES) -> list[str]:
    """The ids of the work package's items that need someone (their `needs` type one of `types`) and haven't passed."""
    return [i["id"] for i in work_package.get("items") or []
            if isinstance(i.get("needs"), dict) and i["needs"].get("type") in types and i.get("builder_result") != "pass"]


SCRIPT_SETS_STATE = ("Only the script sets a work package to Ready for Review or Done, once its own checks pass on the "
                     "merged work. Put {what} back to in_progress in {done}, merge again, and end your turn with "
                     "DONE.")


def block_for(current: dict, named: str | None, what: str) -> tuple[str, list[str], str]:
    """(reason, items, what) for a work package the builder stopped on. The reason the builder named stands. With none,
    items that need someone decide it when every other item has passed (access or hardware first, since those
    need the user at the machine), and otherwise the builder is missing context."""
    if named:
        kind = named[len("needs_"):]
        return named, open_needs(current, (kind,)) if kind in terms.NEEDS_TYPES else [], what
    others_pass = all(i.get("builder_result") == "pass" for i in current["items"] if not isinstance(i.get("needs"), dict))
    for kind in ("access", "hardware", "human_feedback"):
        if others_pass and (items := open_needs(current, (kind,))):
            return f"needs_{kind}", items, what or "; ".join(
                f"{i['id']}: {i['needs'].get('what')}" for i in current["items"] if i["id"] in items)
    return "needs_context", [], what


STALL_TURNS = 3  # turns in a row with no change and no report: the first, then two continuations naming open items


def work_marks(worktree: Path, work_package: dict | None) -> str:
    """A fingerprint of the builder's uncommitted work and its work package's builder fields, so a turn that changed
    neither is told apart from one that did work without committing it."""
    tree = repository.git(worktree, "status", "--porcelain").stdout + repository.git(worktree, "diff", "HEAD").stdout
    fields = json.dumps([(work_package or {}).get("status")] + [(i.get("id"), i.get("builder_result"), i.get("evidence"))
                                                          for i in (work_package or {}).get("items", [])])
    return hashlib.sha256((tree + fields).encode()).hexdigest()


def open_items(work_package: dict | None) -> str:
    ids = [i["id"] for i in (work_package or {}).get("items", []) if i.get("builder_result") != "pass"]
    return f" {helpers.and_list(ids)} {'hasn' if len(ids) == 1 else 'haven'}'t passed yet." if ids else ""


def resume_facts(worktree: Path, work_package: dict | None, last_exit: int | None, timeout_h: float,
                 short: bool = False, base: str | None = None, earlier: bool = False, stop: dict | None = None) -> str:
    """What a resumed builder needs to pick up where it was, which the script knows and the builder may have lost:
    whether its last turn was cut off, its last commit, which items have passed, and the background jobs it started
    that are still running. In Thrum a builder stopped at the turn limit was told only "Continue the objective" and
    the open items, and spent its next turn finding its own jobs and commits again. With `earlier`, the same facts
    are worded for a new session taking over from an earlier one. `stop` is the run's note of a turn the script
    stopped (see `stopped_turn`), which names the tool call that was open."""
    parts = []
    call = (stop or {}).get("tool_call") or {}
    if last_exit == 124:
        whose = "The earlier session's" if earlier else "Your"
        parts.append(f"{whose} last turn reached the {timeout_h:g}-hour turn "
                     "limit and was stopped" + (f", while the tool call {call['name']} was open" if call.get("open")
                                                 else "") +
                     ". Commands it ran in the foreground were stopped with it; background jobs started with "
                     "`background` carry on.")
    elif note := headless_turns.stopped_note(stop, earlier):
        parts.append(note)
    # With a message from the lead or the script, which says what to do next, only the facts the builder can't see
    # for itself are added.
    if not short:
        # Only the builder's own commits: not the main branch's, nor the script's STATUS.md commits.
        span = [f"{base}..HEAD"] if base else []
        last = repository.git(worktree, "log", "-1", "--invert-grep", "--grep=^orchestrate:", "--format=%h (\"%s\")",
                              *span).stdout.strip()
        if last:
            parts.append(f"{'The last commit in this worktree' if earlier else 'Your last commit'} is {last}.")
        items = (work_package or {}).get("items", [])
        passed = [i["id"] for i in items if i.get("builder_result") == "pass"]
        if passed:
            parts.append(f"{helpers.and_list(passed)} {'has' if len(passed) == 1 else 'have'} passed.")
    running = background_jobs.worktree_jobs(worktree, running_only=True)
    if running:
        parts.append("These background jobs are still running: " + "; ".join(
            f"{j['id']} ({j['age']}) `{j['command'][:120]}`, log {j['log']}" for j in running[-5:]) +
            f". Wait for one with `python3 {config.LOOP} wait <id> --worktree .`.")
    return " ".join(parts)


NEW_SESSION_AT = 0.6  # how full a session may be before the next turn starts a new one; the user chose 60%


def session_basis() -> str:
    """A hash of what a builder's session was given at its start that a new version of the script can change: the
    builder prompt texts and the builder skill it is told to read, as this copy of the script has them. The texts
    are hashed in this order, so an unchanged script gives an unchanged hash."""
    skill = config.SKILLS / "builder" / "SKILL.md"
    try:
        skill_text = skill.read_text()
    except OSError:
        skill_text = ""
    return helpers.text_hash(json.dumps([[prompts.GOAL_LINE, prompts.BUILD_TEMPLATE, prompts.FINDINGS_TEMPLATE,
                                          SCRIPT_SETS_STATE], skill_text]))[:16]


def stale_session(state: dict) -> str | None:
    """Why the run's session shouldn't be resumed, or None. A session more than 60% full re-reads all of it on every
    step: in Thrum a builder resumed at 322,000 tokens used 16 million input tokens in 42 minutes. And a session
    given instructions that have since changed may act on the old ones, such as a goal naming `land`, a command 2.0.0
    renamed to `merge`. So a session whose recorded `basis` (see `session_basis`) differs from this script's starts
    again, and one with the same basis is resumed across versions, because a fix inside the script changes nothing
    the session was told. A state file with no `basis`, from before it was recorded, goes by `version` as it did."""
    if state.get("basis"):
        if state["basis"] != session_basis():
            return (f"the build prompt or the builder skill has changed since the session started (it was "
                    f"started by version {state.get('version') or 'unknown'} of the script, and this is "
                    f"{config.VERSION})")
    elif state.get("version") != config.VERSION:
        return (f"the session was started by {'version ' + str(state['version']) if state.get('version') else 'a version before 2.1.0'} "
                f"of the script, and this is {config.VERSION}")
    used, window = state.get("context"), state.get("window")
    if isinstance(used, int) and isinstance(window, int) and window > 0 and used > NEW_SESSION_AT * window:
        return f"the session was {round(100 * used / window)}% full ({used:,} of {window:,} tokens)"
    return None


def earlier_session_note(worktree: Path, work_package: dict | None, last_exit: int | None, timeout_h: float,
                         base: str | None, mid: str, stop: dict | None = None) -> str:
    """The facts a resumed builder gets, for a new session that takes over a work package from an earlier session,
    which the script stopped resuming because it was full or old. The commits carry most of what the earlier
    session knew; what only its conversation held is lost."""
    facts = resume_facts(worktree, work_package, last_exit, timeout_h, base=base, earlier=True, stop=stop)
    return (f"\nThis is a new session. An earlier session worked on {mid}, and the script started this one in its "
            "place, so start from the worktree and the done-when file rather than from scratch."
            + (" " + facts if facts else "") + "\n")


SLOT_POLL_S = 5.0  # how often a run's builder that is due back looks for a free slot


def slot_waiters(loops: list[dict]) -> list[dict]:
    """The builders of runs under way that are waiting for a slot, first come first."""
    return sorted((r for r in loops if r.get("role") == "build" and r.get("step") == routing.WAITING_FOR_SLOT),
                  key=lambda r: (r.get("waiting_since") or 0, r.get("pid") or 0))


def agents_working(worktree: Path, owner: list | None = None) -> list[str]:
    """What else works in this repository now: builder turns, reviews, planners and main-branch check runs."""
    loops, _ = registry.live_loops(repository.repository_of(repository.git_common_dir(worktree)), clean=False,
                                   processes=False)
    busy = [f"{r.get('role')} {r.get('module') or ''} {r.get('work_package') or ''}".strip() for r in loops
            if r.get("pid") != os.getpid() and [r.get("pid"), r.get("started_at")] != owner and
            r.get("step") != routing.WAITING_FOR_QUIET and not r.get("waiting_for") and
            (r.get("role") in ("review", "plan") or r.get("role") == "build" and
             r.get("step") != routing.WAITING_FOR_SLOT)]
    for folder in (repository.loop_dir(worktree) / config.MAIN_CHECKS_DIR).glob("*"):
        flight = main_check_flight(folder)
        if flight and flight.get("state") not in ("starting", "scheduled", "waiting_for_quiet"):
            busy.append(f"main-branch check {folder.name}")
    owners = {(r["pid"], r.get("started_at")) for r in loops}
    for job in background_jobs.job_rows(worktree):
        job_owner = job.get("owner_pid"), job.get("owner_started")
        if background_jobs.job_state(job)[0] == "running":
            if job_owner[0] and job_owner not in owners:
                try:
                    background_jobs.request_job_stop(job)
                except OSError:
                    pass
            busy.append(f"background job {job['id']}")
    return busy


def main_checks_outlasting(worktree: Path, wait_s: float) -> list[str]:
    """Main-branch check runs already going that, by their usual time, will still be running after `wait_s`. A main
    check finishes its work rather than yield, so a drain that waits for one holds every builder back and then gives
    up."""
    out, now = [], time.time()
    for folder in (repository.loop_dir(worktree) / config.MAIN_CHECKS_DIR).glob("*"):
        flight = main_check_flight(folder)
        if not flight or flight.get("state") in ("starting", "scheduled", "waiting_for_quiet") or \
                not flight.get("started_s"):
            continue
        took = []
        for path in sorted((folder / "runs").glob("*.json"))[-5:]:
            row = helpers.read_json_file(path) or {}
            took += [a["seconds"] for a in row.get("attempts") or [] if (a.get("seconds") or 0) > 0]
        if took:
            left = sorted(took)[len(took) // 2] - (now - float(flight["started_s"]))
            if left > wait_s:
                out.append(f"main-branch check {folder.name} ({flight.get('state') or 'running'}, usually about "
                           f"{helpers.limit_text(left)} more)")
    return out


def quiet_wait(worktree: Path, *, on_ready=None, before_wait=None) -> None:
    """Wait for a quiet window to end. Main checks publish their start under the same lock as the claim."""
    path = repository.loop_dir(worktree) / quiet_window.QUIET_FILE
    noted = False
    while not runtime.STOP.is_set():
        with locks.file_lock(path.with_suffix(".json.lock")):
            claim = quiet_window.quiet_claim(worktree)
            if claim is None:
                if noted:
                    registry.loop_note(step=None, quiet_for=None)
                if on_ready:
                    on_ready()
                return
            registry.loop_note(step=routing.WAITING_FOR_QUIET, quiet_for=quiet_holder(claim))
        if not noted and before_wait:
            before_wait()
        noted = True
        time.sleep(processes.RUN_POLL_S)


def quiet_holder(claim: dict) -> str:
    return claim.get("work_package") or claim.get("command") or f"pid {claim['pid']}"


def run_quiet_command(where: Path, command: list[str], wait_s: float, limit_s: float | None) -> int:
    """Claim the window for one foreground command, excluding only the builder taking the measurement."""
    processes.install_stop()
    checkout = Path(repository.git(where, "rev-parse", "--show-toplevel").stdout.strip()).resolve()
    owner = checkout_run(where, checkout, active=True)
    if os.environ.get("ORCHESTRATE_ROLE") in ("plan", "review") or owner and owner["role"] != "build":
        raise SystemExit("error: take a quiet window from a builder turn or from a terminal")
    if os.environ.get("ORCHESTRATE_ROLE") == "build" and not owner:
        # A window claimed with no turn to tie it to would outlive the run, holding every other builder back.
        print("lock: no builder turn is running in this checkout, so the quiet window isn't taken; ask for it "
              "during a turn", file=sys.stderr)
        return 75
    owner_key = [owner["pid"], owner["started_at"]] if owner else None
    path = repository.loop_dir(where) / quiet_window.QUIET_FILE
    lease = None
    # Kept in locks.jsonl as the `quiet` lock, so the time other work spent drained shows beside the other locks.
    asked, began, code = time.time(), None, None

    def stopped() -> bool:
        if runtime.STOP.is_set() or not owner:
            return runtime.STOP.is_set()
        current = helpers.read_json_file(config.LOOPS_DIR / f"{owner['pid']}.json") or {}
        return current.get("turn_started_at") != owner["turn_started_at"] or not registry.run_record_is_live(*owner_key)

    try:
        with locks.file_lock(path.with_suffix(".json.lock")):
            if claim := quiet_window.quiet_claim(where):
                # Returning closes the caller's tool call, so its builder can yield to the current holder.
                print(f"lock: {quiet_holder(claim)} has the quiet window. Retry after it ends.", file=sys.stderr)
                return 75
            if outlasting := main_checks_outlasting(where, wait_s):
                # Nothing is drained for a window that can't open in time, so the other builders keep working.
                print("lock: the quiet window isn't taken, because work that won't yield is still running past "
                      f"--wait: {', '.join(outlasting)}. Retry after it ends.", file=sys.stderr)
                return 75
            lease = locks.take_file_lock(path.with_suffix(".lease"))
            if lease is None:
                print("lock: the quiet window still has a holder. Retry after it ends.", file=sys.stderr)
                return 75
            helpers.write_atomic(path, {
                "pid": os.getpid(), "id": uuid.uuid4().hex, "at": helpers.now(), "owner": owner_key,
                "work_package": f"{owner['module']} {owner['work_package']}" if owner else None,
                "lease": True, "command": shlex.join(command)[:300],
            })
        deadline = time.monotonic() + wait_s
        while not stopped():
            busy = agents_working(where, owner_key)
            if not busy:
                began = time.time()
                code = locks.run_under_lock(command, where, {"limit_s": limit_s}, "quiet", stopped=stopped)
                return code
            left = deadline - time.monotonic()
            if left <= 0:
                print(f"lock: the quiet window did not start within {helpers.limit_text(wait_s)}. Still working: "
                      + ", ".join(busy[:5]), file=sys.stderr)
                code = 124
                return code
            time.sleep(min(processes.RUN_POLL_S, left))
        return 130
    finally:
        if lease is not None:
            with lease, locks.file_lock(path.with_suffix(".json.lock")):
                if (helpers.read_json_file(path) or {}).get("pid") == os.getpid():
                    path.unlink(missing_ok=True)
                lease.close()  # release before another command can claim the window
            done = time.time()
            locks.record_lock_use(where, "quiet", asked, began or done, done, code,
                                  stopped=None if began else "never_started")


@contextmanager
def slot_lock(worktree: Path):
    """Held while a run counts the builder slots and takes one, so two runs counting at once can't both take the
    last."""
    with locks.file_lock(repository.loop_dir(worktree) / "slots.lock"):
        yield


BUILDERS_FILE = "builders.json"  # under <git common dir>/orchestrate: the lead's working number of builders


def working_builders(worktree: Path) -> dict:
    """The lead's working number of builders, set with `builders --set`: {count, why, at}, or {} when none is set."""
    got = helpers.read_json_file(repository.loop_dir(worktree) / BUILDERS_FILE) or {}
    return got if isinstance(got.get("count"), int) and got["count"] >= 0 else {}


def builder_limit(worktree: Path, prof: dict) -> int | None:
    """How many builders may run at once: the lead's working number, never past the user's most on the settings'
    Builders line. None when neither sets one, and the work alone decides."""
    counts = [n for n in (prof.get("builders"), working_builders(worktree).get("count")) if n is not None]
    return min(counts) if counts else None


def builders_running(worktree: Path, waiting: bool = False) -> list[dict]:
    """The other builder runs in this repository, each as module, work package and process id: `builder_runs`, less this
    one and the `run` running this process as one of its steps. With `waiting`, the builders waiting for a slot too,
    each with `waiting_since`."""
    try:
        loops, _ = registry.live_loops(repository.repository_of(repository.git_common_dir(worktree)), clean=False)
    except Exception:
        return []
    mine = {os.getpid(), int(runtime.STEPS_PARENT) if runtime.STEPS_PARENT else None}
    # This run already owns its module lock. Another process for that module is a pending or losing launch,
    # including a steps parent from an older installed copy, never another admitted builder.
    module = str(runtime.LIVE.get("module") or "").upper() if runtime._RUN_LOCKS else None
    loops = [r for r in loops if not module or str(r.get("module") or "").upper() != module or r.get("pid") in mine]
    return [{"module": r.get("module"), "work_package": r.get("work_package"), "pid": r.get("pid"),
             **({"waiting_since": r.get("waiting_since") or 0} if r.get("step") == routing.WAITING_FOR_SLOT else {})}
            for r in routing.builder_runs(loops) + (slot_waiters(loops) if waiting else []) if r.get("pid") not in mine]


def checkout_run(where: Path, checkout: Path, *, active: bool = False) -> dict | None:
    """Find the calling run from its checkout, including app sessions without a role in their environment."""
    role = os.environ.get("ORCHESTRATE_ROLE")
    owners = [r for r in registry.live_loops(repository.repository_of(repository.git_common_dir(where)), clean=False,
                                             processes=False)[0]
              if r.get("agent_worktree") and Path(r["agent_worktree"]).resolve() == checkout
              and (not active or r.get("turn_started_at"))
              and (r.get("role") == role if role else r.get("turn_started_at") and r.get("path") == "visible")]
    if not role:
        thread = os.environ.get("CODEX_THREAD_ID")
        if active and not thread:
            return None
        if thread:
            owners = [r for r in owners if r.get("host") != "codex" or r.get("session") == thread]
    return owners[0] if len(owners) == 1 else None


def main_check_flight(folder: Path) -> dict | None:
    """The run in flight, or None. A run is in flight while its runner holds the check's lock; until the runner has
    written its state, it is `starting`."""
    lock = folder / "run.lock"
    if not locks.lock_held(lock):
        return None
    try:
        current = json.loads((folder / "current.json").read_text())
        holder = int(lock.read_text().strip() or 0)
        if current.get("pid") == holder:
            return current
    except (OSError, ValueError, AttributeError):
        pass
    return {"state": "starting"}
