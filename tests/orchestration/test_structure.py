"""The script's package keeps its shape: modules import downward only, they import modules rather than names, each
name has one home, and agent_loop.py stays loadable by file path with the names Thrum uses.

Why each rule exists:
- A module that imports one above it makes a cycle, and then the order the modules load in decides what works.
- `from orchestrate import repository`, then `repository.git(...)`, means a patch on `repository.git` reaches every
  caller. `from orchestrate.repository import git` would keep a copy that a patch never reaches.
- Module globals are constants or containers changed in place, so the copies agent_loop.py re-exports never go
  stale. A `global` statement would rebind one behind the copies' back.
- Thrum loads agent_loop.py by file path and builds its own tools from some of its functions, so a change to those
  breaks Thrum without anything here noticing.
"""
import ast
import importlib.util
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import SCRIPTS, agent_loop  # noqa: E402

import orchestrate  # noqa: E402

PACKAGE = SCRIPTS / "orchestrate"

# The parameters of each function Thrum calls, in order.
THRUM_SIGNATURES = {
    "pid_alive": ["pid"],
    "lock_tickets": ["queue", "skip"],
    "write_atomic": ["path", "data"],
    "main_check_dir": ["worktree", "name"],
    "main_check_runs": ["folder", "limit", "unjudged"],
    "main_check_flight": ["folder"],
    "main_check_runner": ["worktree", "prof", "name", "spec", "force"],
    "main_check_lines": ["text", "problems"],
    "main_check_tree": ["worktree", "name", "ref"],
    "main_check_cover": ["worktree", "rows", "commit"],
    "profile": ["worktree", "strict", "missing_ok", "flat_ok", "old_ok", "read_tip"],
    "loop_dir": ["worktree"],
    "git_common_dir": ["worktree"],
    "repository_of": ["common_dir"],
    "held": ["name", "worktree", "what", "waiting", "settings", "deadline"],
    "take_file_lock": ["path", "patience_s"],
    "file_lock": ["path"],
    "lock_settings": ["worktree"],
    "quiet_claim": ["worktree", "folder"],
    "stop_leftovers": ["pgid"],
    "kill_group": ["proc"],
    "now": [],
    "agents_working": ["worktree", "owner"],
}


def module_name(path: Path) -> str:
    return ".".join(path.relative_to(PACKAGE).with_suffix("").parts)


def modules() -> dict[str, ast.Module]:
    return {module_name(p): ast.parse(p.read_text()) for p in sorted(PACKAGE.rglob("*.py"))
            if p.name != "__init__.py"}


def defined(tree: ast.Module) -> set[str]:
    out = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                names = target.elts if isinstance(target, ast.Tuple) else [target]
                out |= {n.id for n in names if isinstance(n, ast.Name)}
    return out


class Layers(unittest.TestCase):
    def test_every_module_is_listed_once(self):
        self.assertEqual(sorted(modules()), sorted(orchestrate.MODULES))
        self.assertEqual(len(set(orchestrate.MODULES)), len(orchestrate.MODULES))

    def test_modules_import_only_modules_below_them(self):
        order = {name: i for i, name in enumerate(orchestrate.MODULES)}
        wrong = []
        for name, tree in modules().items():
            for node in ast.walk(tree):
                if isinstance(node, ast.Import) and any(a.name.startswith("orchestrate") for a in node.names):
                    wrong.append(f"{name} uses `import orchestrate...`; import the module from its package")
                if not isinstance(node, ast.ImportFrom) or not (node.module or "").startswith("orchestrate"):
                    continue
                for a in node.names:
                    target = f"{node.module}.{a.name}".removeprefix("orchestrate.")
                    if target not in order:
                        wrong.append(f"{name} imports the name {a.name} from {node.module}; import its module")
                    elif order[target] >= order[name]:
                        wrong.append(f"{name} imports {target}, which is not below it")
        self.assertEqual(wrong, [])

    def test_no_module_rebinds_a_global(self):
        found = [f"{name}: global {', '.join(n.names)}" for name, tree in modules().items()
                 for n in ast.walk(tree) if isinstance(n, ast.Global)]
        self.assertEqual(found, [], "keep the state in a container that is changed in place, in runtime.py")


class Names(unittest.TestCase):
    def test_each_name_has_one_home(self):
        homes = {}
        for name, tree in modules().items():
            for n in defined(tree):
                homes.setdefault(n, []).append(name)
        twice = {n: where for n, where in homes.items() if len(where) > 1}
        self.assertEqual(twice, {})

    def test_the_entry_point_re_exports_every_name(self):
        # The owners agent_loop worked out when it loaded, before any test patched a function.
        owners = {name: module.__name__.removeprefix("orchestrate.") for name, module in agent_loop._OWNERS.items()}
        expected = {n: m for m, tree in modules().items() for n in defined(tree)}
        self.assertEqual(owners, expected)
        missing = sorted(n for n in expected if not hasattr(agent_loop, n))
        self.assertEqual(missing, [])

    def test_a_patch_through_the_entry_point_reaches_the_module_that_uses_it(self):
        from unittest import mock
        from orchestrate import processes
        with mock.patch.object(agent_loop, "RUN_POLL_S", 7.0):
            self.assertEqual(processes.RUN_POLL_S, 7.0)
        self.assertNotEqual(processes.RUN_POLL_S, 7.0)

    def test_assigning_a_name_no_module_has_is_refused(self):
        with self.assertRaises(AttributeError):
            agent_loop.no_such_name = 1


class ThrumInterface(unittest.TestCase):
    """Thrum loads the script with spec_from_file_location and registers it in sys.modules."""

    def setUp(self):
        spec = importlib.util.spec_from_file_location("thrum_agent_loop", SCRIPTS / "agent_loop.py")
        self.loaded = importlib.util.module_from_spec(spec)
        sys.modules["thrum_agent_loop"] = self.loaded
        self.addCleanup(sys.modules.pop, "thrum_agent_loop", None)
        spec.loader.exec_module(self.loaded)

    def test_the_names_thrum_uses_are_there_with_their_parameters(self):
        import inspect
        self.assertEqual(sorted(self.loaded.SUPPORTED), sorted({*THRUM_SIGNATURES, "MAIN_CHECK_TRIES", "QUIET_FILE",
                                                                "RUN_POLL_S", "LOCK_POLL_S"}))
        for name in self.loaded.SUPPORTED:
            value = getattr(self.loaded, name)
            if name in THRUM_SIGNATURES:
                self.assertEqual(list(inspect.signature(value).parameters), THRUM_SIGNATURES[name], name)

    def test_a_patch_through_a_loaded_copy_reaches_the_module_that_uses_it(self):
        from unittest import mock
        from orchestrate import locks
        with mock.patch.object(self.loaded, "LOCK_POLL_S", 9.0):
            self.assertEqual(locks.LOCK_POLL_S, 9.0)
        self.assertNotEqual(locks.LOCK_POLL_S, 9.0)


if __name__ == "__main__":
    unittest.main()
