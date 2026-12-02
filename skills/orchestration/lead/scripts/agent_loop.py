#!/usr/bin/env python3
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
