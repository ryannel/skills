# Fable 5.2's review of plan.md

2 December 2026, against 3.6.2. Read-only. Summary of its points, as reported; the full report is in the session
transcript.

1. Step 0's numbers are already on disk. Done per day from the RECORD.json files at main's tip: 25 Nov 27, 26 Nov 23,
   27 Nov 14, 28 Nov 14, 29 Nov 19, 30 Nov 15, 1 Dec 9, 2 Dec 5 (to 16:13 UTC). The slowdown began on 27 November in
   the merge and test path: the test command's median went from about 6.5 to 13.6 min, its failure share from
   35-42% to 70%, and the median builder merge from 8-11 to 63 min (90th percentile 156 min). On 1 December 47 of 79
   builder merges failed. Timed-out turns spent 91% of their tool time in `wait` and `clock.sleep`.
   - The history shows no Done after 24 November because `history_work_packages` runs only from `history` and
     `dashboard`, not from the sweep after each turn.
   - 152 of 365 refusals have no detail, including all 94 Invalid ones, because `result_events` never reads
     `problems`. `merges.jsonl` has no reason for most failed merges.
2. Step 1 must keep the `bisect` and `culprit` keys of a main-branch check's run record: Thrum's
   `scripts/test_exact_baselines.py` asserts them, so changing them turns main red on install.
3. The script never starts a fix planner, and the lead is already woken for every red main, so the plan's night-time
   exception is new automation; cut it. Keep the `[check-failure:<id>]` formula and let the lead carry the id. Add a
   way to stop a main-branch check. Removing `main_moved_since` costs the lead 3-5 restarts a day by hand. The
   culprit branches for the test command are already dead code; `main_check_verdict` and `check_infrastructure` are
   the retry rule and stay; the `older_*` code can go.
4. Step 4 must keep restarting runs an install stopped (`upgrade_resume` is fully decided). `legacy_run_words` serves
   dormant modules and can't just go. Blocked, Invalid and decisions already go to the lead. A count stops restart
   loops: a supervisor-started run that ends twice the same way with no new commit goes to the lead. Planner starts:
   next stretch only; plan_ahead depends on the Needs-cell parser, ignores holds, and needs a cap.
5. Step 2: the Invalid results still on disk are refusals, not format slips. Scope it to reviewers, about 20 lines,
   through `one_session`'s `owed` callback.
6. Step 3: `stuck_next` only orders two commands for the lead; cut it. `within_design_next`: pass the `Human
   decides` line through verbatim instead of a field.

Order: ship the history fixes now; weigh the merge path before step 1; judge each step by its own measure, not Done
per day; add a `changed` note when `stages/4-build.md` changes. Waking the lead: every time, no hours setting.
