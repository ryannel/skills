# Fixes to batch 2

Read `briefs/common.md` and `briefs/batch2-runs-and-plans.md` beside this file first: they say what batch 2 was
for. Batches 1 and 2 and the fixes to batch 1 are in the tree, uncommitted.

An independent review of batch 2 found the problems below, by reading the code as it stood straight after batch 2.
The fixes to batch 1 have changed the file since, so check each one against the code as it is now before you change
anything. If one isn't real, or its fix would cost more than the problem, leave it and say why.

The outcome that matters most here: a builder's committed or uncommitted work is never left where neither the next
builder nor the lead will find it. Items 1 and 2 are the serious ones. When the script has to move a builder to a
fresh tree, the next builder session should start knowing where the earlier work is and be able to carry it over,
the way the old rebase and its note kept the builder's proof.

1. **Work abandoned when the running work package's own items change** (`prepare_build_tree`). When a planner changes
   the items of the work package that is running, and the worktree has commits or edits, the tree counts as stale
   and a fresh one is made. Because the work package hasn't changed, the old tree isn't added to `saved`, nothing in
   the prompt mentions the old branch, and the `catch_up` rebase and its `behind` note are skipped. This is the
   common case of item 23.
2. **A saved tree can be dropped.** If a fix is placed first and then the original work package's items also change,
   or its saved tree is mid-rebase, the resume check fails, a fresh tree is made, and `saved.pop(mid)` removes the
   only record of the tree with the unmerged work. Fresh trees on `build/<stem>-<hex>` are also never removed by
   `finished_worktrees`, so they pile up, each with a cold build cache.
3. **Untracked files count as unfinished work.** `git status --porcelain` lists untracked files in `fast_forward` and
   `unfinished`. So `plan` never fast-forwards a main checkout with any stray file, a module worktree with untracked
   build output gets a new worktree at every change of work package, and without a `Worktrees:` line a dirty main
   checkout sends the run to a folder beside the repository. Ignored files are not the question; untracked,
   unignored ones are.
4. **The lead's `--message` can be lost when a run yields.** The `reconsider_plan(fetch=False)` call before
   `run_turn` comes after `a.message = None`, so `continue_from_plan` doesn't save it, and a rename or design review
   queued during `quiet_wait` drops it.
5. **Queued messages.** `forward_run_message` reports that the builder "receives the message in its next turn"
   whenever a build holds the lock, even when that run has no turns left, so the message can sit in the inbox
   forever or reach a later work package. Leftover inbox messages also set `message_answers`, which unblocks a later
   `needs_context` block on its own. And inbox files are deleted only after exit 0, so a turn that times out gets the
   same message again.
6. **Flags dropped when a message is forwarded.** `run --message … --human-rule …`, `--fresh` or `--host` against an
   active run forwards the message and exits 0, and the rule is never stored.
7. **Project-wide revisions started without need.** `review_revision_modules` matches any `<module>/` path segment,
   ignoring case, anywhere in the Must Fix text, so `src/host/…` or `assets/audio/…` would match modules named HOST or
   AUDIO.

Each fix needs a test that fails without it. Run the whole suite at the end, and report in under 400 words what you
changed for each, or why you left it.
