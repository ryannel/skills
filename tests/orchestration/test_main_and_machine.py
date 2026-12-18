"""Regression tests for red main, unattended housekeeping and quiet timing runs."""

import contextlib
import fcntl
import io
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import Repo, agent_loop, put, work_package


class JobIdentity(Repo):
    def test_a_reused_legacy_pid_and_a_released_lease_are_gone(self):
        job = {"id": "legacy", "pid": os.getpid(), "started_s": time.time() - 60, "log": str(self.root / "job")}
        wrapper = 'sh -c echo $? > "$ORCHESTRATE_JOB_EXIT"'
        with mock.patch.object(agent_loop, "process_identity", return_value=("new", wrapper, 1)):
            self.assertEqual(agent_loop.job_state(job), ("gone", None))
        with mock.patch.object(agent_loop, "process_identity", return_value=("old", wrapper, 60)):
            self.assertEqual(agent_loop.job_state(job), ("running", None))
            self.assertEqual(agent_loop.job_state({**job, "pid": os.getpid(), "managed": True,
                                                  "lease": str(self.root / "released.lock")}), ("gone", None))

    def test_owned_background_job_and_children_stop_with_the_run(self):
        agent_loop.loop_register(self.wt, "build", module="WATER", agent_worktree=str(self.wt.resolve()))
        env = {**os.environ, "ORCHESTRATE_ROLE": "build"}
        done = self.root / "escaped"
        prompt = f"echo started; (sleep 20; touch {shlex.quote(str(done))}) & wait"
        launched = subprocess.run([sys.executable, str(agent_loop.LOOP), "background", "--worktree", str(self.wt),
                                   "--timeout", "60", "--", prompt], env=env, text=True, capture_output=True, check=True)
        job, = agent_loop.job_rows(self.wt)
        self.assertEqual(job["owner_pid"], os.getpid(), launched.stdout)
        self.assertEqual(agent_loop.job_state(job), ("running", None))
        after_sleep = {**job, "started_s": time.time() - 24 * 3600}
        self.assertEqual(agent_loop.job_state(after_sleep), ("running", None))
        deadline = time.monotonic() + 4
        while "started" not in agent_loop.job_tail(job["log"]) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertIn("started", agent_loop.job_tail(job["log"]))
        self.assertIn(f"background job {job['id']}", self.other_work())
        agent_loop.loop_end()
        self.assertEqual(agent_loop.job_state(job), ("exited", 130))
        self.assertFalse(done.exists())

    def test_visible_job_started_in_a_symlinked_subdirectory_belongs_to_the_run(self):
        os.environ.pop("ORCHESTRATE_ROLE", None)
        agent_loop.loop_register(self.wt, "build", module="WATER", agent_worktree=str(self.wt.resolve()),
                                 path="visible", turn_started_at=time.time())
        subdir = self.wt / "subdir"
        subdir.mkdir()
        alias = self.root / "alias"
        alias.symlink_to(subdir)
        subprocess.run([sys.executable, str(agent_loop.LOOP), "background", "--worktree", str(alias),
                        "--", "sleep 20"], check=True, capture_output=True)
        job, = agent_loop.worktree_jobs(self.wt)
        self.assertEqual(job["worktree"], str(subdir.resolve()))
        self.assertEqual(job["owner_pid"], os.getpid())
        self.assertNotIn("timeout_s", job)
        self.assertEqual(agent_loop.job_state(job), ("running", None))
        agent_loop.loop_end()
        self.assertEqual(agent_loop.job_state(job), ("exited", 130))

    def test_an_explicit_timeout_is_published_by_the_wrapper(self):
        subprocess.run([sys.executable, str(agent_loop.LOOP), "background", "--worktree", str(self.wt),
                        "--timeout", "0.1", "--", "sleep 20"], check=True, capture_output=True)
        job, = agent_loop.job_rows(self.wt)
        deadline = time.monotonic() + 5
        while agent_loop.job_state(job)[0] == "running" and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(agent_loop.job_state(job), ("exited", 124))

    def test_an_owned_job_stops_after_its_run_dies_without_cleanup(self):
        subprocess.run([sys.executable, "-c", """
import os
import subprocess
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import agent_loop as loop
repo = Path(sys.argv[2])
loop.loop_register(repo, 'build', agent_worktree=str(repo.resolve()))
subprocess.run([sys.executable, str(loop.LOOP), 'background', '--worktree', str(repo), '--', 'sleep 20'],
               env={**os.environ, 'ORCHESTRATE_ROLE': 'build'}, check=True, capture_output=True)
os._exit(0)
""", str(agent_loop.LOOP.parent), str(self.wt)], check=True)
        job, = agent_loop.job_rows(self.wt)
        deadline = time.monotonic() + 5
        while agent_loop.job_state(job)[0] == "running" and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(agent_loop.job_state(job), ("exited", 130))

    def other_work(self):
        with mock.patch.object(agent_loop.os, "getpid", return_value=os.getpid() + 1):
            return agent_loop.agents_working(self.wt)


class Machine(Repo):
    def cli(self, command, *args):
        return subprocess.run([sys.executable, str(agent_loop.LOOP), command, "--worktree", str(self.wt), *args],
                              capture_output=True, text=True, check=True).stdout

    def setting(self, label, value):
        profile = self.wt / "ORCHESTRATE.md"
        profile.write_text(profile.read_text() + f"\n- **{label}:** {value}\n")
        self.commit_all()

    def test_verify_output_is_removed_at_exit_and_the_shared_cache_survives(self):
        self.setting("Build output", ".cache")
        put(self.wt / ".gitignore", "scratch/\n")
        self.commit_all()
        cache = self.wt / ".cache" / "WATER"
        subprocess.run([sys.executable, "-c", """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import agent_loop as loop
repo = Path(sys.argv[2])
tree = loop.verify_tree(repo, 'WATER', loop.head_commit(repo))
(tree / 'scratch').mkdir()
(tree / 'scratch' / 'large-output').write_text('build output')
(tree / 'stray-test-output').write_text('another test file')
output = loop.build_output_env(tree)['ORCHESTRATE_BUILD_OUTPUT']
(Path(output) / 'cache').write_text('warm')
""", str(agent_loop.LOOP.parent), str(self.wt)], check=True)
        self.assertFalse((agent_loop.loop_dir(self.wt) / "verify" / "WATER").exists())
        self.assertEqual((cache / "cache").read_text(), "warm")

    def test_cleanup_can_remove_an_owned_checkout_without_evidence_consent(self):
        disposable = agent_loop.loop_dir(self.wt) / "verify" / "WATER"
        self.git("worktree", "add", "--detach", str(disposable))
        put(disposable / "scratch", "test output")
        evidence = self.evidence("WATER/WP1-scratch")
        put(evidence / "unfinished", "take")
        out = self.cli("cleanup", "--apply", "--json")
        self.assertIn('"REMOVED"', out)
        self.assertFalse(disposable.exists())
        self.assertTrue(evidence.exists())

    def test_idle_pruning_keeps_live_and_tracked_work_and_skips_a_read_only_leftover(self):
        root = agent_loop.loop_dir(self.wt) / "verify"
        live, edited, stale, stuck = (root / name for name in ("LIVE", "EDITED", "STALE", "STUCK"))
        for path in (live, edited, stale):
            self.git("worktree", "add", "--detach", str(path))
            put(path / "scratch", "test output")
        put(edited / "ORCHESTRATE.md", "tracked change")
        put(stuck / "leftover", "read-only output")
        real_rmtree = agent_loop.shutil.rmtree

        def remove(path, *args, **kwargs):
            if Path(path) == stuck:
                raise PermissionError("read-only leftover")
            return real_rmtree(path, *args, **kwargs)

        lock, _ = agent_loop.tree_marks(live)
        with lock.open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_SH)
            prof = agent_loop.profile(self.wt)
            _, kept = agent_loop.cleanup_found(self.wt, prof, ["checkouts"], float("inf"))
            self.assertIn(f"{live}: a run is using it", kept)
            with mock.patch.object(agent_loop.shutil, "rmtree", side_effect=remove):
                agent_loop.verify_tree(self.wt, "fresh", agent_loop.head_commit(self.wt))
            self.assertTrue(live.exists())
            self.assertTrue(edited.exists())
            self.assertFalse(stale.exists())
            self.assertTrue(stuck.exists())

    def test_retention_uses_exact_consent_and_leaves_open_work_alone(self):
        self.setting("Done evidence retention", "0s")
        self.ready_for_review()
        self.assertEqual(self.review()["verdict"], "PASS")
        finished, open_work = self.evidence("WATER/WP1-scratch"), self.evidence("WATER/WP2-scratch")
        put(finished / "target.bin", "recreatable")
        put(open_work / "target.bin", "still needed")
        prof = agent_loop.profile(self.wt)
        ref, proj = agent_loop.read_project(self.wt, prof)
        self.assertEqual(agent_loop.prune_done_evidence(self.wt, prof, ref, proj), [])
        scope = prof["done_evidence_scope"]
        self.cli("human", "consent", "--id", "retention-other", "--kind", "cleanup", "--scope", "done-captures",
                 "--said", "Clear done captures only.")
        self.assertEqual(agent_loop.prune_done_evidence(self.wt, prof, ref, proj), [])
        self.cli("human", "consent", "--id", "retention", "--kind", "cleanup", "--scope", scope,
                 "--said", "Clear evidence of done work as soon as it is done.")
        self.assertIn(str(finished), agent_loop.prune_done_evidence(self.wt, prof, ref, proj))
        self.assertTrue(open_work.exists())
        self.cli("human", "withdraw", "--id", "retention", "--said", "Keep it.")
        put(finished / "target.bin", "keep this")
        self.assertEqual(agent_loop.prune_done_evidence(self.wt, prof, ref, proj), [])
        self.assertTrue(finished.exists())

    def test_display_wakes_before_accepting_a_builder_access_block(self):
        marker = shlex.quote(str(self.root / "awake"))
        self.setting("Display wake", f"echo awake > {marker}")
        self.setting("Access check", f"test -s {marker}")
        os.environ.update(FAKE_PASS="0", FAKE_REPLY="BLOCKED needs_access: capture failed")
        result = self.run_loop()
        self.assertEqual((result["result"], result["reason"]), ("BLOCKED", "needs_access"), result)
        self.assertEqual([x["exit"] for x in result["access_probe"].values()], [0, 0])
        self.assertTrue(result["next"]["command"].startswith("ORCHESTRATE_VISIBLE=1 "))
        self.assertIn("what the user said", self.calls()[-1]["argv"][-1])

    def test_a_headless_review_with_a_passing_probe_still_offers_a_visible_review(self):
        self.setting("Access check", "true")
        commit = self.ready_for_review()
        os.environ["FAKE_REVIEW"] = "needs_access"
        result = self.review(commit=commit)
        self.assertEqual((result["result"], result["reason"], result["merged"]), ("BLOCKED", "needs_access", False))
        self.assertEqual(result["access_probe"]["access_check"]["exit"], 0)
        self.assertTrue(result["next"]["command"].startswith("ORCHESTRATE_VISIBLE=1 "))
        with mock.patch.object(agent_loop, "visible_unavailable", return_value=None), \
                mock.patch.object(agent_loop, "codex_visible_turn",
                                  return_value=(0, "review-session", "BLOCKED needs_access: capture failed", "", None)):
            visible = self.review(commit=commit)
        self.assertEqual((visible["result"], visible["reason"], visible["merged"]), ("BLOCKED", "needs_context", False))
        self.assertTrue(visible["next"]["command"].startswith("ORCHESTRATE_VISIBLE=1 "))

    def lock_command(self, *args):
        return [sys.executable, str(agent_loop.LOOP), "lock", "--worktree", str(self.wt), "quiet", *args]

    def test_a_saved_quiet_block_reopens_without_claiming_the_window(self):
        os.environ.update(FAKE_PASS="0", FAKE_REPLY="BLOCKED needs_quiet: noisy timing")
        blocked = self.run_loop()
        self.assertEqual(blocked["reason"], "needs_quiet", blocked)
        self.assertIn("--quiet", blocked["next"]["command"])
        self.assertIn("lock quiet", blocked["next"]["why"])
        self.cli("builders", "--set", "0", "--why", "pause new builders")
        self.assertEqual(self.run_loop(quiet=True, work_package="WP1")["result"], "REFUSED")
        self.assertEqual(self.read_done()["work_packages"][0]["status"], "blocked")
        self.cli("builders", "--clear")
        os.environ.pop("FAKE_REPLY")
        os.environ["FAKE_PASS"] = "1"
        err = io.StringIO()
        with mock.patch.object(agent_loop, "agents_working") as working, contextlib.redirect_stderr(err):
            result = self.run_loop(quiet=True, quiet_max="0.5s", work_package="WP1")
        self.assertEqual(result["result"], "READY_FOR_REVIEW", result)
        self.assertIn("--quiet-max no longer", err.getvalue())
        working.assert_not_called()
        self.assertIn("retry the measurement with `lock quiet`", self.prompt(self.calls()[-1]))

    def test_alone_describes_the_proof_and_respects_the_builder_limit(self):
        self.write_done([{**work_package("WP1", "not_started", ["open"]), "alone": True}])
        self.commit_all()
        self.cli("builders", "--set", "0", "--why", "pause new builders")
        self.assertEqual(self.run_loop()["result"], "REFUSED")
        self.cli("builders", "--clear")
        with mock.patch.object(agent_loop, "agents_working") as working:
            result = self.run_loop()
        self.assertEqual(result["result"], "READY_FOR_REVIEW", result)
        working.assert_not_called()
        prompt = self.prompt(self.calls()[0])
        self.assertIn("This work package's proof needs quiet measurements", prompt)
        self.assertIn("lock quiet -- COMMAND", prompt)

    def test_the_drain_is_bounded_and_a_timeout_releases_without_measuring(self):
        command = ["touch", str(self.root / "sample")]
        err = io.StringIO()
        with mock.patch.object(agent_loop, "agents_working", return_value=["review SKY WP7"]), \
                contextlib.redirect_stderr(err):
            code = agent_loop.run_quiet_command(self.wt, command, 0.05, 2)
        self.assertEqual(code, 124)
        self.assertIn("review SKY WP7", err.getvalue())
        self.assertFalse((self.root / "sample").exists())
        self.assertFalse((agent_loop.loop_dir(self.wt) / agent_loop.QUIET_FILE).exists())
        with mock.patch.object(agent_loop, "agents_working", return_value=[]):
            self.assertEqual(agent_loop.run_quiet_command(self.wt, command, 5, 2), 0)
        rows = [json.loads(l) for l in (agent_loop.loop_dir(self.wt) / agent_loop.LOCKS_FILE).read_text().splitlines()]
        quiet = [r for r in rows if r["lock"] == "quiet"]
        self.assertEqual([(r.get("exit"), r.get("stopped")) for r in quiet], [(124, "never_started"), (0, None)])

    def test_no_window_is_drained_for_a_main_check_that_outlasts_the_wait(self):
        folder = agent_loop.loop_dir(self.wt) / agent_loop.MAIN_CHECKS_DIR / "long-tests"
        (folder / "runs").mkdir(parents=True)
        agent_loop.write_atomic(folder / "runs" / "1-abc.json", {"attempts": [{"exit": 0, "seconds": 3600}]})
        command = ["touch", str(self.root / "sample")]
        flight = {"state": "bisecting", "started_s": time.time() - 600, "pid": 1}
        err = io.StringIO()
        with mock.patch.object(agent_loop, "main_check_flight", return_value=flight), \
                mock.patch.object(agent_loop, "agents_working") as working, contextlib.redirect_stderr(err):
            self.assertEqual(agent_loop.run_quiet_command(self.wt, command, 120, 2), 75)
        working.assert_not_called()
        self.assertIn("main-branch check long-tests (bisecting", err.getvalue())
        self.assertFalse((agent_loop.loop_dir(self.wt) / agent_loop.QUIET_FILE).exists())
        flight["started_s"] = time.time() - 3550  # nearly done: the drain waits for it
        with mock.patch.object(agent_loop, "main_check_flight", return_value=flight), \
                mock.patch.object(agent_loop, "agents_working", return_value=[]):
            self.assertEqual(agent_loop.run_quiet_command(self.wt, command, 120, 2), 0)

    def test_a_builder_with_no_turn_running_gets_no_quiet_window(self):
        # A builder's background script can ask after its run's turn was stopped; that window would hold every other
        # builder back with nothing to end it.
        done = self.root / "sample"
        with mock.patch.dict(os.environ, {"ORCHESTRATE_ROLE": "build"}), \
                mock.patch.object(agent_loop, "checkout_run", return_value=None):
            self.assertEqual(agent_loop.run_quiet_command(self.wt, ["touch", str(done)], 5, 2), 75)
        self.assertFalse(done.exists())
        self.assertFalse((agent_loop.loop_dir(self.wt) / agent_loop.QUIET_FILE).exists())

    def test_quiet_claims_use_the_lease_even_when_the_process_table_is_unavailable(self):
        path = agent_loop.loop_dir(self.wt) / agent_loop.QUIET_FILE
        claim = {"pid": os.getpid() + 1, "id": "test window", "lease": True}
        agent_loop.write_atomic(path, claim)
        with mock.patch.object(agent_loop, "process_identity", return_value=None), \
                mock.patch.object(agent_loop, "pid_alive", return_value=True):
            with agent_loop.file_lock(path.with_suffix(".lease")):
                self.assertEqual(agent_loop.quiet_claim(self.wt), claim)
            self.assertIsNone(agent_loop.quiet_claim(self.wt), "the PID may have been reused after the lease ended")

    def test_a_malformed_quiet_wait_is_rejected_before_claiming_the_window(self):
        done = self.root / "sample"
        started = subprocess.run(self.lock_command("--wait", "..s", "--", "touch", str(done)),
                                 capture_output=True, text=True, timeout=5)
        self.assertIn("--wait takes a positive duration", started.stderr)
        self.assertFalse(done.exists())

    def test_the_hold_limit_starts_after_drain_and_failed_commands_release(self):
        self.setting("Lock hold limit", "0.5 seconds")
        # This unowned job also drains even though it has no agent role and does not run merge.
        drained = shlex.quote(str(self.root / "job-done"))
        self.cli("background", "--", "sh", "-c", f"sleep 3; touch {drained}")
        sample = self.root / "sample"
        ended = subprocess.run(self.lock_command("--wait", "10s", "--", "sh", "-c",
                               f"test -e {drained} || exit 5; touch {shlex.quote(str(sample))}; sleep 20"),
                               capture_output=True, text=True, timeout=16)
        self.assertTrue(sample.exists(), ended.stderr)
        self.assertEqual(ended.returncode, 124, ended.stderr)
        self.assertIn("this project's hold limit", ended.stderr)
        crashed = subprocess.run(self.lock_command("--", "sh", "-c", "exit 7"), capture_output=True, timeout=5)
        self.assertEqual(crashed.returncode, 7, crashed.stderr)
        self.assertIsNone(agent_loop.quiet_claim(self.wt))

    def test_a_builder_measures_then_other_work_resumes_while_it_builds(self):
        self.write_done([{**work_package("WP1", "not_started", ["open"]), "alone": True}], module="SKY")
        self.write_done([work_package("WP1", "not_started", ["open"])], module="CLOUD")
        self.commit_all()
        self.setting("Main-branch check timing", f"`touch {self.root / 'checked'}`")
        sky = self.root / "sky"
        self.git("worktree", "add", "-qb", "build/sky", str(sky), "HEAD")
        env = {**os.environ, "ORCHESTRATE_CODEX": agent_loop.CODEX, "FAKE_PASS": "0",
               "FAKE_REPLY": "BLOCKED needs_context: no trace"}
        command = [sys.executable, str(agent_loop.LOOP)]
        scripts = self.root / "hosts"
        scripts.mkdir()
        slow_once = scripts / "codex-slow-once"
        slow_once.write_text('#!/bin/sh\nif [ -e "$FAKE_LOG" ]; then unset FAKE_SLEEP; fi\n'
                             f'exec {shlex.quote(agent_loop.CODEX)} "$@"\n')
        slow_once.chmod(0o755)
        measured = self.root / "measuring"
        release = self.root / "release"
        built = self.root / "building"
        finish = self.root / "finish"
        timing_host = scripts / "codex-timing"
        measure = f'touch {shlex.quote(str(measured))}; while [ ! -e {shlex.quote(str(release))} ]; do sleep .05; done'
        timing_host.write_text('#!/bin/sh\nif [ "$1" != "--version" ]; then\n'
                               f'  {shlex.join([*command, "lock", "quiet", "--wait", "45s", "--", "sh", "-c", measure])} || exit $?\n'
                               f'  touch {shlex.quote(str(built))}\n'
                               f'  while [ ! -e {shlex.quote(str(finish))} ]; do sleep .05; done\nfi\n'
                               f'exec {shlex.quote(agent_loop.CODEX)} "$@"\n')
        timing_host.chmod(0o755)

        def start(*args, **overrides):
            proc = subprocess.Popen([*command, *map(str, args)], env={**env, **overrides},
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

            def stop():
                if proc.poll() is None:
                    proc.terminate()
                    proc.communicate(timeout=45)

            self.addCleanup(stop)
            return proc

        def until(condition):
            deadline = time.monotonic() + 50
            while not condition():
                self.assertLess(time.monotonic(), deadline, "the running command did not reach its expected step")
                time.sleep(0.05)

        first = start("run", "--worktree", self.wt, "--one-step", "--module", "WATER",
                      ORCHESTRATE_CODEX=str(slow_once), FAKE_SLEEP="120")
        until(self.log.exists)
        timing = start("run", "--worktree", sky, "--one-step", "--module", "SKY",
                       ORCHESTRATE_CODEX=str(timing_host))
        until(measured.exists)
        self.assertEqual(agent_loop.quiet_claim(self.wt)["work_package"], "SKY WP1")
        competing = subprocess.run(self.lock_command("--", "false"), capture_output=True, text=True, timeout=15)
        self.assertEqual(competing.returncode, 75, competing.stderr)
        self.assertIn("SKY WP1", competing.stderr)
        bg = subprocess.run([*command, "background", "--worktree", str(self.wt), "--", "false"],
                            capture_output=True, text=True, timeout=15)
        self.assertEqual(bg.returncode, 75, bg.stderr)
        self.assertEqual(agent_loop.job_rows(self.wt), [])
        check = start("main-check", "timing", "--worktree", self.wt, "--runner", "--force")
        review = start("review", "--module", "CLOUD", "--design", "--worktree", self.wt, "--one-step")
        planner = start("plan", "--module", "PAY", "--task", "plan PAY", "--worktree", self.wt, "--one-step")
        folder = agent_loop.main_check_dir(self.wt, "timing")
        until(lambda: (agent_loop.main_check_flight(folder) or {}).get("state") == "waiting_for_quiet")
        until(lambda: {r["pid"] for r in agent_loop.live_loops(clean=False, processes=False)[0]
                       if r.get("step") == agent_loop.WAITING_FOR_QUIET} >= {review.pid, planner.pid})
        self.assertFalse((self.root / "checked").exists())
        self.assertEqual(len(self.calls()), 1)
        release.touch()
        until(built.exists)
        out, err = first.communicate(timeout=45)
        self.assertEqual(first.returncode, 0, err)
        self.assertEqual(json.loads(out.splitlines()[-1])["result"], "BLOCKED")
        out, err = check.communicate(timeout=45)
        self.assertEqual(check.returncode, 0, err)
        self.assertTrue((self.root / "checked").exists())
        self.assertIsNone(agent_loop.quiet_claim(self.wt))
        for proc in (review, planner):
            out, err = proc.communicate(timeout=45)
            self.assertNotEqual(json.loads(out.splitlines()[-1])["result"], "PAUSED", err)
        self.assertIsNone(timing.poll(), "the measuring builder is still building after releasing the window")
        finish.touch()
        out, err = timing.communicate(timeout=45)
        self.assertEqual(timing.returncode, 0, err)
        self.assertEqual(json.loads(out.splitlines()[-1])["result"], "BLOCKED")

    def test_a_long_quiet_wait_names_the_holder_and_wakes_once_per_window(self):
        self.write_done([work_package("WP1", "not_started", ["open"])], module="RAIN")
        self.commit_all()
        self.ready_for_review()
        since = {}
        prof = agent_loop.profile(self.wt)
        marker = {"pid": 42, "id": "first", "work_package": "SKY WP7"}
        with mock.patch.object(agent_loop, "quiet_claim", return_value=marker) as claim:
            look = agent_loop.watch_look(self.wt, prof, since, False)
            self.assertNotIn("quiet_wait", agent_loop.watch_signs(look))
            since["quiet_wait"]["at"] -= agent_loop.QUIET_WARN_S
            signs = agent_loop.watch_signs(agent_loop.watch_look(self.wt, prof, since, False))
            self.assertIn("SKY WP7", signs["quiet_wait"]["text"])
            self.assertIn("RAIN WP1", signs["quiet_wait"]["text"])
            self.assertIn("review WATER WP1", signs["quiet_wait"]["text"])
            told, new = agent_loop.watch_new_signs({}, signs, look["stamp"])
            self.assertIn("quiet_wait", new)
            told.update({k: sign["seen"] for k, sign in new.items()})
            self.assertEqual(agent_loop.watch_new_signs(told, signs, look["stamp"])[1], {})
            claim.return_value = None
            self.assertNotIn("quiet_wait", agent_loop.watch_signs(agent_loop.watch_look(self.wt, prof, since, False)))
            claim.return_value = {**marker, "id": "second"}
            agent_loop.watch_look(self.wt, prof, since, False)
            since["quiet_wait"]["at"] -= agent_loop.QUIET_WARN_S
            signs = agent_loop.watch_signs(agent_loop.watch_look(self.wt, prof, since, False))
            self.assertIn("quiet_wait", agent_loop.watch_new_signs(told, signs, look["stamp"])[1])

    def test_a_quiet_window_suppresses_idle_warnings_and_due_checks(self):
        marker = {"pid": 42, "work_package": "SKY WP7"}
        prof = agent_loop.profile(self.wt)
        now = time.time()
        since = {"ready_waiting": now - agent_loop.READY_IDLE_WARN_S - 1}
        with mock.patch.object(agent_loop, "quiet_claim", return_value=marker), \
                mock.patch.object(agent_loop, "main_check_spawn") as spawn:
            look = agent_loop.watch_look(self.wt, prof, since, False)
            self.assertEqual(look["free"], 0)
            self.assertFalse(any(k.startswith("ready_waiting") for k in agent_loop.watch_signs(look)))
            agent_loop.start_due_checks(self.wt, {**prof, "main_checks": {"timing": {}}}, look["tip"])
            spawn.assert_not_called()

    def test_a_held_check_starts_only_when_asked(self):
        prof = {**agent_loop.profile(self.wt), "main_checks": {"timing": {}}}
        folder = agent_loop.main_check_dir(self.wt, "timing")
        agent_loop.write_atomic(folder / agent_loop.HOLD_FILE, {"why": "the Mac is unhealthy", "at": "now"})
        with mock.patch.object(agent_loop, "main_check_spawn") as spawn, \
                mock.patch.object(agent_loop, "main_check_due", return_value=True):
            self.assertEqual(agent_loop.start_due_checks(self.wt, prof, "HEAD"), ([], []))
            self.assertEqual(agent_loop.start_due_checks(self.wt, prof, "HEAD", force=True)[0], ["timing"])
            (folder / agent_loop.HOLD_FILE).unlink()
            self.assertEqual(agent_loop.start_due_checks(self.wt, prof, "HEAD")[0], ["timing"])


class MainCheckLoad(Repo):
    def test_a_failure_from_timeouts_alone_is_judged_again_before_a_bisect(self):
        timeouts = [{"exit": 124, "cause": "timeout"}, {"exit": 124, "cause": "timeout"}]
        self.assertIn("timed out", agent_loop.bisect_doubt(timeouts))
        self.assertIsNone(agent_loop.bisect_doubt(timeouts, deferred_before=True))
        # Thrum, 13 Dec: nextest stopped one test for time under load, and the check exited 1
        slow = {"exit": 1, "diagnostics": "TIMEOUT thrum-clouds::it between_centres_gpu::anchored_bank"}
        self.assertIn("timed out", agent_loop.bisect_doubt([slow, slow]))
        failed = {"exit": 1, "diagnostics": "TIMEOUT a::slow\nFAIL [ 0.1s] a::wrong"}
        self.assertIsNone(agent_loop.bisect_doubt([failed, failed]))
        self.assertIsNone(agent_loop.bisect_doubt([{"exit": 1}, {"exit": 124, "cause": "timeout"}]))
        self.assertIsNone(agent_loop.bisect_doubt([{"exit": 1}, {"exit": 1}]))

    def test_a_deferred_failure_is_judged_again_on_the_same_tip(self):
        spec = {"command": "x", "every_s": 60}
        row = {"kind": "tip", "command": "x", "commit": "abc", "result": "fail", "started_s": time.time() - 120}
        self.assertFalse(agent_loop.main_check_due(spec, [row], None, "abc"))
        self.assertTrue(agent_loop.main_check_due(spec, [{**row, "bisect": "deferred"}], None, "abc"))

    def test_a_scheduled_check_lets_queued_builders_take_its_lock_first(self):
        prof = {**agent_loop.profile(self.wt), "main_checks": {"gpu": {"command": "x", "every_s": 3600, "locks": ["gpu"]}}}
        folder = agent_loop.main_check_dir(self.wt, "gpu")
        agent_loop.write_atomic(folder / "runs" / "1-abc.json", {"kind": "tip", "command": "x", "commit": "abc",
                                                                 "result": "pass", "started_s": time.time() - 4000})
        with mock.patch.object(agent_loop, "main_check_spawn") as spawn, \
                mock.patch.object(agent_loop, "main_check_due", return_value=True), \
                mock.patch.object(agent_loop, "lock_tickets", return_value=[{"state": "wait", "key": "b"}]):
            self.assertEqual(agent_loop.start_due_checks(self.wt, prof, "HEAD")[0], [])
            agent_loop.write_atomic(folder / "runs" / "1-abc.json", {"kind": "tip", "command": "x", "commit": "abc",
                                                                     "result": "pass", "started_s": time.time() - 8000})
            self.assertEqual(agent_loop.start_due_checks(self.wt, prof, "HEAD")[0], ["gpu"])  # overdue: no starving
            spawn.assert_called_once()


class MainCheckDiagnosis(Repo):
    def run_check(self, command):
        prof = agent_loop.profile(self.wt)
        spec = {"command": command, "every_s": 0, "gap_s": 0, "locks": [], "timeout_s": 2}
        prof["main_checks"] = {"workspace": spec}
        out = agent_loop.main_check_runner(self.wt, prof, "workspace", spec, force=True)
        self.assertIn(out["result"], ("pass", "fail", "unjudged"), out)
        return prof

    def test_old_ignored_checkout_contents_cannot_break_the_next_flight(self):
        put(self.wt / ".gitignore", "stale/\n")
        self.commit_all()
        ref = agent_loop.head_commit(self.wt)
        old = agent_loop.main_check_tree(self.wt, "workspace", ref)
        put(old / "stale" / "generated", "from an older flight")
        prof = self.run_check("test ! -e stale/generated")
        latest = agent_loop.main_check_list(self.wt, prof)[0]["latest"]
        self.assertEqual(latest["result"], "pass")
        self.assertTrue(latest["on_current_tip"])
        self.assertFalse(old.exists())

    def test_disk_and_load_failures_do_not_suggest_a_fix_planner(self):
        for command, cause, verdict in (("echo 'No space left on device' >&2; exit 1", "checkout", "fail"),
                                        ("exit 75", "load", "unjudged")):
            with self.subTest(cause=cause):
                prof = self.run_check(command)
                broken, = agent_loop.main_broken(self.wt, prof)
                self.assertEqual(agent_loop.main_check_list(self.wt, prof)[0]["latest"]["result"], verdict)
                self.assertEqual(broken["cause"], cause)
                self.assertTrue(broken["on_current_tip"])
                self.assertNotIn(" plan ", (broken["next"] or {}).get("command", ""))
                self.assertTrue(agent_loop.main_check_list(self.wt, prof)[0]["due"])

    def test_a_repeatable_timeout_is_bisected(self):
        command = "if test -f hangs; then exit 124; fi"
        self.run_check(command)
        put(self.wt / "hangs", "the regression")
        self.commit_all()
        prof = self.run_check(command)
        latest = agent_loop.main_check_list(self.wt, prof)[0]["latest"]
        self.assertEqual(latest["bisect"], "deferred")  # one timed-out run may be the machine
        self.assertTrue(agent_loop.main_check_list(self.wt, prof)[0]["due"])
        prof = self.run_check(command)
        latest = agent_loop.main_check_list(self.wt, prof)[0]["latest"]
        self.assertEqual((latest["result"], latest["cause"], latest["attempts"]), ("fail", "regression", 2))
        self.assertEqual(latest["culprit"]["commit"], agent_loop.head_commit(self.wt))

    def test_a_repeatable_argument_list_failure_is_bisected(self):
        command = "if test -f args; then echo 'Argument list too long' >&2; exit 1; fi"
        self.run_check(command)
        put(self.wt / "args", "the regression")
        self.commit_all()
        regression = agent_loop.head_commit(self.wt)
        prof = self.run_check(command)
        row = agent_loop.main_check_list(self.wt, prof)[0]["latest"]
        self.assertEqual((row["result"], row["cause"], row["culprit"]["commit"]),
                         ("fail", "regression", regression))
        broken, = agent_loop.main_broken(self.wt, prof)
        self.assertIn(" plan ", broken["next"]["command"])

    def test_a_reproducible_failure_on_the_merge_base_is_never_reported_as_a_pass(self):
        tree = agent_loop.verify_tree(self.wt, "merge-test", agent_loop.head_commit(self.wt))
        ref = agent_loop.head_commit(self.wt)
        prof = agent_loop.profile(self.wt)
        for command, expected in (("exit 124", None),
                                  ("echo 'Argument list too long' >&2; exit 1", None),
                                  ("echo 'Disk quota exceeded' >&2; exit 1", "checkout")):
            with self.subTest(command=command):
                runs = []
                prof["test_command"] = command
                broken = agent_loop.broken_base(tree, prof, ref, runs)
                self.assertIsNotNone(broken)
                self.assertGreaterEqual(len(runs), 2)
                self.assertEqual(broken.get("cause"), expected)
                next_step = agent_loop.main_broken_next(self.wt, prof, broken)
                self.assertEqual(" plan " in (next_step["command"] or ""), expected is None)

    def test_an_old_regression_needs_a_current_verdict_before_a_planner(self):
        command = "test ! -f broken"
        self.run_check(command)
        put(self.wt / "broken", "the regression")
        self.commit_all()
        prof = self.run_check(command)
        broken, = agent_loop.main_broken(self.wt, prof)
        self.assertEqual(broken["cause"], "regression")
        self.assertIn(" plan ", broken["next"]["command"])
        self.assertIn("before the first unfinished work package", broken["next"]["command"])
        self.git("rm", "-q", "broken")
        self.commit_all()
        stale, = agent_loop.main_broken(self.wt, prof)
        self.assertFalse(stale["on_current_tip"])
        self.assertIsNone(stale["next"])  # the check's next scheduled run judges the current tip
        self.assertIn("next scheduled run", stale["text"])
        self.run_check(command)
        self.assertEqual(agent_loop.main_broken(self.wt, prof), [])


class RunRecordsFromProjectTests(Repo):
    def test_a_run_record_without_its_start_time_counts_as_work_and_does_not_crash(self):
        # Thrum's own tests drive the script with a faked run record that has no started_at.
        record = {"pid": os.getpid() + 1, "role": "review", "module": "WATER", "work_package": "WP2"}
        with mock.patch.object(agent_loop, "live_loops", return_value=([record], [])):
            self.assertEqual(agent_loop.agents_working(self.wt), ["review WATER WP2"])
