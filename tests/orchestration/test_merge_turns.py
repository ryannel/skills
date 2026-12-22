"""Fair merge turns retain their evidence and survive changes in driver and main."""
import json
import fcntl
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_agent_loop as existing
from support import agent_loop, Repo, put


class MergeTurns(Repo):
    use_test_command = existing.MergeQueue.use_test_command
    builder = existing.MergeQueue.builder
    enqueue = existing.MergeQueue.enqueue
    landed = existing.MergeQueue.landed

    def turn(self):
        return agent_loop.turn_queue(self.wt)

    def result(self, name):
        return agent_loop.read_json_file(agent_loop.queue_folder(self.wt) / f"{name}.result")

    def finish(self, name):
        for _ in range(60):
            if self.result(name):
                return self.result(name)
            self.turn()
        self.fail(f"no result for {name}")

    def test_arrival_during_failed_group_gets_a_turn_before_its_retry(self):
        self.use_test_command("test ! -f bad")
        self.enqueue("a", "bad")
        self.enqueue("b", "b.txt")
        self.turn()
        self.enqueue("c", "c.txt")
        self.turn()
        self.assertTrue(self.result("c")["ok"])
        self.assertIsNone(self.result("a"))
        self.assertTrue(self.landed("c.txt"))
        self.assertFalse(self.landed("bad"))

    def test_passing_split_is_acknowledged_before_bad_sibling(self):
        self.use_test_command("test ! -f bad")
        self.enqueue("a", "a.txt")
        self.enqueue("b", "bad")
        self.assertTrue(self.finish("a")["ok"])
        self.assertIsNone(self.result("b"))
        self.assertTrue(self.finish("b")["rejected"])

    def test_stale_failure_hints_reduce_ordered_diagnosis_without_becoming_proof(self):
        count = self.root / "checks"
        self.use_test_command(f"echo check >> {count}; test ! -f bad")
        for name, file in (("a", "a.txt"), ("b", "bad"), ("c", "c.txt")):
            self.enqueue(name, file)
        self.turn()
        self.enqueue("later", "later.txt")
        self.turn()
        self.assertTrue(self.result("later")["ok"])
        for name in ("a", "b", "c"):
            self.finish(name)
        self.assertTrue(self.result("a")["ok"])
        self.assertTrue(self.result("c")["ok"])
        self.assertTrue(self.result("b")["rejected"])
        self.assertLessEqual(len(count.read_text().splitlines()), 8)
        self.assertFalse(self.landed("bad"))

    def test_transient_group_keeps_its_retry_and_stale_hints_do_not_invent_a_flake(self):
        flag = self.root / "first"
        self.use_test_command(f"test -f {flag} || (touch {flag}; exit 1)")
        self.enqueue("a", "a.txt")
        self.enqueue("b", "b.txt")
        self.assertTrue(self.finish("a")["flaky"])
        self.assertTrue(self.result("b")["flaky"])
        flag.unlink()
        self.enqueue("c", "c.txt")
        self.enqueue("d", "d.txt")
        self.turn()
        self.enqueue("later", "later.txt")
        self.turn()
        self.assertTrue(self.result("later")["ok"])
        for name in ("c", "d"):
            result = self.finish(name)
            self.assertTrue(result["ok"])
            self.assertFalse(result.get("flaky"))

    def test_interaction_failure_is_tested_on_the_published_prefix(self):
        self.use_test_command("test ! -f a.txt || test ! -f b.txt")
        self.enqueue("a", "a.txt")
        self.enqueue("b", "b.txt")
        self.assertTrue(self.finish("a")["ok"])
        self.assertTrue(self.finish("b")["rejected"])
        self.assertTrue(self.landed("a.txt"))
        self.assertFalse(self.landed("b.txt"))

    def test_singleton_rejection_checks_proof_at_the_boundary(self):
        self.use_test_command("false")
        self.enqueue("a", "a.txt")
        self.turn()
        folder = agent_loop.queue_folder(self.wt)
        state = agent_loop.read_json_file(folder / "turns/state.json")
        task = state["tasks"][0]
        tree = agent_loop.verify_tree(self.wt, agent_loop.BATCH_TREE, task["candidate"])
        agent_loop.turn_split_or_reject(self.wt, folder, state, task, tree)
        self.assertIsNone(self.result("a"))
        self.assertEqual(task["phase"], "candidate")
        task["attempts"] *= 2
        for attempt in task["attempts"]:
            attempt["verification_context"] = {"base": "a different selection"}
        agent_loop.turn_split_or_reject(self.wt, folder, state, task, tree)
        self.assertIsNone(self.result("a"))
        self.assertEqual(task["attempts"], [])

    def test_record_lane_moves_during_check_without_repeating_the_check(self):
        self.use_test_command("true")
        self.enqueue("a", "a.txt")
        attempt = agent_loop.merge_test_attempt
        calls = []

        def record(tree, prof, runs):
            result = attempt(tree, prof, runs)
            calls.append(result)
            put(self.wt / "docs/plans/record.md", "another review")
            self.commit_all()
            return result

        with mock.patch.object(agent_loop, "merge_test_attempt", side_effect=record):
            self.assertTrue(self.finish("a")["ok"])
        self.assertEqual(len(calls), 1)
        self.assertTrue(self.landed("a.txt"))
        self.assertTrue(self.landed("docs/plans/record.md"))

    def test_main_invalidations_have_a_durable_finite_budget(self):
        self.use_test_command("false")
        self.enqueue("a", "a.txt")
        attempt = agent_loop.merge_test_attempt
        calls = []

        def move(tree, prof, runs):
            result = attempt(tree, prof, runs)
            calls.append(result)
            put(self.wt / "upstream", str(len(calls)))
            self.commit_all()
            return result

        with mock.patch.object(agent_loop, "merge_test_attempt", side_effect=move):
            result = self.finish("a")
        self.assertFalse(result["ok"])
        self.assertNotIn("rejected", result)
        self.assertNotIn("main_broken", result)
        self.assertEqual(len(calls), agent_loop.FRESHNESS_BUDGET)

    def test_a_group_main_displaced_keeps_its_turn_until_it_is_judged(self):
        count = self.root / "checks"
        # Every odd check fails, as a test that times out under load does.
        self.use_test_command(f"echo x >> {count}; test $(( $(wc -l < {count}) % 2 )) -eq 0")
        self.enqueue("a", "a.txt")
        self.turn()  # a fails once
        self.enqueue("b", "b.txt")
        self.turn()  # b arrived during a's turn, so it goes first, and lands code under a
        self.assertTrue(self.result("b")["ok"])
        self.enqueue("c", "c.txt")
        self.turn()  # a starts again on the new main, and fails once
        self.turn()
        self.assertTrue(self.result("a")["ok"], "a went behind c after main threw its check away")
        self.assertIsNone(self.result("c"))

    def test_a_passed_group_waiting_to_publish_goes_before_a_later_arrival(self):
        self.use_test_command("true")
        self.enqueue("a", "a.txt")
        attempt = agent_loop.merge_test_attempt

        def record(tree, prof, runs):
            result = attempt(tree, prof, runs)
            put(self.wt / "docs/plans/record.md", "another review")
            self.commit_all()
            return result

        with mock.patch.object(agent_loop, "merge_test_attempt", side_effect=record):
            self.turn()
        self.assertIsNone(self.result("a"))
        self.enqueue("b", "b.txt")
        self.turn()
        self.assertTrue(self.result("a")["ok"])
        self.assertIsNone(self.result("b"))

    def test_a_failed_fetch_leaves_the_requests_queued(self):
        self.use_test_command("true")
        self.enqueue("a", "a.txt")
        with mock.patch.object(agent_loop, "tip", side_effect=agent_loop.FetchError("git fetch origin main failed")):
            self.assertFalse(self.turn())
        self.assertIsNone(self.result("a"))
        self.assertTrue(self.finish("a")["ok"])

    def test_lost_push_acknowledgement_is_reconciled_without_relanding(self):
        self.use_test_command("true")
        self.enqueue("a", "a.txt")
        publish = agent_loop.publish_batch
        calls = []

        def lost(*args):
            calls.append(True)
            self.assertTrue(publish(*args)[0])
            return False, "connection lost", True

        with mock.patch.object(agent_loop, "publish_batch", side_effect=lost):
            self.assertTrue(self.finish("a")["ok"])
        self.assertEqual(len(calls), 1)

    def test_publication_recovery_precedes_dead_request_cleanup(self):
        self.use_test_command("true")
        folder = self.enqueue("a", "a.txt")
        request = agent_loop.read_json_file(folder / "a.json")
        request["module"] = "WATER"
        agent_loop.write_atomic(folder / "a.json", request)
        recover = agent_loop.turn_recover_publication

        def crash(tree, folder, state):
            if state.get("publication"):
                raise RuntimeError("crash after push")
            return recover(tree, folder, state)

        with mock.patch.object(agent_loop, "turn_recover_publication", side_effect=crash):
            with self.assertRaisesRegex(RuntimeError, "crash after push"):
                self.turn()
        self.assertTrue(self.landed("a.txt"))
        # A dead request is cleaned up, but the publication's attribution still recovers.
        request = agent_loop.read_json_file(folder / "a.json")
        request["pid"] = -1
        agent_loop.write_atomic(folder / "a.json", request)
        self.turn()
        state = agent_loop.read_json_file(folder / "turns/state.json")
        self.assertNotIn("publication", state)
        self.assertEqual(state["tasks"], [])
        self.assertTrue((agent_loop.loop_dir(self.wt) / agent_loop.LANDED_FILE).exists())

    def test_context_memo_reuses_only_the_matching_verification(self):
        count = self.root / "count"
        command = f"echo x >> {count}"
        for context, expected in ((None, False), ({"base": "a"}, False), ({"base": "a"}, True),
                                  ({"base": "b"}, False)):
            result = agent_loop.run_check(self.wt, command, None, 10, verification_context=context)
            self.assertEqual(bool(result["reused"]), expected)
        self.assertEqual(count.read_text().splitlines(), ["x"] * 3)

    def test_unknown_journal_format_does_not_change_it(self):
        folder = agent_loop.queue_folder(self.wt) / "turns"
        folder.mkdir()
        path = folder / "state.json"
        agent_loop.write_atomic(path, {"version": 999, "tasks": []})
        before = path.read_bytes()
        with self.assertRaisesRegex(RuntimeError, "unknown merge queue format"):
            self.turn()
        self.assertEqual(path.read_bytes(), before)

    def test_base_context_changes_for_code_but_not_records(self):
        prof = agent_loop.profile(self.wt)
        original = agent_loop.turn_context(self.wt, prof, "HEAD")
        put(self.wt / "docs/plans/note.md", "record")
        self.commit_all()
        self.assertEqual(original, agent_loop.turn_context(self.wt, prof, "HEAD"))
        put(self.wt / "code.txt", "code")
        self.commit_all()
        self.assertNotEqual(original, agent_loop.turn_context(self.wt, prof, "HEAD"))

    def change(self, name, **fields):
        path = agent_loop.queue_folder(self.wt) / f"{name}.json"
        agent_loop.write_atomic(path, {**agent_loop.read_json_file(path), **fields})

    def ask_again(self, name, again, **fields):
        """The request a restarted builder makes: the same commit, under a new id."""
        folder = agent_loop.queue_folder(self.wt)
        agent_loop.write_atomic(folder / f"{again}.json",
                                {**agent_loop.read_json_file(folder / f"{name}.json"), "id": again, **fields})

    def kill(self, name):
        """The process that made request `name` has ended, as a stopped builder's `merge` has."""
        ended = subprocess.Popen([sys.executable, "-c", ""])
        ended.wait()
        self.change(name, pid=ended.pid)

    def tasks(self):
        return agent_loop.read_json_file(agent_loop.queue_folder(self.wt) / "turns/state.json")["tasks"]

    def counted(self, script="true"):
        count = self.root / "checks"
        count.write_text("")
        self.use_test_command(f"echo x >> {count}; {script}")
        return lambda: len(count.read_text().splitlines())

    def during_check(self, act):
        """Runs `act` once, just after the next check ends and before its result is used."""
        attempt, acted = agent_loop.merge_test_attempt, []

        def record(tree, prof, runs):
            result = attempt(tree, prof, runs)
            if not acted:
                acted.append(True)
                act()
            return result

        return mock.patch.object(agent_loop, "merge_test_attempt", side_effect=record)

    def test_a_restarted_builders_request_lands_on_the_check_the_first_one_passed(self):
        checks = self.counted()
        self.enqueue("a", "a.txt")
        self.enqueue("b", "b.txt")

        def restart():
            self.ask_again("a", "c")
            self.kill("a")

        with self.during_check(restart):
            self.turn()
        self.assertFalse((agent_loop.queue_folder(self.wt) / "a.json").exists(), "the first request should be gone")
        self.assertTrue(self.result("c")["ok"])
        self.assertTrue(self.result("b")["ok"])
        self.assertEqual(checks(), 1)
        self.assertTrue(self.landed("a.txt"))

    def test_a_request_that_differs_doesnt_inherit_the_pass(self):
        for field, value in (("commit", None), ("check", False), ("building", {"module": "SKY", "work_package": "WP1"}),
                             ("setup", {})):
            with self.subTest(field=field):
                one = {"id": "a", "worktree": "/w", "branch": "b", "commit": "c", "check": True, "setup": {"x": 1}}
                two = {**one, "id": "c", field: value}
                task = {"requests": [one], "attempts": [{"exit": 0}]}
                agent_loop.turn_take_over({"tasks": [task]}, [two])
                self.assertEqual(task["requests"], [one])

    def test_a_pass_isnt_published_when_the_worktree_moved_with_the_restart(self):
        checks = self.counted()
        self.enqueue("a", "a.txt")
        tree = Path(agent_loop.read_json_file(agent_loop.queue_folder(self.wt) / "a.json")["worktree"])

        def restart():
            self.ask_again("a", "c")
            self.kill("a")
            put(tree / "a.txt", "not committed")

        with self.during_check(restart):
            self.turn()
        self.assertIn("uncommitted changes", self.finish("c")["detail"])
        self.assertFalse(self.landed("a.txt"))
        self.assertEqual(checks(), 1)

    def test_an_inherited_pass_is_checked_again_when_main_gained_code(self):
        checks = self.counted()
        self.enqueue("a", "a.txt")

        def restart():
            self.ask_again("a", "c")
            self.kill("a")
            put(self.wt / "upstream", "x")
            self.commit_all()

        with self.during_check(restart):
            self.turn()
        self.assertTrue(self.finish("c")["ok"])
        self.assertEqual(checks(), 2)

    def test_a_repeated_request_waits_for_the_first_ones_answer(self):
        checks = self.counted("test ! -f bad")
        self.enqueue("a", "bad")
        self.turn()
        self.ask_again("a", "b")
        self.turn()
        self.assertEqual([[r["id"] for r in t["requests"]] for t in self.tasks()], [["a"]])
        self.assertTrue(self.finish("a")["rejected"])
        self.assertEqual(self.result("b"), self.result("a"))
        self.assertEqual(checks(), 3)  # the branch twice and main once, with none for the repeat

    def test_a_restarted_builder_keeps_the_failed_attempt_and_the_order_of_a_split(self):
        checks = self.counted("test ! -f bad")
        self.enqueue("a", "bad")
        self.turn()
        self.ask_again("a", "c")
        self.kill("a")
        self.assertTrue(self.finish("c")["rejected"])
        self.assertEqual(checks(), 3)
        old = {"id": "a", "worktree": "/w", "commit": "c"}
        first, rest = {"requests": [old]}, {"requests": [], "after": ["a"]}
        agent_loop.turn_take_over({"tasks": [first, rest]}, [{**old, "id": "d"}])
        self.assertEqual((first["requests"][0]["id"], rest["after"]), ("d", ["d"]))

    def test_a_check_that_died_with_its_driver_runs_again_in_its_place(self):
        checks = self.counted()
        self.enqueue("a", "a.txt")
        with mock.patch.object(agent_loop, "merge_test_attempt", side_effect=RuntimeError("the driver was stopped")):
            with self.assertRaisesRegex(RuntimeError, "driver was stopped"):
                self.turn()
        self.ask_again("a", "c")
        self.kill("a")
        arrived = self.tasks()[0]["arrived"]
        with mock.patch.object(agent_loop, "turn_advance") as advance:
            self.turn()
        self.assertEqual(advance.call_args.args[4]["arrived"], arrived)
        self.assertTrue(self.finish("c")["ok"])
        self.assertEqual(checks(), 1)

    def stop_driver(self):
        """A turn whose process stops during the check."""
        with mock.patch.object(agent_loop, "merge_test_attempt", side_effect=RuntimeError("stopped")):
            with self.assertRaisesRegex(RuntimeError, "stopped"):
                self.turn()

    def test_a_group_keeps_its_place_when_the_process_running_its_check_stops(self):
        checks = self.counted()
        for name in "abc":
            self.enqueue(name, f"{name}.txt")
        self.stop_driver()
        self.kill("a")  # a's builder ran the check, and was stopped
        self.enqueue("later", "later.txt")
        self.turn()
        self.assertEqual([self.result(n) and self.result(n)["ok"] for n in ("b", "c", "later")], [True, True, None])
        self.assertFalse(self.landed("a.txt"))
        self.assertEqual(checks(), 1)

    def test_a_failure_before_the_process_stopped_still_counts(self):
        checks = self.counted("test ! -f bad")
        self.enqueue("a", "bad")
        self.turn()
        self.stop_driver()
        self.assertTrue(self.finish("a")["rejected"])
        self.assertEqual(checks(), 3)  # the branch twice and main once

    def test_a_check_that_keeps_stopping_its_process_ends_unjudged(self):
        self.counted()
        self.enqueue("a", "a.txt")
        for _ in range(agent_loop.DRIVER_STOPS):
            self.stop_driver()
        self.assertIn("stopped during it 3 times", self.finish("a")["detail"])
        self.assertFalse(self.landed("a.txt"))

    def test_a_builders_turn_isnt_stopped_while_its_merge_is_queued(self):
        folder = self.enqueue("a", "a.txt")
        tree = Path(agent_loop.read_json_file(folder / "a.json")["worktree"])
        self.assertTrue(agent_loop.merge_waiting(tree))
        self.assertFalse(agent_loop.merge_waiting(self.wt), "another worktree's merge")
        seen = {}

        def turn(args, cwd, timeout_s, **kw):
            seen[len(seen)] = kw.get("uncounted")
            return 0, "", ""
        prof = agent_loop.profile(self.wt)
        with mock.patch.object(agent_loop, "run_proc", side_effect=turn):
            agent_loop.run_turn("claude", prof, "m", "medium", tree, "go", None, 30, "build")
            agent_loop.run_turn("claude", prof, "m", "medium", tree, "go", None, 30, "review")
        self.assertTrue(seen[0]())
        self.assertIsNone(seen[1])
        agent_loop.write_atomic(folder / "a.result", {"ok": True})
        self.assertFalse(seen[0](), "it has its answer")
        (folder / "a.result").unlink()
        self.kill("a")
        self.assertFalse(seen[0](), "its process has ended")

    def test_a_quiet_window_leaves_a_turn_whose_tool_calls_the_script_cant_see_while_its_merge_is_queued(self):
        folder = self.enqueue("a", "a.txt")
        tree = Path(agent_loop.read_json_file(folder / "a.json")["worktree"])
        stops = []

        def turn(args, cwd, timeout_s, **kw):
            stops.append(kw["stop"])
            return 0, "said", ""
        prof = agent_loop.profile(self.wt)
        with mock.patch.dict(agent_loop.LIVE, {"pid": os.getpid(), "started_at": 1.0}), \
                mock.patch.object(agent_loop, "loop_note"), \
                mock.patch.object(agent_loop, "quiet_for_builder", return_value={"pid": 1}), \
                mock.patch.object(agent_loop, "run_proc", side_effect=turn):
            for host in ("antigravity", "claude"):
                agent_loop.run_turn(host, prof, "m", "medium", tree, "go", None, 30, "build")
            self.assertFalse(stops[0](), "stopping it would take its merge out of the queue")
            self.assertTrue(stops[1](), "it has no tool call open, so its merge is a background job")
            agent_loop.write_atomic(folder / "a.result", {"ok": True})
            self.assertTrue(stops[0](), "the merge has its answer")

    def test_all_reset_paths_respect_a_surviving_attempt(self):
        base = agent_loop.head_commit(self.wt)
        batch = agent_loop.verify_tree(self.wt, agent_loop.BATCH_TREE, base)
        scheduled = agent_loop.main_check_tree(self.wt, "fixture", base)
        put(self.wt / "new-code", "new")
        self.commit_all()
        tip = agent_loop.head_commit(self.wt)
        for tree in (batch, scheduled):
            lease_path = Path(agent_loop.verification_tree_env(tree)["ORCHESTRATE_ATTEMPT_LEASE"])
            with lease_path.open("a+") as lease:
                fcntl.flock(lease, fcntl.LOCK_SH)
                with self.assertRaises(agent_loop.TipError):
                    if tree == batch:
                        agent_loop.verify_tree(self.wt, agent_loop.BATCH_TREE, tip)
                    else:
                        agent_loop.main_check_tree(self.wt, "fixture", tip)
                self.assertFalse(agent_loop.remove_detached_checkout(self.wt, tree))
                self.assertEqual(agent_loop.head_commit(tree), base)
                if tree == scheduled:
                    result = agent_loop.main_check_attempt(tree, tip, {}, tree.parent)
                    self.assertEqual(result["exit"], 75)
        self.assertEqual(agent_loop.head_commit(agent_loop.verify_tree(self.wt, agent_loop.BATCH_TREE, tip)), tip)

    def test_setup_failure_does_not_attribute_a_main_regression(self):
        self.use_test_command("false")
        self.enqueue("a", "a.txt")
        failure = {"exit": 1, "out": "", "err": "setup failed", "problem": "setup failed", "cause": None}
        with mock.patch.object(agent_loop, "merge_test_attempt", return_value=failure):
            result = self.finish("a")
        self.assertEqual(result["main_broken"]["cause"], "checkout")
        self.assertNotIn("rejected", result)

    def test_published_prefix_changes_selection_even_with_identical_candidate_files(self):
        self.use_test_command("changed=$(git diff --name-only origin/main HEAD); "
                              "if echo \"$changed\" | grep -qx a.txt && echo \"$changed\" | grep -qx bad; "
                              "then exit 1; fi")
        self.enqueue("a", "a.txt")
        self.enqueue("b", "bad")
        self.assertTrue(self.finish("a")["ok"])
        # AB failed when both paths were selected. On A's published base only B is selected;
        # neither AB's old failures nor A's earlier pass can stand in for the new command context.
        self.assertTrue(self.finish("b")["ok"])


class VerificationLifetime(unittest.TestCase):
    def run_script(self, text, timeout=1, wait=1):
        return agent_loop.run_verification([sys.executable, "-c", text], None, timeout, wait)

    def status_script(self, delay, execute):
        return f'''
import json, os, time
from pathlib import Path
p=Path(os.environ['ORCHESTRATE_CHECK_STATUS'])
s={{'token':os.environ['ORCHESTRATE_CHECK_TOKEN'], 'phase':'waiting', 'waiting_at':time.monotonic()}}
def write():
 t=p.with_suffix('.tmp'); t.write_text(json.dumps(s)); os.replace(t,p)
write()
time.sleep({delay})
s.update(phase='executing', executing_at=time.monotonic()); write()
time.sleep({execute})
'''

    def test_admission_wait_is_not_an_execution_failure(self):
        attempts = []
        for _ in range(2):
            code, out, err = self.run_script(self.status_script(1, 0), timeout=2, wait=.15)
            self.assertEqual(code, 75, err)
            attempts.append({"exit": code, "cause": agent_loop.check_infrastructure(code, out + err)})
        self.assertEqual(agent_loop.main_check_verdict(attempts)[0], "unjudged")

    def test_wait_does_not_spend_the_execution_allowance(self):
        code, _, err = self.run_script(self.status_script(1.2, .05), timeout=1, wait=2)
        self.assertEqual(code, 0, err)

    def test_executing_timeout_and_legacy_timeout_still_fail(self):
        for text in (self.status_script(.05, 2), "import time; time.sleep(2)"):
            code, _, err = self.run_script(text, timeout=.2)
            self.assertEqual(code, 124, err)

    def test_bad_status_cannot_manufacture_a_pass(self):
        text = self.status_script(0, 0).replace("os.environ['ORCHESTRATE_CHECK_TOKEN']", "'stale'")
        self.assertEqual(self.run_script(text)[0], 75)

    def test_nonzero_exit_while_waiting_does_not_count_as_test_failure(self):
        text = self.status_script(0, 0).split("s.update(phase=")[0] + "raise SystemExit(1)"
        self.assertEqual(self.run_script(text)[0], 75)

    def test_normal_exit_drains_same_group_children_even_if_they_close_fds(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "late"
            child = f"import time; from pathlib import Path; time.sleep(.4); Path({str(output)!r}).touch()"
            text = f"import subprocess,sys; subprocess.Popen([sys.executable,'-c',{child!r}],close_fds=True)"
            self.assertEqual(self.run_script(text)[0], 0)
            time.sleep(.6)
            self.assertFalse(output.exists())

    def test_a_stopped_check_stops_tests_in_groups_of_their_own(self):
        with tempfile.TemporaryDirectory() as folder:
            noted = Path(folder) / "pid"
            child = "import time; time.sleep(30)"
            text = (f"import subprocess,sys,time; from pathlib import Path; "
                    f"p=subprocess.Popen([sys.executable,'-c',{child!r}], start_new_session=True); "
                    f"Path({str(noted)!r}).write_text(str(p.pid)); time.sleep(30)")
            self.assertEqual(self.run_script(text, timeout=1)[0], 124)
            pid = int(noted.read_text())
            for _ in range(50):
                if subprocess.run(["ps", "-p", str(pid), "-o", "stat="], capture_output=True, text=True
                                  ).stdout.strip()[:1] in ("", "Z"):
                    break
                time.sleep(.1)
            else:
                self.fail("the check's test in its own group outlived the stop")

    def test_detached_child_holds_candidate_until_it_finishes(self):
        child = "import time; time.sleep(.35)"
        text = ("import os,subprocess,sys; "
                f"subprocess.Popen([sys.executable,'-c',{child!r}], start_new_session=True, "
                "pass_fds=(int(os.environ['ORCHESTRATE_ATTEMPT_FD']),))")
        start = time.monotonic()
        self.assertEqual(self.run_script(text)[0], 0)
        self.assertGreater(time.monotonic() - start, .3)
