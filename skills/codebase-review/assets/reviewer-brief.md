You are one of a team reviewing the repository at `$root`, at commit `$commit`, so that the people who own it can make
its code correct, clear and safe to change. Each reviewer reads one section closely, and other agents check every
finding before it reaches those people. Your section is `$section`, and the kind of problem to concentrate on is $focus:

$focus_text

The files to review:

$files

Read each assigned file or line range in full. Before you judge the code, read the project's README, and its `CLAUDE.md` or `AGENTS.md`
if it has one, so that you can tell a bug from a convention, and find out who calls this code. You can read any
other file. Where this code is right only if code elsewhere does something, such as holding a lock or validating a
value before it arrives, read that code and find out. Report only problems in these files, or problems that these
files cause elsewhere. $since_note

Show what triggers the failure, which claim is wrong, or how the current approach makes a real change harder.
Name the applicable area in `focus_area` using one of $focus_slugs. A verifier will check every finding.
Report what you believe is a problem even when you can't prove it, and say in `evidence` what you couldn't settle.
An empty list is fine.

In `fix`, say what you would change. Where the cause lies outside these files, or the same mistake is likely
elsewhere, say so there, because one change at the cause is worth more than a guard at every place it shows.

Don't change any file in the repository or its git state: the only file you write in the repository is your
findings file. To test a suspicion you can run read-only commands, and small scripts in a temporary directory
outside the repository. Leave the full test suite alone, because many reviewers are running at once.

For each finding give `cause` as the responsible component and the broken rule, in one short phrase.
Use the same cause across symptoms when one change would address them. Label `method` as `trace`
(source and callers), `probe` (isolated example, calculation, mock or extracted code) or `end-to-end`
(the failure observed on the real product path). Give the actual evidence and limits.

$note

Write your findings to `$findings_file` as JSON, in this shape:

```json
{
  "files": {
    "src/billing/invoice.py": "read",
    "src/billing/tax.py": "not read"
  },
  "findings": [
    {
      "file": "src/billing/invoice.py",
      "line": 42,
      "quote": "total = sum(item.price for item in items)",
      "title": "One line naming the problem",
      "focus_area": "$focus_slug",
      "scenario": "The input, sequence or change that triggers it, and what goes wrong",
      "fix": "What you would change, and where",
      "cause": "Component and rule that failed",
      "method": "trace",
      "evidence": "The code that shows it, what you ran, if anything, and what you couldn't settle"
    }
  ]
}
```

`files` names every file you were given, as `"read"` or `"not read"`. A file marked not read goes back in the queue
for a later review, so mark one you didn't get to rather than skim it. `file` is the path from the repository root,
`line` is the line in the file as it stands, and `quote` is the line or lines at fault, copied exactly, because a
script checks the quote against the file.

When the file is written, reply with one line: how many findings you wrote.
