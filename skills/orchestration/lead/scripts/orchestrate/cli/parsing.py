"""The argument parser, and `main`, which runs a command and reports a crash as a result."""
from __future__ import annotations

import argparse
import difflib
import errno
import json
import shlex
import sys
from pathlib import Path

from orchestrate import config
from orchestrate import runtime
from orchestrate import commandline
from orchestrate import repository
from orchestrate import settings
from orchestrate import background_jobs
from orchestrate import item_checks
from orchestrate import prompts
from orchestrate import building
from orchestrate.results import result_files
from orchestrate import cleanup
from orchestrate import routine_steps
from orchestrate import supervisor
from orchestrate.results import emit
from orchestrate import routine_runner
from orchestrate.commands import merge_commands
from orchestrate.commands import plan_command
from orchestrate.commands import review_command
from orchestrate.commands import run_command
from orchestrate.commands import state_commands
from orchestrate.commands import model_commands
from orchestrate.commands import job_commands
from orchestrate.commands import thread_commands
from orchestrate.commands import human_commands
from orchestrate.commands import report_commands
from orchestrate.commands import maintenance_commands
from orchestrate.cli import help_texts


class UsageError(SystemExit):
    """A command line the parser refused: a missing or unknown flag, or a bad value. `main` turns it into an ERROR
    result, so a lead that reads only the last line, or the result file, still sees that the command never ran. It is
    a SystemExit with status 2, as argparse's own error is, for code that calls the parser directly."""

    def __init__(self, parser: argparse.ArgumentParser, message: str):
        super().__init__(2)
        self.parser, self.message = parser, message


class Parser(argparse.ArgumentParser):
    """The script's parser: it raises UsageError instead of printing and exiting, and suggests the closest command
    or choice for a misspelt one, where Python's argparse can."""

    def __init__(self, *args, **kw):
        kw.setdefault("allow_abbrev", False)  # `--mod` would pass, and a reader of the command line would guess
        try:
            super().__init__(*args, suggest_on_error=True, **kw)
        except TypeError:  # before Python 3.14
            super().__init__(*args, **kw)

    def error(self, message):
        raise UsageError(self, message)


class Joined(argparse.Action):
    """A flag that can be given more than once, its values joined into one text with a blank line between them. A lead
    adds its own words to a printed `next` command by adding the flag again, rather than editing the quoted text."""

    def __call__(self, parser, namespace, values, option_string=None):
        old = getattr(namespace, self.dest, None)
        setattr(namespace, self.dest, f"{old}\n\n{values}" if old else values)


def build_parser() -> argparse.ArgumentParser:
    """The command line: every command, its flags and their defaults."""
    parser = Parser(description=help_texts.USAGE, epilog=help_texts.EXAMPLES,
                    formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    def host_args(p):
        p.add_argument("--host", help="codex, claude, or a host named in the project settings (default: for a review, the settings' "
                                     "`Review host`, else the builder's host; otherwise the settings' `Default host`, else the host this command runs inside, else the only one installed, else codex)")
        p.add_argument("--model", help="default: the settings' line for this kind of agent on the host "
                                       "(e.g. 'Claude planner'), else its model for the host")
        p.add_argument("--effort", help="default: the settings' line for this kind of agent on the host, else high for a "
                                        "planner, else the settings' Effort, else medium")
        p.add_argument("--turn-timeout-hours", type=float, default=commandline.TURN_TIMEOUT_HOURS,
                       help="stop a turn that runs longer than this and count it as failed; the time a builder's "
                            "`merge` waits in the merge queue doesn't count (default %(default)g)")

    run = sub.add_parser("run", help="build a module's next work package with a builder, then check and review it")
    run.add_argument("--module", required=True)
    run.add_argument("--worktree", required=True)
    run.add_argument("--work-package")
    run.add_argument("--fresh", action="store_true",
                     help="start a new session even if one exists. Without it the script starts one anyway when the "
                          f"old session is over {building.NEW_SESSION_AT:.0%}% full, another version of the script "
                          f"started it, or resuming it "
                          "failed, and says why in fresh_because")
    run.add_argument("--message", action=Joined, help="a message for the next builder turn, e.g. pointing it at a review; "
                     "give it more than once to add your own words to a printed command")
    run.add_argument("--human-rule", dest="human_rule", action="append",
                     help="a restriction the user gave in conversation; stored "
                     "with the module's run state and restated every turn, across --fresh and work packages")
    run.add_argument("--clear-human-rules", dest="clear_human_rules", action="store_true",
                     help="drop the user's stored rules (when the user says so)")
    run.add_argument("--no-progress-hours", dest="no_progress_hours", type=float, default=None,
                     help="stop the run when no item has passed and the builder has made no commit for this long. "
                     "With none the run goes on, and the supervisor tells the lead about a builder with no progress")
    # Names from before 2.2, still accepted and left out of the help, which uses the glossary's names.
    run.add_argument("--owner-rule", dest="human_rule", action="append", help=argparse.SUPPRESS)
    run.add_argument("--clear-owner-rules", dest="clear_human_rules", action="store_true", help=argparse.SUPPRESS)
    run.add_argument("--budget-hours", dest="no_progress_hours", type=float, default=None, help=argparse.SUPPRESS)
    run.add_argument("--no-design-review", action="store_true", help="return DESIGN_NOT_APPROVED instead of running the "
                     "owed design review first")
    run.add_argument("--quiet", action="store_true", help="reopen a saved needs_quiet block and tell the builder to "
                     "measure under lock quiet")
    run.add_argument("--quiet-max", help=argparse.SUPPRESS)
    run.add_argument("--checks-only", action="store_true", help="start no agent: run the script's checks on the "
                     "work package's merged work and set it Ready for Review if they pass (READY_FOR_REVIEW), or say why "
                     "not (CHECKS_FAILED). For a builder in a chat with no lead, after it merges")
    run.add_argument("--review-host", help="the host for the owed design review run starts itself (default: the "
                     "settings' Review host, `other` meaning the host the planner turn that wrote the plan isn't on, "
                     "or the builder isn't on when the script doesn't know the planner; else the builder's host)")
    run.add_argument("--one-step", action="store_true", help="build this one work package and stop, as each step of a run "
                     "does. Without it, run carries on through the routine steps (the review, the builder again after "
                     "a failed review, the module's next work package) until one needs the lead")
    host_args(run)
    run.add_argument("--why", help="reason for choosing --host when the Agents table can route, recorded in flow")
    run.set_defaults(func=run_command.cmd_run)
    review = sub.add_parser("review", help="review a work package that is Ready for Review, or a module's design")
    for flag in ("--module", "--worktree"):
        review.add_argument(flag, required=True)
    review.add_argument("--work-package", help="the id to review, or design for a design review")
    review.add_argument("--kind", choices=("work-package", "design"),
                        help="the kind of review (inferred from --work-package when omitted)")
    review.add_argument("--design", dest="kind", action="store_const", const="design", help="same as --kind design")
    review.add_argument("--brief", action=Joined, help="criteria for judging the design's fitness")
    review.add_argument("--one-step", action="store_true", help="return the review result without starting a revision")
    review.add_argument("--commit", default=None,
                        help="the commit to review (default: the one the work package's Ready for Review record names)")
    host_args(review)
    review.set_defaults(func=review_command.cmd_review)
    plan = sub.add_parser("plan", help="start a planner on a task, and check and merge its plan")
    plan.add_argument("--worktree", required=True)
    plan.add_argument("--task", required=True, action=Joined,
                      help="what the planner is to do; give it more than once to add your own words to a printed command")
    plan.add_argument("--kind", choices=sorted(prompts.PLAN_KINDS),
                      help="the kind of task, whose instructions from the planner skill's tasks/ folder go in the "
                           "planner's prompt: change for what the user changed or answered, or an interface change a "
                           "builder proposed. The script's own commands name the kind for the tasks they build. "
                           "Without it, project when there is no module list yet, and module after that")
    plan.add_argument("--module", type=commandline.module_name_arg,
                      help="limit the planner to one module's folder in the plans folder, and the files outside the "
                           "plans folder and the project files beside the module folders, so it runs beside planners "
                           "of other modules. Without it, the planner may change any file and runs alone")
    plan.add_argument("--label", help="a name for this request, which the work packages it adds keep, so a row of the "
                      "routing plan can say where they go")
    plan.add_argument("--merge-kept", metavar="BRANCH",
                      help="merge the plan an earlier turn on this task left on BRANCH, without a new planner turn, "
                           "when it couldn't merge only because the main branch failed its test command on its own")
    plan.add_argument("--one-step", action="store_true", help="run this one planner and stop. Without it, plan "
                      "carries on into the design review of each module it left owed one, and a planner revision each time a "
                      "design review asks for changes")
    host_args(plan)
    plan.add_argument("--why", help="reason for choosing --host when the Agents table can route, recorded in flow")
    plan.set_defaults(func=plan_command.cmd_plan)
    watch = sub.add_parser("watch", help="wait in the background, and end to wake the lead at its check-in or at a "
                                         "warning sign, with a summary of the build")
    watch.add_argument("--worktree", default=".")
    watch.add_argument("--runs", action="store_true", help="also end when a run, review or plan of this repository "
                       "ends, for a lead whose host doesn't wake it when a background command ends")
    watch.set_defaults(func=report_commands.cmd_watch)
    sup = sub.add_parser("supervise", help="the repository's supervisor, which keeps the builders busy and wakes the "
                                           "lead; every command starts it, so the lead runs it only to look or stop it")
    sup.add_argument("--worktree", default=".")
    sup_what = sup.add_mutually_exclusive_group()
    sup_what.add_argument("--status", action="store_true", help="say whether it runs, how it reaches the lead, and "
                          "its last wake")
    sup_what.add_argument("--stop", action="store_true", help="stop it until the lead carries on")
    sup_what.add_argument("--test-wake", action="store_true", help="send the lead a test message the way the "
                          "supervisor would wake it")
    sup.set_defaults(func=maintenance_commands.cmd_supervise)
    merge_p = sub.add_parser("merge", help="queue this worktree's commits to be rebased, tested with the test "
                                           "command and merged, alone or in a batch with other waiting branches")
    merge_p.add_argument("--worktree", default=".")
    merge_p.add_argument("--no-check", action="store_true", help="skip the test command")
    merge_p.set_defaults(func=merge_commands.cmd_merge)
    ready = sub.add_parser("ready", help="say what each module's next work package is waiting for")
    ready.add_argument("--worktree", default=".")
    ready.set_defaults(func=state_commands.cmd_ready)
    status = sub.add_parser("status", help="list every work package with its status, blockers and last verdict")
    status.add_argument("--module")
    status.add_argument("--worktree", default=".")
    status.add_argument("--format", choices=["text", "md"], default="text",
                        help="md: the user's page, STATUS.md, as the script writes it")
    status.set_defaults(func=state_commands.cmd_status)
    migrate = sub.add_parser("migrate", help="bring a project to the current layout and names, and move "
                                             "committed evidence into the working folder")
    migrate.add_argument("--worktree", default=".")
    migrate.add_argument("--to", help="also move the whole plans folder here, and change the Plans line to match "
                                      "(for example docs/plans)")
    migrate.add_argument("--branch", action="store_true",
                         help="bring this worktree's own commits, made before the main branch was migrated, over to "
                              "the new names and rebase them onto it, holding only the module's run lock")
    migrate.add_argument("--module", help="with --branch: the module the worktree builds, when the script can't tell")
    migrate.add_argument("--commit-map", help="after history was rewritten, a file of `old new` commit hash pairs "
                                              "(such as .git/filter-repo/commit-map): point the records and the run "
                                              "state at the new hashes")
    migrate.set_defaults(func=maintenance_commands.cmd_migrate)
    rename = sub.add_parser("rename", help="rename milestone IDs across the plans, such as G4 to "
                                           "milestone/apple-reconstruction")
    rename.add_argument("--worktree", default=".")
    rename.add_argument("--milestone", action="append", metavar="OLD=new-slug",
                        help="an old milestone ID and its new slug; repeat for each milestone")
    rename.set_defaults(func=maintenance_commands.cmd_rename)
    nxt = sub.add_parser("next", help="say what to do after a failed review, and print the command")
    for flag in ("--module", "--worktree", "--work-package"):
        nxt.add_argument(flag, required=True)
    nxt.add_argument("--within-design", choices=("split", "trim"),
                     help="the lead confirmed this change unblocks the work within the approved design")
    nxt.set_defaults(func=state_commands.cmd_next)
    unblock = sub.add_parser("unblock", help="put a blocked work package back in the queue")
    for flag in ("--module", "--worktree"):
        unblock.add_argument(flag, required=True)
    unblock.add_argument("--work-package", help="the blocked work package (default: the module's one blocked work package)")
    unblock.add_argument("--retry-reason", help="lead decision: the changed approach within existing scope and spending authority")
    unblock.set_defaults(func=state_commands.cmd_unblock)
    adopt_p = sub.add_parser("adopt", help="commit and merge plan files, such as a changed vision and scope document or glossary")
    adopt_p.add_argument("--worktree", default=".")
    adopt_p.add_argument("--message", help="the commit message (default: names the files)")
    adopt_p.add_argument("--then", metavar="COMMAND", help="the command adopt was run for, which it gives back as its "
                         "`next` once the files are merged. A result that sends the lead to adopt sets it")
    adopt_p.add_argument("paths", nargs="*", help="plan files to merge (default: every unmerged one)")
    adopt_p.set_defaults(func=human_commands.cmd_adopt)
    pause = sub.add_parser("pause", help="stop the runs in this repository, and their agents, cleanly")
    pause.add_argument("--module")
    pause.add_argument("--worktree", default=".")
    pause.set_defaults(func=state_commands.cmd_pause)
    thread_p = sub.add_parser("thread", help="stop, pause, resume or clear the queue of a Codex thread a run "
                                             "started in the Codex app, or report its state")
    thread_p.add_argument("action", choices=["stop", "pause", "resume", "unqueue", "status"])
    thread_p.add_argument("--module", help="the module whose latest run's thread to act on")
    thread_p.add_argument("--thread", help="the thread's id, for a review's or planner's thread")
    thread_p.add_argument("--worktree", default=".")
    thread_p.add_argument("--message", help="resume: the message the resumed goal starts from (default: "
                                            f"{prompts.CONTINUE_GOAL!r})")
    thread_p.set_defaults(func=thread_commands.cmd_thread)
    human = sub.add_parser("human", aliases=["owner"],  # `owner`: its name before 2.2
                           help="record a decision the user gave the lead in chat")
    human.add_argument("action", choices=["accept", "rereview", "reopen", "scope", "release", "feedback",
                                          "ask", "answer", "dismiss", "hold", "unhold", "consent", "withdraw"])
    human.add_argument("--worktree", required=True)
    human.add_argument("--module")
    human.add_argument("--work-package")
    human.add_argument("--id", help="a stable name for an ask, hold or consent")
    human.add_argument("--option", action="append", help="ask: an option to offer the user (repeatable)")
    human.add_argument("--recommendation", help="ask: the lead's recommendation")
    human.add_argument("--meanwhile", help="ask: what the lead does while waiting")
    human.add_argument("--design-approval", action="store_true", help="ask: hold the module for the user's design approval")
    human.add_argument("--kind", help="consent: the action covered, such as cleanup")
    human.add_argument("--scope", help="consent: the exact scope, such as done-captures")
    human.add_argument("--text", dest="text",
                       help="accept, rereview, reopen, scope and release: the user's words, as given; dismiss, hold and unhold: the reason (feedback, answer, consent and withdraw take --said)")
    human.add_argument("--reason", dest="text", help=argparse.SUPPRESS)  # its name before --text
    human.add_argument("--said", help="feedback, answer, consent and withdraw: the user's words, as they gave them")
    human.add_argument("--asked", help="feedback and ask: the question the lead put to the user")
    human.add_argument("--item", action="append", help="feedback: an item the user's words cover (repeatable)")
    human.set_defaults(func=human_commands.cmd_human)
    defect = sub.add_parser("defect", help="record a fault in the orchestration script")
    defect.add_argument("text", help="what happened, with enough detail to find the run or command")
    defect.add_argument("--worktree", default=".")
    defect.set_defaults(func=human_commands.cmd_defect)
    builders = sub.add_parser("builders", help="show or set how many builders may run at once")
    builders.add_argument("--worktree", default=".")
    builders.add_argument("--set", type=int, metavar="N", help="the lead's working number of builders")
    builders.add_argument("--why", help="what the working number is for, such as the machine's load")
    builders.add_argument("--clear", action="store_true", help="remove the working number")
    builders.set_defaults(func=state_commands.cmd_builders)
    quota = sub.add_parser("quota", help="show each host's quota windows, banked resets and their plans, and the "
                           "Codex forecast")
    quota.add_argument("--worktree", help="also forecast this repository's open work packages")
    quota.add_argument("--host", choices=config.BUILT_IN_HOSTS, help="only this host")
    quota.add_argument("--refresh", action="store_true", help="read every host now, not the last ten minutes' reading")
    quota.add_argument("--plan", nargs=2, metavar=("agree|withdraw", "RESET_ID"),
                       help="record that the user agreed (or withdrew) the plan for a banked reset; routing then "
                            "favours its host. Never redeems it")
    quota.add_argument("--said", help="with --plan agree: the user's own words")
    quota.add_argument("--bank", choices=config.BUILT_IN_HOSTS,
                       help="record a banked reset the user says this host gave "
                       "them, for a host whose resets the script can't read")
    quota.add_argument("--expires", help="with --bank: when it expires, such as 2027-03-08")
    quota.add_argument("--title", help="with --bank: what the host calls it")
    quota.add_argument("--redeemed", metavar="RESET_ID", help="record that the user redeemed a banked reset they "
                       "told the script about")
    quota.add_argument("--budget", type=float, default=120.0, help="seconds to spend reading rollouts")
    quota.add_argument("--json", action="store_true", help="the full report, as JSON")
    quota.set_defaults(func=model_commands.cmd_quota)
    route = sub.add_parser("routing", help="where each kind of new work goes now and why, and what changes next")
    route.add_argument("--worktree", default=".")
    route.set_defaults(func=model_commands.cmd_routing)
    models = sub.add_parser("models", help="show the model catalogue: what each model is for, its efforts and list "
                            "price, and what in the Agents table is out of date")
    models.add_argument("--worktree", help="also check this project's Agents table against the catalogue")
    models.add_argument("--host", choices=config.BUILT_IN_HOSTS)
    models.add_argument("--json", action="store_true")
    models.set_defaults(func=model_commands.cmd_models)
    prof = sub.add_parser("settings", aliases=["profile"], help="print the project settings, as the script reads them")
    prof.add_argument("--worktree", default=".")
    prof.add_argument("--template", action="store_true", help="print a new ORCHESTRATE.md to fill in, with a note on "
                      "each line the script reads, and exit")
    prof.add_argument("--set", nargs=2, metavar=("LABEL", "VALUE"), help="set one settings line on the main branch, "
                      "such as --set Builders 'two Claude builders'")
    prof.add_argument("--said", help="with --set: the user's words, as they gave them in chat, kept in the commit")
    prof.add_argument("--host", help="also check that host's loader (default: the settings' `Default host`, else the host this command runs inside, else the only one installed, else codex)")
    prof.set_defaults(func=state_commands.cmd_settings)
    check = sub.add_parser("check", help="run a work package's checks in a tree as it stands, saving nothing")
    check.add_argument("--module", required=True)
    check.add_argument("--work-package", required=True)
    check.add_argument("--worktree", default=".", help="the tree to run the checks in (default: here)")
    check.add_argument("--plans-from", help="the worktree whose done-when file to read (default: --worktree)")
    check.add_argument("--timeout", type=float, default=item_checks.CHECK_TIMEOUT_S,
                       help="seconds per check (default: the limit the script's own run gives it)")
    check.add_argument("--json", action="store_true", help="the full result, as JSON")
    check.add_argument("--items-only", action="store_true",
                       help="run only the items' checks, each under its own lock, and not the project's test command")
    check.set_defaults(func=merge_commands.cmd_check)
    cost = sub.add_parser("cost", help="show tokens used per work package on this machine")
    cost.add_argument("--worktree", default=".")
    cost.add_argument("--module", help="only this module")
    cost.add_argument("--since", type=float, help="only the last this many hours")
    cost.add_argument("--json", action="store_true")
    cost.set_defaults(func=report_commands.cmd_cost)
    report = sub.add_parser("report", help="print the facts for the lead's answer when the user asks how the build "
                                           "is going")
    report.add_argument("--worktree", default=".")
    report.add_argument("--since", default=None, help="hours, such as 24, or a time, such as 2026-11-17T09:00 "
                                                      "(default: since the last report, else the last 24 hours)")
    report.add_argument("--write", nargs="?", const=True, default=None, metavar="PATH",
                        help="write it to a file the user can open instead (default <git common dir>/orchestrate/"
                             "reports/<date>-<time>.md), with links relative to that file")
    report.set_defaults(func=report_commands.cmd_report)
    hist = sub.add_parser("history", help="copy this repository's Claude and Codex sessions into the delivery "
                                          "history, and print what it holds")
    hist.add_argument("--worktree", default=".")
    hist.add_argument("--json", action="store_true", help="the summary: totals, errors by kind, the latest errors and "
                                                          "the costliest work packages")
    hist.add_argument("--full", action="store_true", help="read every session file again from the start")
    hist.add_argument("--budget", type=float, default=600.0, help="seconds to spend reading (default %(default)g); a "
                                                                  "later run carries on")
    hist.set_defaults(func=report_commands.cmd_history)
    dash = sub.add_parser("dashboard", help="write the delivery dashboard: cost, agents, work packages, errors and "
                                            "versions, as one HTML file")
    dash.add_argument("--worktree", default=".")
    dash.add_argument("--out", help="where to write it (default: dashboard.html in the history folder)")
    dash.add_argument("--open", action="store_true", help="open it in the browser")
    dash.add_argument("--json", action="store_true", help="print the records the page draws, for an agent")
    dash.add_argument("--no-sweep", action="store_true", help="draw what the history holds, without reading new "
                                                              "sessions first")
    dash.add_argument("--budget", type=float, default=120.0, help="seconds to spend reading new sessions")
    dash.set_defaults(func=report_commands.cmd_dashboard)
    serve = sub.add_parser("serve", help="serve the live project page on this machine")
    serve.add_argument("--worktree", default=".", help="top of the checkout to show")
    serve.add_argument("--port", type=int, default=8787, help="loopback port (default: 8787, or 0 for a free port)")
    serve.set_defaults(func=report_commands.cmd_serve)
    flow = sub.add_parser("flow", help="show the wake overview of delivery, stalled work and resources")
    flow.add_argument("--worktree", default=".")
    flow.add_argument("--since", type=float, help="set the movement and flow windows in hours")
    flow.add_argument("--check-details", action="store_true", help="include the latest attempt for every historical check command")
    flow.set_defaults(func=report_commands.cmd_flow)
    main_check = sub.add_parser("main-check", help="run a slow check on the main branch's tip, once for every commit "
                                                   "merged since its last run, or list the checks")
    main_check.add_argument("name", nargs="?", help="the check, as a `Main-branch check <name>:` line declares it "
                                                    "(default: list every check's latest result)")
    main_check.add_argument("--worktree", default=".")
    main_check.add_argument("--start", action="store_true", help="start a run on the main branch's tip now, unless "
                            "one is in flight, without waiting for it")
    main_check.add_argument("--due", action="store_true", help="start each check (or the one named) that is due: "
                            "the main branch has moved since its last run and its `every` has passed")
    main_check.add_argument("--stop", action="store_true", help="stop the run in flight of the named check, as when "
                            "you judge its failures to be load rather than code")
    main_check.add_argument("--hold", metavar="WHY", help="start no scheduled run of the named check, or of every "
                            "check, until --release, as while the machine is unhealthy")
    main_check.add_argument("--release", action="store_true", help="end a --hold")
    main_check.add_argument("--runner", action="store_true", help=argparse.SUPPRESS)
    main_check.add_argument("--force", action="store_true", help=argparse.SUPPRESS)
    main_check.set_defaults(func=maintenance_commands.cmd_main_check)
    clean = sub.add_parser("cleanup", help="list what orchestrate keeps on this computer, by kind and size, and "
                                           "remove it with --yes")
    clean.add_argument("--worktree", default=".")
    remove = clean.add_mutually_exclusive_group()
    remove.add_argument("--apply", action="store_true", help="remove disposable checkouts without evidence consent")
    clean.add_argument("--kind", action="append", choices=sorted(cleanup.CLEANUP_KINDS),
                       help="what to clear, repeatable (default: " + ", ".join(cleanup.CLEANUP_DEFAULT) + "): " +
                       "; ".join(f"{k}: {v}" for k, v in cleanup.CLEANUP_KINDS.items()))
    clean.add_argument("--older-than", type=float, metavar="DAYS", help="only what last changed more than this many "
                                                                         "days ago")
    remove.add_argument("--yes", action="store_true", help="remove the listed files with the user’s consent")
    clean.add_argument("--json", action="store_true", help="the full list, every path with its size, as JSON")
    clean.set_defaults(func=maintenance_commands.cmd_cleanup)
    runs = sub.add_parser("runs", aliases=["loops"], help="list every run, review and plan running on this machine")  # `loops` before 2.1.0
    runs.add_argument("--worktree", "--repo", dest="repo", help="only runs in the repository holding this path")
    runs.add_argument("--json", action="store_true", help="one JSON object, for a lead")
    runs.set_defaults(func=state_commands.cmd_loops)
    lock = sub.add_parser("lock", help="run a command under a lock shared by every worktree of the repository; "
                                       "NAME.alone takes a shared resource for this command alone")
    lock.add_argument("--worktree")
    lock.add_argument("--wait", metavar="DURATION")
    lock.add_argument("name")
    lock.add_argument("command_args", nargs=argparse.REMAINDER)
    lock.set_defaults(func=job_commands.cmd_lock)
    locks = sub.add_parser("locks", help="show who holds each lock of the repository, and who is queued for it")
    locks.add_argument("--worktree", default=".")
    locks.add_argument("--json", action="store_true")
    locks.set_defaults(func=job_commands.cmd_locks)
    background = sub.add_parser("background", help="start a long command as a background job, logged under the git "
                                                   "directory; `wait` waits for it")
    background.add_argument("--worktree", help="the worktree the job belongs to and runs in (default: here)")
    background.add_argument("--log", help="where its output goes (default: a file under <git dir>/orchestrate/jobs)")
    background.add_argument("--timeout", type=float, help="stop the job after this many seconds")
    background.add_argument("command_args", nargs=argparse.REMAINDER,
                            help="-- COMMAND... (one argument runs in the shell)")
    background.set_defaults(func=job_commands.cmd_background)
    jobs = sub.add_parser("jobs", help="list this worktree's background jobs and whether each is still running")
    jobs.add_argument("--worktree", default=".")
    jobs.add_argument("--json", action="store_true")
    jobs.set_defaults(func=job_commands.cmd_jobs)
    wait = sub.add_parser("wait", help="block until a background job ends or its log matches, then print its last "
                                       "lines")
    wait.add_argument("job", nargs="?", help="a job id or pid from `background` or `jobs`")
    wait.add_argument("--worktree", default=".")
    wait.add_argument("--file", help="wait on this log instead of a job (with --pid or --until)")
    wait.add_argument("--pid", type=int, help="with --file: stop when this process ends")
    wait.add_argument("--until", help="stop when the log's end matches this regular expression")
    wait.add_argument("--timeout", type=float, default=background_jobs.JOB_WAIT_S,
                      help="seconds before returning anyway "
                      f"(default {background_jobs.JOB_WAIT_S:.0f}, under Claude's ten-minute Bash limit)")
    wait.add_argument("--lines", type=int, default=background_jobs.JOB_TAIL_LINES,
                      help="how many of the log's last lines to print")
    wait.set_defaults(func=job_commands.cmd_wait)
    # Old command names (owner, profile, loops) still run, but the help lists only the glossary's names.
    sub.metavar = "{" + ",".join(a.dest for a in sub._choices_actions) + "}"
    for p, action in ((sub.choices[a.dest], a) for a in sub._choices_actions):
        action.metavar = action.dest
        p.formatter_class = argparse.RawDescriptionHelpFormatter
        p.description = action.help[:1].upper() + action.help[1:] + "."
        p.epilog = help_texts.COMMAND_HELP.get(action.dest)
    return parser


def main() -> None:
    """Every way a command ends leaves one JSON line last on stdout, and the exit status says which kind it is: 0
    when the line is the command's own result, 2 when the parser refused the command line (ERROR, with `usage`), 1
    when a check stopped it (ERROR) or the script failed (SCRIPT_FAILED). `merge`, `check`, `lock`, `wait`
    and `main-check` keep the statuses their usage gives."""
    argv = sys.argv[1:]
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
        if args.func is human_commands.cmd_human and args.action in ("accept", "rereview", "reopen", "scope", "release",
                                                                     "feedback"):
            if not args.module or not args.work_package:
                parser.error(f"human {args.action} needs --module and --work-package")
        if args.func is review_command.cmd_review:
            if args.kind == "design" and args.work_package is None:
                args.work_package = "design"
            if not args.work_package:
                parser.error("review needs --work-package ID or --kind design")
            if args.kind and args.kind != ("design" if args.work_package == "design" else "work-package"):
                parser.error("--kind and --work-package select different kinds of review")
            if args.brief and args.work_package != "design":
                parser.error("--brief is for a design review")
    except UsageError as e:
        command = commandline.argv_target(argv)["command"]
        sub = parser._subparsers._group_actions[0].choices.get(command)
        message = e.message
        if sub:
            # argparse suggests nothing for a misspelt flag, and reports a missing required flag before an unknown
            # one, so the closest of the command's own flags is named for each word it doesn't know
            flags = [o for action in sub._actions for o in action.option_strings]
            near = {w: m[0] for w in (x.split("=", 1)[0] for x in argv[1:]) if w.startswith("--") and w not in flags
                    and (m := difflib.get_close_matches(w, flags, n=1, cutoff=0.6))}
            if near:
                message += "; " + ", ".join(f"maybe you meant {m} for {w}" for w, m in near.items())
        emit.stop_with("ERROR", message, argv, 2, usage=(sub or e.parser).format_usage().strip(),
                       next=commandline.next_cmd(
            commandline.loop_cmd(*([command] if sub else []), "--help"), "lead",
            "the command line was refused, so nothing ran; fix it from the usage and run it again"))
    worktree = getattr(args, "worktree", None)
    if worktree and args.func is not model_commands.cmd_quota:
        runtime.QUOTA_WORKTREE[:] = [Path(worktree).resolve()]
    if worktree and getattr(args, "command", None) and args.func not in (report_commands.cmd_serve,
                                                                         state_commands.cmd_loops) and \
            (args.func is not run_command.cmd_run or (Path(worktree).is_dir() and
             repository.git(Path(worktree), "rev-parse", "--show-toplevel").returncode == 0)):
        supervisor.supervise_hook(args.command, Path(worktree).resolve(), steer=supervisor.steers_work(args))
    try:
        if args.func is run_command.cmd_run and (args.host
                                                 or args.review_host) and not args.why and Path(worktree).is_dir() and \
                repository.git(Path(worktree), "rev-parse",
                               "--show-toplevel").returncode == 0 and routine_steps.saved_legacy_run(Path(worktree),
                                                                                                     argv):
            try:
                prof = settings.profile(Path(worktree), flat_ok=True, old_ok=True, read_tip=True)
            except (OSError, SystemExit):
                pass
            else:
                argv = routine_steps.legacy_run_words(argv, prof)
                args = parser.parse_args(argv)
        if args.func is run_command.cmd_run and args.message and Path(worktree).is_dir() and \
                repository.git(Path(worktree), "rev-parse", "--show-toplevel").returncode == 0:
            run_command.forward_run_message(args, Path(worktree).resolve(), args.module)
        if not runtime.STEPS_PARENT or argv[:1] == ["review"]:  # a review step's file is its own
            result_files.mark_running(argv, worktree)
        chained = args.func in (run_command.cmd_run, plan_command.cmd_plan)
        if chained and not args.one_step and not runtime.STEPS_PARENT and not (
                getattr(args, "checks_only", False) or getattr(args, "quiet", False)):
            routine_runner.run_steps(args, argv)
        else:
            args.func(args)
    except repository.WriteBlocked as e:
        stop_on_write(args, e)
    except OSError as e:  # the script's own files under .git: its locks, run state and clean checkouts
        if e.errno not in (errno.EPERM, errno.EACCES, errno.EROFS):
            stop_crashed(argv, worktree)
        stop_on_write(args, repository.WriteBlocked(e.filename, e.strerror or str(e)))
    except SystemExit as e:
        if isinstance(e.code, str):  # a check that stopped the command, raised as SystemExit("error: ...")
            emit.stop_with("ERROR", e.code, argv, 1, worktree)
        raise
    except KeyboardInterrupt:
        emit.stop_with("ERROR", "the command was interrupted before it finished", argv, 130, worktree)
    except Exception:
        stop_crashed(argv, worktree)
    result_files.unmark(None)


def stop_crashed(argv: list[str], worktree: str | None) -> None:
    """SCRIPT_FAILED for an error in the script itself, with the traceback on stderr and its last lines in the result."""
    import traceback
    text = traceback.format_exc()
    print(text, file=sys.stderr)
    emit.stop_with("SCRIPT_FAILED", text.strip().splitlines()[-1], argv, 1, worktree,
                   traceback=text.strip().splitlines()[-6:], next=commandline.next_cmd(
                  commandline.loop_cmd(*argv), "lead",
                  "this is a fault in the script, not in the project; run the command again "
                                           "once, and if it fails the same way, tell the user, with the traceback"))


def stop_on_write(args: argparse.Namespace, e: repository.WriteBlocked) -> None:
    """One result line for a write the sandbox refused or a lock someone holds, naming the path and the fix."""
    again = shlex.join(["python3", str(config.LOOP), *sys.argv[1:]])
    if args.func is merge_commands.cmd_merge:
        line = {"result": "FAILED", "detail": e.reason(), "blocked_write": e.fields()["blocked_write"]}
    else:
        line = {"result": "SCRIPT_FAILED", **e.fields(), "next": commandline.next_cmd(
            again, "lead", "the lock is held; run the command again once it's free" if e.held else
            "run the same command outside the sandbox, or with escalation")}
    line = result_files.fit_nexts(line)
    for path in runtime.MARKED:  # the RUNNING line this command left would otherwise outlive it
        try:
            path.write_text(json.dumps(line) + "\n")
        except OSError:
            pass
    runtime.MARKED.clear()
    print(json.dumps(line))
    sys.exit(1)
