# Batch 6: a quiet window around the measurement, not the whole run

Read `briefs/common.md` beside this file first. Batches 1 to 5 and their fixes are in the tree, uncommitted. Item 18
in `../IMPROVEMENTS.md` is the background, and batch 3 (`briefs/batch3-main-and-machine.md`, `batch3-fixes.md`)
built the quiet window this changes.

## What happened

The Thrum lead reported this on 1 December, against 3.4.0, and it still holds in the tree: `quiet_wait` in `run`
claims `quiet.json` for a work package with `"alone": true` and holds it for the whole run, including the builder's
ordinary build-and-fix turns. While it is held, every review, planner and main-branch check waits. CLOUDS WP28 held
it from 13:13 to 15:05 while only building, and reviews for four modules and a design review stalled for 45 to 110
minutes. Nothing woke the lead; it found out when the user asked why a milestone hadn't landed. It worked around it
by pausing the run and having planners put `alone` only on short work packages that just measure.

## The outcome wanted

The machine is quiet only while something is being measured. A builder whose proof needs the machine to itself
builds and fixes alongside everyone else, and takes the quiet window only around the commands that measure, such as a
timing pair or a capture. Everything else waits only for that command. The Thrum lead suggested a builder-side form
such as `lock quiet -- <cmd>` that reviews, planners, builder turns and main-branch checks all respect; the shape is
yours to choose, as long as it fits how `lock` and `background` already work and a builder can find it from its
prompt and `--help`. The same tool is what a builder reaching for `needs_quiet` would usually want instead, so
consider what `needs_quiet` and `run --quiet` are still for once a builder can quiet the machine itself, and keep
or simplify them accordingly, with the existing projects' records still read correctly.

Draining takes time, since other builders yield between tool calls and reviews finish their turn. A measurement
shouldn't wait for ever, and a window shouldn't be held longer than its command runs; the existing `Lock hold limit`
logic is a guide.

Second, the lead should hear about it when work has waited on a quiet window for a long time, about 15 minutes, with
the holder named, once per wait rather than on every poll. Batch 1's warning signs and `told` record are where wakes
like this live.

`"alone": true` in a done-when file stays valid. What it should mean after this change is for you to decide with the
outcome above in mind; most likely "this work package's proof needs quiet measurements", which the builder's prompt
turns into the instruction to wrap those commands. Tell me in your report what the planner and builder skills
should say about it, and I will write that wording; prompts and `_TEMPLATE` texts are yours to change.

Each change needs a test that fails without it. Run the whole suite at the end, and report in under 400 words what
you changed and why.
