"""Watching a project for warning signs, and summarising what happened since the last look."""
from __future__ import annotations

import json
import re
import shutil
import time
from collections import deque
from functools import lru_cache
from pathlib import Path
from statistics import median

import codex_quota

from orchestrate import config
from orchestrate import helpers
from orchestrate import runtime
from orchestrate import processes
from orchestrate import commandline
from orchestrate import repository
from orchestrate.plans import layout
from orchestrate import evidence
from orchestrate import locks
from orchestrate import holds
from orchestrate.plans import record_file
from orchestrate import worktrees
from orchestrate import registry
from orchestrate import cost
from orchestrate import quiet_window
from orchestrate.hosts import quotas
from orchestrate.hosts import routing
from orchestrate.hosts import launching
from orchestrate import prompts
from orchestrate import building
from orchestrate.results import result_files
from orchestrate.merge import checkouts
from orchestrate import item_checks
from orchestrate import main_branch_checks
from orchestrate.merge import merge_queue
from orchestrate import what_next
from orchestrate import cleanup
from orchestrate import routine_steps
from orchestrate import delivery_flow
from orchestrate import machine


def flow_reading(worktree: Path, prof: dict, hours: float | None = None, *,
                 check_details: bool = False) -> tuple[dict, dict]:
    state = helpers.read_json_file(repository.loop_dir(worktree) / WATCH_FILE) or {}
    look = watch_look(worktree, prof, dict(state.get("since") or {}), fetch=False)
    start = look["stamp"] - (delivery_flow.FLOW_HOURS if hours is None else hours) * 3600
    if hours is None:
        start = float(state.get("summary_since") or start)
    return watch_summary(worktree, prof, look, start, delivery_flow.FLOW_HOURS if hours is None else hours,
                         check_details=check_details), look


WATCH_FILE = "watch.json"  # under <git common dir>/orchestrate: when a watch last woke the lead, and the signs it named
WATCH_POLL_S = 5.0  # how often `watch` looks at the runs
WATCH_SIGNS_S = 60.0  # how often it reads the records for warning signs
WATCH_FETCH_S = 300.0  # how often it fetches the main branch while it reads them


DISK_WARN_H = 4
DISK_RECOVERY_H = 6


MERGE_QUEUE_WARN_S = 45 * 60
MERGE_QUEUE_WARN_MAX_S = 90 * 60
MERGE_QUEUE_IDLE_S = 20 * 60  # a gap between requests can be builders running merge again after a lock wait
NO_PROGRESS_WARN_H = 2.0  # how long a builder shows no progress before the lead is told; the run goes on
READY_IDLE_WARN_S = 5 * 60.0  # how long ready work may wait with a builder slot free: longer than the gap between
# a run's steps, so a run carrying on to its next work package doesn't wake the lead, and short enough that work a
# finished dependency frees doesn't sit for half an hour
PLANNER_QUEUE_WARN_S = 3600.0  # how long a planner may wait for the one before it
WATCH_WHY = ("start this command again in the background, so the next check-in or warning sign wakes you. "
             "Use `run --message` to queue a message for a running builder's next turn")


def evidence_progress(root: Path, module: str, mid: str | None, since: float) -> float:
    """Newest write to this work package's evidence or logs, without following links out of the working folder."""
    folder = root / module
    if not mid or not folder.is_dir() or folder.is_symlink():
        return since
    prefixes = (mid + "-", mid + ".", mid + "_")
    try:
        paths = [p for p in folder.iterdir() if p.name == mid or p.name.startswith(prefixes)
                 and not re.match(r"^" + re.escape(mid) + r"\.\d+(?:\b|_)", p.name)]
    except OSError:
        return since
    while paths:
        path = paths.pop()
        try:
            if path.is_symlink():
                continue
            if path.is_dir():
                paths.extend(path.iterdir())
            elif path.is_file():
                since = max(since, path.stat().st_mtime)
        except OSError:
            continue
    return since


def build_activity(root: Path, rec: dict, state: dict, logs: tuple[Path, ...]) -> float:
    made = last_commit_at(Path(rec["worktree"]), float(rec.get("started_at") or 0))
    latest = max(float(state["progress_at"]), made or 0)
    latest = evidence_progress(root, rec["module"], state.get("work_package") or rec.get("work_package"), latest)
    for path in logs:
        try:
            latest = max(latest, path.stat().st_mtime)
        except OSError:
            continue
    return latest


def run_progress(rec: dict, root: Path | None = None, logs: tuple[Path, ...] = ()) -> dict | None:
    """The run state a live build has written since it started: its work package and `progress_at`, when an item last
    passed or the builder last made a commit of its own."""
    tree, module = rec.get("worktree"), rec.get("module") or ""
    if not tree or not module or not Path(tree).is_dir():
        return None
    found = repository.git(Path(tree), "rev-parse", "--absolute-git-dir")
    if found.returncode != 0:
        return None
    for name in dict.fromkeys((module, module.upper())):
        path = Path(found.stdout.strip()) / "orchestrate" / f"{name}.json"
        try:
            if path.stat().st_mtime < (rec.get("started_at") or 0) - 2:
                continue
            state = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(state, dict) and state.get("progress_at"):
            root = root if root is not None else evidence.evidence_root(Path(tree))
            return {**state, "progress_at": build_activity(root, rec, state, logs)}
    return None


def last_commit_at(tree: Path, since: float) -> float | None:
    """When the newest commit made in this checkout since `since` was made, from its reflog, leaving out the script's
    own `orchestrate:` commits. None when there is none."""
    lines = repository.git(tree, "reflog", "-n", "200", "--date=unix", "--format=%gd%x09%gs",
                           "HEAD").stdout.splitlines()
    for line in lines:
        ref, _, subject = line.partition("\t")
        m = re.search(r"@\{(\d+)\}", ref)
        if not m or float(m.group(1)) < since:
            break
        verb, _, message = subject.partition(": ")
        if verb.split(" (")[0] in ("commit", "rebase", "cherry-pick", "revert") and \
                not message.startswith("orchestrate:") and verb != "rebase (finish)":
            return float(m.group(1))
    return None


def repeated_findings(before: dict, after: dict) -> list[str]:
    earlier = {" ".join(f["name"].casefold().split()) for f in before.get("findings") or []
               if isinstance(f, dict) and isinstance(f.get("name"), str)}
    return sorted({f["name"] for f in after.get("findings") or []
                   if isinstance(f, dict) and isinstance(f.get("name"), str) and not f.get("different")
                   and " ".join(f["name"].casefold().split()) in earlier})


def pending_merges(folder: Path) -> dict[str, float]:
    """The oldest live merge request in each worktree, including requests from older scripts."""
    merging: dict[str, float] = {}
    for path in (folder / registry.MERGE_QUEUE).glob("*.json"):
        req = helpers.read_json_file(path)
        if (req and req.get("worktree") and not path.with_suffix(".result").exists()
            and processes.pid_alive(req.get("pid"))):
            try:
                joined = path.stat().st_mtime
            except FileNotFoundError:
                continue
            tree = req["worktree"]
            merging[tree] = min(merging.get(tree, joined), joined)
    return merging


def merge_waiters(merging: dict[str, float], builds: list[dict]) -> list[dict]:
    """Builders with a live merge request or a live background merge in their own worktree."""
    return [{**r, "merge_waiting_since": merging.get(r.get("worktree")) or r.get("merge_waiting_since")}
            for r in builds if r.get("worktree") in merging or
            (r.get("step") or "").startswith("waiting for the builder's merge")]


def merge_queue_progress(folder: Path, stamp: float) -> float:
    """A landing or the first durable rejection of a branch's commit moves the queue forward."""
    progress = 0.0
    rejections = set()
    try:
        with (folder / item_checks.MERGES_FILE).open() as ledger:
            for line in ledger:
                try:
                    row = json.loads(line)
                    finished = float(row["done_s"])
                except (KeyError, TypeError, ValueError):
                    continue
                if finished > stamp:
                    continue
                rejection = row.get("rejection")
                if row.get("ok") or (rejection and rejection not in rejections):
                    progress = max(progress, finished)
                if rejection:
                    rejections.add(rejection)
    except OSError:
        pass
    return progress


def merge_queue_threshold(folder: Path, command: str | None) -> float:
    """Allow time for a failing batch, its retry, the comparison and several split steps."""
    if not command:
        return MERGE_QUEUE_WARN_S
    path = folder / item_checks.CHECK_RUNS_FILE
    try:
        return merge_queue_threshold_from_runs(path, command, path.stat().st_mtime_ns)
    except OSError:
        return MERGE_QUEUE_WARN_S


@lru_cache(maxsize=32)
def merge_queue_threshold_from_runs(path: Path, command: str, modified: int) -> float:
    times = deque(maxlen=delivery_flow.CHECK_BASELINE_RUNS)
    with path.open() as ledger:
        for line in ledger:
            try:
                row = json.loads(line)
                if row["command"] == command and row["exit"] >= 0 and \
                        row["exit"] not in (main_branch_checks.MAIN_CHECK_UNJUDGED_EXIT, 124, 130, 137,
                                            143) and row["seconds"] > 0:
                    times.append(row["seconds"])
            except (KeyError, TypeError, ValueError):
                continue
    if not times:
        return MERGE_QUEUE_WARN_S
    return min(MERGE_QUEUE_WARN_MAX_S, max(MERGE_QUEUE_WARN_S, 6 * median(times)))


def merge_delay(folder: Path, pending: dict[str, float], stamp: float, since: dict,
                command: str | None = None) -> dict | None:
    previous = since.get("merge_queue") or {}
    if not pending:
        # Keep the stall clock through a brief gap while failed requests are being retried.
        if previous and stamp - previous.setdefault("empty_since", stamp) >= MERGE_QUEUE_IDLE_S:
            since.pop("merge_queue", None)
        return None
    oldest = min(pending.values())
    if "empty_since" in previous and oldest - previous["empty_since"] >= MERGE_QUEUE_IDLE_S:
        previous = {}
    progress = max(previous.get("progress", oldest), merge_queue_progress(folder, stamp))
    since["merge_queue"] = {"progress": progress}
    if stamp - progress < merge_queue_threshold(folder, command):
        return None
    holder = next((t for t in locks.lock_tickets(folder / "locks" / "merge") if t["state"] == "hold"), None) or {}
    owner = ""
    if holder.get("pid"):
        owner = f". The merge lock is held by PID {holder['pid']} in {holder.get('worktree') or 'its worktree'}"
        if holder.get("got_s"):
            owner += f" for {helpers.ago(stamp - holder['got_s'])}"
    return {"seen": str(progress),
            "text": f"{helpers.plural(len(pending), 'merge')} in the queue, oldest waiting "
            f"{helpers.ago(stamp - oldest)}" + owner}


def watch_look(worktree: Path, prof: dict, since: dict, fetch: bool) -> dict:
    """What `watch` reads each time it looks, from the records the script already keeps: the live runs, each
    module's next step at the main branch's tip, ready work with no builder, the disk and the main-branch checks.
    `since` holds when each condition that has to last was first seen, and is updated here."""
    stamp = time.time()
    common = Path(repository.git_common_dir(worktree))
    folder = common / "orchestrate"
    loops, _ = registry.live_loops(repository.repository_of(str(common)), clean=False)
    builds = [r for r in loops if r.get("role") == "build" and not r.get("checks_only")]
    try:
        ref = repository.tip(worktree, prof, fetch=fetch)
        proj = record_file.project(worktree, prof, ref)
    except (helpers.TipError, SystemExit):
        ref, proj = None, {}
    housekeeping = fetch and ref and not quiet_window.quiet_claim(worktree) and stamp - since.get("last_cleanup",
                                                                                                  0) >= 300
    if fetch:
        holds.sync_holds(worktree, prof)
        if housekeeping:
            since["last_cleanup"] = stamp
            try:
                checkouts.prune_idle_trees(worktree)
                cleanup.prune_done_evidence(worktree, prof, ref, proj)
            except (OSError, helpers.TipError):
                pass
        try:  # the main-branch checks that are due, so the lead needn't start them when woken
            if ref:
                main_branch_checks.start_due_checks(worktree, prof, ref)
        except (Exception, SystemExit):
            pass
    held, mine = holds.holds(worktree), repository.me(worktree)
    steps = {key: record_file.next_step(key, proj, held, mine) for key in sorted(proj)}
    running = {key for key in steps if registry.run_holder(folder, key) is not None}
    waiting = []
    for key, step in steps.items():
        if step["status"] != "can_start" or key in running:
            continue
        last = latest_result(folder, step["module"]) or {}
        if last.get("result") == "PAUSED" and last.get("paused_on_request") and not last.get("whole_repository") \
                and last.get("work_package") in (None, step["work_package"]):
            continue
        waiting.append(step)
    limit = building.builder_limit(worktree, prof)
    # builders waiting to come back hold their slots too, so the lead isn't told to fill one they are owed
    quiet = quiet_window.quiet_claim(worktree)
    if housekeeping:
        try:
            worktrees.finished_worktrees(worktree, prof, [step["module"] for step in steps.values()
                                                          if step["status"] == "finished"])
        except (OSError, helpers.TipError):
            pass
    free = (limit - len(routing.builder_runs(loops)) - len(building.slot_waiters(loops))) if limit is not None else len(waiting)
    held_by_quiet = []
    if quiet:
        held_by_quiet = [" ".join(x for x in (r.get("role"), r.get("module"), r.get("work_package")) if x)
                         for r in loops if r.get("step") == routing.WAITING_FOR_QUIET]
        if free > 0:
            held_by_quiet += [f"{s['module']} {s['work_package']}" for s in waiting]
            held_by_quiet += [f"review {s['module']} {s['work_package']}" for key, s in steps.items()
                              if key not in running and s["status"] == s.get("stored_status") == "ready_for_review"
                              and routine_steps.routine_start(latest_result(folder, s["module"]), s["module"], prof)]
        for name, spec in (prof.get("main_checks") or {}).items():
            check_folder = main_branch_checks.main_check_dir(worktree, name)
            flight = building.main_check_flight(check_folder)
            if (flight or {}).get("state") == "waiting_for_quiet" or (
                    not flight and main_branch_checks.main_check_due(spec,
                                                                     main_branch_checks.main_check_runs(check_folder,
                                                                                                        unjudged=True),
                                                                                                        None, ref)):
                held_by_quiet.append(f"main-branch check {name}")
        free = 0
    if held_by_quiet:
        episode = quiet.get("id") or f"{quiet['pid']} {quiet.get('at')}"
        if (since.get("quiet_wait") or {}).get("id") != episode:
            since["quiet_wait"] = {"id": episode, "at": stamp}
    else:
        since.pop("quiet_wait", None)
    broken = routine_steps.main_broken(worktree, prof, include_flakes=True)
    for b in broken:
        if not b.get("failure"):
            continue
        pending, completed = routine_steps.planned_check_fix(worktree, prof, ref, b, proj, loops)
        if completed:
            b["completed_fixes"] = completed
        if pending:
            b["planned"] = True
            b.pop("next", None)
            b["text"] += ". A fix is in planning or has been planned"
    first_ready = since.get("ready_without_builder") or {}
    names = [f"{s['module']} {s.get('work_package') or ''}".strip() for s in waiting]
    since["ready_without_builder"] = {name: first_ready.get(name, stamp) for name in names}
    if waiting and free > 0:
        since.setdefault("ready_waiting", stamp)
    else:
        since.pop("ready_waiting", None)
    try:  # work a planner could plan now that none is planning: a module's next stretch, a module whose needs are
        # planned, or work packages to rewrite against the user's pick
        planning = {f"{r.get('module') or ''} {r.get('task') or ''}".upper() for r in loops if r.get("role") == "plan"}
        ahead = [x for x in what_next.plan_ahead(worktree, prof, ref, proj)
                 if not any(x["module"].upper() in t for t in planning)] if ref else []
    except (Exception, SystemExit):
        ahead = []
    try:
        disk = shutil.disk_usage(folder if folder.is_dir() else common).free
    except OSError:
        disk = None
    pending = pending_merges(folder)
    merge_waiting = merge_waiters(pending, builds)
    merging = {r["pid"] for r in merge_waiting}
    progress = {}
    for r in builds:
        if r["pid"] not in merging:
            logs = ((Path(r["worktree"]) / layout.log_rel(prof, r["module"]),)
                    if r.get("worktree") and r.get("module") else ())
            progress[r["pid"]] = run_progress(r, folder / "evidence", logs)
    hosts = routing.hosts_in_use(prof)
    if not prof.get("routing_plan"):
        hosts.add(routing.default_host(prof))
        hosts.update(h for h in (prof.get("planner_host"), prof.get("review_host")) if h in config.BUILT_IN_HOSTS)
    hosts.update(r["host"] for r in loops if r.get("host"))
    views = quotas.hosts_quota()
    warnings = quotas.quota_warnings([v for v in views if v["host"] in hosts])
    no_host = None
    if waiting and free > 0:
        # Ready work with builder slots free usually means the supervisor isn't starting it. When routing has no open
        # host, the supervisor holds the work on purpose, and the reason is the hosts, so that is what the lead hears.
        picked = routing.try_route(prof, "build", worktree=worktree, supervised=True, work=routing.work_names(
            worktree, prof, waiting[0]["module"], waiting[0].get("work_package")))
        if picked and picked.get("all_out"):
            no_host = "; ".join(f"{o['host']}: {o['why']}" for o in picked.get("others") or []) or picked["why"]
    return {"stamp": stamp, "tip": ref, "loops": loops, "builds": builds, "proj": proj, "steps": steps,
            "merge_waiting": merge_waiting, "merge_delay": merge_delay(folder, pending, stamp, since, prof.get("test_command")),
            "disk_reading": machine.disk_reading(disk, stamp, since),
            "running": running, "waiting": waiting, "limit": limit, "free": max(free, 0), "disk": disk,
            "broken": broken, "ahead": ahead, "since": since, "quiet": quiet, "held_by_quiet": held_by_quiet,
            "progress": progress, "reset_plans": look_reset_plans(views), "quota_warnings": warnings,
            "no_host": no_host}


def look_reset_plans(views: list[dict]) -> list[dict]:
    """The banked-reset plans to raise with the user, for `watch` and `flow`; never fails them."""
    try:
        return [{k: p.get(k) for k in ("id", "host", "status", "expires_at", "worth_pct", "pct_per_hour",
                                        "need_pct_per_hour", "redeem_at", "more_builders", "agreed", "redeem_where",
                                        "say")} for p in quotas.reset_plans_due(views)]
    except Exception:
        return []


PLAN_SIGNS = ("same_findings ", "main_broken ", "plan_ahead ", "ready_waiting ")  # read from the main branch's tip


def watch_signs(look: dict) -> dict:
    """The warning signs in what `watch` read, as {key: {"seen": what makes this sign new, "text": ...}}. The same key
    with the same `seen` is the same sign, which wakes the lead once."""
    signs, stamp = {}, look["stamp"]
    quiet_waiting = look["since"].get("quiet_wait")
    if quiet_waiting and stamp - quiet_waiting["at"] >= quiet_window.QUIET_WARN_S:
        names = ", ".join(look["held_by_quiet"][:3])
        signs["quiet_wait"] = {
            "seen": f"{quiet_waiting['id']} {quiet_waiting['at']}",
            "text": f"{names} waiting on {building.quiet_holder(look['quiet'])}'s quiet window for "
                    f"{helpers.ago(stamp - quiet_waiting['at'])}",
        }
    for r in look["builds"]:
        state = look["progress"].get(r["pid"])
        if (state and r.get("step") != routing.WAITING_FOR_QUIET
            and stamp - float(state["progress_at"]) > NO_PROGRESS_WARN_H * 3600):
            mid = state.get("work_package") or r.get("work_package") or ""
            signs[f"no_progress {r.get('module')} {mid}"] = {
                "seen": str(state["progress_at"]),
                "text": f"{r.get('module')} {mid}: no item has newly passed, commit been made, or evidence or log "
                        f"been written for {helpers.ago(stamp - float(state['progress_at']))}"}
    for key, e in look["proj"].items():
        if e["problems"]:
            continue
        m = next((m for m in e["doc"]["work_packages"] if not record_file.recorded_done(m, e["record"])), None)
        if not m:
            continue
        reviews = prompts.counted_reviews((e["record"].get("work_packages") or {}).get(m["id"]) or {})
        if len(reviews) >= 2 and all(r.get("verdict") == "fail" for r in reviews[-2:]):
            same = repeated_findings(*reviews[-2:])
            if same:
                signs[f"same_findings {e['stem']} {m['id']}"] = {
                    "seen": json.dumps(sorted(" ".join(n.casefold().split()) for n in same)),
                    "text": f"{e['stem']} {m['id']} had the same findings in its last two reviews ({', '.join(same)})"}
    for w in look.get("quota_warnings") or []:
        signs[f"quota {w['host']} {w['window']}"] = {"seen": f"{w['status']} {w['resets_at']}", "text": w["text"]}
    for p in look.get("reset_plans") or []:
        # A banked reset is the user's to redeem, so the lead brings them each status once. The status is in the key
        # because it follows the measured pace, and can pass back and forth over a threshold.
        signs[f"reset_plan {p['id']} {p['status']}"] = {
            "seen": p["status"],
            "text": f"banked reset: {p['say']} " + (
                "The user agreed this plan, so tell them it's time; only they redeem it" if p.get("agreed") else
                f"Propose a plan to the user (routing favours that host once they agree it with `quota --plan agree "
                f"{p['id']} --said '<their words>'`); only the user redeems it")}
    first = look["since"].get("ready_waiting")
    if look.get("no_host") and first and stamp - first >= READY_IDLE_WARN_S:
        signs["ready_waiting no_host"] = {
            "seen": look["no_host"],
            "text": f"{helpers.plural(len(look['waiting']), 'ready work package')} held, because no host the "
                    f"settings send them to is open ({look['no_host']}); the supervisor starts them when one is"}
    elif not look.get("quiet") and look.get("limit") != 0 and first and stamp - first >= READY_IDLE_WARN_S:
        waits = look["since"].get("ready_without_builder") or {}
        names = [f"{s['module']} {s.get('work_package') or ''}".strip() for s in look["waiting"]]
        slots = (f"fewer than the {look['limit']} builders allowed are running" if look["limit"] else
                 "no number limits the builders")
        for name in names:
            waiting_since = max(first, waits.get(name, first))
            if stamp - waiting_since >= READY_IDLE_WARN_S:
                signs[f"ready_waiting {name}"] = {
                    "seen": str(waiting_since),
                    "text": f"ready work has waited {helpers.ago(stamp - waiting_since)}, and {slots}: {name}"}
    for r in look["loops"]:
        if r.get("role") == "plan" and r.get("waiting_for") and stamp - (r.get("started_at") or stamp) > \
                PLANNER_QUEUE_WARN_S:
            signs[f"planner_waiting {r['pid']}"] = {
                "seen": str(r["pid"]), "text": f"a planner has waited {helpers.ago(stamp - r['started_at'])} for "
                                               f"{r['waiting_for']}" + (f", with the task: {r['task']}" if r.get("task")
                                                                        else "")}
    disk = look.get("disk_reading") or {}
    left = disk.get("hours_left")
    if disk.get("low") or left is not None and left <= DISK_WARN_H:
        urgency = next((h for h in (1, DISK_WARN_H) if left is not None and left <= h), "low")
        text = f"the disk holding the repository has {disk['free_gb']:.1f} GB free"
        if left is not None:
            text += f", about {left:g} h left at the current rate"
        signs["low_disk"] = {"seen": str(urgency), "text": text + ". Builds stall when it fills"}
    if look.get("merge_delay"):
        signs["merge_queue"] = look["merge_delay"]
    for b in look["broken"]:
        if b.get("cause") == "load_or_flake":
            tests = b["repeated_flakes"]
            if tests:
                signs[f"main_check_flake {b['check']}"] = {
                    "seen": "repeated", "text": f"main-branch check `{b['check']}` repeatedly flaked on "
                                                + ", ".join(tests)}
            continue
        then = b.get("next") or {}
        seen = b.get("failure") or str(b["commit"])
        if b.get("cause"):
            seen = json.dumps([seen, b["cause"], b["cause"] == "regression" and b.get("on_current_tip")])
        if b.get("completed_fixes"):
            seen = json.dumps([seen, b["completed_fixes"]])
        signs[f"main_broken {b['check']}"] = {"seen": seen,
                                            "wake": not b.get("planned"), "text": b["text"] + (
            f"; run `{then['command']}`" if then.get("command") else "")}
    for stem, ended in runtime.REPEATING_RUNS.items():
        signs[f"repeating {stem}"] = {"seen": ended, "text": (
            f"{stem}'s last two runs the supervisor started both ended the same way ({ended}), with no new commit on "
            "its branch or the main branch in between, so the supervisor won't start it again: read the result and "
            f"decide, and `run --module {stem}` starts it when you want it to")}
    for x in look.get("ahead") or []:
        signs[f"plan_ahead {x['module']}"] = {"seen": x["next"]["why"], "text": x["next"]["why"] + (
            f"; run `{x['next']['command']}`" if x["next"].get("command") else "")}
    return signs


def seen_quota_warning(value: str) -> tuple[str, float | None]:
    status, _, text = value.partition(" ")
    try:
        return status, float(text)
    except ValueError:
        return status, None


def watch_new_signs(told: dict, signs: dict, stamp: float) -> tuple[dict, dict]:
    """Keep the highest quota warning already reported for a window, even while its forecast clears, and each status
    already reported for a banked reset."""
    kept, seen = {}, {}
    for key, value in told.items():
        if not key.startswith("quota "):
            if key in signs or key.startswith("reset_plan "):
                kept[key] = value
            continue
        status, reset = seen_quota_warning(value)
        if key in signs:
            current, current_reset = seen_quota_warning(signs[key]["seen"])
            if reset == current_reset or codex_quota.same_window(reset, current_reset):
                kept[key] = value
                if current == status or status == "exhausted":
                    seen[key] = signs[key]["seen"]
        elif reset is None or stamp < reset + 3600:
            kept[key] = value
    new = {k: s for k, s in signs.items() if s.get("wake", True) and kept.get(k) != s["seen"] and k not in seen}
    return kept, new


def watch_summary(worktree: Path, prof: dict, look: dict, since_s: float,
                  hours: float = delivery_flow.FLOW_HOURS, *, check_details: bool = False) -> dict:
    """The overview carried by a wake and printed by `flow`."""
    since, stamp = helpers.iso(since_s) or "", look["stamp"]
    moved = {"done": [], "ready_for_review": [], "reviews_passed": [], "reviews_failed": []}
    not_moving, back_and_forth, actions, no_worktree = [], [], {}, []
    for key, e in look["proj"].items():
        stem = e["stem"]
        step = look["steps"].get(key) or {}
        if e["problems"]:
            not_moving.append(f"{stem}: can't be read: {e['problems'][0]}")
            if step and (then := what_next.next_for(step, worktree, prof, look["proj"])) and then.get("command"):
                actions[stem] = {"command": then["command"]}
            continue
        for mid, r in (e["record"].get("work_packages") or {}).items():
            if ((r.get("done") or {}).get("at") or "") >= since:
                moved["done"].append(f"{stem} {mid}")
            if (record_file.ready_record(r).get("at") or "") >= since:
                moved["ready_for_review"].append(f"{stem} {mid}")
            for review in r.get("reviews") or []:
                if (review.get("at") or "") >= since:
                    moved["reviews_passed" if review.get("verdict") == "pass" else "reviews_failed"].append(
                        f"{stem} {mid}")
        m = next((m for m in e["doc"]["work_packages"] if not record_file.recorded_done(m, e["record"])), None)
        if m and int(m.get("failed_reviews", 0) or 0) >= 2:
            # read from the done-when file at the tip, so a plan that changed its items, which starts the counts
            # again, drops the line
            counts = record_file.counts_of(m)
            back_and_forth.append(f"{stem} {m['id']}: failed review {helpers.plural(counts['failed_reviews'], 'time')} "
                                  f"since "
                                  f"its items last changed, "
                                  f"{record_file.repeat_words(counts['failed_reviews_with_repeat'])}; "
                                  f"the counts now call for {record_file.escalation_of(m)}")
        name, status = f"{stem} {step.get('work_package') or ''}".strip(), step.get("status")
        if key in look["running"]:
            continue
        if status == "can_start":
            tree = None if stem in runtime.NO_WORKTREE else routine_steps.run_worktree(worktree, prof, stem)
            if tree is None:
                no_worktree.append(stem)
            then = what_next.next_for(step, tree, prof, look["proj"]) if tree and look["free"] else None
        else:
            then = what_next.next_for(step, worktree, prof, look["proj"]) if status else None
        if then and then.get("command"):
            actions[name] = {k: then[k] for k in ("command", "decides", "ask") if k in then}
        if status == "can_start":
            first = (look["since"].get("ready_without_builder") or {}).get(name)
            not_moving.append(f"{name}: ready to build, with no builder" +
                              (f", for {helpers.ago(stamp - first)}" if first is not None else ""))
        elif status == "ready_for_review":
            at = record_file.ready_record((e["record"].get("work_packages") or {}).get(step.get("work_package"))
                                          or {}).get("at")
            not_moving.append(f"{name}: Ready for Review with no review running" +
                              (f", for {helpers.ago(helpers.hours_since(at) * 3600)}" if at else ""))
        elif status == "blocked":
            at = (step.get("blocked") or {}).get("at")
            not_moving.append(f"{name}: Blocked, {step.get('reason')}" +
                              (f", for {helpers.ago(helpers.hours_since(at) * 3600)}" if at else ""))
        elif status == "waiting":
            not_moving.append(f"{name}: Waiting, " + (
                "for a planner's diagnosis" if step.get("reason") == "for_diagnosis" else
                "for a planner to write its next work packages" if step.get("reason") == "for_planning" else
                "held on purpose (" + ", ".join(h.get("reason") or h["question"] for h in step["holds"]) + ")"
                if step.get("reason") == "held_on_purpose" else "on " + ", ".join(step.get("depends_on") or [])))
        elif status in ("design_not_approved", "invalid", "in_progress_elsewhere"):
            not_moving.append(f"{name}: {status.replace('_', ' ').replace('human', 'user')}")
    merging = {r["pid"] for r in look.get("merge_waiting", [])}
    for r in look["builds"]:
        state = look["progress"].get(r["pid"]) or {}
        started = r.get("started_at")
        mid, took = state.get("work_package") or r.get("work_package"), helpers.ago(stamp - started) if started else "?"
        # a run picks its work package once it starts, so a builder seen in its first seconds has none yet
        head = f"{r.get('module')} {mid}: building for {took}" if mid else \
            f"{r.get('module')}: a builder starting, for {took}, its work package not chosen yet"
        progress_at = state.get("progress_at")
        idle = stamp - float(progress_at) if progress_at else None
        stalled = idle is not None and idle > NO_PROGRESS_WARN_H * 3600
        progress = f", no progress for {helpers.ago(idle)}" if stalled else (
            f", last progress {helpers.ago(idle)} ago" if idle is not None else "")
        if r["pid"] in merging:
            head = f"{r.get('module')} {mid or ''}".strip() + ": waiting for a merge"
        not_moving.insert(0, head + progress + f", {helpers.plural(int(r.get('turns') or 0), 'turn')} done")
        if stalled and r.get("module"):
            actions[f"{r['module']} {mid or ''}".strip()] = {
                "command": commandline.loop_cmd("runs", "--worktree", worktree)}
    planners = [r for r in look["loops"] if r.get("role") == "plan"]
    main_branch = []
    for broken in look["broken"]:
        at = broken.get("since")
        main_branch.append(broken["text"] + (f", recorded "
                                             f"{helpers.ago(helpers.hours_since(at) * 3600)} ago" if at else ""))
        then = broken.get("next") or {}
        if then.get("command"):
            actions[broken["check"]] = {k: then[k] for k in ("command", "decides", "ask") if k in then}
    out = {"since": since, "moved": {k: v for k, v in moved.items() if v} or "nothing reached Ready for Review, "
                                                                            "Done or a review",
           **({"results": got} if (got := results_since(worktree, since_s)) else {}),
           **({"warning_signs": [x["text"] for x in signs.values()]} if (signs := watch_signs(look)) else {}),
           "not_moving": not_moving, "back_and_forth": back_and_forth,
           "open_asks": record_file.active_asks(record_file.lead_records(worktree), look["proj"]),
           "held_work": [s for s in look["steps"].values() if s.get("reason") == "held_on_purpose"],
           "host_pins": launching.recent_host_pins(worktree, since),
           **({"routing": routing.routing_now(prof, worktree)} if prof.get("routing_plan") else {}),
           "model_usage": quotas.quota_model_usage(worktree, since),
           "quota_warnings": look.get("quota_warnings", []),
           "design_approvals": {e["stem"]: approval for e in look["proj"].values()
                                if (approval := record_file.round_limit_approval(e["record"], e["design"]))},
           **({"actions": actions} if actions else {}),
           **({"plan_ahead": [{"module": x["module"], "next": x["next"].get("command")}
                              for x in look.get("ahead") or []]} if look.get("ahead") else {}),
           "runs": [" ".join(x for x in (r.get("role"), r.get("module"), r.get("work_package"), r.get("step")) if x)
                    for r in look["loops"] if not r.get("steps_parent")],
           "builders": {"running": len(routing.builder_runs(look["loops"])), "limit": look["limit"],
                        "free": look["free"],
                        "most": prof.get("builders"), "working": building.working_builders(worktree).get("count"),
                        "ready_waiting": [f"{s['module']} {s.get('work_package') or ''}".strip() for s in look["waiting"]],
                        **({"no_worktree": (
                            f"the supervisor can't start {', '.join(sorted(no_worktree))}: no worktree is on its "
                            "build/<module> branch and the settings have no `Worktrees:` line, so start it yourself "
                            "with `run --worktree` in its worktree, or add a `Worktrees:` folder")}
                           if no_worktree else {}),
                        **({"waiting_for_a_slot": [f"{r.get('module')} {r.get('work_package') or ''} "
                                                   f"({helpers.ago(stamp - (r.get('waiting_since') or stamp))})".strip()
                                                   for r in building.slot_waiters(look["loops"])]}
                           if building.slot_waiters(look["loops"]) else {})},
           "planners": {"running": [r.get("task") or "a planner" for r in planners if not r.get("waiting_for")],
                        "waiting": [f"{r.get('task') or 'a planner'} waiting for {r['waiting_for']}"
                                    + (f" for {helpers.ago(stamp - r['started_at'])}" if r.get("started_at") else "")
                                    for r in planners if r.get("waiting_for")]},
           **({"quiet_window": look["quiet"]} if look.get("quiet") else {}),
           "disk": look.get("disk_reading") or machine.disk_reading(look["disk"], stamp, {}),
           "main_branch": main_branch or "no main-branch check is failing",
           "machine": machine.machine_summary(worktree, prof, look, hours=hours, check_details=check_details),
           "details": {"check_history": commandline.loop_cmd("flow", "--worktree", worktree, "--check-details"),
                       "ready": "what can start, and why the rest can't", "runs": "each live session: host, model, "
                       "turns, last activity, tokens", "report": "per module, where each work package stands",
                       "builders": "the most, the working number and the limit", "locks": "who holds and waits for "
                       "each lock", "jobs": "builders' background jobs", "main-check": "each main-branch check's "
                       "latest run and pass", "quota": "quota windows, depletion times and model usage",
                       "history": "delivery records over days, before a process change"}}
    try:
        f = delivery_flow.flow_numbers(worktree, hours, prof=prof, look=look)
        r = f["reviews"]
        out["flow"] = {k: f[k] for k in ("hours", "ready_for_review", "done", "commits", "code_commits",
                                         "build_sessions", "turns", "merges", "checks", "background_jobs",
                                         "reviews", "signs", "builders_waiting_to_merge")}
        out["flow"]["done_per_day"] = round(f["done"] * 24 / hours, 2)
        out["flow"]["review_pass_rate"] = round(r["passed"] / r["count"], 2) if r["count"] else None
        locks = sorted(f["locks"], key=lambda name: (-f["locks"][name]["queued_h"], -f["locks"][name]["busy"], name))
        out["flow"]["locks"] = {name: f["locks"][name] for name in locks[:5]}
        if len(locks) > 5:
            out["flow"]["other_locks"] = len(locks) - 5
    except (Exception, SystemExit) as e:
        out["flow"] = {"unavailable": str(e)}
    codex = prof.get("default_host") == "codex" or any(
        (r.get("host") or "") == "codex" for r in look["loops"]) or any(
        r.get("host") == "codex" and (r.get("at") or "") >= since for r in cost.ledger_rows(worktree)[-500:])
    if codex and (quota := quotas.quota_now()):
        out["quota"] = quota
    return out


def top_runs(worktree: Path) -> dict:
    """The runs, reviews and plans of the repository the lead started, by pid: not the steps a `run` or `plan`
    runs for itself."""
    loops, _ = registry.live_loops(repository.repository_of(repository.git_common_dir(worktree)), clean=False,
                                   processes=False)
    return {r["pid"]: r for r in loops if r.get("role") in ("build", "review", "plan", "steps")
            and not r.get("steps_parent")}


def ended_result(worktree: Path, run: dict) -> dict:
    """The result a run that ended wrote, found by its pid, or {}."""
    try:
        for path in (repository.loop_dir(worktree) / "results").glob("*.json"):
            line = helpers.read_json_file(path) or {}
            if line.get("pid") == run.get("pid") and line.get("result") != "RUNNING":
                return line
    except OSError:
        pass
    return {}


def ended_text(worktree: Path, run: dict) -> str:
    """What a wake says of a run that ended: what it was, the result it wrote and its pid, so the lead can tell a
    long run's ending from a command that the script refused in a second, without looking either up."""
    what = " ".join(x for x in (run.get("role"), run.get("module"), run.get("work_package")) if x)
    result = ended_result(worktree, run).get("result")
    if not result and isinstance(run.get("started_at"), (int, float)) and (booted := machine.boot_time()) and \
            run["started_at"] < booted:
        # so a lead can tell a run the restart ended from one that failed while it watched
        return f"{what} ended when the machine restarted, before it wrote a result (pid {run.get('pid')})"
    return f"{what} ended: {result or 'it wrote no result'} (pid {run.get('pid')})"


def results_since(worktree: Path, stamp: float) -> list[dict]:
    """The result files written since `stamp`, newest first, each with its result and `next` command."""
    out = []
    try:
        files = sorted((repository.loop_dir(worktree) / "results").glob("*.json"), key=lambda p: -p.stat().st_mtime)
    except OSError:
        return out
    for path in files:
        try:
            if path.stat().st_mtime < stamp:
                break
            line = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(line, dict) and line.get("result") != "RUNNING":
            one = {"result": line.get("result"),
                   **{k: line[k] for k in ("module", "work_package", "stopped_because") if line.get(k)},
                   **({"next": (line.get("next") or {}).get("command")} if isinstance(line.get("next"), dict)
                      else {})}
            # a run writes its result under several names (the module, its work package, the run), so one result
            # can sit in three files
            if one not in [{k: v for k, v in o.items() if k != "result_file"} for o in out]:
                out.append({"result_file": str(path), **one})
    return out[:10]


def watch_wake(worktree: Path, prof: dict, runs: bool = False, tick=None) -> tuple[str, dict]:
    """Reads the records until something should wake the lead, and returns the result word and its fields: a new
    warning sign, with `runs` a run that ended, or the check-in. `tick(look, fresh)` is the supervisor's: it is
    called on every pass, and what it returns, ("STOP", {...}) or a word and the lines to wake the lead with, ends
    the wait."""
    path = repository.loop_dir(worktree) / WATCH_FILE
    state = helpers.read_json_file(path) or {}
    started = time.time()
    # the check-in counts from when this watch started, which is just after the lead's last look: counted from when
    # a watch last woke the lead, a watch started after a gap (a sleeping machine, a long chat) would wake at once
    # with nothing new to say
    woke_at = started
    told = state.get("signs") or {}
    since = dict(state.get("since") or {})
    saved_runs = state.get("top_runs")
    tracked = {r["pid"]: r for r in saved_runs} if runs and saved_runs is not None else (
        top_runs(worktree) if runs else {})
    ended, ending = [], None
    look, signs, new, looked, fetched = None, {}, {}, 0.0, 0.0
    while True:
        stamp, fresh = time.time(), False
        if runs:
            now_running = top_runs(worktree)
            for pid, r in tracked.items():
                if pid in now_running:
                    continue
                if registry.paused_on_request(path.parent, r):
                    continue
                line = ended_result(worktree, r)
                if line.get("result") == "REFUSED" and line.get("reason") == "builder_limit":
                    continue  # it starts when a slot is free, which needs nothing from the lead
                ended.append(r)
            tracked = now_running
        if look is None or stamp - looked >= WATCH_SIGNS_S:
            fetch = stamp - fetched >= WATCH_FETCH_S
            fetched = stamp if fetch else fetched
            look, looked, fresh = watch_look(worktree, prof, since, fetch), stamp, True
            signs = watch_signs(look)
            if "merge_queue" in told and (since.get("merge_queue") or {}).get("empty_since") is not None:
                signs["merge_queue"] = {"seen": told["merge_queue"], "wake": False}
            for b in look.get("broken", []):
                if b.get("cause") == "load_or_flake":
                    key = f"main_check_flake {b['check']}"
                    if key in told and key not in signs:
                        signs[key] = {"seen": told[key], "wake": False}
            levels = {"low": 0, str(DISK_WARN_H): 1, "1": 2}
            if (previous := told.get("low_disk")) in levels:
                reading = look.get("disk_reading") or {}
                left = reading.get("hours_left")
                if disk := signs.get("low_disk"):
                    disk["wake"] = levels[disk["seen"]] > levels[previous]
                elif not reading.get("recoverable") or (left is not None and left < DISK_RECOVERY_H):
                    signs["low_disk"] = {"seen": previous, "wake": False}
            if look.get("tip") is None:
                # The main branch couldn't be read, so the signs that come from the plan are missing, not over.
                # Forgetting them here sent each one again when the next look could read it.
                for key, value in told.items():
                    if key.startswith(PLAN_SIGNS):
                        signs[key] = {**signs.get(key, {}), "seen": value, "wake": False}
            told, new = watch_new_signs(told, signs, stamp)
            helpers.write_atomic(path, {**state, "signs": told, "since": since})
        if tick and (ending := tick(look, fresh)):
            if ending[0] == "STOP":
                return ending
            break
        if new or ended or stamp >= woke_at + prof["check_in_s"]:
            break
        time.sleep(WATCH_POLL_S)
    woke = list(ending[1]) if ending else []
    woke += [s["text"] for s in new.values()]
    woke += [ended_text(worktree, r) for r in ended]
    if not woke:
        woke.append(f"check-in: {helpers.ago(stamp - woke_at)} since this watch started")
    summary_since = float(state.get("woke_at") or started - prof["check_in_s"])
    helpers.write_atomic(path, {"woke_at": stamp, "summary_since": summary_since,
                            "signs": {**told, **{k: s["seen"] for k, s in new.items()}}, "since": since,
                            "top_runs": [
                                {k: r[k] for k in ("pid", "role", "module", "work_package", "started_at") if k in r}
                                for r in tracked.values()] if runs else saved_runs})
    word = ending[0] if ending else "WARNING_SIGNS" if new else "RUN_ENDED" if ended else "CHECK_IN"
    # A wake says only why it came, and `flow` gives the overview. When every wake carried the whole overview, the
    # Thrum lead was compacted seven times in six hours, mostly by wakes repeating what it had read.
    return word, dict(woke_for=woke, look=commandline.loop_cmd("flow", "--worktree",
                                                               repository.main_checkout(worktree)))


def latest_result(folder: Path, stem: str) -> dict | None:
    """The newest result file of `stem`'s commands, or None."""
    module = stem.casefold()
    prefix = result_files.result_name(stem, None, "").removesuffix(".json").casefold() + "-"
    files = []
    try:
        for path in (folder / "results").glob("*.json"):
            if path.name.casefold().startswith(prefix):
                try:
                    files.append((path.stat().st_mtime, path))
                except FileNotFoundError:
                    continue
    except OSError:
        return None
    for _, path in sorted(files, reverse=True):
        line = helpers.read_json_file(path)
        if not isinstance(line, dict):
            continue
        if named := line.get("module"):
            if str(named).casefold() == module:
                return line
        elif any(path.name.casefold() == result_files.result_name(stem, line.get("work_package"), command).casefold()
                 for command in result_files.MARKED_COMMANDS):
            # Older result rows can omit the module. Require the complete filename for those rows.
            return line
    return None
