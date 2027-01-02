---
name: inspect-3d
description: Inspects any 3D model up close to find out whether it is correct, ready for what happens to it in the game, at home in its world and cheap enough to run. Use whenever a 3D model needs to be checked, reviewed, critiqued, made game-ready or signed off, when something about one looks wrong, and after making, changing, generating or importing one, before it is used, even if nobody asked for an inspection.
---

# Inspect a 3D model

An inspection answers four questions about a game asset:

- **Is it correct?** It is put together the way that kind of object really is, could do what it is for, and is cleanly
  modelled and textured.
- **Is it ready for what happens to it?** It is built for every state, motion and angle the game and the player can put
  it into.
- **Does it belong in its world?** It matches the style, scale and detail of what surrounds it, and its condition fits
  the life it has had there.
- **Is it performant?** It costs no more than what it gives the player.

You see a 3D model only through still 2D renders, where a recognisable silhouette hides missing surfaces, hollow backs
and impossible construction at a glance. Set up the inspection so those faults can't hide:

- **Inspect the loaded asset with fresh eyes.** Inspect the exported version the game will load, if there is one,
  rendered with backface culling when the target uses it, because a source scene or double-sided preview hides
  one-sided shells, flipped normals and export faults. If you built or changed the model yourself, or have several
  models to inspect, run each model's inspection in a fresh subagent where you can, handing over the exported file and
  the brief or references—not your build code or conclusions—so it judges what is actually rendered and earlier images
  don't crowd out later ones.
- **Render full-size single views.** Render each view as its own full-size picture against a background that contrasts
  with both the model and its shadows. In a contact sheet of small tiles, or against a matching dark backdrop, a hole
  right through the mesh or protruding geometry passes for a shadow. Across a set of models, a shared overview sheet is
  useful for comparing scale and style, and then each model still gets its own list of points and close-up inspection.
- **Look first, measure second.** Validators, clearance sweeps and geometry scripts answer only the narrow question you
  coded—missing geometry has zero collisions—so a passed check cannot take a point off your visual list or prove the
  model looks right. Use scripts and measurements to check exact dimensions, budgets and tight motion tolerances, or to
  flag extra places to zoom in on.

## Start with the whole

Look at the whole model from all sides—above, below, and steep and low off-angles included, not just level views—and
if parts are meant to move, move them through their range and watch from more than one angle. Compare it with pictures
of the real thing, or with the brief if it is invented. Work out what it is for, what its life in that world has been,
what happens to it in the game, and the distances and angles it will be seen from.

Judge at this broad level whether it reads clearly at all of those distances and angles, and whether it makes physical
sense as a real object. Its construction, seams and hardware should match how that kind of object is actually built,
including what stays hidden inside joints rather than sitting exposed on the outside. Every part and fastening needs a
believable path and anchor that would carry and hold its load, rather than floating, ending blindly in solid material
or surrounding a load without securing it to its support. Where someone wears, holds, enters, sits on or operates it,
check that there is a clear way to get in or take hold, room to fit and move, and alignment between what supports them,
what they work and the sightlines they need.

Use what you learned from this broad pass—together with anything that looked doubtful or partly hidden—to write down
the list of inspection points you will zoom in on. Choose points for the strongest coverage of risk given the asset's
complexity. For an assembly of distinct functional components, include each major component and the junctions where
parts, forms or materials meet. Where the asset is large or repeats similar structure many times, sample across its
distinct regions rather than inspecting every repeat, concentrating where geometry or materials are most complex,
clearances are tightest and player sightlines come closest. Include every place where your broad conclusions need
proving up close: moving interfaces, load-bearing attachments, areas of interaction, openings leading inward, and
surfaces exposed as the object moves or changes orientation. If your list would fit another object just as well, go
deeper before zooming in.

## Inspect each point

Zoom in until the point fills the frame, then move the camera around it. One view is not enough to clear an area,
because a surface or joint that looks solid and aligned from one direction can be open, hollow, off-centre, floating or
penetrated from the next:

- Cross directions so alignment, centring and depth are seen rather than assumed from one flat projection.
- Angle obliquely into every opening, recess and gap until you see the inner surfaces closing it off, or catch where
  you can see into an empty shell or right through the model.
- Angle past parts that stand in front of other geometry along every sightline a player can reach, so foreground pieces
  don't hide missing or unfinished surfaces behind them.
- Look low along surfaces and contact lines, where raking views expose geometry poking through, pieces that fail to
  meet, or attachments hovering off what carries them.

If shadow, framing or another part still hides where a surface ends, take another angle that exposes it before moving
on. Check the bare shape without material clutter—under flat or clay shading where dark materials hide form—and, where
the model uses texture maps, check each layer on its own: each should hold only what belongs to it (not lighting baked
into colour, unless the style is unlit) and agree with the rest about what the surface is.

At each point, judge the four questions:

- **Correct.** Check whether what you concluded from the whole holds up close, and update that view and your list when
  it doesn't. Look for clean shape with real depth where a player gets close enough to miss it, and materials that fit
  the form and hold consistent pattern, colour and scale across seams.
- **Ready for what happens to it.** Pose and view the area in the states the game puts it into: move articulated parts
  to their limits, open or detach what separates, and check the angles motion or orientation in the game will expose.
  Check that pieces are divided where they need to move or come apart, that pivots sit where real joints would so parts
  travel without drifting from what holds them or clipping into it, and that every surface motion uncovers is there.
- **In its world.** Compare scale, style, detail and wear with what surrounds it, and check that wear follows how the
  object was used and stood. Judge this and the materials under changing light, because one light can flatter them.
- **Performant.** Weigh the triangles and texture space spent here against what a player sees of it, and check how
  cleanly LODs step down over distance and swap in motion.

When you find a fault, ask what caused it and check for the same cause elsewhere on the model and on any siblings built
the same way. Finding one problem at a point doesn't finish that point.

## What finished looks like

An inspection is finished when every point on the model's list has been viewed up close at full size from multiple
angles, every obstructed view has been followed up from an angle that clears it (or named as unreachable), and any fix
made has been re-rendered and re-checked from those same close-up angles.

Report the worst faults first. Tie each finding—and each area on your list that you clear—to the renders that show it,
keep what you saw in an image apart from what you measured, and name any angle, state or context you couldn't check.
