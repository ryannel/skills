# Batch 2: runs and plans that look after themselves

Read `briefs/common.md` beside this file first.

The outcome this batch is after: a run or a planner starts and carries on without the lead stepping in by hand
when the plan or the tree has moved under it. In Thrum the lead repeatedly did the script's bookkeeping for it: it
made fresh worktrees when a module's worktree predated the plan, fast-forwarded the main checkout so a planner would
run, unblocked a work package before its message could reach the builder, started project-wide planners when a
design review reached into another module, paused and restarted runs so a fix could go first, and restarted every
run an upgrade stopped. Each of those is a step the script could see coming and take itself, and each one the lead
missed cost a run, a quiet window or hours of a module standing still.

Your items in `IMPROVEMENTS.md`:

- **10. Get a message to a running builder even when it moves to a new session.**
- **12. Restart runs that stopped for an upgrade**, and review the work packages they left Ready for Review.
- **19. Bring stale worktrees and the main checkout up to date before starting**, with the lead's fixes 14 and 15.
  Unmerged work in a worktree must never be lost.
- **20. Let `run --message` reach a blocked work package** (the lead's fix 6).
- **21. Start a project-wide revision when a design review reaches into another module.**
- **22. A parked state that `ready` and `run` respect** (the lead's fix 4), and the smaller item "Parking a work
  package". The glossary needs the new status, and `migrate` needs nothing unless you rename a stored name.
- **23. A fix that must land before the live run's work package** (the lead's fix 7), together with the smaller
  items "Design review and builders" and "Planner edits stopped running builds". Two runs ended INVALID or stopped in
  the update's evidence because a planner changed items under a running builder.
- **5, the script part:** `review` for a design takes the user's criteria, such as reference products and what good
  means, so a design review can judge fitness as well as consistency.
- **The smaller items** "`rename` refused while anything runs", "Stray folders", "One flag name everywhere" and
  "Visible Claude planners pausing". The last is unconfirmed: find out whether it happens and why, and fix it if it
  does.

Items 19, 21 and 23 all decide what happens when the plan and a running build disagree. Give them one consistent
answer: when it is safe to rebase, when to wait for a turn boundary, and when to start fresh while keeping the old
branch.
