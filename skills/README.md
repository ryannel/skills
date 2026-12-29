# Skill catalogue

A standalone skill, useful on its own, sits directly under `skills/`:

```
skills/<skill-name>/SKILL.md
```

A set of skills that work together, called a domain here, gets a folder of its own:

```
skills/<domain>/<skill-name>/SKILL.md
```

The `skills` command line walks this tree up to three levels deep, so both layouts install the same way, by skill
name:

```bash
npx skills add ryannel/skills --skill <skill-name>
```

## Domains

| Domain | What belongs in it |
|---|---|
| [`orchestration/`](orchestration/) | Building software with AI agents: a lead, planners, builders and reviewers, and the script that runs them |
| [`ui/`](ui/) | Reviewing, designing and rebuilding interfaces across web, desktop, mobile, CLI, canvas, agentic and hardware displays (`ui-review` and `ui-design`) |

The standalone skills are [`prompting-agents/`](prompting-agents/), [`skill-creator/`](skill-creator/),
[`domain-language/`](domain-language/), [`agent-relay/`](agent-relay/) and
[`codebase-review/`](codebase-review/).

## Adding a domain

1. Create `skills/<domain>/` and put the skill folders inside it.
2. Add a plugin entry to [`../.claude-plugin/marketplace.json`](../.claude-plugin/marketplace.json) that names the
   domain's skills. The plugin's name is the heading people see when they browse this repository with
   `npx skills add ryannel/skills --list`, so name it for the domain.
3. Register each skill with `/skill-freshness register <name>`, so its facts get checked on a schedule.

Keep links between skills relative and inside one domain, as `../sibling/` or `../../sibling/reference.md`.
Installing a skill flattens the domain folder away, so a relative link between siblings still resolves once both are
installed. A link that reaches into another domain usually means the two skills belong in the same one.

Give a new domain its own authoring spec, as orchestration has in `.agents/skills/orchestration-skill/`. A spec is
shaped around one kind of skill, and borrowing another domain's would steer the writing wrong.
