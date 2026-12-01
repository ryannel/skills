# What every batch shares

Orchestrate is a generic set of skills, in `skills/orchestration/`, that runs AI agents to deliver a software
project. The user chats with one agent, the lead. The lead runs the build through `lead/scripts/agent_loop.py`,
which starts planners, builders and reviewers, keeps the records, and wakes the lead when something needs its
judgement. The same script runs on any project, in Claude Code and in Codex, so nothing in it may be particular to
one project.

Thrum, a game engine, has been built with orchestrate for a week. Its delivery showed where the script costs the
lead turns and the user attention, and `workbench/thrum-delivery-2026-11-29/IMPROVEMENTS.md` is the list of changes
that came out of it. Each item there says what happened (the evidence), what to change, what gets simpler, the cost,
and why the part it changes exists. The section "What the Thrum lead asked for" is the lead's own account of the
faults it hit, and it is usually the most precise description. Your batch file names the items that are yours.

The proposals in the list are a direction, not a specification. You know the code better than the person who wrote
them, so where a different design reaches the same outcome more simply, or fits the script's existing patterns
better, use it and say why in your report. Keep what each existing part is for, because each was added after a
real failure: warnings still fire the first time, the escalation steps and the design-review round limit stay, and
evidence of unfinished work is never deleted without the user's consent.

## How the repository works

Read `.agents/skills/orchestration-skill/SKILL.md` first. It says what belongs in the script and what in a skill:
the meaning of a result goes in its command's `COMMAND_HELP` entry, a new setting goes in `SETTINGS_TEMPLATE` and
`profile()`, and new names follow `skills/orchestration/GLOSSARY.md`, whose Results table must list every result the
script prints. It also says how the tests work.

The tests are in `tests/orchestration/`, with shared helpers in `support.py`. Each change needs tests that would
fail without it. `python3 tests/orchestration/run.py` runs the whole suite; on this machine it can take ten minutes
while another project's build loads it, so run the focused test files while you work and the whole suite once at
the end. `test_prompts.py` keeps a saved copy of each prompt the script sends; when you change a prompt on purpose,
rewrite the copies as the spec describes and read their diff.

## Boundaries

The prose of the skills is being rewritten by hand in parallel: every `SKILL.md`, the lead's `stages/`, the
planner's and reviewer's `tasks/` and `references/`, and `skills/orchestration/README.md`. Leave those files alone.
When your change means a skill should say something new (a new command the lead should reach for, say), put the
fact and why in your report instead. The prompts the script sends, in `<role>/prompts/` and the `_TEMPLATE` texts
in the script, are yours to change where your work needs it; write them as the `prompting-agents` skill describes.

Other batches may have left uncommitted changes in the tree. Build on them, and don't revert anything you didn't
write. Don't commit, push or run `install.py`: the user reviews the whole set before it ships.

`~/Workspace/thrum` has a live build running on the installed copy of this script. Reading its ledgers in
`.git/orchestrate/` is fine and often useful as real data; don't write anything there or run the script against it.

## What finished looks like

Every item in your batch is done, or you say why not. The whole suite passes, and the result of
`python3 skills/skill-creator/scripts/check_skill.py skills/orchestration/lead` is clean. Before you finish, read
your batch's items in the list again and check your work against each one, including the evidence in "What
happened", since that is the case the change has to handle.

Then report, in plain paragraphs, for each item: what you changed and where, how a test shows it, and anything you
decided differently from the list and why. List the facts the skills' prose now needs, each with its reason, and
anything you suspect but didn't confirm. Keep the report under 800 words.
