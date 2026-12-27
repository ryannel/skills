# Codebase review

Compare review depths on the actual checkout before spending quota. Pick a subsystem, a set of focus areas and a
depth independently. The agent turns that choice into briefs, has fresh reviewers check the findings and reports
what to change first.

## Contents

- [Choose the scope](#choose-the-scope)
- [Mixed depths](#mixed-depths)
- [Combining findings](#combining-findings)
- [Example chat summary](#example-chat-summary)
- [The record](#the-record)
- [The scan](#the-scan)
- [What's in the folder](#whats-in-the-folder)
- [Install](#install)
- [Where it comes from](#where-it-comes-from)

## Choose the scope

From the target repository, with Python 3.11 or later, point `state` at this skill’s script.

```sh
state=/path/to/codebase-review/scripts/review_state.py
python3 "$state" preview --markdown
python3 "$state" preview --paths crates/thrum-render --focus performance --markdown
```

The preview is read-only. Omit `--markdown` for JSON including the focus slugs, path breakdown, exclusions,
section counts by kind and reviewer counts. The two verification scenarios apply one and three findings
per initial reviewer to each section and the whole-area pool separately. Each group of up to five findings
needs one fresh verifier. Actual counts depend on the findings and how they group. No candidates means no
verification. Retries, further investigation and synthesis are extra.

| Depth | What the reviewers do |
|---|---|
| Scan | The local script measures the whole commit without reviewers. |
| Overview | Specialists sample the selected areas across the target, following representative paths. |
| Quick | One reader per section, plus the applicable system and project reviews. |
| Full | The overview plus two independent reads of each source section and one of every selected test, config and document section. |

For a full source read one reviewer looks for faults and the other judges engineering practices. When the selection
covers just one of these, both read for the chosen focus. The default section limit is 2,000 lines. A reviewer
can read surrounding code to check callers and consequences.

| Focus group | Names accepted by `--focus` |
|---|---|
| System | `architecture` (also `design`), `elegant-design`, `domain-design`, `discoverability`, `duplication` |
| Runtime | `correctness`, `error-handling`, `concurrency`, `security`, `data-and-contracts`, `performance`, `observability` |
| Engineering | `clean-code`, `maintainability`, `testing`, `linting-and-checks`, `libraries-and-tools` |
| Project | `documentation`, `readme`, `agent-setup`, `ways-of-working` |

Architecture, duplication, elegant design, libraries, linting, agent setup, README and ways of working are
whole-area assignments. A narrower path can leave some without a target. Testing and documentation also have
section readers. The defaults exclude vendored trees, files marked generated in Git, binaries and data from
agent reading. Dependency versions can still be assessed through first-party manifests and lockfiles.

For one-off exclusions, pass the same path or quoted glob such as `--exclude "book/llms*.txt"` to
preview, scan and plan. They share the inventory, including project ignores and kinds. Compare `selection`
in their JSON. The scan measures that inventory across the commit. Paths, areas and history narrow the
reading. Link checks can still resolve excluded files and dependency checks use first-party lockfiles.
Project checks supplied with `--check` use the project's own filters.

Look at `selection.vendor_patches` and establish which patches the project maintains. Each
`--include-patch vendor/path/change.patch` adds one exact patch as source. This option accepts only
`.patch` and `.diff` files in vendor trees. It leaves generated, ignored and upstream files excluded.

Once the owner chooses, pass the same paths, exclusions, scope and areas to the planner. For example, to cap initial assignments
at 30 and review only performance and correctness in a source directory, run the following.

```sh
python3 "$state" plan --scope outstanding --depth full --paths src/api --focus performance,correctness --max-reviewers 30
```

The cap refuses an oversized plan before writing files. It does not pay for, start or limit verifiers.
Use `review.py scan --no-network` for scan alone. The older `status` estimates and `plan` without `--depth`
retain the original layout of one reader per section and area for existing callers.

## Mixed depths

For an overview and a full review of one subsystem, put an array like this in a temporary `mix.json`.
Depth is required. Label, paths and focus are optional. A label shortens the table without changing the target.

```json
[
  {"depth": "overview"},
  {"depth": "full", "label": "Saves", "paths": "src/save,tests/save", "focus": "correctness,data-and-contracts,testing"}
]
```

```sh
python3 "$state" preview --scope all --mix mix.json --exclude "book/llms*.txt" --markdown
python3 /path/to/codebase-review/scripts/review.py scan --no-network --exclude "book/llms*.txt"
python3 "$state" plan --scope all --mix mix.json --exclude "book/llms*.txt" --max-reviewers 30
```

The example assumes the named paths and generated files exist. The preview counts each eligible path once
across the selection. It adds the work of all assignments, even when two rows intentionally cover the
same files. Plan checks the aggregate initial cap before writing anything. Each nonempty item returns its
own run ID. Keep those IDs together. Run `collect --id`, `report --id` and `record --id` per run.

## Combining findings

Collect every verifier response first. Check `missing_sampling_notes` and `missing_evidence_methods`.
Overview, architecture and duplication responses include a top-level `sampled` list and `limits` string
even for zero findings. They appear in the report and record and earn no per-file credit. The copy
review lists up to 300 pairs and saves any additional paths in `omitted-pairs.json`.

A verifier records the strongest observed method. A `trace` follows code and guards. A `probe` tests an
isolated example, calculation or simulated environment. An `end-to-end` result requires the real product
path. Legacy verdicts retain their original status with the method labelled unreported.

```sh
python3 "$state" summary --id "$overview" --id "$saves"
python3 "$state" summary --id "$overview" --id "$saves" --merges merges.json --markdown
```

Use the actual run IDs from plan. Summary reads the working review files before archival and accepts
only one commit at a time. It follows existing duplicate verdicts. Shared cause descriptions, titles, qualified method names
and nearby primary or related locations suggest further matches. Examine the source and fix before
accepting any of them. A merge file maps secondary IDs to primary IDs as shown here.

```json
{"run-a/overview-faults#1": "run-b/s0001-faults#2"}
```

Replace the example IDs with the full IDs from `issues`. The chosen primary supplies the severity and
verification method. The output preserves every supporting verdict and flags conflicting ratings.
Cycles, unknown targets and merges between plausible and confirmed issues are rejected. Save the JSON
summary and map with the final reports. After recording each run, regenerate the Markdown draft for
the chat summary. Add the actual limitations and prioritize by consequence and reachability.

## Example chat summary

The following example illustrates how to present a mixed review. Use the actual product terms, evidence
and counts from the review. Put the detailed coverage ledger in the linked report.

> **Fix save recovery first.** A second browser tab can overwrite the only backup. Allocate the backup
> name in the transaction that writes it. Keep the existing check that waits for the transaction to commit.
>
> **3 confirmed issues** · 1 high · 2 medium
>
> | What failed | Evidence | First change |
> |---|---|---|
> | A second tab overwrote the backup | Reproduced with a simulated store | Reserve the key during the write |
> | A reload hid a restart warning | Traced through both handlers | Keep both responses |
> | A CLI check returned success after a crash | Reproduced in the real CLI | Propagate the exit status |
>
> **What we checked** · Sampled six areas and read ten save files in full. Eight reviewers raised six
> candidates. Three independent verification batches ruled out one and merged two overlapping reports.
>
> **Limits** · No real two-tab browser test ran. The product checkout is unchanged.

## The record

`--scope all` ignores history. `outstanding` includes changed and never reviewed work at the chosen depth.
`changed` requires a previous reading for a file and area. On a first review choose between depths and targets
instead of asking which history to use.

The report and record live under `.codebase-review/runs/`. Coverage uses the file’s content and focus area.
Quick work never discharges a full-depth read. Overview sampling earns no file coverage. A file split across
sections needs every assigned piece read for its area. Commit the record only when it belongs in the project.

A project can replace the default area list in `.codebase-review/focus-areas.md`, exclude paths in
`.codebase-review/ignore`, and correct classifications in `.codebase-review/kinds`. A kind override cannot
bring an excluded vendor tree into the plan.

## The scan

The skill starts with the offline scan. The standalone command without `--no-network` also uses external services.

```bash
python3 /path/to/codebase-review/scripts/review.py scan --no-network
```

It starts with the health of the code: how complex and how copied each part is, how far a change can spread, which files
are hotspots, and how all of that has moved. It uses published methods where a cheap one exists:

| Question | Method |
|---|---|
| How complex is it? | McCabe's cyclomatic complexity, ranked with the limits of the SIG maintainability model |
| What is copied? | Token matching with jscpd, ranked with the limits of the same model |
| Where is the trouble? | Hotspots: complexity times recent change, down to the functions that changed most |
| What depends on itself? | Tarjan's strongly connected components, and a feedback arc set for the imports to cut |
| How far can a change spread? | Propagation cost (MacCormack, Rusnak and Baldwin) |
| Which way should dependencies point? | Robert Martin's instability, and links that break his stable dependencies principle |
| What belongs together? | Files that keep changing in the same commits, though nothing links them |

It also covers the names, the tests, the checks and their exceptions, the documents, what an agent loads at the start,
the files that work leaves behind, and the libraries. Two parts look at what the repository itself doesn't show:

- **How the checks have been going** over the last 30 days: how long each takes, how often it fails, and how the latest
  runs ended. This comes from the record that orchestrate keeps, and from GitHub Actions through `gh`.
- **What recorded sessions show**, with `--personal`: how much a session of Claude Code or Codex has read before it
  starts, which documents agents open, which skills they use, and which files they look for that aren't there.

The scan ends with a trial that asks a cheap model where it would look first for past changes. `summary.md` in
`.codebase-review/work/scan/` is the page to read, and `picture.html` beside it draws the health of the code, with a
map of every file. The other files there keep three things apart: measurements, leads that somebody has to look at, and
the rules that the project's own checks report as broken.

- It reads the last commit, and it runs the project's own checks only when you name them with `--check`.
- It downloads two small tools through `uvx`, looks up public libraries by name, asks GitHub for the project's past
  runs, and uses an agent for the trial when available. `--no-network` stops all four.
- It reads your Claude Code memories, and the sessions that Claude Code and Codex recorded for the project, only with
  `--personal`. From the sessions it keeps counts and the paths of files in the repository, and never what anybody
  wrote. Reading them takes up to a minute and a half.

`review.py change` looks at a branch or a range of commits instead. It lists the files that usually change with the ones
in the change and are missing from it, and replays the same warnings over the project's past, to show how often they
were right there.

```bash
python3 skills/codebase-review/scripts/review.py change --base main
```

## What's in the folder

- `SKILL.md`: the steps the agent follows, from agreeing the scope to recording the run.
- `scripts/review_state.py`: the bookkeeping. It reads the record, works out each scope, splits the code into
  sections, finds repeated code, writes every brief, gathers the results and checks each finding's quote against
  the code, writes the skeleton of the report, and writes the record. Its tests are in `tests/codebase-review/`.
- `scripts/review.py` and `scripts/review/`: the scan, with one module for each kind of measurement.
- `assets/`: the focus areas and templates for section, overview, design, duplication and verification briefs.

## Install

```bash
python3 install.py --plugins codebase-review
```

or, without the plugin system:

```bash
npx skills add ryannel/skills --skill codebase-review
```

## Where it comes from

The skill adapts the find, verify and rank stages of Claude Code's cloud review to a whole codebase.
It adds a coverage record so future reviews can pick up where earlier ones stopped.
