"""Run every step of the scan and write what they found."""

from __future__ import annotations

import concurrent.futures
import datetime
import json
import os
import time
import traceback
from pathlib import Path

from . import (agent_setup, check_runs, checks, code, docs, health, libraries, names, navigation, parts, picture, sessions,
               shape, summary, test_code, working_files)
from .repo import Fail, Repo
from .step import Found, NotMeasured, Options

STEPS = {
    "code": code.measure, "copies": code.copies, "structure": parts.measure, "shape": shape.measure, "names": names.measure,
    "tests": test_code.measure, "checks": checks.measure, "check_runs": check_runs.measure, "docs": docs.measure,
    "agent_setup": agent_setup.measure, "sessions": sessions.measure, "working_files": working_files.measure, "libraries": libraries.measure, "navigation": navigation.measure,
    "health": health.measure,       # puts together what the others measured, so it runs after them
}
AT_ONCE = 4         # most of the work is in other programs, and the machine has other things to do
NICENESS = 10


def _run(step, *args) -> tuple[Found, float]:
    started = time.monotonic()
    try:
        found = step(*args)
    except NotMeasured as e:
        found = Found(missing=[str(e)])
    except Fail as e:
        found = Found(missing=[f"it failed: {e}"])
    except Exception:           # one broken step must not lose the other ten, and the report says it broke
        found = Found(missing=[f"it broke, which is a fault in the scan: {traceback.format_exc(limit=-2).strip()}"])
    return found, round(time.monotonic() - started, 1)


def scan(repo: Repo, options: Options, out: Path, steps: list[str]) -> dict:
    """Write measurements.json, leads.json, broken-rules.json, summary.md and picture.html into `out`, and say what
    they hold."""
    # Keep the complete tree for resolving links. Measure first-party review inputs only.
    repo.files = {p: f for p, f in repo.files.items() if f.kind != "data"}
    try:
        os.nice(NICENESS)
    except (AttributeError, OSError):
        pass  # Some hosts forbid changing priority or have no nice().
    try:
        # Read what the steps share before they start, so that two of them don't both do it.
        for shared in ("tree", "_texts", "commits", "folders", "by_name", "words", "parts", "imports", "exported"):
            getattr(repo, shared)
        with concurrent.futures.ThreadPoolExecutor(AT_ONCE) as pool:
            first = [name for name in steps if name != "health"]
            results = dict(zip(first, pool.map(lambda name: _run(STEPS[name], repo, options), first)))
        if "health" in steps:
            results["health"] = _run(STEPS["health"], repo, {name: found for name, (found, _) in results.items()})
    finally:
        repo.close()

    measurements = {
        "commit": repo.commit, "selection": repo.selection, "scanned": datetime.datetime.now(datetime.UTC).isoformat(timespec="microseconds"),
        "seconds": {name: seconds for name, (_, seconds) in results.items()},
        "not_measured": {name: found.missing for name, (found, _) in results.items() if found.missing},
        **{name: found.facts for name, (found, _) in results.items()},
    }
    leads = [{"step": name, **lead} for name, (found, _) in results.items() for lead in found.leads]
    broken = [rule for found, _ in results.values() for rule in found.broken]
    out.mkdir(parents=True, exist_ok=True)
    for name, data in (("measurements", measurements), ("leads", leads), ("broken-rules", broken)):
        (out / f"{name}.json").write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    (out / "summary.md").write_text(summary.write(repo, measurements, leads, broken), encoding="utf-8")
    if files := results["health"][0].detail.get("files") if "health" in results else None:
        (out / "picture.html").write_text(picture.draw(repo, measurements, files), encoding="utf-8")
    return {"out": str(out), "selection": repo.selection, "commit": repo.commit, "seconds": measurements["seconds"], "leads": len(leads),
            "broken_rules": len(broken), "not_measured": measurements["not_measured"]}
