"""Adopting a planner's changes to the plan files, after checking them."""
from __future__ import annotations

import argparse
import copy
import json
import os
import re
from pathlib import Path

import observability_model

from orchestrate import config
from orchestrate import terms
from orchestrate import helpers
from orchestrate import commandline
from orchestrate import repository
from orchestrate.plans import layout
from orchestrate import evidence
from orchestrate.plans import old_names
from orchestrate.plans import done_when
from orchestrate import holds
from orchestrate.plans import record_file
from orchestrate import registry


def human_cmd(verb: str, mod: str, mid: str, wt: str, items: list[str] | str | None = None) -> str:
    """The `human` command the lead runs once the user has decided in chat, with their words to fill in. Feedback
    also takes the question the lead asked, and every item the user's words cover."""
    items = [items] if isinstance(items, str) else list(items or [])
    if verb == "feedback":
        return (commandline.loop_cmd("human", "feedback", "--module", mod, "--work-package", mid,
                                     *[x for i in items for x in ("--item", i)], "--worktree", wt) +
                " --asked '<the question you asked the user>' --said '<what the user said, in their words>'")
    return (commandline.loop_cmd("human", verb, "--module", mod, "--work-package", mid,
                                 *[x for i in items for x in ("--item", i)],
                                 "--worktree", wt) + " --text '<what the user said, in their words>'")


def adoptable(prof: dict, worktree: Path, ref: str, p: str) -> str | None:
    """Why `adopt` won't merge the path `p`, or None: it merges plan files and a first settings file."""
    plans = prof["plans"] + "/"
    if p == config.PROFILE_FILE:
        if repository.file_at(worktree, ref, p) is not None:
            return (f"{p} differs from the one at {repository.base_ref(prof)}; adopt doesn't merge a changed settings "
                    f"file on an "
                    "existing project, because the settings carry the user's permissions. Once the user has agreed, "
                    "the lead changes each line with `settings --set LABEL VALUE --said '<the user's words>'`, which "
                    "keeps their words in the commit")
        return None
    if p == layout.status_rel(prof):
        return (f"{p} is written by the script from the records after each one it merges, so a change to it by hand "
                f"would only be overwritten; set it back with `git checkout -- {p}`")
    if p.startswith(plans):
        if (where := layout.module_of(prof, p)) and where[1] == "record" or p.endswith(("-" + layout.OLD_RECORD,
                                                                                        "/" + layout.OLD_RECORD)):
            return f"{p} is a record file, which only the script writes"
        return next(iter(flat_names(prof, [p])), None)
    if evidence.inside(p, prof["evidence"]):
        return (f"{p} is evidence, which stays in the working folder at {prof['evidence']} and is never committed, "
                "because git holds only what the project needs to build and run")
    return (f"{p} isn't a plan file under {plans} or a first {config.PROFILE_FILE}; commit and merge it another way")


def building_begun(doc: dict, record: dict, held: dict, key: str) -> bool:
    """Whether building has started on a module: a work package past `not_started`, a Ready for Review record, a review or
    an acceptance."""
    return any(m.get("status") != "not_started" for m in doc.get("work_packages") or []) or \
        any(record_file.ready_record(e) or e.get("reviews") or e.get("done") for e in (record.get("work_packages")
                                                                                       or {}).values()) or \
        any(k == key for k, _ in held)


def design_passed(record: dict) -> bool:
    """Whether a design review of the module has ever passed (or the user or an adoption agreed its design). Until
    then its definitions are a draft, which the owed design review will judge. Once passed, a later DESIGN CHANGES
    doesn't make it a draft again, so the history counts as well as the latest verdict; a review that judged a plan
    which changed while it ran (`not_counted`) never counts."""
    return any(d.get("verdict") == "ok" and not d.get("not_counted")
               for d in [*(record.get("design_history") or []), record.get("design") or {}])


def draft_closed(worktree: Path, prof: dict, doc: dict, record: dict, key: str) -> str | None:
    """Why `adopt` may no longer authorise changed definitions on a module, or None while they're a draft: a design
    review has passed, or building has begun (a Ready for Review record, review, acceptance, a work package past open, or a run holding
    the module's lock)."""
    if design_passed(record):
        return "a design review of it has passed"
    holds.sync_holds(worktree, prof)
    if building_begun(doc, record, holds.holds(worktree), key):
        return "building on it has begun"
    if registry.run_holder(Path(repository.git_common_dir(worktree)) / "orchestrate", key) not in (None, os.getpid()):
        return "a run holds it"
    return None


class AdoptRace(Exception):
    """A module stopped being a draft between adopt's check and its merging."""


ADOPT_WHY = "revised before the module's design review passed; that review judges these definitions"


PLAN_WORDS = 1500  # a plan holds the present only; past this it has started to collect history or design
LOG_ENTRY_LINES = 8  # a log entry is a few lines, with the detail linked from the evidence folder
STATUS_LINE = re.compile(r"^\s*(?:[-*]\s+)?(?:\*\*)?(Now|Next|Blocked|Work package|Reviews):", re.MULTILINE)
DONE_HEADING = re.compile(r"^##\s+WP\d+\b.*:\s*done\s*$", re.IGNORECASE)
FENCE = re.compile(r"^```.*?^```[^\n]*$", re.MULTILINE | re.DOTALL)


def plan_text_problems(rel: str, text: str) -> list[str]:
    """What is wrong with a module's PLAN.md, each said so that a planner can fix it. A plan holds the present only:
    one `##` heading per work package, a short note for the builder under the current and later ones, and the open
    assumptions."""
    out = []
    words = len(text.split())
    if words > PLAN_WORDS:
        out.append(f"{rel} is {words} words. A plan holds only the present, so keep it under about {PLAN_WORDS:,}: "
                   "move history to LOG.md and design to DESIGN.md")
    body = FENCE.sub("", text)  # an example in a code block isn't the plan's own structure
    if m := STATUS_LINE.search(body):
        out.append(f"{rel} has a `{m.group(1)}:` line. The script knows each work package's status and shows it in "
                   "STATUS.md, so delete status lines from the plan")
    if re.search(r"^###\s", body, re.MULTILINE):
        out.append(f"{rel} has a `###` heading. Give each work package one `##` heading and nothing under it but a "
                   "short note for its builder; design goes in DESIGN.md and history in LOG.md")
    if re.search(r"^##\s+Log\s*$", body, re.MULTILINE | re.IGNORECASE):
        out.append(f"{rel} has a `## Log` section. Move its entries to LOG.md beside it")
    lines = body.splitlines()
    for n, line in enumerate(lines):
        if DONE_HEADING.match(line.strip()):
            under = []
            for rest in lines[n + 1:]:
                if rest.startswith("## ") or rest.startswith("# "):
                    break
                if rest.strip():
                    under.append(rest)
            if len(under) > 1:
                out.append(f"{rel}: under `{line.strip()}` there are {len(under)} lines. A work package that is done "
                           "keeps one line, a link to its review; move anything worth keeping to LOG.md")
    return out


def log_text_problems(rel: str, text: str) -> list[str]:
    """What is wrong with a module's LOG.md: an entry (a `- ` line and the lines that continue it) that runs past a
    few lines."""
    entries, current = [], None
    for line in FENCE.sub("", text).splitlines():
        if line.startswith("- "):
            current = [line]
            entries.append(current)
        elif current is not None and line.strip() and not line.startswith("#"):
            current.append(line)
        else:
            current = None
    long = [e for e in entries if len(e) > LOG_ENTRY_LINES]
    if not long:
        return []
    return [f"{rel} has {len(long)} {'entry' if len(long) == 1 else 'entries'} longer than {LOG_ENTRY_LINES} lines "
            f"(the first starts \"{long[0][0][:60]}\"). Keep each entry to a few lines, and put the detail in the "
            "evidence folder with a link to it"]


def removal_problem(worktree: Path, tree: Path, prof: dict, start: str, before: dict, stem: str) -> str | None:
    """Why a planner turn that deleted `stem`'s record may not drop the module, or None when it may. A module goes
    whole: its folder, record included, and its row in the module table, and only while none of its work packages has
    started, since a record of work begun or done is the only account of it. Another module that depends on it would
    wait for it for ever."""
    rec_text = repository.show(worktree, start, layout.record_rel(prof, stem))
    try:
        record = json.loads(rec_text) if rec_text else {}
    except json.JSONDecodeError:
        record = {}
    doc = before.get(stem) or {}
    begun = [m.get("id") for m in doc.get("work_packages") or [] if isinstance(m, dict) and (
        m.get("status") not in (None, "not_started") or any(i.get("builder_result") not in (None, "open")
                                                              for i in m.get("items") or [] if isinstance(i, dict)))]
    begun += [mid for mid, e in (record.get("work_packages") or {}).items() if isinstance(e, dict) and (
        e.get("reviews") or e.get("ready_for_review") or e.get("done")) and mid not in begun]
    keep = (f"To leave {stem} out of the plan, keep its folder and record, and remove from its done-when file only "
            "the work packages that haven't started; if the user wants the started work dropped too, tell them in your "
            "report, since only they can decide that")
    if begun:
        return (f"deleted {layout.record_rel(prof, stem)}, but {stem} {', '.join(begun)} "
                f"{'has' if len(begun) == 1 else 'have'} started, and the record is the only account of that work. "
                + keep)
    if (tree / layout.done_rel(prof, stem)).exists():
        return (f"deleted {layout.record_rel(prof, stem)} but not {stem}'s done-when file. Only the script writes "
                f"record "
                f"files; to drop {stem}, delete its whole folder and its row in the module table")
    if registry.run_holder(Path(repository.git_common_dir(worktree)) / "orchestrate", stem.upper()) is not None:
        return f"deleted {stem}'s folder while a run holds {stem}. " + keep
    arch = layout.project_file(prof, "architecture")
    path = tree / arch
    rows = layout.module_table(path.read_text(encoding="utf-8", errors="replace")) if path.is_file() else None
    if rows and any(r["module"].upper() == stem.upper() for r in rows):
        return f"deleted {stem}'s folder but not its row in the module table in {arch}; remove the row too"
    needing = []
    for other in layout.modules_here(tree, prof):
        try:
            work_packages = json.loads((tree / layout.done_rel(prof, other)).read_text()).get("work_packages") or []
        except (OSError, ValueError, AttributeError):
            continue  # a file that doesn't parse has its own problem
        needing += [f"{other} {m.get('id')}" for m in work_packages if other.upper() != stem.upper()
                    and isinstance(m, dict) and any(mod == stem.upper() for mod, _ in done_when.needs_of(m,
                                                                                                         other.upper()))]
    if needing:
        return (f"deleted {stem}'s folder, but {', '.join(needing)} {'depends' if len(needing) == 1 else 'depend'} "
                f"on it; change {'its' if len(needing) == 1 else 'their'} `depends_on` too")
    return None


def plan_checks(tree: Path, prof: dict, paths: list[str]) -> list[str]:
    """The plan checks for those of `paths` that are a module's PLAN.md or LOG.md, read from `tree`."""
    out = []
    for p in paths:
        where = layout.module_of(prof, p)
        if not where or where[1] not in ("plan", "log") or not (tree / p).is_file():
            continue
        text = (tree / p).read_text(errors="replace")
        out += plan_text_problems(p, text) if where[1] == "plan" else log_text_problems(p, text)
    return out


def flat_names(prof: dict, paths: list[str]) -> list[str]:
    """Plan files written under the old flat names, which the script no longer reads."""
    out = []
    for p in paths:
        folder, _, name = p.rpartition("/")
        if folder != prof["plans"]:
            continue
        for pattern, filename in FLAT_NAMES:
            suffix = pattern.removeprefix("{}")
            if suffix.startswith("-") and name.endswith(suffix) and (stem := name.removesuffix(suffix)):
                out.append(f"{p} uses the old flat name, which the script doesn't read; write it as "
                           f"{prof['plans']}/{stem}/{filename}")
                break
    return out


def stray_plans(worktree: Path, prof: dict) -> list[str]:
    """Tracked plan files outside the plans folder (a PLAN.md or <name>-PLAN.md), which no agent is pointed to."""
    listed = repository.git(worktree, "ls-files").stdout.splitlines()
    return [p for p in listed if (p.rpartition("/")[2] == "PLAN.md" or p.endswith("-PLAN.md"))
            and not p.startswith(prof["plans"] + "/")]


def authorise_doc(doc: dict, record: dict, stamp: dict, before: dict | None = None) -> None:
    """Records `doc`'s definitions as authorised in `record`. A work package whose definitions changed loses its proof,
    since that proof proved something else, and goes back to not_started. One that changed from `before`, the
    authorised document, only in how its checks run (RUN_KEYS) keeps its status and proof, and the change is noted."""
    old = {m.get("id"): m for m in (before or {}).get("work_packages") or [] if isinstance(m, dict)}
    for m in doc["work_packages"]:
        e = record["work_packages"].get(m["id"])
        if e and e.get("definitions") == old_names.definitions(m):
            continue
        if done_when.relabel_only(old.get(m["id"]), m, e):
            e["definitions"] = old_names.definitions(m)
            e.setdefault("run_changes", []).append(stamp)
            continue
        if e:
            record_file.reset_proof(m)
            if m.get("status") in ("in_progress", "ready_for_review", "done"):
                m["status"] = "not_started"
            elif m.get("status") == "blocked" and record_file.blocked_of(m)["reason"] in terms.REPLAN_LIFTS:
                # a planner changed what the work package asks for, which is how it answers these blocks. In Thrum
                # CULLING WP3 stayed Blocked after its re-plan and design review, and `next` asked for a plan again
                m["status"] = "not_started"
                m.pop("blocked", None)
        record["work_packages"][m["id"]] = {"definitions": old_names.definitions(m), "reviews": (e or {}).get("reviews",
                                                                                                              []),
                                         "authorised": stamp,
                                         **({"human_feedback": e["human_feedback"]} if (e or {}).get("human_feedback")
                                            else {})}
    for gone in set(record["work_packages"]) - {m["id"] for m in doc["work_packages"]}:
        del record["work_packages"][gone]


def adopt_problems(worktree: Path, prof: dict, ref: str, base: str, paths: list[str]) -> tuple[list[str], list[str],
                                                                                              dict | None, set]:
    """(why these files can't merge as they stand, the modules whose changed definitions adopt will authorise, a
    `next` for a refusal that has one, and those of the modules whose only change is how checks run, which adopt
    authorises whether or not they're still a draft). Refused: files adopt doesn't merge, a done-when file that's invalid or grants
    what a plan can't, a file the tip changed since this worktree's copy was made (merging it would undo that
    change), changed definitions on a module where building has begun, and anything `ready` would then call
    invalid. While nothing has been built on a module, adopt is how an in-chat planner's changes merge, so it
    authorises them as a `plan` would."""
    problems = [why for p in paths if (why := adoptable(prof, worktree, ref, p))]
    problems += plan_checks(worktree, prof, [p for p in paths if not adoptable(prof, worktree, ref, p)])
    vision_rel = layout.project_file(prof, "vision")
    vision = repository.file_here(worktree, vision_rel) if vision_rel in paths else repository.file_at(worktree, ref,
                                                                                                       vision_rel)
    milestones = observability_model.milestones_in((vision or b"").decode(errors="replace"))
    proj = record_file.project(worktree, prof, ref)
    if vision_rel in paths:
        for entry in proj.values():
            if layout.done_rel(prof, entry["stem"]) not in paths:
                problems += [f"{entry['stem']}: {problem}" for problem in
                             done_when.milestone_mark_problems(entry["doc"], milestones)]
    holds.sync_holds(worktree, prof)
    held = holds.holds(worktree)
    authorise, adopted, refusal, run_only = [], [], None, set()
    for p in paths:
        if adoptable(prof, worktree, ref, p):
            continue
        if base and repository.file_at(worktree, ref, p) != repository.file_at(worktree, base, p):
            problems.append(f"{p} changed at {repository.base_ref(prof)} since this worktree's copy; rebase this "
                            f"worktree onto "
                            "it first, so merging doesn't undo that change")
        if not ((where := layout.module_of(prof, p)) and where[1] == "done"):
            continue
        if (here := repository.file_here(worktree, p)) is None:
            continue
        stem = where[0]
        key = stem.upper()
        try:
            doc = json.loads(here)
        except json.JSONDecodeError as e:
            problems.append(f"{p} isn't valid JSON: {e}")
            continue
        if found := done_when.validate(doc, key, milestones):
            problems += [f"{p}: {x}" for x in found]
            continue
        before = repository.file_at(worktree, ref, p)
        try:
            problems += [f"{p}: {x}" for x in done_when.milestone_mark_changes(json.loads(before) if before else None,
                                                                               doc)]
        except json.JSONDecodeError:
            pass
        if before is not None:  # an existing module: the file can change only as a planner may change it
            try:
                problems += [f"{p}: {x}" for x in done_when.delta_problems(json.loads(before), doc, "plan")]
            except json.JSONDecodeError:
                pass
        rec_text = repository.show(worktree, ref, layout.record_rel(prof, stem))
        design = repository.file_here(worktree, layout.design_rel(prof, stem))
        entry_ = {"stem": stem, "doc": copy.deepcopy(doc), "problems": [],
                  "design": helpers.text_hash(design.decode() if design is not None else None)}
        if rec_text is None:
            # as `ready` will
            entry_["record"] = record_file.adopt(doc, entry_["design"], record_file.unrecorded(worktree, prof, ref))
        else:
            record = json.loads(rec_text)
            try:
                was = {m.get("id"): m for m in (json.loads(before) if before else {}).get("work_packages") or []}
            except json.JSONDecodeError:
                was = {}
            relabelled = [m["id"] for m in doc["work_packages"]
                          if done_when.relabel_only(was.get(m["id"]), m, record.get("work_packages", {}).get(m["id"]))]
            changed = [m["id"] for m in doc["work_packages"] if not record_file.authorised(m,
                                                                                           record)
                                                                                           and m["id"] not in relabelled]
            changed += [mid for mid in record.get("work_packages", {}) if mid not in {m["id"] for m in doc["work_packages"]}]
            closed = draft_closed(worktree, prof, json.loads(before) if before else {}, record, key) \
                if changed else None
            if closed:
                problems.append(f"{p}: changes the definitions of {', '.join(changed)}, and {closed}, so they're no "
                                "longer a draft: the change needs a planner turn (`plan`) or the user (`human scope`)")
                refusal = commandline.next_cmd(commandline.loop_cmd("plan", "--worktree", str(worktree),
                                                                    *commandline.module_args(stem), "--kind", "fix",
                                                                    "--task",
                                                                    f"Re-plan {stem}: the changes in {p} that adopt "
                                                                    f"refused"), "lead",
                                               f"{stem}'s definitions are no longer a draft ({closed}); a planner turn "
                                               f"re-plans "
                                               "them, or the user takes the edited file as the new scope",
                                               human=human_cmd("scope", stem, changed[0], str(worktree)))
                continue
            if changed or relabelled:
                authorise.append(stem)
                if not changed:
                    run_only.add(stem)
                authorise_doc(entry_["doc"], record, {"by": "adopt", "why": ADOPT_WHY},
                              before={"work_packages": list(was.values())})
            entry_["record"] = record
        proj[key] = entry_
        adopted.append(key)
    if not problems and adopted:  # `ready` must not call invalid what adopt merges
        for k, cycle in record_file.need_cycles(proj).items():
            proj[k]["problems"].append(f"its needs form a cycle: {cycle}")
        for key in adopted:
            step = record_file.next_step(key, proj, held, repository.me(worktree))
            if step["status"] == "invalid":
                problems += [f"{proj[key]['stem']}: {x}" for x in step.get("problems") or []]
    return problems, authorise, refusal, run_only


def adopted_next(a: argparse.Namespace, worktree: Path, why: str) -> dict:
    """`next` once adopt has nothing left to merge: the command it was run for (`--then`), else `ready`."""
    if getattr(a, "then", None):
        return commandline.next_cmd(a.then, "lead",
                                    "the plan files are merged; this is the command adopt was run for, which "
                                        "now reads them at the main branch's tip")
    return commandline.next_cmd(commandline.loop_cmd("ready", "--worktree", str(worktree)), "lead", why)


def settle_scoped(worktree: Path, prof: dict, rel: str) -> str:
    """After `human scope` merged the user's edited done-when file through the script's own checkout, this worktree
    still holds the edit uncommitted. Sets it back and fast-forwards, so the tree is clean and on the tip; or says
    what's left when it can't."""
    try:
        ref = repository.tip(worktree, prof)
    except helpers.TipError as e:
        return f"not updated: {e}"
    if not repository.is_ancestor(worktree, "HEAD", ref):
        return (f"left as it was: this worktree has commits of its own; set {rel} back with `git checkout -- {rel}`, "
                f"then rebase onto {repository.base_ref(prof)}")
    edited = repository.file_here(worktree, rel)
    repository.git(worktree, "checkout", "--quiet", "HEAD", "--", rel)
    if repository.git(worktree, "merge", "--ff-only", "--quiet", ref).returncode == 0:
        return f"fast-forwarded to {repository.base_ref(prof)}; {rel} here is now the scoped file at the tip"
    if edited is not None:
        (worktree / rel).write_bytes(edited)
    return (f"behind {repository.base_ref(prof)}: other local changes refused the fast-forward, so your edit to {rel} "
            f"is still "
            f"here uncommitted; `git checkout -- {rel}` and fast-forward once those are dealt with")


FLAT_NAMES = (("{}.md", "DESIGN.md"), ("{}-PLAN.md", "PLAN.md"), ("{}-DONE.json", "DONE.json"),
              ("{}-ACCEPTED.json", "RECORD.json"), ("{}-" + old_names.OLD_VISION, old_names.OLD_VISION))
