# Multi-worker flow reviews, pause/resume and live progress (`quick` and `full`)

Use this guide when running `quick` (flow-subgraph workers) or `full` (flow-subgraph workers + craft specialists + challenge pass) via `scripts/ui.py plan`.

## 1. Run `probe`, plan and lead `lead-overview` first

Run `ui probe` first, create the plan, set your concurrency limit and share an initial progress note with the user:

```sh
ui plan --depth <quick|full> --scope <scope> --paths <app-paths> --probe-dir <out>
ui workers --id <run> --limit 3
ui progress --id <run> --phase xray --note "Probe complete; auditing shared shell" --markdown
```

Complete `lead-overview` first (`ui workers --id <run> --start lead-overview` -> write `findings/lead-overview.json` -> `ui workers --id <run> --finish lead-overview`) so shell-wide findings are recorded once rather than repeated by every flow worker.

## 2. Dispatch bounded flow-subgraph workers with pause/resume slots

`ui plan` groups surfaces into connected user-question subgraphs of at most 5 surfaces plus overlays (`briefs/flow-*.md`). Coordinate dispatches through SQLite so runs can pause and resume cleanly:

```sh
ui workers --id <run> --start flow-orders
# Dispatch fresh read-only subagent with briefs/flow-orders.md -> findings/flow-orders.json
ui workers --id <run> --finish flow-orders
ui progress --id <run> --phase auditing --markdown
```

- **Live user feedback:** Post a brief chat update after `lead-overview` and after each worker wave using `ui progress --id <run> --markdown` (completed flows, provisional findings by track/severity, and what remains).
- **Pause and resume:** Setting `ui workers --id <run> --limit 0` pauses new dispatches while preserving completed `findings/*.json` files. To resume an interrupted run, inspect `ui progress --id <run> --markdown` (`next_to_resume`) and dispatch only the remaining assignments.

## 3. Craft specialists and the challenge pass (`full` depth)

At `full` depth, `ui plan` also writes `briefs/craft-*.md`. After collecting findings (`ui collect --id <run>`):

- **Skip redundant verifiers for hard measurements** already backed by `probe` / `tokens` and screenshots.
- **Challenge your top 3–5 design and rebuild claims:** pass them neutrally to one fresh read-only agent on the live build to test whether users of that genre/posture actually suffer from them; drop or downgrade taste-only claims.

## 4. Reconcile into 3 tracks and stop for the user's decision

Merge duplicate findings (`ui issues claim` + `ui issues duplicate --of <primary>`), organize adoptable Work Packages across `surgical`, `module` and `rebuild` (`ui wp add` / `ui wp list --markdown`), then run `ui report --id <run>` and `ui record --id <run>`. Bring the findings and rebuild proposal back to the user and stop before any product or branch edits begin.
