# Graded examples to start from

A graded example is a past review, with a note on why its result was right. These five are generic, so that a
project's first reviews have something to compare with. The project's own file, named on the `Graded examples:`
line of the project settings, adds real ones over time. Where the two disagree, the project's file wins.

## A real pass

The work package: a command-line tool reads a CSV from standard input or from a file and prints a summary, with a
useful exit code on bad input. Its items are a `check` over quoted fields, empty input and malformed rows, and
an `ask` about whether both input routes use the same parser.

The reviewer built the commit in a clean copy and ran the check. It also tried input the tests didn't cover: a
1 GB file piped in, a file with Windows line endings, and Ctrl-C halfway through. The exit codes matched the help
text. The changed code showed one parser, called from both routes. Every item got a Pass, and the review listed
the extra inputs.

Why it is here: so that failing everything doesn't look like rigour. A Pass is right when you tried to break the
work and couldn't.

## A stub that looks finished

The work package: a new end user signs up and lands on an empty dashboard. The builder's screenshots showed every step.

The reviewer signed up, reloaded the page, and was signed out. The changed code showed the sign-up handler
returning a fixed user object, and nothing written to the database. The `check` passed, because it
asserted only that the dashboard rendered. The sign-up item got a Fail, with the reload as the steps to reproduce
it. The review added a finding that the check was too weak, and proposed an item that signs up, reloads and
confirms the session survives.

Why it is here: the screenshots were real, and the check passed. Only using the product and reading the changed
code showed there was nothing behind them.

## Works on the easy path only

The work package: a chart's labels stay readable from one data point to ten thousand. The builder's screenshots
showed the chart with fifty points.

The item's `inspect` checklist named the cases to look at: no data, one point, fifty, ten thousand, negative
values, and a label forty characters long. The reviewer captured each one. At ten thousand points the labels
overlapped into a solid bar, and the long label ran off the edge. The item got a Fail, answering those two lines no,
with a screenshot for each line.

Why it is here: the builder's screenshots were honest, but they showed only the one case that worked.

## Couldn't reach the target

The work package includes an item proved on a physical iPhone, and the settings name none available to reviewers. The
reviewer had only the simulator.

That item got Could Not Judge (`could_not_judge`), not a Pass, with the reason: no device was available, and the
simulator can't show performance. The review said what would settle it, which was a frame-time recording from the
device. Everything else passed, so the work package failed on that item alone, and the builder's next attempt knows
exactly what evidence to bring.

Why it is here: a result from a stand-in is useful, but it never becomes a Pass on the real target.

## Meets the numbers, misses the look

The work package: twelve harbour props for a low-poly sailing game, judged against the option the user chose, which
was hand-painted, chunky and slightly crooked. Every prop loaded, sat under its triangle budget and shared one
texture atlas, so the `check`s passed.

The `inspect` checklist asked, for each prop beside the reference, about its silhouette at the game camera's
distance, its edge wear, its palette, and whether the set reads as one. The reviewer took screenshots of each prop
beside the reference, from four angles and at play distance. Nine props matched. The crane, a bollard and the
lantern had clean, even bevels and a brighter palette. The look item got a Fail, with the edge-wear and palette lines
answered no for those three props and the side-by-side screenshots linked. The budget and format items passed.

Why it is here: an item judged by taste fails on named lines of its checklist, piece by piece, beside the reference,
so the builder knows what to fix. Passing checks don't carry it either.

## Every line passes, the whole doesn't

The work package: a waterfall for an open-world game, judged against falls in two named shipped games. Its checklist
asked about the crest's shape, strands in the falling sheet, foam at the base and the frame time. The reviewer
watched it in play at the distances a player sees it, beside the references, before reading the lines. It read as a
sheet of glass with beads on strings: the rock showed straight through the water, the strands were even and thin,
and nothing rose from the base. Each line, read alone, could pass. The reviewer failed the look with a finding that
said what gave it away, linked the captures beside the references, and proposed a checklist line for the sheet's
opacity.

Why it is here: the checklist names some qualities that tell, not all of them, so work can pass every line and still
not read as the thing. Seen whole, the miss is plain, and naming what gives it away gives the builder as much to fix
as a failed line.
