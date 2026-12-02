# Review of orchestrate: is each job done by the right one?

A review by Claude Fable 5.2 on 2 December 2026, against orchestrate 3.6.2. It was asked, without being told the
author's own assessment, to advise on using the agents for judgement and the script for determinism and tools.

## Overall view

The design is sound: agents write and judge, the script checks who changed what, runs checks itself and owns Done. I would not move any of that.

The split goes wrong in four recurring ways. In three the script does work that needs reading and judgement; in one an agent does work that needs none.

The best model for the fix is already in the release notes. The load gate was added in 2.11.1, patched in 2.11.2, 2.11.3, 2.11.4, 2.12.0 and 2.12.1, then removed in 2.13.0 with "the lead decides what to do about a busy machine". The same thing is now happening to failure attribution.

Sources: I read the skills, prompts, help, release notes and parts of the script myself. Two subagents inventoried the rest of the script, and I spot-checked what I cite. I also read Thrum's delivery history (`~/.orchestrate/history/thrum-54a0cc/`) and its defect log (`~/Workspace/thrum/.git/orchestrate/defects.jsonl`), read-only.

## Main recommendations

### 1. The script gathers failure evidence; an agent names the cause

**What.** Keep the mechanical parts: retry, bisect, split a batch, land or reject on "fails twice with the branch, passes without it". Stop turning that into a named culprit and a pre-written fix task. Hand over the evidence instead: for each commit and attempt, which tests failed, the load, and the script version. The reader is the lead or a planner task that treats the bisect result as a hypothesis.

**Where.**
- `orchestrate/main_branch_checks.py`: `main_check_verdict`, `main_check_bisect`.
- `orchestrate/merge/landing.py`: `compare_merge_base`, `commit_modules`.
- `orchestrate/merge/merge_queue.py`: `main_check_fix_next`.
- `orchestrate/routine_steps.py`: `main_broken`.
- `planner/tasks/fix.md`: it says "Find what in that commit breaks it", which anchors the planner on the script's guess.

**Why an agent.** The cause depends on reading logs, and the script only sees exit codes.
- Confirmed: 8 of the 17 Thrum defects are the script misattributing a failure. The lead saw each time what the script could not: a different test failed on each bisect step; the same commit had passed an hour earlier; the real change was the orchestrate install.
- Confirmed: each was answered with another rule, in 3.5.1, 3.5.2 and 3.6.1.
- Inferred: the next misattribution will have a shape those rules don't cover.

**Cost and risk.** One more agent turn per red main. The lead needs a compact evidence table, not raw logs, or its context fills.

### 2. Replace regex over agents' prose with fields the agent fills, checked while it is still in session

**What.** Where the script routes on free text, have the agent write a typed value, and validate it before the session ends.

**Where (all confirmed).**
- `commands/run_command.py`, `stuck_next`: a regex for "can't be met" picks planner or new builder. A reason such as `BLOCKED item_unmeetable` would replace it.
- `commands/state_commands.py`, `within_design_next`: looks for "split" or "trim" or an ID in the free-text `Human decides` line to decide whether the user must be asked. A miss gives the lead a decision the user reserved.
- `commands/review_command.py`, `review_revision_modules`: parses the review's markdown for Must Fix sections and plan paths.
- `what_next.py`, `plan_ahead`: parses "modules 1 to 10" out of the module table's Needs cell.
- `commands/plan_command.py`: `needs X's files` and `Diagnose (\S+) (\S+)\.` matched against text.

**Why.** Reading prose is the agent's strength and the script's weakness. A typed field keeps the judgement with the agent and makes the script's part deterministic.

**Cost.** New stored names need glossary rows, help text and, for the Needs column, a `migrate` step. Do the first two bullets first; they need no migration.

### 3. Let the agent that made a format slip repair it, instead of discarding the turn

**What.** When the script's ownership or format check fails after a builder, reviewer or planner turn, send the problems back to that session for one repair turn. The last-line check already does this through `one_session` and its two nudges.

**Where (confirmed).**
- `commands/review_command.py` around lines 391-435: a missing verdict, a missing finding, or PASS with a non-pass verdict gives INVALID. Nothing merges, and `next` is a new review on the other host.
- `commands/run_command.py` around 1063-1073: a builder's stray field ends the run INVALID with `next` to a planner. The builder is never told.
- `commands/plan_command.py` 566-659: the same for planners.

**Why.** The check belongs to the script. The repair belongs to the agent, which still holds the context of a turn that may have cost an hour.

**Evidence.** Thrum's history has 94 INVALID refusals, 45 of them on design reviews. The history keeps no detail for them (`detail` is empty on all 94), so I can't say how many were slips and how many were refusals before any agent ran.

**Risk.** A reviewer asked to fix its fields could be led to change its verdict. Keep the repair message to the format problems, and keep INVALID for edits outside its own file.

### 4. Make script-written planner starts routine

**What.** Let the supervisor start a planner when the task text is entirely the script's: the next stretch (`for_planning`), `plan_ahead`, a diagnosis, and a `fix` for an invalid done-when file.

**Where.**
- `routine_steps.py`: `routine_start` accepts only `run` and `review` (confirmed).
- `what_next.py`: `next_for` writes these plan commands whole, with `by: lead` and no `decides`.
- `supervisor.py`: `fill_builders`.
- `lead/stages/4-build.md`.

**Why the script.** The README's own argument for 2.4 applies: a lead running a printed command unchanged adds two turns and nothing else. The lead keeps its say through `human hold` and `--task`.

**Cost and risk.** Planners run on the strongest model, so an unwanted one costs more than an unwanted builder. A diagnosis is the place the lead is told to read findings against the vision first. I would start with next-stretch and plan-ahead only, and count how often the lead changes a diagnosis task before making that one routine.

### 5. Three counters that stand in for a judgement

Lower priority. All confirmed in code.

- **Whether a work package needs a reviewer** (`plans/done_when.py`, `needs_review`). It is decided by proof type. The README already calls this a trade-off to revisit. Let the planner mark a work package as needing review, with its reason, and keep today's rule as the floor.
- **Design approval at the round limit** (`DESIGN_REVIEW_ROUNDS = 2`, `plan_command.py` 797-807). The script approves a revision nobody read. Thrum had 68 "changes" verdicts against 155 approvals, so the limit is reached often enough to matter. A cheaper option than another full review: the last reviewer says which findings must hold building, and only those go to the lead as `decides: lead`.
- **The escalation ladder** (`plans/record_file.py`, `escalation`; 3, 6 and 3). Counting is the script's job, and I would leave it. Six failed reviews without a repeat before a diagnosis is a long way, though. Thrum's work-package reviews were 197 pass and 64 fail, so the history can show how many reached four.

## Other things I noticed

- **Two-hour turn limits.** Thrum's history has 390 turns ended by the limit (exit 124), 385 of them builders. I don't know what they were doing. One defect describes a builder looping on `wait` for two hours on a dead job. It is worth a breakdown by last tool call.
- **Refusals aren't measurable.** The history drops the reason for every `script_refused` event. A short problem class per refusal would let you check recommendation 3 before building it.
- **Version churn.** Thrum's history shows 48 script versions in about three weeks. Compatibility code for mid-build upgrades is accumulating (`upgrade_stopped`, `legacy_run_words`, `older_check_verdict`). One defect was a bisect blaming a commit for a failure the install caused.
- **Housekeeping is silent.** `watch_look` in `watch.py` removes checkouts and worktrees and discards the return values. A line in `flow` would let the lead connect a missing tree to its cause.
- **`cmd_run` is about 1,000 lines with about 15 closures.** Every builder-turn rule lives in it, including several commented as coming from one Thrum incident. This is a maintenance risk, not a boundary problem.
- **The lead edited script state by hand.** One defect records the lead writing `.exit` files to clear stuck jobs. The skill tells it not to edit records; job files are a grey area worth naming.
- **Repeat detection by finding name** relies on the reviewer reusing a name exactly. The item-level repeat count backs it up, so the risk is small.

## What I would keep as it is

- `flow` signs: the script computes and flags, and the lead decides. This is the shape recommendation 1 asks for elsewhere.
- Field ownership, the record file, and checks rerun in a clean checkout.
- The last-line protocol with nudges.
- Routing by quota.
- The script never reverting or redeeming.

## Not checked

- I did not run the tests or read `tests/orchestration/`.
- I did not read `hosts/` beyond the subagent's inventory, or the planner's `module.md` and `project.md` tasks.
- I did not verify how the supervisor came to start a design planner in the 1 December defect.
