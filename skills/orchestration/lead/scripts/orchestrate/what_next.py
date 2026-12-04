"""What to do next: the next command for each module, the user's decisions and plan drift."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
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
from orchestrate.plans import record_file
from orchestrate import worktrees
from orchestrate.hosts import routing
from orchestrate import prompts
from orchestrate.results import result_files
from orchestrate import status_md
from orchestrate import adoption


def note_run(worktree: Path, module: str, host: str, review: str) -> None:
    """Records the host and review host this build run of `module` uses, so a `next` printed later, by any command in
    any worktree of the repository, keeps them. Local to this machine; never fails."""
    entry = {"host": host, "review_host": review, "at": helpers.now()}
    runtime.RUN_HERE[module.upper()] = entry
    try:
        path = repository.loop_dir(worktree) / result_files.RUNS_FILE
        with locks.held("last-runs", worktree):
            runs = json.loads(path.read_text()) if path.exists() else {}
            runs[module.upper()] = entry
            path.with_suffix(".tmp").write_text(json.dumps(runs, indent=2))
            os.replace(path.with_suffix(".tmp"), path)
    except Exception:
        pass


def next_stretch_task(module: str, later: list[str]) -> str:
    """The planner's task for a module's next stretch: the work packages its plan names, up to the last one asked for."""
    return (f"Plan the next work packages of module {module}, up to {later[-1]}: write their items in its done-when file. "
            "Its plan names them already. Where the user chose one of a set of options, or answered a question, in an "
            "earlier work package, its User Feedback and the settings' `References:` folder hold the answer; write the "
            "new items against it")


def plan_task(module: str, problems: list[str]) -> str:
    return f"Fix {module}'s done-when file: " + "; ".join(problems)[:400]


def counted_since(e: dict) -> str:
    """When a work package's review counts last started from 0: its definitions' authorisation (a plan, a re-plan or
    `human scope`), or a later diagnosis or `human reopen`."""
    return max((e.get("authorised") or {}).get("at") or "", e.get("counted_from") or "")


def review_files(worktree: Path, prof: dict, module: str, mid: str) -> tuple[list[str], bool]:
    """(the file of every review against the work package's current definitions that is still in the working folder,
    oldest first; whether some of those reviews are no longer there: overwritten before the script kept them, or
    cleared by `cleanup`), read from the record at the last-fetched tip."""
    try:
        rec = json.loads(repository.show(worktree, repository.base_ref(prof), layout.record_rel(prof, module)) or "{}")
    except (json.JSONDecodeError, SystemExit):
        rec = {}
    e = (rec.get("work_packages") or {}).get(mid) or {}
    reviews = prompts.counted_reviews(e)
    named = [r["review"] for r in reviews if r.get("review")]
    here = [f for f in named if evidence.evidence_file(worktree, prof, f).is_file()]
    return here, len(here) < len(named) or any(r.get("review_in_history") for r in reviews)


def review_history(worktree: Path | None, prof: dict, module: str, mid: str, after: int | None = None) -> list[str]:
    """One line per failed review the work package's counts cover (or every one after position `after`), oldest first: what
    failed, and which findings repeated an earlier review. Read from the record at the last-fetched tip, for a
    planner and for the user."""
    if worktree is None:
        return []
    try:
        rec = json.loads(repository.show(worktree, repository.base_ref(prof), layout.record_rel(prof, module)) or "{}")
    except (json.JSONDecodeError, SystemExit):
        return []
    return history_lines((rec.get("work_packages") or {}).get(mid) or {}, after)


def history_lines(e: dict, after: int | None = None) -> list[str]:
    """`review_history` for a work package's record entry."""
    lines = []
    for n, r in enumerate(r for r in prompts.counted_reviews(e, after) if r.get("verdict") == "fail"):
        found = r.get("findings")
        if found is None:  # reviews from before findings were recorded: point at the review rather than say "none"
            failed = [i for i, v in (r.get("items") or {}).items() if v != "pass"]
            read = f"read {r['review']}" if r.get("review") else "its review is no longer kept"
            what = (f"items {', '.join(failed)} didn't pass; " if failed else "") + \
                f"its findings weren't recorded, so {read} for their names"
        else:
            what = "; ".join(f["name"] + (f" ({f['item']})" if f.get("item") else " (outside the items)")
                             + (", repeated" if f.get("repeat") else ", new") for f in found)
        lines.append(f"review {n + 1} ({(r.get('at') or '')[:10]}): {what}")
    return lines


def diagnosis_task(module: str, mid: str, counts: dict, prof: dict, worktree: Path | None = None) -> str:
    """The planner's task when a work package is owed its diagnosis: which work package, what its failed reviews have in
    common, and where each review is."""
    failed = int(counts.get("failed_reviews", 0) or 0)
    repeated = int(counts.get("failed_reviews_with_repeat", 0) or 0)
    latest = f"{prof['evidence']}/{module}/{mid}-review.md"
    files, lost = review_files(worktree, prof, module, mid) if worktree else ([], True)
    where = (f"Its reviews, oldest first: {', '.join(files)}" if files else f"The latest review is {latest}") + \
        (" (some earlier ones are no longer in the working folder; the delivery history keeps a copy of each "
         "review the script counted, under reviews/ in the folder `history` names)" if lost or not files else "")
    history = review_history(worktree, prof, module, mid)
    each = f" What failed in each review: {' | '.join(history)}." if history else ""
    if marked := record_file.planner_findings(counts):
        what = ("Its last review found something only a planner can settle: " +
                " | ".join(f"{f['name']}" + (f" ({f['item']})" if f.get("item") else "") + f": {f['planner']}"
                           for f in marked)[:1200])
    elif repeated >= terms.REPEATS_TO_DIAGNOSE:
        what = (f"It has failed review {helpers.plural(failed, 'time')}, {record_file.repeat_words(repeated)}, so the "
                f"same items keep "
                "failing: the fixes aren't holding, or each fix meets a new defect in an item that may ask for more "
                "than the vision and scope document does")
    else:
        what = (f"It has failed review {helpers.plural(failed, 'time')}, mostly on findings that no earlier review had "
                "raised, so each fix held and the work package still doesn't pass")
    return f"Diagnose {module} {mid}. {what}. {where}.{each} A plan you keep ends with `KEEP {module} {mid}: ...`."


def keep_review(tree: Path, current: Path) -> tuple[str, list[str]]:
    """Keeps `current` (a review about to be replaced) as <name>-N.md beside it, reusing a copy `human rereview`
    already made of the same text. Its captures folder <name>/ is copied beside it, to <name>-N/, and the kept file's
    links to it are rewritten, so each review keeps its own evidence. The folder itself stays, so the next review's
    captures are saved among the earlier ones, replacing any with the same name. Returns the kept file's path relative
    to `tree`, and every path written."""
    text, stem = current.read_text(), current.name[:-len(".md")]
    copies = sorted((p for p in current.parent.glob(f"{stem}-*.md") if re.fullmatch(rf"{re.escape(stem)}-\d+\.md", p.name)),
                    key=lambda p: int(p.name[len(stem) + 1:-3]))
    same = next((p for p in copies if p.read_text() == text), None)
    if same is None:
        n = 1
        while current.with_name(f"{stem}-{n}.md").exists():
            n += 1
        same = current.with_name(f"{stem}-{n}.md")
        shutil.copy(current, same)
    touched = [str(same.relative_to(tree))]
    folder, dest = current.with_name(stem), current.with_name(same.name[:-len(".md")])
    files = sorted(p for p in folder.rglob("*") if p.is_file() or p.is_symlink()) if folder.is_dir() else []
    if files:  # copied, not moved, so a later review that links an earlier capture still finds it
        for p in files:
            target = dest / p.relative_to(folder)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(p), str(target), follow_symlinks=False)
            touched.append(str(target.relative_to(tree)))
        same.write_text(re.sub(rf"(?<![\w.-]){re.escape(stem)}/", f"{dest.name}/", same.read_text()))
    return touched[0], touched


def settle_replanned(before: dict | None, after: dict, stem: str, diagnosed: str | None = None) -> list[str]:
    """The bookkeeping of a re-plan, done by the script: each work package that was owed a diagnosis in `before` and whose
    definitions `after` changes gets its failed reviews counted from 0, one more in diagnoses, and status not_started,
    whatever the planner or the user wrote there (so a forgotten count doesn't send the lead back to the planner,
    and a done one isn't counted twice). `diagnosed` is the work package this planner was asked to diagnose: a diagnosis
    that fixed something other than its items, such as its design or another module, settles it too, keeping its
    status and progress. Returns the work packages it settled, as `STEM Mn`."""
    old = {m.get("id"): m for m in (before or {}).get("work_packages") or [] if isinstance(m, dict)}
    out = []
    for m in after.get("work_packages") or []:
        was = old.get(m.get("id"))
        if not was or record_file.escalation_of(was) != "diagnosis":
            continue
        same = done_when.run_free_definitions(was) == done_when.run_free_definitions(m)
        if same and m.get("id") != diagnosed:
            continue  # nothing re-planned yet (a changed lock isn't a re-plan): still owed
        m.update(failed_reviews=0, failed_reviews_with_repeat=0, diagnoses=int(was.get("diagnoses", 0) or 0) + 1)
        if record_file.planner_findings(was):
            m[record_file.PLANNER_DIAGNOSED] = True
        else:
            m.pop(record_file.PLANNER_DIAGNOSED, None)
        if not same:
            if m.get("status") != "parked":
                m["status"] = "not_started"
            m.pop("blocked", None)
        m.pop("findings", None)
        out.append(f"{stem} {m['id']}")
    return out
def merge_fields(base, ours, theirs):
    """A three-way merge of a done-when file's JSON, where `ours` is a planner's and `theirs` the main branch's tip:
    each field the planner changed takes the planner's value, and each it left as it was takes the tip's, so an item's
    result or a status written meanwhile survives the plan. Work packages and items are matched by `id`, in the planner's
    order, and the planner's additions and removals stand."""
    if isinstance(ours, dict) and isinstance(theirs, dict):
        base = base if isinstance(base, dict) else {}
        out = {}
        for k in list(ours) + [k for k in theirs if k not in ours]:
            if k in ours and (k not in base or base[k] != ours[k]):
                out[k] = merge_fields(base.get(k), ours[k], theirs[k]) if k in theirs else ours[k]
            elif k in theirs and (k in ours or k not in base):
                out[k] = theirs[k]
        return out
    if isinstance(ours, list) and isinstance(theirs, list) and all(isinstance(x, dict) and "id" in x
                                                                   for x in ours + theirs):
        olds = {x["id"]: x for x in base or [] if isinstance(x, dict)}
        tips = {x["id"]: x for x in theirs}
        return [merge_fields(olds.get(x["id"]), x, tips[x["id"]]) if x["id"] in tips else x for x in ours]
    return theirs if ours == base else ours


def merge_lines(base: str, ours: str, theirs: str) -> str | None:
    """A three-way merge of a plan text file that settles the conflicts both sides make by adding, as two planners
    adding glossary entries or log entries do, and by changing different lines of the same stretch, as two planners
    changing their own rows of the module table do. None when both changed the same line."""
    with tempfile.TemporaryDirectory() as d:
        paths = []
        for name, text in (("ours", ours), ("base", base), ("theirs", theirs)):
            paths.append(Path(d) / name)
            paths[-1].write_text(text)
        r = subprocess.run(["git", "merge-file", "-p", "--diff3", *map(str, paths)], capture_output=True, text=True)
    if r.returncode == 0:
        return r.stdout
    if r.returncode < 0 or r.returncode > 127:
        return None
    out, part, hunk = [], None, {"ours": [], "base": [], "theirs": []}
    for line in r.stdout.splitlines(keepends=True):
        if line.startswith("<<<<<<< "):
            part, hunk = "ours", {"ours": [], "base": [], "theirs": []}
        elif line.startswith("||||||| ") and part == "ours":
            part = "base"
        elif line.startswith("=======") and part == "base":
            part = "theirs"
        elif line.startswith(">>>>>>> ") and part == "theirs":
            o, b, t = hunk["ours"], hunk["base"], hunk["theirs"]
            if not b:
                out += o + (t if t != o else [])
            elif len(o) == len(b) == len(t):
                for x, y, z in zip(o, b, t):
                    if x != y and z != y and x != z:
                        return None
                    out.append(x if x != y else z)
            else:
                return None
            part = None
        elif part:
            hunk[part].append(line)
        else:
            out.append(line)
    return "".join(out) if part is None else None


def replay_plan(tree: Path, prof: dict) -> tuple[bool, list[str]]:
    """Puts a plan commit whose rebase failed back on the main branch's tip, settling conflicts in done-when files
    with `merge_fields` and in the other plan files and the settings with `merge_lines`. (True, []) when it did, or
    (False, the files it couldn't settle), leaving `tree` at the plan commit."""
    plan = repository.head_commit(tree)
    try:
        at = repository.tip(tree, prof, fetch=False)
    except helpers.TipError:
        return False, []
    repository.git(tree, "checkout", "--quiet", "--force", "--detach", at)
    repository.git(tree, *repository.ident(tree), "cherry-pick", "--no-commit", plan)
    conflicted = repository.git(tree, "diff", "--name-only", "--diff-filter=U").stdout.split()
    unsettled = [] if conflicted else ["(the cherry-pick found no conflict to settle)"]
    head = prof["plans"].rstrip("/") + "/"
    for rel in conflicted:
        where = layout.module_of(prof, rel)
        texts = [repository.show(tree, ref, rel) for ref in (f"{plan}^", plan, at)]
        if where and where[1] == "done":
            try:
                base, ours, theirs = (json.loads(t or "null") for t in texts)
            except json.JSONDecodeError:
                unsettled.append(rel)
                continue
            merged = merge_fields(base, ours, theirs)
            olds = {m.get("id"): m for m in (base or {}).get("work_packages") or [] if isinstance(m, dict)}
            for m in merged.get("work_packages") or []:
                # proof written meanwhile for items the planner has redefined proves the old items
                if m.get("id") in olds and old_names.definitions(olds[m["id"]]) != old_names.definitions(m):
                    record_file.reset_proof(m)
            if done_when.validate(merged, where[0].upper()):
                unsettled.append(rel)
                continue
            helpers.write_json(tree / rel, merged)
        elif (rel.startswith(head) or rel == config.PROFILE_FILE) and rel.endswith(".md") and \
                (text := merge_lines(*(t or "" for t in texts))) is not None:
            (tree / rel).write_text(text)
        else:
            unsettled.append(rel)
            continue
        repository.git(tree, "add", "--", rel)
    ok = not unsettled
    if ok:
        message = repository.git(tree, "log", "-1", "--format=%B", plan).stdout
        ok = repository.git(tree, *repository.ident(tree), "commit", "--quiet", "-m", message).returncode == 0
    if not ok:
        repository.git(tree, "cherry-pick", "--abort")
        repository.git(tree, "reset", "--quiet", "--hard")
        repository.git(tree, "checkout", "--quiet", "--force", "--detach", plan)
    return ok, unsettled


def keep_counts(before: dict | None, after: dict, settled: list[str], stem: str, restart: bool = False,
                diagnosed: str | None = None) -> None:
    """Puts back what a planner changed in the script's counts: on each work package the plan didn't settle, the counts,
    `findings` and a Too Many Failed Reviews block as they were. A new work package starts with no failed reviews; in a
    diagnosis of `diagnosed`, it was split off that work package, so it carries the diagnosed work package's new count of
    diagnoses, and the escalation goes on where it was rather than starting again. A work package Blocked with too many failed reviews whose definitions
    the plan changes, in a `change` task (`restart`), is the user's decision carried out by a planner: it starts
    again as `human scope` starts it, and joins `settled`. Any other task leaves it Blocked, since only the user sends
    one of those back. Any other work package whose definitions the plan changes has its failed reviews counted from 0
    and its last findings cleared, keeping its diagnoses."""
    old = {m.get("id"): m for m in (before or {}).get("work_packages") or [] if isinstance(m, dict)}
    for m in after.get("work_packages") or []:
        if f"{stem} {m.get('id')}" in settled:
            continue
        was = old.get(m.get("id"))
        if was is None:
            m.update(failed_reviews=0, failed_reviews_with_repeat=0)
            m.pop("findings", None)
            source = next((x for x in after.get("work_packages") or [] if x.get("id") == diagnosed), None)
            if source is not None:
                m["diagnoses"] = int(source.get("diagnoses", 0) or 0)
            continue
        stuck = lambda x: record_file.blocked_of(x)["reason"] == "too_many_failed_reviews"
        was_stuck = was.get("status") in ("blocked", "parked") and stuck(was)
        if restart and was_stuck and done_when.run_free_definitions(was) != done_when.run_free_definitions(m):
            # only the user can send one of these back to a planner, so the changed items are their new scope; the
            # definitions its reviews failed are gone, and leaving it Blocked would ask them the same question again
            if m.get("status") != "parked":
                m["status"] = "not_started"
            m.update(failed_reviews=0, failed_reviews_with_repeat=0, diagnoses=0)
            for k in ("blocked", "findings", record_file.PLANNER_DIAGNOSED):
                m.pop(k, None)
            settled.append(f"{stem} {m['id']}")
            continue
        for k in terms.COUNTS + ("findings", record_file.PLANNER_DIAGNOSED):
            if k in was:
                m[k] = was[k]
            else:
                m.pop(k, None)
        if was_stuck or (m.get("status") == "blocked" and stuck(m)):
            # Parking can take exhausted work out of the queue, while its block still applies on reopening.
            if not (was_stuck and m.get("status") == "parked"):
                m["status"] = "blocked" if was_stuck else was.get("status")
            if "blocked" in was:
                m["blocked"] = was["blocked"]
            else:
                m.pop("blocked", None)
        elif done_when.run_free_definitions(was) != done_when.run_free_definitions(m):
            # its reviews failed items that no longer exist, so they say nothing about whether the builder can meet
            # the new ones, and the review history the counts cover starts at the new definitions too. `diagnoses`
            # stays: a work package that had its diagnosis is blocked at the next limit rather than diagnosed again
            m.update(failed_reviews=0, failed_reviews_with_repeat=0)
            m.pop("findings", None)


def escalation_next(word: str, module: str, mid: str, counts: dict, worktree: Path, prof: dict) -> dict:
    """`next` after a failed work package review: what the counts call for under `escalation`, with the command for it.
    `counts` holds the work package's counts as the review left them."""
    wt = str(worktree)
    failed = int(counts.get("failed_reviews", 0) or 0)
    repeated = int(counts.get("failed_reviews_with_repeat", 0) or 0)
    findings = prompts.FINDINGS_TEMPLATE.format(work_package=mid, module=module, evidence=prof["evidence"])
    tally = f"{module} {mid} has failed review {helpers.plural(failed, 'time')}, {record_file.repeat_words(repeated)}"
    if word == "same_builder":
        return commandline.next_cmd(commandline.loop_cmd("run", "--module", module, "--worktree", wt, "--message",
                                                         findings), "lead",
                                    f"{tally}: resume the builder with this message, which points it to the review",
                                    escalation=word)
    if word == "new_builder_session":
        return commandline.next_cmd(commandline.loop_cmd("run", "--module", module, "--worktree", wt, "--fresh",
                                                         "--message", findings),
                                    "lead",
                                    f"{tally}: start the builder again in a new session with this message, which "
                                    f"points "
                                "it to the review", escalation=word)
    if word == "diagnosis":
        return commandline.next_cmd(commandline.loop_cmd("plan", "--worktree", wt, "--kind", "diagnose", "--task",
                                                         diagnosis_task(module, mid, counts, prof, worktree)),
                                    "lead",
                                    f"{tally}, so a planner decides why before any more building: it changes the "
                                   "items, or keeps them and names who has to act; `run` won't start a builder "
                                   "on it until then",
                                    escalation=word, cause=record_file.diagnosis_cause(counts),
                                    findings=f"{prof['evidence']}/{module}/{mid}-review.md")
    return reopen_next(module, mid, wt, worktree, prof, f"{tally}, and it has had its diagnosis")


def reopen_next(module: str, mid: str, wt: str, worktree: Path | None, prof: dict, how: str | None = None,
                after: int | None = None) -> dict:
    """The user's decision on a work package Blocked with too many failed reviews, with each review's failures so they
    can decide in one word. With no `how`, the reason and reviews the script recorded when it blocked it."""
    if how is None:
        held = {}
        if worktree is not None:
            try:
                rec = json.loads(repository.show(worktree, repository.base_ref(prof), layout.record_rel(prof,
                                                                                                        module))
                                                                                                        or "{}")
                held = ((rec.get("work_packages") or {}).get(mid) or {}).get("too_many_failed_reviews") or {}
            except (json.JSONDecodeError, SystemExit):
                pass
        how = held.get("why") or "it failed review too many times"
        after = held.get("after", after)
    if worktree is not None:
        try:
            ref = repository.base_ref(prof)
            doc = json.loads(repository.show(worktree, ref, layout.done_rel(prof, module)) or "{}")
            rec = json.loads(repository.show(worktree, ref, layout.record_rel(prof, module)) or "{}")
            target = done_when.find(doc, mid)
            if record_file.lead_retry_allowed(target, (rec.get("work_packages") or {}).get(mid) or {}):
                design = helpers.text_hash(repository.show(worktree, ref, layout.design_rel(prof, module)))
                if not record_file.design_ok(rec, design) or mid in ((rec.get("design") or {}).get("items_owed") or []):
                    return next_for({"module": module, "status": "design_not_approved"}, worktree, prof,
                                    {module.upper(): {"record": rec}})
                reserved = (prof.get("bounds") or {}).get("Human decides") or "none recorded"
                return commandline.next_cmd(commandline.loop_cmd("unblock", "--module", module, "--work-package", mid,
                    "--worktree", wt, "--retry-reason", "<changed approach within existing authority>"), "lead",
                    f"{how}. Choose a different supported approach from the review history. A count stop is not "
                    "a request to change scope, accept defects or exceed authorized spending. If the next action "
                    f"requires one of those, ask the user. Human decides: {reserved}", decides="lead",
                    escalation="too_many_failed_reviews", history=review_history(worktree, prof, module, mid, after),
                    human=adoption.human_cmd("reopen", module, mid, wt))
        except (ValueError, KeyError, SystemExit):
            pass
    history = review_history(worktree, prof, module, mid, after)
    return human_next("reopen", module, mid, wt,
                      f"{module} {mid} is Blocked with too many failed reviews: {how}. Accept it as it is, change its "
                      "scope, reopen it for another try, or leave it blocked?",
                      f"{how}, so the script blocked it. Report it to the user with what failed in each review and "
                      "your recommendation. The decision is theirs: run `human accept` or `human scope` instead of "
                      "reopen if that is what they choose. When they want the items changed in a way only a planner "
                      "can write, give a planner their words as a `plan --kind change` task, which starts it again "
                      "once it merges. Later work packages of the module wait until it is decided",
                      escalation="too_many_failed_reviews", **({"history": history} if history else {}))


HELD_BY_SOMEONE = ("access", "hardware")  # done at the machine, not said, so nothing is recorded for them


def human_decisions(stem: str, rec: dict) -> list[tuple[str, str]]:
    """(when, report line) for every decision recorded in the user's name in a module's record: `decisions`, and
    the stamps older records kept instead (a user action, feedback typed or relayed, a design accepted, a scope)."""
    out = [(d.get("at") or "", f"- {stem} {d.get('work_package')}" +
            (f" {', '.join(d['items'])}" if d.get("items") else f" {d['item']}" if d.get("item") else "") +
            f": {d.get('action')}, {d.get('at')}: " + (f"asked \"{d['asked']}\", said " if d.get("asked") else "") +
            f"\"{d.get('words')}\"") for d in rec.get("decisions") or []]
    old = lambda x: isinstance(x, dict) and x.get("by") == "owner"  # written before `decisions` existed
    for d in [rec.get("design"), *(rec.get("design_history") or [])]:
        if old(d):
            out.append((d.get("at") or "", f"- {stem} design: accept, {d.get('at')}: \"{d.get('reason')}\""))
    for mid, e in (rec.get("work_packages") or {}).items():
        for x in e.get("owner") or []:
            out.append((x.get("at") or "", f"- {stem} {mid}: {x.get('action')}, {x.get('at')}: \"{x.get('reason')}\""))
        if old(e.get("authorised")):
            a = e["authorised"]
            out.append((a.get("at") or "", f"- {stem} {mid}: scope, {a.get('at')}: \"{a.get('reason')}\""))
        for x in e.get("human_feedback") or []:
            if "by" in x:
                out.append((x.get("at") or "", f"- {stem} {mid}" + (f" {', '.join(x['items'])}" if x.get("items") else "")
                            + f": feedback, {x.get('at')}: \"{x.get('said')}\""))
    return out


def human_next(verb: str, mod: str, mid: str, wt: str, ask: str, why: str, **more) -> dict:
    """A stop that needs the user: what the lead asks them in chat (`ask`), and the command it runs on their reply.
    The lead runs the command (`by: lead`); `decides: human` because the decision is theirs, in their words."""
    flag = "--said" if verb == "feedback" else "--text"
    return commandline.next_cmd(adoption.human_cmd(verb, mod, mid, wt, more.pop("items", None)), "lead",
                                why + f". Run it with the user's reply in {flag}, in their words", ask=ask,
                                decides="human",
                                **more)


def needs_ask(worktree: Path, prof: dict, proj: dict | None, mod: str, mid: str, items: list[str],
              note: str = "") -> str:
    """What the lead asks the user about items that need user feedback: each item as the done-when file states it,
    what it needs judged, the builder's note, and where the evidence to show them is."""
    doc = ((proj or {}).get(mod.upper()) or {}).get("doc")
    if doc is None:
        try:
            doc = json.loads(repository.show(worktree, repository.base_ref(prof), layout.done_rel(prof, mod)) or "{}")
        except json.JSONDecodeError:
            doc = {}
    m = next((x for x in doc.get("work_packages") or [] if x.get("id") == mid), {})
    parts = []
    for item in items:
        i = next((x for x in m.get("items") or [] if x.get("id") == item), {})
        what = (i.get("needs") or {}).get("what") if isinstance(i.get("needs"), dict) else None
        evidence = i.get("evidence") or f"{prof['evidence']}/{mod}/"
        parts.append(f"{item}: {i.get('statement') or item}" + (f" ({what})" if what else "") +
                     f". Evidence to show them: {evidence}")
    return " ".join(parts) + (f" The builder's note: {note}" if note else "")


def visible_run(mod: str, wt: str) -> str:
    """The `run` command that starts the builder in a visible session, for items that need access or hardware."""
    return "ORCHESTRATE_VISIBLE=1 " + commandline.loop_cmd("run", "--module", mod, "--worktree", wt)


def builder_work(worktree: Path, prof: dict | None = None) -> dict:
    """Where a stopped builder's unmerged work is: its branch and commit, recorded with the block so a planner, who
    runs in the script's own checkout and can't see the builder's folder, can read it with `git show`. With
    `Merge: push`, the branch is pushed too (never forced, and never the main branch), so a lead on another machine
    can read it; `pushed` says whether that worked."""
    head = repository.git(worktree, "rev-parse", "HEAD")
    if head.returncode != 0:
        return {}
    branch = repository.git(worktree, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    work = {"commit": head.stdout.strip(), **({"branch": branch} if branch and branch != "HEAD" else {})}
    if prof and prof.get("merge") == "push" and work.get("branch") and branch != prof["branch"]:
        p = repository.git(worktree, "push", "--quiet", prof["remote"], f"HEAD:refs/heads/{branch}")
        work["pushed"] = p.returncode == 0
    return work


def work_note(blocked: dict) -> str:
    """Where a stopped builder's handoff and work are, for the next agent's task."""
    b = blocked or {}
    w = b.get("work") or {}
    out = ""
    if b.get("handoff"):
        out += (f" The builder's handoff, {b['handoff']}, says what is finished, what was tried and what to do "
                "first.")
    if w.get("commit"):
        on = f"branch {w['branch']} at {w['commit'][:12]}" if w.get("branch") else f"commit {w['commit'][:12]}"
        out += f" Its work is on {on}, which isn't merged; read it with `git show`."
    return out


def block_commit(worktree: Path, prof: dict, ref: str, module: str, wid: str) -> str:
    """Read the last block from immutable commit messages on either side of the 3.0 migration."""
    ids = [wid]
    if wid and re.fullmatch(r"WP\d+", wid):
        ids.extend(prefix + wid[2:] for prefix in ("M", "W"))
    subjects = [f"--grep=orchestrate: {module} {name} blocked:" for name in ids]
    return repository.git(worktree, "log", "-1", "--format=%H", "--fixed-strings", *subjects,
                          ref, "--", layout.done_rel(prof, module)).stdout.strip()


def block_gone(worktree: Path, prof: dict, step: dict, ref: str) -> str | None:
    """Why a Blocked work package can carry on without `unblock`, or None. A block that waits on a change at the main
    branch (Needs Context or Needs Dependency) and recorded the builder's work unmerged is answered once that work is
    on `ref`: the lead merged it by hand, say, after a merge failed. Blocks the user or a visible run answers stay."""
    w = (step.get("blocked") or {}).get("work") or {}
    if step.get("status") != "blocked" or step.get("reason") not in terms.REPLAN_LIFTS or not w.get("commit"):
        return None
    mod, mid = step["module"], step.get("work_package")
    marked = block_commit(worktree, prof, ref, mod, mid)
    if not marked or repository.is_ancestor(worktree, w["commit"], marked):
        return None  # the work was already on the main branch when it blocked, so its merging answers nothing
    heads = [w["commit"]] + ([f"refs/heads/{w['branch']}"] if w.get("branch") else [])
    if any(repository.is_ancestor(worktree, h, ref) for h in heads):
        return f"the builder's work{' on ' + w['branch'] if w.get('branch') else ''} has merged since it stopped"
    return None


def answered_line(mod: str, mid: str) -> str:
    """The end of a planner's task about a block: how to end when the plan already answers it."""
    return f" A plan you keep ends with `KEEP {mod} {mid}: builder: <where the plan provides it>`."


def planned_since_block(worktree: Path, prof: dict, mod: str, mid: str, own: bool = False) -> str | None:
    """The subject of the latest plan merged on the main branch since the work package was blocked, or None: once a
    planner has answered a Needs Dependency, by planning the missing part in the module that owns it, the block
    itself is what's left to lift. With `own`, only a plan that changed this module's plan folder counts, which is
    where a planner answers a question about its own work."""
    try:
        ref = repository.tip(worktree, prof, fetch=False)
    except helpers.TipError:
        return None
    marked = block_commit(worktree, prof, ref, mod, mid)
    if not marked:
        return None
    folder = ["--", str(Path(layout.done_rel(prof, mod)).parent) + "/"] if own else []
    return repository.git(worktree, "log", "-1", "--format=%s", "--grep=^Plan: ",
                          f"{marked}..{ref}", *folder).stdout.strip() or None


def next_for(step: dict, worktree: Path, prof: dict, proj: dict | None = None, seen: set | None = None) -> dict | None:
    """What to run after a step that isn't ready, from the same facts `next_step` read. A step Waiting On Dependency
    follows its first dependency to the module that has to move first."""
    wt, mod, mid, status = str(worktree), step["module"], step.get("work_package"), step["status"]
    reason = step.get("reason")
    if status == "can_start":
        return commandline.next_cmd(commandline.loop_cmd("run", "--module", mod, "--worktree", wt), "lead",
                                    f"{mod} {mid} is ready to build. Run it in the module's worktree; `run` "
                                    f"fast-forwards a clean "
                                    f"worktree that's behind {repository.base_ref(prof)} itself, so there's no need to "
                                    f"merge first")
    if status == "waiting" and reason == "held_on_purpose":
        return commandline.next_cmd(commandline.loop_cmd("flow", "--worktree", wt), "lead",
                                    f"{mod} {mid} is held on purpose. The holds show what needs to happen before it "
                                    f"can start")
    if status == "waiting" and reason == "for_diagnosis":
        return escalation_next("diagnosis", mod, mid, step, worktree, prof)
    if status == "design_not_approved":
        record = ((proj or {}).get(mod.upper()) or {}).get("record")
        # with `Review host: other` and a known planner, the host decided as everywhere else (a review host the
        # lead chose for this module's run is added later, by fit_next); otherwise `review` decides it
        named = prof.get("review_host") == "other" and ((record or {}).get("planner") or {}).get("host") \
            and not result_files.known_run(wt, mod).get("review_host") and not settings.route_role(prof, "design")
        host = ["--host", routing.design_review_host(prof, record, routing.default_host(prof))] if named else []
        return commandline.next_cmd(commandline.loop_cmd("review", "--module", mod, "--work-package", "design",
                                                         "--worktree", wt, *host), "lead",
                                    f"{mod}'s design hasn't passed a design review, or changed since it did")
    if status == "ready_for_review":
        if step.get("stored_status") == "ready_for_review":
            return commandline.next_cmd(commandline.loop_cmd("review", "--module", mod, "--work-package", mid,
                                                             "--commit",
                                                             step.get("commit") or repository.base_ref(prof),
                                                             "--worktree", wt), "lead",
                                        f"{mod} {mid} is Ready for Review")
        return human_next("accept", mod, mid, wt,
                          f"{mod} {mid} says done in its file, but no check or review passed it. Accept it without a "
                          "review, or have a planner set it back to in_progress, so that the script checks it and a "
                          "reviewer judges it?",
                          f"{mod} {mid} says done in its file, but no check or review passed it")
    if status == "blocked":
        if reason == "needs_quiet":
            return commandline.next_cmd(commandline.loop_cmd("run", "--module", mod, "--work-package", mid,
                                                             "--worktree", wt, "--quiet"),
                                        "lead",
                                        f"Resume {mod} {mid} so its builder can take a quiet window with `lock quiet`.")
        b = step.get("blocked") or {}
        what = status_md.repo_relative(b.get("what") or "",
                                       status_md.worktree_roots(worktree)) or "see the done-when file"
        items = b.get("items") or []
        work = work_note(b)
        if reason == "too_many_failed_reviews":
            return reopen_next(mod, mid, wt, worktree, prof)
        if gone := block_gone(worktree, prof, step, repository.base_ref(prof)):
            return commandline.next_cmd(commandline.loop_cmd("run", "--module", mod, "--worktree", wt), "lead",
                                        f"{mod} {mid} is Blocked ({what}), but {gone}, so `run` lifts the block itself "
                                        f"and "
                                        "carries on")
        if reason == "needs_human_feedback":
            return human_next("feedback", mod, mid, wt, needs_ask(worktree, prof, proj, mod, mid, items, what),
                              f"{mod} {mid} is Blocked: Needs User Feedback on {', '.join(items) or 'its items'}. "
                              "Show the user the evidence and ask; `then` resumes the builder" + work,
                              items=items, then=commandline.loop_cmd("run", "--module", mod, "--worktree", wt))
        if reason in ("needs_access", "needs_hardware"):
            kind = "approve the access prompts" if reason == "needs_access" else "connect the device"
            return commandline.next_cmd(visible_run(mod, wt), "lead",
                                        f"{mod} {mid} is Blocked: "
                                        f"{reason.replace('_', ' ').replace('human', 'user').capitalize()} ({what}). "
                                        f"The user "
                                        f"has to be at the machine to {kind}; run this while they are." + work,
                                        ask=f"Are you at the machine to {kind} for {mod} {mid}? {what}",
                                        decides="human")
        if reason == "needs_dependency":
            plan = commandline.loop_cmd("plan", "--worktree", wt, "--kind", "unblock", "--task",
                                        f"{mod} {mid} needs something no plan provides yet. The builder wrote: "
                                        f"{helpers.sentence(what)}"
                                        + work + answered_line(mod, mid))
            unblock = commandline.loop_cmd("unblock", "--module", mod, "--work-package", mid, "--worktree", wt)
            if planned := planned_since_block(worktree, prof, mod, mid):
                return commandline.next_cmd(unblock, "lead",
                                            f"{mod} {mid} is Blocked: Needs Dependency ({what}), and a plan has merged "
                                            f"since it "
                                            f"stopped ({planned}). If that plan provides what it needs, unblock it and "
                                            f"run the "
                                            "builder; if not, give it to a planner." + work, alternative=plan)
            return commandline.next_cmd(plan, "lead",
                                        f"{mod} {mid} is Blocked: Needs Dependency ({what}). A planner adds it to the "
                                        f"module "
                                        "that owns it." + work, alternative=unblock)
        if planned := planned_since_block(worktree, prof, mod, mid, own=True):
            # a planner answered the question in the plan, which changes no items, so nothing lifted the block
            told = (f"Your question was answered in the plan ({planned}). Read {mod}'s design and the notes under "
                    f"{mid} in its plan file again, then carry on.")
            return commandline.next_cmd(commandline.loop_cmd("run", "--module", mod, "--worktree", wt, "--message",
                                                             told), "lead",
                                        f"{mod} {mid} is Blocked: Needs Context ({what}), and a plan has merged since "
                                        f"it stopped "
                                        f"({planned}). If that plan answers the question, this resumes the builder "
                                        f"pointing at "
                                        "the answer, which unblocks it; if not, answer it yourself or give it to a "
                                        "planner." + work,
                                        alternative=commandline.loop_cmd("plan", "--worktree", wt,
                                                                         *commandline.module_args(mod), "--kind",
                                                                         "unblock", "--task",
                                                                         f"Unblock {mod} {mid}. The builder wrote: "
                                                                         f"{helpers.sentence(what)}" + work
                                                                         + answered_line(mod, mid)))
        return commandline.next_cmd(commandline.loop_cmd("run", "--module", mod, "--worktree",
                                                         wt) + " --message '<the missing fact>'", "lead",
                                    f"{mod} {mid} is Blocked: Needs Context ({what}). Answer it with `run --message`, "
                                    f"which "
                                    "unblocks it, or give it to a planner (`alternative`) when it is about the "
                                    "plan." + work,
                                    alternative=commandline.loop_cmd("plan", "--worktree", wt,
                                                                     *commandline.module_args(mod), "--kind", "unblock",
                                                                     "--task",
                                                                     f"Unblock {mod} {mid}. The builder wrote: "
                                                                     f"{helpers.sentence(what)}" + work
                                                                     + answered_line(mod, mid)))
    if status == "invalid":
        problems = step.get("problems") or []
        if any("aren't the ones last authorised" in p for p in problems):
            return commandline.next_cmd(commandline.loop_cmd("plan", "--worktree", wt, *commandline.module_args(mod),
                                                             "--kind", "fix", "--task", plan_task(mod, problems)),
                                                             "lead",
                                        f"{mod} {mid}'s definitions changed outside a planner turn. Re-plan them, or "
                                        f"the user "
                                        "takes the edited file as the new scope",
                                        human=adoption.human_cmd("scope", mod, mid, wt))
        return commandline.next_cmd(commandline.loop_cmd("plan", "--worktree", wt, *commandline.module_args(mod),
                                                         "--kind", "fix", "--task", plan_task(mod, problems)), "lead",
                                    f"{mod}'s plan has problems only a planner turn may fix")
    if status == "waiting" and reason == "for_planning":
        return commandline.next_cmd(commandline.loop_cmd("plan", "--worktree", wt, *commandline.module_args(mod),
                                                         "--task", next_stretch_task(mod, step.get("later") or [mid])),
                                    "lead", f"{mod}'s planned work packages are done, and its plan names more ("
                                    f"{', '.join(step.get('later') or [mid])}) with no items yet; a planner writes the "
                                    f"next ones")
    if status == "waiting":
        first = (step.get("depends_on") or [""])[0]
        other, _, rest = first.partition(":")
        if rest.endswith("(not planned)"):
            target = rest.removesuffix(" (not planned)")
            if proj and other.upper() in proj:
                return commandline.next_cmd(commandline.loop_cmd("plan", "--worktree", wt,
                                                                 *commandline.module_args(other), "--task",
                                                                 next_stretch_task(other, [target])),
                                            "lead",
                                            f"{mod} {mid} depends on {other}:{target}, which {other}'s plan names but "
                                            "hasn't planned yet")
            return commandline.next_cmd(commandline.loop_cmd("plan", "--worktree", wt, *commandline.module_args(other),
                                                             "--task", f"Plan module {other}"), "lead",
                                        f"{mod} {mid} depends on {other}, which has no done-when file yet")
        why = f"{mod} {mid} depends on {', '.join(step.get('depends_on') or [])}, not Done yet"
        seen = (seen or set()) | {mod.upper()}
        if proj and other.upper() in proj and other.upper() not in seen:
            then = next_for(record_file.next_step(other.upper(), proj), worktree, prof, proj, seen)
            if then:
                return {**then, "why": f"{why}; {then['why']}"}
        return commandline.next_cmd(commandline.loop_cmd("run", "--module", other, "--worktree", wt), "lead", why)
    if status == "in_progress_elsewhere":
        return commandline.next_cmd(commandline.loop_cmd("ready", "--worktree", wt), "lead",
                                    f"{mod} {mid} is held by {step.get('by')}; give the builder other ready work. If "
                                    f"that lead is "
                                    "gone for good, `human release` frees it, once the user says so in chat",
                                    human=adoption.human_cmd("release", mod, mid, wt))
    if status == "parked":
        return commandline.next_cmd(commandline.loop_cmd("plan", "--worktree", wt, *commandline.module_args(mod),
                                                         "--kind", "change", "--task",
                                                         f"Return {mod} {mid} to the build queue when its reason for "
                                                         f"parking is settled."),
                                    "lead", step["reason"], decides="lead")
    return None


# The order `ready` looks for something to do when nothing is ready: a step's status, with its reason where that
# changes whose move it is.
NEXT_ORDER = ("ready_for_review", "waiting:for_diagnosis", "waiting:for_planning", "design_not_approved", "blocked",
              "invalid", "waiting:on_dependency", "in_progress_elsewhere", "blocked:too_many_failed_reviews", "parked")


def step_key(step: dict) -> str:
    """The step's place in NEXT_ORDER."""
    s, reason = step["status"], step.get("reason")
    return f"{s}:{reason}" if s == "waiting" or (s == "blocked" and reason == "too_many_failed_reviews") else s


def can_start_next(can_start: list[dict]) -> dict:
    """`ready`'s `next` when work packages can start: the first one's `run`. Each entry carries its own, and the lead
    starts as many as the settings' Builders count allows, since `run` asks the user before going past it."""
    first = can_start[0]["next"]
    more = [f"{s['module']} {s.get('work_package') or ''}".strip() for s in can_start[1:]]
    return {**first, "why": first["why"] + (f". {', '.join(more)} can start too, each with the `next` in its "
                                            "`can_start` entry, up to the Builders count" if more else "")}


def nothing_ready_next(steps: list[dict], worktree: Path, prof: dict, proj: dict, ahead: list[dict] = ()) -> dict:
    """For `ready` when nothing is: the most useful next command across the modules, or planning when there are
    none, or nothing when all are finished."""
    for status in NEXT_ORDER:
        for step in steps:
            if step_key(step) == status and (out := next_for(step, worktree, prof, proj)):
                return out
    if not steps:
        return commandline.next_cmd(commandline.loop_cmd("plan", "--worktree", str(worktree), "--task",
                                                         "Plan the project"), "lead",
                                    f"no done-when files at the main branch's tip, under {prof['plans']}")
    if ahead:
        return ahead[0]["next"]
    return commandline.next_cmd(commandline.loop_cmd("plan", "--worktree", str(worktree), "--task",
                                                     "<what the user wants built next, in their words>"), "lead",
                                "every module is finished; a planner plans more only if the user wants more built",
                                decides="human",
                                ask="Every module in the plan is finished. Is there more you want built?")


NEED_FILLER = {"and", "or", "to", "of", "the", "last", "first", "module", "modules"}


def unread_need(cell: str, names: list[str]) -> str:
    """What is left of a Needs cell once its module names, work packages, numbers and joining words are taken out. In
    Thrum, SEA needed "…, CONTENT-LOOP WP1; the owner's port timing", and the user's timing isn't something the
    script can see planned, so a row with words left over isn't listed."""
    text = cell.upper()
    for m in sorted(names, key=len, reverse=True):
        text = re.sub(rf"(?<![\w-]){re.escape(m)}(?![\w-])", " ", text)
    words = re.findall(r"[\w'’-]+", re.sub(r"\bwork packages?\b", " ", text.lower()))
    return " ".join(w for w in words if w not in NEED_FILLER and not re.fullmatch(r"(?:wp)?\d+", w) and w.strip("-–"))


def work_package_needs_open(cell: str, needs: list[str], proj: dict) -> list[str]:
    """The work packages a Needs cell names, as in "ART WP2", that aren't ready to plan from: not planned yet, or, when
    the user judges them, such as a pick between options, not Done, because the plan is written from their answer."""
    open_ = []
    for m in needs:
        for mid in re.findall(rf"(?<![\w-]){re.escape(m)}[\s:]+(WP\d+)\b", cell.upper()):
            e = proj[m]
            got = next((x for x in e["doc"]["work_packages"] if x["id"].upper() == mid), None)
            if got is None or not got.get("items") or (done_when.asks_the_user(got)
                                                       and not record_file.recorded_done(got, e["record"])):
                open_.append(f"{e['stem']} {mid}")
    return open_


def chosen_ahead(worktree: Path, proj: dict) -> list[dict]:
    """A planner task for each module with work packages not started yet that depend on a work package the user judged,
    such as a pick between options, which finished after they were last authorised: they were written before the
    user's answer existed, so their quality bar and checklists are rewritten against it."""
    out = []
    for e in proj.values():
        if e["problems"]:
            continue
        for m in e["doc"]["work_packages"]:
            r = (e["record"].get("work_packages") or {}).get(m["id"]) or {}
            if not (done_when.asks_the_user(m) and record_file.recorded_done(m, e["record"])):
                continue
            at, pick = (r.get("done") or {}).get("at") or "", f"{e['stem']}:{m['id']}"
            for o in proj.values():
                if o["problems"]:
                    continue
                stale = [d["id"] for d in o["doc"]["work_packages"]
                         if d.get("status") == "not_started" and pick.upper() in
                         {str(x).upper() for x in d.get("depends_on") or []}
                         and ((((o["record"].get("work_packages") or {}).get(d["id"]) or {}).get("authorised") or {})
                              .get("at") or "") < at]
                if stale:
                    which = ", ".join(f"{o['stem']} {x}" for x in stale)
                    out.append({"module": o["stem"], "needs": [pick], "next": commandline.next_cmd(
                        commandline.loop_cmd("plan", "--worktree", str(worktree), *commandline.module_args(o["stem"]),
                                             "--kind", "change",
                                             "--task",
                                             f"The user judged {e['stem']} {m['id']}, which is Done, and the result is "
                                             f"what {which} build on. Rewrite their quality bar and `inspect` "
                                             f"checklists against "
                                             f"the option the user chose, saved where {e['stem']} {m['id']}'s User "
                                             f"Feedback and "
                                             "the settings' `References:` line say, because they were written before "
                                             "it existed"),
                        "lead", f"{which} were planned before the user's answer to {e['stem']} {m['id']}; a planner "
                                "rewrites them against it before a builder starts")})
    return out


def plan_ahead(worktree: Path, prof: dict, ref: str, proj: dict) -> list[dict]:
    """The modules to plan next, in build order: rows of the module table with no plan yet, whose Needs name only
    modules that are planned. Nobody plans a whole project up front, so planning keeps one step ahead of building:
    a module becomes worth planning once what it builds on is planned, and then a planner can run while builders do.
    Thrum, 13 Nov: `ready` held only the two work packages already building, while CONTENT-LOOP, which needs only
    APPLE-PRESENTATION, sat Not Planned Yet."""
    out = []
    for key, e in proj.items():
        # A planned module whose plan names work packages with no items yet: plan them while the last planned one builds.
        if e["problems"] or not e.get("later"):
            continue
        left = [m for m in e["doc"]["work_packages"] if not record_file.recorded_done(m, e["record"])]
        if len(left) == 1 and done_when.asks_the_user(left[0]):
            continue  # the user's answer, such as which option they chose, is what the next stretch is planned from
        if len(left) <= 1:
            later = [x["id"] for x in e["later"]]
            out.append({"module": e["stem"], "needs": [], "next": commandline.next_cmd(
                commandline.loop_cmd("plan", "--worktree", str(worktree), *commandline.module_args(e["stem"]), "--task",
                                     next_stretch_task(e["stem"], later[:2])),
                "lead", f"{e['stem']} has {'one planned work package' if left else 'no planned work packages'} left, and its "
                f"plan names more ({', '.join(later)}); a planner can write the next ones while builders run")})
    out += chosen_ahead(worktree, proj)
    rows = layout.module_table(repository.show(worktree, ref, layout.project_file(prof, "architecture"))) or []
    names = [r["module"].upper() for r in rows]
    by_n = {layout.plain_cell(r["n"]): r["module"].upper() for r in rows}
    for r in rows:
        if r["module"].upper() in proj:
            continue
        cell = layout.plain_cell(r["needs"])
        needs = [m for m in names if m != r["module"].upper()
                 and re.search(rf"(?<![\w-]){re.escape(m)}(?![\w-])", cell.upper())]
        for listed in re.findall(r"\bmodules?\s+(\d+(?:\s*(?:,|and|to|-|–)\s*\d+)*)", cell, re.I):  # "modules 1 to 10"
            parts = re.findall(r"\d+|to|-|–", listed)
            for i, x in enumerate(parts):
                if x.isdigit() and i >= 2 and parts[i - 1] in ("to", "-", "–"):
                    numbers = range(int(parts[i - 2]) + 1, int(x) + 1)
                elif x.isdigit():
                    numbers = [int(x)]
                else:
                    continue
                needs += [by_n[str(n)] for n in numbers if by_n.get(str(n)) and by_n[str(n)] not in needs]
        if cell.strip("—–-. ").lower() not in ("", "none", "nothing") and (not needs or unread_need(cell, names)):
            continue  # it needs something the script can't name, such as the user's decision: the lead decides
        if all(m in proj for m in needs) and not work_package_needs_open(cell, needs, proj):
            task = f"Plan module {r['module']}" + (f". It needs: {layout.plain_cell(r['needs'])}" if needs else "")
            out.append({"module": r["module"], "needs": needs,
                        "next": commandline.next_cmd(commandline.loop_cmd("plan", "--worktree", str(worktree),
                                                                          *commandline.module_args(r['module']),
                                                                          "--task", task), "lead",
                                                     f"{r['module']} has no plan yet, and "
                                                     + (f"{', '.join(needs)}, which it needs, "
                                                        f"{'is' if len(needs) == 1 else 'are'}"
                                                        " planned" if needs else "it needs no other module")
                                                     + "; a planner can plan it while builders run")})
    return out


def folder_drift(worktree: Path, folder: str, ref: str) -> dict[str, list[str]]:
    """Files under `folder` here that the main branch's tip doesn't have, uncommitted or committed but not merged.
    Only files whose content here differs from the tip's count, so a worktree that is merely behind reports none."""
    uncommitted = repository.names(repository.git(worktree, "diff", "-z", "--name-only", "HEAD", "--", folder))
    uncommitted |= repository.names(repository.git(worktree, "ls-files", "-z", "--others", "--exclude-standard", "--",
                                                   folder))
    base = repository.git(worktree, "merge-base", "HEAD", ref).stdout.strip()
    committed = repository.names(repository.git(worktree, "diff", "-z", "--name-only", base, "HEAD", "--",
                                                folder)) if base else set()
    differs = lambda rel: repository.file_here(worktree, rel) != repository.file_at(worktree, ref, rel)
    return {"uncommitted": sorted(p for p in uncommitted if differs(p)),
            "unmerged": sorted(p for p in committed - uncommitted if differs(p))}


def proof_only(worktree: Path, prof: dict, ref: str, rel: str) -> bool:
    """Whether `rel` is a done-when file whose work packages ask exactly what the tip's copy asks, so that it differs
    only in what a builder or the script writes: proof and statuses, which no planner merges."""
    if not ((where := layout.module_of(prof, rel)) and where[1] == "done"):
        return False
    try:
        here = json.loads(repository.file_here(worktree, rel) or b"null")
        there = json.loads(repository.file_at(worktree, ref, rel) or b"null")
        ask = lambda doc: [(m.get("id"), old_names.definitions(m)) for m in doc["work_packages"]]
        return ask(here) == ask(there)
    except (json.JSONDecodeError, TypeError, KeyError, AttributeError):
        return False


def plan_drift(worktree: Path, prof: dict, ref: str) -> dict:
    """Plan files in this worktree that the main branch's tip doesn't have: uncommitted (edited, staged or untracked) or
    committed but not merged. `run` and `ready` read plans at the tip, so these are invisible to them. Committed files
    that merge with a builder's work instead are under `with_work`, as are files in a module's folder that aren't
    its plan files, such as check scripts, changed in a build worktree (on build/<module>). A settings file
    the tip doesn't have at all is part of a first plan, so it counts too. One the tip has in another form is only
    named, under `settings_differ`: the lead changes it with `settings --set` once the user has agreed."""
    out = folder_drift(worktree, prof["plans"], ref)
    for key in ("uncommitted", "unmerged"):  # the script writes STATUS.md itself; it never waits to be merged
        out[key] = [p for p in out[key] if p != layout.status_rel(prof)]
    base = repository.git(worktree, "merge-base", "HEAD", ref).stdout.strip()
    # Committed plan files that aren't the lead's to merge, listed under `with_work`. A copy the tip has changed
    # since this branch parted is stale: merging it would undo that change, and a rebase takes the tip's copy. A
    # done-when file whose definitions match the tip's holds only a builder's proof, and a module's LOG.md goes with
    # whatever it describes. Both merge with the builder's work. In Thrum a blocked builder's branch held its own
    # proof and log and stale copies of two other modules' plans, and `next` sent the lead to `adopt`, which refused.
    stale = lambda p: bool(base) and repository.file_at(worktree, ref, p) != repository.file_at(worktree, base, p)
    keep = [p for p in out["unmerged"] if not stale(p) and not proof_only(worktree, prof, ref, p)]
    edited = {w[0] for p in keep + out["uncommitted"] if (w := layout.module_of(prof, p)) and w[1] != "log"}
    keep = [p for p in keep if not ((w := layout.module_of(prof, p)) and w[1] == "log" and w[0] not in edited)]
    out["with_work"] = sorted(set(out["unmerged"]) - set(keep))
    out["unmerged"] = keep
    if repository.git(worktree, "rev-parse", "--abbrev-ref",
                      "HEAD").stdout.strip().startswith(worktrees.build_branch("")):
        # In a module's build worktree, a file in a module's folder that isn't one of its plan files, such as a
        # check script in its checks folder, is the builder's to change. It is part of the builder's work,
        # unreviewed until its work package is, and merges with it; `adopt` would merge it to the main branch on its
        # own, split from the code it goes with. A plan file proper, such as a design revised in chat, stays the
        # lead's to adopt.
        builders = lambda p: layout.module_of(prof, p) is None and "/" in p[len(prof["plans"].rstrip("/")) + 1:]
        for key in ("uncommitted", "unmerged"):
            out["with_work"] = sorted(set(out["with_work"]) | {p for p in out[key] if builders(p)})
            out[key] = [p for p in out[key] if not builders(p)]
    here, there = repository.file_here(worktree, config.PROFILE_FILE), repository.file_at(worktree, ref,
                                                                                          config.PROFILE_FILE)
    if here is not None and there is None:
        key = "unmerged" if repository.file_at(worktree, "HEAD", config.PROFILE_FILE) == here else "uncommitted"
        out[key] = sorted(out[key] + [config.PROFILE_FILE])
    # merely behind isn't a difference to commit: the project settings here must differ from this branch's own commit of it,
    # or that commit must have changed it since the branch left the tip (folder_drift's merge-base guard)
    committed = repository.file_at(worktree, "HEAD", config.PROFILE_FILE)
    out["settings_differ"] = (here is not None and there is not None and here != there
                              and (here != committed or not base or committed != repository.file_at(worktree, base,
                                                                                                    config.PROFILE_FILE)))
    return out


def drift_fields(drift: dict, worktree: Path, step_next: dict | None = None) -> dict:
    """The fields a result carries when plan files haven't merged: the files, and `adopt` as the next command, with
    what would have been next anyway under `then`."""
    if not (drift["uncommitted"] or drift["unmerged"]):
        return {"next": step_next} if step_next else {}
    drift = {k: drift[k] for k in ("uncommitted", "unmerged")}
    files = drift["uncommitted"] + drift["unmerged"]
    note = (f"the script reads plans at the main branch's tip, and these plan files aren't there: {', '.join(files[:10])}"
            + (" (uncommitted)" if drift["uncommitted"] and not drift["unmerged"] else
               " (committed here, not merged)" if not drift["uncommitted"] else ""))
    # `adopt --then` gives the command back as its own `next`, so a lead that follows each `next` doesn't have to
    # remember it across the adopt. A decision of the user's stays under `then` only, where its ask is.
    after = (step_next or {}).get("command")
    carry = ["--then", after] if isinstance(after, str) and not (step_next.get("decides") or step_next.get("ask")) else []
    return {"unmerged_plans": {**drift, "note": note},
            "next": commandline.next_cmd(commandline.loop_cmd("adopt", "--worktree", str(worktree), *carry), "lead",
                                         f"{note}. `adopt` commits only those plan files and merges them"
                                         + ("; its `next` is then this command again" if carry else "; then run this "
                                            "again"),
                                         **({"then": step_next} if step_next else {}))}
