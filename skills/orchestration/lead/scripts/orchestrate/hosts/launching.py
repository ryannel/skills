"""Launching a session: the host's command, the model and effort, and preflight warnings."""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from relay import antigravity as relay_agy
from relay import claude as relay_claude
from relay import codex as relay_codex
from relay import hosts as relay

from orchestrate import config
from orchestrate import helpers
from orchestrate import runtime
from orchestrate import commandline
from orchestrate import repository
from orchestrate.plans import layout
from orchestrate import settings
from orchestrate import worktrees
from orchestrate import registry
from orchestrate.hosts import quotas
from orchestrate.hosts import routing


def turn_settings(rollout: Path) -> list[tuple[str, str, str]]:
    """(turn id, model, effort) for each turn a Codex rollout records."""
    return [(p.get("turn_id"), p.get("model"), p.get("effort"))
            for p in (e.get("payload", {}) for e in helpers.json_lines(rollout, '"turn_context"'))]


def pin_mismatches(rollout: Path, model_pin: str = config.DEFAULT_MODEL,
                   effort_pin: str = config.DEFAULT_EFFORT) -> list[str]:
    # Codex's auto-review turns run in their own rollout files, so they don't show up here.
    return [f"{turn}: {model}/{effort}" for turn, model, effort in turn_settings(rollout)
            if (model, effort) != (model_pin, effort_pin)]


def plugin_components(home: Path, kind: str) -> dict[str, str]:
    """{component name: plugin} for the `kind` ("skills" or "agents") of every plugin installed under `home`
    (CLAUDE_HOME or CODEX_HOME). Both hosts copy an installed plugin to plugins/cache/<marketplace>/<plugin>/<version>/;
    a copy of this repository holds every plugin's files, so only the components its marketplace entry lists count.
    Without an entry, the standard layout (skills/<name>/SKILL.md, agents/<name>.md) does. Claude also loads a plugin
    from a local-path marketplace in place, enabled in settings.json."""
    roots = [(Path(v), Path(v).parent.name) for v in glob.glob(str(home / "plugins/cache/*/*/*")) if Path(v).is_dir()]
    try:
        enabled = json.loads((home / "settings.json").read_text()).get("enabledPlugins") or {}
        known = json.loads((home / "plugins/known_marketplaces.json").read_text())
    except (OSError, ValueError, AttributeError):
        enabled, known = {}, {}
    for key, on in enabled.items():
        plugin, _, market = key.partition("@")
        where = (known.get(market) or {}).get("installLocation") if on and isinstance(known, dict) else None
        if where and Path(where).is_dir():
            roots.append((Path(where), plugin))
    found = {}
    for root, plugin in roots:
        try:
            entries = json.loads((root / ".claude-plugin/marketplace.json").read_text()).get("plugins") or []
            listed = next((e.get(kind) for e in entries if e.get("name") == plugin), None)
        except (OSError, ValueError, AttributeError):
            listed = None
        if isinstance(listed, str):
            listed = [listed]
        if listed:
            paths = [root / p for p in listed]
        else:
            paths = list((root / kind).glob("*")) if (root / kind).is_dir() else []
        for p in paths:
            if kind == "skills" and (p / "SKILL.md").exists():
                found.setdefault(p.name, plugin)
            elif kind == "agents" and p.suffix == ".md" and p.exists():
                found.setdefault(p.stem, plugin)
    return found


def skill_note(name: str, host: str = "codex") -> str:
    """How the agent finds a skill: the file always, plus the name Codex knows it by (namespaced when a plugin
    installed it). Claude finds a plugin skill by its bare name when no other skill has it."""
    path = config.SKILLS / name / "SKILL.md"
    where = f"the file is {path}" if path.exists() else ""
    if host != "codex":
        return where or name
    plugin = plugin_components(config.CODEX_HOME, "skills").get(name)
    named = f"`{plugin}:{name}` in Codex" if plugin else f"${name} in Codex"
    return named + (f"; {where}" if where else "")


def host_command(host: str, prof: dict, model: str, effort: str, worktree: Path, prompt: str,
                 session: str | None, role: str = "build", new_id: str | None = None, title: str = "") -> tuple[list[str], dict | None]:
    """The command line and environment for one headless turn on `host`, as agent-relay builds it, with the flags
    that are orchestrate's own: Codex's sandbox and approvals, the role in the agent's environment, no subagents for
    reviewers and planners, and the repository's shared .git folder writable. `new_id` names a new Claude session."""
    shared = repository.git_common_dir(worktree)
    output = worktrees.build_output_env(worktree, prof, runtime.LIVE.get("module"))
    env = {"ORCHESTRATE_ROLE": role}
    if output:
        env["ORCHESTRATE_BUILD_OUTPUT"] = output["ORCHESTRATE_BUILD_OUTPUT"]
        prof = {**prof, "roots": [*(prof.get("roots") or []), env["ORCHESTRATE_BUILD_OUTPUT"]],
                "host_build_output": env["ORCHESTRATE_BUILD_OUTPUT"]}
    if host == "codex":
        req = relay.Request(prompt=prompt, cwd=str(worktree), session=session, add_dirs=[shared], env=env,
                            args=settings.codex_flags({**prof, "model": model, "effort": effort}, role))
        args, env = relay_codex.Codex().command(req)
        return [config.CODEX, *args[1:]], env
    if host == "claude":
        req = relay.Request(prompt=prompt, cwd=str(worktree), model=model, effort=effort, session=session,
                            mode=prof.get("claude_permissions", "auto"), add_dirs=[shared], name=title or None,
                            env=env,
                            args=["--disallowedTools", "Agent"] if role in ("review", "plan") else [])
        args, env = relay_claude.Claude().command(req, new_id=new_id)
        return [config.CLAUDE, *args[1:]], env
    if host == "antigravity":
        # The mode goes through --settings, not --mode, which print mode refuses (antigravity-cli#1787); turbo is
        # agy's default and takes no setting, and skip-permissions only the user chooses, in the settings.
        req = relay.Request(prompt=prompt, cwd=str(worktree), model=model, effort=effort, session=session,
                            mode=(prof.get("antigravity_permissions") or "auto").lower(),
                            # agy's sandbox opens only the folders it is given, and a builder runs this script
                            # for its checks, its locks and its merge
                            add_dirs=[shared, str(config.LOOP.parent)], env=env)
        args, env = relay_agy.Antigravity().command(req)
        return [config.AGY, *args[1:]], env
    template = prof.get("hosts", {}).get(host)
    if not template:
        raise SystemExit(f"error: unknown host {host!r}; use codex, claude, antigravity, or add a "
                         f"'- **Host {host}:** <command>' line to ORCHESTRATE.md")
    values = {"prompt": prompt, "model": model, "effort": effort, "cwd": str(worktree)}
    return [token.format(**values) for token in shlex.split(template)], {**os.environ, **env}


def check_host_pin(a: argparse.Namespace, prof: dict, role: str) -> None:
    if a.host and role in ("plan", "build") and settings.route_role(prof, role) and not (getattr(a, "why",
                                                                                                 None) or "").strip():
        raise SystemExit("error: --host overrides the Agents table; give --why, or omit --host to route automatically")


def resolve(a: argparse.Namespace, prof: dict, role: str, preferred: str | None = None,
            avoid: str | None = None, stick: str | None = None, module: str | None = None,
            work_package: str | None = None) -> tuple[str, str, str]:
    """The host, model and effort for this launch. Each is the first of these that is set: what the lead passed; the
    settings line for this kind of agent on this host; for the effort, its line for this kind of agent on any host;
    the settings' line for the host (`Codex model`) or for every agent (`Effort`); the built-in default. A planner's
    default effort is high. `role` is plan, build, review or design. Settings without an Agents table row still
    use `Planner host` and `Review host` as before."""
    explicit = (a.host or "").lower()
    prior = preferred or (prof.get("planner_host") if role == "plan" else None)
    why = (getattr(a, "why", None) or "").strip()
    table = settings.route_role(prof, role)
    work = routing.work_names(Path(a.worktree), prof, module, work_package,
                              getattr(a, "label", None)) if table and getattr(a, "worktree", None) else set()
    row, places = routing.routing_steps(prof, role, work) if table else (None, {})
    if explicit and why == commandline.FAILOVER_WHY and table and \
            explicit not in places:
        # A failover names the host the settings allowed when the launch failed; if the user has since kept work off
        # it, the launch routes among the hosts they allow now.
        explicit = ""
        a = argparse.Namespace(**{**vars(a), "host": None})
    check_host_pin(a, prof, role)
    if explicit and why and why != commandline.FAILOVER_WHY and role in ("plan", "build"):
        runtime.EMIT_EXTRA["host_pin"] = {"host": explicit, "model": a.model or routing.launch_model(prof, role,
                                                                                                     explicit),
                                          "why": why}
    # a work package is one piece of work however often its run restarts; each planner and review is its own
    piece = f"{module} {work_package}" if role == "build" else str(os.getpid())
    routed = routing.routed_host(a, prof, role, explicit, avoid, stick=stick, work=work, piece=piece)
    if routed is not None:
        host = routed["host"]
    else:
        default = None if row else routing.default_host(prof)
        prior, allowed = None if row else prior, list(places)
        host = explicit or next((h for h in (stick if allowed else None, prior, default, *allowed)
                                 if h and (not allowed or (h in allowed and quotas.host_installed(h)))), None)
        if not host and table:
            raise routing.NoRoute({"why": "routing could not read availability and no configured host is installed"})
    if not host:
        raise routing.NoRoute(routed)
    _, line_effort = settings.role_setting(prof, role, host)
    # The explicitly named model and effort belong to the requested host.
    model = (a.model if not explicit or host == explicit else None) or routing.launch_model(prof, role, host)
    if a.model and (not explicit or host == explicit):
        model_hosts = {m["host"] for m in quotas.catalogue().get("models", []) if m.get("id") == a.model}
        if model_hosts and host not in model_hosts or not model_hosts and not explicit:
            belongs = f" belongs to {', '.join(sorted(model_hosts))}" if model_hosts else " has no known host"
            raise SystemExit(f"error: model {a.model!r}{belongs}, so it cannot be routed to {host}; "
                             "give --host for the intended host, or omit --model to use the Agents table")
    if not model:  # never left to the host's own default
        raise SystemExit(f"error: host {host} needs --model, or a '- **{host.capitalize()} model:** <model>' line in "
                         "the project settings, because every launch names its model")
    effort = (a.effort if not explicit or host == explicit else None) or line_effort or (
        "high" if role == "plan" else prof["effort"])
    if effort not in config.EFFORTS:
        raise SystemExit(f"error: effort {effort!r} isn't one of {sorted(config.EFFORTS)}")
    runtime.LAUNCH_HOSTS.add(host)
    # The result line says what the session ran on, so the lead can report it without passing every flag itself.
    runtime.EMIT_EXTRA.setdefault("ran_on", {"host": host, "model": model, "effort": effort})
    return host, model, effort


def pin_check(host: str, session: str | None, seen: str | None, model: str, effort: str) -> tuple[list[str], dict]:
    """(turns that ran on another model or effort, what the script verified the session ran on). The second holds a
    field only when the host's own output showed it: Codex's rollout shows model and effort, Claude's stream shows the
    model only, and other hosts show neither. Missing telemetry stays missing, never assumed."""
    if host == "codex" and session and (rollout := registry.rollout_for(session)):
        bad, turns = pin_mismatches(rollout, model, effort), turn_settings(rollout)
        return bad, ({"model": model, "effort": effort} if turns and not bad else {})
    if host == "claude" and seen:
        return ([f"ran on {seen}, not {model}"], {}) if not seen.startswith(model) else ([], {"model": seen})
    return [], {}


def still_observed(before: dict | None, now_seen: dict) -> dict:
    """What every turn so far was verified on: a field drops out as soon as one turn couldn't show it."""
    return dict(now_seen) if before is None else {k: v for k, v in before.items() if now_seen.get(k) == v}


def cli_version(host: str, path: str | None = None) -> str | None:
    """What the binary that ran the turns says its version is (`--version`), or None where it can't be read. A
    visible Codex turn runs in the app, so its version is the app's bundled CLI."""
    exe = (config.CODEX_APP_CLI if path == "visible" else config.CODEX) if host == "codex" else config.CLAUDE if host == "claude" else None
    if not exe:
        return None
    if exe not in runtime._VERSIONS:
        try:
            out = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=20)
            runtime._VERSIONS[exe] = (out.stdout.strip().splitlines() or [None])[0] if out.returncode == 0 else None
        except (OSError, subprocess.SubprocessError):
            runtime._VERSIONS[exe] = None
    return runtime._VERSIONS[exe]


def launch_record(host: str, model: str, effort: str, path: str | None, observed: dict | None) -> dict:
    """Who ran a build or review. `model` and `effort` are what the script asked for; `observed` is only what it
    verified from the host's output; `cli` is the binary's own version string, or null when it couldn't be read."""
    rec = {"host": host, "model": model, "effort": effort, "observed": observed or {}, "cli": cli_version(host, path)}
    return {**rec, "path": path} if path else rec


def claude_version_tuple(text: str | None) -> tuple[int, ...] | None:
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", text or "")
    return tuple(int(x) for x in m.groups()) if m else None


CLAUDE_AGENTS_MD = (2, 1, 277)  # the first Claude Code that reads AGENTS.md itself (Claude Code memory docs, 9 Nov 2026)


ROLE_SKILLS = {"build": "builder", "review": "reviewer", "plan": "planner"}


def instruction_warnings(worktree: Path, exe_version: str | None) -> list[str]:
    """Whether a Claude session started in `worktree` reads the repository's AGENTS.md, as far as files and the CLI
    version can show. By default Claude reads AGENTS.md only when no CLAUDE.md, .claude/CLAUDE.md or CLAUDE.local.md
    sits in the folder or above it, and only from v2.1.277; an `@AGENTS.md` import in CLAUDE.md works on any."""
    if not (worktree / "AGENTS.md").exists():
        return []
    fix = "add a CLAUDE.md beside it whose first line is `@AGENTS.md`"
    imports = [p for p in (worktree / "CLAUDE.md", worktree / ".claude/CLAUDE.md") if p.exists() and (
        (p.is_symlink() and p.resolve() == (worktree / "AGENTS.md").resolve())
        or re.search(r"^@(\./|\.\./)?AGENTS\.md\b", p.read_text(errors="replace"), re.MULTILINE))]
    if imports:
        return []
    user = {Path.home() / ".claude/CLAUDE.md", config.CLAUDE_HOME / "CLAUDE.md"}  # the user's own file doesn't count
    counted = [p for d in (worktree, *worktree.parents)
               for p in (d / "CLAUDE.md", d / ".claude/CLAUDE.md", d / "CLAUDE.local.md") if p.exists()
               and p not in user]
    if counted:
        return [f"{counted[0]} stops Claude reading {worktree / 'AGENTS.md'} (unless Project instructions is "
                f"claude-md-and-agents-md); to share it, add `@AGENTS.md` to {worktree / 'CLAUDE.md'}"]
    version = claude_version_tuple(exe_version)
    if version is None:
        return [f"couldn't read the version of {config.CLAUDE}, so whether it reads AGENTS.md is unknown; to be sure, "
                f"{fix}"]
    if version < CLAUDE_AGENTS_MD:
        return [f"{config.CLAUDE} is {'.'.join(map(str, version))}, which doesn't read AGENTS.md (needs 2.1.277), and "
                f"this "
                f"repository has no CLAUDE.md, so Claude agents start without its rules; upgrade the CLI or {fix}"]
    return []


def skill_warnings(host: str, worktree: Path, role: str) -> list[str]:
    """Whether the role's skill is installed where `host` finds skills by name. The prompt names the skill's file
    either way, so a miss is a warning: the agent can still read it."""
    name = ROLE_SKILLS.get(role)
    if not name or host not in config.BUILT_IN_HOSTS:
        return []
    dirs = (worktree, *worktree.parents)
    if host == "antigravity":
        gemini = Path(os.environ.get("ORCHESTRATE_GEMINI_HOME") or Path.home() / ".gemini")
        places = [gemini / "config/skills", gemini / "skills", gemini / "antigravity-cli/skills",
                  *(d / ".agents/skills" for d in dirs)]
        found = any((p / name / "SKILL.md").exists() for p in places) or \
            any(gemini.glob(f"config/plugins/*/skills/{name}/SKILL.md")) or \
            any(gemini.glob(f"config/plugins/*/*/skills/{name}/SKILL.md"))
        if found:
            return []
        return [f"{name} isn't installed where antigravity finds skills by name ({gemini}/config/skills, "
                ".agents/skills or a plugin under ~/.gemini/config/plugins); install.py installs it, and the prompt "
                "gives its file path, so the agent can still read it"]
    if host == "claude":
        places = [config.CLAUDE_HOME / "skills", *(d / ".claude/skills" for d in dirs)]
        found = any((p / name / "SKILL.md").exists() for p in places) or name in plugin_components(config.CLAUDE_HOME,
                                                                                                   "skills")
        where = f"{config.CLAUDE_HOME}/skills, .claude/skills or an installed plugin"
    else:
        places = [config.AGENTS_HOME / "skills", Path("/etc/codex/skills"), *(d / ".agents/skills" for d in dirs)]
        found = any((p / name / "SKILL.md").exists() for p in places) or name in plugin_components(config.CODEX_HOME,
                                                                                                   "skills")
        where = f"{config.AGENTS_HOME}/skills, .agents/skills or an installed plugin"
        if not found and (config.CODEX_HOME / "skills" / name / "SKILL.md").exists():
            where += f" (it's in {config.CODEX_HOME}/skills, which Codex's skills docs don't list)"
    if found:
        return []
    return [f"{name} isn't installed where {host} finds skills by name ({where}); the prompt gives its file path, "
            "so the agent can still read it"]


def preflight(host: str, worktree: Path, role: str, module: str | None = None, work_package: str | None = None) -> list[str]:
    """Launch-aware loader checks for the resolved host and its actual binary. Warnings only: each names its fix,
    and none stops the launch. The browser warning needs the work package, so `run` adds it once it knows which one
    it builds (see `browser_warnings`)."""
    found = skill_warnings(host, worktree, role)
    if host == "antigravity" and not (shutil.which(config.AGY) or Path(config.AGY).exists()):
        found = [f"the Antigravity CLI isn't installed ({config.AGY}); install it with `curl -fsSL "
                 "https://antigravity.google/cli/install.sh | bash`, then run `agy` once to sign in"] + found
    if host == "claude":
        found = instruction_warnings(worktree, cli_version("claude")) + found
    if host == "codex" and role == "build" and work_package:  # a reviewer that needs one asks for it, and gets it
        found += browser_warnings(worktree, module, work_package)
    for w in found:
        print("warning: " + w, file=sys.stderr)
    runtime.WARNINGS[:] = found
    return found


BROWSER = re.compile(r"\b(chrome|chromium|browsers?|playwright|puppeteer|webkit|firefox|safari|headless|webdriver|"
                     r"selenium|cdp)\b", re.IGNORECASE)


def browser_needs(worktree: Path, prof: dict, module: str | None = None, work_package: str | None = None) -> list[str]:
    """What plainly needs a browser: the settings' targets whose row names one, and the open work packages' items that
    use such a target or name a browser in their check, inspect or target. Read from this worktree's files. With a
    module and a work package, only that work package's items: in Thrum one builder's result listed 18 items from other
    modules, which its builder would never touch."""
    text = repository.file_here(worktree, config.PROFILE_FILE) or b""
    section = re.search(r"^##\s+Targets\s*$(.*?)(?=^##\s|\Z)", text.decode(errors="replace"), re.M | re.S)
    targets = []
    for row in (section.group(1) if section else "").splitlines():
        cells = [c.strip(" `<>") for c in row.strip().strip("|").split("|")]
        if len(cells) > 1 and cells[0] and not set(cells[0]) <= set("-: ") and cells[0].lower() != "target" \
                and BROWSER.search(row):
            targets.append(cells[0])
    found = [] if work_package else [f"target {t}" for t in targets]
    stems = [s for s in layout.modules_here(worktree, prof) if not module or s.upper() == module.upper()]
    for path in [worktree / layout.done_rel(prof, stem) for stem in stems]:
        try:
            doc = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        for m in doc.get("work_packages") or []:
            if not isinstance(m, dict) or m.get("status") == "done" or (work_package and m.get("id") != work_package):
                continue
            for i in m.get("items") or []:
                if not isinstance(i, dict):
                    continue
                said = " ".join(str(i.get(k) or "") for k in ("check", "inspect", "target"))
                if i.get("target") in targets or BROWSER.search(said):
                    found.append(f"{doc.get('module') or path.parent.name} {i.get('id')}")
    return found


def browser_warnings(worktree: Path, module: str | None = None, work_package: str | None = None) -> list[str]:
    """A Codex agent in workspace-write can't start a browser (Chrome and Playwright's headless shell exit at once,
    with no output). It can run one outside the sandbox only by asking for escalation, which the script's
    approvals_reviewer=auto_review grants or refuses per command: a reviewer that asked got Chromium that way, and a
    builder that never asked lost a session finding out. So warn, with the fixes, when the work plainly needs one."""
    try:
        prof = settings.profile(worktree, missing_ok=True)
    except SystemExit:
        return []
    if prof.get("sandbox", "workspace-write") != "workspace-write":
        return []
    needs = browser_needs(worktree, prof, module, work_package)
    if not needs:
        return []
    shown = ", ".join(needs[:6]) + (f" and {len(needs) - 6} more" if len(needs) > 6 else "")
    return [f"{shown} need a browser, which starts on Codex only outside the workspace-write sandbox, so the agent "
            "has to ask to run it there. Its prompt says to; if auto-review refuses, tell the agent with `run "
            "--message` that it may, and why"]


def floor_reason(host: str, code: int, err: str) -> str:
    if code == 127:
        return f"the {host} CLI couldn't start: {err.strip()[-200:]}"
    if host == "antigravity" and re.search(r"sign in|authenticat", err, re.IGNORECASE):
        return ("the Antigravity CLI asked to sign in, as it also does when it can't reach Google; if the network is "
                "fine, the user runs `agy` once in a terminal to sign in")
    if routing.launch_failure(err, code or 1) == "model":
        return f"{host} refused the model: {err.strip().splitlines()[-1][-200:]}"
    if re.search(r"quota|rate limit|usage limit|resource.?exhausted|429", err, re.IGNORECASE):
        return f"{host} is out of quota for now: {err.strip()[-160:]}"
    return f"two failed turns or no session on {host}; likely quota, sign-in or outage"


def recent_host_pins(worktree: Path, since: str) -> list[dict]:
    pins = []
    try:
        with (repository.loop_dir(worktree) / "results.jsonl").open() as handle:
            for line in handle:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if row.get("at", "") >= since:
                    pins.extend({**pin, "at": row["at"], "command": row.get("command"),
                                 "module": row.get("module")} for pin in row.get("host_pins") or [])
    except OSError:
        pass
    return pins
