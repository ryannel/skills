"""The help texts: the usage, the examples, the routine steps and each command's help."""
from __future__ import annotations

import subprocess

from orchestrate import terms
from orchestrate import helpers
from orchestrate import runtime
from orchestrate import lock_rules
from orchestrate import settings
from orchestrate.plans import record_file
from orchestrate import quiet_window
from orchestrate import building
from orchestrate.merge import checkouts
from orchestrate import main_branch_checks
from orchestrate import status_md
from orchestrate.merge import landing
from orchestrate import watch
from orchestrate import reports
from orchestrate import supervisor


def help_text(*command: str) -> str:
    """What `<command> --help` prints. It is asked once per binary, because the script checks a flag on every turn
    and the binary doesn't change while the script runs."""
    if command not in runtime._HELP:
        try:
            runtime._HELP[command] = subprocess.run([*command, "--help"], capture_output=True, text=True).stdout
        except OSError:
            runtime._HELP[command] = ""
    return runtime._HELP[command]


ROUTINE_STEPS = f"""\
Routine steps. Without --one-step, `run` and `plan` carry on through the steps the process makes routine, each run
as a command of its own with --one-step, and end with the last one's result plus `steps_run` (each step and its
result) and `stopped_because`. After `run`: the review of a work package that reached Ready for Review, the builder
again after a failed review that the counts send back to it, the module's next work package after a pass, and a
planner revision each time the design review asks for changes, then the run again. After `plan`: the design review
of each module the plan left owed one, and a planner revision each time a design review asks for changes. After
{record_file.DESIGN_REVIEW_ROUNDS} design reviews in a row ask for changes, continuation returns to the lead with the
findings and `decides: lead`. The lead can choose a supported revision or review without asking the user unless a
reserved decision is needed. A count never approves a design. They stop at anything else: a `next`
the lead or user decides or with an `ask`, Blocked, a diagnosis or another escalation, HOST_FAILED, KEPT, PAUSED or a stop
signal, a finished module, a next work package that can't start, a failing main-branch check, a newer copy of the
script, or any `next` that isn't a plain command for the step. When the steps went on to another module, the result
file of the module the command started on keeps that module's last step, with `continued_in` naming the file that
holds the command's last result.
"""

COMMAND_HELP = {  # each command's --help, after its flags: what it does, its results and its fields
    "run": f"""\
run   --module CORE --worktree PATH [--host H --why TEXT] [--model M] [--effort E] [--work-package WP2] [--fresh]
      [--message TEXT] [--human-rule TEXT]... [--clear-human-rules] [--no-progress-hours 4] [--no-design-review]
      [--review-host H] [--checks-only] [--one-step] [--quiet]
      With a `Worktrees:` setting, a PATH on the main branch (the main checkout) means the module's own worktree:
      the one already on build/<module>, or a new one the script makes in the `Worktrees:` folder from the main
      branch's tip. The result's `worktree` field names it, and the run's later commands use it. Any other PATH is
      used as it is.
      REFUSED, starting nothing, while the settings have no Builders line; its `next` (decides: human)
      asks the user how they want the agents to work, and saves the answer with `settings --set Builders`. Otherwise it starts (or resumes) a builder session on the
      module's next work package and drives it one turn at a time until:
      When its Agents table row can route, an explicit --host needs --why. Saved commands from older versions
      route using the table where available. `flow` keeps the reason for an explicit pin. A pin yields to
      another available cell if its launch is unavailable. A chained run follows an eligible host failover itself.
      READY_FOR_REVIEW  the script's own checks passed on the merged tip, and it set the work package Ready for
                    Review, or Done when no review is owed (`review` says which). `commit` is the builder's commit
                    and `checked` the tip the checks ran on. `next` is the review on the review host, or, with no
                    review owed, `run` for the next work package.
      BLOCKED       the work package can't move until someone steps in. The result carries `reason` and `blocked`
                    ({{reason, items?, what}}). The reason is the one the builder's last line named (`BLOCKED
                    needs_access: ...`); with none, items that need someone decide it once every other item passes,
                    and otherwise it is needs_context (also the reason for a builder's `NEEDS_CONTEXT: ...` ending). A
                    run that isn't visible stops BLOCKED needs_access or needs_hardware once only such items are
                    open, and its `next` is the same `run` with ORCHESTRATE_VISIBLE=1, for when the user is at the
                    machine; a visible run on a work package blocked that way unblocks it and builds.
      --quiet reopens a work package with a saved needs_quiet block. The builder uses `lock quiet` to take a
      quiet window around each measurement. A done-when entry with "alone": true gives the builder the same
      instruction. Old commands with --quiet-max still run. The project hold limit now applies to each
      measurement. A configured display wake and access check run before
      needs_access is accepted. A passing probe changes a visible session's report to needs_context. A headless
      session keeps its visible-session next step and reports the probe under access_probe.
      CHECKS_FAILED the builder said DONE (or its goal completed) three times without the work holding up. Its
                    `next`, as STALLED's and NO_PROGRESS_FOR_HOURS's, starts the builder again with --fresh and the
                    reasons in --message, with a planner's task as `alternative`; when the builder said an item
                    can't be met, the planner's task comes first.
      A checkout without tracked edits can fast-forward if Git can keep its untracked files. When new items or
      a preceding work package require a fresh checkout, earlier work stays on its branch. This also happens
      when the next work package starts after a Parked one with unmerged work, including untracked files. The
      builder gets the locations for its work package, and `worktree.saved` lists the saved checkouts and heads.
      An explicit --message can answer a block and requeue the work package. The user's feedback and a block for
      too many failed reviews cannot be cleared with a message. `next` identifies whether a lead recovery via
      `unblock --retry-reason` is available or a user decision through `human` is needed.
      INVALID       the done-when file is malformed, or something outside the builder's fields changed
      NEEDS_REVIEW  the module's next work package is Ready for Review and waiting for its review
      WAITING       Parked work is skipped. When the current plan, an owed design review or a rename changes what
                    the builder can do, `continue_run` means the run yielded between turns and will pick up again.
                    `reason` on_dependency: the next work package depends on work packages in other modules that aren't
                    Done yet (`depends_on` lists them). `reason` for_diagnosis: it failed review
                    {terms.REPEATS_TO_DIAGNOSE} times on an item or finding that failed before, or {terms.FAILED_REVIEWS_TO_DIAGNOSE} times in all,
                    or a reviewer marked a finding for a planner (`cause` says which); `next` is the planner's task,
                    and no builder starts on it until the planner has changed its definitions or kept them.
                    `reason` for_planning: every work package in the done-when file is Done, and the plan names more
                    (`later` lists them) with no items yet; `next` is the planner's task.
      DESIGN_NOT_APPROVED
                    the module's design hasn't passed a design review (or changed since it did). Unless
                    --no-design-review, `run` first runs that review itself and on DESIGN OK goes on to build.
                    It uses the Design reviewer row when configured, or the review host as described by `review`.
                    With --one-step, any other outcome stops here with the review's result under `design_review`;
                    without it, DESIGN CHANGES goes on through the routine steps below. After DESIGN OK, every
                    later result of the run carries `design_review`, so the review's cost shows with the build's.
      FINISHED      the module has nothing left
      IN_PROGRESS_ELSEWHERE
                    another lead or run holds this module or work package; `by` and `holder` say which.
                    With `message_queued`, the message is queued for the next turn on the named work package,
                    even if the session changes. If this run ends first, its result lists the message file in
                    `pending_messages`. The message waits for another turn on that package and cannot clear a block.
                    Its file stays in the inbox until the turn that carries it ends.
                    `unapplied_flags` names options that need a new run, such as --fresh or --human-rule.
                    Retry the full command once the active run stops. A refusal to queue exits 1.
      NO_PROGRESS_FOR_HOURS
                    no new passing item, and no commit of the builder's own outside the plans folder, for
                    --no-progress-hours. Only a run given that flag stops this way; without it the run goes on,
                    and `watch` tells the lead about the quiet builder, who decides
      STALLED       {building.STALL_TURNS} turns in a row changed nothing and reported nothing
      HOST_FAILED   no configured host can take the launch, a CLI failed (for example quota, sign-in or outage),
                    two turns failed, or the goal is usage- or budget-limited. `routed.others` explains skipped
                    hosts. A temporary outage gets a retry in the builder's session. `routing_unavailable` means
                    the script stopped for availability. Quota can recover automatically. For a CLI that still fails,
                    fix it and retry manually, or wait for another successful turn to reopen it.
                    `host_failover` means the script selected the alternate in `next`
      SCRIPT_FAILED the script couldn't do a step of its own, such as fetching the main branch's tip or making
                    its checkout; `reason` says which
      WRONG_MODEL_OR_EFFORT
                    a turn ran on a model or effort other than the named ones (`mismatches`). Its `next` runs the
                    builder again as set, in a new session, which the lead does and tells the user; when the rerun
                    does the same, `next` has `decides: human` and an `ask`.
      PAUSED        `pause` stopped it, the user stopped it or has it open in the app, or the Codex goal is
                    paused; `run` again carries on
      A run on the same work package resumes its session (with --message as the first prompt, such as a pointer to
      the review) unless --fresh is given, the host, model or effort changed, or the session is over
      {building.NEW_SESSION_AT:.0%} full (`fresh_because` says why). A new work package starts a new session. --work-package only
      confirms which work package you expect; it never skips one that comes first. `goal` says whether a resumed turn
      restated the goal, and `constraints_missing` names settings lines that were empty. A result line's `usage` is
      the session's running total; `cost --help` says how usage is counted.
      --checks-only starts no agent: it runs the script's checks on a work package whose work is merged with every item
      passing, and prints READY_FOR_REVIEW, or CHECKS_FAILED with `reasons`. A builder in a chat with no lead uses it.
      A builder-limit refusal keeps --message in the named package's inbox and lists it in pending_messages.
      Its retry keeps the package selection; the next builder turn reads the message once.
      Every result that stops short of building carries `next`. A `run` or `review` in a `next` keeps the hosts of
      the module's last run. When plan files are uncommitted or not merged, the result names them under
      `unmerged_plans` and `next` is `adopt`, with what would have come next under `then`. A project with no
      ORCHESTRATE.md gives INVALID with `next` naming `plan`. `warnings` are the launch's loader checks (an AGENTS.md
      that Claude won't read, a skill not installed where the host finds skills by name); they never stop a run.

""" + ROUTINE_STEPS,
    "review": """\
review --module CORE (--work-package WP2|design | --design) --worktree PATH [--brief TEXT] [--commit SHA] [--host H] [--model M] [--effort E]
      --kind design also selects a design review. --brief gives its product criteria, such as a reference and
      what the product must do well. For a work package it tells the reviewer something to judge the work by, such as a
      main-branch check that fails since a commit of it landed. A design review waits for a running builder to finish its turn.
      When a Must Fix cites another module's plan files, the revision runs project-wide unless --one-step was given.
      --kind work-package selects a work package review and takes --work-package ID.
      Runs a fresh reviewer in a clean checkout of the commit that is Ready for Review (by default the one its
      record names), or of the main branch's tip for --work-package design, then checks what it did: only the review
      file and the reviewer's own fields changed, and the verdicts agree with its last line. If all holds, the script
      merges the verdicts and the record, sets failed items back to open, and records the verdict. The review and
      its captures (<evidence>/<MODULE>/<work package>-review/) stay in the working folder; an earlier review is kept
      beside the new one as <work package>-review-N.md, and a second design review keeps the first as
      design-review-N.md.
      With an Agents table row, reviews route among its available cells. `Review host: other` prefers a different
      primary host from the author when one can take the review. With no row or --host, a review uses the settings'
      `Review host` (`other` means the host that built the work package
      swapped, or for a design review the host of the planner turn that wrote the plan swapped, else the settings'
      default host swapped).
      REVIEWED, with `next` the command that comes next: after a pass, the next ready work package or "finished"; after
        DESIGN CHANGES, the planner's revision with `findings`; after a failed work package review, what the counts call
        for. `failed_reviews` counts the failed reviews since the counts last started again (`next --help` says when),
        `failed_reviews_with_repeat` those that failed an item an earlier review failed (`repeated_items` names
        them) or repeated an earlier finding (`repeated` names those findings), and
        `escalation` (same_builder, new_builder_session, diagnosis, too_many_failed_reviews) says what they call
        for; `next --help` gives the counts.
      BLOCKED, with `reason` needs_access: the reviewer couldn't reach the product. Nothing merged, no review counted,
        and the work package stays Ready for Review. The headless review's `next` opens a visible session. A
        passing access probe on a visible review gives needs_context so the lead can investigate the operation.
      INVALID (nothing merged), or the host's HOST_FAILED, SCRIPT_FAILED, WRONG_MODEL_OR_EFFORT or PAUSED, as `run
      --help` describes them.
""",
    "plan": """\
plan  --worktree PATH --task TEXT [--kind KIND] [--module CORE] [--host H --why TEXT] [--model M] [--effort high] [--one-step]
      Runs a fresh planner in the script's own checkout of the main branch's tip, so --worktree only names the
      repository and the lead's worktree is left as it is; a first plan, before ORCHESTRATE.md exists, runs in
      --worktree itself, which must be clean. A planner with no --module runs alone; planners limited to different
      modules run side by side. One whose scope clashes with a running planner waits for it (listed in `runs` with
      `waiting_for`), in the order they were started, then plans from the tip the first one merged. Planners started after
      a waiting one with no --module wait behind it, whatever their module.
      The Planner row takes precedence over `Planner host`. When the row can route, --host needs --why, recorded
      in `flow`. An unavailable pinned host yields to another available cell. A chained plan retries a host failure
      on an available host when the script can preserve the failed attempt's files.
      The planner's last line must be `PLANNED`, after changing files, else it is nudged with what's missing, at
      most twice. Then the script checks its done-when files, commits and merges what it left uncommitted (outside
      the plans folder too, except record files), and authorises the new definitions, resetting proof on
      work packages whose definitions changed. Results:
      PLANNED       `files` lists what it changed, `design_review_owed` the modules whose design review is now
                    owed, `assumptions` the `Assumption:` lines per module, and `replanned` each work package owed a
                    diagnosis whose definitions changed, and `removed` the modules it dropped. Every work package
                    whose items changed has its failed-review counts start again, owed a diagnosis or not; one that
                    had its diagnosis keeps that count. `next` is the owed design review, or `ready`. After a first
                    plan (`first_plan`), with no `Builders:` line yet, `next` is `settings --set Builders` with `decides: human`, and `then`
                    runs the first module, whose design `run` reviews before building.
                    A planner may drop a whole module, its folder with its record and its row in the module table,
                    while none of its work packages has started and no other module depends on it.
      KEPT          the planner ended `KEEP <MODULE> <work package>: builder|reviewer|human: <why>`. Naming the builder
                    for a work package Blocked with Needs Dependency or Needs Context lifts the block (`unblocked`),
                    with `run` as `next`.
      BLOCKED, NEEDS_CONTEXT or UNFINISHED
                    nothing merges; the files it changed are listed under `set_aside` and kept in `stash` (any
                    commits on `branch`). `next` gives a planner the same task again, with how the last turn ended
                    and, after BLOCKED or NEEDS_CONTEXT, a placeholder for the answer.
      PLAN_NOT_MERGED
                    the planner finished but its files couldn't merge; they are set aside the same way, and `next`
                    gives a planner the task again. A plan kept on a branch because the main branch failed its test
                    command on its own merges later with `plan --merge-kept <branch>`.
      INVALID       the plan files have problems, the planner committed, or a record file changed on the tip
                    without the script during the turn; `next` says who acts. A planner that deleted the record of a
                    module that has started work is refused, and `next` gives a planner the task again with how to
                    leave the module out instead.
      SCRIPT_FAILED in a repository with no commits, before any planner turn, with `next` giving the first commit.
      REFUSED       `unmerged_plans`: ORCHESTRATE.md or plan files in --worktree aren't on the main branch yet, so a
                    planner would plan without them; `next` is `adopt --then` with this plan command, which adopt
                    gives back as its own `next`. Every `next` that gives a planner the task again keeps the
                    flags given here (--kind, --host, --model, --effort, --turn-timeout-hours, --one-step).
      A clean main checkout that's behind its upstream is fast-forwarded before the planner starts.
      The prompt lists work packages being built within the planner's scope. Their items are left alone unless the
      task calls for changing them, which causes the builder to yield. When the planner parks a work package,
      `warnings` lists any identified commits from it that already reached the main branch.
      `report` keeps the end of the planner's message, where the user's decisions go. The whole task is kept in the
      plan commit's body and in each module's record file under `tasks`, which design reviews are pointed at.
      `pause` doesn't reach a waiting planner, but stopping its process does (PAUSED). Without --one-step, plan
      carries on through the routine steps that `run --help` describes.
""",
    "merge": """\
merge --worktree PATH [--no-check]
      Merges the worktree's commits: rebases them onto the main branch's tip, runs the test command, then pushes
      (Merge: push) or fast-forwards the local branch (Merge: local). Builders use this. Start each commit's
      subject with `<MODULE> <work package>:` (for example `ENGINE WP3: ...`), because the script reads it to find
      whose commit broke the main branch during a scheduled check. Branches waiting at the same time can merge
      as one batch. A passing batch lands, and a batch that fails twice is split to find what can land.
      With a `Pre-queue check:` setting, that command runs first in this worktree, and a failure is FAILED with
      `pre_queue_check` (its result and output) before the branch joins the merge queue. --no-check skips it too,
      and is refused in a builder's session when the branch changes code (anything but the plans folder and the
      settings file).
      MERGED, with `batch` (the branches merged, in order, and this one's place); the worktree moves to the merged
      tip, and a MERGED outside a run names `run --checks-only` in `next`.
      With `flaky`, the test command passed on retry. `failed_tests` lists the test names the command reported, and each Cargo target that didn't compile.
      FAILED, with `detail` saying what to fix (and `conflicts` naming files that conflicted). It refuses commits
      that set a work package's status to ready_for_review or done, which only the script sets, and a branch whose
      work package's definitions a planner has changed since it started. When the main branch fails the test command
      on its own, the result carries `main_broken` with the commit tested and a `next` for the lead.
      Scheduled main-branch checks can identify the first failing commit.
      The command must fail twice with a branch and pass without it to blame the branch. Each test command can
      run for up to one hour, and a timeout counts as a failure. Waiting one hour for the test command's lock
      ends verification for that request without blaming the branch. A check command that reports admission
      waiting gets a separate bounded wait allowance; waiting is unjudged if exhausted, never a test failure.
      Failure diagnosis yields after each check attempt so other waiting work can progress. Passing groups land
      promptly, and their durable results survive a driver restart. Repeated changes to main can exhaust the
      freshness budget and return FAILED with an unjudged explanation; no branch is blamed without its evidence.
      `watch` warns when the queue has gone too long without a landing or a durable rejection.
      Before upgrading from a pre-3.9 queue driver, drain its requests. Do not mix drivers across queue formats.
      The items' checks don't run here. `merge` refuses to run in a plan or review session.
""",
    "ready": """\
ready [--worktree PATH]       READY: what each module's next work package is waiting for, read at the main branch's tip. Each
      `can_start` entry carries its `run` command in `next`, and the top-level `next` is the first one's; the lead
      starts as many as the Builders count allows. Parked work packages are listed in `parked` and skipped in
      build order. A planner sets `status: parked` with a `park_reason` or returns it to the queue.
      When nothing is ready, `next` is the most useful other command. A work package Waiting for a re-plan or diagnosis, or Blocked with too many
      failed reviews, carries its own `next` (the planner's or the user's command), never as ready. `plan_ahead`
      lists the module table's modules with no plan yet whose Needs are all planned, in build order, each with
      the `plan` command in its `next`. It names unmerged plan files (`unmerged_plans`) as `run` does, and
      `settings_differ` when ORCHESTRATE.md here differs from the tip's. With no ORCHESTRATE.md it gives `unplanned`
      and `next` naming `plan`, or, when the main branch's tip does have one, `behind` and `next` naming the merge
      that brings this worktree up to it.
      The groups: can_start; in_progress_elsewhere (another run holds it); ready_for_review;
      design_not_approved (a design, or work packages added to an approved one, waiting for a design review);
      waiting, with a `reason`: on_dependency (an unmet depends_on), for_planning (the plan names more work packages
      with no items yet, listed in `later`) or for_diagnosis (with a `cause`); blocked, with a `reason` and who
      unblocks it: needs_human_feedback (the user's reply, through `human feedback`), needs_access (a visible run
      with the user at the machine), needs_hardware (a run with the device connected), needs_context (the lead
      supplies the fact, `run --message`), needs_dependency (a planner adds the missing piece) or
      too_many_failed_reviews (a lead recovery when eligible, otherwise a user decision); finished (every work package Done); and invalid (a done-when file
      the script can't read, or one changed by an agent that may not change it).
      Work held on purpose is under waiting, with the reason. `design_approval` names a current approval made
      by the round limit and gives the unreviewed planning revision (the design hash for older records).
""",
    "adopt": """\
adopt [--worktree PATH] [--message TEXT] [--then COMMAND] [PLAN FILE]...
      Commits plan files that are uncommitted, or committed here but not merged, and merges them through a clean
      checkout of the tip, so nothing else in the worktree goes with them. Also merges a first ORCHESTRATE.md (one
      the tip doesn't have yet). Evidence is never merged: it stays in the working folder.
      A module's definitions are a draft until a design review of it passes. While they are, and nothing has been
      built (no work package past not_started, no Ready for Review record, review or Done work package, no run holding
      the module), adopt authorises changed definitions (`authorised` lists the modules), because the owed design
      review will judge them.
      Refuses files outside the plans folder, record files, a hand-edited STATUS.md, files under the old flat names,
      a PLAN.md or LOG.md that fails the plan checks, invalid done-when files, changed definitions on a module
      that's no longer a draft (with `next` naming `plan` and `human scope`), a changed ORCHESTRATE.md the tip
      already has (change a line with `settings --set` once the user agrees), anything `ready` would then call
      invalid, files the tip changed since, and any session the script started.
      A file in a module's folder that isn't one of its plan files, such as a check script, changed in the module's
      build worktree (on build/<module>), is its builder's work, unreviewed until its work package is, and merges with
      that work, never through adopt.
      ADOPTED, NOTHING, REFUSED or FAILED (with `next` when the repository has no commits to build on). After
      ADOPTED or NOTHING, `next` is the command given with --then, which a result that sends the lead here sets to
      the command it was refused for, else `ready`.
""",
    "status": f"""\
status [--module CORE] --worktree PATH [--format md]   Every work package with its status, blockers and last verdict,
      and which modules (and the planner) have a live run. A work package the script hasn't checked yet shows as `done,
      unchecked`. It warns about a module folder with no row in ARCHITECTURE.md's module table (`ready` lists the
      same under `module_table`), and about tracked PLAN.md or *-PLAN.md files outside the plans folder.
      --format md prints STATUS.md, the user's page, as the script writes it after each record it merges, plus any
      plan files here that haven't merged. The page opens with an overview (a progress line, what waits on the
      user, what is under way or next, and what became Done in the last {status_md.RECENT_DAYS} days), then every module in
      build order with its status.
""",
    "migrate": """\
migrate --worktree PATH [--to docs/plans]
      Brings a project to the current layout and names in one commit, and moves committed evidence into the working
      folder. For 3.0 it uses IDs such as WP7 and WP7.3 in plan documents, done-when files, checks, records,
      evidence paths, claim refs and results. It rewrites text references that resolve in their own module or
      the module they name, and keeps matching definitions and design approvals current. Only the project-level
      vision and scope document moves to VISION.md. For 3.0.1 it updates wording once in module designs, plans and
      done-when text from the old layout or names, including projects migrated by 3.0. An upgrade from 2.x also
      updates the project documents. Git history
      records that the word rewrite ran, so future references to project milestones keep their meaning.
      For 3.0.2 it finishes lists and ranges of IDs once, including in projects migrated by 3.0 or 3.0.1.
      For 3.0.3 it repairs links once in every markdown file of the repository: an anchor that no longer matches
      a heading because the heading's ID or wording was renamed, and a link to the old vision and scope document's
      path. A link changes only when it is broken and the renamed form exists, and files under the evidence
      folders git still tracks stay as they are. In the working folder it points
      handoff and review links at renamed work package folders.
      `unresolved_ids` lists the references left for lack of a matching work package in a single module.
      Log entries, saved tasks, commit messages and evidence contents keep their wording.
      Commands that read old plans point you here. --to also moves
      the whole plans folder there and changes the Plans line. Refused while any run, review, plan or adopt is
      running, and while plan files here differ from the tip, unless the tip is migrated already. MIGRATED
      (`renamed` lists files given new names and `rewrites` counts each substitution per file), NOTHING (the tip
      is current already), REFUSED or FAILED. If rewritten plans still contain old names, FAILED lists them in
      `problems` before the migration commits anything. Either
      success lists in `worktrees_on_old_names` every worktree still on the old layout or names, each with its
      `migrate --branch` command, and `definitions_naming_it` items that name the old evidence path, for a planner.

migrate --commit-map FILE --worktree PATH
      After history was rewritten, such as by `git filter-repo`: points every record file and the run state at the
      new commit hashes. FILE holds one `old new` pair of full hashes a line, as .git/filter-repo/commit-map does.
      Refused while a run holds the repository. MIGRATED (`commits_remapped`, `records`, `state_files`), NOTHING
      (nothing names an old hash), REFUSED or FAILED.

migrate --branch --worktree PATH [--module CORE]
      For a worktree whose own commits were made before the main branch was migrated, which `run` refuses: renames
      its commits as `migrate` renamed the main branch, then rebases them onto the tip. It holds only the module's
      run lock, so other modules' runs carry on. The worktree must be clean. MIGRATED (`commits` renamed, `was` the
      old HEAD, `renamed` the files), NOTHING (its commits use the new names already), REFUSED (the tip isn't
      migrated, the worktree has uncommitted changes or merge commits, a run holds the module, or its commits
      conflict with the main branch's, named in `conflicts`; the worktree is left as it was) or FAILED.
""",
    "rename": """\
rename --milestone OLD=new-slug [--milestone OLD=new-slug]... [--worktree PATH]
      Renames milestone IDs in one commit on the main branch, for when the user gives milestones new names. Each old
      ID, such as G4, becomes its typed reference, `milestone/apple-reconstruction`, in the vision and scope document,
      the glossary, the module list and every module's design, plan and done-when text. Paths, link targets, URLs
      and heading anchors keep the old ID, because those files and headings keep their names. Matching definitions
      and design approvals stay current, and a review of a work package Ready for Review before the rename moves
      past the rename commit. Logs, records, evidence and files outside the plans folder keep the old IDs. Write
      each milestone's name and new reference in the vision and scope document first, with `adopt`, so the rename
      leaves a list of what each old ID now means. While queued, new starts wait and builders yield after their
      current turn. RENAMED (`rewrites` counts substitutions), NOTHING, REFUSED if another rename is queued,
      PAUSED if interrupted while waiting, or FAILED.
""",
    "check": """\
check --module CORE --work-package WP2 [--worktree PATH] [--plans-from PATH] [--timeout SECONDS] [--items-only] [--json]
      Runs the work package's checks (each item's `check` under its `lock`, then the test command, which
      --items-only leaves out, for a planner trying its checks while builders work) in the given tree, as it stands,
      and prints a line per check, with the why and last output lines of any that didn't pass (--json: one JSON
      object with everything): per check `pass`, `fail` (it ran and failed: likely not built yet; the output says),
      `error` or `timeout`, with the exit code and the output's tail. `error` means the check can't run as
      written, and is given only where that's certain: it doesn't parse as shell, or exit 126. Its fix is to how the
      check is written, never to what it tests. Exits 0 only when every check passes. Writes nothing in the
      repository. Each check's whole output is saved (`stdout` and `stderr` in --json), and a pass on the same
      files isn't run again by `merge` or `run` (`reused`).
""",
    "cost": """\
cost [--module CORE] [--since HOURS] --worktree PATH [--json]
      Tokens per work package from this machine's usage ledger, which every turn the script runs appends to, paused
      ones too: planning, then each work package's build and review (a design review under work package `design`), with
      totals and how many turns showed no tokens (a visible Codex turn) or only some. A work package the ledger has
      nothing on (a clone, say) is read from the `usage` its Ready for Review records and reviews carry in the
      record file, and marked as from the record. A Ready for Review record's `usage` is what the session spent
      since its previous one, so a work package's records add up; `session_usage` beside it is the running total, not
      to be added. A dollar figure is Claude's list price for the Claude turns only; Codex reports tokens.
""",
    "report": f"""\
report [--since HOURS|TIME] --worktree PATH [--write [PATH]]
      The facts for the lead's answer when the user asks how the build is going, as markdown, read from the
      records at the main branch's tip, this machine's usage ledger and lock log, the result files and the runs
      going now. Includes open `human ask` questions regardless of age, standing consents, work held on purpose
      and reported script faults. Parked work packages include any identified commits already on the main branch.
      In order: what needs the user now (items that need user feedback, access or hardware, and
      work packages Blocked with too many failed reviews, and runs left paused that nothing has started again, each
      with who acts); every decision recorded in the user's name with their words (for the user to spot one they
      didn't make); what became Done, or reached Ready for Review and still waits for its review, as `status` reads
      it; the verdicts with links (every design review in the window, DESIGN CHANGES ones included); the planner
      turns with the task each was given; what is under way and how far along; what has slowed down, with the
      cause the records show (repeated failed reviews and diagnoses, Waiting and Blocked work packages, runs that ended
      STALLED, NO_PROGRESS_FOR_HOURS, HOST_FAILED, SCRIPT_FAILED or WRONG_MODEL_OR_EFFORT, merges that failed, runs
      with no sign of activity for {helpers.limit_text(reports.REPORT_IDLE_S)}, time queued for a lock, a failing main-branch
      check); the `flow` numbers; the planners' assumptions in plans changed in the window and the glossary's
      proposed names; and cost (as `cost` reads it). --since is hours, or a time such as 2026-11-17 or
      2026-11-17T09:00 (this machine's time zone); by default it covers the time since the last report at least
      {helpers.limit_text(reports.REPORT_REPEAT_S)} old, else the last {reports.REPORT_DEFAULT_H:g} hours. Links are paths from the
      repository root. --write puts it in a file instead, with its links relative to that file, and prints
      `written`.
""",
    "next": f"""\
next  --module CORE --worktree PATH --work-package WP2   ESCALATION: what to do after a failed review, read at the
      main branch's tip, where the review merged. `action` is what the counts call for, `message` what to send (the
      builder's message, or for `diagnosis` the planner's task), and `next` the command.
      Pass --within-design split or --within-design trim after verifying that it unblocks work without changing
      the approved design, user requirements or quality bar. `next` checks the design is approved at the tip and
      gives the lead the decision (`decides: lead`) and a change task for a planner. When the project has a `Human
      decides` line, `why` quotes it and `alternative` asks the user: if the change falls under the line, run that
      instead. The planner's task carries the line too.
      The counts, kept by the script on each work package: `failed_reviews`, and `failed_reviews_with_repeat` for
      failed reviews that failed an item an earlier counted review failed, or repeated an earlier finding by name.
      An item that fails again counts even when its finding is new, since the item still isn't done. The first
      that applies:
        diagnosis              a finding marked for the planner (an item its proof can't prove, items that
                               contradict each other), {terms.REPEATS_TO_DIAGNOSE} reviews with a repeat, or {terms.FAILED_REVIEWS_TO_DIAGNOSE} failed reviews.
                               A work package gets one diagnosis; the same counts after it block it with
                               too_many_failed_reviews. An eligible count stop returns `decides: lead`: the lead
                               may choose `unblock --retry-reason` within existing authority. Reserved decisions
                               and unresolved planner findings still need their owner (`human` or a plan change). A planner finding after a diagnosis of something else gets a
                               diagnosis of its own.
        new_builder_session    {terms.NEW_SESSION_AFTER_FAILED_REVIEWS} failed reviews, or {terms.REPEATS_TO_DIAGNOSE - 1} with a repeat: a builder in a new session.
        same_builder           otherwise: the same builder, told to read the review.
      A diagnosis ends in a re-plan (PLANNED) or a kept plan (KEEP ... builder|reviewer|human), and adds 1 to
      `diagnoses`. The counts start again after either, after `human scope` or `human reopen`, which also clear
      the diagnosis, and after any plan that changes the work package's items, since the reviews they counted judged
      items that no longer exist. `diagnoses` stays then, so a work package that had its diagnosis is still blocked
      at the next limit.
""",
    "unblock": """\
unblock --module CORE [--work-package WP2] --worktree PATH   Puts a blocked work package back in the queue, in_progress,
      and prints UNBLOCKED with the `run` to start next. With no --work-package it takes the module's one blocked
      work package.
      Needs User Feedback requires `human feedback`. A review-count stop requires a lead's --retry-reason TEXT:
      explain the changed approach within the existing scope, quality and spending authority. It restarts the counts,
      preserves reviews and definitions, and records the lead decision separately from user decisions. It does not
      approve work or clear user holds. Planner findings, an unapproved design or a planner's reserved user decision
      cannot be cleared this way; `human reopen` still records an actual user decision. Read the Human decides line
      before using this option. An ordinary unblock without this option never resets review counts.
""",
    "pause": """\
pause [--module CORE] --worktree PATH   Stops the runs in this repository, and their agents, cleanly.
      With no --module it stops everything: every builder, planner and review, and the supervisor. When the lead
      carries on with `run`, `plan`, `watch` or `supervise`, the supervisor starts again and restarts the builds this
      stopped (their PAUSED carries `whole_repository`), so set `builders` to 0 first to keep builders off. A run
      paused with --module stays paused until the lead runs it. To run fewer builders, use `builders`.
      PAUSED names each run it signalled; each run then ends with its own PAUSED result. A run on a thread the Codex
      app runs stops the turn there when the script can (see `thread`). When it can't, the run's PAUSED carries
      `turn_not_stopped`, and its `next` (decides: human) asks the user to press Stop in the app; the script has
      still paused the thread's goal and removed its queued messages, so the app starts no turn after that one.
""",
    "thread": """\
thread stop|pause|resume|unqueue|status (--module CORE | --thread ID) --worktree PATH [--message TEXT]
      Acts on a Codex thread a run in this repository started in the Codex app (ORCHESTRATE_VISIBLE=1): --module
      takes the latest run's thread, --thread any thread in the repository's thread ledger (a review's or a
      planner's). A thread the runs didn't start is refused, so the user's own threads are never touched.
      stop     ends the running turn and pauses the goal, as the app's Stop button does. STOPPED.
      pause    pauses the goal: the app starts no more goal turns, and a turn already running goes on to its end.
               GOAL_PAUSED, with `turn_running`.
      resume   sets the goal active, queues --message (or "Continue the goal." when nothing is queued) and wakes
               the thread, as the app's play button does. GOAL_RESUMED. The app then runs it without the script
               watching; `run` resumes it with the script checking each turn.
      unqueue  deletes the thread's queued messages. UNQUEUED, with `removed`.
      status   THREAD: the goal's status, the running turn's id, the queued count, and in `control` and
               `can_stop` whether the script can stop its turns.
      Stopping a turn needs the app-server that runs it. Up to app 26.1103 the app's IPC router reached it; from
      26.1117 the app runs threads in its own app-server, which only the app can reach, unless the app runs on the
      shared daemon (`codex app-server daemon start`, then the app started with CODEX_APP_SERVER_USE_LOCAL_DAEMON=1).
      Goal status and queued messages are shared files, so pause, resume and unqueue work either way.
      NOT_DONE when the script can't do it, with the reason; its `next` (decides: human) asks the user to do it in
      the app, and for stop its command is `thread status`, to check once they have.
""",
    "human": """\
human accept|rereview|reopen|scope|release --module CORE --work-package WP2|design --worktree PATH --text TEXT

human feedback --module CORE --work-package WP2 [--item WP2.3]... --worktree PATH --asked TEXT --said TEXT
      Records a decision the user made in chat; the lead runs it, with the user's words in --text (--said for
      feedback) as they gave them. Every verb records those words, when, and which verb, under `decisions` in the
      module's record, and `report` lists them all. Refused inside a session the script started, and while a run,
      review or plan holds the module or the planner.
      `feedback` records User Feedback, {asked, said, items, at}, under `human_feedback`, for items whose
      `needs.type` is human_feedback (by default the blocked items, else every open one); it is refused for an item
      that needs access or hardware, which is done at the machine and never recorded. It puts a work package Blocked:
      Needs User Feedback back in the queue; the resumed builder reads it there, and the reviewer counts it as the
      user's words. `release` takes a work package out of In Progress when the lead that started it is gone. `scope`
      takes the done-when file as edited in the worktree (refused when it matches the tip), and says under
      `worktree` what to do where it can't leave the worktree clean on the tip. A `scope` that changes a work package
      owed a diagnosis leaves nothing to diagnose: it is not_started, listed under `replanned`. `scope` and `reopen`
      both start the work package's counts again, diagnoses too. `reopen` takes a work package Blocked with too many
      failed reviews back to in_progress.
      DONE, RELEASED for `release`, or FAILED (exit 1) with the reason in `detail`.

human ask --id NAME --asked TEXT [--option TEXT]... [--recommendation TEXT] [--meanwhile TEXT] --worktree PATH
      Records the lead's question before asking the user. Reuse its stable ID after a compaction to find the
      same record. Use a new ID for a later design approval. `report` and `flow` list open asks.
      Optional --module and --work-package attach it to the work.
      --design-approval with --module holds builders on that module, including one still to be planned.
      `human accept --work-package design`
      approves the design at the tip and closes its open design questions in the same commit.

human answer --id NAME --said TEXT --worktree PATH
      Closes an ordinary ask with the user's exact words. `report` includes the answer in its decision history.

human dismiss --id NAME --text REASON --worktree PATH
      Closes an ask that no longer needs an answer and keeps the reason. Dismissing a design question releases
      its hold on new builders without approving the design.

human hold --id NAME --module CORE [--work-package WP2] --text REASON --worktree PATH
human unhold --id NAME [--text REASON] --worktree PATH
      Holds a work package or the whole module out of new builder starts until released. Use `pause` if a
      builder is already running. Reviews and Blocked work packages remain visible and can be dealt with.
      A hold is shared across worktrees and survives a restart. `ready` and `flow` show why the work waits,
      and the ready-work warning leaves it out.

human consent --id NAME --kind ACTION --scope SCOPE --said TEXT --worktree PATH
human withdraw --id NAME --said TEXT --worktree PATH
      Records or withdraws standing consent using the user's exact words. Choose a specific action and scope,
      such as cleanup / done-captures. The record grants only that pair. Each change of scope needs a new consent.
      These records do not run cleanup. `report` shows the consents and their history.

      Ask, answer, dismiss, hold, unhold, consent and withdraw keep their records on this machine, shared by every
      worktree (see `settings`). They return SAVED with the record, or NOTHING for an unchanged retry. They
      are refused inside an agent session the script started.
""",
    "defect": """\
defect TEXT [--worktree PATH]
      Appends a script fault with its time and script version to this repository's local defect ledger.
      DEFECT_RECORDED includes the row and its ledger path. `report` lists recorded faults. Include the
      command and what happened so someone can find the evidence.
""",
    "builders": """\
builders --worktree PATH [--set N --why TEXT | --clear]
      BUILDERS: the builders that may run at once. `most` is the user's, from the settings' Builders line (null for
      no most), and only `settings --set` with their words changes it. `working` is the lead's own number, set here
      with what it is for, and kept on this machine; `limit` is the smaller of the two, which `run` and the
      supervisor keep to, or null when neither sets one and the ready work alone decides. Also how many builders are
      running and how many are waiting for a slot. --set N --why TEXT sets the working number, --clear removes it;
      the supervisor starts builders up to the new limit on its next look, and a lower one stops nobody, so builders
      finish what they are on. --set 0 holds new builders. REFUSED for a negative number or no --why.
      A `run` refused because every slot is taken (REFUSED with reason `builder_limit`) needs nothing from the lead:
      the supervisor starts it when a slot is free.
""",
    "models": """\
models [--worktree PATH] [--host H] [--json]
      The model catalogue: models.json beside this script, with ~/.config/orchestrate/models.json over it entry by entry
      (so a model released today can be added from any project). For each model: what it is for, the efforts it takes
      and its default, its list price per million tokens today (input, cached, output) and any announced change, and
      its retirement date. List prices are for comparing hosts; a plan is charged by its quota, never by these. With
      --worktree, check the project's Agents table against the installed CLIs' advertised model IDs and the
      catalogue's IDs, efforts and retirement dates. If a CLI cannot be queried, say so. `--host` limits the
      check to that host. Model discovery sends no turns. Prints text, or JSON with --json.
""",
    "routing": """\
routing [--worktree PATH]
      ROUTING: for each kind of agent, the host and model new work goes to now, the row that decided it, the other hosts
      and why each is open or not, and what the plan changes next. REFUSED when the project has no Agents table.

      The routing plan is the settings' `## Routing` table. The Agents table says how each model is used, and stays
      filled in for hosts that get no work now. With no routing plan, work goes where the most quota would be lost.
      `settings --set Routing 'ROWS' --said TEXT` replaces the rows, one to a line, and answers with where work then
      goes; '-' removes them.
        Everything | antigravity, then claude | from 2026-12-23 00:00
        Everything | antigravity and claude evenly |
        Planner | claude-fable-5-2 |
        Reviewer for WATERS, LIGHTING WP3, demo | gemini-4-carbon, then codex |
        Everything | not codex | until 2026-12-23 00:00
      Work    Everything, or kinds of agent. Reviewer covers design reviews. `for` limits the row to modules, work
              packages, or the label a request was planned with (`plan --label`).
      Goes to hosts, or models in the Agents table. `then` moves on when a host has under 5% of its quota left or
              can't start agents, and back when that ends. `evenly` takes turns. Hosts joined with `and` alone share
              by the quota they would lose. With no `then`, work waits for the hosts named.
      When    empty, `from`, `until` or both, in this computer's time zone.
      The lowest row that fits decides, so exceptions go under the rule they change. A `not` row holds whatever the
      others say. A work package stays on the host that started it while its quota lasts and the plan allows it.
      `--host` with `--why` still sends one planner or builder anywhere.
""",
    "quota": """\
quota [--worktree PATH] [--host H] [--refresh] [--budget 120] [--json]
quota --plan agree|withdraw RESET_ID [--said '<the user's words>']
quota --bank HOST --expires DATE [--title T]  |  quota --redeemed RESET_ID
      Each installed host's quota: every window's use, its reset and what is projected to be left unused then, and
      each banked reset with its expiry and a plan for it (`reset_plans`: what has to be spent for it to be worth
      redeeming, against the measured pace, and when to suggest redeeming). Readings are cached ten minutes per
      account; --refresh reads every host now. Reading costs no model call: Codex through its app-server, Claude
      through the CLI's get_usage request and per-turn rate-limit events, Antigravity through `agy -p /usage`.
      The script
      never redeems a banked reset; the user does, where the plan says. `--plan agree` records the user's agreement
      to a plan, after which routing favours that host until the reset is worth redeeming, and the plan is raised
      again only when it is. `--bank` records a reset
      the user tells the lead about, for a host whose resets the script can't read. Each of these prints one line:
      QUOTA_PLAN (the agreement recorded or withdrawn), QUOTA_BANKED (the reset recorded) or QUOTA_REDEEMED (a told
      reset marked used). --json gives the Codex forecast's fields, as before, with `hosts` and `reset_plans` added.
      The readout gives the current pace and depletion time or reset for each window that a host reports, including
      model-specific and shared windows. `warnings` lists windows projected to run out before reset or already
      exhausted. `--worktree` also counts this repository's turns and tokens by host and model over the last seven
      days (`model_usage_7d`). A shared quota percentage belongs to its whole window.
      The readout leads with the Codex outlook, then every host:
      The weekly Codex limit, read from Codex's local rollouts: burn per active hour and per builder-hour by model
      and effort, what each work package of this repository cost, the script's own use apart from other local threads,
      and diagnostic work-package cost estimates in JSON. The `outlook` uses the recent account pace.
      Result lines from a run that launched or meant to launch Codex carry a short `quota` field: what's left, hours
      to the reset, the burn rate, the verdict, `warn` (only when the quota won't last) and `runs_out` when one
      the account would use it up at the recent pace.
""",
    "settings": """\
settings --worktree PATH [--host H]
      SETTINGS: the project settings as every other command reads them, from ORCHESTRATE.md on the main branch's
      tip when this worktree's copy is only behind it (`read_from` says which file), or ERROR naming what's wrong
      (with no ORCHESTRATE.md, `planned: false`, the default `paths`, and `next` naming `plan`). Beside each setting:
        defaulted     the settings lines the file leaves out, so their built-in default applies
        agents        per host and kind of agent (planner, builder, reviewer, design reviewer), the model and effort
                      a launch gets when the lead names neither, and where each came from. For each launch the model
                      is the first of: --model, the line for that kind of agent on that host (`Claude planner:
                      <model> <effort>`), the host's model line (`Claude model:`), the built-in default. The effort
                      is the first of: --effort, the line for that kind of agent on that host, its line on every
                      host (`Reviewer: high`), high for a planner, the `Effort` line, medium. A design reviewer with
                      no line of its own uses the reviewer's. A line for one host never reaches another.
        paths         every place the script reads or writes, as absolute paths: the plans folder and each module's
                      folder, the vision and scope document, glossary, architecture and status files, the evidence link and the working
                      folder behind it, the graded examples, results, check logs, jobs, checkouts, main-branch checks,
                      the lead's records, the defect ledger, the usage ledger, the delivery history, the runs
                      folder, the script and each skill's folder
        preflight     the loader checks for that host (an AGENTS.md Claude won't read, a skill not installed where
                      the host finds skills by name). On Codex with `Codex sandbox: workspace-write`, it warns, with
                      the fixes, when the settings' targets or an open work package's items plainly need a browser,
                      which won't start inside that sandbox; a run says the same once before its first build turn.
      `old_names` or `flat_layout` appears when the project needs `migrate`.

settings --template
      Prints a new ORCHESTRATE.md to fill in: every line the script reads, each with a note saying what it does,
      its default and its allowed values, then the sections agents read (starting from a clean clone, targets,
      rules, project guidance). `Merge` and `Test command` are required; the commands that build, review or merge
      refuse to run without them.

settings --set LABEL VALUE --said TEXT
      Sets one line, `- **LABEL:** VALUE`, in ORCHESTRATE.md on the main branch, in a commit of its own whose body
      keeps the user's words, merged as the script merges plan files, and checks the result reads. Settings are the
      user's choices, so the lead runs it once the user has said so, and it refuses inside a session the script
      started. SAVED (with `commit`), NOTHING (the main branch already says this), REFUSED (the new settings wouldn't
      read, with `problems`; exit 1) or FAILED (exit 1). `reads_as` gives what the script now reads from the line when
      that isn't VALUE word for word: for a main-branch check, its command, times and locks. A shell runs backticks
      inside double quotes before the script sees them, so give such a VALUE in single quotes.""",
    "lock": f"""\
lock [--worktree PATH] NAME -- COMMAND...
lock [--worktree PATH] quiet [--wait DURATION] -- COMMAND...
      Runs COMMAND under a named lock shared by every worktree of the repository (not the whole machine), in
      first-come order. A resource the settings' `Shared resources:` line names is shared by up to that many
      commands at once; NAME.alone waits until it has the resource alone, and new shared requests queue behind
      it. A command still holding the lock after the settings' `Lock hold limit` ({helpers.limit_text(lock_rules.DEFAULT_HOLD_LIMIT_S)} unless they
      say otherwise) is stopped, with exit status 124 and a message on stderr. A locked item check is held to it
      too. The test command under its `Test command lock` isn't: it may run for up to {helpers.limit_text(landing.MERGE_TEST_TIMEOUT_S)}.

      Use `lock quiet` in the foreground for a timing pair or capture that needs the machine to itself. It holds
      new builder turns, reviews, plans, main-branch checks and background jobs in this repository. Builders
      yield between tool calls where their host permits it. Reviews, planners, main checks and background jobs
      already at work can finish. The builder taking the measurement stays in its tool call.
      --wait bounds the time allowed for work to drain (default {helpers.limit_text(quiet_window.QUIET_DRAIN_S)}). Exit 124 means
      the drain or the command hit its limit. The project hold limit starts when COMMAND starts. Exit 75 means
      someone already holds the quiet window, or a main-branch check run already going usually takes longer than
      --wait to finish, so nothing is drained (retry after it ends), or, from a builder's checkout, that no turn
      of its run is going, so nothing would end the window. The window is released when the command finishes or
      is stopped, and a builder's when its turn ends. Keep build and setup commands outside the window so other work can run.
""",
    "locks": """\
locks [--worktree PATH] [--json]
      Who holds each lock of the repository (pid, worktree, command, for how long) and who is queued for it.
""",
    "runs": """\
runs [--worktree PATH] [--json]
      Every run, review and plan running on this machine, in any repository and from any copy of this script: its
      repository, module, work package, role, host, model, effort, path (visible or headless), pid, start, turns, time
      since the last sign of activity (a turn starting or ending, or its session file growing) and tokens where the
      host reported them. Tokens count when a turn ends, so a turn under way shows as `turn_running_s`. A dollar
      figure is Claude's list price for the Claude turns only. --worktree narrows the list to only runs in the
      repository holding that path; --json is for a lead.
""",
    "main-check": f"""\
main-check [NAME] [--worktree PATH] [--start] [--due] [--stop] [--hold WHY | --release]
      Main-branch checks: slow checks declared by `Main-branch check <name>:` lines in the project settings, run on
      the main branch's tip after merges, one run covering every commit merged since the last. One run at a time per
      check, for the whole repository. A failing command is retried. A pass after failure is a flake. Two failures
      start a bisect from the last pass to find the first failing commit. It tries only commits that change code,
      since a plans or settings commit runs the same code as the one before it. At each step a pass is good, and
      two failures, or a failure of the tip's failing tests before a pass, are bad: an intermittent failure passes
      on retry on the commit that caused it too. A commit that fails, but on none of the tip's failing tests, is
      good, since an earlier failure fixed before the tip broke it, and `bisect_why` names it. A command exits {main_branch_checks.MAIN_CHECK_UNJUDGED_EXIT} when it couldn't judge the commit, for example
      when a capture dropped frames, and a line `UNJUDGED <test>: <why>` in its output names a single test it
      couldn't judge, which isn't counted among the failures. The runner tries up to {main_branch_checks.MAIN_CHECK_TRIES} times. An unjudged step stops
      attribution. A bisect that ends at a plans or settings commit leaves the failure without a culprit.
      A failure whose failing attempts all timed out, or failed only tests their runner stopped for time (such as
      nextest's TIMEOUT), isn't bisected at first (`bisect: deferred`, with
      `bisect_why`): the check is due again, on the same tip, after its `every`, and a second such run is bisected. A scheduled run that needs a lock others are queued
      for waits for them, for up to one more `every`.
      `failed_tests` lists the test names seen in the output, and `COMPILE <crate> (<target>)` for each Cargo
      target that didn't compile.
      A main-branch check gates
      no work package: a work package is done on its own items, and an item's check that asks `main-check` is REFUSED
      (exit 1), since only a planner can rewrite that item. --start starts a run on the tip now; --due starts each
      check whose `every` has passed since its last run, if the main branch has moved (STARTED, ALREADY_RUNNING or
      NOTHING). Otherwise it lists each check, or the one NAME names, with its latest run, its latest pass and any
      run in flight (MAIN_CHECKS). The latest run says whether it was on_current_tip. For failures, cause explains
      whether there is a regression, an unconfirmed failure, a checkout or disk problem, or a temporary
      failure or flake. Repeated disk failures are reported without a bisect. A command timeout (exit 124) counts
      as a failure and is recorded on the attempt.
      A planner is suggested only when the bisect found a regression that fails on the current
      tip. When the work package that landed the first failing commit is still Ready for Review, you can tell its
      reviewer with `review --brief` instead, so the work goes back to its builder with its other items still passed.
      Each flight uses a disposable checkout and keeps its attempt logs. A quiet window holds new flights.
      NAME --stop stops that check's run in flight (STOPPING, or NOTHING when none is), for when you judge its
      failures to be load rather than code; the run is recorded as unjudged. Each attempt records the machine's
      load average when it ended, in `load`.
      --hold WHY holds the named check, or every check, so neither the supervisor nor --due starts it (HELD), until
      --release (RELEASED). It leaves a run in flight alone, and --start still runs a held check. The list shows a
      hold in `held`, so the main branch isn't left unguarded by a hold nobody remembers.
      The runner's log records the check verdict as pass, fail or unjudged.
""",
    "watch": f"""\
watch --worktree PATH [--runs]
      Waits for the supervisor's next wake and prints it, for a lead its host can't wake otherwise. Every result of
      a lead's command says when the lead needs one: its `wake` field names this command to start in the
      background, with a warning that nothing else can wake it. While a watch waits, the supervisor wakes the lead
      through it rather than by a message, so the lead is never woken twice for one thing. It starts the supervisor
      if none is running, and again if the one it waits on dies; a wake that reached nobody before it started is
      printed at once. With no supervisor (none can start), it reads the records itself, and --runs then also ends
      it when a run, review or plan of the repository ends. Only top-level commands count, including a planner
      that exits while waiting for the plan lock. Runs stopped by `pause`, and runs refused for a builder slot, do not cause RUN_ENDED. Each ended run
      is named with the result it wrote and its pid.
      The supervisor wakes the lead: when a run, review or plan of the repository ends (they end only at something
      that isn't routine); at the check-in (the settings' `Lead check-in`, {helpers.limit_text(settings.LEAD_CHECK_IN_S)} by default,
      counted from the last wake); at a new warning sign; and once when the build is finished or nothing can move
      without the user. The signs are read from the script's own records: a builder with no progress for
      {helpers.limit_text(watch.NO_PROGRESS_WARN_H * 3600)} (commits, work package evidence and module logs count, and merge waits
      are excluded), named findings that repeat across the last two counted reviews, unheld ready work with a free
      builder slot for {helpers.limit_text(watch.READY_IDLE_WARN_S)} (except work stopped by `pause`), a planner queued for
      {helpers.limit_text(watch.PLANNER_QUEUE_WARN_S)}, work held by a quiet window for {helpers.limit_text(quiet_window.QUIET_WARN_S)} with the
      holder named, a module
      with one planned work package left, a run the supervisor started that ended the same way twice with neither
      the module's branch nor the main branch moving (`repeating`; it starts no third), a stalled merge queue, a low or soon-to-fill disk, and a main-branch
      check failing or a flaky test that flaked in one of its last {main_branch_checks.FLAKE_WINDOW} runs too. The merge queue warns after six times
      the median recent test command duration without a landing or a new confirmed rejection. The warning takes
      at least {helpers.limit_text(watch.MERGE_QUEUE_WARN_S)} and at most {helpers.limit_text(watch.MERGE_QUEUE_WARN_MAX_S)}.
      A repeated flake wakes once per check until it has a run without a flake.
      The disk wakes below 16 GiB free or with four hours left at the
      current rate. After a disk warning, 20 GiB free and six hours of headroom rearm it.
      A main-branch failure with a fix underway remains
      visible in `flow` and wakes the lead again if a check after the fix still fails. An unchanged warning
      causes no repeat wake while it remains active.
      Results: WARNING_SIGNS, RUN_ENDED, CHECK_IN, BUILD_FINISHED (every module is finished), WAITING_FOR_USER
      (nothing is running and every open work package is Blocked on the user or waits on one that is) and
      SUPERVISOR_FAILED (it couldn't read the records three times running; its log is named). A wake is a nudge: it
      carries `woke_for`, one short line per reason, and `look`, the `flow` command that gives the overview, so the
      lead reads the state fresh rather than from a copy made when the wake was sent.
""",
    "supervise": f"""\
supervise --worktree PATH [--status | --stop | --test-wake]
      The repository's supervisor: one detached process per repository (it holds
      <git common dir>/orchestrate/{supervisor.SUPERVISOR_LOCK}), which any command that names a worktree starts when none is
      running, so a reboot, a crash or a closed session mends itself at the next command any agent runs. It reads
      the records as `watch` describes and does two things.
      It resumes runs stopped for an upgrade, including reviews they left Ready for Review.
      It keeps the builders busy where the next step is routine: while the settings' Builders line has a count and
      a slot is free, it starts `run --module M` from the main checkout for each module whose next work package can
      start or is Ready for Review, when the module's latest result left nothing for the lead (no result, WAITING,
      a passed review, or a `next` that is a plain `run` or `review` of the module). A result that asks the lead
      or the user (Blocked, PAUSED, stalled, a --message, --fresh or another host) waits for the lead. It starts
      nothing with no Builders count, or while the test command fails on the main branch.
      It starts the planner for a module's next stretch when that step is waiting for planning, since the
      script writes that task whole: one at a time, once per stretch, and none while another planner runs, a
      quiet window holds or the stretch is held with `human hold`.
      It starts no third run for a module whose last two runs it started ended the same way with neither the
      module's branch nor the main branch moving, and `flow` shows that as a `repeating` sign for the lead.
      It wakes the lead, through `watch` when one waits, and otherwise through the lead's host: a message to the
      Claude Code session's inbox socket (cross-session messaging, Claude Code 2.1.224 or later), a queued message
      on a Codex thread the desktop app holds (`codex queue`), or the settings' `Lead wake` command. How to reach
      the lead comes from the lead's last command, in {supervisor.LEAD_FILE}. A lead its host can't wake this way is told in
      the `wake` field of every result to keep `watch` running.
      It stops when the build is finished, when nothing can move without the user (a command starts it again once
      a branch moves), when `pause` stops every run or --stop asks (no command starts it again until the lead runs
      `run`, `plan`, `watch` or `supervise`), and for a newer copy of the script: every command starts the
      newest copy installed, whichever copy it runs from, and an older copy's request to stop leaves it running.
      --status  SUPERVISOR: `running`, the record in {supervisor.SUPERVISOR_FILE} (pid, version, runs it started, last wake,
                why it stopped), `lead` (how it reaches the lead), `push` (claude, codex, command, or null with
                `no_push_because`) and `watch_waiting`.
      --stop    STOPPING, or NOTHING when none was running.
      --test-wake  WAKE_SENT or WAKE_FAILED (with `error`): a test message to the lead the way a wake would go.
      It starts a module's run in the worktree on its build/<module> branch, or from the main checkout when the
      settings have a `Worktrees:` line, and never builds in the main checkout; a module with neither waits for
      the lead, and `watch` names it in `no_worktree`.
      Started bare, it is the supervisor itself, and ends SUPERVISOR_STOPPED with `reason`, or NOTHING when one
      already runs.
""",
    "history": """\
history --worktree PATH [--json] [--full] [--budget SECONDS]
      Brings the delivery history up to date and prints what it holds. After every turn it runs, the script copies
      the figures it needs out of that session's file (tokens by kind, model and effort, time, how full the context
      got, tool calls, compactions, how the turn ended), because Claude Code deletes its session files after 30
      days and Codex archives its own. It keeps numbers, names and times, never what was said, plus a copy of each
      review the script merges, since `cleanup` clears the working folder. `history`, `report` and `dashboard` also
      read the sessions that ran without the script (turns started in the app, Codex auto-review threads,
      subagents, the user's own sessions in the repository), each tagged with its kind of agent and, where the
      ledger says, its module, work package and version of the script. `settings` prints where the history lives.
      --json prints the summary: spend by host, kind of agent, model and version of the script; every kind of
      error with a count and the latest ones; and the costliest work packages.
      Cost comes in three measures, each named where it is shown, because the hosts bill a plan rather than each
      token: weighted tokens (each kind priced relative to a fresh input token, which compares a Claude turn with a
      Codex turn), Codex's share of the weekly limit, and Claude's list price.
""",
    "serve": """\
    Show the plans, live work and saved delivery history in a browser on this machine. The server
    listens on 127.0.0.1 and refreshes the page when its sources change. It reads saved delivery
    history as it stands. Use `history` separately when you need to bring those records up to date.
    For a milestone reached before orchestration, the lead can record its date in the vision and
    scope document:

      - **First release** (`milestone/first-release`, closed 2026-11-05).

    To keep the lead free to chat, start it with `background --worktree PATH -- python3 SCRIPT serve
    --port 0` (use the absolute path to this script for SCRIPT). Read the job's log, or run
    `wait JOB --worktree PATH --until SERVING`, and give the user the `url` from the result.
    The `pid` in SERVING is the server's own process. Send it SIGTERM to stop it, or press Ctrl-C
    when running in the foreground. The page and its link are local to the machine running serve.

    Results:
      SERVING       the page and model are ready, with the browser `url` and server `pid`
    """,
    "dashboard": """\
dashboard --worktree PATH [--out FILE] [--open] [--json] [--no-sweep] [--budget SECONDS]
      Writes the delivery history (see `history --help`) as one HTML page: cost by host, kind of agent, model and
      version, work packages, errors and versions, and a Retro view of what it cost by kind of agent, what was
      delivered, the costliest work packages and what went wrong. It reads new sessions first unless --no-sweep.
      Prints {written, bytes}; --json prints the records the page draws instead.
""",
    "flow": """\
flow --worktree PATH [--since HOURS] [--check-details]
      The overview of delivery, as JSON, which a wake points to. Movement and results cover the window since the
      wake before the latest one, and any work since, or the last 24 hours when there has been no wake. The flow figures use the last 24 hours. --since sets both
      windows in hours. See what moved, what is waiting and how to act, delivery and review rates, and time
      spent on merges, checks, locks and jobs. Open asks, held work and current approvals at the design-review
      round limit have their own fields. Merge pressure shows builders waiting to merge and recent merge times.
      The disk reading includes hours left when free space is falling. The machine section shows load, core count, memory pressure,
      and the top CPU users, including how much CPU is in this project's run trees. Code run by the Codex
      desktop server appears under Codex. Readings the system can't supply are left out.
      Check times compare the latest completed attempt with the median of up to ten earlier passing attempts.
      A check is marked slow from 1.5 times its usual time and at least one second longer. Exit 124 marks a
      timeout. Attempts include their recorded timestamp. The default shows up to ten commands attempted in the
      flow window, prioritizing failures and slow attempts, with counts of omitted recent and historical commands.
      --check-details includes the latest attempt for every recorded command, including old and undated entries.
      This historical view is not a list of current failures. Configured main-branch checks remain visible.
      Slow and failed attempts link to stdout and stderr paths when recorded.
      It has: what moved; the results of the commands that ended, each with its `next`, one line per result; every
      warning sign now showing, in full; what isn't moving, each with how long; work packages going back and forth
      through review; `actions`, the command for each thing waiting; the runs; builders (running, the user's most,
      the working number, the limit, ready work waiting, builders waiting for a slot); planners; disk; failing
      main-branch checks; the machine; the flow figures; and the Codex quota where Codex builds. `details` names the
      command to run for more on each part. --since takes a positive, finite number of hours.
      `host_pins` lists the recorded reasons for explicit planner and builder host choices in this period.
      `model_usage` counts the repository's turns and tokens by host and model over the same period.
      `quota_warnings` names the binding window and its expected depletion time or reset. The supervisor wakes
      for a new quota warning and again when that window is exhausted.
""",
    "cleanup": f"""\
cleanup --worktree PATH [--kind KIND]... [--older-than DAYS] [--apply | --yes] [--json]
      Lists what orchestrate keeps on this computer outside git, by kind and size, and removes it with --yes. All
      of it is under the git common dir, shared by every worktree: the working folder (builders' proof, reviews
      and captures, handoffs, the graded examples), the script's clean checkouts, logs, and the usage and result
      ledgers. Without --apply or --yes it previews the cleanup (WOULD_REMOVE). --apply removes disposable checkouts
      without consent and defaults to the checkouts kind. --yes removes the rest after the user agrees. REMOVED when removal was attempted, or NOTHING
      when no files were eligible. The supervisor applies Done evidence retention only with exact standing consent.
      With no --kind it covers evidence, checkouts, logs and ledgers. `graded` is only cleared when named, because
      the graded examples teach later reviewers how strict the user is. It never touches a module whose run lock
      is held, a work package that isn't Done, the plans, or the delivery history, which keeps every merged review, so
      removing a Done work package's evidence loses captures and handoffs, not verdicts. --older-than keeps anything
      changed more recently. The last line is the JSON result; --json prints every path with its size.
      Disposable verify and main-check checkouts are removed when work ends. The script also prunes unused copies
      that nobody used for {helpers.limit_text(checkouts.TREE_IDLE_S)}, or for
      {helpers.limit_text(checkouts.TREE_IDLE_LOW_DISK_S)} when the disk has less than {checkouts.LOW_DISK_BYTES // 1024 ** 3} GB free.
""",
    "background": """\
background [--worktree PATH] [--log FILE] [--timeout SECONDS] -- COMMAND...
      Starts COMMAND as a job that outlives the agent's tool call, logged under <git dir>/orchestrate/jobs/, and
      prints {job, pid, log} at once. Use it for anything longer than a few minutes (a merge, a long test run, a
      capture), then `wait` for it, because a host stops a tool call that runs too long. A run waits for a `merge`
      its builder left running in the background before it checks the work package. --timeout is optional.
      A job owned by a run stops when the run ends or pauses. During a quiet window a new job returns exit 75.
      Use `lock quiet` in the foreground for a capture that needs a quiet window.
""",
    "jobs": """\
jobs [--worktree PATH] [--json]
      This worktree's background jobs: id, pid, command, log, and whether each is still running.
""",
    "wait": """\
wait [JOB] [--file LOG [--pid PID]] [--until REGEX] [--timeout SECONDS] [--lines N]
      Blocks until a background job ends, or its log's end matches --until, or --timeout passes (under Claude's
      ten-minute limit on a tool call; call it again to keep waiting), then prints how it ended (exited with its code,
      matched, or still running) and the log's last lines. One long wait costs less context than many short looks.
""",
}


USAGE = """Drives builders, reviewers and planners for the orchestrate process on any supported agent host, with model and
effort named at every launch, and decides itself which work packages are Done.

Used by the lead (the `lead` skill) (on any host that can run shell commands) and runnable by hand. Project settings come from
ORCHESTRATE.md at the worktree root (`settings` prints what was read). Needs git, plus the CLI of each host it
launches. POSIX only (fcntl, process groups).

Hosts:
  codex    `codex exec`, resumable, with goals, pinned-turn checks and a quota forecast from Codex's local files.
  claude   `claude -p` with stream-json, resumable, launched with no API key in its environment so it uses the
           signed-in plan.
  <name>   any other CLI, from a `- **Host <name>:** <command>` line in the project settings, with {prompt}, {model} and
           {effort} placeholders, all required, and {cwd} if it needs the folder. Each turn is a fresh process; the files carry state between turns.
  With no --host, the host is the settings' `Default host`, else the host this command runs inside, else the only
  one installed, else codex.

  Sessions run headless as above by default, so nothing opens in either app. With ORCHESTRATE_VISIBLE=1, on a Mac
  with the Codex app or Claude desktop running, codex and claude sessions are ones the app lists (Codex threads under
  Recents, Claude sessions in the project's Code tab), where the user can watch, steer, pause (Stop) and take over; the script still drives and checks every turn. Codex
  threads then run in the app itself, and each new thread brings the app to the front. Claude turns run in the script's
  own signed-in `claude -p`, imported into the Code tab. When the app can't take them (another OS, app not installed
  or not running, Claude CLI signed out), they run headless. Every result line from a turn says which: `path` is
  `visible` or `headless`, with `path_reason` when headless. Stopping a turn in the app gives PAUSED, and `run` again
  carries on. A result with `turn_not_stopped` means the script tried to stop a Codex turn, on a pause, a hung tool
  call or the turn limit, and the app didn't take the stop, so the turn may still be working in the thread it names;
  from Codex app 26.1117 only the app can stop a turn it runs, unless it runs on the shared app-server daemon.
  `thread stop|pause|resume|unqueue|status` acts on one such Codex thread, and says when only the user can.

Where the plans live. The settings' `Plans` line names the plans folder (default docs/plans; a project with no
Plans line, no docs/plans and a docs/modules folder keeps docs/modules). Each module has a folder of its own there:
  <plans>/<MODULE>/DESIGN.md      the planner's design
  <plans>/<MODULE>/PLAN.md        the work packages as they stand now, with open assumptions under `## Open for the user`
  <plans>/<MODULE>/LOG.md         short dated entries: what changed and why
  <plans>/<MODULE>/DONE.json      the done-when file; a folder with one is a module
  <plans>/<MODULE>/RECORD.json    the record, which only the script writes
The project's own files sit beside the folders: VISION.md, GLOSSARY.md, ARCHITECTURE.md (which opens with the module
table, `| # | Module | What it's for | Needs |`, in build order) and STATUS.md, the user's page, which the script writes
after each record it merges and nobody edits. Plans still in the older flat layout (<MODULE>-DONE.json and the rest
side by side in the plans folder) stop every command until `migrate` has moved them.

What the script owns. RECORD.json in each module's folder, which only the script writes and which is committed,
says which work packages are Done, with the Ready for Review record the script checked, the reviews that judged each
one and the module's design review. A `done` status in the done-when file isn't enough.

The script reruns checks with your own permissions, outside any host's sandbox, in a clean checkout of the main
branch's tip. It pins the check strings, but a script a check calls can still be changed by the builder, so review new check
scripts.

Results and exit status:
  The commands a lead acts on (run, review, plan, ready, next, unblock, pause, thread, watch, settings, adopt,
  migrate, human, merge, main-check and cleanup) end with one JSON line, their result, as the last line on stdout, carrying
  `result` and `version`, with `warnings` when there are any. Read that line and nothing else: `result` names what
  happened; `next`, when present, is {command, argv, by, why}, the exact command to run next and who runs it,
  which is the lead for every command of this script, a `plan` that starts a planner included (`argv` is the same
  command as a list of words, and it names the newest installed copy of the script); `decides: human` on a `next` marks a decision only the user may make, with `ask` the question to put to
  them in chat. `decides: lead` leaves a decision with the lead. The script runs neither kind of decision itself.
  `changed` lists what changed in the script since
  the version this repository last ran, once; `wake`, on a lead's result, is there when nothing but the lead's own
  An explicit --model is checked against the selected host before a session starts. If the model belongs to
  another host, or is unknown and no --host was given, the command refuses the launch. Give --host for the intended
  host, or omit --model to use the project's Agents table.
  `watch` can wake it (start its `command` in the background) or a wake reached nobody (`missed`). `run --message` and `plan --task` can be given more than once; the
  texts are joined, so a lead adds its own words to a printed `next` by adding the flag again. A word in angle
  brackets, such as '<what the user said, in their words>', is the lead's to fill in before it runs the command, and
  appears only in a command with `decides: human`, in a `next`'s `human` (the `human` command that records the
  user's decision, if they make one), as `run --message '<the missing fact>'` for a builder's question, which
  the lead answers or takes to a planner or the user, and as `builders --why '<why the machine has room for one
  more>'`, the lead's own reason for raising its working number. `unblock --retry-reason '<changed approach
  within existing authority>'` is the lead's reason for an eligible review-count recovery, under `decides: lead`.
  The exit status says what kind of line it is: 0 for the command's own result, 2 for ERROR when the command line
  was refused (with `usage`, and the closest command or flag when one was misspelt), 1 for ERROR when a check
  stopped the command, or SCRIPT_FAILED when the script failed (with `traceback`). `adopt`, `migrate` and `human`
  exit 1 on REFUSED or FAILED, and `merge`, `check`, `lock`, `wait` and `main-check` keep the statuses their help
  gives, so a shell or an item's check can test them. Results are also written under
  <git common dir>/orchestrate/results/ (`result_file`); run, review, plan and unblock first mark the files a lead
  might read RUNNING, with their pid, and an ERROR replaces them too, so a file never holds an earlier attempt's
  result. The commands that report to people (status, report, cost, quota, check, locks, runs, jobs, flow,
  history and dashboard) print text or JSON as their help says, many with --json.

Commands: `agent_loop.py --help` lists them, and each command's --help gives what it does, its results and its
fields (COMMAND_HELP below). `settings` prints every path and setting the script uses.

A write under .git that the system or a sandbox refuses (Codex's workspace-write sandbox, for one), or a lock file
another git process holds, stops any command with one line naming the path and the fix (`blocked_write`): SCRIPT_FAILED, or
FAILED from `merge`, exit 1. The script doesn't retry it or delete lock files.
"""

EXAMPLES = """examples:
  agent_loop.py ready --worktree .
  agent_loop.py settings --worktree .
  agent_loop.py run --module CORE --worktree ../core-wt
  agent_loop.py run --help
"""
