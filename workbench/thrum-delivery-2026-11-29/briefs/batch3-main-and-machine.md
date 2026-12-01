# Batch 3: the main branch and the machine

Read `briefs/common.md` beside this file first.

The outcome this batch is after: a red main branch, a full disk or a timing that needs a quiet machine costs the
time it really needs, not the whole build, and the lead stops doing the machine's housekeeping by hand. In Thrum the
lead cleared disk by hand dozens of times, triaged every main-check failure itself because the script suggested a
fix planner for each, wrote fake job records to get past a process-ID bug, sat with every builder idle for hours
while main was red, and held the machine quiet by hand four times for one timing run.

Your items in `IMPROVEMENTS.md`:

- **7. Make a job's process ID check safe against reuse** (the lead's fix 5).
- **8. Clean up the script's own copies without asking, and keep evidence on a rule**, with the lead's suspicion
  that builders could clear their own large folders when a work package is Done, and the update's finding that the
  main-check checkouts grow too (one reached 63 GB and broke a test with "Argument list too long"). Evidence
  retention should follow the consent record that batch 1 built; read how it stores consents before you use it.
- **9. Don't stop every builder while main's tests fail**, with the lead's fix 3: say whether a main-check failure
  is load, a real regression or the check's own checkout before suggesting a fix planner, and whether it still
  fails on the current tip.
- **16. A project setting for waking the display and checking access**, run before the script accepts
  `needs_access`. Agents kept inventing their own probe and trusting it over what the user had said about the
  machine.
- **18. A quiet window**, with the lead's fixes 1, 2 and 10.

On item 18, read what already exists before you design anything. A work package whose done-when entry has
`"alone": true` already gets a quiet window: its run claims `quiet.json`, waits for the agents already working,
main-branch checks included, and holds new builder turns, reviews, planners and main-check runs until it ends (see
`QUIET_FILE` and `quiet_wait` in `agent_loop.py`). Thrum's timing work wasn't marked `alone`, so the builder blocked
`needs_hardware`, whose text told the lead the user had to be at the machine, and the lead built the window by hand.
So the gaps are probably these: a way for timing work that wasn't planned as `alone` to get the window without
waiting for a replan; a block reason for "this needs a quiet machine" that tells the lead it can provide one; jobs a
paused run left in the background; `builders 0`; and the idle-capacity warnings while a window is open. Check each
against the code, and fix what is really missing.
