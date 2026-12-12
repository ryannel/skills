"""Printing a command's result line, with the warnings and the wake the lead needs."""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

from orchestrate import config
from orchestrate import helpers
from orchestrate import runtime
from orchestrate import commandline
from orchestrate import repository
from orchestrate import registry
from orchestrate import inbox
from orchestrate.hosts import codex_desktop
from orchestrate.hosts import quotas
from orchestrate.results import result_files
from orchestrate import supervisor


def stop_with(result: str, message: str, argv: list[str], code: int, worktree: str | None = None,
              **fields) -> None:
    """The result line for a command that stopped before it could do what it was asked: ERROR for a command line
    the parser refused or a check that failed, SCRIPT_FAILED for a fault in the script. It goes on stdout as the last
    line, and into every result file the command marked (or the one its flags name), and the exit status is `code`,
    so neither a lead reading the file nor one checking the status takes an old result for this one."""
    target = commandline.argv_target(argv, worktree)
    message = re.sub(r"^error:\s*", "", message.strip())
    fields = result_files.fit_nexts(fields)
    line = {"result": result, **{k: target[k] for k in ("module", "work_package") if target[k]},
            "error": message, **fields, "version": config.VERSION}
    paths = list(runtime.MARKED) or (result_files.results_to_mark(target) if target["command"] in result_files.MARKED_COMMANDS and
                                     target["worktree"] else [])
    if paths:
        line["result_file"] = str(paths[0])
    text = json.dumps(line)
    for path in paths:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text + "\n")
        except OSError:
            pass
    runtime.MARKED.clear()
    print(f"error: {message}", file=sys.stderr)
    print(text)
    sys.exit(code)


def emit(result: str, **fields) -> None:
    """Prints the one-line result and exits. The Codex quota block goes only on results of a process that launched,
    or ran a turn, on Codex, since it says nothing about another host's limits. The line is also written to
    <git common dir>/orchestrate/results/<MODULE>-<work package>-<command>.json."""
    warnings = list(runtime.WARNINGS)
    if newer := result_files.newer_install():
        warnings.append(f"this is orchestrate {config.VERSION}, and a newer copy is installed at {newer}; run the next "
                        "command from that copy, and read the lead skill again, because its commands may have "
                        "changed")
    if runtime.WAKE_CONTEXT and "wake" not in fields:
        more_wake, loud = wake_fields()
        fields.update(more_wake)
        warnings += [loud] if loud else []
    extra = {"warnings": warnings} if warnings else {}
    if result == "PAUSED" and runtime.SESSION_PATH.get("turn_not_stopped") and not (fields.get("next")
                                                                                    or {}).get("decides"):
        # the Codex app wouldn't take the stop, so only the user can end the turn, in the app
        t = fields.get("thread") or fields.get("session")
        where = runtime.QUOTA_WORKTREE[0] if runtime.QUOTA_WORKTREE else Path(".").resolve()
        fields["next"] = commandline.next_cmd(
            commandline.loop_cmd("thread", "status", "--thread", t, "--worktree",
                                 where) if t else commandline.loop_cmd("runs"), "lead",
            "the paused run's turn may still be running in the Codex app; once the user says it has stopped, check "
            "the thread", decides="human", ask=codex_stop_ask(t, None) if t else
            "The script couldn't stop a Codex turn. Could you click Stop on the running thread in the Codex app?")
    fields = result_files.fit_nexts(fields)
    more = result_files.fit_nexts({k: v for k, v in runtime.EMIT_EXTRA.items() if k not in fields})
    codex = "codex" in runtime.HOSTS_USED or "codex" in runtime.LAUNCH_HOSTS
    worktree = runtime.QUOTA_WORKTREE[0] if runtime.QUOTA_WORKTREE else None
    if result == "PAUSED" and worktree and runtime.LIVE and (
            mark := registry.pause_mark(repository.loop_dir(worktree), runtime.LIVE)):
        fields["paused_on_request"] = True
        if mark.get("whole_repository"):
            fields["whole_repository"] = True
    changed = result_files.version_change(worktree) if worktree else None
    line = {"result": result, **fields, **more, **runtime.SESSION_PATH, **extra, "version": config.VERSION,
            "at": helpers.now(),
            **({"changed": changed} if changed else {}),
            **({"quota": quotas.quota_now()} if codex else {})}
    path = result_files.result_file(worktree, fields) if worktree else None
    if path and runtime.STEPS_PARENT and not result_files.own_step_file(path):
        path = None  # the command running the steps writes this file, with its last result
    if path:
        line["result_file"] = str(path)
    text = json.dumps(line)
    if path:
        try:
            # The file also names the process, so a wake about a run that ended can say what it ended with.
            path.write_text(json.dumps({**line, "pid": os.getpid()}) + "\n")
        except OSError:
            pass
        if not runtime.STEPS_PARENT:
            result_files.note_result(path.parent.parent, line)
    elif worktree and not runtime.STEPS_PARENT and (line.get("host_pin") or any(
            step.get("host_pin") for step in line.get("steps_run") or [])):
        result_files.note_result(repository.loop_dir(worktree), line)
    if runtime.STEPS_RUN:  # a command that ran several steps: every file it marked RUNNING gets its last result
        for marked in list(runtime.MARKED):
            text_for = result_files.steps_result_for(marked, line, path)
            if text_for is None:
                continue  # another work package's file: `unmark` below puts back what it held
            try:  # with the process too, as above, or a wake about this run would say it wrote no result
                marked.write_text(json.dumps({**json.loads(text_for), "pid": os.getpid()}) + "\n")
            except OSError:
                pass
            runtime.MARKED.pop(marked, None)
    result_files.unmark(path)
    print(text)
    sys.exit(1 if result in ("SCRIPT_FAILED", "ERROR") else 0)


def finish(state_path: Path, state: dict, result: str, **extra) -> None:
    if worktree := runtime.LIVE.get("worktree"):
        tree = Path(worktree)
        key, mid = state["module"].upper(), state["work_package"]
        with inbox.build_message_lock(tree, key):
            registry.loop_note(accepting_messages=False)
            if pending := inbox.build_messages(tree, key, mid):
                extra["pending_messages"] = [str(path) for path, _ in pending]
    if state.get("host") == "codex" and state.get("thread"):
        # read now, so the result doesn't carry an old one
        state["goal"] = codex_desktop.goal_status(state["thread"]) or "none"
    state.update(result=result, finished=time.time(), **extra)
    state_path.write_text(json.dumps(state, indent=2))
    noted = {k: state[k] for k in ("goal", "constraints_missing", "usage", "fresh_because", "stopped_turn")
             if state.get(k)}
    emit(result, module=state["module"], work_package=state["work_package"], thread=state.get("thread"), **noted, **extra)


def codex_stop_ask(thread: str, title: str | None) -> str:
    """The user's part when the script can't stop a turn the Codex app runs: what to open and what to click."""
    name = f'"{title}"' if title else thread
    return (f"The script can't stop the turn of Codex thread {name}, because this version of the Codex app lets only "
            f"the app itself stop a turn it runs. Could you open that thread in the Codex app (the link "
            f"codex://threads/{thread} opens it) and click the Stop button in its message box, then tell me when the "
            "turn has stopped?")


def wake_fields() -> tuple[dict, str | None]:
    """({"wake": ...} or {}, a warning or None) for the result of a lead's command: when nothing can wake the lead
    without its help, the `watch` to start in the background; and a wake that reached nobody."""
    try:
        worktree = runtime.WAKE_CONTEXT["worktree"]
        folder = repository.loop_dir(worktree)
        watching = supervisor.waiter_alive(folder)
        wake, missed = helpers.read_json_file(folder / supervisor.WAKE_FILE) or {}, {}
        if wake.get("result") and wake.get("delivered") is False and not watching:
            missed = {"missed": {"result": wake["result"], "at": wake.get("at"),
                                 "woke_for": (wake.get("fields") or {}).get("woke_for")}}
        watch = result_files.fit_command(commandline.loop_cmd("watch", "--worktree", str(worktree)))
        stopped = ((helpers.read_json_file(folder / supervisor.SUPERVISOR_FILE) or {}).get("stopped")
                   or {}).get("reason")
        if not supervisor.supervisor_alive(folder) and stopped in (*supervisor.SETTLED_STOPS, "user"):
            return ({"wake": {**missed, "command": watch, "why": "a wake reached nobody; `watch` prints it"}}
                    if missed else {}), None
        way, why = supervisor.push_path(helpers.read_json_file(folder / supervisor.LEAD_FILE) or {},
                                        runtime.WAKE_CONTEXT["setting"])
        if not supervisor.supervisor_alive(folder):
            why = "the supervisor isn't running and didn't start; its log is " + str(folder / "supervisor.log")
        elif way or watching:
            return ({"wake": {**missed, "command": watch, "why": "a wake reached nobody; `watch` prints it"}}
                    if missed else {}), None
        return {"wake": {**missed, "command": watch, "run_in_background": True,
                         "why": f"nothing can wake you: {why}. Start this command in the background now, and "
                                "again whenever it ends, so the supervisor can wake you"}}, \
            f"nothing can wake you when a run stops or something goes wrong: {why}. Start `{watch}` in the " \
            "background now"
    except Exception:
        return {}, None
