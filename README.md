# ryannel/skills

Skills for building software with AI agents, in Claude Code, Codex and Antigravity.

A skill is a folder of instructions, with a `SKILL.md` file at the top, that an agent loads when the task in front
of it matches the skill's description. The skills here cover the parts of agent work that go wrong most often when
an agent is left to its own habits: planning and building a whole project with several agents, writing the prompts
one agent hands another, writing and testing skills, keeping a project's words consistent, checking a web app the
way a person would use it, reviewing a whole codebase, and driving one vendor's agent from another's.

The biggest is orchestrate, a set of five skills and a script that run a project from your first description to a
finished build while you stay in one chat. `ui` pairs an audit-only interface review skill with a gated design and
rebuild skill, and the other five are standalone skills, each useful on its own. A few
depend on each other, and installing one brings what it needs:

| Plugin | What it does | Installs with it |
|---|---|---|
| [orchestrate](#orchestrate) | Plans and builds a project with a lead agent, planners, builders and reviewers | prompting-agents, domain-language, agent-relay |
| [prompting-agents](#prompting-agents) | Writes the briefs, goals, steers and instruction files that other agents act on | |
| [skill-creator](#skill-creator) | Creates, rewrites and tests skills | prompting-agents |
| [domain-language](#domain-language) | Builds and keeps a project's glossary with you | |
| [agent-relay](#agent-relay) | Drives Claude Code, Codex and Antigravity from one command line | |
| [ui](#ui) | Reviews interfaces into a 3-track action plan, proves redesigns on example pages in a throwaway branch, and drives a CLI-checked full rebuild | domain-language, prompting-agents |
| [codebase-review](#codebase-review) | Reviews a whole codebase, or what changed since its last review, with a team of agents, for its code and its design | |

[![skills.sh](https://skills.sh/b/ryannel/skills)](https://skills.sh)

## Installing

From a clone of this repository, with Python 3, run:

```bash
python3 install.py
```

This installs orchestrate, prompting-agents, skill-creator, domain-language and agent-relay as plugins in every host
it finds on your machine (Claude Code, Codex and Antigravity), for your user account. Restart any open sessions
afterwards, because skills load when a session starts. To install only some of them, name them:

```bash
python3 install.py --plugins ui,domain-language
```

To install one skill without the plugin system, use the `skills` command line from skills.sh:

```bash
npx skills add ryannel/skills --skill domain-language
```

`install.py` is the better route for orchestrate, prompting-agents and skill-creator, because it also installs
their dependencies on Codex, which doesn't read them from the marketplace, and adds the line to Codex's
`AGENTS.md` that prompting-agents relies on there. [Setting up Claude Code and Codex](docs/HOST-SETUP.md) covers host-specific details, migration, and updates.

## Orchestrate

```text
You ──▶ Lead ──▶ Planner ──▶ Builders (parallel) ──▶ Reviewer (fresh session) ──▶ Done
```

Orchestrate lets AI agents plan and build a project while you stay in a chat. It suits web apps, native apps,
command-line tools, libraries and engines, and work judged by taste, such as a game's look or a set of icons, where
you pick the look before the build starts.

You talk to one agent, the lead. The lead finds out what you want and writes it down as a vision and scope
document, agreeing the project's names with you as they come up. A planner splits the project into modules and
writes each module's design and its work packages, each with a done-when file that says what finished means in
checks a script can run. Builders build the work packages, and each finished one goes to a reviewer, a new session
that has seen none of the work, which uses the product and reads the changed code. The lead comes back to you
whenever a decision is yours.

The lead starts the other agents by running commands from one script, `agent_loop.py`, which also runs the checks
and keeps the records. A work package is only set to Done after the script has run its checks itself. The script
can keep several builders busy at once, up to a number you set, and sends each one to whichever host has quota to
spare. A project describes itself once, in an `ORCHESTRATE.md` file of project settings, so the skills don't need
to know anything about your project in advance.

| Skill | What it does |
|---|---|
| [`lead`](./skills/orchestration/lead/) | Leads the project: interviews you for the vision and scope document, has it planned, runs the build through `agent_loop.py`, and brings your decisions to the chat |
| [`planner`](./skills/orchestration/planner/) | Splits a project into modules, and writes each module's design, work packages and done-when file, and the project settings |
| [`builder`](./skills/orchestration/builder/) | Builds one work package, proves it and merges it, in Claude Code, Codex or Antigravity |
| [`reviewer`](./skills/orchestration/reviewer/) | Judges a design, or a work package that is Ready for Review, from a new session |
| [`models`](./skills/orchestration/models/) | Keeps the model catalogue and the project's table of agents current when models launch or retire, from the vendors' own pages |

The [orchestration README](./skills/orchestration/README.md) walks through a whole project step by step and gives
the reasons for the design. The set's own names, such as work package and Ready for Review, are defined in its
[glossary](./skills/orchestration/GLOSSARY.md).

To install it on its own, run the installer from npm in an interactive terminal with Node.js, Git and Python 3:

```bash
npx @ryannel/orchestrate
```

It asks whether to set up Claude Code, Codex or both, and whether to install for all your projects or only the
current repository. Codex installs plugins for all projects only. Then restart open sessions and run `/planner`
in the project, which writes `ORCHESTRATE.md`.

## prompting-agents

[`prompting-agents`](./skills/prompting-agents/) is for any text another AI agent will act on: a brief for a
subagent or a new session, a goal for a long run nobody is watching, a review request, a steer for an agent that
is already working, a system prompt, or an `AGENTS.md` or `CLAUDE.md` file. The agent on the other end starts with
nothing but that text. Most bad prompts fail because they tell it how to do work it already knows how to do, or
leave out something it needed and had no way to find.

The skill is one short file. It says to guide the agent with the intent and the outcome and leave the method to
it, then says what context such a text has to carry, what to leave out, where an instruction belongs, and how to
write it plainly. It names no model, so it doesn't go stale with each release. Its description is what makes it
load, with no hook. The research behind it is in
[workbench/prompting-agents](./workbench/prompting-agents/README.md).

## skill-creator

[`skill-creator`](./skills/skill-creator/) creates, rewrites and tests skills for Claude Code, Codex and other
hosts. It keeps the method of Anthropic's skill-creator: write the skill from a real task, test it with and
without the skill in fresh sessions, show the results to the person, and fix the cause of each failure rather than
the symptom. It takes its writing guidance from prompting-agents.

Its one script, `check_skill.py`, finds the mistakes that make a skill fail to load or be chosen without
any error, such as frontmatter that isn't valid YAML, a description over the length limit, or a link to a file
that isn't there. The research behind it is in
[workbench/skill-creator](./workbench/skill-creator/README.md).

## domain-language

[`domain-language`](./skills/domain-language/) builds a project's shared vocabulary with you and keeps it in
`GLOSSARY.md`. Domain-driven design calls this the ubiquitous language. Without one, each agent session picks its
own words, and soon the code says `pending_review`, the docs say "claimed" and you say "ready", and nobody is sure
those are one thing.

The skill prefers the terms your field already uses, looked up rather than guessed. It looks for one word used for
two things and one thing called by two words, uses the agreed terms itself, fixes code and docs that drift from
them, and adds a pointer to `AGENTS.md` so later sessions keep to them.

## agent-relay

[`agent-relay`](./skills/agent-relay/) is a skill and a command-line tool for driving Claude Code, Codex and
Antigravity from a script or from another agent. One command starts, resumes and stops a turn, sends a message to
a running session, opens a session in its desktop app, and reads each host's remaining quota and banked resets.
The result is the same JSON whichever host did the work.

It is a thin layer over each vendor's own command line. It doesn't call any model API itself, so every run uses
the sign-in and plan of the CLI that runs it. It uses each vendor's documented interfaces, and marks the few
undocumented ones as experimental, each with the vendor issue that would retire it. Orchestrate starts every agent
through it. Its [README](./skills/agent-relay/README.md) lists the commands.

## ui

The `ui` suite replaces `dogfood-ui` with two skills for interfaces in any medium—web, desktop, mobile, CLI/TUI,
canvas/spatial, conversational/agentic and 10-foot or hardware displays—backed by one deterministic CLI
(`scripts/ui.py`):

| Skill | What it does |
|---|---|
| [`ui-review`](./skills/ui/ui-review/) | Audits a running interface without editing product files, tracks worker progress (`ui workers`, `ui progress`) so reviews can pause and resume, and returns ranked findings plus a cherry-pickable 3-track plan (`surgical` fixes, standalone shared `module`s, or full `rebuild`) |
| [`ui-design`](./skills/ui/ui-design/) | Proves an approved redesign on 1–2 living example pages in an isolated throwaway Git worktree (`ui spike`), then drives an exhaustive site-wide rebuild (`ui rebuild`) seeded from every discovered route, page, DOM view, rail, drawer and modal so nothing is dropped |

## codebase-review

[`codebase-review`](./skills/codebase-review/) compares a local scan, an overview, a quick read and a full-depth
review for the repository or paths you choose. It shows the initial reviewer count and estimates verification
work across mixed scopes. You can focus on performance, architecture, tests or documentation. It excludes vendor
trees by default. Fresh verifiers check findings, and the report explains the causes and the first changes to
make. A record by file content, area and depth lets later runs pick up outstanding work. Long reviews have a
worker limit, a live progress page and an estimated finish. A [local SQLite queue](./skills/codebase-review/README.md#issue-queue)
lets agents claim findings and record decisions without reading a long report.

## Setting up Claude Code and Codex

See **[docs/HOST-SETUP.md](docs/HOST-SETUP.md)** for per-host install details, migrating earlier standalone installs (`--replace-standalone`), updating plugins, and publishing the npm installer.

## How the repository is laid out

Each skill is a folder under `skills/`. A standalone skill sits at `skills/<skill-name>/`. A set of skills that
work together, which this repository calls a domain, sits at `skills/<domain>/<skill-name>/`, such as
`skills/orchestration/` and `skills/ui/`. Each plugin is an entry in
[`.claude-plugin/marketplace.json`](./.claude-plugin/marketplace.json), and that entry is what publishes it.
[`skills/README.md`](./skills/README.md) explains how to add a domain.

`workbench/` holds the research, plans and reviews behind the skills, and nothing in it is published. `tests/`
holds the tests for `agent_loop.py`, agent-relay, codebase-review's `review_state.py`, ui's `ui.py` and `install.py`, which run in
CI. `freshness.json` records, for each skill, how often its facts need checking against the vendors' current
releases, and what was last found.

The image and video model skills that used to be published here, such as `flux-2` and `wan-2-2`, have been
removed, because they were too specialised for a general collection.

## Licence

MIT; see [LICENSE](./LICENSE). The one exception is [`skill-creator`](./skills/skill-creator/), which is adapted
from Anthropic's skill-creator and stays under Apache-2.0, as its own `LICENSE.txt` says.
