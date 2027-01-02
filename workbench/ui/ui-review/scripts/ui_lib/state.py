"""Planning, resumable worker/progress checkpoints, work packages, throwaway-branch spikes and SQLite queue for ui-review."""

from __future__ import annotations

import datetime as dt
import json
import os
import secrets
import shutil
import sqlite3
import subprocess
from pathlib import Path

from .discover import UiError, discover_repository, head_commit
from .sitemap import build_sitemap

DEPTHS = ("probe", "overview", "quick", "full")
SCOPES = ("all", "outstanding", "changed")
SEVERITIES = ("critical", "high", "medium", "low")
KINDS = ("design", "build")
TRACKS = ("surgical", "module", "rebuild")
TRACK_LABELS = {
    "surgical": "Track A — Surgical Fixes (Keep Current Structure)",
    "module": "Track B — Standalone Instruments & Shared Modules",
    "rebuild": "Track C — Full Architectural & Design-System Rebuild",
}
EVIDENCE_METHODS = ("measured", "seen", "code", "judged")
DEPTH_RANK = {"probe": 0, "overview": 1, "quick": 2, "full": 3}

CRAFT_REFS = {
    "ia-and-flows": "ia-and-flows.md",
    "visual-and-typography": "visual-and-typography.md",
    "forms-and-controls": "forms-and-controls.md",
    "data-viz": "data-viz.md",
    "copy-motion-feedback": "copy-motion-feedback.md",
    "systems-and-a11y": "systems-and-a11y.md",
}


def ui_design_refs_dir() -> Path:
    """Resolve sibling ui-design/references directory whether in repo or flattened install."""
    here = Path(__file__).resolve()
    return here.parents[3] / "ui-design" / "references"


def review_dir(root: Path) -> Path:
    return root / ".ui-review"


def runs_dir(root: Path) -> Path:
    return review_dir(root) / "runs"


def work_dir(root: Path) -> Path:
    return review_dir(root) / "work"


def spikes_dir(root: Path) -> Path:
    return review_dir(root) / "spikes"


def now_iso() -> str:
    return dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat()


def load_records(root: Path) -> list[dict]:
    rdir = runs_dir(root)
    if not rdir.is_dir():
        return []
    out: list[dict] = []
    for path in sorted(rdir.glob("*.json")):
        try:
            out.append(json.loads(path.read_text()))
        except ValueError:
            continue
    return sorted(out, key=lambda r: r.get("recorded_at", ""))


def prior_surface_coverage(root: Path) -> dict[str, dict]:
    """Latest recorded digest and depth achieved per surface ID."""
    cov: dict[str, dict] = {}
    for rec in load_records(root):
        depth = rec.get("depth", "quick")
        for sid, info in rec.get("surfaces", {}).items():
            prev = cov.get(sid)
            if prev is None or rec.get("recorded_at", "") >= prev.get("recorded_at", ""):
                cov[sid] = {
                    "digest": info.get("digest"),
                    "depth": depth,
                    "commit": rec.get("commit"),
                    "run_id": rec.get("run_id"),
                    "recorded_at": rec.get("recorded_at", ""),
                }
    return cov


def select_surfaces(
    root: Path,
    discovery: dict,
    scope: str = "all",
    target_depth: str = "quick",
    flows_filter: list[str] | None = None,
    surfaces_filter: list[str] | None = None,
) -> tuple[list[dict], dict]:
    """Filter surfaces by scope (all|outstanding|changed), flow slugs and surface IDs."""
    if scope not in SCOPES:
        raise UiError(f"--scope must be one of {', '.join(SCOPES)}. Received: {scope}")
    cov = prior_surface_coverage(root)
    records = load_records(root)

    shell_changed = False
    if records:
        latest = records[-1]
        old_hashes = latest.get("shared_hashes", {})
        for sh in discovery["shared_shells"] + discovery["token_files"]:
            if old_hashes.get(sh) and old_hashes.get(sh) != discovery["file_hashes"].get(sh):
                shell_changed = True
                break

    selected: list[dict] = []
    stats = {"total": len(discovery["surfaces"]), "unchanged_covered": 0, "changed": 0, "new": 0, "shell_changed": shell_changed}

    for s in discovery["surfaces"]:
        if flows_filter and s["flow"] not in flows_filter:
            continue
        if surfaces_filter and s["id"] not in surfaces_filter and s.get("route") not in surfaces_filter:
            continue

        prev = cov.get(s["id"])
        is_new = prev is None
        is_changed = (prev is not None and prev.get("digest") != s["digest"]) or shell_changed
        depth_met = prev is not None and DEPTH_RANK.get(prev["depth"], 0) >= DEPTH_RANK.get(target_depth, 2)

        if is_new:
            stats["new"] += 1
        elif is_changed:
            stats["changed"] += 1
        else:
            stats["unchanged_covered"] += 1

        if scope == "all":
            selected.append(s)
        elif scope == "changed":
            if records and (is_changed or is_new):
                selected.append(s)
        elif scope == "outstanding":
            if is_new or is_changed or not depth_met:
                selected.append(s)

    return selected, stats


def _crafts_for_mediums(mediums: list[str]) -> list[str]:
    crafts = ["ia-and-flows", "systems-and-a11y", "copy-motion-feedback"]
    if any(m != "cli-tui" for m in mediums):
        crafts.insert(1, "visual-and-typography")
        crafts.append("forms-and-controls")
    return crafts


def build_preview(
    root: Path,
    scope: str = "all",
    flows_filter: list[str] | None = None,
    surfaces_filter: list[str] | None = None,
    extra_ignores: list[str] | None = None,
    paths_filter: list[str] | None = None,
) -> dict:
    discovery = discover_repository(root, extra_ignores=extra_ignores, paths_filter=paths_filter)
    rows: list[dict] = []
    for depth in DEPTHS:
        sel, stats = select_surfaces(root, discovery, scope=scope, target_depth=depth, flows_filter=flows_filter, surfaces_filter=surfaces_filter)
        sel_ids = {s["id"] for s in sel}
        active_flows = [f for f in discovery["flows"] if any(sid in sel_ids for sid in f["surfaces"])]
        crafts = _crafts_for_mediums(discovery["mediums"])
        if depth == "probe":
            workers = 0
            desc = "Zero-LLM static token/state check + optional live Playwright or CLI probe"
        elif depth == "overview":
            workers = 1 if sel else 0
            desc = "Lead critic sets genre/aesthetic bar, audits shared shell & primary user loop"
        elif depth == "quick":
            workers = (1 + len(active_flows)) if sel else 0
            desc = f"1 lead/shell critic + {len(active_flows)} flow-subgraph worker(s) (up to 5 connected surfaces each)"
        else:
            workers = (1 + len(active_flows) + len(crafts) + 1) if sel else 0
            desc = f"1 lead/shell + {len(active_flows)} flow worker(s) + {len(crafts)} craft specialist(s) + 1 challenge verifier"
        rows.append({
            "depth": depth,
            "surfaces": len(sel),
            "flows": len(active_flows),
            "workers": workers,
            "description": desc,
            "stats": stats,
        })

    return {
        "root": str(root),
        "commit": discovery["commit"],
        "scope": scope,
        "mediums": discovery["mediums"],
        "shared_shells": discovery["shared_shells"],
        "token_files": discovery["token_files"],
        "ux_map_present": discovery["ux_map"]["present"],
        "prior_reviews": len(load_records(root)),
        "depths": rows,
        "flows": discovery["flows"],
    }


# ---- SQLite issue queue, work packages & worker pool ----------------------------------------------------------

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS issues (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    assignment TEXT NOT NULL,
    title TEXT NOT NULL,
    severity TEXT NOT NULL,
    kind TEXT NOT NULL,
    track TEXT NOT NULL DEFAULT 'surgical',
    wp_id TEXT,
    surface TEXT NOT NULL,
    user_impact TEXT NOT NULL,
    evidence TEXT NOT NULL,
    evidence_method TEXT NOT NULL,
    root_cause TEXT NOT NULL,
    proposed_fix TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'open',
    primary_id TEXT,
    claim_owner TEXT,
    claim_token TEXT,
    claim_expires_at TEXT,
    resolution_note TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS work_packages (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    track TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    depends_on TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'open',
    claim_owner TEXT,
    claim_token TEXT,
    commit_sha TEXT,
    note TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS worker_pool (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    max_limit INTEGER NOT NULL DEFAULT 3,
    phase TEXT NOT NULL DEFAULT 'planned',
    status_note TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS assignment_runs (
    assignment TEXT PRIMARY KEY,
    state TEXT NOT NULL DEFAULT 'pending',
    started_at TEXT,
    finished_at TEXT,
    note TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS rebuild_checklist (
    item_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    label TEXT NOT NULL,
    source_loc TEXT NOT NULL,
    controls_baseline INTEGER NOT NULL DEFAULT 0,
    phase TEXT NOT NULL DEFAULT 'full',
    wp_id TEXT,
    state TEXT NOT NULL DEFAULT 'pending',
    disposition TEXT,
    consolidated_into TEXT,
    states_verified TEXT NOT NULL DEFAULT '',
    viewports_verified TEXT NOT NULL DEFAULT '',
    themes_verified TEXT NOT NULL DEFAULT '',
    commit_sha TEXT,
    claim_owner TEXT,
    claim_token TEXT,
    note TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS history (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    issue_id TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    note TEXT NOT NULL,
    at TEXT NOT NULL
);
"""


def _ensure_columns(conn: sqlite3.Connection) -> None:
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(issues)")}
    if "track" not in cols:
        conn.execute("ALTER TABLE issues ADD COLUMN track TEXT NOT NULL DEFAULT 'surgical'")
    if "wp_id" not in cols:
        conn.execute("ALTER TABLE issues ADD COLUMN wp_id TEXT")
    conn.commit()


def open_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA_SQL)
    _ensure_columns(conn)
    conn.execute(
        "INSERT OR IGNORE INTO worker_pool (singleton, max_limit, phase, status_note, updated_at) VALUES (1, 3, 'planned', '', ?)",
        (now_iso(),),
    )
    conn.commit()
    return conn


def resolve_run_db(root: Path, run_id: str | None) -> tuple[str, Path]:
    wdir = work_dir(root)
    if run_id:
        return run_id, wdir / run_id / "issues.sqlite"
    if wdir.is_dir():
        candidates = sorted(
            [p.parent.name for p in wdir.glob("*/issues.sqlite") if p.parent.name != "probes"],
            reverse=True,
        )
        if candidates:
            chosen = candidates[0]
            return chosen, wdir / chosen / "issues.sqlite"
    return "inbox", wdir / "inbox" / "issues.sqlite"


def resolve_active_run_id(root: Path, run_id: str | None) -> str:
    if run_id:
        return run_id
    wdir = work_dir(root)
    if wdir.is_dir():
        plans = sorted([p.parent.name for p in wdir.glob("*/plan.json")], reverse=True)
        if plans:
            return plans[0]
    raise UiError("No active UI review run found; pass --id RUN_ID or run `ui.py plan` first.")


def _expire_stale_claims(conn: sqlite3.Connection) -> None:
    now = now_iso()
    conn.execute(
        """UPDATE issues
           SET state = 'open', claim_owner = NULL, claim_token = NULL, claim_expires_at = NULL, updated_at = ?
           WHERE state = 'claimed' AND claim_expires_at IS NOT NULL AND claim_expires_at < ?""",
        (now, now),
    )
    conn.commit()


def _next_issue_id(conn: sqlite3.Connection) -> str:
    rows = conn.execute("SELECT id FROM issues").fetchall()
    nums = [int(str(r["id"]).removeprefix("UI-")) for r in rows if str(r["id"]).removeprefix("UI-").isdigit()]
    return f"UI-{(max(nums) + 1) if nums else 1}"


def _next_wp_id(conn: sqlite3.Connection) -> tuple[str, int]:
    rows = conn.execute("SELECT id, seq FROM work_packages").fetchall()
    nums = [int(str(r["id"]).removeprefix("WP-")) for r in rows if str(r["id"]).removeprefix("WP-").isdigit()]
    nxt = (max(nums) + 1) if nums else 1
    max_seq = max((int(r["seq"]) for r in rows), default=0)
    return f"WP-{nxt}", max_seq + 1


def _infer_track(raw_track: str | None, kind: str, severity: str) -> str:
    if raw_track and raw_track.lower() in TRACKS:
        return raw_track.lower()
    if kind == "design":
        return "rebuild" if severity == "critical" else "module"
    return "surgical"


# ---- Planning & Brief Generation ------------------------------------------------------------------------------

def _lead_brief(run_id: str, commit: str, discovery: dict, findings_file: Path, refs_dir: Path, probe_summary: str | None, note: str) -> str:
    mediums = discovery["mediums"]
    med_links = ", ".join(str(refs_dir / "mediums" / f"{m}.md") for m in mediums)
    craft_names = _crafts_for_mediums(mediums)
    craft_links = ", ".join(str(refs_dir / "crafts" / CRAFT_REFS[c]) for c in craft_names)
    shells = ", ".join(discovery["shared_shells"] + discovery["token_files"]) or "(none auto-detected)"
    size_hint = (
        "Exercise both narrow/split-pane and full working widths across supported themes"
        if any(m != "cli-tui" for m in mediums)
        else "Exercise `--help`, subcommands, invalid flags, `NO_COLOR=1`, piped stdout/stderr and `COLUMNS=60`"
    )
    return f"""# UI Review Assignment: `lead-overview` ({run_id})

Audit overall product intent, working instruments, shared modules, sign clarity and shared shell at commit `{commit}`.
**Audit only: change no product or `docs/` files.** Write your findings JSON to `{findings_file}`.

## Context & references
- Read medium reference(s) first: `{med_links}`
- Craft references: `{craft_links}`
- Shared shell & token files: `{shells}`
- UX map present (`docs/ux-map.md`): `{discovery['ux_map']['present']}`
{f"- Deterministic probe summary: `{probe_summary}`" if probe_summary else ""}
{f"- Owner note: {note}" if note else ""}

## Four-pillar review order
1. **Reality, scoped variables & system image first:** Walk the live product, sibling links, real data shapes (`N=0`, `N=1..2`, `N=150+`) and backend compilers/handlers before reading internal specs. Write down 4-6 comparator lines from category leaders in this genre, who the actors are, and how inputs actually combine: flag flattened text/config blobs that ignore conditional `(variable × view/mode/layer)` applicability and patch around it with bolted-on side fields or regex hacks, and verify every derived/generated artifact exposes **one unified, truthful provenance recipe** of the exact inputs/references that produced it (zero split reference cards or static hardcoded status pills).
2. **Topology, orientation, one workflow per intent & calm shell:** {size_hint}. Check entity-home landing, context-preserving links, cross-surface count parity, 1-click drill-in on counts/truncations with clean zoom-out, one signifier per destination per screen, **one cohesive workflow per user task** (flagging apps where 2-3 competing edit/tweak forms were bolted onto different panels), and Back restoration.
3. **Cold walkthrough (`CW1..CW4`), action feed-forward, round-trip fidelity & shared modules:** Pretending zero code knowledge, test every iterative or comparative workflow. Reject passive record lists and unaligned splits wherever perception needs clear entry, step scrubbing, zero-saccade registered comparison and locked controlled variables, and flag `fragmented-functional-clones` (`track: "module"`). **Audit operational integrity on every control:**
   - Never mix `0ms` passive view switchers and slow/billable async mutation triggers inside one uniform button grid without distinct affordance and **feed-forward staging** showing what inputs/references will be sent, and flag semantically backwards transitions.
   - Test **Tweak / Duplicate / Retry / Tier-Upgrade** round-trips: verify they carry over the *active item's* exact prompt/config, seed and references (never reverting to a stale root snapshot or silently feeding lossy low-res outputs back in as degrading inputs).
4. **Self-decoding signs, dynamic layout/gesture resilience & states:** Audit every icon, badge, metric, warning and disabled control against the four-part sign contract (*Name · Scale/Threshold · Cause · Action*, zero leaked backend tokens), expand every `<details>`/accordion inside scrollable panels to catch `flex-shrink` scroll crush, verify two-finger trackpad pan vs. pinch zoom on zoomable viewports, verify unsaved editor drafts survive reload/hot-reload, and check all five states (`empty`, `loading`, `ideal`, `overflow`, `error`).

## Actionable 3-Track Triage & Work Packages
Group recommendations so the user can adopt part of the review or all of it:
- `"surgical"` (**Track A**): self-contained fixes & creature comforts that fit inside the current layout.
- `"module"` (**Track B**): standalone shared functional modules/instruments (`P1`, `P2`) usable in either shell.
- `"rebuild"` (**Track C**): structural shell, IA, and design-system rebuild—set `"rebuild_recommended": true` with an unmistakable `"rebuild_reason"` when patching the existing shell will still fail users, and name 1-2 `"spike_sections"` suitable for a living example in a throwaway branch.

## Required JSON output (`{findings_file}`)
```json
{{
  "assignment": "lead-overview",
  "posture": "sovereign | transient | ambient",
  "bar": ["4-6 lines against best-in-class comparators and required working instruments"],
  "verdict": "Plain verdict paragraph: whether the interface provides real working instruments or passive lists/chrome, and whether design or build holds it back most",
  "rebuild_recommended": true,
  "rebuild_reason": "Why surgical fixes alone will or will not suffice, and the proposed structural/design-system direction",
  "spike_sections": ["1-2 representative sections + core instrument to demonstrate live on a throwaway branch"],
  "work_packages": [
    {{
      "id": "WP-1",
      "track": "surgical | module | rebuild",
      "title": "Short adoptable work-package title",
      "summary": "What it changes and how to verify it",
      "depends_on": ""
    }}
  ],
  "preserve": ["What already works well and should stay"],
  "human_questions": ["2-3 specific tasks only a human user can settle"],
  "covered_surfaces": ["surface IDs you personally exercised"],
  "limits": "What could not be exercised live",
  "findings": [
    {{
      "title": "One-sentence user-facing problem",
      "severity": "critical | high | medium | low",
      "kind": "design | build",
      "track": "surgical | module | rebuild",
      "wp_id": "WP-1",
      "surface": "surface-id or shared-shell",
      "user_impact": "What the user meets or suffers",
      "evidence": "Screenshot path, probe measurement, CLI output or file:line",
      "evidence_method": "measured | seen | code | judged",
      "root_cause": "Missing working instrument, opaque system image, fragmented clone or shell fault",
      "proposed_fix": "Concrete architectural, instrument or shared-component change"
    }}
  ]
}}
```
"""


def _flow_brief(run_id: str, commit: str, flow: dict, surfaces: list[dict], findings_file: Path, refs_dir: Path, probe_summary: str | None, note: str) -> str:
    mediums = flow["mediums"]
    med_links = ", ".join(str(refs_dir / "mediums" / f"{m}.md") for m in mediums)
    ia_ref = refs_dir / "crafts" / "ia-and-flows.md"
    forms_ref = refs_dir / "crafts" / "forms-and-controls.md"
    copy_ref = refs_dir / "crafts" / "copy-motion-feedback.md"
    surf_lines = "\n".join(
        f"- `{s['id']}` ({s['kind']}, label `{s['label']}`{', route `' + s['route'] + '`' if s.get('route') else ''}) — files: `{', '.join(s['backing_files'])}`"
        for s in surfaces
    )
    return f"""# UI Review Assignment: `flow-{flow['id']}` ({run_id})

Audit the connected user-question subgraph `{flow['id']}` at commit `{commit}`.
**Audit only: change no product or `docs/` files.** Write your findings JSON to `{findings_file}`.

## References to read
- Medium reference(s): `{med_links}`
- Craft references: `{ia_ref}`, `{forms_ref}`, `{copy_ref}`
{f"- Deterministic probe summary: `{probe_summary}`" if probe_summary else ""}
{f"- Owner note: {note}" if note else ""}

## Assigned surfaces (exercise forward and backward across working sizes and themes)
{surf_lines}

## What to check across this subgraph
- **Cold Cognitive Walkthrough (`CW1..CW4`), feed-forward & round-trip fidelity:** Test every task loop cold. Verify obvious entry, step scrubbing, zero-saccade registered comparison, controlled-variable locks and shared module reuse. Check that passive view tabs are strictly separated from async/paid mutations (which must stage & preview exact inputs/references), that every derived artifact shows unified input provenance, that **Tweak / Duplicate / Retry / Upgrade** preserves the active item's exact setup (no stale snapshots or silent lossy self-reference degradation), and that there is **one** cohesive workflow per task rather than 2-3 competing bolted-on forms.
- **Scoped variables, navigation graph & orthogonal triggers:** Check conditional `(variable × view/mode/layer)` scoping (flagging flat blobs patched with side fields), entity-home landing, context-preserving links, count parity, 1-click drill-in with zoom-out, single signifier per destination per screen, non-jumping selection highlight, and Back restoration.
- **Self-decoding signs, dynamic scroll/gesture resilience & five states:** Flag unexplained icons/badges/metrics/warnings/disabled states, static hardcoded status lies, and leaked backend tokens. Expand all `<details>`/accordions inside scroll panels (`flex-column-scroll-crush`), test Mac trackpad two-finger pan vs. pinch zoom on viewports, test reload draft survival, and check `empty`, `loading`, `ideal`, `overflow` and `error` states.

## Required JSON output (`{findings_file}`)
Write `{{ "assignment": "flow-{flow['id']}", "covered_surfaces": [...], "ux_map_updates": [...], "limits": "...", "findings": [...] }}` tagging each finding with `"title"`, `"severity"`, `"kind"`, `"track"` (`"surgical" | "module" | "rebuild"`), `"surface"`, `"user_impact"`, `"evidence"`, `"evidence_method"`, `"root_cause"`, and `"proposed_fix"`.
"""


def _craft_brief(run_id: str, commit: str, craft: str, discovery: dict, findings_file: Path, refs_dir: Path, probe_summary: str | None) -> str:
    craft_ref = refs_dir / "crafts" / CRAFT_REFS[craft]
    return f"""# UI Review Assignment: `craft-{craft}` ({run_id})

Audit the `{craft}` craft across the selected surfaces at commit `{commit}`.
**Audit only: change no product files.** Write your findings JSON to `{findings_file}`.

Read `{craft_ref}` first.{f" Check `{probe_summary}` for deterministic leads already measured." if probe_summary else ""}
Focus on systemic patterns and shared primitives rather than repeating one-off typos.

Write `{{ "assignment": "craft-{craft}", "covered_surfaces": [...], "limits": "...", "findings": [...] }}` to `{findings_file}` (including `"track": "surgical" | "module" | "rebuild"` on each finding).
"""


def create_plan(
    root: Path,
    depth: str = "quick",
    scope: str = "outstanding",
    flows_filter: list[str] | None = None,
    surfaces_filter: list[str] | None = None,
    max_workers: int = 25,
    probe_dir: str | None = None,
    note: str = "",
    extra_ignores: list[str] | None = None,
    paths_filter: list[str] | None = None,
) -> dict:
    if depth not in ("overview", "quick", "full"):
        raise UiError(f"--depth for plan must be overview, quick or full (use `probe` subcommand for probe-only). Received: {depth}")
    discovery = discover_repository(root, extra_ignores=extra_ignores, paths_filter=paths_filter)
    sel, stats = select_surfaces(root, discovery, scope=scope, target_depth=depth, flows_filter=flows_filter, surfaces_filter=surfaces_filter)
    if not sel:
        return {"status": "nothing_to_review", "scope": scope, "depth": depth, "stats": stats}

    sel_by_id = {s["id"]: s for s in sel}
    active_flows = [f for f in discovery["flows"] if any(sid in sel_by_id for sid in f["surfaces"])]
    crafts = _crafts_for_mediums(discovery["mediums"]) if depth == "full" else []

    assignments: list[dict] = [{"id": "lead-overview", "kind": "lead", "surfaces": [s["id"] for s in sel[:5]]}]
    if depth in ("quick", "full"):
        for flow in active_flows:
            f_surfs = [sid for sid in flow["surfaces"] if sid in sel_by_id]
            assignments.append({"id": f"flow-{flow['id']}", "kind": "flow", "flow": flow["id"], "surfaces": f_surfs})
    if depth == "full":
        for craft in crafts:
            assignments.append({"id": f"craft-{craft}", "kind": "craft", "craft": craft, "surfaces": list(sel_by_id.keys())})

    if len(assignments) > max_workers:
        raise UiError(
            f"Plan needs {len(assignments)} initial workers, exceeding --max-workers {max_workers}. "
            f"Narrow --flows/--surfaces, use --depth overview|quick, or raise --max-workers."
        )

    stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%d-%H%M%S")
    run_id = f"{stamp}-{discovery['commit']}-{depth}"
    rdir = work_dir(root) / run_id
    briefs_dir = rdir / "briefs"
    findings_dir = rdir / "findings"
    briefs_dir.mkdir(parents=True, exist_ok=True)
    findings_dir.mkdir(parents=True, exist_ok=True)

    refs_dir = ui_design_refs_dir()
    probe_summary = str(Path(probe_dir).resolve() / "summary.md") if probe_dir else None

    conn = open_db(rdir / "issues.sqlite")
    for item in assignments:
        aid = item["id"]
        bpath = briefs_dir / f"{aid}.md"
        fpath = findings_dir / f"{aid}.json"
        item["brief"] = str(bpath)
        item["findings_file"] = str(fpath)
        if item["kind"] == "lead":
            bpath.write_text(_lead_brief(run_id, discovery["commit"], discovery, fpath, refs_dir, probe_summary, note))
        elif item["kind"] == "flow":
            flow_obj = next(f for f in active_flows if f["id"] == item["flow"])
            f_surfs = [sel_by_id[sid] for sid in item["surfaces"]]
            bpath.write_text(_flow_brief(run_id, discovery["commit"], flow_obj, f_surfs, fpath, refs_dir, probe_summary, note))
        else:
            bpath.write_text(_craft_brief(run_id, discovery["commit"], item["craft"], discovery, fpath, refs_dir, probe_summary))
        conn.execute("INSERT OR IGNORE INTO assignment_runs (assignment, state) VALUES (?, 'pending')", (aid,))
    conn.commit()
    conn.close()

    plan_data = {
        "run_id": run_id,
        "created_at": now_iso(),
        "commit": discovery["commit"],
        "depth": depth,
        "scope": scope,
        "mediums": discovery["mediums"],
        "paths_filter": paths_filter or [],
        "note": note,
        "probe_dir": probe_dir,
        "selected_surfaces": {s["id"]: {"digest": s["digest"], "backing_files": s["backing_files"], "label": s["label"]} for s in sel},
        "shared_hashes": {sh: discovery["file_hashes"].get(sh, "") for sh in discovery["shared_shells"] + discovery["token_files"]},
        "assignments": assignments,
    }
    (rdir / "plan.json").write_text(json.dumps(plan_data, indent=2) + "\n")
    update_progress(root, run_id, phase="planned", note="Plan initialized")
    return plan_data


# ---- Pausable / Resumable Worker Pool & Live Progress Checkpoints ---------------------------------------------

def manage_workers(
    root: Path,
    run_id: str | None = None,
    limit: int | None = None,
    start_assignment: str | None = None,
    finish_assignment: str | None = None,
    failed: bool = False,
    note: str = "",
) -> dict:
    """Coordinate bounded worker concurrency; setting `--limit 0` pauses new dispatches cleanly."""
    rid = resolve_active_run_id(root, run_id)
    rdir = work_dir(root) / rid
    plan_file = rdir / "plan.json"
    if not plan_file.is_file():
        raise UiError(f"Unknown run ID {rid!r}")
    plan = json.loads(plan_file.read_text())
    valid_ids = {a["id"] for a in plan["assignments"]}

    conn = open_db(rdir / "issues.sqlite")
    for aid in valid_ids:
        conn.execute("INSERT OR IGNORE INTO assignment_runs (assignment, state) VALUES (?, 'pending')", (aid,))
        if (rdir / "findings" / f"{aid}.json").is_file():
            conn.execute(
                "UPDATE assignment_runs SET state = 'completed', finished_at = COALESCE(finished_at, ?) WHERE assignment = ? AND state != 'completed'",
                (now_iso(), aid),
            )

    ts = now_iso()
    if limit is not None:
        if limit < 0:
            conn.close()
            raise UiError(f"--limit must be >= 0 (0 pauses dispatch). Received: {limit}")
        phase = "paused" if limit == 0 else "auditing"
        conn.execute("UPDATE worker_pool SET max_limit = ?, phase = ?, updated_at = ? WHERE singleton = 1", (limit, phase, ts))

    pool = conn.execute("SELECT max_limit, phase, status_note FROM worker_pool WHERE singleton = 1").fetchone()
    max_limit = int(pool["max_limit"])
    action_status = "status"

    if start_assignment:
        if start_assignment not in valid_ids:
            conn.close()
            raise UiError(f"Assignment {start_assignment!r} is not in run {rid!r}")
        running_cnt = conn.execute("SELECT count(*) AS n FROM assignment_runs WHERE state = 'running' AND assignment != ?", (start_assignment,)).fetchone()["n"]
        if max_limit == 0:
            conn.close()
            return {"run_id": rid, "ok": False, "status": "paused", "max_limit": 0, "detail": "Run is paused (--limit 0). Raise --limit to resume."}
        if running_cnt >= max_limit:
            conn.close()
            return {"run_id": rid, "ok": False, "status": "at_limit", "max_limit": max_limit, "running": running_cnt}
        conn.execute(
            "UPDATE assignment_runs SET state = 'running', started_at = ?, finished_at = NULL, note = ? WHERE assignment = ?",
            (ts, note, start_assignment),
        )
        conn.execute("UPDATE worker_pool SET phase = 'auditing', updated_at = ? WHERE singleton = 1", (ts,))
        action_status = "started"

    if finish_assignment:
        if finish_assignment not in valid_ids:
            conn.close()
            raise UiError(f"Assignment {finish_assignment!r} is not in run {rid!r}")
        new_st = "failed" if failed else "completed"
        conn.execute(
            "UPDATE assignment_runs SET state = ?, finished_at = ?, note = ? WHERE assignment = ?",
            (new_st, ts, note, finish_assignment),
        )
        action_status = new_st

    conn.commit()
    rows = [dict(r) for r in conn.execute("SELECT assignment, state, started_at, finished_at, note FROM assignment_runs ORDER BY assignment")]
    pool_now = dict(conn.execute("SELECT max_limit, phase, status_note, updated_at FROM worker_pool WHERE singleton = 1").fetchone())
    conn.close()

    by_state: dict[str, list[str]] = {"pending": [], "running": [], "completed": [], "failed": []}
    for r in rows:
        by_state.setdefault(r["state"], []).append(r["assignment"])

    return {
        "run_id": rid,
        "ok": True,
        "status": action_status,
        "paused": pool_now["max_limit"] == 0,
        "max_limit": pool_now["max_limit"],
        "phase": pool_now["phase"],
        "by_state": by_state,
        "next_to_resume": by_state["pending"] + by_state["failed"],
        "assignments": rows,
    }


def collect_run(root: Path, run_id: str) -> dict:
    rdir = work_dir(root) / run_id
    plan_file = rdir / "plan.json"
    if not plan_file.is_file():
        raise UiError(f"Unknown run ID {run_id!r}; run `ui.py history` to list runs.")
    plan = json.loads(plan_file.read_text())

    conn = open_db(rdir / "issues.sqlite")
    _expire_stale_claims(conn)

    missing_assignments: list[str] = []
    invalid_assignments: list[dict] = []
    covered_surfaces: set[str] = set()
    added = 0
    wps_added = 0
    ts = now_iso()

    for item in plan["assignments"]:
        aid = item["id"]
        conn.execute("INSERT OR IGNORE INTO assignment_runs (assignment, state) VALUES (?, 'pending')", (aid,))
        fpath = Path(item["findings_file"])
        if not fpath.is_file():
            missing_assignments.append(aid)
            continue
        try:
            payload = json.loads(fpath.read_text())
        except ValueError as exc:
            invalid_assignments.append({"assignment": aid, "error": f"Invalid JSON: {exc}"})
            continue

        conn.execute(
            "UPDATE assignment_runs SET state = 'completed', finished_at = COALESCE(finished_at, ?) WHERE assignment = ?",
            (ts, aid),
        )

        for sid in payload.get("covered_surfaces", []):
            covered_surfaces.add(sid)

        for wp_raw in payload.get("work_packages", []):
            wp_title = str(wp_raw.get("title", "")).strip()
            if not wp_title:
                continue
            wp_id = str(wp_raw.get("id", "")).strip()
            wp_track = str(wp_raw.get("track", "surgical")).lower()
            if wp_track not in TRACKS:
                wp_track = "surgical"
            existing_wp = conn.execute(
                "SELECT id FROM work_packages WHERE run_id = ? AND (id = ? OR title = ?)",
                (run_id, wp_id, wp_title),
            ).fetchone()
            if existing_wp:
                continue
            alloc_id, next_seq = _next_wp_id(conn)
            final_wp_id = wp_id if (wp_id.startswith("WP-") and wp_id[3:].isdigit()) else alloc_id
            conn.execute(
                """INSERT INTO work_packages (id, run_id, seq, track, title, summary, depends_on, state, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'open', ?, ?)""",
                (
                    final_wp_id,
                    run_id,
                    next_seq,
                    wp_track,
                    wp_title,
                    str(wp_raw.get("summary", wp_title)),
                    str(wp_raw.get("depends_on", "")),
                    ts,
                    ts,
                ),
            )
            wps_added += 1

        for idx, raw in enumerate(payload.get("findings", []), 1):
            sev = str(raw.get("severity", "medium")).lower()
            kind = str(raw.get("kind", "build")).lower()
            emethod = str(raw.get("evidence_method", "judged")).lower()
            if sev not in SEVERITIES or kind not in KINDS or emethod not in EVIDENCE_METHODS:
                invalid_assignments.append({
                    "assignment": aid,
                    "error": f"Finding #{idx} has invalid severity/kind/evidence_method ({sev}/{kind}/{emethod})",
                })
                continue
            track = _infer_track(raw.get("track"), kind, sev)
            wp_ref = str(raw.get("wp_id") or "").strip() or None
            title = str(raw.get("title", "")).strip()
            surface = str(raw.get("surface", "general")).strip()
            if not title:
                invalid_assignments.append({"assignment": aid, "error": f"Finding #{idx} is missing title"})
                continue
            dup = conn.execute(
                "SELECT id FROM issues WHERE run_id = ? AND assignment = ? AND title = ? AND surface = ?",
                (run_id, aid, title, surface),
            ).fetchone()
            if dup:
                continue
            iid = _next_issue_id(conn)
            conn.execute(
                """INSERT INTO issues (
                    id, run_id, assignment, title, severity, kind, track, wp_id, surface, user_impact,
                    evidence, evidence_method, root_cause, proposed_fix, state, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?)""",
                (
                    iid,
                    run_id,
                    aid,
                    title,
                    sev,
                    kind,
                    track,
                    wp_ref,
                    surface,
                    str(raw.get("user_impact", title)),
                    str(raw.get("evidence", "")),
                    emethod,
                    str(raw.get("root_cause", "")),
                    str(raw.get("proposed_fix", "")),
                    ts,
                    ts,
                ),
            )
            conn.execute(
                "INSERT INTO history (issue_id, actor, action, note, at) VALUES (?, ?, 'collected', ?, ?)",
                (iid, aid, f"Collected from {aid} ({track})", ts),
            )
            added += 1

    # Auto-seed default track work packages when findings exist but no explicit work_packages were declared yet
    total_wps = conn.execute("SELECT count(*) AS n FROM work_packages WHERE run_id = ?", (run_id,)).fetchone()["n"]
    if total_wps == 0:
        for trk in TRACKS:
            cnt = conn.execute("SELECT count(*) AS n FROM issues WHERE run_id = ? AND track = ? AND state != 'merged'", (run_id, trk)).fetchone()["n"]
            if cnt > 0:
                wp_id, seq = _next_wp_id(conn)
                conn.execute(
                    """INSERT INTO work_packages (id, run_id, seq, track, title, summary, depends_on, state, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, '', 'open', ?, ?)""",
                    (wp_id, run_id, seq, trk, TRACK_LABELS[trk], f"{cnt} finding(s) in {trk} track", ts, ts),
                )
                conn.execute("UPDATE issues SET wp_id = COALESCE(wp_id, ?) WHERE run_id = ? AND track = ?", (wp_id, run_id, trk))
                wps_added += 1

    conn.commit()
    total_issues = conn.execute("SELECT count(*) AS n FROM issues").fetchone()["n"]
    total_wps = conn.execute("SELECT count(*) AS n FROM work_packages WHERE run_id = ?", (run_id,)).fetchone()["n"]
    conn.close()

    planned_surfaces = set(plan["selected_surfaces"].keys())
    uncovered = sorted(planned_surfaces - covered_surfaces)
    return {
        "run_id": run_id,
        "added_issues": added,
        "total_issues": total_issues,
        "added_work_packages": wps_added,
        "total_work_packages": total_wps,
        "missing_assignments": missing_assignments,
        "invalid_assignments": invalid_assignments,
        "covered_surfaces": sorted(covered_surfaces),
        "uncovered_surfaces": uncovered,
    }


def update_progress(root: Path, run_id: str | None = None, phase: str | None = None, note: str | None = None) -> dict:
    """Ingest completed worker files and write live progress.json + progress.md for user feedback and resume."""
    rid = resolve_active_run_id(root, run_id)
    rdir = work_dir(root) / rid
    collected = collect_run(root, rid)
    w_status = manage_workers(root, rid)

    conn = open_db(rdir / "issues.sqlite")
    if phase is not None or note is not None:
        cur = conn.execute("SELECT phase, status_note FROM worker_pool WHERE singleton = 1").fetchone()
        conn.execute(
            "UPDATE worker_pool SET phase = ?, status_note = ?, updated_at = ? WHERE singleton = 1",
            (phase or cur["phase"], note if note is not None else cur["status_note"], now_iso()),
        )
        conn.commit()

    pool = dict(conn.execute("SELECT max_limit, phase, status_note, updated_at FROM worker_pool WHERE singleton = 1").fetchone())
    by_sev = {r["severity"]: r["n"] for r in conn.execute("SELECT severity, count(*) AS n FROM issues WHERE state != 'merged' GROUP BY severity")}
    by_track = {r["track"]: r["n"] for r in conn.execute("SELECT track, count(*) AS n FROM issues WHERE state != 'merged' GROUP BY track")}
    wps = [dict(r) for r in conn.execute("SELECT id, track, title, state, commit_sha FROM work_packages ORDER BY seq")]
    top_issues = [
        dict(r)
        for r in conn.execute(
            "SELECT id, severity, track, surface, title FROM issues WHERE state != 'merged' "
            "ORDER BY CASE severity WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END, id LIMIT 6"
        )
    ]
    conn.close()

    spike_info = spike_status(root, rid, allow_missing=True)
    total_assign = len(w_status["assignments"])
    done_assign = len(w_status["by_state"].get("completed", []))
    running_assign = w_status["by_state"].get("running", [])
    resume_assign = w_status["next_to_resume"]

    snap = {
        "run_id": rid,
        "updated_at": now_iso(),
        "phase": "paused" if w_status["paused"] else pool["phase"],
        "paused": w_status["paused"],
        "worker_limit": pool["max_limit"],
        "status_note": pool["status_note"],
        "assignments_completed": done_assign,
        "assignments_total": total_assign,
        "assignments_running": running_assign,
        "assignments_remaining": resume_assign,
        "covered_surfaces": len(collected["covered_surfaces"]),
        "uncovered_surfaces": len(collected["uncovered_surfaces"]),
        "findings_total": sum(by_sev.values()),
        "findings_by_severity": by_sev,
        "findings_by_track": by_track,
        "work_packages": wps,
        "top_findings": top_issues,
        "spike": spike_info if spike_info.get("active") else None,
    }
    (rdir / "progress.json").write_text(json.dumps(snap, indent=2) + "\n")

    state_badge = "PAUSED (`--limit 0`)" if snap["paused"] else f"`{snap['phase']}` (worker limit: {snap['worker_limit']})"
    md_lines = [
        f"# UI Review Progress — `{rid}`",
        "",
        f"- **Phase:** {state_badge}{(' · ' + snap['status_note']) if snap['status_note'] else ''}",
        f"- **Audit assignments:** {done_assign}/{total_assign} completed"
        + (f" · running: {', '.join(f'`{a}`' for a in running_assign)}" if running_assign else "")
        + (f" · remaining to resume: {', '.join(f'`{a}`' for a in resume_assign)}" if resume_assign else " · all complete"),
        f"- **Provisional findings:** {snap['findings_total']} "
        f"(severity: {by_sev or 'none'} · tracks: {by_track or 'none'})",
    ]
    if spike_info.get("active"):
        md_lines.append(
            f"- **Living example branch:** `{spike_info['branch']}` at `{spike_info['app_dir']}` "
            f"(sections: {', '.join(spike_info.get('sections') or ['representative slice'])})"
        )
    if wps:
        md_lines.extend(["", "## Work Packages (Adopt Any Track or Full Sequence)", "", "| WP | Track | State | Title |", "|---|---|---|---|"])
        for w in wps:
            st = f"{w['state']} (`{w['commit_sha']}`)" if w.get("commit_sha") else w["state"]
            md_lines.append(f"| `{w['id']}` | `{w['track']}` | {st} | {w['title']} |")
    if top_issues:
        md_lines.extend(["", "## Top Provisional Findings", ""])
        for ti in top_issues:
            md_lines.append(f"- **`{ti['id']}`** [{ti['severity']} · `{ti['track']}`] (`{ti['surface']}`): {ti['title']}")
    md_text = "\n".join(md_lines) + "\n"
    (rdir / "progress.md").write_text(md_text)
    snap["progress_md"] = str(rdir / "progress.md")
    snap["markdown"] = md_text
    return snap


# ---- Work-Package Commands (`ui wp`) --------------------------------------------------------------------------

def wp_list(root: Path, run_id: str | None = None, track: str | None = None, state: str = "all") -> dict:
    rid, db_path = resolve_run_db(root, run_id)
    if not db_path.is_file():
        return {"run_id": rid, "work_packages": []}
    conn = open_db(db_path)
    clauses, params = [], []
    if track:
        clauses.append("track = ?")
        params.append(track)
    if state != "all":
        clauses.append("state = ?")
        params.append(state)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = [dict(r) for r in conn.execute(f"SELECT * FROM work_packages {where} ORDER BY seq", tuple(params))]
    for w in rows:
        linked = [
            r["id"]
            for r in conn.execute("SELECT id FROM issues WHERE wp_id = ? AND state != 'merged' ORDER BY id", (w["id"],))
        ]
        w["issues"] = linked
    conn.close()
    return {"run_id": rid, "work_packages": rows}


def wp_add(
    root: Path,
    title: str,
    track: str = "surgical",
    summary: str = "",
    depends_on: str = "",
    issue_ids: list[str] | None = None,
    run_id: str | None = None,
) -> dict:
    if track not in TRACKS:
        raise UiError(f"--track must be one of {', '.join(TRACKS)}. Received: {track}")
    rid, db_path = resolve_run_db(root, run_id)
    conn = open_db(db_path)
    wp_id, seq = _next_wp_id(conn)
    ts = now_iso()
    conn.execute(
        """INSERT INTO work_packages (id, run_id, seq, track, title, summary, depends_on, state, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, 'open', ?, ?)""",
        (wp_id, rid, seq, track, title.strip(), (summary or title).strip(), depends_on.strip(), ts, ts),
    )
    for iid in issue_ids or []:
        conn.execute("UPDATE issues SET wp_id = ?, track = ?, updated_at = ? WHERE id = ?", (wp_id, track, ts, iid))
    conn.commit()
    conn.close()
    return {"run_id": rid, "id": wp_id, "track": track, "state": "open", "linked_issues": issue_ids or []}


def wp_transition(
    root: Path,
    wp_id: str,
    action: str,
    owner: str,
    token: str | None = None,
    commit_sha: str = "",
    note: str = "",
    run_id: str | None = None,
) -> dict:
    rid, db_path = resolve_run_db(root, run_id)
    if not db_path.is_file():
        raise UiError(f"No database found for {rid!r}")
    conn = open_db(db_path)
    row = conn.execute("SELECT * FROM work_packages WHERE id = ?", (wp_id,)).fetchone()
    if not row:
        conn.close()
        raise UiError(f"Work package {wp_id!r} not found in {rid!r}")
    ts = now_iso()

    if action == "claim":
        if row["state"] not in ("open", "claimed"):
            conn.close()
            raise UiError(f"Work package {wp_id!r} is already {row['state']!r}")
        tok = secrets.token_hex(6)
        conn.execute(
            "UPDATE work_packages SET state = 'claimed', claim_owner = ?, claim_token = ?, updated_at = ? WHERE id = ?",
            (owner, tok, ts, wp_id),
        )
        conn.commit()
        conn.close()
        return {"run_id": rid, "id": wp_id, "state": "claimed", "owner": owner, "token": tok}

    if action in ("done", "skip"):
        if not note.strip():
            conn.close()
            raise UiError(f"`wp {action}` requires a non-empty --note recording verification or reason")
        if row["state"] == "claimed" and token and (row["claim_owner"] != owner or row["claim_token"] != token):
            conn.close()
            raise UiError(f"Work package {wp_id!r} claim token/owner mismatch")
        new_st = "done" if action == "done" else "skipped"
        conn.execute(
            "UPDATE work_packages SET state = ?, commit_sha = ?, note = ?, claim_owner = NULL, claim_token = NULL, updated_at = ? WHERE id = ?",
            (new_st, commit_sha.strip() or None, note.strip(), ts, wp_id),
        )
        conn.commit()
        conn.close()
        return {"run_id": rid, "id": wp_id, "state": new_st, "commit_sha": commit_sha.strip() or None}

    conn.close()
    raise UiError(f"Unknown work-package action {action!r}")


# ---- Throwaway-Branch Living Example Worktree (`ui spike`) ----------------------------------------------------

def _git_toplevel(root: Path) -> Path:
    proc = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--show-toplevel"],
        text=True,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        raise UiError(f"{root} is not inside a Git repository; `ui spike` requires Git worktree support.")
    return Path(proc.stdout.strip()).resolve()


def spike_init(
    root: Path,
    run_id: str | None = None,
    sections: list[str] | None = None,
    sync_dirty: bool = True,
    branch_name: str | None = None,
) -> dict:
    """Create an isolated throwaway Git worktree & branch for building a living vertical-slice UI example without touching main."""
    root = root.resolve()
    rid = resolve_active_run_id(root, run_id)
    git_top = _git_toplevel(root)
    rel_sub = root.relative_to(git_top)

    slug_rid = "".join(ch if (ch.isalnum() or ch in "-_") else "-" for ch in rid)[:48]
    branch = branch_name or f"ui/spike-{slug_rid}"
    wt_git_root = spikes_dir(root) / rid
    wt_app_dir = (wt_git_root / rel_sub).resolve()

    if wt_git_root.exists():
        return spike_status(root, rid)

    wt_git_root.parent.mkdir(parents=True, exist_ok=True)
    # Remove stale branch ref if left over from an unlinked directory
    subprocess.run(["git", "-C", str(git_top), "branch", "-D", branch], capture_output=True, text=True, check=False)
    add_proc = subprocess.run(
        ["git", "-C", str(git_top), "worktree", "add", "-b", branch, str(wt_git_root), "HEAD"],
        text=True,
        capture_output=True,
        check=False,
    )
    if add_proc.returncode != 0:
        raise UiError(f"Failed creating throwaway spike worktree: {add_proc.stderr.strip()}")

    synced_files = 0
    if sync_dirty:
        rel_arg = str(rel_sub) if str(rel_sub) != "." else "."
        st_proc = subprocess.run(
            ["git", "-C", str(git_top), "status", "--porcelain", "-z", "--untracked-files=all", "--", rel_arg],
            capture_output=True,
            check=False,
        )
        entries = [e for e in st_proc.stdout.split(b"\x00") if e]
        idx = 0
        while idx < len(entries):
            entry = entries[idx].decode("utf-8", errors="replace")
            xy = entry[:2]
            rel_path = entry[3:]
            if "R" in xy or "C" in xy:
                idx += 1
                if idx < len(entries):
                    rel_path = entries[idx].decode("utf-8", errors="replace")
            idx += 1
            if "/.ui-review/" in f"/{rel_path}/" or rel_path.startswith(".ui-review/"):
                continue
            src = git_top / rel_path
            dst = wt_git_root / rel_path
            if "D" in xy and not src.exists():
                if dst.is_file() or dst.is_symlink():
                    dst.unlink()
            elif src.is_file():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                synced_files += 1

    meta = {
        "run_id": rid,
        "active": True,
        "branch": branch,
        "worktree_root": str(wt_git_root),
        "app_dir": str(wt_app_dir),
        "sections": sections or [],
        "synced_dirty_files": synced_files,
        "created_at": now_iso(),
    }
    meta_path = work_dir(root) / rid / "spike.json"
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    meta_path.write_text(json.dumps(meta, indent=2) + "\n")
    return meta


def spike_status(root: Path, run_id: str | None = None, allow_missing: bool = False) -> dict:
    root = root.resolve()
    try:
        rid = resolve_active_run_id(root, run_id)
    except UiError:
        if allow_missing:
            return {"active": False}
        raise
    meta_path = work_dir(root) / rid / "spike.json"
    if not meta_path.is_file():
        return {"run_id": rid, "active": False}
    meta = json.loads(meta_path.read_text())
    wt_root = Path(meta["worktree_root"])
    if not wt_root.is_dir():
        meta["active"] = False
        return meta

    st_proc = subprocess.run(
        ["git", "-C", str(wt_root), "status", "--short"],
        text=True,
        capture_output=True,
        check=False,
    )
    log_proc = subprocess.run(
        ["git", "-C", str(wt_root), "log", "HEAD", "-n", "5", "--oneline"],
        text=True,
        capture_output=True,
        check=False,
    )
    meta["active"] = True
    meta["changed_files"] = [ln.strip() for ln in st_proc.stdout.splitlines() if ln.strip()][:30]
    meta["recent_commits"] = [ln.strip() for ln in log_proc.stdout.splitlines() if ln.strip()]
    return meta


def _unlink_symlinks_under(directory: Path) -> None:
    """Unlink any symlinked files or directories inside a spike worktree before removal so symlink targets stay untouched."""
    if directory.is_symlink():
        directory.unlink()
        return
    for cur_root, dirs, files in os.walk(directory, followlinks=False):
        cur_path = Path(cur_root)
        for d in list(dirs):
            p = cur_path / d
            if p.is_symlink():
                p.unlink()
                dirs.remove(d)
        for f in files:
            p = cur_path / f
            if p.is_symlink():
                p.unlink()


def spike_drop(root: Path, run_id: str | None = None) -> dict:
    """Remove the throwaway spike worktree and delete its temporary branch without touching the main checkout."""
    root = root.resolve()
    rid = resolve_active_run_id(root, run_id)
    git_top = _git_toplevel(root)
    meta_path = work_dir(root) / rid / "spike.json"
    if not meta_path.is_file():
        return {"run_id": rid, "dropped": False, "reason": "No spike recorded for run"}
    meta = json.loads(meta_path.read_text())
    wt_root = Path(meta["worktree_root"])
    branch = meta["branch"]

    if wt_root.exists() or wt_root.is_symlink():
        _unlink_symlinks_under(wt_root)
        subprocess.run(["git", "-C", str(git_top), "worktree", "remove", "--force", str(wt_root)], capture_output=True, text=True, check=False)
        if wt_root.exists():
            shutil.rmtree(wt_root, ignore_errors=True)
        subprocess.run(["git", "-C", str(git_top), "worktree", "prune"], capture_output=True, text=True, check=False)
    subprocess.run(["git", "-C", str(git_top), "branch", "-D", branch], capture_output=True, text=True, check=False)
    meta["active"] = False
    meta["dropped_at"] = now_iso()
    meta_path.write_text(json.dumps(meta, indent=2) + "\n")
    return {"run_id": rid, "dropped": True, "branch_deleted": branch}


# ---- Issue lifecycle commands ---------------------------------------------------------------------------------

def issues_stats(root: Path, run_id: str | None = None) -> dict:
    rid, db_path = resolve_run_db(root, run_id)
    if not db_path.is_file():
        return {"run_id": rid, "total": 0, "by_state": {}, "open_by_severity": {}, "open_by_kind": {}, "open_by_track": {}}
    conn = open_db(db_path)
    _expire_stale_claims(conn)
    by_state = {r["state"]: r["n"] for r in conn.execute("SELECT state, count(*) AS n FROM issues GROUP BY state")}
    by_sev = {r["severity"]: r["n"] for r in conn.execute("SELECT severity, count(*) AS n FROM issues WHERE state IN ('open','claimed','deferred') GROUP BY severity")}
    by_kind = {r["kind"]: r["n"] for r in conn.execute("SELECT kind, count(*) AS n FROM issues WHERE state IN ('open','claimed','deferred') GROUP BY kind")}
    by_track = {r["track"]: r["n"] for r in conn.execute("SELECT track, count(*) AS n FROM issues WHERE state IN ('open','claimed','deferred') GROUP BY track")}
    total = sum(by_state.values())
    conn.close()
    return {"run_id": rid, "total": total, "by_state": by_state, "open_by_severity": by_sev, "open_by_kind": by_kind, "open_by_track": by_track}


def issues_list(
    root: Path,
    run_id: str | None = None,
    state: str = "open",
    severity: str | None = None,
    kind: str | None = None,
    track: str | None = None,
    wp_id: str | None = None,
    surface: str | None = None,
    owner: str | None = None,
    limit: int = 25,
) -> dict:
    rid, db_path = resolve_run_db(root, run_id)
    if not db_path.is_file():
        return {"run_id": rid, "issues": []}
    conn = open_db(db_path)
    _expire_stale_claims(conn)
    clauses, params = [], []
    if state != "all":
        clauses.append("state = ?")
        params.append(state)
    if severity:
        clauses.append("severity = ?")
        params.append(severity)
    if kind:
        clauses.append("kind = ?")
        params.append(kind)
    if track:
        clauses.append("track = ?")
        params.append(track)
    if wp_id:
        clauses.append("wp_id = ?")
        params.append(wp_id)
    if surface:
        clauses.append("surface LIKE ?")
        params.append(f"%{surface}%")
    if owner:
        clauses.append("claim_owner = ?")
        params.append(owner)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    order = "CASE severity WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END, id"
    rows = conn.execute(f"SELECT * FROM issues {where} ORDER BY {order} LIMIT ?", (*params, limit)).fetchall()
    conn.close()
    return {"run_id": rid, "issues": [dict(r) for r in rows]}


def issues_show(root: Path, issue_id: str, run_id: str | None = None) -> dict:
    rid, db_path = resolve_run_db(root, run_id)
    if not db_path.is_file():
        raise UiError(f"No issue queue found for {rid!r}")
    conn = open_db(db_path)
    _expire_stale_claims(conn)
    row = conn.execute("SELECT * FROM issues WHERE id = ?", (issue_id,)).fetchone()
    if not row:
        conn.close()
        raise UiError(f"Issue {issue_id!r} not found in run {rid!r}")
    hist = [dict(h) for h in conn.execute("SELECT actor, action, note, at FROM history WHERE issue_id = ? ORDER BY seq", (issue_id,))]
    conn.close()
    out = dict(row)
    out["history"] = hist
    return out


def issues_add(
    root: Path,
    title: str,
    surface: str = "general",
    severity: str = "medium",
    kind: str = "build",
    track: str | None = None,
    wp_id: str | None = None,
    user_impact: str = "",
    evidence: str = "",
    evidence_method: str = "seen",
    root_cause: str = "",
    proposed_fix: str = "",
    owner: str = "manual",
    run_id: str | None = None,
) -> dict:
    if severity not in SEVERITIES:
        raise UiError(f"--severity must be one of {', '.join(SEVERITIES)}. Received: {severity}")
    if kind not in KINDS:
        raise UiError(f"--kind must be one of {', '.join(KINDS)}. Received: {kind}")
    final_track = _infer_track(track, kind, severity)
    rid, db_path = resolve_run_db(root, run_id)
    conn = open_db(db_path)
    existing = conn.execute("SELECT id, state FROM issues WHERE title = ? AND surface = ?", (title.strip(), surface.strip())).fetchone()
    if existing:
        conn.close()
        return {"run_id": rid, "id": existing["id"], "state": existing["state"], "deduplicated": True}
    iid = _next_issue_id(conn)
    ts = now_iso()
    conn.execute(
        """INSERT INTO issues (
            id, run_id, assignment, title, severity, kind, track, wp_id, surface, user_impact,
            evidence, evidence_method, root_cause, proposed_fix, state, created_at, updated_at
        ) VALUES (?, ?, 'manual', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?)""",
        (iid, rid, title.strip(), severity, kind, final_track, wp_id, surface.strip(), user_impact or title.strip(), evidence, evidence_method, root_cause, proposed_fix, ts, ts),
    )
    conn.execute("INSERT INTO history (issue_id, actor, action, note, at) VALUES (?, ?, 'added', ?, ?)", (iid, owner, evidence or title.strip(), ts))
    conn.commit()
    conn.close()
    return {"run_id": rid, "id": iid, "track": final_track, "state": "open", "deduplicated": False}


def issues_claim(
    root: Path,
    owner: str,
    issue_id: str | None = None,
    track: str | None = None,
    wp_id: str | None = None,
    minutes: int = 30,
    limit: int = 1,
    run_id: str | None = None,
) -> dict:
    rid, db_path = resolve_run_db(root, run_id)
    if not db_path.is_file():
        raise UiError(f"No issue queue found for {rid!r}")
    conn = open_db(db_path)
    _expire_stale_claims(conn)
    if issue_id:
        rows = conn.execute("SELECT * FROM issues WHERE id = ?", (issue_id,)).fetchall()
        if not rows:
            conn.close()
            raise UiError(f"Issue {issue_id!r} not found in {rid!r}")
        if rows[0]["state"] != "open":
            conn.close()
            raise UiError(f"Issue {issue_id!r} is currently {rows[0]['state']!r} (owner: {rows[0]['claim_owner']})")
    else:
        clauses, params = ["state = 'open'"], []
        if track:
            clauses.append("track = ?")
            params.append(track)
        if wp_id:
            clauses.append("wp_id = ?")
            params.append(wp_id)
        order = "CASE severity WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END, id"
        rows = conn.execute(f"SELECT * FROM issues WHERE {' AND '.join(clauses)} ORDER BY {order} LIMIT ?", (*params, limit)).fetchall()

    exp = (dt.datetime.now(dt.UTC) + dt.timedelta(minutes=max(1, minutes))).replace(microsecond=0).isoformat()
    ts = now_iso()
    claimed: list[dict] = []
    for r in rows:
        tok = secrets.token_hex(6)
        conn.execute(
            "UPDATE issues SET state = 'claimed', claim_owner = ?, claim_token = ?, claim_expires_at = ?, updated_at = ? WHERE id = ?",
            (owner, tok, exp, ts, r["id"]),
        )
        conn.execute("INSERT INTO history (issue_id, actor, action, note, at) VALUES (?, ?, 'claimed', ?, ?)", (r["id"], owner, f"Expires {exp}", ts))
        claimed.append({
            "id": r["id"],
            "title": r["title"],
            "severity": r["severity"],
            "kind": r["kind"],
            "track": r["track"],
            "wp_id": r["wp_id"],
            "surface": r["surface"],
            "token": tok,
            "expires_at": exp,
        })
    conn.commit()
    conn.close()
    return {"run_id": rid, "claimed": claimed}


def _verify_claim(conn: sqlite3.Connection, issue_id: str, owner: str, token: str | None) -> sqlite3.Row:
    _expire_stale_claims(conn)
    row = conn.execute("SELECT * FROM issues WHERE id = ?", (issue_id,)).fetchone()
    if not row:
        raise UiError(f"Issue {issue_id!r} does not exist")
    token_mismatch = token is not None and row["claim_token"] != token
    if row["state"] != "claimed" or row["claim_owner"] != owner or token_mismatch:
        raise UiError(
            f"Issue {issue_id!r} is not claimed by {owner!r}{' with that token' if token is not None else ''} "
            f"(current state: {row['state']!r}, owner: {row['claim_owner']!r}). Claim it first."
        )
    return row


def issues_transition(
    root: Path,
    issue_id: str,
    action: str,
    owner: str,
    token: str | None = None,
    note: str = "",
    target_id: str | None = None,
    run_id: str | None = None,
) -> dict:
    rid, db_path = resolve_run_db(root, run_id)
    if not db_path.is_file():
        raise UiError(f"No issue queue found for {rid!r}")
    if action in ("fix", "dismissed", "deferred", "duplicate", "reopen") and not note.strip():
        raise UiError(f"`{action}` requires a non-empty --note recording evidence or reason.")

    conn = open_db(db_path)
    ts = now_iso()

    if action == "reopen":
        row = conn.execute("SELECT * FROM issues WHERE id = ?", (issue_id,)).fetchone()
        if not row:
            conn.close()
            raise UiError(f"Issue {issue_id!r} does not exist")
        conn.execute(
            "UPDATE issues SET state = 'open', primary_id = NULL, claim_owner = NULL, claim_token = NULL, claim_expires_at = NULL, resolution_note = ?, updated_at = ? WHERE id = ?",
            (note.strip(), ts, issue_id),
        )
        conn.execute("INSERT INTO history (issue_id, actor, action, note, at) VALUES (?, ?, 'reopened', ?, ?)", (issue_id, owner, note.strip(), ts))
        conn.commit()
        conn.close()
        return {"run_id": rid, "id": issue_id, "state": "open"}

    _verify_claim(conn, issue_id, owner, token)

    if action == "release":
        new_state = "open"
    elif action == "fix":
        new_state = "fixed"
    elif action == "duplicate":
        if not target_id or target_id == issue_id:
            conn.close()
            raise UiError("--of must name a distinct primary issue ID")
        prim = conn.execute("SELECT id FROM issues WHERE id = ?", (target_id,)).fetchone()
        if not prim:
            conn.close()
            raise UiError(f"Primary issue {target_id!r} not found")
        new_state = "merged"
    elif action in ("dismissed", "deferred"):
        new_state = action
    else:
        conn.close()
        raise UiError(f"Unknown issue transition {action!r}")

    conn.execute(
        """UPDATE issues
           SET state = ?, primary_id = ?, claim_owner = NULL, claim_token = NULL, claim_expires_at = NULL,
               resolution_note = ?, updated_at = ?
           WHERE id = ?""",
        (new_state, target_id if action == "duplicate" else None, note.strip() or None, ts, issue_id),
    )
    conn.execute("INSERT INTO history (issue_id, actor, action, note, at) VALUES (?, ?, ?, ?, ?)", (issue_id, owner, new_state, note.strip(), ts))
    conn.commit()
    conn.close()
    return {"run_id": rid, "id": issue_id, "state": new_state, "primary_id": target_id}


def issues_check(root: Path, run_id: str | None = None, track: str | None = None, wp_id: str | None = None) -> dict:
    """Exit check: passes when planned assignments are collected and selected track/WP issues have zero open/claimed/deferred items."""
    rid, db_path = resolve_run_db(root, run_id)
    missing_assignments: list[str] = []
    plan_file = work_dir(root) / rid / "plan.json"
    if plan_file.is_file() and not track and not wp_id:
        plan = json.loads(plan_file.read_text())
        for item in plan.get("assignments", []):
            if not Path(item["findings_file"]).is_file():
                missing_assignments.append(item["id"])

    remaining = {"open": 0, "claimed": 0, "deferred": 0}
    if db_path.is_file():
        conn = open_db(db_path)
        _expire_stale_claims(conn)
        clauses, params = ["state IN ('open','claimed','deferred')"], []
        if track:
            clauses.append("track = ?")
            params.append(track)
        if wp_id:
            clauses.append("wp_id = ?")
            params.append(wp_id)
        for r in conn.execute(f"SELECT state, count(*) AS n FROM issues WHERE {' AND '.join(clauses)} GROUP BY state", tuple(params)):
            remaining[r["state"]] = r["n"]
        conn.close()

    ok = not missing_assignments and sum(remaining.values()) == 0
    return {"run_id": rid, "ok": ok, "track": track, "wp_id": wp_id, "missing_assignments": missing_assignments, "remaining": remaining}


# ---- Reporting, Recording, History & Diff ---------------------------------------------------------------------

def _human_surface_label(plan: dict, surface_id: str) -> str:
    info = plan.get("selected_surfaces", {}).get(surface_id)
    if info and info.get("label"):
        lbl = str(info["label"]).split("(`")[0].strip()
        return lbl
    clean = surface_id
    for pfx in ("map:", "route:", "dom:", "page:", "overlay:", "cli:"):
        clean = clean.removeprefix(pfx)
    return clean.replace("-", " ").strip().title() or surface_id


def _html_escape(s: str) -> str:
    return (
        str(s)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _write_visual_html_report(
    html_path: Path,
    run_id: str,
    plan: dict,
    lead_data: dict,
    issues: list[dict],
    wps: list[dict],
    rebuild_rec: bool,
    spike_info: dict,
) -> None:
    """Write a clean, editorial, self-contained HTML UX/UI review brief (.ui-review/runs/<run>.html)."""
    verdict = _html_escape(lead_data.get("verdict") or "Review complete.")
    rebuild_reason = _html_escape(lead_data.get("rebuild_reason") or "")
    rec_badge = "Full Rebuild Recommended" if rebuild_rec else "Targeted Polish & Modules Recommended"
    rec_class = "badge-rebuild" if rebuild_rec else "badge-polish"

    track_meta = [
        ("surgical", "Option 1 · Quick Polish", "Keep the current layout and fix high-friction rough edges, unclear labels and missing shortcuts."),
        ("module", "Option 2 · Upgrade Core Tools", "Drop in cohesive shared working instruments for comparison, iteration and input assembly."),
        ("rebuild", "Option 3 · Full Studio Rebuild", "Re-architect the shell, visual design system and workflows—starting with 1–2 live example screens on a throwaway branch."),
    ]
    option_cards = []
    for trk, heading, desc in track_meta:
        trk_wps = [w for w in wps if w["track"] == trk]
        trk_issues = [i for i in issues if i.get("track") == trk]
        if not trk_wps and not trk_issues:
            continue
        wp_items = "".join(
            f"<li><strong>{_html_escape(w['title'])}</strong> — {_html_escape(w['summary'])}</li>"
            for w in trk_wps
        )
        option_cards.append(
            f"""<section class="card track-card">
              <div class="kicker">{_html_escape(heading)}</div>
              <p class="muted">{_html_escape(desc)}</p>
              <ul>{wp_items}</ul>
            </section>"""
        )

    finding_cards = []
    for idx, item in enumerate(issues, 1):
        surf = _html_escape(_human_surface_label(plan, item["surface"]))
        sev = _html_escape(item["severity"])
        trk = _html_escape({"surgical": "Quick Polish", "module": "Core Tool", "rebuild": "Rebuild"}.get(item.get("track", "surgical"), "Polish"))
        finding_cards.append(
            f"""<article class="finding" data-track="{_html_escape(item.get('track', 'surgical'))}">
              <div class="finding-head">
                <span class="pill sev-{sev}">{sev}</span>
                <span class="pill">{trk}</span>
                <span class="surf">{surf}</span>
              </div>
              <h3>{idx}. {_html_escape(item['title'])}</h3>
              <div class="two-col">
                <div>
                  <div class="sub-kicker">What happens today</div>
                  <p>{_html_escape(item['user_impact'])}</p>
                </div>
                <div>
                  <div class="sub-kicker">What changes</div>
                  <p>{_html_escape(item['proposed_fix'] or 'See work package plan.')}</p>
                </div>
              </div>
            </article>"""
        )

    preserve_items = "".join(f"<li>{_html_escape(p)}</li>" for p in lead_data.get("preserve", []))
    question_items = "".join(f"<li>{_html_escape(q)}</li>" for q in lead_data.get("human_questions", []))
    appendix_rows = "".join(
        f"<tr><td><code>{_html_escape(i['id'])}</code></td><td><code>{_html_escape(i.get('wp_id') or '-')}</code></td>"
        f"<td>{_html_escape(i['track'])}</td><td>{_html_escape(i['severity'])}</td>"
        f"<td>{_html_escape(i['title'])}</td><td><code>{_html_escape(i['evidence'][:70])}</code></td></tr>"
        for i in issues
    )

    html = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>UX &amp; UI Design Review — {_html_escape(run_id)}</title>
  <style>
    :root {{
      color-scheme: light dark;
      --bg: light-dark(#f7f7f5, #111214);
      --surface: light-dark(#ffffff, #181a1f);
      --surface-2: light-dark(#f0f0ec, #20232a);
      --ink: light-dark(#16171a, #f2f3f5);
      --muted: light-dark(#5c606a, #9da3ae);
      --line: light-dark(#e3e3de, #2a2e37);
      --accent: light-dark(#0f766e, #5eead4);
      --warn-bg: light-dark(#fef3c7, #3a2a10);
      --warn-ink: light-dark(#92400e, #fcd34d);
      --crit-bg: light-dark(#fee2e2, #3b181c);
      --crit-ink: light-dark(#991b1b, #fca5a5);
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0; padding: 40px 24px 72px; background: var(--bg); color: var(--ink);
      font: 15px/1.6 -apple-system, BlinkMacSystemFont, "Inter", system-ui, sans-serif;
    }}
    .wrap {{ max-width: 980px; margin: 0 auto; }}
    header {{ padding-bottom: 24px; border-bottom: 1px solid var(--line); margin-bottom: 28px; }}
    .eyebrow {{ font-size: 12px; text-transform: uppercase; letter-spacing: 0.08em; color: var(--muted); font-weight: 600; }}
    h1 {{ font-size: 28px; line-height: 1.25; margin: 8px 0 12px; letter-spacing: -0.02em; }}
    h2 {{ font-size: 20px; margin: 36px 0 14px; letter-spacing: -0.01em; }}
    h3 {{ font-size: 17px; margin: 8px 0 12px; }}
    p {{ margin: 0 0 12px; }}
    .muted {{ color: var(--muted); }}
    .badge-rebuild, .badge-polish {{
      display: inline-block; padding: 4px 10px; border-radius: 999px; font-size: 12px; font-weight: 600;
    }}
    .badge-rebuild {{ background: var(--warn-bg); color: var(--warn-ink); }}
    .badge-polish {{ background: var(--surface-2); color: var(--accent); }}
    .hero-box {{ background: var(--surface); border: 1px solid var(--line); border-radius: 14px; padding: 22px 24px; }}
    .callout {{ margin-top: 14px; padding: 14px 16px; background: var(--surface-2); border-radius: 10px; font-size: 14px; }}
    .grid-3 {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(270px, 1fr)); gap: 16px; }}
    .card {{ background: var(--surface); border: 1px solid var(--line); border-radius: 12px; padding: 18px 20px; }}
    .kicker {{ font-size: 13px; font-weight: 700; color: var(--accent); margin-bottom: 6px; }}
    .sub-kicker {{ font-size: 12px; font-weight: 600; text-transform: uppercase; letter-spacing: 0.05em; color: var(--muted); margin-bottom: 4px; }}
    .card ul {{ margin: 10px 0 0; padding-left: 18px; font-size: 14px; }}
    .card li {{ margin-bottom: 8px; }}
    .filters {{ display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 14px; }}
    .filter-btn {{
      border: 1px solid var(--line); background: var(--surface); color: var(--ink);
      padding: 6px 12px; border-radius: 999px; font-size: 13px; cursor: pointer;
    }}
    .filter-btn.active {{ border-color: var(--accent); color: var(--accent); font-weight: 600; }}
    .finding {{ background: var(--surface); border: 1px solid var(--line); border-radius: 12px; padding: 18px 20px; margin-bottom: 14px; }}
    .finding-head {{ display: flex; align-items: center; gap: 8px; flex-wrap: wrap; font-size: 12px; }}
    .pill {{ padding: 2px 9px; border-radius: 999px; background: var(--surface-2); font-weight: 600; text-transform: capitalize; }}
    .sev-critical {{ background: var(--crit-bg); color: var(--crit-ink); }}
    .sev-high {{ background: var(--warn-bg); color: var(--warn-ink); }}
    .surf {{ color: var(--muted); }}
    .two-col {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 16px; margin-top: 8px; font-size: 14px; }}
    details {{ margin-top: 32px; background: var(--surface); border: 1px solid var(--line); border-radius: 12px; padding: 14px 18px; }}
    summary {{ cursor: pointer; font-weight: 600; color: var(--muted); font-size: 14px; }}
    table {{ width: 100%; border-collapse: collapse; margin-top: 12px; font-size: 13px; }}
    th, td {{ text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--line); vertical-align: top; }}
    code {{ font-size: 12px; background: var(--surface-2); padding: 2px 5px; border-radius: 4px; }}
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <div class="eyebrow">UX &amp; UI Design Critique · Commit {_html_escape(plan['commit'])}</div>
      <h1>Interface Review &amp; Redesign Plan</h1>
      <span class="{rec_class}">{rec_badge}</span>
    </header>

    <section class="hero-box">
      <div class="sub-kicker">The Bottom Line</div>
      <p>{verdict}</p>
      {f'<div class="callout"><strong>Why a rebuild pays off:</strong> {rebuild_reason}</div>' if rebuild_reason else ''}
    </section>

    <h2>Choose How Much to Take</h2>
    <div class="grid-3">{''.join(option_cards)}</div>

    <h2>Where the Experience Breaks Today ({len(issues)})</h2>
    <div class="filters">
      <button class="filter-btn active" onclick="filterTrack('all', this)">All ({len(issues)})</button>
      <button class="filter-btn" onclick="filterTrack('surgical', this)">Quick Polish</button>
      <button class="filter-btn" onclick="filterTrack('module', this)">Core Tools</button>
      <button class="filter-btn" onclick="filterTrack('rebuild', this)">Full Rebuild</button>
    </div>
    <div id="findingsList">{''.join(finding_cards)}</div>

    {f'<h2>What Already Works &amp; Stays</h2><div class="card"><ul>{preserve_items}</ul></div>' if preserve_items else ''}
    {f'<h2>Questions for Your Eyes</h2><div class="card"><ul>{question_items}</ul></div>' if question_items else ''}

    <details>
      <summary>Builder Reference Appendix (Work-Package &amp; SQLite Issue IDs)</summary>
      <table>
        <thead><tr><th>ID</th><th>WP</th><th>Track</th><th>Severity</th><th>Finding</th><th>Source</th></tr></thead>
        <tbody>{appendix_rows}</tbody>
      </table>
    </details>
  </div>
  <script>
    function filterTrack(track, btn) {{
      document.querySelectorAll('.filter-btn').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      document.querySelectorAll('.finding').forEach(el => {{
        el.style.display = (track === 'all' || el.dataset.track === track) ? '' : 'none';
      }});
    }}
  </script>
</body>
</html>
"""
    html_path.write_text(html)


def write_report(root: Path, run_id: str) -> dict:
    rdir = work_dir(root) / run_id
    plan_file = rdir / "plan.json"
    if not plan_file.is_file():
        raise UiError(f"Unknown run ID {run_id!r}")
    plan = json.loads(plan_file.read_text())
    collected = collect_run(root, run_id)

    lead_data: dict = {}
    lead_file = rdir / "findings" / "lead-overview.json"
    if lead_file.is_file():
        try:
            lead_data = json.loads(lead_file.read_text())
        except ValueError:
            lead_data = {}

    conn = open_db(rdir / "issues.sqlite")
    order = "CASE severity WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END, id"
    issues = [dict(r) for r in conn.execute(f"SELECT * FROM issues WHERE state != 'merged' ORDER BY {order}")]
    wps = [dict(r) for r in conn.execute("SELECT * FROM work_packages ORDER BY seq")]
    conn.close()

    spike_info = spike_status(root, run_id, allow_missing=True)
    runs_dir(root).mkdir(parents=True, exist_ok=True)
    report_path = runs_dir(root) / f"{run_id}.md"
    html_report_path = runs_dir(root) / f"{run_id}.html"

    design_cnt = sum(1 for i in issues if i["kind"] == "design")
    build_cnt = sum(1 for i in issues if i["kind"] == "build")
    by_track_cnt = {t: sum(1 for i in issues if i.get("track") == t) for t in TRACKS}
    rebuild_rec = lead_data.get("rebuild_recommended")
    if rebuild_rec is None:
        rebuild_rec = by_track_cnt["rebuild"] > 0

    lines = [
        "# UX & UI Design Review",
        "",
        f"**Recommendation:** {'Full Studio Rebuild (starting with 1–2 live example screens on a throwaway branch)' if rebuild_rec else 'Targeted Polish & Shared Tool Upgrades in Current Layout'}",
        "",
        "## 1. The Bottom Line",
        "",
        lead_data.get("verdict") or "_Overall verdict on user experience, working instruments and whether design or build holds it back most._",
        "",
    ]
    if lead_data.get("rebuild_reason"):
        lines.extend([f"> **Why a rebuild pays off:** {lead_data['rebuild_reason']}", ""])

    if lead_data.get("preserve"):
        lines.extend(["### What Already Works & Should Stay", ""])
        for p in lead_data["preserve"]:
            lines.append(f"- {p}")
        lines.append("")

    if spike_info.get("active"):
        lines.extend([
            "## Living Example on Throwaway Branch",
            "",
            f"- **Branch:** `{spike_info['branch']}` (main checkout untouched)",
            f"- **Worktree app path:** `{spike_info['app_dir']}`",
            f"- **Example screens:** {', '.join(spike_info.get('sections') or lead_data.get('spike_sections') or ['Representative vertical slice'])}",
            "",
        ])

    lines.extend([
        "## 2. Three Ways to Proceed (Take Part of It or All of It)",
        "",
    ])
    friendly_tracks = {
        "surgical": "Option 1 — Quick Polish (Keep Current Layout)",
        "module": "Option 2 — Upgrade Core Working Tools",
        "rebuild": "Option 3 — Full Architectural & Design-System Rebuild",
    }
    for trk in TRACKS:
        trk_wps = [w for w in wps if w["track"] == trk]
        trk_issues = [i for i in issues if i.get("track") == trk]
        if not trk_wps and not trk_issues:
            continue
        lines.append(f"### {friendly_tracks[trk]}")
        lines.append("")
        for w in trk_wps:
            lines.append(f"- **{w['title']}** — {w['summary']}")
        lines.append("")

    lines.extend(["## 3. Where the Experience Breaks Today", ""])
    if not issues:
        lines.append("No user-facing defects or design gaps found.")
    for idx, item in enumerate(issues, 1):
        human_surf = _human_surface_label(plan, item["surface"])
        lines.extend([
            f"### {idx}. {item['title']}",
            f"*{human_surf} · {item['severity'].capitalize()} impact*",
            "",
            f"- **What happens today:** {item['user_impact']}",
            f"- **What changes:** {item['proposed_fix'] or 'Resolved by the corresponding work package above.'}",
            "",
        ])

    if lead_data.get("bar"):
        lines.extend(["## 4. Design Bar & Genre Benchmarks", ""])
        for b in lead_data["bar"]:
            lines.append(f"- {b}")
        lines.append("")

    if lead_data.get("human_questions"):
        lines.extend(["## 5. Questions for Your Eyes", ""])
        for q in lead_data["human_questions"]:
            lines.append(f"- {q}")
        lines.append("")

    lines.extend([
        "---",
        "",
        "## Appendix: Builder & CLI Reference",
        "",
        f"- **Run ID:** `{run_id}` · **Commit:** `{plan['commit']}` · **Surfaces covered:** {len(collected['covered_surfaces'])}/{len(plan['selected_surfaces'])}",
        f"- **Counts:** {len(issues)} findings ({design_cnt} design, {build_cnt} build) · {len(wps)} work packages",
        f"- **Limits:** {lead_data.get('limits') or 'n/a'}",
        "",
        "| Issue | WP | Track | Severity | Summary | Evidence |",
        "|---|---|---|---|---|---|",
    ])
    for item in issues:
        ev = (item["evidence"] or "n/a").replace("|", "/")[:80]
        lines.append(
            f"| `{item['id']}` | `{item.get('wp_id') or '-'}` | `{item.get('track', 'surgical')}` | "
            f"{item['severity']} | {item['title']} | {ev} |"
        )

    report_path.write_text("\n".join(lines) + "\n")
    _write_visual_html_report(html_report_path, run_id, plan, lead_data, issues, wps, bool(rebuild_rec), spike_info)
    update_progress(root, run_id, phase="reported", note=f"Report written to {report_path.name} and {html_report_path.name}")
    return {
        "run_id": run_id,
        "report": str(report_path),
        "html_report": str(html_report_path),
        "rebuild_recommended": bool(rebuild_rec),
        "findings": len(issues),
        "by_track": by_track_cnt,
        "work_packages": len(wps),
        "design_findings": design_cnt,
        "build_findings": build_cnt,
    }


def record_run(root: Path, run_id: str) -> dict:
    rdir = work_dir(root) / run_id
    plan_file = rdir / "plan.json"
    if not plan_file.is_file():
        raise UiError(f"Unknown run ID {run_id!r}")
    plan = json.loads(plan_file.read_text())
    collected = collect_run(root, run_id)

    covered_set = set(collected["covered_surfaces"])
    recorded_surfaces = {
        sid: info
        for sid, info in plan["selected_surfaces"].items()
        if sid in covered_set
    }

    spike_info = spike_status(root, run_id, allow_missing=True)
    runs_dir(root).mkdir(parents=True, exist_ok=True)
    rec = {
        "run_id": run_id,
        "recorded_at": now_iso(),
        "commit": plan["commit"],
        "depth": plan["depth"],
        "scope": plan["scope"],
        "mediums": plan["mediums"],
        "total_issues": collected["total_issues"],
        "total_work_packages": collected["total_work_packages"],
        "spike_branch": spike_info.get("branch") if spike_info.get("active") else None,
        "surfaces": recorded_surfaces,
        "uncovered_surfaces": collected["uncovered_surfaces"],
        "shared_hashes": plan.get("shared_hashes", {}),
        "report": f".ui-review/runs/{run_id}.md",
    }
    rec_path = runs_dir(root) / f"{run_id}.json"
    rec_path.write_text(json.dumps(rec, indent=2) + "\n")
    _write_index(root)
    update_progress(root, run_id, phase="recorded", note="Coverage recorded")
    return {"run_id": run_id, "record": str(rec_path), "covered_surfaces": len(recorded_surfaces)}


def _write_index(root: Path) -> None:
    records = load_records(root)
    idx_path = review_dir(root) / "README.md"
    idx_path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# UI Review History",
        "",
        "| Run ID | Date | Commit | Depth | Surfaces | Findings | WPs | Spike Branch | Report |",
        "|---|---|---|---|---:|---:|---:|---|---|",
    ]
    for r in reversed(records[-15:]):
        rid = r["run_id"]
        lines.append(
            f"| `{rid}` | {r.get('recorded_at', '')[:10]} | `{r.get('commit', '')}` | `{r.get('depth', '')}` | "
            f"{len(r.get('surfaces', {}))} | {r.get('total_issues', 0)} | {r.get('total_work_packages', 0)} | "
            f"`{r.get('spike_branch') or '-'}` | [{rid}.md](runs/{rid}.md) |"
        )
    idx_path.write_text("\n".join(lines) + "\n")


def history_summary(root: Path) -> dict:
    records = load_records(root)
    active_plans = []
    wdir = work_dir(root)
    if wdir.is_dir():
        for pf in sorted(wdir.glob("*/plan.json")):
            try:
                p = json.loads(pf.read_text())
                rid = p["run_id"]
                prog_file = pf.parent / "progress.json"
                prog = json.loads(prog_file.read_text()) if prog_file.is_file() else {}
                active_plans.append({
                    "run_id": rid,
                    "commit": p["commit"],
                    "depth": p["depth"],
                    "phase": prog.get("phase", "planned"),
                    "paused": prog.get("paused", False),
                    "assignments_completed": prog.get("assignments_completed", 0),
                    "assignments": len(p["assignments"]),
                })
            except ValueError:
                continue
    return {"commit": head_commit(root), "recorded_runs": records, "work_runs": active_plans}


# ---- Deterministic Full-Site Rebuild Checklist (`ui rebuild`) -------------------------------------------------

DISPOSITIONS = ("rebuilt", "consolidated", "retired")
REBUILD_PHASES = ("example", "full")
REQUIRED_REBUILD_STATES = {"empty", "loading", "ideal", "overflow", "error"}


def rebuild_init(
    root: Path,
    run_id: str | None = None,
    paths_filter: list[str] | None = None,
    example_items: list[str] | None = None,
    extra_ignores: list[str] | None = None,
) -> dict:
    """Seed an exhaustive surface & DOM-view rebuild checklist from `discover` + `sitemap` so zero pages/views/drawers are missed."""
    rid, db_path = resolve_run_db(root, run_id)
    plan_file = work_dir(root) / rid / "plan.json"
    eff_paths = paths_filter
    if eff_paths is None and plan_file.is_file():
        eff_paths = json.loads(plan_file.read_text()).get("paths_filter") or None

    sm = build_sitemap(root, paths_filter=eff_paths, extra_ignores=extra_ignores)
    example_set = set(example_items or [])
    conn = open_db(db_path)
    ts = now_iso()
    inserted = 0

    # 1. Seed all discovered routes, HTML entries, overlays, screens, CLI commands & UX-map surfaces
    for s in sm["discovered_surfaces"]:
        iid = s["id"]
        phase = "example" if (iid in example_set or (s.get("route") and s["route"] in example_set)) else "full"
        cur = conn.execute("SELECT item_id, phase FROM rebuild_checklist WHERE item_id = ?", (iid,)).fetchone()
        if cur is None:
            conn.execute(
                """INSERT INTO rebuild_checklist (item_id, kind, label, source_loc, controls_baseline, phase, state, updated_at)
                   VALUES (?, ?, ?, ?, 0, ?, 'pending', ?)""",
                (iid, s["kind"], s["label"], ", ".join(s.get("backing_files", [])), phase, ts),
            )
            inserted += 1
        elif phase == "example" and cur["phase"] != "example":
            conn.execute("UPDATE rebuild_checklist SET phase = 'example', updated_at = ? WHERE item_id = ?", (ts, iid))

    # 2. Seed every DOM workspace view, rail, drawer, dialog, modal & popover container discovered by sitemap
    for v in sm["dom_containers"]:
        dom_id = f"dom:{v['id']}"
        phase = "example" if (dom_id in example_set or v["id"] in example_set or f"#{v['id']}" in example_set) else "full"
        cur = conn.execute("SELECT item_id, phase FROM rebuild_checklist WHERE item_id = ?", (dom_id,)).fetchone()
        if cur is None:
            conn.execute(
                """INSERT INTO rebuild_checklist (item_id, kind, label, source_loc, controls_baseline, phase, state, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)""",
                (
                    dom_id,
                    f"dom-{v['kind']}",
                    f"#{v['id']}" if v["tag"] != "component" else v["id"],
                    f"{v['file']}:{v['line']}",
                    int(v.get("controls_total", 0)),
                    phase,
                    ts,
                ),
            )
            inserted += 1
        elif phase == "example" and cur["phase"] != "example":
            conn.execute("UPDATE rebuild_checklist SET phase = 'example', updated_at = ? WHERE item_id = ?", (ts, dom_id))

    conn.commit()
    total = conn.execute("SELECT count(*) AS n FROM rebuild_checklist").fetchone()["n"]
    ex_cnt = conn.execute("SELECT count(*) AS n FROM rebuild_checklist WHERE phase = 'example'").fetchone()["n"]
    conn.close()
    return {
        "run_id": rid,
        "inserted": inserted,
        "total_items": total,
        "example_items": ex_cnt,
        "full_items": total - ex_cnt,
    }


def rebuild_list(
    root: Path,
    run_id: str | None = None,
    state: str = "all",
    phase: str = "all",
    wp_id: str | None = None,
) -> dict:
    rid, db_path = resolve_run_db(root, run_id)
    if not db_path.is_file():
        return {"run_id": rid, "items": []}
    conn = open_db(db_path)
    clauses, params = [], []
    if state != "all":
        clauses.append("state = ?")
        params.append(state)
    if phase != "all":
        clauses.append("phase = ?")
        params.append(phase)
    if wp_id:
        clauses.append("wp_id = ?")
        params.append(wp_id)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    order = "CASE phase WHEN 'example' THEN 0 ELSE 1 END, kind, item_id"
    rows = [dict(r) for r in conn.execute(f"SELECT * FROM rebuild_checklist {where} ORDER BY {order}", tuple(params))]
    conn.close()
    return {"run_id": rid, "items": rows}


def rebuild_assign(
    root: Path,
    items: list[str],
    wp_id: str | None = None,
    phase: str | None = None,
    run_id: str | None = None,
) -> dict:
    if phase is not None and phase not in REBUILD_PHASES:
        raise UiError(f"--phase must be one of {', '.join(REBUILD_PHASES)}. Received: {phase}")
    rid, db_path = resolve_run_db(root, run_id)
    if not db_path.is_file():
        raise UiError(f"No database found for {rid!r}; run `ui rebuild init` first.")
    conn = open_db(db_path)
    ts = now_iso()
    updated: list[str] = []
    for raw_id in items:
        cand_ids = [raw_id, f"dom:{raw_id.lstrip('#')}", f"route:{raw_id}"]
        row = conn.execute(
            "SELECT item_id FROM rebuild_checklist WHERE item_id IN (?, ?, ?)",
            (cand_ids[0], cand_ids[1], cand_ids[2]),
        ).fetchone()
        if not row:
            conn.close()
            raise UiError(f"Checklist item {raw_id!r} not found; run `ui rebuild list` to inspect valid IDs.")
        iid = row["item_id"]
        if wp_id is not None:
            conn.execute("UPDATE rebuild_checklist SET wp_id = ?, updated_at = ? WHERE item_id = ?", (wp_id, ts, iid))
        if phase is not None:
            conn.execute("UPDATE rebuild_checklist SET phase = ?, updated_at = ? WHERE item_id = ?", (phase, ts, iid))
        updated.append(iid)
    conn.commit()
    conn.close()
    return {"run_id": rid, "updated": updated, "wp_id": wp_id, "phase": phase}


def rebuild_claim(
    root: Path,
    owner: str,
    item_id: str | None = None,
    wp_id: str | None = None,
    phase: str | None = None,
    limit: int = 5,
    run_id: str | None = None,
) -> dict:
    rid, db_path = resolve_run_db(root, run_id)
    if not db_path.is_file():
        raise UiError(f"No database found for {rid!r}; run `ui rebuild init` first.")
    conn = open_db(db_path)
    if item_id:
        rows = conn.execute(
            "SELECT * FROM rebuild_checklist WHERE item_id IN (?, ?)",
            (item_id, f"dom:{item_id.lstrip('#')}"),
        ).fetchall()
        if not rows:
            conn.close()
            raise UiError(f"Checklist item {item_id!r} not found")
    else:
        clauses, params = ["state = 'pending'"], []
        if wp_id:
            clauses.append("wp_id = ?")
            params.append(wp_id)
        if phase:
            clauses.append("phase = ?")
            params.append(phase)
        order = "CASE phase WHEN 'example' THEN 0 ELSE 1 END, item_id"
        rows = conn.execute(
            f"SELECT * FROM rebuild_checklist WHERE {' AND '.join(clauses)} ORDER BY {order} LIMIT ?",
            (*params, limit),
        ).fetchall()

    ts = now_iso()
    claimed = []
    for r in rows:
        tok = secrets.token_hex(6)
        conn.execute(
            "UPDATE rebuild_checklist SET state = 'claimed', claim_owner = ?, claim_token = ?, updated_at = ? WHERE item_id = ?",
            (owner, tok, ts, r["item_id"]),
        )
        claimed.append({
            "item_id": r["item_id"],
            "kind": r["kind"],
            "label": r["label"],
            "source_loc": r["source_loc"],
            "controls_baseline": r["controls_baseline"],
            "phase": r["phase"],
            "wp_id": r["wp_id"],
            "token": tok,
        })
    conn.commit()
    conn.close()
    return {"run_id": rid, "claimed": claimed}


def rebuild_verify(
    root: Path,
    item_id: str,
    owner: str,
    disposition: str,
    note: str,
    token: str | None = None,
    consolidated_into: str | None = None,
    states: list[str] | None = None,
    viewports: list[str] | None = None,
    themes: list[str] | None = None,
    commit_sha: str = "",
    run_id: str | None = None,
) -> dict:
    if disposition not in DISPOSITIONS:
        raise UiError(f"--disposition must be one of {', '.join(DISPOSITIONS)}. Received: {disposition}")
    if not note.strip():
        raise UiError("--note is required and must record preserved capabilities/controls and live verification evidence.")

    rid, db_path = resolve_run_db(root, run_id)
    if not db_path.is_file():
        raise UiError(f"No database found for {rid!r}; run `ui rebuild init` first.")
    conn = open_db(db_path)
    row = conn.execute(
        "SELECT * FROM rebuild_checklist WHERE item_id IN (?, ?)",
        (item_id, f"dom:{item_id.lstrip('#')}"),
    ).fetchone()
    if not row:
        conn.close()
        raise UiError(f"Checklist item {item_id!r} not found")
    iid = row["item_id"]

    if row["state"] == "claimed" and token and (row["claim_owner"] != owner or row["claim_token"] != token):
        conn.close()
        raise UiError(f"Checklist item {iid!r} claim owner/token mismatch")

    target_iid = None
    if disposition == "consolidated":
        if not consolidated_into:
            conn.close()
            raise UiError("`--disposition consolidated` requires `--into <target-item-id>` naming the destination workspace")
        t_row = conn.execute(
            "SELECT item_id FROM rebuild_checklist WHERE item_id IN (?, ?)",
            (consolidated_into, f"dom:{consolidated_into.lstrip('#')}"),
        ).fetchone()
        if not t_row or t_row["item_id"] == iid:
            conn.close()
            raise UiError(f"`--into {consolidated_into!r}` must name a distinct existing checklist item")
        target_iid = t_row["item_id"]

    is_cli_item = row["kind"] == "cli-command" or iid.startswith("cli:")
    norm_states = sorted({s.lower() for s in (states or [])})
    norm_vps = [v for v in (viewports or []) if v]
    norm_themes = [t for t in (themes or []) if t]

    if disposition == "rebuilt" and not is_cli_item:
        missing_st = sorted(REQUIRED_REBUILD_STATES - set(norm_states))
        if missing_st:
            conn.close()
            raise UiError(
                f"Cannot verify rebuilt surface {iid!r}: missing required UI states in --states: {', '.join(missing_st)} "
                f"(expected: empty,loading,ideal,overflow,error)"
            )
        if len(norm_vps) < 2:
            conn.close()
            raise UiError(
                f"Cannot verify rebuilt surface {iid!r}: --viewports must list at least 2 working sizes "
                f"(e.g. `960x800,1280x800` or `390x844,1280x800`)"
            )

    ts = now_iso()
    conn.execute(
        """UPDATE rebuild_checklist
           SET state = 'verified', disposition = ?, consolidated_into = ?, states_verified = ?,
               viewports_verified = ?, themes_verified = ?, commit_sha = ?,
               claim_owner = NULL, claim_token = NULL, note = ?, updated_at = ?
           WHERE item_id = ?""",
        (
            disposition,
            target_iid,
            ",".join(norm_states),
            ",".join(norm_vps),
            ",".join(norm_themes),
            commit_sha.strip() or None,
            note.strip(),
            ts,
            iid,
        ),
    )
    conn.commit()
    conn.close()
    return {"run_id": rid, "item_id": iid, "state": "verified", "disposition": disposition, "consolidated_into": target_iid}


def rebuild_progress(root: Path, run_id: str | None = None) -> dict:
    rid, db_path = resolve_run_db(root, run_id)
    if not db_path.is_file():
        return {"run_id": rid, "total": 0, "verified": 0, "pending": 0, "claimed": 0}
    conn = open_db(db_path)
    rows = [dict(r) for r in conn.execute("SELECT * FROM rebuild_checklist ORDER BY CASE phase WHEN 'example' THEN 0 ELSE 1 END, item_id")]
    conn.close()

    total = len(rows)
    by_state = {"pending": 0, "claimed": 0, "verified": 0}
    by_disp = {"rebuilt": 0, "consolidated": 0, "retired": 0}
    by_phase = {
        "example": {"total": 0, "verified": 0},
        "full": {"total": 0, "verified": 0},
    }
    remaining = []
    for r in rows:
        by_state[r["state"]] = by_state.get(r["state"], 0) + 1
        ph = r["phase"] if r["phase"] in by_phase else "full"
        by_phase[ph]["total"] += 1
        if r["state"] == "verified":
            by_phase[ph]["verified"] += 1
            if r["disposition"]:
                by_disp[r["disposition"]] = by_disp.get(r["disposition"], 0) + 1
        else:
            remaining.append({"item_id": r["item_id"], "phase": r["phase"], "label": r["label"], "wp_id": r["wp_id"]})

    md_lines = [
        f"# Rebuild Checklist Progress — `{rid}`",
        "",
        f"- **Overall surfaces & views:** {by_state['verified']}/{total} verified "
        f"(rebuilt: {by_disp['rebuilt']}, consolidated: {by_disp['consolidated']}, retired: {by_disp['retired']})",
        f"- **Gate 2 (`example` slice):** {by_phase['example']['verified']}/{by_phase['example']['total']} verified",
        f"- **Gate 3 (`full` site):** {by_phase['full']['verified']}/{by_phase['full']['total']} verified",
    ]
    if remaining:
        md_lines.extend(["", "## Next Unverified Surfaces / Views", ""])
        for rem in remaining[:12]:
            wp_str = f" · `{rem['wp_id']}`" if rem.get("wp_id") else ""
            md_lines.append(f"- `{rem['item_id']}` (`{rem['phase']}`{wp_str}) — {rem['label']}")

    return {
        "run_id": rid,
        "total": total,
        "by_state": by_state,
        "by_disposition": by_disp,
        "by_phase": by_phase,
        "remaining": remaining,
        "markdown": "\n".join(md_lines) + "\n",
    }


def rebuild_check(root: Path, run_id: str | None = None, phase: str = "all") -> dict:
    """Exit gate for Gate 2 (`--phase example`) or Gate 4 (`--phase all`): guarantees zero forgotten pages, views or drawers."""
    if phase not in ("example", "all"):
        raise UiError(f"--phase must be 'example' or 'all'. Received: {phase}")
    rid, db_path = resolve_run_db(root, run_id)
    problems: list[str] = []
    if not db_path.is_file():
        return {"run_id": rid, "phase": phase, "ok": False, "problems": ["No rebuild checklist initialized; run `ui rebuild init` first."]}

    conn = open_db(db_path)
    all_rows = {r["item_id"]: dict(r) for r in conn.execute("SELECT * FROM rebuild_checklist")}
    conn.close()

    if not all_rows:
        return {"run_id": rid, "phase": phase, "ok": False, "problems": ["Rebuild checklist is empty; run `ui rebuild init` first."]}

    target_rows = [r for r in all_rows.values() if (phase == "all" or r["phase"] == "example")]
    if phase == "example" and not target_rows:
        problems.append("No `example` items tagged for Gate 2; pass `--example-items` to `ui rebuild init` or `ui rebuild assign --phase example`.")

    unverified = [r["item_id"] for r in target_rows if r["state"] != "verified"]
    if unverified:
        problems.append(
            f"{len(unverified)} checklist surface(s)/view(s) still unverified for phase `{phase}`: {', '.join(unverified[:12])}"
        )

    # Validate consolidation targets: cannot consolidate into an unbuilt, retired or chained-away ghost container
    for r in target_rows:
        if r["state"] == "verified" and r["disposition"] == "consolidated":
            dst_id = r["consolidated_into"]
            dst = all_rows.get(dst_id or "")
            if dst is None:
                problems.append(f"`{r['item_id']}` consolidated into unknown target `{dst_id}`")
            elif phase == "all" and (dst["state"] != "verified" or dst["disposition"] != "rebuilt"):
                problems.append(
                    f"`{r['item_id']}` consolidated into `{dst_id}`, which is `{dst['state']}/{dst['disposition']}` rather than `verified/rebuilt`"
                )

    return {
        "run_id": rid,
        "phase": phase,
        "ok": len(problems) == 0,
        "checked_items": len(target_rows),
        "verified_items": len(target_rows) - len(unverified),
        "problems": problems,
    }


def diff_since_review(root: Path, run_id: str | None = None) -> dict:
    records = load_records(root)
    if not records:
        discovery = discover_repository(root)
        return {
            "baseline_run": None,
            "current_commit": discovery["commit"],
            "new_surfaces": [s["id"] for s in discovery["surfaces"]],
            "changed_surfaces": [],
            "unchanged_surfaces": [],
            "shared_shell_changed": False,
        }
    target = next((r for r in records if r["run_id"] == run_id), None) if run_id else records[-1]
    if target is None:
        raise UiError(f"Recorded run {run_id!r} not found")

    discovery = discover_repository(root)
    old_surfaces = target.get("surfaces", {})
    old_shared = target.get("shared_hashes", {})
    shell_changed = any(
        old_shared.get(sh) and old_shared.get(sh) != discovery["file_hashes"].get(sh)
        for sh in discovery["shared_shells"] + discovery["token_files"]
    )

    new_s, changed_s, unchanged_s = [], [], []
    for s in discovery["surfaces"]:
        sid = s["id"]
        if sid not in old_surfaces:
            new_s.append(sid)
        elif old_surfaces[sid].get("digest") != s["digest"] or shell_changed:
            changed_s.append(sid)
        else:
            unchanged_s.append(sid)

    return {
        "baseline_run": target["run_id"],
        "baseline_commit": target.get("commit"),
        "current_commit": discovery["commit"],
        "shared_shell_changed": shell_changed,
        "new_surfaces": new_s,
        "changed_surfaces": changed_s,
        "unchanged_surfaces": unchanged_s,
    }
