"""The ledger of turns, and what each work package and module has cost."""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

import codex_quota

from orchestrate import config
from orchestrate import helpers
from orchestrate import repository
from orchestrate import settings
from orchestrate.plans import record_file
from orchestrate import registry
from orchestrate import token_usage


def work_package_costs(worktree: Path, reading: dict, fit: dict, own: dict) -> tuple[list[dict], list[dict], dict]:
    """(history, open work packages, notes): what each work package with local rollouts cost, and what is left to build,
    read from the done-when files at the last-fetched main branch tip (no fetch)."""
    prof = settings.profile(worktree, missing_ok=True)
    ref = repository.base_ref(prof) if repository.git(worktree, "rev-parse", "--verify", "-q",
                                                      repository.base_ref(prof)).returncode == 0 else "HEAD"
    proj = record_file.project(worktree, prof, ref)
    if not proj:  # e.g. a checkout still on an old layout: say so, rather than forecast 0 open work packages
        return [], [], {"plans_at": ref, "plan_unavailable": f"no plans found at {ref} from {worktree} (no "
                        "ORCHESTRATE.md or no plans folder there); pass --worktree with a checkout on the current "
                        "main branch"}
    tokens = codex_quota.tokens_by(reading, lambda r: r["thread"])
    turns: dict[str, int] = {}
    hours: dict[str, float] = {}
    for t in reading["turns"]:
        turns[t["thread"]] = turns.get(t["thread"], 0) + 1
        hours[t["thread"]] = hours.get(t["thread"], 0.0) + max(0.0, t["end"] - t["start"]) / 3600
    by_ms: dict[tuple, dict] = {}
    for tid, who in own.items():
        if not who.get("module") or not who.get("here") or tid not in tokens:  # another repository's loop
            continue
        key = (who["module"].upper(), who["work_package"])
        g = by_ms.setdefault(key, {"tokens": [0, 0, 0], "threads": 0, "turns": 0, "hours": 0.0})
        g["tokens"] = codex_quota.add(g["tokens"], tokens[tid])
        top = codex_quota.top_level(reading["threads"].get(tid) or {})
        g["threads"] += 1 if top else 0
        g["turns"] += turns.get(tid, 0) if top else 0
        g["hours"] += hours.get(tid, 0.0) if top else 0.0
    history, open_ms = [], []
    behind_blocked = 0
    for key, e in sorted(proj.items()):
        doc = e["doc"]
        held = False
        for m in doc.get("work_packages") or [] if isinstance(doc, dict) else []:
            if not isinstance(m, dict) or "id" not in m:
                continue
            state = m.get("status")
            held = held or (state == "blocked" and record_file.blocked_of(m)["reason"] == "too_many_failed_reviews")
            done = state == "done" or record_file.recorded_done(m, e["record"])
            g = by_ms.get((key, m["id"]))
            row = {"module": e["stem"], "work_package": m["id"], "status": state,
                   "reviews": int(m.get("failed_reviews", 0) or 0) + 1}
            if g:
                row.update(pct=codex_quota.cost(g["tokens"], fit), turns=g["turns"], builder_hours=round(g["hours"], 1))
                history.append(row)
            if not done and not (state == "blocked"
                                 and record_file.blocked_of(m)["reason"] == "too_many_failed_reviews"):
                if held:
                    behind_blocked += 1  # work packages run in order, so these wait on the user
                else:
                    open_ms.append(row)
    return history, open_ms, {"plans_at": ref, "behind_blocked": behind_blocked}


def ledger_rows(worktree: Path) -> list[dict]:
    """The usage ledger's lines for this repository (every worktree shares it), oldest first."""
    path = Path(repository.git_common_dir(worktree)) / "orchestrate" / "usage.jsonl"
    rows = []
    try:
        for line in path.read_text().splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                rows.append(row)
    except OSError:
        pass
    return rows


def since_stamp(hours: float | None) -> str | None:
    if not hours:
        return None
    return datetime.fromtimestamp(time.time() - hours * 3600, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def tally(total: dict | None, row: dict) -> dict:
    """`total` with one ledger line added: its tokens, one more turn run, and its host."""
    total = token_usage.add_usage(total, row.get("usage") or {})
    total["runs"] = total.get("runs", 0) + (row.get("runs") or 1)
    hosts = set(total.get("hosts") or []) | ({row["host"]} if row.get("host") else set())
    total["hosts"] = sorted(hosts)
    return total


def record_rows(worktree: Path) -> list[dict]:
    """Ledger-shaped rows from the committed record files, for work packages this machine's ledger knows nothing
    about (built before it existed, or on another machine): each work package's last Ready for Review record with its session's
    tokens
    (earlier sessions on it aren't kept), every review, and the module's last design review."""
    prof = settings.profile(worktree, missing_ok=True)
    if not (worktree / config.PROFILE_FILE).exists():
        return []
    ref = repository.base_ref(prof) if repository.git(worktree, "rev-parse", "--verify", "-q",
                                                      repository.base_ref(prof)).returncode == 0 else "HEAD"
    rows = []
    for key, e in record_file.project(worktree, prof, ref).items():
        rec, stem = e["record"], e["stem"]

        def row(mid, role, x):
            if isinstance(x, dict) and isinstance(x.get("usage"), dict):
                use = x.get("session_usage") if isinstance(x.get("session_usage"), dict) else x["usage"]
                rows.append({"module": stem, "work_package": mid, "role": role, "host": x.get("host"),
                             "at": x.get("at"), "usage": use, "runs": use.get("turns") or 1})
        row("design", "review", rec.get("design"))
        for mid, m in (rec.get("work_packages") or {}).items():
            row(mid, "build", record_file.ready_record(m) or None)
            for r in m.get("reviews") or []:
                row(mid, "review", r)
    return rows


def cost_of(rows: list[dict], module: str | None = None, since: str | None = None,
            records: list[dict] | None = None) -> dict:
    """Per work package totals from ledger lines: planning, then each module's work packages (a design review sits under
    work package `design`), each split by role (build, review), with a grand total. `runs` counts turns run; `turns`
    counts those that reported tokens; `incomplete_turns` those that showed none or only some. A work package the
    ledger has nothing on is filled from `records` (record_rows) and marked `source: records`."""
    out: dict = {"planning": {}, "modules": {}, "total": {}}
    for row in rows:
        if since and (row.get("at") or "") < since:
            continue
        mod = row.get("module")
        if module and (mod or "").upper() != module.upper():
            continue
        if row.get("role") == "plan" or not mod:
            out["planning"] = tally(out["planning"], row)
        else:
            ms = out["modules"].setdefault(mod, {}).setdefault(row.get("work_package") or "unassigned", {})
            ms[row.get("role") or "build"] = tally(ms.get(row.get("role") or "build"), row)
            ms["total"] = tally(ms.get("total"), row)
            ms["source"] = "ledger"
        out["total"] = tally(out["total"], row)
    for row in records or []:
        if since and (row.get("at") or "") < since:
            continue
        mod, mid = row["module"], row["work_package"]
        if (module and mod.upper() != module.upper()) or \
                (out["modules"].get(mod, {}).get(mid) or {}).get("source") == "ledger":
            continue
        ms = out["modules"].setdefault(mod, {}).setdefault(mid, {"source": "records"})
        ms[row["role"]] = tally(ms.get(row["role"]), row)
        ms["total"] = tally(ms.get("total"), row)
        out["total"] = tally(out["total"], row)
        out["from_records"] = True
    return out


def cost_line(t: dict) -> str:
    text = f"{helpers.plural(t.get('runs', 0), 'turn')}, {registry.tokens_text(t if t.get('turns') else None, t.get('hosts'))}"
    if t.get("incomplete_turns"):
        text += f" ({t['incomplete_turns']} showed no tokens or only some, so this is a floor)"
    return text + (f" on {', '.join(t['hosts'])}" if t.get("hosts") else "")


def cost_text(c: dict) -> list[str]:
    lines = []
    if c["planning"]:
        lines.append(f"planning: {cost_line(c['planning'])}")
    for mod in sorted(c["modules"]):
        for mid, roles in sorted(c["modules"][mod].items(), key=lambda kv: (kv[0] != "design", kv[0])):
            parts = [f"{role} {cost_line(t)}" for role, t in sorted(roles.items())
                     if role not in ("total", "source")]
            lines.append(f"{mod} {mid}: " + "; ".join(parts) +
                         (" [from the committed record]" if roles.get("source") == "records" else ""))
    lines.append(f"total: {cost_line(c['total'])}" if c["total"] else "total: no turns recorded")
    return lines


def per_turn_from(rows: list[dict]) -> str | None:
    """When the ledger's Codex rows start counting each turn's own tokens: the first Codex row 2.1.0 or later wrote,
    which reads them from the session's rollout file. Earlier Codex rows count a resumed session's earlier tokens
    again, so they are too high, and a turn stopped at the turn limit has none."""
    return next((r.get("at") for r in rows if r.get("host") == "codex" and
                 (helpers.version_tuple(str(r.get("version") or "")) or (0,)) >= (2, 1, 0)), None)


def cost_header(worktree: Path, c: dict, since: float | None) -> str:
    span = f" in the last {since:g} h" if since else ""
    text = (f"Tokens the script's turns used{span}, from this machine's ledger "
            f"({Path(repository.git_common_dir(worktree)) / 'orchestrate' / 'usage.jsonl'}), which has every turn run "
            f"here")
    if c.get("from_records"):
        text += ("; work packages it has nothing on (built before it existed, or elsewhere) come from the committed "
                 "record files, marked [from the committed record]: each one's last Ready for Review record with its session's "
                 "tokens, and every review, so earlier sessions and paused turns aren't in those")
    if "codex_per_turn_from" in c:
        start = c["codex_per_turn_from"]
        text += (f". Codex figures are each turn's own from {start}, read from the session's rollout file. Codex "
                 f"rows before then count a resumed session's earlier tokens again, so they are too high"
                 if start else ". The Codex figures here were written before 2.1.0, which counted a resumed "
                               "session's earlier tokens again, so they are too high")
    return text + ":"
