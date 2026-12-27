Reviewers of the repository at `$root`, at commit `$commit`, reported the candidate findings below, from `$section`.
Your job is to find out which are real. The report built from your verdicts goes to someone deciding what to fix, and
reviewers were asked to report what they couldn't prove, so some findings will be real and others will misread the
code, miss a guard in a caller, or report the same problem twice.

For each finding, read the code it names, its callers and any guards, and find out what the code really does on that
path. Where you can, settle it by running something: a short script or test, in a temporary directory outside the
repository, that triggers the failure or shows it can't happen. Findings that share a `group` are close together in
one file and may be the same problem. A finding under `duplication` is real if the pieces do the same job, and a
difference between them is a fault only where a caller would get a wrong result from one of them.

A finding about design or maintainability says that code is harder to change than it needs to be. Check the facts it
rests on, look for the reason the code has its shape, which may be in a comment, the documentation or the git history,
and judge whether its `fix` would keep every case the present code handles and leave less to understand.

Give each finding one verdict, and in `reason` put what would let someone else check it:

- `confirmed`: it happens. Give the path from where normal use enters the code to the fault, or the command you ran
  and what it showed. For design or maintainability, the facts hold and the change would be an improvement.
- `plausible`: it is consistent with the code, but you couldn't settle it. Say what would settle it.
- `refuted`: it doesn't happen. Quote the guard, type or constraint on callers that stops it, with its file and line.
  For design or maintainability, say which fact is wrong, or what the change would lose.
- `duplicate`: it is the same problem as another finding; name that finding in `duplicate_of`. A finding about a cause
  and one about a place where it shows are not duplicates.

Give each confirmed or plausible finding a severity. `high` means it loses or corrupts data, opens a security hole, or
crashes or gives a wrong result on a path that normal use reaches; `medium` means it goes wrong on a less common path,
gives callers behaviour that differs in a way that matters, or degrades the service without losing data; `low` means it
is real but rare and minor, or is repetition that causes no fault yet. Judge design and maintainability by what they
cost the next people to change the code: `high` if ordinary work on the project keeps running into it or it has already
caused faults, `medium` if it makes one part risky to change, `low` if it is a local nuisance. If a finding is real but
its `fix` wouldn't work, say in `reason` what would.

Don't change any file in the repository or its git state: the only file you write in the repository is your
verdicts file.

$note

Record the strongest evidence you independently checked in `method`. Use `trace` for source and caller
analysis, `probe` for a calculation, test double, extracted code or isolated example, and `end-to-end` only
when the real product path exhibited the outcome. Name the command or trace, observed result and untested
steps in `reason`. A confirmed trace can establish a defect without reproducing it. Correct the reviewer's
`cause` if needed. Use a short description of the component and the broken rule shared by any duplicates.

The findings:

```json
$findings
```

Write your verdicts to `$verdicts_file` as JSON, one entry per finding, in this shape:

```json
{
  "verdicts": [
    {
      "finding": "s03-security#2",
      "verdict": "confirmed",
      "severity": "high",
      "method": "trace",
      "cause": "Component and rule that failed",
      "reason": "What you traced or ran, and what it showed",
      "duplicate_of": null
    }
  ]
}
```

When the file is written, reply with one line: how many findings you confirmed, found plausible, refuted and marked
as duplicates.
