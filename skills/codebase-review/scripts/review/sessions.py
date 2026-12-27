"""What the recorded sessions of agents show about working here: how much a session has read before it starts, which
documents agents open, which skills they use, and which files they look for that aren't there.

Claude Code and Codex keep every session on this machine. They are private conversations, so this runs only with
--personal. It keeps counts and the paths of files in this repository, and never what anybody wrote."""

from __future__ import annotations

import collections
import datetime
import json
import os
import re
import statistics
import time
from dataclasses import dataclass, field
from pathlib import Path

from .agent_setup import CHARACTERS_PER_TOKEN, installed_skills
from .repo import Repo
from .step import Found, NotMeasured, Options

DAYS = 30
SECONDS = 90                # for reading, newest session first; a busy month can be ten gigabytes
MEGABYTES = 20              # read from the start of each session; a few run to gigabytes
FEWEST = 3                  # sessions that looked for a file before it is worth a mention
SHOWN = 30
COMMON_NAMES = 3            # a file name that more files than this share says nothing about which one was meant
GENERIC = re.compile(r"^(readme|index|main|mod|lib|config|package|cargo|skill|agents|claude|__init__|tests?|error|types|"
                     r"utils)\.", re.I)

REQUEST, SHAPE = b'{"type":"api-request', b'{"type":"api-request-shape"'    # Claude's records of what it sent
CODEX_LINE = re.compile(rb'"type"\s*:\s*"(custom_tool_call_output|function_call_output|custom_tool_call|function_call|'
                        rb'token_count|additional_tools|message)"')
# A command that shows a file, and what follows it up to the end of that command.
SHOWS = re.compile(r"(?:^|[;&|(`'\"\n]|\\n|\bdo\b|\bthen\b)\s*(?:cat|sed(?! -i)|head|tail|bat|nl|less|more|awk)\b"
                   r"((?:(?!\\n)[^;&|\n])*)")
WRITES = re.compile(r">+\s*\S+")
GOES_TO = re.compile(r"\bcd\s+['\"]?([^\s;&|'\"\\]+)")
CODEX_FOLDER = re.compile(r"\bworkdir\\?[\"']?\s*:\s*\\?[\"']([^\"'\\]+)")
PATH = re.compile(r"[\w.@+~/*-]*[\w*-]\.\w{1,8}\b")
SAYS_GONE = re.compile(
    r"\b(?:cat|sed|ls|head|tail|wc|grep|rg|nl|stat|awk|bat|less|file|find|diff): "
    r"(?:cannot (?:access|open) |can't (?:read|open file) )?['‘\"]?([^\s:'’\"\\]+)['’\"]?(?: for reading)?: [^\n]{0,120}?[Nn]o such file"
    r"|no such file or directory: ([^\s'\"\\]+)")
MADE_OF = {     # the parts of Claude's first request, by the names its records use
    "instructions": "instruction files and memory", "skill_listing": "descriptions of skills",
    "mcp_instructions_delta": "instructions from tool servers", "deferred_tools_delta": "names of tools loaded later",
    "agent_listing_delta": "descriptions of subagents", "hook_additional_context": "text added by hooks",
    "additional_tools": "definitions of tools", "developer": "instructions from the host", "system": "instructions from the host",
    "user": "instruction files and the request",
}


@dataclass
class Session:
    host: str
    started_from: str = ""
    kind: str = "chat"
    first: int = 0                                                      # tokens in the first request
    made_of: collections.Counter = field(default_factory=collections.Counter)
    opened: set[str] = field(default_factory=set)
    skills: set[str] = field(default_factory=set)
    not_there: set[str] = field(default_factory=set)


class Places:
    """Turns a path an agent used, in any checkout of this repository, into a path from its root."""

    def __init__(self, repo: Repo):
        listed = repo.git("worktree", "list", "--porcelain").split("\n")
        self.checkouts = {str(repo.root), *(row[9:] for row in listed if row.startswith("worktree "))}
        self.repo = repo
        self.documents = [f.path for f in repo.of("docs")]
        self.past = {p for c in repo.commits for p in c.paths}

    def here(self, folder: str) -> bool:
        return any(folder == c or folder.startswith(c + "/") for c in self.checkouts)

    def known(self, path: str) -> bool:
        return path in self.repo.tree or path in self.past or path in self.repo.folders

    def of(self, path: str, folder: str, start: str) -> str | None:
        """The path from the root, or None for one outside the repository. `folder` is where the command ran and `start`
        where the session did, which may be a checkout that is gone now."""
        given, path = path, os.path.normpath(os.path.join(folder, path))
        checkout = max((c for c in (*self.checkouts, start) if c and path.startswith(c + "/")), key=len, default=None)
        if checkout is None:
            return None
        inside = os.path.normpath(path[len(checkout) + 1:])
        steps = inside.split("/")
        # The path itself; or what follows a checkout inside this one that is gone now, as in .claude/worktrees/x/docs/a.md
        if tail := next((tail for i in range(len(steps) - 1) if self.known(tail := "/".join(steps[i:]))), None):
            return tail
        return inside if self.known(inside) or not self.known(given) or "/" not in given else given


def measure(repo: Repo, options: Options) -> Found:
    if not options.personal:
        raise NotMeasured("what recorded sessions show: they are private conversations outside the repository, so the scan "
                          "reads them only with --personal")
    places = Places(repo)
    records = sorted([*_claude_records(places), *_codex_records()], reverse=True)
    stop, read, sessions, oldest = time.monotonic() + SECONDS, 0, [], time.time()
    for changed, path, reader in records:
        if time.monotonic() > stop:
            break
        read, oldest = read + 1, changed
        try:
            session = reader(path, places)
        except OSError:
            continue
        if session and session.first:
            sessions.append(session)
    if not sessions:
        raise NotMeasured(f"what recorded sessions show: there are none for this repository in the last {DAYS} days")
    found = Found(facts={
        "counted": f"Sessions of Claude Code and Codex on this machine in the last {DAYS} days, chats and subagents alike, and the "
                   f"first {MEGABYTES} MB of each. Tokens are the vendor's own count; what they are made of is estimated at "
                   f"{CHARACTERS_PER_TOKEN} characters each.",
        "sessions": len(sessions), "since": datetime.datetime.fromtimestamp(oldest).date().isoformat(),
        "first_request": _first_requests(sessions),
        "documents": _documents(repo, sessions),
        "skills": _skills(repo, sessions),
        "looked_for_and_not_there": _not_there(repo, places, sessions),
    })
    if read < len(records):
        found.missing.append(f"sessions from before {found.facts['since']}: reading stops after {SECONDS} seconds")
    for gone in found.facts["looked_for_and_not_there"]:
        where = gone["named_in"] or gone["same_name_at"]
        found.lead("agents look for a file that isn't there", where[0] if where else gone["path"], None,
                   f"{gone['sessions']} sessions looked for `{gone['path']}`"
                   + (f", and there is a `{gone['same_name_at'][0]}`" if gone["same_name_at"] else ""), sessions=gone["sessions"])
    return found


# ------------------------------------------------------------ reading

def _recent(paths, reader) -> list[tuple]:
    since, found = time.time() - DAYS * 86400, []
    for path in paths:
        try:
            changed = path.stat().st_mtime
        except OSError:
            continue
        if changed >= since:
            found.append((changed, str(path), reader))
    return found


def _claude_records(places: Places) -> list[tuple]:
    home, folders = Path.home() / ".claude" / "projects", set()
    for checkout in places.checkouts:
        slug = re.sub(r"[^A-Za-z0-9]", "-", checkout)
        folders |= {home / slug, *home.glob(slug + "-*")}       # the second may be another project; its sessions say so
    return _recent((p for folder in folders for p in folder.rglob("*.jsonl")), _claude)


def _codex_records() -> list[tuple]:
    home = Path.home() / ".codex"
    return _recent((p for name in ("sessions", "archived_sessions") for p in (home / name).rglob("*.jsonl")), _codex)


def _lines(file):
    """The lines at the start of a session, up to MEGABYTES."""
    left = MEGABYTES * 1_000_000
    for line in file:
        yield line
        left -= len(line)
        if left < 0:
            return


def _says_gone(line: bytes) -> bool:
    return b"o such file or dir" in line or b"File does not exist" in line


def _size(value) -> int:
    return len(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)) // CHARACTERS_PER_TOKEN


def _claude(path: str, places: Places) -> Session | None:
    s, start, reads = Session("Claude Code", kind="subagent" if "/subagents/" in path else "chat"), "", {}
    with open(path, "rb") as file:
        for line in _lines(file):
            if line.startswith(REQUEST) and (s.first or not line.startswith(SHAPE)):
                continue
            gone = b'"tool_result"' in line and _says_gone(line)
            if s.first and not gone and b'"tool_use"' not in line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            kind, folder = row.get("type"), row.get("cwd") or start
            if folder and not start:
                start, s.started_from = folder, row.get("entrypoint") or ""
                if not places.here(folder):
                    return None
            if kind == "attachment" and not s.first:
                item = row["attachment"]
                if sent := row.get("rendered") or item.get("content"):
                    s.made_of[MADE_OF.get(item.get("type"), "other")] += _size(sent)
            elif kind == "api-request-shape" and not s.first:
                s.made_of["the host's own prompt"] = _size(row["shape"].get("system") or "")
                s.made_of["definitions of tools"] = _size([t for t in row["shape"].get("tools") or [] if not t.get("defer_loading")])
            elif kind == "assistant":
                message = row.get("message") or {}
                usage = message.get("usage") or {}
                s.first = s.first or sum(usage.get(k) or 0 for k in (
                    "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
                for part in message.get("content") or []:
                    if isinstance(part, dict) and part.get("type") == "tool_use" and isinstance(part.get("input"), dict):
                        _claude_call(s, part, reads, folder, start, places)
            elif kind == "user" and gone:
                for part in (row.get("message") or {}).get("content") or []:
                    if isinstance(part, dict) and part.get("type") == "tool_result":
                        text = _text(part.get("content"))
                        if "File does not exist" in text[:200] and (asked := reads.get(part.get("tool_use_id"))):
                            s.not_there.add(asked)
                        _gone(s, text, folder, start, places)
    return s


def _claude_call(s: Session, call: dict, reads: dict, folder: str, start: str, places: Places) -> None:
    given = call["input"]
    if call["name"] == "Read" and (path := places.of(str(given.get("file_path") or ""), folder, start)):
        reads[call["id"]] = path
        s.opened.add(path)
    elif call["name"] == "Bash":
        _shown(s, str(given.get("command") or ""), folder, start, places)
    elif call["name"] == "Skill":
        s.skills.add(str(given.get("skill")).split(":")[-1])


def _codex(path: str, places: Places) -> Session | None:
    with open(path, "rb") as file:
        lines = _lines(file)
        try:
            about = json.loads(next(lines))["payload"]
            start = about["cwd"]
        except (StopIteration, ValueError, KeyError, TypeError):
            return None
        if not places.here(start):
            return None
        s = Session("Codex", about.get("originator") or "", "subagent" if about.get("parent_thread_id") else "chat")
        if about.get("base_instructions"):
            s.made_of["the host's own prompt"] = _size(about["base_instructions"])
        for line in lines:
            kind = CODEX_LINE.search(line, 0, 300)
            if not kind or s.first and kind[1] in (b"token_count", b"additional_tools", b"message") \
                    or kind[1].endswith(b"_output") and not _says_gone(line):
                continue
            try:
                row = json.loads(line)["payload"]
            except (ValueError, KeyError):
                continue
            if kind[1] == b"token_count":
                s.first = ((row.get("info") or {}).get("last_token_usage") or {}).get("input_tokens") or 0
            elif kind[1] in (b"additional_tools", b"message"):
                if row.get("role") != "assistant":
                    s.made_of[MADE_OF.get(row["type"]) or MADE_OF.get(row.get("role"), "other")] += _size(
                        row.get("tools") or row.get("content") or "")
            elif kind[1].endswith(b"_output"):
                _gone(s, _text(row.get("output")), start, start, places)
            else:
                command = str(row.get("input") or row.get("arguments") or "")
                folder = m[1] if (m := CODEX_FOLDER.search(command)) else start
                _shown(s, command, folder, start, places)
    return s


def _text(content) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(str(part.get("text") or "") for part in content or [] if isinstance(part, dict))


def _shown(s: Session, command: str, folder: str, start: str, places: Places) -> None:
    """The files a shell command shows."""
    for shown in SHOWS.finditer(command):
        for path in PATH.findall(WRITES.sub("", shown[1])):
            known = places.of(path, _folder(command[:shown.start()], folder), start)
            if known and "*" in known:
                pattern = re.compile(re.escape(known).replace(r"\*", "[^/]*"))
                s.opened.update(p for p in places.documents if pattern.fullmatch(p))
            elif known:
                s.opened.add(known)


def _folder(before: str, folder: str) -> str:
    """Where a command runs, after any cd in front of it."""
    for m in GOES_TO.finditer(before):
        folder = os.path.normpath(os.path.join(folder, os.path.expanduser(m[1])))
    return folder


def _gone(s: Session, text: str, folder: str, start: str, places: Places) -> None:
    for m in SAYS_GONE.finditer(text):
        path = m[1] or m[2]
        if "/" in path and (inside := places.of(path, folder, start)):
            s.not_there.add(inside)


# ------------------------------------------------------------ what they show

def _first_requests(sessions: list[Session]) -> list[dict]:
    groups = collections.defaultdict(list)
    for s in sessions:
        groups[s.host, s.started_from, s.kind].append(s)
    rows = []
    for (host, started_from, kind), group in groups.items():
        sizes = sorted(s.first for s in group)
        parts = {name: round(statistics.median(s.made_of[name] for s in group)) for s in group for name in s.made_of}
        rows.append({"host": host, "started_from": started_from, "kind": kind, "sessions": len(group),
                     "median_tokens": round(statistics.median(sizes)), "one_in_ten_over_tokens": sizes[int(len(sizes) * 0.9)],
                     "made_of": dict(sorted(((k, v) for k, v in parts.items() if v), key=lambda i: -i[1]))})
    return sorted(rows, key=lambda r: -r["sessions"])


def _documents(repo: Repo, sessions: list[Session]) -> dict:
    docs = {f.path: f for f in repo.of("docs")}
    opened = collections.Counter(p for s in sessions for p in s.opened if p in docs)
    never = sorted((p for p in docs if p not in opened), key=lambda p: -docs[p].size)
    return {"in_the_repository": len(docs), "opened": len(opened),
            "opened_most": [{"file": p, "sessions": n, "tokens": docs[p].size // CHARACTERS_PER_TOKEN}
                            for p, n in opened.most_common(SHOWN)],
            "share_of_the_text_never_opened": round(100 * sum(docs[p].size for p in never)
                                                    / (sum(f.size for f in docs.values()) or 1)),
            "never_opened": never,
            "counted": "Opened with a tool that reads files or a shell command that shows them. Files a host loads by itself, such "
                       "as CLAUDE.md, and results of searches aren't counted."}


def _skills(repo: Repo, sessions: list[Session]) -> dict:
    claude = [s for s in sessions if s.host == "Claude Code"]
    used = collections.Counter(name for s in claude for name in s.skills)
    ours = {Path(p).parent.name for p in installed_skills(repo)}
    return {"claude_sessions": len(claude), "used": dict(used.most_common()), "never_used": sorted(ours - used.keys())}


def _not_there(repo: Repo, places: Places, sessions: list[Session]) -> list[dict]:
    """Files several sessions looked for that the repository doesn't have, and files there with the same name."""
    wanted = collections.Counter(p for s in sessions for p in s.not_there if not repo.exists(p) and not (repo.root / p).exists())
    rows = []
    for path, n in wanted.most_common():
        if n < FEWEST:
            break
        folder, _, name = path.rpartition("/")
        same = [] if GENERIC.match(name) else sorted(p for p in repo.by_name.get(name, []) if p in repo.tree)
        same = same if len(same) <= COMMON_NAMES else []
        if path in places.past or same or folder in repo.folders:
            rows.append({"path": path, "sessions": n, "was_there_before": path in places.past, "same_name_at": same})
    rows = rows[:SHOWN]
    texts = {f.path: repo.text(f.path) for f in repo.of("source", "tests", "config", "docs")} if rows else {}
    for row in rows:
        row["named_in"] = [p for p, text in texts.items() if row["path"] in text][:5]
    return rows
