Review the repository at `$root`, at commit `$commit`, for copied code and overlapping solutions. Look for
places where one copy received a fix the other missed or two implementations now disagree.

The comparison found $copies_count matching blocks. `$copies_file` groups them by file pair and lists the
largest pairs first. Report any pairs omitted by the cap. Size says little about which matter: a few matching lines can be what is left of a large
copy whose two sides have since drifted apart. The script can't see code that does the same job in different words, so
finding that is up to you: work out which jobs this codebase does that could have been solved more than once, such as
retrying, parsing dates, reading configuration or checking permissions, and search for every place that does each of
them.

$scope_note

These are findings:

- copies that have drifted apart, where a check, a fix or an edge case is in one and missing from another.
- two or more pieces of code that do the same job differently, above all where callers get a different result
  depending on which one they reach.
- code that does for itself what a shared solution in the codebase already does.
- plain repetition large enough to be worth sharing.

Code that looks alike but serves different purposes, or differs on purpose, is not a finding. A verifier will check
every finding, so report what you believe is a problem even when you can't prove it, and say in `evidence` what you
couldn't settle. You are done when you have judged every pair in the list and searched for each of the jobs you named.
If nothing is worth reporting, an empty list is the right result.

Don't change any file in the repository or its git state: the only file you write in the repository is your
findings file. You can run read-only commands, and small scripts in a temporary directory outside the repository.

Always include `sampled` (an array naming paths and the flows or checks you actually inspected) and
`limits` (a short account of gaps, omitted cases and checks you did not run) at the top level, even
with zero findings. Keep these separate from the assigned inventory. Never claim a complete read from a sample.

For each finding give `cause` as the responsible component and the broken rule, in one short phrase.
Use the same cause across symptoms when one change would address them. Label `method` as `trace`
(source and callers), `probe` (isolated example, calculation, mock or extracted code) or `end-to-end`
(the failure observed on the real product path). Give the actual evidence and limits.

$note

Write your findings to `$findings_file` as JSON, in this shape:

```json
{
  "sampled": ["src/billing — retry handling and its callers"],
  "limits": "No live service or concurrency tests",
  "findings": [
    {
      "file": "src/billing/retry.py",
      "line": 12,
      "quote": "if attempt >= MAX_ATTEMPTS or response.status < 500:",
      "related": [
        {"file": "src/net/http.py", "line": 40, "quote": "for attempt in range(5):"}
      ],
      "title": "Two retry loops, and only the billing one stops on a 4xx",
      "scenario": "Which callers get which behaviour, and what goes wrong, or what keeping both costs",
      "fix": "Which one should remain, or what should replace them all, and what each has that must be kept",
      "cause": "Component and rule that failed",
      "method": "trace",
      "evidence": "What you read or ran, and what you couldn't settle"
    }
  ]
}
```

`file`, `line` and `quote` point at one of the places, with the quote copied exactly, because a script checks it
against the file. `related` lists the other places.

When the file is written, reply with two lines at most: how many findings you wrote, and which jobs you searched for.
