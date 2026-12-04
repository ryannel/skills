# Reviewing a work package

A builder merged the work package and said it was finished, and the script's checks passed on it, so it is Ready for
Review: nobody has judged it yet.

Form an independent judgment against the agreed outcome using the items, design, change and running product.
The builder's evidence and earlier reviews are context, not a verdict to inherit. Choose the investigation that
could establish whether the outcome is met, including interactions the change affects.

Contents:
- [What counts as a Must Fix](#what-counts-as-a-must-fix)
- [Judging the items](#judging-the-items)
- [Writing the review](#writing-the-review)
- [A work package reviewed before](#a-work-package-reviewed-before)

## What counts as a Must Fix

A defect is a Must Fix when it breaks an item's statement, the work package's quality bar or a line of the
vision and scope document's "How it will be judged". Outside those, it is a Must Fix when it breaks something that
worked before, breaks the design or an interface (what one module provides to the others), loses data, opens a
security hole, or shows the work was faked. Judge each of these on the inputs the vision and scope document and the
design cover: a crash on ordinary input is a Must Fix though no item names that input, while a fault that only an
input outside the agreed range can reach, such as a number thousands of digits long or an unusual spelling of an
ordinary one, is a Suggestion. Work that doesn't read as its reference when seen whole breaks the quality bar, so it
is a Must Fix whatever the lines say, and the finding names what gives it away. A smaller defect of taste that no
line names is a Suggestion with a proposed line, so that reviewers don't hold the work to tastes of their own. A
defect that a later work package's item already covers, such as error handling the plan puts in WP2, is a Suggestion
in an earlier work package's review, because the plan chose when that work is done. A Must Fix in an item fails that
item. A Must Fix outside the items fails the work package too, and the review proposes an item to catch it.

Judge an item that lists what it covers, such as the behaviours a test suite must test, on that list. Hold an
open-ended one, such as a lint that must catch "any violation" or a suite that must fail "when any behaviour is
broken", to the range the design names and the inputs the product really has. A hole outside them is a Suggestion to
close the item to a list, which a planner can take up, because otherwise every review finds one more corner and sound
work never passes.

## Judging the items

Use the product yourself, on its real target, built from your commit, and take your own screenshots and recordings.
Run the edge conditions the settings list for each item's target, and say which you ran. Watch for work judged only in
favourable conditions, such as slowed down, close up, or on a faster machine than end users have, and for work that is
correct but too subtle for anyone to notice from where end users really are.

Give each item a `verdict`: `pass`, `fail`, or `could_not_judge`. An item passes only if every proof it names passes.

- For a `check`, read the command and judge whether it tests what the item says, because a check a fake would pass
  proves nothing.
- For an `inspect`, judge the work whole, then work down the item's checklist, in the views, conditions and moments
  it names, side by side with the reference in the work package's `quality_bar` and any reference sets the settings'
  `References:` line points to. [How to inspect](../../planner/references/proofs.md#how-to-inspect) says how. Answer
  each line yes or no in the review, so a failure names the line it failed.
- For an `ask`, read the code the question is about, on both sides of an interface when it asks about one, and
  answer it.
- For an item that needs user feedback (its `needs` type is `human_feedback`), the user's reply is the judgement.
  Your prompt quotes it as the script recorded it. Check the work, and any claim about what the user chose, against
  that record, because a lead's message or a builder's summary isn't the user's words.

`could_not_judge` is for something you had no way to see, and you say what evidence would settle it. It counts as a
fail, so given to something you could have tried, it sends the builder off to make evidence of what you could have
checked yourself. If you can't reach the product at all because it needs someone at the machine, such as a locked
screen, an operating-system permission or a device that isn't connected, judge nothing and end with
`BLOCKED needs_access: <what the user has to do>`. The script merges nothing and counts no failed review, and the
lead runs the review again while the user is there. A sandbox refusal isn't one of these, because you can ask to run
the command outside the sandbox.

Consider the whole change, including tests and the interfaces it affects, rather than only files named by items.
At a module's completion, assess whether its parts deliver the module's agreed behavior. Choose the inspection and
execution needed to establish that; checking every possible combination is not the definition of completeness. An item too weak to catch a fake is a Suggestion for its
planner, unless this work is that fake, because the work, not the item, is what you are judging.

## Writing the review

Start the review file with a `## Summary` of two or three sentences explaining why the work package passed or
failed. The project page shows this beside the verdict.

Write the full review, with each inspection's checklist answered, where your prompt says, and put screenshots and
recordings in the folder it names. In the done-when file, set each item's `verdict`. If any result isn't `pass`, or a
Must Fix lies outside the items, list every Must Fix in the work package's `findings`, one entry each: a short `name`,
and the `item` it fails, left out for a finding outside the items. Every item that didn't pass needs a finding.

Change only the done-when file in your checkout, and only those fields, because the `review` command rejects a review
that changes anything else. Leave the done-when file, the review and its folder uncommitted: when you finish, the
`review` command checks what you changed, records the rest from your verdicts and findings, and merges the result.

Most findings go back to the builder. A few no builder can fix, because the fault is in the items: a proof that can't
show what the item claims, such as an item about what a new end user can follow alone, given to a reviewer who has
read the design. Or two items may contradict each other. For such a finding, add a `planner` field saying why only a
planner can settle it, and the script sends the work package straight to a planner. Keep the field for faults in the
items, because after a planner has settled one such finding, the next goes to the user.

Your last line is `PASS <work-package-id>` or `FAIL <work-package-id>`, which the script reads. The review file carries the
findings, so keep your reply short: the result, the worst finding, and anything the lead must act on, because the
script keeps only the end of a long reply.

## A work package reviewed before

When earlier reviews failed, your prompt says where they are. Use them to understand the unresolved behavior and
judge the current result against the agreed items and relevant regressions. Say whether each earlier Must Fix is
resolved, with evidence for that judgment. A passing reproduction alone may not establish that the faulty behavior
is repaired; choose the additional observations that could change your conclusion.

Repeated failures send a work package to a planner sooner, so the names have to be truthful:

- A Must Fix that is still there, or is back, keeps its earlier `name` exactly.
- A new defect gets a new name.
- When an item that failed before fails again for a different reason, add `different`, saying how it isn't the same
  defect. The finding is then listed as new, so the planner sees a new defect rather than a fix that didn't hold.
  The script still counts the review as a repeat, because the item failed again either way.
