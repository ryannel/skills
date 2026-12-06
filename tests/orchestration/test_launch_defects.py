"""Thrum's December 6 launch failures, without invoking a real agent."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import Clean, Repo, agent_loop, parse


class LaunchMessages(Clean):
    def test_quoted_placeholder_does_not_stop_a_scoped_planners_handoff(self):
        task = "Builder was told to name <where the plan provides it>. Needs CLOUDS's files."
        line = {"result": "BLOCKED", "module": "ENVIRONMENT", "next": agent_loop.fit_next(
            agent_loop.next_cmd(agent_loop.loop_cmd("plan", "--worktree", "/repo", "--task", task),
                                "lead", "widen the planner", widen=True))}
        state = {"origin": "plan", "owed": [], "changes": {}, "worktree": "/repo"}
        words, why = agent_loop.routine_next(line, state)
        self.assertIn(task, words)
        self.assertEqual(why, "")
        self.assertIsNone(agent_loop.routine_next(line, state)[0])
        line["next"]["decides"] = "human"
        self.assertIsNone(agent_loop.routine_next(line, {**state, "widened": False})[0])

    def test_a_real_missing_argument_still_stops_the_steps(self):
        for flag in ("--task", "--worktree", "--module"):
            then = agent_loop.fit_next(agent_loop.next_cmd(
                agent_loop.loop_cmd("plan", flag, "<fill this in>"), "lead", "missing a value"))
            self.assertIsNone(agent_loop.step_words(then))
        then = agent_loop.fit_next(agent_loop.next_cmd(
            agent_loop.loop_cmd("plan", "--worktree", "/repo/<checkout>", "--task", "revise the plan"),
            "lead", "missing a checkout"))
        self.assertIsNone(agent_loop.step_words(then))

    def test_retry_preserves_package_and_message_as_separate_arguments(self):
        args = parse(agent_loop.cmd_run, module="CLOUDS", worktree="/repo", work_package="WP42",
                     message="Use <the old example> as context; test the cause.")
        then = agent_loop.fit_next(agent_loop.next_cmd(agent_loop.run_again(args, "CLOUDS", Path('/repo')),
                                                     "lead", "retry"))
        self.assertEqual(agent_loop.argv_flag(then['argv'], '--work-package'), 'WP42')
        self.assertEqual(agent_loop.argv_flag(then['argv'], '--message'), args.message)

    def test_named_model_cannot_be_routed_to_another_vendor(self):
        args = argparse.Namespace(host=None, model="gpt-6.2-sol", effort=None)
        with mock.patch.object(agent_loop, 'routed_host', return_value={'host': 'claude'}):
            with self.assertRaisesRegex(SystemExit, 'cannot be routed to claude'):
                agent_loop.resolve(args, {'effort': 'medium'}, 'plan')
        with mock.patch.object(agent_loop, 'routed_host', return_value={'host': 'codex'}):
            self.assertEqual(agent_loop.resolve(args, {'effort': 'medium'}, 'plan')[0], 'codex')

    def test_remote_hold_overrides_the_unstarted_plan_snapshot(self):
        self.assertEqual(agent_loop.status_word({'status': 'in_progress_elsewhere',
                                                'stored_status': 'not_started'}), 'In Progress')
        self.assertEqual(agent_loop.status_word({'status': 'can_start',
                                                'stored_status': 'not_started'}), 'Not Started')

    def test_pending_launches_do_not_take_slots_and_review_keeps_admission(self):
        parent = {'pid': 1, 'role': 'steps', 'module': 'WATER', 'origin': 'run', 'builder_slot': False}
        child = {'pid': 2, 'role': 'build', 'steps_parent': 1, 'builder_slot': False}
        rival = {'pid': 3, 'role': 'steps', 'module': 'WATER', 'origin': 'run', 'builder_slot': False}
        self.assertEqual(agent_loop.builder_runs([parent, child, rival]), [])
        parent['builder_slot'] = child['builder_slot'] = True
        self.assertEqual(agent_loop.builder_runs([parent, child, rival]), [parent])
        self.assertEqual(agent_loop.builder_runs([parent, rival]), [parent])
        child.update(role='review')
        self.assertEqual(agent_loop.builder_runs([parent, child, rival]), [parent])
        child.update(role='plan')
        self.assertEqual(agent_loop.builder_runs([parent, child, rival]), [])
        child.update(role='build', step=agent_loop.WAITING_FOR_SLOT)
        self.assertEqual(agent_loop.builder_runs([parent, child, rival]), [])


class Admission(Repo):
    def test_two_pending_launches_compete_for_one_slot_atomically(self):
        # Both processes have registered before either may try admission. The winner stays live until
        # both answers are read, so this catches phantom slots as well as over-admission.
        code = '''
import sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import agent_loop as loop
repo, gate, name = Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4]
loop.loop_register(repo, 'build', module=name)
print('registered', flush=True)
while not gate.exists(): time.sleep(.01)
with loop.slot_lock(repo):
    accepted = len(loop.builders_running(repo)) < 1
    if accepted: loop.admit_builder_slot()
print('admitted' if accepted else 'refused', flush=True)
sys.stdin.readline()
'''
        gate = self.root / 'admit'
        procs = [subprocess.Popen([sys.executable, '-c', code, str(agent_loop.LOOP.parent), str(self.wt),
                                   str(gate), name], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True) for name in ('WATER', 'CLOUDS')]
        try:
            for p in procs:
                self.assertEqual(p.stdout.readline().strip(), 'registered')
            gate.touch()
            self.assertEqual(sorted(p.stdout.readline().strip() for p in procs), ['admitted', 'refused'])
        finally:
            for p in procs:
                p.communicate('\n', timeout=20)
                self.assertEqual(p.returncode, 0)

    def test_the_module_lock_winner_does_not_count_an_older_losing_parent(self):
        agent_loop.run_lock(self.wt, 'WATER')
        agent_loop.loop_register(self.wt, 'build', module='WATER')
        rows = [{'pid': 321, 'role': 'steps', 'module': 'WATER', 'origin': 'run'},
                {'pid': 322, 'role': 'build', 'module': 'SKY', 'work_package': 'WP1'}]
        with mock.patch.object(agent_loop, 'live_loops', return_value=(rows, [])):
            self.assertEqual(agent_loop.builders_running(self.wt),
                             [{'pid': 322, 'module': 'SKY', 'work_package': 'WP1'}])

    def test_a_failed_admission_write_cannot_start_an_untracked_builder(self):
        agent_loop.loop_register(self.wt, 'build', module='WATER')
        with mock.patch.object(agent_loop, 'loop_note'), self.assertRaisesRegex(SystemExit, 'no builder was started'):
            agent_loop.admit_builder_slot()
        self.assertEqual(agent_loop.builder_runs(agent_loop.live_loops(processes=False)[0]), [])

    def test_child_admission_survives_its_exit_but_not_its_parents_release(self):
        agent_loop.loop_register(self.wt, 'steps', module='WATER', origin='run')
        code = '''
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import agent_loop as loop
repo = Path(sys.argv[2])
loop.loop_register(repo, 'build', module='WATER')
with loop.slot_lock(repo): loop.admit_builder_slot()
'''
        subprocess.run([sys.executable, '-c', code, str(agent_loop.LOOP.parent), str(self.wt)],
                       env={**os.environ, agent_loop.STEPS_ENV: str(os.getpid())}, check=True)
        rows = agent_loop.live_loops(processes=False)[0]
        self.assertEqual([r['pid'] for r in agent_loop.builder_runs(rows)], [os.getpid()])
        agent_loop.loop_note(step='review')
        self.assertEqual(len(agent_loop.builder_runs(agent_loop.live_loops(processes=False)[0])), 1)
        agent_loop.release_builder_slot()
        self.assertEqual(agent_loop.builder_runs(agent_loop.live_loops(processes=False)[0]), [])

    def test_status_uses_the_live_builder_before_its_first_plan_commit(self):
        live = {'pid': 321, 'role': 'build', 'module': 'WATER', 'work_package': 'WP1',
                'registered': True, 'builder_slot': True}
        with mock.patch.object(agent_loop, 'live_loops', return_value=([live], [])):
            out = self.printed(agent_loop.cmd_status, module='WATER', worktree=str(self.wt))
        self.assertIn('building now', out)
        line = next(line for line in out.splitlines() if 'building now' in line)
        self.assertIn('in_progress', line)
        self.assertIn('building now', line)
        self.assertEqual(self.read_done()['work_packages'][0]['status'], 'not_started')

    def test_message_survives_a_full_limit_and_reaches_the_next_builder_once(self):
        with mock.patch.object(agent_loop, 'builder_limit', return_value=1), mock.patch.object(
                agent_loop, 'builders_running', return_value=[{'module': 'SKY', 'work_package': 'WP1', 'pid': 321}]):
            refused = self.run_loop(work_package='WP1', message='Keep the corrected scope.')
        self.assertEqual(refused['result'], 'REFUSED')
        self.assertEqual(len(agent_loop.build_messages(self.wt, 'WATER', 'WP1')), 1)
        prompts = []
        def turn(host, prof, model, effort, tree, prompt, session, timeout, **kwargs):
            prompts.append(prompt)
            return 0, 'new-builder', 'BLOCKED needs_context: no trace', '', model
        with mock.patch.object(agent_loop, 'run_turn', side_effect=turn):
            self.assertEqual(self.run_loop()['result'], 'BLOCKED')
        self.assertEqual(sum(p.count('Keep the corrected scope.') for p in prompts), 1)
        self.assertEqual(agent_loop.build_messages(self.wt, 'WATER', 'WP1'), [])

    def test_limit_refusal_keeps_the_message_in_the_saved_retry(self):
        agent_loop.write_atomic(agent_loop.loop_dir(self.wt) / 'builders.json', {'count': 0})
        out = self.run_loop(work_package='WP1', message='Keep the corrected scope.')
        self.assertEqual(out['result'], 'REFUSED')
        retry = out['next']['then']
        self.assertNotIn('--message', str(retry))
        self.assertEqual(agent_loop.build_messages(self.wt, 'WATER', 'WP1')[0][1],
                         'Keep the corrected scope.')
        self.assertTrue(Path(out['pending_messages'][0]).is_file())
        self.assertIn('WP1', str(retry))
