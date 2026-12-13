"""What the script tells the lead is true: results sit under their own names with their time, a run that ended is
named with what it ended with, and a worktree keeps its registration."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import COMMANDS, Clean, Repo, agent_loop, parse_argv, work_package  # noqa: E402  (first: points the script's homes at this process's folder)


def dead_pid() -> int:
    proc = subprocess.Popen(["true"])
    proc.wait()
    return proc.pid


class ResultFiles(Clean):
    def test_a_file_named_for_another_work_package_gets_back_what_it_held(self):
        folder = Path(self.id().replace(".", "_"))
        final = {"result": "READY_FOR_REVIEW", "module": "VEGETATION", "work_package": "WP2"}
        self.assertIsNone(agent_loop.steps_result_for(folder / "VEGETATION-WP1-run.json", final, None))
        for name in ("VEGETATION-WP2-run.json", "VEGETATION-run.json"):
            self.assertEqual(json.loads(agent_loop.steps_result_for(folder / name, final, None)), final)
        design = {"result": "DESIGN_OK", "module": "VEGETATION", "work_package": "design"}
        self.assertIsNone(agent_loop.steps_result_for(folder / "VEGETATION-WP1-review.json", design, None))

    def test_a_review_step_writes_its_own_file_and_other_steps_leave_theirs_to_the_parent(self):
        folder = Path(self.enterContext(__import__("tempfile").TemporaryDirectory()))
        review = folder / "WATER-design-review.json"
        self.assertTrue(agent_loop.own_step_file(review))
        self.assertFalse(agent_loop.own_step_file(folder / "WATER-WP1-run.json"))
        self.assertFalse(agent_loop.own_step_file(folder / "WATER-design-plan.json"))
        review.write_text(json.dumps({"result": "RUNNING", "pid": os.getppid()}))
        self.assertFalse(agent_loop.own_step_file(review), "another live command holds it")


class MarkedFiles(Repo):
    def test_a_file_put_back_after_a_run_keeps_its_time_so_the_runs_own_result_stays_latest(self):
        results = agent_loop.loop_dir(self.wt) / "results"
        results.mkdir(parents=True, exist_ok=True)
        old = results / "WATER-WP1-run.json"
        old.write_text(json.dumps({"result": "READY_FOR_REVIEW", "module": "WATER", "work_package": "WP1"}) + "\n")
        os.utime(old, (time.time() - 3600,) * 2)
        agent_loop.mark_running(["run", "--module", "WATER", "--worktree", str(self.wt)], None)
        self.addCleanup(agent_loop.MARKED.clear)
        self.assertIn(old, agent_loop.MARKED)
        own = results / "WATER-WP2-run.json"
        own.write_text(json.dumps({"result": "PAUSED", "module": "WATER", "work_package": "WP2",
                                   "paused_on_request": True}) + "\n")
        agent_loop.unmark(own)
        self.assertEqual(json.loads(old.read_text())["work_package"], "WP1")
        self.assertEqual(agent_loop.latest_result(agent_loop.loop_dir(self.wt), "WATER")["result"], "PAUSED")


class StartsAndWakes(Repo):
    def test_a_running_mark_left_by_a_dead_process_does_not_stop_the_next_start(self):
        self.assertFalse(agent_loop.routine_start({"result": "RUNNING", "pid": os.getpid()}, "WATER"))
        self.assertTrue(agent_loop.routine_start({"result": "RUNNING", "pid": dead_pid()}, "WATER"))

    def test_a_result_carries_its_time_and_its_file_the_process(self):
        import contextlib
        import io
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed), self.assertRaises(SystemExit):
            agent_loop.emit("WAITING", module="WATER")
        line = json.loads(printed.getvalue().strip().splitlines()[-1])
        self.assertIn("at", line)
        self.assertNotIn("pid", line)

    def test_a_wake_for_an_ended_run_says_what_it_ended_with(self):
        results = agent_loop.loop_dir(self.wt) / "results"
        results.mkdir(parents=True, exist_ok=True)
        (results / "WATER-design-review.json").write_text(json.dumps({"result": "IN_PROGRESS_ELSEWHERE", "pid": 4242}))
        run = {"pid": 4242, "role": "review", "module": "WATER", "work_package": "design"}
        self.assertEqual(agent_loop.ended_text(self.wt, run),
                         "review WATER design ended: IN_PROGRESS_ELSEWHERE (pid 4242)")
        self.assertEqual(agent_loop.ended_text(self.wt, {**run, "pid": 7}),
                         "review WATER design ended: it wrote no result (pid 7)")

    def test_a_wake_says_when_a_restart_ended_a_run(self):
        run = {"pid": 7, "role": "build", "module": "WATER", "started_at": 1000.0}
        with mock.patch.object(agent_loop, "boot_time", return_value=2000.0):
            self.assertEqual(agent_loop.ended_text(self.wt, run),
                             "build WATER ended when the machine restarted, before it wrote a result (pid 7)")
            self.assertEqual(agent_loop.ended_text(self.wt, {**run, "started_at": 3000.0}),
                             "build WATER ended: it wrote no result (pid 7)")

    def test_a_fetch_that_fails_for_the_network_is_tried_again(self):
        failed = subprocess.CompletedProcess([], 128, "", "fatal: unable to access: Could not resolve host: github.com")
        passed = subprocess.CompletedProcess([], 0, "", "")
        prof = {"remote": "origin", "branch": "main"}
        with mock.patch.object(agent_loop, "FETCH_RETRY_S", (0, 0)):
            with mock.patch.object(agent_loop, "git", side_effect=[failed, passed]) as git:
                self.assertEqual(agent_loop.fetch_base(self.wt, prof).returncode, 0)
                self.assertEqual(git.call_count, 2)
            refused = subprocess.CompletedProcess([], 128, "", "fatal: couldn't find remote ref main")
            with mock.patch.object(agent_loop, "git", return_value=refused) as git:
                self.assertEqual(agent_loop.fetch_base(self.wt, prof).returncode, 128)
                self.assertEqual(git.call_count, 1)

    def test_an_old_job_whose_process_is_gone_is_read_without_ps(self):
        job = {"pid": dead_pid(), "log": str(self.wt / "job.log"), "started_s": time.time()}
        with mock.patch.object(agent_loop, "process_identity", side_effect=AssertionError("ps was run")):
            self.assertEqual(agent_loop.job_state(job), ("gone", None))

    def test_only_registered_runs_are_watched_for_their_ending(self):
        with mock.patch.object(agent_loop, "loop_processes", return_value=[
                {"pid": 99, "role": "build", "module": "WATER"}]):
            self.assertNotIn(99, agent_loop.top_runs(self.wt))

    def test_a_sign_read_from_the_plan_is_not_sent_again_after_a_look_that_could_not_read_the_tip(self):
        prof = {**agent_loop.profile(self.wt), "check_in_s": 0}
        sign = {"same_findings WATER WP1": {"seen": "review-3", "text": "the same findings again"}}
        looks = iter([{"tip": "abc"}, {"tip": None}, {"tip": "abc"}])
        given = iter([sign, {}, sign])
        with mock.patch.object(agent_loop, "watch_look", side_effect=lambda *a: {**next(looks), "stamp": time.time()}), \
                mock.patch.object(agent_loop, "watch_signs", side_effect=lambda look: dict(next(given))):
            words = [agent_loop.watch_wake(self.wt, prof)[0] for _ in range(3)]
        self.assertEqual(words, ["WARNING_SIGNS", "CHECK_IN", "CHECK_IN"])


class Worktrees(Repo):
    def test_a_worktree_the_script_makes_survives_a_prune_that_cannot_see_its_folder(self):
        folder, made = agent_loop.module_worktree(self.wt, {**agent_loop.profile(self.wt), "worktrees": "trees"},
                                                     "FAUNA")
        self.assertEqual(made, "made")
        hidden = folder.with_name(folder.name + "-hidden")
        folder.rename(hidden)  # as a sandbox that shows only its own worktree does
        agent_loop.git(self.wt, "worktree", "prune")
        hidden.rename(folder)
        self.assertEqual(agent_loop.git(folder, "rev-parse", "--git-common-dir").returncode, 0)
        agent_loop.release_registration(self.wt, folder)
        self.assertEqual(agent_loop.git(self.wt, "worktree", "remove", "--force", str(folder)).returncode, 0)

    def test_a_lock_someone_else_put_on_a_worktree_stays(self):
        folder = self.root / "by-hand"
        agent_loop.git(self.wt, "worktree", "add", "-b", "by-hand", str(folder))
        agent_loop.git(self.wt, "worktree", "lock", "--reason", "the lead's", str(folder))
        agent_loop.release_registration(self.wt, folder)
        self.assertIn("locked the lead's", agent_loop.git(self.wt, "worktree", "list", "--porcelain").stdout)

    def test_a_checkout_git_cannot_read_gets_no_folder_of_its_own(self):
        broken = self.root / "broken"
        broken.mkdir()
        (broken / ".git").write_text("gitdir: /nowhere/.git/worktrees/gone\n")
        with self.assertRaises(agent_loop.NoRepository):
            agent_loop.loop_dir(broken)
        self.assertFalse((broken / "orchestrate").exists())

    def test_antigravity_is_given_the_folder_of_the_script_its_builders_run(self):
        prof = agent_loop.profile(self.wt)
        argv, _ = agent_loop.host_command("antigravity", prof, "gemini-4-neon", "medium", self.wt, "build it", None)
        given = [argv[i + 1] for i, word in enumerate(argv) if word == "--add-dir"]
        self.assertIn(str(Path(agent_loop.__file__).resolve().parent), given)


class WhatTheLeadIsTold(Repo):
    def test_unfinished_work_is_read_for_the_evidence_it_names(self):
        done = {"id": "WP1", "status": "done", "items": [{"id": "WP1.1", "check": "see WATER/WP1-old.log"}]}
        parked = {"id": "WP5", "status": "parked", "park_reason": "reopens when evidence/WATER/WP1-verify.py passes"}
        proj = {"WATER": {"stem": "WATER", "problems": [], "doc": {"work_packages": [done, parked]},
                          "record": {"work_packages": {"WP1": {"done": {"at": "x"}}}}}}
        with mock.patch.object(agent_loop, "recorded_done", lambda m, rec: m["status"] == "done"):
            text = agent_loop.unfinished_text(proj)
        self.assertTrue(agent_loop.still_named(Path("/e/WATER/WP1-verify.py"), "WATER", text))
        self.assertFalse(agent_loop.still_named(Path("/e/WATER/WP1-old.log"), "WATER", text))

    def test_settings_set_says_back_the_check_the_script_now_reads(self):
        self.write_done([work_package("WP1", "not_started", ["open"])])
        self.commit_all()

        def set_line(value):
            args = parse_argv(COMMANDS[agent_loop.cmd_settings], [
                "--worktree", str(self.wt), "--set", "Main-branch check gpu-tests", value, "--said", "use this"])
            out = __import__("io").StringIO()
            with __import__("contextlib").redirect_stdout(out), self.assertRaises(SystemExit):
                agent_loop.cmd_settings(args)
            return json.loads(out.getvalue().splitlines()[-1])
        kept = set_line("`grep -q x f; ./dev gpu`; every 30m; lock gpu")
        self.assertEqual((kept["result"], kept["reads_as"]["command"]), ("SAVED", "grep -q x f; ./dev gpu"), kept)
        self.assertEqual(kept["reads_as"]["locks"], ["gpu"])
        lost = set_line("grep -q x f; ./dev gpu; every 30m; lock gpu")  # what a shell leaves of the backticks
        self.assertEqual(lost["reads_as"]["command"], "grep -q x f", lost)

    def test_a_result_written_later_reads_the_settings_every_command_reads(self):
        seen = {}
        with mock.patch.object(agent_loop.settings, "profile", lambda worktree, **kw: seen.update(kw) or {}):
            agent_loop.project_profile(str(self.wt))
        self.assertIs(seen.get("read_tip"), True)

    def test_a_planner_run_as_one_step_does_not_promise_that_steps_follow(self):
        source = (Path(agent_loop.__file__).parent / "orchestrate/commands/plan_command.py").read_text()
        self.assertIn("Nothing starts it for you, because this planner ran as one step", source)


class LoosenedLimits(Clean):
    def test_a_run_stops_for_no_progress_only_when_the_lead_asked(self):
        run = COMMANDS[agent_loop.cmd_run]
        self.assertIsNone(parse_argv(run, ["--module", "WATER", "--worktree", "."]).no_progress_hours)
        asked = parse_argv(run, ["--module", "WATER", "--worktree", ".", "--no-progress-hours", "3"])
        self.assertEqual(asked.no_progress_hours, 3.0)

    def test_owed_design_reviews_put_a_module_a_builder_has_last(self):
        holder = {"WATER": {"role": "build"}, "PAY": {"role": "review"}}
        with mock.patch.object(agent_loop, "run_holder_info", lambda worktree, key: holder.get(key, {})):
            self.assertEqual(agent_loop.waiting_last(["WATER", "PAY", "SHIP"], "/repo"), ["PAY", "SHIP", "WATER"])

    def test_a_group_may_be_displaced_more_often_than_a_push_is_retried(self):
        self.assertGreater(agent_loop.FRESHNESS_BUDGET, agent_loop.LAND_TRIES)
        self.assertEqual(agent_loop.turn_task([])["budget"], agent_loop.FRESHNESS_BUDGET)
