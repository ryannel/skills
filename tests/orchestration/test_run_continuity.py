"""Run handoffs through real repositories and fake hosts."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

from support import Repo, agent_loop, put, work_package


class Continuity(Repo):
    def command(self, *args, **env):
        return subprocess.Popen([sys.executable, str(agent_loop.LOOP), *map(str, args)], cwd=self.wt,
                                env={**os.environ, "ORCHESTRATE_CODEX": agent_loop.CODEX, "ORCHESTRATE_CLAUDE": agent_loop.CLAUDE, **env}, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def answer(self, proc):
        out, err = proc.communicate(timeout=45)
        self.assertIn(proc.returncode, (0, 1, 2), err)
        return json.loads(out.strip().splitlines()[-1])

    def start(self, *args, **env):
        proc = self.command(*args, **env)
        self.addCleanup(self.stop, proc)
        return proc

    def stop(self, proc):
        if proc.poll() is None:
            proc.terminate()
            proc.communicate(timeout=20)

    def until(self, condition):
        until = time.monotonic() + 15
        while not condition():
            self.assertLess(time.monotonic(), until, "the running command did not reach its expected step")
            time.sleep(.025)

    def builder(self, name="build/water", ref="origin/main", folder="builder"):
        branch = (self.root / folder).resolve()
        self.git("worktree", "add", "-q", "-b", name, str(branch), ref)
        return branch

    def test_a_status_main_gained_as_the_run_started_isnt_blamed_on_the_builder(self):
        def pay(status, ready=()):
            self.write_done([work_package("WP1", status, ["pass"])], module="PAY", ready=ready)
            self.commit_all()
        pay("in_progress")
        builder = self.builder()
        put(builder / "src.txt", "the builder's work")
        self.git("add", "-A", where=builder)
        self.git("commit", "-qm", "WATER WP1: start", where=builder)
        catch_up, prompts = agent_loop.catch_up, []

        def later(tree, prof, ref, *work):
            put(self.wt / "docs/plans/WATER/PLAN.md", "# WATER, replanned\n")
            pay("ready_for_review", ["WP1"])  # the script records another module's result before the branch is rebased
            caught = catch_up(tree, prof, agent_loop.tip(tree, prof), *work)
            self.assertEqual(caught["result"], "rebased", caught)
            return caught

        def turn(host, prof, model, effort, tree, prompt, session, timeout, **kwargs):
            prompts.append(prompt)
            return 0, "s1", "BLOCKED needs_context: no trace", "", model
        with mock.patch.object(agent_loop, "catch_up", side_effect=later), \
                mock.patch.object(agent_loop, "run_turn", side_effect=turn):
            self.run_loop(worktree=str(builder))
        self.assertEqual(len(prompts), 1)
        self.assertNotIn("haven't merged yet set", prompts[0])

    def test_message_joins_the_next_prompt_after_a_session_change(self):
        prompts = []

        def turn(host, prof, model, effort, tree, prompt, session, timeout, **kwargs):
            prompts.append((session, prompt))
            if len(prompts) == 1:
                out = self.answer(self.command("run", "--module", "WATER", "--worktree", tree, "--message",
                                               "Use the corrected timing rule."))
                self.assertTrue(out["message_queued"], out)
                agent_loop.TURN_SIZE["context"] = agent_loop.TURN_SIZE["window"] = 100
                return 0, "old-session", "WORKING", "", model
            return 0, "fresh-session", "BLOCKED needs_context: no trace", "", model

        with mock.patch.object(agent_loop, "run_turn", side_effect=turn):
            self.assertEqual(self.run_loop()["result"], "BLOCKED")
        self.assertEqual([session for session, _ in prompts], [None, None])
        self.assertNotIn("corrected timing rule", prompts[0][1])
        self.assertIn("corrected timing rule", prompts[1][1])
        self.assertEqual(agent_loop.build_messages(self.wt, "WATER", "WP1"), [])

    def test_terminal_turn_leaves_a_scoped_message_without_answering_a_later_block(self):
        def turn(host, prof, model, effort, tree, prompt, session, timeout, **kwargs):
            receipt = self.answer(self.command("run", "--module", "WATER", "--worktree", tree, "--message",
                                               "This was for WP1."))
            self.assertTrue(receipt["message_queued"], receipt)
            self.assertEqual(receipt["work_package"], "WP1")
            self.assertIn("If this run ends first", receipt["note"])
            return 0, "ended", "BLOCKED needs_context: no trace", "", model

        with mock.patch.object(agent_loop, "run_turn", side_effect=turn):
            out = self.run_loop()
        self.assertEqual(out["result"], "BLOCKED")
        self.assertEqual(len(out["pending_messages"]), 1)
        path = Path(out["pending_messages"][0])
        self.assertEqual(json.loads(path.read_text())["work_package"], "WP1")
        with mock.patch.object(agent_loop, "run_turn") as stopped:
            self.assertEqual(self.run_loop()["result"], "BLOCKED")
        stopped.assert_not_called()
        self.assertEqual(agent_loop.build_messages(self.wt, "WATER", "WP2"), [])

    def test_message_is_consumed_by_a_timed_out_turn(self):
        agent_loop.save_build_message(self.wt, "WATER", "WP1", "Use the captured trace.")
        prompts = []

        def turn(host, prof, model, effort, tree, prompt, session, timeout, **kwargs):
            prompts.append(prompt)
            return ((124, "builder", "", "timed out", model) if len(prompts) == 1 else
                    (0, "builder", "BLOCKED needs_context: no trace", "", model))

        with mock.patch.object(agent_loop, "run_turn", side_effect=turn):
            self.assertEqual(self.run_loop()["result"], "BLOCKED")
        self.assertIn("Use the captured trace.", prompts[0])
        self.assertNotIn("Use the captured trace.", prompts[1])

    def test_message_waits_if_the_host_cannot_launch(self):
        path = agent_loop.save_build_message(self.wt, "WATER", "WP1", "Use the captured trace.")
        with mock.patch.object(agent_loop, "run_turn", return_value=(127, None, "", "couldn't start", None)):
            failed = self.run_loop()
        self.assertEqual(failed["result"], "HOST_FAILED")
        self.assertEqual(failed["pending_messages"], [str(path)])
        self.assertTrue(path.is_file())

    def test_active_message_forwarding_refuses_flags_that_need_a_new_run(self):
        def turn(host, prof, model, effort, tree, prompt, session, timeout, **kwargs):
            for flag, *values in (("--fresh",), ("--host", "claude"), ("--human-rule", "Keep the trace.")):
                proc = self.command("run", "--module", "WATER", "--worktree", tree, "--message", "Use this.",
                                    flag, *values)
                out = self.answer(proc)
                self.assertEqual(proc.returncode, 1, out)
                self.assertFalse(out["message_queued"], out)
                self.assertEqual(out["unapplied_flags"], [flag])
            return 0, "ended", "BLOCKED needs_context: no trace", "", model

        with mock.patch.object(agent_loop, "run_turn", side_effect=turn):
            self.assertEqual(self.run_loop()["result"], "BLOCKED")
        self.assertEqual(agent_loop.build_messages(self.wt, "WATER", "WP1"), [])

    def test_message_can_answer_a_non_context_block(self):
        os.environ.update(FAKE_PASS="0", FAKE_REPLY="BLOCKED needs_hardware: needs device")
        self.assertEqual(self.run_loop()["reason"], "needs_hardware")
        os.environ.update(FAKE_PASS="1", FAKE_REPLY="DONE")
        ran = self.run_loop(message="Use the captured trace. The device is optional for this timing.")
        self.assertEqual(ran["result"], "READY_FOR_REVIEW", ran)
        self.assertIn("captured trace", self.prompt(self.calls()[-1]))

    def test_parked_work_is_listed_even_while_another_package_can_start(self):
        parked = work_package("WP1", "parked", ["open"])
        parked["park_reason"] = "Hold until the integration can exercise it"
        self.write_done([parked, work_package("WP2", "not_started", ["open"])])
        self.commit_all()
        ready = self.ready()
        self.assertEqual([row["work_package"] for row in ready["parked"]], ["WP1"])
        self.assertEqual([row["work_package"] for row in ready["can_start"]], ["WP2"])
        paused = self.run_loop(work_package="WP1")
        self.assertEqual((paused["result"], paused["status"], paused["reason"]),
                         ("WAITING", "parked", parked["park_reason"]))
        ran = self.run_loop()
        self.assertEqual((ran["result"], ran["work_package"]), ("READY_FOR_REVIEW", "WP2"), ran)
        self.assertIn(parked["park_reason"], agent_loop.report_text(self.wt)[1])
        self.assertEqual(agent_loop.upgrade_doc({"work_packages": [parked]})["work_packages"][0], parked)

    def test_next_package_starts_clean_and_reopening_recovers_parked_commits(self):
        self.parked_attempt_handoff(committed=True)

    def test_next_package_starts_clean_and_reopening_recovers_parked_untracked_files(self):
        self.parked_attempt_handoff(committed=False)

    def parked_attempt_handoff(self, committed):
        tree = self.builder()

        def attempt(host, prof, model, effort, actual, prompt, session, timeout, **kwargs):
            put(actual / "attempt.txt", "original\n")
            if committed:
                self.git("add", "attempt.txt", where=actual)
                self.git("commit", "-qm", "unfinished change", where=actual)
                put(actual / "attempt.txt", "local edit\n")
            return 0, "parked-builder", "BLOCKED needs_context: the approach failed", "", model

        with mock.patch.object(agent_loop, "run_turn", side_effect=attempt):
            self.assertEqual(self.run_loop(worktree=str(tree))["result"], "BLOCKED")
        kept_head = agent_loop.head_commit(tree)
        self.assertEqual(self.plan_parking("Wait for a different approach")["result"], "PLANNED")

        def next_turn(host, prof, model, effort, actual, prompt, session, timeout, **kwargs):
            self.assertNotEqual(actual, tree)
            self.assertFalse((actual / "attempt.txt").exists())
            self.assertNotIn(str(tree), prompt)
            return 0, "next-builder", "BLOCKED needs_context: a separate question", "", model

        with mock.patch.object(agent_loop, "run_turn", side_effect=next_turn):
            started = self.run_loop(worktree=str(tree))
        self.assertEqual(started["work_package"], "WP2")
        self.assertEqual(started["worktree"]["saved"][0]["head"], agent_loop.head_commit(tree))
        if committed:
            self.assertEqual(agent_loop.head_commit(tree), kept_head)
        self.assertEqual(started["worktree"]["saved"][0]["path"], str(tree))
        self.assertEqual((tree / "attempt.txt").read_text(), "local edit\n" if committed else "original\n")
        self.assertEqual(self.plan_parking()["result"], "PLANNED")

        def reopened(host, prof, model, effort, actual, prompt, session, timeout, **kwargs):
            self.assertEqual(actual, tree)
            self.assertTrue((actual / "attempt.txt").exists())
            return 0, "parked-builder", "BLOCKED needs_context: another question", "", model

        with mock.patch.object(agent_loop, "run_turn", side_effect=reopened):
            resumed = self.run_loop(worktree=started["worktree"]["path"])
        self.assertEqual((resumed["work_package"], resumed["worktree"]["how"]), ("WP1", "resumed"))

    def plan_parking(self, reason=None):
        def edit(host, prof, model, effort, checkout, prompt, *args, **kwargs):
            path = checkout / "docs/plans/WATER/DONE.json"
            doc = json.loads(path.read_text())
            package = doc["work_packages"][0]
            package.pop("blocked", None)
            if reason:
                package.update(status="parked", park_reason=reason)
            else:
                package["status"] = "not_started"
                package.pop("park_reason", None)
            put(path, json.dumps(doc))
            return {"result": "FINISHED", "report": "PLANNED"}

        with mock.patch.object(agent_loop, "one_session", side_effect=edit):
            return self.plan(module="WATER", kind="fix", task=f"{'Park' if reason else 'Reopen'} WATER WP1.")

    def test_parking_reports_previously_merged_work_and_leaves_main_alone(self):
        tree = self.builder()
        put(self.wt / "existing.txt", "legacy work\n")
        self.git("add", "existing.txt")
        self.git("commit", "-qm", "WATER WP1: legacy change")
        legacy = agent_loop.head_commit(self.wt)
        self.git("push", "-q", "origin", "main")
        self.git("merge", "--ff-only", "origin/main", where=tree)
        put(tree / "merged.txt", "landed work\n")
        self.git("add", "merged.txt", where=tree)
        self.git("commit", "-qm", "A commit without the work package in its subject", where=tree)
        live = [{"worktree": str(tree), "module": "WATER", "work_package": "WP1"}]
        with mock.patch.object(agent_loop, "active_builds", return_value=live):
            merged = self.call(agent_loop.cmd_merge, worktree=str(tree), no_check=True)
        self.assertEqual(merged["result"], "MERGED", merged)

        parked = self.plan_parking("Try a different approach")
        self.assertEqual(parked["result"], "PLANNED", parked)
        for output in ("\n".join(parked.get("warnings", [])), agent_loop.report_text(self.wt)[1]):
            self.assertIn("already on the main branch", output)
            self.assertIn(legacy[:12], output)
            self.assertIn(merged["commit"][:12], output)
        self.assertEqual(self.git("show", "origin/main:merged.txt").stdout, "landed work\n")

    def test_parking_can_set_aside_exhausted_work_without_clearing_its_review_limit(self):
        planned = self.read_done()["work_packages"]
        blocked = {"reason": "too_many_failed_reviews", "what": "The last review still failed."}
        planned[0].update(status="blocked", blocked=blocked, failed_reviews=7, diagnoses=1)
        self.write_done(planned)
        self.commit_all()

        self.assertEqual(self.plan_parking("Try a different approach later")["result"], "PLANNED")
        self.assertEqual([p["work_package"] for p in self.ready()["can_start"]], ["WP2"])
        self.assertEqual(self.plan_parking()["result"], "PLANNED")
        reopened = self.read_done()["work_packages"][0]
        self.assertEqual((reopened["status"], reopened["blocked"], reopened["failed_reviews"]),
                         ("blocked", blocked, 7))

    def test_builders_block_cannot_replace_parking_that_just_landed(self):
        def park_before_block(tree, prof):
            # The planner's commit lands after the run's turn-boundary check but before its block merges.
            def change(checkout):
                path = checkout / "docs/plans/WATER/DONE.json"
                doc = json.loads(path.read_text())
                doc["work_packages"][0].update(status="parked", park_reason="Wait for a different approach")
                put(path, json.dumps(doc))
                return ["docs/plans/WATER/DONE.json"]

            ok, detail = agent_loop.loop_write(tree, prof, "_plan.WATER", change, "Plan: park WATER WP1")
            self.assertTrue(ok, detail)
            return {}

        os.environ.update(FAKE_PASS="0", FAKE_REPLY="BLOCKED needs_context: the approach failed")
        with mock.patch.object(agent_loop, "builder_work", side_effect=park_before_block):
            out = self.run_loop()
        self.assertTrue(out["continue_run"], out)
        self.assertEqual(self.read_done()["work_packages"][0]["status"], "parked")
        self.assertEqual([p["work_package"] for p in self.ready()["can_start"]], ["WP2"])

    def test_missing_worktree_leaves_no_folder_and_an_empty_default_path_can_be_used(self):
        missing = self.root / "missing"
        bad = self.answer(self.command("run", "--module", "WATER", "--worktree", missing))
        self.assertEqual(bad["result"], "INVALID", bad)
        self.assertFalse(missing.exists())
        settings = self.wt / "ORCHESTRATE.md"
        settings.write_text(settings.read_text().replace("- **Worktrees:** none\n", "- **Worktrees:** .worktrees\n"))
        self.commit_all()
        empty = self.wt / ".worktrees/water"
        empty.mkdir(parents=True)
        ran = self.run_loop()
        self.assertEqual(ran["worktree"]["path"], str(empty.resolve()))
        self.assertEqual(ran["result"], "READY_FOR_REVIEW", ran)

    def test_run_fast_forwards_a_checkout_that_predates_the_module(self):
        old = agent_loop.head_commit(self.wt)
        self.write_done([work_package("WP1", "not_started", ["open"])], module="NEW")
        self.commit_all()
        tree = self.builder(ref=old)
        self.assertFalse((tree / "docs/plans/NEW/DONE.json").exists())
        os.environ.update(FAKE_PASS="0", FAKE_REPLY="BLOCKED needs_context: no trace")
        ran = self.run_loop(module="NEW", worktree=str(tree))
        self.assertEqual(ran["result"], "BLOCKED", ran)
        self.assertTrue((tree / "docs/plans/NEW/DONE.json").is_file())

    def test_run_uses_the_migrated_tip_when_both_local_checkouts_are_old(self):
        flat = "docs/plans/WATER-DONE.json"
        current = "docs/plans/WATER/DONE.json"
        self.git("mv", current, flat)
        self.commit_all()
        old = agent_loop.head_commit(self.wt)
        builder = self.builder(ref=old)
        self.git("mv", flat, current)
        self.commit_all()
        self.git("reset", "--hard", old)
        ran = self.run_loop(worktree=str(builder))
        self.assertEqual(ran["result"], "READY_FOR_REVIEW", ran)
        self.assertFalse((builder / flat).exists())
        self.assertTrue((builder / current).exists())

    def test_plan_fast_forwards_main_with_an_untracked_file(self):
        old = agent_loop.head_commit(self.wt)
        put(self.wt / "docs/plans/WATER/PLAN.md", "# Upstream change\n")
        self.commit_all()
        head = agent_loop.head_commit(self.wt)
        self.git("reset", "--hard", old)
        put(self.wt / "stray.txt", "keep this\n")
        os.environ["FAKE_PLAN"] = "catch_up"
        planned = self.plan()
        self.assertEqual(planned["result"], "PLANNED", planned)
        self.assertEqual(agent_loop.head_commit(self.wt), head)
        self.assertEqual((self.wt / "docs/plans/WATER/PLAN.md").read_text(), "# Upstream change\n")
        self.assertEqual((self.wt / "stray.txt").read_text(), "keep this\n")

    def test_fast_forward_keeps_a_conflicting_untracked_file(self):
        old = agent_loop.head_commit(self.wt)
        put(self.wt / "new-source.txt", "upstream\n")
        self.commit_all()
        tip = agent_loop.head_commit(self.wt)
        self.git("reset", "--hard", old)
        put(self.wt / "new-source.txt", "local\n")
        self.assertFalse(agent_loop.fast_forward(self.wt, tip))
        self.assertEqual(agent_loop.head_commit(self.wt), old)
        self.assertEqual((self.wt / "new-source.txt").read_text(), "local\n")

    def test_untracked_output_does_not_send_the_next_package_to_a_fresh_tree(self):
        tree = self.builder()
        planned = self.read_done()["work_packages"]

        def turn(host, prof, model, effort, tree, prompt, session, timeout, **kwargs):
            put(tree / "stray.txt", "keep this\n")
            self.write_done([work_package("WP9", "not_started", ["open"]), *planned])
            self.commit_all()
            return 0, "original-builder", "WORKING", "", model

        with mock.patch.object(agent_loop, "run_turn", side_effect=turn):
            self.assertTrue(self.run_loop(worktree=str(tree))["continue_run"])

        def next_turn(host, prof, model, effort, actual, prompt, session, timeout, **kwargs):
            self.assertEqual(actual, tree)
            self.assertEqual((actual / "stray.txt").read_text(), "keep this\n")
            return 0, "next-builder", "BLOCKED needs_context: no trace", "", model

        with mock.patch.object(agent_loop, "run_turn", side_effect=next_turn):
            self.assertEqual(self.run_loop(worktree=str(tree))["work_package"], "WP9")

    def test_scoped_planner_sees_the_active_work_package_before_editing_items(self):
        os.environ["FAKE_PLAN"] = "replan"
        live = [{"module": "WATER", "work_package": "WP1"}, {"module": "PAY", "work_package": "WP8"},
                {"module": "WATER", "work_package": "WP9", "checks_only": True}]
        with mock.patch.object(agent_loop, "active_builds", return_value=live):
            out = self.plan(module="WATER", kind="fix", task="Re-plan WATER WP1 to narrow the first step.")
        self.assertEqual(out["result"], "PLANNED", out)
        prompt = self.prompt(self.calls()[0])
        self.assertIn("Builders are working on WATER WP1", prompt)
        self.assertNotIn("PAY WP8", prompt)
        self.assertNotIn("WATER WP9", prompt)
        self.assertIn("Keep their work packages and items as they are unless the task calls for changing them.", prompt)

    def test_an_interposed_fix_yields_and_resumes_the_saved_checkout(self):
        old = self.builder()
        planned = self.read_done()["work_packages"]
        started = []

        def turn(host, prof, model, effort, tree, prompt, session, timeout, **kwargs):
            started.append(tree)
            put(tree / "unfinished.txt", "keep this edit\n")
            self.git("add", "unfinished.txt", where=tree)
            self.write_done([work_package("WP9", "not_started", ["open"]), *planned])
            self.commit_all()
            return 0, "original-builder", "WORKING", "", model

        with mock.patch.object(agent_loop, "run_turn", side_effect=turn):
            yielded = self.run_loop(worktree=str(old))
        self.assertEqual((yielded["result"], yielded["continue_run"]), ("WAITING", True), yielded)
        self.assertEqual(started, [old])
        prof = agent_loop.profile(self.wt)
        plan_tip = agent_loop.tip(self.wt, prof)
        self.assertIn("WP9 comes first",
                      agent_loop.merge_order_problem(old, prof, plan_tip, {"module": "WATER", "work_package": "WP1"}))
        fix = self.run_loop(worktree=str(old), human_rule=["Keep the trace data."])
        self.assertEqual((fix["result"], fix["work_package"]), ("READY_FOR_REVIEW", "WP9"), fix)
        box = Path(fix["worktree"]["path"])
        self.assertNotEqual(box, old)
        self.assertFalse((box / "unfinished.txt").exists())
        self.assertEqual((old / "unfinished.txt").read_text(), "keep this edit\n")
        self.assertEqual(self.git("branch", "--show-current", where=old).stdout.strip(), "build/water")
        os.environ.update(FAKE_PASS="0", FAKE_REPLY="BLOCKED needs_context: no trace")
        resumed = self.run_loop(worktree=str(box))
        self.assertEqual((resumed["worktree"]["path"], resumed["work_package"]), (str(old), "WP1"), resumed)
        self.assertIn("Keep the trace data.", self.prompt(self.calls()[-1]))

    def test_changed_items_start_fresh_and_name_the_earlier_commits_and_edits(self):
        old = self.builder()
        planned = self.read_done()["work_packages"]

        def turn(host, prof, model, effort, tree, prompt, session, timeout, **kwargs):
            put(tree / "builder.txt", "committed work\n")
            self.git("add", "builder.txt", where=tree)
            self.git("commit", "-qm", "builder commit", where=tree)
            put(tree / "builder.txt", "local edit\n")
            planned[0]["items"][0]["check"] = "printf revised"
            self.write_done(planned)
            self.commit_all()
            return 0, "old-session", "WORKING", "", model

        with mock.patch.object(agent_loop, "run_turn", side_effect=turn):
            self.assertTrue(self.run_loop(worktree=str(old))["continue_run"])
        head = agent_loop.head_commit(old)
        os.environ.update(FAKE_PASS="0", FAKE_REPLY="BLOCKED needs_context: no trace")
        ran = self.run_loop(worktree=str(old))
        self.assertEqual(ran["worktree"]["how"], "made", ran)
        self.assertEqual(ran["worktree"]["saved"],
                         [{"work_package": "WP1", "path": str(old), "branch": "build/water",
                           "head": head, "rebasing": False}])
        prompt = self.prompt(self.calls()[-1])
        self.assertIn(str(old), prompt)
        self.assertIn(head, prompt)
        self.assertIn("Keep proof for items whose definitions stayed the same", prompt)
        self.assertEqual(self.git("show", "HEAD:builder.txt", where=old).stdout, "committed work\n")
        self.assertEqual((old / "builder.txt").read_text(), "local edit\n")

    def test_legacy_saved_tree_with_changed_items_remains_available(self):
        old = self.builder()
        current = (self.root / "current").resolve()
        planned = self.read_done()["work_packages"]
        planned[0]["items"][0]["check"] = "printf revised"
        self.write_done(planned)
        self.commit_all()
        self.git("worktree", "add", "-q", "-b", "build/water-12345678", str(current), "origin/main")
        put(old / "earlier.txt", "draft\n")
        self.git("add", "earlier.txt", where=old)
        put(current / "fix.txt", "work on the preceding fix\n")
        self.git("add", "fix.txt", where=current)
        put(agent_loop.build_state_path(current, "WATER"), json.dumps({"work_package": "WP9"}))
        routes = agent_loop.build_tree_routes(self.wt, "WATER")
        put(routes, json.dumps({"current": str(current), "sources": [str(old), str(current)],
                                "saved": {"WP1": str(old)}}))
        os.environ.update(FAKE_PASS="0", FAKE_REPLY="BLOCKED needs_context: no trace")
        resumed = self.run_loop(worktree=str(current))
        self.assertEqual(resumed["worktree"]["how"], "made", resumed)
        self.assertNotEqual(resumed["worktree"]["path"], str(current))
        self.assertEqual({e["work_package"]: e["path"] for e in resumed["worktree"]["saved"]},
                         {"WP1": str(old), "WP9": str(current)})
        prompt = self.prompt(self.calls()[-1])
        self.assertIn(str(old), prompt)
        self.assertNotIn(str(current), prompt)
        self.assertEqual(json.loads(routes.read_text())["saved"], {"WP1": [str(old)], "WP9": [str(current)]})

    def test_saved_tree_in_a_rebase_is_kept_when_running_from_a_fresh_tree(self):
        old = self.builder()
        current = (self.root / "current").resolve()
        put(old / "conflict.txt", "builder\n")
        self.git("add", "conflict.txt", where=old)
        self.git("commit", "-qm", "builder commit", where=old)
        original = agent_loop.head_commit(old)
        put(self.wt / "conflict.txt", "upstream\n")
        self.commit_all()
        rebased = agent_loop.git(old, "rebase", "origin/main")
        self.assertNotEqual(rebased.returncode, 0)
        self.assertTrue(agent_loop.rebasing(old))
        self.git("worktree", "add", "-q", "-b", "build/water-12345678", str(current), "origin/main")
        routes = agent_loop.build_tree_routes(self.wt, "WATER")
        put(routes, json.dumps({"current": str(current), "sources": [str(old), str(current)],
                                "saved": {"WP1": str(old)}}))
        os.environ.update(FAKE_PASS="0", FAKE_REPLY="BLOCKED needs_context: no trace")
        resumed = self.run_loop(worktree=str(current))
        self.assertEqual(resumed["worktree"]["path"], str(current))
        self.assertTrue(resumed["worktree"]["saved"][0]["rebasing"])
        self.assertEqual(resumed["worktree"]["saved"][0]["original_head"], original)
        self.assertIn(f"pre-rebase head {original}", self.prompt(self.calls()[-1]))
        self.assertTrue(agent_loop.rebasing(old))

    def test_finished_worktrees_remove_a_merged_fresh_tree_and_keep_local_work(self):
        prof = agent_loop.profile(self.wt)
        removable = self.builder("build/water-12345678", folder="builder-water-12345678")
        dirty = (self.root / "builder-water-abcdef12").resolve()
        self.git("worktree", "add", "-q", "-b", "build/water-abcdef12", str(dirty), "origin/main")
        put(dirty / "keep.txt", "local work\n")
        put(agent_loop.build_tree_routes(self.wt, "WATER"),
            json.dumps({"current": str(removable), "sources": [str(removable), str(dirty)]}))
        self.assertEqual(agent_loop.finished_worktrees(self.wt, prof, ["WATER"]), [str(removable)])
        self.assertFalse(removable.exists())
        self.assertNotIn("build/water-12345678", agent_loop.worktrees_by_branch(self.wt))
        self.assertEqual((dirty / "keep.txt").read_text(), "local work\n")

    def test_message_survives_a_rename_queued_during_quiet_wait(self):
        waits = []

        def quiet_wait(*args, **kwargs):
            waits.append(True)

        def maintenance(*args, **kwargs):
            return "a milestone rename is waiting" if waits else None

        with mock.patch.object(agent_loop, "quiet_wait", side_effect=quiet_wait), \
                mock.patch.object(agent_loop, "maintenance_pending", side_effect=maintenance), \
                mock.patch.object(agent_loop, "run_turn") as run:
            yielded = self.run_loop(message="Use the lead's timing trace.")
        run.assert_not_called()
        self.assertTrue(yielded["continue_run"])
        self.assertEqual(len(yielded["pending_messages"]), 1)
        os.environ.update(FAKE_PASS="0", FAKE_REPLY="BLOCKED needs_context: no trace")
        self.assertEqual(self.run_loop()["result"], "BLOCKED")
        self.assertIn("Use the lead's timing trace.", self.prompt(self.calls()[-1]))
        self.assertEqual(agent_loop.build_messages(self.wt, "WATER", "WP1"), [])

    def test_pending_design_review_waits_for_the_turn_and_keeps_its_brief(self):
        folder = agent_loop.loop_dir(self.wt)
        review_flag = folder / "design-review-WATER.lock"
        observed = []

        def turn(host, prof, model, effort, tree, prompt, session, timeout, **kwargs):
            proc = self.start("review", "--design", "--module", "WATER", "--worktree", self.wt, "--brief",
                              "Compare to the reference product's ordinary workflow.", FAKE_REVIEW="design")
            self.until(lambda: agent_loop.lock_held(review_flag))
            observed.append(proc)
            return 0, "builder", "WORKING", "", model

        with mock.patch.object(agent_loop, "run_turn", side_effect=turn):
            out = self.run_loop()
        self.assertEqual((out["result"], out["continue_run"]), ("WAITING", True), out)
        reviewed = self.answer(observed[0])
        self.assertEqual(reviewed.get("verdict"), "DESIGN OK", reviewed)
        self.assertIn("ordinary workflow", self.prompt(self.calls()[-1]))
        self.assertIn("ordinary workflow", self.read_record()["design"]["brief"])

    def test_rename_waits_for_a_builder_turn_then_unblocks_new_starts(self):
        put(self.wt / "docs/plans/WATER/PLAN.md", "# Flow\n\nDelivers G4.\n")
        self.commit_all()
        folder = agent_loop.loop_dir(self.wt)
        launched = []

        def turn(host, prof, model, effort, tree, prompt, session, timeout, **kwargs):
            proc = self.start("rename", "--milestone", "G4=water-flow", "--worktree", self.wt)
            self.until(lambda: agent_loop.lock_held(folder / "rename.lock"))
            launched.append(proc)
            self.assertIsNone(proc.poll())
            return 0, "builder", "WORKING", "", model

        with mock.patch.object(agent_loop, "run_turn", side_effect=turn):
            out = self.run_loop()
        self.assertEqual(out["result"], "WAITING", out)
        self.assertTrue(out["continue_run"])
        renamed = self.answer(launched[0])
        self.assertEqual(renamed["result"], "RENAMED", renamed)
        self.assertIsNone(agent_loop.maintenance_pending(self.wt))
        self.assertIn("milestone/water-flow", self.git("show", "origin/main:docs/plans/WATER/PLAN.md").stdout)

    def test_project_revision_uses_must_fix_paths_but_ignores_suggestions(self):
        self.write_done([work_package("WP1", "not_started", ["open"])], module="PAY")
        self.write_done([work_package("WP1", "not_started", ["open"])], module="OTHER")
        self.commit_all()
        path = ".orchestrate/evidence/WATER/design-review.md"
        put(self.evidence("WATER/design-review.md"), "## Summary\nSee OTHER/DESIGN.md.\n\n"
            "1. **Must Fix · verified.** Change [items](https://example.test/repo/blob/abc/docs/plans/PAY/DONE.json#L1).\n"
            "## Suggestions\nConsider changing [another](../OTHER/PLAN.md).\n")
        prof = agent_loop.profile(self.wt)
        nxt = agent_loop.design_review_next({"verdict": "DESIGN CHANGES", "review": path}, "WATER", self.wt, prof)
        self.assertEqual(nxt["revision_modules"], ["PAY"])
        self.assertNotIn("--module", nxt["command"])
        words, _ = agent_loop.routine_next({"result": "REVIEWED", "verdict": "DESIGN CHANGES", "module": "WATER",
                                           "work_package": "design", "next": nxt},
                                          {"origin": "review", "owed": [], "changes": {}})
        self.assertEqual(words[0], "plan")

    def test_source_paths_in_must_fix_do_not_name_other_modules(self):
        for module in ("HOST", "AUDIO", "PAY"):
            self.write_done([work_package("WP1", "not_started", ["open"])], module=module)
        self.commit_all()
        prof = agent_loop.profile(self.wt)
        text = ("## Must Fix\nEdit `src/host/runtime.py`, `assets/audio/PLAN.md`, "
                "and `examples/docs/plans/HOST/DONE.json`.\n"
                "Affected plan files: docs/plans/PAY/DONE.json.\n"
                "## Suggestions\nEdit ../AUDIO/PLAN.md.\n")
        tip = agent_loop.tip(self.wt, prof)
        self.assertEqual(agent_loop.review_revision_modules(text, self.wt, prof, tip, "WATER"), ["PAY"])
        self.assertEqual(agent_loop.review_revision_modules(text.split("Affected plan files")[0],
                                                           self.wt, prof, tip, "WATER"), [])

    def test_standalone_cross_module_review_starts_revision_and_reviews_both_designs(self):
        self.write_done([work_package("WP1", "not_started", ["open"])], module="PAY")
        for stem in ("WATER", "PAY"):
            module = self.wt / "docs" / "plans" / stem
            design = f"# {stem} design\n"
            put(module / "DESIGN.md", design)
            put(module / "PLAN.md", f"# {stem} plan\n")
            record = json.loads((module / "RECORD.json").read_text())
            record["design"]["hash"] = agent_loop.text_hash(design)
            (module / "RECORD.json").write_text(json.dumps(record))
        self.commit_all()
        out = self.answer(self.command("review", "--design", "--module", "WATER", "--worktree", self.wt,
                                       FAKE_REVIEW="design_cross", FAKE_PLAN="revise_cross"))
        self.assertEqual(out.get("verdict"), "DESIGN OK", out)
        self.assertEqual([x["step"] for x in out["steps_run"]],
                         ["review WATER design", "plan", "review PAY design", "review WATER design"], out)
        self.assertIn("shared interface", self.git("show", "origin/main:docs/plans/PAY/DONE.json").stdout)

    def test_a_cross_module_revision_reviews_a_finished_modules_changed_design(self):
        pay = self.wt / "docs" / "plans" / "PAY"
        self.write_done([work_package("WP1", "done", ["pass"])], module="PAY")
        put(pay / "DESIGN.md", "# Pay design\n")
        record = json.loads((pay / "RECORD.json").read_text())
        record["design"]["hash"] = agent_loop.text_hash((pay / "DESIGN.md").read_text())
        record["work_packages"]["WP1"]["done"] = {"by": "checks"}
        (pay / "RECORD.json").write_text(json.dumps(record))
        self.commit_all()
        os.environ["FAKE_PLAN"] = "revise_finished_design"
        out = self.plan(kind="revise", task="Revise PAY's design to match the shared interface.")
        self.assertEqual(out["result"], "PLANNED", out)
        self.assertIn("PAY", out["design_review_owed"])

    def test_supervisor_restores_an_upgrade_interrupted_review_from_an_explicit_checkout(self):
        head = self.ready_for_review()
        tree = self.builder("explicit")
        folder = agent_loop.loop_dir(self.wt) / "results"
        folder.mkdir()
        (folder / "WATER-run.json").write_text(json.dumps({
            "result": "READY_FOR_REVIEW", "stopped_because": agent_loop.UPGRADE_STOP,
            "next": {"argv": ["python3", str(agent_loop.LOOP), "review", "--module", "WATER", "--work-package", "WP1",
                              "--commit", head, "--worktree", str(tree), "--host", "claude"]}}))
        prof = agent_loop.profile(self.wt)
        with mock.patch.object(agent_loop, "supervisor_launch") as spawn:
            look = {"free": 1, "broken": [], "loops": [], "running": set(),
                    "steps": {"WATER": {"status": "ready_for_review", "module": "WATER"}}}
            self.assertEqual(agent_loop.fill_builders(self.wt, prof, look, {}), ["WATER"])
        self.assertEqual(spawn.call_args.args[0][2:], ["run", "--module", "WATER", "--worktree", str(tree),
                                                     "--review-host", "claude"])

    def test_visible_claude_planner_still_uses_headless_across_turns(self):
        with mock.patch.dict(os.environ, {"ORCHESTRATE_VISIBLE": "1"}), \
                mock.patch.object(agent_loop, "open_link") as opened, \
                mock.patch.object(agent_loop, "run_proc", return_value=(0, "", "")) as run, \
                mock.patch.object(agent_loop, "parse_output", return_value=("planner", "", None, False)):
            output = agent_loop.one_session("claude", agent_loop.profile(self.wt), "opus", "medium", self.wt,
                                            "Plan the module.", "plan", lambda msg: "Finish.", 60, max_turns=2)
        self.assertEqual(output["session"], "planner")
        self.assertEqual(run.call_count, 2)
        self.assertEqual(agent_loop.SESSION_PATH["path"], "headless")
        opened.assert_not_called()

    def test_runs_worktree_alias_and_unknown_flag_help(self):
        for flag in ("--worktree", "--repo"):
            proc = self.command("runs", flag, self.wt, "--json")
            out, err = proc.communicate(timeout=10)
            self.assertEqual(proc.returncode, 0, err)
            self.assertIsInstance(json.loads(out)["runs"], list)
        wrong = self.answer(self.command("runs", "--worktre", self.wt))
        self.assertIn("maybe you meant --worktree", wrong["error"])
