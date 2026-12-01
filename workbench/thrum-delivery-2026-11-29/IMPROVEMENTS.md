# What Thrum's delivery, 24 November to 1 December, says to change in orchestrate

This list comes from the Thrum Delivery Lead session: 30,000 transcript lines from 24 November 15:53 to 29 November
22:53, on orchestrate 3.0.2 to 3.4.0. Five readers each took about a day and reported with timestamps. The figures
below come from Thrum's ledgers in `.git/orchestrate/`, and I checked the script claims against 3.4.0. The slice notes
and the extracted conversation are in the session scratchpad, not here.

## Where delivery stands

V1 hasn't landed. At 22:53 on 29 November, 24 of 40 modules were Done. The V1 exit waits on one chain: V1 frame cost
has to bring the Mac under its 8.33 ms budget, and then come the 120 Hz sitting and Showcase's closing review. Three
visual looks are parked: the Waters breaking surf, the Rivers waterfall and the Clouds horizon.

In those five days:

- **Builders, reviewers and planners.** There were 509 builder turns on Codex Sol, 485 reviews on Astra and 272
  planner turns on Fable. Fable came to about $989 at list price. Most of the planner turns went to the visual
  modules: Waters 62, Clouds 53 and the Game SDK 37.
- **Runs.** 83 runs ended Blocked, and 49 of those were "needs context". Rivers WP6 (the waterfall) was blocked 7
  times, Clouds WP7 6 times and Waters WP13 5 times. 33 runs and 29 plans came back INVALID, 30 of them design
  reviews.
- **Supervisor wakes.** The supervisor woke the lead 576 times and the conversation compacted 13 times. On a heavy
  day, about 50 of the lead's replies came to "nothing to act on".
- **Disk and the screen.** The lead cleared disk by hand dozens of times. It asked you to unlock the Mac across
  several days, though the screen is never locked.

## The main thing

Many of the lead's worst habits already go against lines the lead skill has. "Ask once" was broken by questions
repeated 14 to 90 times. "A message for every result buries the one that matters" was broken by 173 messages in a
day. "Choosing a host is the script's job" was broken by 31 planner launches pinned to Fable. "Never present your
words as theirs" was broken when "Burn it, then Claude" was saved as the reason for settings you hadn't chosen. And
"run `report`" was skipped when you asked whether V1 had landed.

prompting-agents says what that means. When a reader keeps missing a line, the wording isn't the problem, because the
line is in the wrong place. Two things push these lines out of reach:

- **The wake stream.** Every wake becomes a turn, and every turn ends in a message. Under 100 to 150 wakes a day, the
  lead's guidance on when to write loses to the steady pull to reply.
- **Compaction.** The lead's own state lives only in its conversation, so compaction drops it. That state is the
  questions it asked, the consents you gave and what it had already done. Thirteen compactions dropped the Showcase
  scope question, the graphics-quality question, the milestone rename, and the fact that the lead had already run
  the 120 Hz sitting itself.

So the two highest-value changes are in the script, not the prose: far fewer, truer wakes (1 below), and a record of
open questions and consents the lead re-reads (2). Several smaller problems shrink with them.

Each change below says what happened, what to change and where, what gets simpler, what it costs, and why the part
it changes exists.

---

## Update, 1 December: the next 30 hours

This covers 29 November 22:53 to 1 December 04:44, still on 3.4.0, from the same session and ledgers. At 04:44 I
asked the Thrum lead which fixes it wants, and its answer is folded in under "What the Thrum lead asked for" below.

### Where delivery stands

V1 still hasn't landed. 25 of 40 modules are Done. T2-capture, RENDER-2D, Atmosphere and Apple-tile finished, and so
did Game SDK WP12 after its long run of collision fixes.

- **V1 frame cost.**
  - **WP7 closed without a proven gain.** The timing showed that the order of a run mattered more than the code: the
    same build measured about 15 ms at p95 in one order and 8.4 ms in the other.
  - **The remaining headroom moved to WP8,** which has three attempts and doesn't block the 120 Hz sitting.
  - **At 04:44, WP4 was in a quiet window for its hardware retakes,** 50 minutes over its estimate. The 120 Hz sitting
    and Showcase WP8 come after it.
- **The looks.**
  - **Clouds:** you accepted the fair-weather look, and the sunset is now WP27.
  - **Rivers:** the waterfall spike closed negative, so the waterfall stays parked, and Rivers waits on it.
  - **Waters:** the gale moved to WP30, which starts with research.

In the 30 hours:

- **Turns.** There were 109 builder turns, 98 reviews and 61 planner turns. Every planner turn ran on Astra after
  Fable ran out.
- **Wakes.** The supervisor woke the lead 110 times: 75 "run ended" wakes and 35 warning signs. The conversation
  compacted 3 times.
- **Blocks.** 24 runs ended Blocked, 14 of them "needs context".
- **Stale worktrees.** 4 runs errored because their worktree predated the plan.
- **Turn limit.** 17 builder turns hit the turn time limit.

### What the day confirms

- **The questions record (item 2).** The lead first asked the T2-capture question at 23:16 on 29 November, and you
  answered at 15:18 on 30 November. Between those times, about 55 messages ended with the same open questions, and
  the list grew to four. When you asked "How are we doing?", you answered all four in one line. The build kept
  moving overnight, so the repetition cost your attention, not time: each new item was buried under the same four
  questions.
- **Wakes (item 1).** Many wakes came from things the lead did on purpose:
  - 13 PAUSED results from its own pauses;
  - "ready work isn't building" while it held Clouds WP26 and Game SDK WP3 on purpose, or held the machine quiet;
  - "no progress for two hours" for builders that were taking timings (Gate-time WP22, Clouds WP26);
  - a main-check failure on a commit already fixed.

  This supports two parts of item 1: no wake for the lead's own pause, and a "held on purpose" mark.
- **Quota (item 6).**
  - **What failed.** When Fable ran out, the script's own planner launches after a design review still went to
    Claude Fable. They failed three times, at 06:52, 10:39 and 14:02, each with `HOST_FAILED` "likely quota, sign-in
    or outage". The lead restarted each one by hand on Astra.
  - **Why the lead couldn't fix it.** Claude Code's auto mode refused the lead's `settings --set` for the planner
    host and its `run --host claude`. So the host stayed wrong until you said yes at 15:18, although at 22:55 you
    had said to use Codex, Claude and Gemini quota.
  - **What would avoid it.** Routing around a host that is out needs no settings change, so the permission question
    never comes up.
- **Items that can be met (item 15).**
  - **Load.** Four items failed on a shared Mac because the two halves of a comparison ran under different load:
    Gate-time WP21.2 and WP21.3, and V1 frame-cost WP4.1 and WP4.2. A planner rewrote each.
  - **What an agent can perceive.** Rivers WP13.4 required the lead to watch video at 1×, which no agent can do, and
    `planner/references/proofs.md` already says so. Its review failed on that, and a planner rewrote the item.

  Design review should check two things: that each item can be met on the machine the project actually has, and that
  the agent named in it can do the check.
- **Disk (item 8).**
  - **By hand.** The lead cleared disk by hand eight times in 30 hours.
  - **Main-check folders.** The script's long-lived main-check folders grow as well. One build folder piled up 6,363
    stale units, and Game SDK's compile-error tests failed with "Argument list too long" until the lead deleted it.
    Item 8's pruning should cover main-check folders too.
- **A red main (item 9).** Main was red for most of the day from load timeouts. Each time, the script suggested a fix
  planner. The lead rightly declined three times (17:38, 22:35 and 00:24), and once it rightly found a real
  regression (01:07, the Waters boat-in-a-gale test). If a failure made only of timeouts were reported as likely
  load, with the rerun's result, the lead wouldn't need to work that out from the logs each time.
- **Smaller items.**
  - **Planner edits.** Two planner edits stopped running builds: Atmosphere WP16 at 10:37, and RENDER-2D WP7, which
    ended INVALID at 13:56.
  - **Design review.** The RENDER-2D design review couldn't start while WP7's builder held the module (12:39).

### New changes

#### 18. A quiet window the script runs (S)

This promotes the smaller item "A quiet machine for timing work". Thrum's critical path now runs through it.

**What happened.** The lead opened quiet windows by hand: three on 30 November, from 14:53 to 18:10, and one from
03:47 on 1 December. Each time it paused every builder and capped builders at 1, because the cap can't be set to 0
(`builders` REFUSED at 14:59). Each time, other work still disturbed the timing runs:

- **Main checks.** These have no pause or hold, and the workspace-tests check takes no lock. The settings already
  let a main check take a lock, so Thrum can fix that check itself (Part 2).
- **Background jobs.** A builder's background merge check carried on after its run was paused.
- **Warnings.** The supervisor kept warning that ready work wasn't building.
- **The machine.** WindowServer and Screen Sharing loaded it too.

The first window lost 45 minutes to a run refused for an unrelated reason (item 20). The second window rejected every
take. About 3.5 hours with every builder stopped produced one usable set. At 04:38 the fourth window was 50 minutes
over its estimate, with 301 takes rejected by the drift check.

**Correction, found while implementing.** 3.4.0 already has a quiet window. A work package with `"alone": true` in
its done-when entry claims the machine, waits for the agents already working, main checks included, and holds every
new start until it ends. `planner/references/proofs.md` tells planners to use it for precise timings. Thrum's V1
timing work wasn't marked that way, so the builder blocked `needs_hardware` instead and the lead held the machine by
hand. The work is therefore to close the gaps around the existing window rather than to add a second one.

**Change.** Add a command such as `quiet --for <module> <work package> --max 45m`. Until the named run ends or the
time runs out, it would:

- hold new builders and planners;
- pause running builders at a safe point;
- hold main checks and builders' background jobs;
- quiet the idle-capacity signs.

When it ends, it resumes everything it paused. An item that needs a quiet machine could block as `needs_quiet`, so the
script can open the window at a good moment and the lead doesn't have to. Allow `builders 0` as well.

**What gets simpler.** The lead's dozen hand steps per window, and its watchers for when to resume.

**Outcome.** Timing work gets clean numbers the first time. Some rejection by the drift check is still expected, but
not hours of it.

**Cost.** Moderate.

**Why the current design exists.** Locks were built to share a device between runs. The script's own comment says a
lock "can't make the machine quiet for a timing". Locks stay as they are; this is a separate command.

#### 19. Bring stale worktrees and the main checkout up to date before starting (S)

**What happened.** Four runs errored because their module's worktree predated the plan:

- Clouds, 456 commits behind, at 23:30 on 29 November;
- Rivers WP13, at 18:10;
- Baseline-guard twice, from a worktree dated 15 November, at 19:16 and 21:37.

A planner was refused because the main checkout was 488 commits behind (10:18). The lead fixed each by hand with a
fresh worktree or a fast-forward.

**Change.**

- **`run`:** rebase a module worktree that has no unmerged work. If the worktree has unmerged work, start a fresh one
  from main and keep the old branch.
- **`plan`:** fast-forward a clean main checkout.

**What gets simpler.** One hand step, and one wasted run, each time.

**Cost.** Small.

**Why the current design exists.** Refusing protects unmerged work. The change keeps that protection: the old branch
is left in place.

#### 20. Let `run --message` reach a blocked work package (S)

**What happened.** At 16:35, V1 frame-cost WP7 was Blocked "needs hardware". The lead's `run --message` with the
corrected timing rule was refused in 30 seconds, and the builder never saw the message. A 45-minute quiet window
was lost.

**Change.** Treat a `--message` to a blocked work package as the lead's answer to the block: unblock and start.
Failing that, have the refusal say "unblock first".

**Cost.** Small.

**Why the current design exists.** `unblock` is a separate command, so that requeueing is a deliberate step.

#### 21. Start a project-wide revision when a design review reaches into another module (S)

**What happened.** Three times, a design review asked for changes in another module's files:

- Atmosphere's review needed an item in Apple presentation WP17 (10:41);
- Game SDK's review needed changes to RENDER-2D's files (12:30);
- Baseline-guard's fix needed changes in Atmosphere.

The module's own planner can't edit another module's files, so each revision stopped until the lead started a
project-wide planner by hand.

**Change.** When a review's Must Fix findings name another module's files, start the revision as a project-wide
planner. The other module's design then goes back to review.

**Cost.** Small.

**Why the current design exists.** It keeps a module planner inside its own module. A project-wide planner already
exists for this case; the change only starts it automatically.

### What the Thrum lead asked for

The lead answered at 04:45 with 15 fixes it had checked, three Thrum items and two suspicions. Most of the 15 match
items already on this list. I checked three of its claims against 3.4.0:

- the `needs_hardware` text says the user "has to be at the machine";
- `runs` takes `--repo`, not `--worktree`;
- there is no plan-level parked state, because the old `parked` state was renamed `too_many_failed_reviews`.

| The lead's fix, in its order | Where it goes |
|---|---|
| 1. Main checks can't be held and take no GPU lock; `pause` doesn't stop a run's background merge job | Item 18, and the Thrum lock in Part 2 |
| 2. `needs_hardware` tells the lead the user must be at the machine when the builder only needs a quiet machine | Item 18: a separate `needs_quiet` reason the lead can meet itself |
| 3. Every main-check failure with no culprit suggests a fix planner | Item 9, and item 8 for the main-check folder that reached 63 GB |
| 4. A run picks up a parked work package | New item 22 |
| 5. Reused process IDs | Item 7, still open since 26 November |
| 6. `run --message` doesn't reach a blocked work package | Item 20 |
| 7. A fix planned to come before the live run's work package needs four hand steps | New item 23 |
| 8. No-progress warnings for builders that are writing timing evidence | Item 1: count fresh evidence and log writes as progress |
| 9. `runs --repo` against `--worktree` everywhere else, and `review --kind design` against a guessed `--design` | Smaller items: accept `--worktree` on every command |
| 10. `builders 0` is refused | Item 18 |
| 11–12. A "run ended" wake for each of the lead's own pauses, and for planners waiting on the lock | Item 1 |
| 13. Visible Claude planners paused themselves after about 10 minutes (26 November) | Smaller items; not yet checked |
| 14. A stray folder from `run --worktree <missing path>` | Smaller items ("Stray folders") |
| 15. Stale worktrees give an error or "needs migrate" | Item 19 |

Its two suspicions both fit existing items:

- **Quota (item 6).** The quota verdict, "0% to 335% needed", is too wide to steer by. The only line it used was "at
  this pace, out by <time>".
- **Disk (item 8).** Builders could clear their own large `tmp/` and `target/` folders when a work package is Done.
  Gate-time left about 45 GB behind.

#### 22. A parked state that `ready` and `run` respect (S)

**What happened.** On 1 December, Rivers WP13 closed negative, with "WP6 stays parked". The same run then picked up
WP6, because `status` read it as able to start. Two hours later, the builder blocked WP6 itself. The lead paused it
at 00:23.

Parking needed 14 asks in the first five days (the smaller item "Parking a work package"), so this is the second
problem with the same missing state.

**Change.** Add a Parked state that a planner sets with a reason. `ready`, `run` and the supervisor skip a parked work
package, and `report` lists it under what needs you. A park step that moves the failed work to its own branch fits
here too.

**Cost.** Small to moderate.

**Why the current design exists.** Blocked was the only way to stop a work package, and a block is meant to clear.

#### 23. A fix that must land before the live run's work package (S)

**What happened.** This happened twice on 1 December: Waters WP31, the gale repair, and Game SDK WP22, the "Argument
list too long" fix. A fix planner planned work that has to land before the module's current work package resumes.
Its design review ended `IN_PROGRESS_ELSEWHERE`, because the module's run was live. The lead then had to:

1. pause the run;
2. run the design review;
3. restart the run;
4. tell the builder to take the new work package first.

**Change.** When a plan puts a new work package before the one in progress, the script:

- queues the design review;
- tells the live run to switch at its next turn boundary, committing what it has first.

This also covers the smaller item "Design review and builders".

**Cost.** Moderate.

**Why the current design exists.** A design review can't change a plan under a builder that is using it.

---

## Part 1. Changes to orchestrate

These are ordered by the outcome they buy. **S** means the script, and **P** means the prose of a skill.

### 1. Wake the lead only when something needs its judgement (S)

**What happened.** The supervisor woke the lead 576 times in five days. Most of them were false or repeated:

- **RUN_ENDED for runs still going.** It fired for each step of a multi-step plan run that was still going. On 26
  November "plan APPLE-PRESENTATION ended" came 4 times in 4 minutes. It also fired for a planner that was only
  waiting on the plan lock.
- **The no-progress warning.** It fired for builders that were only waiting in the merge queue: 12 in one slice. It
  also fired for one builder that had committed 13 minutes earlier.
- **"Failed the same items in the last two reviews."** This fired 12 to 15 times a day, and nearly every time the
  findings were new bugs under the same item name. The diagnosis gate at the fourth review caught the two real loops
  anyway.
- **Repeats of a known failure.** A main-check failure that was already known and planned was re-reported hourly,
  each time suggesting a new fix planner (7 times overnight on 25 to 26 November).
- **Disk at the 30 GB line.** This fired every 20 to 40 minutes overnight.
- **"Ready work has waited."** This fired while the lead was holding work on purpose, either for your design
  approval or for a quiet machine.

**What to change.**

- **When RUN_ENDED fires.** Fire it when a top-level run ends, not for a step or a lock-waiter.
- **The merge queue.** A builder waiting in the merge queue isn't a stalled builder.
- **"Failed the same items."** Compare the findings, not the item IDs.
- **Repeats.** A warning the lead has seen is shown in `flow` but doesn't wake it again until it changes.
- **Disk.** Warn by the trend: hours left at the current rate.
- **Held work.** Give the lead a way to mark a work package as held on purpose, with the reason (see 4).

**What gets simpler.** The lead's turns go to judgement instead of confirming noise. It loses most of its reason to
run its own `while kill -0` watchers, which ran 77 times in one slice and added their own duplicate wakes. Fewer
turns also means fewer compactions, and through them fewer dropped questions.

**Cost.** Moderate work in `watch_signs` and `top_runs`. The risk is missing a real stall, so each sign still fires
the first time.

**Why the current part exists.** Wakes were added so a stopped run never waits until the lead next looks, and
warning signs were added after stalls went unnoticed. This change keeps both and removes only the repeats and the
false positives.

### 2. Keep the lead's questions and your consents in the script, not in its memory (S, with a line of P)

**What happened.**

- **Repeated questions.** The worktree question was asked about 35 times before you said "you pick". The SDK
  approval was asked about 90 times on 26 November and 27 times the next day. "Switch hosts or wait?" was asked
  19 times, and "reset `build/waters`?" 14 times.
- **Dropped questions.** The Showcase scope question ("add a scene art pass to V1's exit?") was dropped after a
  compaction, and so was the graphics-quality question. The milestone rename you approved was never run, and its
  reply was never sent.
- **Consents asked for again.** Your yes to clearing finished captures was asked for again about 25 times "as you
  agreed to last time". At other times it was quietly widened.
- **No list of what needs you.** When you asked "Did V1 land?", the lead answered from `STATUS.md` with no list of
  what needs you. The parked looks you never confirmed and the open Showcase question were left out.

**What to change.**

- **Record the lead's own asks.** Store the asks the lead puts to you itself, next to the script's own
  `decides: human` asks. For example, `human ask` could save the question, the options, the lead's recommendation
  and what it does meanwhile.
- **Show them.** `report` and `flow` list the open asks, and the lead closes each with your answer through `human`.
- **Record consents.** Save a consent you give once ("clear captures of Done work packages") as a standing rule,
  with your words, and have `cleanup` follow it.
- **The prose.** The lead asks once through the record, and its messages mention open asks only when `report` is
  asked for or something about one changes.

**What gets simpler.** The lead's messages lose their trailing block of questions. Compaction can't drop a question.
`report` becomes the one place where everything that needs you is listed, which the skill already wants it to be.

**Cost.** A small command and a list in `report`, plus one more thing for the lead to keep closed.

**Why the current part exists.** `decides: human` exists so the script's own questions reach you with the evidence.
This change uses the same path for the lead's own questions.

### 3. Draw the line between what the lead decides and what it asks you (P, and one S)

**What happened.** You corrected the lead in both directions:

- **Too much asked.** "Did this really need my decision?" was about splitting Waters WP8, which the script had marked
  for you. "On the worktree, you pick." "Are you sure it needs me?" was about the 120 Hz sitting, which the lead had
  already run itself.
- **Too much decided.** The lead lowered the Apple reconstruction milestone from 120 Hz to 60 Hz. It widened Rivers'
  depth tolerance from 0.04 mm to about 1 cm and called Clouds' flat lobes a known limitation, each with "you can
  reverse this". The skill names the quality bar as yours. It also bundled settings changes into "Burn it, then
  Claude".
- **Parking.** It asked you about parking the Rivers waterfall, but parked the Waters looks on its own.
- **A choice you had to supply.** It framed the stuck waterfall as "park it or keep trying". The option you wanted,
  "send it to a planner for a new technique", was missing, and you had to supply it twice ("Didn't I say the same
  thing?").

**What to change in the prose (stage 4, "Questions").** Make it one test with its reason. A choice that can be undone
and stays inside what you've said is the lead's to make and then tell you. A choice that changes the vision and scope
document, a number the vision names, or a setting beyond your words is yours to make. Telling you isn't waiting for
you. When it does ask, the lead gives the option that keeps work moving, its recommendation, and what it does
meanwhile.

**What to change in the script.** A Blocked result whose fix is a split or trim inside an approved design gets
`decides: lead`, unless the item is on the project's `Human decides` list.

**What gets simpler.** There are fewer asks, and you can predict which ones will reach you.

**Cost.** A paragraph rewritten, not added, and a small change to `next`.

**Why the current part exists.** "Only the user makes the user's decisions" protects your scope and quality bar. The
new test keeps that protection and stops it spreading to every choice that can be undone.

### 4. Say when a design was approved by the round limit, and let "I'll approve the design" hold builders (S, with a line of P)

**What happened.** The script approves a design on its own after `DESIGN_REVIEW_ROUNDS` reviews that ask for
changes, with the last revision unreviewed. This happened to the Game SDK, Puddles, Atmosphere, Apple presentation
and Clouds.

The lead then asked you to approve the Game SDK design for 12 hours without saying that. When you asked how
confident it was, it answered "Not very yet… accepted because the review limit ran out… the last revision was never
reviewed."

Your "I'll approve the design" had no way to be stored. The lead's only way to hold the builders was not to create
the worktree, and the supervisor then kept warning that ready work was waiting.

**What to change.**

- **The approval record.** It says "approved by the round limit" and names the revision nobody reviewed.
- **The ready list.** `ready` and `flow` show such a design that way.
- **The prose.** When the lead brings a design to you, it says how the design was approved and how much it trusts it.
- **Holding a design for you.** A `human` record of "the user approves this module's design" holds builders on that
  module until you do, and the ready-work warning knows the work is held.

**What gets simpler.** You stop being asked to approve something with no word that nobody reviewed its last
revision.

**Cost.** Small.

**Why the current part exists.** The round limit stops endless design loops. Keep it, and make what it does visible.

### 5. Give product-facing designs a review that judges fitness, and a way to try them (S and P)

**What happened.** Two in-flow design reviews of the Game SDK passed it on consistency. Then you asked for a review
"using high end reference examples like unreal, unity". `review` takes no brief, so the lead ran Codex Astra by hand
outside the script. That review found real flaws, one of which was a rule that sees positions from before an earlier
rule moved them.

The three dogfood games, run as the lead's own subagents, all answered "no, I'd use Godot". This went against the
skill's "start agents only with the script's commands", because the script had no command for it.

None of it reached the module record or `human feedback`, so reviewer calibration learned nothing. The harness also
refused each subagent's report file, and the lead saved them by hand.

**What to change.**

- **A design review with criteria.** `review --design --brief "<criteria>"` takes your criteria, such as reference
  products and what good means, so the reviewer judges fitness and not only consistency.
- **The planner skill.** When a module's product is an interface people write against (an SDK, an API or a
  language), the plan includes a work package that writes real programs against the design before building. Its
  findings go back to the planner.
- **The lead skill.** Verdicts you give on a design go through `human feedback`.

**What gets simpler.** The hand-run reviewer and the subagent dogfood become normal, recorded steps.

**Cost.** A `--brief` on review, and a paragraph in the planner skill.

**Why the current part exists.** Design review exists to catch seam faults cheaply before builders start, and that
part stays. This adds the question it can't answer today: is this a good product?

### 6. Count quota per model, warn before it runs out, and route around a host that is out (S)

**What happened.**

- **Fable ran out without warning.** You asked why Fable quota went "double… in less than 4 days". Fable did all the
  planning that week, where Codex Sol had done 43 planning runs the week before. One cause is that the lead pinned
  `--host claude --model claude-fable-5-2` on 31 of its own planner launches. It ran out at 05:32 with no warning,
  and the lead noticed only through failed runs, as it had with Codex the night before.
- **Codex at 100%.** The supervisor kept routing reviews and planners to Codex, and they failed at once.
- **No backup host.** Your "keep Antigravity as a backup" couldn't be written in the Agents table, because a filled
  cell routes work there straight away. It ended up in a memory note.
- **Stale model IDs.** A planner died on "unrecognized model", because a model ID in the settings no longer matched
  what the CLI accepted.

**What to change.**

- **A quota warning.** Add a warning sign when a host's or model's window will run out before its reset at the
  current pace, and another when it has run out.
- **Routing around an empty host.** Routing skips a host that is out or failing.
- **A backup marker.** The Agents table gets a way to mark a host as backup only, used when every other host in the
  row is out.
- **Checking models.** `models` checks that each model ID in the table is one its CLI accepts.
- **Pinned hosts.** A `plan` or `run` that names a host gives a `--why`, which `flow` shows, so pinning becomes a
  choice the lead has to defend.

**What gets simpler.** You hear that quota is running out before it does, not after the runs fail.

**Cost.** Moderate, mostly in `quota` and routing.

**Why the current part exists.** Routing by quota (3.1.0) exists to spend quota before it's lost at the reset. This
completes it.

### 7. Make a job's process ID check safe against reuse (S, a bug)

**What happened.** On 26, 27 and 28 November, runs sat for about an hour each, several times. Each waited on a merge
job from days earlier whose process ID macOS had since given to another program, once an npm MCP server. One of
them, Apple presentation WP18, was on the V1 path.

The lead worked around it by writing fake `.exit` markers into the script's job records: 38 of them on 29 November.
Its own disk sweep then deleted one of those markers, so the stall came back.

`job_alive()` (agent_loop.py:11027) checks only `os.kill(pid, 0)` and treats `PermissionError` as alive. `run_holder`
already guards against process ID reuse, but the job records don't.

**What to change.** Record each job's start time and compare it with the process's, and treat a job older than its
own timeout as dead.

**What gets simpler.** The lead no longer writes the script's records, which the skill otherwise forbids.

**Cost.** Small, and it can be tested.

### 8. Clean up the script's own copies without asking, and keep evidence on a rule (S, with a project setting)

**What happened.**

- **Regrowth.** The verify and merge checkouts grew back at about 30 GB an hour, and the lead cleared them by hand
  dozens of times.
- **Consent.** `cleanup` asked for your consent on every call, even for copies the script can recreate. The lead
  sometimes overrode that with `--yes`.
- **Scratch that was never cleared.** Scratch from Done work packages was never cleared (130 GB for one of them).
- **Damage from the workarounds.** The lead's own age-based temp sweep deleted live scratch, which broke four runs.
  A manual `rm` stopped the shared compile cache's server. Asset watchers left by a review ran for 34 hours.
- **A failed check.** Disk once fell to 12 GB, which failed main's tests.

**What to change.**

- **The script's own copies.** The script deletes its verify and merge checkouts when their run ends. These are its
  own copies, so no consent is needed.
- **A build-output setting.** An optional project setting names a build-output folder that all of a module's
  checkouts share.
- **Evidence retention.** Retention for Done work packages' scratch and captures follows a standing rule you agreed
  once (2).
- **Leftover processes.** A run that ends kills the helper processes it started.

**What gets simpler.** Disk stops being a job for the lead. Here it was a large share of its turns.

**Cost.** Moderate. The setting is generic: Rust, C++ and Node projects all have large build output.

**Why the current part exists.** `cleanup` asks because deleting evidence can't be undone. Keep the ask for evidence
of work that isn't finished, and drop it for copies the script can recreate.

### 9. Don't stop every builder while main's tests fail (S)

**What happened.** `fill_builders` starts no builder while the test command fails on main. That is still true in 3.4.0.

On 24 November the builds sat idle for about 3.5 hours, until the lead reasoned that "building and reviewing don't
need a green main, only the final merge does" and started seven runs by hand. On 25 to 26 November main stayed red
for about 8.5 hours, because its one-line fix was planned "as its next work package" behind a work package that
failed four more reviews. On 28 November it stayed red for 7 hours, because a fix sent to a builder by message
arrived after that builder had moved to a new session (10).

**What to change.**

- **Starting builders.** While main is red, let builders build and reviewers review, and hold only merges, which
  already work this way.
- **Fix plans.** A fix plan for a main-branch failure makes a work package that can run ahead of the module's current
  one.
- **Known failures.** Let the lead mark a main failure as known and planned, so it stops being re-reported (1).

**What gets simpler.** A red main costs the time to fix it, not the whole build.

**Cost.** Small for the start rule, moderate for the work package that runs ahead.

**Why the current part exists.** Holding builders kept new work from piling onto a broken base. The merge rule
already does that job.

### 10. Get a message to a running builder even when it moves to a new session (S)

**What happened.** On 28 November the lead relayed the fix for main to the Rivers builder's Codex session. The
builder moved to a new session for its next turn, and the message never arrived, twice. The failure was reported six
more times before a fix planner ran.

**What to change.** A message for a running `run` queues on the run, not on the session, and the next turn's prompt
carries it.

**Cost.** Small.

### 11. Tell the lead that `plan` queues itself (P, one line)

**What happened.** From 20:10 on 28 November the lead queued six planners in its own shell loops waiting on
`pgrep -f 'agent_loop.py plan'`. Each loop matched the others, so none started for about 3 hours. Meanwhile the lead
told you two of them "are both running now".

The script already queues planners behind its plan lock, and planners for different modules run side by side. The
lead believed only one could run at a time.

**What to change.** Add one sentence in stage 4: start every planner you need, because `plan` waits its turn and
planners for different modules run at once; `runs` shows which are waiting. Add a general line too: don't build
your own loops around the script's commands, because the supervisor already starts and watches them.

**What gets simpler.** The lead stops running its own process management.

**Cost.** Two sentences.

### 12. Restart runs that stopped for an upgrade (S)

**What happened.** Each upgrade (3.0.8 to 3.2.0, then 3.2.0 to 3.3.0) stopped the runs in flight with "a newer copy
of the script is installed". That included a Waters build 2.5 hours in. The lead restarted each by hand, and a work
package that reached Ready for Review got no review.

**What to change.** The new supervisor restarts runs that stopped for this reason, and starts reviews for work
packages left Ready for Review.

**Cost.** Small.

### 13. Have the lead look at the product as end users meet it (P)

**What happened.** 3.4.0 gave planners, builders and reviewers the whole-look rule, but it didn't touch the lead
skill. Rivers WP6 got through several item-by-item reviews before you saw it and said "it looks horrible". The lead's
words: "I hadn't looked at the captures myself either."

The lead then asked whether to audit, which it could have decided itself. The audit took a minute over eight still
images, though the rule says to watch the thing in motion. Where it found no captures of the sea surface or river
bends, it noted them as unchecked instead of having captures made. The surf failure surfaced 16 hours later and cost
five more failed looks.

**What to change.** Add a short paragraph in stage 4. Where the look matters, the lead watches the integrated product
in motion now and then, beside its references, before it reports a visual module as progressing or a milestone as
near. When it finds no evidence, it has some made. This isn't judging code. It is checking that the reviews judge
the right thing, which is the lead's job of seeing what no single agent can.

**Cost.** Some lead attention and capture time.

**Why the current part exists.** "You don't judge code" keeps the lead from doing a reviewer's job. This doesn't
change that.

### 14. Research how shipped products do a look before trying another candidate (P, planner)

**What happened.**

- **Long failure runs.** Waters WP13 failed six looks across five planner rounds. Clouds tried five form attempts,
  and the last ran at 77 ms against an 8.33 ms budget. The waterfall had three redesigns.
- **Candidates without research.** Two candidates were committed a minute apart.
- **Briefs written by hand.** The lead wrote "diagnose first, choose from shipped practice" into each brief by hand.
- **One rethink at a time.** Waters parked its looks one by one, which made four plan-and-review cycles instead of
  one rethink.

**What to change.** Add guidance to the planner skill. After a look fails twice, find out how shipped products
achieve it, and pick an approach from that before writing another candidate. When several items in a module fail
the same way, rethink them together.

**Cost.** A paragraph.

**Why the current part exists.** The escalation steps record what was tried, and the diagnosis gate at the fourth
review works. This moves the research earlier for subjective work and leaves the steps as they are.

### 15. Check during design review that every item can be measured and met (P, reviewer and planner)

**What happened.**

- **A bar no view can meet.** Waters WP15.3 asked for a riverbank to show in a view that can't contain it: the bank
  sits 76° off axis, and the view reaches 69°. It took four reviews, with faked fixes along the way, to find.
- **Two claims, no pass rule.** Clouds WP7.4 bundled two claims with no pass rule, and failed four reviews over
  19 hours.
- **Rewritten twice.** Rivers WP4's 0.04 mm bound was rewritten twice.
- **Approved anyway.** Design review approved all three.

**What to change.** The design review checks that each item says how it is measured, with a pass rule that can be
met: it fits the view, the budget and the hardware. The planner writes items that way.

**Cost.** A few lines.

### 16. Put a checkable step into the screen and access guidance (P, with a project setting)

**What happened.** On 25 November the lead asked you to unlock the Mac five times, and "Have you unlocked the Mac" appears 22 times. Builders ended runs `needs_access` 14 times, and those asks went on across several days. You said twice that the screen is never locked.

The builder skill says to check "the screen is unlocked" without saying how, so each agent made up a probe and
trusted it over what you'd told them. The lead put a line in Thrum's AGENTS.md and declared a lock itself an hour
later. Stage 4 also treats `needs_access` as "needs the user at the machine".

**What to change.**

- **A project setting.** It names the command that wakes the display and the command that checks access. The script
  runs both before it accepts `needs_access`, and puts them in builder prompts.
- **The prose.** A builder or the lead tries that relief first. What you've said about the machine counts for more
  than a probe.

**What gets simpler.** A line that agents kept missing moves from AGENTS.md to a check the script runs.

**Cost.** Small.

### 17. Give the lead a place to report script faults (S, small)

**What happened.** Faults reached the skills-repo session only while that session was relaying. After 20:09 on
24 November they went into the lead's memory note `orchestrate-defects-to-raise.md`, into chat, or into workarounds
such as the fake job markers. Among them:

- **Wrong worktrees.** A `next` started a builder in the main checkout, and another pointed one module at another
  module's worktree.
- **A wasted planner turn.** A `next` asked for a revision of a design the script had already approved.
- **Visible Claude planners.** These paused themselves after about 10 minutes, because opening them in the desktop
  app looks like you took the session over.
- **A merge outside the script.** A module branch lacked main's new plan, so the lead merged by hand outside the
  script.

**What to change.** Add `defect "<what happened>"`, which appends to a ledger that `report` lists, and a line in the
lead skill saying faults go there and workarounds stay reversible.

**What gets simpler.** Every later review reads one file instead of five transcripts.

**Cost.** Small.

### Smaller items

- **The merge queue.** Merges took one to two hours each, and six builders waited behind one lock while the
  supervisor kept filling builder slots. The lead saw it at 07:48 on 28 November and acted at 12:14. Add a `flow`
  sign: builders waiting to merge, the time a merge takes, and the suggestion to run fewer builders. This is the
  follow-up on Thrum's slow tests: the data shows them, but the lead's response was slow and needed prompting.
- **A quiet machine for timing work.** Timing pairs kept coming out unequal on a loaded Mac. That happened in V1
  frame-cost WP3, in Gate-time WP20.2 as late as 29 November, and in Clouds. The lead paused builders by hand. A
  project resource marked exclusive could hold other builders while a timing check runs.
- **`rename` refused while anything runs.** With builders always busy, the approved rename never got its quiet
  moment. Let it run between turns, or have the supervisor hold new starts until it's done.
- **Planner edits stopped running builds.** Atmosphere WP8, Session WP6 and Waters WP21 (30 minutes in) were all
  stopped this way. Tell planners which work packages are in progress, and to leave their items alone unless the
  task says otherwise.
- **Parking a work package.** Parking leaves the failed work on the module branch, and it took 14 asks to work
  around. A park step could move it to its own branch.
- **Design review and builders.** A design review can't run while a builder holds the module, which leaves designs
  half-approved.
- **Stray folders.** A stray empty folder where a worktree goes makes `run` fail.
- **One flag name everywhere.** `runs` takes `--repo` where every other command takes `--worktree`, and the lead
  guessed `review --design` for `--kind design`. Each wrong guess is a refused command and a wasted round trip.
  Accept `--worktree` on every command, and suggest the nearest flag when one is unknown. (From the lead, 1 December.)
- **Visible Claude planners pausing.** With `ORCHESTRATE_VISIBLE=1`, Claude planners paused themselves after about
  10 minutes (26 November). This is the lead's report, and I haven't checked it.
- **The project-wide refusal.** When 2.14 started refusing `main-check` in items, about 60 items across 18 modules
  still called it. A version that adds a refusal should list the items it will refuse.

---

## Part 2. Changes that belong in Thrum

These are about Thrum's code, tests or settings, so they go in its `ORCHESTRATE.md`, its plans or a work package, not
in the skills.

- **The screen.** Record in `ORCHESTRATE.md` that the screen is never locked, with the wake command, such as
  `caffeinate -u`, in the setting from item 16. That replaces the AGENTS.md line, which agents kept missing.
- **The Agents table.** Put more than one host on the Planner and Reviewer rows, mark Antigravity as backup once
  item 6 exists, and fix the Fable model ID that the CLI rejected.
- **Build output and disk.** Merge Gate-time WP15, the shared Cargo cache, or set the build-output setting from
  item 8. Set a retention rule for capture evidence of Done work packages, and fix the test temp folders that leaked
  about 19 GB in 2 hours.
- **Tests that fail under load.**
  - **GPU timeouts.** GPU tests hit their 10 s limit when the Mac is busy, and that kept main red and merges slow.
  - **Timestamp query sets.** The long-tests flake traced to tests sharing Metal's limit of 32 timestamp query sets.
  - **Mac-only test gating.** It broke main three times in two days, even after "the rule… is now written down".
  - **Long tests.** These still take 20–30 minutes on every merge.

  Each of these needs a work package, not a skill change.
- **V1 scope.** The Showcase question is still open: add a scene art pass to V1's exit, or keep the scope? So is
  whether the three parked looks are acceptable for V1. Both are yours to decide, and neither is in the lead's last
  report.
- **Added on 1 December.**
  - **A lock on workspace-tests.** Give the workspace-tests main check a lock (`lock gpu`) in `ORCHESTRATE.md`. It
    runs about 680 GPU tests without taking one, so it disturbs every quiet window.
  - **The compile-error fixture.** Game SDK WP22 should keep the fixture's command line a fixed size. It passes one
    `-L` flag per build unit.
  - **Run order in timings.** Find out why run order changes V1's p95 from 8.4 ms to 15 ms before more timing work
    builds on these numbers. That is V1 frame-cost WP8's first attempt.
  - **Claude sign-in.** The Claude CLI's sign-in expires between 5 and 8 December. Run `claude auth login` before
    then.
- **Rendering plans.** Thrum's own design notes should say the visual budgets: the shadow edge fix cost 2.6 ms where
  0.5 ms was estimated. The V1 frame-cost plan also needs the expected gain checked against the gap; the lead added
  that only after two work packages saved almost nothing.

## Part 3. What worked and should stay

- **Root causes.** The lead found the 24 November red main, the Metal query-set flake and the waterfall's
  impossible bar quickly and correctly.
- **Duplicate fix planners.** It declined duplicates when the cause was known, and told converging fix loops apart
  from reviewer drift.
- **The diagnosis gate at the fourth review.** It unstuck Clouds and Waters overnight. Keep the escalation steps.
- **One planner for project-wide fixes.** The 60 refused items went to one planner, with the assumption recorded for
  you to overturn.
- **The 120 Hz sitting.** The lead paused builders, capped them, resumed cleanly and came back with a clear either/or.
- **Banked resets and quota.** It never touched a banked reset, gave costed advice on when to redeem one, and kept
  Codex quota spent before its reset.
- **The 3.4.0 whole-look rule.** It worked once it landed: Waters WP20 failed on its whole look, and the lead caught
  the coast failure itself.
- **The 26 November SDK walkthroughs.** They were clear, with trade-offs, a recommendation, and a default you could
  take in a word.

## How many versions moved

Thrum went through 3.0.3 to 3.0.8, then 3.2.0, 3.3.0 and 3.4.0, in five days. Nine of those releases were fixes made
while it ran. None of them touched items 1, 2, 6, 7 or 9, which were the most frequent sources of lead turns and lost
time all week.
