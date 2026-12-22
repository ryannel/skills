"""Build branches and their worktrees: preparing one, catching up with main and settling a rebase."""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import uuid
from pathlib import Path

from orchestrate import config
from orchestrate import terms
from orchestrate import helpers
from orchestrate import runtime
from orchestrate import repository
from orchestrate.plans import layout
from orchestrate import evidence
from orchestrate.plans import old_names
from orchestrate import locks


def build_branch(stem: str) -> str:
    return f"build/{stem.lower()}"


def worktrees_by_branch(repo: Path) -> dict[str, Path]:
    """Each branch checked out in a worktree of the repository, and where."""
    out, path = {}, None
    for line in repository.git(repo, "worktree", "list", "--porcelain").stdout.splitlines():
        if line.startswith("worktree "):
            path = Path(line[len("worktree "):])
        elif line.startswith("branch refs/heads/") and path:
            out[line[len("branch refs/heads/"):]] = path
    return out


def module_worktree(worktree: Path, prof: dict, stem: str) -> tuple[Path, str | None]:
    """The worktree to build `stem` in, and whether the script found or made it. With a `Worktrees:` line, a `run`
    given a checkout of the main branch builds in the module's own worktree, on build/<module>: the one already
    checked out on that branch, else a new one in the `Worktrees:` folder, which git is told to ignore, branched from
    the main branch's tip. Any other worktree is the lead's choice and is used as it is."""
    if routed := routed_build_tree(worktree, stem):
        return routed, "found"
    branch = repository.git(worktree, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    if not prof.get("worktrees") or branch != prof["branch"]:
        return worktree, None
    name = build_branch(stem)
    found = worktrees_by_branch(worktree).get(name)
    if found and found.exists():
        return found.resolve(), "found"
    repo = Path(repository.repository_of(repository.git_common_dir(worktree)))
    folder = (repo / prof["worktrees"] / stem.lower()).resolve()
    if not Path(prof["worktrees"]).is_absolute():
        evidence.ignore_evidence(repo, prof["worktrees"], "orchestrate's module worktrees")
    try:
        ref = repository.tip(worktree, prof)
    except helpers.TipError as e:
        raise SystemExit(f"error: couldn't make a worktree for {stem}: {e}")
    has_branch = repository.git(worktree, "show-ref", "--verify", "--quiet", f"refs/heads/{name}").returncode == 0
    # Git accepts an empty directory. A stale nonempty or registered folder is kept and a sibling is used.
    if folder.exists() and (not folder.is_dir() or any(folder.iterdir())):
        folder = folder.with_name(f"{folder.name}-{uuid.uuid4().hex[:8]}")
    made = repository.git(worktree, "worktree", "add", *([str(folder), name] if has_branch else ["-b", name,
                                                                                                 str(folder), ref]))
    if made.returncode != 0:
        raise SystemExit(f"error: couldn't make a worktree for {stem} at {folder}: "
                         f"{(made.stdout + made.stderr).strip()[-300:]}")
    keep_registered(worktree, folder)
    return folder, "made"


LOCK_REASON = "orchestrate: a module's work is here"


def keep_registered(worktree: Path, folder: Path) -> None:
    """Locks a worktree the script made, which is git's way to say `git worktree prune` must leave its registration
    alone. A prune run where the folder can't be seen, as inside an agent's sandbox, otherwise removes the
    registration of every worktree but its own, and the runs in them lose their repository."""
    repository.git(worktree, "worktree", "lock", "--reason", LOCK_REASON, str(folder))


def release_registration(worktree: Path, folder: Path) -> None:
    """Unlocks a worktree the script locked, so that it can be removed. A lock someone else put on it stays."""
    block = ""
    for part in repository.git(worktree, "worktree", "list", "--porcelain").stdout.split("\n\n"):
        lines = part.strip().splitlines()
        if lines and Path(lines[0][len("worktree "):]).resolve() == folder.resolve():
            block = part
    if f"locked {LOCK_REASON}" in block.splitlines():
        repository.git(worktree, "worktree", "unlock", str(folder))


def finished_worktrees(worktree: Path, prof: dict, finished: list[str]) -> list[str]:
    """Removes clean, merged worktrees the script made for finished modules, and their branches."""
    if not finished:
        return []
    root = (repository.main_checkout(worktree) / prof["worktrees"]).resolve() if prof.get("worktrees") else None
    try:
        ref = repository.tip(worktree, prof, fetch=False)
    except helpers.TipError:
        return []
    have, removed = worktrees_by_branch(worktree), []
    for stem in finished:
        canonical = build_branch(stem)
        if not any(branch == canonical or branch.startswith(canonical + "-") for branch in have):
            continue
        with locks.file_lock(build_tree_lock(worktree, stem)):
            if locks.lock_held(repository.loop_dir(worktree) / f"run-{stem.upper()}.lock"):
                continue
            routes = helpers.read_json_file(build_tree_routes(worktree, stem)) or {}
            for branch, path in have.items():
                fresh = re.fullmatch(rf"{re.escape(canonical)}-([0-9a-f]{{8}})", branch)
                in_root = root is not None and root in path.resolve().parents
                if not ((branch == canonical and in_root) or
                        (fresh and str(path) in routes.get("sources", []) and
                         path.name.endswith(f"-{stem.lower()}-{fresh[1]}"))):
                    continue
                if path.resolve() == worktree.resolve() or rebasing(path):
                    continue
                status = repository.git(path, "status", "--porcelain")
                if status.returncode or status.stdout.strip() or not repository.is_ancestor(path, "HEAD", ref):
                    continue
                release_registration(worktree, path)
                if repository.git(worktree, "worktree", "remove", str(path)).returncode == 0:
                    repository.git(worktree, "branch", "-d", branch)
                    removed.append(str(path))
    return removed


def sync_worktree(worktree: Path, prof: dict) -> None:
    """Fast-forwards a clean worktree that's behind the main branch's tip, so a warm worktree doesn't start a work package
    from old files. A worktree with uncommitted or unmerged work is left for its builder to rebase."""
    try:
        ref = repository.tip(worktree, prof)
    except helpers.TipError:
        return
    fast_forward(worktree, ref)


def fast_forward(worktree: Path, ref: str) -> bool:
    if repository.head_commit(worktree) == ref:
        return True
    if not repository.is_ancestor(worktree, "HEAD", ref) or tracked_changes(worktree):
        return False
    return repository.git(worktree, "merge", "--ff-only", "--quiet", ref).returncode == 0


def tracked_changes(worktree: Path) -> bool:
    status = repository.git(worktree, "status", "--porcelain", "--untracked-files=no")
    return bool(status.returncode or status.stdout.strip())


def build_state_path(worktree: Path, stem: str) -> Path:
    return Path(repository.git(worktree, "rev-parse",
                               "--absolute-git-dir").stdout.strip()) / "orchestrate" / f"{stem}.json"


def build_tree_routes(worktree: Path, stem: str) -> Path:
    return Path(repository.git_common_dir(worktree)) / "orchestrate" / "build-trees" / f"{stem.upper()}.json"


def build_tree_lock(worktree: Path, stem: str) -> Path:
    folder = build_tree_routes(worktree, stem).parent
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{stem.upper()}.lock"


def routed_build_tree(worktree: Path, stem: str) -> Path | None:
    routes = helpers.read_json_file(build_tree_routes(worktree, stem)) or {}
    path = routes.get("current")
    if path and (str(worktree) in routes.get("sources", []) or worktree == repository.main_checkout(worktree)):
        tree = Path(path)
        if tree.is_dir() and repository.git(tree, "rev-parse", "--show-toplevel").stdout.strip() == str(tree) and \
                repository.git_common_dir(tree) == repository.git_common_dir(worktree):
            return tree
    return None


def saved_worktree_note(mid: str, saved: list[dict]) -> str:
    if not saved:
        return ""
    locations = []
    for entry in saved:
        description = f"{entry['branch'] or 'detached HEAD'}, {entry['head']}"
        if entry["rebasing"]:
            description += ", rebase in progress"
            if entry.get("original_head"):
                description += f", pre-rebase head {entry['original_head']}"
        locations.append(f"- {entry['path']} ({description})")
    listed = "\n".join(locations)
    return (f"Earlier work on {mid} is in these worktrees:\n{listed}\n"
            "Inspect their commits and local edits, then carry forward what the current items still need. "
            "Keep proof for items whose definitions stayed the same and verify it against this checkout. "
            "Leave the earlier worktrees in place so their original work stays recoverable.")


def prepare_build_tree(worktree: Path, prof: dict, stem: str, mid: str, ref: str,
                       authorised_hash: str, parked: set[str]) -> tuple[Path, str]:
    """Use a clean tip for a different package or changed items when this tree contains unfinished work."""
    state = helpers.read_json_file(build_state_path(worktree, stem)) or {}
    previous = state.get("work_package")
    rel = layout.done_rel(prof, stem)

    def matches(tree: Path) -> bool:
        doc = helpers.read_json_file(tree / rel) or {}
        return any(isinstance(m, dict) and m.get("id") == mid and old_names.definitions(m) == authorised_hash
                   for m in doc.get("work_packages", []))

    routes_path = build_tree_routes(worktree, stem)
    routes = helpers.read_json_file(routes_path) or {}
    saved = {package: [paths] if isinstance(paths, str) else paths
             for package, paths in (routes.get("saved") or {}).items()}
    # Use registered worktrees only. A path may since have been removed or reused by another repository.
    registered = repository.git(worktree, "worktree", "list", "--porcelain").stdout.splitlines()
    paths = {Path(line[len("worktree "):]) for line in registered if line.startswith("worktree ")}
    common = repository.git_common_dir(worktree)
    known = {value: Path(value) for values in saved.values() for value in values
             if Path(value) in paths and Path(value).is_dir() and repository.git_common_dir(Path(value)) == common}
    earlier = [known[path] for path in saved.get(mid, []) if path in known]
    in_rebase = rebasing(worktree)
    unfinished = in_rebase or not repository.is_ancestor(worktree, "HEAD", ref) or tracked_changes(worktree)
    if not unfinished and previous != mid and previous in parked:
        # An untracked file may be the whole parked attempt. Keep it with that work package too.
        status = repository.git(worktree, "status", "--porcelain")
        unfinished = bool(status.returncode or status.stdout.strip())
    stale = not matches(worktree) and not repository.is_ancestor(worktree, ref, "HEAD")
    old = next((path for path in reversed(earlier)
                if path != worktree and matches(path) and not rebasing(path)), None)
    # Once the current checkout contains work for these items, keep building there.
    tree = old if old and (previous != mid or stale or in_rebase or not unfinished) else worktree
    if tree == worktree and unfinished and (stale or in_rebase or (previous and previous != mid)):
        suffix = uuid.uuid4().hex[:8]
        branch = f"{build_branch(stem)}-{suffix}"
        tree = worktree.with_name(f"{worktree.name}-{stem.lower()}-{suffix}")
        made = repository.git(worktree, "worktree", "add", "-b", branch, str(tree), ref)
        if made.returncode:
            raise SystemExit(f"error: couldn't make a fresh worktree for {stem}: {made.stderr.strip()[-300:]}")
        keep_registered(worktree, tree)
    if tree != worktree and ("human_rules" in state or "owner_rules" in state):
        target = build_state_path(tree, stem)
        target.parent.mkdir(parents=True, exist_ok=True)
        helpers.write_atomic(target, {**(helpers.read_json_file(target) or {}),
                                  "human_rules": state.get("human_rules", state.get("owner_rules")) or []})
    if tree != worktree:
        if unfinished:
            kept = saved.setdefault(previous or mid, [])
            if str(worktree) not in kept:
                kept.append(str(worktree))
            known[str(worktree)] = worktree
        if str(tree) in saved.get(mid, []):
            saved[mid].remove(str(tree))
        routes.update(current=str(tree), saved=saved,
                      sources=sorted(set(routes.get("sources", [])) | {str(worktree), str(tree)}))
        helpers.write_atomic(routes_path, routes)
    preserved = []
    for package, values in saved.items():
        for value in values:
            path = known.get(value)
            if path is None or path == tree:
                continue
            entry = {"work_package": package, "path": str(path),
                     "branch": repository.git(path, "branch", "--show-current").stdout.strip(),
                     "head": repository.head_commit(path), "rebasing": rebasing(path)}
            if entry["rebasing"] and (original := repository.git(path, "rev-parse", "--verify",
                                                                 "ORIG_HEAD")).returncode == 0:
                entry["original_head"] = original.stdout.strip()
            preserved.append(entry)
    if tree != worktree or preserved:
        info = runtime.EMIT_EXTRA.setdefault("worktree", {})
        info.update(path=str(tree), branch=repository.git(tree, "branch", "--show-current").stdout.strip())
        if tree != worktree:
            info.update(how="resumed" if tree == old else "made", previous=str(worktree),
                        previous_head=repository.head_commit(worktree))
        if preserved:
            info["saved"] = preserved
    return tree, saved_worktree_note(mid, [entry for entry in preserved if entry["work_package"] == mid])


ITEM_PROOF = ("builder_result", "evidence")  # what a builder writes on an item


def merged_done(tip_text: str, builder_text: str, base_text: str | None) -> str:
    """A done-when file that is the tip's, with the builder's proof kept: an item's `builder_result` and `evidence`
    where the tip asks the same of that item and has no proof of its own, and a work package the builder started still
    In Progress. The tip's definitions, statuses and records win, because the script and the planner wrote them.
    `base_text` is the copy the branch started from. A work package the branch left as it was there holds no proof of
    the builder's, only what the main branch said then, so the tip's is taken whole: a review or a planner may have
    cleared it since."""
    try:
        tip_doc, mine = json.loads(tip_text), json.loads(builder_text)
        was = {m.get("id"): m for m in json.loads(base_text or "{}").get("work_packages") or []}
        theirs = {m.get("id"): m for m in mine.get("work_packages") or [] if m != was.get(m.get("id"))}
        for m in tip_doc.get("work_packages") or []:
            b = theirs.get(m.get("id"))
            if not b:
                continue
            if m.get("status") == "not_started" and b.get("status") == "in_progress":
                m["status"] = "in_progress"
            items = {i.get("id"): i for i in b.get("items") or []}
            for item in m.get("items") or []:
                old = items.get(item.get("id"))
                same = old and all(old.get(k) == item.get(k) for k in terms.DEFINITION_KEYS if k not in terms.RUN_KEYS)
                if same and item.get("builder_result", "open") == "open" and not item.get("evidence"):
                    item.update({k: old[k] for k in ITEM_PROOF if k in old})
        return tip_text if tip_doc == json.loads(tip_text) else json.dumps(tip_doc, indent=2) + "\n"
    except (json.JSONDecodeError, AttributeError, TypeError):
        return tip_text


def rebasing(tree: Path) -> bool:
    """Whether a rebase is under way in this checkout."""
    for name in ("rebase-merge", "rebase-apply"):
        p = Path(repository.git(tree, "rev-parse", "--git-path", name).stdout.strip())
        if (p if p.is_absolute() else tree / p).exists():
            return True
    return False


def plan_moved(worktree: Path, prof: dict, base: str, ref: str, stem: str, mid: str) -> bool:
    """Whether the main branch changed what this work package is built from: its entry in the done-when file, which a
    review changes too, or another of the module's plan files. The module's record and log say nothing new to build,
    and other modules' files change many times an hour."""
    folder = f"{prof['plans'].rstrip('/')}/{stem}/"
    done, record, log = (folder + layout.MODULE_FILES[k] for k in ("done", "record", "log"))

    def entry(at: str) -> dict | None:
        try:
            doc = json.loads(repository.show(worktree, at, done) or "{}")
            return next((m for m in doc.get("work_packages") or [] if m.get("id") == mid), None)
        except (ValueError, AttributeError):
            return None
    changed = set(repository.git(worktree, "diff", "--name-only", base, ref, "--", folder).stdout.splitlines())
    return bool(changed - {done, record, log}) or done in changed and entry(base) != entry(ref)


def catch_up(worktree: Path, prof: dict, ref: str, stem: str, mid: str) -> dict:
    """Rebases a clean worktree whose branch has its own commits onto the main branch's tip, when the tip has changed
    this work package's plan since they parted, so a builder never resumes against a plan a planner has replaced. Any
    other change waits for the builder's merge, which rebases anyway. A conflict in
    the plans folder is settled for the tip: its definitions and records, with the builder's proof kept on items whose
    definitions didn't change (`merged_done`) and both sides' LOG.md entries kept. A conflict anywhere else is the
    builder's to settle, so the rebase is undone and the worktree left as it was, except a handoff committed before
    2.6.0, where the builder's own copy wins over the copy the script merged when the work package was blocked. Returns what happened, for the result line: {}
    when there was nothing to do."""
    if repository.git(worktree, "status", "--porcelain").stdout.strip() or repository.is_ancestor(worktree, ref,
                                                                                                  "HEAD") \
            or repository.is_ancestor(worktree, "HEAD", ref):
        return {}
    base = repository.git(worktree, "merge-base", "HEAD", ref).stdout.strip()
    plans = prof["plans"].rstrip("/") + "/"
    changed = [f for f in repository.git(worktree, "diff", "--name-only", base, ref, "--",
                                         plans).stdout.splitlines() if f]
    if not base or not changed or not plan_moved(worktree, prof, base, ref, stem, mid):
        return {}
    before = repository.head_commit(worktree)
    # Conflict resolution can replace obsolete plan text. Keep that text and its commits reachable.
    backup = f"refs/orchestrate/saved-builds/{before}"
    saved = repository.git(worktree, "update-ref", backup, before)
    if saved.returncode:
        return {"result": "left", "head": before, "why": f"couldn't save the old branch tip: {saved.stderr.strip()}"}
    env = {**os.environ, "GIT_EDITOR": "true", "LC_ALL": "C"}
    rebase = lambda *args: subprocess.run(["git", "-C", str(worktree), *repository.ident(worktree), "rebase", *args],
                                          capture_output=True, text=True, env=env)
    try:
        result = settle_rebase(worktree, prof, ref, base, before, changed, rebase)
        if result.get("result") == "rebased":
            result["saved_ref"] = backup
        return result
    except (UnicodeDecodeError, OSError, subprocess.SubprocessError) as e:  # a binary plan file, say
        return {"result": "left", "head": before, "why": f"the script couldn't settle the rebase: {e}"[:300]}
    finally:
        if rebasing(worktree):  # whatever stopped it, the builder never resumes in a half-done rebase
            rebase("--abort")


def settle_rebase(worktree: Path, prof: dict, ref: str, base: str, before: str, changed: list[str],
                  rebase) -> dict:
    """The rebase `catch_up` describes, from its first step to its result. `catch_up` aborts it if this stops early."""
    plans = prof["plans"].rstrip("/") + "/"
    handoff = lambda f: f.startswith(prof["evidence"].rstrip("/") + "/") and f.endswith("-handoff.md")
    r, settled = rebase(ref), set()
    for _ in range(500):
        if not rebasing(worktree):
            break
        conflicts = [f for f in repository.git(worktree, "diff", "--name-only",
                                               "--diff-filter=U").stdout.splitlines() if f]
        if any(not f.startswith(plans) and not handoff(f) for f in conflicts):
            rebase("--abort")
            return {"result": "left", "head": before, "conflicts": conflicts[:20],
                    "why": "the builder's branch conflicts with the main branch's tip outside the plans folder, which "
                           "is the builder's to settle; it rebases when it merges"}
        if not conflicts:  # stopped for something other than a conflict
            break
        for f in conflicts:
            stage = lambda n: repository.git(worktree, "show", f":{n}:{f}")
            tip_side, builder_side = stage(2), stage(3)
            if handoff(f) and builder_side.returncode == 0:
                text = builder_side.stdout
            elif tip_side.returncode != 0:  # the tip deleted it
                repository.git(worktree, "rm", "-q", "--", f)
                continue
            elif f.endswith("/" + layout.MODULE_FILES["done"]) and builder_side.returncode == 0:
                text = merged_done(tip_side.stdout, builder_side.stdout, stage(1).stdout)
            elif f.endswith("/" + layout.MODULE_FILES["log"]) and builder_side.returncode == 0:
                with tempfile.TemporaryDirectory() as tmp:
                    paths = [Path(tmp) / n for n in ("tip", "base", "builder")]
                    for path, n in zip(paths, (2, 1, 3)):
                        path.write_text(stage(n).stdout if stage(n).returncode == 0 else "")
                    text = subprocess.run(["git", "merge-file", "--union", "-p", *map(str, paths)],
                                          capture_output=True, text=True).stdout
            else:
                text = tip_side.stdout
            (worktree / f).write_text(text)
            repository.git(worktree, "add", "--", f)
            settled.add(f)
        r = rebase("--continue")
        if r.returncode != 0 and "nothing to commit" in (r.stdout + r.stderr):
            r = rebase("--skip")
    else:
        rebase("--abort")
        return {"result": "left", "head": before, "why": "the rebase didn't finish"}
    if rebasing(worktree) or not repository.is_ancestor(worktree, ref, "HEAD"):
        rebase("--abort")
        return {"result": "left", "head": before, "why": (r.stdout + r.stderr).strip()[-300:]}
    # Git merges a definition the tip changed and proof the builder wrote a few lines apart without a conflict, so
    # each done-when file the tip changed is set again from the tip's copy and the builder's own, as in a conflict.
    for f in changed:
        if f.endswith("/" + layout.MODULE_FILES["done"]) and (worktree / f).is_file():
            mine = repository.git(worktree, "show", f"{before}:{f}")
            theirs = repository.git(worktree, "show", f"{ref}:{f}")
            if mine.returncode == 0 and theirs.returncode == 0:
                text = merged_done(theirs.stdout, mine.stdout, repository.show(worktree, base, f))
                if text != (worktree / f).read_text():
                    (worktree / f).write_text(text)
                    repository.git(worktree, "add", "--", f)
                    settled.add(f)
    if repository.git(worktree, "diff", "--cached", "--quiet").returncode != 0:
        repository.git(worktree, *repository.ident(worktree), "commit", "--quiet", "-m",
                       "orchestrate: keep the builder's proof against the new plan files")
    return {"result": "rebased", "onto": repository.git(worktree, "rev-parse", "--short", ref).stdout.strip(),
            "from": before[:8], "plan_files": changed[:20], **({"settled": sorted(settled)} if settled else {})}


def own_progress(worktree: Path, seen: int, plans: str) -> tuple[bool, int]:
    """Whether this worktree's HEAD gained a commit of its own (made here or replayed by a rebase) that touches
    anything outside the plans folder, since `seen` reflog entries. Commits a rebase brought in from upstream
    aren't the builder's progress, and they don't appear as commits in this reflog."""
    lines = repository.git(worktree, "reflog", "--format=%H%x09%gs", "HEAD").stdout.splitlines()
    fresh = lines[:max(0, len(lines) - seen)]
    for line in fresh:
        sha, _, subject = line.partition("\t")
        if subject.startswith(("commit", "rebase (pick)", "rebase (continue)", "rebase (reword)", "cherry-pick")):
            names = repository.git(worktree, "show", "--name-only", "--format=", sha).stdout.split()
            if any(not n.startswith(plans.rstrip("/") + "/") for n in names):
                return True, len(lines)
    return False, len(lines)


def build_output_env(tree: Path, prof: dict | None = None, module: str | None = None) -> dict | None:
    """Expose the project's opt-in shared build output to commands, without linking any checkout paths."""
    if prof is None:
        try:
            text = (tree / config.PROFILE_FILE).read_text()
        except OSError:
            return None
        prof = {"build_output": evidence.profile_value(text, "build output")}
    root = prof.get("build_output")
    if not root or root.lower() == "none" or evidence.PLACEHOLDER.search(root):
        return None
    if not module:
        folder = repository.loop_dir(tree)
        if tree.parent == folder / "verify":
            module = tree.name
        elif tree.parent.parent == folder / config.MAIN_CHECKS_DIR:
            module = "main-check-" + tree.parent.name
        else:
            branch = repository.git(tree, "branch", "--show-current").stdout.strip()
            module = branch.removeprefix("build/") if branch.startswith("build/") else "_project"
    leaf = re.sub(r"[^A-Za-z0-9._-]", "_", module).upper()
    if leaf in ("", ".", ".."):
        leaf = "_PROJECT"
    path = (repository.main_checkout(tree) / Path(root).expanduser() / leaf).resolve()
    path.mkdir(parents=True, exist_ok=True)
    return {**os.environ, "ORCHESTRATE_BUILD_OUTPUT": str(path)}
