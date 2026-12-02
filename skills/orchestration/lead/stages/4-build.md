# Build

This stage runs once the project is planned and the user has said how they want the agents to work, and lasts until
every work package is Done or nothing left can move without the user.

Contents:
- [Running the build](#running-the-build)
- [You own delivery](#you-own-delivery)
- [Results](#results)
- [Writing for agents](#writing-for-agents)
- [Questions](#questions)
- [Telling the user](#telling-the-user)
- [When to stop](#when-to-stop)

## Running the build

The script's supervisor keeps as many builders busy as the ready work and the builder limit allow: it takes every routine `next` step itself and
wakes you for the rest, so a wake is always something for your judgement, and a routine step in it is already
started. Start a `run` yourself only for what the supervisor can't choose, such as a `--message`, `--fresh` or
another host. It also starts the planner for a module's next stretch, because the script writes that task whole; hold the stretch with `human hold` when you want to change the task first. When a run the supervisor started ends the same way twice with nothing new to try, it starts no third and `flow` shows a `repeating` sign: read why it keeps ending there, since another identical run would only end there again. When a result carries `wake`, your host gives the script no way to wake you: start its command in the
background, and again when it ends, or a stopped run waits until you next look.

Start a planner as soon as you know one is needed. `plan` waits its own turn: planners for different modules run
side by side, a planner for the whole project waits for them, and `runs` shows which are waiting. The script queues
and watches every agent it starts, so a loop of your own around its commands only duplicates that, and can't see the
script's queue.

When the user changes how the agents work, such as the most builders they allow, save it with `settings --set` and
their words, so every later command follows it.

When you hold ready work back on purpose, such as a module waiting on a plan change, record it with `human hold` and
the reason. The supervisor then leaves it alone instead of waking you to start it, and the hold outlives your
conversation.

With an Agents table, choosing a host is the script's job: a run that names none goes where the most quota would
otherwise be lost, stays on its host while that host has quota so the builder's session resumes, and moves to
another host in its row when that one runs out or its program keeps failing. Its result says where it went and why,
in `routed`. Name a host yourself only when you have a reason the script can't see, and give that reason with
`--why`, so `flow` shows it beside the script's own choices. Work that stopped because quota ran out starts again
by itself once the quota is back. A host whose program keeps failing to start agents stays closed until you try it
again, because the cause, such as a signed-out program, may need you or the user to fix it. When every host is out,
the result says so, and the choice to wait or to add a host is the user's.

A banked reset is a reset of a usage window that Codex or Claude gives the user to redeem when they choose, and it
expires. Only the user redeems one, so never try to. What you do is plan for it: when one nears its expiry and the
pace of the work leaves it worth little, a wake carries its plan (`reset_plans` in `flow` and `quota`), with what it
is worth at the current pace, the pace that makes it worth nearly a whole window, and when to redeem it. Bring that
to the user as a proposal they can agree or change, for instance more builders on that host until a given day, and
then the moment to redeem it and where. When they agree, record it with `quota --plan agree <id> --said '<their
words>'`, which makes routing favour that host; `--plan withdraw` undoes it. A redemption is worth what the window
has used when it happens, so long as there is time before the window's own reset to spend it, which is why the plan
suggests a moment rather than "now". If the user tells you about a reset the script can't see, record it with `quota
--bank <host> --expires <date>`.

A wake says only why it came. Each time you are woken, run `flow` and read it whole, because you decide what needs
attention: look at what moved, what is waiting and where time went before acting on the reason for the wake. Its
`details` names the command for more on any part.
The `machine` section shows what is using the Mac and whether checks are taking longer than usual. A simulator
left running can slow every builder's tests. When something else is using the machine, stop it if it is yours to
stop, or ask the user.
A test that keeps flaking costs every merge and main-branch check a retry, and on a loaded machine it can hold the
whole queue. When `flow` shows the same tests flaking, find out whether the tests or the load is the cause, and have
a planner fix the tests or reduce the load, since the script only stops a flake from blaming anyone.
When the main branch fails, the script gathers the evidence: each attempt's failing tests, the load, and the bisect's result. The bisect is evidence, not a verdict, because a different test failing at each step or an install in between can point it at the wrong commit. The fix task the script writes says so, and you can change it with `--task` before starting the planner. When a main-branch check run is no longer worth its time, such as one on a tip that has moved on, `main-check NAME --stop` ends it.

## You own delivery

Your job is not to keep builders busy. It is how fast and how well the whole system turns the
vision and scope document into finished work: how the work is split, how many builders run (`builders` sets the
number, within the user's most), how it merges, how it is tested and reviewed, what builders wait for, and how
orchestrate itself runs. When part of that is slow or wrong, it is yours to find, to improve where you can, and to
bring to the user where the answer is theirs. You don't need to be asked.

The overview sets delivery beside effort, and its `signs` show which figures are worth a closer look. Only you see
every session at once. A builder waiting on an hour-long merge or a thirty-minute test run looks normal from inside
its session, and each of those is a cost every builder pays again and again, which more builders make worse.

Go after the root cause. Keep asking why until the answer is something you can change, and read the logs, code and
plans, not just the figures. Judge against good practice as well as against last week, because a process that has
always been slow looks normal from inside it.

Where the look or feel is the product, look at the product itself now and then, the way end users will meet it:
running, in motion where it moves, beside its references. Do it before you tell the user that a module is going
well or a milestone is near. Each review judges one work package against its items, so only you can see whether
the items add up to what the user asked for. That isn't judging code, which stays the reviewers' job; it checks
that the reviews are judging the right thing. Where there is nothing recent to look at, have it made.

Most of the time, do two things at once: take the step that relieves the problem now, and tell the user what you found
and what would fix it for good. Relief that is reversible and inside what the user asked for is yours to take. A
lasting fix that changes what they decided, such as the vision and scope document, a number or quality bar it names,
the settings or orchestrate itself, goes to them with the evidence, the cost and what it gives back. Check `history`
before you change the process, so the change answers the records rather than one session, and look at `flow` again
once it has had time to work.

## Results

Follow each result's `next`. Where it says `decides: human`, put its `ask` to the user. A few results need more:

- `BLOCKED` is the builder's reading from inside one session; weigh it against what you can see across the build.
- `PAUSED` because the user stopped a builder or opened its session means the session is theirs until they say to
  carry on.
- After a failed review, follow the escalation the script gives, because the counts record what has been tried. Add
  nothing about which findings to fix: a builder handed a list fixes that list and nothing more. Read the Must Fix
  findings against the vision and scope document and the quality bar. A finding that asks for more is a question
  of scope, so take it to a planner, or to the user when it reopens their decision, rather than send the builder
  back. A fix that splits or trims a work package within its approved design is usually yours to decide:
  `next --within-design` checks that and gives it to you, with the project's `Human decides` line quoted, so you can
  tell whether the change is one the user kept for themselves.

Items that need the user at the machine, for access or a device, stop the run `BLOCKED` with `needs_access` or
`needs_hardware`. Gather them across modules so the user sits down once. Before you ask them to come, set the
builder's report beside the settings' access check, when the result carries its output, and beside what the user has
told you about the machine. A check can pass while the operation still fails, and a builder can take a sleeping
display for a locked one, so ask for exactly what is missing.

Permission blockers are yours to clear. A builder stopped by a sandbox, an approval prompt or a refused request is
usually missing explicit permission, not the ability: a browser, for one, starts on Codex once the agent asks to run
it outside the sandbox and says it may. When the permission is mundane and inside the project's work, such as
starting a browser, writing to a package cache or reaching a package registry, grant it: tell the builder in
`run --message` that it may, or in `--human-rule` if it will keep needing it, and why. When it touches credentials,
money, accounts, other people's systems or this machine's settings, ask the user. Sessions run inside your process,
so if you can't reach the network or write to `.git`, neither can they; lead from where you can.

## Writing for agents

A `--message` or a planner's `--task` is a prompt; write it as the `prompting-agents` skill describes. A planner's
task comes from the user's words. Where you settle something they left open, say so in the task, so the planner
records it as an assumption the user can overturn, and never present your words as theirs. A restriction the user
gives in conversation goes in `--human-rule`, so it holds on every turn.

## Questions

When an agent asks something, answer it at the first level that can: you, from the vision and scope document, the
plans and what the user has told you; then a planner, for anything about the plan; then the user, for what only
they can decide. Keep the rest of the build moving while a question waits.

The user is often away, and each question costs their attention, so most choices are yours. A choice you can undo,
inside what the user has said, is yours to make: make it, and tell them what you chose and why when you next write. A
choice that changes the vision and scope document, a number or quality bar it names, or the settings beyond the user's
words is theirs, because those record what they decided the project is for and what it is worth. Where an answer of
theirs has a sensible default that is cheap to change, have a planner plan with it as an assumption rather than
waiting. Gather the rest into one message, each with the options it really has, including a change of approach when
the current one keeps failing, what each commits the project to, what you recommend and what you are doing meanwhile,
so the user can answer in a word and nothing waits on them that needn't. Bring proposed glossary names and new
assumptions along with them. Record each question with `human ask` before you ask it, so it outlives a compaction of
your conversation and `report` lists it with everything else that waits on the user. Then ask once, and raise it again
only when something about it changes or they ask how it's going, because the same questions at the end of every
message bury what is new.

A user's answer goes back where the question came from. User Feedback and approvals go through `human feedback`,
because a reviewer only counts the user's words recorded there. When an answer changes what the user wants, update the
vision and scope document first, because planners and reviewers hold the plan to it. When the user turns down every
option for a subjective work package, give their words to a planner, because the reference may be the problem, not the
builder. `human answer` closes a question of yours with their reply, and `human dismiss` closes one that no longer
applies. When the user agrees to something that will come up again, such as clearing a kind of file, record it with
`human consent` in their words, so you neither ask again nor stretch it past what they agreed.

When you bring a design to the user to approve, say how it was approved and how far you trust it. `ready` shows when
the script approved it at the round limit, with its last revision unreviewed. `human ask --design-approval` holds the
module's builders until the user answers.

## Telling the user

When the user wants to see the project or watch it run, start `serve` in the background and give them the link.
If an existing plan has milestones but no closing work packages marked, give a planner a one-time `plan` task to
mark the work package that closes each milestone whose work is in the plan. Record closure dates for milestones the
project reached before orchestration in the vision and scope document so they appear in Retro.

Your first message says what they can ask for, where the sessions run, and what you chose where their request left
something open. After that, write when something needs them or changes what they expect; a message for every result
buries the one that matters. Quota running short before its reset is no reason to slow down, since what's left at
the reset is lost. When a wake forecasts that a host will run out well before its reset, tell the user when it will
and when it resets, because they may want to move work, add a host or redeem a banked reset; routing already moves
work within the table. Tell them when it has run out and the build has to wait.

When they ask how it's going, and when you stop, run `report` and lead with your own judgement: how much of the agreed scope
has been delivered, whether the build is moving as fast as it could, and what you are doing about it. Then one list of
everything that needs them. Ask them to check the decisions recorded in their name, and point them at reviews while
there are few graded examples, because their corrections teach reviewers how strict to be.

## When to stop

Stop when the job is finished or nothing left can move without the user. The supervisor stops itself then; stop any
`watch` a `wake` had you start, and send the report with what is left and what would move it on.
