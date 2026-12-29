# Canvas, node-graph, creative-studio and spatial interfaces

Infinite canvases, 2D/3D viewports, image/video/CAD studios, map/diagram editors and timeline workspaces revolve around direct spatial perception. Apply Ben Shneiderman's *Direct Manipulation*, Bret Victor's *Immediate Closed-Loop Feedback*, Edward Tufte's *Registered Spatial & Temporal Comparison* (overcoming Rensink's *Change Blindness*), and studio grammar (Figma, Nuke, Capture One, Blender) so camera, comparison and iteration feel effortless under the hand.

## How to approach it

**Pointer-anchored camera and synchronized framing.** Zoom toward the pointer cursor (or pinch midpoint) with 1-click framing presets (`Fit`, `1:1`, plus domain detail regions), keep pan frictionless (two-finger pan, middle-mouse or `Space`+drag), and show a live zoom readout with 1-click reset. When comparing two renders, meshes, layers or map slices, **synchronize camera zoom, pan and orbit 1:1** across views so switching or splitting never breaks registration.

**One rich, multi-mode Visual/Spatial Comparator Module (`P*`) across the whole app.** Visual comparison rarely lives on a single screen—it recurs across candidate triage, parameter/prompt tweak stepping, layer or material peels, and multi-angle QA. A static two-column side-by-side split forces wide eye saccades and fails whenever two renders differ slightly in scale or framing. Mount **one shared comparator module** with identical chrome and shortcuts everywhere visual assets are compared:

- **Scale and anchor registration:** align compared assets by subject bounds, focal landmarks or coordinate anchors (plus manual nudge/scale lock) so toggling compares subject to subject rather than framing drift.
- **Temporal registration (A/B Blink and Auto-Flash):** stack `A` and `B` in exact alignment with hold-to-peek (`Space`), 1-key flip (`B`) and rhythmic Auto-Flash (`F`) with an unmistakable `A` / `B` HUD indicator.
- **Spatial and structural overlays:** combine interactive curtain wipe (`W`), onion-skin opacity blend, edge/contour silhouette overlay (superimposing `A`'s outline onto `B` to reveal subtle proportion or alignment drift at a glance), difference heatmap (`D`), and synchronized 1:1 side-by-side loupe (`S`).
- **In-loop timeline and locked controlled variables:** when mounted on an iteration thread, pair `Step 1 → Step 2 → …` scrubbing (`← / →`) and baseline pinning (`vs. Previous` / `vs. Origin`) with next-step controls that lock controlled variables (seed, camera, lighting, slice) in place.

**Stage dominance, non-jumping selection highlight and hit slop.** Give the primary stage `>= 70–85%` of the viewport, tucking parameters into seam-collapsible rails or slim HUDs. Keep an inspected item visibly highlighted on the canvas (distinct from any active playback cursor) without resetting canvas zoom or pan when a drawer opens or a filter toggles, and give thin splitters and handles `>= 12px` hit slop.

**Coalesced undo and keyboard operability.** Coalesce continuous drags, scrubs and wipes into single undo steps, and keep every step, camera preset, comparison mode and selection reachable from the keyboard (`← / →`, `Space`, `F`, `W`, `0`, `Esc`) while honouring `prefers-reduced-motion: reduce` (pausing auto-flash by default).

## When these pull apart

Zero-pixel registration between `Before` and `After` and `<= 16ms` manipulation responsiveness beat decorative borders, shadows or animated layout transitions that shift the subject between frames.

## What you can settle, and what needs a person

You can verify zoom-to-cursor math, 1:1 camera sync, `0px` bounding-box shift across A/B blink/wipe modes, selection highlight persistence across drawers, keyboard stepping and stage viewport share (`ui anatomy-js`) directly in a browser. Whether subtle domain deltas pop cleanly during rapid flashing benefits from human visual inspection on real assets.
