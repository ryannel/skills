"""Portable history, clean checkouts and direct CLI entry points."""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

from test_review_state import Repo, SCRIPT, lines


class History(Repo):
    def setUp(self):
        super().setUp()
        self.write("src/a.py", lines(8))
        self.write("src/b.py", lines(8, "b"))
        self.commit()

    def cli(self, *args):
        p = subprocess.run([sys.executable, "-B", SCRIPT.with_name("review.py"), *args],
                           cwd=self.root, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)

    def test_partial_review_and_rename_in_fresh_checkout(self):
        plan = self.load_plan(self.cli("plan", "--scope", "all", "--depth", "quick",
                                       "--focus", "correctness", "--max-lines", "8"))
        first = next(r for r in plan["reviews"] if r["section"] != "across" and r["files"][0]["path"] == "src/a.py")
        self.findings(plan, first["id"], [], files={"src/a.py": "read"})
        dest = "docs/reports/test"
        self.cli("issues", "export", "--catalog", dest)
        self.cli("history", "--write-index")
        self.assertIn("../docs/reports/test/catalog.json", (self.root / ".codebase-review/README.md").read_text())
        self.git("mv", "src/a.py", "src/new name.py")
        self.write("src/c.py", lines(2))
        self.commit()
        with tempfile.TemporaryDirectory() as clone:
            self.git("clone", "-q", ".", clone)
            self.root = Path(clone)
            row, = self.cli("history")["entries"]
            self.assertEqual((row["id"], row["state"], row["reviews_done"], row["files_with_coverage"]),
                             (plan["id"], "partial", 1, 1))
            self.assertEqual(self.cli("status")["last_review"]["catalog"], dest)
            preview = self.cli("preview")
            self.assertEqual(preview["previous"]["state"], "partial")
            # Exported catalogue metadata is excluded from the reviewable inventory.
            self.assertEqual(preview["selection"]["eligible_files"], 3)
            self.assertEqual(preview["inventory"]["config"]["files"], 0)
            self.assertEqual(preview["inventory"]["docs"]["files"], 0)
            md = subprocess.run([sys.executable, "-B", SCRIPT.with_name("review.py"), "preview", "--markdown"],
                                cwd=self.root, capture_output=True, text=True)
            self.assertEqual(md.returncode, 0, md.stderr)
            self.assertIn(plan["id"], md.stdout)
            changes = {c["path"]: c for c in self.cli("diff", "--id", plan["id"])["changes"]}
            self.assertTrue(changes["src/new name.py"]["had_coverage"])
            self.assertFalse(changes["src/c.py"]["had_coverage"])
            self.assertEqual(self.cli("issues", "stats")["total"], 0)
            self.assertEqual(self.git("status", "--porcelain"), "")
            self.write(dest + "/review.json", "{}")
            legacy, = self.cli("history")["entries"]
            self.assertEqual(legacy["state"], "catalogue")
            self.assertIsNone(legacy["files_with_coverage"])
            self.assertNotIn("had_coverage", self.cli("diff")["changes"][0])
            self.write(dest + "/README.md", "The review stopped after **1 of 1,000 initial readings** at\n"
                       f"`{plan['commit']}`.")
            partial, = self.cli("history")["entries"]
            self.assertEqual((partial["state"], partial["reviews_planned"]), ("partial", 1000))
            self.assertIsNone(partial["files_with_coverage"])
            self.assertNotIn("had_coverage", self.cli("diff")["changes"][0])

    def test_scans_and_index(self):
        for _ in range(2):
            self.cli("scan", "--no-network", "--only", "docs")
        records = self.cli("history")["entries"]
        self.assertEqual(len(records), 2)
        self.assertNotEqual(records[0]["id"], records[1]["id"])
        self.assertEqual(self.cli("diff", "--id", records[0]["id"])["changed_files"], 0)
        scan = Path(records[0]["report"]).parent
        self.cli("archive", "--scan", str(scan))
        self.cli("history", "--write-index")
        index = (self.root / ".codebase-review/README.md").read_text()
        self.assertIn(records[0]["id"], index)
        self.assertNotIn(records[1]["id"], index)
        self.assertNotIn("work/scan", index)
        self.write(".codebase-review/README.md", "Handwritten")
        self.assertNotEqual(self.run_script("history", "--write-index", ok=False).returncode, 0)
        self.assertNotEqual(self.run_script("diff", "--id", "missing", ok=False).returncode, 0)

    def test_inbox_without_review(self):
        add = ("issues", "add", "--owner", "tester", "--title", "Lost data", "--note", "Save, reopen")
        item = self.cli(*add)
        self.assertTrue(item["created"])
        self.assertFalse(self.cli(*add)["created"])
        self.assertEqual(self.cli("issues", "stats")["manual"], 1)
        self.assertEqual(self.cli("issues", "refresh")["manual"], 1)
        self.assertEqual(self.cli("history")["queues"][0]["id"], "inbox")
        self.assertEqual(self.git("status", "--porcelain"), "")
        for args in (("--file", "../outside"), ("--line", "2"), ("--file", "a", "--line", "0")):
            self.assertNotEqual(self.run_script(*add, *args, ok=False).returncode, 0)

    def test_record_and_catalog_are_one_run(self):
        plan = self.full_run("--scope", "all", "--depth", "quick", "--focus", "correctness")
        self.cli("issues", "export", "--catalog", "docs/catalog")
        self.cli("archive", "--id", plan["id"], "--catalog", "docs/catalog")
        row, = self.cli("history")["entries"]
        self.assertEqual(row["catalog"], "docs/catalog")
        self.assertEqual(row["report"], plan["report"])
