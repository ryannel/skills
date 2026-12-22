"""The `models` and `quota` commands."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path

from relay import quota as host_quota

from orchestrate import config
from orchestrate import settings
from orchestrate import cost
from orchestrate.hosts import quotas
from orchestrate.hosts import routing
from orchestrate.results import emit


def table_findings(prof: dict, cat: dict, cli: dict | None = None,
                   only_host: str | None = None) -> list[str]:
    """What in the project's Agents table points at a model the catalogue doesn't know, one retired or retiring, or an
    effort the model doesn't take."""
    known = {(m["host"], m["id"]): m for m in cat["models"]}
    today = datetime.now().strftime("%Y-%m-%d")
    soon = (datetime.now() + timedelta(days=14)).strftime("%Y-%m-%d")
    out = []
    for role, entry in ((prof.get("agents_table") or {}).get("roles") or {}).items():
        for host, cell in entry.get("hosts", {}).items():
            m = known.get((host, cell.get("model")))
            where = f"{quotas.TABLE_ROLE_NAMES.get(role, role)} on {host}: {cell.get('model')}"
            if host not in config.BUILT_IN_HOSTS or only_host and host != only_host:
                continue
            if ids := (cli or {}).get(host):
                model = cell["model"]
                # Claude accepts a context-size suffix on eligible, advertised model IDs.
                plain = re.sub(r"\[1m\]$", "", model) if host == "claude" else model
                effort = settings.role_setting(prof, role,
                                               host)[1] or ("high" if role == "plan" else prof.get("effort"))
                agy_variant = host == "antigravity" and f"{model}-{effort}" in ids
                if model not in ids and plain not in ids and not agy_variant:
                    out.append(f"{where} isn't advertised by the installed CLI; check the ID and account access")
            if not m:
                out.append(f"{where} isn't in the catalogue; check the ID (the models skill can add it)")
                continue
            if m.get("retires") and m["retires"] <= today:
                out.append(f"{where} was retired on {m['retires']}")
            elif m.get("retires") and m["retires"] <= soon:
                out.append(f"{where} retires on {m['retires']}")
            if cell.get("effort") and m.get("efforts") and cell["effort"] not in m["efforts"]:
                out.append(f"{where} doesn't take effort {cell['effort']} ({', '.join(m['efforts'])})")
    return out


def cmd_models(a: argparse.Namespace) -> None:
    cat = quotas.catalogue()
    models = [m for m in cat["models"] if not a.host or m.get("host") == a.host]
    findings = None
    if a.worktree:
        prof = settings.profile(Path(a.worktree).resolve(), missing_ok=True)
        configured = {host for role in (prof["agents_table"].get("roles") or {}).values() for host in role["hosts"]}
        cli, unavailable = {}, []
        for host in config.BUILT_IN_HOSTS:
            if host not in configured or a.host and a.host != host:
                continue
            try:
                cli[host] = quotas.cli_model_ids(host)
            except (OSError, ValueError, TypeError, KeyError, RuntimeError, subprocess.SubprocessError) as e:
                unavailable.append(f"{host}: CLI model list unavailable ({e})")
            else:
                if not cli[host]:
                    unavailable.append(f"{host}: the CLI model list is empty or the CLI is unavailable")
        findings = unavailable + table_findings(prof, cat, cli, only_host=a.host)
    if a.json:
        print(json.dumps({"checked": cat["checked"], "models": [{**m,
                                                                 "price_now": quotas.price_now(m)} for m in models],
                          **({"table": findings} if findings is not None else {})}, indent=2))
        return
    lines = [f"Model catalogue, checked {cat['checked']}; list prices per million tokens (input / cached / output), "
             "for comparing hosts, not what a plan charges"]
    for host in dict.fromkeys(m["host"] for m in models):
        lines.append(f"\n{host}")
        for m in (x for x in models if x["host"] == host):
            p = quotas.price_now(m)
            money = "/".join("-" if p.get(k) is None else f"${p[k]:g}" for k in ("input", "cached", "output"))
            change = next((f"; from {c['from']} ${c.get('input'):g}/${c.get('output'):g}"
                           for c in m.get("price_changes") or [] if c.get("from", "") > datetime.now().strftime("%Y-%m-%d")), "")
            lines.append(f"  {m['id']} ({m.get('name')}): {m.get('for')}. Efforts {', '.join(m.get('efforts') or []) or 'not listed'}"
                         f"{', default ' + m['default_effort'] if m.get('default_effort') else ''}. {money}{change}"
                         f"{'. Retires ' + m['retires'] if m.get('retires') else ''}"
                         f"{' (your copy)' if m.get('from') == 'yours' else ''}")
    if findings is not None:
        lines.append("\nThe Agents table: " + ("every cell names a current model" if not findings else ""))
        lines += [f"  {f}" for f in findings]
    print("\n".join(lines))


def cmd_routing(a: argparse.Namespace) -> None:
    worktree = Path(a.worktree).resolve()
    prof = settings.profile(worktree, strict=True)
    if not prof["agents_table"]:
        emit.emit("REFUSED", problems=["routing chooses among the cells of the settings' Agents table, and this project "
                                       "has none"])
    emit.emit("ROUTING", **routing.routing_now(prof, worktree))


def cmd_quota(a: argparse.Namespace) -> None:
    if a.plan:
        action, rid = a.plan
        if action not in ("agree", "withdraw"):
            raise SystemExit("error: --plan takes agree or withdraw, then the banked reset's id from `quota --json`")
        known = {p["id"]: v["host"] for v in quotas.hosts_quota() for p in v.get("plans") or []}
        if action == "agree":
            if rid not in known:
                raise SystemExit(f"error: no available banked reset has the id {rid!r}; `quota --json` lists them")
            if not a.said:
                raise SystemExit("error: --plan agree needs --said with the user's own words agreeing the plan")
            host_quota.agree(rid, known[rid], a.said)
        elif not host_quota.withdraw(rid):
            raise SystemExit(f"error: no agreed plan for {rid!r}")
        print(json.dumps({"result": "QUOTA_PLAN", "id": rid, "agreed": action == "agree"}))
        return
    if a.bank:
        if not a.expires:
            raise SystemExit("error: --bank needs --expires, the date the banked reset expires, such as 2027-03-08")
        when = host_quota.parse_when(a.expires, time.time())
        if not when:
            raise SystemExit(f"error: can't read {a.expires!r} as a date")
        entry = host_quota.bank(a.bank.lower(), when, a.title or "")
        print(json.dumps({"result": "QUOTA_BANKED", **entry}))
        return
    if a.redeemed:
        if not host_quota.mark_used(a.redeemed):
            raise SystemExit(f"error: no banked reset the user told about has the id {a.redeemed!r}")
        host_quota.withdraw(a.redeemed)
        print(json.dumps({"result": "QUOTA_REDEEMED", "id": a.redeemed}))
        return
    worktree = Path(a.worktree).resolve() if a.worktree else None
    report = None
    if not a.host or a.host == "codex":
        try:
            report = quotas.quota_report(worktree, budget_s=a.budget)
        except Exception:
            report = None
    views = quotas.hosts_quota(refresh=a.refresh, hosts=[a.host] if a.host else None,
                               codex_rate=quotas.codex_pace(report))
    usage = quotas.quota_model_usage(worktree, cost.since_stamp(7 * 24), a.host) if worktree else None
    if a.json:
        print(json.dumps({**(report or {}), "outlook": quotas.quota_summary(report), "hosts": views,
                          "warnings": quotas.quota_warnings(views), "reset_plans": quotas.reset_plans_due(views),
                          **({"model_usage_7d": usage} if usage is not None else {})}, indent=2, default=str))
        return
    hosts_text = quotas.host_quota_text(views)
    text = quotas.quota_text(report) if report else ""
    if hosts_text:
        text += ("\n\n" if text else "") + "Every host:\n" + hosts_text
    if usage:
        text += ("\n\n" if text else "") + "Project turns in the last 7 days: " + ", ".join(
            f"{row['host']} {row['model']} ({row['turns']})" for row in usage)
    print(text or "no quota reading for any host")
