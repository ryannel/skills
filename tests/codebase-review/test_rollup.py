"""Integration checks for mixed scopes, evidence, coverage and chat summaries."""

import json
import subprocess
import sys
from pathlib import Path

from test_review_state import SCRIPT, Repo, lines


class Combined(Repo):
    def setUp(self):
        super().setUp()
        self.write("src/save.py", lines(30))
        self.write("src/watch.py", lines(20))
        self.write("docs/build.md", lines(50))
        self.write("vendor/library.py", lines(10))
        self.write("vendor/fix.patch", lines(4))
        self.write("tests/fixtures/raw.py", lines(5))
        self.commit()
        self.write("mix.json", json.dumps([{"depth": "overview", "focus": "correctness"},
                                           {"depth": "full", "paths": "src/save.py", "focus": "correctness"}]))
        self.args = ("--mix", "mix.json", "--scope", "all", "--exclude", "docs/build.md")

    def test_mix_is_read_only_and_caps_the_combination_before_writing(self):
        result = self.run_script("preview", *self.args)
        self.assertEqual((result["unique_files"], result["unique_lines"]), (2, 50))
        self.assertEqual(result["reviews"], 4)
        self.assertEqual(result["verification_scenarios"], [3, 4])
        self.assertEqual(result["assignment_scenarios"], [7, 8])
        table = self.run_script("preview", *self.args, "--markdown", ok=False)
        self.assertIn("**Combined**", table.stdout)
        self.assertIn("7 / 8", table.stdout)
        self.assertIn("above --max-reviewers", self.run_script("plan", *self.args, "--max-reviewers", "3", ok=False).stderr)
        self.assertFalse((self.root / ".codebase-review").exists())
        plan = self.run_script("plan", *self.args, "--max-reviewers", "4")
        self.assertEqual(plan["assignment_scenarios"], result["assignment_scenarios"])
        self.assertEqual([i["reviews"] for i in plan["items"]], [1, 3])
        self.assertNotEqual(plan["items"][0]["run"], plan["items"][1]["run"])

    def test_invalid_mix_cannot_leave_half_a_plan(self):
        for row in ({"depth": "deep"}, {"depth": "full", "paths": "absent"}, {"depth": "quick", "typo": 2}):
            self.write("mix.json", json.dumps([{"depth": "overview"}, row]))
            self.assertEqual(self.run_script("plan", *self.args, ok=False).returncode, 2)
            self.assertFalse((self.root / ".codebase-review").exists())

    def test_scanner_plan_and_preview_use_one_filter(self):
        args = ("--exclude", "docs/*.md", "--include-patch", "vendor/fix.patch")
        preview = self.run_script("preview", *args)
        plan = self.load_plan(self.run_script("plan", "--scope", "all", "--depth", "quick", *args))
        p = subprocess.run([sys.executable, str(SCRIPT.with_name("review.py")), "scan", "--only", "docs,shape",
                            "--no-network", *args], cwd=self.root, capture_output=True, text=True, check=True)
        scan = json.loads(p.stdout)
        self.assertEqual(preview["selection"], scan["selection"])
        self.assertEqual(preview["selection"], plan["selection"])
        self.assertEqual(scan["selection"]["eligible_files"], 3)
        self.assertEqual(scan["selection"]["data_files"], 1)
        self.assertEqual(scan["selection"]["vendor_patches"], ["vendor/fix.patch"])
        self.assertIn("docs/*.md", (Path(scan["out"]) / "summary.md").read_text())
        self.assertEqual({f["path"] for s in plan["sections"] for f in s["files"]},
                         {"src/save.py", "src/watch.py", "vendor/fix.patch"})
        self.assertEqual(self.run_script("preview", "--include-patch", "vendor/library.py", ok=False).returncode, 2)

    def test_empty_samples_and_missing_notes_are_both_visible(self):
        plan = self.load_plan(self.run_script("plan", "--scope", "all", "--depth", "overview",
                                              "--focus", "design,duplication,correctness"))
        for r in plan["reviews"]:
            self.assertIn("sampled", Path(r["brief"]).read_text())
            self.findings(plan, r["id"], [], sampled=["src/watch.py — retry path"], limits="No device")
        self.findings(plan, "duplication", [])
        self.assertEqual(self.run_script("collect")["missing_sampling_notes"], ["duplication"])
        self.run_script("report")
        report = (self.root / plan["report"]).read_text()
        self.assertIn("retry path", report)
        self.assertIn("Sample unreported", report)
        record = self.run_script("record")
        self.assertEqual(record["files_recorded"], 0)
        data = json.loads((self.root / record["record"]).read_text())
        self.assertEqual(data["samples"]["design"]["findings"], 0)
        self.assertEqual(data["samples"]["design"]["limits"], "No device")

    def test_merge_is_deliberate_across_runs_and_preserves_every_verdict(self):
        ids = []
        for n, result in enumerate(self.run_script("plan", *self.args)["items"]):
            plan = self.load_plan(result)
            rid = plan["id"]
            ids += ["--id", rid]
            for r in plan["reviews"]:
                f = {"title": "Issue " + r["id"], "quote": "x = 0", "file": "src/save.py", "line": 1,
                     "fix": "Preserve the accepted version", "cause": "Storage loses pending writes"}
                self.findings(plan, r["id"], [] if r["id"].endswith("second") else [f],
                              files={i["path"]: "read" for i in r["files"]}, sampled=["src/save.py"], limits="No GPU")
            batch, = self.run_script("collect", "--id", rid)["verify_batches"]
            self.assertEqual(batch["findings"], 1+n)
            verdicts = [{"finding": "overview-faults#1", "verdict": "confirmed", "reason": "checked",
                         "severity": "medium" if not n else "high", "method": "trace" if not n else "probe"}]
            if n:
                verdicts.append({"finding": "s0001-faults#1", "verdict": "duplicate",
                                 "duplicate_of": "overview-faults#1", "reason": "same trigger"})
            Path(batch["verdicts_file"]).write_text(json.dumps({"verdicts": verdicts}))
            self.run_script("collect", "--id", rid)
            self.run_script("report", "--id", rid)
            self.run_script("record", "--id", rid)
            self.assertIn("Isolated probe" if n else "Source trace", (self.root / plan["report"]).read_text())
        raw = self.run_script("summary", *ids)
        self.assertEqual((raw["confirmed"], raw["merged"], raw["recorded_files"]), (2, 1, 1))
        self.assertTrue(any(x["match"] == "cause" for x in raw["possible_duplicates"]))
        a, b = [v["id"] for v in raw["issues"]]
        self.write("merges.json", json.dumps({b: a}))
        merged = self.run_script("summary", *ids, "--merges", "merges.json")
        self.assertEqual((merged["confirmed"], merged["merged"]), (1, 2))
        self.assertTrue(merged["issues"][0]["severity_conflict"])
        self.assertEqual(len(merged["issues"][0]["sources"]), 3)
        self.assertEqual(merged["evidence"], {"Isolated probe": 1})
        chat = self.run_script("summary", *ids, "--merges", "merges.json", "--markdown", ok=False)
        self.assertEqual(chat.returncode, 0)
        self.assertIn("1 confirmed", chat.stdout)
        self.assertIn("Preserve the accepted version", chat.stdout)
        for bad in ({a: b, b: a}, {b: "missing"}):
            self.write("merges.json", json.dumps(bad))
            self.assertEqual(self.run_script("summary", *ids, "--merges", "merges.json", ok=False).returncode, 2)

    def test_unknown_methods_requeue_and_old_verdicts_stay_unlabelled(self):
        plan = self.load_plan(self.run_script("plan", "--scope", "all", "--depth", "overview", "--focus", "correctness"))
        self.findings(plan, "overview-faults", [{"file": "src/save.py", "line": 1, "quote": "x = 0",
                                                 "method": "end-to-end"}])
        batch, = self.run_script("collect")["verify_batches"]
        item = {"finding": "overview-faults#1", "verdict": "confirmed", "severity": "high", "reason": "read"}
        path = Path(batch["verdicts_file"])
        path.write_text(json.dumps([dict(item, method="guess")]))
        self.assertTrue(self.run_script("collect")["bad_verdicts"])
        path.write_text(json.dumps([item]))
        self.assertEqual(self.run_script("collect")["missing_evidence_methods"], ["overview-faults#1"])
        self.assertEqual(self.run_script("summary")["evidence"], {"Method unreported": 1})

    def test_suggestions_use_related_files_and_respect_independent_issues(self):
        from review.repo import Fail
        from review.rollup import reconcile
        one = {"file": "a", "line": 2, "related": [{"file": "b", "line": 8}], "quote_check": "ok",
               "verdict": {"verdict": "confirmed", "severity": "medium", "method": "end-to-end"}}
        two = dict(one, file="b", line=10, related=[], verdict={"verdict": "plausible", "severity": "low"})
        items = {"r/x": one, "s/y": two}
        summary = reconcile(items, {})
        self.assertEqual(len(summary["possible_duplicates"]), 1)
        self.assertEqual(summary["evidence"], {"End-to-end reproduction": 1})
        self.assertEqual((summary["confirmed"], summary["plausible"]), (1, 1))
        with self.assertRaises(Fail):
            reconcile(items, {"s/y": "r/x"})

    def test_different_callers_can_share_an_implementation_without_being_merged(self):
        from review.rollup import reconcile
        verdict = {"verdict": "confirmed", "severity": "medium", "method": "trace"}
        result = reconcile({
            "r/one": {"file": "profiles.rs", "line": 8, "quote_check": "ok",
                      "verdict": dict(verdict, reason="Transfer calls Storage::read while writing.")},
            "s/two": {"file": "startup.rs", "line": 132, "quote_check": "ok",
                      "verdict": verdict, "evidence": "Storage::read returns stale bytes."},
        }, {})
        self.assertEqual(result["possible_duplicates"], [
            {"match": "symbol", "value": "Storage::read", "ids": ["r/one", "s/two"]}])
        self.assertEqual(result["confirmed"], 2)

    def test_cannot_compare_unrelated_commits(self):
        first = self.run_script("plan", "--scope", "all", "--depth", "overview")
        self.write("src/save.py", lines(40))
        self.commit()
        second = self.run_script("plan", "--scope", "all", "--depth", "overview")
        self.assertIn("one commit", self.run_script("summary", "--id", first["run"], "--id", second["run"],
                                                   ok=False).stderr)

    def test_limits_list_is_normalised_to_string(self):
        plan = self.load_plan(self.run_script("plan", "--scope", "all", "--depth", "overview", "--focus", "design"))
        review = plan["reviews"][0]
        Path(review["findings_file"]).write_text(json.dumps({
            "sampled": ["src/save.py — write path"],
            "limits": ["Offline only.", "No GPU run."],
            "findings": [],
        }))
        collected = self.run_script("collect", "--id", plan["id"])
        self.assertEqual(collected["reviews_invalid"], [])
        self.assertEqual(collected["missing_sampling_notes"], [])

    def test_null_method_is_allowed_on_duplicate_and_flagged_on_standing(self):
        plan = self.load_plan(self.run_script("plan", "--scope", "all", "--depth", "overview", "--focus", "design"))
        review = plan["reviews"][0]
        src = (self.root / "src/save.py").read_text().splitlines()
        self.findings(plan, review["id"], [
            {"file": "src/save.py", "line": 1, "quote": src[0], "title": "First",
             "scenario": "S1", "fix": "F1", "evidence": "E1"},
            {"file": "src/save.py", "line": 2, "quote": src[1], "title": "Second",
             "scenario": "S2", "fix": "F2", "evidence": "E2"},
        ], sampled=["src/save.py"], limits="Static")
        collected = self.run_script("collect", "--id", plan["id"])
        batch = collected["verify_batches"][0]
        Path(batch["verdicts_file"]).write_text(json.dumps({"verdicts": [
            {"finding": f"{review['id']}#1", "verdict": "confirmed", "severity": "medium",
             "method": None, "reason": "Traced"},
            {"finding": f"{review['id']}#2", "verdict": "duplicate", "severity": None,
             "method": None, "reason": "Same issue", "duplicate_of": f"{review['id']}#1"},
        ]}))
        after = self.run_script("collect", "--id", plan["id"])
        self.assertEqual(after["bad_verdicts"], [])
        self.assertEqual(after["outcomes"], {"confirmed": 1, "duplicate": 1})
        self.assertEqual(after["missing_evidence_methods"], [f"{review['id']}#1"])
