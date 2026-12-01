# Batch 5: planners beside running builds, and parking

Read `briefs/common.md` beside this file first. Batches 1 to 4 and their fixes are in the tree, uncommitted, and
`../IMPROVEMENTS.md` has the background ("Smaller items", and items 22 and 23).

Two smaller items from the Thrum build are still open.

1. **Planner edits stop running builds.** In Thrum, a planner rewrote the items of a work package a builder was
   in the middle of, three times in a few days (Atmosphere WP8, Session WP6, and Waters WP21 thirty minutes in), and
   each time the build stopped. Batch 2 made sure the builder's work isn't lost when that happens, but the turn is
   still wasted. A planner can't avoid what it can't see: its prompt doesn't say which work packages are being built
   right now. The outcome wanted is that a planner knows which work packages are in progress, and leaves their items
   alone unless its task is about that work package, so a change to a running work package happens only when
   someone meant it.

2. **Parking leaves the failed work in the way.** The Thrum notes say that when a work package was parked after
   failed attempts, the attempt's work stayed on the module's branch, where the module's next work package built on
   top of it, and that working around it took the lead 14 asks over five days. I haven't checked how the attempt's
   commits reach the branch, or whether some had already merged to main, so find that out first. Batch 2 added the `parked` status and saved trees for work
   that has to move. The outcome wanted is that once a work package is parked, the module's next work package starts
   from a base without the parked attempt's unmerged work, and the attempt is kept somewhere the lead and a later
   builder can find it when the work package is reopened. Work that already merged to the main branch is not the
   script's to undo, since reverting it is the lead's decision, so report it instead. Check first how much of this batch 2 already does; if it
   already holds, say so and add only the test that shows it.

Each change needs a test that fails without it. Run the whole suite at the end, and report in under 400 words what you
changed, and any wording the planner skill would need, which I will write.
