# Fixes to batch 3

Read `briefs/common.md` and `briefs/batch3-main-and-machine.md` beside this file first: they say what batch 3 was
for. Batches 1 to 4 and the fixes to batches 1 and 2 are in the tree, uncommitted.

An independent review of batch 3 found the problems below by reading the code. Batch 4 has changed the file since,
so check each one against the code as it is now before you change anything. If one isn't real, or its fix would cost
more than the problem, leave it and say why.

The outcomes that matter: a real fault on the main branch still reaches the lead as a failure, with a planner
suggested when it is a regression, while a machine problem is reported as one. The lead is never sent the wrong way
by a probe. And the disk stops growing with copies the script made, without ever touching work that is still live.

1. **Real regressions classed as load** (`check_infrastructure`, `main_check_result`, `broken_base`). Exit 124 is
   labelled `timeout`, and output with "argument list too long", "no space left on device" or "disk quota exceeded"
   is labelled `checkout`, and an attempt with a cause no longer counts as a failure. So a check that hangs or times
   out on every attempt never fails, is never bisected and never suggests a fix, and items that ask that check wait
   for ever. A base that times out or prints "Argument list too long" counts as passing in `broken_base`, so
   `main_broken` is never set and each builder's merge is blamed on its own branch with "passed without it". In
   Thrum, "Argument list too long" was a real code fault, fixed in Game SDK WP22, not the checkout. A timeout that
   holds on retry is a fault of the code as much as a crash is. Classification should help the lead tell a machine
   problem from a code problem, but a cause that holds through the retries must still end in a failure the lead
   hears about.
2. **The access check breaks the move to a visible session** (`cmd_run`, `review_turn`). A passing access check turns
   `needs_access` into `needs_context`. But a headless run stops `needs_access` because access items need a visible
   session, and on a healthy machine the check passes, so the "run visible" next is lost and the lead is told to find
   a missing fact. A visible run's lifts don't cover `needs_context`, and a review gets a next that runs the same
   headless review again. The probe is meant to catch a builder that misread the machine, not to override the
   reason a headless session can't do the work.
3. **A verify checkout with a stray untracked file is never removed** (`disposable_verify`). Any non-empty
   `git status` keeps it: idle pruning skips it and `cleanup --yes` refuses it as "unfinished edits". `verify_tree`
   already forces a checkout and cleans when it reuses one, so nothing in it was ever kept. One test-output file can
   pin a checkout of several GB for good.
4. **Background jobs now have a lifetime** (`cmd_background`, `background_job`, `job_state`). Every job is killed
   after 9000 s by default, including long captures and test runs the help sends to `background`, and the builder
   prompts don't mention `--timeout`. The deadline uses `time.monotonic()`, which doesn't advance while macOS sleeps,
   while `job_state` uses wall-clock age, so after a sleep a live job can be judged gone: `wait` returns and `cleanup`
   may delete its log. The aim of item 7 was to find jobs that are orphaned or stuck, not to cap honest long ones.
5. **Some jobs get no owner** (the owner lookup in `cmd_background`). It needs `where` to equal the run's resolved
   `agent_worktree` exactly, so a call from a subdirectory, a symlinked path, or a visible or app session gets none.
   That job isn't stopped when its run ends, and if it is a merge or has a role it keeps a quiet window from starting
   for up to 2.5 hours.
6. **`builders 0` refuses the quiet run itself.** The REFUSED check runs before `alone` is worked out, so
   `run --quiet` is refused while the working number is 0, the combination the Thrum lead used.
7. **A quiet window can end before it starts.** Running builders aren't paused, so the window waits for every turn
   already under way, and `--quiet-max` counts that wait: `--quiet-max 45m` beside a two-hour builder turn holds every
   new start for 45 minutes, then reports PAUSED having timed nothing. Item 18 asked for builders to be paused at a
   safe point, so the quiet work can start soon and the paused builders carry on afterwards.
8. **A minor one**: `remove_detached_checkout` now calls `rmtree` without `ignore_errors`, and `verify_tree` doesn't
   catch the error from pruning, so a leftover folder with no `.git` and read-only contents would crash a run, review
   or merge.

Each fix needs a test that fails without it. Run the whole suite at the end, and report in under 400 words what you
changed for each, or why you left it.
