# Fourth fixes to batch 7: a merge group reaches its verdict even while main moves

Read `briefs/common.md` and `briefs/batch7-fixes-3.md` beside this file first. The pass-based gate from fixes 3 is in
the tree, uncommitted, and a fourth review found its rule sound: only work that passed with its branch lands, a split
lands only halves it tested, an expired budget lands only verified work, locks are released, and bisect steps need
two failures to count as bad. Keep all of that.

## What the review found

1. **A deferred group loses its saved attempts whenever another merge lands between its turns, so it never reaches a
   verdict** (`run_queue`, `merge_attempt`). `run_queue` puts a deferred group behind the requests that arrived
   during its turn, by rewriting its checkpoint with a newer mtime. Those requests land, main moves, and the next turn
   rebuilds the group on the new tip, where `files_key(tree):index` matches none of the saved attempts, so
   verification starts over. Each turn still counts as progress, so the group is deferred until `turn_limit`, and then
   every member, good branches included, gets "verification limit… Run merge again", and the builders merge again
   round the same loop. The stall wake never fires because other groups keep landing. On Thrum ([broken, good] costs
   four runs at a median of 13 minutes, top tenth 28 to 35), this happens in ordinary use, and a hanging test never
   gets pinned. The reviewer's reproduction is
   `/private/tmp/claude-501/-Users-ryannel--claude-spares-spare-WPXb0B/47d3acc7-6d5e-4140-ad34-11aa4f44697e/scratchpad/rev7d/test_moving_main.py`:
   the existing two-branch split test with an unrelated commit pushed to main between turns.
2. **One broken main wakes the lead again and again** (`test_command_failure_id`, `watch_signs`). With no culprit, the
   key comes from `failed_tests` across both attempts, which includes whichever flaky neighbours failed, so each merge
   that finds main broken can write a new key and a new wake. A key from what stays the same for one broken main, such
   as the commit and the fact that it fails, would hold still.

## The outcome wanted

A merge group, once started, reaches a verdict for each member: landed, or rejected after failing twice and passing
without it. Main moving underneath must not reset it. And one group must not hold everyone else for hours unseen.

The deferral and the one-hour turns were added so one merge couldn't hold the lock for hours. Now that a group must
keep its place for its saved attempts to mean anything, check whether the turns still buy anything. If letting a
group run to its verdict, with the lead woken when the queue has been held long, is simpler and meets the outcome,
prefer it and remove the machinery it replaces. If you keep turns, the group's base and its saved attempts have to
survive another merge landing. Either way, a hanging test must end up pinned on its branch in bounded time: a whole
command that runs to its timeout is a failure, and how often it is retried is yours to weigh against an hour each.

Two things the review raised that stay as they are, so leave them: when the merge's own test command finds main
broken, the queue reports it to the lead without searching for the commit (the scheduled main-branch checks search);
and two flaky failures in a row followed by a pass without the branch still reject the branch, which is the rule
chosen.

## Done looks like

The reviewer's moving-main test, made into a proper test, passes: the bad branch is rejected and the good one lands.
A test with a hanging branch in a batch shows it pinned and the others landed. A test shows one broken main waking
the lead once. Update the 3.5.1 `CHANGES` entry if what it says about merges changes. Run the whole suite, and report
in under 400 words what you changed and what you removed.
