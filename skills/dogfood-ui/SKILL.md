---
name: dogfood-ui
description: Uses a web app in a real browser as a curious human would, maps its surfaces and user-question navigation graph, fixes dead ends, inconsistent interactions, data mismatches, pattern gaps and visual flaws, and verifies every fix from screenshots. Use when asked to dogfood a UI, run a UX pass, walk through an app's flows, audit navigation and polish, or find why a frontend feels confusing or incomplete. Not for backend-only tests, isolated unit tests, or designing a brand-new product from scratch.
---

# Dogfood UI

Use the running web application the way a fresh, curious user would, find everything that feels confusing, incomplete, clunky or broken, fix the underlying causes, and verify the result with your own eyes in a real browser.

Code reviews and DOM checks miss most of what makes a UI feel broken. An app can pass every test and still leave a user staring at a dead-end badge, hunting through three tabs for an item they already clicked, losing their place on Browser Back, or reading white text on a white card in Light Mode. The only way to catch those is to actually use the app and look at the rendered pixels.

## Think in a navigation graph, not a page tree

Web apps aren't trees where users only drill down from a home page. They are graphs of connected surfaces — full pages, sidebars, drawers, modals, popovers and command palettes — linked by the questions a human naturally asks when looking at what is on screen.

On every surface, look at each piece of information shown (every count, chip, row, badge, dependency, diagram node, edge or status) and actually try interacting with it — don't just visit URLs and take static screenshots. Ask what a user will want to know next:

- **Is this the whole truth, and does the UI explain surprising numbers?** Do counts, lists and labels match across cards, drawers and full views, or is one surface showing a stale stub, duplicates or leaked data? If a diagram shows a surprising count (like "2 calls" into a 73-endpoint API), check whether a user can click it to see *what* those items are and *why* the number is what it is.
- **Can I inspect this in one click — including truncated items and diagram edges?** If the UI names something or truncates it (an endpoint, table, `+4 more columns…`, an arrow with a count pill, a dependency, an error or a step), a user should be able to click it to peek the full details in place or jump straight to its definition, not hunt for it manually.
- **Can I zoom out to the bigger picture?** When inspecting a detail inside a narrow view (such as a table in a diff, or a step in a flow), can I reach the full database, service or system view cleanly?
- **Do I know what state I'm looking at, and does Back always return to the previous thing I looked at?** Context that changes meaning (such as proposed changes vs. current production, or a filtered subset) must be unmistakable. Test both the UI's Back button and native Browser Back after *every* transition — including in-page view switches (tabs, diagram vs. table views, foreign-key jumps, drawer selections). If Back skips over what you were just looking at, treat it as a navigation bug.

## Check how interactions feel, not just where links go

A surface can answer every question and still feel awkward to use when its controls behave inconsistently. Test the same gestures across different kinds of items on the page and notice when the app surprises you:

- **Same gesture, same result.** Compare single-click, double-click, hover, and action buttons across peer elements — for example, clicking a group card versus a service card on a canvas. Flag cases where clicking one card selects it while clicking its neighbor expands it, where a card carries a button that duplicates clicking the card itself, or where a tooltip describes behavior the control does not perform.
- **Keep what the user clicked in sight and in the same visual state.** When hovering highlights relationships, selecting should highlight them just as clearly. When opening a drawer, expanding a container, or toggling a filter changes the layout, the item the user clicked should stay visible and the viewport should not jump or reset zoom unless the user asked to refit. When a canvas has two independent states — such as an active playback step and a node clicked to inspect in a sidebar — give each its own distinct visual highlight so the inspected item never looks dimmed or unmarked.
- **Trim overlapping controls and hidden dead ends.** Watch for two or three controls that narrow the same view in slightly different ways, checkboxes in the same menu that flip polarity between "show X" and "hide Y", and actions that vanish when the user zooms out or narrows the window.

## Look for craft and proven patterns

While walking the app, judge each surface as a product designer as well as an engineer:

- **Borrow proven patterns over ad-hoc layouts.** When a view has an established modern convention (API references, schema and ER visualizers, triage queues, command palettes, diff views), follow the clarity and ergonomics of leading tools in that space rather than inventing a bespoke layout.
- **Read diagrams semantically, not just aesthetically.** Trace flows and sequence diagrams step by step as an engineer would: every acting component should have an incoming trigger (no orphan steps after a queue or async boundary), and standard notations (such as Mermaid/UML sequence diagrams) should follow their domain conventions — showing both requests and responses with properly scoped activation boxes, not just one-way arrows.
- **Inspect the actual rendered pixels in every theme.** Check Light, Dark and System modes (if supported), plus hover, zoom/pan and narrow widths where relevant. Watch for clipped text, low-contrast or invisible text, outer-page scroll jumps, overlapping labels and awkward wrapping.
- **Check shell parity, alignment and real scrolling across sibling views.** Screenshots alone often miss zero outer padding or misaligned columns because well-padded inner cards look intentional at a glance, and `fullPage` captures hide trapped scroll containers. Across sibling tabs, sub-views and modes, verify both visually and with `getBoundingClientRect()` (when scripting the browser) that the content container aligns with the header container, keeps breathing room below sticky headers and at viewport edges, and actually scrolls to the bottom when tall instead of clipping under `overflow: hidden`.
- **Fix causes in shared building blocks.** Prefer a single source of truth for data lookup and a shared layout shell or scroll container over one-off wrappers on individual tabs or pages.

## Keep a living UX map

Record the app's ideal navigation graph in `docs/ux-map.md` (or update the UX map the project already has). Keep it concise and human-readable so future dogfood passes can diff against it and catch regressions.

```markdown
### System Map — Inspector Drawer
- **Shows:** summary, API groups, tables, dependencies, gaps
- **Questions → Destinations:**
  - "What routes exist?" → `Contracts` tab (all groups, searchable, inline schema peek)
  - "Show full spec for this route" → 1-click deep-link to `/entity/:id?tab=api&endpoint=:key`
  - "Take me back" → Browser Back restores map with entity selected
- **Verified:** Light & Dark, 2026-11-28
```

Focus the map on surfaces, the questions they raise, the expected transitions and return paths, and any open gaps you could not resolve yet.

## What finished means

A dogfood pass is done when:

1. Every surface and edge in the navigation graph has been exercised forward and backward in a real browser against a live build of the app.
2. You have visually inspected screenshots of each changed or audited surface in every supported theme, and verified outer padding, header-to-body alignment and real vertical scrolling across sibling tabs or views — never claim a UI looks right from DOM text or code alone.
3. The app builds cleanly, existing tests pass, and the browser walk produces zero console or runtime errors.
4. `docs/ux-map.md` reflects the verified navigation graph and lists any remaining gaps that need a product decision.

When you report back, lead with what was broken and fixed, summarize the verified flows and any open questions, and keep what you confirmed in the browser separate from anything left untested.
