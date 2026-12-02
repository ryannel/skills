# Fixing a module's plan files

The script found something wrong in a module's plan files that only a planner may fix, and your task names the
problems. Fix those and nothing else, and report any other fault you notice rather than fixing it.

Your task is one of these:

- The done-when file breaks [its format](../references/done-when.md#donejson). Fix the entries the problems name, so
  the script can read the file again.
- A work package's items were changed outside a planner turn, so they aren't the ones last approved. If the change is
  right, keep it, rewriting the items as the skill describes, and end with `PLANNED`. If it isn't, put the approved
  items back.
- The main branch fails a main-branch check or its test command. The task gives what the script measured: the
  failing tests, and for a main-branch check the first commit its bisect found failing twice after a pass. Take
  that as evidence rather than a verdict, because the script only sees exit codes. `main-check <name>` lists each
  attempt's failing tests, time and load. A different test failing at each step, or failures that come with high
  load, point at a test that fails under load rather than at the commit. When the plan is the cause, such as a check
  added to the test command before it could pass, fix the plan files. When the code is, plan the fix before the
  module's unfinished work packages, because one of them may be unable to merge before the fix does. A new work
  package waits for a design review, so say in your report that the main branch stays broken until the fix merges,
  and the lead can decide whether to wait.
