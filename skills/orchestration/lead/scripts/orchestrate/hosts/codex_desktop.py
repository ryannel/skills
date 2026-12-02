"""The Codex desktop app's server: threads, queues, goals and interrupts."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from relay import codex as relay_codex
from relay.experimental import codex_app

from orchestrate import config
from orchestrate import runtime
from orchestrate import repository
from orchestrate import worktrees
from orchestrate import registry


def last_event(path: Path | None, marker: str, accept=lambda event: True, block: int = 1 << 16) -> dict | None:
    """The last line of `path` that contains `marker`, parses, and passes `accept`. It reads from the end, because a
    rollout file can hold hundreds of megabytes of screenshots and the line wanted is near the end."""
    try:
        with open(path, "rb") as handle:
            end = handle.seek(0, os.SEEK_END)
            rest = b""
            while end > 0:
                start = max(0, end - block)
                handle.seek(start)
                lines = (handle.read(end - start) + rest).split(b"\n")
                rest = lines.pop(0) if start else b""  # the first piece may be the end of an earlier line
                for line in reversed(lines):
                    if marker.encode() in line:
                        try:
                            event = json.loads(line)
                        except ValueError:
                            continue  # the last line may be mid-write
                        if isinstance(event, dict) and accept(event):
                            return event
                end = start
    except (OSError, TypeError):
        pass
    return None


def goal_status(thread_id: str | None) -> str | None:
    """The thread's goal status (active, paused, blocked, complete), from the app-server's `thread/goal/get`: on the
    shared app-server when it holds the thread, else on a short-lived one."""
    if not thread_id:
        return None
    goal, _ = codex_with_server(thread_id, lambda srv: (srv.call("thread/goal/get", {"threadId": thread_id},
                                                                 timeout=20) or {}).get("goal"))
    return (goal or {}).get("status")


SETTLE_S = 20.0  # quiet time after the last turn ends, so a goal's chained turn isn't mistaken for the end


BOOTSTRAP = ("The orchestrate script started this thread; its task arrives as the next message. "
             "Reply with exactly: ready")


def text_input(text: str) -> list[dict]:
    return [{"type": "text", "text": text, "text_elements": []}]


class CodexAppServer(relay_codex.AppServer):
    """agent-relay's short-lived app-server, on the CLI the Codex app bundles, which shares the app's thread store.
    It creates threads and changes a goal's status or queue; the app's own app-server runs every turn."""

    def __init__(self):
        super().__init__(config.CODEX_APP_CLI)


CODEX_CONTROL_SOCK = config.CODEX_HOME / "app-server-control" / "app-server-control.sock"
CODEX_WHY: dict = {}  # thread -> why the last stop, goal change or unqueue on it didn't happen, for the result


class CodexSharedServer(codex_app.SharedServer):
    """agent-relay's client for the shared app-server daemon's control socket. When the app runs on the daemon,
    `turn/interrupt` here stops a turn as the app's Stop button does."""

    def __init__(self, timeout: float = 10.0):
        super().__init__(timeout, CODEX_CONTROL_SOCK)


def codex_control(thread: str) -> tuple[CodexSharedServer | None, str]:
    """(an open client for the shared app-server, when it runs `thread`; else None and why). The caller closes it."""
    if not CODEX_CONTROL_SOCK.exists():
        return None, ("the Codex app runs this thread in its own app-server, which only the app can reach, and no "
                      f"shared app-server is running (no {CODEX_CONTROL_SOCK})")
    try:
        srv = CodexSharedServer()
    except (OSError, RuntimeError, TimeoutError, ValueError) as e:
        return None, f"the shared app-server at {CODEX_CONTROL_SOCK} refused the connection ({type(e).__name__}: {e})"
    try:
        loaded = srv.call("thread/loaded/list", {}, timeout=20).get("data") or []
    except (OSError, RuntimeError, TimeoutError, ValueError, AttributeError) as e:
        srv.close()
        return None, f"the shared app-server didn't list its threads ({type(e).__name__}: {e})"
    if thread not in loaded:
        srv.close()
        return None, ("the shared app-server doesn't hold this thread, so the Codex app runs it in its own "
                      "app-server, which only the app can reach")
    return srv, ""


def turn_id_of(payload: dict) -> str | None:
    """A rollout event's turn id: `turn_id`, or, on a task_started from app 26.1117, `turn_attribution.turn_id`."""
    return payload.get("turn_id") or (payload.get("turn_attribution") or {}).get("turn_id")


def codex_running_turn(thread: str) -> str | None:
    """The id of the thread's turn that has started and not ended, from its rollout file, or None."""
    path = registry.rollout_for(thread)
    if path is None:
        return None
    started = last_event(path, '"task_started"', lambda e: (e.get("payload") or {}).get("type") == "task_started")
    turn = turn_id_of((started or {}).get("payload") or {})
    if not turn:
        return None
    ended = last_event(path, turn, lambda e: (e.get("payload") or {}).get("type") in (
        "task_complete", "turn_complete", "turn_aborted") and turn_id_of(e["payload"]) == turn)
    return None if ended else turn


def codex_project_for(projects: list[dict], paths: list[str]) -> str | None:
    """The id of the Codex project whose root is, or holds, the first of `paths` that one does (see agent-relay)."""
    return codex_app.project_for(projects, paths)


def codex_thread_create(prof: dict, model: str, effort: str, worktree: Path, role: str, title: str) -> str:
    """Creates a thread recorded with the model, effort and permissions the headless path would use, named `title`,
    and placed in the Codex project that holds the repository, if there is one. Returns its id.

    The project goes on the app server's record (experimental `projectId`). As of the 9 Nov 2026 desktop app, the
    sidebar groups threads by its own assignments, which only the app writes, so these threads still list under
    Recents there; they move under the project if the app starts reading the server's record."""
    sandbox = prof.get("sandbox", "workspace-write")
    if sandbox == "danger-full-access":
        policy = {"type": "dangerFullAccess"}
    else:
        roots = [repository.git_common_dir(worktree)] + [str(Path(r).expanduser()) for r in prof.get("roots") or []]
        policy = {"type": "workspaceWrite", "networkAccess": True, "writableRoots": roots}
    # The app's own app-server runs this thread's turns, in the app's environment, which has no ORCHESTRATE_ROLE;
    # Codex's shell environment policy sets it for the agent's commands, as the headless path's environment does.
    config = {"model_reasoning_effort": effort, "shell_environment_policy.set.ORCHESTRATE_ROLE": role}
    if output := worktrees.build_output_env(worktree, prof, runtime.LIVE.get("module")):
        path = output["ORCHESTRATE_BUILD_OUTPUT"]
        config["shell_environment_policy.set.ORCHESTRATE_BUILD_OUTPUT"] = path
        if policy["type"] == "workspaceWrite":
            policy["writableRoots"].append(path)
    if role in ("review", "plan"):
        config["features.multi_agent"] = False
    approvals = {"approvalPolicy": "on-request", "approvalsReviewer": "auto_review"}
    srv = CodexAppServer()
    try:
        start = {"cwd": str(worktree), "model": model, "threadSource": "user", "sandbox": sandbox, "config": config,
                 **approvals}
        try:
            projects = srv.call("project/list", {}).get("data") or []
            repo = str(Path(repository.git_common_dir(worktree)).parent)
            if project := codex_project_for(projects, [str(worktree.resolve()), repo]):
                start["projectId"] = project
        except (RuntimeError, OSError, KeyError, AttributeError) as e:  # placement is a convenience; never block a launch
            print(f"warning: couldn't find the Codex project for {worktree}: {e}", file=sys.stderr)
        thread = srv.call("thread/start", start)["thread"]["id"]
        srv.call("turn/start", {"threadId": thread, "model": model, "effort": effort, "sandboxPolicy": policy,
                                "input": text_input(BOOTSTRAP), **approvals})
        done = srv.wait_for("turn/completed", timeout=180)
        status = done["params"]["turn"].get("status")
        if status != "completed":
            raise RuntimeError(f"the bootstrap turn ended {status}")
        srv.call("thread/name/set", {"threadId": thread, "name": (title or "orchestrate")[:80]})
    finally:
        srv.close()
    return thread


def codex_interrupt(thread: str) -> bool:
    """The app's Stop button: interrupts the running turn and pauses the thread's goal, through the shared app-server
    when it runs the thread. When it doesn't, it returns False and CODEX_WHY[thread] says why: only the user can then
    stop the turn, in the app."""
    CODEX_WHY.pop(thread, None)
    srv, why = codex_control(thread)
    if srv:
        try:
            if goal_status(thread) == "active":  # first, so no goal turn is chained after the stopped one
                srv.call("thread/goal/set", {"threadId": thread, "status": "paused"})
            if turn := codex_running_turn(thread):
                srv.call("turn/interrupt", {"threadId": thread, "turnId": turn})
            return True
        except (OSError, RuntimeError, TimeoutError, ValueError) as e:
            why = f"the shared app-server refused the stop ({type(e).__name__}: {e})"
        finally:
            srv.close()
    CODEX_WHY[thread] = why
    return False


def codex_with_server(thread: str, use) -> tuple[object, str]:
    """(what `use(server)` returns, "") on the shared app-server when it runs the thread, else on a short-lived one;
    (None, why) when that fails. Goal status and queued messages live in files every app-server shares, so a
    short-lived server can change them while the app runs the thread."""
    srv, _ = codex_control(thread)
    try:
        if srv is None:
            srv = CodexAppServer()
        return use(srv), ""
    except (OSError, RuntimeError, TimeoutError, ValueError, KeyError, AttributeError) as e:
        return None, f"{type(e).__name__}: {e}"
    finally:
        if srv is not None:
            srv.close()


def codex_goal_activate(thread: str, status: str = "active") -> bool:
    """The app's play button, minus the wake: a status-only goal change, which writes only the goal store (with an
    `origin` it would also write the rollout, which the app holds), picked up when the thread is next woken. With
    `status="paused"` it is the pause the script sets when a builder stops Blocked, so the goal doesn't go on
    re-checking a block no build turn can change. A pause written while the app runs a turn doesn't stop that turn,
    but the app chains no goal turn after it. False, with CODEX_WHY[thread], when the change failed."""
    done, why = codex_with_server(thread, lambda srv: srv.call("thread/goal/set", {"threadId": thread,
                                                                                   "status": status}))
    if done is None:
        CODEX_WHY[thread] = f"the goal couldn't be set {status}: {why}"
        return False
    return True


def codex_queue(thread: str, text: str) -> None:
    """Queues `text` as the thread's next turn. A queued turn, and each turn a goal chains after it, runs on the
    settings the app holds for the thread (`codex queue --help`: "Queued messages use the thread's model"), which
    follow the last recorded turn or what the user picked in the window, and `codex queue` takes no model or effort.
    The bootstrap turn records the launch's model and effort, and `pin_check` reads every turn's settings from the
    rollout, so a turn that ran on others ends WRONG_MODEL_OR_EFFORT. As of app 26.1117 nothing outside the app can
    change the thread's settings: its app-server talks only to the app over stdio, and the IPC router that carried
    `thread-follower-*` requests no longer listens."""
    r = _AppCodex().send(thread, text)  # the wake link that follows makes the app take the thread
    if r.status != "done":
        raise RuntimeError(f"codex queue failed: {r.text[-300:]}")


def codex_clear_queue(thread: str) -> tuple[int | None, str]:
    """Deletes the thread's queued messages: (how many, "") or (None, why)."""
    def clear(srv) -> int:
        removed = 0
        for _ in range(20):  # pages; a thread rarely has more than one queued message
            items = srv.call("thread/queue/list", {"threadId": thread, "limit": 100}).get("data") or []
            if not items:
                break
            for item in items:
                if srv.call("thread/queue/delete", {"threadId": thread, "queuedSubmissionId": item["id"]}).get(
                        "deleted"):
                    removed += 1
        return removed
    return codex_with_server(thread, clear)


def codex_unqueue(thread: str) -> bool:
    """Removes the thread's queued messages, so a turn the script gave up on can't start later unwatched."""
    removed, why = codex_clear_queue(thread)
    if removed is None:
        CODEX_WHY[thread] = f"its queued messages couldn't be removed: {why}"
        return False
    return True


def codex_queued(thread: str) -> int:
    """How many messages wait in the thread's queue, from the app-server's `thread/queue/list`."""
    if not Path(config.CODEX_APP_CLI).exists():
        return 0
    try:
        with CodexAppServer() as srv:
            return len((srv.call("thread/queue/list", {"threadId": thread, "limit": 100}, timeout=20) or {}).get(
                "data") or [])
    except (OSError, RuntimeError, TimeoutError, ValueError, AttributeError):
        return 0


def new_events(path: Path | None, offset: int) -> tuple[list[dict], int]:
    """Complete JSON lines appended to `path` since `offset`, and the offset after them."""
    if path is None:
        return [], offset
    try:
        with open(path, "rb") as handle:
            handle.seek(offset)
            data = handle.read()
    except OSError:
        return [], offset
    end = data.rfind(b"\n") + 1
    events = []
    for line in data[:end].splitlines():
        try:
            events.append(json.loads(line))
        except ValueError:
            continue
    return events, offset + end


def codex_app_running() -> bool:
    """Whether the app that bundles CODEX_APP_CLI is running. Its IPC router used to say so, but from app 26.1117
    nothing listens there, so the process table is read instead."""
    app = next((p for p in Path(config.CODEX_APP_CLI).parents if p.suffix == ".app"), None)
    if app is None:
        return False
    try:
        out = subprocess.run(["ps", "-axo", "comm="], capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.TimeoutExpired):
        return False
    return any(line.strip().startswith(f"{app}/Contents/MacOS/") for line in out.splitlines())


class _AppCodex(relay_codex.Codex):
    """agent-relay's Codex host, on the CLI the Codex app bundles."""

    def exe(self) -> str:
        return config.CODEX_APP_CLI
