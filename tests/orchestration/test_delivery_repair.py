"""Regressions from the Thrum delivery investigation; no real agents or live project writes."""
import argparse
import json
import os
import shlex
import tempfile
from pathlib import Path
from unittest import mock
from support import Clean, Repo, agent_loop, work_package
from test_agent_loop import done, entry_for


class Context(Clean):
    def test_old_command_growth_does_not_grow_current_overview_and_history_remains_accessible(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            rows = [{"command": f"old-{n}", "started_s": 1, "seconds": 3, "exit": 1} for n in range(800)]
            rows += [{"command": "current", "started_s": 2, "seconds": 4, "exit": 0},
                     {"command": "current", "started_s": 100001, "seconds": 10, "exit": 124}]
            rows += [{"command": f"recent-{n}", "started_s": 100000+n, "seconds": 1, "exit": 0}
                     for n in range(30)]
            (folder / agent_loop.CHECK_RUNS_FILE).write_text(''.join(json.dumps(x)+'\n' for x in rows))
            full = agent_loop.check_health(folder, {})
            current = agent_loop.compact_check_health(full, 90000)
        self.assertEqual(len(current["commands"]), 10)
        self.assertIn("current", current["commands"])
        self.assertEqual(current["commands"]["current"]["usual_seconds"], 4)
        self.assertEqual(current["commands"]["current"]["at"], agent_loop.iso(100001))
        self.assertEqual(current["command_summary"]["historical_nonpassing"], 800)
        self.assertEqual(current["command_summary"]["omitted_recent"], 21)
        self.assertEqual(len(full["commands"]), 831)

    def test_latest_success_replaces_earlier_failure_and_undated_history_is_not_current(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            rows = [{"command": "same", "started_s": 90, "seconds": 1, "exit": 1},
                    {"command": "same", "started_s": 100, "seconds": 1, "exit": 0},
                    {"command": "undated", "seconds": 1, "exit": 1}]
            (folder / agent_loop.CHECK_RUNS_FILE).write_text(''.join(json.dumps(x)+'\n' for x in rows))
            current = agent_loop.compact_check_health(agent_loop.check_health(folder, {}), 50)
        self.assertEqual(current["commands"]["same"]["exit"], 0)
        self.assertNotIn("undated", current["commands"])
        self.assertEqual(current["command_summary"]["historical_or_undated"], 1)

    def test_dependency_precedes_old_access_block_and_block_reappears_once_dependency_finishes(self):
        m = dict(work_package("WP1", "blocked", ["open"]), depends_on=["CORE:WP1"],
                 blocked={"reason": "needs_access", "what": "need display"})
        core = work_package("WP1", "not_started", ["open"])
        proj = {"WATER": entry_for(done(m)), "CORE": entry_for(done(core, module="CORE"))}
        step = agent_loop.next_step("WATER", proj)
        self.assertEqual((step["status"], step["reason"]), ("waiting", "on_dependency"))
        self.assertEqual(step["blocked"]["reason"], "needs_access")
        core = work_package("WP1", "done", ["pass"])
        core["items"][0]["verdict"] = "pass"
        proj["CORE"] = entry_for(done(core, module="CORE"))
        step = agent_loop.next_step("WATER", proj)
        self.assertEqual((step["status"], step["reason"]), ("blocked", "needs_access"))

    def test_historical_limit_approval_is_visible_but_cannot_release_pending_work(self):
        e = entry_for(done(work_package("WP1", "not_started", ["open"])))
        e["record"]["design"]["by"] = "review_limit"
        step = agent_loop.next_step("WATER", {"WATER": e})
        self.assertEqual(step["status"], "design_not_approved")
        self.assertEqual(step["design_approval"]["by"], "review_limit")


class Recovery(Repo):
    def blocked(self, **more):
        m = work_package("WP1", "blocked", ["open"], inspect="frames")
        m.update(failed_reviews=agent_loop.FAILED_REVIEWS_TO_DIAGNOSE, failed_reviews_with_repeat=0,
                 diagnoses=1, blocked={"reason": "too_many_failed_reviews", "what": "repeat count"}, **more)
        self.write_done([m])
        self.commit_all()
        return m

    def retry(self, reason="Replace the shared state mechanism; existing scope and budget suffice"):
        return self.call(agent_loop.cmd_unblock, module="WATER", work_package="WP1", worktree=str(self.wt),
                         retry_reason=reason)

    def reject(self, reason="changed approach"):
        with self.assertRaises(SystemExit):
            agent_loop.cmd_unblock(argparse.Namespace(module="WATER", work_package="WP1", worktree=str(self.wt),
                                                     retry_reason=reason))

    def test_lead_can_retry_count_stop_without_forging_user_approval_or_changing_requirements(self):
        before = self.blocked()
        rec = self.read_record()
        out = self.retry()
        self.assertEqual(out["result"], "UNBLOCKED", out)
        self.assertIn("--message", out["next"]["argv"])
        self.assertIn("Replace the shared state mechanism", out["next"]["command"])
        m = self.read_done()["work_packages"][0]
        self.assertEqual(agent_loop.definitions(m), agent_loop.definitions(before))
        self.assertEqual((m["status"], m["failed_reviews"], m["diagnoses"]), ("in_progress", 0, 0))
        record = self.read_record()
        self.assertEqual(record.get("decisions"), rec.get("decisions"))
        entry = record["work_packages"]["WP1"]
        self.assertEqual(len(entry["lead_recoveries"]), 1)
        self.assertNotIn("done", entry)
        self.assertEqual(m["items"][0]["builder_result"], "open")

    def test_plain_unblock_and_builder_retry_do_not_bypass_review_stop(self):
        self.blocked()
        self.reject(None)
        with mock.patch.dict(os.environ, {"ORCHESTRATE_ROLE": "build"}):
            self.reject()

    def test_reserved_user_decision_and_planner_finding_cannot_be_retried_by_lead(self):
        self.blocked(findings=[{"name": "cannot prove the item", "item": "WP1.1", "planner": "proof is wrong"}])
        self.reject()
        self.blocked()
        path = self.wt / 'docs/plans/WATER/RECORD.json'
        self.git('pull', '-q', '--rebase', 'origin', 'main')
        rec = json.loads(path.read_text())
        rec['work_packages']['WP1']['diagnoses'] = [{"who": "human", "at": "9999", "why": "needs user choice"}]
        path.write_text(json.dumps(rec))
        self.commit_all()
        self.reject()

    def test_direct_package_review_cannot_accept_work_under_a_legacy_design_approval(self):
        commit = self.ready_for_review()
        path = self.wt / 'docs/plans/WATER/RECORD.json'
        rec = json.loads(path.read_text())
        rec['design']['by'] = 'review_limit'
        path.write_text(json.dumps(rec))
        self.commit_all()
        log = Path(os.environ["FAKE_LOG"])
        calls = len(log.read_text().splitlines()) if log.exists() else 0
        out = self.review(commit=commit)
        self.assertEqual(out['result'], 'DESIGN_NOT_APPROVED', out)
        self.assertIn('--work-package design', out['next']['command'])
        self.assertEqual(len(log.read_text().splitlines()) if log.exists() else 0, calls)
        self.assertNotEqual(self.read_done()['work_packages'][0]['status'], 'done')

    def test_design_changed_during_review_cannot_accept_work_and_keeps_uncounted_evidence(self):
        commit = self.ready_for_review()
        other = self.root / "concurrent-planner"
        self.sh("git", "clone", "-q", str(self.origin), str(other))
        (other / "docs/plans/WATER/DESIGN.md").write_text("# Revised design\nA changed interface.\n")
        self.git("add", "docs/plans/WATER/DESIGN.md", where=other)
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "revise design", where=other)
        os.environ["FAKE_DURING"] = shlex.join(["git", "-C", str(other), "push", "-q", "origin", "main"])
        os.environ["FAKE_REVIEW"] = "pass"
        out = self.review(commit=commit)
        self.assertEqual((out["result"], out["verdict"], out["counted"]), ("REVIEWED", "PASS", False), out)
        self.assertIn("--work-package design", out["next"]["command"])
        m = self.read_done()["work_packages"][0]
        e = self.read_record()["work_packages"]["WP1"]
        self.assertEqual(m["status"], "ready_for_review")
        self.assertNotIn("done", e)
        self.assertFalse(e.get("reviews"))
        self.assertEqual(len(e["uncounted_reviews"]), 1)
        self.assertTrue(self.evidence("WATER/WP1-review.md").is_file())

    def test_recovery_under_legacy_approval_first_routes_to_design_review(self):
        self.blocked()
        path = self.wt / 'docs/plans/WATER/RECORD.json'
        rec = json.loads(path.read_text())
        rec['design']['by'] = 'review_limit'
        path.write_text(json.dumps(rec))
        self.commit_all()
        out = agent_loop.reopen_next('WATER', 'WP1', str(self.wt), self.wt, agent_loop.profile(self.wt))
        self.assertIn('--work-package design', out['command'])
        self.assertNotIn('--retry-reason', out['command'])
        self.reject()

    def test_supervisor_and_reports_distinguish_lead_recovery_from_user_decision(self):
        self.blocked()
        prof = agent_loop.profile(self.wt)
        ref = agent_loop.base_ref(prof)
        proj = agent_loop.project(self.wt, prof, ref)
        step = agent_loop.next_step('WATER', proj)
        self.assertEqual(step['decides'], 'lead')
        look = {'steps': {'WATER': step}, 'loops': [], 'ahead': []}
        self.assertIsNone(agent_loop.build_end(look))
        for text in (agent_loop.report_text(self.wt, since=1)[1], agent_loop.status_page(self.wt, prof, ref)):
            self.assertIn('lead chooses', text)
            self.assertNotIn('You decide: accept it', text)
        path = self.wt / 'docs/plans/WATER/RECORD.json'
        rec = json.loads(path.read_text())
        rec['work_packages']['WP1']['diagnoses'] = [{'who': 'human', 'at': '9999', 'why': 'reserved choice'}]
        path.write_text(json.dumps(rec))
        self.commit_all()
        proj = agent_loop.project(self.wt, prof, ref)
        look['steps']['WATER'] = agent_loop.next_step('WATER', proj)
        self.assertEqual(agent_loop.build_end(look)[0], 'WAITING_FOR_USER')
        for text in (agent_loop.report_text(self.wt, since=1)[1], agent_loop.status_page(self.wt, prof, ref)):
            self.assertIn('You decide:', text)
