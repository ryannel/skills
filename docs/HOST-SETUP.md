# Setting up Claude Code and Codex

Detailed host installation behavior, standalone migration, updates, and npm publishing notes moved from the root `README.md`.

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
