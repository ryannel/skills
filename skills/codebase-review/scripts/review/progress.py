"""Rebuild a live checkpoint from individual responses without issuing or changing briefs."""

import json
import math
import os
import re
import tempfile
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import issues
from .workers import slots


def replace(path, text):
    """Readers get either the last checkpoint or the next one, even if the writer stops."""
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(text)
            stream.flush()
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def state_of(f):
    if f["quote_check"] != "ok":
        return "quote mismatch"
    verdict = f["verdict"]
    if not verdict:
        return "awaiting verification"
    if verdict["verdict"] in ("confirmed", "plausible") and not verdict.get("method"):
        return "missing evidence method"
    return verdict["verdict"]


def write(plan, gathered, head, samples, unread):
    work = Path(plan["work_dir"])
    missing = gathered["missing"]
    invalid = gathered["invalid"]
    notes = [key for key, sample in samples.items() if not sample["sampled"] or not sample["limits"]]
    incomplete = set(missing) | {i["review"] for i in invalid} | set(notes) | set(unread)
    reviews = plan["reviews"]
    complete = [r for r in reviews if r["id"] not in incomplete]
    findings = gathered["findings"]
    followup = issues.sync(work, findings, gathered["snapshot_ns"], state_of, plan)
    outcomes = Counter(map(state_of, findings))
    needs_check = [f["id"] for f in findings if state_of(f) in ("quote mismatch", "missing evidence method")]
    problems = len(incomplete) - len(missing) + len(needs_check) + len(gathered["bad_verdicts"])
    phase = "ready for synthesis"
    if missing:
        phase = "reading"
    elif problems:
        phase = "needs attention"
    elif outcomes["awaiting verification"]:
        phase = "verifying"
    if Path(plan["report"]).with_suffix(".json").exists():
        phase = "recorded"
    if head != plan["commit"]:
        phase = "checkout changed"

    status = {"run": plan["id"], "commit": plan["commit"], "phase": phase,
              "reviews": len(reviews), "reviews_complete": len(complete),
              "whole_complete": sum(r["section"] == "across" for r in complete),
              "whole_planned": sum(r["section"] == "across" for r in reviews),
              "missing": len(missing), "issues": problems, "candidates": len(findings),
              "outcomes": dict(outcomes), "report": str(work / "progress.md"), "resume": str(work / "progress.json")}
    pool = slots(work)
    if phase in ("reading", "verifying"):
        if pool["limit"] == 0:
            status["phase"] = "draining" if pool["active"] else "paused"
        elif pool["active"] and all(job.startswith("verify-") for job in pool["active"]):
            status["phase"] = "verifying"
    status["workers"] = pool
    status["followup"] = followup
    status["database"] = str(work / "issues.sqlite")
    status["queued_reviews"] = len(set(missing) - pool["active"].keys())
    status["verification_batches"] = len(gathered["verification_batches"])
    status["projected_assignments"] = projection(plan, complete, findings, status["verification_batches"])
    # Quantize to minutes so an unchanged watch doesn't rewrite the report every few seconds.
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    status.update(pace(plan, status, now))
    snapshot = {"status": status, "head": head, "missing_reviews": missing, "invalid_reviews": invalid,
                "missing_sampling_notes": notes, "unread": unread, "invalid_verdicts": gathered["bad_verdicts"],
                "check_evidence": needs_check, "pending_verification": [f["id"] for f in findings if not f["verdict"]],
                "database": status["database"]}
    data = json.dumps(snapshot, ensure_ascii=False, indent=1) + "\n"
    path = work / "progress.json"
    page = work / "progress.md"
    for dest, content in ((work / "findings.md", guide(status, findings)),
                          (page, dashboard(status, findings, now)), (path, data)):
        if not dest.exists() or dest.read_text(encoding="utf-8") != content:
            replace(dest, content)
    return status


def plain(text, limit=None):
    """Keep reviewer text on one line and prevent embedded Markdown links or headings."""
    line = " ".join(str(text).split())
    if limit and len(line) > limit:
        line = line[:limit - 1] + "…"
    return re.sub(r"([\\`*_[\]<>|])", r"\\\1", line)


AREA_NESTED = {"crates", "packages", "apps", "tests", "examples", "tools"}
SEVERITY_RANK = {"high": 0, "medium": 1, "low": 2}


def area_of(path):
    """Group paths by subsystem prefix using the same buckets as preview."""
    if not path:
        return "(other)"
    pieces = str(path).split("/")
    top = pieces[0] if len(pieces) > 1 else "."
    if len(pieces) > 2 and top in AREA_NESTED:
        return "/".join(pieces[:2])
    return top


def standing_findings(findings):
    return [f for f in findings if state_of(f) in ("confirmed", "plausible")]


def severity_counts(items):
    counts = Counter(f["verdict"]["severity"] for f in items if f.get("verdict") and f["verdict"].get("severity"))
    return counts["high"], counts["medium"], counts["low"]


def breakdown_rows(items, key_fn, limit):
    buckets = {}
    for f in items:
        key = key_fn(f)
        sev = (f.get("verdict") or {}).get("severity")
        c = buckets.setdefault(key, Counter())
        if sev:
            c[sev] += 1
        c["total"] += 1
    ordered = sorted(buckets.items(), key=lambda kv: (-kv[1]["high"], -kv[1]["medium"], -kv[1]["total"], kv[0]))
    return ordered[:limit]


def code(text, limit=None):
    """Keep an inline code span on one line without breaking Markdown backticks or tables."""
    line = " ".join(str(text).split()).replace("`", "'").replace("|", "/")
    if limit and len(line) > limit:
        line = line[:limit - 1] + "…"
    return line


def spread_top(items, limit):
    """Pick top standing findings by severity tier, spreading across areas and focus areas."""
    ranked = sorted(items, key=lambda f: (
        SEVERITY_RANK.get((f.get("verdict") or {}).get("severity"), 3),
        state_of(f) != "confirmed",
        f.get("id", ""),
    ))
    if len(ranked) <= limit:
        return ranked
    chosen, seen_ids = [], set()
    for tier in ("high", "medium", "low", None):
        if len(chosen) >= limit:
            break
        tier_items = [f for f in ranked if (f.get("verdict") or {}).get("severity") == tier]
        if not tier_items:
            continue
        by_area = {}
        for f in tier_items:
            by_area.setdefault(area_of(f.get("file")), []).append(f)
        seen_pairs = set()
        areas = list(by_area)
        while len(chosen) < limit:
            picked = False
            for area in areas:
                if len(chosen) >= limit:
                    break
                for f in by_area[area]:
                    fid = f.get("id")
                    pair = (area, f.get("focus_area"))
                    if fid not in seen_ids and pair not in seen_pairs:
                        chosen.append(f)
                        seen_ids.add(fid)
                        seen_pairs.add(pair)
                        picked = True
                        break
            if not picked:
                break
        if len(chosen) < limit:
            for f in tier_items:
                fid = f.get("id")
                if fid not in seen_ids:
                    chosen.append(f)
                    seen_ids.add(fid)
                    if len(chosen) >= limit:
                        break
    return chosen


def finding_bullet(f, title_limit=95):
    sev = (f.get("verdict") or {}).get("severity", "").capitalize()
    focus = code(f.get("focus_area") or "")
    loc = code(f.get("file") or "")
    if isinstance(f.get("line"), int):
        loc = f"{loc}:{f['line']}" if loc else str(f["line"])
    title = plain(f.get("title") or "Untitled", limit=title_limit)
    meta = " · ".join(part for part in (f"`{focus}`" if focus else "", f"`{loc}`" if loc else "") if part)
    prefix = f"- **{sev}**" + (f" · {meta}" if meta else "")
    return f"{prefix} — {title} [`{f['id']}`](findings/{f['review']}.json)"


def guide(status, findings=()):
    """Keep the live queue guide substantive and strictly bounded at any scale."""
    command = Path(__file__).resolve().parents[1] / "review.py"
    states = status["followup"]
    state_rows = "\n".join(f"| {state} | {total:,} |" for state, total in sorted(states.items()))
    lines = [
        "# Issue queue", "",
        "[Progress](progress.md) · [SQLite database](issues.sqlite) · "
        "[Original responses](findings/) · [Verification](verdicts/)", "",
        "| State | Count |", "|---|---:|", state_rows, "",
    ]
    standing = standing_findings(findings)
    if standing:
        confirmed = [f for f in standing if state_of(f) == "confirmed"]
        plausible = len(standing) - len(confirmed)
        ch, cm, cl = severity_counts(confirmed)
        summary = f"Confirmed · **{ch:,} high** · {cm:,} medium · {cl:,} low"
        if plausible:
            summary += f" (plus {plausible:,} plausible)"
        lines += [summary + ". Counts precede final reconciliation.", ""]
        areas = breakdown_rows(standing, lambda f: area_of(f.get("file")), 8)
        if areas:
            lines += ["## By area", "", "| Area | High | Medium | Low | Total |", "|---|---:|---:|---:|---:|"]
            for area, c in areas:
                lines.append(f"| `{code(area, limit=40)}` | {c['high']:,} | {c['medium']:,} | {c['low']:,} | {c['total']:,} |")
            lines.append("")
        focuses = breakdown_rows(standing, lambda f: f.get("focus_area") or "other", 8)
        if focuses:
            lines += ["## By focus", "", "| Focus | High | Medium | Low | Total |", "|---|---:|---:|---:|---:|"]
            for focus, c in focuses:
                lines.append(f"| `{code(focus, limit=32)}` | {c['high']:,} | {c['medium']:,} | {c['low']:,} | {c['total']:,} |")
            lines.append("")
        top = spread_top(confirmed or standing, 10)
        if top:
            lines += ["## Top findings", ""]
            lines += [finding_bullet(f, title_limit=80) for f in top]
            lines.append("")
    lines += [
        "## Work on one issue", "",
        "```sh",
        f'state="{command}"',
        f'run="{status["run"]}"',
        'python3 "$state" issues --id "$run" list --severity high --limit 10',
        'python3 "$state" issues --id "$run" claim --owner agent-1',
        'python3 "$state" issues --id "$run" show --issue "$issue"',
        'python3 "$state" issues --id "$run" fix --owner agent-1 --issue "$issue" --token "$token" --note "$evidence"',
        'python3 "$state" issues --id "$run" check',
        "```", "",
        "Use `release` to return unfinished work, `duplicate --of PRIMARY` for shared causes, "
        "`list --state all` to search everything, and `issues add` for manual reports.", "",
    ]
    return "\n".join(lines)


def projection(plan, complete, findings, verified):
    """Estimate verifier demand from section readings. Whole-area sampling can be unusually prolific."""
    by_section = Counter(r["section"] for r in complete if r["section"] != "across")
    readings = sum(by_section.values())
    if readings < 10:
        return None
    counts = Counter(f["section"] for f in findings if f["quote_check"] == "ok")
    waiting = Counter(f["section"] for f in findings if f["quote_check"] == "ok" and not f["verdict"])
    # Different sections generally need separate verifiers even if neither fills a batch.
    per_read = sum(math.ceil(counts[s] / 5) for s in by_section) / readings
    remaining = len(plan["reviews"]) - len(complete)
    return len(plan["reviews"]) + verified + sum(math.ceil(n / 5) for n in waiting.values()) + math.ceil(remaining * per_read)


def pace(plan, status, now):
    """Gross rates include wait time. The scenarios are examples, not bounds on the workload."""
    minutes = (now - datetime.fromisoformat(plan["created"])).total_seconds() / 60
    initial, verified = status["reviews_complete"], status["verification_batches"]
    rates = {"reviews_per_hour": None, "batches_per_hour": None, "estimated_finish_utc": []}
    if minutes < 1:
        return rates
    rates.update(reviews_per_hour=round(initial * 60 / minutes, 2),
                 batches_per_hour=round(verified * 60 / minutes, 2))
    done = initial + verified
    if initial < 2 or minutes < 5 or status["phase"] not in ("reading", "verifying"):
        return rates
    scenarios = plan.get("estimate", {}).get("verification_scenarios", [])
    waiting = status["outcomes"].get("awaiting verification", 0)
    if status.get("projected_assignments") is not None:
        scenarios = [status["projected_assignments"] - status["reviews"]]
    elif not status["missing"]:
        scenarios = [verified, verified]
    for batches in scenarios:
        remaining = status["reviews"] - initial + max(batches - verified, (waiting + 4) // 5)
        finish = now + timedelta(minutes=minutes * remaining / done)
        rates["estimated_finish_utc"].append(finish.strftime("%Y-%m-%d %H:%M"))
    return rates


def dashboard(status, findings, now):
    """Keep the live page a bounded index. Each item links to its full, original evidence."""
    counts = status["outcomes"]
    pool = status["workers"]
    done, planned = status["reviews_complete"], status["reviews"]
    pace_text = "Measuring throughput"
    if status["reviews_per_hour"] is not None:
        pace_text = (f"{status['reviews_per_hour']:.1f} initial reviews/h · "
                     f"{status['batches_per_hour']:.1f} verification batches/h since planning")
    lines = ["# Review progress", "",
             f"`{status['commit'][:12]}` · {status['phase']} · updated {now:%Y-%m-%d %H:%M} UTC", "",
             f"**{done:,} of {planned:,} initial reviews complete** ({100 * done / max(planned, 1):.1f}%)",
             f"including {status['whole_complete']} of {status['whole_planned']} whole-area samples.", ""]
    if pool["limit"] is not None:
        verifying = sum(job.startswith("verify-") for job in pool["active"])
        lines += [f"{len(pool['active'])} active ({len(pool['active']) - verifying} reading, {verifying} verifying)"
                  f" · limit {pool['limit']} · {status['queued_reviews']:,} initial reviews queued", ""]
    lines += [pace_text, ""]
    if dates := status["estimated_finish_utc"]:
        estimate = " to ".join(dict.fromkeys(dates))
        demand = status.get("projected_assignments")
        basis = (f"About {demand:,} total assignments at the observed section finding rate." if demand is not None
                 else "Verification demand uses the planning scenarios.")
        lines += [f"**Provisional finish** · {estimate} UTC", "",
                  f"{basis} Pace includes waits and retries. Remaining work and final synthesis may shift the date.", ""]
    elif status["phase"] in ("reading", "verifying"):
        lines += ["Forecast starts after two completed readings and five minutes of elapsed time.", ""]
    lines += [f"## {len(findings):,} candidates · {status['verification_batches']:,} verification batches returned", "",
              "| Confirmed | Plausible | Awaiting verification | Refuted | Duplicates |",
              "|---:|---:|---:|---:|---:|",
              "| " + " | ".join(f"{counts.get(key, 0):,}" for key in
                                ("confirmed", "plausible", "awaiting verification", "refuted", "duplicate")) + " |", ""]
    confirmed = [f for f in findings if state_of(f) == "confirmed"]
    if confirmed:
        ch, cm, cl = severity_counts(confirmed)
        lines += [f"Confirmed by severity · **{ch:,} high** · {cm:,} medium · {cl:,} low · "
                  f"{status['issues']:,} coverage or evidence issues. Counts precede final reconciliation.", ""]
    else:
        lines += [f"{status['issues']:,} coverage or evidence issues. Counts precede final reconciliation.", ""]
    standing = standing_findings(findings)
    hotspots = breakdown_rows(standing, lambda f: area_of(f.get("file")), 5)
    if hotspots:
        lines += ["## Hotspots", "", "| Area | High | Medium | Low | Total |", "|---|---:|---:|---:|---:|"]
        for area, c in hotspots:
            lines.append(f"| `{code(area, limit=40)}` | {c['high']:,} | {c['medium']:,} | {c['low']:,} | {c['total']:,} |")
        lines.append("")
    top = spread_top(confirmed, 5)
    if top:
        lines += ["## Priority findings", ""]
        for f in top:
            lines.append(finding_bullet(f, title_limit=95))
    lines += ["", "[Issue queue](findings.md) · [SQLite](issues.sqlite) · [Resume state](progress.json) · "
              "[Reviewer responses](findings/) · [Verifier responses](verdicts/)", ""]
    return "\n".join(lines)
