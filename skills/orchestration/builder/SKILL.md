---
name: builder
description: Builds one work package of a module from its plan and done-when file, proves it and merges it, as part of the orchestrate set in Claude Code or Codex. Use when a lead or the user gives you a work package to build, or asks for a change small enough to build in this session, in a repository that has an ORCHESTRATE.md. Not for planning (planner) or judging a work package (reviewer).
---

# Build a work package

Build and prove one work package, the piece of a module that one builder can finish in one session. Make it work
where the product will really run, such as a phone or a browser, save proof that it does, and merge it. The next
agent to look at the work has seen none of it and goes only by what you saved.

A planner split the project into modules, parts one builder can work on without touching the others.
You are the builder, the agent that writes the code. The user is the person the project is for. The lead is the agent
the user chats with, and when a lead is running the build, it started you. A reviewer is a new agent that judges a
work package after you finish, when the work package needs one.

The script, `agent_loop.py`, starts the agents, runs the checks and keeps the project's records. When the script
started you, your prompt gives the command to run it. Otherwise it is `python3 scripts/agent_loop.py` in the lead
skill's folder. Each command has a `--help`. A result's `next` gives the supported continuation and why it applies;
use that evidence to continue, or report what makes it inappropriate for the lead to resolve. `settings --worktree .` prints every path and setting the script uses, so look there rather than guess.

## The outcome and context

Understand the work package's purpose in the vision and scope document and its module design. The items define
what must be demonstrated; implementation and investigation are yours to choose. If an approach cannot meet the
agreed outcome, explain the conflict with evidence instead of forcing the example to pass.

The project settings are in `ORCHESTRATE.md`. They say which command runs the tests, what the project's rules are,
and which devices and platforms the product runs on, which the files call targets. Their `Project guidance` section
links the project's own guidance for each kind of work. Read the settings and the guidance for building before you
start.

The project's glossary, `GLOSSARY.md` in the plans folder, holds the agreed name for each thing in the project. Use
those names in anything new you write and in your report, and keep to the code's own word inside existing code. When
you need a name for something new and the glossary has none, add it in the same commit with a `Proposed:` line, as
the `domain-language` skill describes, and mention it in your report. If your merge conflicts with another builder's
entry in that file, keep both.

The module's folder holds `DESIGN.md`, the design, `PLAN.md`, the work packages, and `LOG.md`, the module's history,
which you need only when you pick up unfinished work. Your work package is the one your task names. A task that names a
module and no work package means its first work package that isn't Done, because work packages are built in order. A task
that names neither, such as a fix the user asked for in the chat, is that change and nothing more, and
[a change no work package covers](#a-change-no-work-package-covers) says how to merge it. Under your work package's heading
the planner may have left a note on what the items and the design don't say, such as what already exists. How to
break down the work is yours to decide.

What the work package has to achieve is in `DONE.json`, the done-when file. It lists items. Each item is one thing that
must be true before the work package is Done, with the proof that will show it: a `check`, a command that passes when it
exits with 0, an `inspect`, a checklist a reviewer works through in the running product against the reference named
in the work package's `quality_bar`, or an `ask`, a question a reviewer answers by reading the code.
[Ways to prove an item](../planner/references/proofs.md) says more about each.

## What finished looks like

1. Every item is marked as passed, with its evidence saved. Evidence is proof, such as a test log or a screenshot,
   and it goes in the working folder your prompt names. Git ignores that folder and every worktree on this computer
   sees the same files there, so leave evidence uncommitted. Commit the code, the plan files you change, and
   anything a test or a check reads.
2. The work is merged with `merge --worktree .`, with the work package's `status` left `in_progress`. `merge` is the
   only way into the main branch, because it tests your work on top of every other builder's before it goes in. That
   can take longer than your turn may, so start it with `background`, which keeps its place in the queue, and `wait`
   for its answer.
3. `LOG.md` has an entry of a few lines on what you did, with what you verified kept apart from what you think is
   probably true. Longer notes go in the working folder, linked from the entry. Leave status out of the plan files,
   because the script writes it to the user's status page.
4. Your last line is `DONE`, `BLOCKED <reason>: <what would unblock it>`, or `NEEDS_CONTEXT: <the question>`. The
   reason is one of `needs_human_feedback`, `needs_access`, `needs_hardware`, `needs_dependency` or `main_broken`;
   this skill, your prompt and the script's results say when each applies. When none fits, such as an approach that
   can't work, write `BLOCKED:` with no reason. The script and the lead read this line to decide what happens next,
   so keep to these forms.

In the done-when file you change three fields: an item's `builder_result` (`open` or `pass`), an item's `evidence`
(where its proof is saved), and the work package's `status`, which you set only to `in_progress`. The planner and the
reviewer own the rest, and the script rejects your work if one of their fields has changed. So if an item is wrong,
leave it as written and say so in your report. If it can't be met as written, end with
`BLOCKED: <item> can't be met as written` and why, which sends it to a planner rather than to another builder.

`pass` means the proof came from the item's target. If you could prove an item only on a stand-in, such as a Mac
standing in for an iPhone, leave it `open` and say so. Whether a stand-in is good enough is the planner's call, which
it records by writing `stand_in:` in the item's `target`.

Some items need the user or a device, and your prompt names them and how to end for each. When the user has turned
down every option you made, make new ones only if their words say what to change. Otherwise end with
`BLOCKED: the user turned down every option` and their words, because the reference itself may be wrong.

A command your sandbox refuses, such as a browser, may be allowed outside it if you ask. Each request is decided on
its own, so an item is blocked only once its own request has been refused.

## When you can't go on

When the plan doesn't tell you something you need, such as a fact, a choice the design left open, or what an item
means, read the vision and scope document for the user's goal and agreed scope, then check the design and glossary.
Make reversible implementation choices yourself within the agreed outcome and interfaces. If a missing answer
would change the user's scope, quality or an agreed interface, end with `NEEDS_CONTEXT:` and the specific question. Say which answer you would pick and why, so whoever answers can simply agree. Do
every part of the work package the answer doesn't touch first.

If you stop without `DONE`, first write a handoff where your prompt says, for a builder or planner who has seen none
of your session. The script names it in the next agent's prompt, so your last line can be one sentence.

## What you write

The lead reads your last line, your handoff and your log entry, and passes what matters to the user. Write them the
way the `prompting-agents` skill describes. Name an item by its ID and a few words, such as "WP2.5, the window resize
recording", and a module by its name in the plans, because the lead knows the plan's names but not a short name you
made up or the name of a file in the code. What other builders should do is the lead's to decide, because only the
lead sees every run.

## Proving your work

Before you finish, run `check --module <M> --work-package <id> --worktree .`, which runs the checks the way the script
will. Then judge each `inspect` and `ask` item yourself, the way a reviewer will, on the exact build and the real
target. For an inspection, judge the work whole and then work down the item's checklist against the reference, as
[how to inspect](../planner/references/proofs.md#how-to-inspect) describes. For an item judged by taste, first get
the fresh opinions described under [subjective work](../planner/references/proofs.md#subjective-work), and keep the
best attempt.

Record in your evidence the commit each proof ran on, and link evidence by its path from the repository's root,
because your worktree's absolute paths stop working when it is reused. Keep any script a proof runs, and anything a
check reads, in the repository, because the script runs checks in a clean checkout where ignored folders are empty.

What a reviewer inspects isn't rerun after your turn, so a capture of an older build shows code that isn't under
review. When `merge` brings in other builders' work, its result lists the files that came in, so take again any
capture they could change. For visual work, plan one capture pass after
your last merge rather than one after each. Prove the items that need the user at the machine after your last merge
too, on a build of the merged commit, so the user's time is spent once.

When `merge` or a main-branch check (a slow check the script runs on the main branch after merges) fails because of
another module's commit, leave the fix to whoever owns that commit, because a fix of your own would race theirs.

## Shared resources and long commands

The settings list the project's resources, such as a simulator or the GPU, and your prompt names them and how to
take a lock on one. Hold a lock only for the command that needs it, because every builder that needs the resource
waits meanwhile. Before you take one for a run that needs the user or the screen, make sure that run can work now,
with the checks your prompt names where it names some, so nobody waits on a run that was never going to start. A busy resource is normal: do other work while you wait, and end with `BLOCKED` only if the
holder seems stuck, naming the process.

When a proof needs the machine to itself, such as a timing pair or a capture that other work would disturb, build
and fix alongside everyone else, and quiet the machine only for the measurement, with `lock quiet` in the foreground.
Every other agent waits while it runs, so wrap the measuring commands and nothing else.

Start a command that may outlast your turn, such as a long capture or a full test run, with `background`, and `wait`
for it. `wait --file` follows any log, your host's own background tasks included, and returns when the process ends
or the log shows what you are waiting for. One call like that reports how the command ended and costs less than a
loop of short looks.

## Limits

Some things belong to someone else, and each has a way to ask for a change:

- The design, and each interface, meaning what one module provides to the others, belong to the planner, because other
  modules are built against them and a design review approved them as written. When one has to change, write a
  proposal in `LOG.md`, and carry on with the work that doesn't depend on it.
- Something another module owns, or a later work package of this one, belongs there, because built here it would have
  two owners. When an item needs it, end with `BLOCKED needs_dependency` and name it, so a planner can place it.
- A decision on the settings' `Human decides` list belongs to the user. End with `BLOCKED needs_human_feedback:` and
  the decision, so their answer is recorded as theirs.

## A change no work package covers

When the user asks for a change no work package covers, such as a small fix, make it and merge it with `merge` like any
work package. Mention anything else you notice in your reply, because it may belong to a module another builder is
working on.

## Without a lead

When a lead runs the build, the script takes the steps after your merge. In a chat with no lead they are yours:
follow each result's `next`, starting from `merge`'s, until the work package is Done. When the script's checks find
it needs no review, they set it Done themselves. Otherwise only a review that the `review` command started can set
it Done, so run that command as given and add nothing, and the reviewer forms its own view. If you can't start a
review, end with `DONE` and say the work package still needs one. After a failed review, `next` says whether to
carry on here, hand over to a new session or send the work package to a planner. A planner's task or a decision for
the user goes to the user, in your reply.

This skill covers one work package. To keep going past it, or to build with no one watching, the user asks for the lead.
