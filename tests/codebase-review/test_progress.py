"""Partial runs stay readable and resumable while agents work."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

from test_review_state import Repo, lines, review_state


class Checkpoint(Repo):
    def setUp(self):
        super().setUp()
        self.write("src/save.py", lines(10))
        self.commit()
        self.plan = self.load_plan(self.run_script("plan", "--scope", "all", "--depth", "full", "--focus", "correctness"))
        self.work = Path(self.plan["work_dir"])
        self.args = ("progress", "--id", self.plan["id"])
        self.readers = [r for r in self.plan["reviews"] if r["section"] != "across"]
        self.issue = {"file": "src/save.py", "line": 1, "quote": "x = 0", "title": "Lost progress",
                      "scenario": "A later save won.", "fix": "Serialize writes."}

    def test_interruption_during_review_and_verification(self):
        start = self.run_script(*self.args)
        self.assertEqual((start["reviews"], start["missing"]), (3, 3))
        one, two = self.readers
        self.findings(self.plan, one["id"], [self.issue], files={"src/save.py": "read"})
        Path(two["findings_file"]).write_text('{"findings": [')
        partial = self.run_script(*self.args)
        self.assertEqual((partial["reviews_complete"], partial["issues"]), (1, 1))
        self.assertEqual(partial["outcomes"], {"awaiting verification": 1})
        self.assertIn("issues.sqlite", (self.work / "findings.md").read_text())
        self.assertNotIn("Lost progress", Path(partial["report"]).read_text())
        self.assertFalse(list((self.work / "briefs").glob("verify-*")))
        self.assertFalse(Path(self.plan["report"]).exists())

        self.findings(self.plan, two["id"], [], files={"src/save.py": "read"})
        self.findings(self.plan, "overview-faults", [], sampled=["src/save.py"], limits="No network")
        batch, = self.run_script("collect")["verify_batches"]
        before = Path(batch["brief"]).stat().st_mtime_ns
        self.assertEqual(self.run_script(*self.args)["phase"], "verifying")
        self.assertEqual(Path(batch["brief"]).stat().st_mtime_ns, before)
        self.verdict(batch)
        status = self.run_script(*self.args, "--watch", "1")
        self.assertEqual(status["phase"], "ready for synthesis")
        self.assertEqual(status["outcomes"], {"confirmed": 1})
        self.assertIn("Lost progress", Path(status["report"]).read_text())
        ledger = self.work / "findings.md"
        item = self.run_script("issues", "--id", self.plan["id"], "show", "--issue", one["id"] + "#1")
        self.assertEqual(item["evidence"]["fix"], "Serialize writes.")
        self.assertEqual(item["evidence"]["verdict"]["reason"], "Read both writers")
        self.assertNotIn("Serialize writes", ledger.read_text())
        modified = ledger.stat().st_mtime_ns
        self.run_script(*self.args)
        self.assertEqual(ledger.stat().st_mtime_ns, modified)
        self.assertEqual(self.run_script("collect")["verify_batches"], [])
        self.assertNotIn("findings", json.loads(Path(status["resume"]).read_text()))

    def test_dashboard_stays_bounded_at_scale(self):
        status = self.run_script(*self.args)
        status.update(workers={"active": {}, "limit": 4}, estimated_finish_utc=["2030-01-01 10:00"],
                      outcomes={"confirmed": 10000}, followup={"open": 10000})
        findings = [dict(self.issue, id=f"sample#{n}", review="sample",
                         file=f"crates/pkg-{n % 12}/src/file.rs", focus_area="correctness" if n % 2 == 0 else "performance",
                         title="Testing\n## [link](url)" + "X" * 500, quote_check="ok",
                         verdict=dict(verdict="confirmed", severity="high", method="trace"))
                    for n in range(10000)]
        page = review_state.progress.dashboard(status, findings, datetime.now(timezone.utc))
        self.assertLessEqual(len(page.splitlines()), 48)
        self.assertLess(len(page.encode()), 4000)
        self.assertEqual(page.count("- **High**"), 5)
        self.assertIn("10,000 candidates", page)
        self.assertIn("## Hotspots", page)
        self.assertNotIn("[link](url)", page)
        self.assertIn("findings/sample.json", page)
        # Highlights spread across distinct crates instead of repeating one area.
        self.assertGreaterEqual(len({line.split("`crates/")[1].split("/")[0] for line in page.splitlines()
                                     if line.startswith("- **High**")}), 5)
        queue_guide = review_state.progress.guide(status, findings)
        self.assertLess(len(queue_guide.encode()), 4800)
        self.assertIn("## By area", queue_guide)
        self.assertIn("## By focus", queue_guide)
        self.assertIn("## Top findings", queue_guide)
        self.assertEqual(queue_guide.count("- **High**"), 10)
        self.assertNotIn("[link](url)", queue_guide)

    def test_estimates_use_elapsed_time_and_pause_cleanly(self):
        now = datetime(2030, 1, 1, tzinfo=timezone.utc)
        plan = dict(created=(now - timedelta(minutes=30)).isoformat(), estimate={"verification_scenarios": [4, 8]})
        status = dict(reviews=10, reviews_complete=4, verification_batches=2, outcomes={}, missing=6, phase="reading")
        pace = review_state.progress.pace
        rates = pace(plan, status, now)
        self.assertEqual((rates["reviews_per_hour"], rates["batches_per_hour"]), (8, 4))
        self.assertEqual(rates["estimated_finish_utc"], ["2030-01-01 00:40", "2030-01-01 01:00"])
        self.assertFalse(pace(plan, dict(status, phase="paused"), now)["estimated_finish_utc"])
        self.assertFalse(pace(plan, status, now - timedelta(minutes=28))["estimated_finish_utc"])

    def test_forecast_learns_from_section_readings(self):
        project = review_state.progress.projection
        complete = [{"section": "across"}] + [{"section": str(n)} for n in range(10)]
        plan = {"reviews": complete + [{"section": "next"}] * 10}
        checked = {"section": "across", "quote_check": "ok", "verdict": {"verdict": "confirmed"}}
        findings = [checked] * 100 + [dict(checked, section=str(n), verdict=None) for n in range(10)] * 11
        self.assertIsNone(project(plan, complete[:-1], findings, 20))
        # 21 initial, 20 whole-area batches, 30 pending and 30 expected.
        self.assertEqual(project(plan, complete, findings, 20), 101)
        now = datetime(2030, 1, 1, tzinfo=timezone.utc)
        status = dict(reviews=21, reviews_complete=11, verification_batches=20, missing=10,
                      projected_assignments=101, outcomes={"awaiting verification": 110}, phase="reading")
        plan.update(created=(now - timedelta(minutes=31)).isoformat(), estimate={"verification_scenarios": [10, 20]})
        self.assertEqual(review_state.progress.pace(plan, status, now)["estimated_finish_utc"], ["2030-01-01 01:10"])

    def test_slots_are_shared_and_pausing_drains(self):
        cmd = ("workers", "--id", self.plan["id"])
        self.run_script(*cmd, "--limit", "1")
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda r: self.run_script(*cmd, "--start", r["id"], ok=False), self.readers))
        self.assertEqual(sorted(r.returncode for r in results), [0, 2])
        active, = self.run_script(*cmd)["active"]
        self.assertNotEqual(self.run_script(*cmd, "--start", active, ok=False).returncode, 0)
        self.run_script(*cmd, "--limit", "0")
        self.assertEqual(self.run_script(*self.args)["phase"], "draining")
        self.run_script(*cmd, "--finish", active)
        self.assertEqual(self.run_script(*self.args)["phase"], "paused")
        self.assertEqual(self.run_script(*cmd, "--limit", "2")["available"], 2)
        self.findings(self.plan, active, [self.issue], files={"src/save.py": "read"})
        self.assertNotEqual(self.run_script(*cmd, "--start", active, ok=False).returncode, 0)
        batch, = self.run_script("collect")["verify_batches"]
        self.run_script(*cmd, "--start", batch["id"])
        self.assertEqual(self.run_script(*self.args)["phase"], "verifying")
        self.assertIn("0 reading, 1 verifying", (self.work / "progress.md").read_text())
        self.assertIn("active verifiers", self.run_script("collect", ok=False).stderr)
        self.run_script(*cmd, "--finish", batch["id"])
        self.assertEqual(self.run_script("collect")["verify_batches"], [batch])

    def test_watch_detects_changes_to_existing_files(self):
        response = Path(self.readers[0]["findings_file"])
        response.write_text("{}")
        before = review_state.response_stamp(self.work)
        response.write_text('{"findings": []}')
        self.assertNotEqual(review_state.response_stamp(self.work), before)
        before = review_state.response_stamp(self.work)
        (self.work / "verification-inputs.json").write_text("{}")
        self.assertNotEqual(review_state.response_stamp(self.work), before)

    def verdict(self, batch):
        verdict = {"finding": self.readers[0]["id"] + "#1", "verdict": "confirmed",
                   "severity": "high", "method": "trace", "reason": "Read both writers"}
        Path(batch["verdicts_file"]).write_text(json.dumps({"verdicts": [verdict]}))

    def test_changed_candidate_cannot_inherit_an_earlier_verdict(self):
        rid = self.readers[0]["id"]
        self.findings(self.plan, rid, [self.issue], files={"src/save.py": "read"})
        batch, = self.run_script("collect")["verify_batches"]
        self.verdict(batch)
        self.findings(self.plan, rid, [dict(self.issue, title="Another issue")], files={"src/save.py": "read"})
        self.assertEqual(self.run_script(*self.args)["outcomes"], {"awaiting verification": 1})
        retry, = self.run_script("collect")["verify_batches"]
        self.assertNotEqual(batch["id"], retry["id"])
        self.verdict(retry)
        self.assertEqual(self.run_script(*self.args)["outcomes"], {"confirmed": 1})

    def test_missing_evidence_and_moved_checkout_stay_visible(self):
        self.findings(self.plan, "overview-faults", [])
        self.findings(self.plan, self.readers[0]["id"], [], files={"src/save.py": "not read"})
        self.findings(self.plan, self.readers[1]["id"], ["broken"], files={"src/save.py": "read"})
        state = self.run_script(*self.args)
        self.assertEqual((state["reviews_complete"], state["issues"]), (0, 3))
        data = json.loads(Path(state["resume"]).read_text())
        self.assertEqual(data["missing_sampling_notes"], ["overview-faults"])
        self.assertEqual(data["unread"], {self.readers[0]["id"]: ["src/save.py"]})
        self.assertEqual(data["invalid_reviews"][0]["review"], self.readers[1]["id"])
        self.write("src/save.py", "x = 2")
        self.commit()
        self.assertEqual(self.run_script(*self.args)["phase"], "checkout changed")
