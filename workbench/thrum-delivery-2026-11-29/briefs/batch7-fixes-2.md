# Second fixes to batch 7

Read `briefs/common.md`, `briefs/batch7-flakes-and-disk.md` and `briefs/batch7-fixes.md` beside this file first.
Batch 7 and its first fixes are in the tree, uncommitted, as 3.5.1, and the suite passes (883 tests).

A second independent review found that judging by test names now works in mocks but misreads Thrum's real output,
so 3.5.1 still can't ship. Its scripts are in
`/private/tmp/claude-501/-Users-ryannel--claude-spares-spare-WPXb0B/47d3acc7-6d5e-4140-ad34-11aa4f44697e/scratchpad/rev7b/`
(`t4.py` to `t9.py`; `t8.py` replays Thrum's saved main-check runs, `t9.py` mocks the merge path). Thrum's logs under
`~/Workspace/thrum/.git/orchestrate/` (`checks/`, `main-checks/`, `check-runs.jsonl`) are yours to read, not to
write. Check each finding against the code and the logs before you change it.

The outcome is the same two-sided one as before, and the test is now Thrum's real output rather than mocks: replayed
over Thrum's saved runs, a real break is caught and blamed on the right commit, a flake blames nobody, and the lead
is woken once per problem.

1. **Tests the project's own check stopped, ran again and passed are counted as failures**
   (`check_failure_diagnostics`, feeding `failed_test_labels`, `confirmed_failure`, `merge_candidate`,
   `compare_merge_base` and `broken_base`). Thrum's `./dev check` stops any test running past 10 s and runs those again
   alone. The pattern picks up every first-pass `FAIL [10.0s]` or `TIMEOUT` line, and nextest's summary listing them
   again. In `checks/7aec98c4…stderr`, 119 tests were stopped and then "119 tests run: 119 passed", and the only real
   failure was `script suites`. In workspace-tests log `20261201-165017-3de63bb2c9d4`, 76 timed out and 76 passed on
   the rerun, and the real failure was `repository guards`, which names no test. The results:
   - a break that names no test (clippy, a repository guard, the 2D profile guard, a compile error) comes with a
     different set of stopped tests each attempt, so it is called a flake and lands;
   - when the stopped tests overlap, an innocent branch is rejected as "failed twice with your branch and passed
     without it", the same complaint the Thrum lead recorded (29 of 61 consecutive failing merge runs on 1 December
     share such a name);
   - replayed, every workspace-tests run since 30 November with two failing attempts becomes `fail` with 8 to 87
     "confirmed" GPU tests, Waters WP14 is blamed again, and `flow` and a fix planner's task would name the wrong tests;
   - two baseline runs with overlapping stopped tests make `broken_base` call main broken for every request.
   The reviewer suggests dropping a test that later passes in the same output, and treating a run whose failing step
   isn't a test step as naming no tests. Thrum's `./dev` also prints the tests that fail the check under a line
   beginning "each fails the check unless", but orchestrate runs other projects too, so whatever you choose should
   read common test runners' output correctly without depending on Thrum's wording.
2. **Flake wakes repeat on nearly every run** (`watch_signs`). There is one wake per test in `repeated_flakes`, and the
   overlap changes each run, so new keys wake the lead almost every hourly run. One wake per check, with the tests in
   its text, is the reviewer's suggestion.
3. **A deferred merge can hold the queue for hours, and wakes once per turn** (`run_queue`, `merge_delay`). Saved
   requests stay at the head of the queue for as many turns as keep adding attempts, with no cap, and a baseline
   bisect inside a merge can take hours of 11 to 48 minute runs while new requests wait. `merge_delay` restarts its
   clock at each turn, so every long turn wakes the lead again.
4. **Minor:** `check_infrastructure` treats exit 124 as a code failure, so one load timeout that names no tests,
   beside any other failure, makes `confirmed_failure` return an empty set and the verdict "fail", and a baseline pass
   then rejects the branch.

The reviewer confirmed these hold and should stay as they are: locks are released when a budget expires, only verified
work lands when time runs out (nested splits included), saved attempts are keyed by files and attempt number, the disk
wake rearms only at 20 GB and 6 hours, and old-script requests share the queue lock.

Each fix needs a test that fails without it, and include as fixtures a trimmed copy of the two Thrum outputs named in
finding 1, in `tests/orchestration/`. At the end, replay Thrum's saved runs as `t8.py` does, and report the verdicts:
how many runs are now fail, flake or unjudged, which commits would be blamed, and why. Run the whole suite, and report
in under 500 words.
