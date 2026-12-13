"""The commands that record the user's decisions, and `adopt`."""
from __future__ import annotations

import argparse
import copy
import json
import os
import re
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
from orchestrate import locks
from orchestrate.plans import done_when
from orchestrate import holds
from orchestrate.plans import record_file
from orchestrate import registry
from orchestrate import building
from orchestrate import main_branch_checks
from orchestrate.merge import landing
from orchestrate import adoption
from orchestrate import what_next
from orchestrate.results import emit


def cmd_adopt(a: argparse.Namespace) -> None:
    """Merges plan files left uncommitted, or committed but not merged, so `run` and `ready` can see them, with a
    first ORCHESTRATE.md."""
    worktree = Path(a.worktree).resolve()
    prof = settings.profile(worktree, strict=True)
    if os.environ.get("ORCHESTRATE_ROLE"):
        raise SystemExit("error: adopt can't run inside a session the script started; a planner's files merge through "
                         "`plan`, and a builder's through `merge`")

    def done_with(result: str, code: int = 0, **fields) -> None:
        main_branch_checks.own_status(result, code, **fields)

    try:
        ref = repository.tip(worktree, prof)
    except helpers.TipError as e:
        done_with("FAILED", 1, detail=str(e), **({"next": e.next} if getattr(e, "next", None) else {}))
    drift = what_next.plan_drift(worktree, prof, ref)
    unlanded = sorted(set(drift["uncommitted"]) | set(drift["unmerged"]))
    if a.paths:
        paths = []
        for p in a.paths:
            full = Path(p) if Path(p).is_absolute() else worktree / p
            paths.append(os.path.relpath(os.path.abspath(full), worktree))
        problems = [f"{p} has no change here that the main branch's tip lacks" + (
                        ", only a builder's proof or log, or a copy the tip has since changed; it merges with the "
                        "builder's work when the builder merges" if p in drift["with_work"] else "") for p in paths
                    if p not in unlanded and not adoption.adoptable(prof, worktree, ref, p)]
    else:
        paths, problems = unlanded, []
    if not paths:
        done_with("NOTHING", detail=f"no plan file under {prof['plans']} differs from {repository.base_ref(prof)}" + (
                                        f", other than {', '.join(drift['with_work'][:10])}, which merge with the "
                                        "builder's work: a builder's proof and log, and copies the tip has since "
                                        "changed, which a rebase replaces" if drift["with_work"] else ""),
                  **settings.profile_note(drift, prof), next=adoption.adopted_next(a, worktree, "see what's ready"))
    base = repository.git(worktree, "merge-base", "HEAD", ref).stdout.strip()
    found, authorise, refusal, run_only = adoption.adopt_problems(worktree, prof, ref, base, paths)
    problems += found
    # Hold each module whose definitions adopt will authorise, so no run here starts on it while this merges; the
    # merging re-checks the records too, for a work package set Ready for Review from another clone meanwhile.
    for stem in authorise:
        if not registry.run_lock(worktree, stem.upper()):
            who = registry.run_holder_info(worktree, stem.upper())
            problems.append(f"{stem}: a run holds it{locks.holder_text(who)}, so building on it has begun; the change "
                            "needs a planner turn (`plan`) or the user (`human scope`)")
    if problems:
        done_with("REFUSED", 1, files=paths, problems=problems[:20], **({"next": refusal} if refusal else {}))
    if authorise:  # a record, so a run turned away meanwhile can say who holds the module
        registry.loop_register(worktree, "adopt", module=", ".join(authorise), task="adopt " + ", ".join(paths)[:70])

    def recheck(tree) -> None:
        for stem in authorise:
            rec_path, doc_path = tree / layout.record_rel(prof, stem), tree / layout.done_rel(prof, stem)
            record = json.loads(rec_path.read_text()) if rec_path.exists() else {}
            doc = json.loads(doc_path.read_text()) if doc_path.exists() else {}
            if stem not in run_only and (why := adoption.draft_closed(worktree, prof, doc, record, stem.upper())):
                raise adoption.AdoptRace(f"{stem}: {why} since adopt checked it")

    # The files as they are here, merged through a clean checkout of the tip, as the script merges its own records,
    # so nothing else in this worktree (other edits, other commits) goes with them.
    content = {p: repository.file_here(worktree, p) for p in paths}
    ahead = not repository.is_ancestor(worktree, "HEAD", ref)

    def put_back() -> None:
        for p, data in content.items():
            if data is None:
                (worktree / p).unlink(missing_ok=True)
            else:
                (worktree / p).parent.mkdir(parents=True, exist_ok=True)
                (worktree / p).write_bytes(data)

    # A worktree that isn't ahead of the tip gets its copies set back to HEAD first, so merging can fast-forward
    # the base branch even where it's checked out here; they come back from the tip, or are restored on failure.
    if not ahead:
        in_head = repository.names(repository.git(worktree, "ls-tree", "-r", "-z", "--name-only", "HEAD", "--", *paths))
        if in_head:
            repository.git(worktree, "checkout", "--quiet", "HEAD", "--", *sorted(in_head))
        for p in set(paths) - in_head:
            repository.git(worktree, "rm", "-q", "--cached", "--ignore-unmatch", "--", p)
            (worktree / p).unlink(missing_ok=True)

    def change(tree):
        recheck(tree)
        for p, data in content.items():
            if data is None:
                (tree / p).unlink(missing_ok=True)
            else:
                (tree / p).parent.mkdir(parents=True, exist_ok=True)
                (tree / p).write_bytes(data)
        return paths

    def authorise_change(tree):
        recheck(tree)
        written = []
        for stem in authorise:
            doc = json.loads((tree / layout.done_rel(prof, stem)).read_text())
            record = json.loads((tree / layout.record_rel(prof, stem)).read_text())
            try:
                tip_doc = json.loads(repository.file_at(worktree, ref, layout.done_rel(prof, stem)) or "null")
            except json.JSONDecodeError:
                tip_doc = None
            adoption.authorise_doc(doc, record, {"by": "adopt", "why": adoption.ADOPT_WHY, "files": paths[:20],
                                                 "at": helpers.now()},
                                   before=tip_doc)
            record.pop("planner", None)  # these definitions came from outside a planner turn
            helpers.write_json(tree / layout.done_rel(prof, stem), doc)
            helpers.write_json(tree / layout.record_rel(prof, stem), record)
            written += [layout.done_rel(prof, stem), layout.record_rel(prof, stem)]
        return written

    message = a.message or f"Adopt plan file{'s' if len(paths) > 1 else ''}: " + \
        ", ".join(Path(p).name for p in paths)[:200]
    try:
        try:
            ok, landed = landing.loop_write(worktree, prof, "_adopt", change, message, trailer=False)
        except adoption.AdoptRace as e:
            if not ahead:
                put_back()
            done_with("REFUSED", 1, files=paths, problems=[str(e)], next=refusal or commandline.next_cmd(
                commandline.loop_cmd("ready", "--worktree", str(worktree)), "lead", "nothing merged; see what changed"))
        if ok and authorise:  # a draft's revisions: no design review has passed and nothing has been built
            try:
                ok, detail = landing.loop_write(worktree, prof, "_adopt", authorise_change,
                                                "orchestrate: authorise the adopted draft of " + ", ".join(authorise))
            except adoption.AdoptRace as e:
                ok, detail = False, str(e)
            landed = detail if ok else f"the files merged at {landed}, but their definitions weren't authorised " \
                                       f"({detail}), so `ready` will call them invalid; re-plan them with `plan`"
        elif ok:
            # the plan files feed STATUS.md, and a check that reads the plans shouldn't meet an older page for long
            landing.land_status(worktree, prof, "_adopt")
    except SystemExit:
        raise
    except BaseException:
        if not ahead:
            put_back()
        raise
    if not ok:
        if not ahead:
            put_back()
        done_with("FAILED", 1, files=paths, detail=landed)
    if ahead:
        here = (f"left as it was: this worktree has commits of its own, so rebase it onto {repository.base_ref(prof)}, "
                f"where "
                "the plan commits it shares drop out as already applied")
    elif repository.git(worktree, "merge", "--ff-only", "--quiet", repository.tip(worktree, prof,
                                                                                  fetch=False)).returncode == 0:
        here = f"fast-forwarded to {repository.base_ref(prof)}"
    else:
        put_back()
        here = (f"behind {repository.base_ref(prof)}, with the adopted files still here as local changes (they match "
                f"the tip); "
                "the fast-forward was refused by other local changes")
    done_with("ADOPTED", files=paths, commit=landed, worktree=here, **({"authorised": authorise} if authorise else {}),
              **settings.profile_note(what_next.plan_drift(worktree, prof, repository.tip(worktree, prof, fetch=False)),
                                      prof),
              next=adoption.adopted_next(a, worktree, "see what's ready now"))


def lead_only(verb: str) -> None:
    if os.environ.get("ORCHESTRATE_ROLE"):
        raise SystemExit(f"error: {verb} can't run inside a session the script started")


def cmd_defect(a: argparse.Namespace) -> None:
    worktree = Path(a.worktree).resolve()
    lead_only("defect")
    if repository.git(worktree, "rev-parse", "--git-common-dir").returncode:
        raise SystemExit(f"error: {worktree} is not in a Git repository")
    if not a.text.strip():
        raise SystemExit("error: defect needs a description of what happened")
    path = repository.loop_dir(worktree) / settings.DEFECTS_FILE
    row = {"at": helpers.now(), "version": config.VERSION, "text": a.text}
    with locks.held("lead-records", worktree), path.open("a") as out:
        out.write(json.dumps(row) + "\n")
    emit.emit("DEFECT_RECORDED", defect=row, ledger=str(path))


def cmd_lead_record(a: argparse.Namespace, worktree: Path) -> None:
    verb = a.action
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", a.id or ""):
        raise SystemExit(f"error: human {verb} needs --id with a stable name")
    if repository.git(worktree, "rev-parse", "--git-common-dir").returncode:
        raise SystemExit(f"error: {worktree} is not in a Git repository")
    words = a.said if verb in ("answer", "consent", "withdraw") else (
        a.text if verb in ("hold", "unhold", "dismiss") else a.asked)
    if verb != "unhold" and not (words and words.strip()):
        raise SystemExit(f"error: human {verb} needs " +
                         ("--asked with the question" if verb == "ask" else "--text with the reason"
                          if verb in ("hold", "dismiss")
                          else "--said with the user's exact words"))
    if verb == "consent" and not (a.kind and a.scope and a.scope.strip()):
        raise SystemExit("error: human consent needs --kind and --scope")
    if a.design_approval and (verb != "ask" or not a.module or a.work_package):
        raise SystemExit("error: --design-approval needs human ask with --module and no --work-package")
    if not a.module and (verb == "hold" or (verb == "ask" and a.work_package)):
        raise SystemExit(f"error: human {verb} needs --module to name the work to hold or ask about")
    module, proj = a.module, {}
    if module and verb in ("ask", "hold"):
        prof = settings.profile(worktree)
        _, proj = record_file.read_project(worktree, prof)
        e = proj.get(module.upper())
        if e:
            module = e["stem"]
        elif not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", module):
            raise SystemExit(f"error: {module!r} is not a module name")
        if a.work_package and (not e or e["problems"] or
                               not any(m["id"] == a.work_package for m in e["doc"]["work_packages"])):
            raise SystemExit(f"error: {module} has no planned work package {a.work_package} at the main branch's tip")
    section = {"ask": "asks", "answer": "asks", "dismiss": "asks", "hold": "holds", "unhold": "holds",
               "consent": "consents", "withdraw": "consents"}[verb]
    stamp = {"at": helpers.now(), **({"words": words} if words else {})}
    with locks.held("lead-records", worktree):
        records = record_file.lead_records(worktree)
        rows = records.setdefault(section, {})
        old = rows.get(a.id)
        if verb in ("ask", "hold", "consent"):
            row = {"id": a.id, **stamp}
            if verb == "ask":
                row.update(question=row.pop("words"), options=a.option or [], recommendation=a.recommendation,
                           meanwhile=a.meanwhile, design_approval=a.design_approval)
            elif verb == "hold":
                row["reason"] = row.pop("words")
            else:
                row.update(kind=a.kind, scope=a.scope)
            if module and verb != "consent":
                row.update(module=module, work_package=a.work_package)
            if old:
                if "module" in row and (old.get("module") or "").upper() == row["module"].upper():
                    row["module"] = old["module"]
                if any(old.get(k) != v for k, v in row.items() if k != "at"):
                    raise SystemExit(f"error: {a.id} already names a different record. Use a new --id")
                if verb == "ask" and old.get("design_approval") and old not in record_file.active_asks(records, proj):
                    raise SystemExit(f"error: ask {a.id} is closed. Use a new --id for another question")
                row = old
        else:
            if old is None:
                raise SystemExit(f"error: no {section} record named {a.id}")
            if verb == "answer":
                if old.get("design_approval"):
                    raise SystemExit("error: use human accept --work-package design to approve, or human dismiss "
                                     "to close the question without approval")
                if old.get("dismissed"):
                    raise SystemExit(f"error: ask {a.id} was dismissed. Use a new --id for another question")
            if verb == "dismiss" and (old.get("answer") or old.get("approved")):
                raise SystemExit(f"error: ask {a.id} already has an answer")
            field = {"answer": "answer", "dismiss": "dismissed", "unhold": "released", "withdraw": "withdrawn"}[verb]
            if field in old and old[field].get("words") != words:
                raise SystemExit(f"error: {a.id} already has a different {verb} recorded")
            row = {**old, field: old.get(field, stamp)}
        if row != old:
            rows[a.id] = row
            helpers.write_atomic(repository.loop_dir(worktree) / settings.LEAD_RECORDS, records)
    emit.emit("SAVED" if row != old else "NOTHING", action=verb, record=row)


def human_guard(worktree: Path, stem: str, verb: str) -> None:
    """What stands between a user decision and a session that would record one itself: refused inside any session
    the script started (ORCHESTRATE_ROLE), and while a run, review or design review holds the module. A planner
    elsewhere in the repository doesn't hold the decision up, since its session is refused by the first check and
    its work lands beside the decision. These stop mistakes and casual shortcuts, not a determined agent."""
    if os.environ.get("ORCHESTRATE_ROLE"):
        raise SystemExit(f"error: human {verb} can't run inside a session the script started; the lead records the "
                         "user's decisions, from what the user told it")
    folder = Path(repository.git_common_dir(worktree)) / "orchestrate"
    if (pid := registry.run_holder(folder, stem.upper())) is not None:
        raise SystemExit(f"error: human {verb} is refused while a run, review or design review holds {stem} (pid "
                         f"{pid}), so no session the script started can record a decision in the user's name. "
                         "Nothing more is needed from the user: you have their words, so run this same command again "
                         "once that has stopped (`runs` shows when)")


def cmd_human(a: argparse.Namespace) -> None:
    worktree = Path(a.worktree).resolve()
    if a.action in ("ask", "answer", "dismiss", "hold", "unhold", "consent", "withdraw"):
        lead_only(f"human {a.action}")
        return cmd_lead_record(a, worktree)
    if not a.module or not a.work_package:
        raise SystemExit(f"error: human {a.action} needs --module and --work-package")
    if a.action == "accept" and a.work_package == "design":
        lead_only("human accept")
        with locks.held("lead-records", worktree):
            return cmd_human_decision(a, worktree)
    cmd_human_decision(a, worktree)


def cmd_human_decision(a: argparse.Namespace, worktree: Path) -> None:
    prof = settings.profile(worktree, strict=True)
    stem = layout.module_stem(worktree, prof, a.module)
    key, mid, verb = stem.upper(), a.work_package, a.action
    feedback = verb == "feedback"
    words = ((getattr(a, "said", None) if feedback else None) or a.text or "").strip()
    asked = (getattr(a, "asked", None) or "").strip()
    items = list(dict.fromkeys(getattr(a, "item", None) or []))
    if not words:
        raise SystemExit(f"error: human {verb} needs " + ("--said, the user's words as they gave them" if feedback else
                         "--text, the user's words for this decision as they gave them"))
    if feedback and not asked:
        raise SystemExit("error: human feedback needs --asked, the question you asked the user, so the builder and "
                         "the reviewer read the user's words against it")
    if items and not feedback:
        raise SystemExit(f"error: --item is for human feedback, not human {verb}")
    human_guard(worktree, stem, verb)
    # what the script records: the user's words, when, and which verb. It can't tell who ran the command, so it
    # doesn't say; `report` lists every one, recorded in the user's name, for the user to check
    decision = {"action": verb, "work_package": mid, "words": words, "at": helpers.now(),
                **({"asked": asked} if feedback else {}), **({"items": items} if items else {})}
    stamp = {"by": "human decision", "words": words, "at": decision["at"]}
    out = {}
    records = record_file.lead_records(worktree) if mid == "design" else {}
    design_asks = [q for q in record_file.active_asks(records, {})
                   if q.get("design_approval") and q["module"].upper() == key]

    def change(t):
        path, rec_path = t / layout.done_rel(prof, stem), t / layout.record_rel(prof, stem)
        try:
            doc = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError) as e:
            doc = {"unreadable": str(e)}
        if problems := done_when.validate(doc, key):
            if verb != "release":
                raise SystemExit("error: the done-when file at the tip is invalid: " + "; ".join(problems[:5]))
            if not rec_path.exists():  # nothing to record the release in; the hold is still dropped
                return []
        record = json.loads(rec_path.read_text()) if rec_path.exists() else landing.record_in(t, prof, stem, doc)
        record.setdefault("decisions", []).append(decision)
        written = [layout.record_rel(prof, stem)]
        if verb == "release":
            pass
        elif mid == "design":
            if verb != "accept":
                raise SystemExit("error: only `human accept` applies to a design")
            design = t / layout.design_rel(prof, stem)
            # Close the question in the same commit that approves the design. A failed merge leaves it open.
            answered = {d.get("design_ask") for d in record["decisions"]}
            questions = [q for q in design_asks if q["id"] not in answered]
            pending["approved"] = questions
            if questions:
                record["decisions"].pop()
                record["decisions"].extend({**decision, "design_ask": q["id"], "asked": q["question"]}
                                           for q in questions)
            if record.get("design"):
                record.setdefault("design_history", []).append(record["design"])
            record["design"] = {**stamp, "verdict": "ok",
                                "hash": helpers.text_hash(design.read_text() if design.exists() else None)}
        elif feedback:
            m = done_when.find(doc, mid)
            by_id = {i["id"]: i for i in m["items"]}
            waiting = m.get("status") == "blocked" and record_file.blocked_of(m)["reason"] == "needs_human_feedback"
            if m.get("status") == "not_started" and not waiting:
                raise SystemExit(f"error: {mid} hasn't started, so there is nothing built for the user to judge yet. "
                                 f"If they have already given their answer, pass it to {mid}'s builder with "
                                 "`run --message` when it starts, and record it here when the builder stops for it")
            # a block that names no items is an approval, and is recorded against none of the open items
            covered = items or ((record_file.blocked_of(m).get("items") or []) if waiting else building.open_needs(m,
                                                                                                                   ("human_feedback",)))
            if not covered and not waiting:
                raise SystemExit(f"error: {mid} has no open item that needs user feedback; name the items with --item")
            # a builder stopped with no item named is asking the user to approve a step the settings' `Human decides`
            # line keeps for them, such as publishing; the reply is recorded the same way, as their words
            for item in covered:
                if item not in by_id:
                    raise SystemExit(f"error: {mid} has no item {item}")
                kind = (by_id[item].get("needs") or {}).get("type") if isinstance(by_id[item].get("needs"), dict) \
                    else None
                if kind in what_next.HELD_BY_SOMEONE:
                    raise SystemExit(f"error: {item} needs {kind}, which is done at the machine, not said, so no reply "
                                     "is recorded for it. Run the builder again in a visible session while the user "
                                     "is there: " + what_next.visible_run(stem, str(worktree)))
                if kind != "human_feedback":
                    raise SystemExit(f"error: {item} isn't marked as needing user feedback, so the reviewer judges it, "
                                     "not the user. If the user has something to say about it, pass it to the "
                                     "builder with `run --message`, or have a planner mark the item")
            given = {"asked": asked, "said": words, "items": covered, "at": decision["at"]}
            decision["items"] = covered
            record_file.entry(record, mid).setdefault("human_feedback", []).append(given)
            out["feedback"] = given
            if m.get("status") == "blocked" and record_file.blocked_of(m)["reason"] == "needs_human_feedback":
                m["status"] = "in_progress"  # the feedback is what it was waiting for
                m.pop("blocked", None)
                helpers.write_json(path, doc)
                written.append(layout.done_rel(prof, stem))
                out["unblocked"] = True
        elif verb == "scope":
            new = done_when.load_done(worktree, stem, prof)
            if problems := done_when.validate(new, key):
                raise SystemExit("error: the edited done-when file is invalid: " + "; ".join(problems[:5]))
            if problems := done_when.milestone_mark_changes(doc, new):
                raise SystemExit("error: " + "; ".join(problems[:5]))
            old = {m["id"]: m for m in doc["work_packages"]}
            merged = []
            for m in new["work_packages"]:
                was = old.get(m["id"])
                if was is not None and old_names.definitions(was) == old_names.definitions(m):
                    merged.append(was)  # unchanged: keep the progress recorded at the tip
                    continue
                e = record["work_packages"].get(m["id"]) or {}
                # only how its checks run changed: keep the progress, take the new fields
                if done_when.relabel_only(was, m, e):
                    kept = copy.deepcopy(was)
                    for item, new in zip(kept["items"], m["items"]):
                        for k in terms.RUN_KEYS:
                            item.pop(k, None)
                            if k in new:
                                item[k] = new[k]
                    e["definitions"] = old_names.definitions(kept)
                    e.setdefault("run_changes", []).append(stamp)
                    merged.append(kept)
                    continue
                m = copy.deepcopy(m)
                record_file.reset_proof(m)
                m["status"] = "not_started" if was is None or was.get("status") in ("in_progress", "ready_for_review",
                                                                                   "done", "blocked") \
                    else was.get("status")
                if m["status"] != "blocked":
                    m.pop("blocked", None)
                if was is not None:
                    for k in terms.COUNTS + ("findings",):
                        if k in was:
                            m[k] = was[k]
                    if what_next.settle_replanned({"work_packages": [was]}, {"work_packages": [m]}, stem):
                        # the definitions its reviews failed are gone, so nothing is left to diagnose
                        if m["id"] not in out.setdefault("replanned", []):
                            out["replanned"].append(m["id"])
                    m.update(failed_reviews=0, failed_reviews_with_repeat=0, diagnoses=0)  # the user's new scope starts the counts again
                    m.pop("findings", None)
                e = record["work_packages"].get(m["id"]) or {}
                record["work_packages"][m["id"]] = {"definitions": old_names.definitions(m), "reviews": e.get("reviews",
                                                                                                              []),
                                                 "authorised": stamp, "counted_after": len(e.get("reviews") or []),
                                                 **({"human_feedback": e["human_feedback"]} if e.get("human_feedback")
                                                    else {})}
                merged.append(m)
            for gone in set(record["work_packages"]) - {m["id"] for m in merged}:
                del record["work_packages"][gone]
            scoped = {**{k: v for k, v in new.items() if k != "work_packages"}, "work_packages": merged}
            if scoped == doc:
                raise SystemExit(f"error: nothing changed: {layout.done_rel(prof, stem)} here has the same definitions "
                                 f"as the "
                                 "tip, so there's no scope to record. Edit it as the user asked first")
            helpers.write_json(path, scoped)
            written.append(layout.done_rel(prof, stem))
        else:
            m = done_when.find(doc, mid)
            e = record_file.entry(record, mid)
            if e.get("definitions") != old_names.definitions(m):
                raise SystemExit(f"error: {mid}'s definitions aren't authorised; settle them with `human scope` first")
            # Graded examples and kept reviews are in the working folder, written once this decision has merged.
            pending.pop("example", None)
            if verb in ("accept", "rereview") and (example := graded_example(prof, stem, m, e, verb, words, decision["at"])):
                pending["example"] = example
            if verb == "accept":
                m["status"] = "done"
                m.pop("blocked", None)
                e["done"] = {**stamp, "commit": repository.head_commit(t)}
            elif verb == "rereview":
                if not record_file.recorded_done(m, record):
                    raise SystemExit(f"error: {mid} isn't Done in the record, so there's nothing to re-review")
                out["commit"] = e["done"].get("commit") or record_file.ready_record(e).get("commit")
                e.setdefault("history", []).append(e.pop("done"))
                m["status"] = "ready_for_review"
            elif verb == "reopen":
                if m.get("status") != "blocked" or record_file.blocked_of(m)["reason"] != "too_many_failed_reviews":
                    raise SystemExit(f"error: {mid} is {m.get('status')}, not Blocked with too many failed reviews")
                m.update(status="in_progress", failed_reviews=0, failed_reviews_with_repeat=0, diagnoses=0)
                m.pop("blocked", None)
                e["counted_from"], e["counted_after"] = stamp["at"], len(e.get("reviews") or [])  # counts start again
                e.pop("too_many_failed_reviews", None)
            helpers.write_json(path, doc)
            written.append(layout.done_rel(prof, stem))
        helpers.write_json(rec_path, record)
        return written

    pending: dict = {}
    ok, detail = landing.loop_write(worktree, prof, key, change,
                                    f"orchestrate: human {verb} {stem} {mid}: {words.splitlines()[0][:80]}")
    if ok and pending.get("approved"):
        # Keep the closure even if the module's record is later removed from the project.
        for q in pending["approved"]:
            q["approved"] = {"at": stamp["at"]}
        helpers.write_atomic(repository.loop_dir(worktree) / settings.LEAD_RECORDS, records)
    if ok and pending.get("example"):
        graded = evidence.evidence_file(worktree, prof, prof["graded_examples"])
        text = graded.read_text() if graded.exists() else "# Graded examples\n"
        graded.parent.mkdir(parents=True, exist_ok=True)
        graded.write_text(text.rstrip("\n") + "\n\n" + pending["example"])
        out["graded_example"] = prof["graded_examples"]
    elif ok and verb in ("accept", "rereview") and not prof.get("graded_examples_named"):
        runtime.WARNINGS.append("the settings have no `Graded examples:` line, so a review the user overturns isn't "
                                "kept to "
                                "teach later reviewers how strict they are; `settings --template` shows the line, and "
                                "`settings --set` adds it if the user wants it")
    if ok and verb == "rereview":  # the old review is kept, so the next one doesn't hide it
        old_review = evidence.evidence_file(worktree, prof, f"{prof['evidence']}/{stem}/{mid}-review.md")
        if old_review.is_file():
            what_next.keep_review(evidence.evidence_root(worktree), old_review)
    if ok and verb in ("accept", "release") and mid != "design":
        holds.drop_hold(worktree, prof, key, mid)
    if ok and verb == "scope":
        out["worktree"] = adoption.settle_scoped(worktree, prof, layout.done_rel(prof, stem))
        if out.get("replanned"):
            out["replanned_why"] = (f"{', '.join(out['replanned'])} {'was' if len(out['replanned']) == 1 else 'were'} "
                                    "owed a diagnosis; this scope replaced the definitions its reviews failed, so "
                                    "nothing is left to diagnose: the counts start again, status not_started")
    if ok and feedback:
        out["next"] = commandline.next_cmd(commandline.loop_cmd("run", "--module", stem, "--worktree", str(worktree)),
                                           "lead",
                                           f"the User Feedback is in the record file; the resumed builder is told to "
                                           f"read it "
                                           f"there ({layout.record_rel(prof, stem)}, "
                                           f"work_packages.{mid}.human_feedback)")
    if not ok:
        main_branch_checks.own_status("FAILED", 1, action=verb, module=stem, work_package=mid, detail=detail, **out)
    if verb == "release":
        main_branch_checks.own_status("RELEASED", 0, action=verb, module=stem, work_package=mid, detail=detail, **out)
    main_branch_checks.own_status("DONE", 0, action=verb, module=stem, work_package=mid, detail=detail, **out)


RESULT_NAMES = {"pass": "Pass", "fail": "Fail", "could_not_judge": "Could Not Judge"}


def graded_example(prof: dict, stem: str, m: dict, e: dict, verb: str, words: str, at: str) -> str | None:
    """The graded example a user decision adds when it overturns a review, in the shape of
    reviewer/references/graded-examples.md: what was judged, each item's result and the review's findings,
    what the user said instead, and why it is kept. `human accept` overturns a failed review, and `human rereview`
    a passed one. None when the settings name no graded examples file, or the decision overturns no review (an accept
    with no failed review behind it, or a re-review of work the user accepted)."""
    if not prof.get("graded_examples_named"):
        return None
    reviews = e.get("reviews") or []
    last = reviews[-1] if reviews else {}
    if verb == "accept" and last.get("verdict") != "fail":
        return None
    if verb == "rereview" and ((e.get("done") or {}).get("by") != "review" or last.get("verdict") != "pass"):
        return None
    results = last.get("items") or {i["id"]: i.get("verdict", "") for i in m.get("items") or []}
    statements = {i["id"]: i.get("statement", "") for i in m.get("items") or []}
    items = "\n".join(f"- {iid} ({RESULT_NAMES.get(v, v or 'no result')}): {statements.get(iid) or '(no statement)'}"
                       for iid, v in results.items())
    findings = "; ".join(f"{f.get('name')}" + (f" ({f['item']})" if f.get("item") else " (outside the items)")
                         for f in last.get("findings") or [] if isinstance(f, dict))
    said = "\n".join("> " + line for line in words.strip().splitlines())
    if verb == "accept":
        did, why = ("failed it", "the reviewer failed work the user then accepted as done. Before failing a "
                    "work package like this one, check whether the user would see the same defect, and judge by what "
                    "they said here")
        human = "accepted the work package as done"
    else:
        did, why = ("passed it", "the reviewer passed work the user then sent back for another review. Before "
                    "passing a work package like this one, look for what the user saw, and judge by what they said "
                    "here")
        human = "sent it back for another review"
    return (f"## {stem} {m['id']}: the user overturned a review ({at[:10]})\n\n"
            f"The work package: {m['id']} of {stem}, {m.get('name') or 'unnamed'}. Its items, with the review's "
            f"result for each:\n\n{items}\n\n"
            f"The review ({last.get('review') or 'no review file recorded'}, of commit "
            f"{(last.get('commit') or '?')[:12]}) {did}" + (f", with these Must Fix findings: {findings}." if findings
                                                               else ".") +
            f" The user {human}, and said:\n\n{said}\n\n"
            f"Why it is here: {why}.\n")
