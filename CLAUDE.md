# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this repository is

This repository is where agent skills are written and published to [skills.sh](https://skills.sh) and to the
`ryannel-skills` plugin marketplace (the remote is `github.com/ryannel/skills`). The skills are about building
software with AI agents. Most of the work is researching a topic and writing skill files by hand, but three skills
carry real code: `skills/orchestration/lead/scripts/agent_loop.py`, `skills/agent-relay/` and
`skills/codebase-review/scripts/review_state.py`, all tested under `tests/`, and `install.py` sets the plugins up for
each host.

`ui-design` and `ui-review` are unpublished and not ready for use. They live in `workbench/ui/`, with their authoring
spec in `.agents/skills/ui-skill` and the tests for their `ui.py` in `tests/ui`. Don't register or install them until
the owner says they're ready.

The image and video skills that used to live in `skills/generative-media/` moved to `../media-lab` on 28 November
2026, with their authoring spec, research and freshness records, because they were too specialised for a general
skills repo. Work on them happens there.

**A suite's skills live at `skills/<domain>/<skill-name>/`, and each domain is one plugin entry in
`marketplace.json`.** `orchestration` (authoring spec `.agents/skills/orchestration-skill`) is the only one.
**A standalone skill, useful on its own, lives at `skills/<skill-name>/`** with a plugin of its own:
`prompting-agents`, `skill-creator`, `domain-language`, `agent-relay`, `codebase-review` and `inspect-3d`. skill-creator and orchestrate
declare prompting-agents as a dependency, so it is always installed beside them. Orchestrate also declares
domain-language, because its skills say when a name is added or agreed and domain-language says how, and
agent-relay, which starts every agent it runs.

When a new domain is added, keep it apart from the others:

- **A new domain gets its own authoring spec**, because a spec is shaped around one kind of skill and would produce
  nonsense for another.
- **Cross-skill links stay inside a domain.** Every link is `../sibling/` or `../../sibling/reference.md`. A link
  reaching across domains usually means the two skills belong in the same one.
- **Freshness cadence is per skill**, set by how fast the facts it names change.

## Directory roles

- `workbench/<topic>/` holds research, plans, reviews and results for work in progress. Nothing here is published.
- `skills/` holds the published skills. Registration in `.claude-plugin/marketplace.json` and a section in the
  README is what publishes a skill.
- `.agents/skills/` holds authoring machinery only: `orchestration-skill` (the spec for the orchestration domain),
  `skill-freshness` (the freshness protocol), and `skill-creator` (a symlink to the published `skills/skill-creator`,
  which this repo uses to write and test its own skills). It is symlinked at `.claude/skills` so Claude Code
  discovers them.

  **`claude -p` and the Agent SDK use the Claude plan's limits** when signed in with the plan (Anthropic support note,
  updated 7 Oct 2026); they bill the API only if an API key such as `ANTHROPIC_API_KEY` is set. So check no key is in
  the environment, and ask before large eval batches, because they spend quota.

## Why the authoring skills are not catalogued

`orchestration-skill` and `skill-freshness` are readable by anyone browsing GitHub, but they are not listed in
`marketplace.json`. Both depend on this repo's layout (where skills sit, how they are registered, `freshness.json`),
so they would misfire anywhere else, and a version general enough to publish would lose what makes them work.

Each carries

```yaml
metadata:
  internal: true
```

which hides it from `npx skills add ryannel/skills --list` unless `INSTALL_INTERNAL_SKILLS=1` is set. Claude Code
still finds them here through the `.claude/skills` symlink.

## Freshness protocol

Published skills name models, CLI flags and prices that change. `freshness.json` at the repo root holds each skill's
check cadence (`hot`, `active` or `stable`), when it was last checked, a watchlist of its claims that are likely to
change, and open drift findings. The `/skill-freshness` skill runs the protocol: it checks due skills with one
subagent per skill, merges their reports into the state file, and stages repairs separately. When publishing a new
skill, register it with `/skill-freshness register <name>`.

## Agent skill format

Each skill is a folder whose entry point is a `SKILL.md` file: YAML frontmatter followed by a markdown instruction body, plus any supporting files/scripts the skill needs in the same folder.

```markdown
---
name: <kebab-case-name>
description: <what it does + when to use it — this is the trigger the agent matches on>
user-invocable: true        # optional
allowed-tools:              # optional — restricts the tools the skill may call
  - Read
  - Write
  - Bash(ls *)
---

# <Skill title>

<Instructions for the agent…>
```

The `description` is load-bearing: it is how an agent decides whether to invoke the skill, so it must state both the capability and the "use when…" trigger.

## Authoring workflow

Use `skill-creator` to write and test a skill, and `orchestration-skill` as well when the skill is part of the
orchestration set. In outline:

1. Gather the research into `workbench/<topic>/`.
2. Write the skill into `skills/<skill-name>/`, or `skills/<domain>/<skill-name>/` for a suite.
3. Register it: add it to `.claude-plugin/marketplace.json` and the README, then run
   `/skill-freshness register <name>` so it doesn't go stale unnoticed.
4. Commit and push. Both hosts install what is on `main`.
