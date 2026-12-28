---
name: codebase-review
description: Scans a codebase or leads an overview, quick read or full-depth review with independently verified findings. Use to assess a repository or subsystem, its architecture, code quality, tests, documentation or development practices. Also use to find previous reviews, compare Git revisions and coverage, or add, triage, deduplicate and track fixes for bugs in the review’s SQLite queue.
---

# Codebase review

Help the owner decide what to change first and why. For a new review, price the depth and scope first. A full review of a
large project can use thousands of agents. A recommendation, a preselected option and silence all leave that choice open.

Run the scripts by absolute path from inside the repository under review. Below, `state` means
`python3 <skill>/scripts/review.py` and `scan` means `state scan --no-network`.
Use Python 3.11 or later.

## Find a review or work on bugs

For existing work, start with `state history --markdown` and the [project index](README.md#find-a-review) at
`.codebase-review/README.md`.
Use `state history` for all IDs and local queues. Check the date, commit, scope and gaps. Compare with
`state diff --id <run> --to HEAD`. A scan measures files. Only completed readings earn coverage.
Answer history and triage requests without starting reviewers.

Open the [issue queue](README.md#issue-queue) with `state issues stats --id <run>`. Inspect `list` and `show`.
For a new bug use `state issues add --owner <name> --title "<failure>" --note "<trigger and evidence>"`.
Include the run ID when known, or use `--id inbox` for independent reports. Keep these out of confirmed counts.
For each repair claim the ID, inspect the evidence against current code, then use `fix` or `duplicate --of <primary>`
with that claim’s owner, token and supporting note. Use `check` to identify remaining work.

## Offer a review that fits this repository

Read the project's instructions and current priorities. Run **`state preview --markdown`** before asking about scope.
It writes nothing. Use `state preview` for the full list of paths, area names, exclusions and counts by file kind.
Keep `--exclude` and `--include-patch` identical across preview, scan and plan. Keep `--paths`, `--focus`,
`--scope` and any `--mix` identical across preview and plan. Choose depth independently of paths.

Show the owner one compact comparison in chat, in this order.

1. **Target.** Name the commit, the first-party code, tests, configuration and documents, and significant exclusions.
   Leave vendored dependencies, generated files and data out by default. Distinguish patches the project maintains
   from upstream source. Show any candidates in `selection.vendor_patches` separately. Opt in only requested
   patches by exact path with repeatable `--include-patch`. Check the largest files for generated copies of authored
   material. Use repeatable `--exclude` patterns for confirmed build products, name the exclusions and reprice before presenting the choice.
2. **Depth.** Show all four rows with the live counts, even when recommending a small start. Scan measures the
   repository locally. Overview samples each selected area. Quick reads each selected section once with a lighter
   overview. Full depth includes the overview, two independent readings of source and one close reading of tests,
   configuration and documents. Across-system areas such as architecture use whole-area reviewers at every agent
   depth. Explain when those are the only assignments. When source readers split different areas, name the
   split. Show **initial reviewers, estimated verification batches and combined assignments**. The two
   scenarios assume one and three candidates per reviewer. Label them as examples. Actual verification can
   be zero or exceed both. Allow for retries and synthesis. Give time or quota only with a measured basis.
3. **Parts and areas.** Show real choices from the project, such as a public SDK, renderer or build tools, with
   their paths. Group the applicable focus areas as in the preview. Offer any combination, including all of them.
   Price at least one useful narrower full-depth alternative on a large project. For a repeat review offer an
   unfinished run if present and show what is outstanding, changed or already covered. On a first review, all and
   outstanding coincide and changed has no baseline. Avoid asking the owner to choose between identical options.
4. **Recommendation.** Explain which combination best serves the stated goal and the tradeoff. Run reviewers in the
   current host harness by default; treat cross-host tools such as `agent-relay` as an opt-in option when the owner
   wants another vendor's model or pool. Propose the model, effort and stopping threshold you would use, and align with
   the owner on the actual host, model and limit before dispatching rather than assuming a reserve or switching hosts
   silently. Use project documents for context and mention any assumption that would change the recommendation. For
   multiple scopes, run `state preview --mix <file> --markdown` with the [combined selection](README.md#mixed-depths)
   before asking. Show each row, the combined cost and the unique target size. Ask only for decisions that remain open.

For example, after the comparison, “I’d start with an overview of all areas and a full read of the save path because
the roadmap calls for reliable replay. Which depth and parts do you want, and is there a reviewer limit?” A person
can reply “full, renderer only, performance and correctness” or “everything at full depth.” Keep those choices
available in any picker. Reprice their combination before dispatch. If the owner already specified the work,
proceed within that scope unless its cost is unexpectedly large. With an open choice, wait for the answer before
dispatching agents. An offline scan is useful meanwhile. In unattended work stay within the named scope and budget.

## Measure and plan

Run `scan` once at the selected commit. Save its returned `out` path. Each default scan has its own directory.
The scan measures eligible files across the commit. Compare its `selection` with the preview's
before using its results. Resolve differences in exclusions. Narrow paths and focus affect the reading only.
Read `summary.md`, including missing measurements. Separate tool leads from verified findings and checks that actually ran.
Online lookups, a model-based navigation trial and personal sessions are optional, described in
[the scan guide](README.md#the-scan). For scan alone, share the measurements, limits and useful next targets and stop.

Keep one stable checkout through verification. Use an isolated copy when the checkout is shared or the project's
rules keep review artifacts out of version control. The scanner measures committed code. The reviews see tracked
edits on disk, which the record leaves outstanding. Pass project goals, settled decisions, the scan summary path
and relevant checks in `--note`. A project's own quick checks can save repeated work.

```sh
python3 <skill>/scripts/review_state.py preview --scope outstanding --paths src/api --focus correctness,performance --markdown
python3 <skill>/scripts/review_state.py plan --scope outstanding --depth full --paths src/api --focus correctness,performance --max-reviewers 30 --note "..."
```

Use the selected `--depth overview|quick|full` or `--mix <file>`. The latter checks the combined initial cap
before writing any plans. Use an explicit `--id` per returned run through collection, report and record.
Omitting both invokes the old per-area planner.
`--scope outstanding` includes changed and never reviewed work at this depth. `changed` takes files whose content
differs from a previous reading for the area. `all` ignores coverage. Paths and focus slugs are comma-separated.
`--max-reviewers` caps the initial assignments. For a total limit reserve time and quota for verification, track
actual use and stop dispatch before the reserve is spent. Surface what remains.

Check the plan against the choice. The section areas come from [focus areas](assets/focus-areas.md) and
[additional areas](assets/areas.md). Projects can replace them in `.codebase-review/focus-areas.md`, correct file
kinds in `.codebase-review/kinds` with lines such as `samples/*.json data`, or exclude paths in
`.codebase-review/ignore`. Reprice after any change.

## Review and verify

The plan lists each assignment's brief and findings file. Give each to a fresh agent with a pointer to its brief.
Use independent models for the two full-depth readings where available within the agreed budget. For a large run,
start with the whole-area assignments and a representative section. Check the findings against the code before
repeating those briefs across the remaining sections. Preserve completed work when resuming.

For long runs, [manage the worker pool and checkpoint](README.md#progress-and-recovery). Set
`state workers --id <run> --limit <n>` within the host's available slots. Reserve each reader or verifier with
`--start <assignment>` before dispatch and release with `--finish <assignment>` when it stops, even on failure.
Refill slots as they open. Zero pauses new starts and lets active jobs finish.

Start `state progress --id <run> --watch 30` and share the link to `progress.md`. Keep that page short.
The watcher replaces it and indexes evidence in `issues.sqlite`, keeping `findings.md` updated with severity, area
and focus summaries alongside queue commands. Use `progress.json` for recovery details.
Update the owner at milestones, on stalls and periodically during long stretches. Include completed work, active
slots, pace, provisional finish when available, substantive findings or hotspots and anything affecting coverage.
Keep interim counts provisional. When running in the current harness, leave routine host quota readouts out of chat
updates and mention limits only when a cap is reached or a decision is needed.
After interruption, check the commit and active jobs, release confirmed abandoned slots and refresh progress
under the original run ID. Continue outstanding work from the saved plan.

Run `state collect --id <run>`. Retry missing or invalid responses once. Check unread files and quotes the script
couldn't locate. Give each verification batch to a fresh agent who didn't report those findings. Run collect again
after they finish, until no batches remain. It rewrites pending briefs, so wait for all active verifiers first.
Check `missing_sampling_notes` even for empty reviews. Ask the original reviewer to fill in actual paths,
flows and limits. Check `missing_evidence_methods` with verifiers. Leave missing evidence unreported if a
retry fails. Never infer a reproduction from a confirmed verdict.

## Report and record

Run `state summary --id <run>` with one `--id` for every run at this commit. Inspect `possible_duplicates`
and compare triggers, ownership and fixes across every batch and run. Look beyond the suggestions. Group
reports when one correction covers the same failure. Keep independent defects on adjacent lines separate.
Use [a merge map](README.md#combining-findings) with `--merges` to select primary findings, resolve severity
disagreements and preserve each source. Apply reviewed same-run merges to the issue queue as well.
Check plausible claims separately. Use the combined counts in chat.

Hand off the [issue queue](README.md#issue-queue) for follow-up. Keep review verdicts separate from repair
decisions. For authorized remediation, claim small batches and record an outcome and evidence for each ID.
Release unfinished work. Check global counts before saying everything is addressed. Publish externally only
when the owner requests it.

`state report --id <run>` writes a skeleton under `.codebase-review/runs/`. Check a sample of verdicts against the
code yourself. Merge duplicates, distinguish known problems from new ones, and replace the summary marker with the
causes behind the findings, what to change first, what to preserve and what went untested. Separate source traces
from reproduced failures. Say which selected areas were only sampled. Include any omitted copy pairs.

Run `state record --id <run>` after verification. Use `--failed` for unreliable assignments. A whole-area review
earns no per-file credit and a quick read leaves full-depth work outstanding. Add `--commit` when committing the
record fits the project and the owner's instructions. Otherwise say where the uncommitted report and record live.

For an approved handoff, including a stopped review, [export the catalogue](README.md#portable-findings)
with its coverage record. Archive scan metadata and run `state history --write-index` in the receiving
repository. Verify the links, compare the counts with the checkpoint and tell the owner which files are
shared and which remain local. Keep the original workspace for resuming assignments.

## Summarize in chat

Run `state summary --id <run> ... --markdown` again after recording, with the same merge map. Use the output
as a draft. Write the answer for the owner and put the decision before the process. Keep the detail in the
linked report. Adapt these sections to the size of the review.

- **Bottom line.** State the highest-impact confirmed outcome, who it affects and what to change first.
  If none was confirmed, say so and describe the largest remaining uncertainty.
- **What we found.** Give the distinct confirmed total by severity. Use a short table with up to three
  concrete failures, how each was verified and the next change. Mention what already works and should stay.
- **What we checked.** Name the commit and the sampled areas versus files read in full. Show initial reviews
  and verification batches separately. Explain how many candidates were refuted, merged or remain uncertain.
  Include independent follow-ups exactly once. Never add scan leads to the defect count.
- **Limits and deliverables.** Name the most important checks not run, any missing coverage or moved HEAD,
  whether product files changed, and link to the report and prioritized list. Omit empty sections. For scan
  alone give measured signals and missing checks without suggesting a verified review took place.
