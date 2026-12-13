"""Running one turn headless on a host, and reading what the agent reported."""
from __future__ import annotations

import json
import re
import time

from relay import antigravity as relay_agy
from relay import claude as relay_claude
from relay import codex as relay_codex
from relay import quota as host_quota

from orchestrate import terms
from orchestrate import registry
from orchestrate.hosts import codex_desktop


def clean_env(role: str = "build") -> dict:
    """The environment for a Claude run: agent-relay's (no API key or parent-session variables, so it uses the
    signed-in plan), plus the role, which the agent's own commands read."""
    return relay_claude.clean_env({"ORCHESTRATE_ROLE": role})


def agy_env(role: str = "build") -> dict:
    """agent-relay's environment for an Antigravity run (the signed-in plan, never an API key; no self-update),
    plus the role."""
    return relay_agy.env_for({"ORCHESTRATE_ROLE": role})


def parse_agy(stdout: str) -> tuple[str | None, str, str | None, bool]:
    got = relay_agy.parse(stdout)
    return got["session"], got["text"], got["model"], got["error"]


def agy_denials(stderr: str) -> list[str]:
    """The tool calls an Antigravity turn had refused without stopping, from its stderr (see agent-relay)."""
    return relay_agy.denials(stderr)


def parse_output(host: str, stdout: str) -> tuple[str | None, str, str | None, bool]:
    """(session id, last agent message, model the host reported, whether the host reported an error), read by
    agent-relay's parser for the host. For Codex the error is the host's own text, such as a refused model, which
    `codex exec` prints in its JSON output and not on stderr."""
    if host == "antigravity":
        return parse_agy(stdout)
    if host == "codex":
        got = relay_codex.parse(stdout)
        return got["session"], got["text"], None, (got["error"] if got["error"] and not got["text"] else False)
    if host == "claude":
        got = relay_claude.parse(stdout)
        if got["limits_event"]:
            try:  # each Claude turn says how full the plan's windows are; routing reads it, for free
                host_quota.note_claude_event(got["limits_event"])
            except Exception:
                pass
        return got["session"], got["text"], got["model"], got["error"]
    return None, stdout.strip()[-4000:], None, False


TOOL_CALL_LIMIT_S = 15 * 60.0  # how long a tool call that isn't a shell command may stay open before the turn stops
# Tool calls that are left open however long they take. A shell command can rightly run for an hour, and so can a
# wait on one or a subagent; each has its own limits. Codex runs shell commands through its `exec` tool, whose input
# calls `tools.exec_command` or `tools.write_stdin`, and waits on them with `wait`.
SHELL_TOOLS = {"Bash", "BashOutput", "TaskOutput", "KillShell", "Agent", "Task", "shell", "shell_command",
               "exec_command", "write_stdin", "local_shell", "local_shell_call", "container.exec", "wait",
               "clock.sleep", "sleep", "spawn_agent", "wait_agent"}
CODEX_SHELL_IN_EXEC = re.compile(r"\btools\.(exec_command|write_stdin)\b")


def tool_call_view(call: dict, at: float | None = None) -> dict:
    """A tool call as a result or `runs` names it: its name, the start of its input, and how long it was open."""
    at = at or time.time()
    return {"name": call["name"], **({"input": call["input"]} if call.get("input") else {}),
            "open_s": round((call.get("closed") or at) - call["opened"]), "open": not call.get("closed")}


class HeadlessWatch:
    """Reads a headless turn's output as it arrives. It notes the session and its transcript in this process's
    record as soon as the host names them, so `runs` measures idle time from the transcript while the turn runs,
    not from when the turn started. For Codex it also reads the session's transcript, and ends the turn once the
    turn has completed and nothing new has happened for SETTLE_S: a `codex exec` builder once reported its
    work package done and then didn't exit for 46 minutes, holding the work package and its review.

    It also follows the agent's tool calls, from Claude's stream and from Codex's rollout file, and ends the turn
    when one that isn't a shell command has been open for TOOL_CALL_LIMIT_S. In Thrum two Computer Use calls hung
    for 98 and 116 minutes, and the lead, which couldn't see them, told the user the run was waiting for the GPU.
    The script can't limit a host's tool, but it can stop waiting for one. `stopped` holds the call it stopped on,
    and `last_call` the last call opened, for a turn the script stops at the turn limit."""

    def __init__(self, host: str, session: str | None):
        self.host, self.session, self.partial = host, session, ""
        self.rollout = registry.rollout_for(session) if host == "codex" and session else None
        self.offset = self.rollout.stat().st_size if self.rollout else 0  # a resumed thread's old turns don't count
        self.running, self.completed, self.quiet, self.message = set(), False, time.time(), ""
        self.calls: dict = {}  # call id -> {"name", "input", "shell", "opened", "closed"}
        self.last_call: dict | None = None
        self.stopped: dict | None = None
        self.noted_call = None
        if session:
            self.note()

    def note(self) -> None:
        registry.loop_note(session=self.session, transcript=registry.transcript_for(self.host, self.session))

    def opened(self, call_id, name: str, text, shell: bool | None = None) -> None:
        if not call_id or call_id in self.calls:
            return
        text = text if isinstance(text, str) else json.dumps(text) if text else ""
        call = {"name": name or "?", "input": " ".join(text.split())[:200],
                "shell": name in SHELL_TOOLS if shell is None else shell, "opened": time.time(), "closed": None}
        self.calls[call_id] = self.last_call = call

    def closed(self, call_id) -> None:
        if call_id in self.calls and not self.calls[call_id]["closed"]:
            self.calls[call_id]["closed"] = time.time()

    def open_call(self) -> dict | None:
        """The call opened last of those still open, if any."""
        open_ = [c for c in self.calls.values() if not c["closed"]]
        return max(open_, key=lambda c: c["opened"]) if open_ else None

    def claude_event(self, event: dict) -> None:
        message = event.get("message") if isinstance(event.get("message"), dict) else {}
        for part in message.get("content") or []:
            if not isinstance(part, dict):
                continue
            if event.get("type") == "assistant" and part.get("type") == "tool_use":
                self.opened(part.get("id"), part.get("name"), part.get("input"))
            elif event.get("type") == "user" and part.get("type") == "tool_result":
                self.closed(part.get("tool_use_id"))

    def codex_item(self, p: dict) -> None:
        kind = p.get("type")
        if kind in ("function_call", "custom_tool_call", "local_shell_call"):
            name = ".".join(x for x in (p.get("namespace"), p.get("name")) if x) or kind
            text = p.get("arguments") or p.get("input") or p.get("action")
            shell = True if kind == "local_shell_call" else \
                bool(CODEX_SHELL_IN_EXEC.search(str(text))) if p.get("name") == "exec" else None
            self.opened(p.get("call_id"), name, text, shell)
        elif kind and kind.endswith("_output"):
            self.closed(p.get("call_id"))

    def __call__(self, new: str) -> str | None:
        lines = (self.partial + new).split("\n")
        self.partial = lines.pop()
        for line in lines:
            if not line.startswith("{") or (self.session and self.host != "claude"):
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict):
                continue
            found = event.get("thread_id") if self.host == "codex" and event.get("type") == "thread.started" \
                else event.get("session_id") if self.host == "claude" else None
            if found and found != self.session:
                self.session = found
                self.note()
            if self.host == "claude":
                self.claude_event(event)
        if self.host == "codex" and self.session:
            if not self.rollout and (found := registry.rollout_for(self.session)):
                self.rollout = found
                self.note()
            events, self.offset = codex_desktop.new_events(self.rollout, self.offset)
            for event in events:
                p = event.get("payload") or {}
                if event.get("type") == "response_item":
                    self.codex_item(p)
                if event.get("type") != "event_msg":
                    continue
                if p.get("type") == "task_started":
                    self.running.add(codex_desktop.turn_id_of(p))
                    self.quiet = time.time()
                elif p.get("type") in ("task_complete", "turn_complete", "turn_aborted"):
                    self.running.discard(codex_desktop.turn_id_of(p))
                    self.completed, self.quiet = True, time.time()
                    self.message = p.get("last_agent_message") or self.message
                    for call_id in list(self.calls):  # a turn's end closes whatever it left open
                        self.closed(call_id)
            if self.completed and not self.running and time.time() - self.quiet >= codex_desktop.SETTLE_S:
                return f"the turn completed, but codex exec hadn't exited {round(time.time() - self.quiet)}s later"
        current = self.open_call()
        if current is not self.noted_call:  # `runs` shows the call the agent is waiting on
            self.noted_call = current
            registry.loop_note(open_tool_call={"name": current["name"], "input": current["input"],
                                               "opened_at": current["opened"]} if current else None)
        return self.hung()

    def hung(self) -> str | None:
        """Why the turn should stop, when a call that isn't a shell command has been open past TOOL_CALL_LIMIT_S."""
        hung = [c for c in self.calls.values()
                if not c["closed"] and not c["shell"] and time.time() - c["opened"] > TOOL_CALL_LIMIT_S]
        if hung:
            self.stopped = min(hung, key=lambda c: c["opened"])
            return (f"the tool call {self.stopped['name']} had been open for "
                    f"{round((time.time() - self.stopped['opened']) / 60)} minutes, so the script stopped the turn")
        return None


def stopped_turn(watch: HeadlessWatch | None, code: int, timeout_s: float) -> dict:
    """Why the script stopped a headless turn, and the tool call that was open, for the result and the next prompt:
    a call that stayed open past TOOL_CALL_LIMIT_S, or the turn limit with the last call opened. In Thrum the lead
    couldn't see what a stopped turn had been doing, and guessed wrong. Empty for a turn the script didn't stop."""
    if watch is not None and watch.stopped:
        call = tool_call_view(watch.stopped)
        return {"why": f"the tool call {call['name']} had been open for {round(call['open_s'] / 60)} minutes, past "
                       f"the script's {TOOL_CALL_LIMIT_S / 60:g}-minute limit for a call that isn't a shell command",
                "tool_call": call}
    if code == 124:
        last = (watch.open_call() or watch.last_call) if watch is not None else None
        return {"why": f"the turn reached the {timeout_s / 3600:g}-hour turn limit",
                **({"tool_call": tool_call_view(last)} if last else {})}
    return {}


def stopped_note(stop: dict | None, earlier: bool = False) -> str:
    """What a resumed agent is told about a turn the script stopped because a tool call stayed open."""
    call = (stop or {}).get("tool_call") or {}
    if not call or "turn limit" in (stop or {}).get("why", ""):
        return ""
    whose = "The earlier session's" if earlier else "Your"
    return (f"{whose} last turn was stopped by the script, because the tool call {call['name']} had been open for "
            f"{round(call.get('open_s', 0) / 60)} minutes with no answer. Don't wait on it again the same way. If it "
            "was reaching something this session can't reach, such as a locked screen or a permission nobody can "
            "approve, end with `BLOCKED needs_access: <what has to be unlocked or approved>`.")


def report_line(message: str) -> str:
    lines = [l.strip().strip("`*") for l in message.splitlines() if l.strip()]
    return lines[-1] if lines else ""


def report_word(message: str) -> str | None:
    """The report word on the message's last non-empty line, if it has one."""
    lines = [l.strip() for l in message.splitlines() if l.strip()]
    if not lines:
        return None
    word = re.split(r"[:\s]", lines[-1].strip("`* "), maxsplit=1)[0].strip("`*")
    return word if word in terms.REPORT_WORDS else None


def blocked_report(line: str) -> tuple[str | None, str]:
    """(the reason a BLOCKED or NEEDS_CONTEXT line names, or None; what it says would unblock it). A builder writes
    `BLOCKED needs_access: approve Computer Use`, or plain `BLOCKED: ...` when no reason fits. `main_broken`, which
    `merge` asks for when the main branch fails without the builder's branch, is a reason too, though not one a
    work package is recorded Blocked with."""
    m = re.match(r"^(BLOCKED|NEEDS_CONTEXT)\b\s*([a-z_]+)?\s*:?\s*(.*)$", line.strip("`* "), re.S)
    if not m:
        return None, line
    word, reason, what = m.groups()
    if word == "NEEDS_CONTEXT":
        return "needs_context", ((reason or "") + " " + what).strip() if reason not in terms.BLOCK_REASONS else what
    if reason in terms.BLOCK_REASONS and reason != "too_many_failed_reviews" or reason == "main_broken":
        return reason, what.strip()
    return None, ((reason or "") + " " + what).strip()
