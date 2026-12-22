"""The `plan` command, which starts a planner and keeps what it wrote."""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import sys
import time
from pathlib import Path

import observability_model

from orchestrate import config
from orchestrate import terms
from orchestrate import helpers
from orchestrate import runtime
from orchestrate import processes
from orchestrate import commandline
from orchestrate import repository
from orchestrate.plans import layout
from orchestrate import titles
from orchestrate.plans import old_names
from orchestrate import settings
from orchestrate import locks
from orchestrate.plans import done_when
from orchestrate.plans import record_file
from orchestrate import worktrees
from orchestrate import registry
from orchestrate import inbox
from orchestrate import token_usage
from orchestrate.hosts import telemetry
from orchestrate.hosts import headless_turns
from orchestrate.hosts import routing
from orchestrate.hosts import launching
from orchestrate.hosts import agent_turns
from orchestrate import prompts
from orchestrate import building
from orchestrate.results import result_files
from orchestrate.merge import checkouts
from orchestrate import item_checks
from orchestrate import status_md
from orchestrate.merge import landing
from orchestrate.merge import merge_queue
from orchestrate import adoption
from orchestrate import what_next
from orchestrate import routine_steps
from orchestrate.results import emit


def wait_for_maintenance(worktree: Path, module: str | None = None) -> None:
    processes.install_stop()
    while why := inbox.maintenance_pending(worktree, module):
        if runtime.STOP.is_set():
            emit.emit("PAUSED", module=module, reason=why)
        time.sleep(PLANNER_POLL_S)


def one_session(host: str, prof: dict, model: str, effort: str, worktree: Path, prompt: str, role: str,
                missing, timeout_s: float, max_turns: int = 3, title: str = "", restate: str = "") -> dict:
    """Runs a reviewer or planner until `missing(message)` returns None, nudging it at most twice with what
    `missing` says is still owed. Its first turn is always a new session, so it inherits nothing from the builder or
    the lead. Host failures come back as HOST_FAILED, SCRIPT_FAILED, WRONG_MODEL_OR_EFFORT or PAUSED with their reasons, so the lead can fall back to
    another host."""
    session, message, turns, observed, owed, usage, stop = None, "", 0, None, prompts.FINISH, {}, {}
    while turns < max_turns:
        resume = session if (turns and host in config.BUILT_IN_HOSTS) else None
        text = prompt if not turns else owed + (f"\n\n{restate}" if restate else "")
        if turns and (note := headless_turns.stopped_note(stop)):  # the script stopped the last turn on a tool call
            text = note + "\n\n" + text
        if not turns and host == "claude":
            text += "\n\n" + prompts.CLAUDE_TURN_NOTE
        if turns and not resume:  # a host with no sessions gets the whole task again
            text = prompt + "\n\n" + text
        registry.loop_note(step=f"{'planner' if role == 'plan' else 'reviewer'} turn {turns + 1}")
        code, session, message, err, seen = agent_turns.run_turn(host, prof, model, effort, worktree, text, resume,
                                                                 timeout_s,
                                                                 role, title)
        before, stop = stop, dict(runtime.TURN_STOP)
        if code not in (0, 130) and not stop and before.get("tool_call"):  # the turn after a stop failed: keep the stop
            stop = before
            err = f"{err.strip()} (after the script stopped the earlier turn: {before['why']})"
        telemetry.note_thread(worktree, host, session, role, title)
        turns += 1
        usage = token_usage.add_usage(usage, runtime.TURN_USAGE)
        spent = {"usage": usage} if usage else {}  # a stop's tokens count too
        spent.update({"stopped_turn": stop} if stop else {})
        spent.update({k: runtime.SESSION_PATH[k] for k in ("turn_not_stopped",) if k in runtime.SESSION_PATH})
        if runtime.STOP.is_set() or code == 130:
            return {"result": "PAUSED", "session": session, **spent,
                    **({} if runtime.STOP.is_set() else {"reason": err.strip()})}
        bad, seen_now = launching.pin_check(host, session, seen, model, effort)
        observed = launching.still_observed(observed, seen_now)
        if bad:
            return {"result": "WRONG_MODEL_OR_EFFORT", "mismatches": bad[:5], "session": session, **spent}
        if code != 0:
            return {"result": "HOST_FAILED", "reason": launching.floor_reason(host, code, err)
                    if code == 127 or routing.launch_failure(err, code) == "model" else
                    f"the {role} turn on {host} was stopped: {stop['why']}" if code == 124 and stop else
                    f"the {role} turn on {host} reached the {timeout_s / 3600:g}-hour turn limit" if code == 124 else
                    f"the {role} turn on {host} failed: {err.strip()}" if stop.get("tool_call") else
                    f"the {role} turn on {host} failed (exit {code}); likely quota, sign-in or outage",
                    "exit_code": code, "stderr": err, "session": session, **spent}
        owed = missing(message)
        if owed is None:
            break
    last = next((l.strip() for l in reversed(message.splitlines()) if l.strip()), "")
    return {"result": "FINISHED" if owed is None else "UNFINISHED", "last_line": last, "owed": owed,
            "report": helpers.tail(message, 6000 if role == "plan" else 1500), "session": session, "turns": turns,
            "observed": observed or {},
            **({"usage": usage} if usage else {}), **({"stopped_turn": stop} if stop else {})}


KEEP_LINE = re.compile(r"^KEEP\s+([A-Za-z0-9_.-]+)\s+([A-Za-z0-9_.-]+)\s*:\s*(builder|reviewer|human|owner)\b\s*:?\s*(.*)$",
                       re.IGNORECASE)


def plan_owed(worktree: Path, start: str, message: str, checks: bool = True) -> str | None:
    """None when the planner's turn ended with a result: BLOCKED or NEEDS_CONTEXT, or `PLANNED` after changing
    files, with a design beside every done-when file it changed. Otherwise what's missing, for the nudge. A progress
    report isn't a result. The script finds the changed files itself and prints them in its result, so the planner's
    report, not a file list, is what the lead reads at its end; a list after `PLANNED:`, as before 2.0, is still
    checked."""
    line = headless_turns.report_line(message)
    word, _, rest = line.partition(":")
    if headless_turns.report_word(message) in ("BLOCKED", "NEEDS_CONTEXT") or KEEP_LINE.match(line):
        return None
    if word.strip("`* ") != "PLANNED":
        return "Your last line wasn't `PLANNED`. Finish the plan's files, then end with that line, or with " \
               "BLOCKED or NEEDS_CONTEXT, or, for a re-plan or diagnosis that keeps the plan, the `KEEP` line your task gives."
    prof = settings.profile(worktree, missing_ok=True)
    named = [n.strip("`*'\" ") for n in re.split(r"[,\s]+", rest) if n.strip("`*'\" ")]
    changed = repository.changed_paths(worktree, start)
    gaps = [f"{n} doesn't exist" for n in named if not (worktree / n).exists()]
    gaps += [f"{n} isn't changed" for n in named if (worktree / n).exists() and n not in changed]
    gaps += [f"{p} has no design at {layout.design_rel(prof, where[0])}" for p in changed
             if (where := layout.module_of(prof, p)) and where[1] == "done" and (worktree / p).exists()
             and not (worktree / layout.design_rel(prof, where[0])).exists()]
    # The checks `plan` runs before it merges, asked here while the planner can still fix them: a LOG.md entry over
    # the limit used to be refused after the turn, stashed, and left for someone to shorten by hand.
    gaps += adoption.plan_checks(worktree, prof, changed) if checks else []
    if not changed:
        gaps.insert(0, "no file has changed")
    return None if not gaps else "The plan isn't complete: " + "; ".join(gaps) + \
        ". Finish it, then end with `PLANNED`."


def keep_plan(worktree: Path, prof: dict, start: str, keep: re.Match, host: str, info: dict, out: dict,
              tree: Path | None = None, again=None) -> None:
    """A planner asked to diagnose a work package kept its plan and named who has to act. The script records that,
    starts the work package's counts again, and says what follows; a planner naming the user blocks it with too many
    failed reviews, for the user to decide. A planner asked about a run that stopped, on a work package owed no
    diagnosis, can keep the plan for the builder too. `tree` is the checkout the planner worked in, when that isn't
    `worktree`. `again(note)` is the `plan` command with the same task and a note, for a KEEP the script refuses."""
    module, mid, who, why = keep.group(1), keep.group(2), keep.group(3).lower(), keep.group(4).strip()
    who = "human" if who == "owner" else who  # a planner following a skill from before 2.2

    def refuse(problem: str, **kept) -> None:
        emit.emit("INVALID", **info, **out, merged=False, **kept, problems=[problem], **({"next": commandline.next_cmd(
            again(f"Your last turn on this ended with a KEEP line the script refused: {problem}."), "lead",
            f"the planner's KEEP was refused ({problem}); give it the task again with the reason")} if again else {}))
    if changed := repository.changed_paths(tree or worktree, start):
        refuse(f"the last line keeps the plan, but the turn changed {', '.join(changed[:5])}; end with PLANNED to "
               "merge a changed plan, or leave every file as it was",
               **(keep_leftovers(tree, prof, "diagnosis that kept the plan") if tree and tree != worktree else {}))
    try:
        stem = layout.module_stem(worktree, prof, module)
        doc = json.loads(repository.show(worktree, repository.tip(worktree, prof), layout.done_rel(prof, stem)) or "")
        m = done_when.find(doc, mid)
    except (helpers.TipError, SystemExit, json.JSONDecodeError, KeyError) as e:
        refuse(f"KEEP names {module} {mid}, which can't be read: {e}")
    if m.get("status") == "blocked" and record_file.blocked_of(m)["reason"] in terms.REPLAN_LIFTS:
        answered_block(worktree, prof, stem, mid, who, why, info, out, refuse)
    if (step := record_file.escalation_of(m)) != "diagnosis":
        if who == "builder" and m.get("status") in ("not_started", "in_progress"):
            # A run that stopped: the planner found every item can be met as written, so nothing is recorded.
            emit.emit("KEPT", **info, **out, merged=False, module=stem, work_package=mid, who=who, why=why,
                      next=commandline.next_cmd(
                commandline.loop_cmd("run", "--module", stem, "--worktree", str(worktree), "--fresh", "--message",
                                     f"A planner read why the last run on {mid} stopped and kept the plan: every item "
                                     f"can be met "
                                     f"as written. {why}"), "lead",
                f"the planner found {stem} {mid}'s items can be met as written; start the builder again in a new "
                "session with its reasons"))
        refuse(f"KEEP is the answer to a diagnosis or to a run that stopped, and {stem} {mid} isn't owed a diagnosis "
               f"(its counts call for {step}); for a run that stopped, a KEEP names the builder: `KEEP {stem} {mid}: "
               "builder: <why every item can be met>`")
    try:  # the reviews the planner diagnosed, which the user sees if it's theirs to decide
        diagnosed = ((json.loads(repository.show(worktree, repository.tip(worktree, prof), layout.record_rel(prof,
                                                                                                             stem))
                                                                                                             or "{}")
                      .get("work_packages") or {}).get(mid) or {}).get("counted_after", 0)
    except (helpers.TipError, SystemExit, json.JSONDecodeError):
        diagnosed = None
    at = helpers.now()

    def change(t):
        doc = json.loads((t / layout.done_rel(prof, stem)).read_text())
        target = done_when.find(doc, mid)
        target.update(failed_reviews=0, failed_reviews_with_repeat=0, diagnoses=int(target.get("diagnoses", 0) or 0) + 1)
        if record_file.planner_findings(target):
            target[record_file.PLANNER_DIAGNOSED] = True
        else:
            target.pop(record_file.PLANNER_DIAGNOSED, None)
        for f in target.get("findings") or []:  # settled by this diagnosis
            if isinstance(f, dict):
                f.pop("planner", None)
        record = landing.record_in(t, prof, stem, doc)
        e = record_file.entry(record, mid)
        if who == "human":
            why_human = f"a planner read every review, kept the plan, and found it needs your decision: {why}"
            target["status"] = "blocked"
            target["blocked"] = {"reason": "too_many_failed_reviews", "what": why_human[:500]}
            e["too_many_failed_reviews"] = {"why": why_human, "after": e.get("counted_after", 0), "at": at}
        e.setdefault("diagnoses", []).append({"who": who, "why": why, "host": host, "at": at})
        e["counted_from"], e["counted_after"] = at, len(e.get("reviews") or [])
        helpers.write_json(t / layout.done_rel(prof, stem), doc)
        helpers.write_json(t / layout.record_rel(prof, stem), record)
        return [layout.done_rel(prof, stem), layout.record_rel(prof, stem)]

    ok, landed = landing.loop_write(worktree, prof, registry.plan_lock(), change,
                                    f"orchestrate: diagnosis of {stem} {mid} kept the plan: {who}")
    if not ok:
        refuse(f"couldn't record the diagnosis: {landed}")
    wt = str(worktree)
    findings = prompts.FINDINGS_TEMPLATE.format(work_package=mid, module=stem, evidence=prof["evidence"])
    if who == "builder":
        then = commandline.next_cmd(commandline.loop_cmd("run", "--module", stem, "--worktree", wt, "--fresh",
                                                         "--message",
                                                         f"{findings}\n\nA planner read every review and kept the "
                                                         f"plan: {why}"), "lead",
                                    f"the planner kept {stem} {mid}'s plan and found the building at fault; start the "
                                    f"builder "
                                    "again in a new session with its reasons")
    elif who == "reviewer":
        then = commandline.next_cmd(commandline.loop_cmd("run", "--module", stem, "--worktree", wt, "--fresh",
                                                         "--message",
                                                         f"A planner read every review of {mid} and judged that the "
                                                         f"findings went beyond its "
                                                         f"items: {why}\n\nDo what the items ask, prove them, merge "
                                                         f"and end with DONE, and the script "
                                                         "checks the work and sets it Ready for Review again. The next "
                                                         "reviewer is told of "
                                                         "this judgement."), "lead",
                                    f"the planner kept {stem} {mid}'s plan and found the reviews went beyond its "
                                    f"items; start the "
                                    "builder again in a new session to prove the items")
    else:
        then = what_next.reopen_next(stem, mid, wt, worktree, prof,
                                     f"a planner read every review, kept the plan, and found it "
                                                         f"needs your decision: {why}", after=diagnosed)
    emit.emit("KEPT", **info, **out, merged=True, commit=landed, module=stem, work_package=mid, who=who, why=why,
              next=then)


def answered_block(worktree: Path, prof: dict, stem: str, mid: str, who: str, why: str, info: dict, out: dict,
                   refuse) -> None:
    """A planner asked about a Blocked work package (Needs Dependency or Needs Context) found that the plan already
    answers it, so nothing changes: the script lifts the block, and the builder carries on with the planner's
    reasons. `refuse(problem)` ends the command INVALID."""
    if who != "builder":
        refuse(f"{stem} {mid} is Blocked (Needs Dependency or Needs Context), and a KEEP for a block the plan already "
               f"answers names the builder, who carries on: `KEEP {stem} {mid}: builder: <where the plan answers it>`")

    def change(t):
        path = t / layout.done_rel(prof, stem)
        doc = json.loads(path.read_text())
        target = done_when.find(doc, mid)
        if target.get("status") != "blocked":
            return []
        target["status"] = "in_progress"
        target.pop("blocked", None)
        helpers.write_json(path, doc)
        return [layout.done_rel(prof, stem)]
    ok, landed = landing.loop_write(worktree, prof, registry.plan_lock(), change,
                                    f"orchestrate: unblock {stem} {mid}: a planner found the plan answers its block")
    if not ok:
        refuse(f"couldn't lift the block: {landed}")
    wt = str(worktree)
    emit.emit("KEPT", **info, **out, merged=True, commit=landed, module=stem, work_package=mid, who=who, why=why,
              unblocked=True, next=commandline.next_cmd(
             commandline.loop_cmd("run", "--module", stem, "--worktree", wt, "--message",
                                  f"A planner looked at what blocked {mid} and found the plan already answers it: "
                                  f"{why}"), "lead",
             f"a planner found {stem} {mid}'s block answered by the plan as it stands, and the script lifted it; run "
             "the builder with the planner's reasons"))


def done_docs_at(worktree: Path, prof: dict, ref: str) -> dict:
    """The done-when files at `ref`, by module, parsed (ones that don't parse are left out)."""
    out = {}
    for stem in layout.modules_at(worktree, prof, ref):
        try:
            out[stem] = json.loads(repository.show(worktree, ref, layout.done_rel(prof, stem)) or "")
        except json.JSONDecodeError:
            pass
    return out


def keep_leftovers(tree: Path, prof: dict, task: str, actor: str = "planner") -> dict:
    """Keep edits and commits that the next agent would otherwise lose when its checkout is reset."""
    kept = {}
    label = f"{actor}: {task.splitlines()[0][:60] if task.strip() else ''}"
    try:
        ahead = repository.git(tree, "rev-list", f"{repository.tip(tree, prof, fetch=False)}..HEAD").stdout.split()
    except helpers.TipError:
        ahead = []
    if ahead:  # named by the commit, so the same commit kept twice is one branch
        branch = f"orchestrate/{actor}-{repository.head_commit(tree)[:12]}"
        if repository.git(tree, "branch", "--force", branch, "HEAD").returncode == 0:
            kept["branch"] = branch
    if repository.git(tree, "status", "--porcelain").stdout.strip():
        if repository.git(tree, "stash", "push", "--include-untracked", "-m", label).returncode == 0:
            kept["stash"] = f"the latest stash, '{label}'"
    return kept


def needs_preservation(tree: Path, start: str, kept: dict) -> bool:
    """Whether a retry that resets this checkout could still lose work."""
    return bool(repository.git(tree, "status", "--porcelain").stdout.strip() or
                (repository.head_commit(tree) != start and not kept.get("branch")))


def preserve_before_retry(tree: Path) -> dict:
    return commandline.next_cmd(shlex.join(["git", "-C", str(tree), "status", "--short", "--branch"]), "lead",
                                "the script could not preserve all of this attempt's files or commits. Keep them "
                                "before retrying",
                                decides="lead")


def kept_where(kept: dict) -> str:
    """Where a planner's unmerged work was kept, for a task that asks the next planner to reuse it, or ""."""
    if "left_uncommitted" in kept:
        return "the worktree, uncommitted" if kept["left_uncommitted"] else ""
    return " and ".join(([kept["stash"]] if "stash" in kept else []) +
                        ([f"the branch {kept['branch']}"] if "branch" in kept else []))


def kept_text(kept: dict) -> str:
    """The end of a sentence saying where a planner's unmerged work was kept, or where it was left."""
    if "left_uncommitted" in kept:
        return "; its files are still uncommitted in the worktree"
    parts = [kept["stash"]] if "stash" in kept else []
    parts += [f"the branch {kept['branch']}"] if "branch" in kept else []
    return f"; its work is kept in {' and '.join(parts)}" if parts else ""


PLANNER_POLL_S = 2.0  # how often a second planner checks whether the first has finished


def cmd_plan(a: argparse.Namespace) -> None:
    result_files.new_command()
    worktree = Path(a.worktree).resolve()
    wait_for_maintenance(worktree)
    preliminary = settings.profile(worktree, missing_ok=True, flat_ok=True, old_ok=True, read_tip=True)
    if repository.git(worktree, "symbolic-ref", "--short", "-q", "HEAD").stdout.strip() == preliminary["branch"] and \
            not any(r.get("worktree") == str(worktree) for r in registry.active_builds(worktree)):
        try:
            worktrees.fast_forward(worktree, repository.tip(worktree, preliminary))
        except helpers.TipError:
            pass
    prof = settings.profile(worktree, missing_ok=True)  # a first plan may still need a test command
    if a.label:
        if not any(a.label.casefold() in row["names"] for row in prof["routing_plan"]):
            runtime.WARNINGS.append(f"no row of the routing plan names the label {a.label!r}, so it changes nothing yet")
    elif diagnosis := re.match(r"Diagnose ([A-Za-z0-9_.-]+) ([A-Za-z0-9_.-]+)\.", a.task):
        a.label = routing.label_of(worktree, prof, *diagnosis.groups())
    elif a.kind == "revise":
        a.label = routing.label_of(worktree, prof, a.module, "design")
    try:
        host, model, effort = launching.resolve(a, prof, "plan", module=a.module)
    except routing.NoRoute as e:
        emit.emit("HOST_FAILED", module=getattr(a, "module", None), merged=False, **e.fields)
    launching.preflight(host, worktree, "plan")
    info = dict(host=host, model=model, effort=effort)
    task_line = a.task.splitlines()[0][:80] if a.task.strip() else ""
    scope = a.module.upper() if getattr(a, "module", None) else None
    runtime.PLAN_SCOPE[:] = [scope] if scope else []
    if (worktree / config.PROFILE_FILE).exists() and not repository.no_base(worktree, prof):
        # The planner reads the main branch's tip, so a vision and scope document, glossary or settings file not merged there yet
        # would be invisible to it. `run` refuses the same way.
        try:
            unmerged = what_next.drift_fields(what_next.plan_drift(worktree, prof, repository.tip(worktree, prof)),
                                              worktree, commandline.next_cmd(commandline.loop_cmd(
                "plan", "--worktree", str(worktree), *commandline.plan_flags(a), *commandline.module_args(scope),
                "--task", a.task), "lead",
                "the planner then reads the merged files"))
        except helpers.TipError:
            unmerged = {}
        if unmerged.get("unmerged_plans"):
            emit.emit("REFUSED", **info, merged=False, problems=[unmerged["unmerged_plans"]["note"]], **unmerged)
    # A planner for the whole project runs alone, and planners limited to different modules run side by side, since
    # they change different files. A planner waits for any running or earlier-started planner it clashes with, then
    # plans on the tip it merged, so the lead decides which goes first by starting it first.

    def earlier() -> list[dict]:
        queue = registry.planners_waiting(worktree)
        mine = next((i for i, r in enumerate(queue) if r["pid"] == os.getpid()), len(queue))
        return [r for r in queue[:mine] if registry.plans_clash(r.get("module"), scope)]

    if earlier() or not registry.take_plan_lock(worktree, scope):
        processes.install_stop()
        who = registry.run_holder_info(worktree, registry.plan_lock(scope)) or registry.run_holder_info(worktree,
                                                                                                        registry.PLAN_LOCK)
        registry.loop_register(worktree, "plan", module=scope, task=task_line,
                               waiting_for="another planner" + locks.holder_text(who), **info)
        print(f"waiting for another planner on this repository{locks.holder_text(who)}", file=sys.stderr, flush=True)
        while True:
            if not earlier() and registry.take_plan_lock(worktree, scope):
                break
            if runtime.STOP.is_set():
                emit.emit("PAUSED", **info, merged=False, reason="stopped while waiting for another planner to finish")
            time.sleep(PLANNER_POLL_S)
    processes.install_stop()
    registry.loop_register(worktree, "plan", module=scope, task=task_line, **info)
    building.quiet_wait(worktree)
    if runtime.STOP.is_set():
        emit.emit("PAUSED", **info, merged=False, reason="stopped while waiting for a quiet window to end")
    if settings.route_role(prof, "plan"):
        try:
            refreshed = launching.resolve(a, prof, "plan", module=a.module)
        except routing.NoRoute as e:
            emit.emit("HOST_FAILED", module=scope, merged=False, **e.fields)
        if refreshed != (host, model, effort):
            host, model, effort = refreshed
            info = dict(host=host, model=model, effort=effort)
            runtime.EMIT_EXTRA["ran_on"] = info
            registry.loop_note(**info)
            launching.preflight(host, worktree, "plan")
    if empty := repository.no_base(worktree, prof):  # say so before a planner spends a turn whose files couldn't merge
        emit.emit("SCRIPT_FAILED", **info, reason=str(empty), next=empty.next)
    if (worktree / config.PROFILE_FILE).exists():
        # The planner works in the script's own checkout of the tip, as a reviewer does, so the lead's worktree is
        # never in its way and no worktree is made for it. --worktree only names the repository.
        try:
            tree = checkouts.verify_tree(worktree, "_planner" + (f".{scope}" if scope else ""), repository.tip(worktree,
                                                                                                               prof))
        except helpers.TipError as e:
            emit.emit("SCRIPT_FAILED", **info,
                      reason=f"the planner's checkout of the main branch's tip couldn't be made: {e}")
    else:  # a first plan, before the settings name a base branch, works in the worktree it was given
        tree = worktree
        if dirty := repository.git(tree, "status", "--porcelain").stdout.strip():
            emit.emit("INVALID", **info, problems=["the first planner needs a clean worktree, so the script can tell "
                                                   "its "
                                                   "files from anything else: " + dirty[:300]])

    def leave() -> dict:
        """What a turn that doesn't merge left behind, kept where the lead can find it, since the script's checkout is
        reset for the next planner."""
        paths = repository.changed_paths(tree, start)
        if tree == worktree:
            return {"left_uncommitted": paths}
        return {"set_aside": paths, **keep_leftovers(tree, prof, a.task)}

    def plan_again(note: str, on: str | None = None) -> str:
        """This `plan` with the same task and a note on how the last turn on it ended, optionally on another host."""
        return commandline.loop_cmd("plan", "--worktree", str(worktree), *commandline.plan_flags(a, on),
                                    *commandline.module_args(scope),
                                    "--task", f"{a.task}\n\n{note}")

    def planner_stopped(result: str, out: dict, kept: dict) -> dict:
        """`next` for a planner turn that ended without merging, so the lead isn't sent the same task as before."""
        line = headless_turns.report_line(out.get("report", ""))[:400]
        where = kept_where(kept)
        if scope and result == "BLOCKED" and re.search(r"needs [A-Za-z0-9_-]+'s files", line):
            # The whole end of the report, because what the scoped planner found is what the next one starts from.
            found = (out.get("report") or "").strip()[-1500:]
            # The script writes this task whole, so the steps start it themselves, as they do a revision.
            then = commandline.next_cmd(commandline.loop_cmd(
                "plan", "--worktree", str(worktree), *commandline.plan_flags(a), "--task",
                f"{a.task}\n\nA planner limited to {scope} stopped. The end of its report:\n{found}"
                + (f" What it wrote is kept in {where}; reuse what holds up." if where else "")), "lead",
                f"the planner limited to {scope} needs another module's files ({line}); the command gives the task to "
                "a planner for the whole project, which waits for any module planners running. "
                + ("Nothing starts it for you, because this planner ran as one step"
                   if getattr(a, "one_step", False) and not runtime.STEPS_PARENT else
                   "The steps start it themselves; run it yourself only if these steps stopped before it started"))
            then["widen"] = True
            return {"next": then}
        if result in ("BLOCKED", "NEEDS_CONTEXT"):
            return {"next": commandline.next_cmd(plan_again(
                f"Your last turn on this ended: {line} The answer: <the answer, from the files or the user>. "
                + (f"What you wrote then is kept in {where}; reuse what holds up." if where else "")), "lead",
                f"the planner stopped ({line}). Nothing merged{kept_text(kept)}. Find the answer, from the files or "
                "from the user when only they know it, put it in place of the placeholder, and give the planner the "
                "task again")}
        if result == "UNFINISHED":
            return {"next": commandline.next_cmd(plan_again(
                "Your last turn on this ended before its last line" + (f", and what you wrote is kept in {where}; "
                                                                        "reuse what holds up" if where else "") +
                ". Finish the task and end with the line it asks for."), "lead",
                f"the planner's turn ended without PLANNED, KEEP, BLOCKED or NEEDS_CONTEXT, so nothing merged"
                f"{kept_text(kept)}; give it the task again")}
        if result in ("HOST_FAILED", "WRONG_MODEL_OR_EFFORT"):
            if needs_preservation(tree, start, kept):
                return {"next": preserve_before_retry(tree)}
            moved = routing.failover_host(prof, "plan", host, worktree, routing.work_names(
                worktree, prof, a.module, label=a.label)) if settings.route_role(prof, "plan") else None
            if result == "HOST_FAILED" and not moved and settings.route_role(prof, "plan") and routing.launch_failure(
                    out.get("stderr") or "", out.get("exit_code")):
                return {k: v for k, v in routing.NoRoute({"why": out["reason"]}).fields.items() if k != "reason"}
            return {"next": commandline.next_cmd(plan_again(
                "An earlier turn on this stopped on the host" + (f"; what it wrote is kept in {where}" if where
                                                                  else "") + ".", moved or routing.other_host(host)),
                                                                  "lead",
                f"the planner's host failed ({out.get('reason') or result}), so nothing merged{kept_text(kept)}; "
                "run it again, on the other host if you can"),
                    **({"host_failover": True} if moved and result == "HOST_FAILED" and
                       routing.launch_failure(out.get("stderr") or "",
                                              out.get("exit_code")) and tree != worktree else {})}
        return {}

    def not_merged(why: str) -> None:
        """A finished planner turn whose files couldn't merge: they are set aside, and a planner does the task again
        on the main branch's new tip, where the cause (such as a conflict with a commit that landed meanwhile) can
        be settled."""
        kept = leave()
        where = kept_where(kept)
        emit.emit("PLAN_NOT_MERGED", **info, **out, merged=False, problems=[why], **kept, next=commandline.next_cmd(
            plan_again(f"Your last turn on this finished, but its files couldn't merge: {why[:400]}. "
                       + (f"They are kept in {where}; " if where else "") +
                       "start from the main branch's tip and reuse what holds up."), "lead",
            f"the planner finished, but its files couldn't merge ({why[:300]}){kept_text(kept)}; give a planner the "
            "task again, on the main branch's new tip"))

    start = repository.head_commit(tree)
    seen = repository.reflog_size(tree)
    before = done_docs_at(tree, prof, start)
    kind = a.kind or prompts.default_kind(tree, prof)
    if getattr(a, "merge_kept", None):
        # The plan a planner finished earlier, kept while the main branch was broken: its files go through every
        # check below as if this turn had left them.
        picked = repository.git(tree, "cherry-pick", "--no-commit", a.merge_kept)
        if picked.returncode != 0:
            repository.git(tree, "cherry-pick", "--abort")
            repository.git(tree, "reset", "--quiet", "--hard", start)
            repository.git(tree, "clean", "-ffdq")
            emit.emit("PLAN_NOT_MERGED", **info, merged=False, problems=[
                f"the plan kept on {a.merge_kept} no longer applies to the main branch's tip: "
                f"{(picked.stdout + picked.stderr).strip()[-300:]}"], next=commandline.next_cmd(
                    plan_again(f"An earlier turn on this finished, and its plan is kept on the branch {a.merge_kept}, "
                               "but it no longer applies to the main branch's tip. Start from the tip and reuse what "
                               "holds up."), "lead", "the kept plan conflicts with what landed since; a planner does "
                                                     "the task again from it"))
        repository.git(tree, "reset", "--quiet")
        out = {"result": "FINISHED", "report": f"PLANNED: the plan kept on {a.merge_kept}"}
    else:
        prompt = prompts.plan_prompt(worktree, tree, prof, scope, host, a.task, kind)
        out = one_session(host, prof, model, effort, tree, prompt, "plan", lambda msg: plan_owed(tree, start, msg),
                          a.turn_timeout_hours * 3600, title=titles.plan_title(worktree, tree, prof, a.task))
    result = out.pop("result")
    out.pop("observed", None)
    if out.get("owed") is None:
        out.pop("owed", None)
    word = headless_turns.report_word(out.get("report", ""))
    if result == "FINISHED" and word in ("BLOCKED", "NEEDS_CONTEXT"):
        result = word
    if result == "UNFINISHED" and plan_owed(tree, start, out.get("report", ""), checks=False) is None:
        # Only the plan checks were still owed after the nudges: the checks below refuse it as INVALID, with the
        # problems and a planner's `next`, as they did before planners were nudged about them.
        result = "FINISHED"
        out.pop("owed", None)
    if result != "FINISHED":  # a progress report, a blocker or a host failure: nothing merges
        kept = leave()
        emit.emit(result, **info, **out, merged=False, **kept, **planner_stopped(result, out, kept))
    try:
        prof = settings.profile(tree, strict=True)
    except SystemExit as e:
        not_merged(str(e))
    if keep := KEEP_LINE.match(headless_turns.report_line(out.get("report", ""))):
        keep_plan(worktree, prof, start, keep, host, info, out, tree=tree, again=plan_again)

    # What a turn wrote is what it left uncommitted; that is all the script commits and merges. Its HEAD may have moved
    # along the tip (a `merge` elsewhere fast-forwards the checkout holding the base branch), never off it.
    try:
        fresh = repository.tip(tree, prof)
    except helpers.TipError as e:
        not_merged(f"the turn can't be checked, so nothing merged: {e}")
    if forged := item_checks.record_tampering(tree, prof, start, fresh):
        kept = leave()
        emit.emit("INVALID", **info, **out, merged=False, **kept, problems=[
            f"while this turn ran, {helpers.plural(len(forged), 'commit')} without the script's trailer changed a "
            f"record "
            f"file on the tip: {', '.join(forged)}"],
            next=merge_queue.forged_next(worktree, forged, "this planner turn",
                                         f"Nothing from this turn was merged{kept_text(kept)}"))
    if made := repository.commits_made(tree, seen):  # read before the script makes its own commit here
        kept = leave()
        emit.emit("INVALID", **info, **out, merged=False, **kept, problems=[
            f"the planner committed ({helpers.plural(len(made), 'commit')} in its checkout's reflog during the turn: "
            f"{'; '.join(made[:5])}); the script merges only what a planner leaves uncommitted"],
            next=commandline.next_cmd(
            plan_again(merge_queue.COMMITTED_NOTE), "lead",
            "nothing merged. Any commit that reached the main branch's tip is "
            f"already there{kept_text(kept)}; look at what's there and keep or drop it yourself, then give a planner "
            "the task again"))
    if own := repository.git(tree, "log", "--format=%h %s", f"{fresh}..HEAD").stdout.strip().splitlines():
        kept = leave()
        emit.emit("INVALID", **info, **out, merged=False, **kept, problems=[
            f"the planner committed ({helpers.plural(len(own), 'commit')} the tip doesn't have: "
            f"{'; '.join(own[:5])}); the script merges only what a planner leaves uncommitted"],
            next=commandline.next_cmd(
            plan_again(merge_queue.COMMITTED_NOTE), "lead",
            f"nothing was merged{kept_text(kept)}; look at what's there and keep "
            "or drop it yourself, then give a planner the task again"))
    start = repository.head_commit(tree)
    before = done_docs_at(tree, prof, start)
    changed = repository.changed_paths(tree, start)
    # A planner may drop a whole module that nothing has been built in, which deletes its record with its folder.
    removed, problems = [], []
    for p in changed:
        where = layout.module_of(prof, p)
        if where and where[1] == "record" and not (tree / p).exists() and \
                not (why := adoption.removal_problem(worktree, tree, prof, start, before, where[0])):
            removed.append(where[0])
        elif where and where[1] == "record" and not (tree / p).exists():
            problems.append(why)
        elif where and where[1] == "record" or p.endswith(("-" + layout.OLD_RECORD, "/" + layout.OLD_RECORD)):
            problems.append(f"changed {p}; only the script writes record files")
    problems += [f"changed {p}, which the script writes from the records after each one it merges; leave it as it was"
                 for p in changed if p == layout.status_rel(prof)]
    problems += adoption.flat_names(prof, changed)
    problems += adoption.plan_checks(tree, prof, changed)
    vision_rel = layout.project_file(prof, "vision")
    milestones = observability_model.milestones_in((repository.file_here(tree,
                                                                         vision_rel) or b"").decode(errors="replace"))
    if vision_rel in changed:
        for stem in layout.modules_here(tree, prof):
            if layout.done_rel(prof, stem) not in changed:
                problems += [f"{stem}: {problem}" for problem in
                             done_when.milestone_mark_problems(done_when.load_done(tree, stem, prof), milestones)]
    # a planner limited to a module leaves the other modules' folders to their own planners, which may be running now
    known = {m.upper() for m in layout.modules_at(tree, prof, start)} if scope else set()
    head = prof["plans"].rstrip("/") + "/"
    others = sorted({part for p in changed if scope and p.startswith(head) and "/" in p[len(head):]
                     and (part := p[len(head):].split("/", 1)[0]).upper() != scope
                     and (part.upper() in known or layout.module_of(prof, p))})
    problems += [f"changed {', '.join(others)}'s files, but this planner was limited to {scope}, so planners of other "
                 "modules could be changing them at the same time"] if others else []
    modules = []
    for p in changed:
        if (where := layout.module_of(prof, p)) and where[1] == "done" and (tree / p).exists():
            stem = where[0]
            try:
                doc = json.loads((tree / p).read_text())
            except json.JSONDecodeError as e:
                problems.append(f"{p} isn't valid JSON: {e}")
                continue
            invalid = done_when.validate(doc, stem.upper(), milestones)
            problems += [f"{stem}: {x}" for x in invalid]
            if not invalid:
                problems += [f"{stem}: {x}" for x in done_when.delta_problems(before.get(stem), doc, "plan")]
            modules.append(stem)
    if problems:
        if tree == worktree:
            wt = shlex.quote(str(worktree))
            command, kept = f"git -C {wt} stash push --include-untracked -m 'refused planner turn' && ", {}
            where = "the latest git stash"
        else:
            kept = leave()
            command, where = "", kept.get("stash", "a git stash")
        emit.emit("INVALID", **info, **out, merged=False, problems=problems[:20], **kept, next=commandline.next_cmd(
            command + commandline.loop_cmd("plan", "--worktree", str(worktree), *commandline.plan_flags(a),
                                           *([] if others else commandline.module_args(scope)), "--task",
                                           f"{a.task}\n\nYour last turn on this was refused, for: "
                                           f"{'; '.join(problems[:5])}. Its "
                                           f"files are in {where} (`git stash list`, then `git stash show -p "
                                           f"--include-untracked "
                                           "<stash>`); reuse what holds up."),
            "lead", "the plan didn't merge and its files are set aside in a stash (nothing is lost). This gives a "
                    "planner the task again with the problems, since only a planner turn may fix them"
                    + (", without --module, so it may change every module it needs to" if others else "")))
    committed = bool(repository.git(tree, "status", "--porcelain").stdout.strip())
    if committed:
        repository.git(tree, "add", "-A")
        repository.git(tree, *repository.ident(tree), "commit", "--quiet", "-m", f"Plan: {a.task.splitlines()[0][:60]}",
                       "-m", a.task)  # the subject is short; the body keeps the whole task
    try:  # the tip the plan merges on: its counts are the ones a re-plan settles
        prior_ref = repository.tip(tree, prof)
    except helpers.TipError:
        prior_ref = None
    # A plan that changes the settings or anything outside the plans folder, such as the test command or a test,
    # merges like a builder's work, after the test command passes, so a broken command or test shows up here rather
    # than as the next builder's failed merge. Plan files alone run nothing.
    outside = [f for f in repository.git(tree, "diff", "--name-only", "HEAD~1", "HEAD").stdout.split()
               if not f.startswith(prof["plans"].rstrip("/") + "/")] if committed else []
    land_prof = prof
    if outside:
        try:
            land_prof = settings.profile(tree)
        except SystemExit as e:
            if committed:
                repository.git(tree, "reset", "--quiet", "--mixed", "HEAD~1")
            not_merged(f"the project settings the plan left can't be read: {e}")
    merge_verdict: dict = {}
    ok, landed = landing.land(tree, land_prof, check=bool(outside), merge_verdict=merge_verdict)
    if not ok and committed and landed.startswith("rebase onto"):
        # a conflict with what landed meanwhile, such as a builder's result in a done-when file, a log entry or
        # another planner's glossary entry, is settled keeping both, and only a real clash sends the turn back
        replayed, unsettled = what_next.replay_plan(tree, prof)
        if replayed:
            prior_ref = repository.tip(tree, prof, fetch=False)
            ok, landed = landing.land(tree, land_prof, check=bool(outside), merge_verdict=merge_verdict)
        elif unsettled:
            landed = (f"it changes the same lines as work that landed meanwhile, in {', '.join(unsettled[:5])}. "
                      + landed)
    if ok and outside and land_prof.get("test_command"):
        # the main branch passes with this plan
        (repository.loop_dir(worktree) / routine_steps.MAIN_BROKEN_FILE).unlink(missing_ok=True)
    if not ok and committed and outside:
        # Was the main branch already failing without the plan? Then the plan isn't at fault and needs no new
        # planner turn: it is kept on a branch and lands as it is once the main branch passes.
        broken = merge_verdict.get("main_broken")
        if broken:
            kept = leave()
            fix = merge_queue.main_broken_next(worktree, land_prof, broken)
            later = commandline.loop_cmd("plan", "--worktree", str(worktree), *commandline.plan_flags(a),
                                         *commandline.module_args(scope),
                                         "--merge-kept", kept.get("branch", ""), "--task", a.task)
            try:
                helpers.write_atomic(repository.loop_dir(worktree) / routine_steps.MAIN_BROKEN_FILE,
                                 {"main_broken": broken, "next": fix, "at": time.time()})
            except OSError:
                pass
            emit.emit("PLAN_NOT_MERGED", **info, **out, merged=False, main_broken=broken, merge_kept_later=later,
                      problems=[f"the main branch fails its test command on its own at {broken['commit'][:12]}, so the "
                                "plan couldn't be tested"], **kept,
                      next=dict(fix, why=fix["why"] + f". The plan finished and is kept on {kept.get('branch')}; "
                                "once the main branch passes, run `merge_kept_later`, which merges it without a new "
                                "planner turn"))
    if not ok:
        if committed:  # the plan's own commit goes back to files, which leave() keeps as the planner left them
            repository.git(tree, "reset", "--quiet", "--mixed", "HEAD~1")
        not_merged(f"couldn't merge the plan: {landed}")

    # A diagnosis can fix what is at fault without changing the work package's items (its design, a prover, another
    # module), and still settles the work package it was given.
    diagnosis = re.match(r"Diagnose ([A-Za-z0-9_.-]+) ([A-Za-z0-9_.-]+)\.", a.task)
    try:
        diagnosed = (layout.module_stem(worktree, prof, diagnosis.group(1)), diagnosis.group(2)) if diagnosis else None
    except SystemExit:
        diagnosed = None

    def change(t):
        written = []
        extra = [diagnosed[0]] if diagnosed and diagnosed[0] not in modules and \
            (t / layout.done_rel(prof, diagnosed[0])).exists() and (t / layout.record_rel(prof,
                                                                                          diagnosed[0])).exists() else []
        for stem in modules + extra:
            path = t / layout.done_rel(prof, stem)
            doc = json.loads(path.read_text())
            rec_path = t / layout.record_rel(prof, stem)
            if rec_path.exists():
                record = json.loads(rec_path.read_text())
            elif stem in before and not done_when.validate(before[stem]):
                # first loop write for a module that stood before this plan without a record: as it stood, only in
                # a repository that had no records; otherwise it's new, and nothing in it is accepted
                record = record_file.adopt(before[stem],
                                           helpers.text_hash(repository.show(worktree, start, layout.design_rel(prof,
                                                                                                                stem))),
                                           record_file.unrecorded(t, prof, "HEAD"))
            else:
                record = {"module": stem, "design": None, "work_packages": {}}
            try:
                prior = json.loads(repository.show(worktree, prior_ref, layout.done_rel(prof,
                                                                                        stem))
                                                                                        or "") if prior_ref else None
            except json.JSONDecodeError:
                prior = None
            was = prior or before.get(stem)
            settled = what_next.settle_replanned(was, doc, stem,
                                                 diagnosed[1] if diagnosed and diagnosed[0] == stem else None)
            if stem in extra and not settled:
                continue  # it wasn't owed the diagnosis after all, and nothing else of it changed
            what_next.keep_counts(was, doc, settled, stem, restart=kind == "change",
                                  diagnosed=diagnosed[1] if diagnosed and diagnosed[0] == stem else None)
            replanned.extend(settled)
            for name in settled:  # the reviews before this diagnosis no longer count towards the next one
                e = record["work_packages"].get(name.split(" ", 1)[1])
                if e is not None:
                    e["counted_from"], e["counted_after"] = helpers.now(), len(e.get("reviews") or [])
            # the stamp names the task; the whole of it is kept once, under `tasks`
            adoption.authorise_doc(doc, record, {"by": "plan", "task": a.task.splitlines()[0][:120],
                                                 "at": helpers.now()}, before=was)
            if doc["work_packages"]:  # its review stays owed when the next stretch is planned while it builds
                record["work_packages"][doc["work_packages"][-1]["id"]]["ends_stretch"] = True
            added = {m["id"] for m in doc["work_packages"]} - {m.get("id") for m in (was or {}).get("work_packages") or []
                                                             if isinstance(m, dict)}
            gained[stem] = added
            if diagnosed and stem == diagnosed[0]:
                waits[:] = next((m.get("depends_on") or [] for m in doc["work_packages"]
                                 if m.get("id") == diagnosed[1]), [])
            previous = {m["id"]: m for m in (was or {}).get("work_packages", [])}
            review_items = added | {m["id"] for m in doc["work_packages"] if m["id"] in previous and (
                kind == "revise" and not scope and done_when.changed_items(
                    {"work_packages": [previous[m["id"]]]}, {"work_packages": [m]}))}
            if review_items and (record.get("design") or {}).get("verdict") == "ok":
                d = record["design"]
                d["items_owed"] = sorted(set(d.get("items_owed") or []) | review_items)
            # Keep the whole task for later planners. A check fix stays pending while these definitions are open.
            task = {"task": a.task, "at": helpers.now(), **({"label": a.label} if a.label else {})}
            for name in added if a.label else ():
                record["work_packages"][name]["label"] = a.label
            if a.task.startswith("[check-failure:"):
                task["work_packages"] = {m["id"]: old_names.definitions(m) for m in doc["work_packages"]
                                         if m["id"] not in previous
                                         or old_names.definitions(m) != old_names.definitions(previous[m["id"]])}
            record.setdefault("tasks", []).append(task)
            if stem in modules:  # who wrote the plan, so its design review goes elsewhere
                record["planner"] = {"host": host, "at": helpers.now()}
            helpers.write_json(path, doc)
            helpers.write_json(rec_path, record)
            written += [layout.done_rel(prof, stem), layout.record_rel(prof, stem)]
        return written

    replanned: list[str] = []
    gained: dict[str, set] = {}
    waits: list[str] = []

    ok, detail = landing.loop_write(worktree, prof, registry.plan_lock(), change, "orchestrate: authorise the plan")
    if not ok:
        emit.emit("PLANNED", **info, **out, merged=True, commit=landed,
                  problems=[f"couldn't record the definitions: {detail}"])
    ref = repository.tip(worktree, prof, fetch=False)
    proj = record_file.project(worktree, prof, ref)
    was_parked = {(stem, m["id"]) for stem in modules
                  for m in (before.get(stem) or {}).get("work_packages", [])
                  if isinstance(m, dict) and m.get("id") and m.get("status") == "parked"}
    parked = {(stem, m["id"]) for stem in modules
              for m in (proj.get(stem.upper(), {}).get("doc") or {}).get("work_packages", [])
              if isinstance(m, dict) and m.get("id") and m.get("status") == "parked"}
    for (stem, mid), commits in checkouts.parked_landed(worktree, ref, parked - was_parked).items():
        runtime.WARNINGS.append(f"{stem} {mid}: {checkouts.landed_parked_note(commits)}")
    revised_designs = {m[0] for path in changed if (m := layout.module_of(prof, path)) and m[1] == "design"} \
        if kind == "revise" and not scope else set()
    owed = [e["stem"] for e in proj.values() if not e["problems"] and
            (not record_file.design_ok(e["record"],
                                       e["design"]) or (e["record"].get("design") or {}).get("items_owed")) and
            (e["stem"] in revised_designs or record_file.next_step(e["stem"].upper(), proj)["status"] != "finished")]
    # in build order, as the module table lists them, so the module the others build in is reviewed first
    order = [r["module"].upper() for r in layout.module_table(repository.show(worktree, ref, layout.project_file(prof,
                                                                                                                 "architecture"))) or []]
    # A module the user holds isn't built, so its review can wait for the hold to lift, and the modules this plan
    # changed come first, so a plan for one module ends with that module's review.
    held = {e["stem"] for e in proj.values() if any(not h.get("design_approval") for h in e.get("build_holds", []))}
    owed = [m for m in owed if m not in held or m in modules]
    owed.sort(key=lambda m: (m not in modules, order.index(m.upper()) if m.upper() in order else len(order)))
    if not prof.get("builders_set"):
        # a first plan: the user sees it before anyone reviews or builds it, and says how the agents should work
        start = commandline.loop_cmd("run", "--module", owed[0], "--worktree", str(worktree)) if owed else \
            commandline.loop_cmd("ready", "--worktree", str(worktree))
        then = commandline.next_cmd(
            commandline.loop_cmd("settings", "--worktree", str(worktree), "--set", "Builders",
                                 "<their answer, in their words>",
                                 "--said", "<what the user said>"), "lead",
            "this is the first plan, and the settings have no `Builders:` line yet. Show the user the plan as the "
            "stage before the first build says, and once they agree it, save how they want the agents to work, "
            "with the most builders at once or no limit; "
            + (f"`then` builds {owed[0]}, the first module in build order, and `run` reviews its design first"
               if owed else "`then` shows what's ready to build"),
            decides="human", ask="Before the first build: is the plan right, which programs should the agents "
                                 "build with, and is there a most you want running at once, or no limit?",
            then=start)
    elif owed:
        reviewer = routing.design_review_host(prof, proj[owed[0].upper()]["record"], host)
        then = commandline.next_cmd(commandline.loop_cmd("review", "--module", owed[0], "--work-package", "design",
                                                         "--worktree", str(worktree),
                                                         *([] if settings.route_role(prof, "design") else ["--host",
                                                                                                           reviewer])),
                                                                                                           "lead",
                                    f"{', '.join(owed)} {'is' if len(owed) == 1 else 'are'} owed a design review "
                                    f"before building; "
                                    f"review {owed[0]}'s design" + (" on the host the planner didn't "
                                                                    "use" if reviewer != host
                                                                    and not settings.route_role(prof, "design") else
                                                                    "") + " (or `run` does it first, unless "
                                                                    "--no-design-review)")
    else:
        then = commandline.next_cmd(commandline.loop_cmd("ready", "--worktree", str(worktree)), "lead",
                                    "see what's ready now")
    found = {stem: len(status_md.assumptions(repository.show(worktree, ref, layout.plan_rel(prof,
                                                                                            stem)))) for stem in modules}
    # A diagnosis that puts the fix in another module's new work package, and leaves the diagnosed one free to start,
    # sends its builder back into the same failure before the fix exists.
    fixes = [f"{s}:{m}" for s, ms in gained.items() if diagnosed and s != diagnosed[0] for m in sorted(ms)]
    unwaited = [f for f in fixes if f.upper() not in {w.upper() for w in waits}]
    if diagnosed and unwaited:
        runtime.WARNINGS.append(
            f"this diagnosis added {', '.join(unwaited)}, but {diagnosed[0]} {diagnosed[1]} doesn't list "
            f"{'it' if len(unwaited) == 1 else 'them'} in `depends_on`, so its builder can start before the fix "
            "lands. If the fix is there, give the planner the task again to add the dependency")
    # A change the user asked for that reached a module's design but not the items of its work package Blocked with too
    # many failed reviews leaves that work package Blocked. When the change was the user's answer to it, their words are
    # already in hand, so the lead reopens it with them rather than asking the same question again.
    still = []
    if kind == "change":
        for stem in modules:
            e = proj.get(stem.upper()) or {}
            for m in (e.get("doc") or {}).get("work_packages") or []:
                if m.get("status") == "blocked" and record_file.blocked_of(m)["reason"] == "too_many_failed_reviews":
                    still.append({"work_package": f"{stem} {m['id']}", "reopen": adoption.human_cmd("reopen", stem,
                                                                                                    m["id"],
                                                                                                    str(worktree)),
                                  "next": what_next.reopen_next(stem, m["id"], str(worktree), worktree, prof)})
    emit.emit("PLANNED", **info, **out, merged=True, commit=detail, modules=modules, design_review_owed=owed,
              files=changed, **({"removed": removed} if removed else {}),
              **({"first_plan": True} if not prof.get("builders_set") else {}),
              **({"still_blocked": still,
                  "still_blocked_why": "this change didn't touch these work packages' items, so they stay Blocked with "
                  "too "
                                  "many failed reviews. If the user's words this change carried out answered them, "
                                  "run `reopen` with those words. Otherwise follow each entry's `next`: a count stop "
                                  "may be the lead's recovery decision; a reserved choice remains the user's"} if still else {}),
              **({"assumptions": {k: n for k, n in found.items() if n},
                  "assumptions_where": "lines starting `Assumption:` in each module's PLAN.md; `report` lists them for "
                                  "the user to overturn"} if any(found.values()) else {}),
              **({"replanned": replanned} if replanned else {}), next=then)
