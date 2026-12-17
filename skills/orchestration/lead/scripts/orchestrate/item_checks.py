"""Running an item's check and the project's setup, and the Ready for Review checks."""
from __future__ import annotations

import json
import os
import re
import shlex
import time
from pathlib import Path

from orchestrate import config
from orchestrate import terms
from orchestrate import helpers
from orchestrate import processes
from orchestrate import repository
from orchestrate.plans import layout
from orchestrate.plans import old_names
from orchestrate import lock_rules
from orchestrate import locks
from orchestrate.plans import done_when
from orchestrate import worktrees
from orchestrate import registry
from orchestrate import prompts
from orchestrate import building
from orchestrate.merge import checkouts


def record_tampering(worktree: Path, prof: dict, old: str, new: str) -> list[str]:
    """Commits between two tips that changed a record file without being the script's."""
    out = repository.git(worktree, "log", "--format=%H%x00%B%x01", f"{old}..{new}", "--",
                         *layout.records_glob(prof)).stdout
    bad = []
    for chunk in out.split("\x01"):
        sha, _, body = chunk.strip().partition("\x00")
        if sha and not any(t in body for t in terms.TRAILERS):
            bad.append(sha[:12])
    return bad


# Each check's full output is saved under <git common dir>/orchestrate/checks/, and a pass is remembered by the files
# it ran on and its command. In Thrum a builder asked for a failed check's full output, because the panic wasn't in
# the 30 lines its message held (N3); and the checks at the end of one work package ran three times on the same files,
# once for the builder's `check`, once for `merge` and once for the script, which took 35 minutes (N4).
CHECKS_DIR = "checks"
CHECK_RUNS_FILE = "check-runs.jsonl"  # under the loop folder: each run of the test command or a check, and how long
MERGES_FILE = "merges.jsonl"  # under the loop folder: each `merge`, from joining the queue to its result


def note_row(worktree: Path, name: str, row: dict) -> None:
    """Appends a row to a ledger in the loop folder. A ledger that can't be written costs a metric, not the work."""
    try:
        with open(repository.loop_dir(worktree) / name, "a") as handle:
            handle.write(json.dumps(row) + "\n")
    except OSError:
        pass


def files_key(tree: Path, plans: str | None, reads: list[str] | None = None) -> str | None:
    """A hash of the files a check runs on, or None when the hash can't account for them.

    Without `reads` it is a hash of the files checked out in `tree`, leaving out the plans folder, and None when
    anything outside the plans folder has uncommitted or untracked changes. The plans folder is left out because a
    builder ticks items and writes evidence paths there after its checks have run, and the script commits STATUS.md
    there, and none of that changes what a check tests. Ignored files, such as build output, aren't part of it either.

    With `reads`, an item's list of git pathspecs naming the files its check reads, it is a hash of those pathspecs
    and the files they match at HEAD, so a pass is reused while those files stay the same, however much else on the
    main branch moves. It is None when any pathspec matches no file, since then the list is wrong and can't vouch
    for the check, and when anything those pathspecs match has uncommitted or untracked changes."""
    if reads is not None:
        if not isinstance(reads, list) or not reads or not all(isinstance(p, str) and p for p in reads):
            return None
        if (r := repository.git(tree, "status", "--porcelain", "-z", "--untracked-files=all", "--",
                                *reads)).returncode != 0 \
                or r.stdout.strip("\0"):
            return None
        missing = [spec for spec in reads if repository.git(tree, "ls-files", "-z", "--error-unmatch", "--",
                                                            spec).returncode != 0]
        listing = repository.git(tree, "ls-files", "-s", "-z", "--", *reads)
        if missing or listing.returncode != 0 or not listing.stdout:
            return None
        return helpers.text_hash(json.dumps(["reads", list(reads), sorted(n for n in listing.stdout.split("\0") if n)]))
    plans = (plans or "").rstrip("/") + "/" if plans else None
    if (r := repository.git(tree, "status", "--porcelain", "-z")).returncode != 0:
        return None
    changed = [p[3:] for p in r.stdout.split("\0") if len(p) > 3]
    if any(not (plans and p.startswith(plans)) for p in changed):
        return None
    listing = repository.git(tree, "ls-tree", "-r", "HEAD")
    if listing.returncode != 0:
        return None
    kept = [line for line in listing.stdout.splitlines()
            if not (plans and line.partition("\t")[2].startswith(plans))]
    return helpers.text_hash("\n".join(kept))


def run_check(tree: Path, command: str, lock: str | None, timeout_s: float, plans: str | None = None,
              save: bool = True, reads: list[str] | None = None, env: dict | None = None,
              hold_limit: bool = True, lock_wait_s: float | None = None, verification_context: dict | None = None) -> dict:
    """Runs one check in `tree`, under `lock` if it names one, unless the same command already passed on the same
    files (the files its item `reads`, when it names them, or else the whole tree, as `files_key` says), and saves
    its stdout and stderr to files under `<git common dir>/orchestrate/checks/`. Returns `exit`,
    `out` and `err` (empty for a reused pass), `stdout` and `stderr` (the saved files' paths, when they could be
    written) and `reused`. A pass is remembered only when the check left the files as it found them, since a check
    that writes files fails the script's clean-checkout test. With `reads` that means the whole checkout's changes,
    not only the named files', are the same after the run as before it. Nothing is saved for a folder outside git.
    Without `hold_limit`, as for the test command, the lock's hold limit doesn't stop it: its own timeout does,
    because a long test run stopped part way would fail every merge and look like a broken main branch.
    `lock_wait_s` bounds acquiring the lock separately from running the command."""
    folder = None
    if save:
        try:
            folder = repository.loop_dir(tree) / CHECKS_DIR
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            folder = None
    key = files_key(tree, plans, reads) if folder else None
    before = repository.git(tree, "status", "--porcelain", "-z").stdout if key and reads else None
    # `env` adds variables for the check, which don't change what it tests, so a pass is reused whatever they hold
    name = helpers.text_hash(command)[:16]
    input_key = key
    context_suffix = ("-" + helpers.text_hash(json.dumps(verification_context, sort_keys=True))[:16]
                      if verification_context is not None else "")
    memo = folder / f"{key[:24]}-{name}{context_suffix}.json" if key else None
    output_env = worktrees.build_output_env(tree)
    ownership = checkouts.verification_tree_env(tree) if folder else {}
    full_env = {**(output_env or os.environ), **ownership, **(env or {})} if env or output_env or ownership else None
    if memo and memo.exists():
        try:
            saved = json.loads(memo.read_text())
        except (OSError, ValueError):
            saved = {}
        if saved.get("exit") == 0 and saved.get("command") == command:
            return {"exit": 0, "out": "", "err": "", "stdout": saved.get("stdout"), "stderr": saved.get("stderr"),
                    "reused": saved.get("at") or True}
    started = time.time()
    metrics: dict = {}
    if lock:
        deadline = time.monotonic() + lock_wait_s if lock_wait_s is not None else None
        with locks.held(lock, tree, what=command, deadline=deadline) as use:
            limit = use.get("limit_s") if hold_limit else None
            code, out, err = processes.run_proc(command, tree, min(timeout_s, limit) if limit else timeout_s,
                                                shell=True,
                                                env=full_env, admission_wait_s=lock_wait_s if lock_wait_s is not None else timeout_s,
                                                admission_metrics=metrics)
            if code == 124 and limit and limit <= timeout_s:
                use["stopped"] = "hold limit"
                err += "\n" + lock_rules.hold_limit_note(lock, limit, command)
            use["exit"] = code
    else:
        code, out, err = processes.run_proc(command, tree, timeout_s, shell=True, env=full_env, admission_wait_s=lock_wait_s if lock_wait_s is not None else timeout_s,
                                                admission_metrics=metrics)
    seconds = round(time.time() - started, 1)
    paths = {"stdout": None, "stderr": None}
    if folder:
        # A retry or a concurrent run on the same files must leave this run's logs intact.
        stem = f"{(key or 'changed')[:24]}-{name}-{os.getpid()}-{time.time_ns()}"
        try:
            for field, text in (("stdout", out), ("stderr", err)):
                path = folder / f"{stem}.{field}"
                path.write_text(text)
                paths[field] = str(path)
        except OSError:
            pass
    note_row(tree, CHECK_RUNS_FILE, {"command": command, "exit": code, "started_s": round(started, 1),
                                     "seconds": seconds, "lock": lock, **metrics, **{k: v for k, v in paths.items() if v},
                                     "role": os.environ.get("ORCHESTRATE_ROLE") or "script"})
    if memo and code == 0 and files_key(tree, plans, reads) == input_key and \
            (before is None or repository.git(tree, "status", "--porcelain", "-z").stdout == before):
        try:
            helpers.write_json(memo, {"command": command, "exit": 0, "at": helpers.now(), **paths,
                                      **({"verification_context": verification_context} if verification_context is not None else {}),
                                      "role": os.environ.get("ORCHESTRATE_ROLE") or "script"})
        except OSError:
            pass
    return {"exit": code, "out": out, "err": err, **paths, "reused": False}


# The files whose change means a checkout's dependencies may have changed: manifests and lockfiles, by name,
# anywhere in the checkout. The setup command runs again in a checkout when one of these, or a tracked file the
# command itself names (such as scripts/bootstrap.sh), differs from what that checkout was last set up from.
SETUP_FILES = {
    "package.json", "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "pnpm-workspace.yaml",
    "bun.lock", "bun.lockb", ".nvmrc", ".node-version", "pyproject.toml", "poetry.lock", "uv.lock", "Pipfile",
    "Pipfile.lock", "setup.py", "setup.cfg", "requirements.txt", ".python-version", ".tool-versions", "Gemfile",
    "Gemfile.lock", "go.mod", "go.sum", "Cargo.toml", "Cargo.lock", "composer.json", "composer.lock", "mix.exs",
    "mix.lock", "pubspec.yaml", "pubspec.lock", "Podfile", "Podfile.lock", "build.gradle", "build.gradle.kts",
    "settings.gradle", "settings.gradle.kts", "gradle.lockfile", "pom.xml", "Package.swift", "Package.resolved",
    "flake.nix", "flake.lock", "deno.json", "deno.lock"}
SETUP_MARK = "orchestrate-setup.json"  # in the checkout's own git folder, so a new checkout starts without one
SETUP_TIMEOUT_S = 3600.0


def setup_key(tree: Path, command: str) -> str | None:
    """A hash of the setup command and the tracked files it depends on in `tree` (see SETUP_FILES): their paths,
    their blob ids and any uncommitted change to them. None when git can't list the files."""
    listing = repository.git(tree, "ls-files", "-s", "-z")
    if listing.returncode != 0:
        return None
    try:
        named = {w for w in shlex.split(command) if (tree / w).is_file()}
    except ValueError:
        named = set()
    rows = sorted(e for e in listing.stdout.split("\0")
                  if e and (Path(e.partition("\t")[2]).name in SETUP_FILES or e.partition("\t")[2] in named))
    paths = [e.partition("\t")[2] for e in rows]
    changed = repository.git(tree, "status", "--porcelain", "-z", "--", *paths).stdout if paths else ""
    return helpers.text_hash(json.dumps([command, rows, changed]))


def run_setup(tree: Path, prof: dict) -> dict | None:
    """Runs the project's setup command in a checkout before its tests and checks, when that checkout hasn't been
    set up yet or the files the setup depends on have changed since it last was (see `setup_key`). A checkout whose
    last setup matches is left alone, so a warm checkout costs nothing. Returns None when nothing failed, or the
    failure: `exit`, `out`, `err` and a `problem` to show."""
    command = prof.get("setup_command")
    if not command:
        return None
    where = repository.git(tree, "rev-parse", "--absolute-git-dir").stdout.strip()
    mark = Path(where) / SETUP_MARK if where else None
    key = setup_key(tree, command)
    try:
        if key and mark and json.loads(mark.read_text()).get("key") == key:
            return None
    except (OSError, ValueError, AttributeError):
        pass
    registry.loop_note(step="running the setup command")
    code, out, err = processes.run_proc(command, tree, SETUP_TIMEOUT_S, shell=True,
                                      env={**(worktrees.build_output_env(tree, prof) or os.environ),
                                           **checkouts.verification_tree_env(tree), **(prof.get("verification_env") or {})},
                                      admission_wait_s=SETUP_TIMEOUT_S)
    if code != 0:
        if mark:
            mark.unlink(missing_ok=True)
        return {"exit": code, "out": out, "err": err,
                "problem": (f"Setup command `{command}` " + ("timed out" if code == 124 else f"exited {code}") +
                            f" in {tree}, so the checks couldn't run there.\nThe end of its stdout:\n"
                            f"{prompts.stream_end(out)}\nThe end of its stderr:\n{prompts.stream_end(err)}\n")}
    if mark and key:
        try:
            helpers.write_json(mark, {"command": command, "key": setup_key(tree, command) or key, "at": helpers.now()})
        except OSError:
            pass
    return None


CHECK_TIMEOUT_S = 3600.0  # each check's limit, the same for a builder's `check` as for the script's own run


def check_failures(tree: Path, prof: dict, work_package: dict, timeout_s: float = CHECK_TIMEOUT_S,
                   reused: list | None = None) -> list[str]:
    """Runs each item's check (under its lock, if it names one), in the script's own process, never under the merge
    lock. The project's test command isn't run here: the merge ran it on the merged work, and that is its proof.
    Returns what failed, each with the end of its stdout
    and its stderr shown apart and the files that hold them whole. A check that already passed on the same files
    isn't run again; its label goes in `reused`."""
    runs = [(i["id"], i["check"], i.get("lock"), i.get("reads")) for i in work_package["items"] if i.get("check")]
    if runs and (setup := run_setup(tree, prof)):
        return [setup["problem"]]
    failed = []
    for label, command, lock, reads in runs:
        registry.loop_note(step=f"checking {work_package.get('id')}: {label}")
        r = run_check(tree, command, lock, timeout_s, prof.get("plans"), reads=reads,
                      env={config.ITEM_CHECK_ENV: label})
        if r["reused"] and reused is not None:
            reused.append(label)
        if r["exit"] != 0:
            whole = (f" Its whole output is in {r['stdout']} (stdout) and {r['stderr']} (stderr)."
                     if r["stdout"] and r["stderr"] else "")
            failed.append(f"{label} `{command}` " + ("timed out" if r["exit"] == 124 else f"exited {r['exit']}") +
                          f".{whole}\nThe end of its stdout:\n{prompts.stream_end(r['out'])}\n"
                          f"The end of its stderr:\n{prompts.stream_end(r['err'])}\n")
    return failed


def states_set(worktree: Path, prof: dict, old: str, new: str = "HEAD") -> list[tuple[str, str, str]]:
    """(done-when file, work package, state) for each work package that the commits between `old` and `new` set to
    ready_for_review or done. Builders did that before 2.1.0, and some branches still carry such a commit. Only a
    work package the main branch already holds counts: a builder can't add one, so a new module or work package came from a
    planner, or from another repository, and its status isn't a builder's to have set."""
    found = []
    for rel in repository.git(worktree, "diff", "--name-only", old, new).stdout.split():
        if (layout.module_of(prof, rel) or (None, None))[1] != "done":
            continue
        try:
            before = old_names.upgrade_doc(json.loads(repository.show(worktree, old, rel) or '{"work_packages": []}'))
            after = old_names.upgrade_doc(json.loads(repository.show(worktree, new, rel) or '{"work_packages": []}'))
        except (ValueError, TypeError, AttributeError):
            continue
        was = {m.get("id"): m.get("status") for m in before.get("work_packages") or [] if isinstance(m, dict)}
        for m in after.get("work_packages") or []:
            if isinstance(m, dict) and m.get("status") in ("ready_for_review", "done") and \
                    m.get("id") in was and was[m.get("id")] != m.get("status"):
                found.append((rel, m.get("id"), m["status"]))
    return found


def state_refusal(found: list[tuple[str, str, str]], old_branch: bool = False) -> str:
    """What a builder is told when its commits set a work package's state, which only the script does now. With
    `old_branch`, the commits are in the worktree when its run starts, left by a builder before 2.1.0."""
    what = ", ".join(f"{mid} to {state}" for _, mid, state in found)
    rels = sorted({rel for rel, _, _ in found})
    said = (f"Commits in this worktree that haven't merged yet set {what}. "
            if old_branch else f"Your commits set {what}. ")
    return (said + building.SCRIPT_SETS_STATE.format(
        what="the status" if len(found) == 1 else "each status", done=" and ".join(rels)))


def ready_problems(worktree: Path, prof: dict, stem: str, work_package: dict, done: dict, authorised_hash: str,
                   start_tip: str, reused: list | None = None) -> tuple[list[str], str | None]:
    """Why the script can't set the work package to Ready for Review yet, and the main branch's tip the checks ran on.
    The builder merges its work with the work package still in progress, and the script then runs the item checks on
    the tip in its own clean checkout. A work package the tip already says is Ready for Review, from a builder before
    2.1.0, is checked the same way."""
    missing = [i["id"] for i in work_package["items"] if not i.get("evidence")]
    if missing:
        return ["items marked pass with no evidence: " + ", ".join(missing)], None
    status = repository.git(worktree, "status", "--porcelain").stdout.strip()
    if status:
        return ["uncommitted or untracked files (commit, remove or ignore them): " + status[:300]], None
    try:
        ref = repository.tip(worktree, prof)
    except helpers.TipError as e:
        return [f"{e}, so the merge can't be checked"], None
    if not repository.is_ancestor(worktree, "HEAD", ref):
        base = repository.git(worktree, "merge-base", "HEAD", ref).stdout.strip()
        if base and (found := states_set(worktree, prof, base)):
            return [state_refusal(found)], None
        return [f"HEAD is not on {repository.base_ref(prof)} yet; merge with `python3 {config.LOOP} merge --worktree "
                f".`"], None
    if bad := record_tampering(worktree, prof, start_tip, ref):
        return [f"commits changed a record file, which only the script writes: {', '.join(bad)}"], None
    try:
        at_tip = done_when.find(json.loads(repository.show(worktree, ref, layout.done_rel(prof, stem)) or "{}"),
                                work_package["id"])
    except (json.JSONDecodeError, KeyError, SystemExit):
        return [f"{work_package['id']} can't be read at the main branch's tip"], None
    if old_names.definitions(at_tip) != authorised_hash:
        return [f"{work_package['id']}'s definitions at the main branch's tip aren't the authorised ones"], None
    try:
        tree = checkouts.verify_tree(worktree, stem, ref)
    except helpers.TipError as e:
        return [str(e)], None
    failures = check_failures(tree, prof, work_package, reused=reused)
    if left := repository.git(tree, "status", "--porcelain").stdout.strip():
        failures.append("running the checks left changes in a clean checkout of the tip (write outputs somewhere "
                        "git ignores): " + left[:300])
    if repository.head_commit(tree) != ref:
        failures.append("running the checks moved HEAD in the clean checkout")
    return failures, ref


def check_failure_diagnostics(output: str) -> str:
    """Keep failures outside the log tail, using each test's last reported outcome."""
    diagnostics = set(re.findall(r"^(?:FAIL|ERROR): \S+ \([^\n]+\)$", output, re.M))
    nextest = {}
    for kind, test in re.findall(r"^[ \t]*(?:TRY \d+ )?(PASS|FAIL|TIMEOUT) +\[[^\]\n]+\] +"
                                 r"(?:\([\d /]+\) +)?(\S+ +\S+)[ \t]*$", output, re.M):
        nextest[" ".join(test.split())] = kind
    diagnostics.update(f"{kind} {test}" for test, kind in nextest.items() if kind != "PASS")
    rust = dict(re.findall(r"^test (\S+) \.\.\. (ok|FAILED)$", output, re.M))
    diagnostics.update(f"test {test} ... FAILED" for test, kind in rust.items() if kind == "FAILED")
    pytest = {}
    for match in re.finditer(r"^(?:(?:FAILED|ERROR) (\S+::.+?)(?: - .*)?|(\S+::.+?) PASSED(?:[ \t].*)?)$",
                             output, re.M):
        failed, passed = match.groups()
        if passed:
            pytest.pop(passed, None)
        else:
            pytest[failed] = match[0]
    diagnostics.update(pytest.values())
    # A build that fails names no test, so Cargo's line for each target that didn't compile stands in for one. That
    # lets a bisect tell one broken build from another.
    diagnostics.update(f"COMPILE {crate}" + (f" ({target})" if target else "") for crate, target in re.findall(
        r"^error: could not compile `([^`\n]+)`(?: \(([^)\n]+)\))?", output, re.M))
    # A runner that retried a test and couldn't tell whether it failed (a busy machine, say) names it UNJUDGED. It
    # stays out of the failures, so it can't match an unrelated failure in a bisect.
    unjudged = {" ".join(name.split()) for name in
                re.findall(r"^[ \t]*UNJUDGED[ \t]+(.+?)(?::[ \t].*)?[ \t]*$", output, re.M)}
    return "\n".join(sorted(d for d in diagnostics if " ".join(failure_test_name(d).split()) not in unjudged))


def failed_tests(attempts: list[dict]) -> list[str]:
    return sorted({test for a in attempts if a["exit"] for test in failed_test_labels(a)})


def failed_test_labels(attempt: dict) -> set[str]:
    diagnostics = attempt.get("diagnostics")
    if diagnostics is None:
        diagnostics = check_failure_diagnostics(attempt.get("tail") or "")
    labels = set()
    for line in diagnostics.splitlines():
        if line.startswith(("FAIL: ", "ERROR: ")):
            # unittest appends subtest values after the test's qualified name.
            name, _, _ = line.partition(")")
            labels.add(name + ")")
        else:
            labels.add(line.split(" - ", 1)[0])
    return labels


def failure_test_name(label: str) -> str:
    """The same test can fail, error or time out on different attempts."""
    return re.sub(r"^(?:FAILED|ERROR|FAIL|TIMEOUT):? |^test | \.\.\. FAILED$", "", label)
