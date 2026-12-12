"""The machine: its load, memory and disk, and the processes using them."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from collections import deque
from pathlib import Path
from statistics import median

from orchestrate import config
from orchestrate import helpers
from orchestrate import repository
from orchestrate import item_checks
from orchestrate import main_branch_checks
from orchestrate import delivery_flow


def boot_time() -> float | None:
    """When the machine last started, as a Unix time, or None where it can't be read."""
    try:
        if sys.platform == "darwin":
            out = subprocess.run(["sysctl", "-n", "kern.boottime"], capture_output=True, text=True, timeout=5).stdout
            found = re.search(r"sec = (\d+)", out)
            return float(found.group(1)) if found else None
        for line in Path("/proc/stat").read_text().splitlines():
            if line.startswith("btime "):
                return float(line.split()[1])
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None


DISK_TREND_S = 6 * 3600.0
DISK_SAMPLE_S = 5 * 60.0
DISK_MIN_TREND_S = 15 * 60.0


DISK_BUILD_FLOOR_BYTES = 16 * 1024 ** 3
DISK_RECOVERY_BYTES = 20 * 1024 ** 3


def disk_reading(free: int | None, stamp: float, since: dict) -> dict:
    reading = {"free_gb": round(free / 1e9, 1) if free is not None else None,
               "low": free is not None and free < DISK_BUILD_FLOOR_BYTES,
               "recoverable": free is not None and free >= DISK_RECOVERY_BYTES}
    if free is None:
        return reading
    samples = [s for s in since.get("disk_samples", []) if stamp - DISK_TREND_S <= s[0] <= stamp]
    if not samples or stamp - samples[-1][0] >= DISK_SAMPLE_S:
        samples.append([stamp, free])
    since["disk_samples"] = samples
    elapsed = stamp - samples[0][0]
    change = samples[0][1] - free
    if elapsed >= DISK_MIN_TREND_S and change > 0:
        rate = change * 3600 / elapsed
        reading.update(hours_left=round(free / rate, 1), falling_gb_per_hour=round(rate / 1e9, 2))
    return reading


def machine_command(*argv: str) -> str | None:
    """A short, optional machine reading. An unavailable reading does not cost the overview. The timeout is
    generous because the reading matters most when the machine is busiest, and `ps` slows down then."""
    try:
        r = subprocess.run(argv, capture_output=True, text=True, errors="replace", timeout=2)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout if r.returncode == 0 else None


def memory_pressure() -> str | None:
    """The Darwin sysctl reports the pressure notification flags as its level."""
    if sys.platform != "darwin":
        return None
    level = machine_command("sysctl", "-n", "kern.memorystatus_vm_pressure_level")
    return {"1": "normal", "2": "warning", "4": "critical"}.get((level or "").strip())


def cpu_processes() -> list[tuple[int, int, float, str]] | None:
    """One process table with each process's PID, parent PID, CPU percentage and executable."""
    listing = machine_command("ps", "-ww", "-axo", "pid=,ppid=,pcpu=,comm=")
    if listing is None:
        return None
    rows = []
    for line in listing.splitlines():
        try:
            pid, parent, cpu, command = line.split(maxsplit=3)
            rows.append((int(pid), int(parent), float(cpu), command))
        except ValueError:
            continue
    return rows


def cpu_by_app(processes: list[tuple[int, int, float, str]], roots: set[int]) -> list[dict]:
    """The largest groups by CPU percentage, with how much of each is in known run trees."""
    children = {}
    for pid, parent, _, _ in processes:
        children.setdefault(parent, []).append(pid)
    owned = set(roots)
    pending = list(owned)
    while pending:
        for child in children.get(pending.pop(), ()):
            if child not in owned:
                owned.add(child)
                pending.append(child)
    apps = {}
    for pid, _, cpu, command in processes:
        # Use the outer bundle so an app's helper bundles count toward the same app.
        bundle = re.search(r"(?:^|/)([^/]+)\.app/", command)
        app = bundle[1] if bundle else os.path.basename(command)
        group = apps.setdefault(app, {"app": app, "cpu_pct": 0.0, "orchestrate_cpu_pct": 0.0})
        group["cpu_pct"] += cpu
        if pid in owned:
            group["orchestrate_cpu_pct"] += cpu
    top = sorted(apps.values(), key=lambda group: (-group["cpu_pct"], group["app"]))[:5]
    return [{"app": g["app"], "cpu_pct": round(g["cpu_pct"], 1),
             "orchestrate_cpu_pct": round(g["orchestrate_cpu_pct"], 1)} for g in top if g["cpu_pct"] > 0]


def check_health(folder: Path, main_checks: dict) -> dict:
    """The latest completed attempt and its usual duration for each check, without reading the logs."""
    latest, passing = {}, {}

    def record(key, run):
        seconds, code = run.get("seconds"), run.get("exit")
        if not isinstance(seconds, (int, float)) or not isinstance(code, int):
            return
        history = passing.setdefault(key, deque(maxlen=delivery_flow.CHECK_BASELINE_RUNS))
        usual = median(history) if history else None
        slow = usual is not None and seconds >= max(usual * 1.5, usual + 1)
        latest[key] = {"seconds": seconds, "usual_seconds": round(usual, 2) if usual is not None else None,
                       "exit": code, "timed_out": code == 124, "slow": slow,
                       "started_s": run.get("started_s"), "at": helpers.iso(run.get("started_s"))}
        if slow or code != 0:
            latest[key].update({k: run[k] for k in ("stdout", "stderr") if run.get(k)})
        if code == 0:
            history.append(seconds)

    try:
        with (folder / item_checks.CHECK_RUNS_FILE).open() as ledger:
            for line in ledger:
                try:
                    run = json.loads(line)
                except ValueError:
                    continue
                if isinstance(run, dict) and isinstance(run.get("command"), str):
                    record(run["command"], run)
    except OSError:
        pass
    checks = dict(latest)
    latest.clear()
    passing.clear()
    for name, spec in main_checks.items():
        for row in main_branch_checks.main_check_runs(folder / config.MAIN_CHECKS_DIR / name, unjudged=True):
            if row.get("command") == spec["command"]:
                for attempt in row.get("attempts") or []:
                    record(name, {**attempt, "started_s": attempt.get("started_s") or row.get("started_s")
                                  or row.get("finished_s")})
    return {"commands": checks,
            "main_branch": {name: {"command": spec["command"], **latest.get(name, {})}
                            for name, spec in main_checks.items()}}


def compact_check_health(health: dict, since: float, limit: int = 10) -> dict:
    """Current check detail, bounded independently of the size of the historical command ledger."""
    commands = health["commands"]
    recent = {k: v for k, v in commands.items() if isinstance(v.get("started_s"), (int, float))
              and v["started_s"] >= since}
    ordered = sorted(recent, key=lambda k: (not (recent[k]["exit"] or recent[k]["slow"]),
                                            -recent[k]["started_s"], k))
    selected = ordered[:limit]
    return {**health, "commands": {k: recent[k] for k in selected},
            "command_summary": {"since": helpers.iso(since), "known": len(commands), "recent": len(recent),
                                "shown": len(selected), "omitted_recent": len(recent) - len(selected),
                                "historical_or_undated": len(commands) - len(recent),
                                "historical_nonpassing": sum(v["exit"] != 0 for k, v in commands.items()
                                                             if k not in recent)}}


def machine_summary(worktree: Path, prof: dict, look: dict, *, hours: float = 24,
                    check_details: bool = False) -> dict:
    out = {}
    try:
        one, _, fifteen = os.getloadavg()
        out["load"] = {"1m": round(one, 2), "15m": round(fifteen, 2)}
    except (AttributeError, OSError):
        pass
    if cores := os.cpu_count():
        out["cores"] = cores
    if pressure := memory_pressure():
        out["memory_pressure"] = pressure
    if (processes := cpu_processes()) is not None:
        out["cpu_by_app"] = cpu_by_app(processes, {r["pid"] for r in look["loops"]})
    health = check_health(repository.loop_dir(worktree), prof.get("main_checks") or {})
    out["checks"] = health if check_details else compact_check_health(
        health, look.get("stamp", time.time()) - hours * 3600)
    return out
