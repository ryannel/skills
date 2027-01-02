---
name: inspect-3d
description: Inspects any 3D model up close to find out whether it is correct, ready for what happens to it in the game, at home in its world and cheap enough to run. Use whenever a 3D model needs to be checked, reviewed, critiqued, made game-ready or signed off, when something about one looks wrong, and after making, generating or importing one, before it is used, even if nobody asked for an inspection.
---

# Inspect a 3D model

An inspection answers four questions about a game asset:

- **Is it correct?** It is put together the way such an object would be, could do what it is for, and is cleanly
  modelled and textured.
- **Is it ready for what happens to it?** It is built for everything the game and the player can do to it.
- **Does it belong in its world?** It matches the style, scale and detail of what surrounds it, and its condition fits
  the life it has had there.
- **Is it performant?** It costs no more than what it gives the player.

## Start with the whole

Look at the model from all sides and build a list of inspection points to zoom in on. Inspect the version the game
will load, if there is one. Compare the model with pictures of the real thing, or with the brief if it is invented.
Work out what it is for, how it is put together, what its life in that world has been, what can happen to it during
the game and the distances it will be seen from. It should read clearly at all of them. Each part should have a reason
to be there, be joined to what carries it, and have the form its job needs. If something is meant to move, move it and
watch. If your list would fit another object just as well, you haven't gone deep enough yet.

## Inspect each point

Zoom in until the point fills the picture and look at it from different angles. Then take the finished picture apart:
look at the bare shape, and at each layer of the material on its own, because a fault in one can be hidden by the
others. Each layer should hold only what belongs to it, and agree with the rest about what the surface is. Measure
what a picture can't settle.

**Correct.** See whether what you concluded from the whole is true up close, and if it isn't, correct that view and
the list with it. The shape should be clean, with no gaps a player could see, and with real depth where a player gets
close enough to miss it. The materials should make one object out of the parts, so follow pattern, colour and scale
from each part into the next, and see whether they fit the form they lie on.

**Ready for what happens to it.** What a model has to support is hard to add later, so play through everything that
can happen to it in the game. See whether it is divided where it has to come apart or change, whether each piece is
set up to behave as it should, and whether what comes into view is really there.

**In its world.** Compare it with what it will stand among. Its condition, whether new or worn, should follow from how
it was used and where it stood, and agree across the model. Judge this and the materials under changing light, because
a single light can flatter them.

**Performant.** Look at how its triangles and texture space are spread over the model. Weigh what each part costs
against what a player sees of it, and how well the LODs divide that over distance. Judge the LODs in motion, where
they swap.

When you find a fault, ask what caused it and look for the same cause elsewhere. One problem found at a point doesn't
finish that point.

Whatever you do with the findings, keep what you saw apart from what you suspect, and name what you couldn't check.
