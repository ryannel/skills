"""Questions, consents, holds and script faults survive the process that recorded them."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import Repo, agent_loop, work_package


class LeadRecords(Repo):
    def cli(self, *args, code=0, tree=None):
        completed = subprocess.run([sys.executable, str(agent_loop.LOOP), *args,
                                    "--worktree", str(tree or self.wt)], capture_output=True, text=True,
                                   env=dict(os.environ, ORCHESTRATE_NO_SUPERVISOR="1",
                                            ORCHESTRATE_CODEX=agent_loop.CODEX, ORCHESTRATE_CLAUDE=agent_loop.CLAUDE,
                                            CODEX_HOME=str(self.home), CLAUDE_CONFIG_DIR=str(self.root / "claude-home")),
                                   timeout=60)
        self.assertEqual(completed.returncode, code, completed.stdout + completed.stderr)
        return json.loads(completed.stdout.splitlines()[-1])

    def report(self):
        return agent_loop.report_text(self.wt, since=1)[1]

    def flow(self):
        return self.cli("flow", "--since", "1")

    def test_questions_survive_fresh_processes_and_worktrees_and_can_be_closed_once(self):
        other = self.root / "other"
        self.git("worktree", "add", "--detach", str(other))
        args = ("human", "ask", "--id", "sdk", "--asked", "Approve the SDK layout?",
                "--option", "Keep current", "--option", "Change paths", "--recommendation", "Keep current",
                "--meanwhile", "Continue the water work")
        self.assertEqual(self.cli(*args, tree=other)["result"], "SAVED")
        self.assertEqual(self.cli(*args)["result"], "NOTHING")
        self.assertEqual(self.cli("human", "ask", "--id", "sdk", "--asked", "Approve new scope?", code=1)["result"],
                         "ERROR")
        question, = self.flow()["open_asks"]
        self.assertEqual(question["options"], ["Keep current", "Change paths"])
        self.assertEqual(question["recommendation"], "Keep current")
        self.assertEqual(question["meanwhile"], "Continue the water work")
        self.assertIn("Approve the SDK layout?", self.report().split("## Done")[0])
        answer = ("human", "answer", "--id", "sdk", "--said", " Keep current.\nUse the old paths. ")
        self.assertEqual(self.cli(*answer)["record"]["answer"]["words"], answer[-1])
        self.assertEqual(self.cli(*answer)["result"], "NOTHING")
        self.assertEqual(self.flow()["open_asks"], [])
        self.assertIn("Use the old paths.", self.report().split("## Decisions recorded")[1])

    def test_consent_matches_exact_scope_and_withdrawal_keeps_the_users_words(self):
        words = "Clear captures from Done work packages."
        self.cli("human", "consent", "--id", "done-captures", "--kind", "cleanup", "--scope", "done-captures",
                 "--said", words)
        consent, = agent_loop.active_consents(self.wt, "cleanup", "done-captures")
        self.assertEqual(consent["words"], words)
        self.assertEqual(agent_loop.active_consents(self.wt, "cleanup", "all-captures"), [])
        self.cli("human", "withdraw", "--id", "done-captures", "--said", "Keep the captures again.")
        self.assertEqual(agent_loop.active_consents(self.wt, "cleanup", "done-captures"), [])
        self.assertIn(words, self.report())
        self.assertIn("Keep the captures again.", self.report())

    def test_design_question_holds_builders_until_user_approval_and_labels_older_round_limit_records(self):
        record = self.wt / "docs/plans/WATER/RECORD.json"
        rec = json.loads(record.read_text())
        rec["design"]["by"] = "review_limit"
        record.write_text(json.dumps(rec))
        self.commit_all()
        self.cli("human", "ask", "--id", "water-design", "--module", "WATER", "--design-approval",
                 "--asked", "Would you approve the water design?")
        held, = self.cli("ready")["waiting"]
        self.assertEqual(held["reason"], "held_on_purpose")
        approval = held["design_approval"]
        self.assertEqual(approval["unreviewed_revision"], rec["design"]["hash"])
        flow = self.flow()
        self.assertEqual(flow["design_approvals"]["WATER"], approval)
        self.assertEqual(flow["builders"]["ready_waiting"], [])
        self.assertEqual(self.cli("run", "--module", "WATER", "--one-step")["reason"], "held_on_purpose")
        self.cli("human", "answer", "--id", "water-design", "--said", "Please wait.", code=1)
        self.assertEqual(len(self.flow()["open_asks"]), 1)
        self.assertIn("approved by the round limit", self.report())
        self.cli("human", "accept", "--module", "WATER", "--work-package", "design", "--text", "Yes, I approve.")
        self.assertEqual(self.flow()["open_asks"], [])
        self.assertEqual(self.cli("ready")["can_start"][0]["work_package"], "WP1")
        self.assertEqual(self.read_record()["decisions"][-1]["design_ask"], "water-design")
        args = ("human", "ask", "--id", "water-design", "--module", "WATER", "--design-approval",
                "--asked", "Would you approve the water design?")
        self.assertIn("new --id", self.cli(*args, code=1)["error"])
        self.git("pull", "--ff-only", "origin", "main")
        self.git("rm", "-r", "docs/plans/WATER")
        self.commit_all()
        self.assertEqual(self.flow()["open_asks"], [])

    def test_dismissal_clears_the_hold_without_approving_and_a_new_ask_holds_again(self):
        self.write_done([work_package("WP1", "not_started", ["open"])], design_ok=False)
        self.commit_all()
        args = ("--module", "WATER", "--design-approval", "--asked", "Would you approve this design?")
        self.cli("human", "ask", "--id", "water-v1", *args)
        self.assertEqual(self.cli("ready")["waiting"][0]["reason"], "held_on_purpose")
        dismiss = ("human", "dismiss", "--id", "water-v1", "--text", "The design is being redone.")
        self.assertEqual(self.cli(*dismiss)["record"]["dismissed"]["words"], dismiss[-1])
        self.assertEqual(self.cli(*dismiss)["result"], "NOTHING")
        self.assertEqual(self.flow()["open_asks"], [])
        self.assertEqual(self.cli("ready")["design_not_approved"][0]["module"], "WATER")
        self.assertIsNone(self.read_record()["design"])
        self.cli("human", "ask", "--id", "water-v2", *args)
        self.assertEqual(self.cli("ready")["waiting"][0]["reason"], "held_on_purpose")

    def test_a_question_can_be_dismissed_after_the_module_is_dropped(self):
        args = ("human", "ask", "--id", "water", "--module", "WATER", "--design-approval",
                "--asked", "Would you approve the water design?")
        self.cli(*args)
        self.git("rm", "-r", "docs/plans/WATER")
        self.commit_all()
        self.cli("human", "dismiss", "--id", "water", "--text", "The module was dropped.")
        self.assertEqual(self.flow()["open_asks"], [])

    def test_a_design_question_can_hold_a_module_before_it_is_planned(self):
        args = ("human", "ask", "--id", "future-design", "--module", "future", "--design-approval",
                "--asked", "Would you approve the future module's design?")
        self.cli(*args)
        self.write_done([work_package("WP1", "not_started", ["open"])], module="FUTURE")
        self.commit_all()
        held, = self.cli("ready")["waiting"]
        self.assertEqual((held["module"], held["reason"]), ("FUTURE", "held_on_purpose"))
        self.assertEqual(self.cli(*args)["result"], "NOTHING")

    def test_a_work_package_hold_excludes_deliberate_waits_and_is_reversible(self):
        self.cli("human", "hold", "--id", "quiet", "--module", "WATER", "--work-package", "WP1",
                 "--text", "Wait for a quiet machine.")
        since = {"ready_waiting": time.time() - 1800}
        look = agent_loop.watch_look(self.wt, agent_loop.profile(self.wt), since, False)
        self.assertNotIn("ready_waiting WATER WP1", agent_loop.watch_signs(look))
        self.assertEqual(look["waiting"], [])
        with mock.patch.object(agent_loop, "start_run") as start:
            agent_loop.fill_builders(self.wt, {**agent_loop.profile(self.wt), "builders_set": True}, look, {})
        start.assert_not_called()
        self.assertIn("Wait for a quiet machine.", self.report())
        self.cli("human", "unhold", "--id", "quiet", "--text", "Timing window opened.")
        self.assertEqual(self.cli("ready")["can_start"][0]["work_package"], "WP1")

    def test_a_module_hold_leaves_a_review_and_user_block_visible(self):
        self.ready_for_review()
        self.cli("human", "hold", "--id", "quiet", "--module", "WATER", "--text", "Hold new builds.")
        self.assertEqual(self.cli("ready")["ready_for_review"][0]["work_package"], "WP1")
        self.assertEqual(self.cli("run", "--module", "WATER", "--one-step")["result"], "NEEDS_REVIEW")
        m = work_package("WP1", "blocked", ["open"])
        m["blocked"] = {"reason": "needs_access", "what": "The user must give the device access"}
        self.write_done([m])
        self.commit_all()
        self.assertEqual(self.cli("ready")["blocked"][0]["reason"], "needs_access")
        look = agent_loop.watch_look(self.wt, agent_loop.profile(self.wt), {}, False)
        self.assertEqual(agent_loop.build_end(look)[0], "WAITING_FOR_USER")

    def test_decisions_require_a_module_and_work_package(self):
        parser = agent_loop.build_parser()
        for action in ("accept", "rereview", "reopen", "scope", "release", "feedback"):
            for partial in (("--module", "WATER"), ("--work-package", "WP1")):
                with self.subTest(action=action, partial=partial):
                    args = ("human", action, *partial, "--text", "Please proceed.")
                    line = self.cli(*args, code=2)
                    self.assertEqual(line["result"], "ERROR")
                    self.assertIn("needs --module and --work-package", line["error"])
                    parsed = parser.parse_args([*args, "--worktree", str(self.wt)])
                    with self.assertRaisesRegex(SystemExit, "needs --module and --work-package"):
                        agent_loop.cmd_human(parsed)
        self.assertEqual(self.read_record().get("decisions", []), [])

    def test_a_blocked_in_design_split_is_the_leads_with_the_reserved_decisions_in_hand(self):
        m = work_package("WP1", "blocked", ["open"])
        m["blocked"] = {"reason": "too_many_failed_reviews", "what": "The last chart cases need a separate proof"}
        self.write_done([m, work_package("WP2", "not_started", ["open"])])
        self.commit_all()
        args = ("next", "--module", "WATER", "--work-package", "WP1")
        self.assertEqual(self.cli(*args)["next"]["decides"], "human")
        line = self.cli(*args, "--within-design", "split")
        self.assertEqual(line["next"]["decides"], "lead")
        self.assertNotIn("ask", line["next"])
        self.assertIn("Keep the approved design, user requirements and quality bar.", line["next"]["command"])
        settings = self.wt / "ORCHESTRATE.md"
        settings.write_text(settings.read_text() + "\n- **Human decides:** WP1.1; spending\n")
        self.commit_all()
        reserved = self.cli(*args, "--within-design", "split")["next"]
        self.assertEqual(reserved["decides"], "lead")  # the lead reads the reserved line and decides
        self.assertIn('Human decides line reads "WP1.1; spending"', reserved["why"])
        self.assertIn("human ask", reserved["alternative"])
        self.assertIn("The user keeps these decisions for themselves: WP1.1; spending.", reserved["command"])
        (self.wt / "docs/plans/WATER/DESIGN.md").write_text("# Changed design")
        self.commit_all()
        self.assertIn("approved design", self.cli(*args, "--within-design", "split", code=1)["error"])

    def test_defect_appends_what_happened_and_report_lists_the_ledger(self):
        args = ("defect", "A run used the wrong worktree.")
        first = self.cli(*args)
        self.assertEqual(first["result"], "DEFECT_RECORDED")
        self.cli("defect", "Plan asked for a review of an approved design.")
        rows = [json.loads(line) for line in Path(first["ledger"]).read_text().splitlines()]
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["version"], agent_loop.VERSION)
        self.assertIn(args[-1], self.report())
        self.assertIn(rows[1]["text"], self.report())
