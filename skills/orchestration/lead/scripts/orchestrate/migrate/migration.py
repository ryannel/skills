"""Migrating a project's plan files, branches and local files to the current layout."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import subprocess
import tempfile
from pathlib import Path

from orchestrate import config
from orchestrate import terms
from orchestrate import helpers
from orchestrate import commandline
from orchestrate import repository
from orchestrate.plans import layout
from orchestrate import evidence
from orchestrate.plans import old_names
from orchestrate import settings
from orchestrate import locks
from orchestrate import holds
from orchestrate import registry
from orchestrate.merge import checkouts
from orchestrate.merge import landing
from orchestrate import adoption


def upstream_changes(worktree: Path, old_base: str, own: int) -> dict:
    """The files the rebase brought in from the main branch, so the builder takes again only the captures they can
    change. The script's own run of the checks on the merged tip is the proof of record for Automated Checks. In Thrum
    builders re-ran every proof after each merge, and one builder's evidence came from before a rebase that changed
    the camera. The new base is HEAD less the builder's own commits, which the rebase kept on top."""
    if not old_base or own <= 0:
        return {}
    new_base = repository.git(worktree, "rev-parse", "--verify", "--quiet", f"HEAD~{own}").stdout.strip()
    if not new_base or new_base == old_base:
        return {"upstream": "the main branch hadn't moved, so nothing new came in"}
    paths = repository.git(worktree, "diff", "--name-only", old_base, new_base).stdout.split()
    shown = paths[:60]
    return {"upstream": f"the rebase brought in {len(paths)} changed files from {old_base[:12]}..{new_base[:12]}; "
                        "the script runs every check on the merged tip after your turn, so take again only the "
                        "captures for inspected items that these could change",
            "upstream_files": shown + ([f"... and {len(paths) - len(shown)} more"] if len(paths) > len(shown) else [])}


def split_log(text: str) -> tuple[str, str]:
    """(a plan without its `## Log` section, the section's lines). The section runs to the next `#` or `##` heading."""
    kept, log, inside = [], [], False
    for line in text.splitlines(keepends=True):
        if re.match(r"^##\s+Log\s*$", line, re.IGNORECASE):
            inside = True
            continue
        if inside and re.match(r"^#{1,2}\s", line):
            inside = False
        (log if inside else kept).append(line)
    return "".join(kept).rstrip("\n") + "\n", "".join(log).strip("\n")


def migration_audit(done: dict, rel: str):
    def note(old: str, new: str):
        if old != new:
            changes = done.setdefault("rewrites", {}).setdefault(rel, {})
            label = f"{old} → {new}"
            changes[label] = changes.get(label, 0) + 1
    return note


def migration_unresolved(done: dict, rel: str):
    def note(reference, old, candidates):
        entries = done.setdefault("unresolved_ids", {}).setdefault(rel, [])
        entry = {"reference": reference, "id": old, "modules": sorted(filter(None, candidates))}
        if entry not in entries:
            entries.append(entry)
    return note


def migrate_tree(tree: Path, prof: dict, to: str | None, done: dict, moving_evidence: str | None = None) -> list[str]:
    """Moves the plans in a checkout from the flat layout into a folder per module, splits each plan's `## Log` into
    LOG.md, and with `to` moves the whole plans folder there and rewrites the Plans line. Updates the settings,
    plans and records to current names, keeping matching definitions and design hashes current. Returns every path
    written or removed, and fills `done` with what it did."""
    plans, paths = prof["plans"], []
    moved_plans = {}
    legacy_names = bool(layout.flat_modules(tree, plans) or old_names.old_names_here(tree, plans, words=False))
    repair_ids = legacy_names or id_repair_pending(tree)
    rewrite_words = old_names.word_migration_pending(tree, legacy_names)
    project_words = rewrite_words and legacy_names and not old_names.has_migration(tree, old_names.MIGRATE_3_0_SUBJECT)
    fix_anchors = legacy_names or repair_ids or anchor_repair_pending(tree)
    if repair_ids or fix_anchors:
        done["id_repair"] = True

    def note(rel: str):
        return migration_audit(done, rel)

    def move(src: str, dst: str) -> None:
        if (tree / dst).exists():
            raise SystemExit(f"error: can't move {src} to {dst}, which already exists; move or merge it by hand first")
        (tree / dst).parent.mkdir(parents=True, exist_ok=True)
        os.rename(tree / src, tree / dst)
        paths.extend([src, dst])
        moved_plans[src] = dst

    def current_path(path):
        while isinstance(path, str) and path in moved_plans:
            path = moved_plans[path]
        return path

    for stem in layout.flat_modules(tree, plans):
        for pattern, filename in adoption.FLAT_NAMES:
            if (tree / plans / pattern.format(stem)).is_file():
                move(f"{plans}/{pattern.format(stem)}", f"{plans}/{stem}/{filename}")
        done.setdefault("modules", []).append(stem)
        plan = tree / layout.plan_rel(prof, stem)
        if plan.is_file():
            kept, log = split_log(plan.read_text())
            if log:
                plan.write_text(kept)
                path = tree / layout.log_rel(prof, stem)
                earlier = path.read_text().rstrip("\n") if path.exists() else f"# {stem} log"
                path.write_text(f"{earlier}\n\n{log}\n")
                paths.extend([layout.plan_rel(prof, stem), layout.log_rel(prof, stem)])
                done.setdefault("logs_split", []).append(stem)
    if to and to != plans:
        listed = repository.git(tree, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--",
                                plans + "/").stdout
        for rel in sorted(n for n in listed.split("\0") if n and (tree / n).exists()):
            move(rel, to + rel[len(plans):])
        profile_path = tree / config.PROFILE_FILE
        before = profile_path.read_text() if profile_path.exists() else ""
        if evidence.profile_value(before, "plans") or to != settings.PROFILE_FIELDS["plans"]:
            profile_path.write_text(settings.set_plans_line(before, to))
            paths.append(config.PROFILE_FILE)
        done["plans"] = to
    settings_file = tree / config.PROFILE_FILE
    now_plans = {**prof, "plans": to or plans}
    root = tree / now_plans["plans"]
    if (old := root / old_names.OLD_VISION).is_file():
        src = str(old.relative_to(tree))
        dst = layout.project_file(now_plans, "vision")
        move(src, dst)
        note(dst)(src, dst)
        done.setdefault("renamed", []).append(dst)
    stems = layout.modules_here(tree, now_plans)
    for stem in stems:
        if (root / stem / layout.OLD_RECORD).is_file():
            move(f"{now_plans['plans']}/{stem}/{layout.OLD_RECORD}", layout.record_rel(now_plans, stem))
            done.setdefault("renamed", []).append(layout.record_rel(now_plans, stem))

    known_paths = {src: current_path(src) for src in moved_plans}
    moved_files = re.compile(r"(?<![\w./-])(?:" + "|".join(map(re.escape, known_paths)) +
                             r")(?=$|[\s`'\x22)\]#])") if known_paths else None
    evidence_paths = re.compile(rf"(?<![\w./-]){re.escape(moving_evidence)}/([\w.-]+)/"
                                r"([MW]\d+)(?=$|[./\s#)`'\x22-])") if moving_evidence else None

    def move_paths(text: str, note) -> str:
        def plan_path(match):
            old = match[0]
            note(old, known_paths[old])
            return known_paths[old]

        def evidence_path(match):
            if old_names.work_package_id(match[2]) not in ids.get(match[1].upper(), ()):
                return match[0]
            new = f"{evidence.EVIDENCE_DEFAULT}/{match[1]}/{old_names.work_package_id(match[2])}"
            note(match[0], new)
            return new

        if moved_files:
            text = moved_files.sub(plan_path, text)
        if evidence_paths:
            text = evidence_paths.sub(evidence_path, text)
        return text

    if settings_file.exists():
        before = settings_file.read_text()
        renamed = old_names.rename_labels(before)
        # The Purpose line may name a custom document. Move only the standard path.
        purpose = f"{plans}/{old_names.OLD_VISION}"
        vision = layout.project_file(now_plans, "vision")
        renamed, count = re.subn(rf"(?m)^(\s*[-*]\s*\*\*Purpose:\*\*[ \t]*`?){re.escape(purpose)}(?=[`\s]|$)",
                                 rf"\g<1>{vision}", renamed)
        if count:
            note(config.PROFILE_FILE)(purpose, vision)
        if project_words:
            renamed = old_names.migrate_plan_words(renamed, config.PROFILE_FILE, now_plans["plans"],
                                                   note(config.PROFILE_FILE),
                                                   project_words=True)
        if renamed != before:
            settings_file.write_text(renamed)
            paths.append(config.PROFILE_FILE)
            done.setdefault("renamed", []).append(config.PROFILE_FILE)
    designs = {}
    ids = old_names.planned_ids(tree, now_plans)
    architecture = root / layout.PROJECT_FILES["architecture"]
    aliases = old_names.plan_id_aliases(architecture.read_text(), ids) if repair_ids and architecture.is_file() else {}
    texts = [p for p in old_names.module_plan_texts(root) if p.suffix == ".md"]
    if repair_ids or to:
        texts.extend(root / layout.PROJECT_FILES[kind] for kind in ("architecture", "vision"))
    if project_words:
        texts.append(root / layout.PROJECT_FILES["glossary"])
    for path in sorted(texts):
        if path.is_symlink() or not path.is_file():
            continue
        rel = str(path.relative_to(tree))
        before = path.read_text()
        scope = "" if path.parent == root else path.parent.name.upper()
        after = before
        if legacy_names:
            after = old_names.plan_links_3(after, rel, now_plans, ids, note(rel))
            if path.name == "PLAN.md":
                after = old_names.migrate_plan_headings(after, note(rel))
        if repair_ids:
            after = old_names.migrate_plan_text(after, scope, ids, aliases, note(rel), migration_unresolved(done, rel),
                                                legacy_names=legacy_names, evidence=prof["evidence"])
        if rewrite_words and (scope or project_words):
            after = old_names.migrate_plan_words(after, rel, now_plans["plans"], note(rel), project_words=project_words)
        if after != before:
            path.write_text(after)
            paths.append(rel)
            done.setdefault("renamed", []).append(rel)
            designs[rel] = (helpers.text_hash(before), helpers.text_hash(after))
    if fix_anchors:
        for rel, (before, after) in old_names.repair_anchors(tree, now_plans, note).items():
            paths.append(rel)
            done.setdefault("renamed", []).append(rel)
            designs[rel] = (designs[rel][0] if rel in designs else helpers.text_hash(before), helpers.text_hash(after))
    for stem in stems:
        doc_path, rec_path = tree / layout.done_rel(now_plans, stem), tree / layout.record_rel(now_plans, stem)
        try:
            old_doc = json.loads(doc_path.read_text())
            old_rec = json.loads(rec_path.read_text()) if rec_path.exists() else None
        except json.JSONDecodeError:
            continue
        doc_rel, rec_rel = layout.done_rel(now_plans, stem), layout.record_rel(now_plans, stem)
        def rewrite_done(value, field):
            value = move_paths(value, note(doc_rel))
            if repair_ids:
                value = old_names.migrate_plan_text(value, stem.upper(), ids, aliases, note(doc_rel),
                                                    migration_unresolved(done, doc_rel), legacy_names=legacy_names,
                                                    evidence=prof["evidence"], check=field == "check")
            if rewrite_words:
                value = old_names.migrate_plan_words(value, doc_rel, now_plans["plans"], note(doc_rel),
                                                     project_words=project_words)
            return value

        new_doc = old_names.map_done_text(old_names.upgrade_doc(old_doc, note=note(doc_rel)), rewrite_done)
        if new_doc != old_doc:
            helpers.write_json(doc_path, new_doc)
            paths.append(layout.done_rel(now_plans, stem))
            done.setdefault("renamed", []).append(layout.done_rel(now_plans, stem))
        if old_rec is not None:
            new_rec = old_names.upgrade_record(old_rec, old_doc, new_doc, prof["evidence"] if legacy_names else "",
                                               note(rec_rel))
            for entry in (new_rec.get("work_packages") or {}).values():
                stamp = entry.get("authorised") if isinstance(entry, dict) else None
                if isinstance(stamp, dict) and isinstance(stamp.get("files"), list):
                    files = [current_path(p) for p in stamp["files"]]
                    for old, new in zip(stamp["files"], files):
                        note(rec_rel)(old, new)
                    stamp["files"] = files
            design = designs.get(layout.design_rel(now_plans, stem))
            if design and (new_rec.get("design") or {}).get("hash") == design[0]:
                new_rec["design"]["hash"] = design[1]
            if new_rec != old_rec:
                helpers.write_json(rec_path, new_rec)
                paths.append(layout.record_rel(now_plans, stem))
                done.setdefault("renamed", []).append(layout.record_rel(now_plans, stem))
    tracked = set(repository.git(tree, "ls-files", "-z", "--", *paths).stdout.split("\0")) if paths else set()
    # a file moved twice (into its folder, then with the folder) passed through a path that never existed in git
    return [p for p in dict.fromkeys(paths) if (tree / p).exists() or p in tracked]


def id_repair_pending(tree: Path) -> bool:
    return migrated_before_id_repair(tree) and not (
        old_names.has_migration(tree, old_names.MIGRATE_3_0_2_SUBJECT) or old_names.has_migration(tree,
                                                                                                  old_names.MIGRATE_SUBJECT))


def anchor_repair_pending(tree: Path) -> bool:
    """Plans migrated before 3.0.3 kept links to the headings and the vision and scope document the renames moved."""
    return (migrated_before_id_repair(tree) or old_names.has_migration(tree,
                                                                       old_names.MIGRATE_3_0_2_SUBJECT)) and not old_names.has_migration(
        tree, old_names.MIGRATE_SUBJECT)


def migrated_before_id_repair(tree: Path) -> bool:
    return old_names.has_migration(tree, old_names.MIGRATE_3_0_1_SUBJECT) or old_names.has_migration(tree,
                                                                                                     old_names.MIGRATE_3_0_SUBJECT)


def old_names_in_tree(tree: Path) -> tuple[list[str], dict]:
    """(what in a checkout still uses the flat layout or the names from before 2.0, one phrase each; the settings
    as `migrate` reads them there)."""
    p = settings.profile(tree, missing_ok=True, flat_ok=True, old_ok=True)
    flat = [f"{p['plans']}/{s}-DONE.json (the flat layout)" for s in layout.flat_modules(tree, p["plans"])]
    return flat + old_names.old_names_here(tree, p["plans"]), p


def validate_migration(tree: Path, done_with) -> None:
    """Check the rewritten checkout before making a commit or moving evidence or refs."""
    remaining, _ = old_names_in_tree(tree)
    if remaining:
        done_with("FAILED", 1, detail="migration left old names in the rewritten plans and stopped before committing",
                  problems=remaining)


def worktrees_on_old_names(worktree: Path) -> list[dict]:
    """Every worktree of the repository whose files still use the flat layout or the names from before 2.0, each
    with the `migrate --branch` command that brings it over. The script's own checkouts aren't listed."""
    own = repository.loop_dir(worktree)
    blocks = repository.git(worktree, "worktree", "list", "--porcelain").stdout.split("\n\n")
    out = []
    for block in blocks:
        lines = block.splitlines()
        path = next((Path(l[len("worktree "):]) for l in lines if l.startswith("worktree ")), None)
        if path is None or "bare" in lines or not path.is_dir() or own in path.resolve().parents:
            continue
        branch = next((l[len("branch refs/heads/"):] for l in lines if l.startswith("branch refs/heads/")), None)
        try:
            found, _ = old_names_in_tree(path)
        except SystemExit:  # settings there that can't be read: `run` names the problem itself
            continue
        if found:
            out.append({"worktree": str(path), "branch": branch or "a detached HEAD", "old_names": found[:3],
                        "command": commandline.loop_cmd("migrate", "--branch", "--worktree", str(path))})
    return out


def bring_up(worktree: Path, prof: dict, ref: str) -> str:
    """Fast-forwards a clean worktree that's behind `ref`, and says what became of it: fast-forwarded, or left as it
    was and why, naming `migrate --branch` for commits of its own still on the old names."""
    if repository.git(worktree, "status", "--porcelain").stdout.strip():
        return "left as it was, because it has uncommitted changes; fast-forward it once they're dealt with"
    if repository.is_ancestor(worktree, "HEAD", ref):
        if repository.git(worktree, "merge", "--ff-only", "--quiet", ref).returncode == 0:
            return f"fast-forwarded to {repository.base_ref(prof)}"
        return "left as it was"
    if old_names_in_tree(worktree)[0]:
        return ("left as it was: it has commits of its own on the old names, so bring them over with "
                f"`{commandline.loop_cmd('migrate', '--branch', '--worktree', str(worktree))}`")
    return f"left as it was: it has commits of its own, so rebase it onto {repository.base_ref(prof)}"


def branch_module(worktree: Path, prof: dict, ref: str, start: str, end: str) -> str | None:
    """The module a builder's worktree is for: the one its run state names, else the one whose files its own
    commits (from `start` to `end`, in the new names) changed. None when that isn't one module."""
    at_tip = {m.upper(): m for m in layout.modules_at(worktree, prof, ref)}
    state = Path(repository.git(worktree, "rev-parse", "--absolute-git-dir").stdout.strip()) / "orchestrate"
    # a linked worktree's own state; the main one's is shared
    if Path(repository.git_common_dir(worktree)) != state.parent:
        named = {at_tip[p.stem.upper()] for p in state.glob("*.json") if p.stem.upper() in at_tip}
        if len(named) == 1:
            return named.pop()
    touched = {where[0].upper() for rel in repository.git(worktree, "diff", "--name-only", start, end).stdout.split()
               if (where := layout.module_of(prof, rel))}
    found = [at_tip[m] for m in touched if m in at_tip]
    return found[0] if len(found) == 1 else None


def migrate_branch(a: argparse.Namespace, worktree: Path, prof: dict, done_with) -> None:
    """`migrate --branch`: renames a worktree's own commits, made before the main branch was migrated, as `migrate`
    renamed the main branch, then rebases them onto it. Each commit's tree is migrated in a checkout of its own, so the
    rebase replays only the builder's changes, in the new names, and meets no conflict in a file the renames
    changed. It holds only the module's run lock, so other modules' runs carry on."""
    wt = str(worktree)
    try:
        ref = repository.tip(worktree, prof)
        scratch_name = "_migrate-" + hashlib.sha1(wt.encode()).hexdigest()[:10]
        scratch = checkouts.verify_tree(worktree, scratch_name, ref)
    except helpers.TipError as e:
        done_with("FAILED", 1, detail=str(e))
    at_tip, tip_prof = old_names_in_tree(scratch)
    if at_tip or id_repair_pending(scratch) or anchor_repair_pending(scratch):
        checkouts.drop_tree(worktree, scratch_name)
        pending = ("; ".join(at_tip[:3]) if at_tip else "its plan IDs still need the 3.0.2 repair"
                   if id_repair_pending(scratch) else "its links to renamed headings still need the 3.0.3 repair")
        done_with("REFUSED", 1, problems=[
            f"{repository.base_ref(prof)} still needs migration ({pending}). --branch brings a worktree over once the "
            f"main "
            "branch has been migrated, so migrate that first"],
            next=commandline.next_cmd(commandline.loop_cmd("migrate", "--worktree", wt), "lead",
                                      "migrate the main branch first; it waits until no run is working in the "
                                      "repository"))
    if dirty := repository.git(worktree, "status", "--porcelain").stdout.strip():
        done_with("REFUSED", 1, problems=[f"{wt} has uncommitted changes ({dirty[:200]}). Its builder commits them, "
                                          "or you set them aside with `git stash`, before its commits are renamed"])
    was = repository.head_commit(worktree)
    base = repository.git(worktree, "merge-base", "HEAD", ref).stdout.strip()
    if not base:
        done_with("FAILED", 1, detail=f"{wt} shares no history with {repository.base_ref(prof)}")
    if repository.git(worktree, "rev-list", "--merges", f"{base}..HEAD").stdout.strip():
        done_with("REFUSED", 1, problems=[
            f"{wt} has merge commits of its own since it left {repository.base_ref(prof)}, and --branch renames a "
            f"straight line "
            "of commits. Its builder rebases them into one line first"])
    own = repository.git(worktree, "rev-list", "--reverse", f"{base}..HEAD").stdout.split()
    if not own:
        checkouts.drop_tree(worktree, scratch_name)
        done_with("NOTHING", detail="this worktree has no commits of its own, so there is nothing to rename",
                  worktree=bring_up(worktree, prof, ref))
    trees, did = [], {}
    for c in [base, *own]:
        repository.git(scratch, "checkout", "--quiet", "--force", "--detach", c)
        repository.git(scratch, "clean", "-ffdq")
        here = settings.profile(scratch, missing_ok=True, flat_ok=True, old_ok=True)
        migrate_tree(scratch, here, tip_prof["plans"] if here["plans"] != tip_prof["plans"] else None, did)
        validate_migration(scratch, done_with)
        repository.git(scratch, "add", "-A")
        trees.append(repository.git(scratch, "write-tree").stdout.strip())
    checkouts.drop_tree(worktree, scratch_name)
    if not did.get("id_repair") and all(t == repository.git(worktree, "rev-parse", f"{c}^{{tree}}").stdout.strip()
                                        for c, t in zip([base, *own], trees)):
        done_with("NOTHING", detail="this worktree's commits already use the current layout and names",
                  worktree=bring_up(worktree, prof, ref))

    def commit(tree: str, parent: str, source: str | None) -> str:
        if source is None:
            message = f"orchestrate: {base[:12]} in the current layout and names, for migrate --branch\n\n{terms.TRAILER}\n"
            env = os.environ
        else:
            name, email, date, message = repository.git(worktree, "log", "-1", "--format=%an%x00%ae%x00%aI%x00%B",
                                                        source).stdout.split("\x00", 3)
            env = {**os.environ, "GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email, "GIT_AUTHOR_DATE": date}
        r = subprocess.run(["git", "-C", wt, *repository.ident(worktree), "commit-tree", tree, "-p", parent, "-F", "-"],
                           input=message, capture_output=True, text=True, env=env)
        if r.returncode != 0:
            done_with("FAILED", 1, detail=f"couldn't write a renamed commit: {r.stderr.strip()[-300:]}")
        return r.stdout.strip()

    renamed_base = last = commit(trees[0], base, None)
    for c, t in zip(own, trees[1:]):
        last = commit(t, last, c)
    if module := getattr(a, "module", None):
        stem = next((m for m in layout.modules_at(worktree, tip_prof, ref) if m.upper() == module.upper()), None)
        if not stem:
            done_with("REFUSED", 1, problems=[f"{module} isn't a module at {repository.base_ref(prof)}"])
    else:
        stem = branch_module(worktree, tip_prof, ref, renamed_base, last)
    if not stem:
        done_with("REFUSED", 1, problems=[f"the script can't tell which module {wt} builds, so it can't hold that "
                                          "module's run lock. Name it with --module"])
    if not registry.run_lock(worktree, stem.upper()):
        who = registry.run_holder_info(worktree, stem.upper())
        done_with("REFUSED", 1, problems=[f"a run holds {stem}{locks.holder_text(who)}, and its builder may be working "
                                          f"in "
                                          f"{wt}. Its commits are renamed while nothing is"],
                  next=commandline.next_cmd(commandline.loop_cmd("pause", "--module", stem, "--worktree", wt), "lead",
                                            f"stop {stem}'s run, then run migrate --branch again; other modules' runs "
                                            f"carry on",
                                            then=commandline.loop_cmd("migrate", "--branch", "--worktree", wt,
                                                                      "--module", stem)))
    if repository.head_commit(worktree) != was or repository.git(worktree, "status", "--porcelain").stdout.strip():
        done_with("REFUSED", 1, problems=[f"{wt} changed while its commits were being renamed; run this again"])
    if (r := repository.git(worktree, "reset", "--quiet", "--keep", last)).returncode != 0:
        done_with("FAILED", 1, detail=f"couldn't move {wt} to its renamed commits: {r.stderr.strip()[-300:]}")
    log = repository.git(worktree, "log", "--first-parent", "--format=%H%x00%P%x00%s",
                         f"{base}..{ref}").stdout.splitlines()
    migration = next(((h, parents.split()[0]) for h, parents, subject in (l.split("\x00", 2) for l in log)
                      if subject.startswith(old_names.MIGRATE_SUBJECTS) and parents), None)

    def rebase_onto(target: str) -> list[str]:
        """Rebases the renamed commits onto `target`: the files that conflicted, after aborting, or none."""
        if repository.git(worktree, *repository.ident(worktree), "rebase", "--quiet", "--onto", target,
                          renamed_base).returncode == 0:
            return []
        conflicts = repository.git(worktree, "diff", "--name-only",
                                   "--diff-filter=U").stdout.split() or ["the same files"]
        repository.git(worktree, "rebase", "--abort")
        return conflicts

    behind = ""
    if conflicts := rebase_onto(ref):
        # The main branch's changes since the migration are an ordinary rebase for the builder's next `merge`. Onto
        # the migration commit itself, only changes made before it can conflict.
        if migration and migration[0] != ref and not rebase_onto(migration[0]):
            behind = (f", onto {migration[0][:12]}, the migration commit, and not the tip: the builder's commits and "
                      f"later commits on {repository.base_ref(prof)} both changed {', '.join(conflicts[:10])}, which "
                      f"the "
                      "builder resolves in its next merge, as in any rebase")
        else:
            repository.git(worktree, "reset", "--quiet", "--keep", was)
            why = (f"the builder's own commits and {repository.base_ref(prof)} both changed "
                   f"{', '.join(conflicts[:10])} since "
                   "the worktree branched, before the migration. The renames didn't cause it, and the worktree is left "
                   "as it was")
            done_with("REFUSED", 1, problems=[why], conflicts=conflicts, **({"next": commandline.next_cmd(
                f"git -C {shlex.quote(wt)} rebase {migration[1][:12]}", "lead",
                f"have the worktree's builder rebase it onto {migration[1][:12]}, the main branch just before the "
                "migration, where both sides still use the old names, and resolve the conflicts there. Then run "
                "migrate --branch again, which then meets none", then=commandline.loop_cmd("migrate", "--branch",
                                                                                           "--worktree", wt))}
                if migration else {}))
    renamed = sorted(set(did.get("renamed", [])) | {f"{tip_prof['plans']}/{m}/" for m in did.get("modules", [])})
    done_with("MIGRATED", module=stem, commit=repository.head_commit(worktree), was=was, commits=len(own),
              renamed=renamed,
              **{k: did[k] for k in ("rewrites", "unresolved_ids") if did.get(k)},
              worktree=f"its {helpers.plural(len(own), 'commit')} renamed and "
              f"rebased{behind or ' onto ' + repository.base_ref(prof)}; "
                       "they have new ids, and `was` is the old HEAD",
              **({"conflicts": conflicts} if behind else {}), **upstream_changes(worktree, base, len(own)),
              next=commandline.next_cmd(commandline.loop_cmd("run", "--module", stem, "--worktree", wt), "lead",
                                        f"the worktree uses the current names now, so {stem}'s builder can carry on"))


def left_behind(behind: list[dict], otherwise: dict | None = None) -> dict:
    """The result fields that name the worktrees still on the old names, with `next` bringing over the first."""
    if not behind:
        return {"next": otherwise} if otherwise else {}
    return {"worktrees_on_old_names": behind, "next": commandline.next_cmd(
        behind[0]["command"], "lead",
        f"{helpers.plural(len(behind), 'worktree')} still {'uses' if len(behind) == 1 else 'use'} the old names, and "
        f"`run` "
        "refuses each until it is brought over. migrate --branch renames a worktree's own commits and rebases them "
        "onto the main branch, holding only its module's run lock, so other modules' runs carry on")}


# After history is rewritten, such as by `git filter-repo` to take old evidence out of it, every commit has a new
# hash, and the records and the run state still name the old ones. A review of a work package whose ready commit is no
# longer on the main branch is INVALID, so `migrate --commit-map` points them all at the new hashes.
COMMIT_MAP_SUBJECT = "orchestrate: point the records at the rewritten history"
FULL_HASH = re.compile(r"(?<![0-9a-f])[0-9a-f]{40}(?![0-9a-f])")


def read_commit_map(path: Path) -> dict[str, str]:
    """Old hash to new, from a map with one `old new` pair a line, as `git filter-repo` writes it. Its header line,
    and a commit the rewrite dropped (all zeros), are left out."""
    pairs = {}
    for line in path.read_text().splitlines():
        parts = line.split()
        if (len(parts) == 2 and all(FULL_HASH.fullmatch(p) for p in parts) and parts[1] != "0" * 40
                and parts[0] != parts[1]):
            pairs[parts[0]] = parts[1]
    return pairs


def remap_hashes(text: str, pairs: dict[str, str]) -> tuple[str, int]:
    """`text` with every full commit hash in `pairs` replaced by its new one, and how many were replaced."""
    count = 0

    def new(m: re.Match) -> str:
        nonlocal count
        if m.group(0) in pairs:
            count += 1
            return pairs[m.group(0)]
        return m.group(0)
    return FULL_HASH.sub(new, text), count


def remap_commits(worktree: Path, prof: dict, map_path: Path, done_with) -> None:
    """Rewrites the commit hashes in every record file, in one commit made as the script, and in the run state under
    the git common dir. The clean checkouts and the working folder are left as they are."""
    try:
        pairs = read_commit_map(map_path)
    except OSError as e:
        done_with("FAILED", 1, detail=f"can't read {map_path}: {e}")
    if not pairs:
        done_with("FAILED", 1, detail=f"{map_path} has no `old new` pairs of full commit hashes")
    folder = repository.loop_dir(worktree)
    busy = [name for name in (p.name[len("run-"):-len(".lock")] for p in folder.glob("run-*.lock"))
            if registry.run_holder(folder, name) not in (None, os.getpid())]
    if busy or not registry.run_lock(worktree, "_plan"):
        done_with("REFUSED", 1, problems=[
            f"a run, review, plan or adopt is running here ({', '.join(busy) or '_plan'}). Stop them first (`runs "
            "--worktree` shows them, `pause` stops them), because a run would write the old hashes back"])
    for name in layout.modules_here(worktree, prof):
        registry.run_lock(worktree, name.upper())
    did = {"records": 0, "hashes": 0}

    def change(t: Path) -> list[str]:
        written = []
        for stem in layout.modules_here(t, prof):
            rel = layout.record_rel(prof, stem)
            if not (t / rel).is_file():
                continue
            text, n = remap_hashes((t / rel).read_text(), pairs)
            if n:
                (t / rel).write_text(text)
                written.append(rel)
                did["records"] += 1
                did["hashes"] += n
        return written

    ok, landed = landing.loop_write(worktree, prof, "_migrate", change, COMMIT_MAP_SUBJECT, take_up_ok=False)
    if not ok:
        done_with("FAILED", 1, detail=landed)
    state = 0
    skip = {"verify", "evidence"}  # clean checkouts, and the working folder, which holds no state
    for path in sorted(folder.rglob("*")):
        rel = path.relative_to(folder)
        if rel.parts[0] in skip or path.is_symlink() or not path.is_file() or path.suffix not in (".json", ".jsonl"):
            continue
        try:
            text, n = remap_hashes(path.read_text(), pairs)
            if n:
                path.write_text(text)
                state += 1
        except (OSError, UnicodeDecodeError):
            continue
    if not did["hashes"] and not state:
        done_with("NOTHING", detail=f"no record or run state names a commit in {map_path}")
    done_with("MIGRATED", **({"commit": landed} if did["records"] else {}), commits_remapped=did["hashes"],
              records=did["records"], state_files=state)


def claim_moves_3(worktree: Path, prof: dict) -> tuple[list, list]:
    """Read both namespaces. A pushed claim may have been taken by another clone since the last fetch."""
    local = repository.git(worktree, "for-each-ref", "--format=%(objectname) %(refname)", terms.HOLDS)
    remote = repository.git(worktree, "ls-remote", prof["remote"],
                            f"{terms.HOLDS}/*") if prof["merge"] == "push" else None

    def moves(output):
        if output is None:
            return []
        if output.returncode:
            raise SystemExit(f"error: can't read claim refs: {output.stderr.strip()}")
        rows = {ref: oid for oid, ref in (line.split() for line in output.stdout.splitlines())}
        pairs = []
        for old, oid in rows.items():
            directory, _, name = old.rpartition("/")
            new = f"{directory}/{old_names.work_package_id(name)}"
            if new != old:
                if new in rows and rows[new] != oid:
                    raise SystemExit(f"error: {old} and {new} hold different claims; resolve them before migrating")
                pairs.append((old, new, oid, new in rows))
        return pairs
    return moves(local), moves(remote)


def migrate_claims_3(worktree: Path, prof: dict, local: list, remote: list) -> None:
    """Rename claims together, guarded by the values read before the migration."""
    if remote:
        args, specs = [], []
        for old, new, oid, exists in remote:
            args.append(f"--force-with-lease={old}:{oid}")
            specs.append(f":{old}")
            if not exists:
                args.append(f"--force-with-lease={new}:")
                specs.append(f"{oid}:{new}")
        # The object of a claim made in another clone may not be here yet.
        fetched = repository.git(worktree, "fetch", "--quiet", prof["remote"], *(old for old, _, _, _ in remote))
        if fetched.returncode:
            raise SystemExit(f"error: couldn't fetch claim refs: {fetched.stderr.strip()}")
        result = repository.git(worktree, "push", "--atomic", *args, prof["remote"], *specs)
        if result.returncode:
            raise SystemExit(f"error: couldn't migrate remote claim refs: {result.stderr.strip()}")
    if local:
        edits = []
        for old, new, oid, exists in local:
            edits += [f"verify {new} {oid}" if exists else f"create {new} {oid}", f"delete {old} {oid}"]
        result = repository.git(worktree, "update-ref", "--stdin", stdin="\n".join(edits) + "\n")
        if result.returncode:
            raise SystemExit(f"error: couldn't migrate local claim refs: {result.stderr.strip()}")
    if remote:
        holds.sync_holds(worktree, prof)


def local_names_3(worktree: Path, prof: dict, ids: dict, done: dict | None = None, *, rename_evidence: bool):
    """Yield changes in the shared working folder and script state, including each linked worktree's build state.
    The same scan detects unfinished local work after the main branch has already migrated."""
    evidence_dir = evidence.evidence_root(worktree)
    for module in sorted(evidence_dir.iterdir()) if rename_evidence and evidence_dir.is_dir() else []:
        if module.is_symlink() or not module.is_dir():
            continue
        for path in sorted(module.iterdir()):
            match = old_names.OLD_ID.match(path.name)
            if match and old_names.work_package_id(match[0]) in ids.get(module.name.upper(), ()) and (
                    path.is_dir() or old_names.LEGACY_EVIDENCE_FILE.fullmatch(path.name)):
                dest = path.with_name(old_names.work_package_id(path.name))
                if done is not None:
                    migration_audit(done, str(dest))(path.name, dest.name)
                yield path, dest, None
    # Handoffs and reviews link into the work package folders that the 3.0 renames moved (M7/ to WP7/). Builders
    # read a handoff first, so a link left pointing at the old folder sends them to nothing.
    for module in sorted(evidence_dir.iterdir()) if evidence_dir.is_dir() else []:
        if module.is_symlink() or not module.is_dir():
            continue
        for path in sorted(module.glob("*.md")):
            if path.is_symlink() or not path.is_file():
                continue
            try:
                before = path.read_text()
            except (OSError, UnicodeDecodeError):
                continue
            after = evidence_links_3(before, path, evidence_dir, prof["evidence"])
            if after != before:
                if done is not None:
                    migration_audit(done, str(path))("links to old work package folders", "WP folders")
                yield path, path, after
    common = Path(repository.git_common_dir(worktree))
    for folder in [repository.loop_dir(worktree), *sorted(common.glob("worktrees/*/orchestrate"))]:
        if not folder.is_dir():
            continue
        for root, dirs, files in os.walk(folder):
            if Path(root) == folder:
                dirs[:] = [d for d in dirs if d not in ("verify", "evidence", "checks", "logs")]
            for name in sorted(files):
                path = Path(root) / name
                if path.is_symlink() or path.suffix not in (".json", ".jsonl"):
                    continue
                try:
                    before = path.read_text()
                except FileNotFoundError:
                    continue
                except UnicodeDecodeError:
                    continue
                result_file = path.parent == folder / "results"
                dest = path.with_name(old_names.result_filename_3(name)) if result_file else path
                note = migration_audit(done, str(dest)) if done is not None else None
                if note and dest != path:
                    note(name, dest.name)
                lines = before.splitlines(keepends=True) if path.suffix == ".jsonl" else [before]
                after = []
                for line in lines:
                    try:
                        old = json.loads(line)
                    except ValueError:
                        after.append(line)
                        continue
                    new = old_names.stored_names_3(old, evidence=prof["evidence"] if rename_evidence else "",
                                                   state=True, note=note)
                    after.append(line if old == new else json.dumps(new, indent=None if path.suffix == ".jsonl" else 2) + "\n")
                text = "".join(after)
                if dest != path or text != before:
                    yield path, dest, text if text != before else None


def evidence_links_3(text: str, path: Path, evidence: Path, setting: str) -> str:
    """Point a working-folder document's broken links into renamed work package folders (M7/ to WP7/), when the
    renamed path exists. Links that resolve already, or that the rename doesn't fix, stay as they are."""
    setting = setting.rstrip("/")

    def renamed(rest: str) -> str:
        return "/".join(old_names.work_package_id(part) if old_names.OLD_ID.fullmatch(part)
                        or old_names.LEGACY_EVIDENCE_FILE.fullmatch(part)
                        else part for part in rest.split("/"))

    def target(m: re.Match) -> str:
        dest = m.group(3)
        if re.match(r"^[a-z][a-z0-9+.-]*:", dest, re.I) or dest.startswith("#"):
            return m.group(0)
        where, sep, anchor = dest.partition("#")
        if setting and where.startswith(setting + "/"):
            base, rest, prefix = evidence, where[len(setting) + 1:], setting + "/"
        elif not where.startswith("/"):
            base, rest, prefix = path.parent, where, ""
        else:
            return m.group(0)
        new = renamed(rest)
        if new == rest or (base / rest).exists() or not (base / new).exists():
            return m.group(0)
        return f"{m[1]}[{m[2]}]({prefix}{new}{sep}{anchor}{m[4] or ''})"

    return old_names.LINK.sub(target, text)


def migrate_local_files_3(changes: list) -> None:
    for path, dest, text in changes:
        if text is not None:
            # Result times drive reports. Keep them and the permissions of private state files.
            st = path.stat()
            with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as handle:
                tmp = Path(handle.name)
                try:
                    handle.write(text)
                    handle.flush()
                    os.chmod(tmp, st.st_mode)
                    os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
                    os.replace(tmp, path)
                finally:
                    tmp.unlink(missing_ok=True)
        if dest != path:
            path.rename(dest)


def rename_milestones_tree(tree: Path, prof: dict, names: dict, done: dict) -> list[str]:
    """Rename milestone IDs in the vision and scope document, the glossary, the module list and every module's design,
    plan and done-when file, re-stamping each record's design hash and definitions so the rename alone never reads
    as a planner's change. Logs, records and evidence keep the old IDs, as history."""
    root, paths, designs = tree / prof["plans"], [], {}
    texts = [p for p in old_names.module_plan_texts(root) if p.suffix == ".md"]
    texts += [root / layout.PROJECT_FILES[kind] for kind in ("vision", "glossary", "architecture")]
    for path in sorted(texts):
        if path.is_symlink() or not path.is_file():
            continue
        rel = str(path.relative_to(tree))
        before = path.read_text()
        after = old_names.rename_milestones_text(before, names, migration_audit(done, rel))
        if after != before:
            path.write_text(after)
            paths.append(rel)
            designs[rel] = (helpers.text_hash(before), helpers.text_hash(after))
    for stem in layout.modules_here(tree, prof):
        doc_path, rec_path = tree / layout.done_rel(prof, stem), tree / layout.record_rel(prof, stem)
        try:
            old_doc = json.loads(doc_path.read_text()) if doc_path.is_file() else None
            rec = json.loads(rec_path.read_text()) if rec_path.is_file() else None
        except json.JSONDecodeError:
            continue
        if old_doc is None:
            continue
        audit = migration_audit(done, layout.done_rel(prof, stem))
        new_doc = old_names.map_done_text(old_doc, lambda value, field: old_names.rename_milestones_text(value, names,
                                                                                                         audit))
        if new_doc != old_doc:
            helpers.write_json(doc_path, new_doc)
            paths.append(layout.done_rel(prof, stem))
        if rec is None:
            continue
        before_rec = json.dumps(rec, sort_keys=True)
        old_wps = {m.get("id"): m for m in old_doc.get("work_packages") or [] if isinstance(m, dict)}
        new_wps = {m.get("id"): m for m in new_doc.get("work_packages") or [] if isinstance(m, dict)}
        for mid, entry in (rec.get("work_packages") or {}).items():
            if isinstance(entry,
                          dict) and mid in old_wps and entry.get("definitions") == old_names.definitions(old_wps[mid]):
                entry["definitions"] = old_names.definitions(new_wps[mid])
        design = designs.get(layout.design_rel(prof, stem))
        if design and (rec.get("design") or {}).get("hash") == design[0]:
            rec["design"]["hash"] = design[1]
        if json.dumps(rec, sort_keys=True) != before_rec:
            helpers.write_json(rec_path, rec)
            paths.append(layout.record_rel(prof, stem))
    return paths
