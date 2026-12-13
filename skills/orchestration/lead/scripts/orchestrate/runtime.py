"""What this process is doing: the stop flag and the per-process state the commands share."""
from __future__ import annotations

import os
import threading
import time

from orchestrate import config


SERVING_READ_ONLY = threading.Event()  # set while `serve` runs: it uses the same readers without creating local
# state or updating caches


LAST_PROFILE: dict = {}  # the settings this process read last, for `other_host` where a caller has none to hand


_HELP: dict = {}  # (binary, subcommand...) -> what its --help printed, asked once per binary


EVIDENCE_HERE: dict = {}  # git common dir -> the `Evidence:` path the settings last named, for the script's checkouts


RUN_HERE: dict = {}  # this process's own run, which outranks the file


STOP = threading.Event()  # set by `pause` (SIGTERM) or Ctrl-C: the current agent stops and the script reports PAUSED
_HELD = []  # open lock files, kept for the life of the process


LIVE: dict = {}  # this process's record while it has one; empty when it has none or it couldn't be written
_LIVE_LOCK: list = []  # the handle holding the record's lock
_RUN_LOCKS: list = []  # (path, handle) for each run lock this process holds


CONTEXT: dict = {}  # what this process is doing (role, module, work package, task), for the usage ledger


HOSTS_USED: set = set()  # hosts this process ran turns on; the Codex quota block goes only on Codex results
_COMMON: dict = {}  # worktree -> git common dir, so the ledger costs one git call per tree


PLAN_SCOPE: list[str] = []  # the module this process's planner is limited to, when `plan --module` names one


_TREE_HOLDS: dict = {}  # checkout path -> the open handle of its shared use lock, for this process's lifetime


QUOTA_WORKTREE: list = []     # the worktree a command runs on, for the result line's plan forecast


TURN_USAGE: dict = {}  # the tokens the last turn's host reported; empty when it reported none
TURN_SIZE: dict = {}  # how full the last turn left its session, `context` of `window` tokens, where the host says
TURN_STOP: dict = {}  # why the script stopped the last turn, with the tool call that was open; empty when it didn't


WARNINGS: list = []  # the launch's preflight warnings, for the result line


EMIT_EXTRA: dict = {}  # fields every later result line of this process carries, e.g. the design review `run` ran
LAUNCH_HOSTS: set = set()  # hosts this process resolved a launch for


COMMAND_STARTED = [time.time()]


MARKED: dict = {}  # result file -> its text before this command marked it (None when there was none)
MARKED_TIMES: dict = {}  # result file -> its modification time before this command marked it


_VERSIONS: dict = {}


#
# Off by default: the script runs `codex exec` and `claude -p` headless, through agent-relay, so nothing opens in
# either app and headless Codex threads stay out of the app's Recents. With ORCHESTRATE_VISIBLE=1, on a Mac where the
# Codex app is running, Codex turns run in the app instead, where the user can watch, steer, pause and take over;
# the script still drives every turn and checks every Ready for Review itself. That path is agent-relay's
# experimental Codex app mode (relay/experimental/codex_app.py): OpenAI documents no way for another program to run
# a turn in the app (openai/codex#40134), so it rests on undocumented behaviour, and is re-checked after each update.
#
# Codex: a short-lived `codex app-server` creates the thread and runs one tiny bootstrap turn, so the session file
# records the model, effort and sandbox the app then resumes with. Each loop turn queues the prompt (`codex queue`)
# and fires `codex://threads/wake/<id>`; the app's own app-server runs it. The loop follows the thread's session file
# until the turn (and any goal turns the app chains after it) has ended.
# Threads whose last visible turn the script stopped on a hung tool call, with the call's name. In Thrum, 13 Nov, the
# app then held the queued message that resumes the thread, and the run waited out the 2-hour turn limit on it.
HUNG_THREADS: dict = {}

# Stopping a turn the app runs needs the app-server that runs it. The app's own talks only to the app, so the script
# can stop a turn only when the app runs on the shared app-server daemon (`codex app-server daemon start`, then the
# app started with CODEX_APP_SERVER_USE_LOCAL_DAEMON=1), whose control socket every client can reach. Otherwise only
# the user can stop it, in the app. A short-lived app-server can still change a goal's status and delete queued
# messages, because every app-server shares the thread store.
#
# Claude: Claude Code documents no way to show a running `claude -p` session in Desktop, so Claude turns always run
# headless. `claude --desktop --resume <id>` (agent-relay's `open`) hands a session to Desktop once its turn has
# ended, and a session open in another Claude Code process is never written to by the script at the same time.

SESSION_PATH: dict = {}  # which path the last turn ran on, for the result line


STEPS_PARENT = os.environ.pop(config.STEPS_ENV, None)  # in a step's process, the pid of the command running the steps


# a `run` step after the steps' first: its builder is back
STEP_RETURNING = bool(os.environ.pop(config.RETURNING_ENV, None))
STEPS_RUN: list = []  # the steps this process ran, each with its result, for its own result line
STEP_LINES: list = []  # each step's whole result line, for the result files of the modules the steps passed through


REPEATING_RUNS: dict = {}  # module: how its last two supervisor-started runs both ended, which `watch` names
NO_WORKTREE: set = set()  # modules the supervisor couldn't start for want of a worktree, which `watch` names


WAKE_CONTEXT: dict = {}  # set in main for a lead's command: what emit needs to say whether the lead can be woken
