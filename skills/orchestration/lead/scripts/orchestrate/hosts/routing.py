"""Choosing a host for each role from the settings, the quota and recent launch failures."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import time
from datetime import datetime
from pathlib import Path

from relay import quota as host_quota

from orchestrate import config
from orchestrate import helpers
from orchestrate import runtime
from orchestrate import commandline
from orchestrate import repository
from orchestrate.plans import layout
from orchestrate import settings
from orchestrate import locks
from orchestrate import registry
from orchestrate import cost
from orchestrate.hosts import quotas


def default_host(prof: dict) -> str:
    """The settings' Default host, else the host this command runs inside, else the only one installed, else codex."""
    if prof.get("default_host"):
        return prof["default_host"]
    if os.environ.get("CLAUDECODE"):
        return "claude"
    if os.environ.get("CODEX_THREAD_ID") or os.environ.get("CODEX_SANDBOX"):
        return "codex"
    installed = [h for h, exe in (("codex", config.CODEX), ("claude", config.CLAUDE), ("antigravity", config.AGY))
                 if shutil.which(exe) or Path(exe).exists()]
    return installed[0] if len(installed) == 1 else "codex"


class NoRoute(Exception):
    """The configured hosts cannot take this launch now."""

    def __init__(self, picked: dict):
        super().__init__(picked["why"])
        self.fields = {"reason": str(self), "routing_unavailable": True,
                       "next": commandline.next_cmd(commandline.loop_cmd("quota", "--worktree",
                                                                         runtime.QUOTA_WORKTREE[0] if runtime.QUOTA_WORKTREE else "."),
                                                    "lead", "check when a configured host can take the work again")}


def launch_model(prof: dict, role: str, host: str) -> str:
    return settings.role_setting(prof, role, host)[0] or (prof.get("models") or {}).get(host) or ""


def routed_host(a: argparse.Namespace, prof: dict, role: str, pinned: str | None = None,
                avoid: str | None = None, stick: str | None = None, work=(), piece: str | None = None) -> dict | None:
    worktree = Path(a.worktree) if getattr(a, "worktree", None) else None
    picked = try_route(prof, role, worktree=worktree, stick=stick, pinned=pinned,
                       model_override=a.model, avoid=avoid, work=work, piece=piece)
    if picked:
        runtime.EMIT_EXTRA["routed"] = {k: picked.get(k) for k in ("host", "model", "effort", "why", "others", "row")
                                        if picked.get(k) is not None}
    return picked


def review_host(prof: dict, builder: str, explicit: str | None = None) -> str:
    """The host a review runs on: the one named (`--host`, or `run --review-host`), else the settings'
    `Review host` (a host, or `other` for the built-in host the builder didn't use), else the builder's own host."""
    if explicit:
        return explicit.lower()
    wanted = prof.get("review_host") or ""
    if wanted == "other":
        return other_host(builder, prof, "review") if builder in config.BUILT_IN_HOSTS else builder
    return wanted if wanted and wanted != "same" else builder


def design_review_host(prof: dict, record: dict | None, fallback: str, explicit: str | None = None) -> str:
    """The host a design review runs on, for every command that names or runs one. With `Review host: other`, the
    built-in host that didn't write the plan, when a loop planner turn recorded its host (`planner` in the record);
    otherwise, and for every other `Review host`, exactly `review_host` against `fallback`. A named host wins."""
    if explicit:
        return explicit.lower()
    planner = ((record or {}).get("planner") or {}).get("host")
    if prof.get("review_host") == "other" and planner:
        return review_host(prof, planner)
    return review_host(prof, fallback)


WAITING_FOR_SLOT = "waiting for a builder slot"
WAITING_FOR_QUIET = "waiting for a quiet window to end, or to begin"


def builder_runs(loops: list[dict]) -> list[dict]:
    """The runs among `loops` that each hold a builder slot: a builder's run, less `run --checks-only`, which starts no
    agent, and less one waiting for a slot, since no agent works then. A `run` carrying on through its steps counts
    once: between steps, while its builder works and while a reviewer judges its work package, because about half of
    reviews fail and the fix should start at once. It gives up the slot while a planner has its work package; when its
    builder is due back and every slot is taken, it waits for one, ahead of any new run."""
    def holding(r: dict) -> bool:
        return r.get("role") == "review" or r.get("role") == "build" and not r.get("checks_only") and \
            r.get("builder_slot") is not False and r.get("step") not in (WAITING_FOR_SLOT, WAITING_FOR_QUIET)
    # a `plan` going through its steps (a planner, then the design review) holds no builder slot, though its design
    # review step is a review; records from before `origin` mark a plan's steps by its task
    def builds(r: dict) -> bool:
        return r.get("role") == "steps" and bool(r.get("module")) and \
            (r.get("origin") or ("plan" if r.get("task") else "run")) == "run"
    parents = {r.get("pid") for r in loops if builds(r)}
    step_of = {r.get("steps_parent"): r for r in loops if r.get("steps_parent") in parents}
    def parent_holding(r: dict) -> bool:
        child = step_of.get(r.get("pid"))
        if child and (child.get("role") == "plan" or child.get("checks_only") or
                      child.get("step") in (WAITING_FOR_SLOT, WAITING_FOR_QUIET)):
            return False
        return r.get("builder_slot") is not False or bool(child and child.get("role") == "build" and holding(child))
    return [r for r in loops if builds(r) and parent_holding(r) or
            r.get("role") == "build" and holding(r) and r.get("steps_parent") not in parents]


# With an Agents table, every filled cell in a kind of agent's row is a choice the user has agreed to, so the script
# picks among them for each work package rather than the lead. It picks the host that would otherwise lose the most
# quota at its next reset, so no plan's quota goes unspent while another's runs out; and, once the user agrees a plan
# for a banked reset (`quota --plan agree`), it favours that host until the reset is worth redeeming. A host that is
# out of quota, not installed or at its own builder cap is passed over.

PLAN_WEIGHT = 50.0  # how strongly an agreed reset plan that is short of its target pulls work to its host


def builders_on(worktree: Path | None) -> dict:
    """How many builder runs each host has now in this repository."""
    if worktree is None:
        return {}
    try:
        loops, _ = registry.live_loops(repository.repository_of(repository.git_common_dir(worktree)), clean=False)
    except Exception:
        return {}
    out: dict = {}
    for r in builder_runs(loops):
        if r.get("host"):
            out[r["host"]] = out.get(r["host"], 0) + 1
    return out


HOST_RETRY_S = 10 * 60
SUPERVISED_RETRY_S = 30 * 60  # a host whose CLI failed to launch is tried again by the supervisor after this


def launch_failure(error: str, code: int | None) -> str | None:
    """Identify failures that another model or host can get around."""
    if code in (None, 0, 124, 130):
        return None
    if code == 127 or re.search(
            r"not logged in|please (?:log|sign) in|please (?:run|use) /login|log out and sign in again|"
            r"authentication failed|\bunauthorized\b", error, re.I):
        return "host"
    if re.search(r"unrecognized model|unknown model|invalid model|model (?:is )?not (?:found|available|supported)",
                 error, re.I):
        return "model"
    if re.search(r"\b(?:quota (?:has been )?exceeded|quota exhausted|out of quota|rate[- ]limit(?:ed|s? (?:exceeded|reached))|"
                 r"usage limit(?:ed| exceeded| reached)|hit your (?:usage )?limit|resource[_ ]exhausted|"
                 r"too many requests)\b|\b(?:HTTP|status(?: code)?)[:= ]+429\b", error, re.I):
        return "quota"
    if re.search(r"\b(?:service unavailable|connection refused|temporarily unavailable|overloaded_error)\b|"
                 r"\b(?:HTTP|status(?: code)?)[:= ]+(?:50[23]|529)\b", error, re.I):
        return "transient"
    return None


def recent_launch_failures(worktree: Path | None, supervised: bool = False) -> dict:
    """Keep recent failures for routing. Supervised starts wait longer after a confirmed CLI failure, since an
    elapsed cooldown says little about whether the CLI has recovered; but they do try again, because a sign-in a
    network outage interrupted mends itself, and when that host takes every kind of agent no other turn would ever
    succeed on it to show so."""
    failures, blips = {}, {}
    if worktree is None:
        return failures
    cutoff = cost.since_stamp(HOST_RETRY_S / 3600)
    probe = cost.since_stamp(SUPERVISED_RETRY_S / 3600)
    try:
        for row in cost.ledger_rows(worktree):
            host, model = row.get("host"), row.get("model")
            at = row.get("at") or ""
            if not host or not at:
                continue
            run = (host, model, row.get("role"), row.get("module"), row.get("work_package"))
            failure = launch_failure(row.get("stderr") or "", row.get("exit"))
            if failure == "transient":
                previous = blips.get(run)
                blips[run] = at
                if not previous or (datetime.fromisoformat(at) - datetime.fromisoformat(previous)).total_seconds() > HOST_RETRY_S:
                    continue
            else:
                blips.pop(run, None)
            if row.get("exit") == 0:
                failures.pop((host, None), None)
                failures.pop((host, model), None)
                continue
            if failure and (at >= cutoff or (supervised and failure != "quota" and at >= probe)):
                failures[host, model if failure in ("model", "quota") else None] = at
    except (Exception, SystemExit):
        pass
    return failures


def label_of(worktree: Path, prof: dict, module: str | None, work_package: str | None) -> str | None:
    """The label the lead gave this work with `plan --label`: a work package keeps its planner's, and a design (work
    package `design`) has the one of the module's last planner."""
    if not module or not work_package:
        return None
    try:
        stem = layout.stem_at_tip(worktree, prof, module)
        record = json.loads(repository.show(worktree, repository.base_ref(prof), layout.record_rel(prof, stem)) or "{}")
    except (ValueError, OSError, SystemExit):
        return None
    if work_package == "design":
        return ((record.get("tasks") or [{}])[-1]).get("label")
    return ((record.get("work_packages") or {}).get(work_package) or {}).get("label")


def work_names(worktree: Path, prof: dict, module: str | None, work_package: str | None = None,
               label: str | None = None) -> set[str]:
    """The names a row of the routing plan can give this work: its module, its work package and its label."""
    if not any(row["names"] for row in prof.get("routing_plan") or []):
        return set()
    names = (module, module and work_package and f"{module} {work_package}",
             label or label_of(worktree, prof, module, work_package))
    return {n.casefold() for n in names if n}


def routing_row(prof: dict, role: str, work=()) -> tuple[dict | None, set[str]]:
    """The row of the routing plan that decides where this work goes now, or None, and the hosts it is kept off."""
    now = time.time()
    rows = [r for r in prof.get("routing_plan") or [] if role in r["roles"] and
            (not r["names"] or set(r["names"]) & set(work)) and
            (r["from"] or 0) <= now < (r["until"] or float("inf"))]
    return (next((r for r in reversed(rows) if "order" in r), None),
            {h for r in rows for h in r.get("not", ())})


def routing_steps(prof: dict, role: str, work=()) -> tuple[dict | None, dict[str, int]]:
    """The deciding row, and each host this work may go to with its place in the row's order, best first. With no row
    to decide, every filled cell of the Agents table is in first place."""
    row, off = routing_row(prof, role, work)
    places: dict[str, int] = {}
    for n, hosts in enumerate([s["hosts"][role] for s in row["order"]] if row else
                              [(prof.get("agents_table") or {}).get("allowed", {}).get(settings.route_role(prof, role), [])]):
        for host in hosts:
            if host not in off:
                places.setdefault(host, n)
    return row, places


TURNS_FILE = "routing-turns.json"  # under <git common dir>/orchestrate: who got the last pieces of work shared evenly


def take_turn(worktree: Path | None, role: str, piece: str, hosts: list[str], launch: bool) -> str:
    """The one of `hosts` that had its last piece of this kind of work longest ago. A piece already given to one of them
    keeps it. `launch` records the choice, under a lock because the supervisor starts several builders at once."""
    if worktree is None:
        return hosts[0]
    path = repository.loop_dir(worktree) / TURNS_FILE
    with locks.file_lock(path.with_suffix(".lock")):
        turns = helpers.read_json_file(path) or {}
        had = turns.get(role) or []
        last = {host: n for n, (_, host) in enumerate(had)}
        pick = next((h for p, h in had if p == piece and h in hosts), None) or \
            min(hosts, key=lambda h: last.get(h, -1))
        if launch and [piece, pick] not in had:
            helpers.write_atomic(path, {**turns, role: [t for t in had if t[0] != piece][-49:] + [[piece, pick]]})
    return pick


def route(prof: dict, role: str, exclude=(), worktree: Path | None = None,
          stick: str | None = None, refresh: bool = False, pinned: str | None = None,
          model_override: str | None = None, avoid: str | None = None, supervised: bool = False,
          work=(), piece: str | None = None) -> dict | None:
    """Choose among the Agents table cells the routing plan allows for `work` (its `work_names`). Prefer a usable pin,
    then the current host, then the plan's order, then a primary cell. When all cells are unavailable, return the
    reasons without selecting a host. A launch gives its `piece` of work, so an even split counts it."""
    table = prof.get("agents_table") or {}
    r = settings.route_role(prof, role)
    if r is None:
        return None
    row, places = routing_steps(prof, role, work)
    allowed = [h for h in places if h not in exclude]
    # An intentional override can name a host outside the row. Failover still uses the agreed cells.
    if pinned and pinned not in allowed and pinned not in exclude:
        allowed.insert(0, pinned)
    supervised = supervised or os.environ.get(config.SUPERVISED_ENV) == "1"
    failures = recent_launch_failures(worktree, supervised)
    caps = prof.get("builders_by_host") or {}
    running = builders_on(worktree) if role == "build" and caps else {}
    plans = host_quota.plans()
    views, others = [], []
    for order, host in enumerate(allowed):
        model = (model_override if not pinned or host == pinned else None) or launch_model(prof, role, host)
        _, effort = settings.role_setting(prof, role, host)
        effort = effort or ("high" if role == "plan" else prof.get("effort"))
        backup = (((table.get("roles") or {}).get(r) or {}).get("hosts") or {}).get(host, {}).get("backup", False)
        if not quotas.host_installed(host):
            others.append({"host": host, "open": False, "why": "not installed"})
            continue
        if failed := (failures.get((host, None)) or failures.get((host, model))):
            others.append({"host": host, "model": model, "open": False,
                           "why": f"CLI failed at {failed}. Automatic routing waits for recovery." if supervised else
                                  f"CLI failed at {failed}. Retry after {HOST_RETRY_S // 60} minutes."})
            continue
        if host != pinned and role == "build" and host in caps and running.get(host, 0) >= caps[host]:
            others.append({"host": host, "open": False, "why": f"at its cap of {caps[host]} builders", "busy": True})
            continue
        try:
            reading = quotas.host_reading(host, refresh)
            view = host_quota.summary(reading) if reading else None
            assessment = host_quota.loss_score(view, model) if view and (view.get("windows") or view.get("blocked")) else None
        except Exception as e:
            view, reading, assessment = None, {"error": str(e)[:200]}, None
        if assessment is not None:
            lost, why, open_ = assessment
            known = why != "no quota reading"
        else:
            lost, why, open_, known = 0.0, "no quota reading" + (f" ({reading.get('error')})" if reading and
                                                                  reading.get("error") else ""), True, False
        pull = 0.0
        for p in (view or {}).get("plans") or []:
            if p.get("id") in plans and p.get("status") in ("behind", "will_be_lost", "on_track", "redeem_now"):
                gap = max(0.0, host_quota.REDEEM_AT_USED_PCT - (p.get("worth_pct") or 0))
                pull = max(pull, PLAN_WEIGHT + gap)
                why += f"; agreed plan for the banked reset expiring {host_quota.when_text(p.get('expires_at'))}"
        views.append({"host": host, "model": model, "effort": effort, "open": open_, "known": known,
                      "score": lost + pull, "why": why, "order": order, "backup": backup and not row,
                      "place": places.get(host, 0)})
    open_views = [v for v in views if v["open"]]
    others += [{k: v[k] for k in ("host", "model", "open", "why")} for v in views if not v["open"]]
    decided = {"row": row["row"]} if row else {}
    if not open_views:
        rule = f"the routing plan's row `{row['row']}`" if row else \
            "the routing plan" if prof.get("routing_plan") else "the Agents table"
        return {"host": None, "why": f"every host {rule} allows is out or unavailable",
                "others": others, "all_out": True, **decided}
    open_views.sort(key=lambda v: (v["host"] != pinned, v["host"] != stick, v["place"], v["backup"],
                                   v["host"] == avoid, not v["known"], -v["score"], v["order"]))
    pick = open_views[0]
    if row and pick["host"] not in (pinned, stick):
        # The plan's order says whose quota to spend first. A host at its builder cap still has quota, so work waits.
        if full := next((o for o in others if o.get("busy") and places[o["host"]] < pick["place"]), None):
            return {"host": None, "why": f"{full['host']} is {full['why']}, and the routing plan's row `{row['row']}` "
                                         "sends this work there until its quota runs out",
                    "others": others, "all_out": True, **decided}
        share = [v["host"] for v in open_views if v["place"] == pick["place"] and v["host"] != avoid]
        if row["order"][pick["place"]]["evenly"] and share:
            turn = take_turn(worktree, role, piece or "", share, bool(piece))
            open_views.sort(key=lambda v: v["host"] != turn)
            pick = open_views[0]
    why = (f"routing plan row `{row['row']}`; " if row and pick["host"] in places else "") + pick["why"]
    if pinned and pick["host"] != pinned:
        why = f"{pinned} is unavailable; {why}"
    if pick["backup"] and pick["host"] != pinned:
        why = f"using a backup cell; {why}"
    if stick == pick["host"] and stick != pinned:
        why = f"stays on {stick} to resume its session; {why}"
    others += [{k: v[k] for k in ("host", "model", "open", "why", "backup")} for v in open_views[1:]]
    return {"host": pick["host"], "model": pick["model"], "effort": pick["effort"], "why": why, "others": others, **decided}


def try_route(prof: dict, role: str, **kwargs) -> dict | None:
    """A broken routing read leaves the caller's ordinary host selection available."""
    try:
        return route(prof, role, **kwargs)
    except (Exception, SystemExit):
        return None


def failover_host(prof: dict, role: str, host: str, worktree: Path, work=()) -> str | None:
    """The host a failed launch moves to, chosen from the settings as they are now: a turn can run for hours, and the
    user may have taken a host out of the Agents table meanwhile."""
    try:
        prof = settings.profile(worktree)
    except (Exception, SystemExit):
        pass
    return (try_route(prof, role, exclude={host}, worktree=worktree, work=work) or {}).get("host")


def routing_now(prof: dict, worktree: Path) -> dict:
    """Where new work of each kind goes now and why, for all work and for the work each limited row names, and what the
    routing plan's rows change next."""
    plan, now = prof.get("routing_plan") or [], time.time()
    out = []
    for names in [[], *{tuple(r["names"]): r["names"] for r in plan if r["names"]}.values()]:
        for role in ("plan", "build", "review", "design"):
            if names and not any(r["names"] == names and role in r["roles"] for r in plan):
                continue
            if picked := try_route(prof, role, worktree=worktree, supervised=True, work=set(names)):
                out.append({"work": settings.ROLE_NAMES[role] + (f" for {', '.join(names)}" if names else ""),
                            **{k: v for k, v in picked.items() if k != "all_out"}})
    changes = sorted((r[key], f"`{r['row']}` {verb} {host_quota.when_text(r[key])}") for r in plan
                     for key, verb in (("from", "starts"), ("until", "ends")) if r[key] and r[key] > now)
    return {"plan": [r["row"] for r in plan], "now": out, **({"next_changes": [t for _, t in changes]} if changes else {})}


def hosts_in_use(prof: dict) -> set[str]:
    """Every host work can go to now, for the quota the lead is told about."""
    names = {n for r in prof.get("routing_plan") or [] for n in r["names"]}
    return {h for role in ("plan", "build", "review", "design") for work in [set(), *({n} for n in names)]
            for h in routing_steps(prof, role, work)[1]}


def other_host(host: str, prof: dict | None = None, role: str = "build") -> str:
    """A host other than `host` for the same kind of agent: the one routing would choose with `host` left out (see
    `route`), among the hosts the settings' Agents table gives this kind of agent; with no table, Codex for Claude
    and Claude for anything else, as before Antigravity."""
    prof = prof or runtime.LAST_PROFILE.get("prof")
    if prof:
        try:
            picked = route(prof, role, exclude={host})
        except Exception:  # routing reads quota, which must never cost a result line its `next`
            picked = None
        if (picked or {}).get("host"):
            return picked["host"]
    return "claude" if host == "codex" else "codex"
