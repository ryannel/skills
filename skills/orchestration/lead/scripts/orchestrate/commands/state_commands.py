"""The commands that read or set a project's state: ready, status, next, settings and more."""
from __future__ import annotations

import argparse
import json
import re
import os
import signal
import subprocess
import time
from pathlib import Path

from orchestrate import config
from orchestrate import terms
from orchestrate import helpers
from orchestrate import runtime
from orchestrate import commandline
from orchestrate import repository
from orchestrate.plans import layout
from orchestrate import evidence
from orchestrate.plans import old_names
from orchestrate import settings
from orchestrate.plans import done_when
from orchestrate import holds
from orchestrate.plans import record_file
from orchestrate import worktrees
from orchestrate import registry
from orchestrate.hosts import routing
from orchestrate.hosts import launching
from orchestrate import prompts
from orchestrate import building
from orchestrate.merge import checkouts
from orchestrate import main_branch_checks
from orchestrate import status_md
from orchestrate.merge import landing
from orchestrate import adoption
from orchestrate import what_next
from orchestrate import cleanup
from orchestrate import supervisor
from orchestrate.results import emit


def cmd_ready(a: argparse.Namespace) -> None:
    worktree = Path(a.worktree).resolve()
    prof = settings.profile(worktree, missing_ok=True)
    empty = {"can_start": [], "waiting": [], "ready_for_review": [], "design_not_approved": [], "blocked": [], "in_progress_elsewhere": [],
             "finished": [], "invalid": [], "parked": []}
    if not_yet := settings.unplanned(worktree):
        try:
            ref = repository.tip(worktree, prof)
        except helpers.TipError:
            ref = None
        key = "behind" if not_yet.get("behind") else "unplanned"
        emit.emit("READY", tip=ref, **empty, **{key: not_yet["reason"]}, next=not_yet["next"])
    ref, proj = record_file.read_project(worktree, prof)
    held, mine = holds.holds(worktree), repository.me(worktree)
    out = {"tip": ref, **empty}
    steps = []
    folder = Path(repository.git_common_dir(worktree)) / "orchestrate"
    for key in sorted(proj):
        step = record_file.next_step(key, proj, held, mine)
        steps.append(dict(step))
        if step["status"] == "finished" and registry.run_holder(folder, step["module"].upper()) is None:
            checkout = repository.loop_dir(worktree) / "verify" / key
            if str(checkout) in runtime._TREE_HOLDS:
                checkouts.release_verify_tree(worktree, checkout)
            elif checkout.exists():
                cleanup.cleanup_remove(worktree, {"kind": "checkouts", "path": str(checkout)})
        if what_next.step_key(step) in ("waiting:for_diagnosis", "waiting:for_planning",
                                        "blocked:too_many_failed_reviews",
                                        "blocked:needs_quiet", "can_start"):
            # not the builder's, or the run that starts one
            step["next"] = what_next.next_for(step, worktree, prof, proj)
        status = step.pop("status")
        if status != "parked":
            out[status].append(step)
        for m in (proj[key]["doc"] or {}).get("work_packages", []):
            if isinstance(m, dict) and m.get("id") and m.get("status") == "parked" and m.get("park_reason"):
                out["parked"].append({"module": proj[key]["stem"], "work_package": m["id"],
                                      "name": m.get("name", ""), "reason": m["park_reason"],
                                      "stored_status": "parked"})
    if ahead := what_next.plan_ahead(worktree, prof, ref, proj):
        out["plan_ahead"] = ahead
    if gone := worktrees.finished_worktrees(worktree, prof, [s["module"] for s in out["finished"]
                                                             if registry.run_holder(folder,
                                                                                    s["module"].upper()) is None]):
        out["worktrees_removed"] = gone
    drift = what_next.plan_drift(worktree, prof, ref)
    out.update(what_next.drift_fields(drift, worktree,
                                      what_next.can_start_next(out["can_start"]) if out["can_start"] else
                                      what_next.nothing_ready_next(steps, worktree, prof, proj, ahead)))
    out.update(settings.profile_note(drift, prof))
    if found := status_md.table_warnings(worktree, prof, ref, [e["stem"] for e in proj.values()]):
        out["module_table"] = found
    emit.emit("READY", **out)  # emit fits each work package's `next` as it does the result's own


def cmd_status(a: argparse.Namespace) -> None:
    worktree = Path(a.worktree).resolve()
    prof = settings.profile(worktree, missing_ok=True)
    folder = Path(repository.git_common_dir(worktree)) / "orchestrate"
    checkouts.prune_idle_trees(worktree)
    records = {r["pid"]: r for r in registry.live_loops(clean=False, processes=False)[0] if r.get("registered")}

    def running(name: str) -> str:
        """`, running …` when a live loop in this repository holds `name`'s run lock."""
        pid = registry.run_holder(folder, name)
        if pid is None:
            return ""
        rec = records.get(pid)
        if not rec:
            return f"; running (pid {pid})"
        v = registry.loop_view(rec)
        what = " ".join(x for x in (v["role"], v["work_package"] if v["role"] != "plan" else None, v["host"]) if x)
        turn = f", turn {v['turns'] + 1} running for {helpers.ago(v['turn_running_s'])}" \
            if v.get("turn_running_s") is not None else ""
        return (f"; running: {what}, pid {pid}, {v['turns']} turns done{turn}, last activity "
                f"{helpers.ago(v['idle_s'])} ago")

    if planner := running(registry.PLAN_LOCK):
        print("planner" + planner)
    for module in registry.module_planners(worktree):
        if planner := running(registry.plan_lock(module)):
            print(f"planner for {module}" + planner)
    for n, rec in enumerate(registry.planners_waiting(worktree), 1):
        print(f"planner waiting, {n} in line: {rec.get('task') or 'no task'}, pid {rec['pid']}, waiting "
              f"{helpers.ago(round(time.time() - (rec.get('started_at') or time.time())))}")
    if not_yet := settings.unplanned(worktree):
        lead = "Bring it up with" if not_yet.get("behind") else "Plan it with"
        reason = f"{not_yet['reason'][0].upper()}{not_yet['reason'][1:]}."
        print(f"{reason} {lead}:\n  {not_yet['next']['command']}" if not_yet["next"]["command"] else reason)
        return
    ref, proj = record_file.read_project(worktree, prof)
    drift = what_next.plan_drift(worktree, prof, ref)
    if getattr(a, "format", "text") == "md":  # the user's page, as the script commits it, plus what hasn't merged here
        print(status_md.status_page(worktree, prof, ref, proj, drift["uncommitted"] + drift["unmerged"]), end="")
        return
    if drift["uncommitted"] or drift["unmerged"]:
        fields = what_next.drift_fields(drift, worktree)
        print(f"{fields['unmerged_plans']['note']}; merge them with `{fields['next']['command']}`")
    if note := settings.profile_note(drift, prof):
        print(note["settings_differ"])
    for warning in status_md.table_warnings(worktree, prof, ref, [e["stem"] for e in proj.values()]):
        print(f"warning: {warning}")
    for stray in adoption.stray_plans(worktree, prof):
        print(f"warning: {stray} is a plan file outside {prof['plans']}, where no agent looks for plans; a planner "
              "moves what still matters into a module's PLAN.md or LOG.md and deletes it")
    if not proj:
        print(f"no modules planned at {repository.base_ref(prof)} yet (no done-when files under {prof['plans']})")
    keys = [a.module.upper()] if a.module else sorted(proj)
    for key in keys:
        if key not in proj:
            print(f"{a.module}: not planned at the main branch's tip" + running(key))
            continue
        e, step = proj[key], record_file.next_step(key, proj, holds.holds(worktree), repository.me(worktree))
        print(f"{e['stem']}: {step['status']}" + (f": {step['reason']}" if step.get("reason") else "") +
              (f" ({step['work_package']})" if step.get("work_package") else "") + running(key))
        for problem in e["problems"] or step.get("problems", []):
            print(f"  invalid: {problem}")
        if what_next.step_key(step) == "waiting:for_diagnosis":
            print(f"  {step['work_package']} failed review {helpers.plural(step.get('failed_reviews', 0), 'time')}, "
                  f"{record_file.repeat_words(step['failed_reviews_with_repeat'])}; a planner looks at it before any "
                  f"more building:\n"
                  f"    {what_next.next_for(step, worktree, prof, proj)['command']}")
        if e["problems"]:
            continue
        for m in e["doc"]["work_packages"]:
            flags, state = [], m.get("status")
            if state == "not_started" and any(
                    r.get("role") == "build" and str(r.get("module") or "").upper() == key and
                    r.get("work_package") == m["id"] and r.get("builder_slot") is not False for r in records.values()):
                state = "in_progress"
                flags.append("building now; the main branch still says not_started")
            if record_file.recorded_done(m, e["record"]):
                flags.append("in the record")
            elif m["id"] == step.get("work_package"):
                if step["status"] == "can_start" and state in ("done", "ready_for_review"):
                    # the builder's file says so, but the script hasn't checked it yet; `run` checks it
                    state = f"{state}, unchecked"
                    flags.append("the script hasn't checked this yet; `run` checks it")
                else:
                    flags.append(step["status"].replace("_", " ").replace("human", "user") +
                                 (f": {step['reason'].replace('_', ' ').replace('human', 'user')}" if step.get("reason") else ""))
                if step.get("depends_on"):
                    flags.append("on " + ", ".join(step["depends_on"]))
                if step.get("blocked"):
                    flags.append(step["blocked"].get("what") or step["blocked"]["reason"])
            reviews = (e["record"]["work_packages"].get(m["id"]) or {}).get("reviews") or []
            if reviews:
                flags.append(f"last review {reviews[-1]['verdict']} {reviews[-1].get('at', '')}".strip())
            print(f"  {m['id']}\t{state}\tfailed_reviews={m.get('failed_reviews', 0)} "
                  f"with_repeat={m.get('failed_reviews_with_repeat', 0)}\t{done_when.passing(m)}/{len(m['items'])} pass"
                  f"\t{m.get('name', '')}" + ("\t" + "; ".join(flags) if flags else ""))


def within_design_next(worktree: Path, prof: dict, ref: str, stem: str, m: dict, change: str) -> dict:
    """Route a lead-confirmed split or trim through a planner, respecting the design and reserved decisions."""
    if m.get("status") != "blocked" or record_file.blocked_of(m)["reason"] not in (*terms.REPLAN_LIFTS,
                                                                                   "too_many_failed_reviews"):
        raise SystemExit("error: --within-design applies to a Blocked work package awaiting context, a dependency, "
                         "or a decision after failed reviews")
    record = json.loads(repository.show(worktree, ref, layout.record_rel(prof, stem)) or "{}")
    design = helpers.text_hash(repository.show(worktree, ref, layout.design_rel(prof, stem)))
    if not record_file.design_ok(record, design) or m["id"] in (record["design"].get("items_owed") or []):
        raise SystemExit("error: --within-design needs an approved design at the main branch's tip")
    if not record_file.authorised(m, record):
        raise SystemExit("error: --within-design needs authorised work package definitions")
    mid = m["id"]
    reserved = (prof["bounds"].get("Human decides") or "").strip()
    goal = ("Split the work into work packages that can each be proved and reviewed" if change == "split" else
            "Trim the work package to what its approved design requires")
    task = (f"Unblock {stem} {mid}. {goal}. Keep the approved design, user requirements and quality bar. "
            "Use the latest review and the builder's handoff to identify what this plan must still cover. "
            "If the change would alter the approved design or drop a user requirement, leave the plan as it is "
            "and report the decision needed."
            + (f" The user keeps these decisions for themselves: {reserved}. If the change falls under one, leave the "
               "plan as it is and report the decision needed." if reserved else ""))
    question = f"May the lead {change} {stem} {mid} within its approved design?"
    ask = commandline.loop_cmd("human", "ask", "--id", f"{change}-{stem}-{mid}", "--module", stem, "--work-package",
                               mid, "--worktree", worktree, "--asked", question)
    # Whether the change is one the user reserved takes reading the line, so the lead decides, with the line in hand.
    return commandline.next_cmd(commandline.loop_cmd("plan", "--worktree", worktree, *commandline.module_args(stem),
                                                     "--kind", "change", "--task", task),
                                "lead",
                                f"the lead confirmed an in-design {change} can unblock {stem} {mid}; a planner writes it"
                                + (f". The project's Human decides line reads \"{reserved}\": if this {change} falls "
                                   "under it, run `alternative` to ask the user instead, and give their answer to a "
                                   "planner once they decide" if reserved else ""),
                                decides="lead", **({"alternative": ask} if reserved else {}))


def cmd_next(a: argparse.Namespace) -> None:
    worktree = Path(a.worktree).resolve()
    prof = settings.profile(worktree)
    stem = layout.module_stem(worktree, prof, a.module)
    ref = None
    try:  # the count at the main branch's tip, where the review was merged, rather than this worktree's older copy
        ref = repository.tip(worktree, prof)
        doc = json.loads(repository.show(worktree, ref, layout.done_rel(prof, stem)) or "")
    except (helpers.TipError, json.JSONDecodeError, SystemExit):
        ref = None
        doc = done_when.load_done(worktree, stem, prof)
    work_package = done_when.find(doc, a.work_package)
    counts = {k: int(work_package.get(k, 0) or 0) for k in terms.COUNTS}
    if marked := record_file.planner_findings(work_package):
        counts["findings"] = marked
    action = "too_many_failed_reviews" if work_package.get("status") == "blocked" and \
        record_file.blocked_of(work_package)["reason"] == "too_many_failed_reviews" else record_file.escalation_of(work_package)
    if action in ("diagnosis", "too_many_failed_reviews"):  # for the planner or the user, rather than the builder's findings
        then = what_next.escalation_next(action, stem, work_package["id"], counts, worktree, prof)
        message = (what_next.diagnosis_task(stem, work_package["id"], counts, prof,
                                            worktree) if action == "diagnosis" else
                   then["why"])
    else:
        message = prompts.FINDINGS_TEMPLATE.format(work_package=work_package["id"], module=stem,
                                                   evidence=prof["evidence"])
        then = what_next.escalation_next(action, stem, work_package["id"], counts, worktree,
                                         prof) if action != "none" else None
    if change := getattr(a, "within_design", None):
        if not ref:
            raise SystemExit("error: can't check the approved design at the main branch's tip")
        then = within_design_next(worktree, prof, ref, stem, work_package, change)
        message = then["why"]
    emit.emit("ESCALATION", module=stem, work_package=work_package["id"], **counts, action=action, message=message,
              **({"next": then} if then else {}))


def agent_settings(prof: dict) -> dict:
    """The model and effort each kind of agent gets on each host when the lead names neither, with where each came
    from, as `resolve` would choose them."""
    out = {}
    for host in (*config.BUILT_IN_HOSTS, *prof.get("hosts", {})):
        for role, kind in (("plan", "planner"), ("build", "builder"), ("review", "reviewer"),
                           ("design", "design reviewer")):
            model, effort = settings.role_setting(prof, role, host)
            host_model = prof["models"].get(host)
            out.setdefault(host, {})[kind] = {
                "model": model or host_model or None,
                "model_from": "a line for this kind of agent" if model else
                              (f"the {host} model" if host_model else "the command's --model"),
                "effort": effort or ("high" if role == "plan" else prof["effort"]),
                "effort_from": "a line for this kind of agent" if effort else
                               ("the planners' default" if role == "plan" else "the Effort line or its default")}
    return out


def cmd_settings(a: argparse.Namespace) -> None:
    worktree = Path(a.worktree).resolve()
    if a.template:
        print(settings.SETTINGS_TEMPLATE, end="")
        return
    if a.set:
        return settings_set(a, worktree)
    if not_yet := settings.unplanned(worktree):
        try:  # where the vision and scope document, glossary and plans go on a new project, from the defaults
            paths = {"paths": settings.settings_paths(worktree, settings.profile(worktree, missing_ok=True))}
        except (SystemExit, KeyError, OSError):
            paths = {}
        emit.emit("ERROR", planned=False, problems=[not_yet["reason"]], next=not_yet["next"], **paths,
                  **({"behind": not_yet["behind"]} if not_yet.get("behind") else {}))
    # the copy every other command reads: the main branch's, when this one is only behind it
    prof = settings.profile(worktree, strict=True, flat_ok=True, old_ok=True, read_tip=True)
    text = settings.settings_at_tip(worktree, (worktree / config.PROFILE_FILE).read_text())
    if layout.flat_modules(worktree, prof["plans"]):
        prof["flat_layout"] = old_names.flat_refusal(worktree, prof["plans"])[len("error: "):]
    if old := old_names.old_names_here(worktree, prof["plans"]):
        prof["old_names"] = old_names.old_names_refusal(worktree, old)[len("error: "):]
    host = (a.host or routing.default_host(prof)).lower()
    prof.pop("model")  # the Codex model, kept for its flags; `agents` gives each host's
    prof["exclusive_resources"] = prof.pop("exclusive resources")
    found = launching.instruction_warnings(worktree, launching.cli_version("claude")) if host == "claude" else []
    found += [w for role in launching.ROLE_SKILLS for w in launching.skill_warnings(host, worktree, role)]
    found += launching.browser_warnings(worktree) if host == "codex" else []
    emit.emit("SETTINGS", read_from=runtime.EMIT_EXTRA.pop("settings_read_from",
                                                           None) or str(worktree / config.PROFILE_FILE),
              **prof, defaulted=sorted(k for k in settings.PROFILE_FIELDS if not evidence.profile_value(text, k)),
              host_when_none_named=routing.default_host(prof), agents=agent_settings(prof),
              paths=settings.settings_paths(worktree, prof),
              preflight={"host": host, "warnings": found})


def settings_set(a: argparse.Namespace, worktree: Path) -> None:
    """`settings --set LABEL VALUE --said TEXT`: sets one line of ORCHESTRATE.md on the main branch, in a commit of
    its own carrying the user's words, merged as the script merges plan files (pushed under `Merge: push`). Settings
    are the user's choices, so it refuses inside a session the script started, and wants their words."""
    label, value = a.set
    shown = "; ".join(line.strip() for line in value.splitlines() if line.strip())
    if os.environ.get("ORCHESTRATE_ROLE"):
        raise SystemExit("error: settings --set records the user's choice, so the lead runs it, not a session the "
                         "script started")
    if not (a.said or "").strip():
        raise SystemExit("error: --set needs --said with the user's words, as they gave them in chat")
    prof = settings.profile(worktree, strict=True)
    wrote, reads = [], {}

    def change(tree):
        before = (tree / config.PROFILE_FILE).read_text()
        after = settings.set_setting_line(before, label, value)
        if after == before:
            return []
        wrote.append(config.PROFILE_FILE)
        (tree / config.PROFILE_FILE).write_text(after)
        try:
            now = settings.profile(tree, strict=True, read_tip=False)
        except SystemExit as e:
            (tree / config.PROFILE_FILE).write_text(before)
            raise settings.SettingRefused(str(e)) from None
        if check := re.fullmatch(r"main-branch check (\S+)", label.strip(), re.IGNORECASE):
            reads.update(now["main_checks"].get(check.group(1)) or {})
        elif label.strip().lower() == "routing":
            reads.update(routing.routing_now(now, worktree))
        elif (line := evidence.profile_value(after, label)) is not None and line != value.strip():
            reads["value"] = line
        return [config.PROFILE_FILE]

    try:
        ok, detail = landing.loop_write(worktree, prof, "_settings", change,
                                        f"Settings: {label}: {shown}"[:200] + f"\n\nThe user said: {a.said.strip()}",
                                        trailer=False)
    except settings.SettingRefused as e:
        main_branch_checks.own_status("REFUSED", 1, label=label, value=value, problems=[str(e)])
    if not ok:
        main_branch_checks.own_status("FAILED", 1, label=label, value=value, detail=detail)
    main_branch_checks.own_status("SAVED" if wrote else "NOTHING", 0, label=label, value=value, commit=detail,
                                  **({"reads_as": reads} if reads else {}),
                                  **({} if wrote else {"detail": "the main branch's settings already say this"}))


def cmd_builders(a: argparse.Namespace) -> None:
    """The working number of builders is the lead's to set, since the lead sees what the machine and the work can
    take; the user's most on the Builders line caps it. In Thrum the lead saw ten builders overload the Mac and asked
    the user for six for six hours, unanswered, because only the user could change the settings line."""
    worktree = Path(a.worktree).resolve()
    prof = settings.profile(worktree)
    path = repository.loop_dir(worktree) / building.BUILDERS_FILE
    changed = None
    if a.clear:
        path.unlink(missing_ok=True)
        changed = "cleared"
    elif a.set is not None:
        if a.set < 0:
            emit.emit("REFUSED",
                      problems=["--set takes a nonnegative number of builders; --clear removes the working number"])
        if not (a.why or "").strip():
            emit.emit("REFUSED", problems=["--why says what the number is for, such as the machine's load or a timing "
                                           "that needs a quiet machine, so the user and a later lead can read it"])
        path.parent.mkdir(parents=True, exist_ok=True)
        helpers.write_atomic(path, {"count": a.set, "why": a.why.strip(), "at": helpers.now()})
        changed = "set"
    loops, _ = registry.live_loops(repository.repository_of(repository.git_common_dir(worktree)), clean=False)
    most, working = prof.get("builders"), building.working_builders(worktree)
    emit.emit("BUILDERS", most=most, working=working or None, limit=building.builder_limit(worktree, prof),
              running=len(routing.builder_runs(loops)), waiting_for_a_slot=len(building.slot_waiters(loops)),
              **({"changed": changed} if changed else {}),
              **({"capped": f"the working number {working['count']} is past the user's most, {most}, so {most} holds"}
                 if working and most and working["count"] > most else {}))


def cmd_loops(a: argparse.Namespace) -> None:
    repo = None
    if worktree := (getattr(a, "worktree", None) or getattr(a, "repo", None)):
        where = Path(worktree).resolve()
        if subprocess.run(["git", "-C", str(where), "rev-parse"], capture_output=True).returncode != 0:
            raise SystemExit(f"error: {where} is not in a git repository")
        repo = repository.repository_of(repository.git_common_dir(where))
    loops, removed = registry.live_loops(repo)
    views = [registry.loop_view(r) for r in loops]
    if a.json:
        print(json.dumps({"runs": views, "cleaned": removed}, indent=2))
        return
    print(f"{len(views)} run{'' if len(views) == 1 else 's'} going" + (f" in {repo}" if repo else "") +
          (f"; cleared {len(removed)} file{'' if len(removed) == 1 else 's'} left by runs that died" if removed
           else ""))
    shown = object()
    for v in views:
        if v["repository"] != shown:
            shown = v["repository"]
            print(f"\n{Path(shown).name} ({shown})" if shown else "\nrepository not known")
        print(registry.loop_line(v))


def cmd_pause(a: argparse.Namespace) -> None:
    common = repository.git_common_dir(Path(a.worktree).resolve())
    folder = Path(common) / "orchestrate"
    if not a.module:  # the user stopping everything: the supervisor would otherwise start the builders again
        supervisor.stop_supervisor(Path(a.worktree).resolve(), "user")
    names = [a.module.upper()] if a.module else [p.name[len("run-"):-len(".lock")] for p in folder.glob("run-*.lock")]
    # A `run` or `plan` running its steps holds no run lock between steps, nor while its planner or reviewer works, so
    # it is stopped itself; it passes the stop on to the step it is running, and starts no other.
    try:
        loops = registry.live_loops(repository.repository_of(common), clean=False, processes=False)[0]
    except Exception:
        loops = []
    parents = {r["pid"]: (r.get("module") or "plan").upper() for r in loops if r.get("role") == "steps"
               and (not a.module or (r.get("module") or "").upper() == a.module.upper())}
    stepping = {r["pid"]: r.get("steps_parent") for r in loops}
    targets = [(name, pid) for pid, name in parents.items()]
    for name in names:
        pid = registry.run_holder(folder, name)  # reads only, so a run starting now isn't turned away
        if pid is not None and stepping.get(pid) not in parents and pid not in parents:
            targets.append((name, pid))
    paused = []
    cutoff = time.time() - 7 * 86400
    for mark in (folder / "pause-requests").glob("*.json"):
        try:
            if mark.stat().st_mtime < cutoff:
                mark.unlink(missing_ok=True)
        except FileNotFoundError:
            continue
    by_pid = {r["pid"]: r for r in loops}
    for name, pid in targets:
        mark = registry.pause_request(folder, pid)
        if pid in by_pid:
            mark.parent.mkdir(parents=True, exist_ok=True)
            helpers.write_atomic(mark, {"started_at": by_pid[pid].get("started_at"),
                                        **({} if a.module else {"whole_repository": True})})
        try:
            os.kill(pid, signal.SIGTERM)
            paused.append({"run": name, "pid": pid})
        except ProcessLookupError:
            mark.unlink(missing_ok=True)
            continue
    if paused:
        emit.emit("PAUSED", paused=paused, note="each run named stops its turn and ends with its own PAUSED result")
    emit.emit("NOTHING", paused=[], note=f"no run of {a.module.upper()} was going" if a.module else
              "no run was going in this repository")


def cmd_unblock(a: argparse.Namespace) -> None:
    """Puts a Blocked work package back to In Progress at the main branch's tip, and says to run the module next. With no
    --work-package it takes the module's one Blocked work package, since a module builds its work packages in order and
    rarely has two."""
    worktree = Path(a.worktree).resolve()
    prof = settings.profile(worktree, strict=True)
    stem = layout.module_stem(worktree, prof, a.module)
    chosen = [a.work_package]
    retry = getattr(a, "retry_reason", None)
    if retry is not None and (not retry.strip() or os.environ.get("ORCHESTRATE_ROLE") not in (None, "", "lead")):
        raise SystemExit("error: --retry-reason needs a lead's changed approach within existing authority")

    def change(t):
        path = t / layout.done_rel(prof, stem)
        doc = json.loads(path.read_text())
        if not chosen[0]:
            blocked = [m["id"] for m in doc["work_packages"] if m.get("status") == "blocked"]
            if not blocked:
                raise SystemExit(f"error: {stem} has no blocked work package at the main branch's tip")
            if len(blocked) > 1:
                raise SystemExit(f"error: {stem} has {len(blocked)} blocked work packages ({', '.join(blocked)}); "
                                 "name one with --work-package")
            chosen[0] = blocked[0]
        mid = chosen[0]
        m = done_when.find(doc, mid)
        if m.get("status") != "blocked":
            raise SystemExit(f"error: {mid} is {m.get('status')}, not blocked")
        reason = record_file.blocked_of(m)["reason"]
        written = [layout.done_rel(prof, stem)]
        if retry is not None and reason != "too_many_failed_reviews":
            raise SystemExit(f"error: --retry-reason applies only to a stop after repeated failed reviews. {mid} is "
                             f"blocked for another reason: unblock it without --retry-reason, and tell the builder what "
                             "cleared the block with the `run --message` that follows")
        if reason == "too_many_failed_reviews":
            record = landing.record_in(t, prof, stem, doc)
            entry = record_file.entry(record, mid)
            if not retry or not record_file.lead_retry_allowed(m, entry):
                raise SystemExit(f"error: {mid} needs a supported recovery decision. A lead may use --retry-reason "
                                 "for a changed approach after a review-count stop; planner findings and reserved "
                                 "user decisions need their owner. `human reopen` remains available for the user's decision")
            design = helpers.text_hash((t / layout.design_rel(prof, stem)).read_text()
                                       if (t / layout.design_rel(prof, stem)).exists() else None)
            if not record_file.authorised(m, record) or not record_file.design_ok(record, design) or \
                    mid in ((record.get("design") or {}).get("items_owed") or []):
                raise SystemExit("error: a lead retry needs authorised items and an approved current design")
            stamp = helpers.now()
            entry.setdefault("lead_recoveries", []).append({"at": stamp, "why": retry.strip(),
                "counts": record_file.counts_of(m), "after": len(entry.get("reviews") or [])})
            entry["counted_from"], entry["counted_after"] = stamp, len(entry.get("reviews") or [])
            entry.pop("too_many_failed_reviews", None)
            m.update(failed_reviews=0, failed_reviews_with_repeat=0, diagnoses=0)
            helpers.write_json(t / layout.record_rel(prof, stem), record)
            written.append(layout.record_rel(prof, stem))
        if reason == "needs_quiet":
            raise SystemExit(f"error: {mid} needs a quiet window. Use run --quiet --work-package {mid}")
        if reason == "needs_human_feedback":
            raise SystemExit(f"error: {mid} is Blocked: Needs User Feedback. Ask the user, then record "
                             "their reply with `human feedback`, which unblocks it")
        m["status"] = "in_progress"
        m.pop("blocked", None)
        helpers.write_json(path, doc)
        return written
    ok, detail = landing.loop_write(worktree, prof, stem, change,
                                    f"orchestrate: unblock {stem} {a.work_package or ''}".strip())
    mid = chosen[0]
    if not ok:
        emit.emit("SCRIPT_FAILED", module=stem, **({"work_package": mid} if mid else {}),
                  reason=f"the script couldn't unblock {mid or 'the work package'}: {detail}",
                  next=commandline.next_cmd(commandline.loop_cmd("unblock", "--module", stem, *(["--work-package",
                                                                                                 mid] if mid else []),
                                                                 "--worktree", str(worktree),
                                                                 *(["--retry-reason", retry] if retry else [])), "lead",
                                                                 "the record didn't merge; run it again"))
    message = (prompts.FINDINGS_TEMPLATE.format(work_package=mid, module=stem, evidence=prof["evidence"])
               + f"\nThe lead chose this changed approach within the existing scope and authority: {retry}"
               if retry else None)
    emit.emit("UNBLOCKED", module=stem, work_package=mid, commit=detail, next=commandline.next_cmd(
        commandline.loop_cmd("run", "--module", stem, "--worktree", str(worktree),
                            *(["--message", message] if message else [])), "lead",
        f"{mid} is In Progress again at the main branch's tip; run the module to carry on, with --message for what "
        "the builder should know"))
