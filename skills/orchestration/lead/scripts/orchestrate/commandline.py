"""Building the commands a `next` names, and the flags a command is given again."""
from __future__ import annotations

import argparse
import re
import shlex

from orchestrate import config
from orchestrate import runtime


def module_name_arg(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise argparse.ArgumentTypeError(f"{value!r} isn't a module name")
    return value


def module_args(module: str | None) -> list[str]:
    """The `--module` flag for a `plan` command limited to one module, which lets it run beside planners of other
    modules."""
    return ["--module", module] if module else []


def kind_args(kind: str | None) -> list[str]:
    """The `--kind` flag for a `plan` command, left out when the script can tell the kind from the project."""
    return ["--kind", kind] if kind else []


FAILOVER_WHY = "retry on an available host"
TURN_TIMEOUT_HOURS = 2.0  # the --turn-timeout-hours a command gets when the lead names none


def plan_flags(a: argparse.Namespace, on: str | None = None) -> list[str]:
    """The flags the lead gave this `plan`, other than its task and module, for a `next` that gives a planner the task
    again: its kind, host, model, effort, turn limit and `--one-step`. A lead runs `next` as it is printed, so a flag
    left out changes what runs: without `--one-step`, a first plan would carry on into design reviews before the user
    has seen it. A step of a longer `plan` gets `--one-step` from that command, not from the lead, so its `next`
    leaves it out, as the lead's own command did. `on` names another host for the turn, which drops the model, since
    one host's model doesn't run on another."""
    host = on or getattr(a, "host", None)
    out = [*kind_args(getattr(a, "kind", None)), *(["--host", host] if host else [])]
    if host and (why := (FAILOVER_WHY if on else getattr(a, "why", None))):
        out += ["--why", why]
    if getattr(a, "model", None) and not on:
        out += ["--model", a.model]
    if getattr(a, "effort", None):
        out += ["--effort", a.effort]
    if getattr(a, "label", None):
        out += ["--label", a.label]
    hours = getattr(a, "turn_timeout_hours", None)
    if hours is not None and hours != TURN_TIMEOUT_HOURS:
        out += ["--turn-timeout-hours", f"{hours:g}"]
    if getattr(a, "one_step", False) and not runtime.STEPS_PARENT:
        out.append("--one-step")
    return out


def loop_cmd(*args) -> str:
    """A command line for this loop, as a person or the lead would type it."""
    return shlex.join(["python3", str(config.LOOP), *[str(x) for x in args]])


def next_cmd(command: str | None, by: str, why: str, **more) -> dict:
    """The `next` field: the exact command to run, who runs it (the lead, for every command of this script), and why. A decision only the
    user may make carries `decides: human` and an `ask`; the lead still runs its command, once they've answered."""
    return {"command": command, "by": by, "why": why, **more}


def argv_flag(argv: list[str], name: str) -> str | None:
    """A flag's value in a command line the parser may have refused, as `--name value` or `--name=value`."""
    for i, word in enumerate(argv):
        if word == name and i + 1 < len(argv):
            return argv[i + 1]
        if word.startswith(name + "="):
            return word.split("=", 1)[1]
    return None


def argv_target(argv: list[str], worktree: str | None = None) -> dict:
    """The command, worktree, module and work package a command line names, read without the parser."""
    return {"command": argv[0] if argv and not argv[0].startswith("-") else None,
            "worktree": worktree or argv_flag(argv, "--worktree"),
            "module": argv_flag(argv, "--module"), "work_package": argv_flag(argv, "--work-package") or
            ("design" if argv[:1] == ["review"] and ("--design" in argv or argv_flag(argv, "--kind") == "design")
             else None)}
