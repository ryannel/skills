"""Quota: reading each host's, forecasting the plan's, and the models catalogue."""
from __future__ import annotations

import os
import shutil
import time
from datetime import datetime
from pathlib import Path

import codex_quota
from relay import codex as relay_codex
from relay import models as relay_models
from relay import quota as host_quota

from orchestrate import config
from orchestrate import helpers
from orchestrate import runtime
from orchestrate import token_usage
from orchestrate import cost
from orchestrate.hosts import telemetry
from orchestrate.hosts import headless_turns


QUOTA_BUDGET_S = 2.0          # reading budget on a result line; `quota` takes longer and warms the cache


RECENT_H = 12.0  # other use is projected at its rate over this many hours, so last night's threads don't count twice


def plan_forecast(acc: dict, history: list[dict], open_ms: list[dict], recent: dict) -> dict:
    """The verdict: the expected cost of the open work packages, from what finished ones cost, plus other use (local
    threads not the script's, and usage from elsewhere) at its rate over the last RECENT_H hours, against what's left
    before the reset. `recent` holds {"runs": [lo, mid, hi], "other": [lo, mid, hi], "hours": h} for that span."""
    left = max(0.0, 100.0 - acc["used_percent"])
    hours_left = acc["hours_left"]
    finished = [h for h in history if h["status"] == "done" and h.get("pct")]
    out = {"left_pct": left, "open_work_packages": len(open_ms)}
    other_need = [round(x / recent["hours"] * hours_left, 1) for x in recent["other"]]
    out["other_use_before_reset"] = other_need
    if not open_ms:
        out["plan_pct"] = [0.0, 0.0, 0.0]
        need = other_need
    elif not finished:
        out["plan_pct"] = None
        out["verdict"] = (f"Too little data to cost the {helpers.plural(len(open_ms), 'open work package')}: no "
                          f"finished "
                          f"work package has local rollouts to learn from. {left:.0f}% is left until the reset in "
                          f"{hours_left:.0f} h.")
        out["warn"] = False
        return out
    else:
        mean = sum(h["pct"][1] for h in finished) / len(finished)
        lo, hi = min(h["pct"][0] for h in finished), max(h["pct"][2] for h in finished)
        if len(finished) == 1:
            lo, hi = lo / 2, hi * 2  # one work package of history says little about the next
        reviews = sum(h["reviews"] for h in finished) / len(finished)
        spent = [h.get("pct") or [0, 0, 0] for h in open_ms]
        plan = [max(0.0, x * len(open_ms) - sum(s[i] for s in spent)) for i, x in enumerate((lo, mean, hi))]
        out.update(per_work_package=[round(lo, 2), round(mean, 2), round(hi, 2)], reviews_per_work_package=round(reviews, 1),
                   learned_from=len(finished), plan_pct=[round(x, 1) for x in plan])
        need = [plan[i] + other_need[i] for i in range(3)]
    out["need_pct"] = [round(x, 1) for x in need]
    what, need_ = (f"the {helpers.plural(len(open_ms), 'open work package')} and other use", "need") if open_ms else \
        ("other use", "needs")
    if need[2] <= left:
        verdict = f"Quota lasts: {what} {need_} about {helpers.pct(need[1])} (at most {helpers.pct(need[2])}) before the reset in " \
                  f"{hours_left:.0f} h, and {left:.0f}% is left."
        warn = False
    elif need[0] > left:
        verdict = f"Quota runs short: {what} {need_} at least {helpers.pct(need[0])} before the reset in {hours_left:.0f} h, " \
                  f"and only {left:.0f}% is left."
        warn = True
    else:
        verdict = f"Quota may run short: {what} {need_} {helpers.pct(need[0])}-{helpers.pct(need[2])} before the reset in " \
                  f"{hours_left:.0f} h, and {left:.0f}% is left."
        warn = True
    # Pace: one builder working through the open work packages at the finished ones' cost per builder-hour.
    paced = [h for h in finished if h.get("builder_hours")]
    if open_ms and paced:
        per_hour = sum(h["pct"][1] for h in paced) / sum(h["builder_hours"] for h in paced)
        out["plan_hours_one_builder"] = round(len(open_ms) * sum(h["builder_hours"] for h in paced) / len(paced), 1)
        rate = per_hour + recent["other"][1] / recent["hours"]
        if warn and rate > 0 and left / rate < hours_left:
            out["runs_out"] = codex_quota.iso(time.time() + left / rate * 3600)
            verdict += f" One builder at the usual pace would use it up by {out['runs_out']}."
    out["verdict"], out["warn"] = verdict, warn
    return out


def quota_report(worktree: Path | None, budget_s: float = QUOTA_BUDGET_S, reading: dict | None = None) -> dict | None:
    """The full quota picture: the account (codex_quota), the script's own and other use this window, what work packages
    cost, and the plan forecast."""
    reading = reading or codex_quota.read(budget_s=budget_s, home=config.CODEX_HOME,
                                          write_cache=not runtime.SERVING_READ_ONLY.is_set())
    acc = codex_quota.account(reading)
    if not acc:
        return None
    fit = acc.pop("_fit")
    lo, now_s = acc["window_start"], reading["now"]
    own = telemetry.loop_threads(worktree, reading) if worktree else {}
    by_thread = codex_quota.tokens_by(reading, lambda r: r["thread"], lo, now_s)
    mine = [t for t in by_thread if t in own]
    others = [t for t in by_thread if t not in own]
    own_pct = codex_quota.cost(codex_quota.add(*(by_thread[t] for t in mine)), fit) if mine else [0.0, 0.0, 0.0]
    local_pct = codex_quota.cost(codex_quota.add(*(by_thread[t] for t in others)), fit) if others else [0.0] * 3
    names = reading["threads"]
    top_other = sorted(others, key=lambda t: -codex_quota.weighted(*by_thread[t]))[:5]
    acc["use_this_window"] = {
        "covers": {"runs_pct": "Codex threads any orchestrate run on this machine ran (this repository's, found by "
                               "its ledger, and other repositories', found by the script's thread titles and prompts)",
                   "other_local_pct": "every other Codex thread on this machine (your own chats, other tools)",
                   "elsewhere_pct": "usage on this account that no local rollout explains (other machines, the "
                                    "web, cloud tasks)"},
        "runs_pct": own_pct, "other_local_pct": local_pct, "elsewhere_pct": acc["outside"]["pct"],
        "runs_apart": bool(worktree),
        "other_local_threads": [{"thread": t, "name": names.get(t, {}).get("name") or names.get(t, {}).get("cwd"),
                                 "pct": codex_quota.cost(by_thread[t], fit)} for t in top_other]}
    since = max(lo, now_s - RECENT_H * 3600)
    recent_h = max(1.0, (now_s - since) / 3600)
    recent_tokens = codex_quota.tokens_by(reading, lambda r: r["thread"] in own, since, now_s)
    elsewhere = sum(j["outside"] for j in fit.get("outside") or [] if j["t1"] >= since)
    recent = {"hours": recent_h,
              "runs": codex_quota.cost(recent_tokens.get(True, [0, 0, 0]), fit) or [0.0] * 3,
              "other": [x + elsewhere for x in codex_quota.cost(recent_tokens.get(False, [0, 0, 0]), fit) or [0.0] * 3]}
    acc["recent"] = {"hours": round(recent_h, 1), "runs_pct": recent["runs"], "other_pct": recent["other"],
                     "burn": codex_quota.burn(reading, fit, since, now_s, elsewhere)}
    acc["rate"] = quota_rate(acc["used_percent"], acc["hours_left"], recent)
    samples = [(at, used) for at, used, reset in codex_quota.samples(reading["recs"])
               if since <= at <= now_s and codex_quota.same_window(reset, acc["resets_ts"])]
    if samples:
        first_at, first_used = samples[0]
        last_at, last_used = samples[-1]
        span = (last_at - first_at) / 3600
        if span >= 0.5 and last_used > first_used:
            acc["rate"]["observed"] = {"hours": span, "used_pct": last_used - first_used,
                                       "pct_per_hour": (last_used - first_used) / span}
    history, open_ms, notes = [], [], {}
    if worktree:
        try:
            history, open_ms, notes = cost.work_package_costs(worktree, reading, fit, own)
        except (SystemExit, Exception) as e:  # no settings file, no plans: the account picture still stands
            notes = {"plan_unavailable": f"{type(e).__name__}: {e}"}
        acc["work_packages"] = history
    else:
        notes = {"plan_unavailable": "no --worktree, so no plan to cost"}
    acc["forecast"] = {**plan_forecast(acc, history, open_ms, recent), **notes}
    if notes.get("plan_unavailable"):  # the work package forecast would count other use only, so the rate stands alone
        short = acc["rate"]["left_at_reset_pct"][0] <= 0
        acc["forecast"].update(open_work_packages=None, warn=short,
                               verdict=f"No work package forecast: {notes['plan_unavailable']}. The rate above is the "
                                       "forecast" + (", and at its fastest it runs out before the reset." if short
                                                     else "."))
    return acc


def quota_rate(used: float, hours_left: float, recent: dict) -> dict:
    """What is left, how fast it is going, and what that leaves at the reset: all use on the account (orchestrate
    runs, other Codex threads, usage from elsewhere) over the last RECENT_H hours, carried on to the reset."""
    left = max(0.0, 100.0 - used)
    spent = [recent["runs"][i] + recent["other"][i] for i in range(3)]
    per_h = [x / recent["hours"] for x in spent]
    return {"left_pct": round(left, 1), "hours_left": round(hours_left, 1), "over_hours": round(recent["hours"], 1),
            "used_pct": [round(x, 2) for x in spent], "pct_per_hour": [round(x, 2) for x in per_h],
            "left_at_reset_pct": [round(max(0.0, left - x * hours_left), 1) for x in reversed(per_h)]}


def rate_line(acc: dict) -> str:
    """The quota in one sentence, as a rate: e.g. 21% left and 28 h to the reset; 0.16%/h over the last 12 h;
    about 16% left at the reset at that rate."""
    r = acc.get("rate")
    if not r:
        return f"{max(0.0, 100.0 - acc['used_percent']):.0f}% left and {acc['hours_left']:.0f} h to the reset."
    prefix = f"{r['left_pct']:.0f}% left and {r['hours_left']:.0f} h to the reset."
    if observed := r.get("observed"):
        return (f"{prefix} Account readings rose by {observed['used_pct']:g}% over {observed['hours']:.1f} h "
                f"({observed['pct_per_hour']:.2f}%/h).")
    return (f"{prefix} Estimated account use was {r['pct_per_hour'][1]:.2f}%/h over the last "
            f"{r['over_hours']:.0f} h ({r['used_pct'][1]:.1f}% in all).")


def burn_line(acc: dict) -> str:
    """Recent burn in a phrase: measured from the usage figure when it moved enough, else fitted for the busiest
    model and effort."""
    hours = acc["recent"]["hours"]
    burn = acc["recent"]["burn"]
    if burn.get("per_active_hour"):
        lo, _, hi = burn["per_active_hour"]
        return f"{lo}-{hi}%/active h over the last {hours:.0f} h"
    groups = [(g["hours"], name, g["pct_per_hour"]) for name, g in burn.get("per_builder_hour", {}).items()
              if g.get("pct_per_hour")]
    if not groups:
        return f"too little use to measure over the last {hours:.0f} h"
    _, name, rate = max(groups)
    return f"about {rate[0]}-{rate[2]}%/builder-h on {name} over the last {hours:.0f} h (fitted; the figure moved " \
           "too little to measure directly)"


def quota_summary(acc: dict | None) -> dict | None:
    """The result line's few fields: the rate line, used, reset, recent burn, a one-sentence verdict, and whether to warn."""
    if not acc:
        return None
    f = acc["forecast"]
    out = {"rate": rate_line(acc), "used_percent": acc["used_percent"], "resets_at": acc["resets_at"],
           "burn": burn_line(acc),
           "verdict": f.get("verdict"), "warn": bool(f.get("warn"))}
    if r := acc.get("rate"):
        left = r["left_pct"]
        pace = (r.get("observed") or {}).get("pct_per_hour", r["pct_per_hour"][1])
        hours = r["hours_left"]
        if acc["used_percent"] >= 100:
            out.update(verdict=f"Codex weekly quota is exhausted. It resets at {acc['resets_at']}.", warn=True)
        elif pace > 0 and left / pace < hours:
            reset = acc.get("resets_ts") or datetime.fromisoformat(acc["resets_at"]).timestamp()
            out["runs_out"] = host_quota.iso(reset - (hours - left / pace) * 3600)
            out.update(verdict=f"At this pace, Codex weekly quota runs out by {out['runs_out']}, before its "
                               f"reset at {acc['resets_at']}. Route upcoming work to another available host.",
                       warn=True)
        elif pace > 0:
            out.update(verdict=f"At this pace, Codex weekly quota lasts until its reset at {acc['resets_at']}.",
                       warn=False)
        else:
            out.update(verdict="The recent Codex readings show no measurable depletion.", warn=False)
    if not acc.get("complete") and not (acc.get("rate") or {}).get("observed") and acc["used_percent"] < 100:
        out["verdict"] = (f"No forecast yet: up to {acc['behind_mb']} MB of Codex rollouts are still unread "
                          "(each result line reads more; `quota` reads them all).")
        out["warn"] = False
        out["burn"] = "not measured yet"
        out.pop("runs_out", None)
    out["detail"] = "agent_loop.py quota --worktree <path>"
    return out


def quota_text(acc: dict | None) -> str:
    """`quota`'s readout for a person: the verdict first, then the few figures behind it, each saying whose use
    it counts. `--json` has everything."""
    if not acc:
        return "No Codex quota reading: no local Codex rollouts carry the weekly limit yet."
    s = quota_summary(acc)
    f, use = acc.get("forecast") or {}, acc.get("use_this_window") or {}
    mid = lambda r: r[1] if isinstance(r, list) and len(r) == 3 else r or 0
    lines = [s["rate"], s["verdict"] or "No verdict.",
             f"Codex weekly limit: {acc['used_percent']:.0f}% used, resets {acc['resets_at']} "
             f"(in {acc['hours_left']:.0f} h). Burn: {s['burn']}."]
    if use and not use.get("runs_apart", True):
        lines.append(f"Used this window: about {helpers.pct(mid(use.get('other_local_pct')))} by Codex threads on this "
                     f"machine "
                     f"(the script's not told apart without --worktree), {helpers.pct(use.get('elsewhere_pct') or 0)} "
                     f"from "
                     "elsewhere (other machines, web, cloud).")
    elif use:
        lines.append(f"Used this window: about {helpers.pct(mid(use.get('runs_pct')))} by orchestrate runs on this "
                     f"machine "
                     f"(any repository), {helpers.pct(mid(use.get('other_local_pct')))} by your other Codex threads "
                     f"here, "
                     f"{helpers.pct(use.get('elsewhere_pct') or 0)} from elsewhere (other machines, web, cloud).")
    if f.get("per_work_package"):
        lo, m, hi = f["per_work_package"]
        lines.append(f"A work package here has cost {helpers.pct(lo)}-{helpers.pct(hi)} (about {helpers.pct(m)}), "
                     f"learned from "
                     f"{helpers.plural(f.get('learned_from', 0), 'finished work package')}; "
                     f"{helpers.plural(f.get('open_work_packages', 0), 'work package')} still open.")
    for row in (acc.get("work_packages") or [])[-8:]:
        if row.get("pct"):
            lines.append(f"  {row['module']} {row['work_package']} ({row['status']}): {helpers.pct(row['pct'][0])}-"
                         f"{helpers.pct(row['pct'][2])}, {helpers.plural(row.get('turns', 0), 'turn')}, "
                         f"{row.get('builder_hours', 0)} builder-h" + ("" if row["status"] == "done" else
                                                                       " so far; a running turn counts when it ends"))
    lines.append("Everything, as JSON: add --json.")
    return "\n".join(lines)


def quota_now() -> dict | None:
    try:
        return quota_summary(quota_report(runtime.QUOTA_WORKTREE[0] if runtime.QUOTA_WORKTREE else None))
    except Exception as e:  # optional telemetry must never cost the result line
        return {"unavailable": f"{type(e).__name__}: {e}"}


def host_installed(host: str) -> bool:
    exe = {"codex": config.CODEX, "claude": config.CLAUDE, "antigravity": config.AGY}.get(host)
    return exe is None or bool(shutil.which(exe)) or Path(exe).exists()


def read_codex_quota() -> dict:
    srv = None
    try:
        srv = relay_codex.AppServer(config.CODEX, timeout=15)
        return host_quota.read_codex(lambda method, params: srv.call(method, params, timeout=20))
    except Exception as e:
        return {"host": "codex", "read_at": time.time(), "source": "app-server", "error": str(e)[:200],
                "windows": [], "banked": []}
    finally:
        if srv:
            srv.close()


def host_reading(host: str, refresh: bool = False) -> dict | None:
    """`host`'s latest quota reading: the stored one while it is fresh, else read now from the host itself, which
    costs no model call on any host. A failed read keeps the last good one, with the error beside it."""
    stored = host_quota.latest(host)
    if (runtime.SERVING_READ_ONLY.is_set() or os.environ.get("ORCHESTRATE_NO_QUOTA_READ") or not refresh
        and host_quota.is_fresh(stored)):
        return stored
    if not host_installed(host):
        return stored
    if host == "codex":
        reading = read_codex_quota() or {}
        if not (reading.get("windows") or reading.get("banked") or reading.get("blocked")):
            sample = codex_quota.latest_sample(config.CODEX_HOME)
            if sample:
                at, used, reset = sample
                if time.time() - host_quota.FRESH_S <= at <= time.time() < reset and (
                        not stored or at > stored.get("read_at", 0)):
                    others = [w for w in (stored or {}).get("windows") or [] if w["name"] != "seven_day"]
                    reading = {"host": host, "source": "local-rollouts", "read_at": at,
                               "banked": (stored or {}).get("banked") or [],
                               "windows": [{"name": "seven_day", "label": "weekly", "used_pct": used,
                                            "resets_at": reset}, *others]}
    elif host == "claude":
        reading = host_quota.read_claude(config.CLAUDE, env=headless_turns.clean_env("quota"))
    elif host == "antigravity":
        reading = host_quota.read_agy(config.AGY, env=headless_turns.agy_env("quota"))
    else:
        return stored
    if reading.get("windows") or reading.get("banked") or reading.get("blocked"):
        return host_quota.record(reading)
    return {**stored, "error": reading.get("error"), "stale": True} if stored else reading


def codex_pace(report: dict | None) -> float | None:
    """The Codex forecast's measured pace, %/h of the weekly window, for plans made before the stored readings span
    enough time to measure it themselves."""
    pace = (report or {}).get("rate") or {}
    if observed := pace.get("observed"):
        return observed["pct_per_hour"]
    rate = pace.get("pct_per_hour")
    return rate[1] if isinstance(rate, list) and len(rate) > 1 else None


def hosts_quota(refresh: bool = False, hosts=None, codex_rate: float | None = None) -> list[dict]:
    """Every installed built-in host's quota: its windows, each with time to reset, burn rate and what is projected
    to be left unused at the reset, and its banked resets, each with its plan. `codex_rate` is the Codex forecast's
    measured pace, %/h, used until the stored readings span enough time to measure it themselves."""
    out = []
    for host in hosts or config.BUILT_IN_HOSTS:
        if not host_installed(host) and not host_quota.latest(host):
            continue
        try:
            view = host_quota.summary(host_reading(host, refresh), rate_hint=codex_rate if host == "codex" else None)
        except Exception as e:
            view = {"host": host, "error": str(e)[:200], "windows": [], "plans": []}
        out.append(view or {"host": host, "windows": [], "plans": [], "error": "no reading yet"})
    return out


def reset_plans_due(views: list[dict] | None = None) -> list[dict]:
    """The banked-reset plans to raise with the user now: a reset expiring within a week that the current pace
    leaves short of worth redeeming, or one worth redeeming now. Each is a proposal; the user decides, and only the
    user redeems. Once they have agreed the plan, all that is left to raise is the moment to redeem."""
    views = hosts_quota() if views is None else views
    return [p for v in views for p in v.get("plans") or []
            if p.get("raise_with_user") and (not p.get("agreed") or p.get("status") == "redeem_now")]


def host_quota_text(views: list[dict]) -> str:
    lines = []
    for v in views:
        head = f"{v['host']}" + (f" ({v['plan']})" if v.get("plan") else "")
        if not v.get("windows"):
            if v.get("error") and v["error"] != "no reading yet":
                lines.append(f"{head}: no reading ({v['error']})")
            continue
        age = v.get("age_s") or 0
        parts = []
        for w in v.get("windows") or []:
            text = (f"{w.get('label')} {w.get('used_pct', 0):.0f}% used, resets "
                    f"{host_quota.when_text(w.get('resets_at'))}")
            if w.get("expired"):
                text += " (waiting for a reading after the reset)"
            elif w.get("warning"):
                text = quota_window_warning(v["host"], w)
            elif w.get("left_at_reset_pct") is not None:
                text += f", about {w['left_at_reset_pct']:.0f}% unused then at {w.get('pct_per_hour')}%/h"
            parts.append(text)
        lines.append(f"{head}, read {round(age / 60)} min ago: " + "; ".join(parts))
        for p in v.get("plans") or []:
            lines.append(f"  banked reset: {p['say']}" + (" (plan agreed)" if p.get("agreed") else ""))
    return "\n".join(lines)


def quota_window_warning(host: str, window: dict) -> str:
    reset = host_quota.when_text(window.get("resets_at"))
    head = f"{host} {window['label']}"
    if window["warning"] == "exhausted":
        return f"{head} quota is exhausted. It resets {reset}. Use another available model or host."
    return (f"{head} has {window['left_pct']:g}% left at {window['pct_per_hour']:g}%/h. At this pace it runs out by "
            f"{host_quota.when_text(window['runs_out_at'])}, before the reset {reset}. "
            "Route upcoming work to another available model or host.")


def quota_warnings(views: list[dict]) -> list[dict]:
    return [{"host": v["host"], "window": w["name"], "status": w["warning"], "resets_at": w.get("resets_at"),
             "runs_out_at": w.get("runs_out_at"), "text": quota_window_warning(v["host"], w)}
            for v in views for w in v.get("windows") or [] if w.get("warning")]


def quota_model_usage(worktree: Path, since: str, host: str | None = None) -> list[dict]:
    """Counts this repository's actual turns and tokens by requested model. Hosts report shared limits separately."""
    counts = {}
    for row in cost.ledger_rows(worktree):
        h, model = row.get("host"), row.get("model")
        if not h or not model or (host and host != h) or (row.get("at") or "") < since:
            continue
        key = (h, model)
        counts[key] = cost.tally(counts.get(key), row)
    return [{"host": h, "model": model, "turns": used["runs"],
             "tokens": {k: used.get(k, 0) for k in token_usage.TOKEN_KEYS},
             "incomplete_turns": used.get("incomplete_turns", 0)}
            for (h, model), used in sorted(counts.items())]


TABLE_ROLE_NAMES = {"plan": "Planner", "build": "Builder", "review": "Reviewer", "design": "Design reviewer"}
USER_MODELS = relay_models.USER_FILES[-1]  # ~/.config/agent-relay/models.json; the orchestrate one before it still counts


def catalogue() -> dict:
    """The model catalogue: agent-relay's, with the user's copies over it, entry by entry, so a model released today
    can be added from any project without waiting for a release."""
    return relay_models.catalogue(user_files=(*relay_models.USER_FILES[:-1], USER_MODELS))


def price_now(m: dict, day: str | None = None) -> dict:
    """A model's list price today, taking any announced change that has come into force."""
    return relay_models.price_now(m, day)


def cli_model_ids(host: str) -> set[str]:
    if not host_installed(host):
        return set()
    if host == "codex":
        srv = relay_codex.AppServer(config.CODEX, timeout=15)
        try:
            return relay_models.cli_ids(host, config.CODEX, rpc=lambda method, params: srv.call(method, params,
                                                                                                timeout=15))
        finally:
            srv.close()
    if host == "claude":
        return relay_models.cli_ids(host, config.CLAUDE, env=headless_turns.clean_env("models"))
    return relay_models.cli_ids(host, config.AGY, env=headless_turns.agy_env("models"))
