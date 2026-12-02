# Batch 7: flaky checks, and disk wakes, from Thrum's first hours on 3.5.0

Read `briefs/common.md` beside this file first. 3.5.0 is committed and pushed (`b5fe0c3`), and Thrum moved onto it on
1 December at about 15:40. The tree also has one uncommitted change to `human`'s flag help, which stays. This batch
becomes 3.5.1: bump `VERSION`, both versions in `.claude-plugin/marketplace.json`, the version lists in
`tests/orchestration/test_agent_loop.py`, and add a `CHANGES["3.5.1"]` entry that tells a lead what is different for
it, in the plain style of the entries beside it.

You may read Thrum's files (`~/Workspace/thrum`, including `.git/orchestrate/`), and don't write there or run the
script against it: a live build runs there. Its defect ledger is `.git/orchestrate/defects.jsonl`, and the main-check
logs, merge records (`merges.jsonl`) and check runs (`check-runs.jsonl`) beside it hold the evidence below.

## What the Thrum lead recorded

Thrum's tests include GPU and timing tests that fail now and then under load, and the machine is usually loaded. In
its first three hours on 3.5.0, from 15:30 to 19:40, no builder's code reached the main branch. The lead's records,
quoted:

> main-check long-tests is bisecting e3db084..ff151c16d although ff151c16d itself passed long-tests at 18:32 (log
> 20261201-183259-ff151c16d016-47130-527) and failed at 19:17 (20261201-191719-ff151c16d016-47130-091). The two
> failures are load-dependent: field_occlusion_gpu 'GPU wait: Timeout' after 895 s and recovery_gpu 'world
> independent of GPU: Overload(12)'. [...] Second time today (workspace-tests on 920af08721e1).

> the workspace-tests bisect of the flaky failure on 920af08721e1 blamed 3de63bb2c9d4 (WATERS WP14), but every bisect
> run that failed did so on a different v1-game GPU test [...], each passing on a rerun of the same commit.

> 12 merges queued behind a GATE-TIME merge (pid 95829, 3.4.0 script) that held the merge lock 2h13m. Every batch
> since 16:45 failed with 'exited 1 with your branch ... and passed without it' on load-dependent flakes: script
> suites (test_exact_baselines quiet_process_loss), '2D profile guard' exit 120, water-scene/v1-game GPU tests.

> 3.5.0 disk WARNING_SIGNS wake the lead every time free space dips near 50 GB even with 16-19 h left at the current
> rate (six wakes on 1 Dec afternoon, e.g. 51.7 GB/16.6 h, 51.1 GB/19.3 h, 48.9 GB/18.1 h).

Check each against the code and the logs before you change anything; the lead's reading of a log can be wrong.

## The outcomes wanted

1. **A flaky failure blames nobody.** When a check fails on a commit that has a pass on record, or fails on different
   tests from one try to the next, it is a flake, not a regression: no bisect, no culprit, no fix planner, and the
   lead hears it as a flake with the tests that flaked, so it can decide whether the tests or the machine need work.
   A real regression still has to be caught: a test that fails the same way on retry, and passes before the commit,
   is still blamed. Batch 3's `cause` classification and the batch 3 fixes are where this lives; keep that a fault
   which holds through retries still ends in a failure.
2. **A merge is rejected only for something the branch broke.** "Passed without it" should mean the same failure
   came back with the branch and didn't come without it, not that a different flaky test failed once. When the
   failures are flakes, the merge shouldn't be lost for it, and the builder shouldn't be sent to fix a test it
   never touched. Decide how much retrying that takes, against the cost: every retry holds the merge lock while the
   queue waits.
3. **One merge doesn't hold the queue for hours.** The holder here was still running the 3.4.0 script after the
   upgrade, so check both: whether 3.5.0 itself can hold the merge lock across many retries for that long, and what
   happens to a merge or check started by the old script once the new one is installed. The queue should move, and
   the lead should hear when it doesn't.
4. **Disk wakes the lead only when there is something to do.** A warning with most of a day left at the current
   rate needs no wake; one that will run out within a few hours, or a fall below what builders need, does. Small
   swings around a threshold shouldn't wake it again. The figures can still show in `flow`.

Each fix needs a test that fails without it. Run the whole suite at the end, and report in under 500 words what you
changed for each and what you found in the logs, kept apart from what you suspect.
