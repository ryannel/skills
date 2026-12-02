"""The merge queue: batching merge requests, testing them together and splitting a failure."""
from __future__ import annotations

import json
import os
import shlex
import sys
import time
from pathlib import Path

from orchestrate import helpers
from orchestrate import processes
from orchestrate import commandline
from orchestrate import repository
from orchestrate.plans import layout
from orchestrate import evidence
from orchestrate import locks
from orchestrate import registry
from orchestrate.merge import checkouts
from orchestrate import main_branch_checks
from orchestrate.merge import landing


# Each `merge` puts a request in a queue in the repository's loop folder and waits for its result. One waiting
# `merge` at a time runs the queue: it takes every request waiting, rebases them in the order they arrived onto a
# checkout of the main branch's tip, and verifies the group before taking more requests. One request waiting
# alone lands as before, by `land` in its own worktree. In Thrum about eleven builders merged one at a time, each
# running a test command of several minutes under the merge lock, so merges queued behind each other and the test
# command ran once per builder rather than once per landing.
# The script's own records don't queue: they land by `land` without the test command, as before.
MERGE_QUEUE = "merge-queue"
QUEUE_POLL_S = 0.5  # how often a waiting `merge` looks for its result, or for the queue to run
QUEUE_REPORT_S = 60  # how often a waiting `merge` looks at its place in the queue, printing it when it changes


def queue_position(folder: Path, rid: str) -> str:
    """Where request `rid` is: how many requests are ahead of it, and who is testing a group."""
    ahead = sum(1 for path in folder.glob("*.json")
                if path.stem < rid and not path.with_suffix(".result").exists())
    holder = next((t for t in locks.lock_tickets(folder / "locks" / "merge") if t["state"] == "hold"), None) or {}
    who = (f"; the merge lock is held by pid {holder['pid']} in {holder.get('worktree') or 'its worktree'}"
           if holder.get("pid") else "")
    return f"waiting in the merge queue with {helpers.plural(ahead, 'request')} ahead{who}"


def queue_folder(worktree: Path) -> Path:
    path = repository.loop_dir(worktree) / MERGE_QUEUE
    path.mkdir(parents=True, exist_ok=True)
    return path


def merge_setup(prof: dict) -> dict:
    """The project settings a landing depends on. Only requests with the same ones go in a batch together."""
    return {k: prof.get(k) for k in ("merge", "remote", "branch", "test_command", "test_command_lock",
                                     "setup_command", "plans")}


def merging_module(worktree: Path, prof: dict, base: str) -> str | None:
    """The module whose work this worktree merges: the build run working in it, or else the one module whose plan
    files the branch changed, or else the module its last commit's subject starts with."""
    try:
        loops, _ = registry.live_loops(repository.repository_of(repository.git_common_dir(worktree)), clean=False,
                                       processes=False)
    except Exception:
        loops = []
    for r in loops:
        if r.get("role") == "build" and r.get("module") and str(Path(r.get("worktree") or "-").resolve()) == \
                str(worktree):
            return r["module"]
    if base:
        touched = repository.git(worktree, "diff", "--name-only", base, "HEAD").stdout.split()
        found = {where[0] for f in touched if (where := layout.module_of(prof, f))}
        if len(found) == 1:
            return found.pop()
    return main_branch_checks.subject_module(worktree, prof, "HEAD")


def queue_merge(worktree: Path, prof: dict, check: bool, base: str) -> dict:
    """Puts this worktree's commits in the merge queue and waits for their result: `ok`, `detail` (the landed commit,
    or what went wrong) and, when they landed in a batch, `batch` and the files that came in. While no other `merge`
    runs the queue, this one runs it, until its own request has a result."""
    folder = queue_folder(worktree)
    rid = f"{time.time_ns():020d}-{os.getpid()}"
    branch = repository.git(worktree, "symbolic-ref", "--quiet", "--short", "HEAD").stdout.strip()
    own = int(repository.git(worktree, "rev-list", "--count", f"{base}..HEAD").stdout.strip() or 0) if base else 0
    building = next(({"module": r["module"],
                      "work_package": r["work_package"]} for r in registry.active_builds(worktree)
                     if r.get("worktree") == str(worktree) and r.get("module") and r.get("work_package")), None)
    helpers.write_atomic(folder / f"{rid}.json", {
        "id": rid, "worktree": str(worktree), "branch": branch or None, "commit": repository.head_commit(worktree),
        "base": base or None, "check": check, "pid": os.getpid(), "at": helpers.now(), "setup": merge_setup(prof),
        "module": (building or {}).get("module") or merging_module(worktree, prof, base), "own": own,
        **({"building": building} if building else {})})
    request, answer = folder / f"{rid}.json", folder / f"{rid}.result"
    said, said_s = None, 0.0
    try:
        while True:
            if (got := helpers.read_json_file(answer)) is not None:
                return got
            # A merge can wait hours behind other groups. Saying where it is, on stderr, keeps a background job's
            # log from looking like a dead job's.
            if time.time() - said_s >= QUEUE_REPORT_S:
                where = queue_position(folder, rid)
                if where != said:
                    print(f"{time.strftime('%H:%M:%S')} {where}", file=sys.stderr, flush=True)
                    said = where
                said_s = time.time()
            if not request.exists():
                return {"ok": False, "detail": "your merge request left the queue without a result, which happens "
                                               "only when someone removes it by hand; run merge again"}
            handle = locks.take_file_lock(repository.loop_dir(worktree) / f"{MERGE_QUEUE}.lock")
            if handle is None:
                time.sleep(QUEUE_POLL_S)
                continue
            try:
                run_queue(worktree, until=rid)
            finally:
                handle.close()
            if not answer.exists():
                time.sleep(QUEUE_POLL_S)
    finally:
        request.unlink(missing_ok=True)
        answer.unlink(missing_ok=True)


def waiting_requests(folder: Path) -> list[dict]:
    """The requests in the queue that have no result yet, oldest first. A request whose `merge` has died is
    removed, with any result it left: nobody is waiting for it, and its builder runs `merge` again."""
    out = []
    for path in sorted(folder.glob("*.json")):
        req = helpers.read_json_file(path)
        answer = path.with_suffix(".result")
        if req is None or not processes.pid_alive(req.get("pid")):
            path.unlink(missing_ok=True)
            answer.unlink(missing_ok=True)
            continue
        if not answer.exists():
            out.append(req)
    return out


def run_queue(worktree: Path, until: str) -> None:
    """Runs the oldest group to a verdict under the queue lock."""
    folder = queue_folder(worktree)
    if (folder / f"{until}.result").exists():
        return
    waiting = waiting_requests(folder)
    if not any(r["id"] == until for r in waiting):
        return
    setup = waiting[0]["setup"]
    batch = [r for r in waiting if r.get("setup") == setup and bool(r.get("check")) == bool(waiting[0].get("check"))]
    try:
        results = land_requests(worktree, setup, batch)
    except Exception as e:  # a result for each request beats waiters that loop on the same error
        results = {r["id"]: {"ok": False, "detail": f"the merge queue failed with {type(e).__name__}: {e}. "
                                                    "Nothing of yours landed; run merge again"} for r in batch}
    for r in batch:
        result = results.get(r["id"]) or {
            "ok": False, "detail": "the merge queue gave no result for this request; run merge again"}
        helpers.write_atomic(folder / f"{r['id']}.result", result)


def request_problem(req: dict) -> str | None:
    """Why a waiting request can't land as it was asked, or None. Its worktree must still hold the commit it asked
    with, and nothing uncommitted, because the builder waits for the result before it does anything else."""
    tree = Path(req["worktree"])
    if not tree.exists():
        return f"the worktree {tree} has gone; nothing of it landed"
    if repository.head_commit(tree) != req.get("commit"):
        return ("this worktree's commit changed while the merge waited in the queue, so nothing landed; run merge "
                "again once the worktree is as you want it merged")
    if repository.git(tree, "status", "--porcelain").stdout.strip():
        return ("this worktree gained uncommitted changes while the merge waited in the queue, so nothing landed; "
                "commit, remove or ignore them and run merge again")
    return None


def land_requests(worktree: Path, setup: dict, batch: list[dict]) -> dict[str, dict]:
    """The result for each request in `batch`, all with the same project settings. One request lands by `land`, as
    a merge always did. Several land as one batch."""
    results, ready = {}, []
    for r in batch:
        if problem := request_problem(r):
            results[r["id"]] = {"ok": False, "detail": problem}
        else:
            ready.append(r)
    if len(ready) == 1 and len(batch) == 1:
        r = ready[0]
        tree = Path(r["worktree"])
        if Path(repository.git(tree, "rev-parse", "--git-path", "rebase-merge").stdout.strip() or "-").exists() or \
                Path(repository.git(tree, "rev-parse", "--git-path", "rebase-apply").stdout.strip() or "-").exists():
            repository.git(tree, "rebase", "--abort")  # left by a runner that died mid-rebase
        landed_from = []
        verdict: dict = {}
        ok, detail = landing.land(tree, setup, check=r["check"], building=r.get("building"), landed_from=landed_from,
                                  merge_verdict=verdict)
        results[r["id"]] = {**verdict, "ok": ok, "detail": detail}
        if ok and r.get("own"):
            checkouts.note_landed(worktree, repository.git(tree, "rev-list",
                                                           f"{landed_from[0]}..{detail}").stdout.split(),
                                  r.get("module"), r.get("building"))
    elif ready:
        results.update(land_batch(worktree, setup, ready))
    return results


def land_batch(worktree: Path, prof: dict, batch: list[dict]) -> dict[str, dict]:
    """Lands several branches as one batch, under the merge lock: rebases each, in the order they arrived, onto a
    checkout of the main branch's tip, leaves out any that conflict, tests the result, and pushes it or
    fast-forwards the main branch. A repeated failure splits the batch."""
    batch_id = time.strftime("%Y%m%d-%H%M%S") + f"-{os.getpid()}"
    results: dict[str, dict] = {}
    runs: list[dict] = []
    detail = ""
    with locks.held("merge", worktree) as use:
        for _ in range(landing.LAND_TRIES):
            try:
                start = repository.tip(worktree, prof)
                tree = checkouts.verify_tree(worktree, checkouts.BATCH_TREE, start)
            except helpers.TipError as e:
                detail = str(e)
                break
            try:
                final, landed = settle_batch(tree, prof, start, batch, results, runs)
            except locks.LockWaitExpired as e:
                for r in batch:
                    if r["id"] not in results or results[r["id"]]["ok"]:
                        results[r["id"]] = landing.merge_lock_wait_result(e)
                return results
            if not landed:
                return results
            ok, detail, again = publish_batch(worktree, tree, prof, start, final)
            use["exit"] = 0 if ok else 1
            if ok:
                for r, prior, head in landed:
                    checkouts.note_landed(worktree, repository.git(tree, "rev-list", f"{prior}..{head}").stdout.split(),
                                          r.get("module"), r.get("building"))
                names = [r.get("branch") or Path(r["worktree"]).name for r, _, _ in landed]
                for place, (r, prior, head) in enumerate(landed, 1):
                    checked = results.get(r["id"], {})
                    flake = {k: checked[k] for k in ("flaky", "failed_tests") if k in checked} if checked.get("ok") else {}
                    results[r["id"]] = {
                        **flake, "ok": True, "detail": final,
                        "batch": {"id": batch_id, "landed": names, "your_place": place, "test_runs": len(runs),
                                  "note": batch_note(batch_id, place, names, len(runs), prof)},
                        **batch_upstream(tree, r, prior, head, final)}
                return results
            for r, _, _ in landed:
                results.pop(r["id"], None)
            batch = [r for r, _, _ in landed]
            if not again:
                break
    for r in batch:
        results.setdefault(r["id"], {"ok": False, "detail": f"{detail}. Nothing of yours landed; run merge again"
                                     if detail else "nothing of yours landed; run merge again"})
    return results


def batch_note(batch_id: str, place: int, names: list[str], test_runs: int, prof: dict) -> str:
    others = len(names) - 1
    tested = (f"the test command ran {helpers.plural(test_runs, 'time')} for the batch" if test_runs else
              "the test command didn't run, because no branch in the batch asked for it" if prof.get("test_command")
              else "the project has no test command")
    return (f"Your work landed in batch {batch_id}, number {place} of {len(names)} in the order the branches arrived"
            + (f", with {others} other branch{'' if others == 1 else 'es'}" if others else "") + f"; {tested}.")


def settle_batch(tree: Path, prof: dict, base: str, group: list[dict], results: dict, runs: list,
                 failed: dict | None = None, bases: dict | None = None) -> tuple[str, list[tuple[dict, str, str]]]:
    """Builds `group` on `base` in `tree` and keeps what passes the test command. Returns the new base and, for each
    request kept, (request, the commit before its own, its last commit). A request that conflicts, or that alone
    fails the test command, gets its result in `results`. `failed` is the test run already known to fail on this
    same group, which isn't run again. `bases` keeps each baseline's verdict."""
    bases = {} if bases is None else bases
    built = build_batch(tree, base, group, results, prof)
    if not built:
        return base, []
    if failed is not None and len(built) != len(group):
        failed = None  # a branch dropped out on the way, so this isn't the candidate that failed
    command = prof.get("test_command")
    if not command or not any(r["check"] for r, _, _ in built):
        return built[-1][2], built
    if base in bases and bases[base]:  # the main branch failed on its own
        for r, _, _ in built:
            results[r["id"]] = landing.main_broken_result(command, bases[base])
        return base, []
    if failed is None:
        registry.loop_note(step=f"testing a merge batch of {len(built)} branch{'' if len(built) == 1 else 'es'}")
        verdict, failed = landing.merge_candidate(tree, prof, runs, several=len(built) > 1)
        if verdict in ("pass", "flake"):
            bases[built[-1][2]] = None
        if verdict != "fail":
            result = landing.merge_candidate_result(prof, verdict, failed)
            for r, _, _ in built:
                results[r["id"]] = result
            return (built[-1][2], built) if result["ok"] else (base, [])
    if len(built) == 1:
        req = built[0][0]
        result = landing.compare_merge_base(tree, prof, base, runs, failed, bases)
        results[req["id"]] = result
        return base, []
    if base not in bases:
        # A main branch that fails on its own would otherwise be found only at the bottom of the split.
        bases[base] = landing.broken_base(tree, prof, base, runs)
        if bases[base]:
            for r, _, _ in built:
                results[r["id"]] = landing.main_broken_result(command, bases[base])
            return base, []
    group = [r for r, _, _ in built]
    half = len(group) // 2
    middle, kept_first = settle_batch(tree, prof, base, group[:half], results, runs, bases=bases)
    # When the whole first half landed, the second half on top of it is the candidate that already failed.
    try:
        after, kept_rest = settle_batch(tree, prof, middle, group[half:], results, runs,
                                        failed if len(kept_first) == half else None, bases=bases)
    except locks.LockWaitExpired as e:
        for r in group[half:]:
            if r["id"] not in results or results[r["id"]]["ok"]:
                results[r["id"]] = landing.merge_lock_wait_result(e)
        return middle, kept_first
    return after, kept_first + kept_rest


def main_broken_next(worktree: Path, prof: dict, broken: dict) -> dict:
    """`next` when the main branch fails its test command on its own: a planner for the module whose commit broke
    it, when that commit is known and changed a module's plans or evidence, or else the lead."""
    who = broken.get("culprit") or {}
    command = prof.get("test_command")
    if cause := broken.get("cause"):
        return commandline.next_cmd(None, "lead",
                                    f"{main_branch_checks.check_cause_text(cause)}. Check the test command's output "
                                    f"and restore "
                                    "its ability to test the main branch, then restart the builder")
    if who.get("modules"):
        mods = " and ".join(who["modules"])
        then = commandline.next_cmd(commandline.loop_cmd("plan", "--worktree", str(worktree),
                                                         *commandline.module_args((who["modules"][0] if len(who["modules"]) == 1 else None)), "--kind", "fix", "--task",
                                                         f"The main branch fails its test command `{command}` since "
                                                         f"commit "
                                                         f"{who['commit'][:12]} ({who['subject']}), which changed "
                                                         f"{mods}'s files, and no "
                                                         "builder can merge until it passes. Find what in that commit "
                                                         "breaks it, and fix it "
                                                         f"in {mods}'s plan. If it needs a work package, place it "
                                                         f"before the first unfinished work package."), "lead",
                                    f"the main branch fails its test command on its own since {who['commit'][:12]}, "
                                    f"which "
                                    f"changed {mods}'s files; a planner fixes it, and builders merge again once it "
                                    f"passes")
    else:
        then = unowned_fix_next(worktree, f"The main branch fails its test command `{command}` at "
                                      f"{broken['commit'][:12]} on its own", who.get("commit", ""),
                            "builders merge again once it passes")
    return tag_check_fix(then, test_command_failure_id(prof, broken), broken.get("failed_tests") or [])


def test_command_failure_id(prof: dict, broken: dict) -> str:
    culprit = (broken.get("culprit") or {}).get("commit")
    return helpers.text_hash(json.dumps([prof.get("test_command"),
                                         culprit
                                         or (broken["code_commit"] if "code_commit" in broken else broken.get("commit"))]))[:16]


def tag_check_fix(then: dict, failure: str, failed_tests: list[str]) -> dict:
    words = shlex.split(then["command"])
    task = words.index("--task") + 1
    words[task] = f"[check-failure:{failure}] {words[task]}"
    if failed_tests:
        words[task] += "\nThe check output reported these failing tests:\n" + "\n".join(
            f"- {json.dumps(test, ensure_ascii=False)}" for test in failed_tests)
    return {**then, "command": shlex.join(words)}


def main_check_fix_next(worktree: Path, name: str, culprit: dict, why: str) -> dict:
    """`next` when a main-branch check fails since a commit: a planner for the module that made it, when the bisect
    tied it to one, else a planner for the whole project, with reverting that commit as the alternative."""
    commit = culprit.get("commit", "")
    if culprit.get("modules"):
        mods = " and ".join(culprit["modules"])
        return commandline.next_cmd(commandline.loop_cmd("plan", "--worktree", str(worktree),
                                                         *commandline.module_args(culprit["modules"][0] if len(culprit["modules"]) == 1 else None),
                                                         "--kind", "fix", "--task",
                                                         f"The main-branch check {name} fails since commit "
                                                         f"{commit[:12]} "
                                                         f"({culprit.get('subject', '')}), which changed {mods}'s "
                                                         f"files. Find what in that "
                                                         f"commit breaks it. Plan a fix work package before the first "
                                                         f"unfinished work package in {mods}."), "lead",
                                                         why + "; a planner plans the fix" + revert_why(commit, name),
                                    **revert_alternative(worktree, commit))
    return unowned_fix_next(worktree, f"The main-branch check {name} fails", commit, why, name)


COMMITTED_NOTE = ("Your last turn on this was refused because you committed; leave your changes uncommitted, "
                  "since the script commits and merges a planner's files itself.")


def forged_next(worktree: Path, forged: list[str], during: str, nothing: str) -> dict:
    """`next` when commits that aren't the script's changed record files on the main branch during a turn: the
    user decides what becomes of them, and on their yes the lead reverts them."""
    return commandline.next_cmd(shlex.join(["git", "-C", str(worktree), "revert", "--no-edit", *forged]), "lead",
                                f"only the script writes record files, and these commits reached the main branch's tip "
                                f"during "
                                f"{during}. {nothing}. Show the user what they changed (`git show --stat`); on their "
                                f"yes, this "
                                "reverts them here, and you push the revert to the main branch. The script doesn't "
                                "take commits "
                                "back out itself", decides="human",
                                ask=f"While {during} ran, {helpers.plural(len(forged), 'commit')} the script didn't "
                                f"make changed record "
                        f"files on the main branch ({', '.join(forged)}). Only the script should write those. Shall "
                        "I revert them?")


def revert_alternative(worktree: Path, commit: str) -> dict:
    """`alternative` for a failure on the main branch whose first failing commit is known: reverting it."""
    return {"alternative": shlex.join(["git", "-C", str(worktree), "revert", "--no-edit", commit[:12]])} \
        if commit else {}


def revert_why(commit: str, check: str | None = None) -> str:
    """What `why` adds about the revert in `alternative`, and what follows it."""
    if not commit:
        return ""
    return (". When the fix would take long, `alternative` reverts the commit: push the revert to the main branch, "
            "tell the builder of the module that made it what was reverted (`run --message`), and run "
            "`human rereview` on any Done work package whose work it removed" +
            (f", then `main-check {check} --start` on the new tip" if check else ""))


def unowned_fix_next(worktree: Path, what: str, commit: str, why: str, check: str | None = None) -> dict:
    """`next` for a failure on the main branch that no module's merge can be tied to (a commit made by hand, or
    one the script couldn't find): a planner for the whole project finds what breaks it and plans the fix in the
    module whose code it is, and reverting the commit, when it is known, is the alternative."""
    task = (what + (f" since commit {commit[:12]}, which no module's merge made" if commit else
                    ", and the script couldn't tell which commit broke it") +
            ". Find what breaks it. Plan the fix before the first unfinished work package in the module that owns the code.")
    return commandline.next_cmd(commandline.loop_cmd("plan", "--worktree", str(worktree), "--kind", "fix", "--task",
                                                     task), "lead",
                                why + "; no module's merge made the commit that broke it, so a planner for the whole "
                                "project "
                          "finds whose code it is and plans the fix" + revert_why(commit, check),
                                **revert_alternative(worktree, commit))


def build_batch(tree: Path, base: str, group: list[dict], results: dict,
                prof: dict | None = None) -> list[tuple[dict, str, str]]:
    """Rebases each request's commits onto `base` in `tree`, one on top of the other in the order given. A request
    that conflicts is left out, with the files it conflicts in named in its result, and so is one whose commits put
    evidence in git."""
    # a rebase left by a runner that died mid-batch; nothing to abort is harmless
    repository.git(tree, "rebase", "--abort")
    repository.git(tree, "checkout", "--quiet", "--force", "--detach", base)
    repository.git(tree, "clean", "-ffdq")
    built = []
    for r in group:
        results.pop(r["id"], None)
        prior = repository.head_commit(tree)
        if prof and r.get("building") and (problem := landing.merge_order_problem(tree, prof, prior, r["building"])):
            results[r["id"]] = {"ok": False, "detail": problem}
            continue
        start = repository.git(tree, "merge-base", prior, r["commit"]).stdout.strip()
        rb = repository.git(tree, *repository.ident(tree), "rebase", "--quiet", "--onto", prior, start, r["commit"])
        if rb.returncode != 0:
            files = repository.git(tree, "diff", "--name-only", "--diff-filter=U").stdout.split()
            repository.git(tree, "rebase", "--abort")
            repository.git(tree, "checkout", "--quiet", "--force", "--detach", prior)
            repository.git(tree, "clean", "-ffdq")
            results[r["id"]] = {"ok": False, "conflicts": files, "detail": (
                (f"Your branch conflicts in {', '.join(files)} with the main branch's tip and the branches ahead of "
                 "it in the merge queue, which landed before this result was written. " if files else
                 f"Your branch couldn't be rebased onto the main branch's tip: {(rb.stdout + rb.stderr).strip()[-400:]} ")
                + "Nothing of yours landed. Fetch, rebase onto the main branch, resolve the conflicts, commit, and "
                  "run merge again")}
            continue
        if prof is not None and (committed := evidence.evidence_in_commits(tree, prof, prior)):
            repository.git(tree, "checkout", "--quiet", "--force", "--detach", prior)
            repository.git(tree, "clean", "-ffdq")
            results[r["id"]] = {"ok": False, "detail": evidence.evidence_commit_problem(committed, prof)
                                + ". Nothing of yours landed"}
            continue
        built.append((r, prior, repository.head_commit(tree)))
    return built


def publish_batch(worktree: Path, tree: Path, prof: dict, start: str, final: str) -> tuple[bool, str, bool]:
    """Pushes `final` (Merge: push) or fast-forwards the local main branch to it (Merge: local), from `start`, as
    `land` does. Returns (ok, the problem, whether trying again from a fresh tip could help)."""
    if prof["merge"] == "push":
        p = repository.git(tree, "push", "--quiet", prof["remote"], f"{final}:refs/heads/{prof['branch']}")
        if p.returncode == 0:
            repository.git(worktree, "update-ref", f"refs/remotes/{prof['remote']}/{prof['branch']}", final)
            return True, "", False
        return False, f"push rejected: {p.stderr.strip()[-300:]}", True
    old = repository.git(worktree, "rev-parse", f"refs/heads/{prof['branch']}").stdout.strip()
    if old != start:
        return False, f"{prof['branch']} moved while the batch was tested", True
    holder = checkouts.holder_of(worktree, prof["branch"])
    if holder is None:
        u = repository.git(worktree, "update-ref", f"refs/heads/{prof['branch']}", final, old)
        return (True, "", False) if u.returncode == 0 else \
            (False, f"{prof['branch']} moved: {u.stderr.strip()[-200:]}", True)
    m = repository.git(holder, "merge", "--ff-only", "--quiet", final)
    if m.returncode == 0:
        return True, "", False
    if repository.git(worktree, "rev-parse", f"refs/heads/{prof['branch']}").stdout.strip() != old:
        return False, f"{prof['branch']} moved while the batch was tested", True
    return False, (f"couldn't fast-forward {prof['branch']} in {holder}, which has it checked out: "
                   f"{(m.stdout + m.stderr).strip()[-300:]}"), False


def batch_upstream(tree: Path, req: dict, prior: str, head: str, final: str) -> dict:
    """What `upstream_changes` says for a branch that landed in a batch: the files that came in from others, both
    those on the main branch since the branch's base and those of the branches that landed after it in the batch."""
    old_base = req.get("base")
    if not old_base or prior == head:
        return {}
    paths = sorted(set(repository.git(tree, "diff", "--name-only", old_base, prior).stdout.split()) |
                   set(repository.git(tree, "diff", "--name-only", head, final).stdout.split()))
    if not paths:
        return {"upstream": "nothing came in besides your own work: the main branch hadn't moved, and the other "
                            "branches in the batch changed no files"}
    shown = paths[:60]
    return {"upstream": f"{len(paths)} changed files came in with this merge, from the main branch since "
                        f"{old_base[:12]} and from the other branches in the batch; the script runs "
                        "every check on the merged tip after your turn, so take again only the captures for "
                        "inspected items that these could change",
            "upstream_files": shown + ([f"... and {len(paths) - len(shown)} more"] if len(paths) > len(shown) else [])}
