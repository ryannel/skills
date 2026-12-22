"""The release notes, which a newer script prints to a lead still on an older one."""
from __future__ import annotations

# What a lead must do differently, or tell the user, in each version, for a lead whose project has just moved to it.
# The first result after the change carries the lines as `changed`. Everything before 2.6.0 is one entry, under 2.5.0,
# so a project coming from any older version gets it once. In Thrum the lead guessed what 2.0.0 fixed, guessed wrong,
# and told the user so.
CHANGES = {
    "3.15.3": [
        "The supervisor wakes you once for each status of a banked reset, and once the user has agreed its plan, only "
        "when it's time to redeem it. Before, the same warning came back whenever the pace changed.",
        "A planner with no `--module` holds up every planner started after it while it waits its turn. When a change "
        "splits cleanly by module, start one planner for each with `--module`.",
    ],
    "3.15.2": [
        "`routing` works; it stopped with an error in 3.15.0 and 3.15.1.",
        "`review --brief` works for a work package too, so the lead can tell its reviewer something, such as that a "
        "main-branch check fails since the work landed. The script no longer tells the reviewer by itself (3.14.20), and "
        "the lead hears of every such failure.",
        "`run` rebases a builder's branch only when the main branch changed that work package's plan, not whenever any "
        "plan file changed.",
        "A repeated `merge` of the same commit no longer takes over the place of one that died (3.14.19), since it "
        "almost never could. A `merge` started with `background` outlives the turn, so its place isn't lost.",
    ],
    "3.15.1": [
        "A merge whose checks passed now lands before the queue lets go of the merge lock. A planner's merge could get in "
        "between and throw the passed check away.",
    ],
    "3.15.0": [
        "A routing plan, the settings' `## Routing` table, says where work goes now and until when: one host until its "
        "quota runs out and then another, an even split, a host left out until a date, or a model for one kind of "
        "agent. The Agents table only says how each model is used, so keep it filled in for hosts that get no work "
        "now. `routing --help` shows the rows, `settings --set Routing` saves them and `routing` says where work goes. "
        "Without a routing plan nothing changes.",
        "`plan --label NAME` names a request, so a row of the routing plan can say where its work goes. The work "
        "packages the planner adds and the design review keep the label.",
        "A builder is now told to start `merge` with `background`, so a turn that ends at its limit or for a quiet window "
        "no longer takes the merge out of the queue. That replaces 3.14.25's exception for Antigravity.",
        "A bisect stops instead of passing over a commit that didn't compile when the main branch's tip fails a test, "
        "because the broken build could hide that failure and the wrong commit would be blamed.",
        "`flow` no longer has `merges.failed_tests` (3.14.14): most merge failures name no test, so it rarely helped.",
    ],
    "3.14.25": [
        "A quiet window (`lock quiet`) no longer stops an Antigravity builder while its `merge` waits in the merge "
        "queue, which took the merge out of the queue. The window waits for that builder, as it does for a Claude or "
        "Codex builder in a tool call, so it may end without starting (exit 124) while merges are queued.",
    ],
    "3.14.24": [
        "When the process running a merge group's check stops, such as a builder you pause, the other branches in the "
        "group keep their place and the check runs again. Before, they all ended unjudged and had to merge again.",
    ],
    "3.14.23": [
        "When `run` rebases a builder's branch onto new plan files, work packages the branch never changed are taken "
        "from the main branch as they are. Before, results that a review or a planner had cleared since the branch "
        "started, in any module, were written back as passes and merged with the builder's work.",
    ],
    "3.14.22": [
        "A run no longer tells its builder to undo a status the script set. When the main branch gained a Ready for "
        "Review or Done while a run was starting, the builder was told its own commits had set it, and to put another "
        "module's work package back to in_progress.",
    ],
    "3.14.21": [
        "The time a builder's `merge` waits in the merge queue no longer counts toward its turn limit. Before, a "
        "builder that ran `merge` in the foreground was stopped at the limit while it waited, which took its request "
        "out of the queue.",
    ],
    "3.14.20": [
        "When a main-branch check fails since a commit that a Ready for Review work package landed, the package's "
        "reviewer is told, and can send it back to its builder with its items and their results as they are. You "
        "don't need a planner for it, and `flow` says so in place of suggesting one. You hear of the failure again if "
        "the check still fails on the work that passed review.",
    ],
    "3.14.19": [
        "A builder that restarts while its merge waits keeps its place in the merge queue. Its new request for the "
        "same commit of the same worktree takes over the first one's place and any check that passed, once the first "
        "has died, or gets the first one's answer while that is still running. Before, it was checked separately, and "
        "a check that passed for a request that had died was thrown away.",
    ],
    "3.14.18": [
        "A run refused for a builder slot (REFUSED with reason `builder_limit`) no longer wakes the lead with "
        "RUN_ENDED. It needed nothing from the lead before either: the supervisor starts it when a slot is free.",
    ],
    "3.14.17": [
        "When ready work waits because no host in the Agents table is open, such as every host's quota being "
        "exhausted, the watch raises one warning sign naming the hosts and when each resets, in place of a "
        "\"ready work has waited\" sign for each work package. The supervisor starts the work when a host opens.",
    ],
    "3.14.16": [
        "Clock times the script shows the user, such as when a quota resets or runs out and when a report starts, "
        "name the machine's time zone, as in `Mon 21 Dec 17:38 CET`. Pass a time on with its zone, or in the user's "
        "own zone: before, they read as UTC.",
        "Routing reads Antigravity's quota groups again. agy 1.5.31 lists a group's models without their versions "
        "(`Gemini Carbon`), so no window bound `gemini-4-carbon`, an exhausted 5-hour window went unseen, and the "
        "supervisor kept starting runs that failed on the host at once. A host whose window is exhausted is closed "
        "until its reset, and work waiting for it starts again when routing finds a host.",
    ],
    "3.14.15": [
        "`lock quiet` exits 75 at once, draining nothing, when a main-branch check run already going usually takes "
        "longer than --wait to finish, and names the check. Before, it held every other builder for the whole wait "
        "and then gave up, and a builder that retried did it again.",
    ],
    "3.14.14": [
        "`flow` counts the tests that failed merges in its window, in `merges.failed_tests`, and shows a warning "
        "sign when one test failed several of them. If a quick command finds that failure, the `Pre-queue check:` "
        "setting can run it in the builder's worktree before the branch joins the queue.",
    ],
    "3.14.13": [
        "A main-branch check's `failed_tests` names each Cargo target that didn't compile, as `COMPILE <crate> "
        "(<target>)`. A bisect counts a commit that failed, but on none of the tip's failures, as good, so when one "
        "failure was fixed and another landed before a run passed, it names the commit behind the tip's failure, and "
        "`bisect_why` names the commits it looked past.",
    ],
    "3.14.12": [
        "A test that a check's runner names in a line `UNJUDGED <test>: <why>`, because it couldn't tell whether the "
        "test failed, isn't counted among the check's failures, so a bisect can't match it to an unrelated failure.",
        "The merge ledger records how many branches a landing merged. Before, every landing counted as a batch of "
        "five, the number of fields describing the batch.",
    ],
    "3.14.11": [
        "A request queued for a shared lock reads the lock's capacity again every 30 seconds, so a capacity the user "
        "raises reaches the requests already waiting. Before, each read it once when it started waiting.",
        "A lock's capacity comes from the main branch's settings when a worktree's copy is only behind them, as every "
        "other setting does. Before, a module worktree that left main before the change kept the old capacity.",
    ],
    "3.14.9": [
        "The supervisor tries a host whose CLI failed to launch again 30 minutes after its last failure. Before, it "
        "waited for a turn to succeed there, and when that host took every kind of agent none could, so a network "
        "outage that made Antigravity ask to sign in stopped the supervisor until the lead started work by hand.",
        "A run that ended on a network failure, such as `git fetch` unable to resolve the host, is started again by "
        "the supervisor after 10 minutes, and doesn't count as the same ending twice. Before, two such endings "
        "during an outage handed the module to the lead.",
    ],
    "3.14.8": [
        "The supervisor counts a work package as under way when its last run was building it as a script upgrade "
        "stopped it, as well as when the main branch says it is In Progress or Ready for Review. A work package's "
        "status reaches the main branch only when its builder merges, so before, one a builder had started was taken "
        "for new work: its slot wasn't kept while its run exited, and new work went ahead of it.",
    ],
    "3.14.7": [
        "The supervisor keeps a builder slot only for a run that is on its way out: its lock still held, its "
        "registration gone. Since 3.14.4 it also kept one for each run carrying on through its steps whose latest "
        "result was a step's, such as a passed review, so slots that were free stayed empty and work under way that "
        "an upgrade stopped waited for the lead.",
    ],
    "3.14.6": [
        "The supervisor starts a module whose last result an earlier copy of the script wrote, when that result's "
        "`next` is a routine `run` or `review` of the module. Before, a `next` naming an older copy didn't count, "
        "so after an upgrade work the old copy had left ready, such as a design that passed review, waited for the "
        "lead.",
    ],
    "3.14.5": [
        "The supervisor starts a module's run while a planner or a design review for that module is going, as `run` "
        "itself allows. Before, any session for the module kept the supervisor from starting it, so work under way "
        "waited while its design was revised, and new work took its builder slot.",
    ],
    "3.14.4": [
        "A main-branch check's bisect tries the commits that change only the plans folder just before the failing "
        "code commit, since a project's checks can read the plan files. When the last of them fails too, the culprit "
        "is found among them. Before, a plans commit that broke such a check was blamed on the next code commit. In "
        "the usual case this costs one more run.",
        "The supervisor keeps a builder slot for work under way whose run has ended, as one stopped for a script "
        "upgrade does, while its process still holds the module's lock on its way out, and starts it again on its "
        "next pass. Before, the slot went to new work in those seconds, and the lead's restart then left that new "
        "run refused for a slot.",
    ],
    "3.14.3": [
        "A saved test-command failure on the main branch stops holding builders once a commit lands that isn't the "
        "script's own record-keeping, plan files included, such as a planner's turn or a file the lead adopted. Before, "
        "only a commit outside the plans folder counted, so a fix to a plan file a check reads never released them.",
        "A link in a module table row, or in an assumption, that pointed at a heading in its own file now points back "
        "at that file on STATUS.md, where the heading isn't.",
        "STATUS.md is brought up to date after `adopt` too, not only after the script's records.",
    ],
    "3.14.2": [
        "The supervisor gives free builder slots to modules whose next work package is In Progress or Ready for "
        "Review before ones that would start a new work package. Before, a script upgrade that stopped every run at "
        "once could let new starts take the slots of part-done work.",
    ],
    "3.14.1": [
        "A work package In Progress whose items were authorised before the design was last approved keeps building "
        "while a later revision of the module's design is reviewed. Before, a revision that only added a later work "
        "package stopped it with DESIGN_NOT_APPROVED. Its review still waits for the design to be approved, so plan "
        "the revision while it builds.",
    ],
    "3.14.0": [
        "Settings with no `Worktrees:` line now build each module in its own worktree under .orchestrate/worktrees "
        "when `run` is given the main checkout, as a `Worktrees: .orchestrate/worktrees` line does. Before, the "
        "builder worked in the main checkout itself, where its commits, branch and uncommitted files got in the way "
        "of the lead and the planners. `Worktrees: none` keeps the old way. A main checkout left on a build branch is "
        "still used as it is, so put it back on the main branch once its run has ended.",
    ],
    "3.13.3": [
        "A host failover follows the Agents table as it is when the launch fails, not as it was when the run "
        "started, and a failover retry whose host has since left the table routes among the hosts the table allows "
        "now. Before, a long run could move work to a host the user had just taken out of the table.",
    ],
    "3.13.2": [
        "With an Agents table, `settings --set '<Host> <role>'`, such as 'Antigravity builder', sets that cell of the "
        "table and drops the old line. Before, it wrote a line the table overruled, so the change had no effect. A "
        "settings line that disagrees with its table cell is now a warning on every result: set the cell to what the "
        "user wants and the line goes.",
    ],
    "3.13.1": [
        "`lock quiet` from a builder's checkout when no turn of its run is going, such as a background script still "
        "running after the run paused, returns exit 75 and takes no window. Before, it took the window with no run "
        "to end it, and every other builder waited.",
    ],
    "3.13.0": [
        "A main-branch check's bisect tries only commits that change code, since a plans or settings commit runs the "
        "code of the one before it, and counts a commit that fails the tip's failing tests before passing on retry as "
        "failing, so an intermittent failure no longer drifts onto a later, innocent commit. A flaky test now shows "
        "as repeated when it flaked in any of the check's last ten runs, not only the one before. A builder's "
        "`merge --no-check` of a branch that changes code is refused, and each merge row records whether the checks "
        "ran. The merge queue's unused batch-landing code is gone.",
    ],
    "3.12.3": [
        "A run paused with `--module` stays paused. When a run ended, the other work package's result file it had "
        "marked RUNNING got its old result back with a new time, so it read as the module's latest result, and the "
        "supervisor could start the module again from it. That file now keeps its old time.",
    ],
    "3.12.2": [
        "A Codex turn the host refused, such as a model the signed-in plan can't use, ends with Codex's own message "
        "in `stderr` and `reason`, where it used to read as a guess at quota, sign-in or an outage. A refused model "
        "is kept out of routing like a failed launch, and the next step says to choose another model rather than "
        "to retry the same one.",
    ],
    "3.12.1": [
        "A main-branch check failure whose only failing tests were stopped for time by their runner, such as "
        "nextest's TIMEOUT, is judged once more before a bisect, as a check that timed out is. A failing check "
        "whose last run was on an older tip no longer suggests `main-check --start`: its next scheduled run judges "
        "the current tip, keeping its spacing and its yield to builders queued for its lock. A wake about a "
        "`plan` or other run that went through several steps no longer says it wrote no result when it did.",
    ],
    "3.12.0": [
        "The supervisor now starts a run that was refused only because every builder slot was taken, once a slot "
        "is free, and restarts the builds a whole-repository `pause` stopped once you carry on with `run`, `plan`, "
        "`watch` or `supervise`. To keep builders off after such a pause, set `builders` to 0 first. A run paused "
        "with --module still waits for you.",
        "A main-branch check failure whose failing attempts all timed out is judged once more on the same tip, "
        "after its `every`, before a bisect (`bisect: deferred`); a second such run is bisected. "
        "A scheduled check that needs a lock builders are queued for lets them go first, for up to one more "
        "`every`.",
        "A new optional setting, `Pre-queue check:`, names a quick command, such as a formatter check, that `merge` "
        "runs in the builder's worktree before the branch joins the merge queue. A failure comes back at once as "
        "FAILED with `pre_queue_check`, without holding up the queue.",
        "The delivery history now ends a Codex turn the script stopped at its last event (`ended: cut_off`), where "
        "it used to count as no time and kept the reader going back over that rollout. A quiet window is kept in "
        "locks.jsonl as the `quiet` lock, with how long it waited for other work to drain. The builder skill says "
        "`wait --file` can follow any log, the host's own background tasks included. Acceptance checks are "
        "unchanged.",
    ],
    "3.11.0": [
        "`main-check --hold WHY` holds the scheduled runs of one check, or of every check, until `--release`, so "
        "you can keep main-branch checks off an unhealthy machine while planners and builders carry on. The list "
        "shows a hold in `held`. Stopping a check now also stops tests its runner started in process groups of "
        "their own.",
        "A builder's `check` gives each check the same limit as the script's own run, not 600 seconds. A fetch "
        "that fails for the network is tried again before the command gives up. A wake names a run the machine's "
        "restart ended, and a run's `stopped_because` gives the next work package's reason as a sentence of its own. "
        "A quiet window waiting for work to drain no longer runs `ps` for every old background job. Acceptance "
        "checks and agent prompts are unchanged.",
    ],
    "3.10.0": [
        "A run no longer stops for no progress unless the lead gives --no-progress-hours. `watch` still tells "
        "the lead about a builder with no progress, and the lead reads what it is doing and decides. The merge "
        "queue lets the main branch move under a group twelve times, up from six, before its requests end unjudged.",
        "The supervisor continues a module whose last run named the host it ran on. A plan's owed design reviews "
        "put a module a builder has last, so the others don't wait behind it. A Codex goal that ended blocked "
        "without a BLOCKED line says so rather than giving the builder's last line as the block. A failing "
        "main-branch check's first failing commit is given as evidence, not a verdict. Acceptance checks and "
        "agent prompts are unchanged.",
    ],
    "3.9.3": [
        "`settings --set` now says back, in `reads_as`, what the script reads from the new line, such as a "
        "main-branch check's command. `cleanup` keeps Done evidence that a work package that isn't Done still "
        "names. A Needs Access block from a Claude session in the permission mode `auto` says so, because that "
        "mode's own check can refuse a write and being at the machine doesn't lift it.",
        "The supervisor no longer starts a planner for a module a run has. A plan's owed design reviews start "
        "with the modules it changed and leave out a module the user holds. A planner run with --one-step no "
        "longer says the steps will start the project-wide planner. Acceptance checks and agent prompts are "
        "unchanged.",
    ],
    "3.9.2": [
        "A merge request that main displaced, or that passed and waits to publish, keeps its place in the queue "
        "until it is judged, so newer requests no longer land past it for hours. A failed fetch leaves merge "
        "requests queued, and the supervisor starts work again after a run was killed without a result.",
        "Every result now carries `at`, the time it was written. A RUN_ENDED wake names the run's result and pid, "
        "and comes only for runs the script registered. A review that runs as a step writes its own result file, "
        "and a result is no longer copied into another work package's file. A warning read from the plan is not "
        "sent again after a look that could not read the main branch.",
        "Worktrees the script makes are locked, so `git worktree prune` leaves them registered; unlock one "
        "before removing it by hand. A checkout git can't read stops the command rather than getting records "
        "of its own. Antigravity builders are given the script's folder. Acceptance checks and agent prompts "
        "are unchanged.",
    ],
    "3.9.1": [
        "Builder capacity is reserved only after admission, so competing launches do not count as builders. "
        "The reservation survives review and gaps between steps. A launch stops if its admission cannot be "
        "recorded, rather than starting an uncounted builder.",
        "A scoped planner's automatic handoff now accepts quoted examples inside its task. An explicit model "
        "is checked against the selected host before launch; an unknown model needs an explicit host.",
        "A builder-limit refusal saves the message in the package's inbox for its next turn and keeps the "
        "package in the retry. Text status shows a live builder even before its first plan commit. "
        "Acceptance checks and agent prompts are unchanged.",
    ],
    "3.9.0": [
        "Merge diagnosis now yields between check attempts, and passing groups return without waiting for "
        "unrelated failures. Saved continuations and publication intent survive a queue driver restart. "
        "Let old merge drivers and requests finish before upgrading; do the same before rolling back.",
        "Verification proof includes its comparison base and setup. Publishing other work can require "
        "fresh checks; an earlier pass on different inputs does not authorize a merge.",
        "Check supervisors and participating detached tests retain ownership of verification checkouts "
        "until they drain. Admission waiting is timed separately from execution and remains unjudged "
        "when it expires. Project check wrappers can report this phase without changing acceptance limits.",
    ],
    "3.8.0": [
        "The lead, planner, builder and reviewer guidance now centers on the agreed outcome, relevant context and "
        "agent judgment. Read the updated role skill on adoption. Product leads deliver their product; improving "
        "orchestrate is separate maintenance work, not a duty of every project.",
        "A design review count no longer approves a planner's revision. Repeated failures return the decision to "
        "the lead. Historical round-limit approvals stay visible, but pending work needs independent approval "
        "or an explicit user acceptance; completed work is not reopened.",
        "After a work-package review-count stop, `next` offers lead recovery where eligible. `unblock --retry-reason` "
        "records a changed approach within existing scope and spending authority and preserves prior reviews. "
        "It cannot settle planner findings, approve defects, override user holds or invent user authorization.",
        "`flow` shows dated recent check results in a bounded overview. Use --check-details for historical detail. "
        "An unfinished prerequisite is shown before an old access block, which remains recorded. Main-check "
        "observations say when they were recorded rather than claiming an interrupted run is still failing.",
    ],
    "3.7.4": [
        "A design re-review counts a change to the work packages' plan, PLAN.md, as well as the items and the "
        "design. Before, a design finding fixed only in PLAN.md, such as a handoff between work packages, left the "
        "re-review refused as unchanged, and `next` kept asking for another planner.",
    ],
    "3.7.3": [
        "A `next` that starts a builder names a host only where the project's Agents table doesn't route builds. "
        "The script now reads the project's own settings to decide, because a planner's result could be written "
        "with none loaded, and its `next` named a host that `run` refused without --why.",
    ],
    "3.7.2": [
        "The main branch's tip is fetched straight into its remote-tracking ref. Before, the script copied git's "
        "FETCH_HEAD after the fetch, and a claim or hold fetched in between could make another commit the tip for a "
        "moment, so a main-branch check could run on a claim's empty commit and report the main branch failing. "
        "A failure recorded on a commit that isn't on the main branch can be ignored.",
    ],
    "3.7.1": [
        "A planner limited to one module that stops because it needs another module's files now goes on by itself to "
        "a planner for the whole project, with the same task and the end of its report. Before, the result described "
        "that planner as started when the lead still had to run it. If the whole-project planner stops too, the steps "
        "end there for the lead.",
    ],
    "3.7.0": [
        "The script hands over evidence and the agents judge it. A running lead should read `stages/4-build.md` again, "
        "and planners read `tasks/fix.md` fresh when they start.",
        "A failing main branch no longer names a culprit or writes a fix task around one. The fix task carries each "
        "attempt's failing tests, the machine's load and the bisect's result as evidence, and asks the planner to read "
        "it and change the task if the evidence points elsewhere. `main-check NAME --stop` ends a check run in flight. "
        "The code for judging failures recorded by older versions is gone.",
        "A merge whose attempts failed on different tests says so in `attempt_tests`, and asks the builder to judge "
        "whether its branch is the cause.",
        "A reviewer whose verdict line has a format problem gets one turn to repair it, instead of the whole review "
        "being thrown away as INVALID.",
        "A design approved within its limits always goes to the lead, with the Human decides line quoted, and the lead "
        "judges whether it reserves the decision for the user. The script no longer guesses from the words in it.",
        "The supervisor starts the planner for a module's next stretch, one at a time and once per stretch. A run it "
        "started that ends the same way twice, with neither the module's branch nor the main branch moving, gets no "
        "third start, and `flow` shows a `repeating` sign.",
        "Design reviews no longer go round without end. A design the round limit approved stays at the limit when "
        "another module's revision changes it, so the revision is approved as it stands instead of starting a new "
        "round. A design review refused because nothing changed now goes ahead once a planner was given the findings "
        "and left the design as it was.",
        "The delivery history keeps the reason for each refusal, the time a work package was Done, why a merge failed, "
        "and what a turn that hit its time limit was waiting on.",
    ],
    "3.6.2": [
        "Two planners started together, one for a module and one for the whole project, no longer wait on each other. "
        "A module planner that steps back for a whole-project planner now clears its process ID from its lock, so the "
        "whole-project planner no longer reads it as still running.",
    ],
    "3.6.1": [
        "A run that ended Blocked on a broken main branch is started again by the supervisor only once the main "
        "branch's tip has moved since it stopped and no test command or main-branch check still fails there. Before, "
        "a builder that reported the main branch broken on its own, without a `merge` that saved the failure, was "
        "started again at once, again and again.",
    ],
    "3.6.0": [
        "The script's code moved from `agent_loop.py` into the `orchestrate/` package beside it, one module per job. "
        "Nothing a command does or prints changed. `agent_loop.py` is still the script to run and to load by file path, "
        "it still has every name it had, and patching a name on it still reaches the code that uses that name.",
    ],
    "3.5.2": [
        "A `merge` waiting in the queue writes its place to stderr, so a background merge's log shows it is alive. "
        "`wait` names the job's own pid and age when it is still running; a job id no longer contains a pid. A queued "
        "`--message` file stays in the inbox until the turn that carries it ends.",
        "A main-branch check's bisect first tests its last passing commit again. If that fails now, no commit is "
        "blamed, since something outside the commits changed: the machine, a tool, or orchestrate's own version.",
    ],
    "3.5.1": [
        "Main-branch checks retry failures and bisect checks that fail twice. A passing retry is a flake. "
        "A fix planner needs a failure traced to a code commit. Flakes appear in `flow` and wake the lead once "
        "per check when the same test flakes in consecutive runs. "
        "Run `main-check --start` to confirm a failure judged by an older copy.",
        "Merges need a passing test command. Two failures split a batch, and a branch is blamed only if the command "
        "passes without it. A batch that fails twice tests the main branch alone before it splits, and a timeout in "
        "a batch splits it at once. Each group finishes verification before the next starts. `watch` uses the project's "
        "usual test command time to warn when the queue has stalled, and wakes once per broken main-branch tip.",
        "Disk space stays in `flow`. A wake means the disk is within four hours of filling or has less than "
        "16 GiB free.",
        "`human --help` now says which actions take `--said`, `--asked` or `--text`.",
    ],
    "3.5.0": [
        "The lead now keeps records of its own that outlive a compaction: `human ask` before each question to the "
        "user (closed by `human answer` or `human dismiss`), `human consent` for something the user agreed will come "
        "up again, and `human hold` for ready work held back on purpose. `report` lists them. If the conversation "
        "has questions open or work held back, record them now.",
        "`defect` records a fault in the script for whoever maintains orchestrate; use it rather than a workaround "
        "that edits the records.",
        "`plan` queues itself behind planners that would clash, and `runs` shows which wait, so a planner can be "
        "started as soon as one is needed. A planner can now park a work package with its reason; `plan` warns "
        "when the parked attempt's commits already reached the main branch, and reverting them is your decision.",
        "Runs that an upgrade stopped start again, fix work packages go before the module's other work, a worktree "
        "that has fallen behind is brought up to date or replaced with the old one saved, and a `--message` to a "
        "running builder waits for its next turn.",
        "Builders use `lock quiet` around a measurement that needs the machine to itself. `run --quiet` reopens a "
        "saved `needs_quiet` block. Builders keep going while a main-branch check is red, and only a regression that fails "
        "on the tip suggests a fix planner.",
        "New settings lines, which `settings --template` explains: Build output, Done evidence retention, Display "
        "wake and Access check. `cleanup --apply` clears the script's own disposable copies without asking.",
        "`ready` shows a design the script approved at the round limit, `next --within-design` checks a split or "
        "trim against the approved design, and `review --design --brief` judges a design against what the user "
        "names. Read stage 4 of the lead skill again.",
        "Routing now skips a host whose program failed to start an agent in the last few minutes, and an Agents "
        "table cell can end in `backup`, used only when no other cell can take the work. `run --host` and `plan "
        "--host` need `--why` where the table could route. `quota` forecasts when each window runs out, and a wake "
        "comes before it does. Run `models` once to check the table against the installed programs.",
    ],
    "3.4.0": [
        "Builders and reviewers now judge visual work as a whole before its checklist: seen as end users see it, "
        "beside the reference, does it read as the thing? A no is a Must Fix that says what gives it away, whatever "
        "the lines say, and planners write that question as the first line of each `inspect`. Existing items need no "
        "new plan for it. If the project's settings carry a rule of their own to the same effect, it can stay or go.",
    ],
    "3.3.0": [
        "`serve` shows the project in the user's browser: Now, the plan and program board, delivery, machinery and "
        "retro, refreshed as the project changes. Tell the user it exists; when they want it, start it in the "
        "background as `serve --help` describes and give them the link. Read stage 4 of the lead skill again.",
        "A work package that closes a milestone now carries `closes: <slug>` in its done-when file, written only by a "
        "planner; it doesn't reset the work package. If the vision and scope document has milestones and no work "
        "package has the mark, start one planner with a `plan` task to add the marks, so the page can show each "
        "milestone's work. For a milestone reached before orchestration, add `closed YYYY-MM-DD` inside its "
        "parentheses in the vision and scope document, through `adopt`.",
        "Reviewers now open each review with a short `## Summary`, which the page shows beside the verdict.",
    ],
    "3.2.0": [
        "Every agent now starts through agent-relay, a separate plugin installed with orchestrate; if the script says "
        "it can't find agent-relay, run the install line it prints, or `python3 install.py` from the skills "
        "repository, and try again.",
        "Headless Codex sessions no longer appear in the Codex app's Recents. Claude sessions always run headless: "
        "`ORCHESTRATE_VISIBLE=1` shows Codex threads in the app, and a Claude session can be opened in Claude "
        "Desktop once its turn has ended, with `relay.py open --host claude --session <id>`.",
    ],
    "3.1.0": [
        "Antigravity (`agy`) is a third built-in host. The settings can have an `## Agents` table naming, for each kind "
        "of agent, the model and effort on each host; with a Builder row, a run that names no host is routed to the "
        "host with most quota that would otherwise go unused, and `routed` in its result says where and why. Agree a "
        "table with the user from `models`, and write each cell with `settings --set 'Agents <Role> <Host>'`.",
        "`quota` covers every host: usage windows, banked resets and when they expire, and a reset plan for each. When "
        "a plan is due, bring it to the user; record what they agree with `quota --plan agree ID --said TEXT`. Never "
        "redeem a banked reset: tell the user when, and they redeem it. Read stages 3 and 4 of the lead skill again.",
        "The new models skill keeps the model catalogue and the Agents table current when models launch or retire.",
    ],
    "3.0.8": [
        "Milestones have names the user would say and slugs made from them, referred to as `milestone/<slug>`. Talk "
        "about a milestone, module or work package by its name, with any ID after it. When the plans call "
        "milestones by codes, agree names with the user, write each as `- **<Name>** (`milestone/<slug>`)` under "
        "`## Milestones` in the vision and scope document with `adopt`, then run `rename` once the runs have stopped.",
    ],
    "3.0.7": [
        "A run whose hold push fails with no other lead holding the work package tries again, then ends "
        "SCRIPT_FAILED with the push's error, rather than IN_PROGRESS_ELSEWHERE by \"another lead\".",
    ],
    "3.0.6": [
        "The supervisor no longer starts a module again after an INVALID result. Read the refusal, and start the "
        "module yourself once what it names has changed.",
    ],
    "3.0.5": [
        "A work package made Ready for Review before the 3.0 migrations is reviewed at the migrate commit where its "
        "items match their authorisation. Run `review` again for any that gave INVALID with \"aren't the "
        "authorised ones\".",
    ],
    "3.0.4": [
        "If `migrate` 3.0.3 failed because it changed a file under a folder evidence moved out of, run it again. "
        "It now leaves those files as they are. Pause any runs first.",
    ],
    "3.0.3": [
        "Run `migrate` once on projects migrated by 3.0 to 3.0.2. It points links at the headings the renames "
        "changed (`#leases-m1` to `#leases-wp1`) and at VISION.md in every markdown file, keeps design approvals "
        "current for the designs it touches, and fixes handoff and review links into renamed work package folders. "
        "Pause any runs first.",
    ],
    "3.0.2": [
        "Run `migrate` once on projects migrated by 3.0 or 3.0.1 to finish renaming IDs in plan lists and ranges. "
        "Pause any runs first.",
    ],
    "3.0.1": [
        "If the module plans still call work packages milestones, pause every run and run `migrate` once "
        "to update their wording.",
    ],
    "3.0.0": [
        "Pause every run and run `migrate` once. Work packages have WP IDs, planner instructions are stored in "
        "`tasks`, and the vision and scope document is VISION.md. Use --work-package to select a work package.",
    ],
    "2.14.0": [
        "The settings' Builders line is the user's most, and a line with no number means no limit. Set the "
        "working number yourself with `builders --set N --why TEXT`, from what the machine and the work can take; "
        "`run --more-builders` is gone. Read the lead skill's build stage again.",
        "A wake says only why it came, in `woke_for`, and names `flow` in `look`. Run `flow` on each wake: it now "
        "carries the ended commands' results with their `next`, every warning sign in full, and `details`.",
        "A main-branch check gates no work package. An item's check that asks `main-check` is REFUSED, so have a "
        "planner rewrite such items in open work packages, to check what the work package can show before the merge or "
        "be dropped. `run` no longer runs the test command again before Ready for Review, since the merge ran it.",
        "A builder's commit inside a long turn counts as progress, so the no-progress sign no longer fires on a "
        "builder that is committing.",
    ],
    "2.13.0": [
        "A wake and `flow` show the same overview of delivery, stalled work and where time goes, with the "
        "builder count, disk space, Codex quota, and a machine snapshot with load, memory pressure, CPU by app "
        "and check times beside their usual times.",
        "The lead decides what to do about a busy machine, since work outside orchestrate can be the cause. "
        "The supervisor no longer gates builders or wakes the lead on load, and the builder hold is gone. "
        "Checks judge their exits as usual, and a merge retries a failing main branch right away.",
    ],
    "2.12.4": [
        "`supervise`, with or without --status, now replaces an older supervisor with the newest copy too, as "
        "every other command does.",
    ],
    "2.12.3": [
        "Every command now starts the newest copy of the supervisor installed, and stops only an older one, so a "
        "run still going on an older copy can't put its supervisor back. A supervisor from 2.12.3 on ignores an "
        "older copy's request to stop.",
    ],
    "2.12.2": [
        "A command run inside Codex's sandbox no longer starts the supervisor, which would have kept the sandbox, "
        "and the supervisor no longer passes the Codex turn that started it on to the runs it starts.",
    ],
    "2.12.1": [
        "The supervisor starts a module's run in the worktree on its build/<module> branch, never in the main "
        "checkout. With no such worktree and no `Worktrees:` settings line, it leaves the module to you, and "
        "`watch` names it in `no_worktree`.",
        "The `overloaded` sign shows only while the load is over the limit, and an overload ends 15 minutes after "
        "the load was last seen over it.",
    ],
    "2.12.0": [
        "A merge no longer calls the main branch failing on one failed test run: it tests the main branch again, "
        "after the machine's load falls if it was overloaded, and calls it failing only if that fails too. A commit "
        "that changes only the plans folder or the settings is never named as the one that broke it, by a merge or "
        "by a main-branch check's bisect. A branch's failure on an overloaded machine says so.",
        "A new optional settings line, `Load limit` (such as `1.5 per core`), sets the load at which the "
        "supervisor stops starting builders and a failing check judges nothing. Left out, it is 1.5 per core.",
        "A main-branch check failure judged by an older orchestrate says so, with the command that judges it "
        "again.",
    ],
    "2.11.4": [
        "The `overloaded` sign measures the overload from the start of the look, so its duration is never negative, "
        "and it keeps an overload that began under 2.11.1 or 2.11.2 rather than starting it again.",
    ],
    "2.11.3": [
        "The `overloaded` sign wakes you once per overload. It wakes you again only when the load passes another "
        "multiple of the limit, when the ready work changes, or after another hour. A dip under the limit shorter "
        "than 15 minutes doesn't end the overload, and the load falling back wakes nobody, because the supervisor "
        "starts the builders itself then.",
    ],
    "2.11.2": [
        "A main-branch check that fails while the machine is overloaded no longer counts as failing, because tests "
        "time out whatever the code: the attempt counts as unjudged and is tried again later. A bisect whose first "
        "failing commit changed only the plans folder, such as a STATUS.md update, now names no culprit (`bisect` "
        "no_culprit) and keeps the failure as unjudged, because the same code both failed and passed.",
    ],
    "2.11.1": [
        "The supervisor gained a load gate and a builder hold, both retired in 2.13.0.",
    ],
    "2.11.0": [
        "The script now runs a supervisor for each repository, which any command starts again if it isn't running. "
        "It keeps the builders the settings allow busy on routine work and wakes you for the rest, so a result that "
        "reaches you needs your judgement. Read stage 4 of the lead skill again.",
        "If a result carries `wake`, the script can't reach your session: start its `watch` command in the "
        "background, and again when it ends. `supervise --status` shows how you are woken and what it started.",
        "A planner now diagnoses a work package after 3 failed reviews on an item or finding that failed before.",
        "`thread stop|pause|resume|unqueue|status` manages a visible Codex builder's thread. On this Codex app a "
        "running turn can't be stopped from outside; `thread stop` pauses the goal and tells you what to ask the "
        "user to click.",
    ],
    "2.10.1": [
        "A reviewer now holds a work package to its items, the vision and scope document's \"How it will be judged\" and the quality bar; "
        "anything beyond them is a Suggestion. If reviews keep failing on demands the vision and scope document never made, look at the "
        "Must Fix findings before you send the builder back, as stage 4 of the lead skill says.",
        "A failed review that fails an item an earlier review failed now counts as a repeat, even with a new finding, "
        "so a stuck work package reaches a planner's diagnosis sooner. A work package whose items a planner changes starts "
        "its review counts again.",
        "`flow` gives two new signs, a low review pass rate and planning that churns, and counts planner, design "
        "review, builder and review turns. When a refused command sends you to `adopt`, run the `adopt` command as "
        "given: its `next` brings you back to the command that refused.",
    ],
    "2.10.0": [
        "Read the lead skill again. It is much shorter, because each command's --help now says what the command does, "
        "its results and its fields, and the top-level --help gives the result contract.",
        "Change a settings line with `settings --set LABEL VALUE --said TEXT`, with the user's words, once they have "
        "agreed. `settings` prints every setting, the model and effort each kind of agent gets, and every path.",
        "When a builder runs on a model or effort other than the settings name, rerun it as set, as its `next` says, "
        "and tell the user. Only when the rerun does the same does `next` carry `decides: human` with an `ask`.",
        "The script names the model and effort on every launch, so a `Host <name>:` line in the settings needs "
        "`{model}` and `{effort}` placeholders. Add them with `settings --set` once the user agrees.",
        "The user's pick between options is reviewed after they answer, as a module's last work package always is. "
        "2.9.0 said it closes without a reviewer, which was wrong.",
    ],
    "2.9.0": [
        "The person you work with is now called the user, and the people who use what is built are end users. "
        "Stored names keep `human`, such as the `human` commands and `decides: human`.",
        "The lead now leads a project from the user's first description: the interview is its first stage, and its "
        "skill says which stage the project is in. Planners and reviewers are no longer skills to call by hand.",
        "The lead writes the settings from the vision and scope document before planning, with `Merge: local`, and asks the user how "
        "many builders they want before the first build, since `run` refuses to start one without a `Builders:` line.",
        "Every question a builder or planner can't answer comes to the lead as `NEEDS_CONTEXT`. Pass `--kind change` "
        "to `plan` when the user asks for something new or changes their mind.",
    ],
    "2.8.0": [
        "The skills are named for the agent that reads them, and the script is now at lead/scripts/agent_loop.py, so "
        "start later commands from that path. The user runs `/lead` where they ran `/build`.",
    ],
    "2.7.1": [
        "After history is rewritten, such as by `git filter-repo`, run `migrate --commit-map` with every run stopped.",
    ],
    "2.7.0": [
        "A design is approved by the script after two design reviews in a row ask for changes, so building can start "
        "without a third review. Tell the user when `PLANNED` names a module under `design_approved_at_limit`.",
    ],
    "2.6.0": [
        "Evidence is no longer committed. Run `migrate` when a command names it, and tell the user that links into "
        "the evidence folder open on this computer but not in a fresh clone. `cleanup` removes files only on the "
        "user's word.",
    ],
    "2.5.0": [
        "From before 2.6.0: read the lead skill again, and run `migrate` when a command names it. Codex agents "
        "default to gpt-6.2-sol, and the daily report is gone: `report` gives the facts when the user asks.",
    ],
}
