"""Flow: how fast work moves through building, review and merging."""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from orchestrate import helpers
from orchestrate import repository
from orchestrate import evidence
from orchestrate import lock_rules
from orchestrate import settings
from orchestrate.plans import record_file
from orchestrate import background_jobs
from orchestrate import cost
from orchestrate import building
from orchestrate import item_checks


# How fast the work moves, for the lead. Busy builders and a rising commit count can hide a build that has nearly
# stopped: in Thrum, commits went from about 20 a day to over 300 while work packages passing review stayed at two to six,
# because builders spent their time queued for one GPU lock and re-running proofs. These numbers put the two side by
# side, from files the script already keeps, so a lead can see the gap the day it opens.
def flow_numbers(worktree: Path, hours: float, *, prof: dict | None = None,
                 look: dict | None = None) -> dict:
    """Work packages that reached Ready for Review and Done, commits on the main branch, build sessions, each lock's
    holding, queueing and failures, and background jobs, over the last `hours`."""
    prof = prof if prof is not None else settings.profile(worktree)
    ref, proj = (look["tip"], look["proj"]) if look is not None else record_file.read_project(worktree, prof)
    start = (look["stamp"] if look is not None else time.time()) - hours * 3600
    since = helpers.iso(start) or ""
    ready = done = 0
    for e in proj.values():
        for r in ((e.get("record") or {}).get("work_packages") or {}).values():
            ready += ready_events(r, since)
            done += ((r.get("done") or {}).get("at") or "") >= since
    after = f"--since=@{int(start)}"
    commits = repository.git(worktree, "rev-list", "--count", after, ref).stdout.strip() if ref else ""
    code = repository.git(worktree, "rev-list", "--count", after, ref, "--", ".",
                          f":(exclude){prof['plans']}", f":(exclude){prof['evidence']}",
                          *[f":(exclude){m}" for m in evidence.moved_evidence(worktree)]).stdout.strip() if ref else ""
    rows = [r for r in cost.ledger_rows(worktree) if (r.get("at") or "") >= since]
    builders = len({(r.get("module"), r.get("work_package"), r.get("session")) for r in rows if r.get("role") == "build"})
    turns = {"plan": 0, "design_review": 0, "build": 0, "review": 0}
    for r in rows:
        kind = "design_review" if r.get("role") == "review" and r.get("work_package") == "design" else r.get("role")
        if kind in turns:
            turns[kind] += 1
    locks: dict = {}
    spans: dict = {}
    path = repository.loop_dir(worktree) / lock_rules.LOCKS_FILE
    for line in (path.read_text().splitlines() if path.exists() else []):
        try:
            row = json.loads(line)
            asked, got, released = float(row["asked_s"]), float(row["got_s"]), float(row["released_s"])
        except (ValueError, KeyError, TypeError):
            continue
        if released < start:
            continue
        s = locks.setdefault(row.get("lock") or "?", {"holds": 0, "held_h": 0.0, "queued_h": 0.0,
                                                      "longest_wait_h": 0.0, "failed": 0, "failed_held_h": 0.0})
        held_h = (released - max(got, start)) / 3600
        spans.setdefault(row.get("lock") or "?", []).append((max(got, start), released))
        s["holds"] += 1
        s["held_h"] += held_h
        s["queued_h"] += max(0.0, got - max(asked, start)) / 3600
        s["longest_wait_h"] = max(s["longest_wait_h"], (got - asked) / 3600)
        if row.get("exit") not in (None, 0):
            s["failed"] += 1
            s["failed_held_h"] += held_h
    for name, s in locks.items():
        # busy is the share of the window anyone held it, so overlapping shared holds count once
        busy_s, end = 0.0, None
        for a_s, b_s in sorted(spans.get(name, [])):
            if end is None or a_s > end:
                busy_s, end = busy_s + max(0.0, b_s - a_s), b_s
            elif b_s > end:
                busy_s, end = busy_s + b_s - end, b_s
        s["busy"] = round(min(1.0, busy_s / 3600 / hours), 2)
        for k in ("held_h", "queued_h", "longest_wait_h", "failed_held_h"):
            s[k] = round(s[k], 1)
    # A failed job isn't always waste. In Thrum 60% of jobs "failed", but a third of those were the script's own
    # `check` or `merge` saying the work wasn't finished or conflicted, which is their job, and a fifth were stopped
    # by a pause or a relaunch. So the failures are split: stopped, the script's answer, and errors in the command.
    jobs = {"started": 0, "failed": 0, "running": 0, "stopped": 0, "script_said_no": 0, "errors": 0}
    for j in background_jobs.job_rows(worktree):
        if float(j.get("started_s") or 0) < start or not j.get("log") or not j.get("pid"):
            continue
        state, exit_code = background_jobs.job_state(j)
        jobs["started"] += 1
        jobs["running"] += state == "running"
        if state == "gone" or (state == "exited" and exit_code != 0):
            jobs["failed"] += 1
            if state == "gone" or exit_code in background_jobs.STOPPED_EXITS:
                jobs["stopped"] += 1
            elif exit_code == 1 and background_jobs.script_answer(j.get("command") or ""):
                jobs["script_said_no"] += 1
            else:
                jobs["errors"] += 1
    merge_waiting = (look or {}).get("merge_waiting", [])
    out = {"hours": hours, "tip": ref, "ready_for_review": ready, "done": done,
           "commits": int(commits) if commits.isdigit() else None,
           "code_commits": int(code) if code.isdigit() else None,
           "build_sessions": builders, "turns": turns, "builders_allowed": building.builder_limit(worktree, prof),
           "locks": locks,
           "background_jobs": jobs, "merges": merge_times(worktree, start),
           "builders_waiting_to_merge": [
               " ".join(x for x in (r.get("module"), r.get("work_package")) if x)
               for r in merge_waiting],
           "longest_merge_wait_s": max(
               (max(0, look["stamp"] - r["merge_waiting_since"]) for r in merge_waiting
                if r.get("merge_waiting_since")),
               default=0),
           "checks": check_times(worktree, start, prof.get("test_command")),
           "reviews": review_rates(proj, since)}
    out["signs"] = flow_signs(out)
    return out


def merge_times(worktree: Path, start: float) -> dict:
    """How long each `merge` took, from joining the queue to its result, since `start`: from the merge ledger, or,
    for merges before it existed, from the background jobs that ran `merge` (start to exit). The time a builder
    waits here is time it isn't building, and the whole of it is the queue plus the test command."""
    rows = []
    path = repository.loop_dir(worktree) / item_checks.MERGES_FILE
    for line in (path.read_text().splitlines() if path.exists() else []):
        try:
            r = json.loads(line)
            if float(r["done_s"]) >= start:
                rows.append(r)
        except (ValueError, KeyError, TypeError):
            continue
    source = "merge ledger"
    if not rows:
        source = "background merge jobs"
        for j in background_jobs.job_rows(worktree):
            if float(j.get("started_s") or 0) < start or " merge " not in f" {j.get('command') or ''} ":
                continue
            state, code = background_jobs.job_state(j) if j.get("log") and j.get("pid") else ("gone", None)
            if state != "exited":
                continue
            try:
                ended = Path(j["log"] + ".exit").stat().st_mtime
            except OSError:
                continue
            rows.append({"asked_s": float(j["started_s"]), "done_s": ended, "ok": code == 0})
    minutes = [(float(r["done_s"]) - float(r["asked_s"])) / 60 for r in rows]
    # Which tests failed merges, counted once per merge, so a lead can see a failure worth catching before the queue.
    tests: dict = {}
    for r in rows:
        if not r.get("ok"):
            for name in {item_checks.failure_test_name(t) for t in r.get("failed_tests") or []}:
                tests[name] = tests.get(name, 0) + 1
    common = sorted(tests.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
    return {"source": source, **helpers.spread(minutes), "failed": sum(not r.get("ok") for r in rows),
            **({"failed_tests": [{"test": t, "merges": n} for t, n in common]} if common else {}),
            "conflicts": sum(bool(r.get("conflicts")) for r in rows),
            "main_broken": sum(bool(r.get("main_broken")) for r in rows),
            "batched": sum(int(r.get("batch") or 1) > 1 for r in rows)}


def check_times(worktree: Path, start: float, test_command: str | None) -> dict:
    """How long the test command and the other checks ran since `start`, from the check ledger: the test command
    on its own, since every merge waits for it, and the slowest other commands."""
    by: dict = {}
    path = repository.loop_dir(worktree) / item_checks.CHECK_RUNS_FILE
    for line in (path.read_text().splitlines() if path.exists() else []):
        try:
            r = json.loads(line)
            if float(r["started_s"]) < start:
                continue
        except (ValueError, KeyError, TypeError):
            continue
        b = by.setdefault(r.get("command") or "?", {"minutes": [], "failed": 0})
        b["minutes"].append(float(r.get("seconds") or 0) / 60)
        b["failed"] += r.get("exit") not in (0, None)
    rows = {c: {**helpers.spread(b["minutes"]), "failed": b["failed"]} for c, b in by.items()}
    test = rows.pop(test_command, {"count": 0}) if test_command else {"count": 0}
    slowest = sorted(rows.items(), key=lambda kv: -kv[1].get("total_h", 0))[:5]
    return {"test_command": test, "slowest_other": [{"command": c, **s} for c, s in slowest]}


def ready_events(entry: dict, since: str) -> int:
    """How many times a work package reached Ready for Review since `since`. The record keeps only the latest Ready for
    Review, so each review in the window stands for the one before it, and a Ready for Review no review has answered
    yet adds one. A work package that came back three times counts three, as the work it took did."""
    reviews = [v for v in entry.get("reviews") or [] if isinstance(v, dict) and (v.get("at") or "") >= since]
    at = record_file.ready_record(entry).get("at") or ""
    answered = any((v.get("at") or "") >= at for v in entry.get("reviews") or [] if isinstance(v, dict))
    return len(reviews) + bool(at and at >= since and not answered)


def review_rates(proj: dict, since: str) -> dict:
    """Reviews since `since`: how many, how many passed, and how many work packages passed their first review. A low
    first-pass rate means builders can't see what the reviewer sees, or the items ask for more than the user does."""
    total = passed = firsts = first_passes = 0
    failing: dict = {}
    for e in proj.values():
        for mid, r in ((e.get("record") or {}).get("work_packages") or {}).items():
            reviews = [v for v in r.get("reviews") or [] if isinstance(v, dict)]
            for i, v in enumerate(reviews):
                if (v.get("at") or "") < since:
                    continue
                total += 1
                passed += v.get("verdict") == "pass"
                if i == 0:
                    firsts += 1
                    first_passes += v.get("verdict") == "pass"
                if v.get("verdict") == "fail":
                    for item in failed_items(v):
                        name = f"{e.get('stem') or ''} {item}".strip()
                        failing[name] = failing.get(name, 0) + 1
    most = sorted(failing.items(), key=lambda kv: (-kv[1], kv[0]))[:3]
    return {"count": total, "passed": passed, "first_reviews": firsts, "first_review_passes": first_passes,
            "most_failed": [{"item": k, "failed": n} for k, n in most]}


# A build whose reviews mostly fail, or whose planners and design reviewers take more turns than its builders, is
# spending its time on something other than building, even when no merge or lock is slow. In a dogfood run of a
# ~150-line tool, 1 of 8 reviews passed and planner turns outnumbered builder turns while `flow` named no sign.
LOW_PASS_RATE = 1 / 3  # fewer reviews than this share passing is a sign; about half failing is usual
LOW_PASS_MIN_REVIEWS = 4  # fewer reviews than this say too little about the rate
PLANNING_CHURN_RATIO = 1.0  # planner and design-review turns at least this many times the builder turns is a sign
PLANNING_CHURN_MIN_TURNS = 6  # fewer planning turns than this is a module or two being planned, not churn
QUEUE_FAILURE_MERGES = 3  # a test that failed this many merges in the window is a sign


def flow_signs(f: dict) -> list[str]:
    """Plain sentences for the numbers a lead should look into, each naming the figure. They are starting points
    for a diagnosis, not verdicts: a long merge may be the test command, a batch split in halves, or a queue."""
    out, m, t = [], f["merges"], f["checks"]["test_command"]
    if waiting := f.get("builders_waiting_to_merge"):
        typical = f", and recent merges took a median {m['median_min']:g} min" if m.get("count") else ""
        oldest = f", longest wait {helpers.ago(f['longest_merge_wait_s'])}" if f.get("longest_merge_wait_s") else ""
        out.append(f"{helpers.plural(len(waiting), 'builder')} waiting to merge "
                   f"({', '.join(waiting)}){oldest}{typical}. "
                   "Consider running fewer builders while merges catch up")
    if m.get("count") and m["p90_min"] >= 30:
        out.append(f"merges are slow: {m['count']} took a median {m['median_min']} min and a 90th percentile of "
                   f"{m['p90_min']} min (longest {m['max_min']} min), {m['total_h']} h in all, during which each "
                   "builder waited instead of building")
    if m.get("count") and (m["failed"] / m["count"]) >= 0.25:
        out.append(f"{m['failed']} of {m['count']} merges failed ({m['conflicts']} on conflicts, "
                   f"{m['main_broken']} on a main branch that failed on its own)")
    if (top := (m.get("failed_tests") or [None])[0]) and top["merges"] >= QUEUE_FAILURE_MERGES:
        # Each failed merge costs a turn of the test command and sends the builder back. A failure the queue keeps
        # finding is often cheap to find in the builder's own worktree first.
        out.append(f"`{top['test']}` failed {top['merges']} of the {m['failed']} failed merges; if a quick command "
                   "finds it, the `Pre-queue check:` setting can run it in the builder's worktree before the branch "
                   "joins the queue")
    if t.get("count") and t["p90_min"] >= 15:
        out.append(f"the test command is slow: a median {t['median_min']} min, 90th percentile {t['p90_min']} min, "
                   f"over {t['count']} runs, and every merge waits for it")
    if t.get("count") and t["failed"] / t["count"] >= 0.2:
        out.append(f"the test command failed {t['failed']} of {t['count']} runs")
    for name, s in f["locks"].items():
        if s["busy"] >= 0.6 or s["queued_h"] >= 1:
            out.append(f"the `{name}` lock was held {s['busy']:.0%} of the window, with {s['queued_h']} h queued "
                       "for it")
    r = f["reviews"]
    if r["first_reviews"] >= 4 and r["first_review_passes"] / r["first_reviews"] < 0.5:
        out.append(f"only {r['first_review_passes']} of {r['first_reviews']} work packages passed their first review")
    if r.get("count", 0) >= LOW_PASS_MIN_REVIEWS and r["passed"] / r["count"] < LOW_PASS_RATE:
        most = ", ".join(f"{x['item']} ({helpers.plural(x['failed'], 'failed review')})" for x in r.get("most_failed")
                         or [])
        out.append(f"only {r['passed']} of {r['count']} reviews passed" + (f", and most failures were on {most}"
                                                                          if most else "") +
                   ": read those reviews' Must Fix findings against the vision and scope document's `How it will be judged` and quality "
                   "bar, since findings beyond them point to reviews that ask for more than the user did, and an "
                   "item that keeps failing on new defects may be too open to prove")
    t_ = f.get("turns") or {}
    planning, building = t_.get("plan", 0) + t_.get("design_review", 0), t_.get("build", 0)
    if building and planning >= PLANNING_CHURN_MIN_TURNS and planning >= PLANNING_CHURN_RATIO * building:
        out.append(f"planning is churning: {t_.get('plan', 0)} planner turns and {t_.get('design_review', 0)} design "
                   f"review turns beside {building} builder turns. Look at what keeps sending the plan back: design "
                   "reviews that raise new Must Fix each round, changes that each cost a full design review, or "
                   "diagnoses that keep rewriting the same items")
    j = f["background_jobs"]
    if j["started"] >= 10 and j["errors"] / j["started"] >= 0.1:
        out.append(f"{j['errors']} of {j['started']} background jobs failed with an error in the command itself")
    if f["build_sessions"] and f["ready_for_review"] * 2 < f["build_sessions"]:
        out.append(f"{f['build_sessions']} build sessions brought work packages to Ready for Review "
                   f"{helpers.plural(f['ready_for_review'], 'time')}")
    return out


def flow_text(f: dict) -> list[str]:
    """The flow numbers as lines for the report."""
    out = [f"- times a work package reached Ready for Review: {f['ready_for_review']}; work packages that became Done: "
           f"{f['done']}",
           f"- commits on the main branch: {f['commits']}, of which {f['code_commits']} change files outside the "
           f"plans and evidence; build sessions: {f['build_sessions']}"]
    if t_ := f.get("turns"):
        out.append(f"- turns: {t_.get('plan', 0)} planner, {t_.get('design_review', 0)} design review, "
                   f"{t_.get('build', 0)} builder, {t_.get('review', 0)} work package review")
    for name, s in sorted(f["locks"].items()):
        out.append(f"- `{name}` lock: held {s['held_h']} h ({s['busy']:.0%} of the window) over {s['holds']} holds, "
                   f"with {s['queued_h']} h spent queued for it and a longest wait of {s['longest_wait_h']} h; "
                   f"{s['failed']} holds ended in a failed command, using {s['failed_held_h']} h of it")
    m, t, r = f.get("merges") or {}, (f.get("checks") or {}).get("test_command") or {}, f.get("reviews") or {}
    if m.get("count"):
        out.append(f"- merges: {m['count']}, a median {m['median_min']} min from joining the queue to the result, "
                   f"90th percentile {m['p90_min']} min, longest {m['max_min']} min; {m['failed']} failed")
    if t.get("count"):
        out.append(f"- test command: {t['count']} runs, a median {t['median_min']} min, 90th percentile "
                   f"{t['p90_min']} min; {t['failed']} failed")
    if r.get("count"):
        out.append(f"- reviews: {r['passed']} of {r['count']} passed; {r['first_review_passes']} of "
                   f"{r['first_reviews']} work packages passed their first review")
    out += [f"- to look into: {s}" for s in f.get("signs") or []]
    j = f["background_jobs"]
    out.append(f"- background jobs: {j['started']} started, {j['running']} still running, {j['failed']} failed or "
               f"vanished: {j.get('stopped', 0)} stopped by a pause, a relaunch or a signal; "
               f"{j.get('script_said_no', 0)} were the script's `check` or `merge` reporting unfinished work or a "
               f"conflict; {j.get('errors', 0)} errors in the command itself")
    return out


def design_reviews(worktree: Path, prof: dict, ref: str, stem: str, rec: dict) -> list[dict]:
    """Every design review of a module, oldest first: the record's history and its latest, plus any earlier review
    kept as design-review-N.md that the record predates (its verdict read from the file's last line)."""
    out = list(rec.get("design_history") or []) + ([rec["design"]] if rec.get("design") else [])
    named = {d.get("review") for d in out}
    folder = f"{prof['evidence']}/{stem}"
    here = evidence.evidence_file(worktree, prof, folder)
    listed = [p.name for p in here.iterdir()] if here.is_dir() else []
    kept = sorted((n for n in listed if re.fullmatch(r"design-review-\d+\.md", n)),
                  key=lambda n: int(re.sub(r"\D", "", n)))
    # A review starting copies the latest to design-review-N.md, and the record names the copy only once the new
    # review merges. Until then the copy and the file the record names hold the same text, and are one review.
    recorded = set()
    for d in out:
        path = evidence.evidence_file(worktree, prof, d["review"]) if d.get("review") else None
        try:
            if path is not None and path.is_file():
                recorded.add(path.read_text(errors="replace"))
        except OSError:
            pass
    older = []
    for name in kept:
        path = f"{folder}/{name}"
        if path in named:
            continue
        try:
            text = (here / name).read_text(errors="replace")
            if text in recorded:
                continue
            stamp = (here / name).stat().st_mtime
        except OSError:
            continue
        last = next((line.strip() for line in reversed(text.splitlines()) if line.strip()), "")
        verdict = "ok" if last.startswith("DESIGN OK") else "changes" if last.startswith("DESIGN CHANGES") else "?"
        # The copy is made as the next review starts, so its own time is close to when the review it holds was
        # replaced. In UTC.
        at = datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        older.append({"verdict": verdict, "review": path, "at": at})
    return sorted(older + out, key=lambda d: d.get("at") or "")


def failed_items(review: dict) -> set:
    """The items a failed review didn't pass, from its verdicts and its findings."""
    items = {i for i, v in (review.get("items") or {}).items() if v != "pass"}
    return items | {f.get("item") for f in review.get("findings") or [] if isinstance(f, dict) and f.get("item")}


FLOW_HOURS = 24.0
CHECK_BASELINE_RUNS = 10
