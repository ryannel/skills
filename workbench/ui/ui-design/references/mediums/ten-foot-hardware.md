# Ten-foot, automotive and hardware interfaces

Televisions, kiosks, in-car displays, wearables and industrial panels operate under physical constraints desktop monitors never meet: fixed viewing distances, D-pad or rotary hardware controls, harsh ambient glare or pitch darkness, and divided visual attention.

## How to approach it

**Angular legibility and distance contrast.** Size typography for visual angle at viewing distance rather than desktop pixel habits (10-foot TV UIs typically require >= 24–28 px body text at 1080p equivalent, generous tracking and high-contrast dark or glare-resistant palettes). Avoid hairline 1 px borders and subtle low-contrast grey captions that vanish across a room or in sunlight.

**Predictable 2D spatial focus.** On D-pad, remote, joystick or rotary-knob interfaces, focus is the user's cursor. Keep focus movement strictly geometric (pressing Right moves to the nearest neighbour to the right, never wrapping unpredictably), make the focused state unmistakable with scale, high-contrast perimeter and elevation (WCAG 2.2 SC 2.4.13), remember the last focused child when returning to a rail or container, and keep focused cards scrolled comfortably clear of screen overscan and safe margins.

**Glance budgets and physical ergonomics.** Where the user's primary task is in the physical world—driving, operating equipment, cooking, walking—apply automotive distraction bounds (single glances under 2 seconds, total task under 10–12 seconds, zero free-text typing while in motion). Use large, edge-anchored touch targets or physical detent mappings so actions succeed through muscle memory without sustained visual fixation.

## When these pull apart

Safety, glance speed and unmistakable focus position beat information density and visual subtlety every time. Fewer choices per screen with rock-solid spatial memory beat deep nested menus.

## What you can settle, and what needs a person

You can verify pixel font heights against target resolution, contrast ratios, safe-margin insets and deterministic arrow-key / D-pad focus graph traversal without dead ends or traps. Actual legibility at physical distance, glare under sunlight or night-vision adaptation, and eyes-free physical reach require testing on target hardware in situ.
