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
    for dest, content in ((work / "findings.md", guide(status)),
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


def guide(status):
    """Keep the original bookmark useful without rendering an unbounded ledger."""
    command = Path(__file__).resolve().parents[1] / "review.py"
    states = status["followup"]
    table = "\n".join(f"| {state} | {total:,} |" for state, total in sorted(states.items()))
    return f"""# Issue queue

[Progress](progress.md) · [SQLite database](issues.sqlite) · [Original responses](findings/) · [Verification](verdicts/)

Each candidate has a stable ID within this run. Verification and follow-up are separate.
An open issue still needs a decision. A deferred issue remains outstanding.

| State | Count |
|---|---:|
{table}

## Work on one issue

Run from the reviewed checkout. Replace the example agent name with a unique name.
Use the ID and token returned by the claim. The claim expires after 30 minutes unless renewed.

```sh
state="{command}"
run="{status['run']}"
python3 "$state" issues --id "$run" list --limit 10
python3 "$state" issues --id "$run" claim --owner agent-1
python3 "$state" issues --id "$run" show --issue "$issue"
python3 "$state" issues --id "$run" fix --owner agent-1 --issue "$issue" --token "$token" --note "$evidence"
python3 "$state" issues --id "$run" check
```

Use `release` with the same claim details to return unfinished work. Resolve only after checking the
outcome and recording evidence. A failed check means review coverage or follow-up remains outstanding.
Use `stats` for global counts and `list --state all` to include inactive outcomes in a search.
For a duplicate, replace `fix` with `duplicate --of PRIMARY` and explain the shared cause.
Report a new bug with `issues add --id RUN --owner NAME --title TITLE --note EVIDENCE`.
Manual reports stay in this local database and count toward outstanding work.
"""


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
                                ("confirmed", "plausible", "awaiting verification", "refuted", "duplicate")) + " |", "",
              f"{status['issues']:,} coverage or evidence issues. Counts precede final reconciliation.", ""]
    top = sorted((f for f in findings if state_of(f) == "confirmed"),
                 key=lambda f: ("high", "medium", "low").index(f["verdict"]["severity"]))
    if top:
        lines += ["## Priority findings", ""]
        for f in top[:3]:
            title = plain(f.get("title") or "Untitled", limit=120)
            lines.append(f"- **{f['verdict']['severity'].capitalize()}** · {title} "
                         f"[`{f['id']}`](findings/{f['review']}.json)")
    lines += ["", "[Issue queue](findings.md) · [SQLite](issues.sqlite) · [Resume state](progress.json) · "
              "[Reviewer responses](findings/) · [Verifier responses](verdicts/)", ""]
    return "\n".join(lines)
