"""Reading what a session did from its host's files: tokens, events and threads."""
from __future__ import annotations

import json
from pathlib import Path

import delivery_history

from orchestrate import helpers
from orchestrate import repository
from orchestrate import titles
from orchestrate import registry
from orchestrate.hosts import codex_desktop


def session_tokens(host: str, session: str | None, stdout: str = "") -> dict:
    """What a session's host says about its tokens, as far as it says: `total`, the session's running total
    (Codex only), `context`, how full the session is, which is the size of its last request with the reply, and
    `window`, the most the session can hold. Codex writes all three in the `token_count` events of the session's
    rollout file, and the script reads the last one. Claude puts each message's usage in its stream, and the window
    in its `result` event, so a Claude turn's `stdout` is read instead. Missing figures are left out."""
    out: dict = {}
    if host == "codex" and session:
        event = codex_desktop.last_event(registry.rollout_for(session), '"token_count"',
                                         lambda e: isinstance(((e.get("payload") or {}).get("info")
                                                               or {}).get("total_token_usage"),
                                                              dict))
        if event:
            info = event["payload"]["info"]
            total, last = info["total_token_usage"], info.get("last_token_usage") or {}
            cached = total.get("cached_input_tokens") or 0
            # Codex's input_tokens includes the cached ones, as in `turn.completed`.
            out["total"] = {"input": max((total.get("input_tokens") or 0) - cached, 0), "cached": cached,
                            "output": total.get("output_tokens") or 0}
            if last.get("total_tokens") or last.get("input_tokens"):
                out["context"] = last.get("total_tokens") or (last.get("input_tokens") or 0) + \
                    (last.get("output_tokens") or 0)
            if isinstance(info.get("model_context_window"), int):
                out["window"] = info["model_context_window"]
    elif host == "claude":
        last, windows = None, []
        for line in stdout.splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict):
                continue
            if event.get("type") == "assistant" and isinstance((event.get("message") or {}).get("usage"), dict) \
                    and not event.get("parent_tool_use_id"):  # a subagent's messages are in its own session
                last = event["message"]["usage"]
            elif event.get("type") == "result" and isinstance(event.get("modelUsage"), dict):
                windows = [m.get("contextWindow") for m in event["modelUsage"].values()
                           if isinstance(m, dict) and isinstance(m.get("contextWindow"), int)]
        if last is None and session:  # a turn stopped before it printed anything still wrote its transcript
            found = codex_desktop.last_event(registry.claude_transcript(session), '"usage"',
                                             lambda e: e.get("type") == "assistant")
            last = ((found or {}).get("message") or {}).get("usage")
        if isinstance(last, dict):
            out["context"] = sum(last.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens",
                                                             "cache_read_input_tokens", "output_tokens"))
        if windows:
            out["window"] = max(windows)  # a subagent on a smaller model has its own entry
    return out


def note_thread(worktree: Path, host: str, session: str | None, role: str, title: str) -> None:
    """Appends a session the script started to the repository's thread ledger, so the forecast can tell its own threads
    from the user's. Never fails the caller."""
    if not session:
        return
    try:
        path = repository.loop_dir(worktree) / "threads.jsonl"
        known = path.read_text() if path.exists() else ""
        if f'"{session}"' in known:
            return
        with open(path, "a") as handle:
            handle.write(json.dumps({"thread": session, "host": host, "role": role, "title": title,
                                     "at": helpers.now()}) + "\n")
    except Exception:
        pass


def loop_threads(worktree: Path, reading: dict) -> dict[str, dict]:
    """{thread: {module, work package, role}} for every thread the script ran, from its ledger and state files, and
    (for threads from before the ledger) the script's own titles and objective wording. Auto-review and sub-agent
    threads count with the script thread they served. `here` marks the threads this repository ran: those in its own
    ledger and state files, and those whose folder is one of its worktrees or under its git dir; the rest are
    runs in other repositories, which count toward the machine's orchestrate use but never toward this one's work packages."""
    own: dict[str, dict] = {}
    roots: list[str] = []
    try:
        roots = [str(Path(repository.git_common_dir(worktree)).resolve())]
        listed = repository.git(worktree, "worktree", "list", "--porcelain").stdout
        roots += [str(Path(line[len("worktree "):]).resolve()) for line in listed.splitlines()
                  if line.startswith("worktree ")]
    except Exception:
        pass

    def here(cwd: str | None) -> bool:
        if not cwd:
            return False
        try:
            cwd = str(Path(cwd).resolve())
        except OSError:
            return False
        return any(cwd == r or cwd.startswith(r.rstrip("/") + "/") for r in roots)

    try:
        common = Path(repository.git_common_dir(worktree))
        ledger = common / "orchestrate" / "threads.jsonl"
        for line in ledger.read_text().splitlines() if ledger.exists() else []:
            try:
                d = json.loads(line)
            except json.JSONDecodeError:
                continue
            m = titles.title_parts(d.get("title"))
            own[d["thread"]] = {"module": m and m[1], "work_package": m and m[2], "role": d.get("role"),
                                "here": True}
        for state_file in common.glob("**/orchestrate/*.json"):
            try:
                st = json.loads(state_file.read_text())
            except (OSError, json.JSONDecodeError):
                continue
            if isinstance(st, dict) and st.get("thread"):
                own.setdefault(st["thread"], {"module": st.get("module"), "work_package": st.get("work_package"),
                                              "role": "build", "here": True})
    except Exception:
        pass
    threads = reading["threads"]
    for tid, meta in threads.items():
        if tid in own:
            continue
        title = titles.title_parts(meta.get("name"))
        prompt = next((titles.LOOP_PROMPT.search(p) for p in meta.get("prompts") or [] if titles.LOOP_PROMPT.search(p)),
                      None)
        mine = here(meta.get("cwd"))
        if title:
            own[tid] = {"module": title[1], "work_package": title[2], "role": title[0], "here": mine}
        elif prompt and meta.get("kind") in ("app", "exec"):
            own[tid] = {"module": prompt.group(2), "work_package": delivery_history.migrate_id(prompt.group(1)), "role": "build", "here": mine}
        elif meta.get("origin") == "orchestrate" and meta.get("kind") in ("app", "exec"):
            own[tid] = {"module": None, "work_package": None, "role": None, "here": mine}
    spans: dict[str, list] = {}
    for t in reading["turns"]:
        if t["thread"] in own:
            spans.setdefault(t["thread"], []).append((t["start"], t["end"]))
    for tid, meta in threads.items():
        if tid in own:
            continue
        parent = meta.get("parent")
        if parent in own:
            own[tid] = dict(own[parent])
        elif meta.get("kind") == "guardian":
            first = min((t["start"] for t in reading["turns"] if t["thread"] == tid), default=None)
            for other, ivs in spans.items():
                if first is not None and threads.get(other, {}).get("cwd") == meta.get("cwd") and \
                        any(a - 60 <= first <= b + 60 for a, b in ivs):
                    own[tid] = dict(own[other])
                    break
    return own
