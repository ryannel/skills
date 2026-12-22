"""The record file: the work package records, the escalation counts and the next step."""
from __future__ import annotations

import json
import re
from pathlib import Path

import observability_model

from orchestrate import terms
from orchestrate import helpers
from orchestrate import repository
from orchestrate.plans import layout
from orchestrate.plans import old_names
from orchestrate import settings
from orchestrate.plans import done_when
from orchestrate import holds


# Set by the script on a work package whose last diagnosis answered a finding only a planner could settle.
PLANNER_DIAGNOSED = "diagnosed_for_planner_finding"


def escalation(failed_reviews: int, with_repeat: int = 0, diagnoses: int = 0, for_planner: bool = False,
               planner_diagnosed: bool = False) -> str:
    """What a work package's counts call for after a failed review. The first two start again at a diagnosis, a plan
    that changes the work package's items, or a decision of the user's. A work package gets one diagnosis, so the same counts after it block the work package.
    `for_planner` means the last review has a finding only a planner can settle, such as an item its named proof
    can't prove, or items that contradict each other; another builder turn can't, so it goes to the diagnosis now.
    Such a finding after a diagnosis for something else is new to the planner, so it gets a diagnosis of its own;
    after a diagnosis that answered one too (`planner_diagnosed`), the user decides."""
    if for_planner:
        return "diagnosis" if diagnoses == 0 or not planner_diagnosed else "too_many_failed_reviews"
    if with_repeat >= terms.REPEATS_TO_DIAGNOSE or failed_reviews >= terms.FAILED_REVIEWS_TO_DIAGNOSE:
        return "diagnosis" if diagnoses == 0 else "too_many_failed_reviews"
    if with_repeat <= 0 and failed_reviews <= 0:
        return "none"
    if with_repeat == terms.REPEATS_TO_DIAGNOSE - 1 or failed_reviews == terms.NEW_SESSION_AFTER_FAILED_REVIEWS:
        return "new_builder_session"
    return "same_builder"


def counts_of(m: dict) -> dict:
    """A work package's counts as whole numbers, 0 where it has none."""
    return {k: int(m.get(k, 0) or 0) for k in terms.COUNTS}


def planner_findings(m: dict) -> list[dict]:
    """The findings of a work package's last review that the reviewer marked for a planner, with a `planner` field
    saying why only a planner can settle them. `m` is a work package, or counts carrying its `findings`."""
    return [f for f in m.get("findings") or [] if isinstance(f, dict) and isinstance(f.get("planner"), str)
            and f["planner"].strip()]


def escalation_of(m: dict) -> str:
    """`escalation` for a work package of a done-when file."""
    return escalation(*counts_of(m).values(), for_planner=bool(planner_findings(m)),
                      planner_diagnosed=bool(m.get(PLANNER_DIAGNOSED)))


def diagnosis_cause(counts: dict) -> str:
    """Why a work package is owed a diagnosis, in the words the lead and the user read."""
    if planner_findings(counts):
        return "a reviewer found something only a planner can settle"
    return ("the same items or findings keep failing" if int(counts.get("failed_reviews_with_repeat",
                                                                        0) or 0) >= terms.REPEATS_TO_DIAGNOSE
            else "reviews keep finding something new")


def lead_retry_allowed(m: dict, entry: dict) -> bool:
    """A mechanical review-count stop, not a planner's reserved decision or a defective acceptance item."""
    if planner_findings(m) or escalation_of(m) != "too_many_failed_reviews":
        return False
    return not any(d.get("who") == "human" and (d.get("at") or "") >= (entry.get("counted_from") or "")
                   for d in entry.get("diagnoses") or [])


def blocked_after_diagnosis(counts: dict) -> str:
    """Why the script blocked a work package that reached the same counts again after its diagnosis."""
    if planner_findings(counts):
        return "a reviewer found something only a planner can settle again, after its diagnosis"
    return ("the same items or findings kept failing after its diagnosis"
            if int(counts.get("failed_reviews_with_repeat", 0) or 0) >= terms.REPEATS_TO_DIAGNOSE
            else "its reviews kept finding something new after its diagnosis")


def repeats(findings: list, earlier_names: set, earlier_items: set) -> list[str]:
    """The names of this review's findings that repeat an earlier review's: the same name, or a failure of an item
    that failed before, unless the reviewer said under `different` how it isn't the same defect."""
    return [f["name"] for f in findings if f["name"] in earlier_names
            or (f.get("item") in earlier_items and not f.get("different"))]


def items_failed_again(verdicts: dict, findings: list, earlier_items: set) -> list[str]:
    """The items this failed review didn't pass that an earlier counted review didn't pass either, whatever the
    finding and whatever its `different` says: the item still isn't done, so the review counts as a repeat."""
    now = {i for i, v in (verdicts or {}).items() if (v or "pass") != "pass"} | \
        {f.get("item") for f in findings if isinstance(f, dict) and f.get("item")}
    return sorted(now & set(earlier_items))


def repeat_words(n: int) -> str:
    """How `failed_reviews_with_repeat` reads in a sentence, so every place names the same thing."""
    return f"{n} of them on an item or a finding an earlier review had failed"


def reset_proof(work_package: dict, only_failed: bool = False) -> None:
    """Clears the builder's proof so the next Ready for Review is verified afresh. After a failed review only the items that didn't pass
    reset, unless they all passed and the failure was outside the items."""
    items = work_package["items"]
    if only_failed and any(i.get("verdict") != "pass" for i in items):
        items = [i for i in items if i.get("verdict") != "pass"]
    for i in items:
        i["builder_result"], i["evidence"] = "open", ""
        if not only_failed:
            i["verdict"], i["review"] = "", ""


def adopt(doc: dict, design: str, as_it_stands: bool = False) -> dict:
    """The record for a module the script hasn't seen before: its definitions authorised, nothing accepted, and its
    design review owed. `as_it_stands` (only for a repository that has never had a run record: a project taking up
    the script with work already done) also accepts its finished work packages, and takes a module already part-built to
    have had its design agreed."""
    rec = {"module": doc.get("module"), "adopted": True, "design": None, "work_packages": {}}
    for m in doc["work_packages"]:
        entry = {"definitions": old_names.definitions(m), "authorised": {"by": "adopted"}, "reviews": []}
        if as_it_stands and m.get("status") == "done" and (not done_when.needs_review(m, doc) or
                                                          all(i.get("verdict") == "pass" for i in m["items"])):
            entry["done"] = {"by": "adopted"}
        rec["work_packages"][m["id"]] = entry
    if any(e.get("done") for e in rec["work_packages"].values()):
        rec["design"] = {"verdict": "ok", "hash": design, "by": "adopted"}
    return rec


def unrecorded(worktree: Path, prof: dict, ref: str) -> bool:
    """Whether the repository at `ref` has never had a run record: none at `ref`, and no commit reachable from it
    ever touched one. Only then is a module adopted as it stands; once the script has written any record, a module it
    has no record for is new, whoever merged it and however."""
    listing = repository.git(worktree, "ls-tree", "-r", "--name-only", ref, "--",
                             prof["plans"] + "/").stdout.splitlines()
    if any((where := layout.module_of(prof, n)) and where[1] == "record" for n in listing):
        return False
    # any record anywhere in history, in the module folders or the older flat layout, wherever the plans folder was
    return not repository.git(worktree, "log", "-1", "--format=%H", ref, "--",
                              f":(glob)**/{layout.MODULE_FILES['record']}",
                              f":(glob)**/{layout.OLD_RECORD}", f":(glob)**/*-{layout.OLD_RECORD}").stdout.strip()


def take_up(tree: Path, prof: dict) -> list[str]:
    """In the script's first record-keeping commit in a repository that had no records, writes the record of every
    module still without one, adopted as it stands, so those modules keep what the script took them as once records
    exist. Returns the paths written."""
    written = []
    for stem in layout.modules_here(tree, prof):
        path = tree / layout.done_rel(prof, stem)
        rec_path = tree / layout.record_rel(prof, stem)
        if rec_path.exists():
            continue
        try:
            doc = json.loads(path.read_text())
        except json.JSONDecodeError:
            continue
        if done_when.validate(doc, stem.upper()):
            continue
        design = tree / layout.design_rel(prof, stem)
        helpers.write_json(rec_path, adopt(doc, helpers.text_hash(design.read_text() if design.exists() else None),
                                           True))
        written.append(layout.record_rel(prof, stem))
    return written


def entry(rec: dict, mid: str) -> dict:
    return rec.setdefault("work_packages", {}).setdefault(mid, {"reviews": []})


def recorded_done(m: dict, rec: dict) -> bool:
    e = rec.get("work_packages", {}).get(m["id"]) or {}
    return m.get("status") == "done" and bool(e.get("done")) and e.get("definitions") == old_names.definitions(m)


def authorised(m: dict, rec: dict) -> bool:
    return (rec.get("work_packages", {}).get(m["id"]) or {}).get("definitions") == old_names.definitions(m)


def design_ok(rec: dict, design: str) -> bool:
    d = rec.get("design") or {}
    return d.get("verdict") == "ok" and d.get("by") != "review_limit" and d.get("hash") == design


def under_way_on_approved_design(m: dict, rec: dict) -> bool:
    """An In Progress work package whose items were authorised before the design was last approved, and so haven't
    changed since. It keeps building while a later revision of the module's design is reviewed, since stopping it
    would only lose the work in hand; its review still waits for the design to be approved, so nothing is accepted
    under a design that isn't."""
    if m.get("status") != "in_progress" or m["id"] in ((rec.get("design") or {}).get("items_owed") or []):
        return False
    at = (((rec.get("work_packages") or {}).get(m["id"]) or {}).get("authorised") or {}).get("at")
    approved = [d.get("at") or "" for d in [*(rec.get("design_history") or []), rec.get("design") or {}]
                if d.get("verdict") == "ok" and d.get("by") != "review_limit"]
    return bool(at and approved and at <= max(approved))


# After this many failed design reviews, automatic continuation returns the decision to the lead.
DESIGN_REVIEW_ROUNDS = 2


def design_changes_in_a_row(rec: dict) -> list[dict]:
    """The counted design reviews that asked for changes since a review or the user last approved the design, oldest
    first. A review that judged a plan which changed while it ran (`not_counted`) is skipped, as everywhere. An
    approval by the round limit doesn't start the count again: when another module's revision later changes this
    design, the revision is approved as it stands rather than starting a new round of reviews, since designs that
    depend on each other would otherwise send each other back for review without end."""
    entries = sorted((d for d in [*(rec.get("design_history") or []), rec.get("design") or {}]
                      if d and not d.get("not_counted")), key=lambda d: d.get("at") or "")
    run: list[dict] = []
    for d in entries:
        if d.get("verdict") == "changes":
            run = run + [d]
        elif d.get("by") != "review_limit":
            run = []
    return run


def lead_records(worktree: Path) -> dict:
    try:
        return json.loads((repository.loop_dir(worktree) / settings.LEAD_RECORDS).read_text())
    except FileNotFoundError:
        return {}


def active_asks(records: dict, proj: dict) -> list[dict]:
    answered = {d.get("design_ask") for e in proj.values() for d in e["record"].get("decisions") or []}
    return [q for q in records.get("asks", {}).values()
            if not (q.get("answer") or q.get("dismissed") or q.get("approved") or q["id"] in answered)]


def round_limit_approval(rec: dict, design: str) -> dict | None:
    approval = rec.get("design") or {}
    if approval.get("by") == "review_limit" and approval.get("hash") == design:
        return {"by": "review_limit", "unreviewed_revision": approval.get("unreviewed_revision") or approval["hash"],
                "why": "approved by the round limit. This revision did not receive another design review"}
    return None


def project(worktree: Path, prof: dict, ref: str) -> dict[str, dict]:
    """Every module at `ref`: {MODULE: {stem, doc, record, design, problems}}, with records adopted where missing
    (as they stand only in a repository that has never had a loop record)."""
    out = {}
    records = lead_records(worktree)
    legacy = None  # asked only when a module has no record
    milestones = observability_model.milestones_in(repository.show(worktree, ref, layout.project_file(prof,
                                                                                                      "vision")) or "")
    for stem in layout.modules_at(worktree, prof, ref):
        key = stem.upper()
        try:
            doc = json.loads(repository.show(worktree, ref, layout.done_rel(prof, stem)) or "")
        except json.JSONDecodeError as e:
            doc = {"unreadable": f"{layout.done_rel(prof, stem)} isn't valid JSON: {e}"}
        design = helpers.text_hash(repository.show(worktree, ref, layout.design_rel(prof, stem)))
        old = old_names.old_names_in_doc(doc)
        problems = [f"{layout.done_rel(prof, stem)} still uses names from before 3.0 ({', '.join(old)}); run "
                    f"`migrate`"] if old else done_when.validate(doc, key, milestones)
        rec_text = repository.show(worktree, ref, layout.record_rel(prof, stem))
        rec = None
        if rec_text is not None:
            try:
                rec = json.loads(rec_text)
            except json.JSONDecodeError as e:
                problems.append(f"{layout.record_rel(prof, stem)} isn't valid JSON: {e}")
        if rec is None and not problems:
            if legacy is None:
                legacy = unrecorded(worktree, prof, ref)
            rec = adopt(doc, design, legacy)
        ids = {m.get("id") for m in doc["work_packages"] if isinstance(m, dict)} \
            if isinstance(doc, dict) and isinstance(doc.get("work_packages"), list) else set()
        out[key] = {"stem": stem, "doc": doc, "record": rec or {"work_packages": {}}, "design": design,
                    "problems": problems, "later": later_work_packages(repository.show(worktree, ref,
                                                                                       layout.plan_rel(prof, stem)),
                                                                                       ids)}
    for hold in [*(h for h in records.get("holds", {}).values() if not h.get("released")),
                 *(q for q in active_asks(records, out) if q.get("design_approval"))]:
        if e := out.get(hold["module"].upper()):
            e.setdefault("build_holds", []).append(hold)
    return out


def later_work_packages(plan: str | None, ids: set) -> list[dict]:
    """The work packages a module's PLAN.md names that its done-when file doesn't have yet, in order: [{id, name}]. A
    planner plans a module a stretch at a time, writing items only for the next work package or two and naming the
    rest by their outcome, so the module isn't finished while any are left, and a planner writes their items
    before a builder reaches them."""
    return [{"id": m.group(1), "name": re.sub(r":\s*done\s*$", "", m.group(2).strip(), flags=re.I)}
            for m in old_names.LATER_HEADING.finditer(plan or "") if m.group(1) not in ids]


def need_cycles(proj: dict) -> dict[str, str]:
    """Modules caught in a cycle of needs (counting the order of work packages within a module), with the cycle."""
    edges = {}
    for key, e in proj.items():
        if e["problems"]:
            continue
        ms = e["doc"]["work_packages"]
        for index, m in enumerate(ms):
            deps = done_when.needs_of(m, key) + ([(key, ms[index - 1]["id"])] if index else [])
            edges[(key, m["id"])] = [d for d in deps if d != (key, m["id"])]
    found, done_nodes = {}, set()
    for start in edges:
        stack, path, on_path = [(start, iter(edges[start]))], [start], {start}
        while stack:
            node, children = stack[-1]
            child = next(children, None)
            if child is None:
                stack.pop()
                on_path.discard(path.pop())
                done_nodes.add(node)
            elif child in on_path:
                cycle = path[path.index(child):] + [child]
                text = " -> ".join(f"{a}:{b}" for a, b in cycle)
                for a, _ in cycle:
                    found.setdefault(a, text)
            elif child not in done_nodes and child in edges:
                stack.append((child, iter(edges[child])))
                path.append(child)
                on_path.add(child)
    return found


def blocked_of(m: dict) -> dict:
    """A blocked work package's `blocked` object, {"reason", "items"?, "what"}, whatever shape the file gave it."""
    b = m.get("blocked")
    if isinstance(b, dict) and b.get("reason") in terms.BLOCK_REASONS:
        return b
    return {"reason": "needs_context", "what": b if isinstance(b, str) else ""}


def dependency_state(m: dict, key: str, proj: dict) -> tuple[list[str], list[str]]:
    """The current prerequisites, independent of an older execution block."""
    waiting, problems = [], []
    for mod, mid in done_when.needs_of(m, key):
        other = proj.get(mod)
        if other is None:
            waiting.append(f"{mod}:{mid} (not planned)")
            continue
        if other["problems"]:
            problems.append(f"depends on {mod}:{mid}, but {mod}'s done-when file is invalid")
            continue
        target = next((x for x in other["doc"]["work_packages"] if x.get("id") == mid), None)
        if target is None and any(x["id"] == mid for x in other.get("later") or []):
            waiting.append(f"{mod}:{mid} (not planned)")
        elif target is None:
            problems.append(f"depends on {mod}:{mid}, which isn't in {mod}'s done-when file or its plan")
        elif target.get("status") == "blocked" and blocked_of(target)["reason"] == "too_many_failed_reviews":
            problems.append(f"depends on {mod}:{mid}, which is Blocked: Too Many Failed Reviews")
        elif not recorded_done(target, other["record"]):
            waiting.append(f"{mod}:{mid}")
    return waiting, problems


def next_step(key: str, proj: dict, holds: dict | None = None, me: str = "", *,
              include_design_package: bool = False) -> dict:
    """What the module's next work package is waiting for. The one predicate behind `ready`, `status` and `run`."""
    e = proj[key]
    base = {"module": e["stem"]}
    if e["problems"]:
        return {**base, "status": "invalid", "problems": e["problems"][:10]}
    doc, rec = e["doc"], e["record"]
    if approval := round_limit_approval(rec, e["design"]):
        base["design_approval"] = approval
    parked = None
    for m in doc["work_packages"]:
        if recorded_done(m, rec):
            continue
        out = {**base, "work_package": m["id"], "name": m.get("name", ""), "stored_status": m.get("status")}
        if not authorised(m, rec):
            return {**out, "status": "invalid", "problems": [
                f"{m['id']}: its definitions aren't the ones last authorised by a planner turn, the user, or "
                f"`adopt` while the module was a draft (see {e['stem']}/{layout.MODULE_FILES['record']}); re-plan it, "
                f"or run "
                "`human scope`"]}
        if m.get("status") == "parked":
            parked = parked or {**out, "status": "parked", "reason": m["park_reason"]}
            continue
        blocked = blocked_of(m) if m.get("status") == "blocked" else None
        if blocked:
            waiting, problems = dependency_state(m, key, proj)
            if waiting and not problems and blocked["reason"] not in ("too_many_failed_reviews", "needs_human_feedback"):
                return {**out, "status": "waiting", "reason": "on_dependency", "depends_on": waiting,
                        "blocked": blocked}
            return {**out, "status": "blocked", "reason": blocked["reason"], "blocked": blocked,
                    **({"decides": "lead"} if blocked["reason"] == "too_many_failed_reviews" and
                       lead_retry_allowed(m, (rec.get("work_packages") or {}).get(m["id"]) or {}) else {})}
        holding = [h for h in e.get("build_holds", []) if h.get("work_package") in (None, m["id"])]
        held_step = {**out, "status": "waiting", "reason": "held_on_purpose", "holds": holding} if holding else None
        if (not design_ok(rec, e["design"]) or m["id"] in ((rec.get("design") or {}).get("items_owed") or [])) and \
                not under_way_on_approved_design(m, rec):
            return held_step or {**(out if include_design_package else base), "status": "design_not_approved"}
        if escalation_of(m) == "diagnosis":
            # repeated failures, or many new ones: another build would only repeat them until a planner looks
            return {**out, "status": "waiting", "reason": "for_diagnosis", "cause": diagnosis_cause(m),
                    **({"findings": planner_findings(m)} if planner_findings(m) else {}),
                    "escalation": "diagnosis", "failed_reviews": int(m.get("failed_reviews", 0) or 0),
                    "failed_reviews_with_repeat": int(m.get("failed_reviews_with_repeat", 0) or 0)}
        # Ready for Review with no record of the script's checks was set by a builder before 2.1.0. It isn't owed a
        # review: `run` takes it like any work package it builds, runs the checks, and records it if they pass.
        if (m.get("status") == "ready_for_review" and ready_current(rec["work_packages"].get(m["id"]))) or \
                (m.get("status") == "done" and done_when.needs_review(m, doc, rec["work_packages"].get(m["id"]))):
            ready = ready_record(rec["work_packages"].get(m["id"]))
            return {**out, "status": "ready_for_review", "commit": ready.get("commit")}
        if held_step:
            return held_step
        waiting, problems = dependency_state(m, key, proj)
        if problems:
            return {**out, "status": "invalid", "problems": [f"{m['id']}: {p}" for p in problems]}
        if waiting:
            return {**out, "status": "waiting", "reason": "on_dependency", "depends_on": waiting}
        holder = (holds or {}).get((key, m["id"]))
        if holder and holder != me:
            return {**out, "status": "in_progress_elsewhere", "by": holder}
        return {**out, "status": "can_start"}
    if later := e.get("later"):
        if holding := [h for h in e.get("build_holds", []) if h.get("work_package") in (None, later[0]["id"])]:
            return {**base, "status": "waiting", "reason": "held_on_purpose", "work_package": later[0]["id"],
                    "name": later[0]["name"], "holds": holding}
        return {**base, "status": "waiting", "reason": "for_planning", "work_package": later[0]["id"],
                "name": later[0]["name"], "later": [x["id"] for x in later]}
    return parked or {**base, "status": "finished"}


def ready_record(entry: dict | None) -> dict:
    """A work package's Ready for Review record in the record file: the commit, the checks the script ran on it and the
    builder's tokens. Records written before 2.1.0 keep it under `claim`, until `migrate` renames it."""
    entry = entry or {}
    return entry.get("ready_for_review") or entry.get("claim") or {}


def state_at(worktree: Path, commit: str, rel: str, mid: str) -> str | None:
    """The status of work package `mid` in the done-when file `rel` at `commit`, or None if it can't be read."""
    try:
        doc = old_names.upgrade_doc(json.loads(repository.show(worktree, commit, rel) or ""))
        return done_when.find(doc, mid).get("status")
    except (ValueError, TypeError, AttributeError, KeyError, SystemExit):
        return None


def ready_current(entry: dict | None) -> bool:
    """Whether the work package's Ready for Review record belongs to its current round: there is one, and no failed
    review came after it. A failed review leaves the old record in place, so a work package set Ready for Review again
    without the script's checks would otherwise look checked. The times are in whole seconds, and no review ends in the
    second its work was recorded, so a tie means the record is the later one."""
    ready = ready_record(entry)
    if not ready:
        return False
    last = ((entry or {}).get("reviews") or [{}])[-1]
    return not (last.get("verdict") == "fail" and (last.get("at") or "") > (ready.get("at") or ""))


def read_project(worktree: Path, prof: dict) -> tuple[str, dict]:
    try:
        ref = repository.tip(worktree, prof)
    except helpers.TipError as e:
        raise SystemExit(f"error: {e}")
    proj = project(worktree, prof, ref)
    for k, cycle in need_cycles(proj).items():
        proj[k]["problems"].append(f"its needs form a cycle: {cycle}")
    holds.sync_holds(worktree, prof)
    return ref, proj
