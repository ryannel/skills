---
name: ui-design
description: Designs, prototypes on a throwaway branch and builds user interfaces across web, desktop, mobile, CLI/TUI, canvas/spatial, agentic and hardware displays—executing approved ui-review tracks, representative example pages, and exhaustive CLI-checked full-site rebuilds one resumable work package at a time. Use when building a new UI, building example pages on a branch to prove a redesign, executing a full UI rebuild without missing surfaces, or closing approved ui-review work packages. Not for an audit-only review (ui-review).
---

# UI design

Build and re-architect interfaces through **visible, resumable, user-steerable gates**—never disappearing into a multi-hour black-box rewrite, and never working from memory when rebuilding a multi-view product.

Use the deterministic CLI (`ui` means `python3 <this-skill>/../ui-review/scripts/ui.py`, Python 3.11+) and keep the main checkout safe by working on an isolated branch or throwaway worktree (`ui spike init`). Any gate below may be skipped when the user explicitly asks to jump ahead (for example, *"skip example pages and rebuild the whole site"* or *"just apply Track A surgical fixes"*); otherwise pause at each user decision point and post concise progress updates after every Work Package (`WP`).

## Load only the references this interface needs

Open the matching medium guide(s) first so platform physics and contemporary conventions shape the build: [web-desktop](references/mediums/web-desktop.md), [mobile-touch](references/mediums/mobile-touch.md), [cli-tui](references/mediums/cli-tui.md), [canvas-spatial](references/mediums/canvas-spatial.md), [agentic-conversational](references/mediums/agentic-conversational.md), [ten-foot-hardware](references/mediums/ten-foot-hardware.md).

Open the applicable craft guides: [ia-and-flows](references/crafts/ia-and-flows.md), [forms-and-controls](references/crafts/forms-and-controls.md), [systems-and-a11y](references/crafts/systems-and-a11y.md), [copy-motion-feedback](references/crafts/copy-motion-feedback.md), [visual-and-typography](references/crafts/visual-and-typography.md), [data-viz](references/crafts/data-viz.md).

## Gate 0 — Review first when auditing an existing UI

If the user asks to overhaul an existing interface and no [ui-review](../ui-review/SKILL.md) run exists yet, run [ui-review](../ui-review/SKILL.md) first to bring back the ranked findings, the 3-track menu (`surgical`, `module`, `rebuild`) and the proposed rebuild description—unless the user explicitly told you to skip the review wait and start building immediately.

For a localized fix or `surgical` (`Track A`) queue only, claim and close the selected issues (`ui issues claim --track surgical --owner builder` -> fix root cause -> live check -> `ui issues fix`) until `ui issues check --track surgical` exits `0`.

## Gate 1 — Architecture dossier & exhaustive surface checklist (`ui rebuild init`)

Before rewriting a site or building a multi-surface UI, create the isolated branch/worktree, record the design on disk (`docs/ui/01-intent-and-tasks.md` and `docs/ui/02-architecture-and-system.md`), and seed the deterministic surface & DOM-view checklist from `discover` + `sitemap` so **zero existing routes, views, rails, drawers or modals can be forgotten**:

```sh
ui spike --id <run> init --sections <example-s1,example-s2>
# Inside the spike/feature worktree (or target repo):
ui dossier init --paths <app-paths>
ui dossier check --up-to 2 --markdown
ui rebuild --id <run> init --paths <app-paths> --example-items <example-s1,example-s2>
ui rebuild --id <run> list --markdown
```

Map every discovered item in `ui rebuild list` either to a rebuilt destination surface, an explicit consolidation (`--disposition consolidated --into <surface>` preserving all original controls/workflows), or a user-approved retirement. **Replace superseded mechanics rather than bolting shiny chrome on top of broken ones:**
- Unify competing ways to perform the same edit/tweak task into **one canonical workflow**, retiring redundant legacy forms/accordions instead of leaving 2–3 competing entry points on screen.
- When parameters apply conditionally across views, modes, layers or environments, model their **`(variable × dimension)` inclusion/exclusion matrix** explicitly in both backend and UI—never wrap pretty chips around a flattened string patched with side-boxes.
- Separate **passive view switchers** (`0ms` view tabs) from **state-mutating / compute-triggering actions**, giving every mutation clear **feed-forward staging** (previewing exact active inputs, references and variables before execution), **unified provenance** (*what exact inputs made this item*, with zero static hardcoded status pills), **faithful round-trip state carryover** on Tweak / Duplicate / Upgrade (without stale snapshots or silent lossy self-reference degradation), and **draft persistence** across reload/hot-reload.
- Before replacing an existing viewport or widget with a new Shared Module (`P*`), audit its existing input handlers (such as Mac trackpad two-finger pan vs. pinch zoom, keyboard shortcuts and selection locks) so zero platform gestures regress, extract modular files cleanly, and delete superseded CSS rules.

## Gate 2 — Living example pages on a throwaway branch (`--phase example`)

Unless the user asked to skip straight to the full site, prove the new design system, calm shell, and signature working instrument on **1–2 representative example surfaces** wired to real data/backend on the throwaway branch (`ui spike`):

1. Claim and build the `example` items (`ui rebuild claim --phase example --owner builder`), audit tokens (`ui tokens --markdown` -> `0` contrast failures) and live geometry (`ui anatomy-js` across narrow and wide working widths and themes).
2. Mark each example surface verified (`ui rebuild verify --item <id> --owner builder --disposition rebuilt --states empty,loading,ideal,overflow,error --viewports 960x800,1280x800 --themes system,light,dark --commit <sha> --note "<evidence>"`) until `ui rebuild check --phase example` exits `0`.
3. Commit on the spike branch, show the user the living example (live URL + screenshots + `ui spike status --markdown`), and **wait for their go-ahead or steering** before scaling across the rest of the site (if rejected, `ui spike drop` discards it cleanly).

## Gate 3 — Full-site checklist execution (pausable, 1 commit per Work Package)

Once the user approves the example slice (or asks for the full site upfront), continue on the branch and work down every remaining surface and view in `ui rebuild list --state pending --markdown` one bounded Work Package (`WP`) at a time:

1. Claim the next package/surfaces (`ui wp claim --wp WP-2 --owner builder` and `ui rebuild claim --wp WP-2 --owner builder`).
2. Build or consolidate each item, preserving every baseline workflow and platform gesture from `01-intent-and-tasks.md` and `sitemap.md`, and verify live across all five states (`empty,loading,ideal,overflow,error`), working widths and themes—**expanding every accordion/disclosure inside scroll columns** (`flex-shrink: 0`), exercising **trackpad two-finger pan vs. pinch zoom**, testing **reload draft survival**, and verifying **end-to-end state carryover** on Tweak / Retry / Upgrade actions.
3. Record each surface (`ui rebuild verify ...`), close linked `UI-*` issues (`ui issues fix ...`), make **one clean Git commit for that `WP`**, mark `ui wp done --wp WP-2 --owner builder --commit <sha> --note "..."`, and share `ui rebuild progress --markdown` with the user in chat after each `WP` so the build stays transparent, pausable and resumable.

## Gate 4 — Zero-missed-surface check & independent critic (`docs/ui/03-verification.md`)

A rebuild is finished only when:
1. `ui rebuild --id <run> check --markdown` exits `0` (**100%** of discovered routes, pages, DOM views, rails, drawers and modals verified, with every `consolidated` view mapped into a verified `rebuilt` workspace).
2. `ui tokens`, `ui probe`, and the project's test suite pass with zero console/runtime errors across themes and working widths.
3. A fresh read-only [ui-review](../ui-review/SKILL.md) critic walks the finished branch cold (`CW1..CW4`), every valid finding it raises is resolved, and `docs/ui/03-verification.md` passes `ui dossier check`.
