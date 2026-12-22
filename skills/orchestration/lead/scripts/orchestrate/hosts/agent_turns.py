"""Running one turn of an agent, headless or in an app, and noting what it used."""
from __future__ import annotations

import time
import uuid
from pathlib import Path

from orchestrate import config
from orchestrate import runtime
from orchestrate import processes
from orchestrate import registry
from orchestrate import token_usage
from orchestrate import history_copy
from orchestrate import quiet_window
from orchestrate.hosts import telemetry
from orchestrate.hosts import headless_turns
from orchestrate.hosts import launching
from orchestrate.hosts import visible


def run_turn(host: str, prof: dict, model: str, effort: str, worktree: Path, prompt: str, session: str | None,
             timeout_s: float, role: str = "build", title: str = "") -> tuple[int, str | None, str, str, str | None]:
    """Runs one turn; returns (exit code, session id, last agent message, stderr tail, model the host reported).
    Codex and Claude turns run as sessions their desktop apps show when they can (see `visible_unavailable`), else
    headless; PATH records which, for the result line. 130 means stopped: by `pause`, or by the user in the app.
    The process's record for `runs` notes the turn starting and ending, with its session and tokens."""
    if runtime.LIVE:
        same = bool(session) and session == runtime.LIVE.get("session")
        registry.loop_note(host=host, model=model, effort=effort, session=session, activity_at=time.time(),
                           transcript=runtime.LIVE.get("transcript") if same else None, turn_started_at=time.time(),
                           agent_worktree=str(worktree.resolve()))
    # A Codex turn's tokens are the rise in its session's running total across the turn, both read from the rollout
    # file. `codex exec` prints its own figures only when a turn completes, so a turn stopped at the turn limit
    # recorded none (about 61 million input tokens for one work package in Thrum), and they count a resumed session's
    # cached tokens again (the usage ledger was 83% high). A new session starts from nothing.
    before = (telemetry.session_tokens(host, session).get("total") if session else {}) if host == "codex" else None
    out = _run_turn(host, prof, model, effort, worktree, prompt, session, timeout_s, role, title)
    runtime.HOSTS_USED.add(host)
    if host == "codex":
        after = telemetry.session_tokens(host, out[1])
        runtime.TURN_SIZE.update({k: after[k] for k in ("context", "window") if k in after})
        if before is not None and after.get("total") is not None:
            rise = {k: max(after["total"][k] - (before.get(k) or 0), 0) for k in token_usage.TOKEN_KEYS}
            runtime.TURN_USAGE.clear()
            if any(rise.values()):
                runtime.TURN_USAGE.update(rise, turns=1)
    if host in config.BUILT_IN_HOSTS and not any(k in runtime.TURN_USAGE for k in token_usage.TOKEN_KEYS):
        runtime.TURN_USAGE["incomplete_turns"] = 1  # it ran, but its host showed no tokens (the app, a stop, a failure)
    session_cost = None
    if host == "claude" and isinstance(runtime.TURN_USAGE.get("cost_usd"), (int, float)) and out[1]:
        # Claude's total_cost_usd covers the whole session, resumed turns included, while its token counts are this
        # invocation's own; so this turn's cost is the rise since the session's last total.
        session_cost = runtime.TURN_USAGE["cost_usd"]
        runtime.TURN_USAGE["cost_usd"] = round(max(0.0, session_cost - history_copy.last_session_cost(worktree,
                                                                                                      out[1])), 6)
    history_copy.note_usage(worktree, host, model, effort, out[1], out[0], session_cost, err=out[3])
    if runtime.LIVE:
        new = out[1]
        known = runtime.LIVE.get("transcript") if new and new == runtime.LIVE.get("session") else None
        registry.loop_note(turns=runtime.LIVE.get("turns", 0) + 1, session=new, path=runtime.SESSION_PATH.get("path"),
                           turn_started_at=None,
                           transcript=known or registry.transcript_for(host, new), activity_at=time.time(),
                           usage=token_usage.add_usage(runtime.LIVE.get("usage"),
                                                       runtime.TURN_USAGE) if runtime.TURN_USAGE else runtime.LIVE.get("usage"))
    return out


def _run_turn(host: str, prof: dict, model: str, effort: str, worktree: Path, prompt: str, session: str | None,
              timeout_s: float, role: str, title: str) -> tuple[int, str | None, str, str, str | None]:
    runtime.SESSION_PATH.clear()
    runtime.TURN_USAGE.clear()
    runtime.TURN_SIZE.clear()
    runtime.TURN_STOP.clear()
    why = visible.visible_unavailable(host) if host in config.APP_HOSTS else "not an app host"
    if host in config.BUILT_IN_HOSTS:
        runtime.SESSION_PATH.update(path="headless" if why else "visible", **({"path_reason": why} if why else {}))
        registry.loop_note(path=runtime.SESSION_PATH["path"])
    if host == "codex" and not why:
        return visible.codex_visible_turn(prof, model, effort, worktree, prompt, session, timeout_s, role, title)
    new_id = None
    if host == "claude":
        new_id = None if session else str(uuid.uuid4())
        if session and (live := visible.claude_live_elsewhere(session)):
            return 130, session, "", f"the session is open in another Claude Code process ({live}); the script " \
                                     "won't write to it at the same time", None
    args, env = launching.host_command(host, prof, model, effort, worktree, prompt, session, role, new_id, title)
    watch = headless_turns.HeadlessWatch(host, session or new_id) if host in config.APP_HOSTS else None

    def yield_turn() -> bool:
        if not quiet_window.quiet_for_builder(worktree, role):
            return False
        # A host without a watch doesn't show its tool calls. A queued `merge` may be one it has open, and stopping
        # the turn would take the merge out of the queue.
        if watch.open_call() if watch else registry.merge_waiting(worktree):
            return False
        registry.loop_note(quiet_interrupted=True)
        return True

    stop = {"stop": yield_turn} if role == "build" and runtime.LIVE else {}
    if role == "build":
        # A builder may run `merge` in the foreground, so stopping its turn would take the merge out of the queue.
        # The wait is the queue's and says nothing about the builder, so the turn limit leaves it out.
        stop["uncounted"] = lambda: registry.merge_waiting(worktree)
    code, stdout, stderr = processes.run_proc(args, worktree, timeout_s, env=env, watch=watch, **stop)
    if host == "antigravity":
        if code == 0 and not stdout.strip():
            # `agy -p` is reported to print nothing when its stdout isn't a terminal; run the turn again in a pty
            code, stdout, stderr = processes.run_in_pty(args, worktree, timeout_s, env, **stop)
        for line in headless_turns.agy_denials(stderr):
            runtime.WARNINGS.append(f"Antigravity refused a tool call this turn without stopping it: {line}. Allow it "
                                    f"with "
                                    "`Antigravity permissions:` in the settings, or a `permissions.allow` rule in "
                                    "agy's "
                                    "settings.json")
    runtime.TURN_STOP.update(headless_turns.stopped_turn(watch, code, timeout_s))
    new_session, message, seen, error = headless_turns.parse_output(host, stdout)
    message = message or (watch.message if watch else "")
    runtime.TURN_USAGE.update(token_usage.usage_of(host, stdout))
    if host == "claude":
        runtime.TURN_SIZE.update(telemetry.session_tokens(host, new_session or session or new_id, stdout))
    if error:
        code = code or 1
        stderr = (stderr + "\n" + (error if isinstance(error, str) else message)).strip()[-800:]
    return code, new_session or session, message, stderr[-800:], seen
