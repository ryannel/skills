# Web and desktop interfaces

Browser applications and windowed desktop tools combine addressable URLs with simultaneous pointer-and-keyboard speed. Users routinely run them in **half-screen split windows and IDE side panes (`880–1024px` wide)** as well as `1280–1440px+` monitors, and judge them against contemporary category leaders (Linear, Figma, Vercel, Raycast, Cursor, Radix/Shadcn). Never ship 2015-tutorial MVP widgets where a complete modern convention exists.

## How to approach it

**One calm, split-pane-safe shell (`880–1440px+`).** Limit the top bar to three quiet zones (`<= 5–6` top-level items): breadcrumb/entity context on the left, primary workspace switcher in the centre, and a compact status/appearance cluster on the right. Never stack multiple rows of pill buttons above the workspace, and verify at both `960×800` split-pane and `1280×800+` desktop widths that zero buttons, tabs or `<select>` controls clip or truncate mid-word.

**URLs, Browser Back across in-page switches, draft persistence and crush-proof scroll containers.** Encode active workspace, entity, sub-view/tab, drawer selection and filter state in the URL (passing active context such as `?entity=<id>` to sibling pages), and test native Browser Back after *in-page* switches. Persist dirty editor/composer drafts across refresh and hot-reload (never calling `location.reload()` while an editor has focus). Inside every `display: flex; flex-direction: column; overflow-y: auto` sidebar or inspector, set `flex-shrink: 0` on cards and `<details>`/accordions and **test scrolling with every disclosure expanded** so flexbox never crushes expanded cards to a `35px` slit.

**Deliver the full contemporary desktop-web pattern and creature-comfort bundle:**

- **3-state Appearance Picker (`System` / `Light` / `Dark`):** never ship a binary `☀ / ☾` flip button, which omits OS sync and blurs current state versus target action. Default to `System` and listen to `matchMedia('(prefers-color-scheme: dark)')` changes live (or framework equivalents such as `next-themes` / CSS `light-dark()`).
- **Instant accessible tooltips (`~100–150ms`, hover + `:focus-visible`):** do not rely on native HTML `title="..."` attributes (~1s stall, unstyled single line, invisible to keyboard focus). Use instant `role="tooltip"` floating labels or popovers showing plain name, keyboard shortcut badge (`⌘B`, `Space`) and threshold/disabled-reason context.
- **Panel-seam collapse and user-resizable splitters/editors:** use a standard panel-seam sidebar icon (`◧` or seam chevron with `aria-expanded` and `[` / `Cmd/Ctrl+B`, never a `⚙` gear icon) for collapsible rails. Make split panes and multi-line prompt, query, code or notes `<textarea>` editors user-resizable (native vertical resize, auto-grow or a `>= 12px` drag-splitter handle—never locked at a fixed height under `resize: none`).
- **Range selection, command speed and non-blocking feedback:** support `Click` + `Shift+Click` contiguous range selection (`Cmd/Ctrl+Click` toggle, `Cmd/Ctrl+A`, `Esc`) on selectable lists and grids; morph copy actions inline (`Copy` → `✓ Copied`); submit composers on `Cmd/Ctrl+Enter`; add `Cmd/Ctrl+K` quick-jump in multi-entity tools; and replace raw blocking `window.confirm()`, `alert()` and `prompt()` popups with instant action + `Undo` toasts (`Cmd/Ctrl+Z`) or styled in-app confirmation dialogs for high-blast-radius actions.

## When these pull apart

Complete, unambiguous modern patterns (`System / Light / Dark`, instant tooltips, Undo toasts, panel-seam toggles, `Shift+Click` range select) beat saving twenty lines of code with raw `title` attributes, binary theme toggles or `window.confirm()`. Split-pane legibility and orientation beat cramming secondary utilities into the top bar.

## What you can settle, and what needs a person

You can deterministically audit `960×800` split-pane and `1280×800` desktop geometry, scroll traps, 3-state OS theme sync, absence of `window.confirm`/`alert`, tooltip coverage, `Shift+Click` range selection, resizable editors, parameterized links and Browser Back restoration. Long-session window ergonomics benefit from a person working in their real desktop layout.
