# Batch 1: wakes, held work, and the lead's records

Read `briefs/common.md` beside this file first.

The outcome this batch is after: the lead is woken only when something needs its judgement, and what it has asked
the user, what the user has agreed to, and what it has held on purpose survive in the script's records rather than
in its conversation. In Thrum the supervisor woke the lead 576 times in five days and 110 times in the next 30
hours, most of them false or repeated, and each wake became a turn and a message. The conversation compacted 16
times, and each compaction dropped questions and consents the lead held only in its memory, so it asked the same
questions dozens of times and lost others. The lead skill already says to ask once and to write only when something
changes; the lead kept missing those lines under the wake stream, which is why the fix belongs in the script.

Your items in `IMPROVEMENTS.md`:

- **1. Wake the lead only when something needs its judgement**, together with the lead's own fixes 8, 11 and 12
  under "What the Thrum lead asked for": no-progress warnings for builders that are writing evidence, a wake for each
  run the lead just paused, and "run ended" for planners waiting on the plan lock. The "held on purpose" mark is
  shared with item 4.
- **2. Keep the lead's questions and the user's consents in the script.** The consent record is what item 8's
  evidence retention will later read, so give it a shape another command can check.
- **3, the script part only:** a Blocked result whose fix is a split or trim inside an approved design is the lead's
  to decide, unless the project's settings reserve that kind of decision for the user.
- **4. Say when a design was approved by the round limit, and let the user's "I'll approve the design" hold
  builders.**
- **17. A place for the lead to report script faults.**
- **The merge-queue sign** under "Smaller items".

Several of these touch the same few things: the warning signs and their wake rules, `flow`, `report`, `ready`, and
the `human` records. Design them together, so that a hold, an open question and a known failure are one idea where
they can be, rather than three mechanisms the lead has to learn.
