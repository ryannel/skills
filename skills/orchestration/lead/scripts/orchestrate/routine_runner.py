"""Running the routine steps one after another, as a lead's `run` does."""
from __future__ import annotations

import argparse
import time
from pathlib import Path

from orchestrate import runtime
from orchestrate import processes
from orchestrate import commandline
from orchestrate import registry
from orchestrate.results import result_files
from orchestrate import routine_steps
from orchestrate.results import emit


def run_steps(a: argparse.Namespace, argv: list[str], first_line: dict | None = None) -> None:
    """Runs the routine steps of a run, plan or cross-module design review. The first step can be an already
    completed review. The result includes every step and the reason the sequence stopped."""
    worktree = Path(a.worktree).resolve()
    origin = a.command
    processes.install_stop()
    registry.loop_register(worktree, "steps", module=getattr(a, "module", None), origin=origin,
                           task=(a.task.splitlines()[0][:80] if origin == "plan" and a.task.strip() else None))
    steps = {"origin": origin, "worktree": str(worktree), "owed": [], "changes": {}, "last_run": None}
    runtime.STEPS_RUN.clear()
    runtime.STEP_LINES.clear()
    lines: list[dict] = runtime.STEP_LINES
    words = list(argv)
    stop = ""
    resume = None
    while True:
        words = routine_steps.carried(words, a, origin)
        if words[0] == "plan":
            registry.release_builder_slot()
        if words[0] == "run":
            steps["last_run"] = words
        named = [w for w in (commandline.argv_flag(words, "--module"), commandline.argv_flag(words,
                                                                                             "--work-package")) if w]
        registry.loop_note(step=f"step {len(runtime.STEPS_RUN) + 1}: {' '.join([words[0], *named])}",
                           **({"module": named[0]} if commandline.argv_flag(words, "--module") else {}))
        started = time.time()
        # a `run` step after an earlier one is the same builder coming back, which waits for a slot
        line = first_line if not lines and first_line else routine_steps.run_step(
            words, returning=words[0] == "run" and any(e["step"].startswith("run ") for e in runtime.STEPS_RUN))
        if words[0] == "run" and line.get("result") == "DESIGN_NOT_APPROVED" and line.get("pending_messages"):
            # The design review put the message in its work package's inbox. A revision can change build order.
            words = [word for i, word in enumerate(words) if word != "--message" and
                     not word.startswith("--message=") and not (i and words[i - 1] == "--message")]
            steps["last_run"] = words
        runtime.STEPS_RUN.append(routine_steps.step_entry(words, line, time.time() - started))
        lines.append(line)
        words, stop = routine_steps.routine_next(line, steps)
        if words is None:
            break
        if runtime.STOP.is_set():
            words, stop = None, "a stop signal reached this command between steps"
        elif len(runtime.STEPS_RUN) >= routine_steps.STEPS_MAX:
            words, stop = None, f"it has run {routine_steps.STEPS_MAX} steps, the most one command runs"
        elif result_files.newer_install():
            resume = routine_steps.carried(words, a, origin)
            words, stop = None, routine_steps.UPGRADE_STOP
        if words is None:
            break
    final = dict(lines[-1])
    result = final.pop("result")
    for key in ("version", "result_file"):
        final.pop(key, None)
    for line in lines:  # a step's warnings stay with the result the lead reads
        runtime.WARNINGS.extend(w for w in line.get("warnings") or [] if w not in runtime.WARNINGS)
    final.pop("warnings", None)
    if changed := next((l["changed"] for l in lines if l.get("changed")), None):
        final["changed"] = changed
    if quota := next((l["quota"] for l in reversed(lines) if l.get("quota")), None):
        final["quota"] = quota
    if resume:
        final["upgrade_resume"] = resume
    emit.emit(result, **final, steps_run=list(runtime.STEPS_RUN), stopped_because=stop)
