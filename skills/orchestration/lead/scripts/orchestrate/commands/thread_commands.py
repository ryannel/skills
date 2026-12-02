"""The `thread` command, which shows or steers a session."""
from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

from orchestrate import commandline
from orchestrate import repository
from orchestrate.hosts import codex_desktop
from orchestrate.hosts import visible
from orchestrate import prompts
from orchestrate.results import emit


def script_thread(worktree: Path, module: str | None, thread: str | None) -> dict:
    """The Codex thread `thread` names, or the one the latest run of `module` used, as {thread, title, role, module,
    path}. Refused for a thread this repository's runs didn't start, so the user's own threads are never touched."""
    ledger = repository.loop_dir(worktree) / "threads.jsonl"
    rows = {}
    try:
        for line in ledger.read_text().splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("thread"):
                rows[row["thread"]] = row
    except OSError:
        pass
    found = {}
    if module:
        common = Path(repository.git_common_dir(worktree))
        states = []
        for path in [*common.glob("orchestrate/*.json"), *common.glob("worktrees/*/orchestrate/*.json")]:
            if path.stem.upper() != module.upper():
                continue
            try:
                state = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            if isinstance(state, dict) and state.get("thread") and (not thread or state["thread"] == thread):
                states.append((path.stat().st_mtime, state))
        if not states:
            raise SystemExit(f"error: no run of {module.upper()} in this repository has a session to act on")
        state = max(states, key=lambda s: s[0])[1]
        if state.get("host", "codex") != "codex":
            raise SystemExit(f"error: {module.upper()}'s latest run is on {state.get('host')}, not Codex; `pause "
                             f"--module {module.upper()}` stops it")
        found = {"thread": state["thread"], "module": state.get("module") or module.upper(), "path": state.get("path")}
        thread = state["thread"]
    if thread not in rows:
        raise SystemExit(f"error: {thread} isn't a thread a run in this repository started (it isn't in {ledger}), "
                         "so the script leaves it alone")
    return {"thread": thread, "title": rows[thread].get("title"), "role": rows[thread].get("role"), **found}


def cmd_thread(a: argparse.Namespace) -> None:
    """Stops, pauses, resumes, clears or reports a Codex thread a run started in the Codex app."""
    worktree = Path(a.worktree).resolve()
    if not a.module and not a.thread:
        raise SystemExit("error: name the thread with --module (its latest run's thread) or --thread")
    info = script_thread(worktree, a.module, a.thread)
    t, title = info["thread"], info.get("title")
    fields = {k: v for k, v in info.items() if v and k != "path"}
    named = ["--module", a.module] if a.module else ["--thread", t]
    again = commandline.loop_cmd("thread", a.action, *named, "--worktree", str(worktree),
                                 *(["--message", a.message] if a.message else []))
    status = commandline.loop_cmd("thread", "status", *named, "--worktree", str(worktree))
    if info.get("path") == "headless":
        emit.emit("NOT_DONE", **fields, reason="this run's session is a headless `codex exec`, which the app doesn't "
                  "run; `pause` stops it", next=commandline.next_cmd(commandline.loop_cmd("pause", "--module",
                                                                                          info["module"], "--worktree",
                                                              str(worktree)), "lead", "pause stops a headless run"))
    srv, why = codex_desktop.codex_control(t)
    if srv:
        srv.close()
    control = "the shared app-server runs this thread" if srv else why
    if a.action == "status":
        emit.emit("THREAD", **fields, goal=codex_desktop.goal_status(t) or "none",
                  turn_running=codex_desktop.codex_running_turn(t),
                  queued=codex_desktop.codex_queued(t), app_running=codex_desktop.codex_app_running(), control=control,
                  can_stop=bool(srv))
    if a.action == "stop":
        if codex_desktop.codex_interrupt(t):
            emit.emit("STOPPED", **fields, goal=codex_desktop.goal_status(t) or "none",
                      note="the turn stopped and the goal is paused, "
                      "as the app's Stop button leaves them; `thread resume` or `run` starts it again")
        stop_why = codex_desktop.CODEX_WHY.get(t) or why
        if codex_desktop.goal_status(t) == "active":
            codex_desktop.codex_goal_activate(t, "paused")
        paused = codex_desktop.goal_status(t) == "paused"
        emit.emit("NOT_DONE", **fields, reason=f"the script couldn't stop the turn: {stop_why}",
                  goal=codex_desktop.goal_status(t) or "none", turn_running=codex_desktop.codex_running_turn(t),
                  note=("the goal is paused, so the app starts no goal turn after this one ends" if paused else
                        "the turn runs on until it ends"),
                  next=commandline.next_cmd(status, "lead",
                                            "only the user can stop this turn, in the app; once they say it has "
                                            "stopped, check the thread", decides="human", ask=emit.codex_stop_ask(t,
                                                                                                                  title)))
    if a.action == "pause":
        if codex_desktop.codex_goal_activate(t, "paused"):
            running = codex_desktop.codex_running_turn(t)
            emit.emit("GOAL_PAUSED", **fields, goal=codex_desktop.goal_status(t) or "none", turn_running=running,
                      note="the app starts no more goal turns; " + (
                     "the turn running now goes on until it ends, and `thread stop` ends it now" if running else
                     "no turn is running") + "; `thread resume` or `run` starts the goal again")
    if a.action == "resume":
        if codex_desktop.goal_status(t) is None:
            emit.emit("NOTHING", **fields, goal="none",
                      reason="the thread has no goal to resume: its goal was completed "
                      "or cleared, and a new one comes only from the agent's create_goal tool",
                      **({"next": commandline.next_cmd(
                     commandline.loop_cmd("run", "--module", info["module"], "--worktree", str(worktree)), "lead",
                     "a run gives the builder a new goal")} if info.get("module") else {}))
        if codex_desktop.codex_goal_activate(t, "active"):
            try:
                # a goal set active on the server that holds the thread starts its next turn there at once
                if a.message or not (srv or codex_desktop.codex_queued(t)):
                    codex_desktop.codex_queue(t, a.message or prompts.CONTINUE_GOAL)
                woken = bool(srv) or visible.open_link(f"codex://threads/wake/{t}")
            except (OSError, RuntimeError, subprocess.SubprocessError) as e:
                codex_desktop.CODEX_WHY[t] = f"the goal is active again, but its next turn couldn't be queued: {e}"
            else:
                emit.emit("GOAL_RESUMED", **fields, goal=codex_desktop.goal_status(t) or "none", woken=woken,
                          note="the app runs the goal again, unwatched by the script; `run` resumes it with the script "
                          "watching each turn and checking the work")
    if a.action == "unqueue":
        removed, problem = codex_desktop.codex_clear_queue(t)
        if removed is not None:
            emit.emit("UNQUEUED", **fields, removed=removed, queued=codex_desktop.codex_queued(t))
        codex_desktop.CODEX_WHY[t] = f"its queued messages couldn't be removed: {problem}"
    emit.emit("NOT_DONE", **fields,
              reason=f"the script couldn't {a.action} the thread: {codex_desktop.CODEX_WHY.get(t)}",
              goal=codex_desktop.goal_status(t) or "none", next=commandline.next_cmd(again, "lead",
                                                                                     "run it again once; if it fails "
                                                                                     "the same way, "
                                                     "ask the user to do it in the Codex app", decides="human",
                                                     ask=f"The script couldn't {a.action} Codex thread "
                                                         f"{title or t}. Could you open it in the Codex app "
                                                         f"(codex://threads/{t}) and do it there?"))
