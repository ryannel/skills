"""The `run` command, which starts a builder on a work package and sees it through."""
from __future__ import annotations

import argparse
import copy
import json
import os
import re
import shlex
import sys
import time
from pathlib import Path

from orchestrate import config
from orchestrate import helpers
from orchestrate import runtime
from orchestrate import processes
from orchestrate import commandline
from orchestrate import repository
from orchestrate.plans import layout
from orchestrate import titles
from orchestrate import evidence
from orchestrate.plans import old_names
from orchestrate import settings
from orchestrate import locks
from orchestrate.plans import done_when
from orchestrate import holds
from orchestrate.plans import record_file
from orchestrate import worktrees
from orchestrate import registry
from orchestrate import background_jobs
from orchestrate import inbox
from orchestrate import token_usage
from orchestrate.hosts import codex_desktop
from orchestrate.hosts import telemetry
from orchestrate.hosts import headless_turns
from orchestrate.hosts import routing
from orchestrate.hosts import launching
from orchestrate.hosts import visible
from orchestrate.hosts import agent_turns
from orchestrate import prompts
from orchestrate import building
from orchestrate.results import result_files
from orchestrate.merge import checkouts
from orchestrate import item_checks
from orchestrate import status_md
from orchestrate.merge import landing
from orchestrate.merge import merge_queue
from orchestrate import what_next
from orchestrate import routine_steps
from orchestrate.results import emit
from orchestrate.commands import plan_command
from orchestrate.commands import review_command


RUN_RESULTS = {"ready_for_review": "NEEDS_REVIEW", "waiting": "WAITING", "design_not_approved": "DESIGN_NOT_APPROVED", "blocked": "BLOCKED",
               "parked": "WAITING", "finished": "FINISHED", "in_progress_elsewhere": "IN_PROGRESS_ELSEWHERE", "invalid": "INVALID"}


def run_again(a: argparse.Namespace, stem: str, worktree: Path, host: str | None = None) -> str:
    """This `run` command as the lead typed it, optionally on another host, for a result's `next`. `--one-step` stays
    when the lead gave it; a step of a longer run leaves it to the command running the steps, as `plan_flags` does."""
    args = ["run", "--module", stem, "--worktree", str(worktree)]
    for flag, value in (("--host", host or a.host), ("--model", None if host else getattr(a, "model", None)),
                        ("--effort", None if host else getattr(a, "effort", None))):
        if value:
            args += [flag, value]
    if why := (commandline.FAILOVER_WHY if host else getattr(a, "why", None)):
        args += ["--why", why]
    if getattr(a, "quiet", False):
        args.append("--quiet")
    if a.work_package:
        args.extend(["--work-package", a.work_package])
    if message := getattr(a, "message", None):
        args.extend(["--message", message])
    if getattr(a, "one_step", False) and not runtime.STEPS_PARENT:
        args.append("--one-step")
    return commandline.loop_cmd(*args)


def not_ready_message(why: str, checkout: Path | None) -> str:
    """What the builder is told when it says it's finished and the script's checks disagree. `checkout` is where the
    checks ran, when any did: in Thrum a builder spent turns on a check that passed in its own shell."""
    return (f"The script can't set the work package to Ready for Review yet: {why}" +
            (f"\n\nThe script ran these in its own clean checkout of the main branch, {checkout}, without your "
             "shell's environment, so a difference between there and your worktree can be the cause." if checkout
             else "") +
            "\n\nFix the cause and end with DONE. If an item can't be met as written, end with `BLOCKED: <item> can't "
             "be met as written` and why.")


def forward_run_message(a: argparse.Namespace, worktree: Path, stem: str) -> None:
    if not getattr(a, "message", None):
        return
    key = stem.upper()
    with inbox.build_message_lock(worktree, key):
        who = registry.run_holder_info(worktree, key)
        if who.get("role") != "build":
            return
        mid = who.get("work_package")
        flags = [flag for flag, attr, default in (
            ("--human-rule", "human_rule", None), ("--clear-human-rules", "clear_human_rules", False),
            ("--fresh", "fresh", False), ("--host", "host", None), ("--model", "model", None),
            ("--effort", "effort", None), ("--review-host", "review_host", None),
            ("--checks-only", "checks_only", False), ("--no-design-review", "no_design_review", False),
            ("--no-progress-hours", "no_progress_hours", None),
            ("--turn-timeout-hours", "turn_timeout_hours", commandline.TURN_TIMEOUT_HOURS),
        ) if getattr(a, attr, default) not in (None, default)]
        if flags:
            note = f"Run the full command again when the active run stops so it can apply {', '.join(flags)}."
            receipt = {"unapplied_flags": flags}
        elif not mid or not who.get("accepting_messages") or a.work_package not in (None, mid):
            note = "The active run is outside the requested work package's builder turns. Retry when it stops."
            receipt = {}
        else:
            path = inbox.save_build_message(worktree, key, mid, a.message)
            note = ("Queued for the next builder turn on this work package. If this run ends first, "
                    "the message stays pending for the same work package.")
            receipt = {"message_queued": True, "message_file": str(path)}
    result_files.unmark(None)  # a message is not a new run and must not replace its result
    print(json.dumps({"result": "IN_PROGRESS_ELSEWHERE", "module": stem, "work_package": mid,
                      "message_queued": False, **receipt, "note": note, "version": config.VERSION}))
    raise SystemExit(0 if receipt.get("message_queued") else 1)


def cmd_run(a: argparse.Namespace) -> None:
    result_files.new_command()
    if getattr(a, "quiet_max", None):
        if not getattr(a, "quiet", False):
            raise SystemExit("error: --quiet-max was a run-wide limit and requires the old --quiet flag")
        print("warning: --quiet-max no longer limits a run. Each measurement under lock quiet uses Lock hold limit.",
              file=sys.stderr)
    worktree = Path(a.worktree).resolve()
    if not worktree.is_dir() or repository.git(worktree, "rev-parse", "--show-toplevel").returncode:
        emit.emit("INVALID", module=a.module, problems=[f"{worktree} is not an existing git worktree"],
                  next=commandline.next_cmd(commandline.loop_cmd("ready", "--worktree", "."), "lead",
                                            "run from an existing checkout, and the script can find or make the module "
                                            "worktree"))
    older_ref = None
    if not_yet := settings.unplanned(worktree):
        older_ref = not_yet.get("behind")
        if not older_ref:
            emit.emit("INVALID", module=a.module, problems=[not_yet["reason"]], next=not_yet["next"])
    try:
        prof = settings.profile(worktree, strict=True)
    except SystemExit as refused:
        # The local checkout may predate the plan layout or the settings themselves.
        # Only a current tip that passes the strict checks can supersede that refusal.
        if not older_ref and " migrate --worktree " not in str(refused):
            raise
        try:
            if older_ref:
                ref = repository.git(worktree, "rev-parse", older_ref).stdout.strip()
            else:
                preliminary = settings.profile(worktree, flat_ok=True, old_ok=True, read_tip=True)
                ref = repository.tip(worktree, preliminary)
            if ref == repository.head_commit(worktree):
                raise refused
            prof = settings.profile(checkouts.verify_tree(worktree, "_settings", ref), strict=True)
        except (helpers.TipError, SystemExit):
            raise refused from None
    stem = layout.stem_at_tip(worktree, prof, a.module)
    key = stem.upper()
    forward_run_message(a, worktree, stem)
    launching.check_host_pin(a, prof, "build")
    plan_command.wait_for_maintenance(worktree, module=key)
    lead_tree = worktree
    again = run_again(a, stem, worktree)
    if not registry.run_lock(worktree, key):
        forward_run_message(a, worktree, stem)
        who = registry.run_holder_info(worktree, key)
        emit.emit("IN_PROGRESS_ELSEWHERE", module=stem, by="another run on this repository" + locks.holder_text(who),
                  **({"holder": who} if who else {}), next=commandline.next_cmd(
                 again, "lead",
                 f"another `run` on this repository holds {stem}{locks.holder_text(who)}; run it again once "
                                "that one stops (`runs` shows whether it's still working)"))
    with locks.file_lock(worktrees.build_tree_lock(worktree, stem)):
        worktree, how = worktrees.module_worktree(worktree, prof, stem)
    if how:
        a.worktree = str(worktree)
        runtime.EMIT_EXTRA["worktree"] = {"path": str(worktree),
                                          "branch": repository.git(worktree, "branch", "--show-current").stdout.strip(),
                                          "how": how}
    again = run_again(a, stem, worktree)
    processes.install_stop()
    registry.loop_register(worktree, "build", module=stem,
                           **({"checks_only": True} if getattr(a, "checks_only", False) else {}))
    state_path = worktrees.build_state_path(worktree, stem)
    state_dir = state_path.parent
    state_dir.mkdir(parents=True, exist_ok=True)
    run_started = time.time()  # a refusal `merge` saved for a broken main branch counts only from this run on

    worktrees.sync_worktree(worktree, prof)
    evidence.link_evidence(worktree, prof["evidence"], remember=True)

    def unlanded(then: dict | None) -> dict:
        """`next` for a run that stops short, or `adopt` when plan files haven't merged (only looked for here, since
        plans are read at the tip and a run that builds needn't pay for the look)."""
        return what_next.drift_fields(what_next.plan_drift(lead_tree, prof, start_tip), lead_tree, then)

    def keep_refused_message(mid: str) -> None:
        nonlocal again
        if a.message and not getattr(a, "checks_only", False):
            path = inbox.save_build_message(worktree, key, mid, a.message)
            runtime.EMIT_EXTRA["pending_messages"] = [str(path)]
            a.message = None
            again = run_again(argparse.Namespace(**{**vars(a), "work_package": mid}), stem, worktree)

    def run_builder_limit(mid: str) -> int | None:
        limit = building.builder_limit(worktree, prof)
        if limit == 0 and not getattr(a, "checks_only", False):
            keep_refused_message(mid)
            emit.emit("REFUSED", module=stem, work_package=mid, problems=["builders --set 0 holds new builders"],
                      next=commandline.next_cmd(commandline.loop_cmd("builders", "--worktree", str(worktree),
                                                                     "--clear"), "lead",
                                                "clear the working number when builders can start again", then=again))
        return limit

    # An owed design review runs here first, as `review --work-package design` would, unless the lead opted out; a
    # DESIGN OK carries on to build in the same run.
    for attempt in range(2):
        try:
            start_tip = repository.tip(worktree, prof)
        except helpers.TipError as e:
            emit.emit("SCRIPT_FAILED", module=stem, reason=str(e), next=getattr(e, "next",
                                                                                None) or commandline.next_cmd(
                again, "lead", "the main branch's tip can't be fetched; fix the network or remote, then run it again"))
        proj = record_file.project(worktree, prof, start_tip)
        for k, cycle in record_file.need_cycles(proj).items():
            proj[k]["problems"].append(f"its needs form a cycle: {cycle}")
        holds.sync_holds(worktree, prof)
        if key not in proj:
            emit.emit("INVALID", module=stem, problems=[f"{stem} has no done-when file at the main branch's tip "
                                                        f"({repository.base_ref(prof)}), so there's nothing to build "
                                                        f"yet"],
                      **unlanded(commandline.next_cmd(
                     commandline.loop_cmd("plan", "--worktree", str(worktree), *commandline.module_args(stem), "--task",
                                          f"Plan module {stem}"), "lead",
                     f"{stem} isn't planned at the main branch's tip")))
        step = record_file.next_step(key, proj, holds.holds(worktree), repository.me(worktree),
                                     include_design_package=True)
        if not attempt:
            previous = helpers.read_json_file(state_path) or {}
            stick = previous.get("host") if previous.get("work_package") == step.get("work_package") and \
                previous.get("thread") and not a.fresh else None
            unavailable = None
            try:
                host, model, effort = launching.resolve(a, prof, "build", stick=stick, module=stem,
                                                        work_package=step.get("work_package"))
            except routing.NoRoute as e:
                # Local checks and reviews can proceed while every builder is unavailable.
                unavailable = e.fields
                host = routing.default_host(prof)
                model, line_effort = settings.role_setting(prof, "build", host)
                effort = line_effort or prof["effort"]
            else:
                launching.preflight(host, worktree, "build")
            registry.loop_note(host=host, model=model, effort=effort)
            # Access and hardware blocks require a session the user can see.
            headless = host not in config.APP_HOSTS or visible.visible_unavailable(host) is not None
        if a.work_package:
            requested = next((m for m in (proj[key]["doc"] or {}).get("work_packages", [])
                              if isinstance(m, dict) and m.get("id") == a.work_package), {})
            if requested.get("status") == "parked" and requested.get("park_reason"):
                emit.emit("WAITING", module=stem, work_package=a.work_package, status="parked",
                          reason=requested["park_reason"])
        lifts = ("needs_access", "needs_hardware") if not headless else ()
        if getattr(a, "quiet", False) and a.work_package in (None, step.get("work_package")):
            lifts += ("needs_quiet",)
        message_answers = (a.work_package in (None, step.get("work_package")) and
                           getattr(a, "message", None) and
                           step.get("reason") not in ("too_many_failed_reviews", "needs_human_feedback", "needs_quiet"))
        gone = what_next.block_gone(worktree, prof, step, start_tip) if step.get("reason") != "needs_quiet" else None
        if step["status"] == "blocked" and (step.get("reason") in lifts or gone or message_answers):
            if step.get("reason") == "needs_quiet":
                run_builder_limit(step["work_package"])
            # what this block waits for is here: a visible run with the user at the machine, the missing fact in
            # the lead's --message, or the builder's work merged since it stopped. The run unblocks it itself
            def reopen(tree, mid=step["work_package"]):
                path = tree / layout.done_rel(prof, stem)
                doc = json.loads(path.read_text())
                m = done_when.find(doc, mid)
                if m.get("status") != "blocked" or record_file.blocked_of(m) != step["blocked"]:
                    return []
                m["status"] = "in_progress"
                m.pop("blocked", None)
                helpers.write_json(path, doc)
                return [layout.done_rel(prof, stem)]
            ok, detail = landing.loop_write(worktree, prof, key, reopen,
                                            f"orchestrate: {stem} {step['work_package']} unblocked by a run: "
                                            f"{gone or step['reason']}")
            if ok and gone:
                runtime.EMIT_EXTRA["unblocked"] = gone
            if not ok:
                emit.emit("SCRIPT_FAILED", module=stem,
                          reason=f"the script couldn't unblock {step['work_package']}: {detail}",
                          next=commandline.next_cmd(again, "lead", "run it again"))
            worktrees.sync_worktree(worktree, prof)
            start_tip = repository.tip(worktree, prof)
            proj = record_file.project(worktree, prof, start_tip)
            step = record_file.next_step(key, proj, holds.holds(worktree), repository.me(worktree),
                                         include_design_package=True)
        if step["status"] != "design_not_approved" or getattr(a, "no_design_review", False) or \
                getattr(a, "checks_only", False) or attempt:
            break
        pending = {}
        if a.message and (target := a.work_package or step.get("work_package")):
            path = inbox.save_build_message(worktree, key, target, a.message)
            pending = {"pending_messages": [str(path)]}
            a.message = None
        reviewer = routing.design_review_host(prof, proj[key]["record"], host, getattr(a, "review_host", None))
        # `--model` and `--effort` on `run` are the builder's. The design review takes them only where the project settings
        # has no line for a design reviewer (or a reviewer) on that host.
        set_model, set_effort = settings.role_setting(prof, "design", reviewer)
        review = review_command.review_once(argparse.Namespace(module=stem, work_package="design", commit=None,
                                                               worktree=str(worktree),
                                                               host=getattr(a, "review_host",
                                                                            None) if settings.route_role(prof,
                                                                                                         "design") else reviewer,
                                                               model=None if settings.route_role(prof,
                                                                                                 "design") or set_model
                                                                                                 or reviewer != host else a.model,
                                                               effort=None if settings.route_role(prof,
                                                                                                  "design")
                                                                                                  or set_effort else a.effort,
                                                               turn_timeout_hours=a.turn_timeout_hours), locked=True)
        # the build row starts its own count; the design review's turns and tokens are under `design_review`
        registry.loop_note(role="build", host=host, model=model, effort=effort, work_package=None,
                           turns=0, usage={}, turn_started_at=None)
        if review.get("result") == "HOST_FAILED" and (review.get("host_failover") or review.get("routing_unavailable")):
            emit.emit("HOST_FAILED", module=stem, work_package="design", design_review=review, **pending,
                      **{k: review[k] for k in ("reason", "host_failover", "routing_unavailable") if k in review},
                      **unlanded(review.get("next")))
        if review.get("counted") is False:  # it judged a plan that changed while it ran
            emit.emit("DESIGN_NOT_APPROVED", module=stem, design_review=review, **pending,
                      **unlanded(review.get("next")))
        if review.get("verdict") != "DESIGN OK":
            emit.emit("DESIGN_NOT_APPROVED", module=stem, design_review=review, **pending,
                      **unlanded(review.get("next") or review_command.design_review_next(review, stem, worktree, prof)))
        # Every later result of this run says the review ran, with its verdict and tokens, so cost adds up.
        runtime.EMIT_EXTRA["design_review"] = {k: review.get(k) for k in ("result", "verdict", "host", "model",
                                                                          "effort",
                                                                          "review", "review_commit", "session", "usage",
                                                                          "routed")
                                               if review.get(k) is not None}
        worktrees.sync_worktree(worktree, prof)
    if a.work_package and step.get("work_package") != a.work_package:
        emit.emit("WAITING", module=stem, work_package=a.work_package,
                  why=f"{a.work_package} isn't the module's next work package; that is {step.get('work_package')} "
                    f"({step['status']}), and work packages in a module run in order. To build {a.work_package} "
                    f"first, have a planner move it ahead with `plan --module {stem} --kind change`",
                  next=what_next.next_for(step, worktree, prof, proj))
    if step["status"] != "can_start":
        emit.emit(RUN_RESULTS[step["status"]], **step, **unlanded(what_next.next_for(step, worktree, prof, proj)))
    mid = step["work_package"]
    if unavailable and not getattr(a, "checks_only", False):
        if a.message:
            path = inbox.save_build_message(worktree, key, mid, a.message)
            unavailable["pending_messages"] = [str(path)]
        emit.emit("HOST_FAILED", module=stem, work_package=mid, **unavailable)
    registry.loop_note(work_package=mid)
    if host == "codex":  # the browser warning covers only the work package this run builds
        for w in launching.browser_warnings(worktree, stem, mid):
            print("warning: " + w, file=sys.stderr)
            runtime.WARNINGS.append(w)
    if not prof.get("builders_set") and not getattr(a, "checks_only", False):
        # The planner leaves out how the user wants the agents to work; the lead asks before the first build.
        why = ("the project settings have no Builders line, so the user hasn't agreed the plan and said how they want "
               "the agents to work. Once they have seen the plan, ask them, and save their answer as the Builders "
               "line, with the most builders they want or no limit; `then` starts this run")
        emit.emit("REFUSED", module=stem, work_package=mid, problems=[why], next=commandline.next_cmd(
            commandline.loop_cmd("settings", "--worktree", str(worktree), "--set", "Builders",
                                 "<their answer, in their words>",
                                 "--said", "<what the user said>"), "lead", why, decides="human",
            ask="Before the first build: which programs should the agents build with, and is there a most you want "
                "running at once, or no limit?", then=again))
    limit = run_builder_limit(mid)
    if getattr(a, "quiet", False):
        a.message = "\n\n".join(filter(None, (
            a.message, "The saved block asks you to retry the measurement with `lock quiet`.")))
    if limit is not None and not getattr(a, "checks_only", False):
        # A new run counts the builders waiting for a slot as holding one, so a builder coming back after a review or
        # a planner goes first
        with building.slot_lock(worktree):
            others = building.builders_running(worktree, waiting=not runtime.STEP_RETURNING)
            if not runtime.STEP_RETURNING and len(others) < limit:
                registry.admit_builder_slot()
        since = time.time()
        while runtime.STEP_RETURNING:
            # the builder of a run already under way, coming back after a planner, whose slot went to another
            # module's builder meanwhile: it waits for one, in the order the waiters came
            with building.slot_lock(worktree):
                others = building.builders_running(worktree, waiting=True)
                working = [r for r in others if "waiting_since" not in r]
                ahead = [r for r in others if "waiting_since" in r and (r["waiting_since"], r["pid"]) < (since, os.getpid())]
                limit = building.builder_limit(worktree, prof)
                if limit is None or len(working) + len(ahead) < limit:
                    registry.admit_builder_slot()
                    registry.loop_note(step=None, waiting_since=None)
                    others = working
                    break
                registry.loop_note(step=routing.WAITING_FOR_SLOT, waiting_since=since)
            if runtime.STOP.is_set():
                emit.emit("PAUSED", module=stem, work_package=mid, reason="stopped while waiting for a builder slot")
            time.sleep(building.SLOT_POLL_S)
        if limit is not None and len(others) >= limit:
            keep_refused_message(mid)
            names = ", ".join(f"{r['module'] or '?'} {r['work_package'] or ''}".strip() for r in others)
            be = "is" if len(others) == 1 else "are"
            running = f"{helpers.plural(len(others), 'builder')} {be} already running in this repository ({names})"
            if prof.get("builders") and limit >= prof["builders"]:
                why = (f"{running}, the most the project settings' Builders line allows. Raising it is the user's "
                       "call; otherwise start this when one of those builders stops")
                emit.emit("REFUSED", module=stem, work_package=mid, reason="builder_limit", problems=[why],
                          running=others, next=commandline.next_cmd(
                    commandline.loop_cmd("settings", "--worktree", str(worktree), "--set", "Builders",
                                         "<their answer, in their words>", "--said", "<what the user said>"), "lead",
                                         why,
                    decides="human", ask=f"{running}, the most the settings allow. Shall I raise the most, so "
                                         f"{stem} {mid} can start?", then=again))
            why = (f"{running}, the working number you set with `builders`. Raise it if the machine has room, or "
                   "start this when one of those builders stops")
            emit.emit("REFUSED", module=stem, work_package=mid, reason="builder_limit", problems=[why],
                      running=others, next=commandline.next_cmd(
                commandline.loop_cmd("builders", "--worktree", str(worktree), "--set", str(len(others) + 1), "--why",
                                     "<why the machine has room for one more>"), "lead", why, then=again))
    if limit is None and not getattr(a, "checks_only", False):
        with building.slot_lock(worktree):
            registry.admit_builder_slot()
    ok, holder, push_error = holds.take_hold(worktree, prof, key, mid)
    if push_error:
        why = (f"pushing the hold on {mid} to {prof['remote']} failed {holds.HOLD_PUSH_TRIES} times, and no other lead "
               f"holds it: {push_error}")
        emit.emit("SCRIPT_FAILED", module=stem, work_package=mid, reason=why, next=commandline.next_cmd(
            commandline.loop_cmd("run", "--module", stem, "--worktree", str(worktree)), "lead",
            "run it again; if the push keeps failing, check the remote and tell the user"))
    if not ok:
        emit.emit("IN_PROGRESS_ELSEWHERE", module=stem, work_package=mid, by=holder,
                  next=what_next.next_for({**step, "status": "in_progress_elsewhere", "by": holder}, worktree, prof,
                                          proj))

    # Only now is this run sure to build, so only now does it move the builder's branch.
    authorised_hash = proj[key]["record"]["work_packages"][mid]["definitions"]
    asks = lambda doc: next((old_names.definitions(m) for m in doc.get("work_packages") or [] if m.get("id") == mid),
                            None)
    recovery_note = ""
    if not getattr(a, "checks_only", False):
        parked = {m["id"] for m in proj[key]["doc"]["work_packages"] if m.get("status") == "parked"}
        worktree, recovery_note = worktrees.prepare_build_tree(worktree, prof, stem, mid, start_tip, authorised_hash,
                                                               parked)
        a.worktree = str(worktree)
        registry.loop_note(worktree=str(worktree))
        evidence.link_evidence(worktree, prof["evidence"], remember=True)
        again = run_again(a, stem, worktree)
        state_path = worktrees.build_state_path(worktree, stem)
        state_dir = state_path.parent
        state_dir.mkdir(parents=True, exist_ok=True)
    caught = {}
    try:
        if caught := worktrees.catch_up(worktree, prof, repository.tip(worktree, prof), stem, mid):
            runtime.EMIT_EXTRA["caught_up"] = caught
    except helpers.TipError:
        pass
    done = done_when.load_done(worktree, stem, prof)
    behind = ""  # what the builder settles first, when the script couldn't rebase its branch onto new plan files
    if asks(done) != authorised_hash and not repository.is_ancestor(worktree, start_tip, "HEAD") and \
            (at_tip := repository.show(worktree, start_tip, layout.done_rel(prof, stem))) is not None:
        # The branch's plan files are from before a planner's change, and the script couldn't rebase it: a conflict
        # outside the plans folder, or uncommitted work. Only the builder can settle that, so it starts from the
        # tip's done-when file, with its proof kept where the definitions held, and rebases first. In Thrum `run`
        # stopped INVALID here and sent the lead to `adopt` and a hand rebase.
        mine = json.dumps(done) if "work_packages" in done else at_tip
        base = repository.git(worktree, "merge-base", "HEAD", start_tip).stdout.strip()
        at_base = repository.show(worktree, base, layout.done_rel(prof, stem)) if base else None
        if asks(tip_done := json.loads(worktrees.merged_done(at_tip, mine, at_base))) == authorised_hash:
            done = tip_done
            conflicts = [f for f in caught.get("conflicts") or [] if not f.startswith(prof["plans"].rstrip("/") + "/")]
            behind = (f"Before anything else, bring this branch onto {repository.base_ref(prof)}. A planner has "
                      f"changed {mid} "
                      "there, and the script couldn't rebase the branch for you"
                      + (f": it conflicts with the main branch in {', '.join(conflicts[:10])}" if conflicts else
                         ", because the worktree has uncommitted work" if repository.git(worktree, "status",
                                                                                         "--porcelain").stdout.strip()
                         else "") +
                      f". Commit your work, run `git rebase {repository.base_ref(prof)}`, and settle each conflict. In "
                      f"the plans "
                      "folder take the main branch's copy of each file, keep your own LOG.md entries, and keep your "
                      f"proof only on items whose definitions didn't change. Then read {layout.done_rel(prof, stem)} "
                      f"again, "
                      f"because {mid} as the main branch has it is the one to build.")
    if problems := done_when.validate(done, key):
        emit.emit("INVALID", module=stem, problems=problems[:20], **unlanded(commandline.next_cmd(
            commandline.loop_cmd("plan", "--worktree", str(worktree), *commandline.module_args(stem), "--kind", "fix",
                                 "--task", what_next.plan_task(stem, problems[:5])), "lead",
            f"this worktree's copy of {stem}'s done-when file is invalid")))
    work_package = done_when.find(done, mid)
    if old_names.definitions(work_package) != authorised_hash:
        emit.emit("INVALID", module=stem, work_package=mid, problems=[
            f"this worktree's copy of {mid}'s definitions isn't the authorised one at the main branch's tip; "
            f"rebase the worktree onto {repository.base_ref(prof)} and run again"], **unlanded(commandline.next_cmd(
                shlex.join(["git", "-C", str(worktree), "rebase", repository.base_ref(prof)]), "lead",
                f"this worktree is behind or apart from {repository.base_ref(prof)}; rebase it, then: {again}")))
    baseline = copy.deepcopy(done)

    pin = [host, model, effort]
    # a build turn is about to start: only now is this the module's run, for `next` commands printed later
    # with `Review host: other` only a review host the lead named is kept: otherwise each review decides its own,
    # against the builder for a work package and the planner for a design
    what_next.note_run(worktree, stem, host, getattr(a, "review_host", None) if prof.get("review_host") == "other" else
                       (getattr(a, "review_host", None) if settings.route_role(prof, "review") else
                        routing.review_host(prof, host, getattr(a, "review_host", None))))
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    # "PIN" is the name before 2.1.0, still in the state files of runs started earlier.
    fresh = (a.fresh or state.get("work_package") != mid or state.get("result") in ("WRONG_MODEL_OR_EFFORT", "PIN")
             or state.get("pin") != pin)
    # The user's rules outlive fresh sessions and work packages, until the user has them cleared.
    rules = [] if getattr(a, "clear_human_rules", False) else list(state.get("human_rules") or state.get("owner_rules") or [])
    rules += [r.strip() for r in getattr(a, "human_rule", None) or [] if r.strip() and r.strip() not in rules]
    # The user is asked about a wrong model or effort only when the run before this one on the work package ended on it
    # too: once, the lead reruns as set; twice, the host's own setting keeps winning, which the user has to change.
    repeat_mismatch = state.get("work_package") == mid and state.get("result") in ("WRONG_MODEL_OR_EFFORT", "PIN")
    if fresh:
        state = {"module": stem, "work_package": mid, "thread": None, "turns": 0, "pin": pin}
    state["human_rules"] = rules
    state.pop("owner_rules", None)  # its name before 2.2
    # Every run starts its own counters, so a resume after NO_PROGRESS_FOR_HOURS or a failed review isn't judged on old progress.
    _, reflog = worktrees.own_progress(worktree, 10 ** 9, prof["plans"])
    state.update(failed_turns=0, reports=0, not_ready_turns=0, idle=0, progress_at=time.time(),
                 passing=done_when.passing(work_package),
                 reflog=reflog, host=host, model=model, effort=effort, start_tip=start_tip,
                 marks=building.work_marks(worktree, work_package))
    # What the last run ended with stays in the file only until this run ends with its own.
    for k in ("result", "reason", "blocked", "report", "next", "goal"):
        state.pop(k, None)
    state.pop("fresh_because", None)  # the result names only the new sessions this run started
    restate, missing = prompts.binding(prof, "build", mid, work_package, layout.done_rel(prof, stem), rules=rules,
                                       headless=headless)
    state["constraints_missing"] = missing
    if missing:
        print("warning: ORCHESTRATE.md has no filled-in " + " or ".join(f"`{m}`" for m in missing) +
              " line, so the agents have no such rule", file=sys.stderr)
    timeout_s = a.turn_timeout_hours * 3600
    resumable = host in config.BUILT_IN_HOSTS

    def routed_away() -> str | None:
        return routing.failover_host(prof, "build", host, worktree, routing.work_names(worktree, prof, stem, mid))

    def floor_next(moved: str | None, refused_model: bool = False) -> dict:
        failed = (f"{host} refused the model {model}" if refused_model else
                  f"the {host} host failed or ran out (quota, sign-in or outage)")
        if moved:
            return commandline.next_cmd(run_again(a, stem, worktree, moved), "lead",
                                        f"{failed}; the Agents table allows {moved}, which has quota, so the work "
                                        "moves there")
        return commandline.next_cmd(again, "lead",
                                    f"{failed}; choose another {host} model in the Agents table, or run on the other "
                                    "host" if refused_model else
                                    f"{failed}; run it again once it's back, or on the other host",
                                    alternative=run_again(a, stem, worktree, routing.other_host(host)))

    def limit_next(status: str, moved: str | None) -> dict:
        """A Codex goal that hit its usage or budget limit: whether to wait for the reset or move the work to the
        other host spends the user's plan, so it is theirs to choose, unless the Agents table already allows a host
        that has quota."""
        if moved:
            return commandline.next_cmd(run_again(a, stem, worktree, moved), "lead",
                                        f"the Codex goal stopped: {status.replace('_', ' ')}; the Agents table allows "
                                        f"{moved}, "
                                        "which has quota, so the work moves there")
        return commandline.next_cmd(again, "lead", f"the Codex goal stopped: {status.replace('_', ' ')}",
                                    decides="human",
                                    ask=f"Codex has hit its {status.split('_')[0]} limit. Wait for it to reset and "
                                    f"carry on there, "
                            f"or move {stem} to {routing.other_host(host)}?",
                                    alternative=run_again(a, stem, worktree, routing.other_host(host)))

    def model_next(bad: list[str]) -> dict:
        ran = "; ".join(bad[:2])
        if repeat_mismatch:
            return commandline.next_cmd(again, "lead",
                                        f"the builder's session ran on a model or effort other than the settings "
                                           f"name ({ran}), as the run before it did, so the host's own setting keeps "
                                           "winning; the next run starts a new session",
                                        decides="human",
                                        ask="The builder has twice run on a different model or effort than the "
                                                 "settings name, usually because the host's own setting wins. Change "
                                                 "that setting and run it again as set, or change the settings to "
                                                 "what it ran on?")
        return commandline.next_cmd(again, "lead",
                                    f"the builder's session ran on a model or effort other than the settings name "
                                       f"({ran}); run it again as set, which starts a new session, and mention it to "
                                       "the user")

    def planner_next(problems: list[str]) -> dict:
        return commandline.next_cmd(commandline.loop_cmd("plan", "--worktree", str(worktree),
                                                         *commandline.module_args(stem), "--kind", "fix", "--task",
                                                         what_next.plan_task(stem, problems[:5])),
                                    "lead",
                                    "send the problems to the planner, and don't resume this builder until a planner "
                                "turn has fixed them")

    def stuck_next(ended: str, reasons: list[str], said: str = "") -> dict:
        """`next` for a run that stops because the builder isn't getting anywhere (CHECKS_FAILED, STALLED,
        NO_PROGRESS_FOR_HOURS). A review would refuse the work package, which isn't Ready for Review, so the builder
        starts again in a new session with the reasons. When the builder says an item can't be met as written, the
        reasons go to a planner first, because only a planner changes an item."""
        why = "; ".join(r.strip() for r in reasons if r.strip()) or "none recorded"
        why = why if len(why) <= 1500 else why[:1500] + " [cut]"
        fresh = run_again(a, stem, worktree) + " " + shlex.join([
            "--fresh", "--message", f"The last run on {mid} stopped: {ended}. The script's reasons: {why}\n\nWork "
                                    "from the work package's files and these reasons. If an item can't be met as "
                                    "written, end with `BLOCKED: <item> can't be met as written` and why."])
        plan = commandline.loop_cmd("plan", "--worktree", str(worktree), *commandline.module_args(stem), "--kind",
                                    "unblock", "--task",
                                    f"{stem} {mid}: its run stopped ({ended}), and the builder may be unable to meet "
                                    f"an item as "
                                    f"written. The script's reasons: {why}" + (f"\nThe builder's last words: "
                                                                               f"{helpers.tail(said, 600)}"
                                                                  if said.strip() else "") +
                                    f"\nA plan you keep ends with `KEEP {stem} {mid}: builder: <how it can be met>`.")
        if re.search(r"\bcan(?:'|’|no)?t be met\b|\bcannot be met\b", said + " " + why, re.IGNORECASE):
            return commandline.next_cmd(plan, "lead",
                                        f"{stem} {mid} stopped ({ended}), and the builder says an item can't be "
                                          "met as written; a planner decides, and only then does a builder resume",
                                        alternative=fresh)
        return commandline.next_cmd(fresh, "lead",
                                    f"{stem} {mid} stopped ({ended}). It isn't Ready for Review, so a review would "
                                       "refuse it: start the builder again in a new session with the reasons. If they "
                                       "show an item can't be met as written, give them to a planner instead",
                                    alternative=plan)

    def record_block(reason: str, items: list[str], what: str) -> dict:
        what = status_md.repo_relative(what, status_md.worktree_roots(worktree))
        blocked = {"reason": reason, **({"items": items} if items else {}), "what": what[:2000],
                   **({"work": w} if (w := what_next.builder_work(worktree, prof)) else {})}
        # The builder's handoff is in the working folder, where whoever reads the block opens it without a commit.
        rel = layout.handoff_rel(prof, stem, mid)
        source = evidence.evidence_file(worktree, prof, rel)
        if source.is_file() and source.read_text(errors="replace").strip():
            blocked["handoff"] = rel

        parked = False

        def change(tree):
            nonlocal parked
            path = tree / layout.done_rel(prof, stem)
            doc = json.loads(path.read_text())
            m = done_when.find(doc, mid)
            parked = m.get("status") == "parked"
            if parked:
                return []
            m.update(status="blocked", blocked=blocked)
            helpers.write_json(path, doc)
            return [layout.done_rel(prof, stem)]
        landing.loop_write(worktree, prof, key, change, f"orchestrate: {stem} {mid} blocked: {reason}")
        holds.drop_hold(worktree, prof, key, mid)
        if parked:
            continue_from_plan(f"{stem} {mid} was parked while the builder was recording its block")
        return blocked

    def broken_main_seen() -> dict | None:
        """What the builder's `merge` saved in this run when it found the main branch failing without the branch."""
        try:
            saved = json.loads((state_dir / routine_steps.MAIN_BROKEN_FILE).read_text())
            return saved if saved.get("at", 0) >= run_started and saved.get("main_broken") else None
        except (OSError, ValueError, AttributeError):
            return None

    def stop_blocked(named: str | None, what: str, message: str) -> None:
        saved = broken_main_seen()
        if named == "main_broken" or saved and named in (None, "needs_context"):
            # Not the work package's block: the main branch fails without the builder's branch, so whoever broke it
            # fixes it, and the work package stays In Progress for this builder to merge once it passes.
            if host == "codex" and state.get("thread") and codex_desktop.goal_status(state["thread"]) == "active":
                codex_desktop.codex_goal_activate(state["thread"], "paused")  # `run` sets it active again
            then = saved["next"] if saved else merge_queue.unowned_fix_next(
                worktree, f"The builder of {stem} {mid} says the main branch fails the test command without its "
                          f"branch: {helpers.sentence(what)}", "",
                "the builder says the main branch fails the test command without its branch")
            emit.finish(state_path, state, "BLOCKED", reason="main_broken", report=helpers.tail(message, 1500),
                        **({"main_broken": saved["main_broken"]} if saved else {}),
                        next={**then, "alternative": run_again(a, stem, worktree)})
        reason, items, what = building.block_for(current, named, what)
        probe = prompts.access_probe(worktree, prof) if reason == "needs_access" else {}
        if reason == "needs_access" and host == "claude" and headless and prof.get("claude_permissions", "auto") == "auto":
            runtime.WARNINGS.append(
                "this Claude session ran in the permission mode `auto`, whose own check can refuse a write the work "
                "needs, such as one into the working folder. If that is what was refused, the user being at the "
                "machine won't lift it; the `Claude permissions` settings line is theirs to change")
        if runtime.SESSION_PATH.get("path") == "visible" and probe.get("access_check", {}).get("exit") == 0:
            reason = "needs_context"
            what = ("The project's access check passed after the builder reported an access problem. "
                    "Find which operation still fails and reconcile it with what the user said. " + what)
        blocked = record_block(reason, items, what)
        if host == "codex" and state.get("thread") and codex_desktop.goal_status(state["thread"]) == "active":
            codex_desktop.codex_goal_activate(state["thread"], "paused")  # `run` sets it active again
        emit.finish(state_path, state, "BLOCKED", reason=reason, blocked=blocked, report=helpers.tail(message, 1500),
                    **({"access_probe": probe} if probe else {}),
                    next=what_next.next_for({"module": stem, "work_package": mid, "status": "blocked", "reason": reason,
                                             "blocked": blocked}, worktree, prof))

    def new_session(why: str) -> None:
        """Drops the session in `state`, so the next turn starts a new one, and notes why for the result."""
        old = state.get("thread")
        if host == "codex" and old and codex_desktop.goal_status(old) == "active":
            codex_desktop.codex_goal_activate(old, "paused")  # the new session's goal replaces it
        state["fresh_because"] = (state.get("fresh_because") or []) + [why]
        state.update(thread=None)
        state.pop("context", None)

    def check_and_record(current: dict, done: dict) -> list[str]:
        """Steps 2 and 3 of finishing a work package, once every item passes. The builder has merged its work with the
        work package in progress, and the merge has run the test command; the script runs the item checks on the tip, in
        its own clean checkout, outside the builder's sandbox and outside the merge lock. If they pass, it writes
        the Ready for Review record and sets the status in one commit, and the run ends READY_FOR_REVIEW. If not, it
        returns why, for the builder."""
        reused: list = []
        reasons, checked = item_checks.ready_problems(worktree, prof, stem, current, done, authorised_hash, start_tip,
                                                      reused)
        state["reused_checks"] = reused
        state["last_checked"] = checked
        if reasons:
            if checked:
                reopen_unchecked(checked)
            return reasons
        try:
            tip_rec = json.loads(repository.show(worktree, repository.tip(worktree, prof, fetch=False),
                                                 layout.record_rel(prof, stem)) or "{}")
        except (helpers.TipError, json.JSONDecodeError):
            tip_rec = {}
        head = repository.head_commit(worktree)
        review = done_when.needs_review(current, done, (tip_rec.get("work_packages") or {}).get(mid))

        deferred = None

        def change(tree):
            nonlocal deferred
            deferred = inbox.build_plan_changed(tree, prof, repository.head_commit(tree), key, mid, authorised_hash,
                                                proj[key])
            if deferred:
                return []
            doc = json.loads((tree / layout.done_rel(prof, stem)).read_text())
            rec = landing.record_in(tree, prof, stem, doc)
            e = record_file.entry(rec, mid)
            e["ready_for_review"] = {"commit": head, "checked": checked, "at": helpers.now(),
                                     **({"reused": reused} if reused else {}),
                                     **launching.launch_record(host, model, effort, state.get("path"),
                                                               state.get("observed")),
                                     **token_usage.ready_usage(state)}
            paths = [layout.record_rel(prof, stem)]
            if not review:
                e["done"] = {"by": "checks", "commit": head, "checked": checked, "at": helpers.now()}
            target = "ready_for_review" if review else "done"
            if done_when.find(doc, mid).get("status") != target:
                done_when.find(doc, mid)["status"] = target
                helpers.write_json(tree / layout.done_rel(prof, stem), doc)
                paths.append(layout.done_rel(prof, stem))
            helpers.write_json(tree / layout.record_rel(prof, stem), rec)
            return paths
        registry.loop_note(step="merging the Ready for Review record")
        ok, detail = landing.loop_write(worktree, prof, key, change,
                                        f"orchestrate: accept {stem} {mid}" if not review else
                                        f"orchestrate: {stem} {mid} is ready for review")
        if not ok:
            emit.finish(state_path, state, "SCRIPT_FAILED",
                        reason=f"the script couldn't record that {mid} is Ready for Review: {detail}",
                        next=commandline.next_cmd(again, "lead",
                                                  "the checks passed but the record couldn't be written; run it again, "
                                                "and the script re-checks and records it"))
        if deferred:
            continue_from_plan(deferred)
        if not review:
            holds.drop_hold(worktree, prof, key, mid)
        if state.get("usage"):
            state["ready_usage_at"] = dict(state["usage"])  # the next record on this session counts from here
        reviewer = routing.review_host(prof, host, getattr(a, "review_host", None))
        named_reviewer = getattr(a, "review_host", None) if settings.route_role(prof, "review") else reviewer
        then = (commandline.next_cmd(commandline.loop_cmd("review", "--module", stem, "--work-package", mid, "--commit",
                                                          head,
                                                          "--worktree", str(worktree), *(["--host",
                                                                                          named_reviewer] if named_reviewer else [])), "lead",
                                     f"{stem} {mid} is Ready for Review at {head[:12]}"
                                     + (f", on {reviewer}, the review host" if named_reviewer
                                        and reviewer != host else ""))
                if review else
                commandline.next_cmd(run_again(a, stem, worktree), "lead",
                                     f"{stem} {mid} is Done on its checks alone (no item needs a reviewer); run "
                                     "builds the module's next work package"))
        emit.finish(state_path, state, "READY_FOR_REVIEW", review=review, commit=head, checked=checked,
                    **({"reused_checks": reused} if reused else {}), next=then)

    def reopen_unchecked(checked: str) -> None:
        """Sets the work package back to in_progress on the main branch when the tip says Ready for Review or Done
        without the script's record, and the script's checks have just failed it. A builder set that status before
        2.1.0, and in Thrum such a work package stayed on the main branch for three hours after its checks failed,
        while other builders rebased onto it."""
        try:
            at_tip = done_when.find(old_names.upgrade_doc(json.loads(repository.show(worktree, checked,
                                                                                     layout.done_rel(prof,
                                                                                                     stem)) or "")),
                                                                                                     mid)
        except (ValueError, SystemExit):
            return
        if at_tip.get("status") not in ("ready_for_review", "done"):
            return

        def change(tree):
            path = tree / layout.done_rel(prof, stem)
            doc = json.loads(path.read_text())
            m = done_when.find(doc, mid)
            if m.get("status") not in ("ready_for_review", "done"):
                return []
            m["status"] = "in_progress"
            helpers.write_json(path, doc)
            return [layout.done_rel(prof, stem)]
        ok, _ = landing.loop_write(worktree, prof, key, change,
                                   f"orchestrate: {stem} {mid} back to in_progress: the script's checks failed")
        if ok:
            state["reopened"] = checked

    def continue_from_plan(why: str) -> None:
        if host == "codex" and state.get("thread") and codex_desktop.goal_status(state["thread"]) == "active":
            codex_desktop.codex_goal_activate(state["thread"], "paused")
        emit.finish(state_path, state, "WAITING", reason=why, continue_run=True,
                    next=commandline.next_cmd(again, "lead",
                                              "start from the current plan; the previous worktree keeps its work"))

    def reconsider_plan(fetch: bool = True) -> None:
        if result_files.newer_install():
            continue_from_plan(routine_steps.UPGRADE_STOP)
        if why := inbox.maintenance_pending(worktree, key):
            continue_from_plan(why)
        try:
            ref = repository.tip(worktree, prof, fetch=fetch)
        except helpers.TipError:
            return
        paths = [layout.done_rel(prof, stem), layout.record_rel(prof, stem), layout.design_rel(prof, stem)]
        if ref != start_tip and repository.git(worktree, "diff", "--quiet", start_tip, ref, "--",
                                               *paths).returncode == 1:
            if why := inbox.build_plan_changed(worktree, prof, ref, key, mid, authorised_hash, proj[key]):
                continue_from_plan(why)

    if a.message and not getattr(a, "checks_only", False):
        inbox.save_build_message(worktree, key, mid, a.message)
        a.message = None
        again = run_again(a, stem, worktree)
    reconsider_plan()

    def wait_for_quiet() -> None:
        waiting_since = None

        def drain_jobs() -> None:
            nonlocal waiting_since
            waiting_since = time.time()
            background_jobs.stop_run_jobs(runtime.LIVE)

        building.quiet_wait(worktree, before_wait=drain_jobs)
        if waiting_since is not None:
            state["progress_at"] += time.time() - waiting_since
        if runtime.STOP.is_set():
            emit.finish(state_path, state, "PAUSED")

    wait_for_quiet()
    # A work package whose work is already merged, with every item passing, is checked before any builder turn. That is
    # a merge that finished after the run had stopped (in Thrum a builder's merge, run in the background, pushed after
    # its turn was stopped, and the run reported a failure), or a work package a builder set Ready for Review before
    # 2.1.0, or a run started again after the checks failed.
    script_note, reasons = "", []
    if done_when.passing(work_package) == len(work_package["items"]) and repository.is_ancestor(worktree, "HEAD",
                                                                                                start_tip) and \
            not repository.git(worktree, "status", "--porcelain").stdout.strip():
        reasons = check_and_record(work_package, done)
        state["not_ready_reasons"] = "; ".join(reasons)
        ran = any("` exited " in r or "` timed out" in r for r in reasons)
        script_note = not_ready_message(state["not_ready_reasons"],
                                        repository.loop_dir(worktree) / "verify" / stem.upper() if ran else None)
    else:
        # The branch may have been rebased since `start_tip` was read, onto a tip with newer records of the script's.
        base = repository.git(worktree, "merge-base", "HEAD", repository.base_ref(prof)).stdout.strip()
        if base and (found := item_checks.states_set(worktree, prof, base)):
            # a branch from before 2.1.0: its builder set the status in a commit that hasn't merged
            script_note = item_checks.state_refusal(found, old_branch=True)
        if getattr(a, "checks_only", False):
            reasons = [script_note] if script_note else []
            if repository.git(worktree, "status", "--porcelain").stdout.strip():
                reasons.append("the worktree has uncommitted or untracked files; commit, remove or ignore them")
            if not repository.is_ancestor(worktree, "HEAD", start_tip) and not script_note:
                reasons.append(f"HEAD is not on {repository.base_ref(prof)} yet; merge with `python3 {config.LOOP} "
                               f"merge --worktree .`")
            if done_when.passing(work_package) < len(work_package["items"]):
                reasons.append("items not yet pass: " + ", ".join(i["id"] for i in work_package["items"]
                                                                  if i.get("builder_result") != "pass"))
            state["not_ready_reasons"] = "; ".join(reasons)
    if getattr(a, "checks_only", False):
        # nothing passed: the checks failed, or the work isn't merged with every item passing yet
        emit.finish(state_path, state, "CHECKS_FAILED", reasons=reasons, next=commandline.next_cmd(
            run_again(a, stem, worktree) + " --checks-only", "lead",
            "the builder fixes what `reasons` names and merges, then runs the checks again"))
    if behind:
        script_note = behind + ("\n\n" + script_note if script_note else "")
    elif (runtime.EMIT_EXTRA.get("worktree") or {}).get("how") == "resumed" and not repository.is_ancestor(worktree,
                                                                                                           start_tip,
                                                                                                           "HEAD"):
        script_note = ("The earlier worktree was restored after the preceding work landed. Its edits are still here. "
                       f"Save them and bring this branch onto {repository.base_ref(prof)} before relying on the "
                       f"changes there."
                       + ("\n\n" + script_note if script_note else ""))
    if recovery_note:
        script_note = recovery_note + ("\n\n" + script_note if script_note else "")

    # `run` again carries on, as the app's play button would: after a pause, and after a block the lead has cleared
    # (the work package is runnable again, so a goal left `blocked` would only end every resumed turn as BLOCKED). This
    # holds on the headless path too: the script pauses the goal itself when a builder stops Blocked, and `pause`
    # stops the turn, so a goal left paused would end the run as PAUSED before its first turn. If the goal can't be
    # set active again, the run carries on in a new session rather than report a pause nobody asked for.
    if host == "codex" and state.get("thread") and codex_desktop.goal_status(state["thread"]) in ("paused", "blocked") \
            and not codex_desktop.codex_goal_activate(state["thread"]):
        new_session(f"the goal of session {state['thread']} was paused and couldn't be set active again")
    resume_retried = False
    registry.loop_note(accepting_messages=True)
    while True:
        reconsider_plan(fetch=False)
        checkouts.prune_idle_trees(worktree)
        # Checked before every turn, because a long run fills its session turn by turn.
        if resumable and state.get("thread") and (why := building.stale_session(state)):
            new_session(why)
        status = codex_desktop.goal_status(state.get("thread")) if host == "codex" else None
        if status in ("usage_limited", "budget_limited"):
            moved = routed_away()
            emit.finish(state_path, state, "HOST_FAILED", reason=f"goal {status}", next=limit_next(status, moved),
                        **({"host_failover": True} if moved and status == "usage_limited" else {}))
        if status == "paused" or runtime.STOP.is_set():
            emit.finish(state_path, state, "PAUSED")
        # Wait before reading the inbox, so a message sent during a quiet window reaches the upcoming turn.
        wait_for_quiet()
        reconsider_plan(fetch=False)
        before_messages = a.message
        queued = inbox.build_messages(worktree, key, mid)
        if queued:
            a.message = "\n\n".join(filter(None, [a.message, *(note for _, note in queued)]))
        first = state.get("thread") is None or not resumable
        feedback = (proj[key]["record"]["work_packages"].get(mid) or {}).get("human_feedback") or []
        told = helpers.text_hash(json.dumps(feedback, sort_keys=True))
        new_feedback = bool(feedback) and (first or told != state.get("feedback_told"))  # new, or more came in
        if first:
            lead = a.message or ("This continues earlier work on the same work package; the files show where it got to."
                                 if state["turns"] and not resumable else "")
            earlier = prompts.earlier_handoff(worktree, prof, stem, mid)
            if script_note:
                earlier += f"\nFrom the script:\n{script_note}\n"
                script_note = ""
            if state["turns"] and resumable:  # a new session on a work package an earlier session worked on
                earlier += building.earlier_session_note(worktree, done_when.find(done_when.load_done(worktree, stem,
                                                                                                      prof), mid),
                                                         state.get("last_exit"), a.turn_timeout_hours,
                                                         repository.base_ref(prof), mid,
                                                         state.get("stopped_turn"))
            a.message = None
            prompt = prompts.build_prompt(host, headless, prof, stem, mid, done_when.find(done_when.load_done(worktree,
                                                                                                              stem,
                                                                                                              prof),
                                                                                                              mid),
                                          lead=lead, feedback=feedback if new_feedback else None, earlier=earlier,
                                          rules=rules)
        else:
            if script_note:
                a.message = script_note + (f"\n\nFrom the lead:\n{a.message}" if a.message else "")
                script_note = ""
            now_done = done_when.find(done_when.load_done(worktree, stem, prof), mid)
            facts = building.resume_facts(worktree, now_done, state.get("last_exit"), a.turn_timeout_hours,
                                          short=bool(a.message), base=repository.base_ref(prof),
                                          stop=state.get("stopped_turn"))
            prompt = (a.message + ("\n\n" + facts if facts else "")) if a.message else \
                f"Carry on with {mid}." + building.open_items(now_done) + (" " + facts if facts else "")
            a.message = None
            # A resumed turn may follow a compaction that dropped the first prompt. An active Codex goal already
            # re-sends its objective each turn, so only a thread without one gets the restatement; the user's rules
            # may postdate the goal, so they go every time.
            if status != "active":
                prompt += "\n\n" + (prompts.binding(prof, "build", mid, work_package, layout.done_rel(prof, stem),
                                                    rules=rules,
                                              headless=headless, lead_spoke=True)[0] if queued else restate)
            elif rules:
                prompt += "\n\n" + prompts.human_rules_line(rules)
        if new_feedback:
            if not first:
                prompt += "\n\n" + prompts.feedback_note(feedback, mid, layout.record_rel(prof, stem))
            state["feedback_told"] = told
        registry.loop_note(step=f"builder turn {runtime.LIVE.get('turns', 0) + 1}" + (" (a new session)" if first
                                                                                      and state["turns"] else ""))
        code, session, message, err, seen = agent_turns.run_turn(host, prof, model, effort, worktree, prompt,
                                                                 None if first else state["thread"], timeout_s,
                                                                 title=titles.session_title(worktree, stem,
                                                                                            f"{mid} build"))
        state["stopped_turn"] = dict(runtime.TURN_STOP)
        if not runtime.TURN_STOP:
            state.pop("stopped_turn")
        resumed_from = None if first else state.get("thread")
        failed_launch = routing.launch_failure(err, code)
        if resumable:
            if first:
                state["version"] = config.VERSION  # the version that started this session
                state["basis"] = building.session_basis()  # what it was given, which decides when it must start again
            state["thread"] = (resumed_from or session) if failed_launch == "transient" else session
            telemetry.note_thread(worktree, host, state["thread"], "build", titles.session_title(worktree, stem,
                                                                                                 f"{mid} build"))
        state.update(runtime.TURN_SIZE)
        state["turns"] += 1
        # A turn stopped at the turn limit (124) is a long turn, not a failing host: in Thrum two in a row stopped
        # runs as "quota, sign-in or outage". The stall and budget checks below still end a run that gets nowhere.
        state["failed_turns"] = state["failed_turns"] + 1 if code not in (0, 124, 130) else 0
        state["last_exit"] = code
        state["path"] = runtime.SESSION_PATH.get("path")
        if runtime.TURN_USAGE:
            state["usage"] = token_usage.add_usage(state.get("usage"), runtime.TURN_USAGE)
        if runtime.LIVE.get("quiet_interrupted") and not runtime.STOP.is_set():
            registry.loop_note(quiet_interrupted=False)
            a.message = before_messages  # the interrupted turn may have missed these
            state_path.write_text(json.dumps(state, indent=2))
            if waited := background_jobs.wait_for_merges(worktree):
                state["waited_for_merge"] = waited
            wait_for_quiet()
            # Interrupting a Codex app turn pauses its goal. The same run and checkout carry on.
            if (host == "codex" and session and codex_desktop.goal_status(session) == "paused"
                and not codex_desktop.codex_goal_activate(session)):
                new_session("the goal paused for the quiet window couldn't be set active again")
            continue
        # A resume that failed before its turn started (no tokens) gets one try in a new session before the run
        # stops HOST_FAILED: in Thrum the lead restarted runs with --fresh 15 times for this, mostly sessions the
        # Codex app had started that `codex exec` couldn't resume.
        if resumed_from and code not in (0, 124, 127,
                                         130) and not failed_launch and not runtime.STOP.is_set() and not resume_retried and \
                not any(runtime.TURN_USAGE.get(k) for k in token_usage.TOKEN_KEYS):
            resume_retried = True
            new_session(f"resuming session {resumed_from} failed before its turn started"
                        + (f": {err.strip().splitlines()[-1][:300]}" if err.strip() else ""))
            a.message = before_messages
            state_path.write_text(json.dumps(state, indent=2))
            continue
        if code != 127 and not failed_launch:  # a failed launch may not have received the queued messages
            for path, _ in queued:
                path.unlink(missing_ok=True)
        state_path.write_text(json.dumps(state, indent=2))

        if runtime.STOP.is_set() or code == 130:
            emit.finish(state_path, state, "PAUSED", **({} if runtime.STOP.is_set() else {"reason": err.strip()}))
        if failed_launch == "transient" and state["failed_turns"] == 1:
            a.message = before_messages
            if new_feedback:
                state.pop("feedback_told", None)
            continue
        if failed_launch or (resumable and state["thread"] is None) or state["failed_turns"] >= 2:
            moved = routed_away()
            reason = launching.floor_reason(host, code, err)
            if failed_launch:
                a.message = before_messages
                if a.message and not moved and settings.route_role(prof, "build"):
                    inbox.save_build_message(worktree, key, mid, a.message)
            fields = routing.NoRoute({"why": reason}).fields if not moved and failed_launch and settings.route_role(prof, "build") else {
                "reason": reason, "next": floor_next(moved, failed_launch == "model"), **({"host_failover": True} if moved else {})}
            emit.finish(state_path, state, "HOST_FAILED", exit_code=code, stderr=err, **fields)
        bad, seen_now = launching.pin_check(host, state.get("thread"), seen, model, effort)
        state["observed"] = launching.still_observed(state.get("observed"), seen_now)
        if bad:
            emit.finish(state_path, state, "WRONG_MODEL_OR_EFFORT", mismatches=bad[:5], next=model_next(bad))
        status = codex_desktop.goal_status(state["thread"]) if host == "codex" else None
        if host == "codex":
            state["goal"] = status or "none"  # whether the builder created its goal; without one, turns restate
        if status in ("usage_limited", "budget_limited"):
            moved = routed_away()
            emit.finish(state_path, state, "HOST_FAILED", reason=f"goal {status}", next=limit_next(status, moved),
                        **({"host_failover": True} if moved and status == "usage_limited" else {}))
        if status == "paused":
            emit.finish(state_path, state, "PAUSED")
        # A `merge` the builder started in the background can outlast its turn. The run waits for it rather than
        # judge a half-merged worktree: in Thrum one pushed after its turn was stopped, and the run reported a
        # failure (P3).
        if waited := background_jobs.wait_for_merges(worktree):
            state["waited_for_merge"] = waited
        if runtime.STOP.is_set():
            emit.finish(state_path, state, "PAUSED")
        reconsider_plan()
        done = done_when.load_done(worktree, stem, prof)
        if behind and asks(done) != authorised_hash:  # the builder hasn't brought its branch onto the tip yet
            emit.finish(state_path, state, "INVALID", problems=[
                f"this worktree's copy of {mid}'s definitions still isn't the authorised one at "
                f"{repository.base_ref(prof)}: "
                "the builder hasn't rebased its branch onto the new plan files"], next=commandline.next_cmd(
                    again, "lead", "only the builder can settle that rebase, because it conflicts outside the plans "
                                   "folder or has uncommitted work; `run` starts it again with the same instructions"))
        behind = ""
        if problems := done_when.validate(done, key):
            emit.finish(state_path, state, "INVALID", problems=problems[:20], next=planner_next(problems))
        try:
            upstream = landing.loop_versions(worktree, layout.done_rel(prof, stem), start_tip, repository.tip(worktree,
                                                                                                              prof))
        except helpers.TipError:
            upstream = []
        if problems := done_when.delta_problems(baseline, done, "build", mid, upstream):
            emit.finish(state_path, state, "INVALID", problems=problems[:20] + [
                "only the builder's own fields may change during a run; if a planner changed the file, start the "
                "builder again"], next=planner_next(problems))
        current = done_when.find(done, mid)
        moved, state["reflog"] = worktrees.own_progress(worktree, state["reflog"], prof["plans"])
        now_passing = done_when.passing(current)
        if now_passing > state["passing"] or moved:
            state["progress_at"] = time.time()
        marks = building.work_marks(worktree, current)
        changed_anything = moved or marks != state.get("marks")
        state.update(passing=now_passing, head=repository.head_commit(worktree), marks=marks)

        word = headless_turns.report_word(message)
        if now_passing == len(current["items"]):
            reasons = check_and_record(current, done)
        else:
            reasons = ["items not yet pass: " + ", ".join(i["id"] for i in current["items"]
                                                           if i.get("builder_result") != "pass")]
        state["not_ready_reasons"] = "; ".join(reasons)
        if word == "DONE" or status == "complete":
            state["not_ready_turns"] += 1
            if state["not_ready_turns"] >= 3:
                emit.finish(state_path, state, "CHECKS_FAILED", reasons=reasons, next=stuck_next(
                    "the builder said it had finished three times, and the script's checks disagreed", reasons,
                    message))
        if word == "DONE" or now_passing == len(current["items"]):
            ran = any("` exited " in r or "` timed out" in r for r in reasons)
            a.message = not_ready_message(state["not_ready_reasons"],
                                          repository.loop_dir(worktree) / "verify" / stem.upper() if ran else None)
        if word in ("BLOCKED", "NEEDS_CONTEXT"):
            state["reports"] += 1
            named, what = headless_turns.blocked_report(headless_turns.report_line(message))
            # A block with a reason (or a missing fact) is one no further build turn can change, so the run stops on
            # the first report. A plain BLOCKED keeps one more turn while the goal is active: in Thrum that turn
            # sometimes found a way round.
            if named or broken_main_seen() or status != "active" or state["reports"] >= 2:
                stop_blocked(named, what or "see the builder's report", message)
        else:
            state["reports"] = 0
        # A headless run can't do items that need access or hardware. Once they are all that is left, the run stops
        # Blocked on them, for a visible run while the user is at the machine; nobody is asked to confirm anything.
        if headless and building.open_needs(current, what_next.HELD_BY_SOMEONE) and all(
                i.get("builder_result") == "pass" for i in current["items"]
                if (i.get("needs") or {}).get("type") not in what_next.HELD_BY_SOMEONE):
            stop_blocked(None, "", message)
        # A turn that changed nothing and reported nothing is a progress update, not work. After STALL_TURNS of
        # them in a row (each answered with the open items), the script stops rather than nudging forever.
        state["idle"] = 0 if (changed_anything or word) else state.get("idle", 0) + 1
        if state["idle"] >= building.STALL_TURNS:
            still = [i["id"] for i in current["items"] if i.get("builder_result") != "pass"]
            emit.finish(state_path, state, "STALLED", turns=state["idle"], open=still, report=helpers.tail(message,
                                                                                                           1500),
                        next=stuck_next(f"{state['idle']} turns in a row changed nothing and reported nothing",
                                        reasons, message))
        if status == "blocked":
            named, what = headless_turns.blocked_report(headless_turns.report_line(message))
            if word not in ("BLOCKED", "NEEDS_CONTEXT"):
                # Codex ended the goal as blocked, but the builder's last line is ordinary prose, so it isn't the block
                what = ("Codex ended the goal as blocked, and the builder's last message named no block; read its "
                        "report for what it was doing. Its last line: " + helpers.sentence(what)[:300])
            stop_blocked(named, what or "the Codex goal is blocked", message)
        # Only when the lead asked for the stop. A builder can be hours into something real, such as a merge it is
        # waiting on, and the supervisor tells the lead about a quiet builder, who can read what it is doing.
        if a.no_progress_hours is not None and time.time() - state["progress_at"] > a.no_progress_hours * 3600:
            emit.finish(state_path, state, "NO_PROGRESS_FOR_HOURS", hours=a.no_progress_hours, next=stuck_next(
                f"no new item passed and the builder made no commit of its own for {a.no_progress_hours:g} hours",
                reasons, message))
