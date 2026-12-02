"""Landing a branch on main, with or without the tests, and the script's own commits."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from orchestrate import config
from orchestrate import terms
from orchestrate import helpers
from orchestrate import repository
from orchestrate.plans import layout
from orchestrate import evidence
from orchestrate.plans import old_names
from orchestrate import settings
from orchestrate import locks
from orchestrate.plans import done_when
from orchestrate.plans import record_file
from orchestrate import registry
from orchestrate import prompts
from orchestrate.merge import checkouts
from orchestrate import item_checks
from orchestrate import main_branch_checks
from orchestrate import status_md


LAND_TRIES = 6  # a merge whose push loses the race to a record tries again from the new tip


def land(tree: Path, prof: dict, check: bool = False, building: dict | None = None,
         landed_from: list[str] | None = None, merge_verdict: dict | None = None) -> tuple[bool, str]:
    verdict = {} if merge_verdict is None else merge_verdict
    verdict.clear()
    try:
        return land_checked(tree, prof, check, building, landed_from, verdict)
    except locks.LockWaitExpired as e:
        verdict.clear()
        verdict.update(merge_lock_wait_result(e))
        return False, verdict["detail"]


def land_checked(tree: Path, prof: dict, check: bool, building: dict | None,
                 landed_from: list[str] | None, merge_verdict: dict) -> tuple[bool, str]:
    """Merges the commits in `tree`: rebase onto the base, optionally run the project's test command, then push
    (push) or fast-forward the local branch (local). Returns (ok, merged commit or the problem).

    A merge that runs the test command holds the merge lock, so builders' merges test one at a time. A record the
    script writes (a status, a review, a plan, STATUS.md) runs no test, so it takes the records lock instead, which
    is held for seconds. In Thrum, records queued behind builders' 35 to 45 minute test runs on the merge lock, and
    a one-line status took two to three hours to land. The push, or the compare-and-swap of the local branch, is
    what keeps two merges from overwriting each other. A merge that loses that race rebases onto the new tip and
    tries again; when the new commits only touch the plans folder, the test command's pass is reused (see
    `files_key`), so a record landing mid-test costs a builder seconds, not another test run."""
    detail = ""
    with locks.held("merge" if check and prof["test_command"] else "records", tree):
        for _ in range(LAND_TRIES):
            if prof["merge"] == "push":
                f = repository.git(tree, "fetch", "--quiet", prof["remote"], prof["branch"])
                if f.returncode != 0:
                    return False, f"git fetch failed: {f.stderr.strip()[-300:]}"
                repository.git(tree, "update-ref", f"refs/remotes/{prof['remote']}/{prof['branch']}", "FETCH_HEAD")
            base = repository.base_ref(prof)
            if building or landed_from is not None or (check and prof["test_command"]):
                base = repository.git(tree, "rev-parse", base).stdout.strip() or base
            if building:
                if problem := merge_order_problem(tree, prof, base, building):
                    return False, problem
            r = repository.git(tree, *repository.ident(tree), "rebase", "--quiet", base)
            if r.returncode != 0:
                repository.git(tree, "rebase", "--abort")
                return False, f"rebase onto {base} failed: {(r.stdout + r.stderr).strip()[-400:]}"
            if committed := evidence.evidence_in_commits(tree, prof, base):
                return False, evidence.evidence_commit_problem(committed, prof)
            if check and prof["test_command"]:
                merge_verdict.clear()
                runs = []
                verdict, failure = merge_candidate(tree, prof, runs)
                if verdict == "fail":
                    try:
                        baseline = checkouts.verify_tree(tree, checkouts.BATCH_TREE, base)
                    except helpers.TipError as e:
                        return False, f"Couldn't prepare the merge baseline: {e}. Run merge again."
                    merge_verdict.update(compare_merge_base(baseline, prof, base, runs, failure))
                else:
                    merge_verdict.update(merge_candidate_result(prof, verdict, failure))
                if not merge_verdict["ok"]:
                    return False, merge_verdict["detail"]
            new = repository.head_commit(tree)
            if landed_from is not None:
                landed_from[:] = [base]  # the base of this attempt, used only if publication succeeds
            if prof["merge"] == "push":
                p = repository.git(tree, "push", "--quiet", prof["remote"], f"HEAD:refs/heads/{prof['branch']}")
                if p.returncode == 0:
                    repository.git(tree, "update-ref", f"refs/remotes/{prof['remote']}/{prof['branch']}", new)
                    return True, new
                detail = f"push rejected: {p.stderr.strip()[-300:]}"
                continue
            old = repository.git(tree, "rev-parse", f"refs/heads/{prof['branch']}").stdout.strip()
            if old == new:
                return True, new
            # it moved since the rebase
            if repository.git(tree, "merge-base", "--is-ancestor", old, new).returncode != 0:
                detail = f"{prof['branch']} moved"
                continue
            holder = checkouts.holder_of(tree, prof["branch"])
            if holder is None:
                u = repository.git(tree, "update-ref", f"refs/heads/{prof['branch']}", new, old)
                if u.returncode == 0:
                    return True, new
                detail = f"{prof['branch']} moved: {u.stderr.strip()[-200:]}"
                continue
            m = repository.git(holder, "merge", "--ff-only", "--quiet", new)
            if m.returncode == 0:
                return True, new
            if repository.git(tree, "rev-parse", f"refs/heads/{prof['branch']}").stdout.strip() != old:
                detail = f"{prof['branch']} moved"
                continue
            return False, (f"couldn't fast-forward {prof['branch']} in {holder}, which has it checked out: "
                           f"{(m.stdout + m.stderr).strip()[-300:]}")
    return False, detail


def loop_write(worktree: Path, prof: dict, name: str, change, message: str,
               trailer: bool = True, take_up_ok: bool = True, allow_empty=lambda: False) -> tuple[bool, str]:
    """Applies `change(tree)` to a clean checkout of the main branch's tip, commits it as the script, and merges it.
    `change` returns the paths it wrote. With no paths, it commits only if `allow_empty()` agrees. Without
    `trailer` the commit isn't marked as
    the script's own record-keeping (used for files the script merges on someone's behalf). After a record merges (with
    `trailer`), STATUS.md is brought up to date in a commit of its own, which can't fail the record. Without
    `take_up_ok`, the first commit in a repository with no records doesn't write the records `take_up` would."""
    detail = ""
    for _ in range(2):
        try:
            tree = checkouts.verify_tree(worktree, name, repository.tip(worktree, prof))
        except helpers.TipError as e:
            return False, str(e)
        legacy = trailer and take_up_ok and record_file.unrecorded(tree, prof, "HEAD")
        paths = [p for p in change(tree) or [] if not evidence.inside(p,
                                                                      prof.get("evidence")
                                                                      # evidence is never committed
                                                                      or evidence.EVIDENCE_DEFAULT)]
        if not paths and not allow_empty():
            return True, repository.head_commit(tree)
        if legacy:
            paths = [*paths, *record_file.take_up(tree, prof)]
        if paths:
            repository.git(tree, "add", "-A", "--", *paths)
        c = repository.git(tree, *repository.ident(tree), "commit", "--quiet", *([] if paths else ["--allow-empty"]),
                           "-m", f"{message}\n\n{terms.TRAILER}" if trailer else message)
        if c.returncode != 0:
            return False, f"commit failed: {(c.stdout + c.stderr).strip()[-300:]}"
        ok, detail = land(tree, prof)
        if ok:
            if trailer:
                land_status(worktree, prof, name, tree)
            return True, detail
    return False, detail


def record_in(tree: Path, prof: dict, stem: str, doc: dict) -> dict:
    path = tree / layout.record_rel(prof, stem)
    if path.exists():
        return json.loads(path.read_text())
    return record_file.adopt(doc, helpers.text_hash((tree / layout.design_rel(prof, stem)).read_text()
                                                    if (tree / layout.design_rel(prof, stem)).exists() else None),
                             record_file.unrecorded(tree, prof, "HEAD"))


def loop_versions(worktree: Path, rel: str, old: str, new: str, limit: int = 50) -> list[dict]:
    """The file at `rel` as each commit the script made between two tips left it, with old names upgraded. A builder pushes to the same branch, so
    the base's copy alone can't tell a planner's or reviewer's change from the builder's own."""
    out = repository.git(worktree, "log", f"-{limit}", "--format=%H%x00%B%x01", f"{old}..{new}").stdout
    versions = []
    for chunk in out.split("\x01"):
        sha, _, body = chunk.strip().partition("\x00")
        if sha and any(t in body for t in terms.TRAILERS) and (text := repository.show(worktree, sha, rel)):
            try:
                versions.append(old_names.upgrade_doc(json.loads(text)))
            except json.JSONDecodeError:
                pass
    return versions


MERGE_TEST_TIMEOUT_S = 3600
MERGE_RESOURCE_WAIT_S = 3600


def merge_lock_wait_result(error: locks.LockWaitExpired) -> dict:
    return {"ok": False, "detail": f"The merge waited {helpers.limit_text(MERGE_RESOURCE_WAIT_S)} for the test command "
            f"lock `{error}`. Your branch couldn't be judged. Run merge again once the lock is available."}


def merge_order_problem(worktree: Path, prof: dict, ref: str, building: dict) -> str | None:
    stem, mid = building["module"], building["work_package"]
    try:
        doc = json.loads(repository.show(worktree, ref, layout.done_rel(prof, stem)) or "{}")
        record = json.loads(repository.show(worktree, ref, layout.record_rel(prof, stem)) or "{}")
        first = next((m for m in doc.get("work_packages", [])
                      if m.get("status") != "parked" and not record_file.recorded_done(m, record)), None)
    except (ValueError, KeyError, TypeError):
        return None  # the normal merge checks will report an unreadable plan
    if not first or first["id"] != mid:
        target = f"{first['id']} comes first in the current plan" if first else "it is no longer in the build queue"
        return f"{stem} {mid} cannot land because {target}. Its commits are kept on its branch."
    for other, needed in done_when.needs_of(first, stem.upper()):
        if other == stem.upper():
            target = next((m for m in doc["work_packages"] if m["id"] == needed), None)
            if target and record_file.recorded_done(target, record):
                continue
        else:
            row = record_file.project(worktree, prof, ref).get(other) or {}
            target = next((m for m in (row.get("doc") or {}).get("work_packages", [])
                           if m["id"] == needed), None)
            if target and record_file.recorded_done(target, row["record"]):
                continue
        return f"{stem} {mid} is waiting for {other} {needed}. Its commits are kept on its branch."
    return None


def merge_test_attempt(tree: Path, prof: dict, runs: list[dict]) -> dict:
    if setup := item_checks.run_setup(tree, prof):
        run = {**setup, "reused": False}
    else:
        run = item_checks.run_check(tree, prof["test_command"], prof.get("test_command_lock"), MERGE_TEST_TIMEOUT_S,
                                    prof.get("plans"), hold_limit=False, lock_wait_s=MERGE_RESOURCE_WAIT_S)
    if not run["reused"]:
        runs.append(run)
    output = run["out"] + "\n" + run["err"]
    return {**run, "cause": main_branch_checks.check_infrastructure(run["exit"], output),
            "tail": prompts.stream_end(run["err"] or run["out"], 8),
            "diagnostics": item_checks.check_failure_diagnostics(output) if run["exit"] else ""}


def merge_candidate(tree: Path, prof: dict, runs: list[dict], several: bool = False) -> tuple[str, dict]:
    """Spend one retry on the same candidate before spending any tests splitting it."""
    first = merge_test_attempt(tree, prof, runs)
    if not first["exit"]:
        return "pass", first
    if first.get("cause") == "stopped":
        return "unjudged", first
    if first.get("cause") == "timeout" and several:
        # An hour is too long to spend confirming a hang in a batch: the split finds the branch, and one branch
        # alone is still blamed only after failing twice.
        return "fail", {**first, "failed_tests": item_checks.failed_tests([first])}
    retry = merge_test_attempt(tree, prof, runs)
    verdict, cause = main_branch_checks.main_check_verdict([first, retry])
    return ("flake" if cause == "load_or_flake" else
            "unjudged" if cause == "checkout" else verdict), {
        **retry, "failed_tests": item_checks.failed_tests([first, retry]),
        "attempt_tests": [sorted(item_checks.failed_test_labels(a)) if a["exit"] else [] for a in (first, retry)]}


def merge_candidate_result(prof: dict, verdict: str, failure: dict) -> dict:
    if verdict == "pass":
        return {"ok": True}
    tests = failure.get("failed_tests") or []
    if verdict == "flake":
        return {"ok": True, "flaky": True, "failed_tests": tests}
    whole = f" Its whole output is in {failure['stdout']} and {failure['stderr']}." if failure.get("stdout") else ""
    command = prof["setup_command"] if failure.get("problem") else prof["test_command"]
    names = f" Failing tests reported: {', '.join(tests)}." if tests else ""
    if verdict == "unjudged":
        return {"ok": False, "failed_tests": tests,
                "detail": f"Command `{command}` couldn't judge your branch. Run merge again.{whole}{names} "
                          f"The end of stderr: {failure['err'][-400:]}"}
    outcome = "timed out" if failure.get("cause") == "timeout" else f"exited {failure['exit']}"
    return {"ok": False, "failed_tests": tests, **({"attempt_tests": failure["attempt_tests"]}
                                                   if failure.get("attempt_tests") else {}), "detail": (
        f"{'Setup' if failure.get('problem') else 'Test'} command `{command}` {outcome} with your "
        "branch on top of the main branch's tip and the branches ahead of it in the merge queue. The command failed "
        f"twice with your branch and passed without it. Nothing of yours landed.{whole}{names}"
        f"{attempts_text(failure.get('attempt_tests'))} "
        f"The end of its stdout: {failure['out'][-400:]} The end of its stderr: {failure['err'][-400:]}")}


def attempts_text(attempt_tests: list[list[str]] | None) -> str:
    """What each failing attempt reported, so the builder can judge whether its branch is the cause. Two attempts
    that failed on different tests often point at a test that fails under load rather than at the branch."""
    if not attempt_tests or len(attempt_tests) < 2 or not all(attempt_tests):
        return ""
    each = "; ".join(f"attempt {i + 1}: {', '.join(t)}" for i, t in enumerate(attempt_tests))
    if set(attempt_tests[0]) & set(attempt_tests[1]):
        return f" Each attempt's failing tests: {each}."
    return (f" The two attempts failed on different tests ({each}). That often means a test that fails under load "
            "rather than your change, so read whether your branch touches what they test: if it doesn't, run merge "
            "again; if it does, fix it.")


def compare_merge_base(tree: Path, prof: dict, base: str, runs: list[dict], failure: dict,
                       bases: dict | None = None) -> dict:
    bases = {} if bases is None else bases
    if base not in bases:
        bases[base] = broken_base(tree, prof, base, runs)
    if bases[base] is not None:
        return main_broken_result(prof["test_command"], bases[base])
    return {**merge_candidate_result(prof, "fail", failure), "rejected": True}


def broken_base(tree: Path, prof: dict, base: str, runs: list | None = None) -> dict | None:
    """Return None if the baseline passes, or report its failure or inability to run. Scheduled main-branch
    checks do the bisect. The merge only needs to know whether the command passes without the branch."""
    runs = [] if runs is None else runs

    def attempt() -> dict:
        checked = repository.git(tree, "checkout", "--quiet", "--force", "--detach", base)
        cleaned = repository.git(tree, "clean", "-ffdq") if checked.returncode == 0 else checked
        if cleaned.returncode:
            return {"exit": cleaned.returncode, "err": cleaned.stderr, "cause": "checkout"}
        registry.loop_note(step=f"testing the main branch at {base[:12]} without the branches")
        r = merge_test_attempt(tree, prof, runs)
        return {**r, "cause": "checkout"} if r.get("problem") else r

    attempts = [attempt()]
    if attempts[0]["exit"] and attempts[0].get("cause") != "stopped":
        attempts.append(attempt())
    verdict, cause = main_branch_checks.main_check_verdict(attempts)
    if verdict == "pass":
        return None
    r = attempts[-1]
    plans = (prof.get("plans") or settings.PROFILE_FIELDS["plans"]).rstrip("/")
    code = repository.git(tree, "log", "-1", "--format=%H", base, "--", ".", f":(exclude){plans}/",
                          f":(exclude){config.PROFILE_FILE}").stdout.strip()
    out = {"commit": base, "code_commit": code, "exit": r["exit"],
           **({"stdout": r["stdout"], "stderr": r["stderr"]} if r.get("stdout")
                                                 else {}), "err": r["err"][-400:]}
    if verdict != "fail" or cause:
        return {**out, "cause": cause if cause != "unconfirmed" else next(
            (a["cause"] for a in reversed(attempts) if a.get("cause")), cause)}
    if tests := item_checks.failed_tests(attempts):
        out["failed_tests"] = tests
    return out


def main_broken_result(command: str, broken: dict) -> dict:
    """A merge request's result when the main branch fails the test command without it."""
    who = broken.get("culprit")
    if cause := broken.get("cause"):
        return {"ok": False, "main_broken": broken, "detail": (
            f"The test command could not judge the main branch at {broken['commit'][:12]} "
            f"({main_branch_checks.check_cause_text(cause)}, exit {broken['exit']}). Nothing of yours landed. "
            "End your turn with `BLOCKED main_broken: <the test and what prevented its verdict>`. "
            f"The end of stderr: {broken.get('err', '')}")}
    return {"ok": False, "main_broken": broken, "detail": (
        f"Test command `{command}` fails on the main branch at {broken['commit'][:12]} without your branch "
        f"(exit {broken['exit']})" + (f", since commit {who['commit'][:12]} ({who['subject']})" if who else "") +
        ", so this isn't your branch's doing and nothing of yours landed. Stop, and end your turn with "
        "`BLOCKED main_broken: <this commit and the test that fails>`; the lead gives the fix to whoever owns it, and "
        "starts you again once the main branch passes. The end of its stderr: "
        + broken.get("err", ""))}


def land_status(worktree: Path, prof: dict, name: str, tree: Path | None = None) -> None:
    """Writes STATUS.md in a commit of its own after a record has merged, and merges it. It is best effort: the record
    has merged already, and nothing here may fail it. A rebase conflict (another merging's STATUS.md) regenerates the
    page once from the newer tip; if that fails too, it says so on stderr and the next merging catches up. An
    unchanged page makes no commit."""
    why = ""
    for attempt in range(2):
        try:
            if tree is None or attempt:
                tree = checkouts.verify_tree(worktree, name, repository.tip(worktree, prof))
            # the tip's own settings: `migrate --to` may have moved the plans
            here = settings.profile(tree, missing_ok=True)
            text = status_md.status_page(tree, here, "HEAD")
            path = tree / layout.status_rel(here)
            if path.is_file() and path.read_text() == text:
                return
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            repository.git(tree, "add", "--", layout.status_rel(here))
            c = repository.git(tree, *repository.ident(tree), "commit", "--quiet", "-m",
                               "orchestrate: update STATUS.md")
            if c.returncode != 0:
                why = f"commit failed: {(c.stdout + c.stderr).strip()[-200:]}"
                continue
            ok, detail = land(tree, prof)
            if ok:
                return
            why = detail
        except (Exception, SystemExit) as e:  # never the record's problem
            why = str(e)
    print(f"note: STATUS.md wasn't updated ({why[:300]}); the next record the script merges writes it", file=sys.stderr)
