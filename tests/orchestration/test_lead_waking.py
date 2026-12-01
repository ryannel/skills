"""Checks that the lead is woken for judgement and not to pass commands along: `run` and `plan` carry on through the
routine steps and stop at anything else, and `watch` wakes the lead at its check-in or at a warning sign, once for
each sign."""

import argparse
import contextlib
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import (PARSER, Clean, Repo, agent_loop, check_next_commands, work_package, release)  # noqa: E402

WT = "/repo/wt"


def run_cmd(*args):
    return agent_loop.loop_cmd(*args)


def result(word, command=None, by="lead", **fields):
    """A step's result line, with `next` as the script writes it."""
    then = {k: fields.pop(k) for k in ("decides", "ask") if k in fields}
    line = {"result": word, **fields}
    line["next"] = agent_loop.fit_next(agent_loop.next_cmd(command, by, "the reason", **then))
    return line


def steps(origin="run"):
    return {"origin": origin, "worktree": WT, "owed": [], "changes": {},
            "last_run": ["run", "--module", "WATER", "--worktree", WT, "--one-step"]}


class RoutineSteps(Clean):
    """Which results carry on to another step, and which end the command so the lead can judge them."""

    def follows(self, line, state=None):
        words, why = agent_loop.routine_next(line, state if state is not None else steps())
        return words, why

    def test_ready_for_review_goes_on_to_its_review_and_a_work_package_done_on_its_checks_to_the_next(self):
        words, _ = self.follows(result("READY_FOR_REVIEW", run_cmd("review", "--module", "WATER", "--work-package", "WP1",
                                                                     "--commit", "abc", "--worktree", WT),
                                       module="WATER", work_package="WP1", review=True))
        self.assertEqual(words[:5], ["review", "--module", "WATER", "--work-package", "WP1"])
        words, _ = self.follows(result("READY_FOR_REVIEW", run_cmd("run", "--module", "WATER", "--worktree", WT),
                                       module="WATER", work_package="WP1", review=False))
        self.assertEqual(words[0], "run")

    def test_a_pass_goes_on_to_the_modules_next_work_package_and_stops_when_the_module_is_finished(self):
        words, _ = self.follows(result("REVIEWED", run_cmd("run", "--module", "WATER", "--worktree", WT),
                                       module="WATER", work_package="WP1", verdict="PASS"))
        self.assertEqual(words[0], "run")
        words, why = self.follows(result("REVIEWED", None, module="WATER", work_package="WP2", verdict="PASS"))
        self.assertIsNone(words)
        self.assertIn("the reason", why)
        # the next work package waits on another module: that is the lead's to arrange
        words, why = self.follows(result("REVIEWED", run_cmd("run", "--module", "PAY", "--worktree", WT),
                                         module="WATER", work_package="WP1", verdict="PASS"))
        self.assertIsNone(words)
        self.assertIn("can't start here", why)

    def test_a_failed_review_goes_back_to_the_builder_until_the_counts_call_for_more(self):
        for word in ("same_builder", "new_builder_session"):
            line = result("REVIEWED", run_cmd("run", "--module", "WATER", "--worktree", WT, "--message", "read it"),
                          module="WATER", work_package="WP1", verdict="FAIL", escalation=word)
            self.assertEqual(self.follows(line)[0][0], "run", word)
        diagnosis = result("REVIEWED", run_cmd("plan", "--worktree", WT, "--task", "find out why"), by="lead",
                           module="WATER", work_package="WP1", verdict="FAIL", escalation="diagnosis")
        self.assertIsNone(self.follows(diagnosis)[0])
        human = result("REVIEWED", run_cmd("human", "reopen", "--module", "WATER", "--work-package", "WP1", "--worktree",
                                           WT, "--text", "x"), module="WATER", work_package="WP1", verdict="FAIL",
                       escalation="too_many_failed_reviews", decides="human", ask="Reopen it?")
        words, why = self.follows(human)
        self.assertIsNone(words)
        self.assertIn("user's", why)

    def test_results_that_need_judgement_stop_the_steps(self):
        again = run_cmd("run", "--module", "WATER", "--worktree", WT)
        for word in ("BLOCKED", "NEEDS_CONTEXT", "HOST_FAILED", "PAUSED", "KEPT", "WAITING", "FINISHED", "INVALID",
                     "CHECKS_FAILED", "NO_PROGRESS_FOR_HOURS", "STALLED", "REFUSED", "SCRIPT_FAILED",
                     "IN_PROGRESS_ELSEWHERE", "WRONG_MODEL_OR_EFFORT"):
            words, why = self.follows(result(word, again, module="WATER", work_package="WP1"))
            self.assertIsNone(words, word)
            self.assertIn(word, why)
        # a next that isn't a plain command of this script: a visible run, an ask, the main branch broken
        visible = result("READY_FOR_REVIEW", "ORCHESTRATE_VISIBLE=1 " + again, module="WATER", work_package="WP1")
        self.assertIsNone(self.follows(visible)[0])
        asked = result("READY_FOR_REVIEW", again, module="WATER", work_package="WP1", ask="Are you there?")
        self.assertIsNone(self.follows(asked)[0])
        broken = result("READY_FOR_REVIEW", again, module="WATER", work_package="WP1", main_broken="e2e fails on abc")
        words, why = self.follows(broken)
        self.assertIsNone(words)
        self.assertIn("main branch is broken", why)

    def test_a_run_whose_design_review_asks_for_changes_gets_a_revision_per_round_then_runs_again(self):
        state = steps("run")
        revise = run_cmd("plan", "--worktree", WT, "--task", "resolve the findings")
        changes = result("DESIGN_NOT_APPROVED", revise, by="lead", module="WATER",
                         design_review={"verdict": "DESIGN CHANGES"})
        words, _ = self.follows(changes, state)
        self.assertEqual(words[0], "plan")
        words, _ = self.follows(result("PLANNED", run_cmd("ready", "--worktree", WT), merged=True,
                                       design_review_owed=["WATER"]), state)
        self.assertEqual(words, state["last_run"])
        words, _ = self.follows(changes, state)  # the second round: the script approves this revision
        self.assertEqual(words[0], "plan")
        words, why = self.follows(changes, state)
        self.assertIsNone(words)
        self.assertIn("at the limit", why)

    def test_a_plan_goes_on_to_each_design_review_it_left_owed(self):
        state = steps("plan")
        planned = result("PLANNED", run_cmd("review", "--module", "WATER", "--work-package", "design", "--worktree", WT),
                         merged=True, design_review_owed=["WATER", "PAY"], modules=["WATER", "PAY"])
        words, _ = self.follows(planned, state)
        self.assertEqual(words[:3], ["review", "--module", "WATER"])
        ok = result("REVIEWED", run_cmd("run", "--module", "WATER", "--worktree", WT), module="WATER",
                    work_package="design", verdict="DESIGN OK")
        words, _ = self.follows(ok, state)
        self.assertEqual(words[:5], ["review", "--module", "PAY", "--work-package", "design"])
        changes = result("REVIEWED", run_cmd("plan", "--worktree", WT, "--task", "resolve them"), by="lead",
                         module="PAY", work_package="design", verdict="DESIGN CHANGES")
        self.assertEqual(self.follows(changes, state)[0][0], "plan")
        self.assertEqual(self.follows(changes, state)[0][0], "plan")  # the second round's revision is approved
        self.assertIsNone(self.follows(changes, state)[0])  # changes after that are the lead's to look at
        words, why = self.follows(dict(ok, module="PAY"), state)
        self.assertIsNone(words)
        self.assertIn("design is approved", why)
        unmerged = result("PLANNED", None, merged=False, problems=["couldn't merge"])
        self.assertIsNone(self.follows(unmerged, steps("plan"))[0])

    def test_later_steps_keep_what_the_lead_gave_the_first(self):
        a = PARSER.parse_args(["run", "--module", "WATER", "--worktree", WT, "--model", "m", "--effort", "high",
                               "--turn-timeout-hours", "3"])
        words = agent_loop.carried(["run", "--module", "WATER", "--worktree", WT, "--fresh"], a, "run")
        self.assertEqual(words[words.index("--model") + 1], "m")
        self.assertEqual(float(words[words.index("--turn-timeout-hours") + 1]), 3.0)
        self.assertIn("--one-step", words)
        review = agent_loop.carried(["review", "--module", "WATER", "--work-package", "WP1", "--worktree", WT], a, "run")
        self.assertNotIn("--model", review)  # the builder's model isn't the reviewer's
        self.assertNotIn("--one-step", review)
        for words in (words, review):
            PARSER.parse_args(words)

    def test_the_lead_check_in_setting(self):
        problems = []
        self.assertEqual([agent_loop.check_in_s(v, problems) for v in ("3h", "90 minutes", "2", None)],
                         [10800.0, 5400.0, 7200.0, agent_loop.LEAD_CHECK_IN_S])
        self.assertEqual(agent_loop.check_in_s("soon", problems), agent_loop.LEAD_CHECK_IN_S)
        self.assertIn("lead check-in", problems[0])


class StepsInARepository(Repo):
    """`run` and `plan` as the lead starts them, each step a command of its own with the fake host."""

    def setUp(self):
        super().setUp()
        # the steps run as processes of their own, which read the hosts and the home folder from the environment
        os.environ.update(ORCHESTRATE_CODEX=agent_loop.CODEX, ORCHESTRATE_CLAUDE=agent_loop.CLAUDE,
                          CODEX_HOME=str(self.home), CLAUDE_CONFIG_DIR=str(self.root / "claude-home"),
                          HOME=str(self.root / "home"))

    def steps(self, *argv):
        argv = list(argv)
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
                agent_loop.run_steps(PARSER.parse_args(argv), argv)
        finally:
            release()
        line = json.loads(out.getvalue().splitlines()[-1])
        check_next_commands(line)
        return line

    def test_a_run_carries_on_through_the_module_and_stops_when_it_is_finished(self):
        line = self.steps("run", "--module", "WATER", "--worktree", str(self.wt))
        self.assertEqual([(s["step"], s["result"]) for s in line["steps_run"]],
                         [("run WATER WP1", "READY_FOR_REVIEW"), ("run WATER WP2", "READY_FOR_REVIEW"),
                          ("review WATER WP2", "REVIEWED")], line)
        self.assertEqual((line["result"], line["verdict"]), ("REVIEWED", "PASS"))
        self.assertIn("finished", line["stopped_because"])
        self.assertTrue(agent_loop.recorded_done(self.read_done()["work_packages"][1], self.read_record()))

    def test_a_failed_review_restarts_the_builder_and_a_diagnosis_stops_the_steps(self):
        w1 = work_package("WP1", "not_started", ["open"], inspect="captures")
        w1["failed_reviews"] = 4  # the next failure leaves the builder at it; the one after calls for a diagnosis
        self.write_done([w1, work_package("WP2", "not_started", ["open"])])
        self.commit_all()
        os.environ["FAKE_REVIEW"] = "fail"
        line = self.steps("run", "--module", "WATER", "--worktree", str(self.wt))
        self.assertEqual([(s["step"], s["result"], s.get("escalation")) for s in line["steps_run"]],
                         [("run WATER WP1", "READY_FOR_REVIEW", None), ("review WATER WP1", "REVIEWED", "same_builder"),
                          ("run WATER WP1", "READY_FOR_REVIEW", None), ("review WATER WP1", "REVIEWED", "diagnosis")])
        self.assertEqual((line["escalation"], line["next"]["by"]), ("diagnosis", "lead"))
        self.assertIn("ended REVIEWED", line["stopped_because"])

    def test_a_plan_carries_on_into_the_design_review_it_left_owed(self):
        os.environ.update(FAKE_PLAN="replan", FAKE_REVIEW="design")
        line = self.steps("plan", "--worktree", str(self.wt), "--task", "re-plan WATER WP1")
        self.assertEqual([(s["step"], s["result"]) for s in line["steps_run"]],
                         [("plan", "PLANNED"), ("review WATER design", "REVIEWED")], line)
        self.assertEqual(line["verdict"], "DESIGN OK")
        self.assertIn("design is approved", line["stopped_because"])

    def test_a_check_fix_plan_records_the_definitions_it_changes(self):
        os.environ["FAKE_PLAN"] = "replan"
        task = "[check-failure:ffffffffffffffff] Plan a fix for the failing check."
        line = self.plan(kind="fix", task=task)
        self.assertEqual(line["result"], "PLANNED", line)
        record = self.read_record()
        stored = next(t for t in record["tasks"] if t["task"] == task)
        self.assertEqual(stored["work_packages"], {"WP1": record["work_packages"]["WP1"]["definitions"]})

    def test_one_step_runs_one_step_and_a_pause_stops_the_steps(self):
        env = dict(os.environ)
        one = subprocess.run([sys.executable, str(agent_loop.LOOP), "run", "--module", "WATER", "--worktree",
                              str(self.wt), "--one-step"], capture_output=True, text=True, env=env, timeout=120)
        line = json.loads(one.stdout.splitlines()[-1])
        self.assertEqual(line["result"], "READY_FOR_REVIEW", line)
        self.assertNotIn("steps_run", line)
        run = subprocess.Popen([sys.executable, str(agent_loop.LOOP), "run", "--module", "WATER", "--worktree",
                                str(self.wt)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                               env=dict(env, FAKE_PASS="0", FAKE_SLEEP="30"))
        self.addCleanup(lambda: (run.kill(), run.wait(), run.stdout.close()))
        calls = len(self.calls())
        deadline = time.time() + 30
        while time.time() < deadline and len(self.calls()) == calls:
            time.sleep(0.05)
        paused = subprocess.run([sys.executable, str(agent_loop.LOOP), "pause", "--module", "WATER", "--worktree",
                                 str(self.wt)], capture_output=True, text=True, env=env, check=True)
        # the run carrying on through its steps is stopped itself, and passes the stop to its step
        self.assertEqual([p["pid"] for p in json.loads(paused.stdout)["paused"]], [run.pid])
        out, _ = run.communicate(timeout=60)
        line = json.loads(out.splitlines()[-1])
        self.assertEqual((line["result"], [s["result"] for s in line["steps_run"]]), ("PAUSED", ["PAUSED"]), line)
        saved = json.loads(Path(line["result_file"]).read_text())
        self.assertEqual(saved["result"], "PAUSED")
        self.assertTrue(saved["paused_on_request"])


class Watching(Repo):
    """`watch` ends at the lead's check-in or at a new warning sign, with a summary the lead can act on."""

    def setUp(self):
        super().setUp()
        # LOW_DISK_BYTES: a machine short of disk would add a warning sign of its own to every test
        for name, value in (("WATCH_POLL_S", 0.01), ("WATCH_SIGNS_S", 0.0), ("LOW_DISK_BYTES", 0)):
            patch = mock.patch.object(agent_loop, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def flow(self, since=1):
        return json.loads(self.printed(agent_loop.cmd_flow, worktree=str(self.wt), since=since))

    def check_in(self, every="1s"):
        settings = self.wt / "ORCHESTRATE.md"
        settings.write_text(settings.read_text() + f"- **Lead check-in:** {every}\n")
        self.commit_all()

    def watch(self, runs=False):
        return self.call(agent_loop.cmd_watch, worktree=str(self.wt), runs=runs)

    def test_the_check_in_wakes_the_lead_with_a_nudge_to_read_flow(self):
        self.check_in()
        started = time.time()
        line = self.watch()
        self.assertEqual(line["result"], "CHECK_IN", line)
        self.assertGreaterEqual(time.time() - started, 0.9)
        self.assertIn("check-in", line["woke_for"][0])
        self.assertIn(" flow --worktree ", line["look"])
        self.assertNotIn("not_moving", line)  # the overview is `flow`'s, not the wake's
        self.assertIn("watch", line["next"]["argv"])
        flow = self.flow()
        self.assertIn("WATER WP1: ready to build, with no builder", flow["not_moving"][0])
        self.assertEqual(flow["builders"]["ready_waiting"], ["WATER WP1"])
        self.assertIn("ready", flow["details"])

    def test_each_warning_sign_wakes_the_lead_once(self):
        self.check_in()
        with mock.patch.object(agent_loop, "READY_IDLE_WARN_S", 0.0), \
                mock.patch.object(agent_loop, "LOW_DISK_BYTES", 1 << 62):
            first = self.watch()
            self.assertEqual(first["result"], "WARNING_SIGNS", first)
            self.assertEqual(len(first["woke_for"]), 2, first)
            self.assertTrue(any("ready work has waited" in w for w in first["woke_for"]))
            second = self.watch()
            flow = self.flow()
        self.assertEqual(second["result"], "CHECK_IN", second)  # the same signs don't wake it again
        self.assertEqual(len(second["woke_for"]), 1, second)
        self.assertTrue(flow["disk"]["low"])
        self.assertEqual(len(flow["warning_signs"]), 2, flow["warning_signs"])  # `flow` still shows them

    def test_removing_one_ready_package_does_not_repeat_the_other_warning(self):
        self.write_done([work_package("WP1", "not_started", ["open"])], module="SKY")
        self.commit_all()
        prof = {**agent_loop.profile(self.wt), "check_in_s": 0}
        with mock.patch.object(agent_loop, "READY_IDLE_WARN_S", 0):
            word, fields = agent_loop.watch_wake(self.wt, prof)
            self.assertEqual(word, "WARNING_SIGNS")
            self.assertTrue(any("WATER WP1" in line for line in fields["woke_for"]))
            self.assertTrue(any("SKY WP1" in line for line in fields["woke_for"]))
            with mock.patch.object(agent_loop, "run_holder", side_effect=lambda folder, key: 42 if key == "SKY" else None):
                self.assertEqual(agent_loop.watch_wake(self.wt, prof)[0], "CHECK_IN")
            self.assertEqual(agent_loop.watch_wake(self.wt, prof)[0], "WARNING_SIGNS")

    def test_a_cleared_sign_is_forgotten_and_can_wake_again_with_the_same_value(self):
        prof = {**agent_loop.profile(self.wt), "check_in_s": 0}
        warning = {"same_findings WATER WP1": {"seen": "flat water", "text": "flat water"}}
        with mock.patch.object(agent_loop, "watch_signs", side_effect=(warning, {}, warning)):
            self.assertEqual(agent_loop.watch_wake(self.wt, prof)[0], "WARNING_SIGNS")
            self.assertEqual(agent_loop.watch_wake(self.wt, prof)[0], "CHECK_IN")
            path = agent_loop.loop_dir(self.wt) / agent_loop.WATCH_FILE
            self.assertEqual(json.loads(path.read_text())["signs"], {})
            self.assertEqual(agent_loop.watch_wake(self.wt, prof)[0], "WARNING_SIGNS")

    def test_ready_warning_exempts_only_the_work_stopped_with_pause(self):
        prof = {**agent_loop.profile(self.wt), "check_in_s": 0}
        folder = agent_loop.loop_dir(self.wt) / "results"
        folder.mkdir(exist_ok=True)
        path = folder / "WATER-WP1-run.json"
        row = {"module": "WATER", "work_package": "WP1", "result": "PAUSED"}
        with mock.patch.object(agent_loop, "READY_IDLE_WARN_S", 0):
            path.write_text(json.dumps({**row, "paused_on_request": True}))
            self.assertEqual(agent_loop.watch_wake(self.wt, prof)[0], "CHECK_IN")
            path.write_text(json.dumps(row))
            self.assertEqual(agent_loop.watch_wake(self.wt, prof)[0], "WARNING_SIGNS")

    def test_latest_result_only_reads_the_named_module(self):
        folder = agent_loop.loop_dir(self.wt)
        (folder / "results").mkdir(exist_ok=True)
        own = {"module": "api", "result": "PAUSED"}
        path = folder / "results/API-WP1-run.json"
        path.write_text(json.dumps(own))
        old = time.time() - 10
        os.utime(path, (old, old))
        (folder / "results/api-gateway-WP1-run.json").write_text(json.dumps(
            {"module": "api-gateway", "result": "READY_FOR_REVIEW"}))
        self.assertEqual(agent_loop.latest_result(folder, "api"), own)
        path.unlink()
        self.assertIsNone(agent_loop.latest_result(folder, "api"))

    def test_the_same_named_finding_wakes_once_across_further_reviews(self):
        self.check_in()
        record = self.wt / "docs/plans/WATER/RECORD.json"
        rec = json.loads(record.read_text())
        reviews = rec["work_packages"]["WP1"]["reviews"] = [
            {"verdict": "fail", "at": agent_loop.now(), "items": {"WP1.1": "fail"},
             "findings": [{"name": "flat water", "item": "WP1.1"}]},
            {"verdict": "fail", "at": agent_loop.now(), "items": {"WP1.1": "pass"},
             "findings": [{"name": "flat water", "item": "WP1.1"}]}]
        record.write_text(json.dumps(rec))
        self.commit_all()
        line = self.watch()
        self.assertEqual(line["result"], "WARNING_SIGNS", line)
        self.assertIn("WATER WP1 had the same findings in its last two reviews (flat water)", line["woke_for"])
        self.assertEqual(self.flow()["moved"]["reviews_failed"], ["WATER WP1", "WATER WP1"])
        reviews.append({**reviews[-1], "at": "2099-01-01T00:00:00Z"})
        record.write_text(json.dumps(rec))
        self.commit_all()
        self.assertEqual(self.watch()["result"], "CHECK_IN")

    def test_a_builder_without_progress_a_queued_planner_and_a_broken_main_branch(self):
        self.check_in("1h")
        repo = agent_loop.repository_of(agent_loop.git_common_dir(self.wt))
        old = time.time() - 3 * 3600
        state = self.wt / ".git/orchestrate/WATER.json"
        state.parent.mkdir(exist_ok=True)
        state.write_text(json.dumps({"work_package": "WP1", "progress_at": old}))
        loops = [{"pid": 4242, "role": "build", "module": "WATER", "work_package": "WP1", "worktree": str(self.wt),
                  "started_at": old - 60, "repository": repo, "turns": 5},
                 {"pid": 4343, "role": "plan", "task": "plan PAY", "waiting_for": "another planner",
                  "started_at": old, "repository": repo}]
        broken = [{"check": "e2e", "commit": "abc", "text": "main-branch check `e2e` failed on abc"}]
        # the commits this test made count as the builder's when they are in its checkout; here they aren't
        with mock.patch.object(agent_loop, "live_loops", lambda *a, **k: (loops, [])), \
                mock.patch.object(agent_loop, "main_broken", lambda *a, **k: broken), \
                mock.patch.object(agent_loop, "last_commit_at", lambda *a: None):
            line = self.watch()
            flow = self.flow()
        self.assertEqual(line["result"], "WARNING_SIGNS", line)
        woke = " | ".join(line["woke_for"])
        for text in ("WATER WP1: no item has newly passed", "a planner has waited 3h", "`e2e` failed on abc"):
            self.assertIn(text, woke)
        self.assertEqual(flow["builders"]["running"], 1)
        self.assertEqual(flow["main_branch"], ["main-branch check `e2e` failed on abc"])

    def test_a_commit_made_during_the_turn_is_progress(self):
        # In Thrum a builder committed fixes for hours inside one turn, and the lead was warned it had made none.
        self.check_in("1h")  # a commit in the builder's checkout, made after its run started
        repo = agent_loop.repository_of(agent_loop.git_common_dir(self.wt))
        old = time.time() - 3 * 3600
        state = self.wt / ".git/orchestrate/WATER.json"
        state.parent.mkdir(exist_ok=True)
        state.write_text(json.dumps({"work_package": "WP1", "progress_at": old}))
        loops = [{"pid": 4242, "role": "build", "module": "WATER", "work_package": "WP1", "worktree": str(self.wt),
                  "started_at": old - 60, "repository": repo, "turns": 1}]
        with mock.patch.object(agent_loop, "live_loops", lambda *a, **k: (loops, [])):
            signs = agent_loop.watch_signs(agent_loop.watch_look(self.wt, agent_loop.profile(self.wt), {}, fetch=False))
        self.assertFalse([k for k in signs if "no item has newly passed" in signs[k]["text"]], signs)
        time.sleep(1.1)  # reflog times are whole seconds: past the check-in's commit
        stamp = float(int(time.time()))
        (self.wt / "STATUS.md").write_text("status\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "orchestrate: update STATUS.md")
        self.assertIsNone(agent_loop.last_commit_at(self.wt, stamp), "the script's own commits aren't progress")
        (self.wt / "fix.txt").write_text("a fix\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "water WP1: the fix")
        self.assertIsNotNone(agent_loop.last_commit_at(self.wt, stamp))

    def test_with_runs_it_wakes_the_lead_when_a_run_ends(self):
        self.check_in("1h")
        ended = {"pid": 4242, "role": "steps", "module": "WATER", "work_package": None}
        seen = iter([{4242: ended}])
        with mock.patch.object(agent_loop, "top_runs", lambda worktree: next(seen, {})):
            line = self.watch(runs=True)
        self.assertEqual(line["result"], "RUN_ENDED", line)
        self.assertEqual(line["woke_for"], ["steps WATER ended"])
        self.assertIn("--runs", line["next"]["argv"])


    def test_paused_runs_stay_quiet_and_ended_plan_lock_waiters_wake_once(self):
        self.check_in()
        old = time.time() - 10
        paused = {"pid": 4242, "role": "build", "module": "WATER", "started_at": old}
        waiter = {"pid": 4343, "role": "plan", "waiting_for": "another planner", "started_at": old}
        parent = {"pid": 4444, "role": "steps", "origin": "plan", "started_at": old}
        child = {"pid": 4445, "role": "plan", "steps_parent": 4444, "waiting_for": "another planner"}
        agent_loop.join_steps([parent, child])
        loops = [paused, waiter, parent, child]
        folder = agent_loop.loop_dir(self.wt)
        (folder / "run-WATER.lock").touch()
        with mock.patch.object(agent_loop, "live_loops", return_value=(loops, [])), \
                mock.patch.object(agent_loop, "run_holder", return_value=4242), \
                mock.patch.object(agent_loop.os, "kill"):
            line = self.call(agent_loop.cmd_pause, worktree=str(self.wt), module="WATER")
        self.assertEqual(line["paused"][0]["pid"], 4242)
        initial = {r["pid"]: r for r in loops if not r.get("steps_parent")}
        prof = {**agent_loop.profile(self.wt), "check_in_s": 0}
        with mock.patch.object(agent_loop, "top_runs", side_effect=[initial, initial, {}, {}]):
            self.assertEqual(agent_loop.watch_wake(self.wt, prof, runs=True)[0], "CHECK_IN")
            word, fields = agent_loop.watch_wake(self.wt, prof, runs=True)
            self.assertEqual(word, "RUN_ENDED")
            self.assertEqual(fields["woke_for"], ["plan ended", "steps ended"])
            self.assertEqual(agent_loop.watch_wake(self.wt, prof, runs=True)[0], "CHECK_IN")

    def test_top_runs_omits_steps_while_their_parent_keeps_running(self):
        loops = [{"pid": 1, "role": "steps", "origin": "plan"},
                 {"pid": 2, "role": "plan", "steps_parent": 1}]
        with mock.patch.object(agent_loop, "live_loops", return_value=(loops, [])):
            self.assertEqual(list(agent_loop.top_runs(self.wt)), [1])
            loops.pop()
            self.assertEqual(list(agent_loop.top_runs(self.wt)), [1])

    def test_fresh_evidence_and_module_logs_count_as_progress_even_with_a_background_job(self):
        old = time.time() - 3 * 3600
        folder = agent_loop.loop_dir(self.wt)
        (folder / "WATER.json").write_text(json.dumps({"work_package": "WP1", "progress_at": old}))
        run = {"pid": 4242, "role": "build", "module": "WATER", "work_package": "WP1",
               "worktree": str(self.wt), "started_at": old - 60}
        proof = folder / "evidence/WATER/WP1/timing/frames.txt"
        other = folder / "evidence/WATER/WP10/frames.txt"
        log = folder / "timing.log"
        for path in (proof, other, log):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("frame timings")
        with mock.patch.object(agent_loop, "live_loops", return_value=([run], [])), \
                mock.patch.object(agent_loop, "last_commit_at", return_value=None):
            def signs():
                return agent_loop.watch_signs(agent_loop.watch_look(self.wt, agent_loop.profile(self.wt), {}, False))

            self.assertNotIn("no_progress WATER WP1", signs())
            os.utime(proof, (old, old))
            self.assertIn("no_progress WATER WP1", signs())
            job = {"worktree": str(self.wt), "log": str(log), "started_s": old + 10}
            with mock.patch.object(agent_loop, "job_rows", return_value=[job]):
                self.assertIn("no_progress WATER WP1", signs())
                module_log = self.wt / agent_loop.log_rel(agent_loop.profile(self.wt), "WATER")
                module_log.write_text("timing evidence is ready to inspect\n")
                self.assertNotIn("no_progress WATER WP1", signs())

    def test_waiting_to_merge_is_visible_and_does_not_count_as_stalled(self):
        old = time.time() - 3 * 3600
        folder = agent_loop.loop_dir(self.wt)
        (folder / "WATER.json").write_text(json.dumps({"work_package": "WP1", "progress_at": old}))
        run = {"pid": 4242, "role": "build", "module": "WATER", "work_package": "WP1",
               "worktree": str(self.wt), "started_at": old - 60}
        queue = agent_loop.queue_folder(self.wt)
        agent_loop.write_atomically(queue / "one.json", {"worktree": str(self.wt), "pid": os.getpid()})
        stamp = time.time()
        (folder / agent_loop.MERGES_FILE).write_text(json.dumps({"asked_s": stamp - 5400, "done_s": stamp - 1,
                                                                "ok": True}) + "\n")
        with mock.patch.object(agent_loop, "live_loops", return_value=([run], [])), \
                mock.patch.object(agent_loop, "last_commit_at", return_value=None):
            flow = self.flow()
            self.assertEqual(flow["flow"]["builders_waiting_to_merge"], ["WATER WP1"])
            self.assertIn("WATER WP1: waiting for a merge", flow["not_moving"][0])
            self.assertFalse(any("no item has newly passed" in s for s in flow.get("warning_signs", [])))
            self.assertTrue(any("median 90 min" in s and "fewer builders" in s for s in flow["flow"]["signs"]))

    def test_disk_warns_above_low_space_when_the_trend_predicts_running_out(self):
        stamp = time.time()
        since = {"disk_samples": [[stamp - 3600, 100_000_000_000]]}
        with mock.patch.object(agent_loop, "LOW_DISK_BYTES", 30_000_000_000):
            disk = agent_loop.disk_reading(80_000_000_000, stamp, since)
        self.assertFalse(disk["low"])
        self.assertEqual(disk["hours_left"], 4)
        signs = agent_loop.watch_signs({"stamp": stamp, "builds": [], "proj": {}, "loops": [],
                                      "broken": [], "since": {}, "disk_reading": disk})
        self.assertIn("about 4 h left", signs["low_disk"]["text"])

    def test_disk_urgency_wakes_again_only_when_it_worsens_or_recovers_and_returns(self):
        prof = dict(agent_loop.profile(self.wt), check_in_s=0)
        look = {"stamp": time.time(), "builds": [], "proj": {}, "loops": [], "broken": [], "since": {}}

        def wake(hours_left, low=True):
            look["disk_reading"] = {"free_gb": 29, "hours_left": hours_left, "low": low}
            with mock.patch.object(agent_loop, "watch_look", return_value=look):
                return agent_loop.watch_wake(self.wt, prof)[0]

        self.assertEqual(wake(20), "WARNING_SIGNS")
        self.assertEqual(wake(3), "WARNING_SIGNS")
        self.assertEqual(wake(5), "CHECK_IN")
        self.assertEqual(wake(3), "CHECK_IN")
        self.assertEqual(wake(40, low=False), "CHECK_IN")
        self.assertEqual(wake(20), "WARNING_SIGNS")

    def test_a_result_between_watch_calls_is_seen_on_the_next_watch(self):
        prof = dict(agent_loop.profile(self.wt), check_in_s=0)
        run = {"pid": 4242, "role": "steps", "module": "WATER"}
        with mock.patch.object(agent_loop, "top_runs", return_value={4242: run}):
            self.assertEqual(agent_loop.watch_wake(self.wt, prof, runs=True)[0], "CHECK_IN")
        with mock.patch.object(agent_loop, "top_runs", return_value={}):
            self.assertEqual(agent_loop.watch_wake(self.wt, prof, runs=True)[0], "RUN_ENDED")
            self.assertEqual(agent_loop.watch_wake(self.wt, prof, runs=True)[0], "CHECK_IN")

    def test_main_check_reruns_of_the_same_failure_show_in_flow_without_repeated_wakes(self):
        self.check_in()
        spec = {"name": "e2e", "command": "run e2e"}
        row = {"result": "fail", "commit": "a" * 40,
               "failure_attempts": [{"exit": 1, "tail": "failure: case A after 22.8s (0:01:15) "
                                     "at /tmp/session-123/proof.txt on localhost:45311 from 0x7fae"}]}
        with mock.patch.object(agent_loop, "main_check_list", return_value=[{**spec, "latest": row}]):
            prof = {**agent_loop.profile(self.wt), "main_checks": {"e2e": {"command": "run e2e"}}}
            with mock.patch.object(agent_loop, "profile", return_value=prof):
                self.assertEqual(self.watch()["result"], "WARNING_SIGNS")
                row["commit"] = "b" * 40
                row["failure_attempts"][0]["tail"] = ("failure: case A after 41.5s (0:05:02) at "
                                                       "/private/var/folders/ab/cd/T/session-901/proof.txt "
                                                       "on localhost:57802 from 0x1bcf")
                self.assertEqual(self.watch()["result"], "CHECK_IN")
                self.assertIn("bbbbbbbbbbbb", self.flow()["main_branch"][0])
                row["failure_attempts"][0]["tail"] = row["failure_attempts"][0]["tail"].replace("case A", "case B")
                self.assertEqual(self.watch()["result"], "WARNING_SIGNS")

    def test_main_check_signatures_keep_failed_test_ids_when_tail_output_changes(self):
        failed = "FAILED tests/test_example.py::test_a - AssertionError\n"
        first = agent_loop.check_failure_diagnostics(failed + "\nextra log" * 10)
        second = agent_loop.check_failure_diagnostics("extra new log\n" * 20 + failed + "\nnoise" * 10)
        self.assertEqual(first, failed.strip())
        self.assertEqual(second, first)

    def test_a_fix_stays_pending_until_checked_and_wakes_once_if_the_check_still_fails(self):
        row = {"result": "fail", "commit": agent_loop.head_commit(self.wt), "started": "2026-11-29T10:00:00Z",
               "failure_attempts": [{"exit": 1, "tail": "case A"}],
               "culprit": {"commit": agent_loop.head_commit(self.wt), "modules": ["WATER"]}}
        check = {"name": "e2e", "command": "run e2e", "latest": row}
        prof = {**agent_loop.profile(self.wt), "main_checks": {"e2e": {"command": "run e2e"}}, "check_in_s": 0}
        with mock.patch.object(agent_loop, "main_check_list", return_value=[check]):
            broken = agent_loop.main_broken(self.wt, prof)[0]
            args = agent_loop.shlex.split(broken["next"]["command"])
            task = args[args.index("--task") + 1]
            self.assertEqual(agent_loop.watch_wake(self.wt, prof)[0], "WARNING_SIGNS")
            with mock.patch.object(agent_loop, "live_loops", return_value=([{"role": "plan", "task": task}], [])):
                self.assertEqual(agent_loop.watch_wake(self.wt, prof)[0], "CHECK_IN")
            record = self.wt / "docs/plans/WATER/RECORD.json"
            rec = json.loads(record.read_text())
            definitions = rec["work_packages"]["WP1"]["definitions"]
            rec.setdefault("tasks", []).append({"task": task, "at": "2026-11-29T10:01:00Z",
                                                 "work_packages": {"WP1": definitions}})
            record.write_text(json.dumps(rec))
            self.commit_all()
            self.assertEqual(agent_loop.watch_wake(self.wt, prof)[0], "CHECK_IN")
            with mock.patch.object(agent_loop, "profile", return_value=prof):
                flow = self.flow()
                self.assertIn("fix is in planning or has been planned", flow["main_branch"][0])
                self.assertNotIn("e2e", flow.get("actions", {}))

            done_when = self.wt / "docs/plans/WATER/DONE.json"
            doc = json.loads(done_when.read_text())
            doc["work_packages"][0]["status"] = "done"
            rec["work_packages"]["WP1"]["done"] = {"at": "2026-11-29T10:10:00Z", "by": "checks"}
            done_when.write_text(json.dumps(doc))
            record.write_text(json.dumps(rec))
            self.commit_all()
            self.assertEqual(agent_loop.watch_wake(self.wt, prof)[0], "CHECK_IN")
            row.update(started="2026-11-29T10:11:00Z", commit=agent_loop.head_commit(self.wt))
            self.assertEqual(agent_loop.watch_wake(self.wt, prof)[0], "WARNING_SIGNS")
            self.git("commit", "--allow-empty", "-m", "Unrelated change")
            self.git("push", "origin", "main")
            row.update(started="2026-11-29T10:12:00Z", commit=agent_loop.head_commit(self.wt))
            self.assertEqual(agent_loop.watch_wake(self.wt, prof)[0], "CHECK_IN")

    def test_a_direct_planner_fix_waits_for_a_check_of_its_commit(self):
        row = {"result": "fail", "commit": agent_loop.head_commit(self.wt),
               "failure_attempts": [{"exit": 1, "tail": "case A"}]}
        check = {"name": "e2e", "command": "run e2e", "latest": row}
        prof = {**agent_loop.profile(self.wt), "main_checks": {"e2e": {"command": "run e2e"}}, "check_in_s": 0}
        with mock.patch.object(agent_loop, "main_check_list", return_value=[check]):
            self.assertEqual(agent_loop.watch_wake(self.wt, prof)[0], "WARNING_SIGNS")
            failure = agent_loop.check_failure_id(check)
            (self.wt / "check.py").write_text("# The planner changed the check.\n")
            self.git("add", "check.py")
            self.git("commit", "-m", "Plan: fix the check", "-m", f"[check-failure:{failure}] Try a direct fix.")
            self.git("push", "origin", "main")
            self.assertEqual(agent_loop.watch_wake(self.wt, prof)[0], "CHECK_IN")
            row["commit"] = agent_loop.head_commit(self.wt)
            self.assertEqual(agent_loop.watch_wake(self.wt, prof)[0], "WARNING_SIGNS")
            self.assertEqual(agent_loop.watch_wake(self.wt, prof)[0], "CHECK_IN")
