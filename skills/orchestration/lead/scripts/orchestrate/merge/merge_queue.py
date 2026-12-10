"""The merge queue: batching merge requests, testing them together and splitting a failure."""
from __future__ import annotations

import uuid
import json
import os
import shlex
import sys
import time
from pathlib import Path

from orchestrate import config
from orchestrate import verification
from orchestrate import item_checks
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


# Requests retain their pinned commits while one waiting caller drives durable FIFO turns. A turn performs at
# most one check attempt; passing groups publish immediately and failed groups retain applicable diagnosis.
# Record landings keep their separate lane. The queue lock chooses a driver; attempt leases protect checkouts
# after that driver dies. Publication intents reconcile uncertain pushes before dead-request cleanup.
MERGE_QUEUE = "merge-queue"
QUEUE_POLL_S = 0.5  # how often a waiting `merge` looks for its result, or for the queue to run
QUEUE_REPORT_S = 60  # how often a waiting `merge` looks at its place in the queue, printing it when it changes


def queue_position(folder: Path, rid: str) -> str:
    """Where request `rid` is: how many requests are ahead of it, and who is testing a group."""
    ahead = sum(1 for path in folder.glob("*.json")
                if path.stem < rid and not path.with_suffix(".result").exists())
    holder = next((t for t in locks.lock_tickets(folder.parent / "locks" / "merge") if t["state"] == "hold"), None) or {}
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
                run_queue(worktree, until=rid, once=True)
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


def run_queue(worktree: Path, until: str, once: bool = False) -> None:
    """Advance durable FIFO turns. Queue callers yield their driver lock after one check."""
    while True:
        folder = queue_folder(worktree)
        if (folder / f"{until}.result").exists():
            return
        if not turn_queue(worktree):
            return
        if once:
            return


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
    """`next` when the main branch fails its test command on its own: a planner for the whole project, or the lead
    when the command couldn't judge the main branch. A merge only learns that the command fails without the branch;
    which commit broke it is the planner's to find."""
    command = prof.get("test_command")
    if cause := broken.get("cause"):
        return commandline.next_cmd(None, "lead",
                                    f"{main_branch_checks.check_cause_text(cause)}. Check the test command's output "
                                    f"and restore "
                                    "its ability to test the main branch, then restart the builder")
    then = unowned_fix_next(worktree, f"The main branch fails its test command `{command}` at "
                                      f"{broken['commit'][:12]} on its own", "", "builders merge again once it passes")
    return tag_check_fix(then, test_command_failure_id(prof, broken), broken.get("failed_tests") or [])


def test_command_failure_id(prof: dict, broken: dict) -> str:
    return helpers.text_hash(json.dumps([prof.get("test_command"),
                                         broken["code_commit"] if "code_commit" in broken else broken.get("commit")]))[:16]


def tag_check_fix(then: dict, failure: str, failed_tests: list[str]) -> dict:
    words = shlex.split(then["command"])
    task = words.index("--task") + 1
    words[task] = f"[check-failure:{failure}] {words[task]}"
    if failed_tests:
        words[task] += "\nThe check output reported these failing tests:\n" + "\n".join(
            f"- {json.dumps(test, ensure_ascii=False)}" for test in failed_tests)
    return {**then, "command": shlex.join(words), "why": then["why"] + (
        f". Read the evidence before you start it, and change the task if your reading differs; keep "
        f"`[check-failure:{failure}]` at its start, which is how the script knows the fix is planned")}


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
                                                         f"files: its bisect found that commit to be the first that "
                                                         f"failed twice after a pass. Take that as evidence, not a "
                                                         f"verdict: `main-check {name}` lists each attempt's failing "
                                                         f"tests, time and load. Decide what breaks it, and plan the "
                                                         f"fix before the first unfinished work package in {mods}."),
                                                         "lead",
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
            ". Find what breaks it, taking what the script measured as evidence rather than a verdict. Plan the fix "
            "before the first unfinished work package in the module that owns the code.")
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
                 "it in this candidate. This comparison does not imply those branches landed. " if files else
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


TURN_VERSION = 1
# How many times the main branch may move under a group before its requests end unjudged. A displaced group keeps its
# place in line, so this many in a row means main is moving faster than the check runs, and the lead should know.
FRESHNESS_BUDGET = 12


def turn_task(requests: list[dict], budget: int = FRESHNESS_BUDGET, after: list | None = None,
              parent: dict | None = None) -> dict:
    """A group of requests checked and landed together. `arrived` is when its oldest request joined the queue, and
    `ready_at` is its place in line. A group split from `parent` keeps the parent's arrival and whether main
    displaced it, so splitting a group that has waited doesn't send its halves to the back."""
    now = time.time_ns()
    return {"id": uuid.uuid4().hex, "requests": requests, "budget": budget, "after": after or [],
            "arrived": (parent or {}).get("arrived", now), "ready_at": now, "phase": "prepare", "attempts": [],
            "baseline": [], "runs": 0, **({"displaced": True} if (parent or {}).get("displaced") else {})}


def turn_keeps_place(task: dict) -> bool:
    """Whether this group takes the next turn too. A group normally goes behind the requests that arrived during its
    turn, so one failing group can't hold the rest. A group that passed and only waits to publish, or whose checks a
    change on main threw away, did nothing to lose its place, and sending it back let newer groups land past it
    until its freshness budget ran out."""
    return task.get("phase") == "publish" or bool(task.get("displaced"))


def turn_result(folder: Path, requests: list[dict], result: dict) -> None:
    for request in requests:
        verification.verification_write(folder / f"{request['id']}.result", result)


def turn_unjudged(detail: str) -> dict:
    return {"ok": False, "detail": detail + ". The merge is unjudged; no regression was attributed. Run merge again."}


def turn_ref(task: dict, name: str) -> str:
    return f"refs/orchestrate/merge-turns/{task['id']}/{name}"


def turn_finish(worktree: Path, state: dict, task: dict) -> None:
    state["tasks"] = [t for t in state["tasks"] if t["id"] != task["id"]]
    # Keep objects until the completed state has reached disk. Refs are retired by the next turn.
    state.setdefault("retired", []).extend([turn_ref(task, "base"), turn_ref(task, "candidate")])


def turn_evidence_key(tree: Path, prof: dict, ref: str, context: dict) -> str:
    return helpers.text_hash(json.dumps([turn_content(tree, ref, prof), merge_setup(prof), context], sort_keys=True))


def turn_remember_pass(state: dict, tree: Path, prof: dict, commit: str, proof: dict) -> None:
    passes = state.setdefault("passes", {})
    if not proof.get("verification_context"):
        return
    key = turn_evidence_key(tree, prof, commit, proof["verification_context"])
    passes.pop(key, None)
    passes[key] = {"commit": commit, "proof": proof}
    while len(passes) > 64:
        passes.pop(next(iter(passes)))


def turn_passing_base(state: dict, tree: Path, prof: dict, base: str) -> bool:
    return turn_evidence_key(tree, prof, base, turn_context(tree, prof, base)) in state.get("passes", {})


def turn_has_failure_hint(task: dict) -> bool:
    attempts = task.get("attempts", [])
    return bool(attempts and attempts[-1]["exit"] and not attempts[-1].get("problem")
                and attempts[-1].get("cause") in (None, "timeout"))


def turn_partition(worktree: Path, state: dict, task: dict, tree: Path) -> None:
    """Choose smaller candidates; this operation establishes no verdict about any request."""
    if len(task["requests"]) < 2:
        raise helpers.TipError("a singleton cannot be partitioned")
    prof = task["requests"][0]["setup"]
    half = len(task["requests"]) // 2
    first, rest = task["requests"][:half], task["requests"][half:]
    references = task.get("evidence_refs", []) + [turn_ref(task, name) for name in ("base", "candidate")]
    left = turn_task(first, task["budget"], parent=task)
    left["evidence_refs"] = references
    state["tasks"].append(left)
    child = turn_task(rest, task["budget"], [r["id"] for r in first], parent=task)
    child["evidence_refs"] = references
    # The remaining group may have the same contents after a prefix lands but a different
    # comparison base. That history can choose a partition, never supply a failed attempt.
    child["partition_hint"] = helpers.text_hash(turn_content(tree, task["candidate"], prof))
    if turn_has_failure_hint(task):
        child["prior_failure"] = {
            "key": turn_evidence_key(tree, prof, task["candidate"], turn_context(tree, prof, task["base"])),
            "attempts": task["attempts"], "base": task["base"]}
    state["tasks"].append(child)
    turn_finish(worktree, state, task)


def turn_split_or_reject(worktree: Path, folder: Path, state: dict, task: dict, tree: Path) -> None:
    if len(task["requests"]) > 1:
        turn_partition(worktree, state, task, tree)
        return
    prof = task["requests"][0]["setup"]
    context = turn_context(tree, prof, task["base"])
    applicable = [a for a in task["attempts"] if a.get("verification_context") == context]
    verdict, cause = main_branch_checks.main_check_verdict(applicable)
    if verdict != "fail" or cause == "checkout":
        task.update(phase="candidate", attempts=applicable, baseline=[])
        return
    if not turn_passing_base(state, tree, prof, task["base"]):
        task["phase"] = "baseline"
        return
    turn_result(folder, task["requests"], {
        **landing.merge_candidate_result(prof, "fail", turn_failure(applicable)), "rejected": True})
    turn_finish(worktree, state, task)


def turn_recover_publication(worktree: Path, folder: Path, state: dict) -> bool:
    intent = state.get("publication")
    if not intent:
        return True
    prof = intent["setup"]
    try:
        tip = repository.tip(worktree, prof)
    except helpers.TipError:
        return False  # an ambiguous remote outcome cannot become "nothing landed"
    if repository.is_ancestor(worktree, intent["final"], tip):
        if intent.get("proof"):
            turn_remember_pass(state, worktree, prof, intent["final"], intent["proof"])
        for row in intent["landed"]:
            request = row["request"]
            checkouts.note_landed(worktree, row["commits"], request.get("module"), request.get("building"))
            verification.verification_write(folder / f"{request['id']}.result", row["result"])
        state.setdefault("retired", []).extend([f"refs/orchestrate/merge-turns/{intent['task']}/{name}"
                                                for name in ("base", "candidate")])
        state["tasks"] = [task for task in state["tasks"] if task["id"] != intent["task"]]
    else:
        # A fresh authoritative tip proves this publication did not land. Retry from that tip.
        for task in state["tasks"]:
            if task["id"] == intent["task"]:
                changed = repository.git(worktree, "diff", "--name-only", task["base"], tip, "--", ".",
                                         f":(exclude){prof.get('plans') or 'docs/plans'}/").stdout.strip()
                if tip != task["base"] and not changed:
                    task["phase"] = "publish"
                else:
                    task["budget"] -= 1
                    task["displaced"] = True
                    task["phase"] = "prepare"
                    task["attempts"], task["baseline"] = [], []
    state.pop("publication", None)
    return True


def turn_queue(worktree: Path) -> bool:
    """One durable scheduling boundary, including at most one external check attempt."""
    folder = queue_folder(worktree)
    path = folder / "turns" / "state.json"
    state = verification.verification_read(path) if path.exists() else {"version": TURN_VERSION, "tasks": []}
    if state.get("version") != TURN_VERSION:
        raise RuntimeError("unknown merge queue format; use the matching orchestrator before resuming the queue")
    if not turn_recover_publication(worktree, folder, state):
        return False
    verification.verification_write(path, state)
    for ref in state.pop("retired", []):
        if any(ref in task.get("evidence_refs", []) for task in state["tasks"]):
            state.setdefault("retired", []).append(ref)
        else:
            repository.git(worktree, "update-ref", "-d", ref)
    waiting = waiting_requests(folder)
    live = {r["id"]: r for r in waiting}
    assigned = {r["id"] for task in state["tasks"] for r in task["requests"]}
    fresh = [r for r in waiting if r["id"] not in assigned]
    while fresh:
        first = fresh[0]
        group = [r for r in fresh if r["setup"] == first["setup"] and bool(r["check"]) == bool(first["check"])]
        task = turn_task(group)
        # Requests received during the previous attempt precede its continuation.
        task["ready_at"] = int(first["id"].split("-")[0]) if first["id"].split("-")[0].isdigit() else 0
        task["arrived"] = task["ready_at"]
        state["tasks"].append(task)
        fresh = [r for r in fresh if r not in group]
    for task in list(state["tasks"]):
        valid = []
        for request in task["requests"]:
            if request["id"] not in live:
                continue
            if problem := request_problem(request):
                turn_result(folder, [request], turn_unjudged(problem))
            else:
                valid.append(request)
        if not valid:
            turn_finish(worktree, state, task)
        elif valid != task["requests"]:
            task.update(requests=valid, phase="prepare", attempts=[], baseline=[])
    runnable = [t for t in state["tasks"] if not any(rid in live for rid in t.get("after", []))]
    if not runnable:
        verification.verification_write(path, state)
        return False
    task = min(runnable, key=lambda t: t["ready_at"])
    if task["budget"] <= 0:
        turn_result(folder, task["requests"], turn_unjudged(
            f"Main kept changing during verification; the freshness budget was exhausted. Evidence: {path.parent}"))
        turn_finish(worktree, state, task)
    else:
        with locks.held("merge", worktree):
            lease_path = checkouts.attempt_lease_path(worktree, checkouts.BATCH_TREE)
            lease_path.parent.mkdir(parents=True, exist_ok=True)
            guard = locks.take_file_lock(lease_path)
            if guard is None:
                return False  # a surviving attempt still owns the candidate
            guard.close()  # the queue driver lock covers preparation until the child inherits its lease
            try:
                turn_advance(worktree, folder, path, state, task, lease_path)
            except locks.LockWaitExpired as error:
                turn_result(folder, task["requests"], landing.merge_lock_wait_result(error))
                turn_finish(worktree, state, task)
            except helpers.FetchError:
                # The remote or the network is away, which says nothing about these requests. They keep their
                # place and what they have proved, and the next driver tries again.
                verification.verification_write(path, state)
                return False
            except helpers.TipError as error:
                turn_result(folder, task["requests"], turn_unjudged(str(error)))
                turn_finish(worktree, state, task)
    task["ready_at"] = task.get("arrived", 0) if turn_keeps_place(task) else time.time_ns()
    verification.verification_write(path, state)
    return True


def turn_prepare(worktree: Path, state: dict, task: dict, folder: Path, tip: str) -> Path | None:
    prof = task["requests"][0]["setup"]
    tree = checkouts.verify_tree(worktree, checkouts.BATCH_TREE, tip)
    results: dict = {}
    built = build_batch(tree, tip, task["requests"], results, prof)
    kept = {r["id"] for r, _, _ in built}
    deferred = [r for r in task["requests"] if r["id"] not in kept]
    if built and deferred:
        state["tasks"].append(turn_task(deferred, task["budget"], list(kept), parent=task))
    else:
        for request in deferred:
            turn_result(folder, [request], results[request["id"]])
    if not built:
        turn_finish(worktree, state, task)
        return None
    task.update(requests=[r for r, _, _ in built], base=tip, candidate=built[-1][2],
                built=[[r, prior, head] for r, prior, head in built], phase="candidate", attempts=[], baseline=[])
    for name in ("base", "candidate"):
        repository.git(tree, "update-ref", turn_ref(task, name), task[name])
    hint = task.pop("partition_hint", None)
    if len(task["requests"]) > 1 and hint == helpers.text_hash(turn_content(tree, task["candidate"], prof)):
        turn_partition(worktree, state, task, tree)
        return None
    prior = task.pop("prior_failure", None)
    if prior and prior["key"] == turn_evidence_key(tree, prof, task["candidate"], turn_context(tree, prof, task["base"])) and \
            turn_passing_base(state, tree, prof, tip):
        task["attempts"] = prior["attempts"]
        task["phase"] = "baseline" if main_branch_checks.main_check_verdict(task["attempts"])[0] == "fail" else "candidate"
    return tree


def turn_content(tree: Path, ref: str, prof: dict) -> str:
    listing = repository.git(tree, "ls-tree", "-r", ref)
    if listing.returncode:
        raise helpers.TipError(f"could not identify verification inputs at {ref}: {listing.stderr}")
    plans = (prof.get("plans") or "docs/plans").rstrip("/") + "/"
    return "\n".join(line for line in listing.stdout.splitlines()
                     if not line.partition("\t")[2].startswith(plans))


def turn_context(tree: Path, prof: dict, base: str) -> dict:
    return {"version": 1, "base": helpers.text_hash(turn_content(tree, base, prof)), "setup": merge_setup(prof)}


def turn_failure(attempts: list[dict]) -> dict:
    return {**attempts[-1], "failed_tests": item_checks.failed_tests(attempts),
            "attempt_tests": [sorted(item_checks.failed_test_labels(a)) if a["exit"] else [] for a in attempts]}


def turn_advance(worktree: Path, folder: Path, path: Path, state: dict, task: dict, lease: Path) -> None:
    prof = task["requests"][0]["setup"]
    tip = repository.tip(worktree, prof)
    partition_after_rebuild = False
    if task.get("inflight"):
        turn_result(folder, task["requests"], turn_unjudged(
            f"The previous merge driver stopped during a check. Retained evidence: {path.parent}"))
        turn_finish(worktree, state, task)
        return
    if task["phase"] != "prepare" and tip != task["base"]:
        changed = repository.git(worktree, "diff", "--name-only", task["base"], tip, "--", ".",
                                 f":(exclude){prof.get('plans') or 'docs/plans'}/").stdout.strip()
        if changed:
            partition_after_rebuild = len(task["requests"]) > 1 and turn_has_failure_hint(task)
            task["budget"] -= 1
            task["displaced"] = True
            task["phase"] = "prepare"
            if task["budget"] <= 0:
                return
        else:
            # Rebase records without reusing proof for changed acceptance inputs.
            previous = task.copy()
            tree = turn_prepare(worktree, state, task, folder, tip)
            if tree is None:
                return
            old_key = turn_content(tree, previous["candidate"], prof)
            new_key = turn_content(tree, task["candidate"], prof)
            if old_key == new_key and task["requests"] == previous["requests"]:
                task.update(phase=previous["phase"], attempts=previous["attempts"], baseline=previous["baseline"])
    if task["phase"] == "prepare":
        tree = turn_prepare(worktree, state, task, folder, tip)
        if tree is None:
            return
    else:
        tree = checkouts.verify_tree(worktree, checkouts.BATCH_TREE,
                                    task["base"] if task["phase"] == "baseline" else task["candidate"])
    if partition_after_rebuild and len(task["requests"]) > 1:
        turn_partition(worktree, state, task, tree)
        return
    if not prof.get("test_command") or not any(r["check"] for r in task["requests"]):
        turn_publish(worktree, tree, folder, path, state, task, {})
        return
    phase = task["phase"]
    if phase == "baseline" and turn_passing_base(state, tree, prof, task["base"]):
        turn_split_or_reject(worktree, folder, state, task, tree)
        return
    if phase == "publish":
        turn_publish(worktree, tree, folder, path, state, task, task.get("verdict", {}))
        return
    task["inflight"] = True
    verification.verification_write(path, state)
    attempts_folder = path.parent / "attempts"
    attempts_folder.mkdir(exist_ok=True)
    run_prof = {**prof, "verification_context": turn_context(tree, prof, task["base"]),
                "verification_env": {"ORCHESTRATE_ATTEMPT_DIR": str(attempts_folder),
                                     "ORCHESTRATE_ATTEMPT_LEASE": str(lease)}}
    runs: list = []
    attempt = landing.merge_test_attempt(tree, run_prof, runs)
    attempt["verification_context"] = run_prof["verification_context"]
    task.pop("inflight", None)
    task["runs"] += len(runs)
    # Full output is already saved with the check. Keep its diagnostics and a useful tail in the journal.
    attempt = {**attempt, "out": attempt.get("out", "")[-2000:], "err": attempt.get("err", "")[-2000:]}
    attempts = task["baseline" if phase == "baseline" else "attempts"]
    if phase == "baseline" and attempt.get("problem"):
        attempt["cause"] = "checkout"
    attempts.append(attempt)
    verdict, cause = main_branch_checks.main_check_verdict(attempts)
    stopped = attempt.get("cause") == "stopped"
    timed_group = phase == "candidate" and attempt.get("cause") == "timeout" and len(task["requests"]) > 1
    if phase == "candidate":
        if verdict == "pass":
            task["verdict"] = landing.merge_candidate_result(prof, "flake" if cause == "load_or_flake" else "pass",
                                                             turn_failure(attempts))
            task["phase"] = "publish"
            turn_publish(worktree, tree, folder, path, state, task, task["verdict"])
        elif not stopped and len(attempts) < 2 and not timed_group:
            return
        elif (verdict == "fail" and cause != "checkout") or timed_group:
            task["phase"] = "baseline"
            if turn_passing_base(state, tree, prof, task["base"]):
                turn_split_or_reject(worktree, folder, state, task, tree)
        else:
            turn_result(folder, task["requests"], landing.merge_candidate_result(prof, "unjudged", turn_failure(attempts)))
            turn_finish(worktree, state, task)
    elif verdict == "pass":
        turn_remember_pass(state, tree, prof, task["base"], attempt)
        turn_split_or_reject(worktree, folder, state, task, tree)
    elif stopped or len(attempts) >= 2:
        failure = turn_failure(attempts)
        plans = (prof.get("plans") or "docs/plans").rstrip("/")
        code_commit = repository.git(tree, "log", "-1", "--format=%H", task["base"], "--", ".",
                                     f":(exclude){plans}/", f":(exclude){config.PROFILE_FILE}").stdout.strip()
        broken = {"commit": task["base"], "code_commit": code_commit, "exit": failure["exit"],
                  "err": failure["err"][-400:], "failed_tests": failure["failed_tests"],
                  **({"cause": cause if cause != "unconfirmed" else failure.get("cause") or "unconfirmed"}
                     if verdict != "fail" or cause else {})}
        turn_result(folder, task["requests"], landing.main_broken_result(prof["test_command"], broken))
        turn_finish(worktree, state, task)


def turn_publish(worktree: Path, tree: Path, folder: Path, path: Path, state: dict, task: dict, verdict: dict) -> None:
    prof = task["requests"][0]["setup"]
    # A requester can disappear or edit its work while the external command runs.
    if any(not (folder / f"{r['id']}.json").exists() or not processes.pid_alive(r.get("pid")) or request_problem(r)
           for r in task["requests"]):
        task["phase"] = "prepare"
        return
    if repository.git(tree, "status", "--porcelain").stdout.strip():
        turn_result(folder, task["requests"], turn_unjudged("Verification changed the candidate checkout"))
        turn_finish(worktree, state, task)
        return
    current = repository.tip(worktree, prof)
    if current != task["base"]:
        task["phase"] = "publish"
        return  # the next turn revalidates/rebases it, including package order
    for request in task["requests"]:
        if request.get("building") and (problem := landing.merge_order_problem(tree, prof, current, request["building"])):
            turn_result(folder, task["requests"], turn_unjudged(problem))
            turn_finish(worktree, state, task)
            return
    names = [r.get("branch") or Path(r["worktree"]).name for r in task["requests"]]
    landed = []
    for place, (request, prior, head) in enumerate(task["built"], 1):
        result = {**verdict, "ok": True, "detail": task["candidate"],
                  "batch": {"id": task["id"], "landed": names, "your_place": place, "test_runs": task["runs"],
                            "note": batch_note(task["id"], place, names, task["runs"], prof)},
                  **batch_upstream(tree, request, prior, head, task["candidate"])}
        landed.append({"request": request, "commits": repository.git(tree, "rev-list", f"{prior}..{head}").stdout.split(),
                       "result": result})
    state["publication"] = {"task": task["id"], "setup": prof, "final": task["candidate"], "landed": landed,
                            "proof": next((a for a in reversed(task["attempts"]) if not a["exit"]), None)}
    verification.verification_write(path, state)
    publish_batch(worktree, tree, prof, task["base"], task["candidate"])
    # Includes lost acknowledgements and advances after publication, not just a successful push exit.
    turn_recover_publication(worktree, folder, state)
