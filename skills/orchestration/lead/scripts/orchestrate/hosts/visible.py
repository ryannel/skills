"""Turns the desktop apps show, for a lead who wants to watch the sessions."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from relay import claude as relay_claude

from orchestrate import config
from orchestrate import helpers
from orchestrate import runtime
from orchestrate import processes
from orchestrate import registry
from orchestrate import quiet_window
from orchestrate.hosts import codex_desktop
from orchestrate.hosts import headless_turns


START_S = 120.0  # how often a queued turn that hasn't started is woken again
STALL_START_S = 3 * 3600.0  # how long a turn may stay queued (the app asleep or busy) before it's given up on
POLL_S = 1.0


def visible_unavailable(host: str) -> str | None:
    """Why `host` can't run a session its desktop app shows, or None when it can."""
    if os.environ.get("ORCHESTRATE_VISIBLE", "") in ("", "0"):
        return "headless is the default (ORCHESTRATE_VISIBLE=1 shows sessions in the apps)"
    if sys.platform != "darwin":
        return "the apps' session links are macOS-only"
    if host == "codex":
        if not Path(config.CODEX_APP_CLI).exists():
            return "the Codex app isn't installed"
        if not codex_desktop.codex_app_running():
            return "the Codex app isn't running"
        return None
    return ("Claude Code documents no way to show a running headless session in Desktop; `claude --desktop --resume` "
            "hands a session over once its turn has ended")


def open_link(url: str) -> bool:
    """Hands a deep link to the app that owns its scheme, in the background. Works with the screen locked."""
    try:
        return subprocess.run(["open", "-g", url], capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def codex_visible_turn(prof: dict, model: str, effort: str, worktree: Path, prompt: str, thread: str | None,
                       timeout_s: float, role: str, title: str) -> tuple[int, str | None, str, str, str | None]:
    """One loop turn on a thread the Codex app runs and shows. The same contract as a headless turn: (exit code,
    thread id, last agent message, error text, None); the pin check reads the same rollout file."""
    try:
        if thread is None:
            thread = codex_desktop.codex_thread_create(prof, model, effort, worktree, role, title)
        if not codex_desktop.CODEX_CONTROL_SOCK.exists():
            runtime.SESSION_PATH["path_note"] = ("the script can't stop this thread's turns, because the Codex app "
                                                 "runs them "
                                                 "in its own app-server; on a pause or timeout the user stops the turn "
                                                 "in "
                                                 "the app")
        rollout = registry.rollout_for(thread)
        offset = rollout.stat().st_size if rollout else 0
        registry.loop_note(session=thread, transcript=str(rollout) if rollout else runtime.LIVE.get("transcript"))
        codex_desktop.codex_queue(thread, prompt)
        if not open_link(f"codex://threads/wake/{thread}"):
            raise RuntimeError("couldn't open the wake link")
    except (OSError, RuntimeError, TimeoutError, ValueError, KeyError, subprocess.SubprocessError) as e:
        return 1, thread, "", f"the Codex app path failed: {type(e).__name__}: {e}", None

    began = time.time()
    limit = processes.TimeLimit(timeout_s, (lambda: registry.merge_waiting(worktree)) if role == "build" else None)
    running, started, quiet, woken = set(), False, began, 0
    message, error, aborted = "", "", False
    quiet_stop = quiet_paused_goal = False
    quiet_requested = None
    hung_before = runtime.HUNG_THREADS.pop(thread, None)
    step_before = runtime.LIVE.get("step")
    # The app runs the tools, so the script follows the calls in the rollout file, as it does for `codex exec`: a
    # visible review in Thrum waited 30 minutes on a Computer Use call that never answered.
    watch = headless_turns.HeadlessWatch("codex", None)

    def stop_turn() -> None:
        """Stops the turn in the app, and says so in the result when the app wouldn't, because the turn then works
        on with nothing following it. An app that isn't running has no turn to stop. When the turn can't be stopped
        its goal is still paused, so the app chains no goal turn after it, and its queued messages are removed; `run`
        sets the goal active again."""
        if not codex_desktop.codex_interrupt(thread) and not visible_unavailable("codex"):
            why = codex_desktop.CODEX_WHY.get(thread)
            if codex_desktop.goal_status(thread) == "active":
                codex_desktop.codex_goal_activate(thread, "paused")
            codex_desktop.codex_unqueue(thread)
            runtime.SESSION_PATH["turn_not_stopped"] = (f"the Codex app didn't take the stop for thread {thread}, so "
                                                        f"its "
                                                        "turn may still be running" + (f" ({why})" if why else "") +
                                                        ": ask the user to open the thread in the app and stop it "
                                                        "there")
    while True:
        rollout = rollout or registry.rollout_for(thread)
        events, offset = codex_desktop.new_events(rollout, offset)
        for event in events:
            p = event.get("payload") or {}
            kind = p.get("type")
            if event.get("type") == "response_item":
                watch.codex_item(p)
            if event.get("type") == "response_item" and kind == "message" and p.get("role") == "assistant":
                text = [c.get("text", "") for c in p.get("content") or [] if isinstance(c, dict)]
                message = "\n".join(t for t in text if t) or message
            if event.get("type") != "event_msg":
                continue
            if kind == "task_started":
                running.add(codex_desktop.turn_id_of(p))
                started, aborted, quiet = True, False, time.time()
            elif kind in ("task_complete", "turn_complete", "turn_aborted"):
                running.discard(codex_desktop.turn_id_of(p))
                aborted, quiet = kind == "turn_aborted", time.time()
                message = p.get("last_agent_message") or message
                if isinstance(p.get("error"), dict) and p["error"].get("message"):  # e.g. a model the account can't use
                    error = str(p["error"]["message"])[:500]
                for call_id in list(watch.calls):  # a turn's end closes whatever it left open
                    watch.closed(call_id)
            elif kind == "error":
                error = str(p.get("message") or p)[:500]
        if started and runtime.LIVE and runtime.LIVE.get("step") != step_before:
            registry.loop_note(step=step_before)  # the turn started after all
        if runtime.STOP.is_set():
            stop_turn()
            return 130, thread, message, "(stopped)", None
        claim = quiet_window.quiet_for_builder(worktree, role)
        if claim and claim["pid"] != quiet_requested:
            quiet_requested = claim["pid"]
            if codex_desktop.goal_status(thread) == "active":
                quiet_paused_goal = codex_desktop.codex_goal_activate(thread, "paused")
        if (claim and started and running and not quiet_stop and codex_desktop.CODEX_CONTROL_SOCK.exists()
            and not watch.open_call()):
            quiet_stop = codex_desktop.codex_interrupt(thread)
        hung = watch.hung()
        # A visible turn the app won't interrupt still counts as active until the app reports its end.
        if (limit.passed() or hung) and not (claim and started and running):
            if not started:
                codex_desktop.codex_unqueue(thread)
            goal = codex_desktop.goal_status(thread)
            stop_turn()
            if goal == "active":  # Stop pauses the goal; a timeout isn't the user pausing it
                codex_desktop.codex_goal_activate(thread)
            runtime.TURN_STOP.update(headless_turns.stopped_turn(watch, 124, timeout_s))
            if hung:  # like a headless turn the script ends early: the agent is resumed and told about the call
                runtime.HUNG_THREADS[thread] = watch.stopped["name"]
                return 0, thread, message, f"({hung})", None
            return 124, thread, message, "(timed out)", None
        if not started:
            # The app can hold a queued turn a long time (sleep, a busy window), so keep waking it while the message
            # waits; give up early only when the message has gone without a turn starting, or the app is gone.
            waited = time.time() - began
            if hung_before and waited > START_S and not visible_unavailable("codex"):
                codex_desktop.codex_unqueue(thread)
                return 1, thread, "", (f"the Codex app didn't start the turn that resumes the thread after the script "
                                       f"stopped its tool call {hung_before}; the app may still be waiting on that "
                                       "call, so the queued message was removed"), None
            gone = waited > 2 * START_S and (not codex_desktop.codex_queued(thread) or visible_unavailable("codex"))
            if gone or waited > 2 * START_S + STALL_START_S:
                codex_desktop.codex_unqueue(thread)
                return 1, thread, "", ("the Codex app didn't start the queued turn (signed out, or not running?); "
                                       "its queued message was removed"), None
            if waited > START_S * (woken + 1):
                woken += 1 if open_link(f"codex://threads/wake/{thread}") else 0
                # `runs` shows this, so the lead can see a thread the app no longer serves (cut off by a restart, say)
                # instead of waiting out the hours a sleeping app is allowed
                registry.loop_note(step=f"{step_before or 'a turn'}: the Codex app hasn't started it after "
                                   f"{helpers.ago(waited)}; if "
                               f"the thread is stuck, `pause --module` this run and start it again with --fresh")
        elif not running and time.time() - quiet >= codex_desktop.SETTLE_S and not codex_desktop.codex_queued(thread):
            if quiet_stop or quiet_paused_goal:
                registry.loop_note(quiet_interrupted=True)
                return 130, thread, message, "(yielded for a quiet window)", None
            if aborted:
                return 130, thread, message, "the turn was stopped in the Codex app", None
            return (1 if error and not message else 0), thread, message, error, None
        time.sleep(POLL_S)


def claude_live_elsewhere(session: str) -> str | None:
    """How another live Claude Code process holds `session`, from `claude agents --json`, or None: the user may have
    it open, and two processes writing one session at once corrupt it."""
    if not (shutil.which(config.CLAUDE) or Path(config.CLAUDE).is_file()):
        return None
    entry = next((a for a in relay_claude.agents(exe=config.CLAUDE) if a.get("sessionId") == session), None)
    if not entry:
        return None
    return ", ".join(f"{k} {entry[k]}" for k in ("kind", "pid", "status", "state") if entry.get(k)) or "live"
