# System image, active comparison instruments and control ergonomics

Most working time in an application goes into composers, parameter controls, iterative comparators, filters and collections. Combine Don Norman's *System Image* and *Two Gulfs*, Edward Tufte's *Registered Comparison* (defeating Rensink's *Change Blindness*), Ben Shneiderman and Bret Victor's *Closed-Loop Direct Manipulation*, Luke Wroblewski's *Form Design*, and Jef Raskin's rules on locus of attention and undo.

## How to approach it

**Make the system image, variable scoping and artifact provenance transparent (Norman).** Whenever an interface combines structured variables, presets, reference inputs, freeform overrides and invariants into a compiled query, config, report or generation:

- **Scoped variable applicability, never flat blobs + side-boxes:** when parameters apply conditionally across modes, views, layers or targets, model and display their **`(variable × dimension)` inclusion/exclusion matrix** (`✓ Active` vs `⊘ Excluded for this view/mode`) rather than flattening fields into one text string and bolting extra side fields or regex hacks onto downstream views.
- **Unified provenance (*looking backward*):** on any selected output, show **one unified recipe** of the exact inputs, parameters, seed and user/system references that produced *that* item—never split references across contradictory cards or display static engineering blurbs with hardcoded status badges.
- **Separate view switching from feed-forward action staging (*looking forward*):** never mix `0ms` view tabs and immediate slow/billable async job triggers inside one uniform button grid, and never offer nonsensical state transitions. Stage mutations so the user can inspect and toggle the exact inputs/references before execution, and ensure **Tweak / Duplicate / Retry / Tier-Upgrade** carries over the *active item's* true setup (never reverting to a stale root snapshot or silently feeding lossy low-res outputs back in as degrading inputs).

**Persist unsaved drafts across reloads and navigation.** Save in-progress composer and inspector edits to `sessionStorage`/`localStorage` on input and never fire an automatic `location.reload()` while a text field has focus or un-flushed edits.

**Build active iteration and comparison instruments, not passive filing cabinets.** When users explore options, shortlist one or two candidates and iterate parameters or wording step by step (often across two parallel branches), a scrolling list of attempts with a crossed-out diff pill is not an instrument: human vision loses subtle differences across a scroll gap, and a tiny button that silently copies text into a distant input box leaves users unsure how iteration even starts. Close both Gulfs:

- **Execution (obvious entry and locus shift):** give iteration an unmistakable entry action and transition directly into a focused comparison and authoring loop anchored on the chosen item—never mutate an off-screen field silently.
- **Evaluation (step scrubbing, zero-saccade comparison and controlled variables):** provide a step scrubber (`Step 1 → Step 2 → …` with `← / →` and a pinnable baseline `vs. Previous` or `vs. Origin`), pair it with **registered comparison matched to the data type**—*visual/spatial* (aligned overlay, A/B blink/flash, curtain wipe, synced 1:1 zoom; see `canvas-spatial.md`), *quantitative* (shared-axis baseline overlay with inline `Δ` and `%`), or *symbolic/text/config* (inline word/hunk semantic diff beside rendered output)—and keep next-step authoring in the same loop with controlled variables (seed, camera, cohort, test slice) locked so each trial isolates what the edit changed.

**Peer gesture parity and coherent filtering.** Peer items of the same kind obey *same gesture, same result*: do not make single-click select one card and expand its neighbour, or put a button on a card that merely repeats clicking the card itself. Consolidate overlapping filters that narrow the same view in slightly different ways, and keep checkbox menus to one polarity (`Show …` rather than mixing `Show X` and `Hide Y`).

**Clear labels, honest input sizing and forgiving validation.** Keep visible labels outside inputs (never placeholder-only), size fields to show their full values without clipping (IDs, seeds, timestamps, version names), validate on blur or submit rather than punishing the first keystroke, and prefer non-destructive branching or undo over confirmation prompts for routine edits.

## When these pull apart

Zero-saccade registered comparison and explicit controlled-variable locks beat squeezing more static cards onto a scrolling feed. Making active versus bypassed inputs plain beats a deceptively "minimal" single-box composer.

## What you can settle, and what needs a person

You can verify step scrubbing, zero-shift A/B comparison, inline parameter/word diffs, controlled-variable locks, peer gesture parity, filter polarity and unclipped input widths on a live build. Long-session tuning rhythm and domain nuance benefit from human hands-on sessions.
