"""The `merge` and `check` commands."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from orchestrate import helpers
from orchestrate import commandline
from orchestrate import repository
from orchestrate.plans import layout
from orchestrate.plans import old_names
from orchestrate import settings
from orchestrate.plans import done_when
from orchestrate.results import result_files
from orchestrate import item_checks
from orchestrate import main_branch_checks
from orchestrate.merge import merge_queue
from orchestrate import adoption
from orchestrate import routine_steps
from orchestrate.migrate import migration


BROKEN_WHY = ("the check as written can't run ({}). Fix how it's written (quoting, the command's name, the inline "
              "code's syntax) without changing what it tests or making it easier to pass; a builder can't edit a "
              "pinned check, so it's fixed in the plan before a builder starts")


# The pre-queue check is meant to take a minute or two; one that runs this long belongs in the test command.
PRE_QUEUE_TIMEOUT_S = 900.0


def check_broken(command: str, code: int, output: str, tree: Path) -> str | None:
    """Why a check can't run as written, only where that can be told for certain: the string doesn't parse as shell,
    or exit 126 (found but not executable). Anything else is a plain failure: exit 127, since a missing command may
    be one the work package installs; and a syntax error, even in code passed inline, since exec'd or eval'd files report
    themselves as the inline code. The output says which."""
    parse = subprocess.run(["sh", "-n", "-c", command], capture_output=True, text=True)
    if parse.returncode != 0:
        return f"it doesn't parse as shell: {(parse.stderr or '').strip()[-200:]}"
    if code == 126:
        return "exit 126: the command was found but couldn't be executed"
    return None


def try_check(tree: Path, command: str, lock: str | None, timeout_s: float, plans: str | None = None,
              reads: list[str] | None = None, hold_limit: bool = True) -> dict:
    """One check run in `tree`: `pass`, `fail` (it ran and failed: likely the work isn't there yet; read the output),
    `error` (it can't run as written, told only where certain; see check_broken) or `timeout`. A pass on the same
    files is reused, as `run_check` says, and the whole output is saved, with the files named in `stdout` and
    `stderr`."""
    in_git = subprocess.run(["git", "-C", str(tree), "rev-parse"], capture_output=True).returncode == 0
    r = item_checks.run_check(tree, command, lock if in_git else None, timeout_s, plans, save=in_git, reads=reads,
                              hold_limit=hold_limit)
    code, out, err = r["exit"], r["out"], r["err"]
    saved = {k: r[k] for k in ("stdout", "stderr") if r.get(k)}
    if r["reused"]:
        return {"exit": 0, "result": "pass", "reused": r["reused"], **saved,
                "output": "(not run again: it passed on these same files before)"}
    text = (out + ("\n" if out and err else "") + err).strip()
    if code == 0:
        result, why = "pass", None
    elif code == 124:
        result, why = "timeout", f"still running after {timeout_s:.0f} s"
    elif broken := check_broken(command, code, text, tree):
        result, why = "error", BROKEN_WHY.format(broken)
    else:
        result, why = "fail", ("the check ran and failed, as it should before the work exists; the output says "
                               "whether that's the reason")
    return {"exit": code, "result": result, **({"why": why} if why else {}), "output": text[-1500:], **saved}


def cmd_check(a: argparse.Namespace) -> None:
    """Runs one work package's checks in a tree, item by item, without recording anything."""
    tree = Path(a.worktree).resolve()
    source = Path(a.plans_from).resolve() if a.plans_from else tree
    prof = settings.profile(source, missing_ok=True)
    stem = layout.module_stem(source, prof, a.module)
    doc = done_when.load_done(source, stem, prof)
    if problems := done_when.validate(doc, stem.upper()):
        raise SystemExit(f"error: {layout.done_rel(prof, stem)} in {source} is invalid: " + "; ".join(problems[:5]))
    work_package = done_when.find(doc, a.work_package)
    items = []
    for i in work_package["items"]:
        if not i.get("check"):
            proof = [k for k in ("inspect", "ask") if i.get(k)] + \
                ([f"needs {i['needs'].get('type')}"] if isinstance(i.get("needs"), dict) else [])
            items.append({"id": i["id"], "result": "no check", "proof": proof})
            continue
        items.append({"id": i["id"], "check": i["check"], **(({"lock": i["lock"]}) if i.get("lock") else {}),
                      **try_check(tree, i["check"], i.get("lock"), a.timeout, prof.get("plans"), i.get("reads"))})
    # the project's test command gates every Ready for Review too; a planner trying the checks it wrote leaves it
    # out, because in Thrum it held the shared GPU builders were using, and planners skipped the dry run instead
    if prof.get("test_command") and not getattr(a, "items_only", False):
        items.append({"id": "Test command", "check": prof["test_command"], **try_check(tree, prof["test_command"], prof.get("test_command_lock"), a.timeout,
                                               prof.get("plans"), hold_limit=False)})
    checked = [i for i in items if "check" in i]
    counts = {r: sum(i["result"] == r for i in checked) for r in ("pass", "fail", "error", "timeout")}
    out = {"module": stem, "work_package": work_package["id"], "tree": str(tree),
           "plan": str(source / layout.done_rel(prof, stem)), **counts, "items": items}
    print(json.dumps(out, indent=2) if getattr(a, "json", False) else check_text(out))
    sys.exit(0 if counts["pass"] == len(checked) else 1)


def check_text(out: dict) -> str:
    """`check`'s readout for a person: a count, then each check with its result, why, and its last output lines."""
    shown = ", ".join(f"{out[r]} {r}" for r in ("pass", "fail", "error", "timeout") if out[r] or r == "pass")
    lines = [f"{out['module']} {out['work_package']} in {out['tree']}: {shown}"]
    for i in out["items"]:
        if "check" not in i:
            lines.append(f"  {i['id']}  no check ({', '.join(i.get('proof') or []) or 'nothing to run'})")
            continue
        command = i["check"].strip().splitlines() or [""]
        shown_check = command[0][:90] + ("..." if len(command) > 1 or len(command[0]) > 90 else "")
        lines.append(f"  {i['id']}  {i['result']}" + (f" (exit {i['exit']})" if i["result"] != "pass" else "") +
                     f"  {shown_check}")
        if i["result"] != "pass":
            if i.get("why"):
                lines.append(f"      {i['why']}")
            lines += [f"      | {line}" for line in (i.get("output") or "").splitlines()[-4:]]
    lines.append("Everything, with each check's full output tail, as JSON: add --json.")
    return "\n".join(lines)


def cmd_merge(a: argparse.Namespace) -> None:
    if os.environ.get("ORCHESTRATE_ROLE") in ("plan", "review"):
        raise SystemExit(f"error: merge isn't for a {os.environ['ORCHESTRATE_ROLE']} session; the script merges what "
                         "a planner or reviewer leaves, after checking it")
    worktree = Path(a.worktree).resolve()
    prof = settings.profile(worktree, strict=True)
    if dirty := repository.git(worktree, "status", "--porcelain").stdout.strip():
        main_branch_checks.own_status("FAILED", 1, detail="commit, remove or ignore these first: " + dirty[:300])
    # A builder's edits to the plan files (a log entry, ticks in an older plan) merge with its work; the plan checks
    # only warn here.
    # The tip is fetched first, so that the script's own records already on the main branch, such as another
    # work package it set Ready for Review, count as the main branch's and not as this branch's change.
    try:
        upstream = repository.tip(worktree, prof)
    except helpers.TipError:
        upstream = repository.base_ref(prof)
    base = repository.git(worktree, "merge-base", "HEAD", upstream).stdout.strip()
    # Only the script sets Ready for Review or Done, after its own checks pass. In Thrum a builder's Ready for Review
    # reached the main branch before the script's checks failed it, and other builders rebased onto it for three
    # hours. A planner or a reviewer never runs `merge`, and the user's and the script's records are merged by the
    # script itself, so this catches only a builder, including one from before 2.1.0 or a branch it left.
    if base and (found := item_checks.states_set(worktree, prof, base)):
        main_branch_checks.own_status("FAILED", 1, detail=item_checks.state_refusal(found),
                                      commit=repository.head_commit(worktree))
    if stale := stale_definitions(worktree, prof, upstream):
        main_branch_checks.own_status("FAILED", 1, commit=repository.head_commit(worktree), detail=(
            f"{' and '.join(stale)} on this branch {'isn' if len(stale) == 1 else 'aren'}'t what the record at "
            f"{repository.base_ref(prof)} authorises: a planner has changed {'it' if len(stale) == 1 else 'them'} "
            f"since this "
            f"branch started. Nothing merged. Rebase onto {repository.base_ref(prof)}, taking its copy of the plan "
            f"files, read "
            "the items again, change your work to meet them as they now stand, then merge"))
    touched = repository.git(worktree, "diff", "--name-only", base, "HEAD").stdout.split() if base else []
    for path in touched:
        where = layout.module_of(prof, path)
        if where and where[1] == "done":
            try:
                before, after = (json.loads(repository.show(worktree, at, path) or "null") for at in (base, "HEAD"))
            except json.JSONDecodeError:
                continue  # stale_definitions handles an unreadable done-when file
            if problems := done_when.milestone_mark_changes(before, after):
                main_branch_checks.own_status("FAILED", 1, detail=f"{path}: " + "; ".join(problems))
    warnings = adoption.plan_checks(worktree, prof, touched)
    warnings += [f"{p} changed; the script writes it after each record it merges, so this change will be overwritten"
                 for p in touched if p == layout.status_rel(prof)]
    if a.no_check and os.environ.get("ORCHESTRATE_ROLE") == "build" and main_branch_checks.changes_code(prof, touched):
        main_branch_checks.own_status("FAILED", 1, commit=repository.head_commit(worktree), detail=(
            "a builder's branch that changes code merges with its checks, so --no-check is refused; run merge "
            "without it"))
    if prof.get("pre_queue_check") and not a.no_check:
        quick = try_check(worktree, prof["pre_queue_check"], None, PRE_QUEUE_TIMEOUT_S)
        if quick["result"] != "pass":
            main_branch_checks.own_status("FAILED", 1, commit=repository.head_commit(worktree), pre_queue_check=quick,
                                          detail="the pre-queue check failed in this worktree, so nothing joined the "
                                          "merge queue; fix what its output names, commit, and merge again")
    own = int(repository.git(worktree, "rev-list", "--count", f"{base}..HEAD").stdout.strip() or 0) if base else 0
    asked = repository.head_commit(worktree)
    queued_at = time.time()
    got = merge_queue.queue_merge(worktree, prof, check=not a.no_check, base=base)
    item_checks.note_row(worktree, item_checks.MERGES_FILE, {
        "asked_s": round(queued_at, 1), "done_s": round(time.time(), 1), "ok": bool(got.get("ok")),
        "module": merge_queue.merging_module(worktree, prof, base) if base else None, "commits": own,
        "batch": len((got.get("batch") or {}).get("landed") or []) or 1, "conflicts": bool(got.get("conflicts")),
        "main_broken": bool(got.get("main_broken")), "role": os.environ.get("ORCHESTRATE_ROLE"),
        "check": not a.no_check,
        **({"rejection": asked} if got.get("rejected") or got.get("conflicts") else {}),
        **({"detail": str(got.get("detail") or "")[:300]} if not got.get("ok") else {}),
        **{k: got[k] for k in ("flaky", "failed_tests") if k in got}})
    ok, detail = bool(got.get("ok")), got.get("detail") or ""
    out = {"result": "MERGED" if ok else "FAILED", "detail": detail}
    out.update({k: got[k] for k in ("flaky", "failed_tests") if k in got})
    if "batch" in got:
        # A batch landed this branch from a checkout of its own, so the worktree still holds the commit it asked
        # with. It moves to the landed tip, as a merge of one branch leaves it.
        if ok and repository.head_commit(worktree) == asked and \
                repository.git(worktree, "reset", "--quiet", "--keep", got["detail"]).returncode != 0:
            warnings.append(f"your work landed, but the script couldn't move this worktree to {got['detail'][:12]}; "
                            f"run `git reset --keep {got['detail']}` here before you start more work")
        out.update(commit=repository.head_commit(worktree), batch=got["batch"],
                   **{k: got[k] for k in ("upstream", "upstream_files") if k in got})
    else:
        out.update(commit=repository.head_commit(worktree), **(migration.upstream_changes(worktree, base,
                                                                                          own) if ok else {}))
    if got.get("conflicts"):
        out["conflicts"] = got["conflicts"]
    if got.get("main_broken"):
        out.update(main_broken=got["main_broken"], next=result_files.fit_next(merge_queue.main_broken_next(worktree,
                                                                                                           prof,
                                                                                                           got["main_broken"])))
    # The run this builder works in reads the last refusal for a broken main branch when the builder stops on it, so
    # the lead gets the culprit and its `next` rather than the builder's paraphrase.
    saved = Path(repository.git(worktree, "rev-parse",
                                "--absolute-git-dir").stdout.strip()
                                or ".") / "orchestrate" / routine_steps.MAIN_BROKEN_FILE
    # A copy for the whole repository, so `watch`, `ready` and the steps of other runs see it before each of their
    # builders spends a turn finding out. A merge that lands has passed the test command, so it clears both.
    shared = repository.loop_dir(worktree) / routine_steps.MAIN_BROKEN_FILE
    try:
        if got.get("main_broken"):
            for path in (saved, shared):
                path.parent.mkdir(parents=True, exist_ok=True)
                helpers.write_atomic(path, {"main_broken": out["main_broken"], "next": out["next"], "at": time.time()})
        elif ok and not a.no_check and prof.get("test_command"):  # only a merge that ran the test command proves it
            saved.unlink(missing_ok=True)
            shared.unlink(missing_ok=True)
    except OSError:
        pass
    out = {**out, **({"plan_warnings": warnings} if warnings else {})}
    if ok and not os.environ.get("ORCHESTRATE_ROLE") and "next" not in out:
        # Merged by hand, outside a run: no run will check the work package and set it to Ready for Review.
        building = [stem for stem in layout.modules_here(worktree, prof) if any(
            isinstance(m, dict) and m.get("status") == "in_progress"
            for m in (helpers.read_json_file(worktree / layout.done_rel(prof, stem)) or {}).get("work_packages") or [])]
        if len(building) == 1:
            out["next"] = commandline.next_cmd(commandline.loop_cmd("run", "--checks-only", "--module", building[0],
                                                                    "--worktree",
                                                                    str(worktree)), "lead",
                                               f"merged outside a run; the script checks {building[0]}'s work package "
                                               f"and sets it to "
                                               "Ready for Review")
    main_branch_checks.own_status(out.pop("result"), 0 if ok else 1, **out)


# under the common git dir/orchestrate: the last merge anywhere that found the main branch failing its test command


def stale_definitions(worktree: Path, prof: dict, ref: str) -> list[str]:
    """`MODULE Mn` for each work package in progress on this branch whose definitions aren't the ones the record at
    `ref` authorises, while the done-when file at `ref` has the authorised ones: a planner changed the work package
    after the branch started, and work built to the old items shouldn't land as if it met the new ones. A done-when
    file the branch hasn't changed since it left `ref` is skipped: the rebase takes the main branch's copy, and the
    work on the branch is another module's."""
    stale = []
    base = repository.git(worktree, "merge-base", "HEAD", ref).stdout.strip()
    for stem in layout.modules_here(worktree, prof):
        if base and not repository.git(worktree, "diff", "--name-only", base, "--", layout.done_rel(prof,
                                                                                                    stem)).stdout.strip():
            continue
        try:
            mine = json.loads((worktree / layout.done_rel(prof, stem)).read_text())
            theirs = json.loads(repository.show(worktree, ref, layout.done_rel(prof, stem)) or "")
            rec = json.loads(repository.show(worktree, ref, layout.record_rel(prof, stem)) or "")
        except (OSError, SystemExit, json.JSONDecodeError):
            continue
        if not all(isinstance(x, dict) for x in (mine, theirs, rec)):
            continue
        for m in mine.get("work_packages") or []:
            if not isinstance(m, dict) or m.get("status") != "in_progress" or not isinstance(m.get("items"), list):
                continue
            want = ((rec.get("work_packages") or {}).get(m.get("id")) or {}).get("definitions")
            there = next((x for x in theirs.get("work_packages") or [] if isinstance(x, dict) and x.get("id") == m["id"]),
                         None)
            try:
                if want and there and old_names.definitions(there) == want and old_names.definitions(m) != want:
                    stale.append(f"{stem} {m['id']}")
            except (KeyError, TypeError, AttributeError):
                continue
    return stale
