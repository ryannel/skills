"""Tests for review.py's scan, each run through the command line against a throwaway git repository.

The registries, the pinned tools and the model are replaced by small stand-ins, so the tests need no network. The last
class runs the real tools, where uvx is installed and they have been downloaded before."""

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[2] / "skills" / "codebase-review" / "scripts"
sys.path.insert(0, str(SCRIPTS))

from review import check_runs, libraries, navigation, partners  # noqa: E402
from review.graph import (cycles, instability, leans_on_less_stable, links_to_cut, propagation_cost)  # noqa: E402
from review.health import indentation  # noqa: E402
from review.repo import Repo, classify  # noqa: E402
from review.step import NotMeasured, Options  # noqa: E402


class Project(unittest.TestCase):
    """A repository to scan. `write` adds a file, `commit` commits everything, and `scan` runs the command."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve()
        self.root = self.home / "project"
        self.root.mkdir()
        self.git("init", "-q", "-b", "main")
        for key, value in (("user.name", "t"), ("user.email", "t@example.invalid"), ("commit.gpgsign", "false")):
            self.git("config", key, value)

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True, text=True).stdout

    def write(self, path, text):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(textwrap.dedent(text).lstrip("\n"))

    def commit(self, subject="change"):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", subject)

    def run_scan(self, *args, env=None):
        return subprocess.run([sys.executable, str(SCRIPTS / "review.py"), "scan", "--no-network", *args], cwd=self.root,
                              capture_output=True, text=True, env={**os.environ, "HOME": str(self.home), **(env or {})})

    def scan(self, *args, env=None):
        p = self.run_scan(*args, env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.printed = json.loads(p.stdout)
        out = Path(self.printed["out"])
        self.leads = json.loads((out / "leads.json").read_text())
        self.broken = json.loads((out / "broken-rules.json").read_text())
        self.summary = (out / "summary.md").read_text()
        return json.loads((out / "measurements.json").read_text())

    def leads_of(self, kind):
        return [(lead["file"], lead["line"]) for lead in self.leads if lead["kind"] == kind]


class Running(Project):
    def test_it_reads_the_commit_and_keeps_its_results_out_of_git(self):
        self.write("src/a.py", "x = 1\n")
        self.commit()
        self.write("src/a.py", "x = 1\ny = 2\n")
        found = self.scan("--only", "code")
        self.assertEqual(found["code"]["files"]["source"], {"files": 1, "lines": 1})
        self.assertEqual(self.git("status", "--porcelain").split(), ["M", "src/a.py"])

    def test_a_tool_that_cannot_run_is_reported_and_the_rest_is_still_measured(self):
        self.write("src/a.py", "def f():\n    return 1\n")
        self.commit()
        bare = self.home / "bin"
        bare.mkdir()
        (bare / "git").symlink_to(shutil.which("git"))
        found = self.scan("--only", "code,copies,docs,health", env={"PATH": str(bare)})
        self.assertNotIn("copy_rank", found["health"]["parts"][0])
        self.assertIsNone(found["health"]["parts"][0]["copied_percent"])
        self.assertNotIn("**Copies: ++**", self.summary)
        self.assertIn("uvx", found["not_measured"]["code"][0])
        self.assertIn("uvx", found["not_measured"]["copies"][0])
        self.assertIn("uvx", self.summary)
        self.assertEqual(found["code"]["files"]["source"]["files"], 1)

    def test_a_step_that_breaks_does_not_lose_the_others(self):
        self.write("README.md", "# Hello\n")
        self.commit()
        repo = Repo(self.root)
        from review import scan
        with mock.patch.dict(scan.STEPS, {"names": lambda *_: 1 / 0}), mock.patch("os.nice"):
            printed = scan.scan(repo, Options(network=False), self.home / "out", ["names", "docs"])
        self.assertIn("ZeroDivisionError", printed["not_measured"]["names"][0])
        self.assertIn("## Documents", (self.home / "out" / "summary.md").read_text())

    def test_an_empty_commit_can_be_scanned(self):
        self.git("commit", "-q", "--allow-empty", "-m", "start")
        self.scan("--skip", "code,copies")
        self.assertNotIn("it broke", self.summary)

    def test_mistakes_are_explained(self):
        p = self.run_scan("--only", "speed")
        self.assertIn("speed: not a step", p.stderr)
        p = subprocess.run([sys.executable, str(SCRIPTS / "review.py"), "scan", "--repo", str(self.home)],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 1)
        self.assertIn("not inside a git repository", p.stderr)

    def test_code_that_came_from_elsewhere_is_left_out(self):
        self.write("vendor/lib/a.py", "x = 1\n")
        self.write("made.py", "x = 1\n")
        self.write(".gitattributes", "made.py linguist-generated\n")
        self.write("src/a.py", "x = 1\n")
        self.commit()
        repo = Repo(self.root)
        self.assertEqual([f.path for f in repo.of("source")], ["src/a.py"])
        self.assertEqual((repo.left_out["vendored"], repo.left_out["generated"]), (1, 1))

    def test_files_are_sorted_into_kinds(self):
        for path, kind in {"src/app.py": "source", "tests/test_app.py": "tests", "src/view_tests.rs": "tests",
                           "docs/guide.md": "docs", "LICENSE": "docs", "ci.yml": "config", "Dockerfile": "config",
                           "tests/fixtures/a.py": "data", "src/latest.rs": "source", "assets/hill.gltf": "data",
                           "scenes/hill.ron": "config"}.items():
            self.assertEqual(classify(path), kind, path)
        self.assertEqual(classify("prompts/a.md", [("prompts/", "source")]), "source")


class Structure(Project):
    def test_imports_are_followed_in_each_language(self):
        self.write("py/app/main.py", "from app import store\nfrom .views import page\nimport json\n")
        self.write("py/app/store.py", "A = 1\n")
        self.write("py/app/views/__init__.py", "")
        self.write("py/app/views/page.py", "from .. import store\n")
        self.write("web/index.ts", "import { a } from './lib/a.js'\nexport * from './lib'\n")
        self.write("web/lib/a.ts", "export const a = 1\n")
        self.write("web/lib/index.ts", "export const b = require('../index')\n")
        self.write("Cargo.toml", '[package]\nname = "engine"\n')
        self.write("src/lib.rs", "mod draw;\nuse crate::{\n    draw::mesh::Mesh,\n    world,\n};\n// crate::unused::x\n")
        self.write("src/draw/mod.rs", "pub mod mesh;\nuse super::world::World;\n")
        self.write("src/draw/mesh.rs", "use super::super::world::World;\n")
        self.write("src/world.rs", "pub struct World;\n")
        self.write("src/unused.rs", "pub fn x() {}\n")
        self.commit()
        uses = {path: sorted(targets) for path, targets in Repo(self.root).imports[0].items() if targets}
        self.assertEqual(uses, {
            "py/app/main.py": ["py/app/store.py", "py/app/views/page.py"],
            "py/app/views/page.py": ["py/app/store.py"],
            "web/index.ts": ["web/lib/a.ts", "web/lib/index.ts"],
            "web/lib/index.ts": ["web/index.ts"],
            "src/lib.rs": ["src/draw/mesh.rs", "src/world.rs"],
            "src/draw/mod.rs": ["src/world.rs"],
            "src/draw/mesh.rs": ["src/world.rs"],
        })

    def test_packages_are_the_parts_and_their_manifests_say_what_they_use(self):
        self.write("crates/core/Cargo.toml", '[package]\nname = "core"\n')
        self.write("crates/core/src/lib.rs", "pub fn a() {}\n" * 5)
        self.write("crates/app/Cargo.toml", '[package]\nname = "app"\n[dependencies]\nkernel = { path = "../core", package = "core" }\n')
        self.write("crates/app/src/main.rs", "fn main() {}\n" * 9)
        self.write("scripts/go.py", "x = 1\n")
        self.write("run.py", "x = 1\n")
        self.commit()
        found = self.scan("--only", "structure")["structure"]
        self.assertEqual(found["divided_by"], "package manifests")
        self.assertEqual([(p["part"], p["uses"], p["used_by"]) for p in found["parts"]],
                         [("crates/app", ["crates/core"], []), ("crates/core", [], ["crates/app"]),
                          ("(root)", [], []), ("scripts", [], [])])

    def test_parts_that_use_each_other_and_change_together_are_found(self):
        self.write("orders/api.py", "import billing.pay\n")
        self.write("billing/pay.py", "import orders.api\n")
        self.write("shop/page.py", "x = 0\n")
        self.commit()
        for i in range(6):
            self.write("orders/api.py", f"import billing.pay\nn = {i}\n")
            self.write("billing/pay.py", f"import orders.api\nn = {i}\n")
            self.commit()
        found = self.scan("--only", "structure")["structure"]
        self.assertEqual([(c["members"], c["links"], len(c["cut"])) for c in found["part_cycles"]],
                         [(["billing", "orders"], 2, 1)])
        self.assertEqual((found["commits_touching_several_parts"], found["code_commits"]), (7, 7))
        self.assertEqual(found["files_in_different_parts_that_change_together"],
                         [{"files": ["billing/pay.py", "orders/api.py"], "commits": 7, "share": 1.0}])

    def test_one_choice_made_in_many_files_is_found_and_unrelated_ones_are_not(self):
        for name in ("draw", "save", "load"):
            self.write(f"src/{name}.rs", "match s { Shape::Round => 1, Shape::Square => 2 }\n")
        for name, value in (("a", "x"), ("b", "y"), ("c", "z")):
            self.write(f"src/{name}.py", f"if kind == '{value}1' or kind == '{value}2' or kind == '{value}3': pass\n")
        self.commit()
        found = self.scan("--only", "structure")["structure"]["same_choice_in_many_files"]
        self.assertEqual(found, [{"on": "Shape", "files": ["src/draw.rs", "src/load.rs", "src/save.rs"]}])

    def test_files_that_change_together_are_a_lead_only_when_nothing_links_them(self):
        for i in range(9):
            self.write("src/limits.py", f"MOST = {i}\n")
            self.write("web/form.js", f"const most = {i}\n")
            self.commit()
            self.write("src/sheet.rs", f'const S: &str = include_str!("sheet.wgsl"); // {i}\n')
            self.write("src/sheet.wgsl", f"// {i}\n")
            self.commit()
            self.write("src/water.rs", f"// {i}\n")
            self.write("src/water.wgsl", f"// {i}\n")
            self.commit()
        self.scan("--only", "structure")
        self.assertEqual([(lead["file"], lead["other"], lead["commits"]) for lead in self.leads
                          if lead["kind"].startswith("files that change together")], [("src/limits.py", "web/form.js", 9)])

    def test_the_cut_breaks_every_circle_and_is_small(self):
        ring = {"a": {"b"}, "b": {"c"}, "c": {"a"}}
        self.assertEqual(len(links_to_cut(ring, list(ring))), 1)
        hub = {"hub": {"a", "b", "c"}, "a": {"hub"}, "b": {"hub", "a"}, "c": {"hub", "b"}}
        cut = links_to_cut(hub, list(hub))
        self.assertEqual(len(cut), 3)
        self.assertEqual(cycles({n: {m for m in uses if (n, m) not in cut} for n, uses in hub.items()}), [])

    def test_the_formal_measures_match_a_case_worked_by_hand(self):
        # core <- store <- app, and core also uses app's plugin, which is the link that shouldn't be there.
        uses = {"app": {"store", "core"}, "store": {"core"}, "core": {"plugin"}, "plugin": set()}
        self.assertEqual(propagation_cost(uses), (4 + 3 + 2 + 1) / 16)
        self.assertEqual(instability(uses), {"app": 1.0, "store": 0.5, "core": 1 / 3, "plugin": 0.0})
        self.assertEqual(leans_on_less_stable(uses), [])
        uses["core"], uses["plugin"], uses["x"] = {"plugin"}, {"x", "y"}, set()
        uses["y"] = set()
        self.assertEqual(leans_on_less_stable(uses), [("core", "plugin")])
        self.assertEqual(propagation_cost({}), 0)

    def test_cycles(self):
        self.assertEqual(cycles({"a": {"b"}, "b": {"c"}, "c": {"a", "d"}, "d": {"e"}, "e": {"d"}, "f": {"a"}}),
                         [["a", "b", "c"], ["d", "e"]])
        self.assertEqual(cycles({"a": {"b", "gone"}, "b": set()}), [])


class Shape(Project):
    def test_types_with_nearly_the_same_fields_are_found_in_each_language(self):
        fields = ("id", "title", "price", "stock", "colour", "weight")
        self.write("a.rs", "pub struct Item<T> {\n" + "".join(f"    pub {f}: T,\n" for f in fields) + "}\n")
        self.write("b.rs", "struct Row {\n" + "".join(f"    {f}: u8,\n" for f in fields[:5]) + "}\nstruct Small { id: u8 }\n")
        self.write("c.ts", "export interface Item {\n" + "".join(f"  {f}?: string;\n" for f in fields) + "}\n")
        self.write("d.py", "class Item(Base):\n" + "".join(f"    {f}: str\n" for f in fields) + "\n    def go(self):\n        x: int = 1\n")
        self.write("e.py", "class Other:\n    a: int\n    b: int\n    c: int\n    d: int\n    e: int\n")
        self.commit()
        found = self.scan("--only", "shape")["shape"]
        self.assertEqual((found["types_with_fields"], found["types_nearly_the_same"]), (5, 6))
        self.assertIn("`Item` shares 5 of 6 fields with `Row` in b.rs:1", [lead["what"] for lead in self.leads])

    def test_interfaces_and_public_code_that_nothing_else_needs(self):
        for name in ("core", "app"):
            self.write(f"crates/{name}/Cargo.toml", f'[package]\nname = "{name}"\n')
        self.write("crates/core/src/lib.rs", """
            pub trait Store { fn get(&self); }
            pub trait Draw { fn draw(&self); }
            pub struct Disk;
            impl Store for Disk { fn get(&self) {} }
            impl Draw for Disk { fn draw(&self) {} }
            impl<T: Clone> Draw for Vec<T> { fn draw(&self) {} }
            pub fn used() {}
            pub(crate) fn hidden() {}
            """)
        self.write("crates/app/src/main.rs", "use core::{used, Store};\nfn main() { used() }\n")
        self.commit()
        found = self.scan("--only", "shape")["shape"]
        self.assertEqual((found["traits"], found["traits_with_one_implementation"]), (2, 1))
        self.assertEqual(self.leads_of("interface with one implementation"), [("crates/core/src/lib.rs", 1)])
        self.assertEqual(found["public_by_part"], [{"part": "crates/core", "public": 4, "named_only_inside": 2}])


class Documents(Project):
    def test_links_and_names_are_checked_against_the_repository(self):
        self.write("README.md", """
            [guide](docs/guide.md#start), [gone](docs/gone.md), [web](https://example.com/a.md) and [mail](mailto:a@b.c)

            ```
            [in a code block](nowhere.md)
            ```

            Run `src/app.py:12`, `src/old.py`, `and/or`, `src/<name>.py` and `app.py`.
            """)
        self.write("docs/guide.md", "Back to [the start](../README.md). See `lost.png`.\n")
        self.write("docs/alone.md", "Nobody knows me.\n")
        self.write("src/app.py", "x = 1\n")
        self.commit()
        self.scan("--only", "docs")
        self.assertEqual(self.leads_of("dead link"), [("README.md", 1)])
        self.assertEqual(self.leads_of("may name something that is gone"), [("README.md", 7)])
        self.assertEqual(self.leads_of("document nothing points to"), [("docs/alone.md", None)])

    def test_a_link_that_works_only_on_this_machine_is_not_called_dead(self):
        self.write(".gitignore", "proof/\n")
        self.write("README.md", "[proof](proof/run.md)\n")
        self.write("proof/run.md", "it ran\n")
        self.commit()
        self.scan("--only", "docs")
        self.assertEqual(self.leads_of("link to a file that isn't in git"), [("README.md", 1)])
        self.assertEqual(self.leads_of("dead link"), [])

    def test_a_document_left_behind_by_its_code_is_found(self):
        self.write("README.md", "`src/app.py` does it all.\n")
        self.write("src/app.py", "x = 0\n")
        self.commit()
        for i in range(1, 12):
            self.write("src/app.py", f"x = {i}\n")
            self.git("add", "-A")
            later = {**os.environ, "GIT_COMMITTER_DATE": f"2099-01-01T00:00:{i:02d}Z"}
            subprocess.run(["git", "commit", "-q", "-m", "change"], cwd=self.root, check=True, env=later)
        self.scan("--only", "docs")
        self.assertEqual(self.leads_of("document the code may have moved on from"), [("README.md", None)])


class AgentSetup(Project):
    def test_what_an_agent_loads_is_added_up(self):
        self.write("CLAUDE.md", "Start at @docs/rules.md, and mail me@example.com. `@docs/quoted.md` is only quoted.\n")
        self.write("docs/rules.md", "r" * 400)
        self.write("docs/quoted.md", "q" * 400)
        self.write(".claude/skills/ship/SKILL.md", f"---\nname: ship\ndescription: {'d' * 80}\n---\nShip it.\n")
        self.commit()
        found = self.scan("--only", "agent_setup")["agent_setup"]
        self.assertEqual(set(found["loaded_at_the_start"]["claude"]["files"]), {"CLAUDE.md", "docs/rules.md"})
        self.assertEqual(found["loaded_at_the_start"]["claude"]["files"]["docs/rules.md"], 100)
        self.assertEqual(found["skills_agents_load_here"], {".claude/skills/ship/SKILL.md": 20})

    def test_stale_instructions_are_found(self):
        self.write("AGENTS.md", "Read `src/core.py`. Run `npm run lint`, then `npm run build`.\n")
        self.write("package.json", '{"name": "app", "scripts": {"build": "tsc"}}')
        self.write("src/app.py", "x = 1\n")
        self.commit()
        self.scan("--only", "agent_setup")
        self.assertEqual(self.leads_of("may point agents at something that is gone"), [("AGENTS.md", 1)])
        self.assertEqual([lead["what"] for lead in self.leads if "command" in lead["kind"]], ["`npm run lint` isn't defined"])

    def test_memories_are_read_only_when_asked(self):
        self.write("src/app.py", "x = 1\n")
        self.commit()
        slug = "".join(c if c.isalnum() else "-" for c in str(self.root))
        project = self.home / ".claude" / "projects" / slug
        (project / "memory").mkdir(parents=True)
        (project / "memory" / "MEMORY.md").write_text("- [Old](old.md)\n")
        (project / "memory" / "old.md").write_text("See `src/removed.py`.\n")
        found = self.scan("--only", "agent_setup")
        self.assertNotIn("memory", found["agent_setup"])
        self.assertIn("--personal", found["not_measured"]["agent_setup"][0])
        found = self.scan("--only", "agent_setup", "--personal")["agent_setup"]
        self.assertEqual(found["memory"]["files"], 1)
        self.assertEqual(len(self.leads_of("a memory may point at something that is gone")), 1)


class Sessions(Project):
    """What recorded sessions show, from a few made up in the form each host writes."""

    SECRET = "the user's private words"

    def setUp(self):
        super().setUp()
        self.write("docs/guide.md", "Read me.\n")
        self.write("docs/design/examples.md", "Examples.\n")
        self.write("docs/unread.md", "u" * 400)
        self.write("AGENTS.md", "The examples are in `proof/examples.md`.\n")
        for name in ("ship", "test"):
            self.write(f".claude/skills/{name}/SKILL.md", f"---\nname: {name}\ndescription: Does it.\n---\n")
        self.commit()

    def record(self, path, rows):
        target = self.home / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("".join(json.dumps(row, separators=(",", ":")) + "\n" for row in rows))

    def claude(self, name, *calls, folder=None, slug=None, tokens=50_000):
        """One session of Claude Code. A call is (tool, input, what it printed)."""
        folder = str(folder or self.root)
        about = {"cwd": folder, "entrypoint": "cli"}
        rows = [{"type": "last-prompt", "lastPrompt": self.SECRET},
                {**about, "type": "attachment", "attachment": {"type": "instructions"}, "rendered": [{"content": "i" * 4000}]},
                {**about, "type": "user", "message": {"content": self.SECRET}}]
        for i, (tool, given, printed) in enumerate(calls):
            usage = {"input_tokens": 1000 * i, "cache_creation_input_tokens": tokens, "output_tokens": 5}
            rows += [{**about, "type": "assistant", "message": {"usage": usage, "content": [
                          {"type": "tool_use", "id": f"t{i}", "name": tool, "input": given}]}},
                     {**about, "type": "user", "message": {"content": [
                          {"type": "tool_result", "tool_use_id": f"t{i}", "content": [{"type": "text", "text": printed}]}]}}]
        slug = "".join(c if c.isalnum() else "-" for c in str(slug or folder))
        self.record(f".claude/projects/{slug}/{name}.jsonl", rows)

    def codex(self, name, command, printed, folder=None):
        def item(kind, **payload):
            return {"timestamp": "2026-12-01T00:00:00Z", "type": "response_item", "payload": {"type": kind, **payload}}
        self.record(f".codex/sessions/2026/12/01/{name}.jsonl", [
            {"type": "session_meta", "payload": {"cwd": str(folder or self.root), "originator": "codex_exec"}},
            item("message", role="user", content=[{"text": self.SECRET}]),
            item("token_count", info={"last_token_usage": {"input_tokens": 20_000}}),
            item("custom_tool_call", call_id="c", input=f'await tools.exec({{cmd: "{command}"}})'),
            item("custom_tool_call_output", call_id="c", output=[{"text": printed}]),
            item("token_count", info={"last_token_usage": {"input_tokens": 90_000}})])

    def test_they_are_read_only_when_asked(self):
        self.claude("a", ("Read", {"file_path": "docs/guide.md"}, "Read me."))
        found = self.scan("--only", "sessions")
        self.assertEqual(found["sessions"], {})
        self.assertIn("--personal", found["not_measured"]["sessions"][0])

    def test_context_documents_and_skills_are_counted_and_nothing_is_quoted(self):
        self.claude("a", ("Read", {"file_path": str(self.root / "docs/guide.md")}, self.SECRET),
                    ("Skill", {"skill": "tools:ship"}, "ok"), tokens=40_000)
        self.claude("b", ("Bash", {"command": f"cd docs && head -5 guide.md; echo '{self.SECRET}' > unread.md"}, ""), tokens=60_000)
        self.codex("c", "sed -n 1,9p docs/design/*.md", self.SECRET)
        found = self.scan("--only", "sessions", "--personal")["sessions"]
        first = {r["host"]: (r["sessions"], r["median_tokens"]) for r in found["first_request"]}
        self.assertEqual(first, {"Claude Code": (2, 50_000), "Codex": (1, 20_000)})
        self.assertEqual(next(r for r in found["first_request"] if r["host"] == "Claude Code")["made_of"],
                         {"instruction files and memory": 1004})
        self.assertEqual({d["file"]: d["sessions"] for d in found["documents"]["opened_most"]},
                         {"docs/guide.md": 2, "docs/design/examples.md": 1})
        self.assertIn("docs/unread.md", found["documents"]["never_opened"])
        self.assertEqual(found["skills"], {"claude_sessions": 2, "used": {"ship": 1}, "never_used": ["test"]})
        for written in Path(self.printed["out"]).iterdir():
            self.assertNotIn(self.SECRET, written.read_text(), written.name)

    def test_files_that_sessions_look_for_and_are_not_there(self):
        gone = "cat: proof/examples.md: No such file or directory"
        self.claude("a", ("Bash", {"command": "cat proof/examples.md"}, gone))
        self.claude("b", ("Read", {"file_path": str(self.root / "proof/examples.md")}, "File does not exist."))
        tree = self.root / ".claude" / "worktrees" / "old"          # a checkout that has been deleted since
        self.claude("c", ("Bash", {"command": "cat proof/examples.md"}, gone), folder=tree)
        self.codex("d", "cat proof/examples.md build/out.txt", gone + "\ncat: build/out.txt: No such file or directory")
        self.claude("e", ("Bash", {"command": "cat docs/guide.md"}, "cat: docs/guide.md: No such file or directory"))
        found = self.scan("--only", "sessions", "--personal")["sessions"]
        self.assertEqual(found["looked_for_and_not_there"], [
            {"path": "proof/examples.md", "sessions": 4, "was_there_before": False,
             "same_name_at": ["docs/design/examples.md"], "named_in": ["AGENTS.md"]}])
        self.assertEqual(self.leads_of("agents look for a file that isn't there"), [("AGENTS.md", None)])
        self.assertIn("`proof/examples.md`", self.summary)

    def test_sessions_of_another_project_are_left_out(self):
        other = self.home / "project-two"
        self.claude("a", ("Read", {"file_path": str(other / "docs/guide.md")}, ""), folder=other)
        self.codex("b", "cat docs/guide.md", "", folder=other)
        found = self.scan("--only", "sessions", "--personal")
        self.assertEqual(found["sessions"], {})
        self.assertIn("there are none", found["not_measured"]["sessions"][0])


class CheckRuns(Project):
    def ledger(self, *runs):
        folder = self.root / ".git" / "orchestrate"
        folder.mkdir()
        rows = [{"command": command, "exit": code, "seconds": seconds, "started_s": time.time() - days * 86400, **more}
                for command, code, seconds, days, more in runs]
        (folder / "check-runs.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows) + "half a li")

    def test_orchestrates_record_is_added_up(self):
        self.write("a.py", "x = 1\n")
        self.commit()
        self.ledger(("./dev check", 0, 100, 1, {}), ("CI=1 ./dev check --fast", 1, 700, 10, {"execution_seconds": 300}),
                    ("./dev check", 124, 900, 10, {}), ("./dev check", -15, 5, 10, {}), ("./dev check", 1, 5, 90, {}),
                    ("pytest -q", 0, 3, 1, {}))
        found = self.scan("--only", "check_runs")
        record = found["check_runs"]["records"][0]
        self.assertEqual((record["runs"], record["different_checks"]), (5, 2))
        check = record["checks"][0]
        self.assertEqual((check["check"], check["runs"], check["median_seconds"], check["failed_percent"], check["timed_out"]),
                         ("dev check", 4, 300, 67, 1))       # the run somebody stopped counts as neither
        self.assertEqual(check["hours_waiting"], 0.11)
        self.assertEqual(check["last_7_days"]["failed_percent"], 0)
        self.assertIn("| `dev check` | 4 | 22 min | 5 min | 15 min | 67% | 0% | passed, 1 in a row |", self.summary)
        self.assertIn("no GitHub Actions workflows", found["not_measured"]["check_runs"][0])

    def test_github_is_asked_for_past_runs(self):
        self.write(".github/workflows/ci.yml", "on: push\n")
        self.commit()
        now = time.time()

        def run(conclusion, minutes, attempt=1, days=1):
            at = [time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - days * 86400 + m * 60)) for m in (0, minutes)]
            return {"workflowName": "CI", "conclusion": conclusion, "status": "completed", "startedAt": at[0], "updatedAt": at[1],
                    "attempt": attempt}
        rows = [run("success", 4), run("success", 6, attempt=2), run("failure", 2), run("cancelled", 1), run("failure", 1, days=60)]
        answer = mock.Mock(returncode=0, stdout=json.dumps(rows))
        repo = Repo(self.root)
        with mock.patch("review.check_runs.shutil.which", return_value="gh"), \
                mock.patch("review.check_runs.subprocess.run", return_value=answer):
            record = check_runs._github(repo, Options())
        self.assertEqual((record["runs"], record["failed_percent"], record["checks"][0]["median_seconds"]), (4, 33, 240))
        self.assertEqual(record["passed_when_run_again_unchanged"], 1)
        with mock.patch("review.check_runs.shutil.which", return_value="gh"), \
                mock.patch("review.check_runs.subprocess.run", return_value=mock.Mock(returncode=4, stdout="")), \
                self.assertRaisesRegex(NotMeasured, "gh couldn't read them"):
            check_runs._github(repo, Options())

    def test_no_record_is_reported_as_not_measured(self):
        self.write(".github/workflows/ci.yml", "on: push\n")
        self.commit()
        found = self.scan("--only", "check_runs")
        self.assertEqual(found["check_runs"], {})
        self.assertEqual(len(found["not_measured"]["check_runs"]), 2)

    def test_runs_of_the_same_check_get_the_same_name(self):
        for command, name in (
                ("CI=1 cargo nextest run --locked -p app -E 'test(/a|b/) && not c'", "cargo nextest"),
                ("rustup run stable cargo test -p app && cargo test -p web", "cargo test"),
                ("cargo fmt --check && (git diff --quiet || JOBS=4 ./dev check-web)", "cargo fmt + dev check-web"),
                ("rg -q 'mod x;' a.rs && python3 -I scripts/cost.py check", "cost.py"),
                ("uv run python -m pytest tests/a.py", "pytest"), ("npm run lint", "npm run lint"),
                ("bash -c 'set -e; make test'", "make test"), ("python3 -c 'print(1)'", "python3 -c"),
                ("test -f out.png", "test -f out.png")):
            self.assertEqual(check_runs.name(command), name)


class Change(Project):
    """The files that usually change with the ones a change touches."""

    def setUp(self):
        super().setUp()
        stream, now = [], int(time.time())      # forty commits at once, which is far quicker than one by one
        for i in range(40):
            stream.append(f"commit refs/heads/main\ncommitter t <t@example.invalid> {now - 4000 + i} +0000\ndata 6\nchange\n")
            for path in ("src/a.rs", *(["src/a.wgsl"] if i % 5 else []), "docs/log.md", "docs/plan.json"):
                stream.append(f"M 100644 inline {path}\ndata 3\n{i:02d}\n\n")
        subprocess.run(["git", "fast-import", "--quiet"], cwd=self.root, check=True, input="".join(stream), text=True)
        self.git("reset", "-q", "--hard")

    def change(self, *args):
        p = subprocess.run([sys.executable, str(SCRIPTS / "review.py"), "change", *args], cwd=self.root, capture_output=True,
                           text=True)
        return json.loads(p.stdout) if p.returncode == 0 else p.stderr

    def test_a_missing_partner_is_listed_and_one_that_changed_is_not(self):
        self.git("checkout", "-q", "-b", "work")
        self.write("src/a.rs", "// new\n")
        self.commit()
        found = self.change()
        self.assertEqual(found["changed_files"], 1)
        usual = found["usually_changed_with_these"]
        self.assertEqual(usual["files"], [{"file": "src/a.wgsl", "usually_changes_with": "src/a.rs", "commits_together": 32,
                                           "of_its_commits": 40, "share": 0.8}])
        self.write("src/a.wgsl", "// new\n")
        self.commit()
        self.assertEqual(self.change()["usually_changed_with_these"]["files"], [])

    def test_a_partner_the_change_deletes_is_not_missing(self):
        self.git("checkout", "-q", "-b", "work")
        self.write("src/a.rs", "// new\n")
        self.git("rm", "-q", "src/a.wgsl")
        self.commit()
        self.assertEqual(self.change()["usually_changed_with_these"]["files"], [])

    def test_the_warnings_are_replayed_on_past_changes(self):
        # `b` changes whenever `a` does, except that every fifth time it follows a commit later. `c` changes as often, alone.
        past = [files for i in range(400) for files in
                ([{"a"}, {"b"}, {"d"}, {"c"}] if i % 5 == 0 else [{"a", "b"}, {"b"}, {"c"}])]
        repo = mock.Mock()
        repo.parts.of.return_value = "part"
        with mock.patch.object(partners, "NEXT", 2):
            found = partners.replay(repo, past, {"a", "b", "c", "d"})
            self.assertEqual((found["changes_with_a_warning"], found["warnings"]), (48, 48))
            self.assertEqual((found["missing_file_followed_percent"], found["a_similar_file_changed_percent"]), (100, 0))
            few = partners.replay(repo, past[:200], {"a", "b", "c", "d"})
        self.assertIsNone(few["missing_file_followed_percent"])     # too few warnings for a percentage to mean anything

    def test_it_says_when_there_is_no_change(self):
        self.assertIn("--base", self.change())


class TestsAndChecks(Project):
    def test_tests_that_cannot_fail_are_told_from_those_that_can(self):
        self.write("tests/test_app.py", """
            import time

            def helper():
                assert 1

            def test_proves():
                assert 1

            def test_through_a_helper():
                helper()

            def test_nothing():
                time.sleep(1)

            def test_through_another_file():
                agree(1)
            """)
        self.write("tests/support.py", "def agree(x):\n    assert x\n")
        self.write("src/lib.rs", """
            fn agree(a: u8) { assert_eq!(a, 1); }
            #[test]
            fn proves() { agree(1); }
            #[test]
            #[should_panic]
            fn panics() { boom(); }
            #[test]
            fn nothing() { run(); }
            """)
        self.write("web/a.test.ts", """
            it('nothing', { timeout: 5 }, () => { run() })
            it('proves', { timeout: 5 }, () => { expect(1).toBe(1) })
            """)
        self.commit()
        found = self.scan("--only", "tests")["tests"]
        self.assertEqual(found["tests"], 9)
        self.assertEqual(self.leads_of("test that may not be able to fail"),
                         [("src/lib.rs", 7), ("tests/test_app.py", 12), ("web/a.test.ts", 1)])
        self.assertEqual(self.leads_of("fixed wait in a test"), [("tests/test_app.py", 13)])

    def test_exceptions_are_listed_with_their_rules_reasons_and_age(self):
        self.write("src/lib.rs", """
            #[expect(clippy::too_many_lines, reason = "one state machine")]
            fn a() {}
            #[allow(dead_code, unused_mut)]
            fn b() {}
            """)
        self.write("src/a.py", "import os  # noqa: F401  kept for plugins\nx = y  # type: ignore[name-defined]\n")
        self.write("src/a.ts", "// eslint-disable-next-line no-console -- the CLI prints\n// @ts-ignore\n")
        self.commit()
        found = self.scan("--only", "checks")["checks"]
        self.assertEqual({(e["file"], e["line"]): (e["rules"], e["reason"]) for e in found["every_exception"]}, {
            ("src/lib.rs", 1): (["clippy::too_many_lines"], "one state machine"),
            ("src/lib.rs", 3): (["dead_code", "unused_mut"], ""),
            ("src/a.py", 1): (["F401"], "kept for plugins"),
            ("src/a.py", 2): (["name-defined"], ""),
            ("src/a.ts", 1): (["no-console"], "the CLI prints"),
            ("src/a.ts", 2): (["ignore"], ""),
        })
        self.assertEqual({e["days_old"] for e in found["every_exception"]}, {0})

    def test_what_a_check_reports_becomes_broken_rules(self):
        self.write("src/a.py", "x = 1\n")
        self.commit()
        lint = f"{sys.executable} -c \"print('src/a.py:1:1: E999 bad'); print('other.py:3: not ours'); raise SystemExit(1)\""
        self.scan("--only", "checks", "--check", lint, "--check", "exit 0", "--check", "exit 3")
        self.assertEqual([(b["file"], b["line"], b["what"]) for b in self.broken],
                         [("src/a.py", 1, "E999 bad"), (None, None, "failed with exit code 3")])


class WorkingFiles(Project):
    def test_what_work_leaves_behind_is_found(self):
        self.write(".gitignore", "build/\n")
        self.write("scratch/try.py", "x = 1\n")
        self.write("app/src/output/mod.rs", "// part of the program\n")
        self.commit()
        self.write("build/big.bin", "x" * 5000)
        self.write("notes.txt", "todo\n")
        found = self.scan("--only", "working_files")["working_files"]
        self.assertEqual(found["ignored_folders_on_disk"]["build"]["bytes"], 5000)
        self.assertEqual(found["tracked_scratch_folders"], {"scratch": 1})
        self.assertIn(("notes.txt", None), self.leads_of("neither tracked nor ignored"))


class Names(Project):
    def test_the_glossary_is_compared_with_the_code(self):
        self.write("docs/GLOSSARY.md", "| Term | Meaning |\n|---|---|\n| Work package | a piece of work |\n| Ledger | gone |\n")
        for part in ("a", "b"):
            self.write(f"{part}/m.py", "class WorkPackage:\n    pass\n\nclass Error:\n    pass\n")
        self.commit()
        found = self.scan("--only", "names")["names"]
        self.assertIn("Ledger", found["terms_the_code_never_uses"])
        self.assertNotIn("Work package", found["terms_the_code_never_uses"])
        self.assertEqual(self.leads_of("one name, several types"), [("a/m.py", None)], "and Error is not one of them")


class Libraries(Project):
    LOCK = """
        version = 4
        [[package]]
        name = "serde"
        version = "1.0.1"
        source = "registry+https://github.com/rust-lang/crates.io-index"
        [[package]]
        name = "glam"
        version = "0.30.2"
        source = "registry+https://github.com/rust-lang/crates.io-index"
        [[package]]
        name = "house-secret"
        version = "0.1.0"
        source = "registry+https://crates.example.com/index"
        """

    def setUp(self):
        super().setUp()
        self.write("Cargo.lock", self.LOCK)
        self.write("Cargo.toml", '[package]\nname = "app"\n[dependencies]\nserde = "1"\nglam = "0.30"\nhouse-secret = "0.1"\n')
        self.write("src/main.rs", "use glam::Vec3;\nuse house_secret::x;\n")
        self.commit()

    def measure(self, answer):
        asked = []

        def fetch(url, body=None):
            asked.append((url, body))
            return answer(url, body)
        with mock.patch.object(libraries, "_fetch", fetch):
            return libraries.measure(Repo(self.root), Options()), asked

    @staticmethod
    def answer(url, body):
        if "querybatch" in url:
            hit = {"vulns": [{"id": "GHSA-1"}, {"id": "RUSTSEC-1"}]}
            return json.dumps({"results": [hit if q["package"]["name"] == "glam" else {} for q in body["queries"]]})
        if "/vulns/" in url:
            return json.dumps({"summary": "bad", "aliases": ["CVE-1"]})
        return "\n".join(json.dumps({"vers": v, "yanked": y}) for v, y in (("1.9.0", False), ("0.31.0", False), ("9.0.0", True))
                         if ("se/rd" in url) == (v == "1.9.0") or y)

    def test_versions_and_advisories_are_looked_up(self):
        found, _ = self.measure(self.answer)
        self.assertEqual(found.facts["behind_by_a_breaking_release"], [{"library": "glam", "have": "0.30.2", "newest": "0.31.0"}])
        self.assertEqual(found.facts["advisories"], 1, "one problem with two advisories counts once")
        self.assertEqual([lead["what"] for lead in found.leads if "unused" in lead["kind"]], ["`serde` isn't named in the code"])

    def test_the_name_of_a_private_library_is_never_sent(self):
        found, asked = self.measure(self.answer)
        self.assertNotIn("house", json.dumps(asked))
        self.assertIn("1 direct libraries don't come from a public registry", " ".join(found.missing))

    def test_a_registry_that_does_not_answer_is_reported(self):
        def broken(url, body):
            raise OSError("no route")
        found, _ = self.measure(broken)
        self.assertEqual(len([m for m in found.missing if "didn't answer" in m]), 2)

    def test_a_breaking_release_is_told_from_a_compatible_one(self):
        for old, new, breaking in (("1.2.3", "1.9.0", False), ("1.2.3", "2.0.0", True), ("0.3.1", "0.3.9", False),
                                   ("0.3.1", "0.4.0", True), ("0.0.1", "0.0.2", True)):
            self.assertEqual(libraries._breaking(old) < libraries._breaking(new), breaking, (old, new))


class Navigation(Project):
    def relay(self, reply):
        """A stand-in for agent-relay that keeps the prompt it was given and prints `reply`."""
        script = self.home / "relay.py"
        script.write_text(f"import json, sys\nopen({str(self.home / 'prompt')!r}, 'w').write(sys.argv[-1])\n"
                          f"print(json.dumps({reply!r}))\n")
        return script

    def history(self, commits):
        for i in range(commits):
            self.write(f"src/part{i}/thing.py", f"x = {i}\n")
            self.commit(f"Teach part {i} to do something new")

    def test_guesses_are_compared_with_what_the_commits_changed(self):
        self.history(10)
        guesses = {str(i): ["src/part0/thing.py", "src/part1/other.py"] for i in range(1, 11)}
        relay = self.relay({"status": "done", "text": f"Here: {json.dumps(guesses)}", "usage": {"input": 5}})
        found = navigation.measure(Repo(self.root), Options(navigation=10, relay=relay)).facts
        self.assertEqual((found["first_guess_percent"], found["in_three_percent"], found["right_folder_percent"]), (10, 10, 20))
        prompt = (self.home / "prompt").read_text()
        self.assertIn("src/part3/: thing.py", prompt)
        self.assertIn("Teach part 3 to do something new", prompt)

    def test_it_says_why_it_could_not_run(self):
        self.history(3)
        repo = Repo(self.root)
        for options, reason in ((Options(navigation=0), "switched off"), (Options(relay=None), "agent-relay"),
                                (Options(relay=Path("x")), "only 3 past commits")):
            with self.assertRaisesRegex(NotMeasured, reason):
                navigation.measure(repo, options)

    def test_a_turn_that_fails_is_not_scored(self):
        self.history(10)
        for reply, reason in (({"status": "limited", "text": "limit reached"}, "ended as limited"),
                              ({"status": "done", "text": "I can't"}, "JSON")):
            with self.assertRaisesRegex(NotMeasured, reason):
                navigation.measure(Repo(self.root), Options(relay=self.relay(reply)))


class Code(Project):
    def fake_uvx(self, lizard="", copies=None, dead=None):
        """A stand-in for uvx that prints lizard's table and writes jscpd's reports."""
        reports = {"jscpd-report.json": copies or {"statistics": {"total": {"duplicatedLines": 0, "percentage": 0, "clones": 0}},
                                                   "duplicates": []}, "basta-report.json": dead or {"findings": []}}
        uvx = self.home / "bin" / "uvx"
        uvx.parent.mkdir(exist_ok=True)
        uvx.write_text(f"#!{sys.executable}\nimport json, pathlib, sys\nif 'lizard' in sys.argv:\n    print({lizard!r})\n"
                       f"else:\n    out = pathlib.Path(sys.argv[sys.argv.index('-o') + 1])\n"
                       f"    for name, report in {reports!r}.items():\n        (out / name).write_text(json.dumps(report))\n")
        uvx.chmod(uvx.stat().st_mode | stat.S_IXUSR)
        return {"PATH": f"{uvx.parent}{os.pathsep}{os.environ['PATH']}"}

    def test_functions_nothing_names(self):
        self.write("src/big.rs", "fn tangled() { used() }\n" + "// more\n" * 30)
        self.write("src/small.rs", "fn used() {}\n")
        self.commit()
        table = ("120,30,9,2,120,l,./src/big.rs,tangled,tangled( ),1,1\n1,1,9,0,1,l,./src/small.rs,used,used( ),1,1")
        found = self.scan("--only", "code", env=self.fake_uvx(lizard=table))["code"]
        self.assertEqual(found["functions_over_100_lines"], 1)
        self.assertEqual(self.leads_of("may be dead code"), [("src/big.rs", 1)])

    def test_a_file_our_own_imports_reach_is_not_called_dead(self):
        self.write("src/a.py", "import b\n")
        self.write("src/b.py", "x = 1\n")
        self.commit()
        dead = {"findings": [{"category": "unused-file", "path": f"src/{n}.py", "start": {"line": 1}, "lines": 1,
                              "confidence": 95, "message": "never imported"} for n in "ab"]}
        self.scan("--only", "copies", env=self.fake_uvx(dead=dead))
        self.assertEqual(self.leads_of("may be dead code"), [("src/a.py", 1)])


class Health(Code):
    def test_uncached_offline_tools_do_not_earn_a_perfect_rank(self):
        self.write("src/a.rs", "fn a() {}\n")
        self.commit()
        env = self.fake_uvx()
        (self.home / "bin" / "uvx").write_text("#!/bin/sh\necho 'unavailable offline' >&2\nexit 1\n")
        found = self.scan("--only", "code,copies,health", env=env)
        for step in ("code", "copies"):
            self.assertIn("unavailable offline", found["not_measured"][step][0])
        self.assertNotIn("complexity_rank", found["health"]["parts"][0])
        self.assertNotIn("**Complexity:", self.summary)

    def test_only_parts_with_measured_functions_get_complexity_ranks(self):
        self.write("src/a.rs", "fn a() {}\n")
        self.write("other/b.rs", "fn b() {}\n")
        self.commit()
        table = "1,1,9,0,1,l,./src/a.rs,a,a( ),1,1"
        found = self.scan("--only", "code,health", env=self.fake_uvx(lizard=table))
        parts = {p["part"]: p for p in found["health"]["parts"]}
        self.assertEqual(parts["everything"]["complexity_rank"], "++")
        self.assertNotIn("complexity_rank", parts["other"])
        self.assertIsNone(parts["other"]["tangled_percent"])

    def at(self, day, subject="change"):
        """Commit as if on that day."""
        self.git("add", "-A")
        when = f"2026-06-{day:02d}T12:00:00Z"
        subprocess.run(["git", "commit", "-q", "-m", subject], cwd=self.root, check=True,
                       env={**os.environ, "GIT_COMMITTER_DATE": when, "GIT_AUTHOR_DATE": when})

    def test_ranks_use_the_published_limits(self):
        self.write("src/a.rs", "fn a() {}\n" * 100)
        self.commit()
        for band, rank in (((0, 0, 0), "++"), ((26, 0, 0), "+"), ((0, 5, 0), "+"), ((0, 10, 0), "o"), ((0, 0, 1), "-"),
                           ((50, 15, 5), "-"), ((0, 16, 0), "--"), ((0, 0, 6), "--")):
            table = "\n".join(f"{lines},{complexity},9,0,1,l,./src/a.rs,f,f( ),1,1"
                              for lines, complexity in zip((*band, 100 - sum(band)), (11, 21, 51, 1)) if lines)
            whole = self.scan("--only", "code,health", env=self.fake_uvx(lizard=table))["health"]["parts"][0]
            self.assertEqual(whole["complexity_rank"], rank, band)

    def test_the_hottest_file_is_nested_and_changes_often(self):
        nested = "fn slow() {\n" + "".join(" " * 4 * d + "if x {\n" for d in range(1, 9)) + "}\n"
        self.write("src/hot.rs", nested)
        self.write("src/flat.rs", "// flat\n" * 200)
        self.write("src/still.rs", nested * 20)
        self.at(1)
        for day in range(2, 8):
            self.write("src/hot.rs", nested.replace("if x", f"if x{day}"))
            self.write("src/flat.rs", "// flat\n" * (200 + day))
            self.at(day, "Fix the crash" if day > 5 else "change")
        found = self.scan("--only", "health")["health"]
        top = found["hotspots"][0]
        self.assertEqual((top["file"], top["commits"], top["fixes"]), ("src/hot.rs", 7, 2))
        self.assertEqual(top["functions"], [{"name": "slow", "commits": 6}])
        self.assertEqual(found["read_first"][0], "src/hot.rs")
        self.assertNotIn("complexity_rank", found["parts"][0], "lizard didn't run")

    def test_the_trend_follows_the_main_line_and_not_a_branch(self):
        self.write("src/a.py", "x = 1\n" * 10)
        self.at(1)
        self.git("checkout", "-q", "-b", "side")
        self.write("src/b.py", "x = 1\n" * 500)
        self.at(9)
        self.git("checkout", "-q", "main")
        self.write("src/a.py", "x = 1\n" * 20)
        self.at(11)
        self.write("src/a.py", "x = 1\n" * 30)
        self.write("src/c.py", "x = 1\n" * 5)
        self.at(21)
        trend = self.scan("--only", "health")["health"]["trend"]
        self.assertEqual([p["lines"] for p in trend], [10, 10, 10, 20, 20, 35])

    def test_indentation(self):
        self.assertEqual(indentation("a\n\n    b\n\tc\n                    d\n"), (4, 7, 1))
        self.assertEqual(indentation("a\n  b\n    c\n      d\n          e\n"), (5, 11, 1))
        self.assertEqual(indentation(""), (0, 0, 0))

    def test_the_picture_holds_the_data_and_no_file_name_can_break_out_of_it(self):
        self.write("src/<script>/a.py", "x = 1\n")
        self.commit()
        self.scan("--only", "health")
        page = (Path(self.printed["out"]) / "picture.html").read_text()
        data = page.split("const D = ", 1)[1].split(";\n", 1)[0]
        self.assertEqual(json.loads(data.replace("<\\/", "</"))["name"], "project")
        self.assertEqual(page.count("</script>"), 1)
        self.assertNotIn("/*DATA*/", page)

    def test_code_with_no_history_or_source(self):
        self.write("README.md", "# Hello\n")
        self.commit()
        self.assertIn("no source", self.scan("--only", "health")["not_measured"]["health"][0])
        self.write("a.py", "x = 1\n")
        self.git("add", "-A")
        self.git("commit", "-q", "--amend", "-m", "start")
        self.assertEqual(self.scan("--only", "health")["health"]["trend"], [])


@unittest.skipUnless(shutil.which("uvx"), "uvx isn't installed")
class RealTools(Project):
    def test_the_pinned_tools_still_print_what_the_scan_reads(self):
        body = "".join(f"    total_{i} = price_{i} * quantity_{i} + shipping_{i}\n" for i in range(12))
        for name in ("a", "b"):
            self.write(f"src/{name}.py", f"def {name}(x, y):\n{body}    if x:\n        return y\n    return total_1\n")
        self.commit()
        found = self.scan("--only", "code,copies", env={"HOME": os.environ["HOME"]})
        if "not_measured" in found and "offline" in json.dumps(found["not_measured"]).lower() or not found.get("copies"):
            self.skipTest("the pinned tools haven't been downloaded here, and tests don't use the network")
        self.assertEqual({(f["name"], f["complexity"], f["parameters"]) for f in found["code"]["largest_functions"]},
                         {("a", 2, 2), ("b", 2, 2)})
        self.assertEqual(found["copies"]["pairs"], 1)
        self.assertEqual(self.leads_of("may be copied code"), [("src/a.py", self.leads[0]["line"])])


class ScanExclusions(Project):
    def test_excluded_manifest_lockfile_and_document_are_not_scanned(self):
        self.write("README.md", "[still a valid link](generated/book.md)")
        self.write("generated/book.md", "[broken](nowhere.md)")
        self.write("generated/Cargo.lock", Libraries.LOCK)
        self.write("generated/Cargo.toml", '[package]\nname = "old"')
        self.write("vendor/other/Cargo.lock", Libraries.LOCK)
        self.write("vendor/other/Cargo.toml", '[package]\nname = "external"')
        self.commit()
        findings = self.scan("--only", "libraries,docs", "--exclude", "generated/")
        self.assertEqual(findings["libraries"]["in_all"], 0)
        self.assertEqual(findings["docs"]["documents"], 1)
        self.assertEqual(findings["docs"]["dead_links"], 0)
        self.assertEqual(findings["selection"]["eligible_files"], 1)
        self.assertIn("matches no eligible", self.run_scan("--exclude", "absent").stderr)


if __name__ == "__main__":
    unittest.main()
