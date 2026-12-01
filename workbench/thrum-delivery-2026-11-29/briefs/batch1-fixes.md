# Fixes to batch 1

Read `briefs/common.md` and `briefs/batch1-wakes-and-records.md` beside this file first: they say what batch 1 was
for. Batch 1 and batch 2 are in the tree, uncommitted.

An independent review of batch 1's code found the problems below. Each was found by reading the code, and some by
running a regex, so check each one before you change anything. If one turns out not to be a real problem, or the fix
would cost more than the problem, leave it and say why. The outcome to keep in mind: the lead is woken once for
anything that needs it and not again until something about it changes, and no record or hold can get stuck where
neither the lead nor the user can clear it.

1. **Main-check failure IDs.** `check_failure_id` hashes the last 8 lines of output, and its cleanup leaves pytest
   times like "(0:01:15)", temp paths, ports and `0x` addresses in place. When the check reruns, the ID can change,
   and the lead is woken with a fresh `plan --kind fix` while a fix is already planned. When the output is stable, the
   opposite happens: once a fix task names the failure, it never wakes the lead again, even after a fix that landed
   and didn't work.
2. **Paused work never flagged again.** The ready-work warning skips any module whose latest result is PAUSED. That
   includes pauses the lead didn't make: a Codex goal paused in the app, exit 130, or a shutdown. Also, `latest_result`
   matches `{stem}-*.json` by prefix, so module `api` can pick up `api-gateway-…`.
3. **Design-approval asks.** Only `human accept --work-package design` closes one. `answer` refuses it and nothing
   withdraws it, so a dropped module or a user who changes their mind leaves it open, or forces an approval the user
   didn't give. Reusing an ID for a later redesign returns NOTHING and holds nothing.
4. **Repeat wakes when fewer items wait.** The ready-waiting sign's `seen` is now the JSON of the waiting items, so
   starting one of two waiting items changes `seen` and wakes the lead about the one it already knew.
5. **A planner waiting on the plan lock that ends** never causes RUN_ENDED, including one that crashes, or that gets
   the lock and fails within one poll.
6. **Cleared signs are never forgotten.** The wake saves `{**told, **new}`, so a sign that clears and returns with the
   same `seen` never wakes the lead, and `watch.json` grows.
7. **A hold hides too much.** In `next_step`, the hold check comes before the Ready for Review and blocked checks, so
   a hold stops reviews of finished work and hides a work package Blocked on the user (`build_end` never returns
   WAITING_FOR_USER).
8. **Background job logs count as progress**, so a builder that left a dev server or watcher logging never gets the
   no-progress warning.
9. **`human` arguments.** The old actions no longer require `--module` and `--work-package`: `human accept` with no
   module raises AttributeError in `module_stem`, and `human release --module M` with no work package records a null
   work package and drops a hold named `.../M/None`.

Each fix needs a test that fails without it. Run the whole suite at the end, and report in under 400 words what you
changed for each, or why you left it.
