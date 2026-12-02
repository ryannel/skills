# Plan: give judgement back to the agents

## What gets built, after Fable's review of this plan

Fable reviewed this plan against the code; its points are summarised in
[fable-plan-review-2026-12-02.md](fable-plan-review-2026-12-02.md). The steps below the line are the plan as first
written. You approved building it all and installing it on Thrum, so this is the scope being built. It ships as
one release, 3.7.0, with one commit per part, so that Thrum's runs are stopped once rather than four times.

1. **The history records what it was missing.**
   - The sweep after each turn writes the work packages, so Done times stop going stale.
   - An Invalid result keeps its reason, which is in `problems`.
   - A failed merge keeps its reason in `merges.jsonl`.
   - A turn that hits the two-hour limit records what it was last waiting on.
2. **A failed merge shows its evidence to the builder.** The result lists each attempt's failing tests on its own, and
   says when the attempts failed on different tests, so the builder can judge whether its branch is at fault. The
   baseline puts most of the slowdown in this path, beginning on 27 November.
3. **Main-branch checks hand the lead facts, not blame.**
   - The run record keeps `bisect` and `culprit`, because Thrum's tests read them. It also records the machine load
     with each attempt.
   - `fix.md` treats the bisect as evidence.
   - The dead culprit branches for the test command go, and so does the `older_*` code.
   - A new `main-check <name> --stop` lets the lead stop a check.
   - A `fix` plan keeps its `[check-failure:<id>]` tag when the lead writes its own task.
   - `main_moved_since` stays, because it is a fact, and removing it would cost the lead restarts by hand.
   - There is no night-time exception.
4. **A reviewer repairs its own format slips** in the same session, through `one_session`'s `owed` callback.
5. **`within_design_next` passes the `Human decides` line through verbatim.** The regular expression goes, and no new
   field is added. `stuck_next` stays as it is.
6. **The supervisor's starts.**
   - It starts next-stretch planners itself. It starts at most one at a time, respects `human hold`, never repeats a
     planner whose last attempt didn't plan, and the sign stops waking the lead for them.
   - New modules from `plan_ahead` stay with the lead.
   - A run the supervisor started that ends twice the same way, with no new commit, goes to the lead. That stops
     restart loops by counting rather than by a rule per cause.
   - Restarts after an install stay.
   - `legacy_run_words` stays.
7. **The skills change with the script.** That means `stages/4-build.md` and `planner/tasks/fix.md`, with a
   `changed` note telling a running lead to read them again.

The lead is woken for every red main, as now, with no hours setting.

---

2 December 2026, against orchestrate 3.6.2. This plan draws on [Fable 5.2's review](fable-review-2026-12-02.md) and on Thrum's
defect log and history. It needs your approval before any of it is built.

## Why

Delivery on Thrum was fast in late November and has slowed since. Merges to main fell from about 950 a day on 25–26
November to about 350 a day on 1–2 December. Over the same ten days the script grew from 15,700 to 22,300 lines,
and Thrum recorded 17 defects against it in two days.

Most of those defects are in work the script took on from the lead: deciding which commit broke main, whether a
failure is a flake, whether to start a stopped run again, and how busy the machine is. Each of these is a judgement.
The script makes it with a rule, the rule misses a case, and the fix adds another rule beside it. The two fixes
shipped today, 3.6.1 and 3.6.2, were both gaps between earlier fixes.

The load gate went through this already. It was added in 2.11.1, patched five times, and removed in 2.13.0 when
the lead took the decision back. This plan does the same for the other judgements.

## The rule for deciding which side a job belongs on

The script does what must come out the same every time:

- starting agents on each host;
- the record file, and who may write each field;
- running checks itself, in a clean checkout;
- the merge lock and the queue;
- counting things: retries, reviews, rounds;
- starting a step only when the step is fully decided, meaning the script wrote the whole command and nothing about
  the case is unusual.

An agent does what needs reading and choosing:

- why something failed;
- whether a result is trustworthy;
- what to do about a case nobody foresaw.

Where the script has a fact the agent needs, it hands over the fact, compactly, and doesn't decide.

From now on, when a defect is a misjudgement, the first fix to consider is handing that decision to an agent, not
adding a rule.

## Step 0: freeze, and measure first

There are no new features until this plan is done. Bug fixes ship as now: pushed at once, installed about once a day,
or at once when one unblocks Thrum.

Before changing behaviour, make delivery measurable, so each later step can be judged by its outcome. The release
for this step is 3.7.0.

- **Done work packages per day, and the time from authorised to Done.** Suspected: Thrum's
  `history/work_packages.jsonl` has no Done record after 24 November, so the history may have stopped recording
  them. Find out why, and fix it.
- **A reason for every refusal and every Invalid result.** All 365 `script_refused` events have an empty `detail`,
  so nobody can tell format slips from real refusals. Store a short problem class with each one.
- **What the 390 turns that hit the two-hour limit were doing.** That's 46 on 1–2 December alone. Record the last
  tool call and the step in the `turn_timed_out` event. If many of these turns were waiting on something dead,
  that may be the largest single loss of delivery, and its fix is cheap.

What gets simpler: nothing yet. The outcome is that the rest of the plan can be checked against numbers instead of
impressions. The cost is small, a few fields in events the script already writes.

## Step 1: the script gathers evidence of a failure, and an agent names the cause

This is the largest change, and it covers the most defects. The release for it is 3.8.0.

**What changes**

- The script keeps the mechanical parts. These are:
  - running main-branch checks;
  - retrying a failure;
  - bisecting;
  - splitting a merge batch;
  - the merge rule "fails twice with the branch, passes without it".
- The script stops calling a commit the culprit. It also stops writing the fix task itself.
- Instead it writes an evidence table, one row per commit tried, with these columns:
  - the commit;
  - which tests failed, by name;
  - the time it took;
  - the machine load;
  - the script version;
  - whether that commit has passed before.
- When main goes red, the lead gets a `next` that hands it this table.
- The lead decides what to do: real breakage, which commit, flake, load, or environment. It then either starts a
  `fix` planner with its own reading, or reruns the check.
- The planner's `fix` task stops saying "find what in that commit breaks it". It says to treat the table as
  evidence.

**What gets simpler**

- The verdict and blame logic in `orchestrate/main_branch_checks.py`: `main_check_verdict`, the blame half of
  `main_check_bisect`, `check_infrastructure` and the `older_*` compatibility.
- `main_check_fix_next` in `merge/merge_queue.py`.
- The blame rules in `merge/landing.py`: `commit_modules`, and the rule about which commit kinds can be blamed.
- `main_broken` in `routine_steps.py`. This becomes "has main's check failed, yes or no", with no judgement about
  flakes.
- The 3.6.1 rule `main_moved_since`. A run stopped by a red main waits for the lead, not for a rule.

**The outcome**

- The 8 Thrum defects of this kind stop recurring in new shapes.
- Wrong blame no longer sends a planner to fix a commit that didn't break anything.

**The cost**

- An agent turn for each red main, which the lead mostly spends already, working around a wrong verdict.
- The table has to stay short, or the lead's context fills. It should be a dozen rows at most, with logs linked
  rather than inlined.

**Why the old part exists**

- So that a red main got handled without the lead, at night.
- It handled the easy cases well. The trouble is that it handled the hard cases confidently and wrongly.
- Keeping the lead out of the night shift still matters. So when every failing row names the same single test and
  the same commit, and nothing else is unusual, the script may still start the `fix` planner routinely. Anything
  mixed goes to the lead.

## Step 2: a format slip gets one repair turn instead of an Invalid result

This step and step 3 ship together, as 3.9.0.

**What changes**

- Sometimes a builder, reviewer or planner ends its turn with a record that breaks a format or ownership rule:
  - a missing verdict;
  - a missing finding;
  - a field it may not write.
- When that happens, the script sends the problems back to the same session for one turn, as the last-line check
  already does with its nudges.
- The run is Invalid only if the repair fails too, or the agent edited outside its own files.

**What gets simpler**

- The lead no longer starts a fresh review or planner and pays for a whole turn again, as it does today.

**The outcome**

- Fewer lost turns. Thrum has had 94 Invalid results, 45 of them on design reviews.
- Step 0's refusal reasons show how many were slips. If few were, this step shrinks.

**The cost and the risk**

- A reviewer asked to fix a missing field could change its verdict. The repair message names only the format
  problems, not the verdict.

**Why the old part exists**

- Invalid was the safe answer when the script couldn't tell a slip from tampering.
- Edits outside the agent's own files stay Invalid.

## Step 3: fields replace the script reading agents' prose

**What changes**

At the places where the script decides by matching words in an agent's free text, the agent fills a field instead,
and the script checks the field while the session is still open.

These two come first, because they need no migration:

- **`stuck_next`** in `commands/run_command.py` matches "can't be met" to choose between a planner and a new
  builder. A Blocked reason that the builder states replaces it.
- **`within_design_next`** in `commands/state_commands.py` looks for "split", "trim" or an ID in the `Human decides`
  line. When it misses, a decision you kept for yourself goes to the lead. A field that lists the decisions you
  reserved replaces it.

These come later, if step 0 shows they cause trouble:

- the review's Must Fix sections, parsed in `review_revision_modules`;
- the module table's Needs cell, parsed in `plan_ahead`;
- the `needs X's files` and `Diagnose …` patterns in `plan_command.py`.

**What gets simpler**

- Regular expressions that try to read intent, each one a guess.

**The outcome**

- The routing is exact.
- The judgement stays with the agent that had the context.

**The cost**

- Each new stored name needs a glossary row and help text.
- The Needs column, if it changes, needs a `migrate` step.

## Step 4: the supervisor starts what is fully decided, and passes on the rest

The release for this step is 3.10.0.

**What changes**

- **The supervisor may also start planners whose task the script wrote whole:** the next stretch, and planning
  ahead. Today the lead copies these commands unchanged, which costs two turns and adds nothing.
- **Diagnosis planners still go to the lead,** because the lead is meant to read the findings against the vision
  first.
- **Anything that ended unusually goes to the lead, not back into the queue:** Blocked, Invalid, a red main, or a
  run stopped by an install. The supervisor starts work that can start fresh, and nothing that has already failed
  once in a way it can't explain.

**What gets simpler**

- The restart rules in `routine_start` and `fill_builders`.
- The `upgrade_stopped` and `legacy_run_words` compatibility, once Thrum's runs are past the versions it serves.

**The outcome**

- The restart loops stop.
- Planning stops waiting on the lead copying a command.

**The cost**

- An unwanted planner costs more than an unwanted builder, because planners run on the strongest model.
- The lead can still stop one with `human hold`.

**Why the old part exists**

- So the build kept moving without the lead.
- The part that only started fresh work did that well.
- The trouble came from restarting work that had stopped for a reason.

## Later, once the numbers are in

- **Whether a work package needs a reviewer.** Today the kind of proof decides it. A field the planner sets, with
  its reason, would sit above today's rule.
- **The design round limit.** After two rounds, a revision is approved without anyone reading it. Instead, the last
  reviewer could name the findings that must hold up building, and only those go to the lead.
- **Planners side by side.** Planners limited to different modules run at once, and that is where today's deadlock
  came from. If step 0 shows planners are rarely waiting on each other, one planner at a time is simpler and can't
  deadlock.
- **The size of `cmd_run`.** It is about 1,000 lines with 15 closures, holding every builder-turn rule. Steps 1 to 4
  remove some of those rules. Whatever is left gets split as ordinary upkeep.

## What stays as it is

- `flow` signs. The script computes them and flags them, and the lead decides. This is the shape step 1 copies.
- Field ownership, the record file, and checks rerun in a clean checkout.
- The last-line check with nudges.
- Routing by quota.
- The script never reverting a commit or redeeming a turn.

## How it ships

- **Four releases,** one per step, 3.7.0 to 3.10.0, with step 2 and step 3 sharing 3.9.0.
- **Each release is installed when Thrum is quiet,** and you hear about it first.
- **Each one should remove more code than it adds,** step 0 excepted.
- **Each one is judged against step 0's numbers** about a day after its install: Done per day, two-hour turns, and
  Invalid results by cause. Anything that doesn't move them is reconsidered before the next step.
- **The skills change in the same release as the script.** That means the lead's `stages/4-build.md` for steps 1
  and 4, and the planner's `tasks/fix.md` for step 1.

## Decisions for you

1. Whether the order is right. Step 1 has the most effect. Step 0 is first only so that step 1 can be judged by its
   outcome.
2. Whether the lead should be woken for every red main, at any hour, or only during hours you set. Waking it every
   time is simplest, and costs a lead turn at night.
