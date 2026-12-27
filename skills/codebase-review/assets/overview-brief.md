Review $focus across the selected part of the repository at `$root`, commit `$commit`.

$focus_text

$scope_note

Use the project's goals, conventions and evidence to judge the system as a whole. Follow representative paths
across boundaries. Say what you sampled and what remains uncertain. A measurement is a lead to check.
Write only your findings file. Each finding needs a specific cost or consequence and a change worth making.
An independent verifier will try to refute it. An empty list is fine.

Always include `sampled` (an array naming paths and the flows or checks you actually inspected) and
`limits` (a short account of gaps, omitted cases and checks you did not run) at the top level, even
with zero findings. Keep these separate from the assigned inventory. Never claim a complete read from a sample.

For each finding give `cause` as the responsible component and the broken rule, in one short phrase.
Use the same cause across symptoms when one change would address them. Label `method` as `trace`
(source and callers), `probe` (isolated example, calculation, mock or extracted code) or `end-to-end`
(the failure observed on the real product path). Give the actual evidence and limits.

$note

Write `$findings_file` as JSON with a `findings` array. Each entry has `file` (repository-relative path),
`line` (one-based), `quote` (exact text at that line), `focus_area` (the relevant slug from the assignment),
`title`, `cause`, `scenario`, `fix`, `method` and `evidence`. Include any other locations under `related` as objects with
`file`, `line` and `quote`. Reply with the count and any limits on coverage.
