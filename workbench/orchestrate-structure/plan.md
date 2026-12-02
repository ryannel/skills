# Splitting agent_loop.py into a package

Drafted 2 December 2026. The script then had 22,222 lines, 835 top-level functions and classes, and about 1,100
top-level names, in about 45 sections under banner comments. Four modules already sit beside it. The banners are
the starting point, but not the answer, because helpers sit wherever they were first needed: `read_json_file` is in
the merge-queue section and used by worktree, quiet-window and registry code.

The script is changing as I write (840 uncommitted lines, and 16 more appeared while I read it). A move conflicts
with every concurrent edit, so the moves need a window in which no other session touches the script, and each step
should be made by a tool that can be run again on a newer base.

## The shape

`scripts/agent_loop.py` stays the entry point, but becomes a facade of about 60 lines: a front file that holds no
logic and hands everything to the package. The code moves into a package beside it, `scripts/orchestrate/`. The
facade does four things:

- It puts its own folder on `sys.path` and imports the package.
- It copies every package module's own top-level names into its namespace. So `agent_loop.profile`,
  `agent_loop.held` and the other 1,100 names still resolve, for a file-path import and for the tests.
- It swaps its module class for a small `types.ModuleType` subclass. Any assignment to one of its attributes is
  forwarded to the module that owns the name (the forwarding facade, described under "Patching" below).
- It runs `main()`, or `background_job` for `_background-job`, exactly as today.

`LOOP` must remain the path of `agent_loop.py`, not of whichever module defines it. So `config.LOOP` is computed
as `Path(__file__).resolve().parents[1] / "agent_loop.py"`. `SKILLS` and `relay_scripts()` are derived from `LOOP`,
as they are now. `sys.executable, str(LOOP), ...` and every printed `next` keep naming the same file.

On the name: `orchestrate` is distinctive enough not to collide when Thrum puts the scripts folder first on its
`sys.path`, and agent-relay already does the same with `relay`. Check Thrum's import path once before choosing it.

## Modules

The layers run from bottom to top. A module may import modules in its own layer that come before it in the table,
and anything in lower layers. It never imports anything above it. I checked this against the code with an AST pass
that assigned every top-level name to a module and listed the references that point upward
(scratch scripts `deps2.py` and `ovr3.json`, not kept). Placing the names as below leaves 42 upward references.
All but four of them are helpers in the wrong section, and those four are covered under "Dependency inversions".
Sizes are approximate line counts.

| Layer | Module | What it owns | Roughly |
|---|---|---|---|
| 0 | `config` (60) | where this install and its hosts are | `LOOP`, `SKILLS`, `VERSION`, `CODEX`, `CLAUDE`, `AGY`, `CODEX_HOME`, `CLAUDE_HOME`, `AGENTS_HOME`, `LOOPS_DIR`, `CODEX_APP_CLI`, `DEFAULT_MODELS`, `BUILT_IN_HOSTS`, environment switches (`SUPERVISOR_ON`, `SUPERVISED_ENV`, `ITEM_CHECK_ENV`), the agent-relay import |
| 0 | `terms` (40) | stored vocabulary | `STATUSES`, `BLOCK_REASONS`, `NEEDS_TYPES`, `VERDICTS`, `DEFINITION_KEYS`, `RUN_KEYS`, `TRAILER(S)`, `HOLDS`, `REPORT_WORDS`, `ROLE_KINDS` |
| 0 | `common` (150) | small helpers that know nothing about projects | `now`, `iso`, `ago`, `hours_since`, `plural`, `pct`, `tail`, `sentence`, `and_list`, `human_size`, `duration_s`, `text_hash`, `write_json`, `write_atomic`, `read_json_file`, `write_private`, `json_lines`, `version_tuple`, `limit_text` |
| 0 | `state` (60) | what this process is doing, plus its caches | see "Shared state" |
| 0 | `proc` (150) | child processes and signals | `install_stop`, `kill_group`, `stop_leftovers`, `run_proc`, `run_in_pty`, `pid_alive`, `process_identity`, `etime_s` |
| 0 | `repo` (250) | git | `WriteBlocked`, `blocked_write`, `git`, `ident`, `head_commit`, `git_common_dir`, `loop_dir`, `repository_of`, `main_checkout`, `base_ref`, `tip`, `show`, `is_ancestor`, `changed_paths`, `file_at`, `names`, `TipError` |
| 0 | `locks` (400) | flock locks, tickets, shared resources | `held`, `take_file_lock`, `file_lock`, `lock_held`, `lock_tickets`, `take_resource`, `lock_turn`, `run_under_lock`, `record_lock_use`, `lock_settings` |
| 1 | `commandline` (140) | building the commands a `next` names | `loop_cmd`, `next_cmd`, `fit_command`, `fit_next(s)`, `current_command`, `module_args`, `kind_args` |
| 1 | `plans/layout` (170) | where each plan file lives | `MODULE_FILES`, `PROJECT_FILES`, the `*_rel` functions, `module_of`, `modules_at`, `module_stem`, `module_table` |
| 1 | `plans/legacy` (700) | names and layouts from before 2.0 and 3.0 | `upgrade_doc`, `upgrade_record`, `old_names_*`, `flat_refusal`, and the text mappers `migrate` shares |
| 1 | `evidence` (110) | the working folder | `evidence_root`, `link_evidence`, `inside`, `moved_evidence` |
| 1 | `settings` (700) | ORCHESTRATE.md | `profile`, `profile_value`, `agents_table`, `merge_roles`, `builders_count`, `settings_at_tip`, `codex_flags`, `help_text`, `main_check_lines`, `lead_wake_setting`, `check_in_s`, `SETTINGS_TEMPLATE` |
| 1 | `plans/done_when` (400) | the done-when file | `load_done`, `validate`, `definitions`, `changed_items`, the deltas by role, `needs_of`, `passing` |
| 1 | `plans/record` (500) | the record file | `adopt`, `take_up`, `entry`, `recorded_done`, `design_ok`, `project`, `next_step`, the escalation counts, `ready_record`, `read_project` |
| 1 | `holds`, `worktrees` (50, 360) | holds across clones; build branches and worktrees | `take_hold`; `module_worktree`, `prepare_build_tree`, `catch_up`, `settle_rebase` |
| 2 | `registry` (400) | records of running loops, run and plan locks, pause requests | `LIVE`, `loop_register`, `live_loops`, `loop_note`, `loop_end`, `pause_request` |
| 2 | `inbox`, `history` (90, 150) | messages to a builder; the delivery-history copy | `build_messages`, `maintenance_pending`; `note_usage`, `sweep_history` |
| 2 | `checks`, `test_failures` (300, 45) | item checks and setup; reading failed tests | `run_check`, `run_setup`, `check_failures`; `failed_tests`, `check_failure_diagnostics` |
| 2 | `quiet`, `jobs` (40, 280) | the quiet-window claim; background jobs | `quiet_claim`, `quiet_for_builder`; `job_rows`, `job_state`, `stop_run_jobs` |
| 2 | `hosts/telemetry`, `hosts/headless`, `hosts/codex_app`, `hosts/turns` (200, 410, 340, 70) | running one turn | session files and tokens; `HeadlessWatch`, `_run_turn`, `parse_output`, `report_word`; the visible app path; `run_turn`, which picks between them |
| 2 | `hosts/quota`, `hosts/routing`, `hosts/launch` (550, 270, 210) | quota, routing and launch checks | the forecast, `quota_now`, the models catalogue; `route`, `failover_host`; `resolve`, pins, preflight warnings |
| 3 | `prompts/texts`, `prompts/briefs` (50, 220) | prompt templates; filling them in | `prompt_text`, the `_TEMPLATE` texts, `GOAL_LINE`; `build_prompt`, `review_prompt`, `plan_prompt`, the rule lines |
| 3 | `building`, `quiet_window` (180, 90) | builder sessions and slots; draining for a quiet window | `session_basis`, `stale_session`, `slot_lock`; `agents_working`, `quiet_wait`, `run_quiet_command` |
| 3 | `merge/checkouts`, `main_checks`, `merge/land`, `merge/queue` (210, 550, 250, 400) | the script's own checkouts; main-branch checks; landing; the merge queue | `verify_tree`, `remove_detached_checkout`, the landed-modules file; `main_check_*`, `broken_base`; `land`, `land_checked`; `run_queue`, `settle_batch` |
| 3 | `status_page`, `adopt`, `nexts` (210, 480, 970) | STATUS.md; adopting plan changes; what to do next | `status_page`; `adopt_problems`, `plan_text_problems`; `next_for`, `human_decisions`, `plan_ahead`, `plan_drift` |
| 4 | `results/files`, `results/changes`, `results/emit` (210, 250, 100) | result files and the version; the release notes; the result line | `result_file`, `mark_running`, `newer_install`; `CHANGES`; `emit`, `finish`, `stop_with` |
| 4 | `steps`, `machine`, `watch`, `flow`, `cost`, `report`, `supervisor` | routine steps; machine load; warning signs; reports; the supervisor | `run_steps`, `routine_start`; `cpu_processes`; `watch_look`, `watch_signs`, `watch_wake`; `flow_numbers`; `report_text`; `ensure_supervisor`, `supervise_loop` |
| 5 | `migrate/` (1,170 in four files), `cleanup` (240) | `migrate`, evidence moves, `rename`, commit maps; cleanup | `migrate_tree`, `copy_evidence`, `rename_milestones_tree`, `remap_commits`; `cleanup_found` |
| 6 | `commands/` | every `cmd_*`, grouped: `run`, `review`, `plan`, `state`, `tools` (lock, locks, background, jobs, wait, check, merge), `threads`, `human`, `reports`, `maintenance` | `cmd_run` and its helpers, `review_turn`, `keep_plan`, `wait_for_maintenance` |
| 7 | `cli/help`, `cli/parser` (810, 490) | the help texts; argument parsing and `main` | `USAGE` (today's module docstring), `EXAMPLES`, `ROUTINE_STEPS`, `COMMAND_HELP`; `Parser`, `build_parser`, `main`, `stop_crashed`, `stop_on_write` |

One rule keeps the graph clean. Only the command layer prints a result line. `emit` is already called only from
`cmd_*` functions, `keep_plan`, `wait_for_maintenance`, `run_steps` and `main`, and all of them end up in layer 6
or 7. Lower modules stop a command with `SystemExit("error: ...")`, as they already do.

### Dependency inversions

These four are the places where the dependency really does run upward. Moving names won't fix them.

1. `loop_end` (registry) stops this process's background jobs (`stop_run_jobs`, in jobs). `registry` will keep a
   list of end-of-process hooks, and `jobs` adds itself to that list when it is imported. `atexit` keeps calling
   `loop_end`.
2. `run_turn` chooses between the headless path and the app path, and the app path reuses `HeadlessWatch`. So
   `hosts/headless` sits at the bottom, `hosts/codex_app` imports it, and `hosts/turns` imports both.
3. `emit` reads the supervisor's wake state (`wake_fields`), the quota and the pause marks. Writing result files
   is low-level work, but `emit` is high-level, so `results/files` stays low and `results/emit` sits above the
   supervisor.
4. `watch` borrows `routine_start` and `run_worktree` from the supervisor, and the supervisor calls `watch_wake`.
   The two borrowed helpers move down into `steps`, and then `supervisor` imports `watch`.

## Patching

This is the main practical risk. The tests patch through `agent_loop`:

- 208 `mock.patch.object(agent_loop, ...)` calls in 18 files. 202 of them name the attribute literally (93
  distinct names, `run_turn` 17 times and `live_loops` 13 times). Six patch names from a dict in a loop.
- 44 direct assignments to 21 names, mostly in `support.py`: `CODEX`, `CODEX_HOME`, `LOOPS_DIR`, the `*_POLL_S`
  waits, `SUPERVISOR_ON` and `WAKE_CONTEXT`. There is also one `setattr(agent_loop, "_STOP", ...)`.
- `support.py` snapshots every upper-case non-callable attribute of `agent_loop` and puts it back after each test.
  It also clears 21 per-process containers.
- `invariants.install` replaces `agent_loop.print` and `agent_loop.run_step`.
- The tests read 495 distinct names through `agent_loop`, in 1,933 references. Reads keep working through the
  facade's copies.

Once the code is split, patching the facade no longer reaches a submodule that looks the name up in its own
namespace. Two decisions fix that.

The first is an import convention inside the package: `from . import repo`, then `repo.git(...)`. Code never writes
`from .repo import git` for a function or a setting. A call to a function in another module then always goes
through the owner's namespace, so a patch on the owner reaches every caller. A test parses the package and fails
on any `from .x import` of anything other than a module.

The second is the forwarding facade. When anything assigns `agent_loop.X`, whether a test, `mock.patch.object`,
`patch.multiple` or Thrum, the assignment goes to the one module that defines `X`, and the facade's copy is updated
too. `mock` treats the copied names as the facade's own and restores them by assigning again, so they are restored
through the same path. Assigning a name that no package module owns raises an error, so a patch can't silently
miss. That's what would happen to `agent_loop.print`, for example. A test checks that every name has exactly one
owner.

With both in place, the 208 patches and 44 assignments keep working unchanged. A few test changes are still needed:

| Test code | Change |
|---|---|
| `invariants.install` sets `print` and `run_step` | set `print` on every package module, because there is no single owner |
| `test_agent_loop` patches `agent_loop.time` twice (merge queue, around lines 6174 and 6645) | patch `time` in the module under test (`merge.queue`) |
| `support.SETTINGS`/`STATE`, and the reset in `release()` | iterate over the package modules, and call `state.reset()` |
| `_STOP` written 3 times | `state.STOP.set()` / `.clear()` (see below) |
| `test_names` parses `agent_loop.py` with `ast`; `test_hosts.test_never_redeems` reads `agent_loop.__file__` | read `agent_loop.py` plus `orchestrate/**/*.py` through one helper in `support` |
| `test_names` uses `agent_loop.__doc__` | the facade sets `__doc__ = help.USAGE`, so nothing changes |

One thing can go stale: a test that patches an owner directly and then reads the name through `agent_loop` sees
the old value. Package code never reads through `agent_loop`, so only test assertions are affected.

An optional last step: a codemod points the patches at their owners (`mock.patch.object(hosts.turns, "run_turn",
...)`) and a lint test rejects new patches through `agent_loop`. The tests then show where things live, and the
forwarding stays only for Thrum. About 250 mechanical lines, not needed for correctness.

## Shared state

At the moment three globals are rebound at runtime with `global`. Rebinding writes straight to a module's
dictionary, past both the forwarding and any copy. So the first step stops all runtime rebinding. After that, module
globals are either constants or containers that get mutated in place.

| Name | Today | After |
|---|---|---|
| `_STOP` | rebound by the signal handler | `state.STOP`, a `threading.Event` (about 35 uses) |
| `SERVING_READ_ONLY` | rebound by `cmd_serve` | a field of a `state` dict set by a context manager; `loop_dir`, `profile`, quota and main-checks read it |
| `WAKE_CONTEXT` | rebound in `supervise_hook` | `.clear()` and `.update()` on the same dict |
| `LIVE`, `_LIVE_LOCK`, `_RUN_LOCKS`, `CONTEXT`, `HOSTS_USED`, `LAUNCH_HOSTS`, `WARNINGS`, `EMIT_EXTRA`, `TURN_USAGE/SIZE/STOP`, `SESSION_PATH`, `MARKED`, `STEPS_RUN`, `STEP_LINES`, `QUOTA_WORKTREE`, `RUN_HERE`, `PLAN_SCOPE`, `NO_WORKTREE`, `HUNG_THREADS`, `COMMAND_STARTED`, `_HELD`, `_TREE_HOLDS` | containers spread across 12 sections | all in `state`, with `state.reset()` doing what `support.release()` does by hand today |
| caches `_COMMON`, `_VERSIONS`, `_HELP`, `EVIDENCE_HERE`, `LAST_PROFILE` | dicts beside their users | in `state` as well, named as caches, so the reset is in one place; the two `lru_cache`s stay as they are |
| `STEPS_PARENT`, `STEP_RETURNING` | popped from the environment at import | read once in `state`. A package module is imported once per process, so the popping still happens exactly once, even when Thrum also imports the facade |
| `LOOP`, host binaries and homes, `LOOPS_DIR` | constants that tests reassign | `config`; package code reads `config.CODEX`, never a copy |
| tunables (`RUN_POLL_S`, `LOCK_POLL_S`, `MERGE_POLL_S`, thresholds) | constants that tests patch | stay with their owner, read unqualified inside it and qualified from outside |

`session_basis` hashes `globals()[n] for n in BUILD_SESSION_TEXTS`. That breaks once the texts move to
`prompts/texts`. It should hash the same four values, read explicitly, in the same order, so that the hash, and
with it a builder's decision whether its session is stale, doesn't change.

## Thrum

Thrum loads the script with `spec_from_file_location("agent_loop", path)` and registers it in `sys.modules`. It
reads 24 names (`pid_alive`, `lock_tickets`, `write_atomic`, `main_check_dir`, `main_check_runs`,
`main_check_flight`, `main_check_runner`, `main_check_lines`, `main_check_tree`, `main_check_cover`,
`MAIN_CHECK_TRIES`, `profile`, `loop_dir`, `git_common_dir`, `repository_of`, `held`, `take_file_lock`,
`file_lock`, `lock_settings`, `quiet_claim`, `QUIET_FILE`, `stop_leftovers`, `kill_group`, `now`), and its tests
patch three more on the loaded module (`RUN_POLL_S`, `LOCK_POLL_S`, `agents_working`). The copies cover the reads
and the forwarding covers the patches. The facade finds itself through `sys.modules[__name__]`. If a loader didn't
register it there, the facade skips the forwarding and keeps the copies.

Yes, these 27 names should become a small supported interface. Thrum builds its own dispatcher out of the
main-check runner and the lock tickets, so a refactor of those breaks it without anyone noticing. List them in a
`SUPPORTED` tuple in `agent_loop.py`, with a test that loads the script by file path under another name, checks
each name and its signature, and checks that a patch through the module reaches the owner. Keep exporting
everything else too. Narrowing the facade gains nothing while Thrum and the tests still need it. The longer-term
fix is commands for what Thrum does by hand, which is Thrum's work to raise with its lead.

## Order of moves

Every step leaves the suite passing and changes no behaviour. Before step 1, save the output of `--help` for every
command and of `settings --template`. After each step, check that output is unchanged, along with
`tests/orchestration/prompts/` and `test_names`. Run the full suite once the machine is free.

Every move is made by a small tool kept in this folder. Given names and a target module, it cuts each definition
by its AST line range with the comment block above it, appends them in order, adds `from . import x` lines and
qualifies references inside the package. Code still in `agent_loop.py` keeps its bare names, which resolve to the
facade's copies. A reviewer reads a step with `git diff --color-moved` and the name list, and a step can be
regenerated on a newer base.

1. Preparation, with nothing moved. Delete the dead and duplicate code listed below. Stop the runtime rebinding.
   Make `session_basis` explicit. Make `support`, `invariants`, `test_names` and `test_hosts` work over a list of
   script modules and sources, which for now holds only `agent_loop`.
2. Add the empty package, the forwarding facade, the ownership test, the import-convention test and the Thrum
   interface test.
3. Move layers bottom-up, one step each: `config`, `terms`, `common` and `state`; `proc`, `repo` and `locks`;
   `commandline` and `settings`; `plans/*`, `evidence`, `holds` and `worktrees`; `registry`, `inbox`, `history`,
   `checks` and `jobs`; `hosts/*`; `prompts/*`, `building` and `quiet_window`; `main_checks` and `merge/*`;
   `status_page`, `adopt` and `nexts`; `results/*`; `steps`, `watch`, `flow`, `report`, `cost` and `supervisor`;
   `migrate/*` and `cleanup`. Moving bottom-up means moved code never refers back to code left in `agent_loop.py`.
   Each step is 300 to 1,500 lines.
4. Move `commands/*` (two steps, `run`/`review`/`plan` first), then `cli/*`. After this, `agent_loop.py` is the
   facade alone.
5. Optional: the codemod that points test patches at the owners.
6. Update the authoring spec and the comments that say "in agent_loop.py".

## Left alone

- The four sibling modules and the HTML files. They have their own command lines and tests, and they already
  stand apart.
- Function names. Renaming during the move would break Thrum, make the diffs unreadable, and touch hundreds of
  test lines.
- The text of the help, `CHANGES` and the templates, byte for byte.
- The long functions. `cmd_run` is 922 lines, `cmd_plan` 518, `review_turn` 461, `build_parser` 355 and
  `report_text` 269. Breaking them up is the next readability gain, but it changes control flow, so it is its own
  piece of work with its own tests, once the move is done.
- `plans/legacy` and `migrate` keep every upgrade path. Whether projects older than 3.0 still need support is
  your decision, and making it is a separate change.
- Lazy imports. All 50 or so modules load at every command. From `.pyc` files that costs a few milliseconds.

## Dead and duplicated code to remove in step 1

- `pid_alive` is defined twice (lines about 8595 and 13104). The second definition replaces the first at import,
  and the two differ: the first returns False on `PermissionError`, the second returns True. Delete the first, which
  is already dead.
- `write_atomically` (merge queue) and `write_atomic` (main-branch checks) do the same job. Keep `write_atomic`,
  which Thrum uses and which also creates the folder.
- Nothing references `codex_supports`, `agy_events`, `AGY_FAILED`, `AGY_DENIED` or `MODELS_FILE`.
  `claude_supports` appears only in one test's patch (`test_agent_loop.py:446`), so remove that patch with it.
- Keep `main_check_cover`. The script itself doesn't call it, but Thrum's tests do.

## What the authoring spec needs

`.agents/skills/orchestration-skill/SKILL.md` fits this layout. Its section "The script and its tests" needs these
changes:

- Adapters: say "the host adapters in `orchestrate/hosts/`", not "in `agent_loop.py`".
- Settings, results and prompts: `SETTINGS_TEMPLATE` and `profile()` are in `orchestrate/settings.py`,
  `COMMAND_HELP` is in `orchestrate/cli/help.py`, and the `_TEMPLATE` texts are in `orchestrate/prompts/texts.py`.
- Test figures: about 900 tests now, not 600.
- A new paragraph on how the package is laid out, with each rule's reason:
  - `agent_loop.py` stays the entry point and the file-path interface, because the skills, saved commands and
    Thrum name it.
  - Modules import downward only.
  - Code imports modules, not names, so a patch reaches every caller.
  - Module globals are constants or containers, so the facade's copies never go stale.
  - Per-process state lives in `state`.
  - Only commands print a result line.
