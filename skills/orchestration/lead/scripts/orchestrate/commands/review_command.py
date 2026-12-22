"""The `review` command, which starts a reviewer and keeps its review."""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import time
from pathlib import Path

import observability_model

from orchestrate import terms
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
from orchestrate import registry
from orchestrate import history_copy
from orchestrate.hosts import headless_turns
from orchestrate.hosts import routing
from orchestrate.hosts import launching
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
from orchestrate import routine_runner
from orchestrate.commands import plan_command


REVIEW_LINE = re.compile(r"^(PASS|FAIL)\s+([A-Za-z0-9_.-]+)\b|^(DESIGN OK|DESIGN CHANGES)\b")


def review_once(a: argparse.Namespace, locked: bool = False) -> dict:
    """Runs one review, work package or design, and returns its result instead of printing it. `locked` means the
    caller (a `run` doing an owed design review) already holds the module's run lock. The reviewer writes its review
    straight into the working folder, so a review that isn't counted (invalid, stopped, or not merged) is taken back
    out of it, leaving the review that was there before."""
    undo: list = []
    extras = dict(runtime.EMIT_EXTRA) if locked else None
    try:
        out = review_turn(a, locked, undo)
        if locked and runtime.EMIT_EXTRA.get("routed") != extras.get("routed"):
            out["routed"] = runtime.EMIT_EXTRA.get("routed")
    except BaseException:
        for step in undo:
            step()
        raise
    finally:
        if locked:
            runtime.EMIT_EXTRA.clear()
            runtime.EMIT_EXTRA.update(extras)
    if out.get("result") != "REVIEWED":
        for step in undo:
            step()
    return out


def put_back(path: Path, text: str | None) -> None:
    """Puts the file at `path` back to `text`, or removes it when there was none."""
    try:
        if text is None:
            path.unlink(missing_ok=True)
        elif not path.exists() or path.read_text(errors="replace") != text:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
    except OSError:
        pass


def review_turn(a: argparse.Namespace, locked: bool, undo: list) -> dict:
    """`review_once`'s work. It adds to `undo` what takes an uncounted review back out of the working folder."""
    worktree = Path(a.worktree).resolve()
    prof = settings.profile(worktree, strict=True)
    role = "design" if a.work_package == "design" else "review"
    preferred = avoid = None
    if not a.host and prof.get("review_host"):  # the settings' Review host, against whoever made what's judged
        builder, rec = routing.default_host(prof), {}
        try:
            rec = json.loads(repository.show(worktree, repository.base_ref(prof), layout.record_rel(prof,
                                                                                                    layout.stem_at_tip(worktree, prof, a.module)))
                             or "{}")
        except (json.JSONDecodeError, SystemExit):
            pass
        if a.work_package == "design":  # whoever wrote the plan, when the script knows
            author = (rec.get("planner") or {}).get("host")
            if not settings.route_role(prof, role):
                preferred = routing.design_review_host(prof, rec, builder)
        else:  # whoever built it
            ready = record_file.ready_record((rec.get("work_packages") or {}).get(a.work_package))
            author = ready.get("host") or builder
            if not settings.route_role(prof, role):
                preferred = routing.review_host(prof, author)
        if prof.get("review_host") == "other":
            avoid = author
    try:
        host, model, effort = launching.resolve(a, prof, role, preferred, avoid, module=a.module,
                                                work_package=a.work_package)
    except routing.NoRoute as e:
        return _result("HOST_FAILED", module=a.module, work_package=a.work_package, **e.fields)
    before = list(runtime.WARNINGS)
    launching.preflight(host, worktree, "review")
    if locked:  # keep the build's loader warnings beside the review's
        runtime.WARNINGS[:] = list(dict.fromkeys(before + runtime.WARNINGS))
    stem = layout.stem_at_tip(worktree, prof, a.module)
    key, mid, design = stem.upper(), a.work_package, a.work_package == "design"
    info = dict(host=host, model=model, effort=effort, module=stem, work_package=mid)
    if not locked:
        plan_command.wait_for_maintenance(worktree)
    if not locked and not registry.run_lock(worktree, key):
        who = registry.run_holder_info(worktree, key)
        waiting = (locks.take_file_lock(repository.loop_dir(worktree) / f"design-review-{key}.lock")
                   if design and who.get("role") == "build" else None)
        if not waiting:
            return _result("IN_PROGRESS_ELSEWHERE", **info,
                           by="another run on this repository" + locks.holder_text(who),
                           **({"holder": who} if who else {}))
        runtime._HELD.append(waiting)
        registry.loop_register(worktree, "review", **info, waiting_for="the builder's turn to finish")
        while not registry.run_lock(worktree, key):
            if runtime.STOP.is_set():
                return _result("PAUSED", **info, reason="stopped while waiting for the builder's turn")
            time.sleep(plan_command.PLANNER_POLL_S)
    processes.install_stop()
    if locked:  # a design review inside `run`: the same process, doing a review for now
        registry.loop_note(role="review", work_package=mid, host=host, model=model, effort=effort)
    else:
        registry.loop_register(worktree, "review", module=stem, work_package=mid, host=host, model=model, effort=effort)
    building.quiet_wait(worktree)
    if runtime.STOP.is_set():
        return _result("PAUSED", **info, reason="stopped while waiting for a quiet window to end")
    try:
        ref = repository.tip(worktree, prof)
    except helpers.TipError as e:
        return _result("SCRIPT_FAILED", **info, reason=str(e), **({"next": e.next} if getattr(e, "next", None) else {}))
    proj = record_file.project(worktree, prof, ref)
    if key not in proj or proj[key]["problems"]:
        return _result("INVALID", **info, problems=(proj.get(key) or {}).get("problems") or ["not planned at the tip"])
    done_path = layout.done_rel(prof, stem)
    review_path = f"{prof['evidence']}/{stem}/" + ("design-review.md" if design else f"{mid}-review.md")
    rec = proj[key]["record"]
    moved_note = ""
    if design:
        start, before_doc = ref, proj[key]["doc"]
    else:
        if not a.commit:
            a.commit = (record_file.ready_record(rec["work_packages"].get(mid) or {}) or {}).get("commit")
            if not a.commit:
                return _result("INVALID", **info, problems=[f"{mid} has no Ready for Review record, so there is no "
                                                            "commit to review; pass --commit"])
        r = repository.git(worktree, "rev-parse", "--verify", "--quiet", f"{a.commit}^{{commit}}")
        if r.returncode != 0:
            return _result("INVALID", **info, problems=[f"commit {a.commit} doesn't exist here"])
        start = r.stdout.strip()
        if not repository.is_ancestor(worktree, start, ref):
            return _result("INVALID", **info,
                           problems=[f"{start[:12]} isn't on {repository.base_ref(prof)}, so it isn't merged"])
        def migrated(c: str) -> bool:
            text = repository.show(worktree, c, done_path)
            try:
                return text is not None and not old_names.old_names_in_doc(json.loads(text))
            except json.JSONDecodeError:
                return True
        moved_note = ""
        if not migrated(start):  # made Ready for Review before `migrate` moved the plan files or renamed them
            moved = next((c for c in repository.git(worktree, "rev-list", "--reverse", "--ancestry-path",
                                                    f"{start}..{ref}")
                          .stdout.split() if migrated(c)), None)
            if moved:
                runtime.WARNINGS.append(f"{mid} was made Ready for Review at {start[:12]}, before `migrate` brought "
                                        f"{done_path} to its current place and names; reviewed at {moved[:12]}, the "
                                        f"first "
                                        "commit where it has them")
                moved_note = (f"\nThe builder made {mid} Ready for Review at {start[:12]}. After that, the script's "
                              f"`migrate` commit {moved[:12]} moved or renamed the plan files, so you are on "
                              f"{moved[:12]}. Anything that move broke, such as links to the old paths, isn't the "
                              "builder's doing; to see the builder's own work, compare with "
                              f"`git show {start[:12]}`.\n")
                start = moved
        try:
            before_doc = old_names.upgrade_doc(json.loads(repository.show(worktree, start, done_path) or ""))
            under_review = done_when.find(before_doc, mid)
        except (json.JSONDecodeError, SystemExit):
            return _result("INVALID", **info, problems=[f"{mid} can't be read from {done_path} at {start[:12]}"])
        at_tip = next((m for m in proj[key]["doc"]["work_packages"] if m["id"] == mid), {})
        if at_tip.get("status") != "ready_for_review":
            return _result("INVALID", **info, problems=[f"{mid} is {at_tip.get('status')} at the tip; only a "
                                                        "work package that is Ready for Review is reviewed"])
        if not record_file.design_ok(rec, proj[key]["design"]) or mid in ((rec.get("design") or {}).get("items_owed") or []):
            return _result("DESIGN_NOT_APPROVED", **info,
                           next=what_next.next_for({"module": stem, "status": "design_not_approved"},
                                                   worktree, prof, proj))
        if not record_file.ready_current(rec["work_packages"].get(mid)):
            # In Thrum a merge that outlived its turn left a work package Ready for Review with no record, and its
            # reviewer, told nothing about the checks, ran the test command itself for 35 minutes (P3).
            why = (f"{mid} is Ready for Review at the main branch's tip, but the script has no record that its checks "
                   "passed: a builder set the status itself, as builders did before 2.1.0, or its merge finished after "
                   "the run had stopped. `run` runs the checks in the module's worktree. If they pass, it writes the "
                   "record and the review can start; if not, it sets the work package back to in_progress and resumes "
                   "the builder")
            return _result("INVALID", **info, problems=[why], next=commandline.next_cmd(
                commandline.loop_cmd("run", "--module", stem, "--worktree", str(worktree)), "lead", why))
        if under_review.get("status") != "ready_for_review":
            # The builder's commit has the work package in progress, and the script set Ready for Review in a later
            # commit of its own, after its checks. The reviewer works there, where the status and the work agree.
            set_at = next((c for c in repository.git(worktree, "log", "--reverse", "--format=%H", "--ancestry-path",
                                                     f"{start}..{ref}", "--", done_path).stdout.split()
                           if record_file.state_at(worktree, c, done_path, mid) == "ready_for_review"), None)
            if not set_at:
                return _result("INVALID", **info, problems=[
                    f"{mid} is {under_review.get('status')} at {start[:12]}, and no later commit on "
                    f"{repository.base_ref(prof)} sets it to Ready for Review; review the commit the result named"])
            moved_note += (f"\nThe builder's work ends at {start[:12]}. The script ran its checks after that and set "
                           f"{mid} Ready for Review in {set_at[:12]}, which is where you are. To see the builder's own "
                           f"work, compare with `git show {start[:12]}`.\n")
            start = set_at
            before_doc = old_names.upgrade_doc(json.loads(repository.show(worktree, start, done_path) or ""))
            under_review = done_when.find(before_doc, mid)
        authorised = (rec["work_packages"].get(mid) or {}).get("definitions")
        if old_names.definitions(under_review) != authorised:
            # A later `migrate` (3.0.1 wording, 3.0.2 IDs) rewrote the definitions and restamped the record, so the
            # work package matches its authorisation only from that commit on. The reviewer works there.
            later = [line.split("\t", 1)[0] for line in repository.git(
                worktree, "log", "--reverse", "--format=%H%x09%s", "--ancestry-path", f"{start}..{ref}", "--",
                done_path).stdout.splitlines() if line.partition("\t")[2].startswith((old_names.MIGRATE_SUBJECTS,
                                                                                      old_names.RENAME_SUBJECT))]
            for c in later:
                try:
                    doc_there = old_names.upgrade_doc(json.loads(repository.show(worktree, c, done_path) or ""))
                    there = done_when.find(doc_there, mid)
                except (json.JSONDecodeError, SystemExit):
                    continue
                if there.get("status") == "ready_for_review" and old_names.definitions(there) == authorised:
                    before_doc = doc_there
                    moved_note += (f"\nA later `migrate` or `rename` commit, {c[:12]}, renamed words in {mid}'s items, so you "
                                   f"are on {c[:12]}, the first commit where they match their authorisation. To see "
                                   f"the builder's own work, compare with `git show {start[:12]}`.\n")
                    start, under_review = c, there
                    break
        if old_names.definitions(under_review) != authorised:
            return _result("INVALID", **info, problems=[f"{mid}'s definitions at {start[:12]} aren't the authorised ones"])
    try:
        tree = checkouts.verify_tree(worktree, stem, start)
    except helpers.TipError as e:
        return _result("SCRIPT_FAILED", **info, reason=str(e))
    # The earlier review is kept beside the new one before the reviewer starts, since the reviewer writes over it.
    latest = evidence.evidence_file(worktree, prof, review_path)
    before_review = latest.read_text(errors="replace") if latest.is_file() else None
    kept = None
    if before_review is not None and before_review.strip():
        had = set(latest.parent.iterdir())
        kept = f"{prof['evidence']}/{what_next.keep_review(evidence.evidence_root(worktree), latest)[0]}"
        made = set(latest.parent.iterdir()) - had  # a new copy, and the copy of the captures folder
        undo.append(lambda: [shutil.rmtree(p, ignore_errors=True) if p.is_dir() and not p.is_symlink()
                             else p.unlink(missing_ok=True) for p in made])
    undo.append(lambda: put_back(latest, before_review))
    captures = review_path[:-len(".md")]
    feedback = (rec["work_packages"].get(mid) or {}).get("human_feedback") if not design else None
    e_ = rec["work_packages"].get(mid) or {}
    judged = [d for d in e_.get("diagnoses") or [] if d.get("who") == "reviewer"
              # only a judgement on the reviews the counts still cover
              and (d.get("at") or "") >= what_next.counted_since(e_)]
    changed, any_change = done_when.design_changes(worktree, rec, done_path, proj[key]["doc"], layout.design_rel(prof,
                                                                                                                 stem),
                                                   repository.show(worktree, start, layout.design_rel(prof,
                                                                                                      stem)),
                                                   layout.plan_rel(prof, stem),
                                                   repository.show(worktree, start, layout.plan_rel(prof, stem))
                                                   ) if design else ("", None)
    # A planner given the findings since that review may have judged the design right as it stands; then the review
    # goes ahead, and the reviewer reads the planner's task and log beside the unchanged design.
    planner_since = any((task.get("at") or "") > ((rec.get("design") or {}).get("at") or "~")
                        for task in rec.get("tasks") or [])
    if design and any_change is False and (rec.get("design") or {}).get("verdict") == "changes" and \
            not planner_since and not (getattr(a, "brief", None) and a.brief != rec["design"].get("brief")):
        why = (f"nothing in {stem}'s items, design or plan has changed since its design review asked for changes "
               f"({rec['design'].get('review')}), so a new review would only repeat it; the planner hasn't acted yet")
        return _result("INVALID", **info, problems=[why], next=design_review_next(
            {"verdict": "DESIGN CHANGES", "review": rec["design"].get("review")}, stem, worktree, prof))
    tasks = (f"The tasks planners were given for this module, whole and verbatim, are in "
             f"{layout.record_rel(prof, stem)} "
              "under `tasks`, oldest first. Some are the lead's or the script's own words, such as re-plan tasks. "
              "If a task disagrees with the vision and scope document, follow the document the user approved."
              if design and rec.get("tasks") else "")
    round_no = len(record_file.design_changes_in_a_row(rec)) + 1 if design else 0
    rounds = (f"This is design review {round_no} since the last independent approval. "
              "Judge whether the design meets the agreed outcome; the number of earlier reviews is not evidence "
              "for approval or rejection." if design else "")
    if design and getattr(a, "brief", None) and a.brief != (rec.get("design") or {}).get("brief"):
        changed = "The lead supplied new criteria. Review the parts of the design they reach, including unchanged parts."
    context = " ".join(x.strip() for x in (changed, tasks, rounds) if x.strip())
    failures = [] if design else routine_steps.failures_for_review(
        worktree, prof, ref, stem, mid, proj, registry.live_loops(
            repository.repository_of(repository.git_common_dir(worktree)), clean=False, processes=False)[0])
    for b in failures:
        moved_note += prompts.main_check_note(mid, b, prof["main_checks"][b["check"]]["command"],
                                              repository.is_ancestor(worktree, start, b["commit"]))
    prompt = prompts.review_prompt(host, prof, stem, mid, start, done_path, review_path,
                                   None if design else under_review, e_,
                                   feedback, judged, moved_note, context, design, tree, getattr(a, "brief", None))
    wanted = ("DESIGN OK", "DESIGN CHANGES") if design else ("PASS", "FAIL")
    try:  # the tip as the turn starts, to check what reaches it while the reviewer works
        launch_tip = repository.tip(worktree, prof)
    except helpers.TipError as e:
        return _result("SCRIPT_FAILED", **info, reason=str(e))
    seen = repository.reflog_size(tree)
    def judge_format(last_line: str) -> dict:
        """The review as the reviewer left it, and what about its form stops the script counting it: the review
        file, the last line, and the done-when file's verdicts and findings."""
        problems: list[str] = []
        review_text = latest.read_text(errors="replace") if latest.is_file() else None
        if not review_text or review_text == before_review:
            problems.append(f"didn't write the review to {review_path}")
        m = REVIEW_LINE.match(last_line.strip("`* "))
        verdict = (m.group(1) or m.group(3)) if m else ""
        after = None
        filled: list[str] = []  # the bookkeeping fields the script worked out for the reviewer
        tally: dict = {}  # the failed review's counts, worked out from its verdicts and findings
        if not design:
            if m and m.group(2) != mid:
                problems.append(f"the last line names {m.group(2)}, but the review was of {mid}")
            try:
                after = json.loads((tree / done_path).read_text())
            except json.JSONDecodeError as e:
                after = None
                problems.append(f"{done_path} isn't valid JSON after the review: {e}")
            if after is not None and verdict in ("PASS", "FAIL"):
                filled = derive_review_fields(after, mid, verdict, review_path)
            if after is not None:
                problems += done_when.validate(after, key) or done_when.delta_problems(before_doc, after, "review", mid)
                reviewed = done_when.find(after, mid) if not done_when.validate(after, key) else None
                if reviewed:
                    verdicts = [i.get("verdict", "") for i in reviewed["items"]]
                    if "" in verdicts:
                        problems.append("every item needs a verdict")
                    if verdict == "PASS" and set(verdicts) != {"pass"}:
                        problems.append("the last line says PASS, but not every verdict is pass")
                    tally = {"fail": verdicts.count("fail"), "could_not_judge": verdicts.count("could_not_judge"),
                             "outside_the_items": sum(1 for f in reviewed.get("findings") or []
                                                      if isinstance(f, dict) and not f.get("item"))}
                    found = reviewed.get("findings") or []
                    if verdict == "FAIL":
                        named = {f.get("item") for f in found if isinstance(f, dict)}
                        unnamed = [i["id"] for i in reviewed["items"] if i.get("verdict") != "pass" and i["id"] not in named]
                        if not found:
                            problems.append("the last line says FAIL, but findings is empty; list each Must Fix "
                                            "with a short name")
                        elif unnamed:
                            problems.append(f"findings names no finding for {', '.join(unnamed)}, which didn't pass")
        return {"problems": problems, "review_text": review_text, "verdict": verdict, "after": after,
                "filled": filled, "tally": tally, "reviewed": reviewed if after is not None and not design else None,
                "found": found if after is not None and not design and reviewed else []}

    def owed(msg: str) -> str | None:
        """None once the reviewer has ended with its verdict, or, for a work package, with Needs Access. A verdict
        whose review or done-when file the script can't count goes back to the same reviewer to repair, since it
        still holds the context of the review, and a fresh review would cost the whole turn again."""
        line = headless_turns.report_line(msg)
        if not design and headless_turns.blocked_report(line)[0] == "needs_access":
            return None
        if not line.startswith(wanted):
            return prompts.FINISH
        slips = judge_format(line)["problems"]
        if not slips:
            return None
        return ("The script can't count your review yet, because of its form: " + "; ".join(slips[:10]) + ". Fix "
                "only these, in the review and the done-when file, and end again with your verdict line. Where the "
                "last line and the item verdicts disagree, decide which is right.")

    out = plan_command.one_session(host, prof, model, effort, tree, prompt, "review", owed,
                                   a.turn_timeout_hours * 3600,
                                   title=titles.session_title(worktree, stem, f"{mid} review"),
                                   restate=prompts.binding(prof, "review", done="" if design else done_path,
                                                           review=f"{review_path} (and files under {captures}/)")[0] +
                                   (f"\n\nThe lead's design criteria:\n{a.brief}" if getattr(a, "brief", None) else ""))
    result = out.pop("result")
    if result == "UNFINISHED" and headless_turns.report_line(out.get("report") or "").startswith(wanted):
        result = "FINISHED"  # it gave its verdict but didn't repair its form; the checks below say what is wrong
    launch = launching.launch_record(host, model, effort, runtime.SESSION_PATH.get("path"), out.pop("observed", None))
    if out.get("usage"):
        launch["usage"] = out["usage"]
    if result != "FINISHED":
        if result == "HOST_FAILED" and routing.launch_failure(out.get("stderr") or "", out.get("exit_code")):
            if latest.is_file() and latest.read_text(errors="replace") != before_review:
                archived, _ = what_next.keep_review(evidence.evidence_root(worktree), latest)
                out["unmerged_review"] = str(evidence.evidence_root(worktree) / archived)
            out.update(plan_command.keep_leftovers(tree, prof, f"{stem} {mid}", actor="reviewer"))
            if plan_command.needs_preservation(tree, start, out):
                out["next"] = plan_command.preserve_before_retry(tree)
            elif moved := routing.failover_host(prof, role, host, worktree,
                                                routing.work_names(worktree, prof, a.module, a.work_package)):
                then = commandline.loop_cmd("review", "--module", stem, "--work-package", mid, "--worktree",
                                            str(worktree),
                                            *([] if design else ["--commit", a.commit]), "--host", moved,
                                            *prompts.review_brief(a))
                out.update(host_failover=True, next=commandline.next_cmd(then, "lead",
                                                                         f"{host} failed; review on {moved}"))
            elif settings.route_role(prof, role):
                out.update(routing_unavailable=True, next=routing.NoRoute({"why": out["reason"]}).fields["next"])
        return _result(result, **info, **out)

    # Check what the reviewer did before anything merges.
    try:
        forged = item_checks.record_tampering(worktree, prof, launch_tip, repository.tip(worktree, prof))
    except helpers.TipError as e:
        return _result("SCRIPT_FAILED", **info, reason=f"the turn can't be checked, so nothing merged: {e}")
    if forged:
        return _result("INVALID", **info, merged=False, problems=[
            f"while this review ran, {helpers.plural(len(forged), 'commit')} without the script's trailer changed a "
            f"record "
            f"file on the tip: {', '.join(forged)}"], session=out.get("session"),
            next=merge_queue.forged_next(worktree, forged, "this review", "Nothing from this review was merged"))
    if made := repository.commits_made(tree, seen):
        return _result("INVALID", **info, merged=False, problems=[
            f"the reviewer committed in its checkout ({helpers.plural(len(made), 'commit')} in its reflog during the "
            f"turn: "
            f"{'; '.join(made[:5])}); a reviewer leaves its verdict uncommitted and the script merges it"],
            session=out.get("session"))  # cmd_review gives the review again, on the other host
    named, what = headless_turns.blocked_report(out["last_line"]) if not design else (None, "")
    if named == "needs_access":
        # In Thrum a reviewer that couldn't reach the Mac's locked screen failed the work package on it, and the builder
        # lost a review to a problem that wasn't in the work (F1). Access is the user's to give, not the builder's.
        probe = prompts.access_probe(tree, prof)
        again_visible = "ORCHESTRATE_VISIBLE=1 " + commandline.loop_cmd(
            "review", "--module", stem, "--work-package", mid, "--commit", a.commit, "--worktree", str(worktree),
            "--host", host)
        if runtime.SESSION_PATH.get("path") == "visible" and probe.get("access_check", {}).get("exit") == 0:
            return _result("BLOCKED", **info, reason="needs_context", what=what, access_probe=probe, merged=False,
                           commit=start, next=commandline.next_cmd(again_visible, "lead",
                               "the project's access check passed. Compare it with the reviewer's failed operation "
                               "and the user's account before retrying"))
        what = status_md.repo_relative(what,
                                       status_md.worktree_roots(worktree)) or "the reviewer couldn't reach the product"
        why = (f"the reviewer of {stem} {mid} couldn't reach the product from its session: {helpers.sentence(what)} "
               f"Nothing "
               "was merged and no review was counted, and the work package is still Ready for Review. The lead runs the "
               "same review again in a visible session while the user is at the machine to unlock or approve it")
        return _result("BLOCKED", **info, reason="needs_access", what=what, merged=False, commit=start,
                       **({"access_probe": probe} if probe else {}),
                       last_line=out["last_line"], session=out.get("session"),
                       **({"usage": out["usage"]} if out.get("usage") else {}),
                       **({"stopped_turn": out["stopped_turn"]} if out.get("stopped_turn") else {}),
                       next=commandline.next_cmd(again_visible, "lead", why,
                           ask=f"The review of {stem} {mid} needs you at the machine: {helpers.sentence(what)} Are you "
                           f"there "
                               "now?", decides="human"))
    # The review and its captures are in the working folder, which git ignores, so the only file a reviewer changes
    # in its checkout is the done-when file.
    allowed = set() if design else {done_path}
    changed = repository.changed_paths(tree, start)
    problems = [f"changed {p}, which a reviewer doesn't own" for p in changed if p not in allowed]
    judged_form = judge_format(out["last_line"])
    problems += judged_form["problems"]
    review_text, verdict, after = judged_form["review_text"], judged_form["verdict"], judged_form["after"]
    filled, tally = judged_form["filled"], judged_form["tally"]
    if problems:
        return _result("INVALID", **info, merged=False, problems=problems[:20], last_line=out["last_line"],
             session=out.get("session"))

    passed = verdict in ("PASS", "DESIGN OK")
    summary = " ".join(observability_model.section(review_text or "", "summary").split("\n\n", 1)[0].split())

    stale: dict = {}
    counts: dict = {}  # the work package's counts as the script left them, read back from `change`

    def change(t):
        stale.clear()
        counts.clear()
        write = []
        doc = json.loads((t / done_path).read_text())
        record = landing.record_in(t, prof, stem, doc)
        if design:
            prev = record.get("design")
            for e_ in ([prev] if prev else []) + list(record.get("design_history") or []):
                if kept and e_.get("review") == review_path:
                    e_["review"] = kept  # the earlier review's file moved beside the new one
            design_at = layout.design_rel(prof, stem)
            read = repository.show(worktree, start, design_at)  # what the reviewer read, not what the tip holds now
            here = (t / design_at).read_text() if (t / design_at).exists() else None
            moved = done_when.changed_items(before_doc, doc) + (["the design document"] if read != here else [])
            entry_ = {"verdict": "ok" if passed else "changes", "review": review_path, "commit": start,
                      "hash": helpers.text_hash(read), "by": "review", **launch, "at": helpers.now(),
                      **({"brief": a.brief} if getattr(a, "brief", None) else {})}
            if moved:  # it judged a plan that has since changed: it merges, listed, but doesn't count
                stale["moved"] = moved
                record.setdefault("design_history", []).append({**entry_, "not_counted": "the plan changed while "
                                                                f"it ran: {', '.join(moved)}"})
                helpers.write_json(t / layout.record_rel(prof, stem), record)
                return write + [layout.record_rel(prof, stem)]
            if prev:  # every design verdict stays listed, so `design_passed` and `report` see them all
                record.setdefault("design_history", []).append(prev)
            record["design"] = entry_
            if passed:  # the reviewer judged these definitions, so a plan revised before review needs no re-plan
                for m in doc["work_packages"]:
                    e = record["work_packages"].get(m["id"])
                    if e and e.get("definitions") != old_names.definitions(m) and not e.get("reviews") \
                            and not e.get("done"):
                        e["definitions"] = old_names.definitions(m)
                        e["authorised"] = {"by": "design review", "review": review_path, "commit": start,
                                           "at": helpers.now()}
        else:
            reviewed, target = done_when.find(after, mid), done_when.find(doc, mid)
            e = record_file.entry(record, mid)
            current_design = helpers.text_hash((t / layout.design_rel(prof, stem)).read_text()
                                               if (t / layout.design_rel(prof, stem)).exists() else None)
            if not record_file.design_ok(record, current_design) or mid in (
                    (record.get("design") or {}).get("items_owed") or []):
                why = "the current design needs approval; this package review cannot accept work under it"
                stale["why"] = why
                if kept:
                    for old in [*(e.get("reviews") or []), *(e.get("uncounted_reviews") or [])]:
                        if old.get("review") == review_path:
                            old["review"] = kept
                e.setdefault("uncounted_reviews", []).append({"verdict": "pass" if passed else "fail",
                    "commit": start, "review": review_path, "not_counted": why, **launch, "at": helpers.now()})
                helpers.write_json(t / layout.record_rel(prof, stem), record)
                return [layout.record_rel(prof, stem)]
            # what failed in the reviews the counts cover; a review recorded before the record kept each one's items falls
            # back to the verdicts the previous review left in the file
            earlier = [r for r in prompts.counted_reviews(e) if r.get("verdict") == "fail"]
            names = {f["name"] for r in earlier for f in r.get("findings") or []}
            items = {i for r in earlier for i, v in (r.get("items") or {}).items() if v != "pass"}
            # a work package counted before the record kept each review's items: its last review's verdicts are still in the file.
            # Not after a reset (failed_reviews 0), when the reviews those verdicts came from no longer count
            counted = under_review.get("failed_reviews", 0)
            if int(counted or 0) > 0 and not any("items" in r for r in earlier):
                items |= {i["id"] for i in under_review["items"] if (i.get("verdict") or "pass") != "pass"}
            found = [] if passed else [dict(f) for f in reviewed.get("findings") or []]  # a pass clears the last review's
            again = record_file.repeats(found, names, items) if not passed else []
            verdicts = {i["id"]: i.get("verdict", "") for i in reviewed["items"]}
            again_items = record_file.items_failed_again(verdicts, found, items) if not passed else []
            for f in found:
                f["repeat"] = f["name"] in again
            target.update(status=reviewed["status"], findings=found)
            if not found:
                target.pop("findings", None)
            by_id = {i["id"]: i for i in reviewed["items"]}
            for i in target["items"]:
                i["verdict"], i["review"] = by_id[i["id"]].get("verdict", ""), by_id[i["id"]].get("review", "")
            if not passed:
                target["failed_reviews"] = int(target.get("failed_reviews", 0) or 0) + 1
                target["failed_reviews_with_repeat"] = int(target.get("failed_reviews_with_repeat", 0) or 0) + (1 if again or again_items else 0)
                record_file.reset_proof(target, only_failed=True)
                if record_file.escalation_of(target) == "too_many_failed_reviews":
                    # automatic retries stop here; the next action identifies who can decide
                    why = record_file.blocked_after_diagnosis(target)
                    target["status"] = "blocked"
                    target["blocked"] = {"reason": "too_many_failed_reviews", "what": why}
                    e["too_many_failed_reviews"] = {"why": why, "after": e.get("counted_after", 0), "at": helpers.now()}
            counts.update({k: int(target.get(k, 0) or 0) for k in terms.COUNTS},
                          **({record_file.PLANNER_DIAGNOSED: True} if target.get(record_file.PLANNER_DIAGNOSED) else {}),
                          repeated=again, repeated_items=again_items, status=target["status"],
                          **({"findings": record_file.planner_findings(target)} if record_file.planner_findings(target) else {}))
            helpers.write_json(t / done_path, doc)
            write.append(done_path)
            if kept:  # the earlier review's file moved; its record entry follows it
                for old in e.get("uncounted_reviews") or []:
                    if old.get("review") == review_path:
                        old["review"] = kept
                same = [r for r in e.get("reviews") or [] if r.get("review") == review_path]
                if same:
                    same[-1]["review"] = kept
                for r in same[:-1]:  # overwritten before reviews were kept: only git history has them
                    r["review_in_history"] = r.pop("review")
            e.setdefault("reviews", []).append({"verdict": "pass" if passed else "fail", "commit": start,
                                                "review": review_path,
                                                "items": {i["id"]: i.get("verdict", "") for i in reviewed["items"]},
                                                **({"findings": found} if found else {}),
                                                **({"summary": summary} if summary else {}),
                                                **({"main_checks": [b["check"] for b in failures]} if failures else {}),
                                                **launch, "at": helpers.now()})
            if passed:
                e["done"] = {"by": "review", "commit": start, "review": review_path,
                                 "checked": record_file.ready_record(e).get("checked"), "at": helpers.now()}
        helpers.write_json(t / layout.record_rel(prof, stem), record)
        return write + [layout.record_rel(prof, stem)]

    registry.loop_note(step="merging the review")
    ok, landed = landing.loop_write(worktree, prof, key, change, f"orchestrate: review of {stem} {mid}: {verdict}")
    if not ok:
        return _result("INVALID", **info, merged=False,
                       problems=[f"the review was valid but couldn't be merged: {landed}"])
    history_copy.history_review(worktree, review_path, review_text)
    if stale and not design:
        return _result("REVIEWED", **info, verdict=verdict, counted=False, not_counted=stale["why"], commit=start,
                       review=review_path, review_commit=landed, last_line=out["last_line"],
                       session=out.get("session"), **({"usage": out["usage"]} if out.get("usage") else {}),
                       next=commandline.next_cmd(commandline.loop_cmd("review", "--module", stem, "--work-package",
                                                                     "design", "--worktree", str(worktree)),
                                                "lead", stale["why"]))
    if passed and not design:
        holds.drop_hold(worktree, prof, key, mid)
    with_repeat = counts.get("failed_reviews_with_repeat") if counts else None
    # On a FAIL, `next` is the command the counts call for, and `escalation` says what they call for.
    if design and stale:
        why = (f"the plan changed while this design review ran ({', '.join(stale['moved'])}), so its verdict doesn't "
               "count for the plan at the tip: the review is kept and listed, and the design review is still owed")
        return _result("REVIEWED", **info, verdict=verdict, counted=False, not_counted=why, commit=start,
                       review=review_path, review_commit=landed, last_line=out["last_line"],
                       session=out.get("session"), **({"usage": out["usage"]} if out.get("usage") else {}),
                       next=commandline.next_cmd(commandline.loop_cmd("review", "--module", stem, "--work-package",
                                                                      "design", "--worktree",
                                                                      str(worktree), "--host", host,
                                                                      *prompts.review_brief(a)), "lead", why))
    if not passed and not design:
        word = record_file.escalation_of(counts)
        action = what_next.escalation_next(word, stem, mid, counts, worktree, prof)
    elif not passed:
        action = design_review_next({"verdict": verdict, "review": review_path, "line": out["last_line"]}, stem,
                                    worktree, prof)
    else:
        action = after_pass(worktree, prof, key)
    return _result("REVIEWED", **info, verdict=verdict, commit=start, review=review_path, review_commit=landed,
                   failed_reviews_with_repeat=with_repeat,
                   **({"failed_reviews": counts["failed_reviews"], "repeated": counts["repeated"],
                       "repeated_items": counts["repeated_items"], "escalation": word,
                       "found": tally} if not passed and not design else {}),
                   **({"filled": filled} if filled else {}),
                   next=action, last_line=out["last_line"],
                   session=out.get("session"),
                   **({"usage": out["usage"]} if out.get("usage") else {}))


def _result(result: str, **fields) -> dict:
    return {"result": result, **fields}


def derive_review_fields(after: dict, mid: str, verdict: str, review_path: str) -> list[str]:
    """Writes the review's bookkeeping into the done-when file as the reviewer left it, from what the reviewer
    judged: the work package's status (done for PASS, in_progress for FAIL) and each item's `review` pointer, where it
    has none. A reviewer used to write these too, and one slip in them threw the whole review away, though nothing
    it judged was wrong. A reviewer that still writes them gets the same values back. Returns what was filled in."""
    try:
        reviewed = done_when.find(after, mid)
    except (KeyError, TypeError, SystemExit):
        return []
    if not isinstance(reviewed, dict) or not isinstance(reviewed.get("items"), list):
        return []
    filled = []
    status = "done" if verdict == "PASS" else "in_progress"
    if reviewed.get("status") != status:
        filled.append(f"status {status}")
        reviewed["status"] = status
    missing = [i for i in reviewed["items"] if isinstance(i, dict) and not i.get("review")]
    for i in missing:
        i["review"] = review_path
    if missing:
        filled.append(f"the review field of {', '.join(str(i.get('id')) for i in missing)}")
    return filled


def after_pass(worktree: Path, prof: dict, key: str) -> dict:
    """`next` after a passing review: the module's next work package, or that it's finished."""
    try:
        ref = repository.tip(worktree, prof, fetch=False)
        proj = record_file.project(worktree, prof, ref)
        step = record_file.next_step(key, proj, holds.holds(worktree), repository.me(worktree))
    except (helpers.TipError, SystemExit, KeyError) as e:
        return commandline.next_cmd(commandline.loop_cmd("ready", "--worktree", str(worktree)), "lead",
                                    f"see what's ready ({e})")
    if step["status"] == "finished":
        checkouts.release_verify_tree(worktree, repository.loop_dir(worktree) / "verify" / key)
        repo = repository.repository_of(repository.git_common_dir(worktree))
        gone = ("`ready` removes its worktree once nothing in it is unmerged" if prof.get("worktrees") else
                "remove the worktree it was built in once nothing in it is unmerged, since its build output takes "
                "disk the other builders need")
        return commandline.next_cmd(commandline.loop_cmd("ready", "--worktree", repo), "lead",
                                    f"{step['module']} is finished: every work package is Done; {gone}. Start other "
                                    f"ready work")
    return what_next.next_for(step, worktree, prof, proj) or commandline.next_cmd(commandline.loop_cmd("ready",
                                                                                                       "--worktree",
                                                                                                       str(worktree)),
                                                                                                       "lead",
                                                                                  f"{step['module']} is "
                                                                                  f"{step['status']}; see what's ready")


def review_revision_modules(text: str, worktree: Path, prof: dict, ref: str, stem: str) -> list[str]:
    """Other modules named by open Must Fix findings, including path citations in earlier review formats."""
    findings, in_section = [], False
    for line in text.splitlines():
        heading = re.match(r"^\s*#{1,6}\s+(.*)", line)
        labelled = re.match(r"^\s*(?:(?:[-*]|\d+[.)])\s+)?\*{0,2}Must Fix\b", line, re.I)
        other = re.match(r"^\s*(?:(?:[-*]|\d+[.)])\s+)?\*{0,2}(?:Suggestion|Previous Must Fix)\b", line, re.I)
        if heading:
            in_section = bool(re.match(r"Must Fix\b", heading[1], re.I))
        elif labelled:
            in_section = True
        elif other:
            in_section = False
        if in_section:
            findings.append(line)
    explicit = [line.partition(":")[2] for line in findings
                if line.strip().lower().startswith("affected plan files:")]
    found = "\n".join(explicit or findings)
    plans = prof["plans"].rstrip("/")
    start = r"(?:^|[\s(`\[<\"'=,:])"
    root = rf"(?:\./)?{re.escape(plans)}/"
    blob = rf"https?://[^\s)`\]]+/blob/[^/\s]+/{re.escape(plans)}/"
    filenames = "|".join(re.escape(name) for name in (*layout.MODULE_FILES.values(), layout.OLD_RECORD))
    return [mod for mod in layout.modules_at(worktree, prof, ref) if mod.upper() != stem.upper() and re.search(
        rf"{start}(?:{root}|{blob}|\.\./){re.escape(mod)}/(?:{filenames})(?![\w/-]|\.\w)", found)]


def design_review_next(out: dict, stem: str, worktree: Path, prof: dict) -> dict:
    """What follows a design review that didn't say DESIGN OK."""
    wt = str(worktree)
    if out.get("verdict") == "DESIGN CHANGES":
        m = re.search(r"(\d+)\s+must_fix", out.get("line") or "")
        found = f"its {m.group(1)} Must Fix findings" if m else "its Must Fix findings"
        task = f"The design review of {stem} at {out.get('review')} asked for changes, with {found}."
        across, rounds = [], 0
        try:
            ref = repository.tip(worktree, prof, fetch=False)
            text = repository.show(worktree, ref, layout.record_rel(prof, stem))
            rounds = len(record_file.design_changes_in_a_row(json.loads(text))) if text else 0
            if out.get("review"):
                report = evidence.evidence_file(worktree, prof, out["review"])
                across = review_revision_modules(report.read_text(errors="replace"), worktree, prof, ref, stem)
        except (helpers.TipError, ValueError, KeyError, OSError, SystemExit):
            pass
        scope = [] if across else commandline.module_args(stem)
        fields = {"revision_modules": across} if across else {}
        if across:
            task += f" Revise {stem} and {', '.join(across)} wherever those findings call for a plan change."
        if rounds >= record_file.DESIGN_REVIEW_ROUNDS:
            return commandline.next_cmd(commandline.loop_cmd("plan", "--worktree", wt, *scope, "--kind", "revise",
                                                             "--task", task), "lead",
                                        f"{rounds} design reviews have asked for changes. Read the findings and "
                                        "planner's response, then choose a revision or a review with the missing "
                                        "context. The design remains unapproved; only a reserved user decision "
                                        "needs the user.", decides="lead", findings=out.get("review"), **fields)
        return commandline.next_cmd(commandline.loop_cmd("plan", "--worktree", wt, *scope, "--kind", "revise", "--task",
                                                         task), "lead",
                                    "the design review found Must Fix findings; send them to the planner, then review "
                                    "the design "
                                    "again. Report the module only if a Must Fix finding returns after the planner "
                                    "fixed it, or "
                                    "needs a user decision", findings=out.get("review"), **fields)
    host = out.get("host") or routing.default_host(prof)
    return commandline.next_cmd(commandline.loop_cmd("review", "--module", stem, "--work-package", "design",
                                                     "--worktree", wt, "--host",
                                                     routing.other_host(host)), "lead",
                                f"the design review ended {out.get('result')} without a verdict; run it again, on the "
                                f"other host "
                                "if it was the host that failed")


def module_next(worktree: Path, module: str, why: str) -> dict:
    """`next` for a command that was refused before it started anything: the module's next step at the main branch's
    tip, as `ready` works it out, or `ready` itself when that can't be read."""
    try:
        prof = settings.profile(worktree, strict=True)
        ref = repository.tip(worktree, prof)
        proj = record_file.project(worktree, prof, ref)
        key = layout.stem_at_tip(worktree, prof, module).upper()
        step = record_file.next_step(key, proj, holds.holds(worktree), repository.me(worktree))
        then = what_next.next_for(step, worktree, prof, proj)
    except (helpers.TipError, SystemExit, KeyError, ValueError):
        then = None
    if then is None:
        return commandline.next_cmd(commandline.loop_cmd("ready", "--worktree", str(worktree)), "lead",
                                    f"{why}; `ready` says what comes next")
    return {**then, "why": f"{why}; {then['why']}"}


def cmd_review(a: argparse.Namespace) -> None:
    result_files.new_command()
    out = review_once(a)
    result = out.pop("result")
    if result in ("HOST_FAILED", "SCRIPT_FAILED", "INVALID", "WRONG_MODEL_OR_EFFORT") and "next" not in out:
        again = ["review", "--module", out.get("module") or a.module, "--work-package", a.work_package]
        again += [] if a.work_package == "design" else ["--commit", a.commit]
        again += ["--worktree", str(Path(a.worktree).resolve()), *prompts.review_brief(a)]
        if result == "INVALID" and "merged" not in out:
            # The review was refused before any reviewer started, so the same review would be refused again: the
            # module's own next step is what to run, such as `run` for a work package that isn't Ready for Review.
            out["next"] = module_next(Path(a.worktree).resolve(), out.get("module") or a.module,
                                      "nothing merged, and the same review would be refused again")
        elif result == "INVALID":  # the reviewer did what a reviewer doesn't: another reviewer may not
            out["next"] = commandline.next_cmd(commandline.loop_cmd(*again, "--host",
                                                                    routing.other_host(out.get("host") or "codex")),
                                                                    "lead",
                                               "nothing merged; run the review again, on the other host if you can")
        elif a.work_package == "design":
            out["next"] = commandline.next_cmd(commandline.loop_cmd(*again, "--host",
                                                                    routing.other_host(out.get("host") or "codex")),
                                                                    "lead",
                                               "nothing merged; run the review again, on the other host if you can")
        else:  # a work package's reviewer follows the settings' Review host, which never picks the builder's host
            out["next"] = commandline.next_cmd(commandline.loop_cmd(*again), "lead",
                                               "nothing merged; run the review again. Without --host, "
                                               "the settings' Review host picks the reviewer, which keeps it off the "
                                               "builder's host")
    if (out.get("host_failover") or result == "REVIEWED" and (out.get("next")
                                                              or {}).get("revision_modules")) and not runtime.STEPS_PARENT and \
            not getattr(a, "one_step", False) and getattr(a, "command", None) == "review":
        worktree = Path(a.worktree).resolve()
        key = out["module"].upper()
        registry.release_run_lock(worktree, key)
        request = repository.loop_dir(worktree) / f"design-review-{key}.lock"
        for handle in list(runtime._HELD):
            if Path(handle.name) == request:
                runtime._HELD.remove(handle)
                handle.close()
        routine_runner.run_steps(a, sys.argv[1:], first_line=_result(result, **out))
    emit.emit(result, **out)
