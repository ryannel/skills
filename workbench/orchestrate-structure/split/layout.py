"""Where each top-level name of agent_loop.py goes.

ORDER is the package's modules from the bottom up: a module may use the modules before it and never the ones after
it. A name goes to the module NAMES gives it, else to its section's module in SECTIONS. A name placed by its
section may be moved down by split.py when a lower module uses it; a name listed in NAMES stays where it is put.
"""

ORDER = [
    "config", "terms", "helpers", "runtime", "processes", "commandline", "repository", "plans.layout", "titles", "evidence",
    "plans.old_names", "lock_rules", "settings", "locks", "plans.done_when", "holds", "plans.record_file", "worktrees", "registry",
    "background_jobs", "inbox", "token_usage", "cost", "history_copy", "quiet_window", "hosts.codex_desktop", "hosts.telemetry", "hosts.headless_turns",
    "hosts.quotas", "hosts.routing", "hosts.launching", "hosts.visible", "hosts.agent_turns", "prompts", "building",
    "results.changes", "results.result_files", "merge.checkouts", "item_checks", "main_branch_checks", "status_md", "merge.landing",
    "merge.merge_queue", "adoption", "what_next", "cleanup", "routine_steps", "delivery_flow", "machine", "watch", "reports", "supervisor",
    "results.emit", "routine_runner", "migrate.evidence_moves", "migrate.migration",
    "commands.merge_commands", "commands.plan_command", "commands.review_command", "commands.run_command", "commands.state_commands", "commands.model_commands",
    "commands.job_commands", "commands.thread_commands", "commands.human_commands", "commands.report_commands", "commands.maintenance_commands",
    "cli.help_texts", "cli.parsing",
]

SECTIONS = {
    "header": "config",
    "settings": "settings",
    "git": "repository",
    "the working folder": "worktrees",
    "done-when file": "plans.done_when",
    "names before 2.0": "plans.old_names",
    "deltas by role": "plans.done_when",
    "the record file": "plans.record_file",
    "what to do next, and plans": "what_next",
    "processes and locks": "locks",
    "running loops": "registry",
    "merging, as the script": "merge.landing",
    "holds across clones": "holds",
    "Ready for Review": "item_checks",
    "telemetry (optional)": "hosts.telemetry",
    "the hosts": "hosts.agent_turns",
    "sessions the apps show (macOS)": "hosts.codex_desktop",
    "building": "building",
    "routing": "hosts.routing",
    "reviewing and planning": "commands.review_command",
    "reading state": "commands.state_commands",
    "the merge queue": "merge.merge_queue",
    "delivery history": "history_copy",
    "the module table and STATUS.md": "status_md",
    "migrate": "migrate.migration",
    "moving evidence out of git": "migrate.migration",
    "cleanup": "cleanup",
    "main-branch checks": "main_branch_checks",
    "routine steps, and watching": "watch",
    "supervisor": "supervisor",
}


def _w(text: str) -> list[str]:
    return text.split()


NAMES: dict[str, list[str]] = {
    "worktrees": ["build_output_env"],
    "config": _w("""
        relay_scripts _RELAY relay_agy relay_claude relay_codex relay host_quota relay_models codex_app
        DEFAULT_MODELS BUILT_IN_HOSTS APP_HOSTS DEFAULT_MODEL DEFAULT_EFFORT EFFORTS CODEX CLAUDE AGY CODEX_HOME
        LOOP SKILLS LOOPS_DIR CODEX_APP_CLI CLAUDE_HOME AGENTS_HOME VERSION
        SUPERVISOR_ON SUPERVISED_ENV ITEM_CHECK_ENV STEPS_ENV RETURNING_ENV PROFILE_FILE MAIN_CHECKS_DIR
    """),
    "terms": _w("""
        ROLE_KINDS ROLE_FALLBACK REPORT_WORDS STATUSES BUILDER_RESULTS VERDICTS BLOCK_REASONS NEEDS_TYPES
        REPLAN_LIFTS DEFINITION_KEYS RUN_KEYS TEXT_KEYS NEED TRAILER TRAILERS HOLDS
        COUNTS REPEATS_TO_DIAGNOSE FAILED_REVIEWS_TO_DIAGNOSE NEW_SESSION_AFTER_FAILED_REVIEWS
    """),
    "helpers": _w("""
        now iso ago hours_since plural pct tail sentence and_list human_size duration_s text_hash write_json
        write_atomic read_json_file write_private json_lines version_tuple limit_text DURATION
        TipError local_time spread
    """),
    "runtime": _w("""
        _HELD SERVING_READ_ONLY LAST_PROFILE _HELP EVIDENCE_HERE RUN_HERE LIVE _LIVE_LOCK _RUN_LOCKS CONTEXT
        HOSTS_USED _COMMON _TREE_HOLDS QUOTA_WORKTREE TURN_USAGE TURN_SIZE TURN_STOP WARNINGS EMIT_EXTRA
        LAUNCH_HOSTS COMMAND_STARTED MARKED _VERSIONS PLAN_SCOPE STEPS_PARENT
        STEP_RETURNING STEPS_RUN STEP_LINES NO_WORKTREE WAKE_CONTEXT STOP HUNG_THREADS SESSION_PATH
    """),
    "processes": _w("""
        install_stop KILL_GRACE_S RUN_POLL_S kill_group stop_leftovers run_proc run_in_pty pid_alive
        process_identity etime_s process_cwd
    """),
    "repository": _w("""
        base_ref tip no_base show is_ancestor changed_paths file_at file_here names reflog_size commits_made
        repository_of main_checkout me
    """),
    "commandline": _w("""
        loop_cmd next_cmd module_name_arg module_args kind_args
        FAILOVER_WHY TURN_TIMEOUT_HOURS plan_flags argv_flag argv_target
    """),
    "plans.layout": _w("""
        MODULE_FILES OLD_RECORD PROJECT_FILES module_file project_file done_rel record_rel design_rel plan_rel
        log_rel handoff_rel status_rel module_of records_glob modules_here modules_at FLAT_DONE flat_modules
        module_stem stem_at_tip TABLE_HEADER table_cells plain_cell module_table
    """),
    "titles": _w("LOOP_PROMPT LOOP_TITLE title_parts repository_name plan_title session_title"),
    "plans.old_names": _w("""
        plan_links_3 planned_ids PLAN_ID OLD_W_ID PLAN_ID_JOIN ID_QUALIFIER LEGACY_EVIDENCE_FILE PLAN_CODE_FILE
        OLD_KEY_IN_CODE plan_id_aliases migrate_plan_headings migrate_plan_text map_done_text module_plan_texts
        OLD_PLAN_WORDS migrate_plan_words MARKDOWN_HEADING OLD_ANCHOR_ID heading_anchors repair_anchors
        RENAME_SUBJECT MILESTONE_SLUG RENAME_SKIP rename_milestones_text
        OLD_LABELS OLD_FIELD_LABELS rename_labels old_names_here old_names_refusal flat_refusal
    """),
    "plans.done_when": _w("""
        changed_items path_at design_changes find needs_review needs_of passing
    """),
    "plans.record_file": _w("""
        PLANNER_DIAGNOSED escalation counts_of planner_findings escalation_of diagnosis_cause blocked_after_diagnosis repeats
        items_failed_again repeat_words reset_proof ready_record state_at ready_current read_project
    """),
    "evidence": _w("""
        EVIDENCE_DEFAULT OLD_EVIDENCE_DEFAULT EVIDENCE_MOVED_FILE evidence_root inside evidence_file
        evidence_setting link_evidence ignore_evidence committed_evidence evidence_refusal moved_evidence
        evidence_in_commits evidence_commit_problem
    """),
    "lock_rules": _w("""
        lock_settings_from LOCKS_FILE UNRECORDED_LOCKS SCRIPT_LOCKS ALONE DEFAULT_HOLD_LIMIT_S UNITS_S hold_limit_note
    """),
    "settings": _w("""
        SETTINGS_TEMPLATE project_paths paths_for_prompt settings_paths profile_note
        main_check_lines MAIN_CHECK_LINE lead_wake_setting check_in_s LEAD_CHECK_IN_S
        SettingRefused set_setting_line builders_by_host route_role set_agents_cell AGENTS_CELL TABLE_ROLES set_plans_line
    """),
    "locks": _w("""
        lock_settings LOCK_POLL_S ticket_live lock_tickets take_resource LockWaitExpired lock_turn held record_lock_use
        lock_report lock_report_text run_under_lock LOCK_PATIENCE_S take_file_lock lock_held file_lock
        holder_text
    """),
    "registry": _w("""
        run_lock run_holder run_holder_info active_builds PLAN_LOCK plan_lock module_planners release_run_lock
        plans_clash take_plan_lock pause_request paused_on_request
    """),
    "inbox": _w("""
        build_inbox build_message_lock save_build_message build_messages maintenance_pending build_plan_changed
    """),
    "history_copy": _w("""
        last_session_cost note_usage history_inputs sweep_history history_work_packages history_review
        history_meta history_copied_at
    """),
    "item_checks": _w("""
        failed_tests failed_test_labels failure_test_name check_failure_diagnostics
    """),
    "background_jobs": _w("""
        JOBS_FILE JOB_WAIT_S JOB_TAIL_LINES JOB_TAIL_CHARS jobs_dir job_rows job_alive STOPPED_EXITS SCRIPT_VERBS
        script_answer job_state job_tail job_age worktree_jobs MERGE_POLL_S is_merge_job wait_for_merges
        JOB_STOP_GRACE_S stop_run_jobs request_job_stop background_job
    """),
    "quiet_window": _w("QUIET_FILE QUIET_DRAIN_S QUIET_WARN_S quiet_claim quiet_for_builder"),
    "hosts.quotas": _w("""
        QUOTA_BUDGET_S RECENT_H plan_forecast quota_report quota_rate rate_line burn_line quota_summary
        quota_text quota_now read_codex_quota host_reading codex_pace hosts_quota reset_plans_due
        host_quota_text quota_window_warning quota_warnings quota_model_usage TABLE_ROLE_NAMES USER_MODELS
        catalogue price_now cli_model_ids
    """),
    "hosts.codex_desktop": _w("""
        CodexAppServer CODEX_CONTROL_SOCK CODEX_WHY CodexSharedServer codex_control turn_id_of codex_running_turn
        codex_project_for codex_thread_create codex_interrupt codex_with_server codex_goal_activate codex_queue
        codex_clear_queue codex_unqueue codex_queued codex_app_running _AppCodex
    """),
    "hosts.visible": _w("""
        START_S STALL_START_S POLL_S visible_unavailable open_link codex_visible_turn claude_live_elsewhere
    """),
    "token_usage": _w("usage_of TOKEN_KEYS sub_usage ready_usage add_usage"),
    "hosts.headless_turns": _w("""
        clean_env agy_env parse_agy agy_denials parse_output
        TOOL_CALL_LIMIT_S SHELL_TOOLS CODEX_SHELL_IN_EXEC tool_call_view HeadlessWatch stopped_turn
        stopped_note report_line report_word blocked_report
    """),
    "hosts.agent_turns": _w("run_turn _run_turn"),
    "hosts.routing": _w("""
        PLAN_WEIGHT builders_on HOST_RETRY_S launch_failure recent_launch_failures
        route try_route failover_host other_host NoRoute routed_host review_host
        design_review_host default_host
    """),
    "hosts.launching": _w("""
        plugin_components skill_note host_command check_host_pin resolve pin_check still_observed
        cli_version launch_record claude_version_tuple CLAUDE_AGENTS_MD ROLE_SKILLS instruction_warnings
        skill_warnings preflight BROWSER browser_needs browser_warnings floor_reason turn_settings pin_mismatches
        recent_host_pins
    """),
    "prompts": _w("""
        prompt_text GOAL_LINE BUILD_TEMPLATE REVIEW_TEMPLATE DESIGN_REVIEW_TEMPLATE PLAN_TEMPLATE PLAN_KINDS
        RELATIVE_LINK scope_text default_kind kind_text FINDINGS_TEMPLATE feedback_note human_rules_line
        resources_rule session_rule earlier_handoff handoff_note build_prompt quiet_rule access_probe
        access_rule needs_rules binding plan_prompt review_prompt review_brief CLAUDE_TURN_NOTE FINISH
        CONTINUE_GOAL
    """),
    "results.changes": _w("CHANGES"),
    "results.result_files": _w("""
        new_command script_version newer_install VERSION_FILE version_change result_name result_file
        MARKED_COMMANDS results_to_mark held_by_another mark_running steps_result_for unmark RESULT_KEPT
        note_result fit_command current_command fit_next fit_nexts
    """),
    "results.emit": _w("stop_with emit finish wake_fields codex_stop_ask"),
    "routine_runner": _w("run_steps"),
    "merge.checkouts": _w("""
        TREE_IDLE_S TREE_IDLE_LOW_DISK_S LOW_DISK_BYTES tree_marks hold_tree prune_idle_trees disposable_verify
        release_verify_tree verify_tree drop_tree remove_detached_checkout holder_of LANDED_FILE LANDED_KEEP
        note_landed parked_landed landed_parked_note
    """),
    "merge.landing": _w("LAND_TRIES land land_checked land_status"),
    "routine_steps": _w("""
        STEPS_MAX ROUTINE_ESCALATIONS STEP_FIELDS step_words saved_step_words legacy_result legacy_run_words
        saved_legacy_run routine_next carried run_step step_entry check_failure_id planned_check_fix main_broken
        routine_start run_worktree MAIN_BROKEN_FILE
    """),
    "machine": _w("""
        machine_command memory_pressure cpu_processes cpu_by_app check_health machine_summary
        disk_reading
    """),
    "delivery_flow": _w("""
        flow_numbers merge_times check_times ready_events review_rates LOW_PASS_RATE LOW_PASS_MIN_REVIEWS
        PLANNING_CHURN_RATIO PLANNING_CHURN_MIN_TURNS flow_signs flow_text FLOW_HOURS
        CHECK_BASELINE_RUNS design_reviews
    """),
    "cost": _w("""
        ledger_rows since_stamp tally record_rows cost_of cost_line cost_text per_turn_from cost_header
        work_package_costs
    """),
    "watch": _w("flow_reading"),
    "reports": _w("""
        REPORT_TIMES REPORT_REPEAT_S REPORT_DEFAULT_H REPORT_IDLE_S SLOW_RESULTS report_times report_window
        note_report_time result_files_since paused_runs report_text
    """),
    "status_md": _w("""
        table_warnings proposed_names status_word short_date RECENT_DAYS status_page
        LINK_MARK md_link evidence_link relink ASSUMPTION assumptions
    """),
    "adoption": _w("""
        adoptable building_begun design_passed draft_closed AdoptRace ADOPT_WHY PLAN_WORDS LOG_ENTRY_LINES STATUS_LINE DONE_HEADING FENCE
        plan_text_problems log_text_problems removal_problem plan_checks flat_names stray_plans authorise_doc
        adopt_problems adopted_next settle_scoped
    """),
    "migrate.evidence_moves": _w("""
        EVIDENCE_SUBJECT evidence_to_move copy_evidence moved_path relink_evidence point_at_moved
        migrate_evidence_tree link_worktrees
    """),
    "commands.run_command": _w("""
        cmd_run not_ready_message forward_run_message RUN_RESULTS run_again
    """),
    "commands.review_command": _w("""
        review_once put_back review_turn _result derive_review_fields
        after_pass review_revision_modules design_review_next module_next cmd_review
    """),
    "commands.plan_command": _w("""
        plan_owed keep_plan answered_block done_docs_at keep_leftovers needs_preservation preserve_before_retry
        kept_where kept_text PLANNER_POLL_S cmd_plan wait_for_maintenance
    """),
    "commands.state_commands": _w("""
        cmd_ready cmd_status within_design_next cmd_next cmd_settings agent_settings cmd_builders cmd_loops
        settings_set
        cmd_pause cmd_unblock
    """),
    "commands.model_commands": _w("cmd_models table_findings cmd_quota"),
    "commands.job_commands": _w("cmd_lock cmd_locks cmd_background cmd_jobs cmd_wait"),
    "commands.merge_commands": _w("""
        BROKEN_WHY check_broken try_check cmd_check check_text cmd_merge
    """),
    "commands.thread_commands": _w("script_thread cmd_thread"),
    "commands.human_commands": _w("""
        lead_only cmd_defect cmd_lead_record human_guard cmd_human cmd_human_decision
        RESULT_NAMES graded_example cmd_adopt
    """),
    "commands.report_commands": _w("""
        cmd_cost cmd_flow cmd_serve cmd_history dashboard_quota cmd_dashboard cmd_report cmd_watch
    """),
    "commands.maintenance_commands": _w("cmd_rename cmd_migrate migrated_next cmd_cleanup cmd_main_check cmd_supervise"),
    "cli.help_texts": _w("ROUTINE_STEPS COMMAND_HELP USAGE EXAMPLES help_text"),
    "cli.parsing": _w("UsageError Parser Joined build_parser main stop_crashed stop_on_write"),
}


PACKAGE_DOCS = {
    "plans": "The plan files: where each lives, the done-when file, the record file and names from older layouts.",
    "hosts": "Running an agent's turn on a host, and choosing the host, model and effort for it.",
    "results": "The result line every command prints, the result files it leaves, and the release notes.",
    "merge": "Merging into the main branch: the script's own checkouts, landing a branch, and the merge queue.",
    "migrate": "Moving a project from an older layout of the plans folder, and its evidence out of git.",
    "commands": "One function per command, `cmd_<name>`, which reads its arguments and prints its result.",
    "cli": "The help texts and the argument parser, and `main`, which runs a command.",
}

DOCS = {
    "config": "Where this copy of the script is installed, the hosts' programs and homes, and the defaults.",
    "terms": "The stored vocabulary: statuses, verdicts, block reasons and the other words the files hold.",
    "helpers": "Small helpers that know nothing about projects: times, text, sizes and JSON files.",
    "runtime": "What this process is doing: the stop flag and the per-process state the commands share.",
    "processes": "Child processes and signals: running a command, a terminal for it, and stopping its group.",
    "commandline": "Building the commands a `next` names, and the flags a command is given again.",
    "repository": "Git: running it, the main branch's tip, and reading files at a commit.",
    "plans.layout": "Where each plan file lives, for a module and for the project, and the module table.",
    "titles": "The titles the script gives the sessions it starts, so the apps list them by project and task.",
    "evidence": "The working folder, where builders and reviewers keep evidence outside git.",
    "plans.old_names": "Names and layouts from before 2.0 and 3.0, and the text rewrites `migrate` shares.",
    "lock_rules": "The settings for shared resources and locks, as ORCHESTRATE.md declares them.",
    "settings": "ORCHESTRATE.md: reading the project settings, the agents table and the settings template.",
    "locks": "File locks and the shared-resource queue: taking, holding and reporting them.",
    "plans.done_when": "The done-when file: loading and checking it, its definitions, and what each role may change.",
    "holds": "Holds on work packages that other clones of the repository can see, kept as git refs.",
    "plans.record_file": "The record file: the work package records, the escalation counts and the next step.",
    "worktrees": "Build branches and their worktrees: preparing one, catching up with main and settling a rebase.",
    "background_jobs": "Background jobs: starting, reading, waiting for and stopping them.",
    "registry": "Records of the loops running on this machine, the run and plan locks, and pause requests.",
    "inbox": "Messages the lead leaves for a builder, and maintenance waiting for builders to finish.",
    "token_usage": "Adding up the tokens a turn used, from what each host reports.",
    "cost": "The ledger of turns, and what each work package and module has cost.",
    "history_copy": "The copy of the project's delivery history kept for the dashboard.",
    "quiet_window": "The quiet-window claim: one command at a time runs with the machine otherwise idle.",
    "hosts.codex_desktop": "The Codex desktop app's server: threads, queues, goals and interrupts.",
    "hosts.telemetry": "Reading what a session did from its host's files: tokens, events and threads.",
    "hosts.headless_turns": "Running one turn headless on a host, and reading what the agent reported.",
    "hosts.quotas": "Quota: reading each host's, forecasting the plan's, and the models catalogue.",
    "hosts.routing": "Choosing a host for each role from the settings, the quota and recent launch failures.",
    "hosts.launching": "Launching a session: the host's command, the model and effort, and preflight warnings.",
    "hosts.visible": "Turns the desktop apps show, for a lead who wants to watch the sessions.",
    "hosts.agent_turns": "Running one turn of an agent, headless or in an app, and noting what it used.",
    "prompts": "The prompts the script sends, and filling them in for a builder, reviewer or planner.",
    "building": "Builder sessions and slots: when a session is stale, the builder limit and the quiet window.",
    "results.changes": "The release notes, which a newer script prints to a lead still on an older one.",
    "results.result_files": "Result files, the running marks, the installed version and fitting a `next`.",
    "merge.checkouts": "The script's own checkouts of the main branch, and the modules that landed.",
    "item_checks": "Running an item's check and the project's setup, and the Ready for Review checks.",
    "main_branch_checks": "Main-branch checks: running them on landed commits and finding the commit that broke one.",
    "status_md": "STATUS.md, the page that shows each module's progress, written from the records.",
    "merge.landing": "Landing a branch on main, with or without the tests, and the script's own commits.",
    "merge.merge_queue": "The merge queue: batching merge requests, testing them together and splitting a failure.",
    "adoption": "Adopting a planner's changes to the plan files, after checking them.",
    "what_next": "What to do next: the next command for each module, the user's decisions and plan drift.",
    "cleanup": "Cleanup: what the script left on disk that is safe to remove.",
    "routine_steps": "The routine steps a lead's `run` takes in order, and what each step's result means.",
    "delivery_flow": "Flow: how fast work moves through building, review and merging.",
    "machine": "The machine: its load, memory and disk, and the processes using them.",
    "watch": "Watching a project for warning signs, and summarising what happened since the last look.",
    "reports": "The report a lead gives the user: what changed in a window of time.",
    "supervisor": "The supervisor, which keeps runs going and wakes the lead when something needs it.",
    "results.emit": "Printing a command's result line, with the warnings and the wake the lead needs.",
    "routine_runner": "Running the routine steps one after another, as a lead's `run` does.",
    "migrate.evidence_moves": "Moving evidence out of git into the working folder.",
    "migrate.migration": "Migrating a project's plan files, branches and local files to the current layout.",
    "commands.merge_commands": "The `merge` and `check` commands.",
    "commands.plan_command": "The `plan` command, which starts a planner and keeps what it wrote.",
    "commands.review_command": "The `review` command, which starts a reviewer and keeps its review.",
    "commands.run_command": "The `run` command, which starts a builder on a work package and sees it through.",
    "commands.state_commands": "The commands that read or set a project's state: ready, status, next, settings and more.",
    "commands.model_commands": "The `models` and `quota` commands.",
    "commands.job_commands": "The `lock`, `locks`, `background`, `jobs` and `wait` commands.",
    "commands.thread_commands": "The `thread` command, which shows or steers a session.",
    "commands.human_commands": "The commands that record the user's decisions, and `adopt`.",
    "commands.report_commands": "The reporting commands: cost, flow, serve, history, dashboard, report and watch.",
    "commands.maintenance_commands": "Maintenance commands: rename, migrate, cleanup, main-check and supervise.",
    "cli.help_texts": "The help texts: the usage, the examples, the routine steps and each command's help.",
    "cli.parsing": "The argument parser, and `main`, which runs a command and reports a crash as a result.",
}

EDITS = {
    "config": [
        ("\nfrom relay import codex as relay_codex\n", ""),
        ("sys.path.insert(0, str(_RELAY))\n",
         "sys.path.insert(0, str(_RELAY))\nfrom relay import codex as relay_codex  # noqa: E402  (found just above)\n"),
        ("sys.path.insert(0, str(Path(__file__).resolve().parent))",
         "sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # the scripts folder, for the sibling modules"),
        ("    here = Path(__file__).resolve()\n",
         "    here = Path(__file__).resolve().parents[1] / \"agent_loop.py\"\n"),
        ("LOOP = Path(__file__).resolve()\n",
         "LOOP = Path(__file__).resolve().parents[1] / \"agent_loop.py\"  # the entry point, which every command names\n"),
    ],
}

INIT = '''"""The orchestrate script's code. agent_loop.py, beside this package, is its entry point, and the interface other
code loads by file path: it re-exports every name of every module here.

MODULES lists the modules from the bottom up. A module imports only modules listed before it, and imports them
whole (`from orchestrate import repository`, then `repository.git(...)`), so that a patch on a name reaches every
module that calls it.
"""
import importlib
import types

from orchestrate import config  # noqa: F401  (puts agent-relay and the sibling scripts on sys.path)

MODULES = (
{modules}
)


def load() -> list[types.ModuleType]:
    """Every module, imported from the bottom up."""
    return [importlib.import_module(f"orchestrate.{{name}}") for name in MODULES]


def owners(modules: list[types.ModuleType]) -> dict[str, types.ModuleType]:
    """Each name a module defines, mapped to that module. A name a module imports belongs to where it came from."""
    out = {{}}
    for module in modules:
        for name, value in vars(module).items():
            if name.startswith("__") or name == "annotations" or isinstance(value, types.ModuleType):
                continue
            home = getattr(value, "__module__", None) if callable(value) else module.__name__
            if home == module.__name__:
                out[name] = module
    return out
'''

FACADE = '''#!/usr/bin/env python3
"""Drives builders, reviewers and planners for the orchestrate process: `agent_loop.py --help` says how.

This file is the script's entry point, and the interface other code loads by file path. The code is in the
orchestrate package beside it. Every name each module defines is re-exported here. Assigning one here, as a test's
patch does, assigns it in the module that defines it, so the code that uses it sees the change. A name the modules
import, such as `time`, or a builtin, such as `print`, is assigned in every module.
"""
import builtins
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import orchestrate  # noqa: E402

_MODULES = orchestrate.load()
_OWNERS = orchestrate.owners(_MODULES)
for _module in reversed(_MODULES):  # what the modules import too, such as `time`, so a patch on it can be undone
    globals().update({k: v for k, v in vars(_module).items() if not k.startswith("__") and k != "annotations"})
globals().update({name: getattr(module, name) for name, module in _OWNERS.items()})
__doc__ = _OWNERS["USAGE"].USAGE

# The names Thrum's own scripts read or patch on this module. They are kept, with their signatures, as long as
# Thrum needs them; tests/orchestration/test_structure.py checks them.
SUPPORTED = (
    "pid_alive", "lock_tickets", "write_atomic", "main_check_dir", "main_check_runs", "main_check_flight",
    "main_check_runner", "main_check_lines", "main_check_tree", "main_check_cover", "MAIN_CHECK_TRIES", "profile",
    "loop_dir", "git_common_dir", "repository_of", "held", "take_file_lock", "file_lock", "lock_settings",
    "quiet_claim", "QUIET_FILE", "stop_leftovers", "kill_group", "now", "RUN_POLL_S", "LOCK_POLL_S",
    "agents_working",
)


class _Facade(types.ModuleType):
    def __setattr__(self, name: str, value) -> None:
        if name in _OWNERS:
            setattr(_OWNERS[name], name, value)
        elif not name.startswith("__"):
            shared = [m for m in _MODULES if name in vars(m)]
            if not shared and hasattr(builtins, name):
                shared = _MODULES
            if not shared and name not in vars(self):
                raise AttributeError(f"no module of the orchestrate package defines or imports {name}")
            for module in shared:
                setattr(module, name, value)
        super().__setattr__(name, value)

    def __delattr__(self, name: str) -> None:
        if name not in _OWNERS and hasattr(builtins, name):
            for module in _MODULES:
                if name in vars(module):
                    delattr(module, name)
        super().__delattr__(name)


# A loader that runs this file without registering it in sys.modules gets the copies, without the forwarding.
if vars(sys.modules.get(__name__, types)) is globals():
    sys.modules[__name__].__class__ = _Facade

if __name__ == "__main__":
    if sys.argv[1:2] == ["_background-job"]:
        background_job(*sys.argv[3:])  # noqa: F821  (re-exported from orchestrate.background_jobs)
    else:
        main()  # noqa: F821  (re-exported from orchestrate.cli.parsing)
'''
