---
name: ui-skill
description: Sets the rules for writing and extending the unpublished UI/UX skills in workbench/ui (ui-design and ui-review) and their deterministic CLI. Use when adding, changing or reviewing a skill, reference page or script in workbench/ui.
metadata:
  internal: true
---

# Writing a UI skill

The `workbench/ui/` folder holds two sibling skills for interfaces in any medium: `ui-review` runs audit-only critiques that return ranked findings and a cherry-pickable 3-track action plan (`surgical`, `module`, `rebuild`), and `ui-design` executes approved tracks—proving redesigns on living example pages in an isolated throwaway branch (`ui spike`) before driving an exhaustive, zero-missed-surface site rebuild (`ui rebuild`) one Work Package at a time. Write and check both with `skill-creator`, and write their prose as `prompting-agents` describes.

## Four UX pillars and four user-steerable gates

Both skills evaluate and design across the same four pillars in order:

1. **Reality, scoped variables and system image first:** walk the live product, sibling surfaces, real data cardinalities and underlying rules or compilers before sketching or critiquing; model conditional `(variable × mode/view/layer)` scoping explicitly instead of flattening blobs, and expose one unified, truthful input/reference provenance recipe on derived artifacts.
2. **Cohesive topology, one workflow per intent and calm shell:** map navigation as a graph of human questions with predictable entity-home landing, context-preserving links, one signifier per destination per screen, one canonical workflow per user task (replacing superseded controls instead of bolting competing mechanisms beside them) and an uncrowded proportional shell.
3. **Active working instruments, feed-forward mutations and shared modules:** close both Gulfs (`CW1..CW4`) with clear entry, step scrubbing, zero-saccade registered comparison and controlled variables; strictly separate passive view switchers from staged async/paid mutations (with feed-forward input previews and faithful round-trip state carryover on Tweak/Duplicate/Upgrade); and unify recurring activities into one shared module (`P*`) without regressing existing platform gestures.
4. **Self-decoding signs, dynamic layout/input resilience and category-leader craft:** satisfy the four-part sign contract (*Name · Scale/Threshold · Cause · Action*, zero static hardcoded status lies), verify expanded-accordion scrollability (`flex-shrink: 0`), two-finger trackpad pan vs. pinch zoom, reload draft persistence, and all five states (`empty`, `loading`, `ideal`, `overflow`, `error`).

Never run an opaque multi-hour subagent that both diagnoses problems and rewrites an entire app in silence. Keep the workflow transparent, pausable, resumable and skippable across four gates:

- **Gate 1 (`ui-review`):** deterministic X-ray + four-pillar walkthrough (`ui workers` + `ui progress` for live chat feedback and pause/resume) -> bring back ranked findings, 3-track Work Packages (`ui wp`) and a clear rebuild description -> **stop for user decision**.
- **Gate 2 (`ui-design` via `ui spike` + `ui rebuild --phase example`):** build the design system, shell and 1–2 living example pages against real data in an isolated throwaway Git worktree without touching `main` -> **show the user and wait for sign-off** (skippable on request).
- **Gate 3 (`ui-design` via `ui rebuild` + `ui wp`):** work down every discovered route, page, DOM view, rail, drawer and modal seeded by `ui rebuild init` one `WP` commit at a time (`rebuilt`, `consolidated --into`, or user-approved `retired`), sharing `ui rebuild progress --markdown` after each `WP`.
- **Gate 4 (`ui rebuild check` + independent `ui-review` critic + `ui dossier check`):** deterministic `100%` surface accounting, zero contrast/probe/test failures, and cold critic sign-off.

## One home per fact and zero benchmark overfitting

- `ui-design/SKILL.md` and `ui-review/SKILL.md` stay medium-agnostic (~60–80 lines).
- `ui-design/references/crafts/` holds cross-medium design methods (~25–30 lines each); `ui-design/references/mediums/` holds platform physics, viewports and widget conventions.
- `ui-review` links to shared references via `../ui-design/references/...` (flatten-safe on install). Never link from one reference file to another, and never hardcode strings or identifiers from one test app into prompts or `ui_lib/*.py`.

```sh
python3 skills/skill-creator/scripts/check_skill.py workbench/ui/ui-design workbench/ui/ui-review .agents/skills/ui-skill
python3 -m unittest discover -s tests/ui -v
```
