# Shared functional modules, design tokens, accessibility and trust

Coherence and depth come from shared functional building blocks—not just shared colour variables, and never three half-baked widgets hacked separately onto three screens. Combine Alla Kholmatova's *Design Systems* (*Shared Functional Patterns*), Jef Raskin's *Habituation*, three-tier design tokens, W3C *WCAG 2.2* with *WAI-ARIA Authoring Practices* (APG), and Harry Brignull's *Deceptive Patterns* audit.

## How to approach it

**Extract recurring activities into one rich shared module (`P1`, `P2`, … — Kholmatova).** Before building screens, scan `01-intent-and-tasks.md` for user activities that recur in two or more places across the product—such as comparing versions or media, zooming and panning a 1:1 inspection viewport, scrubbing a step history, diffing structured configs, or filtering and batch-acting on a collection:

- **Eliminate fragmented per-screen clones:** shipping a basic compare modal on screen A, an unaligned two-column split on screen B, and bespoke zoom state on screen C multiplies bugs and breaks muscle memory.
- **Invest once in domain-grade depth:** because a shared module `P*` is built once and mounted everywhere that activity happens, push well past naive MVP defaults—equipping a shared visual comparator with landmark registration, blink/wipe/contour/diff modes and synced zoom, a shared metric comparator with baseline overlays and synced crosshairs, or a shared diff module with word-level highlights and keyboard hunk stepping, with identical chrome and shortcuts at every mount point.

**Three-tier tokens.** Route colour, spacing, typography, radii, elevation and z-index layers through three tiers—*primitive* (`oklch(...)`, raw scale) → *semantic* (`--bg`, `--surface`, `--text`, `--muted`, `--focus-ring`) → *component*—so themes and density modes switch cleanly without per-page overrides.

**Native semantics first, ARIA second.** Use native `<button>`, `<a href>`, `<input>`, `<select>`, `<dialog>` or platform controls first; layer WAI-ARIA patterns (roving `tabindex` on toolbars and tabs, `aria-expanded`, `aria-live` status announcements, modal focus trapping and focus return on close) only where native elements stop short.

**WCAG 2.2 operability and layout resilience.** Keep visible `:focus-visible` indicators (`>= 2px`, `>= 3:1` contrast, SC 2.4.7 / 2.4.13), prevent sticky bars from covering focused elements (SC 2.4.11), meet `>= 24×24px` pointer target size and spacing (`>= 44×44pt` on touch, SC 2.5.8), never encode status by colour alone, and honour `prefers-reduced-motion: reduce`.

**Honest defaults and symmetric blast-radius friction.** Make cancelling, stopping billable compute, opting out or exporting user data as straightforward as starting, and disclose real side effects and costs upfront.

## When these pull apart

One rich, consistent functional module mounted across every workspace beats per-screen custom widgets that drift in controls and shortcuts. Keyboard operability, accessibility and user trust outrank visual novelty without exception.

## What you can settle, and what needs a person

You can detect cloned zoom/compare subsystems (`ui probe`), check cross-surface module reuse (`ui dossier check`), audit token contrast (`ui tokens`), and test keyboard tab order, `:focus-visible` outlines and target sizes live. Screen-reader announcement flow across complex custom widgets benefits from assistive-technology testing.
