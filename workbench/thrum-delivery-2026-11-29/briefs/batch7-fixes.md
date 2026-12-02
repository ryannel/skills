# Fixes to batch 7

Read `briefs/common.md` and `briefs/batch7-flakes-and-disk.md` beside this file first. Batch 7 is in the tree,
uncommitted, as 3.5.1.

An independent review found that batch 7 fails open on a project like Thrum, so it can't ship as it stands. The
reviewer's scripts are in `/private/tmp/claude-501/-Users-ryannel--claude-spares-spare-WPXb0B/47d3acc7-6d5e-4140-ad34-11aa4f44697e/scratchpad/`
(`t1.py` mocks merge runs; `t2.py` and `t3.py` recompute the new signatures over Thrum's saved workspace-tests runs
in `~/Workspace/thrum/.git/orchestrate/main-checks`, which you may read but not write). Check each finding against
the code before you change it; if one isn't real, say why.

The outcome batch 7 was for still stands: a flake blames nobody, and a merge is rejected only for something the
branch broke. The review shows the other half matters as much: a real break must still be rejected, bisected and
reported, on a project where flaky tests fail beside it in almost every run. Thrum is that project: nearly every
failing run there has GPU TIMEOUT lines that differ from one attempt to the next, next to real failures that repeat.

1. **Any difference between two failing runs is called a flake** (`merge_candidate`, `merge_candidate_result`,
   `main_check_verdict`, `settle_batch`, and `check_failure_signature`). The signature is the whole set of failure
   lines, messages included, or the raw tail when none are recognised, and any difference makes the verdict
   `load_or_flake`, which the merge path treats as `ok`. With mocked runs, a branch that always breaks `test_a`
   landed when a flaky `test_b` failed in only one run, when the assertion message carried a varying id, and when
   the output had no recognised failure lines. A whole batch lands the same way, and a broken main is never reported
   because every candidate's runs differ. On Thrum's real run `1796094534709-d5f654913252`, both attempts share four
   identical FAIL lines, one a CPU unit test, yet it is judged a flake because the TIMEOUT lines differ. The reviewer
   suggests judging on the tests that fail in every attempt, by name, and comparing those without the branch or
   before the commit. When the output names no tests at all, the script can't tell a flake from a break, and failing
   closed is the safe side there.
2. **A bisect turns regressions into flakes** (the bisect step that relabels a confirmed failure differing from the
   tip's, and `broken_base.state` in the merge path). If commit X breaks `a` and a later Y breaks `b`, a midpoint
   that fails only `a` stops the bisect with `no_culprit`. The same happens when an assertion message changes between
   commits. A step that fails consistently is a failure, even if it isn't the tip's whole failure.
3. **The one-hour budget against Thrum's test times** (`MERGE_BUDGET_S`). `./dev check` took a median of 651 s and a
   maximum of 2909 s over 81 runs in `check-runs.jsonl`. A failing candidate costs two runs, and the comparison
   without it up to two more, so a failing batch often runs out of budget and every request still waiting gets "run
   merge again", and the queue churns. The budget is there so one merge can't hold the lock for hours; find a shape
   that keeps that without sending the queue round in circles. The reviewer found lock release and "only verified
   work lands on expiry" sound, so keep those.
4. **Wakes repeat.** The queue-stall wake's `seen` is the lock holder's ticket, or the oldest request's time, so once
   the oldest request has waited 45 minutes, each new batch holder wakes the lead again while the queue is moving,
   and so does a records-only landing holding the `records` lock. `main_broken` now also lists runs that passed on
   retry, whose failure ID hashes the exact set of flaky tests, so each main-check run on Thrum wakes the lead, passing
   runs included, and `flow` says "failing for" about them. A flake is worth showing in `flow`; it's worth a wake when
   the same tests keep flaking, since that is something the lead can act on.
5. **Minor.** `land_batch` keeps keys from an earlier failed try, so a request that lands after a push retry can
   record `main_broken: true` or `flaky` in `merges.jsonl`. There is an unreachable duplicate `return` near
   `merge_candidate`.

Each fix needs a test that fails without it, including the three mocked cases in finding 1 and the X/Y bisect in
finding 2. Run the reviewer's `t2.py`/`t3.py` idea against Thrum's saved runs once more at the end and report what the
new verdicts would have been for them. Run the whole suite, and report in under 500 words.
