# Third fixes to batch 7: decide by passing, not by reading test names

Read `briefs/common.md`, `briefs/batch7-flakes-and-disk.md`, `batch7-fixes.md` and `batch7-fixes-2.md` beside this
file first. All of batch 7 is in the tree, uncommitted, as 3.5.1, and the suite passes (890 tests). One change of
mine is also there and stays: `agents_working` reads `pid` and `started_at` with `.get`, with a test in
`test_main_and_machine.py`.

## Where this stands

Three reviews have now each found that judging a check by the test names in its output fails on Thrum's real logs.
The third found, on real `./dev check` logs, that a Clippy break with a different flaky script test beside it in each
attempt is called a flake and lands (`checks/0ac6e953…` with `checks/f54c4bde…`); that one attempt naming a test and
the other not gives "unjudged", so a batch is never split and a repository-guard break on main never wakes the lead
(`main-checks/workspace-tests/runs/1796139012269-3de63bb2c9d4`); that a test that hangs past the one-hour budget never
gets a verdict, so the branch costs every batch it joins an hour, every time; and that a queue which rejects
everything never trips the stall wake. Its scripts are in
`/private/tmp/claude-501/-Users-ryannel--claude-spares-spare-WPXb0B/47d3acc7-6d5e-4140-ad34-11aa4f44697e/scratchpad/rev7c/`
(`r1.py` to `r5.py`). Each round fixed the last cases and the next round found more, because a project's output
can mix named and unnamed failures, crashes the patterns don't know, and reruns cut short, in any combination.

## The change of approach

Make the gate depend only on whether the command passes, and use test names only to tell the lead what failed.

The safe rule is that a real break never passes, however often it runs, while a flake does pass sometimes. So:

- **A merge.** A batch that passes lands. A batch that fails is run again; if it passes, it is flaky, it lands, and
  the tests that failed the first time are recorded as flakes. If it fails again, the branch is found the way the
  split already finds it, and a branch is rejected only when it fails twice and the comparison without it passes.
  A test that hangs and times out is a failure like any other, so the split finds the branch that made it hang.
  Nothing that hasn't passed with the branch lands.
- **A main-branch check.** A failure that passes on retry on the same commit is a flake: no bisect, no culprit, no
  fix planner, recorded with the tests that failed. A failure that holds on retry is a failure, whatever the output
  names, and is bisected; a bisect step counts as bad only if it fails twice, and as good if it passes once, so a
  flake in the middle can't take the blame.
- **Test names** go into the report, `flow`, the flake record and a fix planner's task, so the lead and planners can
  see which tests flake and which fail. They never decide whether something lands or is blamed.

This means removing the name-intersection verdicts (`confirmed_failure`, the `unjudged` outcomes that come from
mixed naming, and what depends on them) rather than adding cases. The retries cost more test runs, which is the
price of a gate that can't be fooled by output; keep them inside the merge budget in a way that ends with a verdict,
not with "run merge again" for every member each turn. Keep what the reviews found sound: locks released when a
budget expires, only verified work landing, old 3.5.0 verdicts re-judged, disk hysteresis.

## Wakes

- **Queue stalls.** Count progress as a branch landing or a verdict that sticks, not as a request leaving the queue.
  Set the threshold from how long this project's merges normally take (the records have the test command's times),
  so a normal failing batch on Thrum, two 11-minute runs plus a comparison and a split, doesn't wake the lead.
- **Flakes.** One wake per check when the same tests keep flaking, as now.

## Done looks like

Each change has a test that fails without it, including real-log fixtures for the Clippy-plus-flake pair, the mixed
named and unnamed pair, and a hanging test. Replay Thrum's saved merge and main-check runs at the end and report: what
would have landed, been rejected, been called a flake, and been blamed, and anything that would have landed while
failing on every attempt (which should be nothing). Run the whole suite. Report in under 500 words, with what you
verified kept apart from what you expect.
