"""Maintenance commands: rename, migrate, cleanup, main-check and supervise."""
from __future__ import annotations

import argparse
import json
import os
import signal
import time
from pathlib import Path

from orchestrate import config
from orchestrate import helpers
from orchestrate import runtime
from orchestrate import processes
from orchestrate import commandline
from orchestrate import repository
from orchestrate.plans import layout
from orchestrate import titles
from orchestrate import evidence
from orchestrate.plans import old_names
from orchestrate import settings
from orchestrate import locks
from orchestrate import registry
from orchestrate.results import result_files
from orchestrate.merge import checkouts
from orchestrate import building
from orchestrate import main_branch_checks
from orchestrate.merge import landing
from orchestrate import what_next
from orchestrate import cleanup
from orchestrate import supervisor
from orchestrate.results import emit
from orchestrate.migrate import evidence_moves
from orchestrate.migrate import migration
from orchestrate.commands import plan_command


def cmd_rename(a: argparse.Namespace) -> None:
    """Renames milestone IDs across the plans after current agent turns yield."""
    worktree = Path(a.worktree).resolve()
    prof = settings.profile(worktree, strict=True)
    if os.environ.get("ORCHESTRATE_ROLE"):
        raise SystemExit("error: rename can't run inside a session the script started; the lead runs it")
    names = {}
    for pair in a.milestone or []:
        old, sep, new = pair.partition("=")
        old, new = old.strip(), new.strip().removeprefix("milestone/")
        if not sep or not old or not old_names.MILESTONE_SLUG.fullmatch(new):
            raise SystemExit(f"error: --milestone {pair!r} should be OLD=new-slug, such as G4=apple-reconstruction: "
                             "lowercase words joined by hyphens")
        names[old] = new
    if not names:
        raise SystemExit("error: name at least one --milestone OLD=new-slug")
    folder = repository.loop_dir(worktree)
    processes.install_stop()
    request = locks.take_file_lock(folder / "rename.lock")
    if request is None:
        main_branch_checks.own_status("REFUSED", 1, problems=["another milestone rename is already queued"])
    runtime._HELD.append(request)
    registry.loop_register(worktree, "rename", waiting_for="running planners, reviews and builder turns")
    while not registry.run_lock(worktree, registry.PLAN_LOCK):
        if runtime.STOP.is_set():
            main_branch_checks.own_status("PAUSED", 0, reason="stopped while waiting for planners")
        time.sleep(plan_command.PLANNER_POLL_S)
    while registry.module_planners(worktree):
        if runtime.STOP.is_set():
            main_branch_checks.own_status("PAUSED", 0, reason="stopped while waiting for module planners")
        time.sleep(plan_command.PLANNER_POLL_S)
    try:
        modules = {name.upper() for name in layout.modules_at(worktree, prof, repository.tip(worktree, prof))}
    except helpers.TipError as e:
        main_branch_checks.own_status("FAILED", 1, detail=str(e))
    modules.update(p.name[4:-5] for p in folder.glob("run-*.lock") if not p.name.startswith("run-_"))
    for name in sorted(modules):
        while not registry.run_lock(worktree, name):
            if runtime.STOP.is_set():
                main_branch_checks.own_status("PAUSED", 0, reason="stopped while waiting for reviews and builder turns")
            time.sleep(plan_command.PLANNER_POLL_S)
    did: dict = {}

    def change(t):
        did.clear()
        return migration.rename_milestones_tree(t, settings.profile(t, missing_ok=True), names, did)

    pairs = ", ".join(f"{old} to milestone/{new}" for old, new in names.items())
    ok, landed = landing.loop_write(worktree, prof, "_rename", change, f"{old_names.RENAME_SUBJECT}: {pairs}",
                                    take_up_ok=False)
    if not ok:
        main_branch_checks.own_status("FAILED", 1, detail=landed)
    if not did.get("rewrites"):
        main_branch_checks.own_status("NOTHING", 0,
                                      detail="no plan file names those milestones outside paths and links")
    main_branch_checks.own_status("RENAMED", 0, commit=landed, rewrites=did["rewrites"],
                                  detail="logs, records and evidence keep the old IDs as history; files outside the "
                                  "plans folder, "
                      "such as code and design notes, aren't changed")


def cmd_migrate(a: argparse.Namespace) -> None:
    """Updates the plans in a clean checkout of the tip, moving evidence out of git (2.6.0) and updating names
    in the plans, shared working folder, script state and claim refs (3.0). With --branch, brings one worktree's
    own commits over to a main branch already migrated (`migrate_branch`)."""
    worktree = Path(a.worktree).resolve()
    prof = settings.profile(worktree, strict=True, flat_ok=True, old_ok=True)

    def done_with(result: str, code: int = 0, **fields) -> None:
        main_branch_checks.own_status(result, code, **fields)

    if os.environ.get("ORCHESTRATE_ROLE"):
        raise SystemExit("error: migrate can't run inside a session the script started; the lead runs it")
    if getattr(a, "commit_map", None):
        if getattr(a, "branch", False) or getattr(a, "to", None):
            raise SystemExit("error: --commit-map runs on its own, without --branch or --to")
        migration.remap_commits(worktree, prof, Path(a.commit_map), done_with)
    if getattr(a, "branch", False):
        if getattr(a, "to", None):
            raise SystemExit("error: --to moves the main branch's plans folder; --branch follows wherever it went")
        migration.migrate_branch(a, worktree, prof, done_with)
    to = a.to.strip().rstrip("/") if getattr(a, "to", None) else None
    if to and (to.startswith("/") or ".." in Path(to).parts or not to):
        raise SystemExit(f"error: --to {a.to!r} must be a folder inside the repository, such as docs/plans")
    if to and to != prof["plans"] and (to.startswith(prof["plans"] + "/") or prof["plans"].startswith(to + "/")):
        raise SystemExit(f"error: --to {to} is inside {prof['plans']}, or holds it; pick a folder beside it")
    # A main branch already migrated needs no lock: nothing on it changes. In Thrum the lead asked eight times when
    # to stop every run for a migrate that had nothing left to do but name the worktrees left behind.
    try:
        ref = repository.tip(worktree, prof)
        checked = checkouts.verify_tree(worktree, "_migrate-tip", ref)
        at_tip, tip_prof = migration.old_names_in_tree(checked)
        ids = old_names.planned_ids(checked, tip_prof)
        migrated_before_repair = migration.migrated_before_id_repair(checked)
        repair_recorded = old_names.has_migration(checked,
                                                  old_names.MIGRATE_SUBJECT) or old_names.has_migration(checked,
                                                                                                        old_names.MIGRATE_3_0_2_SUBJECT)
        repair_ids = (migrated_before_repair and not repair_recorded) or migration.anchor_repair_pending(checked)
    except helpers.TipError as e:
        done_with("FAILED", 1, detail=str(e))
    checkouts.drop_tree(worktree, "_migrate-tip")
    moving = evidence_moves.evidence_to_move(worktree, ref)
    # An original migration can be interrupted after committing but before moving its local evidence.
    rename_evidence = bool(at_tip or moving or (repair_recorded and not migrated_before_repair))
    local_claims, remote_claims = migration.claim_moves_3(worktree, tip_prof)
    local_changes = (next(migration.local_names_3(worktree, tip_prof, ids, rename_evidence=rename_evidence), None)
                     if not at_tip and not moving else None)
    if not (at_tip or repair_ids or moving or local_changes or local_claims or remote_claims or
            to and to != tip_prof["plans"]):
        here = migration.bring_up(worktree, prof, ref)
        behind = migration.worktrees_on_old_names(worktree)
        evidence_moves.link_worktrees(worktree, evidence.evidence_setting(repository.show(worktree, ref,
                                                                                          config.PROFILE_FILE) or ""))
        done_with("NOTHING",
                  detail=f"the plans at {repository.base_ref(prof)} already have a folder per module and the names "
                                    f"of {config.VERSION}, and the evidence is in the working folder", worktree=here,
                  **migration.left_behind(behind))
    folder = repository.loop_dir(worktree)
    busy = [name for name in (p.name[len("run-"):-len(".lock")] for p in folder.glob("run-*.lock"))
            if registry.run_holder(folder, name) not in (None, os.getpid())]
    if busy or not registry.run_lock(worktree, "_plan"):
        done_with("REFUSED", 1, problems=[
            f"a run, review, plan or adopt is running here ({', '.join(busy) or '_plan'}). migrate moves every "
            "module's files on the main branch, so run it once they've stopped (`runs --worktree` shows them, `pause` "
            "stops them). After that, a worktree left with commits of its own on the old names is brought over with "
            "`migrate --branch`, while the other modules build"])
    for name in {s.upper() for s in layout.flat_modules(worktree, prof["plans"]) + layout.modules_here(worktree, prof)}:
        registry.run_lock(worktree, name)  # nothing starts on a module while its files move
    drift = what_next.folder_drift(worktree, prof["plans"], ref)
    if stranded := drift["uncommitted"] + drift["unmerged"]:
        done_with("REFUSED", 1, problems=[
            f"these plan files here aren't at {repository.base_ref(prof)}: {', '.join(stranded[:10])}. migrate moves "
            f"the files "
            f"at the tip, so set these aside first (`git stash push --include-untracked -- {prof['plans']}`), "
            "migrate, then put them back under their new names"])
    did: dict = {}
    copied, local_changes = {}, []

    def change(t):
        nonlocal copied, local_changes
        did.clear()
        written = migration.migrate_tree(t, settings.profile(t, missing_ok=True, flat_ok=True, old_ok=True), to, did,
                                         moving_evidence=moving)
        if moving:
            written += evidence_moves.migrate_evidence_tree(t, settings.profile(t, missing_ok=True, flat_ok=True,
                                                                                old_ok=True), moving,
                                                            evidence.EVIDENCE_DEFAULT, did)
        migration.validate_migration(t, done_with)
        if moving and not copied:
            copied = evidence_moves.copy_evidence(worktree, ref, moving)
        local_changes = list(migration.local_names_3(worktree, tip_prof, ids, did, rename_evidence=rename_evidence))
        seen, collisions = set(), set()
        for src, dest, _ in local_changes:
            if src != dest and (dest in seen or os.path.lexists(dest)):
                collisions.add(str(dest))
            seen.add(dest)
        if collisions:
            done_with("REFUSED", 1, problems=[f"multiple files would use the same path: {', '.join(sorted(collisions)[:10])}"])
        return list(dict.fromkeys(written))

    if at_tip or repair_ids:
        subject = old_names.MIGRATE_SUBJECT + (f", under {to}" if to else "")
    else:
        subject = f"orchestrate: move the plans under {to}" if to else evidence_moves.EVIDENCE_SUBJECT
    ok, landed = landing.loop_write(worktree, prof, "_migrate", change, subject, take_up_ok=False,
                                    allow_empty=lambda: did.get("id_repair", False))
    if not ok:
        done_with("FAILED", 1, detail=landed)
    migration.migrate_local_files_3(local_changes)
    migration.migrate_claims_3(worktree, tip_prof, local_claims, remote_claims)
    if local_changes or local_claims or remote_claims:
        did["local_files"] = len(local_changes)
        did["claim_refs"] = len({old for old, *_ in local_claims + remote_claims})
    if moving:
        try:
            seen = evidence.moved_evidence(worktree)
            helpers.write_json(repository.loop_dir(worktree) / evidence.EVIDENCE_MOVED_FILE,
                               {"from": sorted(set(seen) | {moving}), "to": evidence.EVIDENCE_DEFAULT,
                                "at": helpers.now()})
        except OSError:
            pass
        did.setdefault("evidence", {"from": moving, "to": evidence.EVIDENCE_DEFAULT}).update(
            **copied, folder=str(evidence.evidence_root(worktree)))
    try:
        # past the migration, to the STATUS.md written after it
        landed_tip = repository.tip(worktree, prof, fetch=False)
    except helpers.TipError:
        landed_tip = landed
    here = migration.bring_up(worktree, prof, landed_tip)
    behind = migration.worktrees_on_old_names(worktree)
    linked = evidence_moves.link_worktrees(worktree, evidence.EVIDENCE_DEFAULT if moving else tip_prof["evidence"])
    if moving:
        did["evidence"]["linked"] = linked
        did["evidence"]["note"] = (
            f"the files stay in git under {moving} until you take them out of history; nothing commits there again, "
            f"because `merge` refuses commits that add or change files under it. Links in plan documents now point "
            f"into {evidence.EVIDENCE_DEFAULT}, which opens through the link in every worktree on this computer but "
            f"not in a "
            "fresh clone")
    if not did:
        done_with("NOTHING",
                  detail=f"the plans at {repository.base_ref(prof)} already have a folder per module and the names "
                                    f"of {config.VERSION}", worktree=here, **migration.left_behind(behind))
    done_with("MIGRATED", commit=landed, plans=did.get("plans", prof["plans"]), modules=did.get("modules", []),
              **({k: did[k] for k in ("local_files", "claim_refs") if k in did}),
              **({"logs_split": did["logs_split"]} if did.get("logs_split") else {}),
              **({"renamed": did["renamed"]} if did.get("renamed") else {}),
              **{k: did[k] for k in ("rewrites", "unresolved_ids") if did.get(k)},
              **({"evidence": did["evidence"]} if did.get("evidence") else {}), worktree=here,
              **migration.left_behind(behind, migrated_next(worktree, did)))


def migrated_next(worktree: Path, did: dict) -> dict:
    """After a migration: a planner for the item definitions that still name the old evidence path, which only a
    planner may change, or else `status`, to see the new layout."""
    naming = (did.get("evidence") or {}).get("definitions_naming_it") or []
    if not naming:
        return commandline.next_cmd(commandline.loop_cmd("status", "--worktree", str(worktree)), "lead",
                                    "see the project in its new layout; STATUS.md is written beside the module folders")
    move = did["evidence"]
    modules = sorted({n.split()[0] for n in naming})
    return commandline.next_cmd(commandline.loop_cmd("plan", "--worktree", str(worktree),
                                                     *commandline.module_args(modules[0] if len(modules) == 1 else None),
                                                     "--kind", "fix", "--task",
                                                     f"The evidence folder moved from {move['from']} to {move['to']}, "
                                                     f"and these items' "
                                                     f"definitions still name the old path: {', '.join(naming[:20])}. "
                                                     f"Point them at the new "
                                                     "one, changing nothing else."), "lead",
                                "item definitions still name the old evidence path, and only a planner changes an item")


def cmd_cleanup(a: argparse.Namespace) -> None:
    """Lists what orchestrate keeps on this computer and could remove, by kind and size, and removes it with --yes."""
    worktree = Path(a.worktree).resolve()
    prof = settings.profile(worktree, missing_ok=True)
    if os.environ.get("ORCHESTRATE_ROLE"):
        raise SystemExit("error: cleanup can't run inside a session the script started; clearing what the build "
                         "keeps is the user's decision")
    applies_only = getattr(a, "apply", False) and not a.yes
    kinds = list(dict.fromkeys(a.kind or (("checkouts",) if applies_only else cleanup.CLEANUP_DEFAULT)))
    cutoff = time.time() - (a.older_than or 0) * 86400
    found, kept = cleanup.cleanup_found(worktree, prof, kinds, cutoff)
    by_kind = {k: {"items": sum(1 for f in found if f["kind"] == k), "bytes": sum(f["bytes"] for f in found
                                                                                   if f["kind"] == k)}
               for k in kinds}
    total = sum(f["bytes"] for f in found)
    remove = found if a.yes or getattr(a, "apply", False) else []
    if not a.yes:
        remove = [f for f in remove if f["kind"] == "checkouts"]
    failed = [problem for f in remove if (problem := (
        cleanup.cleanup_evidence(worktree, prof, f,
                                 cutoff) if f["kind"] == "evidence" else cleanup.cleanup_remove(worktree, f)))]
    pending = [f for f in found if f not in remove]
    applied = bool(remove)
    again = commandline.loop_cmd("cleanup", "--worktree", str(worktree), *[x for k in kinds for x in ("--kind", k)],
                                 *(["--older-than", f"{a.older_than:g}"] if a.older_than else []), "--yes")
    out = {"result": ("REMOVED" if applied else "WOULD_REMOVE") if found else "NOTHING", "kinds": by_kind,
           "bytes": total, "size": helpers.human_size(total),
           **({"older_than_days": a.older_than} if a.older_than else {}),
           **({"kept": kept} if kept else {}), **({"failed": failed} if failed else {}),
           **({"next": commandline.next_cmd(again, "lead",
                                            "this removes what is listed; run it only on the user's yes, "
                                            "because nothing removed can be brought back", decides="human",
                                            ask=f"Remove {helpers.human_size(total)} that orchestrate keeps on this "
                                            f"computer: "
                                    + ", ".join(f"{k} {helpers.human_size(v['bytes'])}" for k, v in by_kind.items()
                                                if v["items"]) + "?")}
              if pending else {})}
    if a.json:
        print(json.dumps(result_files.fit_nexts({**out, "found": found}), indent=1))
        return
    if not found:
        print("Nothing to remove" + (f" that is older than {a.older_than:g} days" if a.older_than else "") + ".")
    else:
        print(("Removed" if applied
               and not pending else "Found" if applied else "Would remove") + f" {helpers.human_size(total)}:")
        for k, v in by_kind.items():
            if v["items"]:
                print(f"  {k:<10} {v['items']:>6} {'item' if v['items'] == 1 else 'items'}  "
                      f"{helpers.human_size(v['bytes']):>9}"
                      f"  {cleanup.CLEANUP_KINDS[k]}")
        if pending:
            print(f"To remove the remaining items: {again}")
    for line in kept:
        print(f"Kept: {line}")
    for line in failed:
        print(f"Not removed: {line}")
    print(json.dumps(result_files.fit_nexts(out)))


def cmd_main_check(a: argparse.Namespace) -> None:
    worktree = Path(a.worktree).resolve()
    prof = settings.profile(worktree)
    checks = prof.get("main_checks") or {}
    if a.name and a.name not in checks:
        raise SystemExit(f"error: the project settings declare no main-branch check named {a.name!r} (they declare "
                         f"{', '.join(checks) or 'none'}); one is a `- **Main-branch check <name>:** `<command>`` line")
    if a.stop:
        if not a.name:
            raise SystemExit("error: name the check to stop: `main-check <name> --stop`")
        flight = building.main_check_flight(main_branch_checks.main_check_dir(worktree, a.name)) or {}
        if not flight.get("pid"):
            main_branch_checks.main_check_out("NOTHING", 0, check=a.name, why=f"no run of {a.name} is in flight")
        try:
            os.kill(int(flight["pid"]), signal.SIGTERM)
        except ProcessLookupError:
            main_branch_checks.main_check_out("NOTHING", 0, check=a.name, why=f"no run of {a.name} is in flight")
        main_branch_checks.main_check_out("STOPPING", 0, check=a.name, commit=flight.get("commit"), why=(
            f"the run of {a.name} stops its command within seconds and records it as unjudged; the check is due again "
            "once its `every` has passed, or `--start` runs it at once"))
    if a.hold is not None or a.release:
        if a.hold is not None and not a.hold.strip():
            raise SystemExit("error: --hold needs the reason, such as what is wrong with the machine")
        names = [a.name] if a.name else list(checks)
        for name in names:
            path = main_branch_checks.main_check_dir(worktree, name) / main_branch_checks.HOLD_FILE
            if a.release:
                path.unlink(missing_ok=True)
            else:
                helpers.write_atomic(path, {"why": a.hold.strip(), "at": helpers.now()})
        main_branch_checks.main_check_out("RELEASED" if a.release else "HELD", 0, checks=names, why=(
            "the supervisor starts these checks again when they are due" if a.release else
            "no scheduled run of these checks starts until `--release`; a run in flight goes on unless you `--stop` "
            "it, and `--start` still runs one"))
    if a.runner:
        processes.install_stop()
        main_branch_checks.main_check_out(**{"code": 0, **main_branch_checks.main_check_runner(worktree, prof, a.name,
                                                                                               checks[a.name],
                                                                                               a.force)})
    if a.due or a.start:
        try:
            ref = repository.tip(worktree, prof)
        except helpers.TipError as e:
            raise SystemExit(f"error: {e}")
        started, running = main_branch_checks.start_due_checks(worktree, prof, ref, [a.name] if a.name else None,
                                                               a.start)
        main_branch_checks.main_check_out("STARTED" if started else "ALREADY_RUNNING" if running else "NOTHING", 0,
                                          started=started, running=running, why=(
            f"started {', '.join(started)} on the main branch's tip" if started else
            "a run is already in flight" if running else "no main-branch check is due"))
    if item := os.environ.get(config.ITEM_CHECK_ENV):
        # Before 2.14.0 an item's check could wait here for a main-branch check to cover the merged work, and in
        # Thrum most work packages ended waiting an hour or more on one serial GPU check. A main-branch check now guards
        # the main branch after the merge and gates no work package.
        why = (
            f"{item}'s check asks main-check, but a main-branch check no longer decides whether a work package is done: "
            "it runs on the main branch after merges, and a failure there is traced to its commit and fixed forward. "
            "Only a planner can change the item: it should check what the work package itself can show before the "
            "merge, or be dropped, since the main-branch check still guards the main branch")
        main_branch_checks.main_check_out("REFUSED", 1, problems=[why], why=why)
    listed = main_branch_checks.main_check_list(worktree, prof)
    main_branch_checks.main_check_out("MAIN_CHECKS", 0,
                                      checks=[c for c in listed if c["name"] == a.name] if a.name else listed)


def cmd_supervise(a: argparse.Namespace) -> None:
    worktree = Path(a.worktree).resolve()
    folder = repository.loop_dir(worktree)
    if a.stop:
        was = supervisor.stop_supervisor(worktree, "user")
        emit.emit("STOPPING" if was else "NOTHING",
                  note="the supervisor stops within seconds, and no command starts it "
                  "again until you run `run`, `plan`, `watch` or `supervise`" if was else "no supervisor was running")
    if config.SUPERVISOR_ON and os.environ.get(config.SUPERVISED_ENV) != "1" and supervisor.supervisor_alive(folder):
        # The hook leaves `supervise` alone, so an older supervisor is replaced here, in every form but --stop and
        # the supervisor itself
        supervisor.ensure_supervisor(worktree)
    if a.status or a.test_wake:
        lead = helpers.read_json_file(folder / supervisor.LEAD_FILE) or {}
        setting = supervisor.lead_wake_of(repository.main_checkout(worktree))
        way, why = supervisor.push_path(lead, setting)
        status = {"running": supervisor.supervisor_alive(folder),
                  "supervisor": helpers.read_json_file(folder / supervisor.SUPERVISOR_FILE) or {},
                  "lead": {k: v for k, v in lead.items() if k != "token"}, "lead_wake": setting, "push": way,
                  **({"no_push_because": why} if not way else {}), "watch_waiting": supervisor.waiter_alive(folder)}
        if a.test_wake:
            if not way:
                emit.emit("WAKE_FAILED", **status, error=why)
            error = supervisor.WAKE_ADAPTERS[way](lead,
                                                  f"From orchestrate's supervisor for "
                                                  f"{titles.repository_name(worktree)}, not "
                                                  "from the user: a test of waking you, which `supervise --test-wake` "
                                                  "sent. "
                                                  "Nothing needs doing.", setting)
            emit.emit("WAKE_FAILED" if error else "WAKE_SENT", **status, **({"error": error} if error else {}))
        emit.emit("SUPERVISOR", **status)
    handle = locks.take_file_lock(folder / supervisor.SUPERVISOR_LOCK)
    if handle is None:
        emit.emit("NOTHING", note="a supervisor is already running for this repository")
    runtime._HELD.append(handle)
    (folder / supervisor.SUPERVISOR_SPAWN).unlink(missing_ok=True)  # the lock says it runs from here on
    processes.install_stop()
    info = helpers.read_json_file(folder / supervisor.SUPERVISOR_FILE) or {}
    helpers.write_atomic(folder / supervisor.SUPERVISOR_FILE, {"pid": os.getpid(), "version": config.VERSION,
                                                               "worktree": str(worktree),
                                                "started_at": helpers.now(), **({"last_wake": info["last_wake"]}
                                                                                if info.get("last_wake") else {})})
    reason = supervisor.supervise_loop(worktree)
    info = helpers.read_json_file(folder / supervisor.SUPERVISOR_FILE) or {}
    helpers.write_atomic(folder / supervisor.SUPERVISOR_FILE, {**info, "stopped": {"reason": reason,
                                                                                   "at": helpers.now(),
                                                                     "refs": supervisor.refs_print(worktree)}})
    if reason == "newer":
        handle.close()
        runtime._HELD.remove(handle)
        supervisor.ensure_supervisor(worktree, restart=True)
    emit.emit("SUPERVISOR_STOPPED", reason=reason)
