"""Tests for skills/codebase-review/scripts/review_state.py, each against a throwaway git repository."""

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "skills" / "codebase-review" / "scripts" / "review_state.py"
spec = importlib.util.spec_from_file_location("review_state", SCRIPT)
review_state = importlib.util.module_from_spec(spec)
spec.loader.exec_module(review_state)


def lines(n, word="x"):
    return "".join(f"{word} = {i}\n" for i in range(n))


def code(n, name):
    """n lines of code unlike any other file's, so they are never taken for a copy."""
    return "".join(f"value_{name}_{i} = compute_{name}_{i}(argument_{i})\n" for i in range(n))


SHARED = "".join(f"total_amount = apply_discount(order_{i}, customer_rate)\n" for i in range(10))


class Repo(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "t")
        self.git("config", "user.email", "t@example.invalid")
        self.git("config", "commit.gpgsign", "false")

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True, text=True).stdout

    def write(self, path, text):
        p = self.root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def commit(self, msg="change"):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", msg)

    def run_script(self, *args, ok=True):
        p = subprocess.run([sys.executable, str(SCRIPT), *args], cwd=self.root, capture_output=True, text=True)
        if ok:
            self.assertEqual(p.returncode, 0, p.stderr)
            return json.loads(p.stdout)
        return p

    def review(self, plan, review_id):
        return next(r for r in plan["reviews"] if r["id"] == review_id)

    def findings(self, plan, review_id, items, **extra):
        r = self.review(plan, review_id)
        Path(self.root / r["findings_file"]).write_text(json.dumps({"findings": items, **extra}))

    def all_done(self, plan, skip=()):
        for r in plan["reviews"]:
            if r["id"] not in skip:
                self.findings(plan, r["id"], [])

    def load_plan(self, result):
        return json.loads((self.root / result["plan"]).read_text())

    def report(self, plan):
        (self.root / plan["report"]).parent.mkdir(parents=True, exist_ok=True)
        (self.root / plan["report"]).write_text("# Report\n")

    def full_run(self, *plan_args, skip=()):
        plan = self.load_plan(self.run_script("plan", *plan_args))
        self.all_done(plan, skip)
        self.run_script("collect")
        self.report(plan)
        self.run_script("record", "--commit")
        return plan


class Sections(unittest.TestCase):
    def test_a_directory_stays_together_where_it_fits(self):
        files = {"a/one.py": 30, "a/two.py": 30, "b/three.py": 50, "b/four.py": 40, "c.py": 10}
        sections = review_state.sectionize(files, 100)
        paths = [sorted(p for p, _, _ in s) for s in sections]
        self.assertIn(["a/one.py", "a/two.py"], paths)
        self.assertTrue(all(sum(e - s + 1 for _, s, e in sec) <= 100 for sec in sections))
        self.assertEqual(sorted(p for s in paths for p in s), sorted(files))

    def test_a_long_file_is_split_into_parts(self):
        sections = review_state.sectionize({"big.py": 450, "small.py": 5}, 100)
        parts = [i for s in sections for i in s if i[0] == "big.py"]
        self.assertEqual(len(parts), 5)
        self.assertEqual(parts[0][1], 1)
        self.assertEqual(parts[-1][2], 450)
        self.assertTrue(all(b[1] == a[2] + 1 for a, b in zip(parts, parts[1:])))
        self.assertTrue(all(e - s + 1 <= 100 for _, s, e in parts))

    def test_section_names(self):
        lengths = {"src/a.py": 1, "src/b.py": 1, "src/c.py": 1, "src/d.py": 1, "lib/x.py": 1, "big.py": 300}
        names = review_state.section_names(
            [[("src/a.py", 1, 1), ("src/b.py", 1, 1)], [("src/c.py", 1, 1), ("src/d.py", 1, 1)],
             [("lib/x.py", 1, 1)], [("big.py", 101, 200)]], lengths)
        self.assertEqual(names, ["src (part 1 of 2)", "src (part 2 of 2)", "lib/x.py", "big.py (lines 101-200)"])


class Kinds(unittest.TestCase):
    def test_files_are_sorted_into_kinds(self):
        cases = {
            "src/billing/invoice.py": "source", "web/app.tsx": "source", "Makefile": "source",
            "tests/test_invoice.py": "tests", "src/invoice_test.go": "tests", "web/app.spec.ts": "tests",
            "src/FooTest.java": "tests", "conftest.py": "tests",
            "README.md": "docs", "docs/guide.rst": "docs", "LICENSE": "docs", "tests/README.md": "docs",
            "config/app.yaml": "config", "pyproject.toml": "config", "Dockerfile": "config", ".gitignore": "config",
            ".env.example": "config", "package.json": "config",
            "data/rows.jsonl": "data", "tests/fixtures/order.py": "data", "notebook.ipynb": "data",
        }
        for path, kind in cases.items():
            self.assertEqual(review_state.classify(path), kind, path)

    def test_the_last_matching_override_wins(self):
        overrides = [("skills/", "docs"), ("skills/*.md", "source")]
        self.assertEqual(review_state.classify("skills/x/SKILL.md", overrides), "source")
        self.assertEqual(review_state.classify("skills/x/run.py", overrides), "docs")


class Ignoring(unittest.TestCase):
    def test_patterns(self):
        pats = review_state.DEFAULT_IGNORES + ["vendor/", "/build/", "docs/*.md", "*.gen.ts"]
        self.assertTrue(review_state.ignored("package-lock.json", pats))
        self.assertTrue(review_state.ignored("web/app.min.js", pats))
        self.assertTrue(review_state.ignored("a/vendor/lib.py", pats))
        self.assertTrue(review_state.ignored("build/out.js", pats))
        self.assertFalse(review_state.ignored("src/build/out.js", pats))
        self.assertTrue(review_state.ignored("docs/guide.md", pats))
        self.assertTrue(review_state.ignored("src/api.gen.ts", pats))
        self.assertTrue(review_state.ignored(".codebase-review/runs/x.json", pats))
        self.assertFalse(review_state.ignored("src/main.py", pats))


class Copies(unittest.TestCase):
    def test_the_list_has_one_entry_for_each_pair_of_files(self):
        def copy(a, b, start, n):
            where = {"start": start, "end": start + n}
            return {"a": {"path": a, **where}, "b": {"path": b, **where}, "matching_lines": n, "exact": True}
        text = review_state.render_copies([copy("a.py", "b.py", 1, 90), copy("a.py", "b.py", 200, 40),
                                           copy("c.py", "d.py", 5, 6)], "0" * 40)
        self.assertIn("1. `a.py` and `b.py`: 1-91 and 1-91 (90, exact); 200-240 and 200-240 (40, exact)", text)
        self.assertIn("2. `c.py` and `d.py`: 5-11 and 5-11 (6, exact)", text)

    def test_an_exact_copy_is_found(self):
        copies = review_state.find_copies({"a.py": code(5, "a") + SHARED + code(5, "b"),
                                           "b.py": code(3, "c") + SHARED})
        self.assertEqual(len(copies), 1)
        c = copies[0]
        self.assertEqual((c["a"]["path"], c["a"]["start"], c["a"]["end"]), ("a.py", 6, 15))
        self.assertEqual((c["b"]["path"], c["b"]["start"], c["b"]["end"]), ("b.py", 4, 13))
        self.assertTrue(c["exact"])

    def test_a_copy_with_a_changed_line_is_one_near_copy(self):
        long = "".join(f"invoice_total = add_tax(line_item_{i}, region_rate)\n" for i in range(20))
        changed = long.replace("line_item_10,", "line_item_10, rounding_mode,")
        copies = review_state.find_copies({"a.py": long, "b.py": changed})
        self.assertEqual(len(copies), 1)
        self.assertFalse(copies[0]["exact"])
        self.assertEqual((copies[0]["a"]["start"], copies[0]["a"]["end"]), (1, 20))

    def test_imports_and_short_lines_are_not_copies(self):
        imports = "".join(f"import module_number_{i}\n" for i in range(10)) + "}\n" * 10 + "x = 1\n" * 10
        self.assertEqual(review_state.find_copies({"a.py": imports, "b.py": imports}), [])

    def test_boilerplate_found_everywhere_is_not_a_copy(self):
        texts = {f"f{i}.py": code(3, f"n{i}") + SHARED for i in range(review_state.COPY_COMMON + 1)}
        self.assertEqual(review_state.find_copies(texts), [])


class FirstReview(Repo):
    def test_status_before_any_review(self):
        self.write("src/app.py", lines(50))
        self.write("package-lock.json", "{}\n")
        self.write("logo.png", "\x00\x01binary")
        self.commit()
        s = self.run_script("status")
        self.assertIsNone(s["last_review"])
        self.assertEqual(s["reviewable"]["files"], 1)
        self.assertEqual(s["reviewable"]["left_out"]["ignored"], 1)
        self.assertEqual(s["reviewable"]["left_out"]["binary"], 1)
        self.assertEqual(s["options"]["changed"]["reviews"], 0)
        self.assertEqual(s["options"]["outstanding"], s["options"]["all"])
        self.assertEqual(s["options"]["all"]["reviews"], 9)

    def test_docs_and_data_are_left_out_and_tests_get_correctness_only(self):
        self.write("src/app.py", lines(20))
        self.write("tests/test_app.py", lines(20))
        self.write("README.md", lines(20))
        self.write("data/rows.jsonl", "{}\n")
        self.commit()
        s = self.run_script("status")
        self.assertEqual(s["kinds"]["docs"]["focus_areas"], [])
        self.assertEqual(s["kinds"]["tests"]["focus_areas"], ["correctness"])
        self.assertEqual(s["options"]["all"]["files"], 2)
        plan = self.load_plan(self.run_script("plan", "--scope", "all"))
        reviewed = {r["focus_area"]: [f["path"] for f in r["files"]] for r in plan["reviews"]}
        self.assertEqual(reviewed["correctness"], ["src/app.py", "tests/test_app.py"])
        self.assertEqual(reviewed["security"], ["src/app.py"])

    def test_a_project_can_review_docs(self):
        self.write("README.md", lines(20))
        self.write(".codebase-review/focus-areas.md",
                   "# Ours\n\n## Accuracy\n\nApplies to: docs, source\n\nClaims the code doesn't bear out.\n")
        self.commit()
        s = self.run_script("status")
        self.assertEqual(s["focus_areas"], ["accuracy", "design", "duplication"])
        self.assertEqual(s["options"]["all"]["reviews"], 1)
        plan = self.load_plan(self.run_script("plan", "--scope", "all"))
        brief = (self.root / plan["reviews"][0]["brief"]).read_text()
        self.assertIn("Claims the code doesn't bear out.", brief)
        self.assertNotIn("Applies to", brief)

    def test_an_unknown_kind_is_a_clear_error(self):
        self.write("src/a.py", lines(5))
        self.write(".codebase-review/focus-areas.md", "## Accuracy\n\nApplies to: prose\n")
        self.commit()
        p = self.run_script("status", ok=False)
        self.assertIn("prose", p.stderr)

    def test_no_commits_is_a_clear_error(self):
        p = self.run_script("status", ok=False)
        self.assertEqual(p.returncode, 2)
        self.assertIn("no commits", p.stderr)

    def test_generated_files_are_left_out(self):
        self.write("src/app.py", lines(10))
        self.write("src/schema.py", lines(10))
        self.write(".gitattributes", "src/schema.py linguist-generated\n")
        self.commit()
        s = self.run_script("status")
        self.assertEqual(s["reviewable"]["left_out"]["generated_or_vendored"], 1)

    def test_plan_writes_sections_reviews_and_briefs(self):
        self.write("src/a.py", code(60, "a"))
        self.write("src/b.py", code(60, "b"))
        self.write("lib/c.py", code(30, "c"))
        self.commit()
        result = self.run_script("plan", "--scope", "all", "--focus", "security,correctness", "--max-lines", "100",
                                 "--note", "The tests need Postgres.")
        plan = self.load_plan(result)
        self.assertEqual(result["reviews"], 2 * result["sections"])
        self.assertTrue(all(s["lines"] <= 100 for s in plan["sections"]))
        brief = (self.root / plan["reviews"][0]["brief"]).read_text()
        self.assertIn(plan["reviews"][0]["findings_file"], brief)
        self.assertIn("The tests need Postgres.", brief)
        self.assertIn("data-and-contracts", brief)
        self.assertNotIn("$", brief)
        self.assertIn("work/", (self.root / ".codebase-review/.gitignore").read_text())
        self.assertEqual(self.git("status", "--porcelain", "--untracked-files=all"), "?? .codebase-review/.gitignore\n")

    def test_a_long_file_is_reviewed_in_parts(self):
        self.write("src/big.py", code(250, "big"))
        self.commit()
        plan = self.load_plan(self.run_script("plan", "--scope", "all", "--focus", "correctness",
                                              "--max-lines", "100"))
        self.assertEqual(len(plan["reviews"]), 3)
        brief = (self.root / plan["reviews"][1]["brief"]).read_text()
        self.assertIn("lines 85-168 of 250", brief)

    def test_unknown_focus_and_empty_paths_are_clear_errors(self):
        self.write("src/a.py", lines(5))
        self.commit()
        p = self.run_script("plan", "--scope", "all", "--focus", "style", ok=False)
        self.assertIn("the focus areas are", p.stderr)
        p = self.run_script("plan", "--scope", "all", "--paths", "nowhere", ok=False)
        self.assertIn("nowhere", p.stderr)


class Collecting(Repo):
    def setUp(self):
        super().setUp()
        self.write("src/a.py", code(40, "a"))
        self.write("src/b.py", code(40, "b"))
        self.commit()
        self.plan = self.load_plan(self.run_script("plan", "--scope", "all", "--focus", "security,correctness"))

    def finding(self, path, line, **extra):
        name = path[-4]
        quote = f"value_{name}_{line - 1} = compute_{name}_{line - 1}(argument_{line - 1})"
        return {"file": path, "line": line, "quote": quote, "title": f"{path}:{line}", **extra}

    def test_missing_and_invalid_reviews_are_listed(self):
        self.findings(self.plan, "s01-security", [self.finding("src/a.py", 3)])
        (self.root / self.review(self.plan, "s01-correctness")["findings_file"]).write_text("not json")
        c = self.run_script("collect")
        self.assertEqual(c["findings"], 1)
        self.assertEqual([i["review"] for i in c["reviews_invalid"]], ["s01-correctness"])
        self.assertEqual(c["reviews_done"], 1)

    def test_near_findings_share_a_group_and_verdicts_join(self):
        self.findings(self.plan, "s01-security", [self.finding("src/a.py", 10), self.finding("src/b.py", 10)])
        self.findings(self.plan, "s01-correctness", [self.finding("src/a.py", 12)])
        c = self.run_script("collect")
        self.assertEqual(c["groups"], 2)
        self.assertEqual(c["outcomes"], {"unverified": 3})
        batches = c["verify_batches"]
        shown = "".join((self.root / b["brief"]).read_text() for b in batches)
        self.assertIn("s01-security#1", shown)
        for b in batches:
            (self.root / b["verdicts_file"]).write_text(json.dumps({"verdicts": [
                {"finding": "s01-security#1", "verdict": "confirmed", "severity": "medium", "reason": "ran it"},
                {"finding": "s01-security#2", "verdict": "refuted", "reason": "guarded at a.py:3"},
                {"finding": "s01-correctness#1", "verdict": "duplicate", "duplicate_of": "s01-security#1",
                 "reason": "same line"},
                {"finding": "nope#1", "verdict": "confirmed", "reason": "x"}]}))
        c = self.run_script("collect")
        self.assertEqual(c["outcomes"], {"confirmed": 1, "refuted": 1, "duplicate": 1})
        self.assertEqual(c["verify_batches"], [])
        self.assertTrue(c["bad_verdicts"])
        self.assertEqual(c["standing_by_severity"], {"medium": 1})

    def test_a_verdict_needs_a_reason_and_a_standing_one_a_severity(self):
        self.findings(self.plan, "s01-security", [self.finding("src/a.py", 5), self.finding("src/a.py", 25)])
        batch = self.run_script("collect")["verify_batches"][0]
        (self.root / batch["verdicts_file"]).write_text(json.dumps({"verdicts": [
            {"finding": "s01-security#1", "verdict": "refuted"},
            {"finding": "s01-security#2", "verdict": "confirmed", "reason": "ran it"}]}))
        c = self.run_script("collect")
        self.assertEqual(c["outcomes"], {"unverified": 2})
        self.assertIn("reason", c["bad_verdicts"][0]["error"])
        self.assertIn("severity", c["bad_verdicts"][1]["error"])
        self.assertEqual(c["verify_batches"][0]["findings"], 2)

    def test_the_verifier_does_not_see_a_judgment_the_reviewer_adds(self):
        self.findings(self.plan, "s01-security", [self.finding("src/a.py", 5, severity="high", confidence="low")])
        brief = (self.root / self.run_script("collect")["verify_batches"][0]["brief"]).read_text()
        shown = json.loads(brief.split("```json\n", 1)[1].split("```", 1)[0])
        self.assertNotIn("severity", shown[0])
        self.assertNotIn("confidence", shown[0])
        self.assertIn("quote", shown[0])

    def test_a_finding_whose_quote_is_not_in_the_file_is_not_verified(self):
        bad = self.finding("src/a.py", 5)
        bad["quote"] = "this line is nowhere"
        self.findings(self.plan, "s01-security", [bad, {"file": "src/a.py", "line": 6, "title": "no quote"}])
        c = self.run_script("collect")
        self.assertEqual(c["quote_not_found"]["count"], 2)
        self.assertEqual(c["verify_batches"], [])

    def test_a_quote_found_away_from_its_line_moves_the_line(self):
        f = self.finding("src/a.py", 30)
        f["line"] = 2
        self.findings(self.plan, "s01-security", [f])
        self.run_script("collect")
        merged = json.loads((Path(self.plan["work_dir"]) / "findings.json").read_text())["findings"][0]
        self.assertEqual((merged["line"], merged["line_reported"]), (30, 2))

    def test_a_batch_holds_at_most_five_findings(self):
        self.findings(self.plan, "s01-correctness", [self.finding("src/b.py", 4 * i + 1) for i in range(8)])
        sizes = [b["findings"] for b in self.run_script("collect")["verify_batches"]]
        self.assertEqual(sizes, [5, 3])

    def test_a_finding_added_later_gets_a_new_batch(self):
        self.findings(self.plan, "s01-security", [self.finding("src/a.py", 1)])
        first = self.run_script("collect")["verify_batches"][0]
        (self.root / first["verdicts_file"]).write_text(json.dumps(
            {"verdicts": [{"finding": "s01-security#1", "verdict": "plausible", "severity": "low",
                           "reason": "a test would settle it"}]}))
        self.findings(self.plan, "s01-correctness", [self.finding("src/b.py", 30)])
        c = self.run_script("collect")
        self.assertEqual([b["id"] for b in c["verify_batches"]], ["verify-s01-2"])

    def test_the_report_skeleton(self):
        self.findings(self.plan, "s01-security", [self.finding("src/a.py", 5, title="Token leaks into the log",
                                                               scenario="A failed login logs the token.")])
        batch = self.run_script("collect")["verify_batches"][0]
        (self.root / batch["verdicts_file"]).write_text(json.dumps({"verdicts": [
            {"finding": "s01-security#1", "verdict": "confirmed", "severity": "high", "reason": "ran a login"}]}))
        self.run_script("report")
        text = (self.root / self.plan["report"]).read_text()
        self.assertIn("| high | 1 | 0 |", text)
        self.assertIn("### 1. Token leaks into the log", text)
        self.assertIn("Checked: ran a login", text)
        self.assertIn("Reviews finished: 1 of 2", text)
        self.assertIn(review_state.SUMMARY_MARK, text)
        self.assertIn("already exists", self.run_script("report", ok=False).stderr)
        r = self.run_script("record")
        self.assertTrue(any("summary" in w for w in r["warnings"]))


class AcrossTheCodebase(Repo):
    def setUp(self):
        super().setUp()
        self.write("src/billing.py", code(20, "bill") + SHARED)
        self.write("lib/orders.py", code(20, "ord") + SHARED)
        self.commit()

    def brief(self, plan, review="duplication"):
        return (self.root / self.review(plan, review)["brief"]).read_text()

    def test_one_reviewer_judges_the_design_and_one_the_duplication(self):
        result = self.run_script("plan", "--scope", "all")
        plan = self.load_plan(result)
        self.assertEqual([r["id"] for r in plan["reviews"] if r["section"] == "across"], ["design", "duplication"])
        self.assertEqual(result["copies_found"], 1)
        self.assertIn("src/billing.py", (Path(plan["work_dir"]) / "copies.md").read_text())
        brief = self.brief(plan)
        self.assertIn("copies.md", brief)
        self.assertNotIn("$", brief)
        self.assertNotIn("only part of the codebase", brief)
        design = self.brief(plan, "design")
        self.assertIn(self.review(plan, "design")["findings_file"], design)
        self.assertNotIn("$", design)
        self.assertNotIn("copies.md", design)

    def test_a_partial_review_names_the_files_to_start_from(self):
        plan = self.load_plan(self.run_script("plan", "--scope", "all", "--paths", "lib"))
        brief = self.brief(plan)
        self.assertIn("only part of the codebase", brief)
        self.assertIn("- `lib/orders.py`", brief)
        self.assertNotIn("- `src/billing.py`", brief)
        self.assertEqual(plan["copies"], 1)
        self.assertEqual(plan["kinds"]["source"]["files"], 1)

    def test_focus_decides_which_of_them_run(self):
        plan = self.load_plan(self.run_script("plan", "--scope", "all", "--focus", "security"))
        self.assertEqual({r["focus_area"] for r in plan["reviews"]}, {"security"})
        self.assertIsNone(plan["copies"])
        plan = self.load_plan(self.run_script("plan", "--scope", "all", "--focus", "duplication"))
        self.assertEqual([r["id"] for r in plan["reviews"]], ["duplication"])
        self.assertEqual(plan["sections"], [])
        plan = self.load_plan(self.run_script("plan", "--scope", "all", "--focus", "design"))
        self.assertEqual([r["id"] for r in plan["reviews"]], ["design"])
        self.assertIsNone(plan["copies"])

    def test_they_do_not_run_where_no_source_is_in_scope(self):
        self.write("tests/test_orders.py", lines(20))
        self.commit()
        plan = self.load_plan(self.run_script("plan", "--scope", "all", "--paths", "tests"))
        self.assertEqual([r["focus_area"] for r in plan["reviews"]], ["correctness"])
        self.assertEqual(plan["focus_areas"][-1], "maintainability")
        self.assertIsNone(self.run_script("plan", "--scope", "all", "--paths", "tests", "--focus",
                                          "duplication")["plan"])

    def test_a_project_focus_area_cannot_take_their_names(self):
        for name in ("Design", "Duplication"):
            self.write(".codebase-review/focus-areas.md", f"## {name}\n\nOurs.\n")
            self.assertIn("different name", self.run_script("status", ok=False).stderr)

    def test_design_comes_first_in_the_report_and_section_findings_last(self):
        plan = self.load_plan(self.run_script("plan", "--scope", "all", "--focus", "design,duplication,correctness"))
        self.all_done(plan)
        self.findings(plan, "design", [{
            "file": "src/billing.py", "line": 21, "quote": "total_amount = apply_discount(order_0, customer_rate)",
            "title": "Nothing owns discounts", "scenario": "A new rate means two edits.",
            "fix": "One pricing module."}])
        batch, = self.run_script("collect")["verify_batches"]
        self.assertIn("One pricing module.", (self.root / batch["brief"]).read_text())
        (self.root / batch["verdicts_file"]).write_text(json.dumps({"verdicts": [
            {"finding": "design#1", "verdict": "confirmed", "severity": "medium", "reason": "both callers read"}]}))
        self.run_script("report")
        text = (self.root / plan["report"]).read_text()
        order = [text.index(h) for h in ("## Design", "### 1. Nothing owns discounts", "Fix: One pricing module.",
                                         "## Repeated code", "## Findings in the sections", "## Coverage")]
        self.assertEqual(order, sorted(order))

    def test_findings_about_duplication_are_verified_and_reported_apart(self):
        plan = self.load_plan(self.run_script("plan", "--scope", "all", "--focus", "duplication"))
        self.findings(plan, "duplication", [{
            "file": "src/billing.py", "line": 21, "quote": "total_amount = apply_discount(order_0, customer_rate)",
            "related": [{"file": "lib/orders.py", "line": 21}], "title": "Discount applied in two places"}])
        batch, = self.run_script("collect")["verify_batches"]
        self.assertEqual(batch["id"], "verify-across-1")
        self.assertIn("lib/orders.py", (self.root / batch["brief"]).read_text())
        (self.root / batch["verdicts_file"]).write_text(json.dumps({"verdicts": [
            {"finding": "duplication#1", "verdict": "confirmed", "severity": "low", "reason": "both blocks read"}]}))
        self.run_script("report")
        text = (self.root / plan["report"]).read_text()
        self.assertIn("## Repeated code and overlapping solutions", text)
        self.assertNotIn("## Findings", text)
        self.assertNotIn("## Design", text)
        self.assertIn("Also at `lib/orders.py:21`", text)
        self.assertNotIn("Not reviewed", text)
        self.run_script("record")
        record = json.loads((self.root / f".codebase-review/runs/{plan['id']}.json").read_text())
        self.assertEqual(record["covered"], [])
        self.assertEqual(record["findings"]["standing_by_severity"], {"low": 1})


class Recording(Repo):
    def setUp(self):
        super().setUp()
        self.write("src/a.py", lines(40))
        self.write("src/b.py", lines(40))
        self.write("lib/c.py", lines(40))
        self.commit()

    def test_record_needs_the_report(self):
        plan = self.load_plan(self.run_script("plan", "--scope", "all"))
        self.all_done(plan)
        p = self.run_script("record", ok=False)
        self.assertIn("no report", p.stderr)

    def test_record_commits_only_its_own_files(self):
        plan = self.load_plan(self.run_script("plan", "--scope", "all"))
        self.all_done(plan)
        self.report(plan)
        self.write("src/a.py", lines(41))
        self.git("add", "src/a.py")
        r = self.run_script("record", "--commit")
        self.assertTrue(r["committed"])
        shown = self.git("show", "--name-only", "--format=", "HEAD").split()
        self.assertEqual(sorted(shown), sorted([f".codebase-review/runs/{plan['id']}.json", plan["report"],
                                                ".codebase-review/.gitignore"]))
        self.assertIn("src/a.py", self.git("diff", "--cached", "--name-only"))
        again = self.run_script("record", "--commit")
        self.assertIsNone(again["committed"])

    def test_after_a_full_review_nothing_is_outstanding(self):
        self.full_run("--scope", "all")
        s = self.run_script("status")
        self.assertEqual(s["options"]["outstanding"]["reviews"], 0)
        self.assertEqual(s["options"]["changed"]["reviews"], 0)
        self.assertEqual(s["last_review"]["commits_since"], 1)
        self.assertEqual(self.run_script("plan", "--scope", "changed")["plan"], None)

    def test_a_changed_file_comes_back_with_the_commit_of_its_last_review(self):
        first = self.full_run("--scope", "all")
        self.write("src/a.py", lines(45))
        self.commit()
        s = self.run_script("status")
        self.assertEqual(s["options"]["changed"]["files"], 1)
        self.assertEqual(s["options"]["changed"]["reviews"], 9)
        plan = self.load_plan(self.run_script("plan", "--scope", "changed"))
        self.assertEqual({f["since"] for r in plan["reviews"] for f in r["files"]}, {first["commit"]})
        brief = (self.root / plan["reviews"][0]["brief"]).read_text()
        self.assertIn("git diff", brief)
        self.assertIn(".codebase-review/runs/", brief)

    def test_a_reverted_change_needs_no_review(self):
        self.full_run("--scope", "all")
        original = (self.root / "src/a.py").read_text()
        self.write("src/a.py", lines(45))
        self.commit()
        self.write("src/a.py", original)
        self.commit()
        self.assertEqual(self.run_script("status")["options"]["changed"]["reviews"], 0)

    def test_a_review_that_did_not_finish_stays_outstanding(self):
        plan = self.load_plan(self.run_script("plan", "--scope", "all", "--focus", "security,correctness"))
        self.all_done(plan, skip={plan["reviews"][0]["id"]})
        self.report(plan)
        r = self.run_script("record", "--commit")
        self.assertEqual(r["reviews"]["not_done"], [plan["reviews"][0]["id"]])
        s = self.run_script("status")
        self.assertGreater(s["options"]["outstanding"]["reviews"], 0)
        self.assertEqual(s["options"]["changed"]["reviews"], 0)

    def test_a_file_marked_not_read_stays_outstanding(self):
        plan = self.load_plan(self.run_script("plan", "--scope", "all", "--focus", "security"))
        review = plan["reviews"][0]
        paths = [f["path"] for f in review["files"]]
        self.findings(plan, review["id"], [], files={paths[0]: "not read", **{p: "read" for p in paths[1:]}})
        self.report(plan)
        self.run_script("record", "--commit")
        record = json.loads((self.root / f".codebase-review/runs/{plan['id']}.json").read_text())
        recorded = {p for g in record["covered"] for p in g["files"]}
        self.assertEqual(recorded, set(paths[1:]))
        self.assertEqual(record["files_not_read"], {review["id"]: [paths[0]]})

    def test_a_long_file_counts_as_reviewed_only_when_every_part_is(self):
        self.write("src/big.py", lines(250))
        self.commit()
        plan = self.load_plan(self.run_script("plan", "--scope", "all", "--focus", "correctness", "--paths",
                                              "src/big.py", "--max-lines", "100"))
        self.all_done(plan, skip={plan["reviews"][1]["id"]})
        self.report(plan)
        self.run_script("record", "--commit")
        record = json.loads((self.root / f".codebase-review/runs/{plan['id']}.json").read_text())
        self.assertEqual(record["covered"], [])

    def test_a_focus_area_reviewed_alone_leaves_the_others_outstanding(self):
        self.full_run("--scope", "all", "--focus", "security")
        s = self.run_script("status")
        self.assertEqual(s["options"]["outstanding"]["reviews"],
                         s["options"]["all"]["reviews"] - s["options"]["all"]["sections"])

    def test_uncommitted_files_are_reviewed_but_not_recorded(self):
        self.write("lib/c.py", lines(41))
        plan = self.load_plan(self.run_script("plan", "--scope", "all", "--focus", "security"))
        self.assertEqual(plan["uncommitted"], ["lib/c.py"])
        self.all_done(plan)
        self.report(plan)
        self.run_script("record")
        record = json.loads((self.root / f".codebase-review/runs/{plan['id']}.json").read_text())
        recorded = {p for g in record["covered"] for p in g["files"]}
        self.assertEqual(recorded, {"src/a.py", "src/b.py"})

    def test_an_unfinished_run_shows_in_status(self):
        plan = self.load_plan(self.run_script("plan", "--scope", "all", "--focus", "security"))
        self.findings(plan, plan["reviews"][0]["id"], [])
        s = self.run_script("status")
        self.assertEqual(s["unfinished_runs"][0]["id"], plan["id"])
        self.assertEqual(s["unfinished_runs"][0]["reviews_with_findings_file"], 1)


if __name__ == "__main__":
    unittest.main()
