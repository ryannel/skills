# ryannel/skills

Skills for building software with AI agents, in Claude Code, Codex and Antigravity.

A skill is a folder of instructions, with a `SKILL.md` file at the top, that an agent loads when the task in front
of it matches the skill's description. The skills here cover the parts of agent work that go wrong most often when
an agent is left to its own habits: planning and building a whole project with several agents, writing the prompts
one agent hands another, writing and testing skills, keeping a project's words consistent, checking a web app the
way a person would use it, and driving one vendor's agent from another's.

The biggest is orchestrate, a set of five skills and a script that run a project from your first description to a
finished build while you stay in one chat. The other five are standalone skills, each useful on its own. A few
depend on each other, and installing one brings what it needs:

| Plugin | What it does | Installs with it |
|---|---|---|
| [orchestrate](#orchestrate) | Plans and builds a project with a lead agent, planners, builders and reviewers | prompting-agents, domain-language, agent-relay |
| [prompting-agents](#prompting-agents) | Writes the briefs, goals, steers and instruction files that other agents act on | |
| [skill-creator](#skill-creator) | Creates, rewrites and tests skills | prompting-agents |
| [domain-language](#domain-language) | Builds and keeps a project's glossary with you | |
| [agent-relay](#agent-relay) | Drives Claude Code, Codex and Antigravity from one command line | |
| [dogfood-ui](#dogfood-ui) | Uses a web app in a real browser and fixes what a person would trip over | |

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
python3 install.py --plugins dogfood-ui,domain-language
```

To install one skill without the plugin system, use the `skills` command line from skills.sh:

```bash
npx skills add ryannel/skills --skill domain-language
```

`install.py` is the better route for orchestrate, prompting-agents and skill-creator, because it also installs
their dependencies on Codex, which doesn't read them from the marketplace, and adds the line to Codex's
`AGENTS.md` that prompting-agents relies on there. [Setting up Claude Code and Codex](#setting-up-claude-code-and-codex)
below says what it does on each host.

## Orchestrate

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

The skill says what such a text has to carry, what to leave out, where an instruction belongs, and how to write it
plainly. It has one reference file per model family, built from Anthropic's, OpenAI's and Google's guidance for
Claude Opus 5.5, Claude Fable 5.2, GPT-6.2 Astra, GPT-6.2 Sol, Gemini 4 Neon and Gemini 4 Carbon. Its description
is what makes it load, with no hook. The research behind it is in
[workbench/prompting-agents](./workbench/prompting-agents/README.md).

## skill-creator

[`skill-creator`](./skills/skill-creator/) creates, rewrites and tests skills for Claude Code, Codex and other
hosts. It keeps the method of Anthropic's skill-creator: write the skill from a real task, test it with and
without the skill in fresh sessions, show the results to the person, and fix the cause of each failure rather than
the symptom. It takes its writing and per-model guidance from prompting-agents.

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

## dogfood-ui

[`dogfood-ui`](./skills/dogfood-ui/) has the agent use a running web app in a real browser the way a new,
curious person would. Tests and DOM checks miss most of what makes an interface feel broken: a badge that leads
nowhere, a count that differs between two views, white text on a white card in light mode. The skill maps the
app's screens and the questions a person would ask on each one in `docs/ux-map.md`, fixes the causes in shared
components, and checks every fix from screenshots in every theme the app supports.

## Setting up Claude Code and Codex

`install.py` registers this repository on GitHub, `ryannel/skills`, as the `ryannel-skills` plugin marketplace, and
installs each plugin from it, so every session loads the published version from the host's own plugin cache rather
than a working copy someone is editing. If the marketplace was registered from somewhere else, such as a local
folder, it says so and registers it again from GitHub. It ends by printing where each plugin loads from.

```bash
python3 install.py                       # the five default plugins, every installed host, user scope
python3 install.py --replace-standalone  # the same, first moving aside an earlier npx-skills or hand install
python3 install.py --repo ~/code/app     # also set up that repository
python3 install.py --plugins prompting-agents --host codex
python3 install.py --source .            # install from this checkout, to try changes before pushing them
```

What each host gets (checked 9 November 2026 on Claude Code 2.1.239 and 2.1.317, and on the Codex CLI
0.167.0-alpha.3.2 inside the Codex app):

| | Claude Code | Codex |
|---|---|---|
| How | adds `ryannel/skills` as the `ryannel-skills` marketplace, then runs `claude plugin install` for each plugin | the same marketplace through `codex plugin marketplace add` and `codex plugin add`, since Codex reads `.claude-plugin/marketplace.json` itself. Without `codex` on the PATH, it uses the CLI inside `/Applications/ChatGPT.app` |
| Skills | each plugin's skills, named `plugin:skill` | each plugin's skills, named `plugin:skill`, in `$CODEX_HOME/plugins/cache` |
| prompting-agents | the skill only, which loads from its description. Installing skill-creator or orchestrate installs it too, through the `dependencies` in `marketplace.json` | the skill, plus one line in `$CODEX_HOME/AGENTS.md` saying to apply it before a handoff. Codex ignores `dependencies`, so `install.py` adds it when you install skill-creator or orchestrate |
| orchestrate | the skills, plus domain-language, prompting-agents and agent-relay through `dependencies` | the skills, with domain-language, prompting-agents and agent-relay added by `install.py` |
| `--repo` | says whether Claude will read the repository's `AGENTS.md`, judged from the CLI version and any `CLAUDE.md`, `.claude/CLAUDE.md` or `CLAUDE.local.md` in or above it. When it won't and there is no `CLAUDE.md`, it writes one holding `@AGENTS.md`. With orchestrate, it also checks `ORCHESTRATE.md`, and the run fails if the check fails. `--scope project` declares the plugins in the repository's `.claude/settings.json` instead of your user settings | nothing, because Codex reads `AGENTS.md` |

**Replacing an earlier install.** Skills installed earlier with `npx skills`, in `~/.claude/skills`,
`~/.agents/skills` or `~/.codex/skills`, would load next to the plugins and give each skill two descriptions. An
older hand-installed handoff hook in `settings.json` would also still fire. `install.py` finds both and stops before
installing anything, listing each one. With `--replace-standalone`, it moves those copies to
`~/.ryannel-skills-backup/<time>/`, removes the links that pointed into them, and drops only the old hook's entry
from `settings.json`, keeping a copy of the file there. A skill with the same name that doesn't match any committed
version of these skills is left alone.

**The retired instructing-agents skill.** prompting-agents replaced it on 10 November 2026. Installing
prompting-agents uninstalls the old plugin, treats a standalone copy of the old skill as an earlier install, and
rewrites the old line in Codex's `AGENTS.md`.

**Updates.** Push to `main`, then run `install.py` again. Both hosts fetch the marketplace from GitHub and keep one
copy per plugin version. Claude Code copies a plugin again only when its `version` changes, so `install.py`
reinstalls any plugin whose copy was made from an older commit. For Codex, `install.py` refreshes its copy of the
marketplace and copies every plugin again. With `--source <folder>`, Claude Code loads the plugins from that folder
in place, which is why that option is only for trying changes.

**No root `.claude-plugin/plugin.json`.** Every marketplace entry uses the repository root as its source, with
`strict: false`, and declares its own skills. A manifest at the root would conflict with every entry, and none of
the plugins would load.

Two things stay manual: restart open sessions so they load the new skills, and run `/planner` in a project to
write its `ORCHESTRATE.md`, because the values in it are the project's.

<details>
<summary>Publishing the npm installer</summary>

After merging, check out the merged revision and sign in to npm with an account that can publish to the
`@ryannel` scope. Set a new version in `package.json`, then run:

```bash
npm pack --dry-run
npm publish
```

The package is public on the npm registry. Check the release with `npx @ryannel/orchestrate --help`. The npm
package versions only the installer; Claude Code and Codex still fetch the orchestrate plugin from the GitHub
marketplace.

</details>

## How the repository is laid out

Each skill is a folder under `skills/`. A standalone skill sits at `skills/<skill-name>/`. A set of skills that
work together, which this repository calls a domain, sits at `skills/<domain>/<skill-name>/`, and orchestrate is
the one domain so far, in `skills/orchestration/`. Each plugin is an entry in
[`.claude-plugin/marketplace.json`](./.claude-plugin/marketplace.json), and that entry is what publishes it.
[`skills/README.md`](./skills/README.md) explains how to add a domain.

`workbench/` holds the research, plans and reviews behind the skills, and nothing in it is published. `tests/`
holds the tests for `agent_loop.py`, agent-relay and `install.py`, which run in CI. `freshness.json` records, for
each skill, how often its facts need checking against the vendors' current releases, and what was last found.

The image and video model skills that used to be published here, such as `flux-2` and `wan-2-2`, have been
removed, because they were too specialised for a general collection.

## Licence

MIT; see [LICENSE](./LICENSE). The one exception is [`skill-creator`](./skills/skill-creator/), which is adapted
from Anthropic's skill-creator and stays under Apache-2.0, as its own `LICENSE.txt` says.
