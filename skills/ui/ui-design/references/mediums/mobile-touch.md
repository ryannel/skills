# Mobile and touch interfaces

Phones and tablets trade hover, wide viewports and precision pointers for direct touch, one-handed posture, interrupted attention and shifting virtual keyboards. Apply Apple's Human Interface Guidelines, Material Design touch ergonomics and Steven Hoober's thumb-zone research rather than shrinking a desktop layout.

## How to approach it

**Thumb reach and target slop.** Place primary, repeated navigation and calls to action in the lower and middle reach zones; keep destructive or rare actions out of accidental-tap corners. Give every interactive control an active hit region of at least 44×44 pt (iOS) / 48×48 dp (Android), expanding small icons with transparent padding so touch targets neither require pinch-zoom nor collide with neighbours.

**No hover, no hidden essentials.** Without a hover state, tooltips and hover-revealed row actions vanish. Surface primary status directly on the row or card, use explicit disclosure chevrons or detail sheets for secondary actions, and treat swipe actions or long-press menus only as accelerators for actions also reachable by tap.

**Sheets, stacks and system back.** Keep navigation hierarchy shallow and spatial: push onto a stack for peer-to-detail drill-down, present bottom sheets or modals for self-contained subtasks, and preserve edge-swipe / Android predictive Back everywhere. Opening a sheet or toggling a filter should keep the user's scroll offset intact on return.

**Virtual keyboard, safe areas and input modes.** Respect hardware safe areas (`env(safe-area-inset-*)`) and dynamic viewport height (`100dvh`, not `100vh`) so bottom bars neither sit under the home indicator nor vanish behind browser chrome. When an input focuses, keep its label, the field and its submit or next action visible above the software keyboard, and match `inputmode`, `autocomplete` and `enterkeyhint` to the data so users aren't typing numbers or emails on the wrong keyboard.

**Spotty networks and haptics.** Assume high latency and drops: render cached data immediately, queue optimistic mutations clearly, and pair state changes with restrained native haptics where the platform supports them.

## When these pull apart

Thumb comfort and accidental-tap safety beat visual symmetry. Single-column clarity beats side-by-side comparison on narrow screens; when users genuinely compare items across columns, pin the identifying column and make horizontal scroll unmistakable with a partially visible next column.

## What you can settle, and what needs a person

You can verify 390×844 and 320px viewport geometry, 44px hit boxes, safe-area padding, `inputmode` attributes and scroll preservation in an emulator or mobile browser viewport. Real one-handed thumb comfort, glare legibility outdoors, software-keyboard occlusion on physical OS builds and haptic feel require a person holding a device.
