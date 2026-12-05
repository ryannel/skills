"""The orchestrate script's code. agent_loop.py, beside this package, is its entry point, and the interface other
code loads by file path: it re-exports every name of every module here.

MODULES lists the modules from the bottom up. A module imports only modules listed before it, and imports them
whole (`from orchestrate import repository`, then `repository.git(...)`), so that a patch on a name reaches every
module that calls it.
"""
import importlib
import types

from orchestrate import config  # noqa: F401  (puts agent-relay and the sibling scripts on sys.path)

MODULES = (
    "config",
    "terms",
    "helpers",
    "runtime",
    "verification",
    "processes",
    "commandline",
    "repository",
    "plans.layout",
    "titles",
    "evidence",
    "plans.old_names",
    "lock_rules",
    "settings",
    "locks",
    "plans.done_when",
    "holds",
    "plans.record_file",
    "worktrees",
    "registry",
    "background_jobs",
    "inbox",
    "token_usage",
    "cost",
    "history_copy",
    "quiet_window",
    "hosts.codex_desktop",
    "hosts.telemetry",
    "hosts.headless_turns",
    "hosts.quotas",
    "hosts.routing",
    "hosts.launching",
    "hosts.visible",
    "hosts.agent_turns",
    "prompts",
    "building",
    "results.changes",
    "results.result_files",
    "merge.checkouts",
    "item_checks",
    "main_branch_checks",
    "status_md",
    "merge.landing",
    "merge.merge_queue",
    "adoption",
    "what_next",
    "cleanup",
    "routine_steps",
    "delivery_flow",
    "machine",
    "watch",
    "reports",
    "supervisor",
    "results.emit",
    "routine_runner",
    "migrate.evidence_moves",
    "migrate.migration",
    "commands.merge_commands",
    "commands.plan_command",
    "commands.review_command",
    "commands.run_command",
    "commands.state_commands",
    "commands.model_commands",
    "commands.job_commands",
    "commands.thread_commands",
    "commands.human_commands",
    "commands.report_commands",
    "commands.maintenance_commands",
    "cli.help_texts",
    "cli.parsing",
)


def load() -> list[types.ModuleType]:
    """Every module, imported from the bottom up."""
    return [importlib.import_module(f"orchestrate.{name}") for name in MODULES]


def owners(modules: list[types.ModuleType]) -> dict[str, types.ModuleType]:
    """Each name a module defines, mapped to that module. A name a module imports belongs to where it came from."""
    out = {}
    for module in modules:
        for name, value in vars(module).items():
            if name.startswith("__") or name == "annotations" or isinstance(value, types.ModuleType):
                continue
            home = getattr(value, "__module__", None) if callable(value) else module.__name__
            if home == module.__name__:
                out[name] = module
    return out
