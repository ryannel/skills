"""STATUS.md, the page that shows each module's progress, written from the records."""
from __future__ import annotations

import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from orchestrate import helpers
from orchestrate import repository
from orchestrate.plans import layout
from orchestrate import evidence
from orchestrate.plans import old_names
from orchestrate.plans import record_file
from orchestrate import building


def worktree_roots(worktree: Path) -> list[str]:
    """The folders of every worktree of the repository, as git lists them and as they resolve, longest first."""
    out = repository.git(worktree, "worktree", "list", "--porcelain").stdout if worktree else ""
    roots = {r for line in out.splitlines() if line.startswith("worktree ")
             for r in (line[len("worktree "):], str(Path(line[len("worktree "):]).resolve()))}
    roots |= {r[len("/private"):] for r in roots if r.startswith("/private/")}  # macOS's /var is /private/var
    return sorted(roots, key=len, reverse=True)


def repo_relative(text: str, roots: list[str]) -> str:
    """`text` with paths inside the repository's worktrees made relative to the repository, as every agent's
    checkout has them. In Thrum some Blocked messages linked to one builder's worktree, which other agents and the
    user's page can't open."""
    for root in roots:
        text = re.sub(re.escape(root.rstrip("/")) + r"/(?=\S)", "", text)
    return text


LINK_MARK = "\x1f"  # marks a link target the report wrote itself, so quoted text's links are never touched


def md_link(text: str, target: str) -> str:
    return f"[{text}]({LINK_MARK}{target})"


def evidence_link(worktree: Path, prof: dict, text: str, target: str) -> str:
    """A link to a file in the working folder while it is there, and its path as text once `cleanup` has cleared it,
    so a page in git never carries a link that is broken."""
    if evidence.inside(target, prof["evidence"]) and not evidence.evidence_file(worktree, prof, target).exists():
        return f"{text} `{target}` (cleared)"
    return md_link(text, target)


def relink(text: str, folder: str | None, root: str | None = None) -> str:
    """The report's own links (from `md_link`), with targets written from the repository root made relative to a
    file in `folder`, so they resolve where the file is opened; with no folder, left as they are. `folder` is from
    the repository root too, unless `root`, the repository's folder, is given, when it can be anywhere. Links in
    quoted text (the user's words) aren't the report's, and stay as written; an assumption's are made the report's
    by `assumptions`."""
    def fix(m: re.Match) -> str:
        if not folder:
            return f"]({m.group(1)})"
        return f"]({os.path.relpath(os.path.join(root, m.group(1)) if root else m.group(1), folder)})"
    return re.sub(r"\]\(" + LINK_MARK + r"([^)\s]+)\)", fix, text)


ASSUMPTION = re.compile(r"^\s*(?:[-*]\s+)?(?:\*\*)?Assumption:(?:\*\*)?\s*(.+?)\s*$", re.MULTILINE)


def assumptions(text: str | None, rel: str | None = None) -> list[str]:
    """The readings a planner chose for the user to overturn: each line of a module's PLAN.md that starts `Assumption:`
    (a list bullet or bold marker before it is fine). One line each; a reading continued on the next line is cut.
    Given the plan's path `rel`, a relative link in a line is rewritten as a report link (`md_link`), so it still
    resolves on the page the line is copied to."""
    found = [m.group(1) for m in ASSUMPTION.finditer(text or "")]
    return [report_links(line, rel) for line in found] if rel else found


def report_links(text: str, rel: str) -> str:
    """`text` copied from the file at `rel` onto another page, with each relative link, a bare `#anchor` included,
    rewritten as a report link (`md_link`) to the place it pointed at, so it still resolves where it is copied."""
    folder = os.path.dirname(rel)

    def root(m: re.Match) -> str:
        target = m.group(3)
        if re.match(r"^[a-z][a-z0-9+.-]*:|^/", target, re.IGNORECASE) or target.startswith(LINK_MARK):
            return m.group(0)
        path, _, anchor = target.partition("#")
        rooted = os.path.normpath(os.path.join(folder, path)) if path else rel
        if rooted.startswith(".."):
            return m.group(0)
        return f"{m.group(1)}[{m.group(2)}]({LINK_MARK}{rooted}{'#' + anchor if anchor else ''}{m.group(4) or ''})"
    return old_names.LINK.sub(root, text)


def table_warnings(worktree: Path, prof: dict, ref: str, stems: list[str]) -> list[str]:
    """A module folder the module table has no row for. A row with no folder is fine: that module isn't planned yet."""
    rel = layout.project_file(prof, "architecture")
    text = repository.show(worktree, ref, rel)
    if text is None or not stems:
        return []
    rows = layout.module_table(text)
    if rows is None:
        return [f"{rel} has no module table (a table headed `| # | Module | What it's for | Needs |`, one row per "
                "module in build order), so STATUS.md lists the modules without it; a planner adds it"]
    listed = {r["module"].upper() for r in rows}
    return [f"{stem} has a folder under {prof['plans']} but no row in the module table in {rel}; a planner adds it"
            for stem in stems if stem.upper() not in listed]


def proposed_names(text: str | None) -> list[str]:
    """The glossary entries the user hasn't agreed: each entry, a `###` heading as the domain-language skill writes it
    or a bold name line, with a `Proposed:` line, plain or bold."""
    out, name = [], None
    for line in (text or "").splitlines():
        if m := re.fullmatch(r"\s*(?:#{2,4}\s+(.+?)|\*\*(.+?)\*\*)\s*", line):
            name = (m.group(1) or m.group(2)).strip()
        elif (m := re.match(r"\s*(?:[-*]\s+)?(?:\*\*)?Proposed:(?:\*\*)?\s*(.*)$", line)) and name:
            out.append(f"{name} ({m.group(1).strip().rstrip('.')})" if m.group(1).strip() else name)
            name = None
    return out


def status_word(step: dict, record: dict | None = None) -> str:
    """The plain status of a module's next work package, in the glossary's words."""
    status, state = step["status"], step.get("stored_status")
    if status == "finished":
        return "Done"
    if status == "in_progress_elsewhere":
        return "In Progress"
    if status == "can_start":
        return "Not Started" if state == "not_started" else "In Progress"
    if status == "design_not_approved":
        return "Design Changes Requested" if ((record or {}).get("design") or {}).get("verdict") == "changes" \
            else "Design Ready for Review"
    if status in ("waiting", "blocked"):
        return f"{status.capitalize()}: " + " ".join(w.capitalize() for w in (step.get("reason") or "").replace("human", "user").split("_"))
    return {"ready_for_review": "Ready for Review", "parked": "Parked"}.get(status, "Invalid")


def short_date(at: str | None) -> str:
    try:
        d = datetime.strptime((at or "")[:10], "%Y-%m-%d")
    except ValueError:
        return ""
    return f"{d.day} {d.strftime('%b')}"


RECENT_DAYS = 7


def status_page(worktree: Path, prof: dict, ref: str, proj: dict | None = None, unlanded: list[str] | None = None) -> str:
    """STATUS.md, the user's page, built only from what is stored at `ref`: the done-when files, the acceptance
    records, the module table in ARCHITECTURE.md, the `Assumption:` lines in each PLAN.md and the `Proposed:` names in
    GLOSSARY.md. Its links are relative to the plans folder, where the page lives. `unlanded` lists plan files that
    aren't at the tip, when the caller knows them."""
    if proj is None:
        proj = record_file.project(worktree, prof, ref)
        for k, cycle in record_file.need_cycles(proj).items():
            proj[k]["problems"].append(f"its needs form a cycle: {cycle}")
    rows = layout.module_table(repository.show(worktree, ref, layout.project_file(prof, "architecture"))) or []
    order = {r["module"].upper(): n for n, r in enumerate(rows)}
    keys = sorted(proj, key=lambda k: (order.get(k, len(order)), k))
    steps = {k: record_file.next_step(k, proj) for k in keys}
    since = datetime.fromtimestamp(time.time() - RECENT_DAYS * 86400, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def started(e: dict) -> bool:
        return not e["problems"] and (any(m.get("status") != "not_started" for m in e["doc"]["work_packages"]) or
                                      any(record_file.recorded_done(m, e["record"]) for m in e["doc"]["work_packages"]))

    planned_rows = [r for r in rows if r["module"].upper() not in proj]
    done_n = sum(steps[k]["status"] == "finished" for k in keys)
    going = sum(steps[k]["status"] != "finished" and started(proj[k]) for k in keys)
    total = len(keys) + len(planned_rows)
    # "Waiting on you" is split in two. In Thrum it held 30 lines, about 28 of them a planner's assumptions, so the
    # two or three that needed the user were lost among them.
    waiting, chosen, now_next, recent = [], [], [], []
    roots = worktree_roots(worktree)
    for key in keys:
        e, step = proj[key], steps[key]
        stem, rec = e["stem"], e["record"]
        plan = md_link("plan", layout.plan_rel(prof, stem))
        chosen += [f"- {stem} assumes: {x} ({plan})"
                   for x in assumptions(repository.show(worktree, ref, layout.plan_rel(prof, stem)),
                                        layout.plan_rel(prof, stem))]
        if e["problems"]:
            continue
        ms = {m["id"]: m for m in e["doc"]["work_packages"]}
        m = ms.get(step.get("work_package")) or {}
        name = m.get("name") or step.get("work_package") or ""
        mid = step.get("work_package")
        status = step["status"]
        reason = step.get("reason")
        if status == "blocked" and reason == "too_many_failed_reviews":
            why = ((rec.get("work_packages") or {}).get(mid) or {}).get("too_many_failed_reviews", {}).get("why") or \
                "it failed review too many times"
            if step.get("decides") == "lead":
                now_next.append(f"- {stem} {mid} {name}: Blocked after repeated reviews. The lead chooses a changed "
                                f"approach within existing authority. {why}")
            else:
                waiting.append(f"- {stem} {mid} {name}: Blocked: Too Many Failed Reviews, because {why}. You decide: "
                               "accept it, change its scope or give it another try")
        elif status == "blocked" and reason in ("needs_human_feedback", "needs_access", "needs_hardware"):
            listed = (step.get("blocked") or {}).get("items") or building.open_needs(m)
            who = {"needs_human_feedback": "You judge it from the evidence the lead shows you",
                   "needs_access": "You approve it at the machine, in a visible run the lead starts",
                   "needs_hardware": "You connect the device, and the lead runs the builder again"}[reason]
            for i in m.get("items") or []:
                if i["id"] in listed:
                    what = (i.get("needs") or {}).get("what") if isinstance(i.get("needs"), dict) else None
                    waiting.append(f"- {stem} {mid} {name}: {status_word(step, rec)}, {i['id']}: "
                                   f"{i.get('statement', '')}" + (f" ({what})" if what else "") + f". {who}")
        elif status == "blocked":  # the lead or a planner acts, so it is under "Now and next"
            who = ("A planner adds it to the module that owns it" if reason == "needs_dependency" else
                   "The lead resumes the builder so it can measure under `lock quiet`" if reason == "needs_quiet" else
                   "The lead finds the missing fact, or asks you for it")
            what = repo_relative((step.get("blocked") or {}).get("what") or "", roots) or "see the done-when file"
            now_next.append(f"- {stem} {mid} {name}: {status_word(step, rec)}: {helpers.sentence(what)} {who}")
        elif status == "ready_for_review" and m.get("status") == "done":
            waiting.append(f"- {stem} {mid} {name}: says done, but no check or review passed it. Accept it as it "
                           "is, or have it reviewed")
        if status in ("can_start", "in_progress_elsewhere", "ready_for_review") and m.get("status") != "done":
            reviews = ((rec.get("work_packages") or {}).get(mid) or {}).get("reviews") or []
            latest = next((r["review"] for r in reversed(reviews) if r.get("review")), None)
            now_next.append(f"- {name} ({stem} {mid}): {status_word(step, rec)} · {plan}" +
                            (f" · {evidence_link(worktree, prof, 'latest review', latest)}" if latest else ""))
        elif status == "design_not_approved":
            now_next.append(f"- {stem}'s design: {status_word(step, rec)} · "
                            f"{md_link('design', layout.design_rel(prof, stem))} · {plan}")
        for x in e["doc"]["work_packages"]:
            acc = ((rec.get("work_packages") or {}).get(x["id"]) or {}).get("done") or {}
            if record_file.recorded_done(x, rec) and (acc.get("at") or "") >= since:
                review = acc.get("review") or next(
                    (r["review"] for r in reversed(((rec.get("work_packages") or {}).get(x["id"]) or {}).get("reviews")
                                                   or []) if r.get("review")), None)
                recent.append((acc.get("at") or "", f"- {x.get('name') or x['id']} ({stem} {x['id']}), "
                                                    f"{short_date(acc.get('at'))}" +
                               (f" · {evidence_link(worktree, prof, 'review', review)}" if review else "")))
    chosen += [f"- A name in the glossary waits for your agreement: {x}"
               for x in proposed_names(repository.show(worktree, ref, layout.project_file(prof, "glossary")))]
    if unlanded:
        waiting.append(f"- Plan files that haven't been merged, so the script can't see them: {', '.join(unlanded[:10])}")
    recent_lines = [line for _, line in sorted(recent, reverse=True)]
    out = ["# Status", "",
           "The orchestrate script writes this page from the plan files and record files after each record it "
           "merges. Don't edit it, because the next merge overwrites it. `status --format md` prints the same page.", "",
           "## Overview", "",
           f"{done_n} of {total} modules done · {going} in progress · {total - done_n - going} to come", "",
           "### Needs you now", "", *(waiting or ["- Nothing."]), "",
           "### Choices made for you", "",
           *(["A planner or the lead chose each of these where your words left it open. Each stands until you say "
               "otherwise.",
              ""] + chosen if chosen else ["- Nothing."]), "",
           "### Now and next", "", *(now_next or ["- Nothing is under way or ready to start."]), "",
           "### Recently done", "", *(recent_lines or [f"- Nothing became Done in the last {RECENT_DAYS} days."]), "",
           "## All modules", "",
           "| # | Module | What it's for | Needs | Status |", "|---|---|---|---|---|"]

    def cell(key: str) -> str:
        e, step = proj[key], steps[key]
        if e["problems"]:
            return "Invalid: a planner has to fix its files"
        if step["status"] == "finished":
            ats = [((e["record"].get("work_packages") or {}).get(m["id"]) or {}).get("done", {}).get("at") or ""
                   for m in e["doc"]["work_packages"]]
            return f"Done {short_date(max(ats))}".strip()
        if step["status"] == "waiting" and step.get("reason") == "on_dependency":
            return "Waiting: On Dependency, " + ", ".join(n.replace(" (not planned)", "")
                                                          for n in step.get("depends_on") or [])
        if step["status"] == "design_not_approved":
            return status_word(step, e["record"])
        total = len(e["doc"]["work_packages"]) + len(e.get("later") or [])
        return f"{step['work_package']} of {total} · {status_word(step, e['record'])}"

    for r in rows:
        key = r["module"].upper()
        status = cell(key) if key in proj else "Not planned yet"
        what, needs = (report_links(r[k], layout.project_file(prof, "architecture")) for k in ("what", "needs"))
        out.append(f"| {r['n']} | {r['module']} | {what} | {needs} | {status} |")
    for key in keys:
        if key not in order:
            out.append(f"|  | {proj[key]['stem']} | (no row in the module table) |  | {cell(key)} |")
    return relink("\n".join(out) + "\n", prof["plans"])


def active_consents(worktree: Path, kind: str, scope: str) -> list[dict]:
    """Standing permissions matching this action and scope exactly, with the user's words."""
    return [r for r in record_file.lead_records(worktree).get("consents", {}).values()
            if (r.get("kind"), r.get("scope")) == (kind, scope) and not r.get("withdrawn")]
