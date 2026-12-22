"""ORCHESTRATE.md: reading the project settings, the agents table and the settings template."""
from __future__ import annotations

import copy
import json
import re
import shlex
import sys
from datetime import datetime
from pathlib import Path

import delivery_history

from orchestrate import config
from orchestrate import terms
from orchestrate import helpers
from orchestrate import runtime
from orchestrate import commandline
from orchestrate import repository
from orchestrate.plans import layout
from orchestrate import evidence
from orchestrate.plans import old_names
from orchestrate import lock_rules


# A builder in the main checkout edits and branches where the lead and planners work, so a run given it builds in a
# module worktree unless the settings say `Worktrees: none`.
DEFAULT_WORKTREES = ".orchestrate/worktrees"
PROFILE_FIELDS = {"plans": "docs/plans", "evidence": ".orchestrate/evidence", "test command": None, "branch": "main",
                  "remote": "origin", "merge": None, "codex sandbox": "workspace-write", "writable roots": "",
                  "graded examples": "", "effort": "", "claude permissions": "auto", "default host": "",
                  "review host": "", "planner host": "", "exclusive resources": "", "setup command": "", "pre-queue check": "",
                  "lead check-in": "", "test command lock": "", "worktrees": DEFAULT_WORKTREES, "lead wake": "",
                  "antigravity permissions": "auto", "display wake": "", "access check": "",
                  "build output": "", "done evidence retention": ""}
REQUIRED = {"test command": "the command that must pass before merging, or `none`",
            "merge": "push (standing permission to push) or local"}
ONE_WORD = {"branch", "remote", "merge", "codex sandbox", "effort", "claude permissions", "default host",
            "review host", "planner host", "antigravity permissions"}
ALLOWED = {"codex sandbox": {"workspace-write", "danger-full-access"}, "merge": {"push", "local"},
           "effort": config.EFFORTS, "claude permissions": {"auto", "acceptEdits", "bypassPermissions", "dontAsk"},
           "antigravity permissions": {"auto", "accept-edits", "skip-permissions"}}


BOUNDS = ("Licences and paths not to touch", "Human decides")  # the settings' out-of-bounds lines


def role_lines(text: str, hosts: set, problems: list) -> dict:
    """The settings' lines for one kind of agent: `{role: {"effort": ..., "hosts": {host: {"model": ..., "effort":
    ...}}}}`. A line with a host in front ("Claude planner") may give a model, an effort or both, and applies on that
    host only, so one company's model name is never sent to another's program. A line with no host ("Planner") gives
    an effort for that kind of agent on every host."""
    out: dict = {}
    for m in re.finditer(r"^\s*[-*]\s*\*\*(?:([\w.-]+) )??(design reviewer|planner|builder|reviewer):\*\*[ \t]*(.*)$",
                         text, re.IGNORECASE | re.MULTILINE):
        host, kind = (m.group(1) or "").lower(), m.group(2).lower()
        label = f"{m.group(1) + ' ' if host else ''}{m.group(2)}"
        raw = re.sub(r"\*\(.*?\)\*", "", m.group(3)).replace("`", "").replace(",", " ").strip()
        if not raw or evidence.PLACEHOLDER.search(raw):
            continue
        efforts = [t for t in raw.split() if t.lower() in config.EFFORTS]
        models = [t for t in raw.split() if t.lower() not in config.EFFORTS]
        if len(efforts) > 1 or len(models) > 1:
            problems.append(f"{label}: {raw!r} (want one model, one effort, or both)")
        elif host and host not in hosts:
            problems.append(f"{label}: {host!r} isn't a host these settings can start (codex, claude, antigravity, or "
                            f"one with a 'Host {host}:' line)")
        elif models and not host:
            problems.append(f"{label}: {raw!r} (a model belongs to one host, so name the host: "
                            f"'<Host> {kind}: {models[0]}'. With no host the line takes an effort only)")
        else:
            entry = out.setdefault(terms.ROLE_KINDS[kind], {"effort": None, "hosts": {}})
            effort = efforts[0].lower() if efforts else None
            if host:
                entry["hosts"][host] = {"model": models[0] if models else None, "effort": effort}
            else:
                entry["effort"] = effort
    return out


AGENTS_SECTION = re.compile(r"^##[ \t]+Agents[ \t]*$(.*?)(?=^##[ \t]|\Z)", re.M | re.S)
NO_CELL = {"", "-", "\u2014", "\u2013", "none", "no", "n/a"}


def agents_table(text: str, hosts: set, problems: list) -> dict:
    """The settings' `## Agents` table: one row for each kind of agent (Planner, Builder, Reviewer, Design reviewer),
    one column for each host the project may use, and in each cell the model and effort that kind of agent runs on
    that host. A blank cell, or `-`, keeps that kind of agent off that host. Returns {"roles": {role: {"effort":
    None, "hosts": {host: {model, effort}}}}, "hosts": [the columns in order], "allowed": {role: [hosts in column
    order]}}: `roles` has the shape `role_lines` gives, so the old per-host lines and the table read the same way,
    and `allowed` is what `route` chooses among. Empty when there's no table."""
    section = AGENTS_SECTION.search(text)
    if not section:
        return {}
    rows = [line.strip() for line in section.group(1).splitlines() if line.strip().startswith("|")]
    if len(rows) < 2:
        return {}

    def cells(row: str) -> list[str]:
        return [re.sub(r"\*\(.*?\)\*", "", c).replace("`", "").strip() for c in row.strip().strip("|").split("|")]
    head = [c.lower() for c in cells(rows[0])]
    columns = head[1:]
    for host in columns:
        if host not in hosts:
            problems.append(f"Agents table: column {host!r} isn't a host these settings can start (codex, claude, "
                            f"antigravity, or one with a 'Host {host}:' line)")
    out = {"roles": {}, "hosts": [h for h in columns if h in hosts], "allowed": {}}
    kinds = {"planner": "plan", "planners": "plan", "builder": "build", "builders": "build", "reviewer": "review",
             "reviewers": "review", "design reviewer": "design", "design reviewers": "design"}
    for row in rows[1:]:
        parts = cells(row)
        if not parts or set(parts[0]) <= set("-: "):
            continue
        role = kinds.get(parts[0].lower())
        if not role:
            problems.append(f"Agents table: row {parts[0]!r} isn't a kind of agent (Planner, Builder, Reviewer or "
                            "Design reviewer)")
            continue
        entry = out["roles"].setdefault(role, {"effort": None, "hosts": {}})
        allowed = out["allowed"].setdefault(role, [])
        for host, cell in zip(columns, parts[1:]):
            if host not in hosts:
                continue
            raw = cell.replace(",", " ").strip()
            if raw.lower() in NO_CELL or evidence.PLACEHOLDER.search(raw):
                continue
            words = raw.split()
            backup = words[-1].lower() == "backup"
            if backup:
                words.pop()
            efforts = [t for t in words if t.lower() in config.EFFORTS]
            models = [t for t in words if t.lower() not in config.EFFORTS]
            if len(efforts) > 1 or len(models) != 1:
                problems.append(f"Agents table: {parts[0]} on {host}: {raw!r} (want one model and an optional effort, "
                                "with 'backup' after them if needed, such as 'gpt-6.2-sol medium backup')")
                continue
            entry["hosts"][host] = {"model": models[0], "effort": efforts[0].lower() if efforts else None,
                                    **({"backup": True} if backup else {})}
            allowed.append(host)
    if "design" not in out["allowed"] and "review" in out["allowed"]:
        out["allowed"]["design"] = list(out["allowed"]["review"])
    return out


ROUTING_SECTION = re.compile(r"^##[ \t]+Routing[ \t]*$(.*?)(?=^##[ \t]|\Z)", re.M | re.S)
ROUTING_KINDS = {"everything": ("plan", "build", "review", "design"), "planner": ("plan",), "builder": ("build",),
                 "reviewer": ("review", "design"), "design reviewer": ("design",)}


def routing_plan(text: str, hosts: set, table: dict, problems: list) -> list[dict]:
    """The settings' `## Routing` table, which says where work goes now, while the Agents table says how each model is
    used. Each row is {"row": its text, "roles", "names": the modules, work packages or labels it is limited to, "from"
    and "until": times or None}, with either "not": the hosts it keeps work off, or "order": the hosts in turn, each
    step {"hosts": {role: [host]}, "evenly"}. A blank Agents cell still keeps that kind of agent off that host."""
    section = ROUTING_SECTION.search(text)
    out = []
    for line in (section.group(1).splitlines() if section else []):
        cells = [re.sub(r"\*\(.*?\)\*", "", c).replace("`", "").strip() for c in line.strip().strip("|").split("|")]
        if not line.strip().startswith("|") or cells[0].lower() == "work" or set("".join(cells)) <= set("-: ") or \
                evidence.PLACEHOLDER.search(line):
            continue
        work, goes, when = (cells + ["", ""])[:3]
        row = {"row": f"{work}: {goes}" + (f", {when}" if when else ""), "from": None, "until": None}
        wrong = lambda why: problems.append(f"Routing: {row['row']!r}: {why}")
        kinds, _, names = re.sub(r"\s+", " ", work).partition(" for ")
        kinds = [re.sub(r"s$", "", k.strip().lower()) for k in re.split(r",| and ", kinds) if k.strip()]
        if not kinds or any(k not in ROUTING_KINDS for k in kinds):
            wrong("Work is Everything, or Planner, Builder, Reviewer or Design reviewer, and may go on to name modules, "
                  "work packages or labels, as in `Reviewer for WATERS, LIGHTING WP3`")
            continue
        row["roles"] = sorted({r for k in kinds for r in ROUTING_KINDS[k]})
        row["names"] = [n.strip().casefold() for n in names.split(",") if n.strip()]
        times = re.fullmatch(r"(?:from (.+?))?\s*(?:until (.+))?", when, re.IGNORECASE)
        try:
            for key, value in zip(("from", "until"), times.groups()):
                row[key] = datetime.fromisoformat(value.strip()).timestamp() if value else None
        except (AttributeError, ValueError):
            wrong("When is empty, or `from` a time, `until` a time or both, each written as 2026-12-23 00:00 in this "
                  "computer's time zone")
            continue

        def cells_for(name: str, role: str) -> list[str]:
            """The hosts `name`, a host or a model, stands for in this kind of agent's row of the Agents table."""
            models = (table.get("roles") or {}).get(role) or (table.get("roles") or {}).get("review") or {}
            return [h for h in (table.get("allowed") or {}).get(role, [])
                    if name == h or name == models["hosts"][h]["model"].lower()]
        listed = lambda part: [n.strip().lower() for n in re.split(r",|\band\b|\bor\b", part) if n.strip()]
        known = hosts | {c["model"].lower() for r in (table.get("roles") or {}).values() for c in r["hosts"].values()}
        blocked = re.fullmatch(r"not (.+)", goes, re.IGNORECASE)
        steps = [blocked.group(1)] if blocked else re.split(r",?\s*\bthen\b", goes, flags=re.IGNORECASE)
        parts = [(listed(re.sub(r"\bevenly\b", "", s, flags=re.IGNORECASE)), "evenly" in s.lower()) for s in steps]
        if unknown := [n for names_, _ in parts for n in names_ if n not in (hosts if blocked else known)]:
            wrong(f"{unknown[0]!r} isn't a host" + ("" if blocked else " or a model in the Agents table"))
        elif not all(names_ for names_, _ in parts):
            wrong("Goes to names no host")
        elif blocked:
            out.append({**row, "not": parts[0][0]})
        else:
            row["order"] = [{"hosts": {r: [h for n in names_ for h in cells_for(n, r)] for r in row["roles"]},
                             "evenly": evenly} for names_, evenly in parts]
            if empty := [r for r in row["roles"] if not any(s["hosts"][r] for s in row["order"])]:
                wrong(f"none of these hosts has a {ROLE_NAMES[empty[0]]} cell in the Agents table")
            else:
                out.append(row)
    return out


def set_routing(text: str, value: str) -> str:
    """ORCHESTRATE.md with its Routing table replaced by the rows in `value`, one to a line as `Work | Goes to | When`.
    An empty value or `-` removes the section, and routing goes by the Agents table alone."""
    rows = [[c.strip() for c in line.strip().strip("|").split("|")] for line in value.splitlines() if line.strip()]
    rows = [(r + ["", ""])[:3] for r in rows if r[0].lower() != "work" and not set("".join(r)) <= set("-: ")]
    section = ROUTING_SECTION.search(text)
    if not section and not rows:
        return text
    start, end = section.span() if section else [agents.end() if (agents := AGENTS_SECTION.search(text)) else len(text)] * 2
    before, after = text[:start].rstrip("\n") + "\n\n", text[end:]
    if not rows:
        return before + after
    rows.insert(0, ["Work", "Goes to", "When"])
    widths = [max(len(r[i]) for r in rows) for i in range(3)]
    lines = ["| " + " | ".join(c.ljust(w) for c, w in zip(r, widths)) + " |" for r in rows]
    lines.insert(1, "|" + "|".join("-" * (w + 2) for w in widths) + "|")
    return before + "## Routing\n\n" + "\n".join(lines) + "\n" + ("\n" + after if after else "")


ROLE_NAMES = {"plan": "planner", "build": "builder", "review": "reviewer", "design": "design reviewer"}


def merge_roles(lines: dict, table: dict, conflicts: list | None = None) -> dict:
    """The per-host lines' settings with the table's on top: the table wins for any host it gives a cell. A line that
    names a different model or effort from the cell is added to `conflicts`, because whoever wrote it meant it to take effect."""
    out = copy.deepcopy(lines)
    for role, entry in (table.get("roles") or {}).items():
        mine = out.setdefault(role, {"effort": None, "hosts": {}})
        for host, cell in entry["hosts"].items():
            line = mine["hosts"].get(host) or {}
            if conflicts is not None and any(line.get(k) and cell[k] and line[k] != cell[k] for k in ("model", "effort")):
                label = f"{host.capitalize()} {ROLE_NAMES.get(role, role)}"
                said = " ".join(v for v in (line.get("model"), line.get("effort")) if v)
                runs = " ".join(v for v in (cell["model"], cell["effort"]) if v)
                conflicts.append(f"the settings' {label} line says {said!r}, but the Agents table's cell says {runs!r}, "
                                 f"and the table is what runs; `settings --set \"{label}\" <value>` sets the cell and "
                                 "drops the line")
            mine["hosts"][host] = {"model": cell["model"] or line.get("model"),
                                   "effort": cell["effort"] or line.get("effort")}
    return out


def role_setting(prof: dict, role: str, host: str) -> tuple[str | None, str | None]:
    """The model and effort the settings' lines give this kind of agent on this host; None where they give none."""
    model = effort = None
    while role:
        entry = prof.get("roles", {}).get(role) or {}
        here = entry.get("hosts", {}).get(host) or {}
        model = model or here.get("model")
        effort = effort or here.get("effort") or entry.get("effort")
        role = terms.ROLE_FALLBACK.get(role)
    return model, effort


OLD_PLANS = "docs/modules"  # the plans folder's default before docs/plans; still used when only it exists
NUMBER_WORDS = {w: n for n, w in enumerate(("one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
                                            "ten", "eleven", "twelve"), 1)}


def builders_count(text: str) -> int | None:
    """The most builders the settings' `Builders:` line allows, read as a person would, which `run` keeps to; None
    when the line has no number ("no limit", say), which sets no most. Each number, as a digit or a word, that comes a few words before
    "builder", or a few words before a host's name, is a count, and the counts add up: "two Claude builders and one
    Codex builder" and "2 Codex, 1 Claude" are three. A count with no host's name followed by a colon or a bracket is a
    total with its breakdown after it ("three builders: two Codex and one Claude"), and is taken alone. A line with numbers but no "builder" after any of them takes its first number. In Thrum four to six
    builders ran against "two Codex builders", once right after the lead had told the user the setting was in force."""
    value = evidence.profile_value(text, "builders")
    if not value or evidence.PLACEHOLDER.search(value):
        return None
    number = r"\b(\d+|" + "|".join(NUMBER_WORDS) + r")\b"

    def count(word: str) -> int:
        return int(word) if word.isdigit() else NUMBER_WORDS[word.lower()]
    found = list(re.finditer(number + r"((?:\s+(?!(?:and|or|\d+|" + "|".join(NUMBER_WORDS) +
                             r")\b)[\w.-]+){0,3}?\s+builders?\b)(\s*[:(\u2014])?", value, re.IGNORECASE))
    hosts = r"(?:codex|claude|antigravity)"
    if found and found[0].group(3) and not re.search(rf"\b{hosts}\b", found[0].group(2), re.IGNORECASE):
        return count(found[0].group(1)) or None
    # A number with a host's name within the three words after it counts builders on that host ("2 Codex, 1 Claude",
    # "3 on Codex, one on Claude"), whether or not "builder" follows it.
    words = re.findall(r"[\w.-]+", value)
    on_hosts = []
    for n, w in enumerate(words):
        if re.fullmatch(number, w, re.IGNORECASE):
            after = []
            for x in words[n + 1:n + 4]:
                if re.fullmatch(number, x, re.IGNORECASE):
                    break
                after.append(x)
            if any(re.fullmatch(hosts, x, re.IGNORECASE) for x in after):
                on_hosts.append(count(w))
    if on_hosts:
        return sum(on_hosts) or None
    if found:
        return sum(count(m.group(1)) for m in found) or None
    m = re.search(number, value, re.IGNORECASE)
    return (count(m.group(1)) or None) if m else None


def profile(worktree: Path, strict: bool = False, missing_ok: bool = False, flat_ok: bool = False,
            old_ok: bool = False, read_tip: bool | None = None) -> dict:
    """Reads the project settings from ORCHESTRATE.md (`- **Label:** value` lines). `Merge` and `Test command` must
    be there, because silently pushing, or merging with no test, isn't something to default into. A missing
    settings file, or a missing, unfilled or invalid value, raises SystemExit when strict, and falls back to safe
    defaults (local merge, no test command) with a warning otherwise. `missing_ok` drops the warning for a settings
    file that doesn't exist yet, where the caller says so itself (an unplanned project) or a planner is about to
    write it. A plans folder still in the old flat layout (<MODULE>-DONE.json directly in it) stops the command with
    the `migrate` command to run, unless `flat_ok`; so does a project still using the names from before 2.0, unless
    `old_ok`. When this working copy's settings are only behind the main branch's tip (it hasn't changed them itself),
    the tip's are read instead, unless `old_ok` (migrate rewrites the file here) or `read_tip` is False."""
    path = worktree / "ORCHESTRATE.md"
    problems = [] if path.exists() else [f"no ORCHESTRATE.md in {worktree}"]
    text = path.read_text() if path.exists() else ""
    if text and (not old_ok if read_tip is None else read_tip):
        text = settings_at_tip(worktree, text)
    out = {}
    for key, default in PROFILE_FIELDS.items():
        value = evidence.profile_value(text, key)
        # migrate reads a settings file it is renaming
        if value is None and old_ok and key in old_names.OLD_FIELD_LABELS:
            value = evidence.profile_value(text, old_names.OLD_FIELD_LABELS[key])
        if key in ONE_WORD and value:
            value = value.split()[0]
        if not value:
            if key in REQUIRED and path.exists():
                problems.append(f"{key}: missing ({REQUIRED[key]})")
            out[key] = default
        elif evidence.PLACEHOLDER.search(value) or (key in ALLOWED and value not in ALLOWED[key]):
            problems.append(f"{key}: {value!r}")
            out[key] = default
        else:
            out[key] = value.rstrip("/") if key in ("plans", "evidence", "worktrees") else value
    if out["worktrees"].lower() == "none":
        out["worktrees"] = ""
    if not evidence.profile_value(text,
                                  "plans") and not (worktree / out["plans"]).exists() and (worktree / OLD_PLANS).is_dir():
        out["plans"] = OLD_PLANS  # a project from before docs/plans keeps its modules where they are
    out["merge"] = out["merge"] or "local"
    test = out.pop("test command")
    out["test_command"] = "" if (test or "none").lower() == "none" else test
    setup = out.pop("setup command")
    out["setup_command"] = "" if (setup or "none").lower() == "none" else setup
    quick = (out.pop("pre-queue check") or "").strip().strip("`")
    out["pre_queue_check"] = "" if quick.lower() in ("", "none") or evidence.PLACEHOLDER.search(quick) else quick
    for label in ("display wake", "access check", "build output", "done evidence retention"):
        value = out.pop(label)
        out[label.replace(" ", "_")] = value if value and value.lower() != "none" else None
    if retention := out["done_evidence_retention"]:
        out["done_evidence_scope"] = f"done-work-package-evidence {retention}"
        out["done_evidence_retention"] = helpers.duration_s(retention)
        if out["done_evidence_retention"] is None:
            problems.append(f"done evidence retention: {retention!r} (want a duration, such as 168h, or none)")
    out["effort"] = out["effort"] or config.DEFAULT_EFFORT
    out["models"] = dict(config.DEFAULT_MODELS)
    for m in re.finditer(r"^\s*[-*]\s*\*\*([\w.-]+) model:\*\*[ \t]*(.*)$", text, re.IGNORECASE | re.MULTILINE):
        value = re.sub(r"\*\(.*?\)\*", "", m.group(2)).replace("`", "").strip().split()
        if value and not evidence.PLACEHOLDER.search(value[0]):
            out["models"][m.group(1).lower()] = value[0]
    out["hosts"] = {}
    for m in re.finditer(r"^\s*[-*]\s*\*\*Host ([\w.-]+):\*\*[ \t]*(.*)$", text, re.IGNORECASE | re.MULTILINE):
        name, command = m.group(1).lower(), re.sub(r"\*\(.*?\)\*", "", m.group(2)).replace("`", "").strip()
        missing = [f"{{{k}}}" for k in ("prompt", "model", "effort") if f"{{{k}}}" not in command]
        if name in config.BUILT_IN_HOSTS:
            problems.append(f"host {name}: {command!r} (codex, claude and antigravity are built in, so they take no "
                            "Host line)")
        elif missing:
            # Every launch names its model and effort, so a host whose command can't take them would run on its
            # own default, which the settings didn't choose.
            problems.append(f"host {name}: {command!r} (needs the {', '.join(missing)} placeholder"
                            f"{'s' if len(missing) > 1 else ''}: the script passes the prompt, model and effort to "
                            "every launch, so none is left to the host's own default)")
        else:
            out["hosts"][name] = command
    out["roles"] = role_lines(text, {*config.BUILT_IN_HOSTS, *out["hosts"]}, problems)
    out["agents_table"] = agents_table(text, {*config.BUILT_IN_HOSTS, *out["hosts"]}, problems)
    out["routing_plan"] = routing_plan(text, {*config.BUILT_IN_HOSTS, *out["hosts"]}, out["agents_table"], problems)
    conflicts: list = []
    out["roles"] = merge_roles(out["roles"], out["agents_table"], conflicts)
    runtime.WARNINGS.extend(c for c in conflicts if c not in runtime.WARNINGS)
    gen = re.search(r"\*\*Codex generator:\*\*[ \t]*(.*)$", text, re.MULTILINE)  # older profiles
    if gen:
        m = re.match(r"`?([\w.\-]+)`?[ ,]+`?(\w+)`?", re.sub(r"\*\(.*?\)\*", "", gen.group(1)).strip())
        if m and m.group(2) in config.EFFORTS and "<" not in gen.group(1):
            out["models"]["codex"], out["effort"] = m.group(1), m.group(2)
        else:
            problems.append(f"codex generator: {gen.group(1).strip()!r} (want '<model> <effort>', effort one of "
                            f"{', '.join(sorted(config.EFFORTS))})")
    out["model"] = out["models"]["codex"]
    out["sandbox"] = out.pop("codex sandbox")
    out["claude_permissions"] = out.pop("claude permissions")
    out["antigravity_permissions"] = out.pop("antigravity permissions")
    if (out["antigravity_permissions"] or "").lower() not in ("", "auto", "accept-edits", "plan", "turbo",
                                                              "skip-permissions"):
        problems.append(f"antigravity permissions: {out['antigravity_permissions']!r} (want auto, accept-edits, plan, "
                        "turbo or skip-permissions)")
    out["default_host"] = out.pop("default host").lower()
    out["review_host"] = out.pop("review host").lower()
    if out["review_host"] not in ("", "same", "other", *config.BUILT_IN_HOSTS, *out["hosts"]):
        problems.append(f"review host: {out['review_host']!r} (want same, other, codex, claude, antigravity or a host "
                        "these settings names)")
        out["review_host"] = ""
    out["planner_host"] = out.pop("planner host").lower()
    if out["planner_host"] not in ("", *config.BUILT_IN_HOSTS, *out["hosts"]):
        problems.append(f"planner host: {out['planner_host']!r} (want codex, claude, antigravity or a host these "
                        "settings names)")
        out["planner_host"] = ""
    out["builders"] = builders_count(text)
    out["builders_by_host"] = builders_by_host(text, {*config.BUILT_IN_HOSTS, *out["hosts"]})
    # the line itself is the user's agreement to the first build; a line with no number sets no most
    value = evidence.profile_value(text, "builders")
    out["builders_set"] = bool(value and not evidence.PLACEHOLDER.search(value))
    out["check_in_s"] = check_in_s(out.pop("lead check-in"), problems)
    out["lead_wake"] = lead_wake_setting(out.pop("lead wake"), problems)
    locks =lock_rules.lock_settings_from(text)
    out["shared_resources"], out["lock_hold_limit_s"] = locks["shared"], locks["hold_limit_s"]
    problems += locks["problems"]
    # the lock the test command runs under wherever the script runs it, such as `gpu` or `gpu.alone`, for a test
    # command that uses a device builders' checks queue for; none by default, since most test commands need none
    raw = out.pop("test command lock").replace("`", "").strip().rstrip(".")
    out["test_command_lock"] = None
    if raw and raw.lower() != "none" and not evidence.PLACEHOLDER.search(raw):
        if re.fullmatch(r"[\w.-]+", raw) and raw not in lock_rules.SCRIPT_LOCKS and raw != lock_rules.ALONE:
            out["test_command_lock"] = raw
        else:
            problems.append(f"test command lock: {raw!r} (want one lock name, such as gpu or gpu.alone)")
    out["main_checks"] = main_check_lines(text, problems)
    out["roots"] = [r.strip() for r in out.pop("writable roots").split(",") if r.strip()]
    if Path(out["evidence"]).is_absolute() or ".." in Path(out["evidence"]).parts:
        problems.append(f"evidence: {out['evidence']!r} (want a path inside the repository, such as "
                        f"{evidence.EVIDENCE_DEFAULT}, which the script links to the working folder)")
        out["evidence"] = evidence.EVIDENCE_DEFAULT
    # Graded examples are evidence too, so they live in the working folder. The `Graded examples:` line turns them on:
    # only then does a decision of the user's that overturns a review add one. A name under `Evidence:` is kept as
    # it is; any other name keeps its file name and moves into the working folder.
    graded = out.pop("graded examples")
    named = bool(graded) and graded.lower() != "none"
    out["graded_examples"] = (graded.rstrip("/") if named and evidence.inside(graded, out["evidence"]) else
                              f"{out['evidence']}/{Path(graded).name if named else 'graded-examples.md'}")
    out["graded_examples_named"] = named  # only a named file gains the user's overturned reviews
    # Prose rules the script restates on resumed turns; None when the line is missing or still a placeholder.
    out["bounds"] = {}
    for label in BOUNDS:
        value = evidence.profile_value(text, label, whole=True)
        out["bounds"][label] = value if value and not evidence.PLACEHOLDER.search(value) else None
    if not flat_ok and layout.flat_modules(worktree, out["plans"]):
        raise SystemExit(old_names.flat_refusal(worktree, out["plans"]))
    if not old_ok and (old := old_names.old_names_here(worktree, out["plans"], text)):
        raise SystemExit(old_names.old_names_refusal(worktree, old))
    if not old_ok and path.exists():
        if committed := evidence.committed_evidence(worktree, text):
            raise SystemExit(evidence.evidence_refusal(worktree, committed))
        if not runtime.SERVING_READ_ONLY.is_set():
            evidence.link_evidence(worktree, out["evidence"], remember=True)
    if problems:
        message = "ORCHESTRATE.md has missing, unfilled or invalid fields: " + "; ".join(problems)
        if strict:
            raise SystemExit(message)
        if not (missing_ok and not path.exists()):
            print("warning: " + message, file=sys.stderr)
    runtime.LAST_PROFILE["prof"] = out
    return out


def settings_at_tip(worktree: Path, text: str) -> str:
    """The settings text to read: the main branch tip's when this working copy's is merely behind it, so a worktree or
    module branch that left main before a settings change (a new model, say) doesn't keep running on the old one. A
    copy this branch changed, committed or not, is the lead's or a planner's on its way to main, and is read as it is.
    The tip is the local ref of the main branch, as the last fetch left it; no fetch happens here."""
    def value(label: str, default: str) -> str:
        v = evidence.profile_value(text, label)
        return v.split()[0] if v else default
    merge, remote, branch = value("merge", "local"), value("remote", "origin"), value("branch", "main")
    ref = f"{remote}/{branch}" if merge == "push" else branch
    here = text.encode()
    there = repository.file_at(worktree, ref, config.PROFILE_FILE)
    if there is None or there == here:
        return text
    committed = repository.file_at(worktree, "HEAD", config.PROFILE_FILE)
    base = repository.git(worktree, "merge-base", "HEAD", ref).stdout.strip()
    if committed != here or not base or repository.file_at(worktree, base, config.PROFILE_FILE) != committed:
        return text
    runtime.EMIT_EXTRA["settings_read_from"] = (f"{ref}: the {config.PROFILE_FILE} in {worktree} is behind it, so the "
                                                f"script read "
                                                "the main branch's")
    return there.decode()


def planned_elsewhere(worktree: Path) -> str | None:
    """With no settings file to name the main branch, the likeliest candidates for it (the branch's upstream, the
    remote's default branch, a local main or master, after a quiet fetch) that do have an ORCHESTRATE.md: the first
    one found, or None."""
    if not worktree.is_dir() or repository.git(worktree, "rev-parse", "--git-dir").returncode != 0:
        return None
    if repository.git(worktree, "remote").stdout.strip():
        repository.git(worktree, "fetch", "--quiet")
    candidates = []
    for args in (("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"),
                 ("symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD")):
        r = repository.git(worktree, *args)
        if r.returncode == 0 and r.stdout.strip():
            candidates.append(r.stdout.strip())
    candidates += ["origin/main", "origin/master", "main", "master"]
    for ref in dict.fromkeys(candidates):
        if repository.file_at(worktree, ref, config.PROFILE_FILE) is not None:
            return ref
    return None


def unplanned(worktree: Path) -> dict | None:
    """For a worktree with no ORCHESTRATE.md: that the project isn't planned yet, and the `plan` command as `next`.
    Planned or not is decided from the main branch's tip, so a worktree that is merely behind a tip that has a settings file is
    told that, with the command that brings it up to date, rather than to plan the project again."""
    if (worktree / config.PROFILE_FILE).exists():
        return None
    if ref := planned_elsewhere(worktree):
        if repository.is_ancestor(worktree, "HEAD", ref):
            return {"reason": f"this worktree is behind {ref}, which is planned (it has {config.PROFILE_FILE}) when "
                              f"{worktree} has none; bring the worktree up to date and run again",
                    "behind": ref,
                    "next": commandline.next_cmd(f"git -C {shlex.quote(str(worktree))} merge --ff-only "
                                                 f"{shlex.quote(ref)}",
                                                 "lead", "fast-forwards this worktree to the planned tip")}
        return {"reason": f"{ref} is planned (it has {config.PROFILE_FILE}), but {worktree} has none and has commits "
                          f"{ref} doesn't, so it can't simply be brought up to date. Use a worktree on {ref}, or "
                          "ask the user what this branch is for",
                "behind": ref,
                "next": commandline.next_cmd(f"git -C {shlex.quote(str(worktree))} rebase {shlex.quote(ref)}", "lead",
                                             "this worktree has diverged from the planned tip, and what its own "
                                             "commits are for "
                                             "is for whoever owns the branch to say; on the user's yes this rebases "
                                             "them onto "
                                             "the tip, and otherwise use a worktree on it", decides="human",
                                             ask=f"{worktree} has commits that {ref}, where the plan is, doesn't have. "
                                             f"Should I "
                                     f"rebase them onto {ref}, or is this branch for something else?")}
    return {"reason": f"the project isn't planned yet: there's no ORCHESTRATE.md in {worktree}",
            "next": commandline.next_cmd(commandline.loop_cmd("plan", "--worktree", str(worktree), "--task",
                                                              "Plan the project: <what the user asked for, in their "
                                                              "words>"), "lead",
                                         "the lead writes the vision and scope document, and the project settings "
                                         "(ORCHESTRATE.md) from "
                                         "`settings --template`, then a planner writes the module table, the first "
                                         "module's plan "
                                         "and the test command; give it the user's ask. `plan` sends unmerged files to "
                                         "`adopt` "
                                         "first")}


def codex_flags(prof: dict, role: str = "build") -> list[str]:
    flags = ["-m", prof["model"], "-c", f"model_reasoning_effort={prof['effort']}",
             "-c", "approval_policy=on-request", "-c", "approvals_reviewer=auto_review",
             "-c", f"sandbox_mode={prof['sandbox']}",
             # the agent's own shell commands see the role, as the script's environment already gives it headless
             "-c", f"shell_environment_policy.set.ORCHESTRATE_ROLE={json.dumps(role)}"]
    if output := prof.get("host_build_output"):
        flags += ["-c", f"shell_environment_policy.set.ORCHESTRATE_BUILD_OUTPUT={json.dumps(output)}"]
    if role in ("review", "plan"):
        flags += ["-c", "features.multi_agent=false"]  # the twin of Claude's --disallowedTools Agent
    if prof["sandbox"] == "workspace-write":
        flags += ["-c", "sandbox_workspace_write.network_access=true"]
        if prof["roots"]:
            roots = ",".join(json.dumps(str(Path(r).expanduser())) for r in prof["roots"])
            flags += ["-c", f"sandbox_workspace_write.writable_roots=[{roots}]"]
    return flags


LEAD_RECORDS = "lead-records.json"
DEFECTS_FILE = "defects.jsonl"


def profile_note(drift: dict, prof: dict) -> dict:
    """`settings_differ` for `ready`: the working copy's ORCHESTRATE.md isn't the one at the tip, which every clean
    checkout (builders, reviewers, the script's checks) reads."""
    if not drift.get("settings_differ"):
        return {}
    return {"settings_differ": f"this worktree's {config.PROFILE_FILE} differs from the one at "
            f"{repository.base_ref(prof)}, which "
                               "builders, reviewers and the script's checks read. Once the user has agreed, the "
                               "lead changes each line with `settings --set`"}


def route_role(prof: dict, role: str) -> str | None:
    table = prof.get("agents_table") or {}
    roles = table.get("roles") or {}
    allowed = table.get("allowed") or {}
    if role == "design" and role not in roles and "review" in allowed:
        return "review"
    return role if role in allowed else None


def builders_by_host(text: str, hosts) -> dict:
    """Per-host builder caps from the `Builders:` line, such as "2 Codex, 1 Claude, 1 Antigravity": each number with
    a host's name within the three words after it."""
    value = evidence.profile_value(text, "builders")
    if not value or evidence.PLACEHOLDER.search(value):
        return {}
    number = r"(\d+|" + "|".join(NUMBER_WORDS) + r")"
    words = re.findall(r"[\w.-]+", value)
    out: dict = {}
    for n, w in enumerate(words):
        if not re.fullmatch(number, w, re.IGNORECASE):
            continue
        for x in words[n + 1:n + 4]:
            if re.fullmatch(number, x, re.IGNORECASE):
                break
            if x.lower() in hosts:
                out[x.lower()] = out.get(x.lower(), 0) + (int(w) if w.isdigit() else NUMBER_WORDS[w.lower()])
                break
    return out


SETTINGS_TEMPLATE = """\
# Project settings: <project>

- **Purpose:** docs/plans/VISION.md  *(the vision and scope document, or another document that says what the project is for and what finishes the current goal)*
- **Quality bar:** <how good inspected work has to be, in words, naming shipped examples>
- **References:** <for subjective work, the folder in the repository where the option the user chose and the reference sets are kept; or none>  *(the planner writes it when it chooses a reference)*
- **Plans:** docs/plans  *(script: leave it out for the standard place; an older project may name another folder)*
- **Evidence:** .orchestrate/evidence  *(script: where the working folder opens in each worktree, for reviews, handoffs and saved proof; never committed; leave it out for this standard place)*
- **Worktrees:** .orchestrate/worktrees  *(script: optional; `run --worktree` given the main checkout builds the module in its own worktree on build/<module> in this folder, which git ignores, and `ready` removes it once the module is finished and merged; left out, the folder is .orchestrate/worktrees. With `none`, each run builds in the worktree it is given, the main checkout included, so the lead's checkout changes under it)*
- **Graded examples:** .orchestrate/evidence/graded-examples.md  *(script: optional; with this line, `human accept` and `human rereview` add each review the user overturns to this file in the working folder, so later reviewers learn how strict the user is; left out, nothing is added. Keep it on a new project)*
- **Test command:** none  *(script: required; the project's test command, which must pass before a merge, or `none` until the planner chooses one with the stack. It runs in a clean checkout after the setup command, and must pass before any test exists: `pytest`, for one, exits 5 when it finds no tests)*
- **Setup command:** none  *(script: optional; installs what the tests and checks need in a fresh checkout, into ignored folders, leaving tracked files as they were, such as `npm ci` for a Node project or `pip install -e .` into a virtual environment for a Python one; `none` until the project has the files it installs from, because the script runs it on every merge, the planner's included, and a command that fails stops the merge)*
- **Display wake:** none  *(script: optional shell command run before checking access, to wake the display)*
- **Access check:** none  *(script: optional shell command that exits 0 when the required access works. The script runs it in the agent's checkout before accepting an access block. Each command has up to 30 seconds)*
- **Build output:** none  *(script: optional cache root, absolute or relative to the main checkout. Setup, tests and agent turns can use ORCHESTRATE_BUILD_OUTPUT, a subfolder per module. Merged batches and main-branch checks have their own subfolders. Use tools that safely share output across checkouts)*
- **Done evidence retention:** none  *(script: optional age such as 168h. Automatic cleanup also needs active cleanup consent with scope "done-work-package-evidence 168h", matching the configured duration exactly. Only evidence of recorded Done work packages is eligible)*
- **Merge:** local  *(script: required; `push` rebases onto Remote/Branch and pushes without force; `local` fast-forwards the local Branch only)*
- **Branch:** main  *(script: the main branch)*
- **Remote:** origin  *(script)*
- **Builders:** <which programs build, and the most builders at once if the user wants one, as they said: "Codex, no limit" or "two Claude builders", say>  *(script: the lead writes it, with the user's words, before the first build, and `run` starts no builder until it does; a number is the most at once, the counts adding up, and no number means no most. Within it the lead sets the working number with `builders`)*
- **Lead check-in:** 3h  *(script: optional; how long the supervisor waits for a warning sign before it wakes the lead anyway, such as 3h or 90m; left out, 3 hours)*
- **Lead wake:** auto  *(script: optional; how the supervisor wakes the lead: `auto` the way the lead's host allows (a message to a Claude Code session, a queued message on a Codex app thread), else through the lead's own `watch`; `watch` only through `watch`; or a command with {message} (and {session} for the lead's session id) for a host the script doesn't know)*
- **Default host:** <host>  *(script: optional; codex, claude or a `Host` line's name, for when the lead names none; left out, the host the script runs inside, else the only one installed, else codex, so a project that uses only Claude Code names `claude`)*
- **Review host:** <same|other|host>  *(script: optional; the host for work package reviews: `same` as the builder, `other` than the builder (a reviewer from another company shares fewer of its blind spots), or a host's name; left out, the builder's host)*
- **Planner host:** <host>  *(script: optional, and only if the user wants planners on another host; left out, the `Default host`)*
- **<Host> model:** <model>  *(script: optional, and only when the user named a model; any `<host> model:` line, such as `Claude model:`, sets that host's model)*
- **Claude planner:** <model> <effort>  *(script: optional, and only when the user asked, for a project with no Agents table; a model, an effort or both for one kind of agent on one host: `<Host> planner|builder|reviewer|design reviewer:`; `settings` prints what each kind of agent gets and where it came from)*
- **Reviewer:** <effort>  *(script: optional, and only when the user asked; an effort for one kind of agent on every host)*
- **Effort:** medium  *(script: optional; for builders and reviewers, default medium; planners default to high)*
- **Claude permissions:** auto  *(script: the permission mode for Claude sessions in the background: auto, acceptEdits, dontAsk or bypassPermissions)*
- **Antigravity permissions:** auto  *(script: the agent mode for Antigravity sessions: auto (agy decides which commands run), accept-edits, plan, turbo (the account's own default, often no restrictions) or skip-permissions. In print mode a tool call that needs approval is refused without stopping the turn, and the result line warns)*
- **Codex sandbox:** workspace-write  *(script: or danger-full-access, which only the user chooses; in workspace-write a browser starts once the agent asks to run it outside the sandbox)*
- **Writable roots:** <paths the build writes outside the worktree, separated by commas, such as ~/.cargo, ~/.npm>  *(script)*
- **Host <name>:** <command with {prompt}, {model} and {effort}, and {cwd} if it needs the folder>  *(script: optional; any other command-line agent; the first three placeholders are required, because every launch names its model and effort rather than leave them to the host's default)*
- **<Name> model:** <model>  *(script: needed for each Host line's name, unless the lead passes --model)*

## Agents

| Role            | Codex              | Claude                 | Antigravity          |
|-----------------|--------------------|------------------------|----------------------|
| Planner         | gpt-6.2-sol high   | claude-opus-5-5 high   | gemini-4-carbon high |
| Builder         | gpt-6.2-sol medium | claude-opus-5-5 medium | gemini-4-neon medium |
| Reviewer        | gpt-6.2-sol medium | claude-opus-5-5 medium | gemini-4-neon medium |
| Design reviewer | gpt-6.2-sol high   | claude-opus-5-5 high   | gemini-4-carbon high |

*(script: optional; the lead agrees it with the user before the first build, from `models`. A column is a host the project may use and a cell the model and effort one kind of agent runs on it; `-` or a blank keeps that kind of agent off that host. Every filled cell in a row is a choice the user has agreed to, so a launch that names no host is routed: to the host that would otherwise lose the most quota at its next reset, or one the user agreed a banked-reset plan for. Add `backup` after a cell's model and effort to use it for new work only when no unmarked cell can take the work. Routing skips exhausted windows, recent launch failures, missing CLIs and builder caps. An available builder can resume its session on either a primary or backup host. `run --host` and `plan --host` need `--why` where the table can route; the pin still yields when that launch is unavailable. Drop the columns of hosts the user doesn't use; one column runs everything there, as before. `settings --set 'Agents Builder Codex' 'gpt-6.2-sol high'` sets one cell)*

## Routing

| Work       | Goes to                    | When |
|------------|----------------------------|------|
| Everything | <antigravity, then claude> |      |

*(script: optional; where work goes now, when the user wants something other than the host that would lose the most quota. The Agents table stays filled in for the hosts this leaves out. A lower row overrides the ones above it, and a `not` row holds whatever the others say. `routing --help` gives what each column can say)*

## Starting from a clean clone
<how a new worktree gets to a running product: the setup command, seed data and test accounts, the services it
needs, where secrets come from, and how two worktrees avoid sharing a port or a database>

## Targets

| Target | What it is | Run | Capture | Edge conditions |
|---|---|---|---|---|
| <web-chrome> | <Chrome, desktop> | <`npm run dev`> | <Playwright screenshots, console and network log> | <empty, loading, error, slow network, resize> |
| <cli> | <the built binary> | <`cargo run -- …`> | <transcript and exit code> | <bad arguments, piped input, Ctrl-C> |

## Rules
- **Exclusive resources:** <things only one run at a time may use, such as "simulator"; or none>  *(script: named in each builder's prompt, which wraps a command that uses one in `lock <name> -- <command>`)*
- **Shared resources:** <resources several runs may use at once, each with how many, such as "gpu: 3"; or none>  *(script: `lock gpu` shares it up to that number, and `lock gpu.alone` waits to have it alone, for a run that needs the whole device)*
- **Pre-queue check:** none  *(script: optional; a quick command, such as a formatter or linter check, that `merge` runs in the builder's worktree before the branch joins the merge queue, so a failure it would find costs a minute instead of a turn of the test command; or none)*
- **Test command lock:** none  *(script: a lock name, such as `gpu` or `gpu.alone`, that the script takes whenever it runs the test command, for a test command that uses a shared or exclusive resource)*
- **Lock hold limit:** 30 minutes  *(script: the default; a command under `lock`, or a locked item check, that holds a lock longer is stopped; the test command isn't; or none)*
- **Main-branch check <name>:** `<command>`; every <30m>; gap <leave out>; lock <resource names, or leave out>; timeout <2h>  *(script: optional, one line per check too slow to run before every merge; it runs on the main branch's tip after merges, one run covering everything merged since the last, and gates no work package: a failure that holds is traced to its commit and fixed forward. `every` spaces out the runs; `gap` spaces out every run, even one started by hand, for a check that takes a machine builders share)*
- **Human decides:** <for example: changing the goal; spending; publishing or deploying; anything that can't be undone>  *(script: sent again on resumed turns. To reserve an in-design change, name split or trim, or the module, work package or item ID)*
- **Licences and paths not to touch:** <for example: no GPL code, because the project ships under MIT; ../other-repo belongs to another team, so ask before changing it>  *(script: sent again on resumed turns)*

## Project guidance
- <rules for this kind of work that each agent reads, such as "Building: .agents/skills/<project>-engineering">
"""


def project_paths(worktree: Path, prof: dict) -> dict:
    """The plans folder and the files about the whole project in it, as absolute paths in `worktree`, for
    `settings` and for the prompts of sessions that plan or review a design, so no agent types one."""
    plans = worktree / prof["plans"]
    return {"plans": str(plans), **{k: str(plans / f) for k, f in layout.PROJECT_FILES.items()}}


def paths_for_prompt(tree: Path, prof: dict) -> dict:
    """The vision and scope document, the module list and the plans folder, for a planner's or design reviewer's prompt."""
    paths = project_paths(tree, prof)
    return {k: paths[k] for k in ("vision", "architecture", "plans")}


def settings_paths(worktree: Path, prof: dict) -> dict:
    """Every place the script reads or writes for this repository, as absolute paths, so no agent has to work one
    out from a default and an override."""
    orch = Path(repository.git_common_dir(worktree)) / "orchestrate"
    plans = worktree / prof["plans"]
    return {
        "repository": str(worktree), "settings": str(worktree / config.PROFILE_FILE), "plans": str(plans),
        "modules": {d.name: str(d) for d in sorted(plans.glob("*")) if (d / layout.MODULE_FILES["done"]).is_file()},
        **{k: v for k, v in project_paths(worktree, prof).items() if k != "plans"},
        "evidence": str(worktree / prof["evidence"]), "working_folder": str(orch / "evidence"),
        "graded_examples": str(worktree / prof["graded_examples"]), "results": str(orch / "results"),
        "check_logs": str(orch / "checks"), "jobs": str(orch / "jobs"), "checkouts": str(orch / "verify"),
        "lead_records": str(orch / LEAD_RECORDS), "defects": str(orch / DEFECTS_FILE),
        "main_checks": str(orch / "main-checks"), "usage_ledger": str(orch / "usage.jsonl"),
        "history": str(delivery_history.project_dir(Path(repository.repository_of(repository.git_common_dir(worktree))))),
        "runs": str(config.LOOPS_DIR), "script": str(config.LOOP),
        "module_worktrees": (str(Path(repository.repository_of(repository.git_common_dir(worktree))) / prof["worktrees"])
                             if prof.get("worktrees") else None),
        "skills": {role: str(config.SKILLS / role) for role in ("lead", "planner", "builder", "reviewer")},
    }


class SettingRefused(Exception):
    pass


def set_plans_line(text: str, to: str) -> str:
    """ORCHESTRATE.md with its Plans line naming `to`, adding the line after the last settings line if it has none."""
    return set_setting_line(text, "Plans", to)


AGENTS_CELL = re.compile(r"^agents\s+(planner|builder|reviewer|design reviewer)\s+(\S+)$", re.IGNORECASE)
TABLE_ROLES = ("Planner", "Builder", "Reviewer", "Design reviewer")
HOST_ROLE_LINE = re.compile(r"^([\w.-]+)\s+(design reviewer|planner|builder|reviewer)$", re.IGNORECASE)


def set_agents_cell(text: str, role: str, host: str, value: str) -> str:
    """ORCHESTRATE.md with one cell of its Agents table set: the row for `role`, the column for `host`, adding the
    section, the row or the column when it has none. `-` clears the cell, keeping that kind of agent off that host."""
    role = next(r for r in TABLE_ROLES if r.lower() == role.lower())
    section = AGENTS_SECTION.search(text)
    rows: list[list[str]] = []
    if section:
        lines = [l for l in section.group(1).splitlines() if l.strip().startswith("|")]
        rows = [[c.strip() for c in l.strip().strip("|").split("|")] for l in lines]
        rows = [r for i, r in enumerate(rows) if i == 0 or not set("".join(r)) <= set("-: ")]
    if not rows:
        rows = [["Role"]]
    head = rows[0]
    col = next((i for i, c in enumerate(head) if c.lower() == host.lower()), None)
    if col is None:
        head.append(host.capitalize())
        col = len(head) - 1
    row = next((r for r in rows[1:] if r and r[0].lower() == role.lower()), None)
    if row is None:
        row = [role]
        rows.append(row)
        rows[1:] = sorted(rows[1:], key=lambda r: next((i for i, x in enumerate(TABLE_ROLES) if x.lower() ==
                                                        r[0].lower()), 9))
    for r in rows:
        r.extend([""] * (len(head) - len(r)))
    row[col] = "-" if value.strip() in NO_CELL else value.strip()
    widths = [max(len(r[i]) for r in rows) for i in range(len(head))]
    fmt = lambda r: "| " + " | ".join(c.ljust(w) for c, w in zip(r, widths)) + " |"
    table = "\n".join([fmt(head), "|" + "|".join("-" * (w + 2) for w in widths) + "|", *map(fmt, rows[1:])])
    if section:
        body = section.group(1)
        spans = [m.span() for m in re.finditer(r"^[ \t]*\|.*$", body, re.M)]
        if spans:
            new_body = body[:spans[0][0]] + table + body[spans[-1][1]:]
        else:
            new_body = "\n\n" + table + "\n\n" + body.lstrip("\n")
        return text[:section.start(1)] + new_body + text[section.end(1):]
    return text.rstrip("\n") + "\n\n## Agents\n\n" + table + "\n"


def set_setting_line(text: str, label: str, value: str) -> str:
    """ORCHESTRATE.md with its `label` line set to `value`, adding the line after the last settings line if it has
    none. A note in *(...)* after the old value is dropped with it. `Agents <Role> <Host>`, such as `Agents Builder
    Codex`, sets one cell of the Agents table instead, `Routing` replaces the routing plan's rows, and so does `<Host> <role>`, such as `Antigravity builder`, when
    the settings have an Agents table."""
    if label.strip().lower() == "routing":
        return set_routing(text, value)
    if m := AGENTS_CELL.match(label.strip()):
        return set_agents_cell(text, m.group(1), m.group(2), value)
    if (m := HOST_ROLE_LINE.match(label.strip())) and AGENTS_SECTION.search(text):
        # With an Agents table the table is what runs, so a host's line for one kind of agent sets its cell, and the
        # old line goes, since it would only disagree. A value with an effort only keeps the cell's model.
        host, role = m.group(1), m.group(2)
        words = value.split()
        if words and all(w.lower() in config.EFFORTS for w in words):
            kind = terms.ROLE_KINDS[role.lower()]
            cell = (agents_table(text, {host.lower()}, []).get("roles", {}).get(kind, {}).get("hosts", {})
                    .get(host.lower()) or {})
            value = f"{cell['model']} {value}" if cell.get("model") else value
        old = re.compile(rf"^\s*[-*]\s*\*\*{re.escape(label.strip())}:\*\*.*\n?", re.IGNORECASE | re.MULTILINE)
        return set_agents_cell(old.sub("", text, count=1), role, host, value)
    line = re.compile(rf"^(\s*[-*]\s*\*\*{re.escape(label)}:\*\*[ \t]*).*$", re.IGNORECASE | re.MULTILINE)
    if line.search(text):
        return line.sub(lambda m: m.group(1) + value, text, count=1)
    settings = list(re.finditer(r"^\s*[-*]\s*\*\*[^*]+:\*\*.*$", text, re.MULTILINE))
    at = settings[-1].end() if settings else len(text)
    return text[:at] + ("\n" if at else "") + f"- **{label}:** {value}" + ("" if at < len(text) else "\n") + text[at:]


#
# A main-branch check is a slow check that runs on the main branch's tip after merges, rather than on each builder's
# work before each merge, and one run covers every commit merged since the last. In Thrum the exact-image verifier took
# about 16 minutes on a GPU while the main branch moved about every 20, so a proof required of each builder before each
# merge was usually out of date before it could be used, and the build stalled. Each check is declared in the project
# settings with a `Main-branch check <name>:` line. One run at a time per check, for the whole repository: a second
# request joins the run in flight. A failed run is tried again once before the main branch is called failing, because
# about a quarter of Thrum's verifier runs failed with nothing changed. A failure that holds is bisected over the main
# branch's commits since the last pass, and the result names the first failing commit. An item proves itself with
# `python3 "$ORCHESTRATE_SCRIPT" main-check <name>`, which passes when a pass covers its commit, so the script's run of
# the items' checks on the merged tip shares one result instead of each work package repeating the slow check.
#
# Everything is kept under <git common dir>/orchestrate/main-checks/<name>/, which every worktree sees: `runs/` holds
# one JSON file per finished run, `current.json` the run in flight, `run.lock` the lock its runner holds, `logs/` each
# attempt's whole output, and `checkout/` the disposable checkout used for the flight.

MAIN_CHECK_LINE = re.compile(r"^\s*[-*]\s*\*\*Main-branch check ([^*:]+?):\*\*[ \t]*(.*)$", re.IGNORECASE | re.MULTILINE)


MAIN_CHECK_TIMEOUT_S = 2 * 3600.0  # one attempt's limit when the line gives no `timeout`


def main_check_lines(text: str, problems: list) -> dict:
    """The project settings' main-branch checks: `{name: {"command", "every_s", "gap_s", "locks", "timeout_s"}}`, from lines
    such as `- **Main-branch check exact-images:** \\`./dev verify\\`; every 30m; lock gpu`. The command is the text
    in backticks, or else everything before the first `;`. `every` is the least time between the starts of two runs
    when nobody is waiting on one (none: a run may start as soon as one is asked for), `gap` the least time between
    them even when someone is waiting, for a check that shares a machine with builders, `lock` names the `lock` command's resources the run holds
    (several with commas), and `timeout` limits one attempt (default two hours). A line still holding a placeholder
    is the template's, and is skipped."""
    out: dict = {}
    for m in MAIN_CHECK_LINE.finditer(text):
        name, raw = m.group(1).strip(), re.sub(r"\*\(.*?\)\*", "", m.group(2)).strip()
        if not raw or evidence.PLACEHOLDER.search(name) or evidence.PLACEHOLDER.search(raw):
            continue
        label = f"main-branch check {name}"
        if not re.fullmatch(r"[\w.-]+", name):
            problems.append(f"{label}: a check's name may only use letters, digits, '.', '_' and '-'")
            continue
        if name in out:
            problems.append(f"{label}: named twice")
            continue
        quoted = re.match(r"`([^`]+)`(.*)$", raw)
        command, rest = (quoted.group(1), quoted.group(2)) if quoted else raw.partition(";")[::2]
        spec = {"command": command.strip(), "every_s": 0.0, "gap_s": 0.0, "locks": [], "timeout_s": MAIN_CHECK_TIMEOUT_S}
        if not spec["command"]:
            problems.append(f"{label}: no command (write it in backticks)")
            continue
        for key, field in (("every", "every_s"), ("gap", "gap_s"), ("timeout", "timeout_s")):
            if found := re.search(rf"\b{key}\s+([\d.]+\s*[A-Za-z]+|[^\s;,]+)", rest, re.IGNORECASE):
                seconds = helpers.duration_s(found.group(1))
                if seconds is None or (key == "timeout" and seconds <= 0):
                    problems.append(f"{label}: {key} {found.group(1)!r} (want a time such as 30m or 2h)")
                else:
                    spec[field] = seconds
        if found := re.search(r"\blocks?\s+([\w.-]+(?:\s*(?:,|\band\b)\s*[\w.-]+)*)", rest, re.IGNORECASE):
            spec["locks"] = sorted({n for n in re.split(r"\s*(?:,|\band\b)\s*", found.group(1))
                                    if n and n.lower() not in ("every", "gap", "timeout")})
        out[name] = spec
    return out


LEAD_CHECK_IN_S = 3 * 3600.0  # how long `watch` waits for a warning sign before it wakes the lead anyway


def check_in_s(value: str | None, problems: list) -> float:
    """The settings' `Lead check-in` in seconds: a time such as "3h", "90 minutes" or "2" (hours)."""
    if not value:
        return LEAD_CHECK_IN_S
    seconds = helpers.duration_s(value) or (float(value) * 3600 if re.fullmatch(r"\d+(\.\d+)?",
                                                                                value.strip()) else None)
    if not seconds:
        problems.append(f"lead check-in: {value!r} (want a time, such as 3h or 90m)")
        return LEAD_CHECK_IN_S
    return seconds


def lead_wake_setting(value: str | None, problems: list | None = None) -> str:
    """The settings' `Lead wake`: `auto` (the default) wakes the lead the way its host allows, `watch` only through
    its own `watch`, and a command holding {message} is run to wake a lead on a host the script doesn't know."""
    raw = (value or "").replace("`", "").strip()
    if not raw or raw.lower() == "auto" or evidence.PLACEHOLDER.fullmatch(raw):
        return "auto"
    if raw.lower() == "watch":
        return "watch"
    if "{message}" in raw:
        return raw
    if problems is not None:
        problems.append(f"lead wake: {value!r} (want auto, watch, or a command with {{message}})")
    return "auto"
