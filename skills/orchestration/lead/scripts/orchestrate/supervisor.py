"""The supervisor, which keeps runs going and wakes the lead when something needs it."""
from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

from relay import claude as relay_claude

from orchestrate import config
from orchestrate import helpers
from orchestrate import runtime
from orchestrate import processes
from orchestrate import commandline
from orchestrate import repository
from orchestrate import titles
from orchestrate import evidence
from orchestrate import settings
from orchestrate import locks
from orchestrate import registry
from orchestrate import inbox
from orchestrate.hosts import codex_desktop
from orchestrate.hosts import routing
from orchestrate.results import result_files
from orchestrate import worktrees
from orchestrate import what_next
from orchestrate import routine_steps
from orchestrate import watch


SUPERVISOR_LOCK = "supervisor.lock"  # under <git common dir>/orchestrate: held by the live supervisor
SUPERVISOR_FILE = "supervisor.json"  # its pid and version, what it started, its last wake, and why it stopped
SUPERVISOR_STOP = "supervisor.stop"  # written to ask it to stop, holding the reason
LEAD_FILE = "lead.json"  # how to reach the lead, from its last command (mode 600: it can hold a session token)
WAKE_FILE = "wake.json"  # the latest wake, numbered, and whether it reached the lead
WAITER_FILE = "waiter.json"  # the pid of the `watch` waiting on the supervisor, if one is
SUPERVISOR_SPAWN = "supervisor.spawn"  # the pid a command started, until it takes the lock
SUPERVISOR_START_S = 30.0  # how long a supervisor a command started counts as running before it takes its lock


SUPERVISOR_RESTART_S = 120.0  # a module the supervisor started isn't started again by it sooner than this
SUPERVISOR_RETRY_S = 60.0  # after the supervisor fails to read the records, how long before it tries again
SUPERVISOR_HANDOVER_S = 20.0  # how long a command waits for an older supervisor to stop before it starts the newest


# the supervisor starts no builder while the 1-minute load average is above this per core (the tests raise it, since
# they load the machine themselves)
WAKE_TEXT_LIMIT = 4000  # characters of a wake's other fields a pushed wake carries; the overview is `flow`
# A command can observe wake status without becoming its recipient.
LEAD_ACTIONS = {"run", "review", "plan", "watch", "human", "owner", "adopt", "pause", "unblock"}
LEAD_QUERIES = {"next", "ready", "status", "settings", "profile", "builders", "report", "flow", "history",
                "dashboard", "cost", "quota", "runs", "loops"}
LEAD_RESTARTS = {"run", "plan", "watch", "supervise"}  # the lead carrying on, which undoes the user's stop
SETTLED_STOPS = ("finished", "waiting_for_user", "unplanned")  # no restart until a branch moves
USER_BLOCKS = ("needs_human_feedback", "needs_access", "needs_hardware", "too_many_failed_reviews")


# What a wake can carry, which `watch` prints: from `watch_wake`, and from the supervisor's end of the build
WAKE_RESULTS = ("CHECK_IN", "WARNING_SIGNS", "RUN_ENDED", "BUILD_FINISHED", "WAITING_FOR_USER", "SUPERVISOR_FAILED")


def lead_wake_of(worktree: Path) -> str:
    try:
        return settings.lead_wake_setting(evidence.profile_value((worktree / "ORCHESTRATE.md").read_text(),
                                                                 "Lead wake"))
    except OSError:
        return "auto"


def lead_from_env() -> dict:
    """Who is running this command, from what its host sets: Claude Code exports the session's id and its inbox
    socket and token to every Bash command; Codex sets CODEX_THREAD_ID in every shell command a turn runs."""
    env = os.environ
    if env.get("CLAUDECODE") == "1" and env.get("CLAUDE_CODE_SESSION_ID"):
        return {"host": "claude", "session": env["CLAUDE_CODE_SESSION_ID"],
                "socket": env.get("CLAUDE_CODE_MESSAGING_SOCKET") or None,
                "token": env.get("CLAUDE_CODE_MESSAGING_TOKEN") or None,
                "entrypoint": env.get("CLAUDE_CODE_ENTRYPOINT") or None}
    if env.get("CODEX_THREAD_ID"):
        return {"host": "codex", "session": env["CODEX_THREAD_ID"]}
    return {"host": "other", "session": None, "agent": env.get("AI_AGENT") or None}


def codex_app_thread(thread: str) -> bool:
    """Whether the Codex desktop app holds `thread`, so a queued message runs as soon as the thread is idle. The
    rollout's first line says where the thread came from: the app writes originator `codex_work_desktop` and source
    `vscode` (the script's own visible threads too), the CLI `codex_exec` or its own. A queued message on a thread
    the app doesn't hold waits until something resumes it."""
    path = registry.rollout_for(thread)
    if not path:
        return False
    try:
        with open(path) as handle:
            meta = (json.loads(handle.readline() or "{}").get("payload") or {})
    except (OSError, ValueError):
        return False
    origin = str(meta.get("originator") or "")
    return "desktop" in origin or origin == "orchestrate" or meta.get("source") == "vscode"


def note_lead(worktree: Path) -> dict:
    """Records how to reach the lead running this command, in lead.json. A command from an unknown host (a person's
    terminal, say) doesn't replace a lead the script knows how to reach, and a Codex thread the script started for a
    builder is never taken for the lead."""
    folder = repository.loop_dir(worktree)
    path = folder / LEAD_FILE
    old = helpers.read_json_file(path) or {}
    rec = lead_from_env()
    if rec["host"] == "other" and old.get("host") in ("claude", "codex"):
        return old
    if rec["host"] == "codex":
        try:
            ours = (folder / "threads.jsonl").read_text()
        except OSError:
            ours = ""
        if f'"{rec["session"]}"' in ours:
            return old
        rec["app_thread"] = old["app_thread"] if old.get("session") == rec["session"] and "app_thread" in old \
            else codex_app_thread(rec["session"])
    rec["worktree"] = str(worktree)
    same = {k: v for k, v in old.items() if k != "at"} == rec
    if not same or helpers.hours_since(old.get("at")) > 0.25:
        helpers.write_private(path, {**rec, "at": helpers.now()})
    return rec


def push_path(lead: dict, setting: str) -> tuple[str | None, str]:
    """(the adapter that can wake the lead without its help, or None; why not, when None)."""
    if setting == "watch":
        return None, "the settings' Lead wake line says watch, so only your own `watch` wakes you"
    if setting != "auto":
        return "command", ""
    if lead.get("host") == "claude":
        if lead.get("socket") and Path(lead["socket"]).exists():
            return "claude", ""
        return None, ("your Claude Code session has no inbox socket the script can reach (it needs Claude Code "
                      "2.1.224 or later, not --bare, and the session that last ran a command)")
    if lead.get("host") == "codex":
        if lead.get("app_thread"):
            return "codex", ""
        return None, ("your Codex thread isn't one the desktop app holds, and a message queued for a CLI thread "
                      "waits until it next takes a turn")
    if not lead:
        return None, "no lead has run a command in this repository yet"
    return None, ("the script doesn't know how to wake a lead on this host; the settings' Lead wake line can give "
                  "a command for it")


def wake_claude(lead: dict, text: str, setting: str) -> str:
    """Posts `text` to the lead session's inbox socket through agent-relay, as Claude Code's cross-session messaging
    does: an idle session starts a turn with it, and a busy one reads it between tool calls. The token makes it count
    as the session's own child, which the inbound rules deliver even to a session that bypasses permission prompts."""
    if not lead.get("socket"):
        return "the lead's Claude session has no inbox socket on record"
    why = relay_claude.post(lead["socket"], text, lead.get("token"))
    return f"the lead's Claude session didn't take the message: {why}" if why else ""


def wake_codex(lead: dict, text: str, setting: str) -> str:
    """Queues `text` on the lead's thread through agent-relay. The desktop app runs a queued message once the thread
    is idle, which is how the script starts every visible builder turn too. `codex queue` only warns when it can't
    resume the thread, so for a thread the app doesn't hold, that warning means the lead wasn't woken."""
    if not lead.get("session"):
        return "the lead's Codex thread isn't on record"
    r = codex_desktop._AppCodex().send(lead["session"], text)
    if r.status != "done":
        return f"codex queue failed: {r.text}"
    if r.warnings and not lead.get("app_thread"):
        return f"the message is queued, but nothing resumed the lead's thread: {r.warnings[0]}"
    return ""


def wake_command(lead: dict, text: str, setting: str) -> str:
    """Runs the settings' Lead wake command, with {message} and {session} filled in and quoted."""
    command = setting.replace("{message}", shlex.quote(text)).replace("{session}", shlex.quote(lead.get("session")
                                                                                                or ""))
    try:
        out = subprocess.run(command, shell=True, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as e:
        return f"the Lead wake command didn't run: {e}"
    return "" if out.returncode == 0 else f"the Lead wake command exited {out.returncode}: " \
                                          f"{(out.stdout + out.stderr).strip()[-300:]}"


# One place per host: how the supervisor wakes a lead without the lead's help. A host with no entry is woken only
# by the lead's own `watch`, which every result then tells the lead to keep running.
WAKE_ADAPTERS = {"claude": wake_claude, "codex": wake_codex, "command": wake_command}


def supervisor_alive(folder: Path) -> bool:
    """Whether a supervisor holds the lock, or one a command just started is still starting: the script takes a
    few seconds to start, and commands don't wait for it."""
    if locks.lock_held(folder / SUPERVISOR_LOCK):
        return True
    spawn = helpers.read_json_file(folder / SUPERVISOR_SPAWN) or {}
    return bool(spawn.get("pid")) and time.time() - float(spawn.get("at") or 0) < SUPERVISOR_START_S and \
        processes.pid_alive(spawn["pid"])


def waiter_alive(folder: Path) -> bool:
    w = helpers.read_json_file(folder / WAITER_FILE) or {}
    return bool(w.get("pid")) and w["pid"] != os.getpid() and processes.pid_alive(w["pid"])


def refs_print(worktree: Path) -> str:
    """A fingerprint of the main branch, here and on the remote, so a supervisor that stopped because nothing could
    move is started again once something has: a decision the user gave, an adopt, a merged plan."""
    try:
        text = (repository.main_checkout(worktree) / "ORCHESTRATE.md").read_text()
    except OSError:
        text = ""
    branch = (evidence.profile_value(text, "Branch") or "main").replace("`", "").split()[0]
    remote = (evidence.profile_value(text, "Remote") or "origin").replace("`", "").split()[0]
    out = repository.git(worktree, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}").stdout + \
        repository.git(worktree, "rev-parse", "--verify", "--quiet", f"refs/remotes/{remote}/{branch}").stdout
    return helpers.text_hash(out)


def supervised_env() -> dict:
    """The environment for the supervisor and the runs it starts: that of the command that started it, less what
    marks a session the script started, a step of a run, or the Codex turn the command ran in (a builder's merge
    can start the supervisor), and marked as the supervisor's, so none of them records itself as the lead."""
    env = {k: v for k, v in os.environ.items() if k not in ("ORCHESTRATE_ROLE", config.STEPS_ENV, "CODEX_THREAD_ID",
                                                            "CODEX_SESSION_ID", "CODEX_TOOL_CALL_ID", "CODEX_CI")}
    return {**env, config.SUPERVISED_ENV: "1"}


def ensure_supervisor(worktree: Path, restart: bool = False) -> bool:
    """Starts the repository's supervisor if none is running, and says whether one is. One that stopped because the
    user stopped everything is started again only when the lead carries on (`restart`); one that stopped because
    the build finished or waits on the user, only once a branch has moved. It always starts the newest copy
    installed, because a run started on an older copy keeps running its commands from that copy for hours. A
    supervisor older than that copy is asked to stop, and this command starts the newest in its place; a newer one
    is left alone."""
    folder = repository.loop_dir(worktree)
    info = helpers.read_json_file(folder / SUPERVISOR_FILE) or {}
    script = Path(result_files.newer_install() or config.LOOP)
    newest = result_files.script_version(script) or helpers.version_tuple(config.VERSION)
    if supervisor_alive(folder):
        running = helpers.version_tuple(info.get("version") or "")
        if not running or running >= newest:
            return True
        if not (folder / SUPERVISOR_STOP).exists():
            (folder / SUPERVISOR_STOP).write_text("newer")
        deadline = time.time() + SUPERVISOR_HANDOVER_S  # it stops within seconds; start the newest at once, before
        while supervisor_alive(folder) and time.time() < deadline:  # an older copy's command starts its own
            time.sleep(0.5)
        if supervisor_alive(folder):
            return True
        info = helpers.read_json_file(folder / SUPERVISOR_FILE) or {}
    stopped = info.get("stopped") or {}
    if not restart and (stopped.get("reason") == "user" or (stopped.get("reason") in SETTLED_STOPS and
                                                            stopped.get("refs") == refs_print(worktree))):
        return False
    target = repository.main_checkout(worktree)
    if not (target / "ORCHESTRATE.md").exists():
        return False
    (folder / SUPERVISOR_STOP).unlink(missing_ok=True)  # an earlier stop, already obeyed
    with open(folder / "supervisor.log", "a") as log:
        proc = subprocess.Popen([sys.executable, str(script), "supervise", "--worktree", str(target)],
                                cwd=str(target), env=supervised_env(), stdin=subprocess.DEVNULL, stdout=log,
                                stderr=subprocess.STDOUT, start_new_session=True, close_fds=True)
    helpers.write_atomic(folder / SUPERVISOR_SPAWN, {"pid": proc.pid, "at": time.time()})
    return True


def stop_supervisor(worktree: Path, reason: str = "user") -> bool:
    """Asks the supervisor to stop, and says whether one was running. Stopped by the user, it stays stopped until
    the lead carries on."""
    folder = repository.loop_dir(worktree)
    (folder / SUPERVISOR_STOP).write_text(reason)
    if supervisor_alive(folder):
        return True
    info = helpers.read_json_file(folder / SUPERVISOR_FILE) or {}
    helpers.write_atomic(folder / SUPERVISOR_FILE, {**info, "stopped": {"reason": reason, "at": helpers.now()}})
    return False


def start_run(worktree: Path, prof: dict, stem: str) -> bool:
    """Starts `run --module <stem>` in the module's worktree, detached, logged beside the supervisor's log, and says
    whether it could. With an Agents table, the run routes itself; otherwise, with no Default host in the settings,
    it runs on the lead's host, as a run the lead started would."""
    folder = repository.loop_dir(worktree)
    where = routine_steps.run_worktree(worktree, prof, stem)
    line = watch.latest_result(folder, stem)
    resume = None
    if routine_steps.upgrade_stopped(line):
        resume = line.get("upgrade_resume") or routine_steps.saved_step_words(line.get("next") or {})
        if resume and resume[0] in ("run", "review") and (commandline.argv_flag(resume,
                                                                                "--module")
                                                                                or "").upper() == stem.upper():
            named = commandline.argv_flag(resume, "--worktree")
            if (named and Path(named).is_dir()
                and repository.git_common_dir(Path(named)) == repository.git_common_dir(worktree)):
                where = Path(named)
            else:
                resume = None
        else:
            resume = None
        if resume and routine_steps.legacy_result(line):
            resume = routine_steps.legacy_run_words(resume, prof)
    if where is None:
        return False
    if resume and resume[0] == "review" and commandline.argv_flag(resume, "--work-package") != "design":
        # The run picks the current Ready for Review commit and carries on after the review.
        reviewer = commandline.argv_flag(resume, "--host")
        resume = ["run", "--module", stem, "--worktree", str(where)]
        if reviewer:
            resume += ["--review-host", reviewer]
    words = resume or ["run", "--module", stem, "--worktree", str(where)]
    argv = [sys.executable, str(config.LOOP), *(word for word in words if word != "--one-step")]
    lead = helpers.read_json_file(folder / LEAD_FILE) or {}
    routes = bool((prof.get("agents_table") or {}).get("allowed", {}).get("build"))
    if not commandline.argv_flag(argv, "--host") and not routes and not prof.get("default_host") and \
            lead.get("host") in config.BUILT_IN_HOSTS:
        argv += ["--host", lead["host"]]
    (folder / "supervisor").mkdir(exist_ok=True)
    supervisor_launch(argv, where, folder / "supervisor" / f"{stem}.log")
    return True


def supervisor_launch(argv: list[str], where: Path, log_path: Path) -> None:
    log_path.parent.mkdir(exist_ok=True)
    with open(log_path, "a") as log:
        subprocess.Popen(argv, cwd=str(where), env=supervised_env(), stdin=subprocess.DEVNULL, stdout=log,
                         stderr=subprocess.STDOUT, start_new_session=True, close_fds=True)


def main_moved_since(worktree: Path, prof: dict, last: dict) -> bool:
    """Whether the main branch's tip has a commit newer than the result `last`, so a run that stopped on a broken main
    branch has something new to try. When either time can't be read, it assumes the tip moved."""
    try:
        ended = Path(last["result_file"]).stat().st_mtime
        tip = repository.git(worktree, "log", "-1", "--format=%ct", repository.base_ref(prof)).stdout.strip()
        return int(tip) > ended
    except (KeyError, TypeError, ValueError, OSError, SystemExit):
        return True


def building_modules(loops: list[dict]) -> set[str]:
    """The modules with a run of their own going: its steps, builder or review. A planner or a design review for the
    module doesn't count, since `run` builds beside them, as a run under way does while its design is revised."""
    def planning(r: dict) -> bool:
        return r.get("role") == "steps" and (r.get("origin") or ("plan" if r.get("task") else "run")) == "plan"
    plans = {r.get("pid") for r in loops if planning(r)}
    return {(r.get("module") or "").upper() for r in loops
            if r.get("role") != "plan" and r.get("pid") not in plans and r.get("steps_parent") not in plans}


def under_way(step: dict, last: dict | None) -> bool:
    """Whether the module's next work package is part done: In Progress or Ready for Review at the main branch's tip,
    or the one its last run was building when a script upgrade stopped it, since a work package's status reaches the
    main branch only when its builder merges."""
    return step.get("stored_status") in ("in_progress", "ready_for_review") or (
        routine_steps.upgrade_stopped(last) and bool(step.get("work_package"))
        and (last or {}).get("work_package") == step.get("work_package"))


def exiting_under_way(folder: Path, prof: dict, look: dict) -> list[str]:
    """Modules whose work package is under way and whose run has ended, such as one stopped for a script upgrade, but
    whose process still holds the module's lock while it exits. Its builder slot shows free already; it is kept for
    the module, which starts again on the next pass, rather than given to new work that would take it meanwhile."""
    out = []
    # A run carrying on through its steps writes a result at each and stays registered, holding its slot already;
    # only a run whose registration is gone while the lock is still held is on its way out.
    going = building_modules(look["loops"])
    for key, step in look["steps"].items():
        stem = step.get("module") or key
        if key not in look["running"] or stem.upper() in going:
            continue
        last = watch.latest_result(folder, stem)
        if under_way(step, last) and last and last.get("result") != "RUNNING" and \
                routine_steps.routine_start(last, stem, prof):
            out.append(stem)
    return out


def fill_builders(worktree: Path, prof: dict, look: dict, started: dict) -> list[str]:
    """Starts a run for each module whose next step is routine, up to the free builder slots, and returns their
    names. With no Builders line it starts none, because the user hasn't agreed the first build yet."""
    folder = repository.loop_dir(worktree)
    free = look.get("free", 0) - len(exiting_under_way(folder, prof, look))
    if not prof.get("builders_set") or free <= 0 or look.get("quiet") or inbox.maintenance_pending(worktree):
        return []
    busy = building_modules(look["loops"])
    out = []
    red = any(b.get("cause") != "load_or_flake" for b in look.get("broken", []))
    # Work already under way takes the free slots before new work starts: when a script upgrade stops every run at
    # once, new starts would otherwise take the slots of work packages that were part done.
    for key, step in sorted(look["steps"].items(), key=lambda kv: (
            not under_way(kv[1], watch.latest_result(folder, kv[1].get("module") or kv[0])), kv[0])):
        stem = step.get("module") or key
        if len(out) >= free:
            break
        status = step.get("status")
        if status not in ("can_start", "ready_for_review", "design_not_approved") or key in look["running"] or \
                stem.upper() in busy or time.time() - started.get(stem, 0.0) < SUPERVISOR_RESTART_S:
            continue
        last = watch.latest_result(folder, stem)
        # A builder can report the main branch broken without a merge that saved the failure, and then nothing
        # here shows main red. Starting it again before the tip has moved would only end the same way.
        recovered_main = (last or {}).get("reason") == "main_broken" and not red and main_moved_since(worktree, prof,
                                                                                                       last)
        recovered_host = False
        if (last or {}).get("routing_unavailable"):
            role = {"ready_for_review": "review", "design_not_approved": "design"}.get(status, "build")
            picked = routing.try_route(prof, role, worktree=worktree, supervised=True, work=routing.work_names(
                worktree, prof, stem, "design" if role == "design" else step.get("work_package")))
            recovered_host = bool((picked or {}).get("host"))
        if not (routine_steps.routine_start(last, stem,
                                            prof) or recovered_main
                                            or recovered_host) or (status == "design_not_approved" and not (
                recovered_host or routine_steps.upgrade_stopped(last) or (last or {}).get("continue_run")
                or (last or {}).get("whole_repository"))):
            continue
        if repeating(worktree, prof, stem, last, started) or network_wait(last):
            continue
        started[stem] = time.time()
        if start_run(worktree, prof, stem):
            out.append(stem)
        else:
            runtime.NO_WORKTREE.add(stem)
    return out


NETWORK_RETRY_S = 10 * 60  # a run that ended on a network failure is started again no sooner than this


def network_wait(last: dict | None) -> bool:
    """Whether the module's last run ended on a network failure too recently to try again: each try during an outage
    would end the same way within seconds."""
    if not routine_steps.network_failure(last):
        return False
    try:
        return time.time() - Path(last["result_file"]).stat().st_mtime < NETWORK_RETRY_S
    except (KeyError, TypeError, OSError):
        return False


def repeating(worktree: Path, prof: dict, stem: str, last: dict | None, started: dict) -> bool:
    """Whether the last two runs the supervisor started for `stem` ended the same way with nothing new between them:
    the same result, reason and next, and neither the module's branch nor the main branch moved. Starting a third
    would end the same way again, so it goes to the lead, who can read why. This counts rather than judging any one
    cause, so it catches loops nobody foresaw. An upgrade stop is not an ending of the run's own."""
    if not last or routine_steps.upgrade_stopped(last) or routine_steps.network_failure(last) or \
            not started.get(stem):
        return False  # the network coming back is something new that this can't see
    try:
        if Path(last["result_file"]).stat().st_mtime < started[stem]:
            return False  # the lead's run, or one still going, not the supervisor's last
        heads = [repository.git(worktree, "rev-parse", "--verify", "--quiet", ref).stdout.strip()
                 for ref in (f"refs/heads/{worktrees.build_branch(stem)}", repository.base_ref(prof))]
    except (KeyError, TypeError, OSError, SystemExit):
        return False
    how = f"{last.get('result')}" + (f", {last['reason']}" if last.get("reason") else "")
    seen = json.dumps([how, (last.get("next") or {}).get("command"), heads])
    ends = started.setdefault("#ends", {}).setdefault(stem, [])
    if not ends or ends[-1][0] != last["result_file"] + str(Path(last["result_file"]).stat().st_mtime):
        ends.append((last["result_file"] + str(Path(last["result_file"]).stat().st_mtime), seen))
        del ends[:-2]
    if len(ends) == 2 and ends[0][1] == ends[1][1] == seen:  # and nothing has moved since
        runtime.REPEATING_RUNS[stem] = how
        return True
    runtime.REPEATING_RUNS.pop(stem, None)
    return False


def fill_planners(worktree: Path, prof: dict, look: dict, started: dict) -> list[str]:
    """Starts a planner for a module whose planned work packages are all Done while its plan names more, which is
    work the script describes whole: the task is the next stretch the plan already names. One planner at a time,
    none while any planner runs, and none again for the same stretch, so a planner that didn't plan it goes to the
    lead rather than round again. A hold on the module stops it, as it stops a build, and so does a run that has
    the module."""
    if not prof.get("builders_set") or look.get("quiet") or inbox.maintenance_pending(worktree):
        return []
    if any(r.get("role") == "plan" for r in look["loops"]):
        return []
    tried = started.setdefault("#planned", {})
    busy = building_modules(look["loops"])
    for key, step in sorted(look["steps"].items()):
        stem = step.get("module") or key
        if step.get("status") != "waiting" or step.get("reason") != "for_planning":
            continue
        if stem.upper() in busy:  # the run that has the module would end the planner at once
            continue
        later = step.get("later") or [step.get("work_package")]
        if tried.get(stem) == later:
            continue
        if (routing.try_route(prof, "plan", worktree=worktree, supervised=True,
                              work=routing.work_names(worktree, prof, stem)) or {}).get("all_out"):
            continue  # it is planned once a host opens
        tried[stem] = later
        main = repository.main_checkout(worktree)
        argv = [sys.executable, str(config.LOOP), "plan", "--worktree", str(main),
                *commandline.module_args(stem), "--task", what_next.next_stretch_task(stem, later)]
        lead = helpers.read_json_file(repository.loop_dir(worktree) / LEAD_FILE) or {}
        routes = bool((prof.get("agents_table") or {}).get("allowed", {}).get("plan"))
        if not routes and not prof.get("default_host") and lead.get("host") in config.BUILT_IN_HOSTS:
            argv += ["--host", lead["host"]]
        supervisor_launch(argv, main, repository.loop_dir(worktree) / "supervisor" / f"{stem}-plan.log")
        return [stem]
    return []


def build_end(look: dict) -> tuple[str, list[str]] | None:
    """BUILD_FINISHED when every module is finished, and WAITING_FOR_USER when nothing is running and nothing can
    move without the user, so the supervisor wakes the lead once and stops rather than waking it at every check-in."""
    steps = look.get("steps") or {}
    live = [r for r in look["loops"] if r.get("role") in ("build", "review", "plan", "steps")]
    if not steps or live or look.get("ahead"):
        return None
    if all(s.get("status") == "finished" for s in steps.values()):
        return "BUILD_FINISHED", ["every module is finished"]
    blocked = [s for s in steps.values() if s.get("status") in ("blocked", "parked")]
    if blocked and all(s.get("status") in ("finished", "parked") or (s.get("status") == "blocked" and s.get("reason") in USER_BLOCKS
                                                                          and s.get("decides") != "lead")
                       or (s.get("status") == "waiting" and s.get("reason") == "on_dependency")
                       for s in steps.values()):
        names = ", ".join(f"{s['module']} {s.get('work_package') or ''} ({s.get('reason')})" for s in blocked)
        return "WAITING_FOR_USER", [f"nothing can move without the user: {names}"]
    return None


def wake_text(worktree: Path, word: str, fields: dict) -> str:
    woke = "; ".join(fields.get("woke_for") or [])
    rest = {k: v for k, v in fields.items() if k != "woke_for"}
    return (f"From orchestrate's supervisor for {titles.repository_name(worktree)}, not from the user: {word}. {woke}\n"
            f"Run `{commandline.loop_cmd('flow', '--worktree', repository.main_checkout(worktree))}` to see how "
            f"delivery stands before "
            "acting. The script pushed this to you, so you need no `watch` running to hear the next one." +
            (f"\n{json.dumps(rest)[:WAKE_TEXT_LIMIT]}" if rest else ""))


def deliver_wake(worktree: Path, prof: dict, word: str, fields: dict) -> dict:
    """Wakes the lead: numbers the wake in wake.json, where a running `watch` picks it up and ends; with none
    running, pushes it through the lead's host adapter. A wake that reaches nobody stays marked undelivered, and the
    lead's next command carries it."""
    folder = repository.loop_dir(worktree)
    rec = {"seq": int((helpers.read_json_file(folder / WAKE_FILE) or {}).get("seq") or 0) + 1, "at": helpers.now(),
           "result": word,
           "fields": fields, "delivered": False}
    if waiter_alive(folder):
        rec["via"] = "watch"
    else:
        lead = helpers.read_json_file(folder / LEAD_FILE) or {}
        setting = prof.get("lead_wake") or "auto"
        way, why = push_path(lead, setting)
        error = WAKE_ADAPTERS[way](lead, wake_text(worktree, word, fields), setting) if way else why
        rec.update(delivered=not error, via=way, **({"error": error} if error else {}))
    # Once published, a watch can mark this wake delivered. Publish only once so that mark cannot be overwritten.
    helpers.write_atomic(folder / WAKE_FILE, rec)
    info = helpers.read_json_file(folder / SUPERVISOR_FILE) or {}
    helpers.write_atomic(folder / SUPERVISOR_FILE, {**info, "last_wake": {k: rec.get(k) for k in (
        "seq", "at", "result", "delivered", "via", "error")}})
    return rec


def wait_for_wake(worktree: Path) -> tuple[str, dict] | None:
    """`watch` with a supervisor: registers as the waiter, so the supervisor wakes the lead through it rather than
    pushing, and returns the next wake. A wake that reached nobody before this watch started is returned at once.
    Returns None when the supervisor has gone and can't be started again, so `watch` reads the records itself."""
    folder = repository.loop_dir(worktree)
    helpers.write_atomic(folder / WAITER_FILE, {"pid": os.getpid(), "at": helpers.now()})
    try:
        last = helpers.read_json_file(folder / WAKE_FILE) or {}
        start = int(last.get("seq") or 0)
        if last.get("result") and last.get("delivered") is False:
            start -= 1
        while True:
            current = helpers.read_json_file(folder / WAKE_FILE) or {}
            if int(current.get("seq") or 0) > start and current.get("result") in WAKE_RESULTS:
                helpers.write_atomic(folder / WAKE_FILE, {**current, "delivered": True, "via": "watch"})
                return current["result"], current.get("fields") or {}
            if not supervisor_alive(folder) and not ensure_supervisor(worktree):
                return None
            time.sleep(watch.WATCH_POLL_S)
    finally:
        if (helpers.read_json_file(folder / WAITER_FILE) or {}).get("pid") == os.getpid():
            (folder / WAITER_FILE).unlink(missing_ok=True)


def supervise_tick(worktree: Path, prof: dict, look: dict, fresh: bool, started: dict):
    """The supervisor's part of each pass of `watch_wake`: stop when asked, and after each fresh look start what is
    routine and end the wait when the build is finished or waits on the user."""
    folder = repository.loop_dir(worktree)
    try:
        reason = (folder / SUPERVISOR_STOP).read_text().strip() or "user"
        if reason == "newer" and not result_files.newer_install():
            # an older copy's command asked, as copies before 2.12.3 do for any other version: this is the newest
            (folder / SUPERVISOR_STOP).unlink(missing_ok=True)
        else:
            return "STOP", {"reason": reason}
    except OSError:
        pass
    if runtime.STOP.is_set():
        return "STOP", {"reason": "signal"}
    if result_files.newer_install():
        return "STOP", {"reason": "newer"}
    if not fresh:
        return None
    if look.get("tip") and not look.get("steps") and not look.get("loops"):  # no module planned yet
        return "STOP", {"reason": "unplanned"}
    try:  # the lead saves the user's Builders line while the supervisor waits, and the build starts on it
        latest = settings.profile(worktree)
    except (Exception, SystemExit):
        latest = prof
    if latest != prof:
        prof.update(latest)  # the dict `watch_wake` looks with, so its next look counts the new slots
        return None
    if inbox.maintenance_pending(worktree):
        return None
    if begun := fill_builders(worktree, prof, look, started) + fill_planners(worktree, prof, look, started):
        info = helpers.read_json_file(folder / SUPERVISOR_FILE) or {}
        helpers.write_atomic(folder / SUPERVISOR_FILE, {**info,
                                                        "started_runs": (info.get("started_runs") or [])[-50:] + [
            {"module": m, "at": helpers.now()} for m in begun]})
        return None
    return build_end(look)


def supervise_loop(worktree: Path) -> str:
    """The supervisor's life: read the records, start the routine work, wake the lead, until it is told to stop or
    the build no longer needs it. Returns why it stopped."""
    folder = repository.loop_dir(worktree)
    started: dict = {}
    failures = 0
    while True:
        try:
            if settings.unplanned(worktree):
                return "unplanned"
            prof = settings.profile(worktree)
            word, fields = watch.watch_wake(worktree, prof, runs=True,
                                            tick=lambda look, fresh: supervise_tick(worktree, prof, look, fresh,
                                                                                    started))
            failures = 0
        except (Exception, SystemExit) as e:
            failures += 1
            print(f"{helpers.now()} supervisor: {type(e).__name__}: {e}", flush=True)
            if failures == 3:
                deliver_wake(worktree, {}, "SUPERVISOR_FAILED", {"woke_for": [
                    f"the supervisor couldn't read the records three times in a row: {type(e).__name__}: {e}. "
                    f"Its log is {folder / 'supervisor.log'}"]})
            if (folder / SUPERVISOR_STOP).exists() or runtime.STOP.is_set():
                return "user"
            time.sleep(SUPERVISOR_RETRY_S)
            continue
        if word == "STOP":
            return fields["reason"]
        deliver_wake(worktree, prof, word, fields)
        if word == "BUILD_FINISHED":
            return "finished"
        if word == "WAITING_FOR_USER":
            return "waiting_for_user"


def steers_work(args: argparse.Namespace) -> bool:
    """Which commands can register the caller to receive wakes."""
    command = args.command
    if command in ("settings", "profile", "builders"):
        return args.set is not None or getattr(args, "clear", False)
    if command == "supervise":
        return not (args.status or args.test_wake)
    if command == "thread":
        return args.action != "status"
    return command in LEAD_ACTIONS


def supervise_hook(command: str, worktree: Path, *, steer: bool = False) -> None:
    """Start the supervisor when needed. Only a lead's steering command registers a wake recipient."""
    if command == "migrate" or not config.SUPERVISOR_ON or runtime.STEPS_PARENT or os.environ.get(config.SUPERVISED_ENV) == "1" or \
            os.environ.get("CODEX_SANDBOX"):  # a sandboxed command's children stay in its sandbox
        return
    try:
        lead_cmd = not os.environ.get("ORCHESTRATE_ROLE")
        if lead_cmd and steer:
            note_lead(worktree)
        if command != "supervise":
            ensure_supervisor(worktree, restart=lead_cmd and steer and command in LEAD_RESTARTS)
        if lead_cmd and (steer or command in LEAD_QUERIES) and command not in ("watch", "supervise"):
            runtime.WAKE_CONTEXT.clear()
            runtime.WAKE_CONTEXT.update(worktree=worktree, setting=lead_wake_of(worktree))
    except Exception:
        pass
