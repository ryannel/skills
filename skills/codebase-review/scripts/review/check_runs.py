"""How the project's checks have been going: how long each takes, and how often it fails.

The repository says which checks there are and not how they behave. That is in the records of past runs: the one that
orchestrate keeps beside the git history, and GitHub Actions."""

from __future__ import annotations

import collections
import datetime
import json
import re
import shutil
import statistics
import subprocess
import time
from pathlib import Path
from typing import NamedTuple

from .repo import Repo
from .step import Found, NotMeasured, Options

DAYS, RECENT = 30, 7
SHOWN = 25
CI_RUNS = 1000              # the most that are asked for
TIMED_OUT, STOPPED = {124}, {-2, -9, -15, 130, 137, 143}      # exit codes: `timeout`'s own, and the signals that end a run
CI_ENDED = {"success": "passed", "failure": "failed", "startup_failure": "failed", "timed_out": "timed out"}

SHELL = re.compile(r"^\s*(?:\w+=\S*\s+)*(?:/bin/)?(?:ba|z)?sh -\w*c (['\"])(.*)\1\s*$", re.S)
QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"")
BETWEEN = re.compile(r"&&|\|\||[;|()\n]")
SETTING = re.compile(r"^\w+=\S*$")
SUBCOMMAND = re.compile(r"^[a-z][\w:-]*$")
RUNS_ANOTHER = (["uv", "run"], ["rustup", "run", "stable"], ["rustup", "run", "nightly"], ["npx"], ["uvx"], ["env"], ["time"],
                ["exec"], ["command"], ["caffeinate"])
INTERPRETERS = {"python", "python3", "node", "bash", "sh", "zsh", "bun", "deno", "ruby"}
PREPARES = {"cd", "test", "[", "[[", "echo", "true", "false", "set", "export", "git", "rg", "grep", "ls", "cat", "mkdir", "rm",
            "cp", "mv", "source", ".", "!", "Q", "{", "}", "if", "then", "else", "fi", "exit", "sleep", "touch", "printf"}


class Run(NamedTuple):
    check: str
    started: float
    seconds: float          # spent running
    waited: float           # spent waiting for its turn before that
    ended: str              # passed, failed, timed out or stopped
    attempt: int = 1


def measure(repo: Repo, options: Options) -> Found:
    found = Found()
    records = []
    for read in (_orchestrate, _github):
        try:
            records.append(read(repo, options))
        except NotMeasured as e:
            found.missing.append(str(e))
    if records:
        found.facts = {"days": DAYS, "records": records}
    return found


def _orchestrate(repo: Repo, options: Options) -> dict:
    ledger = repo.root / repo.git("rev-parse", "--git-common-dir").strip() / "orchestrate" / "check-runs.jsonl"
    if not ledger.is_file():
        raise NotMeasured("past runs of the checks on this machine: orchestrate keeps a record of them, and there is none here")
    runs = []
    with ledger.open(errors="replace") as lines:
        for line in lines:
            try:
                row = json.loads(line)
                code, whole = row["exit"], float(row["seconds"])
                running = float(row.get("execution_seconds") or whole)
                ended = ("passed" if code == 0 else "timed out" if code in TIMED_OUT else
                         "stopped" if code in STOPPED else "failed")
                runs.append(Run(name(row["command"]), float(row["started_s"]), running, max(0.0, whole - running), ended))
            except (ValueError, KeyError, TypeError):
                continue
    return _summed("orchestrate's record, orchestrate/check-runs.jsonl in the git folder", runs, time.time(),
                   "Every run that agents and orchestrate started through it, on work in progress as well as on finished work. A "
                   "check that had already passed on the same files isn't run again, so it isn't here.")


def _github(repo: Repo, options: Options) -> dict:
    if not any(p.startswith(".github/workflows/") for p in repo.files):
        raise NotMeasured("past runs in CI: the repository has no GitHub Actions workflows, and no other CI is read")
    if not options.network:
        raise NotMeasured("past runs in CI: they are on GitHub, and the scan was told to look nothing up")
    gh = shutil.which("gh")
    if not gh:
        raise NotMeasured("past runs in CI: they are read with gh, which isn't installed")
    fields = "workflowName,conclusion,status,startedAt,updatedAt,attempt"
    try:
        p = subprocess.run([gh, "run", "list", "--limit", str(CI_RUNS), "--json", fields], cwd=repo.root, capture_output=True,
                           text=True, errors="replace", timeout=90)
        rows = json.loads(p.stdout) if p.returncode == 0 else None
    except (subprocess.TimeoutExpired, ValueError):
        rows = None
    if rows is None:
        raise NotMeasured("past runs in CI: gh couldn't read them, and `gh run list` in the repository says why")
    runs = []
    for row in rows:
        if row["status"] == "completed":
            started, ended = _time(row["startedAt"]), _time(row["updatedAt"])
            runs.append(Run(row["workflowName"], started, max(0.0, ended - started), 0.0,
                            CI_ENDED.get(row["conclusion"], "stopped"), row.get("attempt") or 1))
    facts = _summed("GitHub Actions, through gh", runs, time.time(),
                    "Whole workflow runs, from the start of the last attempt until it ended.")
    again = [r for r in runs if r.attempt > 1 and r.ended == "passed" and r.started >= time.time() - DAYS * 86400]
    return {**facts, "passed_when_run_again_unchanged": len(again)}


def _time(text: str) -> float:
    return datetime.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def _summed(source: str, every: list[Run], now: float, counted: str) -> dict:
    runs = [r for r in every if r.started >= now - DAYS * 86400]
    if not runs:
        last = f"; the last was on {_day(max(r.started for r in every))}" if every else ""
        raise NotMeasured(f"{source}: no runs in the last {DAYS} days{last}")
    by_check = collections.defaultdict(list)
    for r in runs:
        by_check[r.check].append(r)
    checks = [{"check": check, **_figures(group, now), "latest": _latest(group)} for check, group in by_check.items()]
    return {"source": source, "counted": counted + " Failed means it ran and reported a problem, which is a check's job; a "
            "run somebody stopped counts as neither passed nor failed.",
            "from": _day(min(r.started for r in runs)), "to": _day(max(r.started for r in runs)), **_figures(runs, now),
            "different_checks": len(checks), "checks": sorted(checks, key=lambda c: -c["hours"])[:SHOWN]}


def _figures(runs: list[Run], now: float) -> dict:
    recent = [r for r in runs if r.started >= now - RECENT * 86400]
    return {"runs": len(runs), "hours": _hours(r.seconds for r in runs), "hours_waiting": _hours(r.waited for r in runs),
            "hours_in_failed_runs": _hours(r.seconds for r in runs if r.ended in ("failed", "timed out")), **_rates(runs),
            f"last_{RECENT}_days": {"runs": len(recent), **_rates(recent)} if recent else None}


def _rates(runs: list[Run]) -> dict:
    ended = [r for r in runs if r.ended != "stopped"]
    seconds = sorted(r.seconds for r in ended)
    if not ended:
        return {"median_seconds": None, "one_in_ten_over_seconds": None, "failed_percent": None, "timed_out": 0}
    return {"median_seconds": round(statistics.median(seconds), 1),
            "one_in_ten_over_seconds": round(seconds[int(len(seconds) * 0.9)], 1),
            "failed_percent": round(100 * sum(r.ended != "passed" for r in ended) / len(ended)),
            "timed_out": sum(r.ended == "timed out" for r in ended)}


def _latest(runs: list[Run]) -> dict | None:
    """How the newest run ended, and how many in a row ended that way."""
    newest = [r.ended == "passed" for r in sorted(runs, key=lambda r: -r.started) if r.ended != "stopped"]
    if not newest:
        return None
    in_a_row = next((i for i, passed in enumerate(newest) if passed != newest[0]), len(newest))
    return {"ended": "passed" if newest[0] else "failed", "in_a_row": in_a_row}


def _hours(seconds) -> float:
    return round(sum(seconds) / 3600, 2)


def _day(stamp: float) -> str:
    return datetime.datetime.fromtimestamp(stamp).date().isoformat()


def name(command: str) -> str:
    """A command without its options, so that runs of the same check count together:
    `CI=1 cargo nextest run -p app -E 'test(x)'` is "cargo nextest"."""
    if inside := SHELL.match(command):
        return name(inside[2])
    programs = []
    for simple in BETWEEN.split(QUOTED.sub("Q", command)):
        words = [w for w in simple.split() if not SETTING.match(w)]
        while wrapper := next((w for w in RUNS_ANOTHER if words[:len(w)] == w), None):
            words = words[len(wrapper):]
        if words and (program := words[0].rsplit("/", 1)[-1]) not in PREPARES:
            programs.append(_with_subcommand(program, words[1:]))
    different = list(dict.fromkeys(programs))
    return " + ".join(different[:3]) + (" + more" if len(different) > 3 else "") or command.strip()[:40]


def _with_subcommand(program: str, words: list[str]) -> str:
    if program in INTERPRETERS:
        if "-m" in words[:-1]:
            return words[words.index("-m") + 1]
        if "-c" in words or "-e" in words:
            return f"{program} -c"
        script = next((w for w in words if not w.startswith("-")), "")
        return Path(script).name if script and script != "Q" else program
    words = [w for w in words if not w.startswith(("-", "+"))]
    kept = words[:2] if words[:1] == ["run"] else words[:1]
    return " ".join([program, *(w for w in kept if SUBCOMMAND.match(w))])
