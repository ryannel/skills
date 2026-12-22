"""Routing and reporting regressions from the Thrum quota failures."""

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import support  # noqa: E402
import test_hosts as fixtures  # noqa: E402

agent_loop = support.agent_loop
hq, H = fixtures.hq, fixtures.H

TABLE = """
- **Planner host:** claude
- **Review host:** codex

## Agents
| Role     | Codex          | Claude                |
|----------|----------------|-----------------------|
| Planner  | gpt-6.2-sol    | claude-fable-5-2 high |
| Builder  | gpt-6.2-sol    | claude-opus-5-5      |
| Reviewer | gpt-6.2-sol    | claude-opus-5-5      |
"""


class QuotaWarnings(fixtures.QuotaDir):
    def reading(self, used, stamp, reset):
        return hq.record({"host": "claude", "read_at": stamp, "windows": [{
            "name": "seven_day:fable", "label": "weekly (Fable)", "used_pct": used,
            "model": "fable", "resets_at": reset}], "banked": []})

    def test_pace_warns_once_then_exhaustion_is_a_new_sign(self):
        now = time.time()
        reset = now + 12 * H
        self.reading(60, now - 2 * H, reset)
        close = self.reading(80, now, reset)

        def warning(reading, stamp):
            view = hq.summary(reading, stamp)
            windows = agent_loop.quota_warnings([view])
            look = {"stamp": stamp, "builds": [], "proj": {}, "loops": [], "broken": [], "since": {},
                    "quota_warnings": windows}
            return windows, agent_loop.watch_signs(look)

        [short], signs = warning(close, now)
        self.assertEqual(short["runs_out_at"], now + 2 * H)
        self.assertIn("At this pace it runs out by", short["text"])
        exhausted = self.reading(100, now + 2 * H, reset)
        [out], new = warning(exhausted, now + 2 * H)
        key = "quota claude seven_day:fable"
        self.assertIn("Fable", out["text"])
        self.assertEqual(out["status"], "exhausted")
        self.assertNotEqual(signs[key]["seen"], new[key]["seen"])
        self.assertEqual(warning(exhausted, now + 3 * H)[1][key]["seen"], new[key]["seen"])
        self.assertEqual(warning(exhausted, reset + 1)[0], [])

    def test_claude_events_do_not_extend_the_age_of_model_samples(self):
        now = time.time()
        reset = now + 10 * H
        self.reading(50, now - 6 * H, reset)
        self.reading(80, now - 5 * H, reset)
        latest = hq.note_claude_event({"rate_limit_info": {"utilization": .4, "rateLimitType": "five_hour",
                                                          "resetsAt": now + H}}, now)
        view = next(w for w in hq.summary(latest, now)["windows"] if w.get("model"))
        self.assertEqual(view["pct_per_hour"], 30)

    def test_watch_deduplicates_reset_jitter_and_a_forecast_that_returns(self):
        now = time.time()
        reset = now + 5 * H
        key = "quota claude seven_day:fable"

        def watch(told, status=None, resets_at=reset, stamp=now):
            look = {"stamp": stamp, "builds": [], "proj": {}, "loops": [], "broken": [], "since": {},
                    "quota_warnings": [{"host": "claude", "window": "seven_day:fable", "status": status,
                                        "resets_at": resets_at, "text": status}] if status else []}
            told, new = agent_loop.watch_new_signs(told, agent_loop.watch_signs(look), stamp)
            return {**told, **{k: v["seen"] for k, v in new.items()}}, list(new)

        told, wake = watch({}, "running_short")
        self.assertEqual(wake, [key])
        told, wake = watch(told)
        self.assertEqual(wake, [])
        told, wake = watch(told, "running_short", reset + 60)
        self.assertEqual(wake, [])
        told, wake = watch(told, "exhausted", reset + 60)
        self.assertEqual(wake, [key])
        told, wake = watch(told, "exhausted", reset)
        self.assertEqual(wake, [])
        told, wake = watch(told, "running_short", reset)
        self.assertEqual(wake, [])
        _, wake = watch(told, "running_short", reset + 7 * 24 * H, reset + 2 * H)
        self.assertEqual(wake, [key])

    def test_a_banked_reset_wakes_the_lead_once_a_status_and_after_agreement_only_to_redeem(self):
        def watch(told, status, agreed=False):
            plan = {"id": "r1", "status": status, "agreed": agreed, "say": status, "raise_with_user": status != "on_track"}
            look = {"stamp": 1.0, "builds": [], "proj": {}, "loops": [], "broken": [], "since": {},
                    "reset_plans": agent_loop.look_reset_plans([{"plans": [plan]}])}
            told, new = agent_loop.watch_new_signs(told, agent_loop.watch_signs(look), 1.0)
            return {**told, **{k: v["seen"] for k, v in new.items()}}, [v["text"] for v in new.values()]

        told, wake = watch({}, "behind")
        self.assertIn("Propose a plan", wake[0])
        for status, agreed in (("on_track", False), ("behind", False), ("behind", True), ("will_be_lost", True)):
            told, wake = watch(told, status, agreed)
            self.assertEqual(wake, [], (status, agreed))
        told, wake = watch(told, "redeem_now", True)
        self.assertIn("tell them it's time", wake[0])
        told, wake = watch(told, "behind", True)
        self.assertEqual((wake, watch(told, "redeem_now", True)[1]), ([], []))

    def test_codex_outlook_uses_recent_pace_instead_of_wide_package_costs(self):
        rate = agent_loop.quota_rate(80, 12, {"runs": [0, 20, 200], "other": [0, 0, 0], "hours": 2})
        summary = agent_loop.quota_summary({"rate": rate, "used_percent": 80, "resets_at": "2026-12-01T22:00:00Z",
                                            "recent": {"hours": 2, "burn": {}}, "complete": True,
                                            "forecast": {"verdict": "0% to 335% needed", "warn": True}})
        self.assertEqual(summary["runs_out"], "2026-12-01T12:00:00Z")
        self.assertIn("At this pace", summary["verdict"])
        self.assertNotIn("335%", summary["verdict"])


class Launches(support.Repo):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(hq, "STATE_DIR", self.root / "host-quota"))
        self.enterContext(mock.patch.dict(os.environ, {"AGENT_RELAY_QUOTA_DIR": str(hq.STATE_DIR),
                                                        "ORCHESTRATE_CODEX": agent_loop.CODEX,
                                                        "ORCHESTRATE_CLAUDE": agent_loop.CLAUDE,
                                                        "ORCHESTRATE_VISIBLE": "0", "FAKE_PLAN": "create"}))
        path = self.wt / "ORCHESTRATE.md"
        path.write_text(path.read_text() + TABLE)
        self.commit_all()

    def cli(self, verb, *args):
        result = subprocess.run([sys.executable, str(agent_loop.LOOP), verb, "--worktree", str(self.wt), *args],
                                text=True, capture_output=True, timeout=60)
        try:
            return json.loads(result.stdout.splitlines()[-1])
        except (IndexError, ValueError):
            self.fail(result.stdout + "\n" + result.stderr)

    def reading(self, host, used):
        stamp = time.time()
        hq.record({"host": host, "read_at": stamp, "windows": [{"name": "seven_day", "label": "weekly",
                                                               "used_pct": used, "resets_at": stamp + 12 * H}]})

    def test_empty_codex_routes_reviews_to_claude_and_stops_when_both_are_out(self):
        self.write_done([support.work_package("WP1", "not_started", ["open"], inspect="captures"),
                         support.work_package("WP2", "not_started", ["open"])])
        self.commit_all()
        built = self.run_loop()
        self.assertEqual(built["result"], "READY_FOR_REVIEW", built)
        self.assertNotIn("--host", built["next"]["argv"])
        self.reading("codex", 100)
        self.reading("claude", 40)
        reviewed = self.review(commit=built["commit"])
        self.assertEqual((reviewed["result"], reviewed["host"]), ("REVIEWED", "claude"), reviewed)
        before = len(self.calls())
        self.reading("claude", 100)
        paused = self.cli("plan", "--task", "plan PAY")
        self.assertEqual(paused["result"], "HOST_FAILED", paused)
        self.assertTrue(paused["routing_unavailable"], paused)
        self.assertEqual(len(self.calls()), before)

    def test_a_label_carries_from_the_planner_to_its_work_packages_and_design_review(self):
        said = ("--said", "Codex may do the demo's plans and reviews")
        saved = self.cli("settings", "--set", "Routing", "Everything | claude |\nPlanner, Reviewer for demo | codex |",
                         *said)
        self.assertEqual(saved["result"], "SAVED", saved)
        self.assertEqual({x["work"]: x["host"] for x in saved["reads_as"]["now"]}, {
            "planner": "claude", "builder": "claude", "reviewer": "claude", "design reviewer": "claude",
            "planner for demo": "codex", "reviewer for demo": "codex", "design reviewer for demo": "codex"})
        now = self.cli("routing")
        self.assertEqual((now["result"], now["now"]), ("ROUTING", saved["reads_as"]["now"]))
        planned = self.cli("plan", "--task", "plan PAY", "--label", "demo", "--one-step")
        self.assertEqual((planned["result"], planned["routed"]["host"]), ("PLANNED", "codex"), planned)
        prof = agent_loop.profile(self.wt)
        record = json.loads(agent_loop.show(self.wt, agent_loop.base_ref(prof), agent_loop.record_rel(prof, "PAY")))
        self.assertEqual(record["tasks"][-1]["label"], "demo")
        self.assertEqual({e.get("label") for e in record["work_packages"].values()}, {"demo"})
        first = next(iter(record["work_packages"]))
        for work_package in (first, "design"):
            self.assertIn("demo", agent_loop.work_names(self.wt, prof, "PAY", work_package))
        plain = self.cli("plan", "--task", "plan PAY", "--module", "PAY", "--one-step")
        self.assertEqual(plain["routed"]["host"], "claude", plain)

    def test_the_lead_can_tell_a_work_packages_reviewer_something(self):
        self.write_done([support.work_package("WP1", "not_started", ["open"], inspect="captures")])
        self.commit_all()
        self.assertEqual(self.run_loop()["result"], "READY_FOR_REVIEW")
        reviewed = self.cli("review", "--module", "WATER", "--work-package", "WP1", "--one-step",
                            "--brief", "The gpu check fails since this landed")
        self.assertEqual(reviewed["result"], "REVIEWED", reviewed)
        self.assertIn("The lead adds:\n\nThe gpu check fails since this landed", self.prompt(self.calls()[-1]))

    def test_all_out_builder_leaves_the_message_for_its_next_turn(self):
        for host in ("codex", "claude"):
            self.reading(host, 100)
        result = self.run_loop(message="Keep the captured evidence")
        self.assertEqual(result["result"], "HOST_FAILED", result)
        [saved] = result["pending_messages"]
        self.assertIn("Keep the captured evidence", Path(saved).read_text())
        self.assertFalse(self.log.exists())

    def test_saved_legacy_run_routes_and_a_new_pin_requires_a_reason(self):
        self.reading("codex", 100)
        self.reading("claude", 20)
        words = ["run", "--worktree", str(self.wt), "--module", "WATER", "--host", "codex",
                 "--review-host", "codex"]
        folder = agent_loop.loop_dir(self.wt) / "results"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "WATER-WP0-review.json").write_text(json.dumps({
            "version": "3.4.0", "next": {"argv": ["python3", "/old/agent_loop.py", *words]}}))
        refused = self.cli("run", *words[3:], "--effort", "high")
        self.assertEqual(refused["result"], "ERROR", refused)
        self.assertIn("--why", refused["error"])
        self.assertFalse(self.log.exists())
        result = self.cli("run", *words[3:])
        self.assertEqual(result["result"], "REVIEWED", result)
        self.assertEqual([(s["result"], s["routed"]["host"]) for s in result["steps_run"]],
                         [("READY_FOR_REVIEW", "claude"), ("READY_FOR_REVIEW", "claude"), ("REVIEWED", "claude")])
        self.assertNotIn("host_pin", result)

    def test_upgrade_start_routes_both_forms_of_saved_resume(self):
        prof = agent_loop.profile(self.wt)
        words = ["run", "--module", "WATER", "--worktree", str(self.wt), "--host", "codex",
                 "--review-host", "codex", "--message", "The captured trace", "--one-step"]
        for saved in ({"upgrade_resume": words},
                      {"next": {"argv": ["python3", "/old/agent_loop.py", *words]}}):
            line = {"version": "3.4.0", "stopped_because": agent_loop.UPGRADE_STOP, **saved}
            with self.subTest(saved=saved), mock.patch.object(agent_loop, "latest_result", return_value=line), \
                    mock.patch.object(agent_loop, "supervisor_launch") as launch:
                self.assertTrue(agent_loop.start_run(self.wt, prof, "WATER"))
            self.assertEqual(launch.call_args.args[0][2:], words[:5] + words[-3:-1])
        routine = {"version": "3.4.0", "result": "UNBLOCKED",
                   "next": {"argv": ["python3", "/old/agent_loop.py", *words[:-3]]}}
        self.assertTrue(agent_loop.routine_start(routine, "WATER", prof))

    def test_bad_route_keeps_the_launch_and_supervisor_available(self):
        with mock.patch.object(agent_loop, "route", side_effect=ValueError("bad quota reading")):
            result = self.run_loop()
            self.assertEqual(result["result"], "READY_FOR_REVIEW", result)
            self.assertEqual(self.fill_after_route_failure(), [])

    def fill_after_route_failure(self):
        prof = agent_loop.profile(self.wt)
        look = {"free": 1, "loops": [], "steps": {"WATER": {"status": "can_start"}}, "running": {}}
        with mock.patch.object(agent_loop, "latest_result", return_value={"result": "HOST_FAILED",
                                                                          "routing_unavailable": True}), \
                mock.patch.object(agent_loop, "start_run", return_value=True):
            return agent_loop.fill_builders(self.wt, prof, look, {})

    def test_supervisor_waits_for_evidence_a_broken_cli_has_recovered(self):
        self.reading("claude", 100)
        self.reading("codex", 20)
        past = datetime.fromtimestamp(time.time() - 2 * agent_loop.HOST_RETRY_S, timezone.utc).isoformat()
        row = {"at": past, "host": "codex", "model": "gpt-6.2-sol", "exit": 1,
               "stderr": "Your token has expired. Please log out and sign in again."}
        with mock.patch.object(agent_loop, "ledger_rows", return_value=[row]):
            self.assertEqual(self.fill_after_route_failure(), [])
            self.assertEqual(agent_loop.route(agent_loop.profile(self.wt), "build", worktree=self.wt)["host"], "codex")
        with mock.patch.object(agent_loop, "ledger_rows", return_value=[row, {**row, "at": agent_loop.now(), "exit": 0}]):
            self.assertEqual(self.fill_after_route_failure(), ["WATER"])

    def test_a_transient_error_retries_in_the_same_builder_session(self):
        attempts = []

        def turn(host, prof, model, effort, tree, prompt, session, timeout, **kwargs):
            attempts.append((host, session))
            if len(attempts) == 1:
                return 0, "builder", "WORKING", "", model
            if len(attempts) == 2:
                return 1, None, "", "HTTP 529 overloaded_error", model
            return 0, "builder", "BLOCKED needs_context: no trace", "", model

        self.reading("codex", 20)
        self.reading("claude", 100)
        with mock.patch.object(agent_loop, "run_turn", side_effect=turn):
            self.assertEqual(self.run_loop()["result"], "BLOCKED")
        self.assertEqual(attempts, [("codex", None), ("codex", "builder"), ("codex", "builder")])

    def test_one_outage_does_not_close_the_host_for_other_runs(self):
        row = {"at": agent_loop.now(), "host": "codex", "model": "gpt-6.2-sol", "exit": 1, "module": "WATER",
               "role": "build", "work_package": "WP1", "stderr": "HTTP 503 Service Unavailable"}
        self.assertIsNone(agent_loop.launch_failure("test quota failed at fixture line 503", 1))
        with mock.patch.object(agent_loop, "ledger_rows", return_value=[row]):
            self.assertEqual(agent_loop.recent_launch_failures(self.wt), {})
        with mock.patch.object(agent_loop, "ledger_rows", return_value=[row, {**row, "module": "OTHER"}]):
            self.assertEqual(agent_loop.recent_launch_failures(self.wt), {})
        with mock.patch.object(agent_loop, "ledger_rows", return_value=[row, dict(row)]):
            self.assertEqual(agent_loop.recent_launch_failures(self.wt), {("codex", None): row["at"]})

    def test_the_supervisor_tries_a_failed_host_again_after_a_while(self):
        # In Thrum a network outage made agy ask for a sign-in; Antigravity took every role, so no turn could
        # succeed on it to clear the failure, and the supervisor started nothing for 6.5 hours
        def ago(minutes):
            return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
        row = {"host": "antigravity", "model": "gemini-4-neon", "exit": 1, "role": "build", "module": "WATER",
               "work_package": "WP1", "stderr": "Please sign in to continue"}
        for minutes, kept in ((5, True), (20, True), (40, False)):
            with mock.patch.object(agent_loop, "ledger_rows", return_value=[{**row, "at": ago(minutes)}]):
                self.assertEqual(bool(agent_loop.recent_launch_failures(self.wt)), minutes < 10, minutes)
                self.assertEqual(bool(agent_loop.recent_launch_failures(self.wt, supervised=True)), kept, minutes)

    def test_backup_keeps_its_session_but_the_next_package_uses_the_primary(self):
        path = self.wt / "ORCHESTRATE.md"
        path.write_text(path.read_text().replace("| Builder  | gpt-6.2-sol    | claude-opus-5-5      |",
                                                 "| Builder  | gpt-6.2-sol    | claude-opus-5-5 backup |"))
        self.write_done([support.work_package("WP1", "not_started", ["open"]),
                         support.work_package("WP2", "not_started", ["open"])])
        self.commit_all()
        self.reading("codex", 100)
        self.reading("claude", 20)
        with mock.patch.dict(os.environ, {"FAKE_PASS": "0", "FAKE_REPLY": "BLOCKED needs_context: no trace"}):
            blocked = self.run_loop()
        self.assertEqual((blocked["result"], blocked["ran_on"]["host"]), ("BLOCKED", "claude"), blocked)
        self.reading("codex", 20)
        resumed = self.run_loop(message="Use the captured trace.")
        self.assertEqual((resumed["work_package"], resumed["ran_on"]["host"], resumed["thread"]),
                         ("WP1", "claude", blocked["thread"]), resumed)
        fresh = self.run_loop()
        self.assertEqual((fresh["work_package"], fresh["ran_on"]["host"]), ("WP2", "codex"), fresh)

    def test_a_fresh_codex_rollout_covers_an_app_server_quota_failure(self):
        now = time.time()
        with mock.patch.dict(os.environ) as env:
            env.pop("ORCHESTRATE_NO_QUOTA_READ", None)
            with mock.patch.object(agent_loop, "read_codex_quota", return_value={"error": "app server failed"}):
                with mock.patch.object(agent_loop.codex_quota, "latest_sample", return_value=(now - 60, 100, now + H)):
                    picked = agent_loop.route(agent_loop.profile(self.wt), "build", exclude={"claude"})
        self.assertIsNone(picked["host"], picked)
        self.assertIn("0% left", picked["others"][0]["why"])

    def test_planner_skips_known_fable_exhaustion_without_changing_settings(self):
        now = time.time()
        hq.record(hq.claude_control_reading({"rate_limits": {"seven_day": {"utilization": 89},
                           "model_scoped": [{"display_name": "Fable", "utilization": 100,
                                             "resets_at": hq.iso(now + 5 * H)}]}}, now))
        self.reading("codex", 50)
        path = self.wt / "ORCHESTRATE.md"
        before = path.read_text()
        result = self.cli("plan", "--task", "plan PAY", "--one-step")
        self.assertEqual((result["result"], result["host"]), ("PLANNED", "codex"), result)
        [other] = result["routed"]["others"]
        self.assertIn("Fable", other["why"])
        self.assertEqual(path.read_text(), before)
        self.assertEqual(len([c for c in self.calls() if c["role"] == "plan"]), 1)

    def test_run_continues_after_switching_an_owed_design_review(self):
        self.write_done([support.work_package("WP1", "not_started", ["open"])], design_ok=False)
        self.commit_all()
        codex = Path(agent_loop.CODEX)
        original = codex.read_text()
        codex.write_text(original.replace('if os.environ.get("FAKE_EXIT"):',
                                           'if role == "review":\n    print("Usage limit reached", file=sys.stderr)\n'
                                           '    sys.exit(1)\nif os.environ.get("FAKE_EXIT"):'))
        self.reading("codex", 20)
        self.reading("claude", 50)
        with mock.patch.dict(os.environ, {"FAKE_REVIEW": "design"}):
            result = self.cli("run", "--module", "WATER")
        steps = result["steps_run"]
        self.assertEqual([step["result"] for step in steps[:3]],
                         ["HOST_FAILED", "REVIEWED", "READY_FOR_REVIEW"], result)
        self.assertEqual(steps[1]["routed"]["host"], "claude")
        self.assertEqual(self.read_record()["design"]["verdict"], "ok")

    def test_planner_retries_failed_fable_and_records_the_original_pin(self):
        claude = Path(agent_loop.CLAUDE)
        original = claude.read_text()
        claude.write_text(original.replace('if os.environ.get("FAKE_EXIT"):',
                                            'if role == "plan":\n    print("Unrecognized model", file=sys.stderr)\n'
                                            '    sys.exit(1)\nif os.environ.get("FAKE_EXIT"):'))
        rejected = self.cli("plan", "--task", "plan PAY", "--host", "claude")
        self.assertIn("--why", rejected.get("reason", "") + rejected.get("error", ""))
        self.assertFalse(self.log.exists())
        self.reading("codex", 50)
        self.reading("claude", 30)
        result = self.cli("plan", "--task", "plan PAY", "--host", "claude", "--why", "Try Fable on this design")
        planners = [s for s in result["steps_run"] if s["step"].startswith("plan")]
        self.assertEqual([s["result"] for s in planners], ["HOST_FAILED", "PLANNED"], result)
        self.assertEqual([s["routed"]["host"] for s in planners], ["claude", "codex"])
        flow = self.cli("flow")
        self.assertEqual([pin["why"] for pin in flow["host_pins"]], ["Try Fable on this design"])
        usage = {row["model"]: row["turns"] for row in agent_loop.quota_model_usage(
            self.wt, agent_loop.since_stamp(24)) if row["host"] == "claude"}
        self.assertEqual(usage, {"claude-fable-5-2": 1, "claude-opus-5-5": 1})

    def test_models_checks_the_cli_even_when_catalogue_lists_the_stale_id(self):
        with mock.patch.object(agent_loop, "cli_model_ids", return_value={"fable", "claude-fable-5-1",
                                                                         "claude-opus-5-5"}) as read:
            printed = self.printed(agent_loop.cmd_models, worktree=str(self.wt), host="claude", json=True)
        findings = json.loads(printed)["table"]
        self.assertTrue(any("claude-fable-5-2 isn't advertised" in line for line in findings), findings)
        read.assert_called_once_with("claude")


class ModelDiscovery(support.Clean):
    def test_codex_checks_hidden_models_on_every_page(self):
        rpc = mock.Mock(side_effect=[{"data": [{"model": "gpt-one"}], "nextCursor": "next"},
                                     {"data": [{"model": "gpt-two"}]}])
        self.assertEqual(agent_loop.relay_models.cli_ids("codex", "codex", rpc=rpc), {"gpt-one", "gpt-two"})
        self.assertEqual([call.args[1] for call in rpc.call_args_list],
                         [{"includeHidden": True, "limit": 100, "cursor": None},
                          {"includeHidden": True, "limit": 100, "cursor": "next"}])

    def test_antigravity_only_reads_ids_from_model_rows(self):
        listing = "Fetching available models...\ngemini-4-neon-high\tGemini 4 Neon (High)\n"
        self.assertEqual(agent_loop.relay_models.agy_ids(listing), {"gemini-4-neon-high"})
