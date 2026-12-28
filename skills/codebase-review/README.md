# Codebase review

Compare review depths on the actual checkout before spending quota. Pick a subsystem, a set of focus areas and a
depth independently. The agent turns that choice into briefs, has fresh reviewers check the findings and reports
what to change first.

## Contents

- [Find a review](#find-a-review)
- [Choose the scope](#choose-the-scope)
- [Mixed depths](#mixed-depths)
- [Progress and recovery](#progress-and-recovery)
- [Issue queue](#issue-queue)
- [Combining findings](#combining-findings)
- [Example chat summary](#example-chat-summary)
- [The record](#the-record)
- [The scan](#the-scan)
- [What's in the folder](#whats-in-the-folder)
- [Install](#install)
- [Where it comes from](#where-it-comes-from)

## Find a review

Start at **`.codebase-review/README.md`** in the project. From any directory in the checkout, point
`state` at this skill’s CLI. The older `review_state.py` entry point still works for bookkeeping.

```sh
state=/path/to/codebase-review/scripts/review.py
python3 "$state" history --markdown
python3 "$state" history
python3 "$state" diff --id "$run" --to HEAD --markdown
python3 "$state" issues stats --id "$run"
```

Set `run` to a review ID from history. Markdown shows the latest ten entries. JSON lists every entry and
local database. Discovery works without the index. It reads completed records from `.codebase-review/runs/`,
local plans and scans under `.codebase-review/work/`, shared scan summaries in `.codebase-review/scans/`,
and tracked or unignored review catalogues anywhere in the repository. Older exports may have only a date
from their ID and a count. Never infer file coverage from issue locations.

Dates identify the start of a review or the scan timestamp in UTC. Compare completed readings with planned
readings separately from file coverage. A file counts once when at least one focus area covered every assigned
section. A whole-area sample contributes one reading and no per-file coverage.

`diff` compares commits, defaulting to the latest saved review and HEAD. It accepts a scan ID too.
Remove `--markdown` for every changed path, rename sources and prior coverage where known. Fetch missing
Git history if the checkout is shallow. For a patch use `git diff <review-commit> HEAD -- <path>`.

When sharing, run `history --write-index` in the receiving checkout. This replaces the generated index with
the latest ten shared entries and omits local work. Share the index alongside the records it links to.
For a standalone scan, use `archive --scan "$out"` with the scan’s returned output directory first.
The archived summary includes the measured commit, time, file count, steps and gaps.

## Choose the scope

From the target repository, with Python 3.11 or later, point `state` at this skill’s script.

```sh
state=/path/to/codebase-review/scripts/review.py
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

## Progress and recovery

Use the ID returned by `plan` throughout a run. From the same checkout, set a parallel limit and start the watcher.

```sh
python3 "$state" workers --id "$run" --limit 3
python3 "$state" progress --id "$run" --watch 30
```

In another terminal or from the launcher, reserve a slot **before** starting each assignment. Only dispatch
on success. Release it once the agent has stopped, including on failure. Both stages share the same pool.

```sh
python3 "$state" workers --id "$run" --start "$assignment"
# The host launches a fresh agent with its brief and saves the response at the planned path.
python3 "$state" workers --id "$run" --finish "$assignment"
python3 "$state" workers --id "$run"
```

Choose the limit to fit the host and quota. The commands coordinate launchers through a local SQLite file.
The host runs the agents. Refill free slots immediately, raising the limit only when throughput improves and the
host has capacity. Lowering it lets active jobs drain. Use zero to pause dispatch and a positive value to resume.
For multiple run IDs share the available capacity between them. The initial reviewer budget stays unchanged.

The watcher refreshes the following files in `.codebase-review/work/<run>/` and prints changed status as JSON
lines. Omit `--watch` for one update. Stopping the watcher leaves agents and their responses intact.

| File | What to use it for |
|---|---|
| `progress.md` | Share this short snapshot. It shows counts, severity totals, top hotspots, workers, pace, forecast and up to five confirmed findings spread across areas. |
| `findings.md` | Open the live queue summary: follow-up counts, breakdowns by area and focus, up to ten top confirmed findings and queue commands. |
| `issues.sqlite` | Search evidence, claim follow-up, and preserve the decision history. |
| `progress.json` | Inspect missing and invalid assignments, unread files and evidence gaps. |
| `plan.json`, `briefs/`, `findings/`, `verdicts/`, `verification-inputs.json`, `workers.sqlite` | Preserve the run directory to resume work. |

Rates include waits and retries since planning. After five minutes and two completed readings, the provisional
UTC dates project the combined assignment rate over the two planning scenarios. After ten section readings,
the forecast switches to the observed number of candidates grouped by section, allowing for batches of five,
completed verification and pending work. Whole-area samples count toward work done without setting the
rate for other sections. The early mix of sections may be unrepresentative. Surface a material increase in
expected work to the owner and respect any explicit cap. Final synthesis takes additional time.

After an interruption, check `workers --id "$run"` against live jobs. Release an abandoned claim only after
confirming its process stopped. Run `progress --id "$run"` again at the original commit to rebuild the snapshot.
Use the existing plan to dispatch only unfinished work. Inspect partial results before retrying. Keep prior
attempts outside the response directories. Wait for all verifiers to stop before running `collect`, which
generates the pending verification briefs. A changed candidate needs a new check. The progress watcher can
run throughout verification because it leaves briefs alone.

## Issue queue

Keep one authoritative SQLite database per run on local disk. The watcher and `collect` maintain it from
individual responses. Each row has an ID within the run. The database holds the full evidence and decision
history. Keep it with the original responses. Rebuilding an absent database recovers the evidence only.
For more than 25 candidates the report shows up to ten priorities. Use `collect --export-json` for a full
JSON export when no verifier is active.

Use `issues stats` to open the only available queue, or specify `--id` to choose among several.
In a fresh checkout the first command verifies the catalogue and creates an ignored local SQLite database.
Use `issues refresh --id "$run"` after pulling updates. It preserves manual reports and decisions on unchanged
evidence. With a live plan it refreshes from the original responses. Inspect a small set or a single issue.

```sh
python3 "$state" issues --id "$run" stats
python3 "$state" issues --id "$run" list --severity high --path src/ --limit 5
python3 "$state" issues --id "$run" list --state all --search save
python3 "$state" issues --id "$run" show --issue "$issue"
```

### Add a bug

Search first. Describe how to trigger the failure and what happened. Supply a repository-relative file,
one-based line, severity and proposed correction when known. Use `--id inbox` to keep a separate queue
even without a review. With no existing queue, `add` creates that inbox by default.

```sh
python3 "$state" issues add --id "$run" --owner "$owner" \
  --title "Empty saves overwrite the last good copy" --file src/save.py --line 42 \
  --severity high --note "Save an empty document twice and reopen it. The original bytes are gone."
python3 "$state" issues list --id "$run" --verdict reported --state all
```

The same title, file, line and note return the existing ID without reopening it. Manual reports have the
`reported` verdict. They count toward unfinished work and stay local with decisions. Back up the database
to preserve both. The confirmed export excludes manual reports.

### Claim and resolve

Confirmation and plausibility open work for follow-up. Resolve uncertainty before changing code.
Pending, refuted and duplicate candidates remain searchable. After checking a same-run merge map with
`summary --merges`, run `issues --id "$run" merge --owner lead --merges merges.json` to keep one primary
open. Cross-run reconciliation stays in the combined summary.

For an authorized repair task, use a unique owner per worker. Claim one item by default, or a small batch
with `--limit`. Each item carries an independent token. Use the returned ID and token for that item.

```sh
python3 "$state" issues --id "$run" claim --owner "$owner" --minutes 30
python3 "$state" issues --id "$run" show --issue "$issue"
python3 "$state" issues --id "$run" renew --owner "$owner" --issue "$issue" --token "$token"
python3 "$state" issues --id "$run" fix --owner "$owner" --issue "$issue" --token "$token" --note "$evidence"
python3 "$state" issues --id "$run" check
```

To claim an exact ID, add `--issue "$issue"` to `claim`. List active claims with `list --owner "$owner"`.
If one change resolves two reports, claim the secondary and link it to the primary instead of marking it fixed.

```sh
python3 "$state" issues duplicate --id "$run" --issue "$issue" --of "$primary" \
  --owner "$owner" --token "$token" --note "$common_cause"
```

The secondary becomes `merged`. Use `show` on either ID to follow the link. The original verdict stays intact.
Use `fix` with the change and check result, `resolve --decision dismissed` with contrary evidence, or
`resolve --decision deferred` with the blocker. A deferral stays outstanding.
Use `release` in place of `renew` to return unfinished work immediately.
Abandoned claims become available automatically after expiry. A stale token cannot close another claim.
Use `reopen --owner "$owner" --issue "$issue" --note "$reason"` to reconsider a decision. Changed evidence
invalidates earlier decisions and claims. Repeated snapshots preserve decisions on unchanged evidence.

Repeat **claim, show, decide** until no more items match. An empty filtered list can hide work claimed by
another worker. The global `check` exits unsuccessfully if the review has gaps or pending, open, claimed
or deferred work remains. A complete review can still have outstanding repairs.

For read-only analysis, query the `queue` view. The `history` table holds the audit trail. Use SQLite's
backup command for a consistent handoff while the watcher runs. Keep one writable queue to prevent diverging decisions.

```sh
db=".codebase-review/work/$run/issues.sqlite"
sqlite3 -readonly "$db" "SELECT state, severity, count(*) FROM queue GROUP BY state, severity"
sqlite3 -readonly "$db" ".backup 'review-handoff.sqlite'"
```

If GitHub tracking is requested, select distinct actionable problems, group by fix where appropriate and
include their run and issue IDs. Keep internal notes and unverified evidence local.

### Portable findings

For an approved handoff through Git, export the open, confirmed findings to an empty directory such as
`.codebase-review/catalogs/$run/` or the project’s existing findings folder. Export checkpoints the review
and writes `catalog.json`, checked partitions and `review.json` with coverage, even for an interrupted run.
Each JSON line carries the scenario, location, proposed fix and independent check. Files group ten sections
at a time, with a separate file for whole-area reports. Inspect the text for private material before sharing.
The export excludes leases, operator notes, reviewer logs and the working database. It captures the current
selection, so finish merging duplicates first or label the export as provisional.

```sh
python3 "$state" issues --id "$run" export --catalog "$destination"
python3 "$state" archive --id "$run" --catalog "$destination" --scan "$out"
python3 "$state" history --write-index
```

The optional archive step attaches a scan from the same commit. It also backfills older exports when run
from the original workspace. Use an absolute destination for a separate checkout and generate the index
there. The receiver can use `issues stats --id "$run"` directly, or import into a separate directory.

```sh
python3 "$state" issues --id "$run" import --catalog "$destination" --local "$queue"
python3 "$state" issues --id "$run" list --local "$queue" --limit 5
```

The receiver can work without the original checkout by specifying
`--local` on every queue command. Import checks the manifest, count, IDs and file checksums before
updating the local queue. Reimporting preserves decisions for identical evidence. Use one authoritative
local copy for the work. A check on an imported queue covers the exported findings and local additions.
It cannot establish that the original review finished.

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
the returned `out` directory under `.codebase-review/work/scan/<timestamp>-<commit>/` is the page to read.
`picture.html` beside it draws the health of the code, with a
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
