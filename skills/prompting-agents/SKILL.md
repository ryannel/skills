---
name: prompting-agents
description: Helps you write text that another AI agent will act on, such as a brief for a subagent or session, a goal for a long unattended run, a review request, a steer, a system prompt, or a CLAUDE.md or AGENTS.md. Use before you write or send one, when you update an old prompt, or when an agent stopped early, asked for approval it didn't need or ignored an instruction. Not for writing or testing a skill (skill-creator).
---

# Prompting agents

The agent you hand work to is intelligent, probably as good at the job as you are. This skill calls it the reader.
Guide it with the intention behind your ask and the outcome you're after, and leave it to decide how to get there.
It will see the task close up as it works, so its plan will fit better than one you write in advance. Over-specifying
hurts, because the reader treats everything you write as something to act on, and every step or rule you add narrows
what it can do.

What the reader lacks is context. It hasn't seen your conversation and can't ask what you meant; it knows only what
you wrote and what it finds in the files. So a good prompt hands over what the reader can't find for itself, and
little else. Before you send one, read it once as if you had seen nothing else.

## What the reader can't find without you

- **What the work is for.** A sentence is enough. When the reader meets a case you didn't foresee, the purpose is
  what it decides with.
- **What done looks like, and how anyone will know.** A test that passes, a file written, a screenshot beside the
  design. Without a check, the reader stops when the work looks finished. Ask for the evidence, meaning the command
  and its output, rather than the sentence "all tests pass".
- **What lives only in your head.** Decisions made in conversation, approaches already tried and ruled out, which
  source is the authoritative one, which of two designs the person prefers. Hand over a path, a log or a screenshot
  rather than describing it, and mark quoted text as a quote so the reader doesn't take it for instructions. Check a
  claim before you pass it on, because once a guess is in a prompt it becomes the reader's requirement.
- **The real limits.** Take them from the project's rules and from what the person said, not from your own caution.
  Name the exact action and the reason: "get approval before you run a migration, because staging shares its
  database with the demo." A vague limit such as "be careful with git" makes the reader hesitate over everything.
- **Where the result goes.** Name a format only when a program or another agent will read it. Otherwise ask for the
  main finding first, with what was confirmed kept apart from what is suspected. If the reply comes back into your
  own context, say how long it should be.

A run nobody is watching needs two more things, because no one will be there to answer a question. Say what blocked
looks like and that the reader should note it and carry on with the rest. And say you'll review the result at the
end, so it doesn't stop partway to ask whether to continue.

## What to leave out

- **Steps the reader could plan itself,** such as a reading order or the sections of a report. Give steps only when
  the order is the task, as in a data migration.
- **Emphasis.** Capitals, "IMPORTANT" and a warning said twice make the reader apply a rule too widely, until it asks
  approval for things that don't need it.
- **Reminders to do what it does anyway,** such as "be thorough", "run the tests" or "keep going". A check that
  defines done is different, and it stays.
- **Your own conclusion,** when you ask for a review or an investigation. A reader handed the answer tends to come
  back agreeing with it. Give it something to compare against, such as the spec, and make "no" as easy to report
  as "yes".

When an agent goes wrong, look for the line that caused it before you add another; deleting a stale caution usually
fixes more than adding one. To update an old prompt, start again from the purpose, done, the limits and the missing
context, and carry over only the facts that are still true.

## Where an instruction belongs

An instruction works best close to the moment it applies. Put what one task needs in the prompt, what every session
in a repository needs in its instruction file (`CLAUDE.md`, `AGENTS.md`), and a procedure some tasks need in a
skill. An instruction file is read on every task, so a line earns its place there only if the agent can't find it by
reading the repository. What must hold every time, without exception, belongs in a hook, a test or a permission rule,
which the host enforces whatever the model decides. If you keep strengthening a line and the reader keeps missing
it, move the line rather than rewording it.

## How to write it

Write for a reader who is clever but new, and who can't interrupt. Put the main thing first. Use ordinary words, not
the short names you invented while working, such as "the fallback path". Define a term once and keep to that word.
Make clear whose job each action is: "run the tests before you merge", not "the tests are run before merging".
Prefer a path, a number or one example to a description of them. Write whole sentences; a prompt stays short through
what you leave out, not by squeezing what's left into labels.

> Before: "CRITICAL: Auth must be thoroughly reviewed!! Check everything carefully and make sure nothing is broken."
>
> After: "Review the diff on branch `auth-refresh` against `docs/auth-spec.md`. The change makes a session renew its
> access token when the token is within five minutes of expiring. Report any requirement the diff doesn't meet, and
> any case where a user could be logged out mid-request. Leave style alone. For each finding, give the file and line
> and say whether you confirmed it by running something."
