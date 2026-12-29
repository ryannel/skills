---
name: ui-review
description: Audits and critiques user interfaces across web, desktop, mobile, CLI/TUI, canvas/spatial, agentic and hardware displays—producing a ranked problem list, a 3-track adoption plan (surgical fixes, standalone modules, or full rebuild) and an exhaustive surface inventory without editing product files, with live progress checkpoints and pause/resume support. Use when asked to review, audit, critique or evaluate an interface, UX, flow or CLI, check what changed since the last UI review, or triage UI issues. Not for editing UI code directly (ui-design).
---

# UI review

Judge an interface as a sharp product designer and UX architect would, and **provide an actionable review—nothing more**. Change zero product or `docs/` files during the review; keep all working files under `.ui-review/`. Your job is to inspect the live product, surface the real problems, organize them so the user can adopt **part of the review or all of it**, and—when a full rebuild is warranted—describe that rebuild clearly enough that the user can decide whether to commission example pages and a site-wide build via [ui-design](../ui-design/SKILL.md).

Run the CLI from inside the target repository (`ui` means `python3 <this-skill>/scripts/ui.py`, Python 3.11+):

```sh
ui preview --paths <app-paths> --markdown
```

Never wrap a review inside one silent long-running subagent. Drive the checkpoints below from the main conversation, sharing a short progress update with the user at every checkpoint and persisting state via `ui workers` and `ui progress` so the run can pause (`ui workers --limit 0`) and resume at any point without losing completed work.

## Answer history, diff, resume or triage questions directly

For prior runs, interrupted runs or open queues, read `.ui-review/` directly without dispatching new workers:

```sh
ui history --markdown
ui progress --id <run> --markdown
ui diff --markdown
ui wp --id <run> list --markdown
ui issues --id <run> list --state open --markdown
```

## Checkpoint 1 — Price scope and run the deterministic X-ray

Run `ui preview --scope <all|outstanding|changed> --paths <app-paths> --markdown` (confirming depth on large multi-worker runs), then run the zero-LLM measurements first and share a brief snapshot of the surface inventory and hard leads with the user:

```sh
ui sitemap --paths <app-paths> --markdown
ui tokens --paths <app-paths> --markdown          # CSS/SCSS interfaces
ui probe --paths <app-paths> --markdown           # add --url <http://...> or --cli "<cmd>"
ui anatomy-js                                     # browser JS snippet for live DOM geometry/signs
```

## Checkpoint 2 — Four-pillar walkthrough with live, resumable progress

Load the matching medium guide(s) ([web-desktop](../ui-design/references/mediums/web-desktop.md), [mobile-touch](../ui-design/references/mediums/mobile-touch.md), [cli-tui](../ui-design/references/mediums/cli-tui.md), [canvas-spatial](../ui-design/references/mediums/canvas-spatial.md), [agentic-conversational](../ui-design/references/mediums/agentic-conversational.md), [ten-foot-hardware](../ui-design/references/mediums/ten-foot-hardware.md)) and relevant craft guides ([ia-and-flows](../ui-design/references/crafts/ia-and-flows.md), [forms-and-controls](../ui-design/references/crafts/forms-and-controls.md), [systems-and-a11y](../ui-design/references/crafts/systems-and-a11y.md), [copy-motion-feedback](../ui-design/references/crafts/copy-motion-feedback.md), [visual-and-typography](../ui-design/references/crafts/visual-and-typography.md), [data-viz](../ui-design/references/crafts/data-viz.md)). For multi-flow `quick` or `full` runs, follow [in-depth](references/in-depth.md) (`ui plan` -> `ui workers --start/--finish` -> `ui progress --markdown`), updating the user as batches complete. Evaluate across four pillars:

1. **Reality and system image:** walk the live app, sibling links, real data cardinalities (`N=0`, `N=1..2`, `N=150+`) and backend logic first. Capture actors, 4–6 genre-leader comparators, and whether combined inputs/overrides expose a transparent system image.
2. **Topology, orientation and calm shell:** exercise the user-question graph forward and backward across real working widths. Check entity-home landing, context-preserving links, cross-surface count parity, 1-click drill-in on counts/truncations with clean zoom-out, single signifier per destination per screen, non-jumping selection highlight, and Back restoration.
3. **Cold walkthrough (`CW1..CW4`), active instruments and shared modules:** reject passive record lists and unaligned splits wherever human perception needs clear entry, step scrubbing, zero-saccade registered comparison and locked controlled variables; flag per-screen clones of recurring activities (`fragmented-functional-clones`) for consolidation into one shared module.
4. **Self-decoding signs, contemporary patterns and states:** audit every icon, badge, metric, warning and disabled control against the four-part sign contract (*Name · Scale/Threshold · Cause · Action*, zero leaked backend tokens), and check all five states (`empty`, `loading`, `ideal`, `overflow`, `error`).

Rank **task completion, active instruments and truthful orientation** first, **accessibility and self-decoding clarity** second, **shared module and convention consistency** third, and **decorative restraint** fourth.

## Checkpoint 3 — Deliver an approachable review & rebuild proposal, then stop

Run `ui collect --id <run>`, `ui report --id <run>`, and `ui record --id <run>` (which write both `.ui-review/runs/<run>.md` and a visual `.ui-review/runs/<run>.html` review deck). Tag findings and Work Packages (`ui wp`) across three adoptable tracks (`surgical` fixes in the current layout, standalone shared `module`s, or a full `rebuild`).

**Write the review for a product owner or creative director, never as a raw ticket dump:**

- **Use ordinary product words, not internal IDs or DOM coordinates.** Keep `UI-*`, `WP-*`, `P1`, `#viewId`, `map:...` slugs and pixel offsets out of the narrative and chat summary; put machine IDs only in the report's builder appendix and `issues.sqlite`.
- **Tell a clear story in four short parts:** *(1) The Bottom Line* (what works and should stay, the main reason the UI frustrates users today, and whether you recommend polish or a rebuild); *(2) Where the Experience Breaks Today* (3–5 user-workflow themes with screenshots and *Today → Proposed* contrasts, not a flat list of 15 bugs); *(3) What the New Interface Looks & Feels Like* (Before → After flow diagram, visual direction, and how the key working tools feel in use); and *(4) How Much to Take* (a plain 3-option table: *Quick Polish*, *New Working Tools*, or *Full Rebuild starting with 1–2 live example pages on a throwaway branch*).
- **Keep the chat message concise.** When the host supports rich artifacts or local HTML previews, present the full visual review in an artifact or `.ui-review/runs/<run>.html`, highlight only the main verdict and open decision in chat, and **stop for the user's call** before [ui-design](../ui-design/SKILL.md) touches code.
