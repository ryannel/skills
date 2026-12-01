# Fixes to batch 4

Read `briefs/common.md` and `briefs/batch4-quota-and-hosts.md` beside this file first: they say what batch 4 was
for. Batches 1 to 4 and the fixes to batches 1 to 3 are in the tree, uncommitted.

An independent review of batch 4 found the problems below. It worked from the tree as it stood straight after batch
4, and ran small scripts against copies of real data: Thrum's result files and the stored quota readings in
`~/.cache/agent-relay/quota`. Its scripts are in
`/private/tmp/claude-501/-Users-ryannel--claude-spares-spare-WPXb0B/47d3acc7-6d5e-4140-ad34-11aa4f44697e/scratchpad/rev/`
(`ev.py`, `signs.py`, `pin.py`, `stick.py`). The batch 3 fixes have changed the file since, so check each one
against the code as it is now. If one isn't real, or its fix would cost more than the problem, leave it and say why.
You may read Thrum's files and the quota cache; don't write to either.

The outcomes that matter: a project upgrading from 3.4.0 keeps running with no hand steps, the lead hears about a
quota problem once and again only when it changes, routing reads each model's real window, and a builder's session
isn't abandoned for a blip.

1. **Saved `run --host` commands are refused after the upgrade.** `resolve()` exits with "--host overrides the
   Agents table; give --why" when the table can route. But 3.4.0's `fit_command` added `--host <known host>` to every
   `run` next, and Thrum's result files hold such commands, such as `run --module APPLE-PRESENTATION … --host codex
   --review-host codex` in `.git/orchestrate/results/APPLE-PRESENTATION-WP14-run.json`. A lead running a stored
   `next` is refused, and the supervisor's upgrade-resume path rebuilds the run from `upgrade_resume` or
   `step_words(next)`, so the restarted run exits before writing a result and is likely retried on every tick. The
   `--why` rule is there so a lead's own pin is visible; a `--host` the script wrote itself is not that.
2. **The same quota warning wakes the lead again and again.** In `watch_signs` a warning's seen value is
   `f"{status} {resets_at}"`. Claude reports one reset two ways, 1796147940 from `/usage` and 1796148000 from the
   per-turn event, and in the stored readings the exhausted Fable window's reset changed 209 times in 461 readings.
   A `running_short` warning near its threshold also flips on and off, and each return wakes the lead again.
   `codex_quota.same_window` already compares reset times with a tolerance.
3. **Claude's per-turn Fable window is filed under the wrong model** (`claude_event_windows` in agent-relay's
   `quota.py`). In the stored events, the key `seven_day_overage_included` tracks `seven_day:fable` exactly (81/81,
   then 100/100, then back to 0), but it becomes `seven_day:overage_included` with model `overage_included`, which
   `binding_windows` never ties to `claude-fable-5-2`. Routing then falls back to the Fable reading from the last
   `/usage`, up to 10 minutes old, which is how Fable ran out in Thrum, and a second "Overage_Included exhausted"
   warning appears for the same window. Check the mapping against the real data rather than taking this on trust.
4. **One transient failure moves the work and closes the host.** `cmd_run` now checks `launch_failure` after every
   turn, where it used to take two failed turns, and the pattern matches any `503`, `529`, `overloaded_error` or the
   word "quota" anywhere in stderr. One overload ends the run as `HOST_FAILED` and the chained run carries on
   elsewhere in a fresh session, stranding the builder's session, and `recent_launch_failures` closes that host to
   every module for 10 minutes. Telling a host that can't start agents from one that hiccuped once is the point.
5. **Staying on a work package's host ranks below avoiding backup cells.** The sort key is
   `(pin, backup, avoid, stick, …)`. A work package that moved to a backup host while the primary was out goes back
   to the primary in a fresh session on its next run once the primary recovers, which strands the session it had.
   Item 6 asked that a run keep its host while that host has quota, so its session resumes.
6. **Smaller points.**
   - `burn_rate`'s reset match went from under 3600 s to under 60 s. Claude's two reset values differ by exactly
     60 s, so about half of Claude's readings drop out, and Antigravity's windows at 0%, whose reset moves with each
     reading, get no rate.
   - `routed_host` no longer catches exceptions from `route()`, and `fill_builders` calls `route()` unguarded, so a
     bad quota reading can stop a launch or kill the supervisor. Before, it never did.
   - A CLI that stays broken, signed out for example, makes `recovered_host` restart the run each time the 10-minute
     failure record ages out, a `HOST_FAILED` every 10 minutes for ever, which `COMMAND_HELP` says shouldn't happen.

Each fix needs a test that fails without it. Run the whole suite, and agent-relay's tests, at the end, and report in
under 400 words what you changed for each, or why you left it.
