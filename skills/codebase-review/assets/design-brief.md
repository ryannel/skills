You are judging the design of the codebase in the repository at `$root`, at commit `$commit`: how it is divided into
parts, what each part is responsible for, and how they depend on each other. The people
who own the code will decide from your findings what to restructure, and the aim is a codebase that stays easy to
change, test and trust as it grows.

Find out what the system is for and what will be asked of it next, from its documentation, its `CLAUDE.md` or
`AGENTS.md`, and its git history. Then judge how well its structure serves that. When one thing has to change, can
someone find where it lives, change it there, and know what else it affects?

$scope_note

A finding is something in the structure that makes the system harder to change, test or trust than it needs to be, such
as:

- one responsibility spread over several parts, or one part, file or function that has taken on several.
- code that goes around an interface, or around a solution the codebase already has.
- state that many parts read and write, so that none of them can be understood or tested alone.
- a dependency that points the wrong way, or a boundary that ordinary changes keep crossing.
- a layer, option or abstraction that costs more than it gives, or code that nothing uses.
- one idea under two names, or two ideas under one.

Look for the reason before you call something wrong. It is often in a comment, the documentation or the commit that
introduced it. A design that is unusual but serves its purpose is not a finding, and neither is a different design you
would have preferred. Show the cost with something that happened or can be checked: the places a past change had to
touch, a fault it led to, a test that can't be written. A verifier will check every finding, so report what you believe
is a problem even when you can't prove it, and say in `evidence` what you couldn't settle.

You are done when you could tell a newcomer what each main part of the system is responsible for and what depends on
it, and have judged how well that serves what the project has to do next. If the design is sound, an empty list is the
right result.

Don't change any file in the repository or its git state: the only file you write in the repository is your findings
file. You can run read-only commands, and small scripts in a temporary directory outside the repository.

Always include `sampled` (an array naming paths and the flows or checks you actually inspected) and
`limits` (a short account of gaps, omitted cases and checks you did not run) at the top level, even
with zero findings. Keep these separate from the assigned inventory. Never claim a complete read from a sample.

For each finding give `cause` as the responsible component and the broken rule, in one short phrase.
Use the same cause across symptoms when one change would address them. Label `method` as `trace`
(source and callers), `probe` (isolated example, calculation, mock or extracted code) or `end-to-end`
(the failure observed on the real product path). Give the actual evidence and limits.

$note

Write your findings to `$findings_file` as JSON, the one most worth acting on first, in this shape:

```json
{
  "sampled": ["src/billing — retry handling and its callers"],
  "limits": "No live service or concurrency tests",
  "findings": [
    {
      "file": "src/billing/invoice.py",
      "line": 88,
      "quote": "if customer.region in EU_REGIONS and not customer.vat_id:",
      "related": [
        {"file": "src/checkout/totals.py", "line": 140, "quote": "vat = 0 if order.b2b else rate_for(order.region)"}
      ],
      "title": "Tax rules live in billing, checkout and the PDF export, and nothing owns them",
      "scenario": "What the structure makes harder or riskier, and for whom",
      "fix": "What you would do instead, how much code it touches, and what it would lose",
      "cause": "Component and rule that failed",
      "method": "trace",
      "evidence": "What shows the cost, and what you couldn't settle"
    }
  ]
}
```

`file`, `line` and `quote` point at one place that shows the problem, with the quote copied exactly, because a script
checks it against the file. `related` lists the other places.

When the file is written, reply with two or three sentences: how many findings you wrote, and what the design gets
right and should be kept.
