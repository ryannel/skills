"""The report a lead gives the user: what changed in a window of time."""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

from orchestrate import helpers
from orchestrate import commandline
from orchestrate import repository
from orchestrate.plans import layout
from orchestrate import evidence
from orchestrate import settings
from orchestrate import holds
from orchestrate.plans import record_file
from orchestrate import registry
from orchestrate import cost
from orchestrate.merge import checkouts
from orchestrate import main_branch_checks
from orchestrate import status_md
from orchestrate import adoption
from orchestrate import what_next
from orchestrate import delivery_flow


# The report the lead runs when the user asks how things are going. It answers four questions from records the
# script already keeps: what is done, what is moving and how far along, what needs the user, and what has slowed
# down with the likely cause. It holds facts only; the lead adds what they mean and what comes next. It replaced a
# report the lead was asked to write and merge once a day, which leads skipped while the user asked in chat anyway.
REPORT_TIMES = "report-times.json"  # when `report` ran, in <git common dir>/orchestrate, for the default window
REPORT_REPEAT_S = 3600  # a report within this long of the last one covers the same window again
REPORT_DEFAULT_H = 24.0
REPORT_IDLE_S = 1800  # a live run with no sign of activity for this long is named under what has slowed down
SLOW_RESULTS = ("STALLED", "NO_PROGRESS_FOR_HOURS", "HOST_FAILED", "SCRIPT_FAILED", "WRONG_MODEL_OR_EFFORT")


def report_times(worktree: Path) -> list[float]:
    try:
        return [float(x) for x in json.loads((repository.loop_dir(worktree) / REPORT_TIMES).read_text()).get("at", [])]
    except (OSError, ValueError, TypeError, AttributeError):
        return []


def report_window(worktree: Path, since) -> tuple[float, str]:
    """(the window's start, as a Unix time, and how the report names it). `since` is hours (a number, or a string
    of one), a time such as `2026-11-17` or `2026-11-17T09:00` (this machine's time zone unless it names another),
    or None for the default: since the last report at least an hour old, else the last 24 hours. The hour lets a
    lead print a report and then write it without the second one covering only the minutes between."""
    stamp = time.time()
    if since is None:
        earlier = [t for t in report_times(worktree) if t <= stamp - REPORT_REPEAT_S]
        if earlier:
            return max(earlier), f"since the last report, at {helpers.local_time(max(earlier))}"
        return stamp - REPORT_DEFAULT_H * 3600, f"the last {REPORT_DEFAULT_H:g} hours (no earlier report)"
    try:
        hours = float(since)
        return stamp - hours * 3600, f"the last {hours:g} hours"
    except (TypeError, ValueError):
        pass
    try:
        when = datetime.fromisoformat(str(since).strip().replace("Z", "+00:00"))
    except ValueError:
        raise SystemExit(f"error: --since takes hours, such as 24, or a time, such as 2026-11-17 or "
                         f"2026-11-17T09:00, not {since!r}")
    start = when.timestamp()  # a time with no zone is read as this machine's
    if start > stamp:
        raise SystemExit(f"error: --since {since} is in the future")
    return start, f"since {helpers.local_time(start)}"


def note_report_time(worktree: Path) -> None:
    """Keeps when this report ran, for the next one's default window. A report never fails on it."""
    try:
        helpers.write_json(repository.loop_dir(worktree) / REPORT_TIMES,
                           {"at": (report_times(worktree) + [time.time()])[-20:]})
    except (OSError, SystemExit):
        pass


def result_files_since(worktree: Path, start: float) -> list[tuple[float, str, dict]]:
    """(when, command, result) for each result file written since `start`, oldest first. Each file holds the latest
    result of one command on one module and work package."""
    out = []
    try:
        files = list((repository.loop_dir(worktree) / "results").glob("*.json"))
    except OSError:
        return out
    for path in files:
        try:
            at = path.stat().st_mtime
            if at < start:
                continue
            line = json.loads(path.read_text().splitlines()[0])
        except (OSError, ValueError, IndexError):
            continue
        if isinstance(line, dict):
            out.append((at, path.stem.rsplit("-", 1)[-1], line))
    return sorted(out, key=lambda x: x[0])


def paused_runs(worktree: Path, live: list[dict]) -> list[dict]:
    """The modules whose latest `run` ended PAUSED and that nothing is running now, each with its work package and when it
    stopped. A paused run doesn't start again by itself, so the build stands still until someone says to go on, which
    `status` doesn't show because the work package's state is unchanged."""
    latest: dict = {}
    for at, command, line in result_files_since(worktree, 0):
        if command == "run" and line.get("module"):
            latest[str(line["module"]).upper()] = (at, line)  # oldest first, so the newest stays
    going = {str(v.get("module") or "").upper() for v in live if v.get("role") in ("build", "steps", "review")}
    return [{"module": line["module"], "work_package": line.get("work_package"), "at": at}
            for key, (at, line) in sorted(latest.items()) if line.get("result") == "PAUSED" and key not in going]


def report_text(worktree: Path, since=None) -> tuple[float, str]:
    """(the window's start, markdown): the factual half of the lead's report, read from the records at the main
    branch's tip, this machine's usage ledger and lock log, the result files and the runs going now. The lead adds
    the judgement: what it means, what to do next."""
    prof = settings.profile(worktree)
    ref, proj = record_file.read_project(worktree, prof)
    parked_on_main = checkouts.parked_landed(worktree, ref, {
        (e["stem"], m["id"]) for e in proj.values() if not e["problems"]
        for m in (e["doc"] or {}).get("work_packages", []) if m.get("status") == "parked"
    })
    start, window = report_window(worktree, since)
    hours = max((time.time() - start) / 3600, 1 / 60)
    stamp = datetime.fromtimestamp(start, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    graded = evidence.evidence_file(worktree, prof, prof["graded_examples"])
    graded_n = sum(1 for line in graded.read_text().splitlines() if line.startswith(("## ", "### "))) \
        if graded.exists() else 0
    live = [registry.loop_view(r) for r in registry.live_loops(repository.repository_of(repository.git_common_dir(worktree)), clean=False)[0]]
    rows = layout.module_table(repository.show(worktree, ref, layout.project_file(prof, "architecture"))) or []
    order = {r["module"].upper(): n for n, r in enumerate(rows)}
    held, mine = holds.holds(worktree), repository.me(worktree)
    needs_you, done, ready, verdicts, decided, adopted, moving, slowed, chosen = [], [], [], [], [], [], [], [], []
    planned: dict = {}  # (minute, task) -> modules: one planner turn writes the same task to each module it changed
    quiet_plans: list[str] = []
    finished = 0
    for key in sorted(proj, key=lambda k: (order.get(k, len(order)), k)):
        e = proj[key]
        stem, rec = e["stem"], e["record"]
        for b in rec.get("tasks") or []:
            if (b.get("at") or "") >= stamp:
                planned.setdefault(((b.get("at") or "")[:16], b.get("task") or ""), []).append(stem)
        decided += [line for at, line in sorted(what_next.human_decisions(stem, rec)) if at >= stamp]
        if picked := status_md.assumptions(repository.show(worktree, ref, layout.plan_rel(prof, stem)),
                                           layout.plan_rel(prof, stem)):
            if ref and repository.git(worktree, "log", "-1", "--format=%H", f"--since=@{int(start)}", ref, "--",
                                      layout.plan_rel(prof, stem)).stdout.strip():
                chosen += [f"- {stem} ({status_md.md_link('plan', layout.plan_rel(prof, stem))}) assumes:"] + \
                    [f"  - {x}" for x in picked]
            else:
                quiet_plans.append(f"{stem} ({len(picked)})")
        for d in delivery_flow.design_reviews(worktree, prof, ref, stem, rec):
            if (d.get("at") or "") >= stamp:
                verdicts.append(f"- {stem} design: {d.get('verdict')} ({d.get('at')}" +
                                (f", {d['host']}" if d.get("host") else "") +
                                (f", by {d['by']}" if d.get("by") not in (None, "review") else "") + ")" +
                                (f", {status_md.md_link(d['review'], d['review'])}" if d.get("review") else "") +
                                (f"; not counted: {d['not_counted']}" if d.get("not_counted") else ""))
        if e["problems"]:
            slowed.append(f"- {stem}: its plan files are invalid, so nothing in it starts until a planner fixes "
                          f"them: {'; '.join(e['problems'][:3])}")
            continue
        work_packages = e["doc"].get("work_packages") or []
        step = record_file.next_step(key, proj, held, mine)
        finished += step["status"] == "finished"
        for m in work_packages:
            r = rec.get("work_packages", {}).get(m["id"]) or {}
            acc = r.get("done") or {}
            name = m.get("name") if m.get("name") not in (None, "", m["id"]) else ""
            auth = r.get("authorised") or {}
            if auth.get("by") == "adopt" and auth.get("at", "") >= stamp:
                adopted.append(f"- {stem} {m['id']}: definitions authorised by adopt {auth.get('at')}, before the "
                               f"design review passed (files: {', '.join(auth.get('files') or [])})")
            if record_file.recorded_done(m, rec) and acc.get("at", "") >= stamp:
                link = f", {status_md.md_link(acc['review'], acc['review'])}" if acc.get("review") else ""
                done.append(f"- {stem} {m['id']} {name}".rstrip() + f": Done, by {acc.get('by')} "
                            f"{acc.get('at')}{link}")
            elif not record_file.recorded_done(m, rec) and (record_file.ready_record(r).get("at") or "") >= stamp and \
                    m.get("status") == "ready_for_review" and record_file.ready_current(r):
                # as `status` reads it: a Ready for Review that a failed review has since answered is listed under
                # the verdicts, and the work package is back In Progress
                ready.append(f"- {stem} {m['id']} {name}".rstrip() + f": Ready for Review, "
                             f"{record_file.ready_record(r)['at']}")
            for v in r.get("reviews") or []:
                if v.get("at", "") >= stamp:
                    verdicts.append(f"- {stem} {m['id']}: {v.get('verdict')} ({v.get('at')}, {v.get('host') or 'host?'})"
                                    + (f", {status_md.md_link(v['review'], v['review'])}" if v.get("review") else
                                       ", overwritten before reviews were kept" if v.get("review_in_history") else ""))
            if record_file.recorded_done(m, rec):
                continue
            if m.get("status") == "parked":
                needs_you.append(f"- {stem} {m['id']} is Parked: {m.get('park_reason') or 'see its plan'}")
                if commits := parked_on_main.get((stem, m["id"])):
                    needs_you.append(f"  {checkouts.landed_parked_note(commits)}")
            if m.get("status") == "blocked":
                b = record_file.blocked_of(m)
                if b["reason"] == "too_many_failed_reviews":
                    why = (r.get("too_many_failed_reviews") or {}).get("why") or b.get("what") or \
                        "it failed review too many times"
                    if record_file.lead_retry_allowed(m, r):
                        slowed.append(f"- {stem} {m['id']}: Blocked after repeated reviews. The lead chooses a "
                                      f"changed approach within existing authority. {why}")
                    else:
                        needs_you.append(f"- {stem} {m['id']}: Blocked: Too Many Failed Reviews, because {why}. You "
                                         "decide: accept it as it is (`human accept`), change its scope (`human scope`) "
                                         "or give it another try (`human reopen`)")
                elif b["reason"] not in ("needs_human_feedback", "needs_access", "needs_hardware"):
                    slowed.append(f"- {stem} {m['id']}: Blocked: {b['reason'].replace('_', ' ').replace('human', 'user').capitalize()}" +
                                  (f": {b['what']}" if b.get("what") else ""))
            # only work packages a builder has started: one not yet built has nothing to show the user, and asking
            # early pulls them in twice
            started = m.get("status") in ("in_progress", "blocked")
            if m.get("status") == "blocked" and record_file.blocked_of(m)["reason"] == "needs_human_feedback" and \
                    not record_file.blocked_of(m).get("items"):
                needs_you.append(f"- {stem} {m['id']}: the builder asks for the user's decision: "
                                 f"{record_file.blocked_of(m).get('what') or '?'}\n  Ask the user in chat; their reply "
                                 f"goes in "
                                 f"`{adoption.human_cmd('feedback', stem, m['id'], str(worktree))}`")
            for i in m.get("items") or []:
                n = i.get("needs")
                if not started or not isinstance(n, dict) or i.get("builder_result") == "pass":
                    continue
                how = (f"Ask the user in chat; their reply goes in "
                       f"`{adoption.human_cmd('feedback', stem, m['id'], str(worktree), i['id'])}`"
                       if n.get("type") == "human_feedback" else
                       f"Done at the machine, not said: run the builder visibly while the user is there, with "
                       f"`{what_next.visible_run(stem, str(worktree))}`")
                needs_you.append(f"- {stem} {m['id']} {i['id']} (needs {n.get('type', '').replace('_', ' ').replace('human', 'user')}: "
                                 f"{n.get('what', '')}): {i.get('statement', '')}\n  {how}")
            c = record_file.counts_of(m)
            if c["failed_reviews"] >= 2 or c["diagnoses"]:
                latest = next((v["review"] for v in reversed(r.get("reviews") or []) if v.get("review")), None)
                slowed.append(f"- {stem} {m['id']} has failed review {helpers.plural(c['failed_reviews'], 'time')} "
                              f"since its "
                              "definitions last changed" +
                              (f", {record_file.repeat_words(c['failed_reviews_with_repeat'])}"
                               if c["failed_reviews_with_repeat"] else "") +
                              (f", and has had "
                               f"{helpers.plural(c['diagnoses'], 'diagnosis')}" if c["diagnoses"] else "") +
                              (f"; the latest review: {status_md.md_link(latest, latest)}" if latest else ""))
        mid = step.get("work_package")
        m = next((x for x in work_packages if x["id"] == mid), None)
        if step["status"] == "design_not_approved" or (step["status"] == "waiting" and mid):
            why = (step.get("reason") or "").replace("_", " ").replace("human", "user") + \
                (f": {', '.join(step['depends_on'])}" if step.get("depends_on") else "") + \
                (f", because {step['cause']}" if step.get("cause") else "")
            slowed.append(f"- {stem} {mid or 'design'}: {step['status'].replace('_', ' ').replace('human', 'user')}" + (f": {why}" if why else ""))
        if m is not None and step["status"] in ("can_start", "in_progress_elsewhere", "ready_for_review"):
            items = m.get("items") or []
            passing = sum(i.get("builder_result") == "pass" for i in items)
            place = [x["id"] for x in work_packages].index(mid) + 1
            failed = record_file.counts_of(m)["failed_reviews"]
            moving.append(f"- {stem} {mid} {m.get('name') if m.get('name') != mid else ''}".rstrip() +
                          f" (work package {place} of {len(work_packages)}): {status_md.status_word(step, rec)}, "
                          f"{passing} of {helpers.plural(len(items), 'item')} passing" +
                          (f", {helpers.plural(failed, 'failed review')} so far" if failed else "") +
                          f" · {status_md.md_link('done-when file', layout.done_rel(prof, stem))}")
    for p in paused_runs(worktree, live):
        stem = proj.get(p["module"].upper(), {}).get("stem") or p["module"]
        m = next((x for x in (proj.get(p["module"].upper(), {}).get("doc") or {}).get("work_packages") or []
                  if x.get("id") == p["work_package"]), None)
        if m is not None and (m.get("status") == "parked" or record_file.recorded_done(m,
                                                                                       proj[p["module"].upper()]["record"])):
            continue
        needs_you.append(f"- {stem} {p['work_package'] or ''}".rstrip() + f": its run was paused at "
                         f"{helpers.local_time(p['at'])} "
                         "and nothing is building it, so it stands still until you say to go on. The lead then "
                         f"starts it again with "
                         f"`{commandline.loop_cmd('run', '--module', stem, '--worktree', str(worktree))}`")
    for v in live:
        what = (f"{v['module'] or '?'} {v['work_package'] or ''}".strip() if v["role"] != "plan" else
                "a planner" + (f" ({v['task'][:120]})" if v.get("task") else ""))
        run = " ".join(x for x in (v["host"], v["model"], v["effort"]) if x) or "host not known"
        turns = f"{helpers.plural(v['turns'] or 0, 'turn')} done" if v.get("registered") else "turns not known"
        if v.get("turn_running_s") is not None:
            turns += f", one running for {helpers.ago(v['turn_running_s'])}"
        moving.append(f"- Running now: {what}, {v['role']} on {run}, started {helpers.ago(v['running_s'])} ago, "
                      f"{turns}" +
                      (f"; now {v['step']}" if v.get("step") else ""))
        if v.get("idle_s") is not None and v["idle_s"] >= REPORT_IDLE_S:
            call = v.get("open_tool_call") or {}
            slowed.append(f"- {what} ({v['role']}): no sign of activity for {helpers.ago(v['idle_s'])}" +
                          (f", waiting on the tool call {call['name']} for {helpers.ago(call.get('open_s'))}"
                           if call.get("name") else ""))
    for at, command, line in result_files_since(worktree, start):
        word = line.get("result")
        if word in SLOW_RESULTS or (command == "merge" and word == "FAILED"):
            who = " ".join(x for x in (line.get("module"), line.get("work_package")) if x) or "a branch"
            why = line.get("reason") or line.get("detail") or (
                f"open items: {', '.join(map(str, line['open']))}" if isinstance(line.get("open"), list) else "")
            slowed.append(f"- {who}: `{command}` ended {word} at {helpers.local_time(at)}" +
                          (f": {helpers.tail(str(why), 300)}" if why else ""))
    flow = delivery_flow.flow_numbers(worktree, hours)
    for name, s in sorted(flow["locks"].items()):
        if s["queued_h"] >= 0.5 or s["failed_held_h"] >= 0.5:
            slowed.append(f"- Work queued {s['queued_h']} h in all for the `{name}` lock, which was held "
                          f"{s['busy']:.0%} of the time; {helpers.plural(s['failed'], 'hold')} ended in a failed "
                          f"command, "
                          f"using {s['failed_held_h']} h of it")
    try:
        checks = main_branch_checks.main_check_list(worktree, prof)
    except (SystemExit, OSError):
        checks = []
    for ch in checks:
        latest = ch["latest"]
        if latest and latest["result"] == "fail":
            culprit = latest.get("culprit") or {}
            slowed.append(f"- The main-branch check `{ch['name']}` fails on {latest['commit'][:12]}" +
                          (f"; the first failing commit is {culprit['commit'][:12]} ({culprit.get('subject')})"
                           if culprit.get("commit") else ""))
    chosen += [f"- A name in the glossary waits for your agreement: {x}"
               for x in status_md.proposed_names(repository.show(worktree, ref, layout.project_file(prof, "glossary")))]
    if quiet_plans:
        chosen.append(f"- Assumptions in plans that didn't change in this window: {', '.join(quiet_plans)}. The "
                      f"{status_md.md_link('status page', layout.status_rel(prof))} lists them all")
    c = cost.cost_of(cost.ledger_rows(worktree), since=stamp, records=cost.record_rows(worktree))
    flag = (f"The project's graded examples hold {graded_n} verdicts, fewer than about ten, so spot-check every one."
            if graded_n < 10 else "")
    records = record_file.lead_records(worktree)
    for q in record_file.active_asks(records, proj):
        parts = [f"- [{q['id']}] {q['question']}"]
        if q["design_approval"]:
            approval = record_file.round_limit_approval(proj[q["module"].upper()]["record"],
                                                        proj[q["module"].upper()]["design"]) \
                if q["module"].upper() in proj else None
            parts.append(f"  Holds builders on {q['module']} for design approval.")
            if approval:
                parts.append(f"  {approval['why']}: {approval['unreviewed_revision']}.")
        if q["options"]:
            parts.append("  Options: " + " / ".join(q["options"]))
        for key in ("recommendation", "meanwhile"):
            if q.get(key):
                parts.append(f"  {key.capitalize()}: {q[key]}")
        needs_you.append("\n".join(parts))
    for q in records.get("asks", {}).values():
        if (answer := q.get("answer") or {}).get("at", "") >= stamp:
            decided.append(f"- [{q['id']}] asked {q['question']!r}, said {answer['words']!r}")
    total = len(proj) + sum(1 for r in rows if r["module"].upper() not in proj)
    out = [f"# Build report, {window}", "",
           f"From the records at {(ref or '')[:12]}, this machine's usage ledger and the runs going on it, up to "
           f"{helpers.local_time(time.time())}. {finished} of {helpers.plural(total, 'module')} Done. These are the "
           f"facts; the lead "
           "adds what they mean and what comes next.", "",
           "## Needs you now", "", *(needs_you or ["- Nothing."])]
    if decided:
        out += ["", "## Decisions recorded in your name (check each is one you made)", "",
                "Every `human` command in this window, with the words recorded as yours. The script can't tell "
                "who ran one, so a decision here that you didn't make is the thing to look for.", "", *decided]
    if consents := records.get("consents"):
        out += ["", "## Standing consents", "", *[
            f"- [{c['id']}] {c['kind']} / {c['scope']} ({'withdrawn' if c.get('withdrawn') else 'active'}), "
            f"said {c['words']!r}" + (f", then said {c['withdrawn']['words']!r}" if c.get("withdrawn") else "")
            for c in consents.values()]]
    if held_work := [h for h in records.get("holds", {}).values() if not h.get("released")]:
        out += ["", "## Work held on purpose", "", *[
            f"- [{h['id']}] {h['module']} {h.get('work_package') or 'all work packages'}: {h['reason']}"
            for h in held_work]]
    defects = repository.loop_dir(worktree) / settings.DEFECTS_FILE
    if defects.is_file():
        saved = []
        for line in defects.read_text().splitlines():
            try:
                defect = json.loads(line)
            except ValueError:
                continue
            saved.append(f"- {defect['at']} (script {defect['version']}): {defect['text']}")
        if saved:
            out += ["", "## Reported script faults", "", *saved]
    out += ["", "## Done", "", *(done or ["- Nothing became Done in this window."])]
    if ready:
        out += ["", "Reached Ready for Review, and waiting for a review:", "", *ready]
    out += ["", "## Verdicts", "", *(verdicts or ["- No reviews in this window."])]
    if verdicts and flag:
        out += ["", flag]
    if planned:
        out += ["", "## Planner turns (with the task each was given)", "",
                *[f"- {at.replace('T', ' ')}, {', '.join(mods)}: " + task.replace("\n", "\n  ")
                  for (at, task), mods in sorted(planned.items())]]
    if adopted:
        out += ["", "## Definitions changed through adopt", "",
                "Revised outside a planner turn while the module was a draft; its design review judges them.", "",
                *adopted]
    out += ["", "## Now and next", "", *(moving or ["- Nothing is under way."]), "",
            "## What has slowed down", "",
            "Each line is something the records show, with its cause where they show one.", "",
            *(slowed or ["- Nothing the records show."]), "",
            "## Flow", "", "How fast the work moved, beside how busy the machine was.", "",
            *delivery_flow.flow_text(flow),
            *main_branch_checks.main_check_report_lines(worktree)]
    if chosen:
        out += ["", "## Choices made for you", "",
                "A planner or the lead chose each of these where your words left it open. Each stands until you say "
                "otherwise. Overturning an assumption is a re-plan.", "", *chosen]
    out += ["", "## Cost", "", f"- build sessions: {flow['build_sessions']}",
            *("- " + line for line in cost.cost_text(c)),
            ("- [from the committed record] marks work packages this machine's ledger has nothing on: their last "
             "Ready for Review record's session and every review, as the record files keep them" if c.get("from_records") else
             "- tokens are this machine's ledger; `quota` gives the Codex forecast"), ""]
    return start, "\n".join(out)
