# Visual architecture, spatial proportion, typography and colour

Timid UI work leaves a crowded layout intact and merely swaps hex codes. Strong visual design shapes **spatial proportion, plane hierarchy, typography and perceptual colour** together—combining Don Norman's *Emotional Design*, Josef Müller-Brockmann's *Grid Systems*, Gestalt grouping, Robert Bringhurst and Matthew Butterick's typography, *Refactoring UI*, and OKLCH + WCAG/APCA colour tokens (`02-architecture-and-system.md`).

## How to approach it

**Set category exemplars and three concrete anti-goals before writing styles.** Name 2–3 best-in-class reference tools in the product's genre and commit to a clear aesthetic thesis plus at least three anti-goals tailored to the task:

- *Tonal planes over "admin-panel boxitis":* avoid four-sided bordered cards nested inside bordered cards (`max bordered-box nesting <= 1–2`); group related controls by Gestalt proximity, whitespace and subtle surface-tone steps (`--bg`, `--surface`, `--surface-2`) rather than `1px solid` boxes around everything.
- *Subject dominance over permanent form walls:* in studio, canvas, map, reader or analytics views, give the primary content or stage **`>= 70–85%` of the working viewport**, tucking secondary parameters into slim bars, popovers or collapsible rails.
- *Disciplined accent budget:* use quiet tonal elevation for active tabs and selection frames, reserving the high-contrast accent fill for **one primary action per workspace**.

**Lock one structural grid, aligned edges and a 5–6 step type scale.** Align header and body outer margins consistently across sibling views with real breathing room at viewport edges. Use a 5–6 step modular type scale (no sprawl of 18 arbitrary pixel sizes and no `< 11px` micro-labels), keep reading measure to `45–75ch`, and set `font-variant-numeric: tabular-nums` on every counter, metric, price, dimension, seed and timestamp.

**Engineer perceptual multi-theme tokens and replace superseded CSS cleanly.** Define neutral or purposefully tinted OKLCH/sRGB semantic tokens across every supported theme and verify zero contrast failures with `ui tokens --markdown` (`>= 4.5:1` WCAG AA for readable text, `>= 3:1` for large text and focus outlines, `>= 7:1` for primary CTAs). When redesigning an existing stylesheet, delete and replace superseded layout rules rather than appending override blocks at the bottom.

## When these pull apart

Giving the user's primary content room to breathe and keeping text legible across themes beat cramming every rare option onto the resting screen. Restraint—fewer borders, fewer competing pills, fewer font sizes—beats decorative chrome.

## What you can settle, and what needs a person

You can measure stage-to-chrome viewport share, bordered-box nesting depth and header-to-body alignment (`ui anatomy-js` / `ui probe --url`), audit token contrast and font-size sprawl (`ui tokens`), and inspect rendered light, dark and greyscale screenshots. Whether an aesthetic direction resonates with the target audience is the user's call—show the rendered screen early.
