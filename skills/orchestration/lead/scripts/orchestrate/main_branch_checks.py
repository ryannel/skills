"""Main-branch checks: running them on landed commits and finding the commit that broke one."""
from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

from orchestrate import config
from orchestrate import helpers
from orchestrate import runtime
from orchestrate import processes
from orchestrate import repository
from orchestrate.plans import layout
from orchestrate import evidence
from orchestrate import settings
from orchestrate import locks
from orchestrate import lock_rules
from orchestrate import worktrees
from orchestrate import quiet_window
from orchestrate import prompts
from orchestrate import building
from orchestrate.results import result_files
from orchestrate.merge import checkouts
from orchestrate import item_checks


def subject_module(worktree: Path, prof: dict, commit: str) -> str | None:
    """The known module a commit's subject starts with, as in `ENGINE WP3: ...` or `ENGINE fix round:`."""
    subject = repository.git(worktree, "log", "-1", "--format=%s", commit).stdout.strip()
    word = re.match(r"[\[(]?([A-Za-z0-9_.-]+)", subject)
    if not word:
        return None
    known = {m.upper(): m for m in layout.modules_at(worktree, prof, commit)}
    return known.get(word.group(1).rstrip(":.").upper())


def changes_code(prof: dict, files: list[str]) -> bool:
    """Whether a commit's files can change what a check runs: any file outside the plans folder other than the
    settings file, since the script reads the settings from the main branch's tip, not from the commit it tests."""
    plans = (prof.get("plans") or settings.PROFILE_FIELDS["plans"]).rstrip("/") + "/"
    return any(not f.startswith(plans) and f != config.PROFILE_FILE for f in files)


MAIN_CHECK_POLL_S = 5.0  # how often a runner waiting out `every` looks again
# A check's command exits 75 (EX_TEMPFAIL) when it couldn't judge the commit at all: a capture that dropped frames on a
# busy machine, say, which says nothing about the code. Counted as a failure, such a run would fail the main branch and
# start a bisect that names whichever commit happened to run under load. So the script tries it again, up to three
# attempts, and a run it still can't judge is kept as `unjudged`: it covers nothing, fails nothing, and the check runs
# again once `every` has passed.
MAIN_CHECK_UNJUDGED_EXIT = 75
MAIN_CHECK_TRIES = 3
FLAKE_WINDOW = 10  # how many earlier tip runs a flaky test is looked for in

# The check's own subprocesses find the script here, so an item can write `python3 "$ORCHESTRATE_SCRIPT" main-check
# <name>` without naming the folder this copy is installed in, which changes with each version.
os.environ["ORCHESTRATE_SCRIPT"] = str(config.LOOP)


def main_check_dir(worktree: Path, name: str) -> Path:
    path = repository.loop_dir(worktree) / config.MAIN_CHECKS_DIR / name
    if not runtime.SERVING_READ_ONLY.is_set():
        (path / "runs").mkdir(parents=True, exist_ok=True)
    return path


HOLD_FILE = "hold.json"  # in a check's folder while the lead holds its scheduled runs: {why, at}


def main_check_hold(folder: Path) -> dict | None:
    """The lead's hold on a check's scheduled runs, or None. `--start` still runs a held check."""
    return helpers.read_json_file(folder / HOLD_FILE)


def main_check_runs(folder: Path, limit: int | None = None, unjudged: bool = False) -> list[dict]:
    """The check's finished runs, oldest first: a run on the tip (`kind` tip) and each commit a bisect tried (`kind`
    bisect), each with its `commit`, `result` (pass or fail, after its retry), `attempts` and times. With `unjudged`,
    the runs the check couldn't judge too, which space out its runs but answer nothing."""
    rows = []
    for path in (folder / "runs").glob("*.json"):
        try:
            row = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(row, dict) and row.get("commit") and row.get("result") in ("pass", "fail", *(("unjudged",) if unjudged else ())):
            rows.append({**row, "file": str(path)})
    rows.sort(key=lambda r: r.get("finished_s") or 0)
    return rows[-limit:] if limit else rows


def main_check_cover(worktree: Path, rows: list[dict], commit: str) -> tuple[str | None, dict | None]:
    """("pass", run) for the newest pass on a main-branch commit that contains `commit`; else ("fail", run) for the
    newest failure that does, a run on the tip before a bisect's, since the tip's run holds the bisect's answer; else
    (None, None). A pass anywhere after the commit covers it, a bisect's too."""
    fails = []
    for row in reversed(rows):
        if row["commit"] != commit and not repository.is_ancestor(worktree, commit, row["commit"]):
            continue
        if row["result"] == "pass":
            return "pass", row
        fails.append(row)
    fail = next((r for r in fails if r.get("kind") == "tip"), fails[0] if fails else None)
    return ("fail", fail) if fail else (None, None)


def main_check_due(spec: dict, rows: list[dict], flight: dict | None, ref: str | None) -> bool:
    """Whether the check should run now on its own. Nothing is in flight, and `every` has passed since the last
    run started. The last run either tested an older tip or could not judge the current one."""
    tips = [r for r in rows if r.get("kind") == "tip" and r.get("command") == spec["command"]]
    if flight or not ref:
        return False
    if not tips:
        return True
    last = max(tips, key=lambda r: r.get("started_s") or 0)
    return (last["commit"] != ref or last["result"] == "unjudged" or last.get("cause") == "checkout"
            or last.get("bisect") == "deferred") and time.time() >= (last.get("started_s") or 0) + spec["every_s"]


def bisect_doubt(attempts: list[dict], deferred_before: bool = False) -> str | None:
    """Why a failure that held isn't worth a bisect yet, or None when it is. A bisect repeats the check on many
    commits, so a failure where every attempt timed out, which says as much about a busy machine as about the commit,
    is judged once more first. A second run that times out too is bisected, because a commit that makes a test hang
    is a regression like any other."""
    failing = [a for a in attempts if a.get("exit") and a.get("cause") in (None, "timeout")]
    if not deferred_before and failing and all(timed_out(a) for a in failing):
        return ("every failing attempt timed out, or failed only tests that timed out, which says as much about the "
                "machine as about the commit")
    return None


def timed_out(attempt: dict) -> bool:
    """The command timed out, or the only tests it reports failing are ones its runner stopped for time, such as
    nextest's TIMEOUT."""
    if attempt.get("cause") == "timeout":
        return True
    labels = item_checks.failed_test_labels(attempt)
    return bool(labels) and all(re.match(r"(?:TIMEOUT|TIMED ?OUT)\b", label, re.I) for label in labels)


def builders_waiting_for(worktree: Path, spec: dict) -> bool:
    """Whether someone is queued for a lock the check takes, such as builders waiting for the GPU."""
    queues = repository.loop_dir(worktree) / "locks"
    return any(t.get("state") == "wait" for lock in spec.get("locks") or []
               for t in locks.lock_tickets(queues / lock.removesuffix(lock_rules.ALONE)))


def main_check_spawn(worktree: Path, name: str, force: bool = False) -> subprocess.Popen:
    """Starts a runner for the check in a process session of its own, so it outlives the request that started it,
    even one the script stops at its check timeout. Its own output goes to runner.log beside its runs."""
    folder = main_check_dir(worktree, name)
    with open(folder / "runner.log", "a") as log:
        return subprocess.Popen([sys.executable, str(config.LOOP), "main-check", name, "--worktree", str(worktree),
                                 "--runner",
                                 *(["--force"] if force else [])], cwd=str(worktree), stdin=subprocess.DEVNULL,
                                stdout=log, stderr=log, start_new_session=True)


def main_check_tree(worktree: Path, name: str, ref: str) -> Path:
    path = repository.loop_dir(worktree) / config.MAIN_CHECKS_DIR / name / "checkout"
    path.parent.mkdir(parents=True, exist_ok=True)
    guard = locks.take_file_lock(path.parent / ".checkout.attempt")
    if guard is None:
        raise helpers.TipError("a surviving check owns the main-check checkout")
    with guard:
        return main_check_prepare_tree(worktree, name, ref)


def main_check_prepare_tree(worktree: Path, name: str, ref: str) -> Path:
    """The check's own clean checkout at `ref`, held under its run lock."""
    path = repository.loop_dir(worktree) / config.MAIN_CHECKS_DIR / name / "checkout"
    if (path / ".git").exists():
        if repository.git(path, "checkout", "--quiet", "--force", "--detach", ref).returncode == 0:
            repository.git(path, "clean", "-ffdq")
            evidence.link_evidence(path)
            return path
        shutil.rmtree(path, ignore_errors=True)
    repository.git(worktree, "worktree", "prune")
    r = repository.git(worktree, "worktree", "add", "--quiet", "--force", "--detach", str(path), ref)
    if r.returncode != 0:
        raise helpers.TipError(f"couldn't make a clean checkout at {path}: {r.stderr.strip()[-300:]}")
    evidence.link_evidence(path)
    return path


def main_check_attempt(tree: Path, commit: str, spec: dict, folder: Path) -> dict:
    """One run of the check's command at `commit` in its checkout, holding its locks, with the whole output saved."""
    from contextlib import ExitStack
    guard = locks.take_file_lock(tree.parent / f".{tree.name}.attempt")
    if guard is None:
        return {"exit": MAIN_CHECK_UNJUDGED_EXIT, "cause": "checkout", "seconds": 0,
                "tail": "a surviving check still owns this checkout"}
    with guard:
        checked = repository.git(tree, "checkout", "--quiet", "--force", "--detach", commit)
        cleaned = repository.git(tree, "clean", "-ffdq") if checked.returncode == 0 else checked
    started = time.time()
    cause = None
    metrics: dict = {}
    if cleaned.returncode:
        code, out, err = MAIN_CHECK_UNJUDGED_EXIT, cleaned.stdout, cleaned.stderr
        cause = "checkout"
    elif setup := item_checks.run_setup(tree, {"setup_command": spec.get("setup"),
                                               "build_output": spec.get("build_output")}):
        # A failed setup says nothing about the commit, so the attempt is one that couldn't judge it, and is tried
        # again rather than counted as a failure and bisected.
        code, out, err = MAIN_CHECK_UNJUDGED_EXIT, setup["out"], setup["err"] + "\n" + setup["problem"]
        cause = "checkout"
    else:
        with ExitStack() as stack:
            uses = [stack.enter_context(locks.held(lock, tree)) for lock in spec["locks"]]
            code, out, err = processes.run_proc(spec["command"], tree, spec["timeout_s"], shell=True,
                                                env={**(worktrees.build_output_env(tree, spec, "main-check-" + folder.name) or os.environ),
                                                     **checkouts.verification_tree_env(tree)},
                                                admission_wait_s=spec["timeout_s"], admission_metrics=metrics)
            for use in uses:
                use["exit"] = code
    stem = folder / "logs" / f"{time.strftime('%Y%m%d-%H%M%S')}-{commit[:12]}-{os.getpid()}-{int(started * 1000) % 1000:03d}"
    saved = {}
    try:
        stem.parent.mkdir(parents=True, exist_ok=True)
        for field, text in (("stdout", out), ("stderr", err)):
            path = stem.with_suffix(f".{field}")
            path.write_text(text)
            saved[field] = str(path)
    except OSError:
        pass
    cause = cause or check_infrastructure(code, out + "\n" + err)
    return {"exit": code, "seconds": round(time.time() - started, 1), "at": helpers.now(), "load": machine_load(), **metrics,
            **saved,
            **({"cause": cause} if cause else {}),
            **({"timed_out": True} if code == 124 else {}),
            "tail": prompts.stream_end(err or out, 8),
            **({"diagnostics": item_checks.check_failure_diagnostics(out + "\n" + err)} if code else {})}


def machine_load() -> float | None:
    """The one-minute load average, recorded with each attempt, since a failure under load says little about the
    commit."""
    try:
        return round(os.getloadavg()[0], 1)
    except OSError:
        return None


def main_check_try(tree: Path, commit: str, spec: dict, folder: Path, current: dict) -> list[dict]:
    """Retry until the command passes, fails twice, or runs out of attempts."""
    attempts = [main_check_attempt(tree, commit, spec, folder)]
    while not runtime.STOP.is_set() and attempts[-1].get("cause") != "stopped" and len(attempts) < MAIN_CHECK_TRIES \
            and main_check_verdict(attempts)[0] == "unjudged":
        helpers.write_atomic(folder / "current.json", {**current, "state": "retrying", "pid": os.getpid()})
        attempts.append(main_check_attempt(tree, commit, spec, folder))
    return attempts


def check_infrastructure(code: int, output: str) -> str | None:
    if code == 0:
        return None
    if code == 130:
        return "stopped"
    if code == 124:
        return "timeout"
    if re.search(r"no space left on device|disk quota exceeded", output, re.I):
        return "checkout"
    if code == MAIN_CHECK_UNJUDGED_EXIT:
        return "load"
    return None


def check_cause_text(cause: str) -> str:
    return {"checkout": "the check's checkout, setup or disk prevented a verdict",
            "load": "the command reported a temporary failure",
            "load_or_flake": "the check was flaky",
            "timeout": "the command timed out",
            "stopped": "the run was stopped before the command could finish",
            "unconfirmed": "no first failing code commit has been confirmed",
            "regression": "the bisect points at a first failing code commit, which is evidence and not a verdict"}.get(cause, cause)


def main_check_verdict(attempts: list[dict]) -> tuple[str, str | None]:
    """A pass settles the check. Two command failures, including timeouts, justify a failure."""
    failures = 0
    for attempt in attempts:
        if attempt["exit"] == 0:
            return "pass", "load_or_flake" if failures else None
        if attempt.get("cause") in (None, "timeout"):
            failures += 1
    if failures >= 2:
        return "fail", None
    if sum(a.get("cause") == "checkout" and a["exit"] != MAIN_CHECK_UNJUDGED_EXIT for a in attempts) >= 2:
        return "fail", "checkout"
    return "unjudged", "unconfirmed"


def main_check_row(worktree: Path, name: str, kind: str, commit: str, spec: dict, attempts: list[dict],
                   started: float) -> dict:
    result, cause = main_check_verdict(attempts)
    if cause == "unconfirmed":
        cause = next((a["cause"] for a in reversed(attempts) if a.get("cause")), cause)
    tests = item_checks.failed_tests(attempts)
    return {"check": name, "kind": kind, "commit": commit,
            "subject": repository.git(worktree, "log", "-1", "--format=%s", commit).stdout.strip(), "result": result,
            "flaky": cause == "load_or_flake", "command": spec["command"], "attempts": attempts,
            **({"failed_tests": tests} if tests or cause == "load_or_flake" else {}),
            **({"cause": cause} if cause else {}),
            "started": datetime.fromtimestamp(started, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "started_s": round(started, 1), "finished": helpers.now(), "finished_s": round(time.time(), 3),
            "version": config.VERSION}


def commit_files(worktree: Path, commit: str) -> list[str]:
    return [f for f in repository.git(worktree, "diff", "--name-only", f"{commit}^", commit).stdout.splitlines() if f]


def same_failure(row: dict, failing: set[str]) -> bool:
    """Whether a run that passed on retry failed the way the failing run did: on one of its tests, or on any
    failure when neither run named its tests. A bisect counts such a commit as failing, because an intermittent
    failure passes on retry about as often on the commit that caused it as on any after it."""
    if not row.get("flaky"):
        return False
    names = {item_checks.failure_test_name(t) for t in row.get("failed_tests") or []}
    return bool(names & failing) if names and failing else not names and not failing


def commit_modules(worktree: Path, prof: dict, commit: str) -> tuple[list[str], list[str]]:
    """(modules, files) for a commit: the files it changed, and whose it is. A commit that changed files in modules'
    plan folders is theirs. One that changed none, such as a builder's code commit, is the module whose merge landed
    it, as the merge queue noted, or else the module its subject starts with, as in `ENGINE WP3: ...`, because
    builders name their commits that way. Evidence is never committed, so it
    shows nothing here."""
    files = commit_files(worktree, commit)
    modules = {where[0] for f in files if (where := layout.module_of(prof, f))}
    if not modules:
        full = repository.git(worktree, "rev-parse", "--verify", "--quiet", commit).stdout.strip()
        landed = (helpers.read_json_file(repository.loop_dir(worktree) / checkouts.LANDED_FILE) or {}).get(full)
        if isinstance(landed, dict):
            landed = landed.get("module")
        if landed or (landed := subject_module(worktree, prof, commit)):
            modules = {landed}
    return sorted(modules), files


def main_check_bisect(tree: Path, prof: dict, name: str, spec: dict, folder: Path, good: str, bad: str,
                      failing: list[str] | None = None) -> dict:
    """The first failing commit between `good` (a pass) and `bad` (a failure that held), by halving the main branch's
    commits between them. Commits that change code are halved first, since the code is what most checks judge. A
    project's checks can read the plan files too, so when the commits just before the failing code commit change only
    the plans folder or the settings, the last of them is tried: if it fails as well, those commits are halved, and
    the culprit is one of them. `failing` names the tests that failed at `bad`; a commit that fails one of them and
    then passes on retry counts as failing. Each commit tried is kept as a run of its own, so a pass found here
    covers the commits before the culprit."""
    every = repository.git(tree, "rev-list", "--first-parent", "--reverse", f"{good}..{bad}").stdout.split()
    if not every or every[-1] != bad:
        return {"bisect": "none", "bisect_why": f"{bad[:12]} isn't on the main branch after {good[:12]}"}
    commits = [c for c in every[:-1] if changes_code(prof, commit_files(tree, c))] + [bad]
    failing = {item_checks.failure_test_name(t) for t in failing or []}
    tried = 0
    elsewhere = []  # commits that failed only in ways the tip doesn't
    # The pass at `good` may be from before something outside the commits changed, such as the machine, an installed
    # tool or this script's own version, which a project's tests may use. Without testing it again, that change
    # would be blamed on the first code commit in the range.
    started = time.time()
    current = {"state": "bisecting", "commit": good, "good": good, "bad": bad, "started": helpers.now(),
               "started_s": round(started, 1)}
    helpers.write_atomic(folder / "current.json", {**current, "pid": os.getpid()})
    row = main_check_row(tree, name, "bisect", good, spec, main_check_try(tree, good, spec, folder, current), started)
    helpers.write_atomic(folder / "runs" / f"{int(started * 1000)}-{good[:12]}.json", row)
    tried += 1
    if row["result"] == "unjudged" or row.get("cause") == "checkout":
        return {"bisect": "stopped", "bisect_runs": tried, "bisect_why": (
            f"the check couldn't judge the last passing commit, {good[:12]}, again, so the first failing commit "
            "isn't known")}
    if row["result"] != "pass":
        return {"bisect": "no_culprit", "bisect_runs": tried, "bisect_why": (
            f"the last passing commit, {good[:12]}, fails now too, so the cause is outside the main branch's commits: "
            "the machine, an installed tool, or orchestrate's own version if the project's tests use it")}
    if same_failure(row, failing):
        return {"bisect": "no_culprit", "bisect_runs": tried, "bisect_why": (
            f"the last passing commit, {good[:12]}, failed the same way before passing on retry, so the failure is "
            "intermittent and older than these commits")}

    def fails(commit: str, good_now: str, bad_now: str) -> tuple[bool, dict | None]:
        """Tries one commit and keeps its run: whether it fails, or a result that stops the bisect."""
        nonlocal tried
        if runtime.STOP.is_set():
            return False, {"bisect": "stopped", "bisect_runs": tried, "bisect_why": "the runner was stopped"}
        began = time.time()
        now = {"state": "bisecting", "commit": commit, "good": good_now, "bad": bad_now, "started": helpers.now(),
               "started_s": round(began, 1)}
        helpers.write_atomic(folder / "current.json", {**now, "pid": os.getpid()})
        judged = main_check_row(tree, name, "bisect", commit, spec, main_check_try(tree, commit, spec, folder, now),
                                began)
        helpers.write_atomic(folder / "runs" / f"{int(began * 1000)}-{commit[:12]}.json", judged)
        tried += 1
        if judged["result"] == "unjudged" or judged.get("cause") == "checkout":
            return False, {"bisect": "stopped", "bisect_runs": tried, "bisect_why": (
                f"the check couldn't judge {commit[:12]} in {len(judged['attempts'])} attempts, "
                "so the first failing commit isn't known")}
        if judged["result"] == "pass":
            return same_failure(judged, failing), None
        # Two faults can follow one another: one fixed, then another before any run passed. A commit that failed on
        # none of the tip's failures failed for the first, so the bisect looks past it for the one the tip has.
        names = {item_checks.failure_test_name(t) for t in judged.get("failed_tests") or []}
        if failing and names and not names & failing:
            compiled = lambda name: not name.startswith("COMPILE ")
            if any(map(compiled, failing)) and not all(map(compiled, names)):
                return False, {"bisect": "stopped", "bisect_runs": tried, "bisect_why": (
                    f"{commit[:12]} didn't compile, so whether it fails the tip's tests isn't known, and neither is the "
                    "first failing commit")}
            elsewhere.append(commit)
            return False, None
        return True, None

    def halve(cands: list[str], before: str) -> tuple[str, dict | None]:
        """The first failing commit in `cands`, where the last is known to fail and `before`, the commit before the
        first, to pass; or a result that stops the bisect."""
        lo, hi = -1, len(cands) - 1
        while hi - lo > 1:
            mid = (lo + hi) // 2
            failed, stop = fails(cands[mid], cands[lo] if lo >= 0 else before, cands[hi])
            if stop:
                return cands[hi], stop
            lo, hi = (lo, mid) if failed else (mid, hi)
        return cands[hi], None

    culprit, stop = halve(commits, good)
    if stop:
        return stop
    at = commits.index(culprit)
    passed = commits[at - 1] if at else good
    between = every[every.index(passed) + 1 if passed in every else 0:every.index(culprit)]
    if between:
        # The last of them is tried first: when it passes, as it usually does, the code commit is the culprit.
        failed, stop = fails(between[-1], passed, culprit)
        if not stop and failed:
            culprit, stop = halve(between, passed)
        if stop:
            return stop
    modules, files = commit_modules(tree, prof, culprit)

    return {"bisect": "done", "bisect_runs": tried, **({"bisect_why": (
        f"{', '.join(c[:12] for c in elsewhere)} failed, but not on the tip's failures, so an earlier failure, fixed "
        "since, isn't counted")} if elsewhere else {}), "culprit": {
        "commit": culprit, "subject": repository.git(tree, "log", "-1", "--format=%s", culprit).stdout.strip(),
        "modules": modules, "files": files[:20],
        **({} if modules else {"modules_why": "the commit changed no file in a module's plans folder, "
                                              "so its files are the guide"})}}


def main_check_runner(worktree: Path, prof: dict, name: str, spec: dict, force: bool = False) -> dict:
    """One flight of the check: wait out `every` since the last run on the tip started, run on the main branch's tip
    (unless it already has a run, or `force`), retry a failure once, and bisect a failure that holds. Returns at once,
    doing nothing, when another runner holds the check's lock."""
    spec = {**spec, "setup": prof.get("setup_command") or "", "build_output": prof.get("build_output")}
    folder = main_check_dir(worktree, name)
    handle = open(folder / "run.lock", "a+")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return {"result": "ALREADY_RUNNING", "check": name}
    checkout = folder / "checkout"
    used_checkout = False
    try:
        handle.seek(0)
        handle.truncate()
        handle.write(str(os.getpid()))
        handle.flush()
        rows = [r for r in main_check_runs(folder, unjudged=True) if r.get("command") == spec["command"]]
        tips = [r for r in rows if r.get("kind") == "tip"]
        last = max((r.get("started_s") or 0 for r in tips), default=0.0)
        start_at = 0.0 if force or not tips else last + spec["every_s"]
        while not runtime.STOP.is_set() and time.time() < start_at:
            helpers.write_atomic(folder / "current.json", {"state": "scheduled", "pid": os.getpid(),
                                                           "start_at_s": start_at,
                                                           "start_at": helpers.iso(start_at)})
            time.sleep(min(MAIN_CHECK_POLL_S, max(0.0, start_at - time.time())))
        gap_at = last + (spec.get("gap_s") or 0) if tips else 0.0
        while not runtime.STOP.is_set() and time.time() < gap_at:  # a run started by hand also keeps the gap
            helpers.write_atomic(folder / "current.json", {"state": "scheduled", "pid": os.getpid(),
                                                           "start_at_s": gap_at,
                                                           "start_at": helpers.iso(gap_at)})
            time.sleep(min(MAIN_CHECK_POLL_S, max(0.0, gap_at - time.time())))
        def mark_flight(state):
            helpers.write_atomic(folder / "current.json", {"state": state, "pid": os.getpid()})

        mark_flight("waiting_for_quiet")
        building.quiet_wait(worktree, on_ready=lambda: mark_flight("running"))
        if runtime.STOP.is_set():
            return {"result": "NOTHING", "check": name, "why": "stopped while waiting for a quiet window"}
        ref = repository.tip(worktree, prof)
        passes = {r["commit"] for r in rows if main_check_passed(r)}
        if not force and tips:
            latest = max(tips, key=lambda r: r.get("started_s") or 0)
            if latest["commit"] == ref and latest["result"] != "unjudged" and latest.get("cause") != "checkout":
                return {"result": "NOTHING", "check": name, "commit": ref, "why": "the tip already has a run"}
        used_checkout = True
        started = time.time()
        current = {"state": "running", "commit": ref, "started": helpers.now(), "started_s": round(started, 1)}
        helpers.write_atomic(folder / "current.json", {**current, "pid": os.getpid()})
        # A pre-upgrade checkout may have grown for days. Drop it before running even the first attempt.
        try:
            if checkout.exists() and not checkouts.remove_detached_checkout(worktree, checkout):
                raise helpers.TipError(f"couldn't replace the check's old checkout at {checkout}")
            tree = main_check_tree(worktree, name, ref)
        except (helpers.TipError, OSError) as exc:
            attempts = [{"exit": MAIN_CHECK_UNJUDGED_EXIT, "cause": "checkout", "tail": str(exc)}]
        else:
            attempts = main_check_try(tree, ref, spec, folder, current)
        row = main_check_row(worktree, name, "tip", ref, spec, attempts, started)
        last_pass = next((r for r in reversed(rows) if r["commit"] in passes and r["commit"] != ref
                          and repository.is_ancestor(worktree, r["commit"], ref)), None)
        code_failed = row["result"] == "fail" and row.get("cause") != "checkout"
        if code_failed and (doubt := bisect_doubt(attempts, any(
                r["commit"] == ref and r.get("bisect") == "deferred" for r in tips))):
            row.update(bisect="deferred", bisect_why=f"{doubt}; the next run judges the tip again")
            code_failed = False
        if code_failed:
            row.update(last_pass=last_pass["commit"] if last_pass else None,
                       bisect="running" if last_pass else "none",
                       **({} if last_pass else {"bisect_why": "no earlier pass on the main branch to bisect from"}))
        path = folder / "runs" / f"{int(started * 1000)}-{ref[:12]}.json"
        helpers.write_atomic(path, row)  # requests waiting on this run read it now; the bisect follows
        if code_failed and last_pass and not runtime.STOP.is_set():
            row.update(main_check_bisect(tree, prof, name, spec, folder, last_pass["commit"], ref,
                                         row.get("failed_tests")))
            helpers.write_atomic(path, row)
        return {k: row[k] for k in ("check", "commit", "result", "flaky", "cause", "culprit", "failed_tests")
                if k in row}
    finally:
        try:
            if used_checkout:
                checkouts.remove_detached_checkout(worktree, checkout)
        except OSError:
            pass
        try:
            (folder / "current.json").unlink(missing_ok=True)
        except OSError:
            pass
        handle.close()


def main_check_passed(row: dict) -> bool:
    return row["result"] == "pass" or any(a.get("exit") == 0 for a in row.get("attempts", []))


@lru_cache(maxsize=32)
def saved_check_diagnostics(stdout: str | None, stderr: str | None) -> str | None:
    """Attempt logs are immutable, so the supervisor needs to read each old log only once."""
    streams = []
    for path in (stdout, stderr):
        if path:
            try:
                streams.append(Path(path).read_text(errors="replace"))
            except OSError:
                pass
    return item_checks.check_failure_diagnostics("\n".join(streams)) if streams else None


def main_check_view(row: dict | None) -> dict | None:
    """A run as a result shows it: no saved output, which the run's file holds."""
    if not row:
        return None
    keep = ("kind", "commit", "subject", "result", "flaky", "started", "finished", "last_pass", "bisect", "bisect_why",
            "culprit", "file", "version", "cause", "failed_tests")
    out = {k: row[k] for k in keep if row.get(k) not in (None, "")}
    out["attempts"] = len(row.get("attempts") or [])
    out["minutes"] = round(sum(a.get("seconds") or 0 for a in row.get("attempts") or []) / 60, 1)
    return out


def main_check_list(worktree: Path, prof: dict, *, failure_details: bool = False) -> list[dict]:
    """Each declared check with its settings, its latest run on the tip, its latest pass, its run in flight, and
    whether it is due to run on its own."""
    try:
        ref = repository.tip(worktree, prof, fetch=False)
    except helpers.TipError:
        ref = None
    out = []
    for name, spec in (prof.get("main_checks") or {}).items():
        folder = main_check_dir(worktree, name)
        rows = [r for r in main_check_runs(folder, unjudged=True) if r.get("command") == spec["command"]]
        tips = [r for r in rows if r.get("kind") == "tip"]
        flight = building.main_check_flight(folder)
        last_pass = next((r for r in reversed(rows) if r["result"] == "pass"), None)
        behind = int(repository.git(worktree, "rev-list", "--count",
                                    f"{tips[-1]['commit']}..{ref}").stdout.strip() or 0) \
            if tips and ref else None
        latest = main_check_view(tips[-1] if tips else None)
        if latest:
            latest["on_current_tip"] = latest["commit"] == ref if ref else None
            if "cause" not in latest and latest["result"] != "pass":
                attempts = tips[-1].get("attempts") or []
                causes = [a.get("cause") or check_infrastructure(a.get("exit"), a.get("tail", "")) for a in attempts]
                latest["cause"] = ("regression" if latest.get("culprit") else "unconfirmed") \
                    if latest["result"] == "fail" else next((cause for cause in causes if cause), "unconfirmed")
        extra = {}
        if failure_details and latest and latest.get("flaky") and len(tips) > 1:
            # a test that flakes again within the last few runs, with clean runs between, is as likely a regression
            names = {item_checks.failure_test_name(test) for previous in tips[-1 - FLAKE_WINDOW:-1]
                     if previous.get("flaky") for test in previous.get("failed_tests") or []}
            extra["repeated_flakes"] = sorted({item_checks.failure_test_name(test)
                                               for test in latest.get("failed_tests") or []} & names)
        if failure_details and latest and latest["result"] == "fail":
            extra["last_tip_pass"] = next((r for r in reversed(tips) if r["result"] == "pass"), None)
        out.append({"name": name, **spec, **extra, "latest": latest,
                    "last_pass": main_check_view(last_pass), "in_flight": flight,
                    "commits_since_latest": behind, "due": main_check_due(spec, tips, flight, ref),
                    **({"held": hold} if (hold := main_check_hold(folder)) else {})})
    return out


def main_check_report_lines(worktree: Path) -> list[str]:
    """One line per main-branch check for the report's `## Flow` part: its latest run on the tip, the first failing
    commit while it fails, and what is under way."""
    try:
        checks = main_check_list(worktree, settings.profile(worktree))
    except (SystemExit, OSError):
        return []
    lines = []
    for c in checks:
        latest, flight = c["latest"], c["in_flight"]
        if not latest:
            text = "no run yet"
        else:
            said = {"pass": "passed on", "fail": "failed on"}.get(latest["result"], "couldn't judge")
            text = (f"{said} {latest['commit'][:12]} "
                    f"({helpers.hours_since(latest.get('finished')):.1f} h ago, {latest['minutes']} min" +
                    (", flaky" if latest.get("flaky") else "") + ")")
            if latest["result"] == "fail" and (culprit := latest.get("culprit")):
                text += (f"; first failing commit {culprit['commit'][:12]} ({culprit['subject']})" +
                         (f", module {', '.join(culprit['modules'])}" if culprit.get("modules") else ""))
            if c["commits_since_latest"]:
                text += f"; {helpers.plural(c['commits_since_latest'], 'commit')} on the main branch since"
        if flight:
            text += f"; {flight.get('state', 'running')}" + (f" on {flight['commit'][:12]}" if flight.get("commit") else "")
        elif c.get("held"):
            text += f"; held: {c['held'].get('why')}"
        elif c["due"]:
            text += "; due to run"
        lines.append(f"- main-branch check `{c['name']}`: {text}")
    return lines


def own_status(result: str, code: int, **fields) -> None:
    """The result line of a command that keeps its own exit status (`adopt`, `migrate`, `human`, `main-check`):
    one JSON line as `emit` prints it, but exiting `code`, so a shell or a check can test the status."""
    fields = result_files.fit_nexts(fields)
    warnings = list(runtime.WARNINGS)
    print(json.dumps({"result": result, **fields, **({"warnings": warnings} if warnings else {}),
                      "version": config.VERSION}))
    sys.exit(code)


def main_check_out(result: str, code: int, **fields) -> None:
    """Prints the result line of `main-check`, with any reason on stderr, and exits with `code`."""
    if fields.get("why"):
        print(fields["why"], file=sys.stderr)
    own_status(result, code, **fields)


def start_due_checks(worktree: Path, prof: dict, ref: str, names: list[str] | None = None,
                     force: bool = False) -> tuple[list[str], list[dict]]:
    """Starts each main-branch check (of `names`, or all) whose interval has passed and whose main branch has moved,
    or each one not already running when `force`. Returns (the checks started, the runs already in flight). `watch`
    calls it each time it fetches, so the checks run while the lead waits."""
    checks = prof.get("main_checks") or {}
    started, running = [], []
    if quiet_window.quiet_claim(worktree) and not force:
        return started, running
    for name in names or list(checks):
        folder = main_check_dir(worktree, name)
        flight = building.main_check_flight(folder)
        if flight:
            running.append({"check": name, **flight})
            continue
        if not force and main_check_hold(folder):
            continue
        rows = main_check_runs(folder, unjudged=True)
        if not force and builders_waiting_for(worktree, checks[name]):
            # Work queued for the same lock goes first, for up to one more interval, so the check can't starve.
            starts = [r.get("started_s") or 0 for r in rows if r.get("kind") == "tip"]
            if starts and time.time() < max(starts) + 2 * checks[name]["every_s"]:
                continue
        if force or main_check_due(checks[name], rows, None, ref):
            main_check_spawn(worktree, name, force=force)
            started.append(name)
    return started, running
