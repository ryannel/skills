"""Scope comparisons on a Rust workspace. No paid reviewers or external services."""

import json
from pathlib import Path

from test_review_state import Repo, lines


class Scope(Repo):
    def setUp(self):
        super().setUp()
        for path in ("crates/game/src/lib.rs", "crates/game/src/tests.rs", "crates/game/src/audio_tests.rs",
                     "crates/game/Cargo.toml", "crates/game/README.md", "crates/game/ship.ron",
                     "crates/game/ship.gltf", "AGENTS.md", "vendor/lib/src/lib.rs", "web/node_modules/x/x.js",
                     "some/third_party/pkg/x.py", "docs/generated.md"):
            self.write(path, lines(8))
        self.write(".gitattributes", "docs/generated.md linguist-generated\n")
        self.commit()

    def test_inventory_and_preview_are_read_only(self):
        preview = self.run_script("preview")
        self.assertEqual(preview["excluded"]["vendored"], 3)
        self.assertEqual(preview["excluded"]["generated"], 1)
        self.assertEqual(preview["inventory"]["tests"]["files"], 2)
        self.assertEqual(preview["inventory"]["data"]["files"], 1)
        self.assertEqual(preview["inventory"]["source"]["files"], 1)
        self.assertEqual(preview["inventory"]["config"]["files"], 3)
        self.assertEqual(preview["depths"]["scan"]["reviews"], 0)
        self.assertFalse((self.root / ".codebase-review").exists())
        self.assertEqual(self.run_script("status")["options"]["all"]["files"], 6)
        self.assertIn("no reviewable file", self.run_script("preview", "--paths", "vendor", ok=False).stderr)

    def test_every_depth_matches_the_preview(self):
        args = ("--scope", "all", "--max-lines", "10")
        preview = self.run_script("preview", *args)
        for depth in ("overview", "quick", "full"):
            with self.subTest(depth=depth):
                estimate = preview["depths"][depth]
                result = self.run_script("plan", *args, "--depth", depth, "--max-reviewers", str(estimate["reviews"]))
                plan = self.load_plan(result)
                self.assertEqual(len(plan["reviews"]), estimate["reviews"])
                self.assertEqual(len(plan["sections"]), estimate["sections"])
                self.assertEqual(set(plan["focus_areas"]), set(estimate["areas"]))
                self.assertEqual(result["in_scope_files"], 8)
                for r in plan["reviews"]:
                    self.assertNotIn("vendor/", Path(r["brief"]).read_text())
                    self.assertNotIn("$", Path(r["brief"]).read_text())
                self.assertEqual(sum(r["section"] != "across" and r["files"][0]["path"].endswith("lib.rs")
                                     for r in plan["reviews"]), {"overview": 0, "quick": 1, "full": 2}[depth])

    def test_full_depth_can_be_narrowed_and_capped(self):
        args = ("--paths", "crates/game/src/lib.rs", "--focus", "performance", "--scope", "all")
        p = self.run_script("preview", *args)
        self.assertEqual(p["depths"]["full"]["reviews"], 3)
        self.assertEqual(p["depths"]["quick"]["reviews"], 1)
        self.assertEqual(p["depths"]["overview"]["reviews"], 1)
        failed = self.run_script("plan", *args, "--depth", "full", "--max-reviewers", "2", ok=False)
        self.assertIn("above --max-reviewers", failed.stderr)
        self.assertFalse((self.root / ".codebase-review").exists())
        plan = self.load_plan(self.run_script("plan", *args, "--depth", "full"))
        self.assertEqual(plan["focus_areas"], ["performance"])
        self.assertNotIn("agent-setup", Path(plan["reviews"][0]["brief"]).read_text())
        self.assertEqual(self.run_script("preview", "--focus", "architecture")["areas"], {"design": "Architecture"})

    def test_no_assumed_coverage_from_a_missing_account_or_a_quick_read(self):
        args = ("--paths", "crates/game/src/lib.rs", "--focus", "performance", "--scope", "outstanding")
        for depth, account in (("quick", False), ("quick", True), ("full", True)):
            plan = self.load_plan(self.run_script("plan", *args, "--depth", depth))
            for r in plan["reviews"]:
                read = {f["path"]: "read" for f in r["files"]}
                self.findings(plan, r["id"], [], **({"files": read} if account else {}))
            self.report(plan)
            self.run_script("record")
            d = self.run_script("preview", *args)["depths"]
            self.assertEqual(d["quick"]["sections"], 0 if account else 1)
            self.assertEqual(d["full"]["sections"], 0 if depth == "full" else 1)

    def test_whole_areas_are_reported_but_give_no_file_credit(self):
        args = ("--scope", "all", "--focus", "documentation,agent-setup")
        plan = self.load_plan(self.run_script("plan", *args, "--depth", "overview"))
        self.assertEqual(plan["sections"], [])
        self.all_done(plan)
        self.findings(plan, "overview-agent-setup", [{"file": "AGENTS.md", "line": 1, "quote": "x = 0",
                                                      "title": "Missing setup step"}])
        batch = self.run_script("collect")["verify_batches"][0]
        Path(batch["verdicts_file"]).write_text(json.dumps({"verdicts": [
            {"finding": "overview-agent-setup#1", "severity": "low", "reason": "checked", "verdict": "confirmed"}]}))
        self.run_script("report")
        self.assertIn("Missing setup step", (self.root / plan["report"]).read_text())
        self.assertEqual(self.run_script("record")["files_recorded"], 0)

    def test_no_baseline_or_inapplicable_area(self):
        self.assertEqual(self.run_script("preview", "--scope", "changed")["depths"]["full"]["reviews"], 0)
        paths = ("--paths", "crates/game/src/lib.rs")
        preview = self.run_script("preview", *paths)
        self.assertNotIn("agent-setup", preview["depths"]["overview"]["areas"])
        self.assertEqual(self.run_script("preview", *paths, "--focus", "readme")["depths"]["full"]["reviews"], 0)
        for option in ("--focus", "--paths"):
            self.assertNotEqual(self.run_script("preview", option, ",", ok=False).returncode, 0)

    def test_project_areas_replace_the_builtins_and_credit_each_read(self):
        self.write(".codebase-review/focus-areas.md",
                   "## Stability\n\nApplies to: source\n\nPreserve replay.\n\n"
                   "## Naming\n\nApplies to: docs\n\nUse the glossary.\n")
        self.commit()
        args = ("--scope", "outstanding", "--focus", "stability,naming")
        before = self.run_script("preview", *args)
        self.assertEqual(list(before["areas"]), ["stability", "naming"])
        plan = self.load_plan(self.run_script("plan", *args, "--depth", "full"))
        for r in plan["reviews"]:
            read = {f["path"]: "read" for f in r["files"]}
            self.findings(plan, r["id"], [], files=read)
        self.report(plan)
        self.run_script("record")
        after = self.run_script("preview", *args)
        self.assertEqual(after["depths"]["full"]["reviews"], 0)

    def test_read_only_markdown_lists_all_depths_and_real_paths(self):
        result = self.run_script("preview", "--markdown", ok=False)
        self.assertEqual(result.returncode, 0)
        for label in ("Scan", "Overview", "Quick", "Full depth", "crates/game", "3 vendored", "Verification"):
            self.assertIn(label, result.stdout)
        self.assertFalse((self.root / ".codebase-review").exists())

    def test_partial_full_pass_never_finishes_a_single_focus(self):
        args = ("--scope", "outstanding", "--focus", "performance", "--depth", "full")
        plan = self.load_plan(self.run_script("plan", *args))
        for r in plan["reviews"]:
            if not r["id"].endswith("-second"):
                self.findings(plan, r["id"], [], files={f["path"]: "read" for f in r["files"]})
        self.report(plan)
        self.assertEqual(self.run_script("record")["files_recorded"], 0)
        self.assertEqual(self.run_script("preview", "--focus", "performance")["depths"]["full"]["sections"], 1)

    def test_one_run_exclusions_remove_derived_files_without_project_edits(self):
        self.write("book/llms-full.txt", lines(5000))
        self.commit()
        args = ("--exclude", "book/llms*.txt", "--exclude", "crates/game/src/tests.rs")
        result = self.run_script("preview", *args)
        self.assertEqual(result["inventory"]["docs"]["lines"], 16)
        self.assertEqual(result["inventory"]["tests"]["files"], 1)
        plan = self.load_plan(self.run_script("plan", "--scope", "outstanding", "--depth", "full", *args))
        self.assertEqual(len(plan["reviews"]), result["depths"]["full"]["reviews"])
        self.assertFalse(any(f["path"].startswith("book/") for s in plan["sections"] for f in s["files"]))
        self.assertEqual(self.run_script("preview")["inventory"]["docs"]["lines"], 5016)
        self.assertNotEqual(self.run_script("preview", "--exclude", "bad-path", ok=False).returncode, 0)

    def test_preview_reports_largest_files_and_hyphenated_licenses_as_docs(self):
        self.write("LICENSE-APACHE", lines(200))
        self.write("LICENSE-MIT", lines(25))
        self.commit()
        result = self.run_script("preview")
        largest = {item["path"]: item for item in result["largest_files"]}
        self.assertIn("LICENSE-APACHE", largest)
        self.assertEqual(largest["LICENSE-APACHE"]["kind"], "docs")
        self.assertEqual(result["largest_files"][0]["lines"], max(item["lines"] for item in result["largest_files"]))
